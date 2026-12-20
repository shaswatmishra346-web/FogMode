"""Exhaustive edge-case tests for Timetable, IST/UTC Conversion, Live Rail Parsers & Lookup."""
from __future__ import annotations

import math
import os
import sys
import unittest
from datetime import datetime, timezone
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "src"))

from feeds.live_rail_provider import (
    _build_irctc_live_url,
    _is_valid_live_payload,
    _safe_float,
)
from feeds.timetable_service import (
    _compute_stops_with_day_offsets,
    get_train_schedule,
    ist_hhmm_to_utc,
    lookup_trains,
    parse_irctc_search_payload,
    search_stations,
    train_runs_on_date,
    utc_to_ist_hhmm,
)


class TestExhaustiveTimetableAndLive(unittest.TestCase):
    pass


# --- 1. train_runs_on_date across all 7 days x multiple formats (35 tests) ---
_WEEK_DATES = [
    ("2026-12-14", 0, "Mon"),
    ("2026-12-15", 1, "Tue"),
    ("2026-12-16", 2, "Wed"),
    ("2026-12-17", 3, "Thu"),
    ("2026-12-18", 4, "Fri"),
    ("2026-12-19", 5, "Sat"),
    ("2026-12-20", 6, "Sun"),
]
for _d, _wd, _name in _WEEK_DATES:
    def _mk_bool(d=_d, wd=_wd):
        return lambda self: self.assertEqual(train_runs_on_date([i == wd for i in range(7)], d), True)
    def _mk_bool_off(d=_d, wd=_wd):
        return lambda self: self.assertEqual(train_runs_on_date([i != wd for i in range(7)], d), False)
    def _mk_str(d=_d, wd=_wd):
        pat = "".join("1" if i == wd else "0" for i in range(7))
        return lambda self: self.assertTrue(train_runs_on_date(pat, d))
    def _mk_yn(d=_d, wd=_wd):
        pat = "".join("Y" if i != wd else "N" for i in range(7))
        return lambda self: self.assertFalse(train_runs_on_date(pat, d))
    def _mk_dict(d=_d, nm=_name):
        return lambda self: self.assertTrue(train_runs_on_date({nm: True}, d))
    setattr(TestExhaustiveTimetableAndLive, f"test_runs_bool_on_{_name}", _mk_bool())
    setattr(TestExhaustiveTimetableAndLive, f"test_runs_bool_off_{_name}", _mk_bool_off())
    setattr(TestExhaustiveTimetableAndLive, f"test_runs_bin_str_{_name}", _mk_str())
    setattr(TestExhaustiveTimetableAndLive, f"test_runs_yn_str_{_name}", _mk_yn())
    setattr(TestExhaustiveTimetableAndLive, f"test_runs_dict_{_name}", _mk_dict())

# Edge formats for train_runs_on_date (8 tests)
for _i, (_rd, _dt, _exp) in enumerate([
    (None, "2026-12-20", True),
    (["MON", "WED", "FRI"], "2026-12-14", True),
    (["MON", "WED", "FRI"], "2026-12-15", False),
    ("1111111", "bad-date", True),
    ([1, 0, 1, 0, 1, 0, 1], "2026-12-14", True),
    ([1, 0, 1, 0, 1, 0, 1], "2026-12-15", False),
    ({"Mon": "Y", "Tue": "N"}, "2026-12-14", True),
    ({"Mon": "Y", "Tue": "N"}, "2026-12-15", False),
]):
    def _mk(rd=_rd, dt=_dt, exp=_exp):
        return lambda self: self.assertEqual(train_runs_on_date(rd, dt), exp)
    setattr(TestExhaustiveTimetableAndLive, f"test_runs_edge_{_i:02d}", _mk())

# --- 2. IST <-> UTC round-trip across 24 hours x 3 day offsets (36 tests) ---
for _h in (0, 1, 4, 5, 6, 9, 12, 15, 17, 18, 22, 23):
    for _off in (0, 1, 2):
        _hhmm = f"{_h:02d}:{(15 + _h) % 60:02d}"
        def _mk(hhmm=_hhmm, off=_off):
            def _t(self):
                dt = ist_hhmm_to_utc("2026-12-31", hhmm, day_offset=off)
                self.assertEqual(dt.tzinfo, timezone.utc)
                self.assertEqual(utc_to_ist_hhmm(dt), hhmm)
            return _t
        setattr(TestExhaustiveTimetableAndLive, f"test_ist_utc_rt_{_h:02d}_d{_off}", _mk())

# --- 3. _safe_float exhaustive (24 tests) ---
_SAFE_FLOAT_CASES = [
    (0, 0.0), (15, 15.0), (22.5, 22.5), (-10, 0.0), (2000, 1440.0),
    ("0", 0.0), ("42", 42.0), ("15 min", 15.0), ("+25 min late", 25.0),
    ("1.5", 1.5), ("On Time", 0.0), ("Right Time", 0.0), ("N/A", 0.0),
    ("", 0.0), ("   ", 0.0), (None, 0.0), (True, 0.0), (False, 0.0),
    (float("nan"), 0.0), (float("inf"), 0.0), (float("-inf"), 0.0),
    ("Delay: 120 mins", 120.0), ("-25", 0.0), ("99999", 1440.0),
]
for _i, (_val, _exp) in enumerate(_SAFE_FLOAT_CASES):
    def _mk(val=_val, exp=_exp):
        return lambda self: self.assertEqual(_safe_float(val, 0.0), exp)
    setattr(TestExhaustiveTimetableAndLive, f"test_safe_float_{_i:02d}", _mk())

# --- 4. _is_valid_live_payload exhaustive (16 tests) ---
_VALID_PAYLOAD_CASES = [
    (None, False), ("str", False), (123, False), ([], False), ({}, False),
    ({"success": False}, False), ({"status": False}, False),
    ({"error": "boom"}, False), ({"success": True, "data": {}}, False),
    ({"success": True, "data": {"msg": "hello"}}, False),
    ({"success": True, "data": {"currentDelayMin": 0}}, True),
    ({"success": True, "data": {"currentLocation": "CNB"}}, True),
    ({"status": True, "data": {"delay": 15}}, True),
    ({"status": True, "data": {"position": "Near Agra"}}, True),
    ({"currentDelayMin": 5, "locationStatus": "running"}, True),
    ({"data": {"stops": [{"stationName": "CNB"}]}}, True),
]
for _i, (_p, _exp) in enumerate(_VALID_PAYLOAD_CASES):
    def _mk(p=_p, exp=_exp):
        return lambda self: self.assertEqual(_is_valid_live_payload(p), exp)
    setattr(TestExhaustiveTimetableAndLive, f"test_valid_live_payload_{_i:02d}", _mk())

# --- 5. _build_irctc_live_url variants (6 tests) ---
_URL_CASES = [
    ("https://api.irctc.dev", "/api/v1/live/{train_no}", "12301", None, "https://api.irctc.dev/api/v1/live/12301"),
    ("https://api.irctc.dev", "/api/v1/live/{trainNo}", "12004", None, "https://api.irctc.dev/api/v1/live/12004"),
    ("https://api.irctc.dev", "/api/v1/live/{train_no}?d={date}", "12301", "2026-12-20", "https://api.irctc.dev/api/v1/live/12301?d=2026-12-20"),
    ("https://api.irctc.dev", "/api/v1/live/status", "12301", None, "https://api.irctc.dev/api/v1/live/status?train_no=12301"),
    ("https://api.irctc.dev", "/api/v1/live/status?fmt=json", "12301", None, "https://api.irctc.dev/api/v1/live/status?fmt=json&train_no=12301"),
    ("https://api.irctc.dev", "api/v1/live/{train_no}", "04214", None, "https://api.irctc.dev/api/v1/live/04214"),
]
for _i, (_b, _path, _tr, _dt, _exp) in enumerate(_URL_CASES):
    def _mk(b=_b, path=_path, tr=_tr, dt=_dt, exp=_exp):
        return lambda self: self.assertEqual(_build_irctc_live_url(b, path, tr, dt), exp)
    setattr(TestExhaustiveTimetableAndLive, f"test_build_live_url_{_i:02d}", _mk())

# --- 6. Station Search & Train Lookup (20 tests) ---
for _i, _q in enumerate(["", "CNB", "cnb", "kanpur", "नई", "NDLS", "delhi", "LKO", "lucknow", "PRYJ", "mumbai", "kolkata"]):
    def _mk(q=_q):
        def _t(self):
            res = search_stations(q, limit=10)
            self.assertIsInstance(res, list)
            if q in ("", "CNB", "kanpur", "NDLS", "LKO", "PRYJ"):
                self.assertGreater(len(res), 0)
        return _t
    setattr(TestExhaustiveTimetableAndLive, f"test_search_station_{_i:02d}", _mk())

for _i, _q in enumerate(["", "12301", "12004", "rajdhani", "shatabdi", "vande", "12556", "zzzz_none"]):
    def _mk(q=_q):
        def _t(self):
            res = lookup_trains(q, limit=10)
            self.assertIsInstance(res, list)
            if q == "zzzz_none":
                self.assertEqual(len(res), 0)
            else:
                self.assertGreater(len(res), 0)
        return _t
    setattr(TestExhaustiveTimetableAndLive, f"test_lookup_train_{_i:02d}", _mk())

# --- 7. Stop Day-Offset Tracking (5 tests) ---
setattr(TestExhaustiveTimetableAndLive, "test_stops_single_midnight", lambda self: self.assertEqual(
    [s["_arr_day_offset"] for s in _compute_stops_with_day_offsets([
        {"code": "A", "departure": "22:00"},
        {"code": "B", "arrival": "01:00", "departure": "01:05"},
        {"code": "C", "arrival": "06:00"},
    ])], [0, 1, 1]
))
setattr(TestExhaustiveTimetableAndLive, "test_stops_double_midnight", lambda self: self.assertEqual(
    [s["_arr_day_offset"] for s in _compute_stops_with_day_offsets([
        {"code": "A", "departure": "21:00"},
        {"code": "B", "arrival": "05:00", "departure": "05:10"},
        {"code": "C", "arrival": "23:30", "departure": "23:40"},
        {"code": "D", "arrival": "06:30"},
    ])], [0, 1, 1, 2]
))
setattr(TestExhaustiveTimetableAndLive, "test_stops_explicit_days", lambda self: self.assertEqual(
    [s["_arr_day_offset"] for s in _compute_stops_with_day_offsets([
        {"code": "A", "departure": "16:50", "day": 1},
        {"code": "B", "arrival": "04:45", "departure": "04:50", "day": 2},
        {"code": "C", "arrival": "10:05", "day": 2},
    ])], [0, 1, 1]
))
setattr(TestExhaustiveTimetableAndLive, "test_stops_halt_crosses_midnight", lambda self: self.assertEqual(
    _compute_stops_with_day_offsets([
        {"code": "A", "departure": "20:00"},
        {"code": "B", "arrival": "23:55", "departure": "00:05"},
        {"code": "C", "arrival": "03:00"},
    ])[1]["_dep_day_offset"], 1
))
def _test_parse_search_empty(self):
    self.assertEqual(parse_irctc_search_payload({}, "2026-12-20"), [])
    self.assertEqual(parse_irctc_search_payload([], "2026-12-20"), [])


setattr(TestExhaustiveTimetableAndLive, "test_parse_search_empty_and_dict", _test_parse_search_empty)

# --- 8. Catalog schedule across popular trains (6 tests) ---
for _tno, _d, _exp in [
    ("12301", "2026-12-19", True),   # Sat HWH runs
    ("12301", "2026-12-20", False),  # Sun HWH does not run
    ("12103", "2026-12-22", True),   # Tue Pune runs
    ("12103", "2026-12-20", False),  # Sun Pune does not run
    ("22436", "2026-12-17", False),  # Thu Vande Bharat NDLS-BSB skips Thu
    ("22436", "2026-12-18", True),   # Fri runs
]:
    def _mk(tno=_tno, d=_d, exp=_exp):
        def _t(self):
            with patch.dict(os.environ, {"IRCTC_API_KEY": ""}, clear=False):
                res = get_train_schedule(tno, d)
            self.assertTrue(res["found"])
            self.assertEqual(res["runs_on_date"], exp)
        return _t
    setattr(TestExhaustiveTimetableAndLive, f"test_catalog_runs_{_tno}_{_d}", _mk())


if __name__ == "__main__":
    unittest.main()
