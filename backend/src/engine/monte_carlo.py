"""Monte Carlo connection-rescue simulator (1,000 samples, historical route distributions, Stay vs Switch)."""
from __future__ import annotations

import math
import random
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from typing import Any, Literal, Optional

IST = timezone(timedelta(hours=5, minutes=30))


def _fmt_ist_hhmm(dt: datetime) -> str:
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(IST).strftime("%H:%M")

StatusColor = Literal["GREEN", "YELLOW", "RED"]
DelayTrend = Literal["INCREASING", "DECREASING", "STABLE"]
RecommendedAction = Literal["STAY", "SWITCH", "GET_OFF_HERE"]

# Seeded historical winter-fog delay distributions (mean_min, std_min) per train/route (fallback when real samples < N)
DEFAULT_HISTORICAL_DISTRIBUTIONS: dict[str, tuple[float, float]] = {
    "12180": (14.0, 7.5),
    "12004": (18.0, 9.0),
    "12380": (12.0, 6.5),
    "12420": (16.0, 8.0),
    "12418": (22.0, 11.0),
    "12012": (15.0, 7.0),
    "12050": (9.0, 5.0),
}

# Spec-aligned user profile multipliers (same platform ~5m, overbridge ~15m)
PROFILE_MULTIPLIERS: dict[str, float] = {
    "fast": 0.80,
    "standard": 1.00,
    "luggage": 1.20,
    "senior": 1.35,
    "accessible": 1.45,
    "wheelchair": 1.55,
}


@dataclass(frozen=True)
class MonteCarloResult:
    samples: int
    make_probability_pct: float
    miss_probability: float
    ci_low_pct: float
    ci_high_pct: float
    effective_make_pct: float
    status_color: StatusColor
    delay_trend: DelayTrend
    trend_slope_min: float
    adaptive_poll_interval_min: int
    historical_mean_min: float
    historical_std_min: float
    historical_data_label: str
    historical_sample_count: int
    explainable_one_liner: str
    slack_histogram: list[dict[str, float]]
    simulated_slacks: tuple[float, ...] = ()


def get_historical_distribution_info(
    train_id: str,
    repo=None,
    historical_samples: Optional[list[dict[str, Any]]] = None,
    min_samples: int = 5,
) -> tuple[float, float, str, int]:
    """Compute (mean_min, std_min, source_label, sample_count) from real stored samples when >= min_samples exist,
    otherwise fall back to seeded defaults."""
    samples = list(historical_samples) if historical_samples is not None else []
    if not samples and repo is not None and hasattr(repo, "get_history_samples"):
        samples = repo.get_history_samples(train_id)

    if len(samples) >= min_samples:
        delays = [float(s["delay_min"]) for s in samples if "delay_min" in s]
        if len(delays) >= min_samples:
            n = len(delays)
            mean_val = sum(delays) / n
            var = sum((x - mean_val) ** 2 for x in delays) / max(n - 1, 1)
            std_val = max(2.0, math.sqrt(var))
            return round(mean_val, 2), round(std_val, 2), f"Real data ({n} samples)", n

    if repo is not None and hasattr(repo, "get_route_history"):
        stored = repo.get_route_history(train_id)
        if stored:
            return float(stored["mean_min"]), float(stored["std_min"]), "Stored route profile", 0

    mean_d, std_d = DEFAULT_HISTORICAL_DISTRIBUTIONS.get(str(train_id).strip(), (15.0, 8.0))
    return mean_d, std_d, "Simulated baseline (seeded defaults)", len(samples)


def get_historical_distribution(
    train_id: str,
    repo=None,
    historical_samples: Optional[list[dict[str, Any]]] = None,
    min_samples: int = 5,
) -> tuple[float, float]:
    """Fetch historical (mean, std) delay distribution from real samples or seeded defaults."""
    mean_v, std_v, _, _ = get_historical_distribution_info(
        train_id, repo=repo, historical_samples=historical_samples, min_samples=min_samples
    )
    return mean_v, std_v


def compute_delay_trend(delay_history: list[float]) -> tuple[DelayTrend, float]:
    """Compute delay trend direction and per-update slope from recent observations."""
    if len(delay_history) < 2:
        return "STABLE", 0.0
    recent = delay_history[-4:]
    slope = (recent[-1] - recent[0]) / max(len(recent) - 1, 1)
    if slope >= 1.0:
        return "INCREASING", round(slope, 2)
    if slope <= -1.0:
        return "DECREASING", round(slope, 2)
    return "STABLE", round(slope, 2)


def compute_adaptive_poll_interval(time_remaining_min: float, status_color: StatusColor) -> int:
    """Adaptive EventBridge polling: 15m when far -> 5m mid -> 2m when close or risky."""
    if time_remaining_min <= 30.0 or status_color in ("YELLOW", "RED"):
        return 2
    if time_remaining_min <= 90.0:
        return 5
    return 15


def run_monte_carlo_connection(
    *,
    train_id: str,
    reported_delay_min: float,
    staleness_min: float,
    raw_gap_min: float,
    transfer_mu_min: float,
    transfer_sigma_min: float,
    arrival_sigma_min: float,
    time_remaining_min: float,
    delay_history: list[float],
    green_threshold_pct: float = 80.0,
    yellow_threshold_pct: float = 50.0,
    leg2_cancelled: bool = False,
    learned_walk_multiplier: float = 1.0,
    samples: int = 1000,
    seed: Optional[int] = 42,
    drift_added_min: float = 0.0,
    repo=None,
    historical_samples: Optional[list[dict[str, Any]]] = None,
) -> MonteCarloResult:
    """Run ~1,000 Monte Carlo samples of Leg 1 arrival delay + variable transfer time (pure function)."""
    hist_mean, hist_std, hist_label, hist_count = get_historical_distribution_info(
        train_id, repo=repo, historical_samples=historical_samples
    )
    trend_dir, trend_slope = compute_delay_trend(delay_history)

    if leg2_cancelled:
        return MonteCarloResult(
            samples=samples,
            make_probability_pct=0.0,
            miss_probability=1.0,
            ci_low_pct=0.0,
            ci_high_pct=0.0,
            effective_make_pct=0.0,
            status_color="RED",
            delay_trend=trend_dir,
            trend_slope_min=trend_slope,
            adaptive_poll_interval_min=2,
            historical_mean_min=hist_mean,
            historical_std_min=hist_std,
            historical_data_label=hist_label,
            historical_sample_count=hist_count,
            explainable_one_liner=f"Connecting train cancelled; historical route delay is {hist_mean:.0f}m — switch immediately.",
            slack_histogram=[],
            simulated_slacks=tuple([-30.0] * min(samples, 100)),
        )

    # Blend reported delay with historical route delay as staleness increases (avoiding double-counting fresh drift)
    stale_weight = min(0.45, max(0.0, (staleness_min - 3.0) / 32.0))
    trend_projection = max(-1.5, min(2.5, trend_slope * 0.45))
    blended_delay_mu = (1.0 - stale_weight) * (reported_delay_min + max(0.0, trend_projection)) + stale_weight * max(
        reported_delay_min, hist_mean
    )
    delay_sigma = math.sqrt(arrival_sigma_min**2 + (stale_weight * hist_std) ** 2)

    adj_transfer_mu = transfer_mu_min * max(0.6, min(1.8, learned_walk_multiplier))
    rng = random.Random(seed)

    made_count = 0
    slacks: list[float] = []
    # raw_gap_min already uses projected_delay (reported_delay + drift_added), so recover scheduled gap cleanly:
    base_gap_without_delay = raw_gap_min + reported_delay_min + max(0.0, drift_added_min)

    for _ in range(samples):
        d_i = max(0.0, rng.gauss(blended_delay_mu, max(delay_sigma, 0.5)))
        t_i = max(1.0, rng.gauss(adj_transfer_mu, max(transfer_sigma_min, 0.5)))
        s_i = base_gap_without_delay - d_i - t_i
        slacks.append(s_i)
        if s_i >= 0.0:
            made_count += 1

    make_pct = round((made_count / samples) * 100.0, 1)

    # Confidence band widens with staleness (Wilson-like + staleness uncertainty)
    half_band = round(min(28.0, 3.5 + 1.15 * staleness_min + (2.5 if trend_dir == "INCREASING" else 0.0)), 1)
    ci_low = round(max(0.0, make_pct - half_band), 1)
    ci_high = round(min(100.0, make_pct + half_band), 1)

    # Early-warning bias when data is stale: lean toward lower bound of confidence band
    staleness_bias = min(14.0, max(0.0, (staleness_min - 4.0) * 0.85))
    effective_make = round(max(0.0, make_pct - staleness_bias), 1)

    if effective_make > green_threshold_pct:
        status_color: StatusColor = "GREEN"
    elif effective_make >= yellow_threshold_pct:
        status_color = "YELLOW"
    else:
        status_color = "RED"

    poll_min = compute_adaptive_poll_interval(time_remaining_min, status_color)

    # 12-bin histogram of simulated slack (-20m to +28m)
    bin_edges = [-20 + i * 4 for i in range(13)]
    hist_bins: list[dict[str, float]] = []
    for i in range(12):
        lo, hi = bin_edges[i], bin_edges[i + 1]
        cnt = sum(1 for s in slacks if (lo <= s < hi) or (i == 0 and s < lo) or (i == 11 and s >= hi))
        hist_bins.append({"min_slack": float(lo), "max_slack": float(hi), "pct": round((cnt / samples) * 100.0, 1)})

    # Explainable 1-line summary (P1 requirement)
    trend_phrase = (
        f"delay is climbing (+{trend_slope:.1f}m/update)"
        if trend_dir == "INCREASING"
        else ("delay is recovering" if trend_dir == "DECREASING" else "delay is steady")
    )
    one_liner = (
        f"Update is {staleness_min:.0f}m old, {trend_phrase}, and Train {train_id} usually runs ~{hist_mean:.0f}m late "
        f"({hist_label}) -> {make_pct:.0f}% chance to make it (band {ci_low:.0f}%-{ci_high:.0f}%, {status_color})."
    )

    return MonteCarloResult(
        samples=samples,
        make_probability_pct=make_pct,
        miss_probability=round(1.0 - (make_pct / 100.0), 4),
        ci_low_pct=ci_low,
        ci_high_pct=ci_high,
        effective_make_pct=effective_make,
        status_color=status_color,
        delay_trend=trend_dir,
        trend_slope_min=trend_slope,
        adaptive_poll_interval_min=poll_min,
        historical_mean_min=hist_mean,
        historical_std_min=hist_std,
        historical_data_label=hist_label,
        historical_sample_count=hist_count,
        explainable_one_liner=one_liner,
        slack_histogram=hist_bins,
        simulated_slacks=tuple(slacks),
    )


def compare_stay_vs_switch(
    *,
    mc: MonteCarloResult,
    leg2_scheduled_departure: datetime,
    leg2_delay_min: float,
    leg2_cancelled: bool,
    next_services: list[Any],
    plan_b: Any,
    minutes_to_decide: Optional[float],
    risk_state: str,
    estimated_leg2_travel_min: float = 95.0,
) -> tuple[dict[str, Any], RecommendedAction, str]:
    """Compare Plan A (Stay) vs Plan B (Switch) using the Monte Carlo sample distribution (pure function).

    Assumes standard intercity leg2 travel duration (~95m) when no explicit Leg 2 arrival time is provided.
    Returns (comparison_dict, recommended_action, one_line_reason).
    """
    base_dest_arrival = leg2_scheduled_departure + timedelta(minutes=estimated_leg2_travel_min + max(0.0, leg2_delay_min))

    # Fallback arrival if passenger stays and misses Leg 2
    if next_services:
        miss_dest_arrival = next_services[0].arrival_time
        miss_penalty_min = max(30.0, (miss_dest_arrival - base_dest_arrival).total_seconds() / 60.0)
    else:
        # Stranded / last train missed -> ~3 hours penalty (next morning / bus)
        miss_penalty_min = 180.0

    # Compute sample-level destination arrival offsets (minutes relative to base_dest_arrival)
    slacks = mc.simulated_slacks or (0.0,)
    plan_a_offsets: list[float] = []
    for s_i in slacks:
        if leg2_cancelled or s_i < 0.0:
            plan_a_offsets.append(miss_penalty_min)
        else:
            plan_a_offsets.append(0.0)
    plan_a_offsets.sort()

    exp_a_offset = sum(plan_a_offsets) / max(len(plan_a_offsets), 1)
    p90_idx = min(len(plan_a_offsets) - 1, int(math.floor(0.90 * len(plan_a_offsets))))
    p90_a_offset = plan_a_offsets[p90_idx]

    plan_a_exp_arr = base_dest_arrival + timedelta(minutes=exp_a_offset)
    plan_a_p90_arr = base_dest_arrival + timedelta(minutes=p90_a_offset)

    plan_a = {
        "label": "Plan A — Stay & Try Connection",
        "probability_pct": round(mc.make_probability_pct, 1),
        "expected_arrival_utc": plan_a_exp_arr.isoformat(),
        "expected_arrival_hhmm": plan_a_exp_arr.strftime("%H:%M"),
        "expected_arrival_ist": f"{_fmt_ist_hhmm(plan_a_exp_arr)} IST",
        "p90_arrival_utc": plan_a_p90_arr.isoformat(),
        "p90_arrival_hhmm": plan_a_p90_arr.strftime("%H:%M"),
        "p90_arrival_ist": f"{_fmt_ist_hhmm(plan_a_p90_arr)} IST",
    }

    # Plan B (Switch): early-alight Plan B route if still reachable, else next backup train at interchange
    plan_b_block: Optional[dict[str, Any]] = None
    can_early_alight = plan_b is not None and (minutes_to_decide is None or minutes_to_decide > 0.0)

    if can_early_alight:
        pb_exp_arr = base_dest_arrival + timedelta(minutes=float(plan_b.extra_delay_min))
        pb_p90_arr = pb_exp_arr + timedelta(minutes=12.0)
        plan_b_block = {
            "label": f"Plan B — Get off at {plan_b.alight_station.split('(')[0].strip()}",
            "mode": "EARLY_ALIGHT",
            "train_id": plan_b.take_train_id,
            "train_name": plan_b.take_train_name,
            "probability_pct": float(plan_b.confidence_pct),
            "expected_arrival_utc": pb_exp_arr.isoformat(),
            "expected_arrival_hhmm": pb_exp_arr.strftime("%H:%M"),
            "expected_arrival_ist": f"{_fmt_ist_hhmm(pb_exp_arr)} IST",
            "p90_arrival_utc": pb_p90_arr.isoformat(),
            "p90_arrival_hhmm": pb_p90_arr.strftime("%H:%M"),
            "p90_arrival_ist": f"{_fmt_ist_hhmm(pb_p90_arr)} IST",
        }
    elif next_services:
        svc = next_services[0]
        pb_exp_arr = svc.arrival_time
        pb_p90_arr = svc.arrival_time + timedelta(minutes=15.0)
        plan_b_block = {
            "label": f"Plan B — Switch to Train {svc.train_id}",
            "mode": "INTERCHANGE_BACKUP",
            "train_id": svc.train_id,
            "train_name": svc.train_name,
            "probability_pct": float(svc.confidence_pct),
            "expected_arrival_utc": pb_exp_arr.isoformat(),
            "expected_arrival_hhmm": pb_exp_arr.strftime("%H:%M"),
            "expected_arrival_ist": f"{_fmt_ist_hhmm(pb_exp_arr)} IST",
            "p90_arrival_utc": pb_p90_arr.isoformat(),
            "p90_arrival_hhmm": pb_p90_arr.strftime("%H:%M"),
            "p90_arrival_ist": f"{_fmt_ist_hhmm(pb_p90_arr)} IST",
        }

    # Recommended action: STAY | SWITCH | GET_OFF_HERE
    if can_early_alight and (
        leg2_cancelled
        or (risk_state in ("AT_RISK", "MISSED") and minutes_to_decide is not None and minutes_to_decide <= 20.0)
        or (mc.make_probability_pct < 50.0 and minutes_to_decide is not None and minutes_to_decide <= 25.0)
    ):
        action: RecommendedAction = "GET_OFF_HERE"
        station_short = plan_b.alight_station.split("(")[0].strip()
        reason = (
            f"Only {mc.make_probability_pct:.0f}% chance on Plan A; alight at {station_short} for "
            f"{plan_b.confidence_pct}% chance home by {plan_b_block['expected_arrival_ist']}."
        )
    elif plan_b_block is not None and (leg2_cancelled or risk_state in ("AT_RISK", "MISSED") or mc.make_probability_pct < 60.0):
        action = "SWITCH"
        reason = (
            f"Plan A drops to {mc.make_probability_pct:.0f}% (worst-case {plan_a['p90_arrival_ist']}); "
            f"switching gives {plan_b_block['probability_pct']:.0f}% chance home by {plan_b_block['expected_arrival_ist']}."
        )
    elif leg2_cancelled or risk_state == "MISSED" or mc.make_probability_pct <= 0.0:
        action = "GET_OFF_HERE"
        reason = (
            "Connection cannot be caught and no direct backup train is available in the next 3 hours. "
            "Check station enquiry / bus corridor and file IRCTC Linked-PNR TDR within 3h of arrival."
        )
    else:
        action = "STAY"
        reason = (
            f"Plan A has a {mc.make_probability_pct:.0f}% chance to make it (expected home {plan_a['expected_arrival_ist']})."
        )

    if plan_b_block:
        summary_line = (
            f"Plan A: {plan_a['probability_pct']:.0f}% chance, home by {plan_a['expected_arrival_ist']} "
            f"(worst-case {plan_a['p90_arrival_ist']}). "
            f"Plan B: {plan_b_block['probability_pct']:.0f}% chance, home by {plan_b_block['expected_arrival_ist']} "
            f"(worst-case {plan_b_block['p90_arrival_ist']})."
        )
    else:
        summary_line = (
            f"Plan A: {plan_a['probability_pct']:.0f}% chance, home by {plan_a['expected_arrival_ist']} "
            f"(worst-case {plan_a['p90_arrival_ist']}). No later Plan B service available today."
        )

    comparison = {
        "plan_a": plan_a,
        "plan_b": plan_b_block,
        "recommended_action": action,
        "reason": reason,
        "summary_line": summary_line,
    }
    return comparison, action, reason
