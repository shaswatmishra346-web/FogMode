"""AWS Lambda: trip_evaluator — invoked every 1 minute by EventBridge to evaluate active trips."""
from __future__ import annotations

import json
import os
import sys
from pathlib import Path
from typing import Any, Optional

SRC_DIR = str(Path(__file__).resolve().parent.parent)
if SRC_DIR not in sys.path:
    sys.path.insert(0, SRC_DIR)

from common.config import settings
from common.db import get_repository
from common.models import RiskAssessment, TripState
from engine.risk_engine import evaluate_trip
from feeds.simulator import SimulatedFogFeedProvider
from handlers.alert_dispatcher import dispatch_alert_detail


def build_eventbridge_detail(
    previous_state: str,
    updated_trip: TripState,
    assessment: RiskAssessment,
) -> dict[str, Any]:
    return {
        "trip_id": updated_trip.trip_id,
        "alert_type": assessment.alert_type,
        "previous_state": previous_state,
        "new_state": assessment.risk_state,
        "evaluated_at": assessment.evaluated_at.isoformat(),
        "miss_probability": assessment.miss_probability,
        "expected_slack_min": assessment.expected_slack_min,
        "transfer_min": assessment.transfer.total_mu_min,
        "staleness_min": assessment.telemetry.leg1_staleness_min,
        "freshness": assessment.telemetry.leg1_freshness,
        "explanation": assessment.explanation,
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


def evaluate_single_trip(
    trip: TripState,
    tick: Optional[int] = None,
    repo=None,
    feed: Optional[SimulatedFogFeedProvider] = None,
) -> tuple[RiskAssessment, TripState]:
    """Run one evaluation tick for a trip, persist state, and emit EventBridge event if needed."""
    repo = repo or get_repository()
    feed = feed or SimulatedFogFeedProvider()
    target_tick = trip.demo_tick + 1 if tick is None else tick

    prev_state = trip.risk_state
    pkt, now = feed.get_telemetry(trip, target_tick)
    assessment, updated_trip = evaluate_trip(trip, pkt, now=now, tick=target_tick)

    repo.save_trip(updated_trip)
    repo.save_evaluation(updated_trip.trip_id, assessment)

    if assessment.should_alert and assessment.alert_type:
        detail = build_eventbridge_detail(prev_state, updated_trip, assessment)
        emit_risk_changed_event(detail, repo=repo)

    return assessment, updated_trip


def lambda_handler(event: dict[str, Any], context: Any = None) -> dict[str, Any]:
    """AWS Lambda entrypoint triggered by EventBridge rate(1 minute) rule."""
    repo = get_repository()
    feed = SimulatedFogFeedProvider()
    active_trips = repo.list_trips(active_only=True)
    evaluated = 0
    alerts_emitted = 0

    for trip in active_trips:
        assessment, _ = evaluate_single_trip(trip, repo=repo, feed=feed)
        evaluated += 1
        if assessment.should_alert:
            alerts_emitted += 1

    return {"evaluated_trips": evaluated, "alerts_emitted": alerts_emitted}
