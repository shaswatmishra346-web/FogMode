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
import math
import os
import re
import threading
import time
import urllib.parse
import urllib.request
from datetime import datetime, timedelta, timezone
from typing import Any, Callable, Optional

from common.models import TelemetryPacket, TripState, VisibilityLevel
from feeds.base import TransitFeedProvider
from feeds.simulator import SimulatedFogFeedProvider
from feeds.weather_service import get_station_fog_weather

_FOG_VELOCITY_MAP: dict[str, float] = {
    "VERY_DENSE_FOG": 0.30,
    "DENSE_FOG": 0.22,
    "MODERATE_FOG": 0.15,
    "LIGHT_FOG": 0.10,
}


def resolve_live_fog_context(
    interchange: str,
    delay_min: float,
    weather_fetcher: Optional[Callable[[str], dict[str, Any]]] = None,
) -> tuple[VisibilityLevel, float, Optional[str]]:
    """Combine real Open-Meteo fog visibility with train delay heuristic.

    Returns (visibility, delay_velocity_per_min, weather_note).
    """
    base_vis: VisibilityLevel = "FOG" if delay_min >= 8.0 else "CLEAR"
    base_vel = 0.15 if delay_min >= 10.0 else 0.05

    if weather_fetcher is None and os.getenv("DISABLE_LIVE_WEATHER", "false").lower() in ("1", "true", "yes"):
        return base_vis, base_vel, None

    fetcher = weather_fetcher or get_station_fog_weather
    try:
        w = fetcher(interchange)
    except Exception:
        return base_vis, base_vel, None

    if not isinstance(w, dict) or not w.get("found"):
        return base_vis, base_vel, None

    fog_level = str(w.get("fog_level") or "UNKNOWN")
    if fog_level == "UNKNOWN":
        return base_vis, base_vel, None

    vis_label = w.get("visibility_label") or ""
    fog_label = w.get("fog_label") or fog_level
    st_code = w.get("station_code") or interchange
    note = f"Weather at {st_code}: {fog_label} ({vis_label})." if vis_label else f"Weather at {st_code}: {fog_label}."

    if w.get("fog_mode") == "FOG":
        vel = max(base_vel, _FOG_VELOCITY_MAP.get(fog_level, 0.12))
        return "FOG", vel, note

    # Clear weather at interchange — keep CLEAR unless severe delay (>= 20m) implies en-route fog
    if delay_min >= 20.0:
        return "FOG", base_vel, note
    return "CLEAR", base_vel, note

_NUM_RE = re.compile(r"-?\d+(?:\.\d+)?")


def _safe_float(val: Any, default: float = 0.0, min_val: float = 0.0, max_val: float = 1440.0) -> float:
    """Safely parse delay/staleness numbers from noisy rail APIs (handles 'On Time', '15 min', NaN, inf)."""
    if val is None or isinstance(val, bool):
        return default
    if isinstance(val, (int, float)):
        num = float(val)
    else:
        text = str(val).strip()
        if not text:
            return default
        m = _NUM_RE.search(text)
        if not m:
            return default
        num = float(m.group(0))
    if not math.isfinite(num):
        return default
    return max(min_val, min(max_val, num))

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
    delay = _safe_float(raw_delay, default=0.0, min_val=0.0, max_val=1440.0)
    platform = body.get("platform") or body.get("platform_number") or body.get("expected_platform")
    loc_status = str(body.get("locationStatus") or "")
    cancelled = bool(body.get("is_cancelled") or body.get("cancelled") or "cancel" in loc_status.lower())
    station_name = (
        body.get("currentLocation")
        or body.get("current_station_name")
        or body.get("current_station")
        or "In Transit"
    )
    stale_min = _safe_float(
        body.get("mins_since_update") if body.get("mins_since_update") is not None else body.get("staleness_min"),
        default=2.0,
        min_val=0.0,
        max_val=360.0,
    )
    delay_str = str(body.get("currentDelayStr") or ("Right Time" if delay <= 0 else f"+{int(round(delay))} min"))
    last_updated = str(body.get("lastUpdated") or body.get("updatedAt") or "")
    stops_raw = body.get("stops") if isinstance(body.get("stops"), list) else []
    stops = [
        {
            "station_name": str(s.get("stationName") or s.get("name") or ""),
            "arrives": str(s.get("arrives") or s.get("arrival") or ""),
            "departs": str(s.get("departs") or s.get("departure") or ""),
            "delay_min": int(round(_safe_float(s.get("delayMin"), default=0.0, min_val=-60.0, max_val=1440.0))),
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
    raw_delay = body.get("delay") if body.get("delay") is not None else body.get("delay_minutes")
    delay = _safe_float(raw_delay, default=0.0, min_val=0.0, max_val=1440.0)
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


def _is_valid_live_payload(payload: Any) -> bool:
    """Reject HTTP 200 error/empty envelopes like {'success': false} or {'status': false}."""
    if not isinstance(payload, dict):
        return False
    if payload.get("success") is False or payload.get("status") is False:
        return False
    if payload.get("error") and not payload.get("data"):
        return False
    body = payload.get("data") if isinstance(payload.get("data"), dict) else payload
    if not isinstance(body, dict) or not body:
        return False
    # Require at least one real telemetry field (never fabricate Right Time from an empty/message-only dict)
    signal_keys = (
        "currentDelayMin",
        "delay_minutes",
        "delay",
        "delayInMinutes",
        "currentLocation",
        "current_station_name",
        "current_station",
        "position",
        "stops",
        "locationStatus",
        "trainNumber",
        "train_number",
    )
    return any(body.get(k) not in (None, "", []) for k in signal_keys)


def _fetch_json_with_retry(
    url: str,
    headers: dict[str, str],
    timeout_sec: float = 10.0,
    attempts: int = 2,
) -> Optional[dict[str, Any]]:
    """Fetch JSON with one retry on transient timeout/5xx errors."""
    import urllib.error

    req = urllib.request.Request(url, headers=headers)
    for attempt in range(attempts):
        try:
            with urllib.request.urlopen(req, timeout=timeout_sec) as resp:
                return json.loads(resp.read().decode("utf-8"))
        except urllib.error.HTTPError as exc:
            # Don't retry client errors (400/401/403/404)
            if 400 <= exc.code < 500 and exc.code != 429:
                return None
            if attempt + 1 >= attempts:
                return None
        except Exception:
            if attempt + 1 >= attempts:
                return None
    return None


def fetch_live_train_status(
    train_no: str,
    now: Optional[datetime] = None,
    travel_date: Optional[str] = None,
    use_cache: bool = True,
) -> Optional[dict[str, Any]]:
    """Fetch live Indian Railways running status using whichever free API key is configured (60s TTL cache).

    - Sends both x-api-key and Bearer auth headers to irctc.dev.
    - Retries once on transient timeouts/5xx/429.
    - Rejects HTTP 200 {'success': false} / empty payloads so fallback providers run cleanly.
    - For RapidAPI irctc1, tries startDay=0 (today), then 1 (yesterday), then 2 (2 days ago).
    """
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
        headers = {
            "x-api-key": irctc_key,
            "Authorization": f"Bearer {irctc_key}",
            "User-Agent": "FogMode/3.0",
            "Accept": "application/json",
        }
        payload = _fetch_json_with_retry(url, headers=headers, timeout_sec=10.0, attempts=2)
        if _is_valid_live_payload(payload):
            result = _parse_irctc_dev_response(payload, now)  # type: ignore[arg-type]

    # 2. RapidAPI Indian Railway IRCTC fallback (tries startDay 0 -> 1 -> 2 for irctc1!)
    rapid_key = os.getenv("RAPIDAPI_KEY", "").strip()
    if result is None and rapid_key:
        dep_date = (travel_date or now.strftime("%Y-%m-%d")).replace("-", "")
        host = os.getenv("RAPIDAPI_HOST", "irctc1.p.rapidapi.com").strip()
        rapid_headers = {
            "x-rapidapi-key": rapid_key,
            "x-rapidapi-host": host,
            "User-Agent": "FogMode/3.0",
            "Accept": "application/json",
        }
        if "irctc1" in host:
            for start_day in ("0", "1", "2"):
                url = f"https://{host}/api/v1/liveTrainStatus?" + urllib.parse.urlencode(
                    {"trainNo": clean_train, "startDay": start_day}
                )
                payload = _fetch_json_with_retry(url, headers=rapid_headers, timeout_sec=8.0, attempts=1)
                if _is_valid_live_payload(payload):
                    result = _parse_rapidapi_response(payload, now)  # type: ignore[arg-type]
                    break
        else:
            url = (
                f"https://{host}/api/trains/v1/train/status?"
                + urllib.parse.urlencode(
                    {"departure_date": dep_date, "isH5": "true", "client": "web", "train_number": clean_train}
                )
            )
            payload = _fetch_json_with_retry(url, headers=rapid_headers, timeout_sec=8.0, attempts=2)
            if _is_valid_live_payload(payload):
                result = _parse_rapidapi_response(payload, now)  # type: ignore[arg-type]

    # 3. Custom NTES / Rail API URL
    custom_url = os.getenv("RAIL_API_URL", "").strip()
    if result is None and custom_url:
        api_key = os.getenv("RAIL_API_KEY", "").strip()
        url = f"{custom_url.rstrip('/')}?train_no={urllib.parse.quote(clean_train)}"
        headers = {"User-Agent": "FogMode/3.0", "Accept": "application/json"}
        if api_key:
            headers["x-api-key"] = api_key
        payload = _fetch_json_with_retry(url, headers=headers, timeout_sec=8.0, attempts=2)
        if _is_valid_live_payload(payload):
            result = _parse_irctc_dev_response(payload, now)  # type: ignore[arg-type]

    if result is not None and use_cache:
        with _LIVE_CACHE_LOCK:
            now_mono = time.monotonic()
            if len(_LIVE_STATUS_CACHE) > 200:
                expired = [k for k, (exp, _) in _LIVE_STATUS_CACHE.items() if now_mono >= exp]
                for k in expired:
                    _LIVE_STATUS_CACHE.pop(k, None)
            _LIVE_STATUS_CACHE[cache_key] = (now_mono + LIVE_CACHE_TTL_SEC, dict(result))

    return result


class LiveRailFeedProvider(TransitFeedProvider):
    """Fetches real-time IRCTC / Indian Railways train status for both legs.

    When strict_honest=True (passenger mode), NEVER silently falls back to simulated delays;
    instead returns an honest TIMETABLE_ONLY packet when live running status is unavailable.
    """

    def __init__(
        self,
        strict_honest: bool = False,
        weather_fetcher: Optional[Callable[[str], dict[str, Any]]] = None,
    ) -> None:
        self._fallback = SimulatedFogFeedProvider()
        self._strict_honest = strict_honest
        self._weather_fetcher = weather_fetcher

    @staticmethod
    def is_configured() -> bool:
        return bool(
            os.getenv("IRCTC_API_KEY", "").strip()
            or os.getenv("RAPIDAPI_KEY", "").strip()
            or os.getenv("RAIL_API_URL", "").strip()
        )

    def _timetable_only_packet(self, trip: TripState, now: datetime, reason: str) -> tuple[TelemetryPacket, datetime]:
        vis: VisibilityLevel = "CLEAR"
        note = reason
        if self._weather_fetcher is not None:
            vis, _, w_note = resolve_live_fog_context(trip.leg1.interchange, 0.0, weather_fetcher=self._weather_fetcher)
            if w_note:
                note = f"{reason} {w_note}"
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
            visibility=vis,
            is_live_data=False,
            data_mode="TIMETABLE_ONLY",
            data_mode_note=note,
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
            l1_conf = "LOW" if l1_stale > 10 else ("MEDIUM" if l1_stale > 3 else "HIGH")
            if leg2_live:
                l2_stale = float(leg2_live["staleness_min"])
                l2_conf = "LOW" if l2_stale > 10 else ("MEDIUM" if l2_stale > 3 else "HIGH")
            else:
                l2_stale = 5.0
                l2_conf = "MEDIUM"

            delay1 = float(leg1_live["delay_min"])
            vis, delay_vel, weather_note = resolve_live_fog_context(
                trip.leg1.interchange, delay1, weather_fetcher=self._weather_fetcher
            )
            mode_note = f"Live status from {leg1_live.get('source', 'rail API')} ({leg1_live.get('current_station', 'In Transit')})."
            if weather_note:
                mode_note = f"{mode_note} {weather_note}"

            pkt = TelemetryPacket(
                leg1_reported_delay_min=delay1,
                leg1_last_updated_at=now - timedelta(minutes=l1_stale),
                leg1_source_confidence=l1_conf,
                leg1_delay_velocity_per_min=delay_vel,
                leg1_platform=leg1_live.get("platform") or trip.leg1.platform,
                leg2_reported_delay_min=float(leg2_live["delay_min"]) if leg2_live else 0.0,
                leg2_last_updated_at=now - timedelta(minutes=l2_stale),
                leg2_source_confidence=l2_conf,
                leg2_platform=(leg2_live.get("platform") if leg2_live else None) or trip.leg2.platform,
                leg2_cancelled=bool(leg2_live.get("cancelled", False)) if leg2_live else False,
                heavy_luggage=trip.heavy_luggage,
                fob_outage=trip.fob_outage,
                coach_position=trip.coach_position,
                visibility=vis,
                is_live_data=True,
                data_mode="LIVE_DATA",
                data_mode_note=mode_note,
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
