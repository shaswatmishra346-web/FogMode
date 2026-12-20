"""Next viable connecting service recommender (date-independent, pure, zero AWS imports)."""
from __future__ import annotations

import math
from datetime import datetime, timedelta
from typing import Optional

from common.models import CoachPosition, MobilityProfile, NextServiceOption, VisibilityLevel
from engine.transfer_time import estimate_transfer_time, get_station_config


def normal_cdf(x: float) -> float:
    return 0.5 * (1.0 + math.erf(x / math.sqrt(2.0)))


def _align_service_date(sched_dt: datetime, reference_dt: datetime) -> datetime:
    """Align a template timetable entry's date to the trip's actual date (handling midnight rollover)."""
    if sched_dt.tzinfo is not None and reference_dt.tzinfo is None:
        reference_dt = reference_dt.replace(tzinfo=sched_dt.tzinfo)
    elif sched_dt.tzinfo is None and reference_dt.tzinfo is not None:
        sched_dt = sched_dt.replace(tzinfo=reference_dt.tzinfo)
    aligned = sched_dt.replace(
        year=reference_dt.year,
        month=reference_dt.month,
        day=reference_dt.day,
    )
    if (aligned - reference_dt).total_seconds() < -6 * 3600:
        aligned += timedelta(days=1)
    return aligned


def find_next_services(
    station_code: str,
    destination: str,
    exclude_train_id: str,
    predicted_leg1_arrival: datetime,
    leg1_sigma_min: float,
    from_platform: Optional[str],
    mobility_profile: MobilityProfile,
    visibility: VisibilityLevel,
    disrupted_backup_trains: Optional[dict[str, float]] = None,
    max_results: int = 2,
    heavy_luggage: bool = False,
    fob_outage: bool = False,
    coach_position: CoachPosition = "middle",
) -> list[NextServiceOption]:
    """Find upcoming Leg 2 services within 3 hours that satisfy transfer + safety margin."""
    station = get_station_config(station_code)
    disrupted = disrupted_backup_trains or {}
    horizon_end = predicted_leg1_arrival + timedelta(hours=3)
    candidates: list[tuple[datetime, float, NextServiceOption]] = []

    for svc in station.get("connecting_services", []):
        train_id = svc["train_id"]
        if train_id == exclude_train_id:
            continue
        if destination and destination.lower() not in svc["destination"].lower() and svc["destination"].lower() not in destination.lower():
            continue

        extra_delay = disrupted.get(train_id, 0.0)
        if extra_delay < 0:
            continue

        raw_dep = datetime.fromisoformat(svc["departure_time"].replace("Z", "+00:00"))
        raw_arr = datetime.fromisoformat(svc["arrival_time"].replace("Z", "+00:00"))
        duration = raw_arr - raw_dep

        sched_dep = _align_service_date(raw_dep, predicted_leg1_arrival)
        est_dep = sched_dep + timedelta(minutes=extra_delay)
        est_arr = est_dep + duration

        if est_dep > horizon_end:
            continue

        xfer = estimate_transfer_time(
            station_code=station_code,
            from_platform=from_platform,
            to_platform=svc.get("platform"),
            mobility_profile=mobility_profile,
            visibility=visibility,
            at_time=predicted_leg1_arrival,
            heavy_luggage=heavy_luggage,
            fob_outage=fob_outage,
            coach_position=coach_position,
        )

        slack_min = (est_dep - predicted_leg1_arrival).total_seconds() / 60.0 - xfer.total_mu_min
        if slack_min < 2.0:
            continue

        total_sigma = math.sqrt(leg1_sigma_min**2 + 1.0**2 + xfer.sigma_min**2)
        p_miss = normal_cdf(-slack_min / max(total_sigma, 0.1))
        confidence_pct = int(round((1.0 - p_miss) * 100))

        if confidence_pct < 60:
            continue

        wait_minutes = max(0, int(round((est_dep - predicted_leg1_arrival).total_seconds() / 60.0)))
        option = NextServiceOption(
            train_id=train_id,
            train_name=svc["train_name"],
            departure_time=est_dep,
            arrival_time=est_arr,
            platform=svc.get("platform"),
            wait_minutes=wait_minutes,
            confidence_pct=min(99, max(1, confidence_pct)),
        )
        candidates.append((est_arr, -confidence_pct, option))

    candidates.sort(key=lambda item: (item[2].confidence_pct < 85, item[0], item[1]))
    return [c[2] for c in candidates[:max_results]]
