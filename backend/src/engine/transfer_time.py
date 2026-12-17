"""Variable platform transfer time estimator (pure, zero AWS imports)."""
from __future__ import annotations

import json
from datetime import datetime
from functools import lru_cache
from pathlib import Path
from typing import Optional

from common.models import MobilityProfile, TransferEstimate, VisibilityLevel

DATA_PATH = Path(__file__).resolve().parent.parent / "feeds" / "stations_data.json"

MOBILITY_MULTIPLIERS: dict[MobilityProfile, float] = {
    "fast": 0.80,
    "standard": 1.00,
    "accessible": 1.45,
}


@lru_cache(maxsize=1)
def load_stations_data() -> dict:
    with open(DATA_PATH, "r", encoding="utf-8") as fh:
        return json.load(fh)


def get_station_config(station_code: str) -> dict:
    code = station_code.strip().upper()
    data = load_stations_data()
    for station in data["stations"]:
        if station["code"].upper() == code or station["name"].upper() in code or code in station["name"].upper():
            return station
    return data["stations"][0]


def _is_peak_hour(dt: Optional[datetime]) -> bool:
    if dt is None:
        return False
    mins = dt.hour * 60 + dt.minute
    return (7 * 60 + 30 <= mins <= 9 * 60 + 30) or (17 * 60 <= mins <= 19 * 60 + 30)


def estimate_transfer_time(
    station_code: str,
    from_platform: Optional[str],
    to_platform: Optional[str],
    mobility_profile: MobilityProfile = "standard",
    visibility: VisibilityLevel = "CLEAR",
    at_time: Optional[datetime] = None,
) -> TransferEstimate:
    """Compute mean transfer time (mu) and uncertainty (sigma) in minutes."""
    station = get_station_config(station_code)
    multiplier = MOBILITY_MULTIPLIERS[mobility_profile]
    unknown_penalty = 0.0

    from_p = from_platform.strip() if from_platform else None
    to_p = to_platform.strip() if to_platform else None

    if not from_p or not to_p:
        base_min = float(station.get("default_unknown_platform_min", 6.5))
        unknown_penalty = 2.5
        sigma_min = 2.5
    elif from_p == to_p:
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
    total_mu = round(base_min * multiplier + fog_crowding + unknown_penalty, 2)

    return TransferEstimate(
        from_platform=from_p,
        to_platform=to_p,
        base_min=round(base_min, 2),
        mobility_multiplier=multiplier,
        fog_crowding_min=fog_crowding,
        unknown_platform_penalty_min=unknown_penalty,
        total_mu_min=total_mu,
        sigma_min=sigma_min,
    )
