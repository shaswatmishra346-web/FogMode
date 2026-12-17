"""Unit tests for core risk decision engine, hysteresis, and anti-spam (R1-R7)."""
from __future__ import annotations

import sys
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "src"))

from common.models import Leg1Info, Leg2Info, NotificationConfig, TelemetryPacket, TripState
from engine.risk_engine import evaluate_trip


def _make_trip(
    sched_arr: datetime,
    sched_dep: datetime,
    p1: str = "3",
    p2: str = "3",
    **kwargs,
) -> TripState:
    return TripState(
        trip_id="trp_test",
        leg1=Leg1Info(
            train_id="12004",
            origin="NDLS",
            interchange="CNB",
            scheduled_arrival=sched_arr,
            platform=p1,
        ),
        leg2=Leg2Info(
            train_id="12420",
            interchange="CNB",
            destination="Lucknow Jn (LKO)",
            scheduled_departure=sched_dep,
            platform=p2,
        ),
        notification=NotificationConfig(),
        created_at=sched_arr - timedelta(hours=1),
        updated_at=sched_arr - timedelta(hours=1),
        **kwargs,
    )


class TestRiskEngine(unittest.TestCase):
    def setUp(self):
        self.arr = datetime(2026, 12, 17, 18, 22, tzinfo=timezone.utc)
        self.dep = datetime(2026, 12, 17, 18, 35, tzinfo=timezone.utc)

    def test_R1_comfortable_connection(self):
        now = self.arr - timedelta(minutes=25)
        trip = _make_trip(self.arr, self.dep, p1="3", p2="3")
        pkt = TelemetryPacket(
            leg1_reported_delay_min=0.0,
            leg1_last_updated_at=now - timedelta(minutes=1),
            leg1_source_confidence="HIGH",
            leg1_platform="3",
            leg2_reported_delay_min=0.0,
            leg2_last_updated_at=now - timedelta(minutes=1),
            leg2_platform="3",
            visibility="CLEAR",
        )
        res, _ = evaluate_trip(trip, pkt, now=now, tick=1)
        self.assertEqual(res.risk_state, "SAFE")
        self.assertFalse(res.should_alert)

    def test_R2_single_spike_stale_dropout_anti_spam(self):
        now = self.arr - timedelta(minutes=35)
        trip = _make_trip(self.arr, self.dep, p1="3", p2="3", last_freshness="LIVE")
        pkt = TelemetryPacket(
            leg1_reported_delay_min=8.0,
            leg1_last_updated_at=now - timedelta(minutes=13),
            leg1_source_confidence="LOW",
            leg1_delay_velocity_per_min=0.3,
            leg1_platform="3",
            leg2_reported_delay_min=0.0,
            leg2_last_updated_at=now - timedelta(minutes=1),
            leg2_platform="3",
            visibility="FOG",
        )
        res, _ = evaluate_trip(trip, pkt, now=now, tick=2)
        self.assertEqual(res.risk_state, "WATCH")
        self.assertFalse(res.should_alert)
        self.assertIsNotNone(res.suppression_reason)
        self.assertIn("Single-spike stale guard", res.suppression_reason)

    def test_R3_urgency_override_near_station(self):
        now = self.arr - timedelta(minutes=12)
        trip = _make_trip(self.arr, self.dep, p1="3", p2="7", last_freshness="LIVE")
        pkt = TelemetryPacket(
            leg1_reported_delay_min=4.0,
            leg1_last_updated_at=now - timedelta(minutes=12),
            leg1_source_confidence="LOW",
            leg1_delay_velocity_per_min=0.2,
            leg1_platform="3",
            leg2_reported_delay_min=0.0,
            leg2_last_updated_at=now - timedelta(minutes=1),
            leg2_platform="7",
            visibility="FOG",
        )
        res, _ = evaluate_trip(trip, pkt, now=now, tick=3)
        self.assertEqual(res.risk_state, "AT_RISK")
        self.assertTrue(res.should_alert)
        self.assertEqual(res.alert_type, "AT_RISK")

    def test_R4_cooldown_prevents_duplicate_spam(self):
        now = self.arr - timedelta(minutes=20)
        trip = _make_trip(
            self.arr,
            self.dep,
            p1="3",
            p2="7",
            was_alerted_at_risk=True,
            last_alert_at=now - timedelta(minutes=4),
            last_alert_slack_min=-5.0,
            last_recommended_train_id="12180",
            risk_state="AT_RISK",
        )
        pkt = TelemetryPacket(
            leg1_reported_delay_min=10.0,
            leg1_last_updated_at=now - timedelta(minutes=2),
            leg1_source_confidence="HIGH",
            leg1_platform="3",
            leg2_reported_delay_min=0.0,
            leg2_last_updated_at=now - timedelta(minutes=1),
            leg2_platform="7",
            visibility="FOG",
        )
        res, _ = evaluate_trip(trip, pkt, now=now, tick=5)
        self.assertEqual(res.risk_state, "AT_RISK")
        self.assertFalse(res.should_alert)
        self.assertIn("cooldown", (res.suppression_reason or "").lower())

    def test_R5_platform_swap_bypasses_cooldown(self):
        now = self.arr - timedelta(minutes=20)
        trip = _make_trip(
            self.arr,
            self.dep,
            p1="3",
            p2="3",
            was_alerted_at_risk=True,
            last_alert_at=now - timedelta(minutes=4),
            last_alert_slack_min=-1.0,
            last_recommended_train_id="12180",
            risk_state="AT_RISK",
        )
        # Leg 2 moves from Plat 3 to Plat 9 -> slack drops sharply (> 3 min)
        pkt = TelemetryPacket(
            leg1_reported_delay_min=10.0,
            leg1_last_updated_at=now - timedelta(minutes=1),
            leg1_source_confidence="HIGH",
            leg1_platform="3",
            leg2_reported_delay_min=0.0,
            leg2_last_updated_at=now - timedelta(minutes=1),
            leg2_platform="9",
            visibility="FOG",
        )
        res, _ = evaluate_trip(trip, pkt, now=now, tick=6)
        self.assertTrue(res.should_alert)
        self.assertEqual(res.alert_type, "ESCALATION")

    def test_R6_backup_train_disrupted_escalates(self):
        now = self.arr - timedelta(minutes=20)
        trip = _make_trip(
            self.arr,
            self.dep,
            p1="3",
            p2="7",
            was_alerted_at_risk=True,
            last_alert_at=now - timedelta(minutes=4),
            last_alert_slack_min=-5.0,
            last_recommended_train_id="12180",
            risk_state="AT_RISK",
        )
        pkt = TelemetryPacket(
            leg1_reported_delay_min=10.0,
            leg1_last_updated_at=now - timedelta(minutes=2),
            leg1_source_confidence="HIGH",
            leg1_platform="3",
            leg2_reported_delay_min=0.0,
            leg2_last_updated_at=now - timedelta(minutes=1),
            leg2_platform="7",
            visibility="FOG",
            disrupted_backup_trains={"12180": -1.0},
        )
        res, _ = evaluate_trip(trip, pkt, now=now, tick=7)
        self.assertTrue(res.should_alert)
        self.assertEqual(res.alert_type, "ESCALATION")
        self.assertEqual(res.next_services[0].train_id, "11109")

    def test_R7_recovery_sends_single_all_clear_after_two_safe_ticks(self):
        now = self.arr - timedelta(minutes=20)
        trip = _make_trip(
            self.arr,
            self.dep,
            p1="3",
            p2="3",
            was_alerted_at_risk=True,
            last_alert_at=now - timedelta(minutes=5),
            risk_state="AT_RISK",
        )
        safe_pkt = TelemetryPacket(
            leg1_reported_delay_min=2.0,
            leg1_last_updated_at=now - timedelta(minutes=1),
            leg1_source_confidence="HIGH",
            leg1_platform="3",
            leg2_reported_delay_min=10.0,  # Leg 2 also delayed -> safe!
            leg2_last_updated_at=now - timedelta(minutes=1),
            leg2_platform="3",
            visibility="CLEAR",
        )
        # Tick 1 SAFE -> hold confirmation
        res1, trip2 = evaluate_trip(trip, safe_pkt, now=now, tick=8)
        self.assertEqual(res1.risk_state, "SAFE")
        self.assertFalse(res1.should_alert)
        # Tick 2 SAFE -> send RECOVERY
        safe_pkt2 = safe_pkt.model_copy(
            update={
                "leg1_last_updated_at": now + timedelta(minutes=1),
                "leg2_last_updated_at": now + timedelta(minutes=1),
            }
        )
        res2, _ = evaluate_trip(trip2, safe_pkt2, now=now + timedelta(minutes=2), tick=9)
        self.assertEqual(res2.risk_state, "SAFE")
        self.assertTrue(res2.should_alert)
        self.assertEqual(res2.alert_type, "RECOVERY")


if __name__ == "__main__":
    unittest.main()
