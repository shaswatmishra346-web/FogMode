"""Single-server FastAPI app serving Passenger UI (/ , /trip/{token}), Advanced View (/advanced), REST API, SQLite persistence & Background Adaptive Scheduler."""
from __future__ import annotations

import asyncio
import logging
import os
import sys
from contextlib import asynccontextmanager
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Optional

BACKEND_DIR = Path(__file__).resolve().parent
PROJECT_ROOT = BACKEND_DIR.parent
SRC_DIR = BACKEND_DIR / "src"
STATIC_DIR = BACKEND_DIR / "static"

if str(SRC_DIR) not in sys.path:
    sys.path.insert(0, str(SRC_DIR))


def _load_dotenv_file() -> None:
    """Load key=value pairs from project-root .env without external dependencies (never overwrites existing env)."""
    for env_path in (PROJECT_ROOT / ".env", BACKEND_DIR / ".env"):
        if not env_path.exists():
            continue
        for raw_line in env_path.read_text(encoding="utf-8").splitlines():
            line = raw_line.strip()
            if not line or line.startswith("#") or "=" not in line:
                continue
            k, _, v = line.partition("=")
            k = k.strip()
            v = v.strip().strip('"').strip("'")
            if k and k not in os.environ:
                os.environ[k] = v


_load_dotenv_file()
os.environ.setdefault("MOCK_AWS", "true")
os.environ.setdefault("USE_SQLITE", "true")

from fastapi import FastAPI, HTTPException, Query, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, Response
from pydantic import BaseModel

from common.db import get_repository
from common.models import (
    CreateTripRequest,
    CrowdReportRequest,
    FeedbackRequest,
    InjectOverrideRequest,
    TestAlertRequest,
    TickRequest,
    UpdateTripRequest,
    WebhookTelemetryRequest,
)
from common.security import mask_contact, rate_limiter, validate_email, validate_phone
from engine.backtest import run_historical_backtest
from engine.benchmark import run_judge_benchmark
from engine.calibration import get_calibration_dashboard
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
from handlers.alert_dispatcher import dispatch_alert_detail, subscribe_to_sns_topic
from handlers.api_handler import (
    create_trip_action,
    delete_trip_action,
    get_metrics_payload,
    get_stations_payload,
    get_trip_action,
    ingest_webhook_telemetry_action,
    inject_override_action,
    list_trips_action,
    preview_trip_alert_action,
    submit_crowd_report_action,
    submit_feedback_action,
    tick_trip_action,
    update_trip_action,
)
from handlers.history_collector import collect_live_history_samples
from handlers.scheduler import scheduler_loop

logger = logging.getLogger("fogmode.server")


@asynccontextmanager
async def lifespan(_app: FastAPI):
    stop_event = asyncio.Event()
    disable_sched = os.getenv("DISABLE_BACKGROUND_SCHEDULER", "false").lower() in ("1", "true", "yes")
    task = None
    if not disable_sched:
        task = asyncio.create_task(scheduler_loop(stop_event, interval_seconds=30.0))
    try:
        yield
    finally:
        stop_event.set()
        if task:
            try:
                await asyncio.wait_for(task, timeout=3.0)
            except Exception:
                task.cancel()


app = FastAPI(
    title="Fog Mode — Connecting Train Monitor",
    version="3.0.0",
    description="Proactive Indian Railways connecting-train monitor with automatic adaptive polling and bilingual alerts.",
    lifespan=lifespan,
)

app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)


class AlertPreviewRequest(BaseModel):
    language: Optional[str] = None


class LiveApiConfigRequest(BaseModel):
    irctc_api_key: Optional[str] = None
    irctc_live_path: Optional[str] = None
    feed_provider: Optional[str] = None


class SendTripWhatsAppRequest(BaseModel):
    phone: str
    language: Optional[str] = None


def _check_rate_limit(request: Request, bucket: str, max_requests: int = 30, window_sec: float = 60.0) -> None:
    ip = request.client.host if request.client else "unknown"
    allowed, retry_after = rate_limiter.allow(f"{ip}:{bucket}", max_requests=max_requests, window_seconds=window_sec)
    if not allowed:
        raise HTTPException(
            status_code=429,
            detail=f"Too many requests. Please try again in {retry_after} seconds.",
        )


def _validate_trip_notification(channel: str, target: str, email: Optional[str], family: Optional[str]) -> None:
    if channel in ("whatsapp", "sms", "twilio_whatsapp", "twilio_sms"):
        if target and target != "commuter@example.com":
            ok, msg = validate_phone(target)
            if not ok:
                raise HTTPException(status_code=422, detail=msg)
    elif channel == "email" and target:
        ok, msg = validate_email(target)
        if not ok:
            raise HTTPException(status_code=422, detail=msg)
    if email:
        ok, msg = validate_email(email)
        if not ok:
            raise HTTPException(status_code=422, detail=msg)
    if family:
        ok, msg = validate_phone(family)
        if not ok:
            raise HTTPException(status_code=422, detail=f"Family phone: {msg}")


class SnsSubscribeRequest(BaseModel):
    channel: str = "email"
    target: str


@app.post("/alerts/sns/subscribe")
@app.post("/api/alerts/sns/subscribe")
def sns_subscribe(req: SnsSubscribeRequest, request: Request):
    """Subscribe an Email or E.164 phone number to FogModeAlertsTopic (AWS SNS)."""
    _check_rate_limit(request, "sns_subscribe", max_requests=10, window_sec=60.0)
    ch = (req.channel or "email").strip().lower()
    if ch == "email":
        ok, norm = validate_email(req.target)
    elif ch == "sms":
        ok, norm = validate_phone(req.target)
    else:
        raise HTTPException(status_code=422, detail="channel must be 'email' or 'sms'.")
    if not ok:
        raise HTTPException(status_code=422, detail=norm)
    res = subscribe_to_sns_topic(ch, norm)
    logger.info("SNS subscribe requested (%s -> %s): %s", ch, mask_contact(norm), res.get("status"))
    return res


@app.get("/health")
def health():
    use_mock = os.getenv("MOCK_AWS", "true").lower() in ("1", "true", "yes")
    use_sns = os.getenv("USE_SNS", "false").lower() in ("1", "true", "yes")
    sns_arn = os.getenv("SNS_TOPIC_ARN", "").strip()
    return {
        "status": "ok",
        "mock_aws": os.getenv("MOCK_AWS", "true"),
        "storage": "sqlite" if os.getenv("USE_SQLITE", "true").lower() in ("1", "true", "yes") else "memory",
        "live_api_configured": LiveRailFeedProvider.is_configured(),
        "sns_configured": bool(sns_arn) and (not use_mock or use_sns),
        "twilio_configured": bool(os.getenv("TWILIO_ACCOUNT_SID") and os.getenv("TWILIO_AUTH_TOKEN")),
        "smtp_configured": bool(os.getenv("SMTP_HOST") and os.getenv("SMTP_USER") and os.getenv("SMTP_PASS")),
    }


@app.get("/metrics")
@app.get("/api/metrics")
def metrics():
    return get_metrics_payload()


@app.get("/backtest")
@app.get("/api/backtest")
def backtest():
    return run_historical_backtest()


@app.get("/benchmark")
@app.get("/api/benchmark")
def benchmark():
    return run_judge_benchmark()


@app.get("/calibration")
@app.get("/api/calibration")
def calibration():
    return get_calibration_dashboard(repo=get_repository())


@app.post("/history/collect")
@app.post("/api/history/collect")
def history_collect():
    return collect_live_history_samples(repo=get_repository())


@app.post("/config/live-api")
@app.post("/api/config/live-api")
def configure_live_api(req: LiveApiConfigRequest, request: Request):
    """Local-only helper so the /advanced judge demo can test an IRCTC API key in-memory without editing .env."""
    host = request.client.host if request.client else ""
    is_local = host in ("127.0.0.1", "::1", "localhost", "testclient")
    is_mock = os.getenv("MOCK_AWS", "true").lower() in ("1", "true", "yes")
    if not (is_local and is_mock):
        raise HTTPException(
            status_code=403,
            detail="Live API keys can only be set via server environment variables in deployed mode.",
        )
    if req.irctc_api_key is not None:
        key = req.irctc_api_key.strip()
        if key:
            os.environ["IRCTC_API_KEY"] = key
        else:
            os.environ.pop("IRCTC_API_KEY", None)
    if req.irctc_live_path is not None and req.irctc_live_path.strip():
        os.environ["IRCTC_LIVE_PATH"] = req.irctc_live_path.strip()
    if req.feed_provider in ("live", "simulator"):
        os.environ["FEED_PROVIDER"] = req.feed_provider
    return {
        "irctc_configured": LiveRailFeedProvider.is_configured(),
        "feed_provider": os.getenv("FEED_PROVIDER", "simulator"),
        "note": "Applied in memory for this local session only (never persisted or exposed to browsers).",
    }


@app.get("/irctc/live/{train_no}")
@app.get("/api/irctc/live/{train_no}")
def irctc_live_status(train_no: str, date: Optional[str] = Query(default=None)):
    if not LiveRailFeedProvider.is_configured():
        return {
            "configured": False,
            "mode": "TIMETABLE_ONLY",
            "message": "No live railway API key is configured on the server (.env).",
        }
    snap = fetch_live_train_status(train_no, travel_date=date)
    if snap:
        return {"configured": True, "mode": "LIVE_DATA", "data": snap}
    return {
        "configured": True,
        "mode": "TIMETABLE_ONLY",
        "message": "Live running status is temporarily unavailable from the configured provider for this train/date. Please retry in a moment.",
    }


# ---------------------------------------------------------------------------
# Passenger Autocomplete, Schedule & Backup Train APIs
# ---------------------------------------------------------------------------

@app.get("/stations")
@app.get("/api/stations")
def stations(q: Optional[str] = Query(default=None)):
    return get_stations_payload(q=q)


@app.get("/logo.png", include_in_schema=False)
def serve_logo_png():
    logo_file = STATIC_DIR / "logo.png"
    if logo_file.exists():
        return FileResponse(logo_file, media_type="image/png", headers={"Cache-Control": "public, max-age=86400"})
    raise HTTPException(status_code=404, detail="Logo not found")


@app.get("/favicon.ico", include_in_schema=False)
def favicon():
    logo_file = STATIC_DIR / "logo.png"
    if logo_file.exists():
        return FileResponse(logo_file, media_type="image/png", headers={"Cache-Control": "public, max-age=86400"})
    svg = (
        '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 32 32">'
        '<rect width="32" height="32" rx="8" fill="#0B2D52"/>'
        '<rect x="7" y="6" width="18" height="17" rx="3" fill="none" stroke="#fff" stroke-width="2.2"/>'
        '<path d="M7 14h18M16 6v8M11 24l-2 3M21 24l2 3" stroke="#fff" stroke-width="2.2" stroke-linecap="round"/>'
        '</svg>'
    )
    return Response(content=svg, media_type="image/svg+xml")


@app.get("/api/weather/fog")
def station_fog_weather(station: str = Query(default="CNB")):
    """Return real-time fog, visibility (m), temperature & humidity at any Indian Railways station."""
    return get_station_fog_weather(station)


@app.get("/api/live/station/{station_code}")
def live_station_board(
    station_code: str,
    hours: int = Query(default=2, ge=1, le=8),
    to_station: Optional[str] = Query(default=None, alias="to"),
):
    return fetch_live_station_board(station_code, hours=hours, to_station=to_station)


@app.get("/api/trains/cancelled")
def cancelled_trains(
    q: Optional[str] = Query(default=None),
    limit: int = Query(default=50, ge=1, le=150),
):
    return fetch_cancelled_trains(query=q, limit=limit)


@app.get("/api/trains/lookup")
def trains_lookup(q: str = Query(default="")):
    matches = lookup_trains(q, limit=10)
    return {"query": q, "trains": matches}


@app.get("/api/trains/{train_no}/schedule")
def train_schedule(
    train_no: str,
    date: Optional[str] = Query(default=None, description="Travel date YYYY-MM-DD (IST)"),
    from_station: Optional[str] = Query(default=None, alias="from"),
    to_station: Optional[str] = Query(default=None, alias="to"),
):
    travel_date = date or datetime.now(IST).strftime("%Y-%m-%d")
    return get_train_schedule(train_no, travel_date, from_station=from_station, to_station=to_station)


@app.get("/api/backups")
def backups(
    from_station: str = Query(..., alias="from"),
    to_station: str = Query(..., alias="to"),
    date: Optional[str] = Query(default=None),
    after: Optional[str] = Query(default=None, description="ISO timestamp (UTC) or HH:MM IST"),
    exclude: Optional[str] = Query(default=None),
):
    travel_date = date or datetime.now(IST).strftime("%Y-%m-%d")
    after_dt = datetime.now(timezone.utc)
    if after:
        try:
            if "T" in after:
                after_dt = datetime.fromisoformat(after.replace("Z", "+00:00"))
            elif ":" in after:
                from feeds.timetable_service import ist_hhmm_to_utc

                after_dt = ist_hhmm_to_utc(travel_date, after)
        except ValueError:
            raise HTTPException(status_code=422, detail="Invalid 'after' timestamp format.")
    return find_backup_trains(from_station, to_station, travel_date, after_dt, exclude_train_no=exclude)


# ---------------------------------------------------------------------------
# Trip CRUD & Monitoring APIs
# ---------------------------------------------------------------------------

@app.get("/trips")
@app.get("/api/trips")
def list_trips():
    return list_trips_action()


@app.post("/trips", status_code=201)
@app.post("/api/trips", status_code=201)
def create_trip(req: CreateTripRequest, request: Request):
    _check_rate_limit(request, "create_trip", max_requests=25, window_sec=60.0)
    if req.auto_monitor:
        _validate_trip_notification(
            req.notification.channel,
            req.notification.target,
            req.notification.email,
            req.notification.family_contact,
        )
    detail = create_trip_action(req)
    logger.info(
        "Created trip %s (auto_monitor=%s, target=%s)",
        detail.trip.trip_id,
        detail.trip.auto_monitor,
        mask_contact(detail.trip.notification.target),
    )
    return detail


@app.get("/trips/{trip_id}")
@app.get("/api/trips/{trip_id}")
def get_trip(trip_id: str):
    detail = get_trip_action(trip_id)
    if not detail:
        raise HTTPException(status_code=404, detail="Trip not found")
    return detail


@app.patch("/trips/{trip_id}")
@app.patch("/api/trips/{trip_id}")
def patch_trip(trip_id: str, req: UpdateTripRequest, request: Request):
    _check_rate_limit(request, "patch_trip", max_requests=30, window_sec=60.0)
    existing = get_trip_action(trip_id)
    if not existing:
        raise HTTPException(status_code=404, detail="Trip not found")
    if req.notification_channel or req.notification_target or req.notification_email or req.family_contact:
        effective_channel = req.notification_channel or existing.trip.notification.channel
        _validate_trip_notification(
            effective_channel,
            req.notification_target or "",
            req.notification_email,
            req.family_contact,
        )
    detail = update_trip_action(trip_id, req)
    if not detail:
        raise HTTPException(status_code=404, detail="Trip not found")
    return detail


@app.post("/trips/{trip_id}/tick")
@app.post("/api/trips/{trip_id}/tick")
def tick_trip(trip_id: str, req: TickRequest | None = None):
    steps = req.steps if req else 1
    detail = tick_trip_action(trip_id, steps=steps)
    if not detail:
        raise HTTPException(status_code=404, detail="Trip not found")
    return detail


@app.post("/trips/{trip_id}/telemetry")
@app.post("/api/trips/{trip_id}/telemetry")
def push_telemetry(trip_id: str, req: WebhookTelemetryRequest):
    detail = ingest_webhook_telemetry_action(trip_id, req)
    if not detail:
        raise HTTPException(status_code=404, detail="Trip not found")
    return detail


@app.post("/trips/{trip_id}/inject")
@app.post("/api/trips/{trip_id}/inject")
def inject_trip(trip_id: str, req: InjectOverrideRequest):
    detail = inject_override_action(trip_id, req)
    if not detail:
        raise HTTPException(status_code=404, detail="Trip not found")
    return detail


@app.post("/trips/{trip_id}/alert-preview")
@app.post("/api/trips/{trip_id}/alert-preview")
def alert_preview(trip_id: str, req: AlertPreviewRequest | None = None):
    res = preview_trip_alert_action(trip_id, language=req.language if req else None)
    if not res:
        raise HTTPException(status_code=404, detail="Trip not found")
    return res


@app.post("/trips/{trip_id}/feedback")
@app.post("/api/trips/{trip_id}/feedback")
def post_feedback(trip_id: str, req: FeedbackRequest):
    res = submit_feedback_action(trip_id, req)
    if not res:
        raise HTTPException(status_code=404, detail="Trip not found")
    return res


@app.post("/trips/{trip_id}/crowd-report")
@app.post("/api/trips/{trip_id}/crowd-report")
def post_crowd_report(trip_id: str, req: CrowdReportRequest):
    detail = submit_crowd_report_action(trip_id, req)
    if not detail:
        raise HTTPException(status_code=404, detail="Trip not found")
    return detail


@app.delete("/trips/{trip_id}")
@app.delete("/api/trips/{trip_id}")
def delete_trip(trip_id: str):
    res = delete_trip_action(trip_id)
    if not res:
        raise HTTPException(status_code=404, detail="Trip not found")
    return res


@app.post("/trips/{trip_id}/send-whatsapp")
@app.post("/api/trips/{trip_id}/send-whatsapp")
def send_trip_whatsapp(trip_id: str, req: SendTripWhatsAppRequest, request: Request):
    """Send this trip's latest real assessment to a WhatsApp number via Twilio."""
    _check_rate_limit(request, "send_whatsapp", max_requests=10, window_sec=60.0)
    ok, norm_phone = validate_phone(req.phone)
    if not ok:
        raise HTTPException(status_code=422, detail=norm_phone)

    detail_obj = get_trip_action(trip_id)
    if not detail_obj:
        raise HTTPException(status_code=404, detail="Trip not found")
    trip = detail_obj.trip
    latest = detail_obj.latest_assessment
    if not latest:
        raise HTTPException(status_code=400, detail="No assessment available for this trip yet.")

    from handlers.trip_evaluator import build_eventbridge_detail

    alert_type = "RECOVERY" if latest.risk_state == "SAFE" else ("MISSED" if latest.risk_state == "MISSED" else "AT_RISK")
    eb_detail = build_eventbridge_detail(alert_type, trip, latest)
    eb_detail["notification"] = {
        "channel": "whatsapp",
        "target": norm_phone,
        "language": req.language if req.language in ("en", "hi") else (trip.notification.language or "en"),
    }
    # Always allow explicit user-initiated WhatsApp send (bypass auto-alert idempotency key)
    eb_detail.pop("idempotency_key", None)

    record = dispatch_alert_detail(eb_detail)
    status = record.delivery_status
    sent_real = status in ("WHATSAPP_DELIVERED", "TWILIO_DELIVERED", "TWILIO_TEMPLATE_DELIVERED")
    if sent_real:
        reason = f"WhatsApp message sent to {mask_contact(norm_phone)}."
    elif status in ("TWILIO_ENV_MISSING", "SIMULATED_LOCAL"):
        reason = (
            "Twilio WhatsApp is not configured yet. Add TWILIO_ACCOUNT_SID, TWILIO_AUTH_TOKEN, "
            "and TWILIO_FROM in .env and restart the server."
        )
    else:
        reason = f"WhatsApp delivery failed ({status})."

    logger.info("Trip WhatsApp requested for %s to %s -> %s", trip.trip_id, mask_contact(norm_phone), status)
    return {
        "sent": sent_real,
        "delivery_status": status,
        "channel": record.channel,
        "reason": reason,
        "subject": record.subject,
        "body": record.body,
        "alert_id": record.alert_id,
        "message_sid": record.sns_message_id,
    }


@app.post("/alerts/test")
@app.post("/api/alerts/test")
def send_test_alert(req: TestAlertRequest, request: Request):
    """Send a test alert and honestly report whether real delivery succeeded or why it did not."""
    _check_rate_limit(request, "test_alert", max_requests=10, window_sec=60.0)
    _validate_trip_notification(req.channel, req.target, req.email, req.family_contact)

    now = datetime.now(timezone.utc)
    channel = req.channel
    # Automatically promote whatsapp/sms to Twilio if Twilio env vars are configured
    twilio_ready = bool(os.getenv("TWILIO_ACCOUNT_SID") and os.getenv("TWILIO_AUTH_TOKEN"))
    if channel == "whatsapp" and twilio_ready and not (req.api_key or os.getenv("CALLMEBOT_API_KEY")):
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
        "explanation": f"Test alert for Train {req.leg1_train_id} -> Train {req.leg2_train_id}.",
        "leg1": {"train_id": req.leg1_train_id, "interchange": req.interchange, "platform": None},
        "leg2": {"train_id": req.leg2_train_id, "destination": req.destination, "platform": None},
        "next_services": [],
        "notification": {
            "channel": channel,
            "target": req.target,
            "api_key": req.api_key,
            "language": req.language,
        },
    }
    record = dispatch_alert_detail(detail)
    status = record.delivery_status
    sent_real = status in ("WHATSAPP_DELIVERED", "TWILIO_DELIVERED", "TWILIO_TEMPLATE_DELIVERED", "AWS_SNS_DELIVERED", "SMTP_EMAIL_DELIVERED")

    if sent_real:
        reason = f"Test alert delivered via {channel} to {mask_contact(req.target)}."
    elif status == "TWILIO_ENV_MISSING" or status == "SIMULATED_LOCAL":
        reason = (
            f"Real {req.channel.upper()} delivery is not configured on this server yet "
            f"(add TWILIO_ACCOUNT_SID, TWILIO_AUTH_TOKEN, and TWILIO_FROM in .env). "
            f"On-page and browser alerts will still work."
        )
    else:
        reason = f"Delivery attempt failed ({status}). Check your phone number and .env credentials."

    logger.info("Test alert requested via %s to %s -> %s", channel, mask_contact(req.target), status)
    return {
        "sent": sent_real,
        "delivery_status": status,
        "channel": channel,
        "reason": reason,
        "subject": record.subject,
        "body": record.body,
        "alert_id": record.alert_id,
    }


# ---------------------------------------------------------------------------
# Frontend Pages (Passenger App + Private Trip URL + Advanced Judge View)
# ---------------------------------------------------------------------------

_NO_CACHE_HEADERS = {
    "Cache-Control": "no-store, no-cache, must-revalidate, max-age=0",
    "Pragma": "no-cache",
    "Expires": "0",
}


@app.get("/")
def serve_passenger_home():
    index_file = STATIC_DIR / "index.html"
    if index_file.exists():
        return FileResponse(index_file, headers=_NO_CACHE_HEADERS)
    return {"message": "Fog Mode API running."}


@app.get("/trip/{token}")
def serve_passenger_trip(token: str):
    index_file = STATIC_DIR / "index.html"
    if index_file.exists():
        return FileResponse(index_file, headers=_NO_CACHE_HEADERS)
    return {"message": "Fog Mode Trip View", "token": token}


@app.get("/advanced")
def serve_advanced_view():
    adv_file = STATIC_DIR / "advanced.html"
    if adv_file.exists():
        return FileResponse(adv_file)
    index_file = STATIC_DIR / "index.html"
    if index_file.exists():
        return FileResponse(index_file)
    return {"message": "Fog Mode Advanced View"}


if __name__ == "__main__":
    import uvicorn

    uvicorn.run(app, host="0.0.0.0", port=int(os.getenv("PORT", "8000")))
