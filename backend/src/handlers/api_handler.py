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
from handlers.alert_dispatcher import dispatch_alert_detail, format_alert_message, subscribe_to_sns_topic
from handlers.history_collector import collect_live_history_samples
from handlers.trip_evaluator import build_eventbridge_detail, emit_risk_changed_event, evaluate_single_trip
from feeds.live_rail_provider import LiveRailFeedProvider, fetch_live_train_status
from feeds.timetable_service import (
    IST,
    fetch_cancelled_trains,
    fetch_live_station_board,
    find_backup_trains,
    get_train_schedule,
    lookup_trains,
)
from feeds.weather_service import get_station_fog_weather


def _find_static_file(filename: str) -> Path | None:
    """Locate static HTML files both inside Lambda (backend/src/static) and local repo (backend/static)."""
    src_path = Path(SRC_DIR)
    for candidate in (src_path / "static" / filename, src_path.parent / "static" / filename):
        if candidate.exists():
            return candidate
    return None


def _html_response(status_code: int, html: str) -> dict[str, Any]:
    return {
        "statusCode": status_code,
        "headers": {
            "Content-Type": "text/html; charset=utf-8",
            "Cache-Control": "no-cache",
        },
        "body": html,
    }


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
    raw_path = http.get("path") or event.get("rawPath") or event.get("path", "/")
    path = raw_path
    if path.startswith("/api/"):
        path = path[4:]

    if method == "OPTIONS":
        return _json_response(200, {"ok": True})

    if method == "GET" and raw_path == "/logo.png":
        logo_file = _find_static_file("logo.png")
        if logo_file:
            import base64

            return {
                "statusCode": 200,
                "headers": {"Content-Type": "image/png", "Cache-Control": "public, max-age=86400"},
                "body": base64.b64encode(logo_file.read_bytes()).decode("ascii"),
                "isBase64Encoded": True,
            }

    if method == "GET" and raw_path == "/favicon.ico":
        logo_file = _find_static_file("logo.png")
        if logo_file:
            import base64

            return {
                "statusCode": 200,
                "headers": {"Content-Type": "image/png", "Cache-Control": "public, max-age=86400"},
                "body": base64.b64encode(logo_file.read_bytes()).decode("ascii"),
                "isBase64Encoded": True,
            }
        svg = (
            '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 32 32">'
            '<rect width="32" height="32" rx="8" fill="#0B2D52"/>'
            '<rect x="7" y="6" width="18" height="17" rx="3" fill="none" stroke="#fff" stroke-width="2.2"/>'
            '<path d="M7 14h18M16 6v8M11 24l-2 3M21 24l2 3" stroke="#fff" stroke-width="2.2" stroke-linecap="round"/>'
            '</svg>'
        )
        return {"statusCode": 200, "headers": {"Content-Type": "image/svg+xml"}, "body": svg}

    # Serve full Passenger App & Judge Diagnostics UI directly from AWS API Gateway + Lambda
    if method == "GET" and not raw_path.startswith("/api/"):
        clean_raw = raw_path.rstrip("/") or "/"
        if clean_raw == "/" or (clean_raw.startswith("/trip/") and len(clean_raw.split("/")) == 3):
            html_file = _find_static_file("index.html")
            if html_file:
                return _html_response(200, html_file.read_text(encoding="utf-8"))
        if clean_raw == "/advanced":
            html_file = _find_static_file("advanced.html") or _find_static_file("index.html")
            if html_file:
                return _html_response(200, html_file.read_text(encoding="utf-8"))

    raw_body = event.get("body") or "{}"
    try:
        body_dict = json.loads(raw_body) if isinstance(raw_body, str) else raw_body
    except json.JSONDecodeError:
        return _json_response(400, {"error": "Invalid JSON body"})

    try:
        if method == "GET" and path.rstrip("/") == "/health":
            use_mock = os.getenv("MOCK_AWS", str(settings.MOCK_AWS)).lower() in ("1", "true", "yes")
            use_sns = os.getenv("USE_SNS", "false").lower() in ("1", "true", "yes")
            sns_arn = os.getenv("SNS_TOPIC_ARN", settings.SNS_TOPIC_ARN).strip()
            return _json_response(
                200,
                {
                    "status": "ok",
                    "aws_mode": "LOCAL_MOCK" if use_mock else "AWS_LIVE",
                    "live_api_configured": bool(
                        os.getenv("IRCTC_API_KEY") or os.getenv("RAPIDAPI_KEY") or os.getenv("RAIL_API_URL")
                    ),
                    "sns_configured": bool(sns_arn) and (not use_mock or use_sns),
                    "twilio_configured": bool(os.getenv("TWILIO_ACCOUNT_SID") and os.getenv("TWILIO_AUTH_TOKEN")),
                    "bedrock_enabled": os.getenv("USE_BEDROCK", "false").lower() in ("1", "true", "yes"),
                },
            )

        if method == "GET" and path.rstrip("/") == "/stations":
            qs = event.get("queryStringParameters") or {}
            return _json_response(200, get_stations_payload(q=qs.get("q")))

        if method == "GET" and path.rstrip("/") == "/weather/fog":
            qs = event.get("queryStringParameters") or {}
            return _json_response(200, get_station_fog_weather(qs.get("station", "CNB")))

        if method == "GET" and path.rstrip("/") == "/trains/cancelled":
            qs = event.get("queryStringParameters") or {}
            try:
                lim = max(1, min(150, int(qs.get("limit", 50))))
            except (TypeError, ValueError):
                lim = 50
            return _json_response(200, fetch_cancelled_trains(query=qs.get("q"), limit=lim))

        if method == "GET" and path.rstrip("/") == "/trains/lookup":
            qs = event.get("queryStringParameters") or {}
            q = qs.get("q", "")
            return _json_response(200, {"query": q, "trains": lookup_trains(q, limit=10)})

        if method == "GET" and path.rstrip("/") == "/backups":
            qs = event.get("queryStringParameters") or {}
            from_st = qs.get("from", "")
            to_st = qs.get("to", "")
            travel_date = qs.get("date") or datetime.now(IST).strftime("%Y-%m-%d")
            after_raw = qs.get("after")
            exclude = qs.get("exclude")
            after_dt = datetime.now(timezone.utc)
            if after_raw:
                if "T" in after_raw:
                    after_dt = datetime.fromisoformat(after_raw.replace("Z", "+00:00"))
                elif ":" in after_raw:
                    from feeds.timetable_service import ist_hhmm_to_utc

                    after_dt = ist_hhmm_to_utc(travel_date, after_raw)
            return _json_response(
                200,
                find_backup_trains(from_st, to_st, travel_date, after_dt, exclude_train_no=exclude),
            )

        if method == "POST" and path.rstrip("/") == "/history/collect":
            return _json_response(200, collect_live_history_samples(repo=get_repository()))

        if method == "POST" and path.rstrip("/") == "/alerts/sns/subscribe":
            from common.security import validate_email, validate_phone

            b = body_dict or {}
            ch = str(b.get("channel", "email")).lower()
            target = str(b.get("target", "")).strip()
            if ch == "email":
                ok, norm = validate_email(target)
            elif ch == "sms":
                ok, norm = validate_phone(target)
            else:
                return _json_response(422, {"error": "channel must be 'email' or 'sms'."})
            if not ok:
                return _json_response(422, {"error": norm})
            return _json_response(200, subscribe_to_sns_topic(ch, norm))

        if method == "POST" and path.rstrip("/") == "/alerts/test":
            now = datetime.now(timezone.utc)
            b = body_dict or {}
            channel = str(b.get("channel", "email"))
            twilio_ready = bool(os.getenv("TWILIO_ACCOUNT_SID") and os.getenv("TWILIO_AUTH_TOKEN"))
            if channel == "whatsapp" and twilio_ready and not (b.get("api_key") or os.getenv("CALLMEBOT_API_KEY")):
                channel = "twilio_whatsapp"
            elif channel == "sms" and twilio_ready:
                channel = "twilio_sms"
            detail = {
                "trip_id": "test",
                "alert_type": "AT_RISK",
                "evaluated_at": now.isoformat(),
                "miss_probability": 0.72,
                "expected_slack_min": -3.5,
                "transfer_min": 7.0,
                "staleness_min": 2.0,
                "freshness": "LIVE",
                "decision_deadline_message": "Test alert: your connection alert channel is working.",
                "decision_deadline_message_hi": "टेस्ट अलर्ट: आपका कनेक्शन अलर्ट चैनल काम कर रहा है।",
                "recommended_action": "STAY",
                "explanation": f"Test alert for Train {b.get('leg1_train_id', '12180')} -> Train {b.get('leg2_train_id', '12380')}.",
                "leg1": {"train_id": b.get("leg1_train_id", "12180"), "interchange": b.get("interchange", "CNB"), "platform": None},
                "leg2": {"train_id": b.get("leg2_train_id", "12380"), "destination": b.get("destination", "LKO"), "platform": None},
                "next_services": [],
                "notification": {
                    "channel": channel,
                    "target": b.get("target", ""),
                    "api_key": b.get("api_key"),
                    "language": b.get("language", "en"),
                },
            }
            record = dispatch_alert_detail(detail)
            sent_real = record.delivery_status in (
                "WHATSAPP_DELIVERED",
                "TWILIO_DELIVERED",
                "TWILIO_TEMPLATE_DELIVERED",
                "AWS_SNS_DELIVERED",
                "SMTP_EMAIL_DELIVERED",
            )
            return _json_response(
                200,
                {
                    "sent": sent_real,
                    "delivery_status": record.delivery_status,
                    "channel": record.channel,
                    "reason": (
                        f"Delivered via {record.channel} ({record.delivery_status})."
                        if sent_real
                        else f"Alert delivery not active for {record.channel} ({record.delivery_status}). Confirm SNS email subscription or configure Twilio/SMTP env vars."
                    ),
                    "subject": record.subject,
                    "body": record.body,
                    "alert_id": record.alert_id,
                },
            )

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
        if len(parts) == 3 and parts[0] == "live" and parts[1] == "station" and method == "GET":
            qs = event.get("queryStringParameters") or {}
            try:
                hrs = max(1, min(8, int(qs.get("hours", 2))))
            except (TypeError, ValueError):
                hrs = 2
            return _json_response(200, fetch_live_station_board(parts[2], hours=hrs, to_station=qs.get("to")))

        if len(parts) == 3 and parts[0] == "trains" and parts[2] == "schedule" and method == "GET":
            qs = event.get("queryStringParameters") or {}
            travel_date = qs.get("date") or datetime.now(IST).strftime("%Y-%m-%d")
            return _json_response(
                200,
                get_train_schedule(parts[1], travel_date, from_station=qs.get("from"), to_station=qs.get("to")),
            )

        if len(parts) == 3 and parts[0] == "irctc" and parts[1] == "live" and method == "GET":
            qs = event.get("queryStringParameters") or {}
            if not LiveRailFeedProvider.is_configured():
                return _json_response(
                    200,
                    {"configured": False, "mode": "TIMETABLE_ONLY", "message": "No live railway API key configured."},
                )
            snap = fetch_live_train_status(parts[2], travel_date=qs.get("date"))
            if snap:
                return _json_response(200, {"configured": True, "mode": "LIVE_DATA", "data": snap})
            return _json_response(
                200,
                {"configured": True, "mode": "TIMETABLE_ONLY", "message": "Live running status temporarily unavailable."},
            )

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
            if len(parts) == 3 and parts[2] == "send-whatsapp" and method == "POST":
                from common.security import validate_phone

                b = body_dict or {}
                ok, norm_phone = validate_phone(str(b.get("phone") or ""))
                if not ok:
                    return _json_response(422, {"error": norm_phone})
                detail_obj = get_trip_action(trip_id)
                if not detail_obj or not detail_obj.latest_assessment:
                    return _json_response(404, {"error": "Trip or assessment not found"})
                latest = detail_obj.latest_assessment
                alert_type = "RECOVERY" if latest.risk_state == "SAFE" else ("MISSED" if latest.risk_state == "MISSED" else "AT_RISK")
                eb_detail = build_eventbridge_detail(alert_type, detail_obj.trip, latest)
                twilio_ready = bool(os.getenv("TWILIO_ACCOUNT_SID") and os.getenv("TWILIO_AUTH_TOKEN"))
                eb_detail["notification"] = {
                    "channel": "twilio_whatsapp" if twilio_ready else "whatsapp",
                    "target": norm_phone,
                    "language": b.get("language") if b.get("language") in ("en", "hi") else (detail_obj.trip.notification.language or "en"),
                }
                eb_detail.pop("idempotency_key", None)
                rec = dispatch_alert_detail(eb_detail)
                sent_real = rec.delivery_status in ("WHATSAPP_DELIVERED", "TWILIO_DELIVERED", "TWILIO_TEMPLATE_DELIVERED")
                return _json_response(
                    200,
                    {
                        "sent": sent_real,
                        "delivery_status": rec.delivery_status,
                        "channel": rec.channel,
                        "subject": rec.subject,
                        "body": rec.body,
                        "alert_id": rec.alert_id,
                    },
                )
            if len(parts) == 3 and parts[2] == "inject" and method == "POST":
                inj_req = InjectOverrideRequest.model_validate(body_dict or {})
                detail = inject_override_action(trip_id, inj_req)
                return _json_response(200, detail) if detail else _json_response(404, {"error": "Trip not found"})

        return _json_response(404, {"error": f"Route not found: {method} {path}"})
    except Exception as exc:
        return _json_response(400, {"error": str(exc)})
