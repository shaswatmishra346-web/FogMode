"""Automated tests for P0 Monte Carlo, adaptive polling, P1 Plan B, CRITICAL escalation, Backtest & P2 learning/crowd."""
from __future__ import annotations

import sys
import unittest
from datetime import datetime, timezone
from pathlib import Path

SRC_DIR = str(Path(__file__).resolve().parent.parent / "src")
if SRC_DIR not in sys.path:
    sys.path.insert(0, SRC_DIR)

from common.db import LocalMemoryRepository
from common.models import (
    CreateTripRequest,
    CrowdReportRequest,
    FeedbackRequest,
    Leg1Info,
    Leg2Info,
    NotificationConfig,
)
from engine.backtest import run_historical_backtest
from engine.monte_carlo import compute_adaptive_poll_interval, compute_delay_trend, run_monte_carlo_connection
from engine.plan_b import compute_plan_b_route
from handlers.api_handler import (
    create_trip_action,
    submit_crowd_report_action,
    submit_feedback_action,
    tick_trip_action,
)


def _req(scenario: str = "winter_fog_cascade", family: str | None = "+919999999999") -> CreateTripRequest:
    return CreateTripRequest(
        leg1=Leg1Info(
            train_id="12180",
            origin="Agra Fort (AF)",
            interchange="CNB",
            scheduled_arrival=datetime(2026, 12, 17, 18, 22, tzinfo=timezone.utc),
            platform="3",
        ),
        leg2=Leg2Info(
            train_id="12380",
            interchange="CNB",
            destination="Lucknow Jn (LKO)",
            scheduled_departure=datetime(2026, 12, 17, 18, 40, tzinfo=timezone.utc),
            platform="5",
        ),
        mobility_profile="senior",
        green_threshold_pct=82.0,
        yellow_threshold_pct=50.0,
        demo_scenario=scenario,
        notification=NotificationConfig(channel="email", target="commuter@example.com", family_contact=family),
    )


class TestMonteCarloAndP1P2(unittest.TestCase):
    def test_monte_carlo_confidence_band_widens_on_stale_data(self):
        fresh = run_monte_carlo_connection(
            train_id="12180",
            reported_delay_min=6.0,
            staleness_min=1.0,
            raw_gap_min=12.0,
            transfer_mu_min=7.0,
            transfer_sigma_min=1.0,
            arrival_sigma_min=1.5,
            time_remaining_min=25.0,
            delay_history=[4.0, 5.0, 6.0],
        )
        stale = run_monte_carlo_connection(
            train_id="12180",
            reported_delay_min=6.0,
            staleness_min=18.0,
            raw_gap_min=12.0,
            transfer_mu_min=7.0,
            transfer_sigma_min=1.0,
            arrival_sigma_min=4.5,
            time_remaining_min=25.0,
            delay_history=[4.0, 5.0, 6.0],
        )
        self.assertGreater(stale.ci_high_pct - stale.ci_low_pct, fresh.ci_high_pct - fresh.ci_low_pct)
        self.assertLessEqual(stale.effective_make_pct, fresh.effective_make_pct)
        self.assertEqual(fresh.samples, 1000)

    def test_adaptive_polling_and_delay_trend(self):
        self.assertEqual(compute_adaptive_poll_interval(120.0, "GREEN"), 15)
        self.assertEqual(compute_adaptive_poll_interval(60.0, "GREEN"), 5)
        self.assertEqual(compute_adaptive_poll_interval(20.0, "GREEN"), 2)
        self.assertEqual(compute_adaptive_poll_interval(120.0, "YELLOW"), 2)
        direction, slope = compute_delay_trend([2.0, 6.0, 10.0, 14.0])
        self.assertEqual(direction, "INCREASING")
        self.assertGreater(slope, 3.0)

    def test_plan_b_routing_returns_early_alight_option(self):
        pb = compute_plan_b_route("CNB", "Lucknow Jn (LKO)", "12380")
        self.assertIsNotNone(pb)
        self.assertIn("Etawah", pb.summary)
        self.assertEqual(pb.extra_delay_min, 25)

    def test_last_train_critical_escalation_hindi_voice_and_family(self):
        repo = LocalMemoryRepository()
        d = create_trip_action(_req("leg2_cancelled_stranded", family="+919888877777"), repo=repo)
        d2 = tick_trip_action(d.trip.trip_id, steps=2, repo=repo)
        a = d2.latest_assessment
        self.assertTrue(a.stranded_risk)
        self.assertIsNotNone(a.critical_escalation)
        self.assertEqual(a.critical_escalation["severity"], "CRITICAL")
        self.assertIn("Namaste", a.critical_escalation["hindi_voice_script"])
        tiers = [s["tier"] for s in a.critical_escalation["steps"]]
        self.assertEqual(tiers, ["1_SMS_WHATSAPP", "2_HINDI_VOICE_CALL", "3_FAMILY_ALERT"])

    def test_backtest_25_historical_trips_high_early_catch_zero_false_alarms(self):
        bt = run_historical_backtest(25)
        self.assertEqual(bt["total_trips"], 25)
        self.assertGreaterEqual(bt["caught_20m_early_pct"], 80.0)
        self.assertLessEqual(bt["false_alarm_rate_pct"], 10.0)
        self.assertIn("Of 25 historical winter-fog trips", bt["headline"])

    def test_p2_post_trip_feedback_learns_personal_walk_speed(self):
        repo = LocalMemoryRepository()
        d = create_trip_action(_req(), repo=repo)
        fb = submit_feedback_action(d.trip.trip_id, FeedbackRequest(made_connection=False), repo=repo)
        self.assertGreater(fb["learned_walk_multiplier"], 1.0)
        # Next trip for the same user automatically inherits learned walking speed
        d_next = create_trip_action(_req(), repo=repo)
        self.assertAlmostEqual(d_next.trip.learned_walk_multiplier, fb["learned_walk_multiplier"], places=3)

    def test_p2_crowd_signal_fuses_into_live_evaluation(self):
        repo = LocalMemoryRepository()
        d = create_trip_action(_req(), repo=repo)
        d2 = submit_crowd_report_action(
            d.trip.trip_id,
            CrowdReportRequest(reporter_count=8, reported_delay_min=24.0, station_hint="Etawah Jn (ETW)"),
            repo=repo,
        )
        self.assertEqual(len(d2.trip.crowd_reports), 1)
        self.assertGreater(d2.latest_assessment.telemetry.leg1_reported_delay_min, 15.0)
        self.assertEqual(d2.latest_assessment.status_color, "RED")


if __name__ == "__main__":
    unittest.main()
