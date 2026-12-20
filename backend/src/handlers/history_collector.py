"""AWS Lambda & CLI script: history_collector — polls live rail provider and stores HISTORY#<train_id> samples."""
from __future__ import annotations

import os
import sys
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Optional

SRC_DIR = str(Path(__file__).resolve().parent.parent)
if SRC_DIR not in sys.path:
    sys.path.insert(0, SRC_DIR)

from common.db import get_repository
from feeds.live_rail_provider import LiveRailFeedProvider, fetch_live_train_status

DEFAULT_TRACKED_TRAINS = ["12180", "12004", "12380", "12420", "12418", "12012", "12050"]


def collect_live_history_samples(
    train_ids: Optional[list[str]] = None,
    repo=None,
    fetcher=None,
    now: Optional[datetime] = None,
) -> dict[str, Any]:
    """Poll the live rail provider for tracked trains and store real delay samples in DynamoDB/local repo.

    Never fabricates live samples: if the live provider is unconfigured or returns None, skips saving.
    """
    repo = repo or get_repository()
    now = now or datetime.now(timezone.utc)
    trains = train_ids or [
        t.strip()
        for t in os.getenv("TRACKED_TRAINS", ",".join(DEFAULT_TRACKED_TRAINS)).split(",")
        if t.strip()
    ]
    fetch_fn = fetcher or fetch_live_train_status

    if fetcher is None and not LiveRailFeedProvider.is_configured():
        return {
            "collected": 0,
            "skipped": len(trains),
            "mode": "UNCONFIGURED",
            "message": "No live rail API key set (IRCTC_API_KEY / RAPIDAPI_KEY / RAIL_API_URL). No synthetic samples written.",
            "samples": [],
        }

    saved: list[dict[str, Any]] = []
    errors: list[dict[str, str]] = []
    for train_id in trains:
        try:
            snap = fetch_fn(train_id, now=now) if fetcher is None else fetch_fn(train_id)
            if not snap:
                continue
            sample = repo.save_history_sample(
                train_id=train_id,
                timestamp=now,
                delay_min=float(snap.get("delay_min", 0.0)),
                staleness_min=float(snap.get("staleness_min", 2.0)),
                source=str(snap.get("source", "live")),
            )
            saved.append(sample)
        except Exception as exc:
            errors.append({"train_id": train_id, "error": str(exc)[:120]})

    return {
        "collected": len(saved),
        "skipped": len(trains) - len(saved),
        "mode": "LIVE_COLLECTED",
        "errors": errors,
        "samples": saved,
    }


def lambda_handler(event: dict[str, Any], context: Any = None) -> dict[str, Any]:
    """AWS Lambda entrypoint triggered every 5 minutes by EventBridge."""
    return collect_live_history_samples()


if __name__ == "__main__":
    import json

    result = collect_live_history_samples()
    print(json.dumps(result, indent=2))
