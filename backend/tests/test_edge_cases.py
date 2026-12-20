"""Real-world winter fog edge-case tests for Fog Mode (hackathon validation suite)."""
from __future__ import annotations

import sys
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path

SRC_DIR = str(Path(__file__).resolve().parent.parent / "src")
if SRC_DIR not in sys.path:
    sys.path.insert(0, SRC_DIR)

from common.db import LocalMemoryRepository
from common.models import CreateTripRequest, InjectOverrideRequest, Leg1Info, Leg2Info, NotificationConfig, TelemetryPacket, TripState
from engine.risk_engine import evaluate_trip
from engine.transfer_time import estimate_transfer_time
from handlers.alert_dispatcher import format_alert_message
from handlers.api_handler import create_trip_action, get_metrics_payload, inject_override_action, tick_trip_action


def _sample_trip(scenario: str = "winter_fog_cascade", language: str = "en") -> CreateTripRequest:
    return CreateTripRequest(
        leg1=Leg1Info(
            train_id="12180",
            train_name="Agra-Lucknow Intercity",
            origin="Agra Fort (AF)",
            interchange="CNB",
            scheduled_arrival=datetime(2026, 12, 17, 18, 22, tzinfo=timezone.utc),
            platform="3",
        ),
        leg2=Leg2Info(
            train_id="12380",
            train_name="Jallianwala Bagh Express",
            interchange="CNB",
            destination="Lucknow Jn (LKO)",
            scheduled_departure=datetime(2026, 12, 17, 18, 40, tzinfo=timezone.utc),
            platform="5",
        ),
        mobility_profile="standard",
        demo_scenario=scenario,
        notification=NotificationConfig(channel="email", target="judge@example.com", language=language),
    )


class TestHackathonEdgeCases(unittest.TestCase):
    def test_luggage_and_fob_outage_transfer_penalties(self):
        base = estimate_transfer_time("CNB", "3", "5", mobility_profile="accessible", visibility="CLEAR")
        stressed = estimate_transfer_time(
            "CNB",
            "3",
            "5",
            mobility_profile="accessible",
            visibility="CLEAR",
            heavy_luggage=True,
            fob_outage=True,
        )
        # Accessible gets +2.0m luggage + 4.5m lift/FOB outage = +6.5m
        self.assertAlmostEqual(stressed.total_mu_min - base.total_mu_min, 6.5, places=2)
        self.assertGreater(stressed.sigma_min, base.sigma_min)

    def test_same_platform_ignores_luggage_and_fob_outage(self):
        same = estimate_transfer_time(
            "CNB", "3", "3", mobility_profile="standard", heavy_luggage=True, fob_outage=True
        )
        self.assertEqual(same.heavy_luggage_min, 0.0)
        self.assertEqual(same.fob_outage_min, 0.0)

    def test_mutual_fog_recovery_sends_all_clear_after_two_safe_ticks(self):
        repo = LocalMemoryRepository()
        detail = create_trip_action(_sample_trip("mutual_fog_recovery"), repo=repo)
        tid = detail.trip.trip_id
        self.assertEqual(detail.latest_assessment.risk_state, "SAFE")

        # Tick 1: Leg 1 spikes to 14m -> AT_RISK alert
        d1 = tick_trip_action(tid, steps=1, repo=repo)
        self.assertEqual(d1.latest_assessment.risk_state, "AT_RISK")
        self.assertEqual(len(d1.alerts), 1)
        self.assertEqual(d1.alerts[0].alert_type, "AT_RISK")

        # Tick 2: Leg 2 also delayed 18m -> SAFE (1/2 confirmation ticks, suppressed)
        d2 = tick_trip_action(tid, steps=1, repo=repo)
        self.assertEqual(d2.latest_assessment.risk_state, "SAFE")
        self.assertEqual(len(d2.alerts), 1)
        self.assertIsNotNone(d2.latest_assessment.suppression_reason)

        # Tick 3: Leg 2 stays delayed -> confirmed RECOVERY (All Clear)!
        d3 = tick_trip_action(tid, steps=1, repo=repo)
        self.assertEqual(d3.latest_assessment.risk_state, "SAFE")
        self.assertEqual(len(d3.alerts), 2)
        self.assertEqual(d3.alerts[-1].alert_type, "RECOVERY")

    def test_leg2_cancelled_and_stranded_emergency_with_tdr_deadline(self):
        repo = LocalMemoryRepository()
        detail = create_trip_action(_sample_trip("leg2_cancelled_stranded"), repo=repo)
        tid = detail.trip.trip_id

        # Tick 1: Leg 2 cancelled -> instant MISSED, p_miss=1.0, TDR deadline present
        d1 = tick_trip_action(tid, steps=1, repo=repo)
        self.assertEqual(d1.latest_assessment.risk_state, "MISSED")
        self.assertEqual(d1.latest_assessment.miss_probability, 1.0)
        self.assertTrue(d1.latest_assessment.leg2_cancelled)
        self.assertIsNotNone(d1.latest_assessment.tdr_deadline_utc)
        self.assertEqual(len(d1.alerts), 1)
        self.assertEqual(d1.alerts[0].alert_type, "MISSED")

        # Tick 2: All backups cancelled too -> stranded_risk=True + fallback_advice
        d2 = tick_trip_action(tid, steps=1, repo=repo)
        self.assertTrue(d2.latest_assessment.stranded_risk)
        self.assertIn("IRCTC", d2.latest_assessment.fallback_advice or "")

    def test_prolonged_gps_blackout_near_interchange_triggers_conservative_alert(self):
        now = datetime(2026, 12, 17, 18, 10, tzinfo=timezone.utc)  # 12 min before scheduled arrival
        trip = TripState(
            trip_id="trp_blk",
            leg1=Leg1Info(
                train_id="12180",
                origin="AF",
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
            notification=NotificationConfig(),
            created_at=now,
            updated_at=now,
        )
        pkt = TelemetryPacket(
            leg1_reported_delay_min=3.0,
            leg1_last_updated_at=now - timedelta(minutes=20),
            leg1_source_confidence="LOW",
            leg1_delay_velocity_per_min=0.1,
            leg1_platform="3",
            leg2_reported_delay_min=0.0,
            leg2_last_updated_at=now - timedelta(minutes=1),
            leg2_platform="5",
            visibility="FOG",
        )
        assessment, _ = evaluate_trip(trip, pkt, now=now, tick=1)
        self.assertTrue(assessment.low_telemetry_confidence)
        self.assertEqual(assessment.risk_state, "AT_RISK")
        self.assertTrue(assessment.should_alert)
        self.assertEqual(len(assessment.decision_trace), 4)

    def test_hindi_hinglish_bilingual_alert_formatting(self):
        subject, body = format_alert_message(
            {
                "alert_type": "AT_RISK",
                "miss_probability": 0.85,
                "expected_slack_min": -3.5,
                "transfer_min": 7.0,
                "staleness_min": 6.0,
                "freshness": "PATCHY",
                "tdr_deadline_utc": "2026-12-17T21:35:00+00:00",
                "leg1": {"train_id": "12180", "interchange": "CNB", "platform": "3"},
                "leg2": {"train_id": "12380", "destination": "Lucknow Jn (LKO)", "platform": "5"},
                "next_services": [],
                "notification": {"channel": "twilio_whatsapp", "target": "+919256289094", "language": "hi"},
            }
        )
        self.assertIn("12180", subject)
        self.assertIn("chhootne ka 85% RISK", body)
        self.assertIn("IRCTC TDR Refund Deadline", body)

    def test_metrics_endpoint_counts_suppressed_false_alarms(self):
        repo = LocalMemoryRepository()
        d = create_trip_action(_sample_trip("patchy_signal_dropout"), repo=repo)
        tick_trip_action(d.trip.trip_id, steps=3, repo=repo)
        metrics = get_metrics_payload(repo=repo)
        self.assertEqual(metrics["alerts_emitted"], 0)
        self.assertGreaterEqual(metrics["false_alarms_suppressed"], 1)

    def test_inject_luggage_and_cancellation_live(self):
        repo = LocalMemoryRepository()
        d = create_trip_action(_sample_trip("winter_fog_cascade"), repo=repo)
        d2 = inject_override_action(
            d.trip.trip_id,
            InjectOverrideRequest(heavy_luggage=True, fob_outage=True, leg2_cancelled=True),
            repo=repo,
        )
        self.assertTrue(d2.latest_assessment.leg2_cancelled)
        self.assertEqual(d2.latest_assessment.risk_state, "MISSED")
        self.assertEqual(d2.latest_assessment.transfer.heavy_luggage_min, 2.0)
        self.assertEqual(d2.latest_assessment.transfer.fob_outage_min, 3.0)


    def test_multi_source_sensor_fusion_weights_fresh_source_and_widens_sigma(self):
        from engine.uncertainty import fuse_telemetry_sources, compute_arrival_uncertainty

        now = datetime(2026, 12, 17, 18, 0, tzinfo=timezone.utc)
        fused = fuse_telemetry_sources(
            [
                {"delay_min": 8.0, "last_updated_at": now - timedelta(minutes=12), "confidence": "LOW"},
                {"delay_min": 18.0, "last_updated_at": now - timedelta(minutes=1), "confidence": "HIGH"},
            ],
            now=now,
        )
        # Fresh HIGH-confidence source (18m) dominates stale LOW source (8m)
        self.assertGreater(fused.reported_delay_min, 15.0)
        self.assertAlmostEqual(fused.disagreement_spread_min, 10.0, places=1)
        u_clean = compute_arrival_uncertainty(15.0, now - timedelta(minutes=2), now, "MEDIUM", 0.1, 20.0, 0.0)
        u_conflict = compute_arrival_uncertainty(15.0, now - timedelta(minutes=2), now, "MEDIUM", 0.1, 20.0, 10.0)
        self.assertGreater(u_conflict.sigma_min, u_clean.sigma_min)

    def test_coach_position_front_or_rear_adds_platform_walk_penalty(self):
        mid = estimate_transfer_time("CNB", "3", "5", coach_position="middle")
        rear = estimate_transfer_time("CNB", "3", "5", coach_position="rear")
        self.assertAlmostEqual(rear.total_mu_min - mid.total_mu_min, 2.0, places=2)
        self.assertEqual(rear.coach_walk_min, 2.0)

    def test_date_independent_recommender_works_for_any_future_date_across_5_hubs(self):
        from engine.recommender import find_next_services
        from engine.transfer_time import load_stations_data

        stations = load_stations_data()["stations"]
        self.assertEqual(len(stations), 5)
        future_arr = datetime(2027, 1, 15, 18, 30, tzinfo=timezone.utc)
        opts = find_next_services("LKO", "Varanasi Jn (BSB)", "14204", future_arr, 2.0, "2", "standard", "FOG")
        self.assertGreaterEqual(len(opts), 1)
        self.assertEqual(opts[0].departure_time.year, 2027)

    def test_alert_idempotency_blocks_eventbridge_duplicate_retries(self):
        from handlers.alert_dispatcher import dispatch_alert_detail

        repo = LocalMemoryRepository()
        detail = {
            "trip_id": "trp_idem1",
            "alert_type": "AT_RISK",
            "idempotency_key": "tick-4-AT_RISK",
            "miss_probability": 0.88,
            "expected_slack_min": -3.0,
            "transfer_min": 7.0,
            "staleness_min": 5.0,
            "freshness": "PATCHY",
            "leg1": {"train_id": "12180", "interchange": "CNB", "platform": "3"},
            "leg2": {"train_id": "12380", "destination": "Lucknow Jn (LKO)", "platform": "5"},
            "next_services": [],
            "notification": {"channel": "email", "target": "user@example.com"},
        }
        first = dispatch_alert_detail(detail, repo=repo)
        retry = dispatch_alert_detail(detail, repo=repo)
        self.assertNotEqual(first.delivery_status, "DUPLICATE_SUPPRESSED")
        self.assertEqual(retry.delivery_status, "DUPLICATE_SUPPRESSED")
        self.assertEqual(len(repo.get_alerts("trp_idem1")), 1)

    def test_webhook_multi_source_telemetry_and_judge_benchmark(self):
        from common.models import TelemetrySourceSample, WebhookTelemetryRequest
        from engine.benchmark import run_judge_benchmark
        from handlers.api_handler import ingest_webhook_telemetry_action

        repo = LocalMemoryRepository()
        d = create_trip_action(_sample_trip("winter_fog_cascade"), repo=repo)
        now = datetime.now(timezone.utc)
        d2 = ingest_webhook_telemetry_action(
            d.trip.trip_id,
            WebhookTelemetryRequest(
                sources=[
                    TelemetrySourceSample(source_name="ntes", delay_min=10.0, last_updated_at=now - timedelta(minutes=9), confidence="LOW"),
                    TelemetrySourceSample(source_name="gps", delay_min=16.0, last_updated_at=now - timedelta(minutes=1), confidence="HIGH"),
                ],
                visibility="FOG",
            ),
            repo=repo,
        )
        self.assertIsNotNone(d2.latest_assessment)
        self.assertGreater(d2.latest_assessment.telemetry.leg1_reported_delay_min, 13.0)

        bench = run_judge_benchmark()
        self.assertEqual(bench["total_scenarios"], 6)
        self.assertEqual(bench["fog_mode"]["false_alarms"], 0)
        self.assertGreaterEqual(bench["naive_app"]["false_alarms_or_spam"], 1)
        self.assertGreaterEqual(bench["naive_app"]["missed_emergencies"], 1)


    def test_live_irctc_parsers_and_fallback(self):
        from feeds.live_rail_provider import (
            LiveRailFeedProvider,
            _parse_irctc_dev_response,
            _parse_rapidapi_response,
        )

        now = datetime(2026, 12, 17, 18, 0, tzinfo=timezone.utc)
        p1 = _parse_irctc_dev_response(
            {"data": {"delay_minutes": 17, "platform": "4", "current_station_name": "Etawah Jn", "mins_since_update": 5}},
            now,
        )
        self.assertEqual(p1["delay_min"], 17.0)
        self.assertEqual(p1["platform"], "4")
        self.assertEqual(p1["staleness_min"], 5.0)

        p2 = _parse_rapidapi_response(
            {"data": {"delay": 22, "platform_number": "6", "is_cancelled": False}},
            now,
        )
        self.assertEqual(p2["delay_min"], 22.0)
        self.assertEqual(p2["platform"], "6")

        # Without env keys, LiveRailFeedProvider safely falls back to simulator without crashing
        provider = LiveRailFeedProvider()
        repo = LocalMemoryRepository()
        d = create_trip_action(_sample_trip("live_irctc"), repo=repo)
        pkt, _ = provider.get_telemetry(d.trip, tick=1)
        self.assertIsNotNone(pkt)

    def test_impossible_overnight_connection_marked_missed_even_when_stale(self):
        """Regression test: Lucknow->Ujjain arriving Day +1 17:00 IST with Ujjain->Indore departing Day 0 10:45 IST
        must be MISSED (not 100% SAFE via silent +24h wraparound), regardless of telemetry freshness."""
        from common.models import Leg1Info, Leg2Info, NotificationConfig, TelemetryPacket, TripState
        from engine.risk_engine import evaluate_trip

        ist = timezone(timedelta(hours=5, minutes=30))
        now = datetime(2026, 12, 19, 9, 0, tzinfo=ist).astimezone(timezone.utc)
        leg1_arr = datetime(2026, 12, 20, 17, 0, tzinfo=ist).astimezone(timezone.utc)  # Tomorrow 5:00 PM
        leg2_dep = datetime(2026, 12, 19, 10, 45, tzinfo=ist).astimezone(timezone.utc)  # Today 10:45 AM

        trip = TripState(
            trip_id="trp_ujn_indb",
            status="ACTIVE",
            mobility_profile="standard",
            demo_scenario="live_irctc",
            travel_date="2026-12-19",
            leg1=Leg1Info(
                train_id="19306",
                train_name="Lucknow - Ujjain Express",
                origin="LKO",
                interchange="UJN",
                scheduled_arrival=leg1_arr,
                platform="1",
            ),
            leg2=Leg2Info(
                train_id="19307",
                train_name="Ujjain - Indore Express",
                interchange="UJN",
                destination="INDB",
                scheduled_departure=leg2_dep,
                platform="2",
            ),
            notification=NotificationConfig(channel="web_push", target="instant-check"),
            created_at=now,
            updated_at=now,
        )
        stale_telemetry = TelemetryPacket(
            leg1_reported_delay_min=0.0,
            leg1_last_updated_at=now - timedelta(minutes=25),  # STALE
            leg1_source_confidence="LOW",
            leg1_delay_velocity_per_min=0.0,
            leg1_platform="1",
            leg2_reported_delay_min=0.0,
            leg2_last_updated_at=now - timedelta(minutes=25),
            leg2_source_confidence="LOW",
            leg2_platform="2",
            visibility="CLEAR",
        )
        assessment, _ = evaluate_trip(trip, stale_telemetry, now=now, tick=0)
        self.assertEqual(assessment.risk_state, "MISSED")
        self.assertLess(assessment.expected_slack_min, -1800.0)
        self.assertEqual(assessment.miss_probability, 1.0)
        self.assertEqual(assessment.make_probability_pct, 0.0)
        self.assertEqual(assessment.ci_low_pct, 0.0)
        self.assertEqual(assessment.ci_high_pct, 0.0)
        self.assertEqual(assessment.status_color, "RED")
        self.assertIsNone(assessment.decision_deadline_time)
        self.assertIn("IMPOSSIBLE CONNECTION", assessment.explanation)

    def test_naive_datetime_and_aware_now_do_not_crash(self):
        from common.models import Leg1Info, Leg2Info, NotificationConfig, TelemetryPacket, TripState
        from engine.recommender import _align_service_date
        from engine.risk_engine import evaluate_trip

        now = datetime(2026, 12, 19, 12, 0, tzinfo=timezone.utc)
        naive_arr = datetime(2026, 12, 19, 13, 0)
        naive_dep = datetime(2026, 12, 19, 13, 30)

        trip = TripState(
            trip_id="trp_naive",
            status="ACTIVE",
            mobility_profile="standard",
            demo_scenario="live_irctc",
            leg1=Leg1Info(train_id="12004", origin="NDLS", interchange="CNB", scheduled_arrival=naive_arr, platform="1"),
            leg2=Leg2Info(train_id="12380", interchange="CNB", destination="LKO", scheduled_departure=naive_dep, platform="1"),
            notification=NotificationConfig(channel="web_push", target="instant-check"),
            created_at=now,
            updated_at=now,
        )
        pkt = TelemetryPacket(
            leg1_reported_delay_min=0.0,
            leg1_last_updated_at=datetime(2026, 12, 19, 11, 58),
            leg2_last_updated_at=datetime(2026, 12, 19, 11, 58),
            leg1_platform="1",
            leg2_platform="1",
            visibility="CLEAR",
        )
        assessment, _ = evaluate_trip(trip, pkt, now=now, tick=0)
        self.assertIn(assessment.risk_state, ("SAFE", "WATCH", "AT_RISK", "MISSED"))
        aligned = _align_service_date(datetime(2026, 12, 19, 0, 30, tzinfo=timezone.utc), datetime(2026, 12, 19, 23, 0))
        self.assertEqual(aligned.day, 20)

    def test_platform_normalization_treats_pf_and_leading_zeros_as_same_platform(self):
        t = estimate_transfer_time("CNB", "PF 03", "Platform 3", heavy_luggage=True, fob_outage=True, coach_position="rear")
        self.assertEqual(t.from_platform, "3")
        self.assertEqual(t.to_platform, "3")
        self.assertEqual(t.heavy_luggage_min, 0.0)
        self.assertEqual(t.fob_outage_min, 0.0)
        self.assertEqual(t.coach_walk_min, 0.0)

    def test_peak_hour_uses_ist_not_utc(self):
        # 18:00 IST == 12:30 UTC (peak hour in India)
        ist_evening_rush = datetime(2026, 12, 19, 12, 30, tzinfo=timezone.utc)
        # 18:00 UTC == 23:30 IST (late night, NOT peak hour in India)
        ist_late_night = datetime(2026, 12, 19, 18, 0, tzinfo=timezone.utc)
        t_rush = estimate_transfer_time("CNB", "1", "1", visibility="CLEAR", at_time=ist_evening_rush)
        t_night = estimate_transfer_time("CNB", "1", "1", visibility="CLEAR", at_time=ist_late_night)
        self.assertEqual(t_rush.fog_crowding_min, 1.5)
        self.assertEqual(t_night.fog_crowding_min, 0.0)

    def test_find_backup_trains_crosses_midnight_ist(self):
        from feeds.timetable_service import IST, find_backup_trains

        # Late night at 23:30 IST on 2026-12-19: NDLS -> LKO 12004 departs 06:10 IST on 2026-12-20 (~6h40m later, within 480m)
        after_late_night = datetime(2026, 12, 19, 23, 30, tzinfo=IST).astimezone(timezone.utc)
        res = find_backup_trains("NDLS", "LKO", "2026-12-19", after_late_night, exclude_train_no="12430", limit=3)
        train_nos = [b["train_no"] for b in res["backups"]]
        self.assertIn("12004", train_nos)

    def test_timetable_cache_default_and_custom_ttl_thread_safe(self):
        """Regression test: duplicate _cache_set previously dropped default ttl_sec, breaking fetch_irctc_trains_between."""
        from feeds.timetable_service import _cache_get, _cache_set, clear_timetable_cache

        clear_timetable_cache()
        _cache_set("default_ttl_key", {"ok": True})  # Must work with 2 args
        _cache_set("custom_ttl_key", {"ok": 2}, 60.0)  # Must also work with 3 args
        self.assertEqual(_cache_get("default_ttl_key"), {"ok": True})
        self.assertEqual(_cache_get("custom_ttl_key"), {"ok": 2})
        clear_timetable_cache()
        self.assertIsNone(_cache_get("default_ttl_key"))
        self.assertIsNone(_cache_get("custom_ttl_key"))


if __name__ == "__main__":
    unittest.main()
