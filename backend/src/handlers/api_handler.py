"""AWS Lambda: api_handler — HTTP API REST endpoints matching API_CONTRACT.md."""
from __future__ import annotations

import json
import os
import sys
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

SRC_DIR = str(Path(__file__).resolve().parent.parent)
if SRC_DIR not in sys.path:
    sys.path.insert(0, SRC_DIR)

from common.config import settings
from common.db import get_repository
from common.models import (
    CreateTripRequest,
    InjectOverrideRequest,
    TickRequest,
    TripDetailResponse,
    TripState,
    TripSummary,
)
from engine.transfer_time import load_stations_data
from feeds.simulator import SCENARIOS_META
from handlers.trip_evaluator import evaluate_single_trip


CORS_HEADERS = {
    "Content-Type": "application/json",
    "Access-Control-Allow-Origin": "*",
    "Access-Control-Allow-Methods": "GET,POST,DELETE,OPTIONS",
    "Access-Control-Allow-Headers": "Content-Type,Authorization",
}


def _json_response(status_code: int, payload: Any) -> dict[str, Any]:
    if hasattr(payload, "model_dump"):
        body = payload.model_dump_json()
    else:
        body = json.dumps(payload, default=str)
    return {"statusCode": status_code, "headers": CORS_HEADERS, "body": body}


def get_stations_payload() -> dict[str, Any]:
    data = load_stations_data()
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
        "scenarios": SCENARIOS_META,
    }


def _build_trip_detail(trip_id: str, repo) -> TripDetailResponse | None:
    trip = repo.get_trip(trip_id)
    if not trip:
        return None
    evals = repo.get_evaluations(trip_id)
    alerts = repo.get_alerts(trip_id)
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
    trip = TripState(
        trip_id=trip_id,
        status="ACTIVE",
        mobility_profile=req.mobility_profile,
        demo_scenario=req.demo_scenario,
        demo_tick=0,
        leg1=req.leg1,
        leg2=req.leg2,
        notification=req.notification,
        created_at=now,
        updated_at=now,
    )
    repo.save_trip(trip)
    # Run initial tick=0 evaluation immediately
    evaluate_single_trip(trip, tick=0, repo=repo)
    return _build_trip_detail(trip_id, repo)  # type: ignore[return-value]


def list_trips_action(repo=None) -> dict[str, Any]:
    repo = repo or get_repository()
    trips = repo.list_trips(active_only=False)
    summaries = [
        TripSummary(
            trip_id=t.trip_id,
            status=t.status,
            risk_state=t.risk_state,
            miss_probability=t.miss_probability,
            leg1_train_id=t.leg1.train_id,
            leg2_train_id=t.leg2.train_id,
            interchange=t.leg1.interchange,
            demo_scenario=t.demo_scenario,
            demo_tick=t.demo_tick,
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
    trip = repo.get_trip(trip_id)
    if not trip:
        return None
    for _ in range(steps):
        trip = repo.get_trip(trip_id)
        if not trip or trip.status != "ACTIVE":
            break
        evaluate_single_trip(trip, tick=trip.demo_tick + 1, repo=repo)
    return _build_trip_detail(trip_id, repo)


def inject_override_action(trip_id: str, req: InjectOverrideRequest, repo=None) -> TripDetailResponse | None:
    repo = repo or get_repository()
    trip = repo.get_trip(trip_id)
    if not trip:
        return None
    overrides = dict(trip.manual_overrides or {})
    data = req.model_dump(exclude_none=True)
    if "mobility_profile" in data:
        trip.mobility_profile = data.pop("mobility_profile")
    overrides.update(data)
    trip.manual_overrides = overrides
    repo.save_trip(trip)
    # Re-evaluate immediately at next tick so judges see instant reaction
    evaluate_single_trip(trip, tick=trip.demo_tick + 1, repo=repo)
    return _build_trip_detail(trip_id, repo)


def delete_trip_action(trip_id: str, repo=None) -> dict[str, Any] | None:
    repo = repo or get_repository()
    trip = repo.get_trip(trip_id)
    if not trip:
        return None
    trip.status = "COMPLETED"
    trip.risk_state = "COMPLETED"
    repo.save_trip(trip)
    return {"trip_id": trip_id, "status": "COMPLETED"}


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
        if method == "GET" and path.rstrip("/") == "/stations":
            return _json_response(200, get_stations_payload())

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
            if len(parts) == 2 and method == "DELETE":
                res = delete_trip_action(trip_id)
                return _json_response(200, res) if res else _json_response(404, {"error": "Trip not found"})
            if len(parts) == 3 and parts[2] == "tick" and method == "POST":
                tick_req = TickRequest.model_validate(body_dict or {})
                detail = tick_trip_action(trip_id, steps=tick_req.steps)
                return _json_response(200, detail) if detail else _json_response(404, {"error": "Trip not found"})
            if len(parts) == 3 and parts[2] == "inject" and method == "POST":
                inj_req = InjectOverrideRequest.model_validate(body_dict or {})
                detail = inject_override_action(trip_id, inj_req)
                return _json_response(200, detail) if detail else _json_response(404, {"error": "Trip not found"})

        return _json_response(404, {"error": f"Route not found: {method} {path}"})
    except Exception as exc:
        return _json_response(400, {"error": str(exc)})
