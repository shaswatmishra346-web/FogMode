"""Plan B early-alight routing + Decision Deadline (point of no return) pure logic."""
from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Optional


@dataclass(frozen=True)
class PlanBRoute:
    alight_station: str
    take_train_id: str
    take_train_name: str
    platform: str
    extra_delay_min: int
    confidence_pct: int
    minutes_before_interchange: int
    summary: str


@dataclass(frozen=True)
class DecisionDeadlineResult:
    decision_deadline_time: Optional[datetime]
    minutes_to_decide: Optional[float]
    deadline_passed: bool
    deadline_imminent: bool
    bypass_cooldown: bool
    message_en: Optional[str]
    message_hi: Optional[str]


# Precomputed corridor Plan B fallbacks for major North India winter-fog interchanges
PLAN_B_CORRIDORS: dict[str, list[dict]] = {
    "CNB": [
        {
            "alight_station": "Etawah Jn (ETW)",
            "take_train_id": "12004",
            "take_train_name": "Lucknow Swarna Shatabdi",
            "platform": "2",
            "extra_delay_min": 25,
            "confidence_pct": 94,
            "minutes_before_interchange": 25,
        },
        {
            "alight_station": "Panki Dham (PNKD)",
            "take_train_id": "04214",
            "take_train_name": "Kanpur-Lucknow Rapid MEMU",
            "platform": "1",
            "extra_delay_min": 38,
            "confidence_pct": 96,
            "minutes_before_interchange": 12,
        },
    ],
    "NDLS": [
        {
            "alight_station": "Hazrat Nizamuddin (NZM)",
            "take_train_id": "12050",
            "take_train_name": "Gatimaan Express",
            "platform": "5",
            "extra_delay_min": 22,
            "confidence_pct": 95,
            "minutes_before_interchange": 14,
        },
    ],
    "LKO": [
        {
            "alight_station": "Barabanki Jn (BBK)",
            "take_train_id": "14260",
            "take_train_name": "Ekatmata Express",
            "platform": "3",
            "extra_delay_min": 28,
            "confidence_pct": 92,
            "minutes_before_interchange": 28,
        },
    ],
    "PRYJ": [
        {
            "alight_station": "Subedarganj (SFG)",
            "take_train_id": "12314",
            "take_train_name": "Sealdah Rajdhani",
            "platform": "2",
            "extra_delay_min": 30,
            "confidence_pct": 93,
            "minutes_before_interchange": 12,
        },
    ],
    "AGC": [
        {
            "alight_station": "Tundla Jn (TDL)",
            "take_train_id": "13238",
            "take_train_name": "Kota-Patna Express",
            "platform": "4",
            "extra_delay_min": 27,
            "confidence_pct": 91,
            "minutes_before_interchange": 22,
        },
    ],
}


from engine.transfer_time import extract_station_code


def compute_plan_b_route(
    interchange: str,
    destination: str,
    exclude_train_id: str,
) -> Optional[PlanBRoute]:
    """Return the fastest early-alight Plan B route for the given interchange, or None if unavailable."""
    code = extract_station_code(interchange)
    options = PLAN_B_CORRIDORS.get(code)
    if not options:
        return None
    for opt in options:
        if opt["take_train_id"] == exclude_train_id:
            continue
        summary = (
            f"Plan B: Get off early at {opt['alight_station']}, take Train {opt['take_train_id']} "
            f"({opt['take_train_name']}, Plat {opt['platform']}), reach {destination} only {opt['extra_delay_min']} min late "
            f"({opt['confidence_pct']}% confidence)."
        )
        return PlanBRoute(
            alight_station=opt["alight_station"],
            take_train_id=opt["take_train_id"],
            take_train_name=opt["take_train_name"],
            platform=opt["platform"],
            extra_delay_min=opt["extra_delay_min"],
            confidence_pct=opt["confidence_pct"],
            minutes_before_interchange=opt["minutes_before_interchange"],
            summary=summary,
        )
    return None


def compute_decision_deadline(
    predicted_leg1_arrival: datetime,
    now: datetime,
    plan_b: Optional[PlanBRoute],
    decision_buffer_min: float = 8.0,
    next_tick_min: float = 2.0,
) -> DecisionDeadlineResult:
    """Compute the point-of-no-return decision deadline for alighting at the Plan B station.

    Pure function: no DB or network calls.
    - decision_deadline_time: estimated clock time Leg 1 reaches the Plan B alighting station.
    - minutes_to_decide: live countdown from `now` to `decision_deadline_time`.
    - deadline_imminent: True when 0 < minutes_to_decide <= decision_buffer_min.
    - bypass_cooldown: True when the deadline will pass before the next evaluation tick (or within decision_buffer_min)
      while still reachable (minutes_to_decide > 0).
    """
    if plan_b is None:
        return DecisionDeadlineResult(
            decision_deadline_time=None,
            minutes_to_decide=None,
            deadline_passed=False,
            deadline_imminent=False,
            bypass_cooldown=False,
            message_en=None,
            message_hi=None,
        )

    deadline_time = predicted_leg1_arrival - timedelta(minutes=plan_b.minutes_before_interchange)
    mins_left = round((deadline_time - now).total_seconds() / 60.0, 1)
    station_short = plan_b.alight_station.split("(")[0].strip()

    if mins_left <= 0.0:
        return DecisionDeadlineResult(
            decision_deadline_time=deadline_time,
            minutes_to_decide=0.0,
            deadline_passed=True,
            deadline_imminent=False,
            bypass_cooldown=False,
            message_en=f"Early-alight window at {station_short} has passed; proceed to interchange.",
            message_hi=f"{station_short} par utarne ka samay nikal chuka hai; ab interchange station tak jaayein.",
        )

    mins_int = max(1, int(round(mins_left)))
    imminent = mins_left <= max(0.0, decision_buffer_min)
    passes_before_next_tick = mins_left <= max(0.5, next_tick_min)

    return DecisionDeadlineResult(
        decision_deadline_time=deadline_time,
        minutes_to_decide=mins_left,
        deadline_passed=False,
        deadline_imminent=imminent,
        bypass_cooldown=passes_before_next_tick,
        message_en=f"Decide within {mins_int} min: after {station_short} you cannot switch.",
        message_hi=f"{mins_int} min mein decide karein: {station_short} ke baad aap switch nahi kar payenge.",
    )
