"""Core Fog Mode risk probability, state machine, hysteresis & anti-spam engine."""
from __future__ import annotations

import math
from datetime import datetime, timedelta
from typing import Optional

from common.config import settings
from common.models import (
    AlertType,
    RiskAssessment,
    RiskState,
    TelemetryPacket,
    TelemetrySummary,
    TripState,
)
from engine.recommender import find_next_services, normal_cdf
from engine.transfer_time import estimate_transfer_time
from engine.uncertainty import compute_arrival_uncertainty, compute_departure_sigma


def evaluate_trip(
    trip: TripState,
    telemetry: TelemetryPacket,
    now: datetime,
    tick: int,
) -> tuple[RiskAssessment, TripState]:
    """Evaluate connection risk and return (assessment, updated_trip_state)."""
    leg1_sched_arr = trip.leg1.scheduled_arrival
    leg2_sched_dep = trip.leg2.scheduled_departure

    t_rem_min = (leg1_sched_arr - now).total_seconds() / 60.0

    # Stage B: Patchy telemetry & uncertainty
    unc1 = compute_arrival_uncertainty(
        reported_delay_min=telemetry.leg1_reported_delay_min,
        last_updated_at=telemetry.leg1_last_updated_at,
        now=now,
        source_confidence=telemetry.leg1_source_confidence,
        delay_velocity_per_min=telemetry.leg1_delay_velocity_per_min,
        time_remaining_min=max(0.0, t_rem_min),
    )
    sigma_dep2 = compute_departure_sigma(
        last_updated_at=telemetry.leg2_last_updated_at,
        now=now,
        source_confidence=telemetry.leg2_source_confidence,
    )

    predicted_arr1 = leg1_sched_arr + timedelta(minutes=unc1.projected_delay_min)
    predicted_dep2 = leg2_sched_dep + timedelta(minutes=telemetry.leg2_reported_delay_min)

    from_platform = telemetry.leg1_platform if telemetry.leg1_platform is not None else trip.leg1.platform
    to_platform = telemetry.leg2_platform if telemetry.leg2_platform is not None else trip.leg2.platform

    # Stage A: Variable platform transfer time
    transfer = estimate_transfer_time(
        station_code=trip.leg1.interchange,
        from_platform=from_platform,
        to_platform=to_platform,
        mobility_profile=trip.mobility_profile,
        visibility=telemetry.visibility,
        at_time=predicted_arr1,
    )

    # Stage C: Expected slack & P(miss)
    raw_gap_min = (predicted_dep2 - predicted_arr1).total_seconds() / 60.0
    expected_slack_min = round(raw_gap_min - transfer.total_mu_min, 2)
    total_sigma_min = round(
        math.sqrt(unc1.sigma_min**2 + sigma_dep2**2 + transfer.sigma_min**2), 2
    )
    p_miss = round(normal_cdf(-expected_slack_min / max(total_sigma_min, 0.1)), 4)

    # Next viable backup services
    next_services = find_next_services(
        station_code=trip.leg1.interchange,
        destination=trip.leg2.destination,
        exclude_train_id=trip.leg2.train_id,
        predicted_leg1_arrival=predicted_arr1,
        leg1_sigma_min=unc1.sigma_min,
        from_platform=from_platform,
        mobility_profile=trip.mobility_profile,
        visibility=telemetry.visibility,
        disrupted_backup_trains=telemetry.disrupted_backup_trains,
        max_results=2,
    )

    # Stage D: State machine + patchy-data guards + cooldown
    updated = trip.model_copy(deep=True)
    updated.demo_tick = tick
    updated.updated_at = now

    should_alert = False
    alert_type: Optional[AlertType] = None
    suppression_reason: Optional[str] = None
    new_state: RiskState

    if now > predicted_dep2 + timedelta(minutes=settings.COMPLETION_GRACE_MIN):
        new_state = "COMPLETED"
        updated.status = "COMPLETED"
    elif (predicted_arr1 > predicted_dep2 and unc1.freshness == "LIVE") or now > predicted_dep2:
        new_state = "MISSED"
    elif p_miss < settings.SAFE_PMISS_MAX and expected_slack_min >= settings.SAFE_SLACK_MIN:
        new_state = "SAFE"
    else:
        # Check whether raw risk qualifies as AT_RISK
        sustained_watch = (
            updated.consecutive_watch_ticks + 1 >= settings.CONSECUTIVE_WATCH_THRESHOLD
            and t_rem_min <= settings.CONSECUTIVE_WATCH_HORIZON_MIN
        )
        urgency_hit = t_rem_min <= settings.URGENCY_TIME_MIN and p_miss >= settings.URGENCY_PMISS_MIN
        raw_at_risk = (
            p_miss >= settings.AT_RISK_PMISS_MIN
            or expected_slack_min <= 0.0
            or sustained_watch
            or urgency_hit
        )

        # Single-spike stale debounce: hold in WATCH if feed just flipped LIVE -> STALE far from station
        just_went_stale = trip.last_freshness == "LIVE" and unc1.freshness == "STALE"
        if raw_at_risk and just_went_stale and t_rem_min > 20.0 and not urgency_hit:
            new_state = "WATCH"
            suppression_reason = (
                f"Single-spike stale guard: signal dropped from LIVE to STALE ({unc1.staleness_min:.0f}m old) "
                f"with {t_rem_min:.0f}m remaining; holding in WATCH for 1 tick to prevent false alarm."
            )
        elif raw_at_risk:
            new_state = "AT_RISK"
        else:
            new_state = "WATCH"

    # Update consecutive tick counters
    if new_state == "WATCH":
        updated.consecutive_watch_ticks += 1
        updated.consecutive_safe_ticks = 0
    elif new_state == "SAFE":
        updated.consecutive_safe_ticks += 1
        updated.consecutive_watch_ticks = 0
    else:
        updated.consecutive_watch_ticks = 0
        updated.consecutive_safe_ticks = 0

    # Decide alert emission with cooldown, escalation, and recovery rules
    primary_backup_id = next_services[0].train_id if next_services else None
    backup_disrupted = (
        trip.last_recommended_train_id is not None
        and (
            trip.last_recommended_train_id in telemetry.disrupted_backup_trains
            or (primary_backup_id is not None and primary_backup_id != trip.last_recommended_train_id and trip.was_alerted_at_risk)
        )
    )
    slack_dropped_sharply = (
        trip.last_alert_slack_min is not None
        and (trip.last_alert_slack_min - expected_slack_min) >= settings.PLATFORM_DROP_BYPASS_MIN
    )
    in_cooldown = (
        trip.last_alert_at is not None
        and (now - trip.last_alert_at).total_seconds() / 60.0 < settings.ALERT_COOLDOWN_MIN
    )

    if new_state in ("AT_RISK", "MISSED"):
        if not trip.was_alerted_at_risk:
            should_alert = True
            alert_type = "MISSED" if new_state == "MISSED" else "AT_RISK"
        elif backup_disrupted:
            should_alert = True
            alert_type = "ESCALATION"
        elif slack_dropped_sharply:
            should_alert = True
            alert_type = "ESCALATION"
        elif in_cooldown:
            should_alert = False
            remaining_cd = max(
                1.0,
                settings.ALERT_COOLDOWN_MIN - (now - trip.last_alert_at).total_seconds() / 60.0,
            )
            suppression_reason = (
                f"Alert cooldown active ({remaining_cd:.0f}m remaining); passenger already alerted "
                f"with backup train {trip.last_recommended_train_id or 'N/A'}."
            )
        elif new_state == "MISSED" and trip.risk_state != "MISSED":
            should_alert = True
            alert_type = "MISSED"
        else:
            should_alert = False
            suppression_reason = "Already alerted for current risk level; no material worsening."
    elif new_state == "SAFE":
        if trip.was_alerted_at_risk and updated.consecutive_safe_ticks >= settings.RECOVERY_CONSECUTIVE_SAFE_TICKS:
            should_alert = True
            alert_type = "RECOVERY"
            updated.was_alerted_at_risk = False
        elif trip.was_alerted_at_risk:
            suppression_reason = (
                f"Connection looks SAFE ({updated.consecutive_safe_ticks}/{settings.RECOVERY_CONSECUTIVE_SAFE_TICKS} "
                f"confirmation ticks) before sending All Clear."
            )

    if should_alert and alert_type in ("AT_RISK", "MISSED", "ESCALATION"):
        updated.was_alerted_at_risk = True
        updated.last_alert_at = now
        updated.last_alert_slack_min = expected_slack_min
        updated.last_recommended_train_id = primary_backup_id
    elif should_alert and alert_type == "RECOVERY":
        updated.last_alert_at = now
        updated.last_alert_slack_min = expected_slack_min
        updated.last_recommended_train_id = None

    updated.risk_state = new_state
    updated.miss_probability = p_miss
    updated.last_freshness = unc1.freshness

    # Human-readable explanation
    explanation = _build_explanation(
        leg1_id=trip.leg1.train_id,
        leg2_id=trip.leg2.train_id,
        unc1_delay=telemetry.leg1_reported_delay_min,
        drift_min=unc1.drift_added_min,
        freshness=unc1.freshness,
        staleness_min=unc1.staleness_min,
        transfer_from=transfer.from_platform,
        transfer_to=transfer.to_platform,
        transfer_mu=transfer.total_mu_min,
        slack_min=expected_slack_min,
        p_miss=p_miss,
        state=new_state,
        suppression_reason=suppression_reason,
    )

    telemetry_summary = TelemetrySummary(
        leg1_reported_delay_min=round(telemetry.leg1_reported_delay_min, 2),
        leg1_projected_delay_min=unc1.projected_delay_min,
        leg1_staleness_min=unc1.staleness_min,
        leg1_freshness=unc1.freshness,
        leg1_source_confidence=telemetry.leg1_source_confidence,
        leg1_sigma_min=unc1.sigma_min,
        leg2_reported_delay_min=round(telemetry.leg2_reported_delay_min, 2),
        leg2_platform=to_platform,
        leg2_sigma_min=sigma_dep2,
        visibility=telemetry.visibility,
    )

    assessment = RiskAssessment(
        evaluated_at=now,
        tick=tick,
        risk_state=new_state,
        miss_probability=p_miss,
        expected_slack_min=expected_slack_min,
        total_sigma_min=total_sigma_min,
        should_alert=should_alert,
        alert_type=alert_type,
        suppression_reason=suppression_reason,
        explanation=explanation,
        telemetry=telemetry_summary,
        transfer=transfer,
        next_services=next_services,
    )
    return assessment, updated


def _build_explanation(
    leg1_id: str,
    leg2_id: str,
    unc1_delay: float,
    drift_min: float,
    freshness: str,
    staleness_min: float,
    transfer_from: Optional[str],
    transfer_to: Optional[str],
    transfer_mu: float,
    slack_min: float,
    p_miss: float,
    state: str,
    suppression_reason: Optional[str],
) -> str:
    p_from = transfer_from or "TBD"
    p_to = transfer_to or "TBD"
    drift_txt = f" (+{drift_min:.1f}m fog drift)" if drift_min > 0.1 else ""
    base = (
        f"Leg 1 ({leg1_id}) is {unc1_delay:.0f}m late{drift_txt} with {freshness} telemetry "
        f"({staleness_min:.0f}m old). Platform {p_from} -> {p_to} transfer takes ~{transfer_mu:.1f}m, "
        f"leaving {slack_min:+.1f}m expected slack ({int(round(p_miss * 100))}% miss risk -> {state})."
    )
    if suppression_reason:
        return f"{base} {suppression_reason}"
    return base
