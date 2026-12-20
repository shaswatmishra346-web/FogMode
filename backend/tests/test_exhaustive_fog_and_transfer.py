"""Exhaustive edge-case tests for Fog Detection, Station Extraction, and Transfer Time Estimator."""
from __future__ import annotations

import math
import sys
import unittest
from datetime import datetime, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "src"))

from engine.transfer_time import (
    MOBILITY_MULTIPLIERS,
    _normalize_platform as normalize_platform,
    estimate_transfer_time,
    extract_station_code,
    get_station_config,
)
from feeds.weather_service import _format_visibility, classify_fog

UTC = timezone.utc


class TestExhaustiveFogAndTransfer(unittest.TestCase):
    pass


# --- 1. Exhaustive Fog Classification Matrix (vis x WMO code) ---
_FOG_CASES = [
    (-100, 0, "VERY_DENSE_FOG", True, 1.5, 0.30, 35),
    (-1, 45, "VERY_DENSE_FOG", True, 1.5, 0.30, 35),
    (0, 0, "VERY_DENSE_FOG", True, 1.5, 0.30, 35),
    (50, 48, "VERY_DENSE_FOG", True, 1.5, 0.30, 35),
    (100, 3, "VERY_DENSE_FOG", True, 1.5, 0.30, 35),
    (199, 0, "VERY_DENSE_FOG", True, 1.5, 0.30, 35),
    (199.9, 0, "VERY_DENSE_FOG", True, 1.5, 0.30, 35),
    (200, 0, "DENSE_FOG", True, 1.5, 0.22, 25),
    (200, 45, "DENSE_FOG", True, 1.5, 0.22, 25),
    (350, 48, "DENSE_FOG", True, 1.5, 0.22, 25),
    (499, 0, "DENSE_FOG", True, 1.5, 0.22, 25),
    (500, 0, "MODERATE_FOG", True, 1.5, 0.15, 15),
    (650, 45, "MODERATE_FOG", True, 1.5, 0.15, 15),
    (999, 3, "MODERATE_FOG", True, 1.5, 0.15, 15),
    (1000, 0, "LIGHT_FOG", True, 1.5, 0.10, 10),
    (1500, 61, "LIGHT_FOG", True, 1.5, 0.10, 10),
    (2000, 0, "LIGHT_FOG", True, 1.5, 0.10, 10),
    (2001, 45, "LIGHT_FOG", True, 1.5, 0.10, 10),
    (5000, 48, "LIGHT_FOG", True, 1.5, 0.10, 10),
    (10000, 45, "LIGHT_FOG", True, 1.5, 0.10, 10),
    (2001, 0, "CLEAR", False, 0.0, 0.05, 0),
    (3000, 3, "CLEAR", False, 0.0, 0.05, 0),
    (5000, 61, "CLEAR", False, 0.0, 0.05, 0),
    (10000, 0, "CLEAR", False, 0.0, 0.05, 0),
    (25000, 95, "CLEAR", False, 0.0, 0.05, 0),
    (None, None, "UNKNOWN", False, 0.0, 0.05, 10),
    (None, 0, "UNKNOWN", False, 0.0, 0.05, 10),
    (None, 45, "LIGHT_FOG", True, 1.5, 0.10, 10),
    (None, 48, "LIGHT_FOG", True, 1.5, 0.10, 10),
    ("bad", 0, "UNKNOWN", False, 0.0, 0.05, 10),
    ("bad", "bad", "UNKNOWN", False, 0.0, 0.05, 10),
    (float("nan"), 0, "UNKNOWN", False, 0.0, 0.05, 10),
    (float("inf"), 0, "UNKNOWN", False, 0.0, 0.05, 10),
    ("300", "45", "DENSE_FOG", True, 1.5, 0.22, 25),
    ("120", "48", "VERY_DENSE_FOG", True, 1.5, 0.30, 35),
    ("800", None, "MODERATE_FOG", True, 1.5, 0.15, 15),
    ("1800", "3", "LIGHT_FOG", True, 1.5, 0.10, 10),
    ("8000", "0", "CLEAR", False, 0.0, 0.05, 0),
]
for _i, (_vis, _code, _lvl, _isfog, _xfer, _vel, _buf) in enumerate(_FOG_CASES):
    def _mk(vis=_vis, code=_code, lvl=_lvl, isfog=_isfog, xfer=_xfer, vel=_vel, buf=_buf):
        def _t(self):
            res = classify_fog(vis, code)
            self.assertEqual(res["fog_level"], lvl)
            self.assertEqual(res["is_fog"], isfog)
            self.assertEqual(res["fog_mode"], "FOG" if isfog else "CLEAR")
            self.assertEqual(res["extra_transfer_min"], xfer)
            self.assertEqual(res["delay_velocity_per_min"], vel)
            self.assertEqual(res["recommended_buffer_min"], buf)
            self.assertTrue(bool(res["fog_label"]))
            self.assertTrue(bool(res["fog_label_hi"]))
        return _t
    setattr(TestExhaustiveFogAndTransfer, f"test_fog_matrix_{_i:02d}", _mk())

# --- 2. Visibility Formatter ---
_VIS_FMT_CASES = [
    (None, "—"),
    (0, "0 m"),
    (120, "120 m"),
    (499.6, "500 m"),
    (999, "999 m"),
    (1000, "1.0 km"),
    (1500, "1.5 km"),
    (8000, "8.0 km"),
    (12345, "12.3 km"),
]
for _i, (_v, _expected) in enumerate(_VIS_FMT_CASES):
    def _mk(v=_v, exp=_expected):
        def _t(self):
            self.assertEqual(_format_visibility(v), exp)
        return _t
    setattr(TestExhaustiveFogAndTransfer, f"test_vis_fmt_{_i:02d}", _mk())

# --- 3. Station Code Extraction & Config ---
_STATION_CASES = [
    ("CNB", "CNB"),
    ("cnb", "CNB"),
    ("  cnb  ", "CNB"),
    ("Kanpur Central (CNB)", "CNB"),
    ("New Delhi (NDLS)", "NDLS"),
    ("Lucknow (LKO)", "LKO"),
    ("Prayagraj Junction (PRYJ)", "PRYJ"),
    ("Agra Cantt (AGC)", "AGC"),
    ("Etawah Jn (ETW)", "ETW"),
    ("Varanasi Junction (BSB)", "BSB"),
    ("Gorakhpur (GKP)", "GKP"),
    ("Gonda Jn (GD)", "GD"),
    ("Patna Jn (PNBE)", "PNBE"),
    ("Howrah (HWH)", "HWH"),
    ("Mumbai Central (MMCT)", "MMCT"),
    ("Bhopal Jn (BPL)", "BPL"),
    ("Indore (INDB)", "INDB"),
    ("Ujjain (UJN)", "UJN"),
    ("Jaipur (JP)", "JP"),
    ("KSR Bengaluru (SBC)", "SBC"),
    ("", ""),
    ("   ", ""),
    ("XYZ", "XYZ"),
    ("Station (AB12)", "AB12"),
    ("kanpur central (cnb)", "CNB"),
]
for _i, (_raw, _exp) in enumerate(_STATION_CASES):
    def _mk(raw=_raw, exp=_exp):
        def _t(self):
            self.assertEqual(extract_station_code(raw), exp)
            cfg = get_station_config(raw)
            self.assertIsInstance(cfg, dict)
            self.assertIn("same_platform_min", cfg)
        return _t
    setattr(TestExhaustiveFogAndTransfer, f"test_station_code_{_i:02d}", _mk())

# --- 4. Platform Normalization ---
_PLAT_CASES = [
    ("3", "3"),
    ("03", "3"),
    ("PF 3", "3"),
    ("PF 03", "3"),
    ("Platform 3", "3"),
    ("PLATFORM 03", "3"),
    ("Plat 3", "3"),
    ("  pf03  ", "3"),
    ("12", "12"),
    ("012", "12"),
    ("1A", "1A"),
    ("", None),
    ("   ", None),
    (None, None),
]
for _i, (_raw, _exp) in enumerate(_PLAT_CASES):
    def _mk(raw=_raw, exp=_exp):
        def _t(self):
            self.assertEqual(normalize_platform(raw), exp)
        return _t
    setattr(TestExhaustiveFogAndTransfer, f"test_plat_norm_{_i:02d}", _mk())

# --- 5. Transfer Time Grid: 6 profiles x 3 coach pos x 2 vis x 2 platform pairs = 72 tests ---
_PROFILES = ["fast", "standard", "luggage", "senior", "accessible", "wheelchair"]
_COACHES = ["front", "middle", "rear"]
_IDX = 0
for _prof in _PROFILES:
    for _coach in _COACHES:
        for _vis in ("CLEAR", "FOG"):
            for _p1, _p2 in (("3", "3"), ("1", "9")):
                _IDX += 1
                def _mk(prof=_prof, coach=_coach, vis=_vis, p1=_p1, p2=_p2):
                    def _t(self):
                        est = estimate_transfer_time(
                            "CNB", p1, p2,
                            mobility_profile=prof,
                            visibility=vis,
                            coach_position=coach,
                            heavy_luggage=True,
                            fob_outage=True,
                            at_time=datetime(2026, 12, 20, 10, 0, tzinfo=UTC),  # 15:30 IST (non-peak)
                        )
                        self.assertGreater(est.total_mu_min, 0.0)
                        self.assertGreater(est.sigma_min, 0.0)
                        self.assertEqual(est.mobility_multiplier, MOBILITY_MULTIPLIERS[prof])
                        if p1 == p2:
                            self.assertEqual(est.heavy_luggage_min, 0.0)
                            self.assertEqual(est.fob_outage_min, 0.0)
                            self.assertEqual(est.coach_walk_min, 0.0)
                        else:
                            self.assertGreater(est.heavy_luggage_min, 0.0)
                            self.assertGreater(est.fob_outage_min, 0.0)
                            if coach in ("front", "rear"):
                                self.assertGreater(est.coach_walk_min, 0.0)
                            else:
                                self.assertEqual(est.coach_walk_min, 0.0)
                        if vis == "FOG":
                            self.assertEqual(est.fog_crowding_min, 1.5)
                        else:
                            self.assertEqual(est.fog_crowding_min, 0.0)
                    return _t
                setattr(TestExhaustiveFogAndTransfer, f"test_xfer_grid_{_IDX:03d}_{_prof}_{_coach}_{_vis}_{_p1}_{_p2}", _mk())

# --- 6. Peak Hour IST Tests (UTC+05:30) ---
_PEAK_CASES = [
    (2, 0, True),   # 07:30 IST (peak start)
    (3, 0, True),   # 08:30 IST (morning peak)
    (4, 0, True),   # 09:30 IST (peak end)
    (4, 5, False),  # 09:35 IST (after morning peak)
    (7, 30, False), # 13:00 IST (midday non-peak)
    (11, 30, True), # 17:00 IST (evening peak start)
    (12, 30, True), # 18:00 IST (evening peak)
    (14, 0, True),  # 19:30 IST (evening peak end)
    (14, 5, False), # 19:35 IST (after evening peak)
    (20, 0, False), # 01:30 IST (night non-peak)
]
for _i, (_h, _m, _is_peak) in enumerate(_PEAK_CASES):
    def _mk(h=_h, m=_m, pk=_is_peak):
        def _t(self):
            est = estimate_transfer_time(
                "CNB", "1", "5", visibility="CLEAR",
                at_time=datetime(2026, 12, 20, h, m, tzinfo=UTC),
            )
            self.assertEqual(est.fog_crowding_min, 1.5 if pk else 0.0)
        return _t
    setattr(TestExhaustiveFogAndTransfer, f"test_ist_peak_{_i:02d}", _mk())

# --- 7. Mobility Monotonicity Across Hubs ---
for _hub in ("CNB", "NDLS", "LKO", "PRYJ", "AGC", "UNKNOWN_HUB"):
    def _mk(hub=_hub):
        def _t(self):
            times = [
                estimate_transfer_time(hub, "1", "7", mobility_profile=p, fob_outage=True).total_mu_min
                for p in _PROFILES
            ]
            for a, b in zip(times, times[1:]):
                self.assertLessEqual(a, b, f"Non-monotonic transfer at {hub}: {times}")
            # Confirm finite & no NaN
            for val in times:
                self.assertTrue(math.isfinite(val))
        return _t
    setattr(TestExhaustiveFogAndTransfer, f"test_mobility_monotonic_{_hub}", _mk())


if __name__ == "__main__":
    unittest.main()
