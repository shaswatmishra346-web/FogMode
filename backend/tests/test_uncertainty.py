"""Unit tests for patchy telemetry & uncertainty model (U1-U3)."""
from __future__ import annotations

import sys
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "src"))

from engine.uncertainty import compute_arrival_uncertainty


class TestUncertainty(unittest.TestCase):
    def setUp(self):
        self.now = datetime(2026, 12, 17, 18, 0, tzinfo=timezone.utc)

    def test_U1_live_gps_packet(self):
        res = compute_arrival_uncertainty(
            reported_delay_min=5.0,
            last_updated_at=self.now - timedelta(minutes=1),
            now=self.now,
            source_confidence="HIGH",
            delay_velocity_per_min=0.2,
            time_remaining_min=15.0,
        )
        self.assertEqual(res.freshness, "LIVE")
        self.assertAlmostEqual(res.projected_delay_min, 5.2, places=2)
        self.assertLess(res.sigma_min, 3.0)

    def test_U2_stale_packet_in_fog(self):
        res = compute_arrival_uncertainty(
            reported_delay_min=6.0,
            last_updated_at=self.now - timedelta(minutes=14),
            now=self.now,
            source_confidence="LOW",
            delay_velocity_per_min=0.2,
            time_remaining_min=20.0,
        )
        self.assertEqual(res.freshness, "STALE")
        self.assertAlmostEqual(res.projected_delay_min, 8.8, places=2)
        self.assertGreater(res.sigma_min, 5.0)

    def test_U3_negative_velocity_clamped(self):
        res = compute_arrival_uncertainty(
            reported_delay_min=6.0,
            last_updated_at=self.now - timedelta(minutes=10),
            now=self.now,
            source_confidence="MEDIUM",
            delay_velocity_per_min=-0.3,
            time_remaining_min=20.0,
        )
        self.assertGreaterEqual(res.projected_delay_min, 6.0)
        self.assertEqual(res.drift_added_min, 0.0)


if __name__ == "__main__":
    unittest.main()
