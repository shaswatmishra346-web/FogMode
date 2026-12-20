"""Calibration Curve & Brier Score engine (Feature 4.4) — pure math, honest simulated vs real labeling."""
from __future__ import annotations

import math
import random
from typing import Any, Optional


def compute_calibration_metrics(
    records: list[dict[str, Any]],
    data_source: str = "REAL_DATA",
    data_label: str = "Real data",
) -> dict[str, Any]:
    """Compute 10-bucket reliability calibration curve, Brier score, and ECE from (predicted_make_prob, made_connection) pairs."""
    buckets: list[dict[str, Any]] = []
    n = len(records)
    brier_sum = 0.0
    ece_sum = 0.0

    for rec in records:
        p = max(0.0, min(1.0, float(rec["predicted_make_prob"])))
        y = 1.0 if bool(rec["made_connection"]) else 0.0
        brier_sum += (p - y) ** 2

    for i in range(10):
        lo = i * 0.1
        hi = (i + 1) * 0.1
        in_bin = [
            rec
            for rec in records
            if (lo <= float(rec["predicted_make_prob"]) < hi)
            or (i == 9 and float(rec["predicted_make_prob"]) == 1.0)
        ]
        cnt = len(in_bin)
        if cnt > 0:
            avg_p = sum(float(r["predicted_make_prob"]) for r in in_bin) / cnt
            obs_rate = sum(1.0 if bool(r["made_connection"]) else 0.0 for r in in_bin) / cnt
            ece_sum += (cnt / max(n, 1)) * abs(avg_p - obs_rate)
            buckets.append(
                {
                    "bucket": f"{i*10}-{(i+1)*10}%",
                    "midpoint_pct": i * 10 + 5,
                    "predicted_avg_pct": round(avg_p * 100.0, 1),
                    "observed_rate_pct": round(obs_rate * 100.0, 1),
                    "count": cnt,
                }
            )
        else:
            buckets.append(
                {
                    "bucket": f"{i*10}-{(i+1)*10}%",
                    "midpoint_pct": i * 10 + 5,
                    "predicted_avg_pct": None,
                    "observed_rate_pct": None,
                    "count": 0,
                }
            )

    brier_score = round(brier_sum / max(n, 1), 4)
    ece = round(ece_sum, 4)

    return {
        "data_source": data_source,
        "data_label": data_label,
        "sample_count": n,
        "brier_score": brier_score,
        "expected_calibration_error": ece,
        "buckets": buckets,
    }


def generate_simulated_calibration_records(seed: int = 2026, count: int = 120) -> list[dict[str, Any]]:
    """Generate stratified simulated predictions & outcomes when real post-trip feedback is not yet available."""
    rng = random.Random(seed)
    records: list[dict[str, Any]] = []
    for idx in range(count):
        # Spread predictions cleanly across all 10 decile buckets
        bucket_idx = idx % 10
        p = min(0.99, max(0.01, (bucket_idx * 0.1) + rng.uniform(0.01, 0.09)))
        # True outcome drawn from slightly noisy probability around p (realistic calibration)
        true_p = min(0.98, max(0.02, p + rng.uniform(-0.04, 0.04)))
        made = rng.random() < true_p
        records.append(
            {
                "trip_id": f"sim_cal_{idx+1:03d}",
                "predicted_make_prob": round(p, 4),
                "made_connection": made,
            }
        )
    return records


def get_calibration_dashboard(repo=None, min_real_samples: int = 5) -> dict[str, Any]:
    """Return real feedback calibration when >= min_real_samples exist, otherwise honestly labeled simulated calibration."""
    real_records: list[dict[str, Any]] = []
    if repo is not None and hasattr(repo, "get_calibration_records"):
        real_records = repo.get_calibration_records()

    if len(real_records) >= min_real_samples:
        return compute_calibration_metrics(
            real_records,
            data_source="REAL_DATA",
            data_label=f"Real data ({len(real_records)} feedback samples)",
        )

    sim_records = generate_simulated_calibration_records()
    return compute_calibration_metrics(
        sim_records,
        data_source="SIMULATED",
        data_label=f"Simulated calibration ({len(sim_records)} synthetic trips — {len(real_records)} real feedback samples so far)",
    )
