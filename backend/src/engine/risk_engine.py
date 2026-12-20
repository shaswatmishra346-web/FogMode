"""Core Fog Mode risk probability, state machine, Decision Deadline, Stay-vs-Switch & expected-cost engine (pure)."""
from __future__ import annotations

import math
from dataclasses import asdict, replace
from datetime import datetime, timedelta, timezone
from typing import Any, Optional

from common.config import settings
from common.models import (
    AlertType,
    RiskAssessment,
    RiskState,
    TelemetryPacket,
    TelemetrySummary,
    TripState,
)
from engine.monte_carlo import compare_stay_vs_switch, run_monte_carlo_connection
from engine.plan_b import compute_decision_deadline, compute_plan_b_route
from engine.recommender import find_next_services, normal_cdf
from engine.transfer_time import estimate_transfer_time
from engine.uncertainty import compute_arrival_uncertainty, compute_departure_sigma
from handlers.escalation import execute_critical_escalation


def compute_cost_threshold(
    cost_false_alarm: float = 1.0,
    cost_missed_connection: float = 5.0,
    is_last_train: bool = False,
) -> tuple[float, float, float]:
    """Compute expected-cost alert threshold: P(miss) * cost_missed > (1 - P(miss)) * cost_false_alarm.

    Returns (threshold_pmiss, effective_cost_false, effective_cost_missed).
    """
    eff_false = max(0.01, float(cost_false_alarm))
    eff_missed = 15.0 if is_last_train else max(0.1, float(cost_missed_connection))
    threshold = round(eff_false / (eff_missed + eff_false), 4)
    return threshold, eff_false, eff_missed


def _ensure_utc(dt: datetime) -> datetime:
    if dt.tzinfo is None:
        return dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc)


def evaluate_trip(
    trip: TripState,
    telemetry: TelemetryPacket,
    now: datetime,
    tick: int,
    historical_samples: Optional[list[dict[str, Any]]] = None,
) -> tuple[RiskAssessment, TripState]:
    """Evaluate connection risk and return (assessment, updated_trip_state). Pure function (no DB/network calls)."""
    now = _ensure_utc(now)
    leg1_sched_arr = _ensure_utc(trip.leg1.scheduled_arrival)
    leg2_sched_dep = _ensure_utc(trip.leg2.scheduled_departure)
    leg1_last_upd = _ensure_utc(telemetry.leg1_last_updated_at)
    leg2_last_upd = _ensure_utc(telemetry.leg2_last_updated_at)

    t_rem_min = (leg1_sched_arr - now).total_seconds() / 60.0

    # Stage B: Patchy telemetry & uncertainty
    unc1 = compute_arrival_uncertainty(
        reported_delay_min=telemetry.leg1_reported_delay_min,
        last_updated_at=leg1_last_upd,
        now=now,
        source_confidence=telemetry.leg1_source_confidence,
        delay_velocity_per_min=telemetry.leg1_delay_velocity_per_min,
        time_remaining_min=max(0.0, t_rem_min),
        source_disagreement_min=telemetry.source_disagreement_min,
    )
    sigma_dep2 = compute_departure_sigma(
        last_updated_at=leg2_last_upd,
        now=now,
        source_confidence=telemetry.leg2_source_confidence,
    )

    predicted_arr1 = leg1_sched_arr + timedelta(minutes=unc1.projected_delay_min)
    predicted_dep2 = leg2_sched_dep + timedelta(minutes=telemetry.leg2_reported_delay_min)

    from_platform = telemetry.leg1_platform if telemetry.leg1_platform is not None else trip.leg1.platform
    to_platform = telemetry.leg2_platform if telemetry.leg2_platform is not None else trip.leg2.platform
    heavy_luggage = bool(telemetry.heavy_luggage or trip.heavy_luggage)
    fob_outage = bool(telemetry.fob_outage or trip.fob_outage)
    coach_position = telemetry.coach_position if telemetry.coach_position != "middle" else trip.coach_position

    # Stage A: Variable platform transfer time
    transfer = estimate_transfer_time(
        station_code=trip.leg1.interchange,
        from_platform=from_platform,
        to_platform=to_platform,
        mobility_profile=trip.mobility_profile,
        visibility=telemetry.visibility,
        at_time=predicted_arr1,
        heavy_luggage=heavy_luggage,
        fob_outage=fob_outage,
        coach_position=coach_position,
    )

    # Stage C: Expected slack + internal CDF sanity check + Single Source of Truth Monte Carlo
    impossible_connection = leg1_sched_arr > leg2_sched_dep
    # Real-world live-feed guard: if live telemetry shows Leg 1 is STILL running AFTER its saved scheduled arrival
    # (e.g. user saved "19 Dec 17:08" when live status at 22:05 IST shows the train is still near origin/en-route),
    # the real arrival is at least +1 day later -> which is AFTER Leg 2 departs today.
    live_enroute_next_day = (
        not impossible_connection
        and telemetry.is_live_data
        and now > predicted_arr1 + timedelta(minutes=30)
        and leg2_sched_dep > now
        and (leg1_sched_arr + timedelta(days=1)) > leg2_sched_dep
    )
    if live_enroute_next_day:
        impossible_connection = True
        leg1_sched_arr = leg1_sched_arr + timedelta(days=1)
        predicted_arr1 = leg1_sched_arr + timedelta(minutes=unc1.projected_delay_min)

    raw_gap_min = (predicted_dep2 - predicted_arr1).total_seconds() / 60.0
    expected_slack_min = round(raw_gap_min - transfer.total_mu_min, 2)
    total_sigma_min = round(
        math.sqrt(unc1.sigma_min**2 + sigma_dep2**2 + transfer.sigma_min**2), 2
    )
    if telemetry.leg2_cancelled or impossible_connection:
        cdf_p_miss = 1.0
    else:
        cdf_p_miss = round(normal_cdf(-expected_slack_min / max(total_sigma_min, 0.1)), 4)

    updated = trip.model_copy(deep=True)
    updated.demo_tick = tick
    updated.updated_at = now
    updated.delay_history = (list(trip.delay_history) + [round(telemetry.leg1_reported_delay_min, 2)])[-8:]

    # Single source of truth for probability: 1,000-sample Monte Carlo
    mc = run_monte_carlo_connection(
        train_id=trip.leg1.train_id,
        reported_delay_min=telemetry.leg1_reported_delay_min,
        staleness_min=unc1.staleness_min,
        raw_gap_min=raw_gap_min,
        transfer_mu_min=transfer.total_mu_min,
        transfer_sigma_min=transfer.sigma_min,
        arrival_sigma_min=unc1.sigma_min,
        time_remaining_min=max(0.0, t_rem_min),
        delay_history=updated.delay_history,
        green_threshold_pct=trip.green_threshold_pct,
        yellow_threshold_pct=trip.yellow_threshold_pct,
        leg2_cancelled=telemetry.leg2_cancelled,
        learned_walk_multiplier=trip.learned_walk_multiplier,
        samples=1000,
        seed=42 + tick,
        drift_added_min=unc1.drift_added_min,
        historical_samples=historical_samples,
    )
    p_miss = 1.0 if impossible_connection else mc.miss_probability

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
        heavy_luggage=heavy_luggage,
        fob_outage=fob_outage,
        coach_position=coach_position,
    )

    # Plan B early-alight route + Decision Deadline (Point of No Return)
    plan_b_obj = compute_plan_b_route(trip.leg1.interchange, trip.leg2.destination, trip.leg2.train_id)
    plan_b_dict = asdict(plan_b_obj) if plan_b_obj else None
    deadline = compute_decision_deadline(
        predicted_leg1_arrival=predicted_arr1,
        now=now,
        plan_b=plan_b_obj,
        decision_buffer_min=trip.decision_buffer_min,
        next_tick_min=float(mc.adaptive_poll_interval_min),
    )

    # Expected-cost alert threshold (Feature 4.3): P(miss)*C_miss > (1-P(miss))*C_false
    is_last_train = len(next_services) == 0
    cost_threshold_pmiss, eff_cost_false, eff_cost_missed = compute_cost_threshold(
        cost_false_alarm=trip.cost_false_alarm,
        cost_missed_connection=trip.cost_missed_connection,
        is_last_train=is_last_train,
    )
    cost_rule_triggered = (p_miss * eff_cost_missed) > ((1.0 - p_miss) * eff_cost_false)
    custom_costs_configured = (
        abs(trip.cost_false_alarm - 1.0) > 1e-6 or abs(trip.cost_missed_connection - 5.0) > 1e-6
    )

    # Stage D: State machine + patchy-data guards + Decision Deadline + expected-cost rule + cooldown
    should_alert = False
    alert_type: Optional[AlertType] = None
    suppression_reason: Optional[str] = None
    low_telemetry_confidence = unc1.staleness_min >= 18.0 and t_rem_min <= 20.0
    deadline_forced_alert = False
    new_state: RiskState

    if telemetry.leg2_cancelled:
        new_state = "MISSED"
    elif impossible_connection:
        new_state = "MISSED"
    elif now > predicted_dep2 + timedelta(minutes=settings.COMPLETION_GRACE_MIN):
        new_state = "COMPLETED"
        updated.status = "COMPLETED"
    elif (predicted_arr1 > predicted_dep2 and unc1.freshness == "LIVE") or now > predicted_dep2:
        new_state = "MISSED"
    elif low_telemetry_confidence:
        new_state = "AT_RISK"
    elif p_miss < settings.SAFE_PMISS_MAX and expected_slack_min >= settings.SAFE_SLACK_MIN and not (
        is_last_train and cost_rule_triggered
    ):
        new_state = "SAFE"
    else:
        sustained_watch = (
            updated.consecutive_watch_ticks + 1 >= settings.CONSECUTIVE_WATCH_THRESHOLD
            and t_rem_min <= settings.CONSECUTIVE_WATCH_HORIZON_MIN
        )
        urgency_hit = t_rem_min <= settings.URGENCY_TIME_MIN and p_miss >= settings.URGENCY_PMISS_MIN
        cost_at_risk = cost_rule_triggered and (
            is_last_train
            or custom_costs_configured
            or updated.consecutive_watch_ticks >= 1
            or p_miss >= settings.AT_RISK_PMISS_MIN
        )
        deadline_at_risk = deadline.bypass_cooldown and (p_miss >= cost_threshold_pmiss or is_last_train)
        raw_at_risk = (
            p_miss >= settings.AT_RISK_PMISS_MIN
            or cost_at_risk
            or deadline_at_risk
            or expected_slack_min <= 0.0
            or sustained_watch
            or urgency_hit
        )

        # Single-spike stale debounce: hold in WATCH if feed just flipped LIVE -> STALE far from station
        just_went_stale = trip.last_freshness == "LIVE" and unc1.freshness == "STALE"
        if raw_at_risk and just_went_stale and t_rem_min > 20.0 and not urgency_hit and not deadline_at_risk:
            new_state = "WATCH"
            suppression_reason = (
                f"Single-spike stale guard: signal dropped from LIVE to STALE ({unc1.staleness_min:.0f}m old) "
                f"with {t_rem_min:.0f}m remaining; holding in WATCH for 1 tick to prevent false alarm."
            )
        elif raw_at_risk:
            new_state = "AT_RISK"
            if deadline_at_risk:
                deadline_forced_alert = True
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

    # Decide alert emission with cooldown, Decision Deadline bypass, escalation, cancellation, and recovery rules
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
        and (now - _ensure_utc(trip.last_alert_at)).total_seconds() / 60.0 < settings.ALERT_COOLDOWN_MIN
    )

    if new_state in ("AT_RISK", "MISSED"):
        if not trip.was_alerted_at_risk:
            should_alert = True
            alert_type = "MISSED" if new_state == "MISSED" else "AT_RISK"
        elif telemetry.leg2_cancelled and trip.risk_state != "MISSED":
            should_alert = True
            alert_type = "MISSED"
        elif deadline.bypass_cooldown and not deadline.deadline_passed:
            # Point of no return will pass before next tick -> bypass cooldown and alert immediately
            should_alert = True
            alert_type = "ESCALATION"
            deadline_forced_alert = True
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
                settings.ALERT_COOLDOWN_MIN - (now - _ensure_utc(trip.last_alert_at)).total_seconds() / 60.0,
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

    # IRCTC Connecting Journey TDR 3-hour refund deadline + Stranded fallback guidance
    tdr_deadline_utc: Optional[datetime] = None
    stranded_risk = False
    fallback_advice: Optional[str] = None
    if new_state in ("AT_RISK", "MISSED"):
        tdr_deadline_utc = predicted_arr1 + timedelta(hours=3)
        if not next_services:
            stranded_risk = True
            fallback_advice = (
                f"STRANDED RISK: No direct backup trains left within 3h from {trip.leg1.interchange}. "
                f"File IRCTC Linked-PNR TDR within 3h of arrival ({tdr_deadline_utc.strftime('%H:%M UTC')}) for full refund, "
                f"and check station retiring room or intercity express bus corridor to {trip.leg2.destination}."
            )
        elif telemetry.leg2_cancelled:
            fallback_advice = (
                f"Leg 2 ({trip.leg2.train_id}) is CANCELLED. Automatic full refund applies; "
                f"switch immediately to Train {next_services[0].train_id} ({next_services[0].train_name}) on Plat {next_services[0].platform or 'TBD'}."
            )

    # Stay vs Switch expected-arrival comparison (Feature 4.2) — keep consistent with impossible_connection
    mc_for_svs = (
        replace(mc, make_probability_pct=0.0, miss_probability=1.0, status_color="RED", simulated_slacks=(-180.0,))
        if impossible_connection
        else mc
    )
    stay_vs_switch, recommended_action, recommended_action_reason = compare_stay_vs_switch(
        mc=mc_for_svs,
        leg2_scheduled_departure=leg2_sched_dep,
        leg2_delay_min=telemetry.leg2_reported_delay_min,
        leg2_cancelled=telemetry.leg2_cancelled or impossible_connection,
        next_services=next_services,
        plan_b=plan_b_obj,
        minutes_to_decide=None if impossible_connection else deadline.minutes_to_decide,
        risk_state=new_state,
    )

    # Human-readable explanation & step-by-step decision trace
    explanation = _build_explanation(
        leg1_id=trip.leg1.train_id,
        leg2_id=trip.leg2.train_id,
        unc1_delay=telemetry.leg1_reported_delay_min,
        leg2_delay=telemetry.leg2_reported_delay_min,
        leg2_cancelled=telemetry.leg2_cancelled,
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
        low_telemetry_confidence=low_telemetry_confidence,
        deadline_msg=deadline.message_en,
        impossible_connection=impossible_connection,
        live_enroute_next_day=live_enroute_next_day,
    )

    decision_trace = _build_decision_trace(
        transfer=transfer,
        mobility_profile=trip.mobility_profile,
        unc1_staleness=unc1.staleness_min,
        unc1_freshness=unc1.freshness,
        unc1_drift=unc1.drift_added_min,
        unc1_sigma=unc1.sigma_min,
        leg2_delay=telemetry.leg2_reported_delay_min,
        leg2_cancelled=telemetry.leg2_cancelled,
        expected_slack_min=expected_slack_min,
        total_sigma_min=total_sigma_min,
        p_miss=p_miss,
        cost_threshold_pmiss=cost_threshold_pmiss,
        is_last_train=is_last_train,
        new_state=new_state,
        should_alert=should_alert,
        alert_type=alert_type,
        suppression_reason=suppression_reason,
        low_telemetry_confidence=low_telemetry_confidence,
        deadline_forced_alert=deadline_forced_alert,
        deadline_msg=deadline.message_en,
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
        leg2_cancelled=telemetry.leg2_cancelled,
        visibility=telemetry.visibility,
        is_live_data=telemetry.is_live_data,
    )

    crit_esc = None
    if stranded_risk:
        crit_esc = execute_critical_escalation(
            trip_id=trip.trip_id,
            leg1_id=trip.leg1.train_id,
            leg2_id=trip.leg2.train_id,
            interchange=trip.leg1.interchange,
            destination=trip.leg2.destination,
            passenger_target=trip.notification.target,
            family_contact=trip.notification.family_contact,
            plan_b_summary=plan_b_obj.summary if plan_b_obj else None,
        )

    assessment = RiskAssessment(
        evaluated_at=now,
        tick=tick,
        risk_state=new_state,
        miss_probability=p_miss,
        cdf_miss_probability=cdf_p_miss,
        probability_source="MONTE_CARLO",
        expected_slack_min=expected_slack_min,
        total_sigma_min=total_sigma_min,
        should_alert=should_alert,
        alert_type=alert_type,
        suppression_reason=suppression_reason,
        explanation=explanation,
        decision_trace=decision_trace,
        stranded_risk=stranded_risk,
        low_telemetry_confidence=low_telemetry_confidence,
        leg2_cancelled=telemetry.leg2_cancelled,
        tdr_deadline_utc=tdr_deadline_utc,
        fallback_advice=fallback_advice,
        make_probability_pct=0.0 if impossible_connection else mc.make_probability_pct,
        ci_low_pct=0.0 if impossible_connection else mc.ci_low_pct,
        ci_high_pct=0.0 if impossible_connection else mc.ci_high_pct,
        status_color="RED" if impossible_connection else mc.status_color,
        delay_trend=mc.delay_trend,
        trend_slope_min=mc.trend_slope_min,
        adaptive_poll_interval_min=mc.adaptive_poll_interval_min,
        explainable_one_liner=(
            f"Impossible connection: Train {trip.leg1.train_id} will arrive on the NEXT DAY AFTER Train {trip.leg2.train_id} departs "
            f"(gap {raw_gap_min:+.0f}m) -> 0% chance to catch it today (RED)."
            if live_enroute_next_day
            else (
                f"Impossible connection: Train {trip.leg1.train_id} arrives AFTER Train {trip.leg2.train_id} departs "
                f"(gap {raw_gap_min:+.0f}m) -> 0% chance to make it (RED)."
                if impossible_connection
                else mc.explainable_one_liner
            )
        ),
        historical_data_label=mc.historical_data_label,
        historical_sample_count=mc.historical_sample_count,
        telemetry_is_live=telemetry.is_live_data,
        decision_deadline_time=None if impossible_connection else deadline.decision_deadline_time,
        minutes_to_decide=None if impossible_connection else deadline.minutes_to_decide,
        decision_deadline_message=None if impossible_connection else deadline.message_en,
        decision_deadline_message_hi=None if impossible_connection else deadline.message_hi,
        stay_vs_switch=stay_vs_switch,
        recommended_action=recommended_action,
        recommended_action_reason=recommended_action_reason,
        cost_threshold_pmiss=cost_threshold_pmiss,
        plan_b=plan_b_dict,
        critical_escalation=crit_esc,
        slack_histogram=mc.slack_histogram,
        telemetry=telemetry_summary,
        transfer=transfer,
        next_services=next_services,
    )
    return assessment, updated


def _build_decision_trace(
    *,
    transfer,
    mobility_profile: str,
    unc1_staleness: float,
    unc1_freshness: str,
    unc1_drift: float,
    unc1_sigma: float,
    leg2_delay: float,
    leg2_cancelled: bool,
    expected_slack_min: float,
    total_sigma_min: float,
    p_miss: float,
    cost_threshold_pmiss: float,
    is_last_train: bool,
    new_state: str,
    should_alert: bool,
    alert_type: Optional[str],
    suppression_reason: Optional[str],
    low_telemetry_confidence: bool,
    deadline_forced_alert: bool,
    deadline_msg: Optional[str],
) -> list[str]:
    extras = []
    if transfer.fog_crowding_min > 0:
        extras.append(f"+{transfer.fog_crowding_min:.1f}m fog/peak")
    if transfer.unknown_platform_penalty_min > 0:
        extras.append(f"+{transfer.unknown_platform_penalty_min:.1f}m TBD")
    if transfer.heavy_luggage_min > 0:
        extras.append(f"+{transfer.heavy_luggage_min:.1f}m luggage")
    if transfer.fob_outage_min > 0:
        extras.append(f"+{transfer.fob_outage_min:.1f}m FOB/lift outage")
    if transfer.coach_walk_min > 0:
        extras.append(f"+{transfer.coach_walk_min:.1f}m coach walk")
    extra_str = (" " + " ".join(extras)) if extras else ""

    t1 = (
        f"Transfer: Plat {transfer.from_platform or 'TBD'}→{transfer.to_platform or 'TBD'} "
        f"({transfer.base_min:.1f}m × {transfer.mobility_multiplier:.2f} {mobility_profile}{extra_str} = {transfer.total_mu_min:.1f}m, σ={transfer.sigma_min:.1f}m)"
    )
    leg2_note = " | Leg 2 CANCELLED" if leg2_cancelled else (f" | Leg 2 +{leg2_delay:.0f}m delay" if leg2_delay > 0 else "")
    t2 = (
        f"Telemetry: {unc1_freshness} ({unc1_staleness:.0f}m stale, +{unc1_drift:.1f}m fog drift, σ_arr={unc1_sigma:.1f}m){leg2_note}"
    )
    cost_note = f"cost-gate P>{int(round(cost_threshold_pmiss*100))}%" + (" [LAST TRAIN]" if is_last_train else "")
    if leg2_cancelled:
        t3 = "Joint Risk (Monte Carlo): Connecting train cancelled → P(miss)=100% (MISSED)"
    elif low_telemetry_confidence:
        t3 = f"Joint Risk (Monte Carlo): Prolonged GPS blackout ({unc1_staleness:.0f}m) near interchange → Conservative AT_RISK (P={int(round(p_miss*100))}%)"
    else:
        t3 = f"Joint Risk (Monte Carlo): Slack {expected_slack_min:+.1f}m / σ_total {total_sigma_min:.1f}m → P(miss)={int(round(p_miss*100))}% ({cost_note}, {new_state})"

    if should_alert and alert_type:
        dl_note = f" [DEADLINE BYPASS: {deadline_msg}]" if deadline_forced_alert and deadline_msg else ""
        t4 = f"Alert Gate: EMIT {alert_type} → EventBridge → SNS/WhatsApp{dl_note}"
    elif suppression_reason:
        t4 = f"Alert Gate: SUPPRESSED — {suppression_reason}"
    else:
        t4 = f"Alert Gate: SILENT ({new_state} — no alert needed)"

    return [t1, t2, t3, t4]


def _build_explanation(
    leg1_id: str,
    leg2_id: str,
    unc1_delay: float,
    leg2_delay: float,
    leg2_cancelled: bool,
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
    low_telemetry_confidence: bool,
    deadline_msg: Optional[str] = None,
    impossible_connection: bool = False,
    live_enroute_next_day: bool = False,
) -> str:
    if leg2_cancelled:
        return (
            f"Connecting train {leg2_id} has been CANCELLED in winter fog. "
            f"Immediate re-routing required (100% miss risk -> MISSED)."
        )
    if live_enroute_next_day:
        return (
            f"IMPOSSIBLE CONNECTION: Live status shows Leg 1 ({leg1_id}) is still running past today's scheduled arrival time. "
            f"Its real arrival is TOMORROW (+1 day), which is AFTER Leg 2 ({leg2_id}) departs today "
            f"(gap {slack_min:+.1f}m -> 0% chance, MISSED). You can only catch Leg 2 tomorrow."
        )
    if impossible_connection:
        return (
            f"IMPOSSIBLE CONNECTION: Leg 1 ({leg1_id}) is scheduled to arrive AFTER Leg 2 ({leg2_id}) departs "
            f"(gap {slack_min:+.1f}m -> MISSED). Check whether your connecting train is on the next day (+1)."
        )
    p_from = transfer_from or "TBD"
    p_to = transfer_to or "TBD"
    drift_txt = f" (+{drift_min:.1f}m fog drift)" if drift_min > 0.1 else ""
    leg2_txt = f" while Leg 2 ({leg2_id}) is also delayed +{leg2_delay:.0f}m" if leg2_delay > 0.5 else ""
    blackout_txt = " [LOW TELEMETRY CONFIDENCE: prolonged GPS blackout near interchange]" if low_telemetry_confidence else ""
    dl_txt = f" {deadline_msg}" if deadline_msg else ""
    base = (
        f"Leg 1 ({leg1_id}) is {unc1_delay:.0f}m late{drift_txt}{leg2_txt} with {freshness} telemetry "
        f"({staleness_min:.0f}m old). Platform {p_from} -> {p_to} transfer takes ~{transfer_mu:.1f}m, "
        f"leaving {slack_min:+.1f}m expected slack ({int(round(p_miss * 100))}% miss risk -> {state}).{blackout_txt}{dl_txt}"
    )
    if suppression_reason:
        return f"{base} {suppression_reason}"
    return base
