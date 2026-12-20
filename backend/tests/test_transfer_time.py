"""Unit tests for variable platform transfer time estimator (T1-T3)."""
from __future__ import annotations

import sys
import unittest
from datetime import datetime, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "src"))

from engine.transfer_time import estimate_transfer_time


class TestTransferTime(unittest.TestCase):
    def test_T1_same_platform_cross_transfer(self):
        off_peak = datetime(2026, 12, 17, 6, 0, tzinfo=timezone.utc)  # 11:30 IST (off-peak)
        res = estimate_transfer_time(
            station_code="CNB",
            from_platform="3",
            to_platform="3",
            mobility_profile="standard",
            visibility="CLEAR",
            at_time=off_peak,
        )
        self.assertLessEqual(res.total_mu_min, 2.0)
        self.assertEqual(res.sigma_min, 1.0)

    def test_T2_distant_concourse_fog_accessible(self):
        off_peak = datetime(2026, 12, 17, 13, 0, tzinfo=timezone.utc)
        res = estimate_transfer_time(
            station_code="CNB",
            from_platform="2",
            to_platform="9",
            mobility_profile="accessible",
            visibility="FOG",
            at_time=off_peak,
        )
        # Base 8.5 * 1.45 + 1.5 fog = 13.83
        self.assertGreaterEqual(res.total_mu_min, 12.0)
        self.assertEqual(res.fog_crowding_min, 1.5)

    def test_T3_unannounced_departure_platform(self):
        off_peak = datetime(2026, 12, 17, 13, 0, tzinfo=timezone.utc)
        res = estimate_transfer_time(
            station_code="CNB",
            from_platform="3",
            to_platform=None,
            mobility_profile="standard",
            visibility="CLEAR",
            at_time=off_peak,
        )
        self.assertEqual(res.unknown_platform_penalty_min, 2.5)
        self.assertEqual(res.sigma_min, 2.5)


if __name__ == "__main__":
    unittest.main()
