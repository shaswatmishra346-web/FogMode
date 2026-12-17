"""Unit tests for next-service recommendation engine."""
from __future__ import annotations

import sys
import unittest
from datetime import datetime, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "src"))

from engine.recommender import find_next_services


class TestRecommender(unittest.TestCase):
    def test_finds_viable_backup_trains(self):
        arr = datetime(2026, 12, 17, 18, 34, tzinfo=timezone.utc)
        options = find_next_services(
            station_code="CNB",
            destination="Lucknow Jn (LKO)",
            exclude_train_id="12420",
            predicted_leg1_arrival=arr,
            leg1_sigma_min=3.0,
            from_platform="3",
            mobility_profile="standard",
            visibility="FOG",
        )
        self.assertGreaterEqual(len(options), 1)
        self.assertEqual(options[0].train_id, "12180")
        self.assertGreaterEqual(options[0].confidence_pct, 85)

    def test_skips_cancelled_backup_train(self):
        arr = datetime(2026, 12, 17, 18, 34, tzinfo=timezone.utc)
        options = find_next_services(
            station_code="CNB",
            destination="Lucknow Jn (LKO)",
            exclude_train_id="12420",
            predicted_leg1_arrival=arr,
            leg1_sigma_min=3.0,
            from_platform="3",
            mobility_profile="standard",
            visibility="FOG",
            disrupted_backup_trains={"12180": -1.0},
        )
        self.assertGreaterEqual(len(options), 1)
        self.assertEqual(options[0].train_id, "11109")


if __name__ == "__main__":
    unittest.main()
