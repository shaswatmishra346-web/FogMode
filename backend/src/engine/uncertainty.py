"""Patchy and stale telemetry uncertainty + multi-source sensor fusion model (pure, zero AWS imports)."""
from __future__ import annotations

import math
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Any

from common.models import FreshnessLevel, SourceConfidence


def _ensure_utc(dt: datetime) -> datetime:
    if dt.tzinfo is None:
        return dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc)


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
    source_disagreement_min: float = 0.0


@dataclass(frozen=True)
class FusedTelemetry:
    reported_delay_min: float
    effective_staleness_min: float
    source_confidence: SourceConfidence
    disagreement_spread_min: float
    sources_used: int


def classify_freshness(staleness_min: float) -> FreshnessLevel:
    if staleness_min <= 3.0:
        return "LIVE"
    if staleness_min <= 10.0:
        return "PATCHY"
    return "STALE"


def fuse_telemetry_sources(sources: list[dict[str, Any]], now: datetime) -> FusedTelemetry:
    """Fuse conflicting rail feeds (e.g., NTES + crowdsourced GPS + station beacon) by inverse-variance weighting.

    Each source dict: {"delay_min": float, "last_updated_at": datetime, "confidence": "HIGH"|"MEDIUM"|"LOW"}.
    When feeds disagree, disagreement_spread_min widens downstream arrival sigma.
    """
    if not sources:
        return FusedTelemetry(
            reported_delay_min=0.0,
            effective_staleness_min=15.0,
            source_confidence="LOW",
            disagreement_spread_min=0.0,
            sources_used=0,
        )

    weights: list[float] = []
    delays: list[float] = []
    stalenesses: list[float] = []

    now = _ensure_utc(now)
    for src in sources:
        delay = float(src["delay_min"])
        updated_at = src["last_updated_at"]
        if isinstance(updated_at, str):
            updated_at = datetime.fromisoformat(updated_at.replace("Z", "+00:00"))
        updated_at = _ensure_utc(updated_at)
        stale = max(0.0, (now - updated_at).total_seconds() / 60.0)
        conf: SourceConfidence = src.get("confidence", "MEDIUM")
        sigma = SIGMA_BASE_MAP.get(conf, 2.0) + 0.35 * math.sqrt(stale)
        w = 1.0 / max(sigma * sigma, 0.25)
        weights.append(w)
        delays.append(delay)
        stalenesses.append(stale)

    total_w = sum(weights)
    fused_delay = sum(d * w for d, w in zip(delays, weights)) / total_w
    fused_stale = sum(s * w for s, w in zip(stalenesses, weights)) / total_w
    spread = max(delays) - min(delays) if len(delays) > 1 else 0.0

    if fused_stale <= 3.0 and spread <= 3.0:
        conf_out: SourceConfidence = "HIGH"
    elif fused_stale <= 10.0 and spread <= 8.0:
        conf_out = "MEDIUM"
    else:
        conf_out = "LOW"

    return FusedTelemetry(
        reported_delay_min=round(fused_delay, 2),
        effective_staleness_min=round(fused_stale, 2),
        source_confidence=conf_out,
        disagreement_spread_min=round(spread, 2),
        sources_used=len(sources),
    )


def compute_arrival_uncertainty(
    reported_delay_min: float,
    last_updated_at: datetime,
    now: datetime,
    source_confidence: SourceConfidence,
    delay_velocity_per_min: float,
    time_remaining_min: float,
    source_disagreement_min: float = 0.0,
) -> UncertaintyResult:
    """Project delay drift and arrival uncertainty for patchy/stale train updates."""
    staleness_min = max(0.0, (_ensure_utc(now) - _ensure_utc(last_updated_at)).total_seconds() / 60.0)
    freshness = classify_freshness(staleness_min)

    # Conservative fog drift: never subtract delay on stale packets
    clamped_velocity = max(0.0, min(0.5, delay_velocity_per_min))
    drift_added = clamped_velocity * min(staleness_min, 15.0)
    projected_delay = reported_delay_min + drift_added

    sigma_base = SIGMA_BASE_MAP[source_confidence]
    t_rem_clamped = max(0.0, min(time_remaining_min, 60.0))
    disagreement_sigma = 0.35 * max(0.0, source_disagreement_min)
    sigma_arr = sigma_base + 0.35 * math.sqrt(staleness_min) + 0.08 * t_rem_clamped + disagreement_sigma

    return UncertaintyResult(
        staleness_min=round(staleness_min, 2),
        freshness=freshness,
        projected_delay_min=round(projected_delay, 2),
        drift_added_min=round(drift_added, 2),
        sigma_min=round(sigma_arr, 2),
        source_disagreement_min=round(source_disagreement_min, 2),
    )


def compute_departure_sigma(
    last_updated_at: datetime,
    now: datetime,
    source_confidence: SourceConfidence,
) -> float:
    """Compute Leg 2 departure uncertainty (smaller for interchange departures)."""
    staleness_min = max(0.0, (_ensure_utc(now) - _ensure_utc(last_updated_at)).total_seconds() / 60.0)
    base = 0.5 if source_confidence == "HIGH" else (1.0 if source_confidence == "MEDIUM" else 1.5)
    return round(min(3.0, base + 0.12 * math.sqrt(staleness_min)), 2)
