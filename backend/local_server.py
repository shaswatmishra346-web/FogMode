"""Local FastAPI server wrapping the exact AWS Lambda handlers + live WhatsApp/SMS test endpoint."""
from __future__ import annotations

import os
import sys
from datetime import datetime, timezone
from pathlib import Path

os.environ.setdefault("MOCK_AWS", "true")

BACKEND_DIR = Path(__file__).resolve().parent
SRC_DIR = BACKEND_DIR / "src"
STATIC_DIR = BACKEND_DIR / "static"
if str(SRC_DIR) not in sys.path:
    sys.path.insert(0, str(SRC_DIR))

from fastapi import FastAPI, HTTPException
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse

from common.models import CreateTripRequest, InjectOverrideRequest, TestAlertRequest, TickRequest
from handlers.alert_dispatcher import dispatch_alert_detail
from handlers.api_handler import (
    create_trip_action,
    delete_trip_action,
    get_stations_payload,
    get_trip_action,
    inject_override_action,
    list_trips_action,
    tick_trip_action,
)

app = FastAPI(title="Fog Mode Local Server", version="1.1.0")

app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)


@app.get("/health")
def health():
    return {"status": "ok", "mode": "MOCK_AWS" if os.getenv("MOCK_AWS", "true").lower() == "true" else "AWS"}


@app.get("/stations")
@app.get("/api/stations")
def stations():
    return get_stations_payload()


@app.get("/trips")
@app.get("/api/trips")
def list_trips():
    return list_trips_action()


@app.post("/trips", status_code=201)
@app.post("/api/trips", status_code=201)
def create_trip(req: CreateTripRequest):
    return create_trip_action(req)


@app.get("/trips/{trip_id}")
@app.get("/api/trips/{trip_id}")
def get_trip(trip_id: str):
    detail = get_trip_action(trip_id)
    if not detail:
        raise HTTPException(status_code=404, detail="Trip not found")
    return detail


@app.post("/trips/{trip_id}/tick")
@app.post("/api/trips/{trip_id}/tick")
def tick_trip(trip_id: str, req: TickRequest = TickRequest()):
    detail = tick_trip_action(trip_id, steps=req.steps)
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


@app.delete("/trips/{trip_id}")
@app.delete("/api/trips/{trip_id}")
def delete_trip(trip_id: str):
    res = delete_trip_action(trip_id)
    if not res:
        raise HTTPException(status_code=404, detail="Trip not found")
    return res


@app.post("/alerts/test")
@app.post("/api/alerts/test")
def send_test_alert(req: TestAlertRequest):
    """Send an immediate test WhatsApp / SMS alert to verify live delivery before demo."""
    detail = {
        "trip_id": "test",
        "alert_type": "AT_RISK",
        "evaluated_at": datetime.now(timezone.utc).isoformat(),
        "miss_probability": 0.84,
        "expected_slack_min": -4.2,
        "transfer_min": 7.0,
        "staleness_min": 6.0,
        "freshness": "PATCHY",
        "explanation": f"Test alert: Train {req.leg1_train_id} delay puts Train {req.leg2_train_id} at high risk.",
        "leg1": {"train_id": req.leg1_train_id, "interchange": "Kanpur Central (CNB)", "platform": "3"},
        "leg2": {"train_id": req.leg2_train_id, "destination": "Lucknow Jn (LKO)", "platform": "5"},
        "next_services": [
            {
                "train_id": "11109",
                "train_name": "Jhansi-Lucknow Intercity",
                "departure_time": "2026-12-17T19:18:00Z",
                "platform": "4",
                "wait_minutes": 26,
                "confidence_pct": 97,
            }
        ],
        "notification": {"channel": req.channel, "target": req.target, "api_key": req.api_key},
    }
    return dispatch_alert_detail(detail)


@app.get("/")
def serve_dashboard():
    index_file = STATIC_DIR / "index.html"
    if index_file.exists():
        return FileResponse(index_file)
    return {"message": "Fog Mode API running."}


if __name__ == "__main__":
    import uvicorn

    uvicorn.run(app, host="0.0.0.0", port=int(os.getenv("PORT", "8000")))
