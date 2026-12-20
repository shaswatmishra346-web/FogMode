"""Variable platform transfer time estimator (pure, zero AWS imports)."""
from __future__ import annotations

import json
import re
from datetime import datetime
from functools import lru_cache
from pathlib import Path
from typing import Optional

from common.models import CoachPosition, MobilityProfile, TransferEstimate, VisibilityLevel

_PAREN_CODE_RE = re.compile(r"\(([A-Za-z0-9]{1,8})\)")


def extract_station_code(raw: Optional[str]) -> str:
    """Extract canonical Indian Railways station code from strings like 'Kanpur Central (CNB)' or 'CNB'."""
    text = (raw or "").strip()
    if not text:
        return ""
    match = _PAREN_CODE_RE.search(text)
    if match:
        return match.group(1).strip().upper()
    return text.upper()

DATA_PATH = Path(__file__).resolve().parent.parent / "feeds" / "stations_data.json"

MOBILITY_MULTIPLIERS: dict[MobilityProfile, float] = {
    "fast": 0.80,
    "standard": 1.00,
    "luggage": 1.20,
    "senior": 1.35,
    "accessible": 1.45,
    "wheelchair": 1.55,
}


@lru_cache(maxsize=1)
def load_stations_data() -> dict:
    with open(DATA_PATH, "r", encoding="utf-8") as fh:
        return json.load(fh)


def get_station_config(station_code: str) -> dict:
    """Return station layout config for known hubs, or a sensible generic Indian Railways default."""
    raw = (station_code or "").strip().upper()
    code = extract_station_code(station_code)
    data = load_stations_data()
    for station in data["stations"]:
        st_code = station["code"].upper()
        st_name = station["name"].upper()
        if st_code == code or st_code == raw:
            return station
    for station in data["stations"]:
        st_name = station["name"].upper()
        if st_name in raw or (raw and raw in st_name):
            return station
    return {
        "code": code or "UNKNOWN",
        "name": station_code.strip() if station_code else "Unknown Station",
        "same_platform_min": 1.5,
        "adjacent_platform_min": 3.5,
        "default_unknown_platform_min": 6.5,
        "zones": {},
        "zone_transfer_min": {},
        "is_default_profile": True,
    }


def _is_peak_hour(dt: Optional[datetime]) -> bool:
    if dt is None:
        return False
    from datetime import timedelta, timezone

    ist = timezone(timedelta(hours=5, minutes=30))
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    local = dt.astimezone(ist)
    mins = local.hour * 60 + local.minute
    return (7 * 60 + 30 <= mins <= 9 * 60 + 30) or (17 * 60 <= mins <= 19 * 60 + 30)


def _normalize_platform(raw: Optional[str]) -> Optional[str]:
    if not raw:
        return None
    s = str(raw).strip().upper()
    if not s:
        return None
    s = re.sub(r"^(?:PLATFORM|PLAT|PF)[\s.\-:#]*", "", s).strip()
    if s.isdigit():
        return str(int(s))
    return s or None


def estimate_transfer_time(
    station_code: str,
    from_platform: Optional[str],
    to_platform: Optional[str],
    mobility_profile: MobilityProfile = "standard",
    visibility: VisibilityLevel = "CLEAR",
    at_time: Optional[datetime] = None,
    heavy_luggage: bool = False,
    fob_outage: bool = False,
    coach_position: CoachPosition = "middle",
) -> TransferEstimate:
    """Compute mean transfer time (mu) and uncertainty (sigma) in minutes."""
    station = get_station_config(station_code)
    multiplier = MOBILITY_MULTIPLIERS[mobility_profile]
    unknown_penalty = 0.0

    from_p = _normalize_platform(from_platform)
    to_p = _normalize_platform(to_platform)
    same_platform = bool(from_p and to_p and from_p == to_p)

    if not from_p or not to_p:
        base_min = float(station.get("default_unknown_platform_min", 6.5))
        unknown_penalty = 2.5
        sigma_min = 2.5
    elif same_platform:
        base_min = float(station.get("same_platform_min", 1.5))
        sigma_min = 1.0
    else:
        zones = station.get("zones", {})
        z1 = zones.get(from_p)
        z2 = zones.get(to_p)
        zone_map = station.get("zone_transfer_min", {})
        if z1 and z2 and f"{z1}->{z2}" in zone_map:
            base_min = float(zone_map[f"{z1}->{z2}"])
        else:
            try:
                diff = abs(int(from_p) - int(to_p))
                base_min = float(station.get("adjacent_platform_min", 3.5)) if diff == 1 else min(10.0, 3.0 + diff * 1.1)
            except ValueError:
                base_min = float(station.get("default_unknown_platform_min", 6.5))
        sigma_min = 1.0

    fog_crowding = 1.5 if (visibility == "FOG" or _is_peak_hour(at_time)) else 0.0

    # Real-world transfer friction: heavy winter luggage & foot-over-bridge / lift outage
    luggage_penalty = 0.0
    if heavy_luggage and not same_platform:
        luggage_penalty = 2.0
        sigma_min += 0.5

    outage_penalty = 0.0
    if fob_outage and not same_platform:
        if mobility_profile in ("accessible", "wheelchair"):
            outage_penalty = 5.0 if mobility_profile == "wheelchair" else 4.5
        elif mobility_profile == "senior":
            outage_penalty = 4.0
        else:
            outage_penalty = 3.0
        sigma_min += 1.0

    coach_walk = 2.0 if (coach_position in ("front", "rear") and not same_platform) else 0.0
    total_mu = round(
        base_min * multiplier + fog_crowding + unknown_penalty + luggage_penalty + outage_penalty + coach_walk,
        2,
    )

    return TransferEstimate(
        from_platform=from_p,
        to_platform=to_p,
        base_min=round(base_min, 2),
        mobility_multiplier=multiplier,
        fog_crowding_min=fog_crowding,
        unknown_platform_penalty_min=unknown_penalty,
        heavy_luggage_min=luggage_penalty,
        fob_outage_min=outage_penalty,
        coach_walk_min=coach_walk,
        total_mu_min=total_mu,
        sigma_min=round(sigma_min, 2),
    )
