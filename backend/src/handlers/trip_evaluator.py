"""AWS Lambda: trip_evaluator — invoked every 1 minute by EventBridge or local adaptive scheduler."""
from __future__ import annotations

import json
import os
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Optional

SRC_DIR = str(Path(__file__).resolve().parent.parent)
if SRC_DIR not in sys.path:
    sys.path.insert(0, SRC_DIR)

from common.config import settings
from common.db import get_repository
from common.models import NextServiceOption, RiskAssessment, TripState
from engine.risk_engine import evaluate_trip
from feeds.live_rail_provider import LiveRailFeedProvider
from feeds.simulator import SimulatedFogFeedProvider
from feeds.timetable_service import find_backup_trains
from handlers.alert_dispatcher import dispatch_alert_detail


def build_eventbridge_detail(
    previous_state: str,
    updated_trip: TripState,
    assessment: RiskAssessment,
) -> dict[str, Any]:
    return {
        "trip_id": updated_trip.trip_id,
        "alert_type": assessment.alert_type or "AT_RISK",
        "idempotency_key": f"tick-{assessment.tick}-{assessment.alert_type}",
        "previous_state": previous_state,
        "new_state": assessment.risk_state,
        "evaluated_at": assessment.evaluated_at.isoformat(),
        "miss_probability": assessment.miss_probability,
        "make_probability_pct": assessment.make_probability_pct,
        "expected_slack_min": assessment.expected_slack_min,
        "transfer_min": assessment.transfer.total_mu_min,
        "staleness_min": assessment.telemetry.leg1_staleness_min,
        "freshness": assessment.telemetry.leg1_freshness,
        "explanation": assessment.explanation,
        "leg2_cancelled": assessment.leg2_cancelled,
        "stranded_risk": assessment.stranded_risk,
        "low_telemetry_confidence": assessment.low_telemetry_confidence,
        "tdr_deadline_utc": assessment.tdr_deadline_utc.isoformat() if assessment.tdr_deadline_utc else None,
        "fallback_advice": assessment.fallback_advice,
        "decision_deadline_time": assessment.decision_deadline_time.isoformat() if assessment.decision_deadline_time else None,
        "minutes_to_decide": assessment.minutes_to_decide,
        "decision_deadline_message": assessment.decision_deadline_message,
        "decision_deadline_message_hi": assessment.decision_deadline_message_hi,
        "stay_vs_switch": assessment.stay_vs_switch,
        "recommended_action": assessment.recommended_action,
        "recommended_action_reason": assessment.recommended_action_reason,
        "leg1": {
            "train_id": updated_trip.leg1.train_id,
            "interchange": updated_trip.leg1.interchange,
            "platform": assessment.transfer.from_platform,
        },
        "leg2": {
            "train_id": updated_trip.leg2.train_id,
            "destination": updated_trip.leg2.destination,
            "platform": assessment.transfer.to_platform,
        },
        "next_services": [svc.model_dump(mode="json") for svc in assessment.next_services],
        "notification": updated_trip.notification.model_dump(mode="json"),
    }


def emit_risk_changed_event(detail: dict[str, Any], repo=None) -> None:
    use_mock = os.getenv("MOCK_AWS", str(settings.MOCK_AWS)).lower() in ("1", "true", "yes")
    if use_mock:
        dispatch_alert_detail(detail, repo=repo)
        return

    import boto3

    eb = boto3.client("events")
    eb.put_events(
        Entries=[
            {
                "Source": "fogmode.evaluator",
                "DetailType": "ConnectionRiskChanged",
                "EventBusName": os.getenv("EVENT_BUS_NAME", settings.EVENT_BUS_NAME),
                "Detail": json.dumps(detail),
            }
        ]
    )

    # Trigger AWS Step Functions multi-tier escalation if stranded/last-train CRITICAL
    sfn_arn = os.getenv("ESCALATION_STATE_MACHINE_ARN", "").strip()
    if detail.get("stranded_risk") and sfn_arn:
        try:
            sfn = boto3.client("stepfunctions")
            sfn.start_execution(
                stateMachineArn=sfn_arn,
                input=json.dumps(detail),
            )
        except Exception:
            pass


def evaluate_single_trip(
    trip: TripState,
    tick: Optional[int] = None,
    repo=None,
    feed: Optional[SimulatedFogFeedProvider] = None,
) -> tuple[RiskAssessment, TripState]:
    """Run one evaluation tick for a trip, persist state, and emit EventBridge event if needed."""
    repo = repo or get_repository()
    if feed is None:
        use_live = trip.demo_scenario == "live_irctc" or trip.auto_monitor or os.getenv("FEED_PROVIDER", "").lower() == "live"
        feed = LiveRailFeedProvider(strict_honest=trip.auto_monitor) if use_live else SimulatedFogFeedProvider()
    target_tick = trip.demo_tick + 1 if tick is None else tick

    prev_state = trip.risk_state
    pkt, now = feed.get_telemetry(trip, target_tick)
    hist_samples = repo.get_history_samples(trip.leg1.train_id) if hasattr(repo, "get_history_samples") else None
    assessment, updated_trip = evaluate_trip(trip, pkt, now=now, tick=target_tick, historical_samples=hist_samples)

    # Propagate honest data_mode onto assessment & trip
    data_mode = pkt.data_mode if pkt.data_mode else ("LIVE_DATA" if pkt.is_live_data else "DEMO_SIMULATED")
    assessment.data_mode = data_mode
    assessment.data_mode_note = pkt.data_mode_note
    updated_trip.data_mode = data_mode
    updated_trip.data_mode_note = pkt.data_mode_note

    # In passenger live/timetable mode, prefer real timetable backups if available
    if trip.auto_monitor and trip.travel_date:
        try:
            expected_arr = trip.leg1.scheduled_arrival + timedelta(minutes=assessment.telemetry.leg1_projected_delay_min)
            b_res = find_backup_trains(
                from_station=trip.leg1.interchange,
                to_station=trip.leg2.destination,
                travel_date_str=trip.travel_date,
                after_utc=expected_arr,
                exclude_train_no=trip.leg2.train_id,
                limit=3,
            )
            real_backups = b_res.get("backups") or []
            if real_backups:
                assessment.next_services = [
                    NextServiceOption(
                        train_id=b["train_no"],
                        train_name=b["train_name"],
                        departure_time=datetime.fromisoformat(b["departure_utc"]),
                        arrival_time=datetime.fromisoformat(b["arrival_utc"]),
                        platform=None,
                        wait_minutes=int(b["wait_minutes"]),
                        confidence_pct=92 if b["wait_minutes"] >= 20 else 78,
                    )
                    for b in real_backups
                ]
        except Exception:
            pass

    repo.save_trip(updated_trip)
    repo.save_evaluation(updated_trip.trip_id, assessment)

    if assessment.should_alert and assessment.alert_type:
        detail = build_eventbridge_detail(prev_state, updated_trip, assessment)
        emit_risk_changed_event(detail, repo=repo)

    return assessment, updated_trip


def build_cloudwatch_emf_payload(
    *,
    evaluated: int,
    alerts_emitted: int,
    false_alarms_suppressed: int,
    deadline_bypasses: int,
    stranded_escalations: int,
    now_ms: int | None = None,
) -> dict[str, Any]:
    """Build Amazon CloudWatch Embedded Metric Format (EMF) payload for domain observability."""
    ts_ms = now_ms if now_ms is not None else int(datetime.now(timezone.utc).timestamp() * 1000)
    return {
        "_aws": {
            "Timestamp": ts_ms,
            "CloudWatchMetrics": [
                {
                    "Namespace": "FogMode",
                    "Dimensions": [["Service"]],
                    "Metrics": [
                        {"Name": "TripsEvaluated", "Unit": "Count"},
                        {"Name": "AlertsEmitted", "Unit": "Count"},
                        {"Name": "FalseAlarmsSuppressed", "Unit": "Count"},
                        {"Name": "DeadlineBypasses", "Unit": "Count"},
                        {"Name": "StrandedEscalations", "Unit": "Count"},
                    ],
                }
            ],
        },
        "Service": "trip_evaluator",
        "event": "EvaluatedTripsBatch",
        "evaluated_trips": evaluated,
        "alerts_emitted": alerts_emitted,
        "TripsEvaluated": evaluated,
        "AlertsEmitted": alerts_emitted,
        "FalseAlarmsSuppressed": false_alarms_suppressed,
        "DeadlineBypasses": deadline_bypasses,
        "StrandedEscalations": stranded_escalations,
    }


def lambda_handler(event: dict[str, Any], context: Any = None) -> dict[str, Any]:
    """AWS Lambda entrypoint triggered by EventBridge rate(1 minute) rule."""
    repo = get_repository()
    active_trips = repo.list_trips(active_only=True)
    evaluated = 0
    alerts_emitted = 0
    suppressed = 0
    deadline_bypasses = 0
    stranded_escalations = 0

    for trip in active_trips:
        # Let evaluate_single_trip pick LiveRailFeedProvider vs SimulatedFogFeedProvider per trip/env
        assessment, _ = evaluate_single_trip(trip, repo=repo, feed=None)
        evaluated += 1
        if assessment.should_alert:
            alerts_emitted += 1
        if assessment.suppression_reason:
            suppressed += 1
        if any("DEADLINE BYPASS" in line for line in (assessment.decision_trace or [])):
            deadline_bypasses += 1
        if assessment.stranded_risk:
            stranded_escalations += 1

    emf_payload = build_cloudwatch_emf_payload(
        evaluated=evaluated,
        alerts_emitted=alerts_emitted,
        false_alarms_suppressed=suppressed,
        deadline_bypasses=deadline_bypasses,
        stranded_escalations=stranded_escalations,
    )
    print(json.dumps(emf_payload))
    return {
        "evaluated_trips": evaluated,
        "alerts_emitted": alerts_emitted,
        "false_alarms_suppressed": suppressed,
        "deadline_bypasses": deadline_bypasses,
        "stranded_escalations": stranded_escalations,
    }
