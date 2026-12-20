"""Regression tests for live train availability glitch (startDay 0/1/2, error envelopes, retry & caching)."""
from __future__ import annotations

import json
import os
import sys
import unittest
from datetime import datetime, timezone
from pathlib import Path
from unittest.mock import patch

BACKEND_DIR = Path(__file__).resolve().parent.parent
SRC_DIR = BACKEND_DIR / "src"
for p in (str(BACKEND_DIR), str(SRC_DIR)):
    if p not in sys.path:
        sys.path.insert(0, p)

os.environ["MOCK_AWS"] = "true"
os.environ["DISABLE_BACKGROUND_SCHEDULER"] = "true"

from feeds.live_rail_provider import (
    _is_valid_live_payload,
    clear_live_status_cache,
    fetch_live_train_status,
)
from feeds.timetable_service import clear_timetable_cache, fetch_irctc_train_detail


class TestLiveStatusGlitchFixes(unittest.TestCase):
    def setUp(self):
        clear_live_status_cache()
        clear_timetable_cache()

    def test_rejects_http_200_error_and_empty_payloads(self):
        self.assertFalse(_is_valid_live_payload(None))
        self.assertFalse(_is_valid_live_payload({}))
        self.assertFalse(_is_valid_live_payload({"success": False, "error": "Not found"}))
        self.assertFalse(_is_valid_live_payload({"status": False, "message": "Train not running"}))
        self.assertFalse(_is_valid_live_payload({"success": True, "data": {}}))
        self.assertTrue(_is_valid_live_payload({"success": True, "data": {"currentDelayMin": 0, "currentLocation": "CNB"}}))

    def test_irctc_error_envelope_falls_back_to_rapidapi_startday_0_then_1(self):
        """Train running since today (startDay=0) or yesterday (startDay=1) must BOTH be found!"""
        calls: list[tuple[str, dict]] = []

        def fake_fetch(url: str, headers: dict, timeout_sec: float = 10.0, attempts: int = 2):
            calls.append((url, headers))
            if "api.irctc.dev" in url:
                # Simulate HTTP 200 error envelope (previously turned into fake Right Time!)
                return {"success": False, "message": "Temporarily unavailable"}
            if "startDay=0" in url:
                return {"status": False, "message": "Train not started today"}
            if "startDay=1" in url:
                return {
                    "status": True,
                    "data": {
                        "delay": 18,
                        "current_station_name": "Kanpur Central",
                        "platform_number": "4",
                    },
                }
            return None

        with patch.dict(
            os.environ,
            {
                "IRCTC_API_KEY": "irctc-test",
                "RAPIDAPI_KEY": "rapid-test",
                "RAPIDAPI_HOST": "irctc1.p.rapidapi.com",
            },
            clear=False,
        ), patch("feeds.live_rail_provider._fetch_json_with_retry", side_effect=fake_fetch):
            res = fetch_live_train_status("12301", now=datetime(2026, 12, 20, 10, 0, tzinfo=timezone.utc), use_cache=False)

        self.assertIsNotNone(res)
        self.assertEqual(res["source"], "rapidapi_irctc")
        self.assertEqual(res["delay_min"], 18.0)
        self.assertEqual(res["current_station"], "Kanpur Central")
        # Verify Bearer header sent to irctc.dev AND startDay=0 tried before startDay=1
        self.assertEqual(calls[0][1].get("Authorization"), "Bearer irctc-test")
        self.assertIn("startDay=0", calls[1][0])
        self.assertIn("startDay=1", calls[2][0])

    def test_transient_timeout_retries_once_and_succeeds(self):
        attempts_seen = {"n": 0}

        class _FakeResp:
            def __enter__(self):
                return self

            def __exit__(self, *args):
                return False

            def read(self):
                return json.dumps({"success": True, "data": {"currentDelayMin": 7, "currentLocation": "Etawah"}}).encode("utf-8")

        def fake_urlopen(_req, timeout=10.0):
            attempts_seen["n"] += 1
            if attempts_seen["n"] == 1:
                raise TimeoutError("transient timeout")
            return _FakeResp()

        with patch.dict(os.environ, {"IRCTC_API_KEY": "irctc-test", "RAPIDAPI_KEY": ""}, clear=False), patch(
            "urllib.request.urlopen", side_effect=fake_urlopen
        ):
            res = fetch_live_train_status("12004", use_cache=False)

        self.assertEqual(attempts_seen["n"], 2)
        self.assertIsNotNone(res)
        self.assertEqual(res["delay_min"], 7.0)
        self.assertEqual(res["current_station"], "Etawah")

    def test_train_detail_retries_and_caches(self):
        attempts_seen = {"n": 0}

        class _FakeResp:
            def __enter__(self):
                return self

            def __exit__(self, *args):
                return False

            def read(self):
                return json.dumps(
                    {
                        "success": True,
                        "data": {
                            "trainNo": "12301",
                            "trainName": "Rajdhani Express",
                            "stations": [{"code": "HWH", "departure": "16:50"}],
                        },
                    }
                ).encode("utf-8")

        def fake_urlopen(_req, timeout=10.0):
            attempts_seen["n"] += 1
            if attempts_seen["n"] == 1:
                raise TimeoutError("slow scrape")
            return _FakeResp()

        with patch.dict(os.environ, {"IRCTC_API_KEY": "irctc-test"}, clear=False), patch(
            "urllib.request.urlopen", side_effect=fake_urlopen
        ):
            d1 = fetch_irctc_train_detail("12301")
            d2 = fetch_irctc_train_detail("12301")  # served from 10-min cache

        self.assertIsNotNone(d1)
        self.assertEqual(d1, d2)
        self.assertEqual(attempts_seen["n"], 2)  # 1 failed + 1 succeeded, 3rd skipped via cache!


if __name__ == "__main__":
    unittest.main()
