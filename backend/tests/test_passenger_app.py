"""Comprehensive unit & API tests for the Passenger Web App (zero real network calls)."""
from __future__ import annotations

import os
import sys
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path

BACKEND_DIR = Path(__file__).resolve().parent.parent
SRC_DIR = BACKEND_DIR / "src"
for p in (str(BACKEND_DIR), str(SRC_DIR)):
    if p not in sys.path:
        sys.path.insert(0, p)

os.environ["MOCK_AWS"] = "true"
os.environ["DISABLE_BACKGROUND_SCHEDULER"] = "true"

from fastapi.testclient import TestClient

from common.models import CreateTripRequest, Leg1Info, Leg2Info, NotificationConfig
from common.security import SlidingWindowRateLimiter, mask_contact, validate_email, validate_phone
from common.sqlite_repo import SQLiteRepository
from engine.transfer_time import estimate_transfer_time, get_station_config
from feeds.live_rail_provider import LiveRailFeedProvider
from feeds.timetable_service import (
    ist_hhmm_to_utc,
    parse_irctc_search_payload,
    search_stations,
    train_runs_on_date,
    utc_to_ist_hhmm,
)
from handlers.api_handler import create_trip_action
from handlers.scheduler import compute_adaptive_interval_min, run_scheduler_pass, should_auto_complete


# Saved realistic sample payload matching irctc.dev /api/v1/trains/search?from=NDLS&to=GD&date=2026-12-18
SAMPLE_IRCTC_SEARCH_PAYLOAD = {
    "success": True,
    "isLive": False,
    "data": [
        {
            "trainNo": "12556",
            "trainName": "Gorakhdham Superfast Express",
            "from": "NDLS",
            "to": "GD",
            "departure": "21:25",
            "arrival": "07:15",
            "fromStationDayOffset": 0,
            "toStationDayOffset": 1,
            "runningDays": [True, True, True, True, True, True, True],
            "isLive": False,
        },
        {
            "trainNo": "15708",
            "trainName": "Amrapali Express",
            "from": "NDLS",
            "to": "GD",
            "departure": "17:35",
            "arrival": "04:10",
            "fromStationDayOffset": 0,
            "toStationDayOffset": 1,
            "runningDays": {"Mon": True, "Tue": False, "Wed": False, "Thu": False, "Fri": False, "Sat": False, "Sun": False},
            "isLive": False,
        },
        {
            "trainNo": "12554",
            "trainName": "Vaishali Superfast Express",
            "from": "NDLS",
            "to": "GD",
            "departure": "20:40",
            "arrival": "06:30",
            "fromStationDayOffset": 0,
            "toStationDayOffset": 0,  # tests implicit overnight detection
            "runningDays": "1111111",
            "isLive": False,
        },
    ],
}


class TestPassengerApp(unittest.TestCase):
    def test_ist_to_utc_and_overnight_day_offsets(self):
        # 21:25 IST on 2026-12-18 = 15:55 UTC on 2026-12-18
        dep_utc = ist_hhmm_to_utc("2026-12-18", "21:25", day_offset=0)
        self.assertEqual(dep_utc, datetime(2026, 12, 18, 15, 55, tzinfo=timezone.utc))
        self.assertEqual(utc_to_ist_hhmm(dep_utc), "21:25")

        # 07:15 IST next day (day_offset=1) = 01:45 UTC on 2026-12-19
        arr_utc = ist_hhmm_to_utc("2026-12-18", "07:15", day_offset=1)
        self.assertEqual(arr_utc, datetime(2026, 12, 19, 1, 45, tzinfo=timezone.utc))
        self.assertEqual(utc_to_ist_hhmm(arr_utc), "07:15")

    def test_running_days_filtering_and_irctc_search_parser(self):
        # 2026-12-18 is a Friday (weekday=4)
        self.assertTrue(train_runs_on_date([True] * 7, "2026-12-18"))
        self.assertFalse(train_runs_on_date({"Mon": True, "Fri": False}, "2026-12-18"))
        self.assertTrue(train_runs_on_date("1111100", "2026-12-18"))
        self.assertFalse(train_runs_on_date("1111000", "2026-12-18"))

        parsed = parse_irctc_search_payload(SAMPLE_IRCTC_SEARCH_PAYLOAD, "2026-12-18", "NDLS", "GD")
        # Train 15708 only runs on Monday so must be filtered out on Friday 2026-12-18
        nos = [t["train_no"] for t in parsed]
        self.assertEqual(nos, ["12556", "12554"])
        # Train 12554 had toStationDayOffset=0 but 06:30 < 20:40, so overnight +1 day must be inferred
        t12554 = parsed[1]
        self.assertEqual(t12554["to_day_offset"], 1)
        self.assertTrue(t12554["arrival_utc"].startswith("2026-12-19T01:00:00"))
        self.assertFalse(t12554["is_live"])

    def test_unknown_station_uses_generic_default_not_cnb(self):
        cfg = get_station_config("GD")
        self.assertEqual(cfg["code"], "GD")
        self.assertTrue(cfg.get("is_default_profile"))
        self.assertEqual(cfg["default_unknown_platform_min"], 6.5)

        est = estimate_transfer_time("GD", from_platform="1", to_platform="3", mobility_profile="senior")
        self.assertGreater(est.total_mu_min, 5.0)
        self.assertEqual(est.mobility_multiplier, 1.35)

        # Station autocomplete finds Gonda & Hindi query
        self.assertTrue(any(s["code"] == "GD" for s in search_stations("gonda")))
        self.assertTrue(any(s["code"] == "CNB" for s in search_stations("कानपुर")))

    def test_honest_live_provider_never_silently_simulates_in_passenger_mode(self):
        old_irctc = os.environ.pop("IRCTC_API_KEY", None)
        old_rapid = os.environ.pop("RAPIDAPI_KEY", None)
        old_url = os.environ.pop("RAIL_API_URL", None)
        try:
            now = datetime.now(timezone.utc)
            req = CreateTripRequest(
                leg1=Leg1Info(train_id="12556", origin="NDLS", interchange="GD", scheduled_arrival=now + timedelta(hours=3)),
                leg2=Leg2Info(train_id="15010", interchange="GD", destination="GKP", scheduled_departure=now + timedelta(hours=3, minutes=30)),
                demo_scenario="live_irctc",
                auto_monitor=True,
                consent_given=True,
            )
            detail = create_trip_action(req)
            provider = LiveRailFeedProvider(strict_honest=True)
            pkt, _ = provider.get_telemetry(detail.trip, tick=1)
            self.assertEqual(pkt.data_mode, "TIMETABLE_ONLY")
            self.assertFalse(pkt.is_live_data)
            self.assertEqual(pkt.leg1_reported_delay_min, 0.0)
        finally:
            if old_irctc is not None:
                os.environ["IRCTC_API_KEY"] = old_irctc
            if old_rapid is not None:
                os.environ["RAPIDAPI_KEY"] = old_rapid
            if old_url is not None:
                os.environ["RAIL_API_URL"] = old_url

    def test_sqlite_persistence_private_token_and_alert_dedupe(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            db_file = Path(tmpdir) / "test_fog.db"
            repo1 = SQLiteRepository(db_file)
            now = datetime.now(timezone.utc)
            req = CreateTripRequest(
                leg1=Leg1Info(train_id="12004", origin="NDLS", interchange="CNB", scheduled_arrival=now + timedelta(hours=2)),
                leg2=Leg2Info(train_id="12380", interchange="CNB", destination="LKO", scheduled_departure=now + timedelta(hours=2, minutes=25)),
                auto_monitor=True,
                consent_given=True,
                notification=NotificationConfig(channel="whatsapp", target="+919876543210", language="hi"),
            )
            created = create_trip_action(req, repo=repo1)
            token = created.trip.access_token
            self.assertIsNotNone(token)
            self.assertGreater(len(token), 12)

            # Re-open fresh SQLiteRepository instance to verify persistence across restarts
            repo2 = SQLiteRepository(db_file)
            fetched = repo2.get_trip_by_token(token)
            self.assertIsNotNone(fetched)
            self.assertEqual(fetched.trip_id, created.trip.trip_id)
            self.assertEqual(fetched.notification.language, "hi")

            # Alert idempotency dedupe persists across restarts
            self.assertTrue(repo2.try_claim_alert_idempotency(fetched.trip_id, "tick-1-AT_RISK"))
            self.assertFalse(repo2.try_claim_alert_idempotency(fetched.trip_id, "tick-1-AT_RISK"))

    def test_adaptive_scheduler_polling_and_auto_completion(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            repo = SQLiteRepository(Path(tmpdir) / "sched.db")
            now = datetime(2026, 12, 18, 12, 0, tzinfo=timezone.utc)

            # Active trip 30 minutes away -> should poll every 2 min
            from common.models import TripState

            near_trip = TripState(
                trip_id="trp_near01",
                status="ACTIVE",
                auto_monitor=True,
                consent_given=True,
                next_poll_at=now - timedelta(minutes=1),
                leg1=Leg1Info(train_id="12004", origin="NDLS", interchange="CNB", scheduled_arrival=now + timedelta(minutes=30)),
                leg2=Leg2Info(train_id="12380", interchange="CNB", destination="LKO", scheduled_departure=now + timedelta(minutes=55)),
                notification=NotificationConfig(),
                created_at=now - timedelta(minutes=10),
                updated_at=now - timedelta(minutes=5),
            )
            repo.save_trip(near_trip)

            # Already ended trip (leg2 departed 2 hours ago, still marked ACTIVE) -> scheduler should auto-complete it
            old_trip = TripState(
                trip_id="trp_old01",
                status="ACTIVE",
                auto_monitor=True,
                consent_given=True,
                leg1=Leg1Info(train_id="12180", origin="AF", interchange="CNB", scheduled_arrival=now - timedelta(hours=3)),
                leg2=Leg2Info(train_id="12380", interchange="CNB", destination="LKO", scheduled_departure=now - timedelta(hours=2)),
                notification=NotificationConfig(),
                created_at=now - timedelta(hours=5),
                updated_at=now - timedelta(hours=4),
            )
            repo.save_trip(old_trip)
            self.assertTrue(should_auto_complete(old_trip, now))

            summary = run_scheduler_pass(repo=repo, now=now)
            self.assertEqual(summary["checked"], 2)
            self.assertEqual(summary["completed"], 1)
            self.assertEqual(summary["evaluated"], 1)

            reloaded_old = repo.get_trip(old_trip.trip_id)
            self.assertEqual(reloaded_old.status, "COMPLETED")

            reloaded_near = repo.get_trip(near_trip.trip_id)
            interval = compute_adaptive_interval_min(reloaded_near, None, now)
            self.assertEqual(interval, 2)
            self.assertIsNotNone(reloaded_near.next_poll_at)

    def test_security_validators_masking_and_rate_limiter(self):
        ok, norm = validate_phone("9876543210")
        self.assertTrue(ok)
        self.assertEqual(norm, "+919876543210")

        ok_bad, _ = validate_phone("123")
        self.assertFalse(ok_bad)

        ok_e, norm_e = validate_email("User@Example.COM")
        self.assertTrue(ok_e)
        self.assertEqual(norm_e, "user@example.com")

        self.assertNotIn("987654", mask_contact("+919876543210"))
        self.assertTrue(mask_contact("+919876543210").endswith("3210"))
        self.assertEqual(mask_contact("alice@example.com"), "al***@example.com")

        rl = SlidingWindowRateLimiter()
        self.assertTrue(rl.allow("ip1:test", max_requests=2, window_seconds=60)[0])
        self.assertTrue(rl.allow("ip1:test", max_requests=2, window_seconds=60)[0])
        allowed, retry = rl.allow("ip1:test", max_requests=2, window_seconds=60)
        self.assertFalse(allowed)
        self.assertGreaterEqual(retry, 1)

    def test_fastapi_passenger_endpoints_end_to_end(self):
        import local_server

        client = TestClient(local_server.app)

        # HTML routes
        r_home = client.get("/")
        self.assertEqual(r_home.status_code, 200)
        self.assertIn("Never miss a connecting train", r_home.text)

        r_adv = client.get("/advanced")
        self.assertEqual(r_adv.status_code, 200)
        self.assertIn("DEMO / TECHNICAL VIEW", r_adv.text)

        # Autocomplete & Schedule & Backups
        r_st = client.get("/api/stations?q=kanpur")
        self.assertEqual(r_st.status_code, 200)
        self.assertTrue(any(m["code"] == "CNB" for m in r_st.json()["matches"]))

        r_tr = client.get("/api/trains/lookup?q=12004")
        self.assertEqual(r_tr.status_code, 200)
        self.assertEqual(r_tr.json()["trains"][0]["trainNo"], "12004")

        r_sch = client.get("/api/trains/12004/schedule?date=2026-12-18")
        self.assertEqual(r_sch.status_code, 200)
        self.assertTrue(r_sch.json()["found"])
        self.assertEqual(r_sch.json()["train"]["departure_ist"], "06:10")

        r_bk = client.get("/api/backups?from=CNB&to=LKO&date=2026-12-18&after=17:00")
        self.assertEqual(r_bk.status_code, 200)
        self.assertIn("backups", r_bk.json())

        # Honest Test Alert (Twilio unconfigured -> sent=False with clear explanation, never lies)
        from unittest.mock import patch

        with patch.dict(
            os.environ,
            {
                "TWILIO_ACCOUNT_SID": "",
                "TWILIO_AUTH_TOKEN": "",
                "CALLMEBOT_API_KEY": "",
            },
            clear=False,
        ):
            r_test = client.post(
                "/api/alerts/test",
                json={"channel": "whatsapp", "target": "+919876543210", "language": "en"},
            )
            self.assertEqual(r_test.status_code, 200)
            body = r_test.json()
            self.assertFalse(body["sent"])
            self.assertIn("not configured", body["reason"].lower())

        # Create -> Get by token -> Patch -> Delete
        now = datetime.now(timezone.utc)
        r_create = client.post(
            "/api/trips",
            json={
                "leg1": {
                    "train_id": "12004",
                    "origin": "NDLS",
                    "interchange": "Kanpur Central (CNB)",
                    "scheduled_arrival": (now + timedelta(hours=2)).isoformat(),
                },
                "leg2": {
                    "train_id": "12380",
                    "interchange": "Kanpur Central (CNB)",
                    "destination": "Lucknow (LKO)",
                    "scheduled_departure": (now + timedelta(hours=2, minutes=25)).isoformat(),
                },
                "mobility_profile": "senior",
                "demo_scenario": "live_irctc",
                "travel_date": "2026-12-18",
                "consent_given": True,
                "auto_monitor": True,
                "notification": {"channel": "whatsapp", "target": "+919876543210", "language": "hi"},
            },
        )
        self.assertEqual(r_create.status_code, 201)
        token = r_create.json()["trip"]["access_token"]
        self.assertTrue(token)

        r_page = client.get(f"/trip/{token}")
        self.assertEqual(r_page.status_code, 200)

        r_get = client.get(f"/api/trips/{token}")
        self.assertEqual(r_get.status_code, 200)
        self.assertEqual(r_get.json()["trip"]["data_mode"], "TIMETABLE_ONLY")

        r_patch = client.patch(f"/api/trips/{token}", json={"notification_language": "en"})
        self.assertEqual(r_patch.status_code, 200)
        self.assertEqual(r_patch.json()["trip"]["notification"]["language"], "en")

        r_del = client.delete(f"/api/trips/{token}")
        self.assertEqual(r_del.status_code, 200)
        self.assertEqual(r_del.json()["status"], "COMPLETED")

    def test_interchange_day_offset_and_exact_station_match_12301_12183(self):
        from unittest.mock import patch
        from feeds.timetable_service import get_train_schedule

        detail_12301 = {
            "trainNo": "12301",
            "trainName": "RAJDHANI EXPRES",
            "originCode": "HWH",
            "destinationCode": "NDLS",
            "runningDays": ["Mon", "Tue", "Wed", "Thu", "Fri", "Sat"],
            "stations": [
                {"seq": 1, "code": "HWH", "name": "HOWRAH JN", "arrival": "", "departure": "16:50", "day": None},
                {"seq": 5, "code": "GAYA", "name": "GAYA JN", "arrival": "22:32", "departure": "22:35", "day": None},
                {"seq": 6, "code": "DDU", "name": "DDU JN", "arrival": "00:43", "departure": "00:50", "day": None},
                {"seq": 7, "code": "PRYJ", "name": "PRAYAGRAJ JN", "arrival": "02:40", "departure": "02:42", "day": None},
                {"seq": 8, "code": "CNB", "name": "KANPUR CENTRAL", "arrival": "04:45", "departure": "04:50", "day": None},
                {"seq": 9, "code": "NDLS", "name": "NEW DELHI", "arrival": "10:05", "departure": "", "day": None},
            ],
        }
        detail_12183 = {
            "trainNo": "12183",
            "trainName": "BPL MBDP SF EXP",
            "originCode": "BPL",
            "destinationCode": "MBDP",
            "runningDays": ["Tue", "Fri", "Sun"],
            "stations": [
                {"seq": 1, "code": "BPL", "name": "BHOPAL JN.", "arrival": "", "departure": "19:15", "day": None},
                {"seq": 5, "code": "VGLJ", "name": "JHANSI JN", "arrival": "23:05", "departure": "23:10", "day": None},
                {"seq": 6, "code": "ORAI", "name": "ORAI", "arrival": "00:23", "departure": "00:25", "day": None},
                {"seq": 7, "code": "CNB", "name": "KANPUR CENTRAL", "arrival": "03:50", "departure": "03:55", "day": None},
                {"seq": 8, "code": "LKO", "name": "LUCKNOW JN.", "arrival": "05:25", "departure": "05:35", "day": None},
            ],
        }

        def fake_detail(train_no: str):
            return detail_12301 if train_no == "12301" else detail_12183

        with patch.dict(os.environ, {"IRCTC_API_KEY": "test-key"}, clear=False):
            with patch("feeds.timetable_service.fetch_irctc_train_detail", side_effect=fake_detail):
                # 12301 arrives CNB Sunday 2026-12-20 04:45 (departed HWH Saturday 2026-12-19) -> RUNS!
                s1 = get_train_schedule("12301", "2026-12-20", to_station="CNB")
                self.assertTrue(s1["runs_on_date"])
                self.assertFalse(s1["runs_at_origin_on_date"])
                self.assertEqual(s1["origin_departure_date"], "2026-12-19")
                self.assertEqual(s1["station_day_offset_from_origin"], 1)
                self.assertEqual(s1["train"]["to_station"], "CNB")
                self.assertEqual(s1["train"]["arrival_ist"], "04:45")
                self.assertEqual(s1["train"]["to_day_offset"], 0)
                self.assertTrue(s1["train"]["to_station_matched"])

                # 12183 at CNB strictly matches CNB (03:55), NOT ORAI (00:25) or LKO (05:35)
                s2_sun = get_train_schedule("12183", "2026-12-20", from_station="CNB", to_station="LKO")
                self.assertEqual(s2_sun["train"]["from_station"], "CNB")
                self.assertEqual(s2_sun["train"]["departure_ist"], "03:55")
                self.assertEqual(s2_sun["station_day_offset_from_origin"], 1)
                self.assertFalse(s2_sun["runs_on_date"])  # Sat 2026-12-19 BPL not in [Tue, Fri, Sun]

                # Next day Monday 2026-12-21 at CNB (departed BPL Sunday 2026-12-20) -> RUNS!
                s2_mon = get_train_schedule("12183", "2026-12-21", from_station="CNB", to_station="LKO")
                self.assertTrue(s2_mon["runs_on_date"])
                self.assertEqual(s2_mon["origin_departure_date"], "2026-12-20")
                self.assertEqual(s2_mon["train"]["departure_ist"], "03:55")

    def test_station_name_without_parens_and_alt_api_keys_12183_cnb(self):
        from unittest.mock import patch
        from feeds.timetable_service import extract_station_code, get_train_schedule

        self.assertEqual(extract_station_code("Kanpur Central"), "CNB")
        self.assertEqual(extract_station_code("New Delhi"), "NDLS")
        self.assertEqual(extract_station_code("cnb"), "CNB")

        # Heterogeneous API response keys: stationCode / arrivalTime / departureTime
        detail_alt = {
            "trainNo": "12183",
            "trainName": "BPL MBDP SF EXP",
            "originCode": "BPL",
            "destinationCode": "MBDP",
            "runningDays": ["Tue", "Fri", "Sun"],
            "stations": [
                {"seq": 1, "stationCode": "BPL", "stationName": "Bhopal", "arrivalTime": "", "departureTime": "19:15", "day": 1},
                {"seq": 6, "stationCode": "ORAI", "stationName": "Orai", "arrivalTime": "03:50", "departureTime": "03:55", "day": 2},
                {"seq": 7, "stationCode": "CNB", "stationName": "Kanpur Central", "arrivalTime": "05:25", "departureTime": "05:30", "day": 2},
                {"seq": 8, "stationCode": "MBDP", "stationName": "Pratapgarh", "arrivalTime": "09:10", "departureTime": "", "day": 2},
            ],
        }
        with patch.dict(os.environ, {"IRCTC_API_KEY": "test-key"}, clear=False):
            with patch("feeds.timetable_service.fetch_irctc_train_detail", return_value=detail_alt):
                res = get_train_schedule("12183", "2026-12-20", from_station="Kanpur Central", to_station="MBDP")
                self.assertEqual(res["train"]["from_station"], "CNB")
                self.assertEqual(res["train"]["departure_ist"], "05:30")
                self.assertTrue(res["train"]["from_station_matched"])
                self.assertEqual(res["origin_departure_date"], "2026-12-19")
                self.assertFalse(res["runs_on_date"])  # Sat 2026-12-19 not in [Tue, Fri, Sun]

                res_miss = get_train_schedule("12183", "2026-12-20", from_station="INDB", to_station="MBDP")
                self.assertFalse(res_miss["train"]["from_station_matched"])

        # Built-in catalog fallback validates arrival day offset at destination (12301 Sun 20-12-2026 -> Sat 19-12-2026 HWH)
        with patch.dict(os.environ, {"IRCTC_API_KEY": ""}, clear=False):
            cat_sun = get_train_schedule("12301", "2026-12-20", to_station="New Delhi")
            self.assertTrue(cat_sun["runs_on_date"])
            self.assertEqual(cat_sun["origin_departure_date"], "2026-12-19")
            cat_mon = get_train_schedule("12301", "2026-12-21", to_station="New Delhi")
            self.assertFalse(cat_mon["runs_on_date"])
            self.assertEqual(cat_mon["origin_departure_date"], "2026-12-20")

    def test_fog_visibility_classifier(self):
        from feeds.weather_service import classify_fog

        self.assertEqual(classify_fog(120, 45)["fog_level"], "VERY_DENSE_FOG")
        self.assertTrue(classify_fog(120, 45)["is_fog"])
        self.assertEqual(classify_fog(350, 45)["fog_level"], "DENSE_FOG")
        self.assertEqual(classify_fog(750, 45)["fog_level"], "MODERATE_FOG")
        self.assertEqual(classify_fog(1500, 0)["fog_level"], "LIGHT_FOG")
        self.assertEqual(classify_fog(5000, 45)["fog_level"], "LIGHT_FOG")
        self.assertEqual(classify_fog(8000, 0)["fog_level"], "CLEAR")
        self.assertFalse(classify_fog(8000, 0)["is_fog"])


if __name__ == "__main__":
    unittest.main()
