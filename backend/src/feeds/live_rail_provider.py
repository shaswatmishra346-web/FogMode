"""Pluggable live Indian Railways / IRCTC telemetry provider with 60s TTL cache and honest data-mode reporting.

Supports:
  1. irctc.dev (IRCTC_API_KEY) with configurable IRCTC_LIVE_PATH (default: /api/v1/live/status?train_no={train_no}).
  2. RapidAPI Indian Railway IRCTC (RAPIDAPI_KEY) — free tier.
  3. Custom NTES / Rail JSON webhook (RAIL_API_URL).

Honesty policy:
  - In passenger live mode (`strict_honest=True`), NEVER silently substitute fake simulated delays.
    If live delay data is unavailable, return an honest TIMETABLE_ONLY packet (0 delay, data_mode="TIMETABLE_ONLY").
  - In legacy/demo mode (`strict_honest=False`), falls back to SimulatedFogFeedProvider when unconfigured.
"""
from __future__ import annotations

import json
import os
import threading
import time
import urllib.parse
import urllib.request
from datetime import datetime, timedelta, timezone
from typing import Any, Optional

from common.models import TelemetryPacket, TripState
from feeds.base import TransitFeedProvider
from feeds.simulator import SimulatedFogFeedProvider

LIVE_CACHE_TTL_SEC = 60.0
_LIVE_CACHE_LOCK = threading.Lock()
_LIVE_STATUS_CACHE: dict[str, tuple[float, dict[str, Any]]] = {}


def clear_live_status_cache() -> None:
    with _LIVE_CACHE_LOCK:
        _LIVE_STATUS_CACHE.clear()


def _parse_irctc_dev_response(data: dict[str, Any], now: datetime) -> dict[str, Any]:
    """Normalize irctc.dev live status JSON payload (supports /api/v1/live/{trainNo} schema & legacy fields)."""
    body = data.get("data") if isinstance(data.get("data"), dict) else data
    raw_delay = (
        body.get("currentDelayMin")
        if body.get("currentDelayMin") is not None
        else body.get("delay_minutes")
        if body.get("delay_minutes") is not None
        else body.get("delay")
        if body.get("delay") is not None
        else body.get("delayInMinutes")
    )
    delay = float(raw_delay or 0.0)
    platform = body.get("platform") or body.get("platform_number") or body.get("expected_platform")
    loc_status = str(body.get("locationStatus") or "")
    cancelled = bool(body.get("is_cancelled") or body.get("cancelled") or "cancel" in loc_status.lower())
    station_name = (
        body.get("currentLocation")
        or body.get("current_station_name")
        or body.get("current_station")
        or "In Transit"
    )
    stale_min = float(body.get("mins_since_update") or body.get("staleness_min") or 2.0)
    delay_str = str(body.get("currentDelayStr") or ("Right Time" if delay <= 0 else f"+{int(round(delay))} min"))
    last_updated = str(body.get("lastUpdated") or body.get("updatedAt") or "")
    stops_raw = body.get("stops") if isinstance(body.get("stops"), list) else []
    stops = [
        {
            "station_name": str(s.get("stationName") or s.get("name") or ""),
            "arrives": str(s.get("arrives") or s.get("arrival") or ""),
            "departs": str(s.get("departs") or s.get("departure") or ""),
            "delay_min": int(round(float(s.get("delayMin") or 0))),
            "delay_str": str(s.get("delayStr") or "Right Time"),
            "status": str(s.get("status") or ""),
            "is_on_time": bool(s.get("isOnTime", True)),
            "distance_km": s.get("distanceKm"),
        }
        for s in stops_raw
        if isinstance(s, dict)
    ]
    return {
        "source": "irctc.dev",
        "train_number": str(body.get("trainNumber") or ""),
        "train_name": str(body.get("trainName") or ""),
        "delay_min": max(0.0, delay),
        "delay_str": delay_str,
        "staleness_min": max(0.0, stale_min),
        "platform": str(platform) if platform else None,
        "cancelled": cancelled,
        "current_station": str(station_name),
        "location_status": loc_status,
        "last_updated": last_updated,
        "stops": stops,
        "fetched_at": now.isoformat(),
    }


def _parse_rapidapi_response(data: dict[str, Any], now: datetime) -> dict[str, Any]:
    """Normalize RapidAPI indian-railway-irctc live status JSON payload."""
    body = data.get("data") if isinstance(data.get("data"), dict) else data
    delay = float(body.get("delay") or body.get("delay_minutes") or 0.0)
    platform = body.get("platform_number") or body.get("platform")
    cancelled = bool(body.get("is_cancelled") or body.get("cancelled") or False)
    station_name = body.get("current_station_name") or body.get("position") or "In Transit"
    return {
        "source": "rapidapi_irctc",
        "delay_min": max(0.0, delay),
        "staleness_min": 2.5,
        "platform": str(platform) if platform else None,
        "cancelled": cancelled,
        "current_station": str(station_name),
        "fetched_at": now.isoformat(),
    }


def _build_irctc_live_url(base_url: str, live_path: str, clean_train: str, travel_date: Optional[str] = None) -> str:
    """Build irctc.dev live status URL from configurable IRCTC_LIVE_PATH."""
    path = (live_path or "/api/v1/live/{train_no}").strip()
    if "{train_no}" in path or "{trainNo}" in path:
        formatted = path.replace("{train_no}", urllib.parse.quote(clean_train)).replace(
            "{trainNo}", urllib.parse.quote(clean_train)
        )
        if travel_date and "{date}" in formatted:
            formatted = formatted.replace("{date}", urllib.parse.quote(travel_date))
        return f"{base_url}/{formatted.lstrip('/')}"
    sep = "&" if "?" in path else "?"
    return f"{base_url}/{path.lstrip('/')}{sep}train_no={urllib.parse.quote(clean_train)}"


def fetch_live_train_status(
    train_no: str,
    now: Optional[datetime] = None,
    travel_date: Optional[str] = None,
    use_cache: bool = True,
) -> Optional[dict[str, Any]]:
    """Fetch live Indian Railways running status using whichever free API key is configured (60s TTL cache)."""
    now = now or datetime.now(timezone.utc)
    clean_train = "".join(ch for ch in str(train_no) if ch.isdigit())
    if not clean_train:
        return None

    cache_key = f"{clean_train}:{travel_date or ''}"
    if use_cache:
        with _LIVE_CACHE_LOCK:
            cached = _LIVE_STATUS_CACHE.get(cache_key)
            if cached and time.monotonic() < cached[0]:
                return dict(cached[1])

    result: Optional[dict[str, Any]] = None

    # 1. irctc.dev (configurable IRCTC_LIVE_PATH)
    irctc_key = os.getenv("IRCTC_API_KEY", "").strip()
    if irctc_key:
        base_url = os.getenv("IRCTC_API_BASE", "https://api.irctc.dev").rstrip("/")
        live_path = os.getenv("IRCTC_LIVE_PATH", "/api/v1/live/{train_no}")
        url = _build_irctc_live_url(base_url, live_path, clean_train, travel_date=travel_date)
        req = urllib.request.Request(
            url,
            headers={
                "x-api-key": irctc_key,
                "User-Agent": "FogMode/3.0",
                "Accept": "application/json",
            },
        )
        try:
            with urllib.request.urlopen(req, timeout=6) as resp:
                payload = json.loads(resp.read().decode("utf-8"))
                result = _parse_irctc_dev_response(payload, now)
        except Exception:
            result = None

    # 2. RapidAPI Indian Railway IRCTC fallback (supports both irctc1.p.rapidapi.com & indian-railway-irctc.p.rapidapi.com)
    rapid_key = os.getenv("RAPIDAPI_KEY", "").strip()
    if result is None and rapid_key:
        dep_date = (travel_date or now.strftime("%Y-%m-%d")).replace("-", "")
        host = os.getenv("RAPIDAPI_HOST", "irctc1.p.rapidapi.com").strip()
        if "irctc1" in host:
            url = f"https://{host}/api/v1/liveTrainStatus?" + urllib.parse.urlencode(
                {"trainNo": clean_train, "startDay": "1"}
            )
        else:
            url = (
                f"https://{host}/api/trains/v1/train/status?"
                + urllib.parse.urlencode(
                    {"departure_date": dep_date, "isH5": "true", "client": "web", "train_number": clean_train}
                )
            )
        req = urllib.request.Request(
            url,
            headers={
                "x-rapidapi-key": rapid_key,
                "x-rapidapi-host": host,
                "User-Agent": "FogMode/3.0",
            },
        )
        try:
            with urllib.request.urlopen(req, timeout=6) as resp:
                payload = json.loads(resp.read().decode("utf-8"))
                result = _parse_rapidapi_response(payload, now)
        except Exception:
            result = None

    # 3. Custom NTES / Rail API URL
    custom_url = os.getenv("RAIL_API_URL", "").strip()
    if result is None and custom_url:
        api_key = os.getenv("RAIL_API_KEY", "").strip()
        url = f"{custom_url.rstrip('/')}?train_no={urllib.parse.quote(clean_train)}"
        headers = {"User-Agent": "FogMode/3.0"}
        if api_key:
            headers["x-api-key"] = api_key
        req = urllib.request.Request(url, headers=headers)
        try:
            with urllib.request.urlopen(req, timeout=5) as resp:
                payload = json.loads(resp.read().decode("utf-8"))
                result = _parse_irctc_dev_response(payload, now)
        except Exception:
            result = None

    if result is not None and use_cache:
        with _LIVE_CACHE_LOCK:
            _LIVE_STATUS_CACHE[cache_key] = (time.monotonic() + LIVE_CACHE_TTL_SEC, dict(result))

    return result


class LiveRailFeedProvider(TransitFeedProvider):
    """Fetches real-time IRCTC / Indian Railways train status for both legs.

    When strict_honest=True (passenger mode), NEVER silently falls back to simulated delays;
    instead returns an honest TIMETABLE_ONLY packet when live running status is unavailable.
    """

    def __init__(self, strict_honest: bool = False) -> None:
        self._fallback = SimulatedFogFeedProvider()
        self._strict_honest = strict_honest

    @staticmethod
    def is_configured() -> bool:
        return bool(
            os.getenv("IRCTC_API_KEY", "").strip()
            or os.getenv("RAPIDAPI_KEY", "").strip()
            or os.getenv("RAIL_API_URL", "").strip()
        )

    def _timetable_only_packet(self, trip: TripState, now: datetime, reason: str) -> tuple[TelemetryPacket, datetime]:
        pkt = TelemetryPacket(
            leg1_reported_delay_min=0.0,
            leg1_last_updated_at=now,
            leg1_source_confidence="MEDIUM",
            leg1_delay_velocity_per_min=0.0,
            leg1_platform=trip.leg1.platform,
            leg2_reported_delay_min=0.0,
            leg2_last_updated_at=now,
            leg2_source_confidence="MEDIUM",
            leg2_platform=trip.leg2.platform,
            leg2_cancelled=False,
            heavy_luggage=trip.heavy_luggage,
            fob_outage=trip.fob_outage,
            coach_position=trip.coach_position,
            visibility="CLEAR",
            is_live_data=False,
            data_mode="TIMETABLE_ONLY",
            data_mode_note=reason,
        )
        return pkt, now

    def get_telemetry(self, trip: TripState, tick: int) -> tuple[TelemetryPacket, datetime]:
        now = datetime.now(timezone.utc)
        if not self.is_configured():
            if self._strict_honest:
                return self._timetable_only_packet(
                    trip,
                    now,
                    "No live railway API key is configured on the server. Showing scheduled timetable timings only.",
                )
            return self._fallback.get_telemetry(trip, tick)

        try:
            leg1_live = fetch_live_train_status(trip.leg1.train_id, now=now, travel_date=trip.travel_date)
            leg2_live = fetch_live_train_status(trip.leg2.train_id, now=now, travel_date=trip.travel_date)
            if not leg1_live:
                if self._strict_honest:
                    return self._timetable_only_packet(
                        trip,
                        now,
                        "Live train running status is not available for this train right now. Showing scheduled timetable timings only.",
                    )
                return self._fallback.get_telemetry(trip, tick)

            l1_stale = float(leg1_live["staleness_min"])
            l2_stale = float(leg2_live["staleness_min"]) if leg2_live else 1.5
            l1_conf = "LOW" if l1_stale > 10 else ("MEDIUM" if l1_stale > 3 else "HIGH")

            pkt = TelemetryPacket(
                leg1_reported_delay_min=float(leg1_live["delay_min"]),
                leg1_last_updated_at=now - timedelta(minutes=l1_stale),
                leg1_source_confidence=l1_conf,
                leg1_delay_velocity_per_min=0.15 if float(leg1_live["delay_min"]) >= 10 else 0.05,
                leg1_platform=leg1_live.get("platform") or trip.leg1.platform,
                leg2_reported_delay_min=float(leg2_live["delay_min"]) if leg2_live else 0.0,
                leg2_last_updated_at=now - timedelta(minutes=l2_stale),
                leg2_source_confidence="HIGH",
                leg2_platform=(leg2_live.get("platform") if leg2_live else None) or trip.leg2.platform,
                leg2_cancelled=bool(leg2_live.get("cancelled", False)) if leg2_live else False,
                heavy_luggage=trip.heavy_luggage,
                fob_outage=trip.fob_outage,
                coach_position=trip.coach_position,
                visibility="FOG" if float(leg1_live["delay_min"]) >= 8 else "CLEAR",
                is_live_data=True,
                data_mode="LIVE_DATA",
                data_mode_note=f"Live status from {leg1_live.get('source', 'rail API')} ({leg1_live.get('current_station', 'In Transit')}).",
            )
            return pkt, now
        except Exception:
            if self._strict_honest:
                return self._timetable_only_packet(
                    trip,
                    now,
                    "Live railway status endpoint could not be reached. Showing scheduled timetable timings only.",
                )
            return self._fallback.get_telemetry(trip, tick)
