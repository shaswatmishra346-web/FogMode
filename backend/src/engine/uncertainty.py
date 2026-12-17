"""Patchy and stale telemetry uncertainty model (pure, zero AWS imports)."""
from __future__ import annotations

import math
from dataclasses import dataclass
from datetime import datetime

from common.models import FreshnessLevel, SourceConfidence


SIGMA_BASE_MAP: dict[SourceConfidence, float] = {
    "HIGH": 1.0,
    "MEDIUM": 2.0,
    "LOW": 3.5,
}


@dataclass(frozen=True)
class UncertaintyResult:
    staleness_min: float
    freshness: FreshnessLevel
    projected_delay_min: float
    drift_added_min: float
    sigma_min: float


def classify_freshness(staleness_min: float) -> FreshnessLevel:
    if staleness_min <= 3.0:
        return "LIVE"
    if staleness_min <= 10.0:
        return "PATCHY"
    return "STALE"


def compute_arrival_uncertainty(
    reported_delay_min: float,
    last_updated_at: datetime,
    now: datetime,
    source_confidence: SourceConfidence,
    delay_velocity_per_min: float,
    time_remaining_min: float,
) -> UncertaintyResult:
    """Project delay drift and arrival uncertainty for patchy/stale train updates."""
    staleness_min = max(0.0, (now - last_updated_at).total_seconds() / 60.0)
    freshness = classify_freshness(staleness_min)

    # Conservative fog drift: never subtract delay on stale packets
    clamped_velocity = max(0.0, min(0.5, delay_velocity_per_min))
    drift_added = clamped_velocity * min(staleness_min, 15.0)
    projected_delay = reported_delay_min + drift_added

    sigma_base = SIGMA_BASE_MAP[source_confidence]
    t_rem_clamped = max(0.0, min(time_remaining_min, 60.0))
    sigma_arr = sigma_base + 0.35 * math.sqrt(staleness_min) + 0.08 * t_rem_clamped

    return UncertaintyResult(
        staleness_min=round(staleness_min, 2),
        freshness=freshness,
        projected_delay_min=round(projected_delay, 2),
        drift_added_min=round(drift_added, 2),
        sigma_min=round(sigma_arr, 2),
    )


def compute_departure_sigma(
    last_updated_at: datetime,
    now: datetime,
    source_confidence: SourceConfidence,
) -> float:
    """Compute Leg 2 departure uncertainty (smaller for interchange departures)."""
    staleness_min = max(0.0, (now - last_updated_at).total_seconds() / 60.0)
    base = 0.5 if source_confidence == "HIGH" else (1.0 if source_confidence == "MEDIUM" else 1.5)
    return round(min(3.0, base + 0.12 * math.sqrt(staleness_min)), 2)
