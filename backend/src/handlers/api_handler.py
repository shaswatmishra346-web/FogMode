"""AWS Lambda: api_handler — HTTP API REST endpoints matching API_CONTRACT.md + Passenger App CRUD, Calibration & Metrics."""
from __future__ import annotations

import json
import os
import sys
import uuid
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

SRC_DIR = str(Path(__file__).resolve().parent.parent)
if SRC_DIR not in sys.path:
    sys.path.insert(0, SRC_DIR)

from common.config import settings
from common.db import get_repository
from common.models import (
    CreateTripRequest,
    CrowdReportRequest,
    FeedbackRequest,
    InjectOverrideRequest,
    TelemetryPacket,
    TickRequest,
    TripDetailResponse,
    TripState,
    TripSummary,
    UpdateTripRequest,
    WebhookTelemetryRequest,
)
from common.security import generate_trip_token
from engine.calibration import get_calibration_dashboard
from engine.risk_engine import evaluate_trip
from engine.transfer_time import load_stations_data
from engine.uncertainty import fuse_telemetry_sources
from feeds.simulator import SCENARIOS_META
from feeds.timetable_service import search_stations
from handlers.alert_dispatcher import format_alert_message
from handlers.trip_evaluator import build_eventbridge_detail, emit_risk_changed_event, evaluate_single_trip


CORS_HEADERS = {
    "Content-Type": "application/json",
    "Access-Control-Allow-Origin": "*",
    "Access-Control-Allow-Methods": "GET,POST,PATCH,DELETE,OPTIONS",
    "Access-Control-Allow-Headers": "Content-Type,Authorization",
}


def _json_response(status_code: int, payload: Any) -> dict[str, Any]:
    if hasattr(payload, "model_dump"):
        body = payload.model_dump_json()
    else:
        body = json.dumps(payload, default=str)
    return {"statusCode": status_code, "headers": CORS_HEADERS, "body": body}


def _resolve_trip(trip_id_or_token: str, repo) -> TripState | None:
    trip = repo.get_trip(trip_id_or_token)
    if trip:
        return trip
    if hasattr(repo, "get_trip_by_token"):
        return repo.get_trip_by_token(trip_id_or_token)
    return None


def get_stations_payload(q: str | None = None) -> dict[str, Any]:
    data = load_stations_data()
    matches = search_stations(q or "", limit=15)
    return {
        "stations": [
            {
                "code": s["code"],
                "name": s["name"],
                "platforms": s["platforms"],
                "default_unknown_platform_min": s["default_unknown_platform_min"],
                "sample_journeys": s["sample_journeys"],
            }
            for s in data["stations"]
        ],
        "matches": matches,
        "scenarios": SCENARIOS_META,
    }


def get_metrics_payload(repo=None) -> dict[str, Any]:
    """Return live hackathon judge telemetry: evaluations, alerts sent, false alarms suppressed, provider readiness."""
    repo = repo or get_repository()
    trips = repo.list_trips(active_only=False)
    total_evals = 0
    total_alerts = 0
    false_alarms_suppressed = 0
    real_trips = 0
    real_alerts = 0
    real_suppressed = 0

    for t in trips:
        evals = repo.get_evaluations(t.trip_id)
        alerts = repo.get_alerts(t.trip_id)
        ev_suppressed = sum(1 for e in evals if e.suppression_reason)
        total_evals += len(evals)
        total_alerts += len(alerts)
        false_alarms_suppressed += ev_suppressed
        if t.data_mode != "DEMO_SIMULATED":
            real_trips += 1
            real_alerts += len(alerts)
            real_suppressed += ev_suppressed

    twilio_ready = bool(os.getenv("TWILIO_ACCOUNT_SID") and os.getenv("TWILIO_AUTH_TOKEN"))
    use_mock = os.getenv("MOCK_AWS", str(settings.MOCK_AWS)).lower() in ("1", "true", "yes")
    return {
        "total_trips": len(trips),
        "total_evaluations": total_evals,
        "alerts_emitted": total_alerts,
        "false_alarms_suppressed": false_alarms_suppressed,
        "real_trips": real_trips,
        "real_alerts_emitted": real_alerts,
        "real_false_alarms_suppressed": real_suppressed,
        "twilio_configured": twilio_ready,
        "irctc_live_configured": bool(os.getenv("IRCTC_API_KEY") or os.getenv("RAPIDAPI_KEY") or os.getenv("RAIL_API_URL")),
        "aws_mode": "LOCAL_MOCK" if use_mock else "AWS_LIVE",
    }


def _build_trip_detail(trip_id: str, repo) -> TripDetailResponse | None:
    trip = _resolve_trip(trip_id, repo)
    if not trip:
        return None
    evals = repo.get_evaluations(trip.trip_id)
    alerts = repo.get_alerts(trip.trip_id)
    latest = evals[-1] if evals else None
    return TripDetailResponse(
        trip=trip,
        latest_assessment=latest,
        evaluations=evals,
        alerts=alerts,
    )


def create_trip_action(req: CreateTripRequest, repo=None) -> TripDetailResponse:
    repo = repo or get_repository()
    now = datetime.now(timezone.utc)
    trip_id = f"trp_{uuid.uuid4().hex[:6]}"
    token = generate_trip_token()
    trip = TripState(
        trip_id=trip_id,
        access_token=token,
        status="ACTIVE",
        mobility_profile=req.mobility_profile,
        heavy_luggage=req.heavy_luggage,
        fob_outage=req.fob_outage,
        coach_position=req.coach_position,
        green_threshold_pct=req.green_threshold_pct,
        yellow_threshold_pct=req.yellow_threshold_pct,
        decision_buffer_min=req.decision_buffer_min,
        cost_false_alarm=req.cost_false_alarm,
        cost_missed_connection=req.cost_missed_connection,
        learned_walk_multiplier=repo.get_user_walk_multiplier(req.notification.target) if hasattr(repo, "get_user_walk_multiplier") else 1.0,
        demo_scenario=req.demo_scenario,
        demo_tick=0,
        travel_date=req.travel_date,
        consent_given=req.consent_given,
        auto_monitor=req.auto_monitor,
        last_polled_at=now if req.auto_monitor else None,
        next_poll_at=(now + timedelta(minutes=5)) if req.auto_monitor else None,
        leg1=req.leg1,
        leg2=req.leg2,
        notification=req.notification,
        created_at=now,
        updated_at=now,
    )
    repo.save_trip(trip)
    evaluate_single_trip(trip, tick=0, repo=repo)
    return _build_trip_detail(trip_id, repo)  # type: ignore[return-value]


def update_trip_action(trip_id_or_token: str, req: UpdateTripRequest, repo=None) -> TripDetailResponse | None:
    """Update passenger trip settings (timings, platforms, alerts, mobility) and re-evaluate immediately."""
    repo = repo or get_repository()
    trip = _resolve_trip(trip_id_or_token, repo)
    if not trip:
        return None

    if req.mobility_profile is not None:
        trip.mobility_profile = req.mobility_profile
    if req.heavy_luggage is not None:
        trip.heavy_luggage = req.heavy_luggage
    if req.leg1_scheduled_arrival is not None:
        trip.leg1.scheduled_arrival = req.leg1_scheduled_arrival
    if req.leg2_scheduled_departure is not None:
        trip.leg2.scheduled_departure = req.leg2_scheduled_departure
    if req.leg1_platform is not None:
        trip.leg1.platform = req.leg1_platform or None
    if req.leg2_platform is not None:
        trip.leg2.platform = req.leg2_platform or None
    if req.notification_channel is not None:
        trip.notification.channel = req.notification_channel
    if req.notification_target is not None:
        trip.notification.target = req.notification_target
    if req.notification_email is not None:
        trip.notification.email = req.notification_email or None
    if req.notification_language is not None:
        trip.notification.language = req.notification_language
    if req.family_contact is not None:
        trip.notification.family_contact = req.family_contact or None

    trip.updated_at = datetime.now(timezone.utc)
    repo.save_trip(trip)
    evaluate_single_trip(trip, tick=trip.demo_tick + 1, repo=repo)
    return _build_trip_detail(trip.trip_id, repo)


def list_trips_action(repo=None) -> dict[str, Any]:
    repo = repo or get_repository()
    trips = repo.list_trips(active_only=False)
    summaries = [
        TripSummary(
            trip_id=t.trip_id,
            access_token=t.access_token,
            status=t.status,
            risk_state=t.risk_state,
            miss_probability=t.miss_probability,
            leg1_train_id=t.leg1.train_id,
            leg2_train_id=t.leg2.train_id,
            interchange=t.leg1.interchange,
            demo_scenario=t.demo_scenario,
            demo_tick=t.demo_tick,
            data_mode=t.data_mode,
            updated_at=t.updated_at,
        ).model_dump(mode="json")
        for t in trips
    ]
    return {"trips": summaries}


def get_trip_action(trip_id: str, repo=None) -> TripDetailResponse | None:
    repo = repo or get_repository()
    return _build_trip_detail(trip_id, repo)


def tick_trip_action(trip_id: str, steps: int = 1, repo=None) -> TripDetailResponse | None:
    repo = repo or get_repository()
    trip = _resolve_trip(trip_id, repo)
    if not trip:
        return None
    actual_id = trip.trip_id
    for _ in range(steps):
        trip = repo.get_trip(actual_id)
        if not trip or trip.status != "ACTIVE":
            break
        evaluate_single_trip(trip, tick=trip.demo_tick + 1, repo=repo)
    return _build_trip_detail(actual_id, repo)


def inject_override_action(trip_id: str, req: InjectOverrideRequest, repo=None) -> TripDetailResponse | None:
    repo = repo or get_repository()
    trip = _resolve_trip(trip_id, repo)
    if not trip:
        return None
    overrides = dict(trip.manual_overrides or {})
    data = req.model_dump(exclude_none=True)
    if "mobility_profile" in data:
        trip.mobility_profile = data.pop("mobility_profile")
    if "heavy_luggage" in data:
        trip.heavy_luggage = bool(data["heavy_luggage"])
    if "fob_outage" in data:
        trip.fob_outage = bool(data["fob_outage"])
    if "coach_position" in data:
        trip.coach_position = data["coach_position"]
    overrides.update(data)
    trip.manual_overrides = overrides
    repo.save_trip(trip)
    evaluate_single_trip(trip, tick=trip.demo_tick + 1, repo=repo)
    return _build_trip_detail(trip.trip_id, repo)


def preview_trip_alert_action(trip_id: str, language: str | None = None, repo=None) -> dict[str, Any] | None:
    """Render the exact English/Hinglish alert text for the trip's latest assessment without sending."""
    repo = repo or get_repository()
    trip = _resolve_trip(trip_id, repo)
    if not trip:
        return None
    evals = repo.get_evaluations(trip.trip_id)
    if not evals:
        return None
    latest = evals[-1]
    detail = build_eventbridge_detail(trip.risk_state, trip, latest)
    if language in ("en", "hi"):
        detail["notification"] = dict(detail.get("notification") or {})
        detail["notification"]["language"] = language
    subject, body = format_alert_message(detail)
    return {
        "trip_id": trip.trip_id,
        "language": detail["notification"].get("language", "en"),
        "subject": subject,
        "body": body,
        "miss_probability": latest.miss_probability,
        "make_probability_pct": latest.make_probability_pct,
        "recommended_action": latest.recommended_action,
    }


def ingest_webhook_telemetry_action(
    trip_id: str, req: WebhookTelemetryRequest, repo=None
) -> TripDetailResponse | None:
    """Ingest live single- or multi-source rail telemetry via webhook, fuse conflicting sources, and evaluate immediately."""
    repo = repo or get_repository()
    trip = _resolve_trip(trip_id, repo)
    if not trip:
        return None

    now = datetime.now(timezone.utc)
    if req.sources:
        fused = fuse_telemetry_sources(
            [s.model_dump() for s in req.sources],
            now=now,
        )
        delay1 = fused.reported_delay_min
        stale1 = fused.effective_staleness_min
        conf1 = fused.source_confidence
        disagreement = fused.disagreement_spread_min
    else:
        delay1 = float(req.leg1_delay_min if req.leg1_delay_min is not None else 0.0)
        stale1 = float(req.leg1_staleness_min)
        conf1 = "LOW" if stale1 > 10 else ("MEDIUM" if stale1 > 3 else "HIGH")
        disagreement = 0.0

    pkt = TelemetryPacket(
        leg1_reported_delay_min=delay1,
        leg1_last_updated_at=now - timedelta(minutes=stale1),
        leg1_source_confidence=conf1,
        leg1_delay_velocity_per_min=0.15 if req.visibility == "FOG" else 0.05,
        leg1_platform=req.leg1_platform or trip.leg1.platform,
        leg2_reported_delay_min=float(req.leg2_delay_min),
        leg2_last_updated_at=now - timedelta(minutes=1.0),
        leg2_source_confidence="HIGH",
        leg2_platform=req.leg2_platform or trip.leg2.platform,
        leg2_cancelled=req.leg2_cancelled,
        heavy_luggage=trip.heavy_luggage,
        fob_outage=trip.fob_outage,
        coach_position=trip.coach_position,
        source_disagreement_min=disagreement,
        visibility=req.visibility,
        is_live_data=True,
        data_mode="LIVE_DATA",
        data_mode_note="Live telemetry received via webhook.",
    )

    prev_state = trip.risk_state
    hist_samples = repo.get_history_samples(trip.leg1.train_id) if hasattr(repo, "get_history_samples") else None
    assessment, updated = evaluate_trip(trip, pkt, now=now, tick=trip.demo_tick + 1, historical_samples=hist_samples)
    assessment.data_mode = "LIVE_DATA"
    assessment.data_mode_note = pkt.data_mode_note
    updated.data_mode = "LIVE_DATA"
    updated.data_mode_note = pkt.data_mode_note
    repo.save_trip(updated)
    repo.save_evaluation(trip.trip_id, assessment)
    if assessment.should_alert and assessment.alert_type:
        detail = build_eventbridge_detail(prev_state, updated, assessment)
        emit_risk_changed_event(detail, repo=repo)
    return _build_trip_detail(trip.trip_id, repo)


def submit_feedback_action(trip_id: str, req: FeedbackRequest, repo=None) -> dict[str, Any] | None:
    """P2: Learn personal walking speed multiplier + store real calibration outcome from 'Did you make it?' feedback."""
    repo = repo or get_repository()
    trip = _resolve_trip(trip_id, repo)
    if not trip:
        return None
    evals = repo.get_evaluations(trip.trip_id)
    latest_mu = evals[-1].transfer.total_mu_min if evals else 7.0
    latest_make_prob = (evals[-1].make_probability_pct / 100.0) if evals else (1.0 - trip.miss_probability)
    old_mult = trip.learned_walk_multiplier

    if req.actual_transfer_min is not None and latest_mu > 0:
        observed_ratio = req.actual_transfer_min / latest_mu
        new_mult = round(0.7 * old_mult + 0.3 * observed_ratio, 3)
    else:
        delta = -0.06 if req.made_connection else 0.08
        new_mult = round(old_mult + delta, 3)

    if hasattr(repo, "update_user_walk_multiplier"):
        new_mult = repo.update_user_walk_multiplier(trip.notification.target, new_mult)
    if hasattr(repo, "save_calibration_record"):
        repo.save_calibration_record(trip.trip_id, latest_make_prob, req.made_connection)

    trip.learned_walk_multiplier = new_mult
    repo.save_trip(trip)
    return {
        "trip_id": trip.trip_id,
        "made_connection": req.made_connection,
        "previous_walk_multiplier": old_mult,
        "learned_walk_multiplier": new_mult,
        "calibration_recorded": True,
        "message": f"Personal walking profile updated ({old_mult:.2f}x -> {new_mult:.2f}x) and outcome logged for calibration.",
    }


def submit_crowd_report_action(trip_id: str, req: CrowdReportRequest, repo=None) -> TripDetailResponse | None:
    """P2: Fuse crowd-sourced delay reports from other passengers on the same train."""
    repo = repo or get_repository()
    trip = _resolve_trip(trip_id, repo)
    if not trip:
        return None

    now = datetime.now(timezone.utc)
    evals = repo.get_evaluations(trip.trip_id)
    prev_delay = evals[-1].telemetry.leg1_reported_delay_min if evals else 5.0
    prev_stale = evals[-1].telemetry.leg1_staleness_min if evals else 6.0

    crowd_conf = "HIGH" if req.reporter_count >= 5 else "MEDIUM"
    fused = fuse_telemetry_sources(
        [
            {"delay_min": prev_delay, "last_updated_at": now - timedelta(minutes=prev_stale), "confidence": "MEDIUM"},
            {"delay_min": req.reported_delay_min, "last_updated_at": now - timedelta(minutes=0.5), "confidence": crowd_conf},
        ],
        now=now,
    )

    report_entry = {
        "reported_at": now.isoformat(),
        "reporter_count": req.reporter_count,
        "reported_delay_min": req.reported_delay_min,
        "station_hint": req.station_hint,
        "fused_delay_min": fused.reported_delay_min,
    }
    trip.crowd_reports = (list(trip.crowd_reports) + [report_entry])[-10:]
    overrides = dict(trip.manual_overrides or {})
    overrides["leg1_delay_min"] = fused.reported_delay_min
    overrides["leg1_staleness_min"] = fused.effective_staleness_min
    trip.manual_overrides = overrides
    repo.save_trip(trip)

    evaluate_single_trip(trip, tick=trip.demo_tick + 1, repo=repo)
    return _build_trip_detail(trip.trip_id, repo)


def delete_trip_action(trip_id: str, repo=None) -> dict[str, Any] | None:
    repo = repo or get_repository()
    trip = _resolve_trip(trip_id, repo)
    if not trip:
        return None
    trip.status = "COMPLETED"
    trip.risk_state = "COMPLETED"
    trip.next_poll_at = None
    repo.save_trip(trip)
    return {"trip_id": trip.trip_id, "status": "COMPLETED"}


def lambda_handler(event: dict[str, Any], context: Any = None) -> dict[str, Any]:
    """AWS Lambda HTTP API v2.0 entrypoint."""
    http = event.get("requestContext", {}).get("http", {})
    method = http.get("method") or event.get("httpMethod", "GET")
    path = http.get("path") or event.get("rawPath") or event.get("path", "/")
    if path.startswith("/api/"):
        path = path[4:]

    if method == "OPTIONS":
        return _json_response(200, {"ok": True})

    raw_body = event.get("body") or "{}"
    try:
        body_dict = json.loads(raw_body) if isinstance(raw_body, str) else raw_body
    except json.JSONDecodeError:
        return _json_response(400, {"error": "Invalid JSON body"})

    try:
        if method == "GET" and path.rstrip("/") == "/health":
            use_mock = os.getenv("MOCK_AWS", str(settings.MOCK_AWS)).lower() in ("1", "true", "yes")
            return _json_response(
                200,
                {
                    "status": "ok",
                    "aws_mode": "LOCAL_MOCK" if use_mock else "AWS_LIVE",
                    "live_api_configured": bool(
                        os.getenv("IRCTC_API_KEY") or os.getenv("RAPIDAPI_KEY") or os.getenv("RAIL_API_URL")
                    ),
                    "bedrock_enabled": os.getenv("USE_BEDROCK", "false").lower() in ("1", "true", "yes"),
                },
            )

        if method == "GET" and path.rstrip("/") == "/stations":
            qs = event.get("queryStringParameters") or {}
            return _json_response(200, get_stations_payload(q=qs.get("q")))

        if method == "GET" and path.rstrip("/") == "/metrics":
            return _json_response(200, get_metrics_payload())

        if method == "GET" and path.rstrip("/") == "/backtest":
            from engine.backtest import run_historical_backtest

            return _json_response(200, run_historical_backtest())

        if method == "GET" and path.rstrip("/") == "/benchmark":
            from engine.benchmark import run_judge_benchmark

            return _json_response(200, run_judge_benchmark())

        if method == "GET" and path.rstrip("/") == "/calibration":
            return _json_response(200, get_calibration_dashboard(repo=get_repository()))

        if method == "GET" and path.rstrip("/") == "/trips":
            return _json_response(200, list_trips_action())

        if method == "POST" and path.rstrip("/") == "/trips":
            req = CreateTripRequest.model_validate(body_dict)
            return _json_response(201, create_trip_action(req))

        parts = [p for p in path.strip("/").split("/") if p]
        if len(parts) >= 2 and parts[0] == "trips":
            trip_id = parts[1]
            if len(parts) == 2 and method == "GET":
                detail = get_trip_action(trip_id)
                return _json_response(200, detail) if detail else _json_response(404, {"error": "Trip not found"})
            if len(parts) == 2 and method == "PATCH":
                upd_req = UpdateTripRequest.model_validate(body_dict or {})
                detail = update_trip_action(trip_id, upd_req)
                return _json_response(200, detail) if detail else _json_response(404, {"error": "Trip not found"})
            if len(parts) == 2 and method == "DELETE":
                res = delete_trip_action(trip_id)
                return _json_response(200, res) if res else _json_response(404, {"error": "Trip not found"})
            if len(parts) == 3 and parts[2] == "tick" and method == "POST":
                tick_req = TickRequest.model_validate(body_dict or {})
                detail = tick_trip_action(trip_id, steps=tick_req.steps)
                return _json_response(200, detail) if detail else _json_response(404, {"error": "Trip not found"})
            if len(parts) == 3 and parts[2] == "telemetry" and method == "POST":
                wh_req = WebhookTelemetryRequest.model_validate(body_dict or {})
                detail = ingest_webhook_telemetry_action(trip_id, wh_req)
                return _json_response(200, detail) if detail else _json_response(404, {"error": "Trip not found"})
            if len(parts) == 3 and parts[2] == "feedback" and method == "POST":
                fb_req = FeedbackRequest.model_validate(body_dict or {})
                res = submit_feedback_action(trip_id, fb_req)
                return _json_response(200, res) if res else _json_response(404, {"error": "Trip not found"})
            if len(parts) == 3 and parts[2] == "crowd-report" and method == "POST":
                cr_req = CrowdReportRequest.model_validate(body_dict or {})
                detail = submit_crowd_report_action(trip_id, cr_req)
                return _json_response(200, detail) if detail else _json_response(404, {"error": "Trip not found"})
            if len(parts) == 3 and parts[2] == "alert-preview" and method == "POST":
                lang = (body_dict or {}).get("language")
                res = preview_trip_alert_action(trip_id, language=lang)
                return _json_response(200, res) if res else _json_response(404, {"error": "Trip not found"})
            if len(parts) == 3 and parts[2] == "inject" and method == "POST":
                inj_req = InjectOverrideRequest.model_validate(body_dict or {})
                detail = inject_override_action(trip_id, inj_req)
                return _json_response(200, detail) if detail else _json_response(404, {"error": "Trip not found"})

        return _json_response(404, {"error": f"Route not found: {method} {path}"})
    except Exception as exc:
        return _json_response(400, {"error": str(exc)})
