"""Background adaptive trip monitoring scheduler (zero manual ticking for passengers).

Uses the adaptive polling interval already computed by the risk/Monte Carlo engine:
  - Far from connection (> 2 hrs, SAFE): every 15 minutes
  - Getting closer (45-120 min or WATCH): every 5 minutes
  - Near connection (< 45 min) or AT_RISK / MISSED: every 2 minutes
Automatically marks trips COMPLETED once the journey window has passed.
"""
from __future__ import annotations

import asyncio
import logging
from datetime import datetime, timedelta, timezone
from typing import Any, Callable, Optional

from common.db import get_repository
from common.models import RiskAssessment, TripState
from handlers.trip_evaluator import evaluate_single_trip

logger = logging.getLogger("fogmode.scheduler")


def should_auto_complete(trip: TripState, now: datetime) -> bool:
    """Return True if the journey's interchange window has ended (90 min past Leg 2 departure)."""
    if trip.status != "ACTIVE":
        return False
    leg2_dep = trip.leg2.scheduled_departure
    if leg2_dep.tzinfo is None:
        leg2_dep = leg2_dep.replace(tzinfo=timezone.utc)
    if now.tzinfo is None:
        now = now.replace(tzinfo=timezone.utc)
    return now > (leg2_dep + timedelta(minutes=90))


def compute_adaptive_interval_min(
    trip: TripState,
    assessment: Optional[RiskAssessment],
    now: datetime,
) -> int:
    """Determine next poll interval in minutes (2, 5, or 15) combining engine interval + time-to-connection."""
    engine_interval = assessment.adaptive_poll_interval_min if assessment else 15
    leg1_arr = trip.leg1.scheduled_arrival
    if leg1_arr.tzinfo is None:
        leg1_arr = leg1_arr.replace(tzinfo=timezone.utc)
    if now.tzinfo is None:
        now = now.replace(tzinfo=timezone.utc)

    mins_until_arrival = (leg1_arr - now).total_seconds() / 60.0
    if assessment and assessment.risk_state in ("AT_RISK", "MISSED"):
        time_based = 2
    elif mins_until_arrival <= 45:
        time_based = 2
    elif mins_until_arrival <= 120 or (assessment and assessment.risk_state == "WATCH"):
        time_based = 5
    else:
        time_based = 15

    return min(engine_interval, time_based)


def run_scheduler_pass(
    repo=None,
    now: Optional[datetime] = None,
    evaluate_fn: Optional[Callable[..., tuple[RiskAssessment, TripState]]] = None,
) -> dict[str, Any]:
    """Run one non-blocking scheduler pass over all active auto-monitored trips."""
    repo = repo or get_repository()
    now = now or datetime.now(timezone.utc)
    eval_fn = evaluate_fn or evaluate_single_trip

    active_trips = repo.list_trips(active_only=True)
    checked = 0
    evaluated = 0
    completed = 0
    errors = 0

    for trip in active_trips:
        if not trip.auto_monitor:
            continue
        checked += 1

        if should_auto_complete(trip, now):
            trip.status = "COMPLETED"
            trip.risk_state = "COMPLETED"
            trip.updated_at = now
            trip.next_poll_at = None
            repo.save_trip(trip)
            completed += 1
            continue

        if trip.next_poll_at is not None:
            next_poll = trip.next_poll_at
            if next_poll.tzinfo is None:
                next_poll = next_poll.replace(tzinfo=timezone.utc)
            if now < next_poll:
                continue

        try:
            assessment, updated = eval_fn(trip, repo=repo)
            interval_min = compute_adaptive_interval_min(updated, assessment, now)
            updated.last_polled_at = now
            updated.next_poll_at = now + timedelta(minutes=interval_min)
            repo.save_trip(updated)
            evaluated += 1
        except Exception as exc:
            errors += 1
            logger.warning("Scheduler evaluation error for trip %s: %s", trip.trip_id, str(exc)[:120])

    return {
        "checked": checked,
        "evaluated": evaluated,
        "completed": completed,
        "errors": errors,
        "ran_at": now.isoformat(),
    }


async def scheduler_loop(stop_event: asyncio.Event, interval_seconds: float = 30.0) -> None:
    """Async background task started inside FastAPI lifespan."""
    logger.info("Fog Mode background adaptive scheduler started (check every %.0fs).", interval_seconds)
    while not stop_event.is_set():
        try:
            await asyncio.to_thread(run_scheduler_pass)
        except Exception as exc:
            logger.warning("Background scheduler pass failed: %s", str(exc)[:120])
        try:
            await asyncio.wait_for(stop_event.wait(), timeout=interval_seconds)
        except asyncio.TimeoutError:
            continue
    logger.info("Fog Mode background adaptive scheduler stopped.")
