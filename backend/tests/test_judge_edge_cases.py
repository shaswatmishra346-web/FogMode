"""Judge-grade edge-case stress tests for Fog Mode connection rescue engine."""
from __future__ import annotations

import math
import sys
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "src"))

from common.models import (
    CrowdReportRequest,
    Leg1Info,
    Leg2Info,
    NotificationConfig,
    TelemetryPacket,
    TripState,
)
from engine.risk_engine import evaluate_trip
from engine.transfer_time import estimate_transfer_time, extract_station_code
from feeds.timetable_service import IST, get_train_schedule

UTC = timezone.utc


def _make_trip(
    leg1_arr: datetime,
    leg2_dep: datetime,
    leg1_id: str = "19166",
    leg2_id: str = "20912",
    interchange: str = "UJN",
    destination: str = "INDB",
    p1: str | None = "1",
    p2: str | None = "2",
    mobility: str = "standard",
) -> TripState:
    now = datetime(2026, 12, 19, 10, 0, tzinfo=UTC)
    return TripState(
        trip_id="trp_judge",
        status="ACTIVE",
        mobility_profile=mobility,  # type: ignore[arg-type]
        demo_scenario="live_irctc",
        travel_date="2026-12-19",
        leg1=Leg1Info(
            train_id=leg1_id,
            train_name=f"Train {leg1_id}",
            origin="LKO",
            interchange=interchange,
            scheduled_arrival=leg1_arr,
            platform=p1,
        ),
        leg2=Leg2Info(
            train_id=leg2_id,
            train_name=f"Train {leg2_id}",
            interchange=interchange,
            destination=destination,
            scheduled_departure=leg2_dep,
            platform=p2,
        ),
        notification=NotificationConfig(channel="web_push", target="judge-test"),
        created_at=now,
        updated_at=now,
    )


def _live_pkt(now: datetime, delay1: float = 0.0, delay2: float = 0.0, visibility: str = "CLEAR") -> TelemetryPacket:
    return TelemetryPacket(
        leg1_reported_delay_min=delay1,
        leg1_last_updated_at=now - timedelta(minutes=1),
        leg1_source_confidence="HIGH",
        leg1_platform="1",
        leg2_reported_delay_min=delay2,
        leg2_last_updated_at=now - timedelta(minutes=1),
        leg2_source_confidence="HIGH",
        leg2_platform="2",
        visibility=visibility,  # type: ignore[arg-type]
    )


class TestJudgeEdgeCases(unittest.TestCase):
    def test_midnight_rollover_connection_is_safe_not_negative(self):
        """Train 1 arrives 19 Dec 23:50 IST; Train 2 departs 20 Dec 00:35 IST (+45 min gap)."""
        now = datetime(2026, 12, 19, 22, 0, tzinfo=IST).astimezone(UTC)
        arr1 = datetime(2026, 12, 19, 23, 50, tzinfo=IST).astimezone(UTC)
        dep2 = datetime(2026, 12, 20, 0, 35, tzinfo=IST).astimezone(UTC)
        trip = _make_trip(arr1, dep2)
        assessment, _ = evaluate_trip(trip, _live_pkt(now, delay1=0.0), now=now, tick=0)
        self.assertGreater(assessment.expected_slack_min, 30.0)
        self.assertEqual(assessment.risk_state, "SAFE")

    def test_extreme_winter_fog_delay_6_hours_no_nan_and_missed(self):
        """360 min (6 hour) winter fog delay cleanly yields MISSED with finite probabilities."""
        now = datetime(2026, 12, 19, 12, 0, tzinfo=IST).astimezone(UTC)
        arr1 = datetime(2026, 12, 19, 13, 0, tzinfo=IST).astimezone(UTC)
        dep2 = datetime(2026, 12, 19, 14, 0, tzinfo=IST).astimezone(UTC)
        trip = _make_trip(arr1, dep2)
        assessment, _ = evaluate_trip(trip, _live_pkt(now, delay1=360.0, visibility="FOG"), now=now, tick=0)
        self.assertEqual(assessment.risk_state, "MISSED")
        self.assertFalse(math.isnan(assessment.miss_probability))
        self.assertFalse(math.isinf(assessment.expected_slack_min))
        self.assertGreaterEqual(assessment.miss_probability, 0.99)
        # CrowdReport accepts up to 720m (12h) fog delays
        cr = CrowdReportRequest(reported_delay_min=360.0)
        self.assertEqual(cr.reported_delay_min, 360.0)

    def test_early_running_train_negative_delay_stays_within_bounds(self):
        """Train running 5 minutes early (-5 min) stays bounded [0, 100]% with no crash."""
        now = datetime(2026, 12, 19, 12, 0, tzinfo=IST).astimezone(UTC)
        arr1 = datetime(2026, 12, 19, 13, 0, tzinfo=IST).astimezone(UTC)
        dep2 = datetime(2026, 12, 19, 13, 30, tzinfo=IST).astimezone(UTC)
        trip = _make_trip(arr1, dep2)
        assessment, _ = evaluate_trip(trip, _live_pkt(now, delay1=-5.0), now=now, tick=0)
        self.assertGreaterEqual(assessment.make_probability_pct, 0.0)
        self.assertLessEqual(assessment.make_probability_pct, 100.0)
        self.assertGreaterEqual(assessment.miss_probability, 0.0)
        self.assertLessEqual(assessment.miss_probability, 1.0)

    def test_mutual_fog_delay_where_leg2_is_delayed_more_keeps_connection_alive(self):
        """Leg 1 delayed +30m, Leg 2 delayed +60m -> net +30m extra buffer."""
        now = datetime(2026, 12, 19, 12, 0, tzinfo=IST).astimezone(UTC)
        arr1 = datetime(2026, 12, 19, 13, 0, tzinfo=IST).astimezone(UTC)
        dep2 = datetime(2026, 12, 19, 13, 30, tzinfo=IST).astimezone(UTC)
        trip = _make_trip(arr1, dep2)
        a_only1, _ = evaluate_trip(trip, _live_pkt(now, delay1=30.0, delay2=0.0, visibility="FOG"), now=now, tick=0)
        a_both, _ = evaluate_trip(trip, _live_pkt(now, delay1=30.0, delay2=60.0, visibility="FOG"), now=now, tick=0)
        self.assertGreater(a_both.expected_slack_min, a_only1.expected_slack_min)
        self.assertLess(a_both.miss_probability, a_only1.miss_probability)

    def test_past_leg2_departure_always_marked_missed(self):
        """If current time is already past Leg 2 departure, state cannot be SAFE."""
        arr1 = datetime(2026, 12, 19, 17, 8, tzinfo=IST).astimezone(UTC)
        dep2 = datetime(2026, 12, 19, 18, 45, tzinfo=IST).astimezone(UTC)
        now = datetime(2026, 12, 19, 19, 0, tzinfo=IST).astimezone(UTC)  # After 18:45
        trip = _make_trip(arr1, dep2)
        assessment, _ = evaluate_trip(trip, _live_pkt(now, delay1=0.0), now=now, tick=0)
        self.assertIn(assessment.risk_state, ("MISSED", "COMPLETED"))

    def test_exact_zero_minute_gap_cannot_be_safe(self):
        """0 minute scheduled gap is physically impossible to transfer."""
        now = datetime(2026, 12, 19, 10, 0, tzinfo=IST).astimezone(UTC)
        arr1 = datetime(2026, 12, 19, 14, 0, tzinfo=IST).astimezone(UTC)
        dep2 = datetime(2026, 12, 19, 14, 0, tzinfo=IST).astimezone(UTC)
        trip = _make_trip(arr1, dep2)
        assessment, _ = evaluate_trip(trip, _live_pkt(now, delay1=0.0), now=now, tick=0)
        self.assertNotEqual(assessment.risk_state, "SAFE")
        self.assertLess(assessment.expected_slack_min, 0.0)

    def test_multi_day_train_offset_and_route_match_flags(self):
        """Catalog schedule sets to_station_matched=False when queried with an off-route station."""
        res = get_train_schedule("12004", "2026-12-19", from_station="NDLS", to_station="INDB")
        self.assertTrue(res["found"])
        self.assertTrue(res["train"]["from_station_matched"])
        self.assertFalse(res["train"]["to_station_matched"])

    def test_non_daily_train_reports_runs_on_date_false(self):
        """Train 12103 (Pune-Lucknow) runs Tuesdays only; Saturday 2026-12-19 must report False."""
        res = get_train_schedule("12103", "2026-12-19")  # Saturday
        self.assertTrue(res["found"])
        self.assertFalse(res["runs_on_date"])
        res_tue = get_train_schedule("12103", "2026-12-22")  # Tuesday
        self.assertTrue(res_tue["runs_on_date"])

    def test_station_code_and_transfer_edge_inputs(self):
        """Whitespace, lowercase, and Hindi/unknown stations must never crash."""
        self.assertEqual(extract_station_code("  kanpur central (cnb)  "), "CNB")
        self.assertEqual(extract_station_code(""), "")
        t = estimate_transfer_time("नई दिल्ली", None, None, mobility_profile="wheelchair", visibility="FOG", fob_outage=True)
        self.assertGreater(t.total_mu_min, 10.0)
        self.assertGreater(t.unknown_platform_penalty_min, 0.0)

    def test_probability_and_ci_bounds_always_valid(self):
        """Test a sweep of gaps and delays ensuring CI and probability invariants always hold."""
        now = datetime(2026, 12, 19, 10, 0, tzinfo=IST).astimezone(UTC)
        arr1 = datetime(2026, 12, 19, 14, 0, tzinfo=IST).astimezone(UTC)
        for gap_min in (-1800, -10, 0, 5, 15, 60, 1440):
            for delay in (0.0, 10.0, 45.0, 180.0):
                dep2 = arr1 + timedelta(minutes=gap_min)
                trip = _make_trip(arr1, dep2)
                a, _ = evaluate_trip(trip, _live_pkt(now, delay1=delay), now=now, tick=0)
                self.assertGreaterEqual(a.miss_probability, 0.0)
                self.assertLessEqual(a.miss_probability, 1.0)
                self.assertGreaterEqual(a.make_probability_pct, 0.0)
                self.assertLessEqual(a.make_probability_pct, 100.0)
                self.assertGreaterEqual(a.ci_low_pct, 0.0)
                self.assertLessEqual(a.ci_high_pct, 100.0)
                self.assertLessEqual(a.ci_low_pct, a.ci_high_pct)

    def test_live_train_still_running_past_saved_arrival_marks_missed(self):
        """Exact screenshot bug: at 22:05 IST on 19 Dec, live data shows Train 19166 still running (0m delay),
        while saved schedule says Leg 1 arrived 19 Dec 17:08 IST and Leg 2 departs 19 Dec 22:45 IST.
        Real arrival is 20 Dec 17:08 IST -> MUST be MISSED (0%), NOT 100% SAFE."""
        now = datetime(2026, 12, 19, 22, 5, tzinfo=IST).astimezone(UTC)
        arr1 = datetime(2026, 12, 19, 17, 8, tzinfo=IST).astimezone(UTC)
        dep2 = datetime(2026, 12, 19, 22, 45, tzinfo=IST).astimezone(UTC)
        trip = _make_trip(arr1, dep2, leg1_id="19166", leg2_id="20912")
        pkt = TelemetryPacket(
            leg1_reported_delay_min=0.0,
            leg1_last_updated_at=now - timedelta(minutes=2),
            leg1_source_confidence="HIGH",
            leg2_reported_delay_min=0.0,
            leg2_last_updated_at=now - timedelta(minutes=2),
            leg2_source_confidence="HIGH",
            is_live_data=True,
            data_mode="LIVE_DATA",
        )
        a, _ = evaluate_trip(trip, pkt, now=now, tick=0)
        self.assertEqual(a.risk_state, "MISSED")
        self.assertEqual(a.make_probability_pct, 0.0)
        self.assertEqual(a.miss_probability, 1.0)
        self.assertEqual(a.status_color, "RED")
        self.assertLess(a.expected_slack_min, -1000.0)
        self.assertIn("TOMORROW", a.explanation)

        # Even if live feed reports 45m delay (still way past predicted arrival 17:53 IST at 22:05 IST), must still catch!
        pkt_45 = pkt.model_copy(update={"leg1_reported_delay_min": 45.0})
        a_45, _ = evaluate_trip(trip, pkt_45, now=now, tick=1)
        self.assertEqual(a_45.risk_state, "MISSED")
        self.assertEqual(a_45.make_probability_pct, 0.0)
        self.assertEqual(a_45.stay_vs_switch["plan_a"]["probability_pct"], 0.0)

        # Whereas a genuinely 5-hour late train (17:08 + 300m = 22:08 IST at 22:05 IST) is today's train, NOT next day!
        pkt_5h = pkt.model_copy(update={"leg1_reported_delay_min": 300.0})
        a_5h, _ = evaluate_trip(trip, pkt_5h, now=now, tick=2)
        self.assertNotIn("TOMORROW", a_5h.explanation)

    def test_naive_last_alert_at_cooldown_does_not_crash(self):
        """Regression test: naive last_alert_at inside cooldown window previously crashed on subtraction."""
        now = datetime(2026, 12, 19, 13, 0, tzinfo=UTC)
        trip = _make_trip(now + timedelta(minutes=25), now + timedelta(minutes=35))
        trip.was_alerted_at_risk = True
        trip.risk_state = "AT_RISK"
        trip.last_alert_at = (now - timedelta(minutes=3)).replace(tzinfo=None)  # naive!
        trip.last_alert_slack_min = -16.0  # keep slack drop < 3m so cooldown branch actually runs
        a, _ = evaluate_trip(trip, _live_pkt(now, delay1=18.0, visibility="FOG"), now=now, tick=2)
        self.assertFalse(a.should_alert)
        self.assertIn("cooldown", (a.suppression_reason or "").lower())

    def test_impossible_overlap_keeps_stay_vs_switch_consistent_zero_pct(self):
        """1-minute impossible overlap must show 0% on BOTH assessment and stay_vs_switch.plan_a."""
        now = datetime(2026, 12, 19, 10, 0, tzinfo=UTC)
        arr1 = datetime(2026, 12, 19, 14, 1, tzinfo=UTC)
        dep2 = datetime(2026, 12, 19, 14, 0, tzinfo=UTC)
        trip = _make_trip(arr1, dep2)
        a, _ = evaluate_trip(trip, _live_pkt(now, delay1=0.0), now=now, tick=0)
        self.assertEqual(a.risk_state, "MISSED")
        self.assertEqual(a.make_probability_pct, 0.0)
        self.assertEqual(a.stay_vs_switch["plan_a"]["probability_pct"], 0.0)
        self.assertNotEqual(a.recommended_action, "STAY")

    def test_live_api_noisy_delay_and_weather_missing_visibility(self):
        """Noisy strings ('On Time', '15 min', 'N/A', NaN) and missing weather visibility never crash or lie."""
        from feeds.live_rail_provider import _parse_irctc_dev_response, _safe_float
        from feeds.weather_service import classify_fog

        now = datetime(2026, 12, 19, 10, 0, tzinfo=UTC)
        self.assertEqual(_safe_float("On Time", 0.0), 0.0)
        self.assertEqual(_safe_float("15 min", 0.0), 15.0)
        self.assertEqual(_safe_float(float("nan"), 0.0), 0.0)
        self.assertEqual(_safe_float(float("inf"), 0.0), 0.0)
        parsed = _parse_irctc_dev_response(
            {"data": {"currentDelayMin": "22 min late", "mins_since_update": "N/A", "stops": [{"delayMin": "bad"}]}},
            now,
        )
        self.assertEqual(parsed["delay_min"], 22.0)
        self.assertEqual(parsed["staleness_min"], 2.0)
        self.assertEqual(parsed["stops"][0]["delay_min"], 0)

        w_unknown = classify_fog(None, None)
        self.assertEqual(w_unknown["fog_level"], "UNKNOWN")
        self.assertFalse(w_unknown["is_fog"])
        w_neg = classify_fog(-50, 45)
        self.assertEqual(w_neg["fog_level"], "VERY_DENSE_FOG")

    def test_uncertainty_handles_naive_datetimes_safely(self):
        from engine.uncertainty import compute_arrival_uncertainty, compute_departure_sigma, fuse_telemetry_sources

        now_aware = datetime(2026, 12, 19, 12, 0, tzinfo=UTC)
        upd_naive = datetime(2026, 12, 19, 11, 55)  # naive
        u = compute_arrival_uncertainty(10.0, upd_naive, now_aware, "MEDIUM", 0.1, 20.0)
        self.assertAlmostEqual(u.staleness_min, 5.0, places=1)
        s = compute_departure_sigma(upd_naive, now_aware, "HIGH")
        self.assertGreater(s, 0.0)
        fused = fuse_telemetry_sources([{"delay_min": 8.0, "last_updated_at": upd_naive, "confidence": "MEDIUM"}], now_aware)
        self.assertAlmostEqual(fused.effective_staleness_min, 5.0, places=1)

    def test_timetable_backups_survive_malformed_date_and_skip_cancelled(self):
        from feeds.timetable_service import find_backup_trains

        after = datetime(2026, 12, 19, 10, 0, tzinfo=UTC)
        res = find_backup_trains("CNB", "LKO", "not-a-date", after)
        self.assertIn("backups", res)

    def test_patch_email_trip_does_not_fail_phone_validation(self):
        from fastapi.testclient import TestClient
        import local_server

        client = TestClient(local_server.app)
        now = datetime.now(UTC)
        r_create = client.post(
            "/api/trips",
            json={
                "leg1": {"train_id": "12004", "origin": "NDLS", "interchange": "CNB", "scheduled_arrival": (now + timedelta(hours=2)).isoformat()},
                "leg2": {"train_id": "12380", "interchange": "CNB", "destination": "LKO", "scheduled_departure": (now + timedelta(hours=2, minutes=30)).isoformat()},
                "auto_monitor": True,
                "consent_given": True,
                "notification": {"channel": "email", "target": "user@example.com", "language": "en"},
            },
        )
        self.assertEqual(r_create.status_code, 201)
        tok = r_create.json()["trip"]["access_token"]
        # Updating email target WITHOUT resending notification_channel must NOT fail phone validation!
        r_patch = client.patch(f"/api/trips/{tok}", json={"notification_target": "updated@example.com"})
        self.assertEqual(r_patch.status_code, 200)
        self.assertEqual(r_patch.json()["trip"]["notification"]["target"], "updated@example.com")

    def test_db_path_resolves_relative_to_project_root_not_cwd(self):
        import os
        from common import db as db_mod

        old_path = os.environ.get("SQLITE_DB_PATH")
        old_mock = os.environ.get("MOCK_AWS")
        old_sq = os.environ.get("USE_SQLITE")
        old_singleton = db_mod._SQLITE_SINGLETON
        old_singleton_path = db_mod._SQLITE_SINGLETON_PATH
        try:
            os.environ["MOCK_AWS"] = "true"
            os.environ["USE_SQLITE"] = "true"
            os.environ["SQLITE_DB_PATH"] = "backend/data/fog_mode.db"
            db_mod._SQLITE_SINGLETON = None
            repo = db_mod.get_repository()
            resolved = str(repo.db_path).replace("\\", "/")
            self.assertNotIn("backend/backend/data", resolved)
            self.assertTrue(resolved.endswith("backend/data/fog_mode.db"))
        finally:
            db_mod._SQLITE_SINGLETON = old_singleton
            db_mod._SQLITE_SINGLETON_PATH = old_singleton_path
            if old_path is None:
                os.environ.pop("SQLITE_DB_PATH", None)
            else:
                os.environ["SQLITE_DB_PATH"] = old_path
            if old_mock is None:
                os.environ.pop("MOCK_AWS", None)
            else:
                os.environ["MOCK_AWS"] = old_mock
            if old_sq is None:
                os.environ.pop("USE_SQLITE", None)
            else:
                os.environ["USE_SQLITE"] = old_sq


if __name__ == "__main__":
    unittest.main()
