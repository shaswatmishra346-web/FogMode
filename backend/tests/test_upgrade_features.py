"""Comprehensive tests for Handoff Brief upgrades (Sections 3, 4.1, 4.2, 4.3, 4.4, 4.5)."""
from __future__ import annotations

import os
import sys
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path

os.environ["MOCK_AWS"] = "true"
sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "src"))

from common.db import LocalMemoryRepository
from common.models import (
    CreateTripRequest,
    FeedbackRequest,
    Leg1Info,
    Leg2Info,
    NotificationConfig,
    TelemetryPacket,
    TripState,
)
from engine.backtest import run_historical_backtest
from engine.calibration import compute_calibration_metrics, get_calibration_dashboard
from engine.monte_carlo import get_historical_distribution_info
from engine.plan_b import compute_decision_deadline, compute_plan_b_route
from engine.risk_engine import compute_cost_threshold, evaluate_trip
from handlers.alert_dispatcher import format_alert_message, generate_alert_with_bedrock
from handlers.api_handler import (
    create_trip_action,
    preview_trip_alert_action,
    submit_feedback_action,
    tick_trip_action,
)
from handlers.escalation import step_functions_lambda_handler
from handlers.history_collector import collect_live_history_samples


def _make_trip(
    sched_arr: datetime,
    sched_dep: datetime,
    interchange: str = "CNB",
    p1: str = "3",
    p2: str = "5",
    **kwargs,
) -> TripState:
    return TripState(
        trip_id="trp_upg",
        leg1=Leg1Info(
            train_id="12180",
            origin="Agra Fort (AF)",
            interchange=interchange,
            scheduled_arrival=sched_arr,
            platform=p1,
        ),
        leg2=Leg2Info(
            train_id="12380",
            interchange=interchange,
            destination="Lucknow Jn (LKO)",
            scheduled_departure=sched_dep,
            platform=p2,
        ),
        notification=NotificationConfig(channel="email", target="judge@aws.com", language="en"),
        created_at=sched_arr - timedelta(hours=1),
        updated_at=sched_arr - timedelta(hours=1),
        **kwargs,
    )


class TestHandoffBriefUpgrades(unittest.TestCase):
    def setUp(self):
        self.arr = datetime(2026, 12, 17, 18, 22, tzinfo=timezone.utc)
        self.dep = datetime(2026, 12, 17, 18, 40, tzinfo=timezone.utc)

    # --- 3.1 Real Historical Data Collector & Honest Labeling ---
    def test_3_1_history_collector_and_real_vs_seeded_distribution(self):
        repo = LocalMemoryRepository()
        # Before collecting: falls back to seeded defaults with honest label
        mean0, std0, label0, cnt0 = get_historical_distribution_info("12180", repo=repo)
        self.assertEqual(cnt0, 0)
        self.assertIn("Simulated", label0)

        # Collect 6 real samples via injected fetcher
        fake_delays = [20.0, 24.0, 22.0, 26.0, 28.0, 24.0]
        for idx, d in enumerate(fake_delays):
            res = collect_live_history_samples(
                train_ids=["12180"],
                repo=repo,
                fetcher=lambda tid, delay=d: {"delay_min": delay, "staleness_min": 1.5, "source": "irctc.dev"},
                now=self.arr - timedelta(minutes=60 - idx * 5),
            )
            self.assertEqual(res["collected"], 1)

        mean1, std1, label1, cnt1 = get_historical_distribution_info("12180", repo=repo)
        self.assertEqual(cnt1, 6)
        self.assertAlmostEqual(mean1, 24.0, places=1)
        self.assertIn("Real data (6 samples)", label1)

        # Backtest is honestly labeled as Simulated replay
        bt = run_historical_backtest(10)
        self.assertEqual(bt["data_source"], "SIMULATED_REPLAY")
        self.assertIn("Simulated replay", bt["headline"])

    # --- 3.2 Single Source of Truth for Probability (Monte Carlo) ---
    def test_3_2_single_probability_source_across_api_and_alerts(self):
        repo = LocalMemoryRepository()
        req = CreateTripRequest(
            leg1=Leg1Info(train_id="12180", origin="AF", interchange="CNB", scheduled_arrival=self.arr, platform="3"),
            leg2=Leg2Info(train_id="12380", interchange="CNB", destination="Lucknow Jn (LKO)", scheduled_departure=self.dep, platform="5"),
            demo_scenario="winter_fog_cascade",
            notification=NotificationConfig(channel="email", target="judge@aws.com", language="en"),
        )
        d = create_trip_action(req, repo=repo)
        d = tick_trip_action(d.trip.trip_id, steps=4, repo=repo)
        a = d.latest_assessment
        self.assertEqual(a.probability_source, "MONTE_CARLO")
        self.assertAlmostEqual(a.miss_probability, round(1.0 - a.make_probability_pct / 100.0, 4), places=4)
        self.assertEqual(d.trip.miss_probability, a.miss_probability)

        # Alert preview must show the exact same miss % as the API assessment
        preview = preview_trip_alert_action(d.trip.trip_id, language="en", repo=repo)
        expected_pct = int(round(a.miss_probability * 100))
        self.assertIn(f"{expected_pct}%", preview["body"])

    # --- 4.1 Decision Deadline (all 4 acceptance cases) ---
    def test_4_1a_deadline_far_away(self):
        pb = compute_plan_b_route("CNB", "Lucknow Jn (LKO)", "12380")
        now = self.arr - timedelta(minutes=60)
        dl = compute_decision_deadline(self.arr, now, pb, decision_buffer_min=8.0, next_tick_min=5.0)
        self.assertIsNotNone(dl.decision_deadline_time)
        self.assertGreater(dl.minutes_to_decide, 20.0)
        self.assertFalse(dl.deadline_imminent)
        self.assertFalse(dl.bypass_cooldown)
        self.assertIn("Decide within", dl.message_en)
        self.assertIn("decide karein", dl.message_hi)

    def test_4_1b_deadline_passes_before_next_tick_bypasses_cooldown(self):
        # CNB Plan B (Etawah) is 25 min before interchange.
        # predicted_arr1 = arr + 10m -> deadline = arr - 15m.
        # Set now = arr - 16.5m -> minutes_to_decide = +1.5m <= next_tick_min (2m) -> bypass cooldown!
        now = self.arr - timedelta(minutes=16, seconds=30)
        trip = _make_trip(
            self.arr,
            self.dep,
            was_alerted_at_risk=True,
            last_alert_at=now - timedelta(minutes=3),  # inside 10-min cooldown!
            last_alert_slack_min=-2.0,
            last_recommended_train_id="12180",
            risk_state="AT_RISK",
        )
        pkt = TelemetryPacket(
            leg1_reported_delay_min=10.0,
            leg1_last_updated_at=now - timedelta(minutes=1),
            leg1_source_confidence="HIGH",
            leg1_platform="3",
            leg2_reported_delay_min=0.0,
            leg2_last_updated_at=now - timedelta(minutes=1),
            leg2_platform="5",
            visibility="FOG",
        )
        assessment, _ = evaluate_trip(trip, pkt, now=now, tick=5)
        self.assertIsNotNone(assessment.minutes_to_decide)
        self.assertGreater(assessment.minutes_to_decide, 0.0)
        self.assertLessEqual(assessment.minutes_to_decide, 2.5)
        self.assertTrue(assessment.should_alert)
        self.assertEqual(assessment.alert_type, "ESCALATION")

    def test_4_1c_no_plan_b_available_deadline_is_null(self):
        now = self.arr - timedelta(minutes=25)
        trip = _make_trip(self.arr, self.dep, interchange="UNKNOWN_HUB")
        pkt = TelemetryPacket(
            leg1_reported_delay_min=8.0,
            leg1_last_updated_at=now - timedelta(minutes=1),
            leg1_platform="3",
            leg2_last_updated_at=now - timedelta(minutes=1),
            leg2_platform="5",
            visibility="FOG",
        )
        assessment, _ = evaluate_trip(trip, pkt, now=now, tick=1)
        self.assertIsNone(assessment.plan_b)
        self.assertIsNone(assessment.decision_deadline_time)
        self.assertIsNone(assessment.minutes_to_decide)

    def test_4_1d_last_train_case_with_deadline_in_en_and_hinglish_alerts(self):
        now = self.arr - timedelta(minutes=30)
        trip = _make_trip(self.arr, self.dep)
        all_backups_cancelled = {
            "12180": -1.0, "11109": -1.0, "12594": -1.0, "15066": -1.0,
            "04214": -1.0, "12420": -1.0, "12050": -1.0, "12280": -1.0,
        }
        pkt = TelemetryPacket(
            leg1_reported_delay_min=11.0,
            leg1_last_updated_at=now - timedelta(minutes=2),
            leg1_platform="3",
            leg2_last_updated_at=now - timedelta(minutes=1),
            leg2_platform="5",
            visibility="FOG",
            disrupted_backup_trains=all_backups_cancelled,
        )
        assessment, updated = evaluate_trip(trip, pkt, now=now, tick=2)
        self.assertTrue(assessment.stranded_risk)
        self.assertIsNotNone(assessment.decision_deadline_message)
        self.assertIsNotNone(assessment.decision_deadline_message_hi)

        # Verify both EN and Hinglish alerts contain Decision Deadline + Stay vs Switch
        from handlers.trip_evaluator import build_eventbridge_detail

        detail = build_eventbridge_detail("SAFE", updated, assessment)
        _, body_en = format_alert_message(detail)
        self.assertIn("DECISION DEADLINE:", body_en)
        self.assertIn("Plan A:", body_en)

        detail["notification"]["language"] = "hi"
        _, body_hi = format_alert_message(detail)
        self.assertIn("decide karein", body_hi)

    # --- 4.2 Stay vs Switch Expected-Arrival Comparison ---
    def test_4_2_stay_vs_switch_comparison_and_recommended_action(self):
        now = self.arr - timedelta(minutes=30)
        trip = _make_trip(self.arr, self.dep)
        safe_pkt = TelemetryPacket(
            leg1_reported_delay_min=1.0,
            leg1_last_updated_at=now - timedelta(minutes=1),
            leg1_platform="3",
            leg2_last_updated_at=now - timedelta(minutes=1),
            leg2_platform="3",
            visibility="CLEAR",
        )
        a_safe, _ = evaluate_trip(trip, safe_pkt, now=now, tick=1)
        self.assertEqual(a_safe.recommended_action, "STAY")
        self.assertIn("plan_a", a_safe.stay_vs_switch)
        self.assertIn("p90_arrival_utc", a_safe.stay_vs_switch["plan_a"])
        self.assertIsNotNone(a_safe.stay_vs_switch["plan_b"])

        risky_pkt = TelemetryPacket(
            leg1_reported_delay_min=14.0,
            leg1_last_updated_at=now - timedelta(minutes=2),
            leg1_platform="3",
            leg2_last_updated_at=now - timedelta(minutes=1),
            leg2_platform="7",
            visibility="FOG",
        )
        a_risk, _ = evaluate_trip(trip, risky_pkt, now=now, tick=2)
        self.assertIn(a_risk.recommended_action, ("SWITCH", "GET_OFF_HERE"))

    # --- 4.3 Cost-Based Alert Threshold (Last Train Alerts Earlier) ---
    def test_4_3_cost_based_threshold_last_train_alerts_earlier(self):
        t_norm, _, _ = compute_cost_threshold(1.0, 5.0, is_last_train=False)
        t_last, _, _ = compute_cost_threshold(1.0, 5.0, is_last_train=True)
        self.assertAlmostEqual(t_norm, 1.0 / 6.0, places=3)
        self.assertAlmostEqual(t_last, 1.0 / 16.0, places=3)
        self.assertLess(t_last, t_norm)

        # Same moderate delay (~7m -> ~25% miss risk): normal trip stays WATCH, last-train trip alerts AT_RISK immediately!
        now = self.arr - timedelta(minutes=45)
        trip = _make_trip(self.arr, self.dep)
        all_backups_cancelled = {
            "12180": -1.0, "11109": -1.0, "12594": -1.0, "15066": -1.0,
            "04214": -1.0, "12420": -1.0, "12050": -1.0, "12280": -1.0,
        }
        pkt_normal = TelemetryPacket(
            leg1_reported_delay_min=8.0,
            leg1_last_updated_at=now - timedelta(minutes=2),
            leg1_platform="3",
            leg2_last_updated_at=now - timedelta(minutes=1),
            leg2_platform="5",
            visibility="FOG",
        )
        pkt_last = pkt_normal.model_copy(update={"disrupted_backup_trains": all_backups_cancelled})

        a_normal, _ = evaluate_trip(trip, pkt_normal, now=now, tick=1)
        a_last, _ = evaluate_trip(trip, pkt_last, now=now, tick=1)
        self.assertEqual(a_normal.risk_state, "WATCH")
        self.assertFalse(a_normal.should_alert)
        self.assertEqual(a_last.risk_state, "AT_RISK")
        self.assertTrue(a_last.should_alert)

    # --- 4.4 Calibration Chart & Brier Score ---
    def test_4_4_calibration_simulated_then_real_after_feedback(self):
        repo = LocalMemoryRepository()
        cal_sim = get_calibration_dashboard(repo=repo)
        self.assertEqual(cal_sim["data_source"], "SIMULATED")
        self.assertEqual(len(cal_sim["buckets"]), 10)
        self.assertGreaterEqual(cal_sim["brier_score"], 0.0)
        self.assertLessEqual(cal_sim["brier_score"], 1.0)

        # Submit 5 real post-trip feedback outcomes -> switches to REAL_DATA
        for i in range(5):
            req = CreateTripRequest(
                leg1=Leg1Info(train_id="12180", origin="AF", interchange="CNB", scheduled_arrival=self.arr, platform="3"),
                leg2=Leg2Info(train_id="12380", interchange="CNB", destination="Lucknow Jn (LKO)", scheduled_departure=self.dep, platform="5"),
                notification=NotificationConfig(channel="email", target="judge@aws.com"),
            )
            d = create_trip_action(req, repo=repo)
            submit_feedback_action(d.trip.trip_id, FeedbackRequest(made_connection=(i % 2 == 0)), repo=repo)

        cal_real = get_calibration_dashboard(repo=repo)
        self.assertEqual(cal_real["data_source"], "REAL_DATA")
        self.assertEqual(cal_real["sample_count"], 5)
        self.assertIn("Real data (5 feedback samples)", cal_real["data_label"])

    # --- 4.5 Bedrock fallback & Step Functions handler ---
    def test_4_5_bedrock_fallback_and_step_functions_steps(self):
        subj, body, src = generate_alert_with_bedrock(
            {"notification": {"language": "hi"}},
            "Test Subj",
            "Test Body",
        )
        self.assertEqual(subj, "Test Subj")
        self.assertEqual(body, "Test Body")
        self.assertEqual(src, "DETERMINISTIC_TEMPLATE")

        r1 = step_functions_lambda_handler({"escalation_step": "sms", "notification": {"target": "+91999"}})
        r2 = step_functions_lambda_handler({"escalation_step": "voice", "leg1": {"train_id": "12180", "interchange": "CNB"}, "leg2": {"train_id": "12380", "destination": "LKO"}})
        r3 = step_functions_lambda_handler({"escalation_step": "family", "notification": {"family_contact": "+91888"}})
        self.assertEqual(r1["status"], "SENT")
        self.assertEqual(r2["status"], "POLLY_SYNTHESIZED")
        self.assertEqual(r3["status"], "NOTIFIED")


if __name__ == "__main__":
    unittest.main()
