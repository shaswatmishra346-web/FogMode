"""End-to-end tests for all 4 hackathon demo scenarios + REST API contract."""
from __future__ import annotations

import os
import sys
import unittest
from datetime import datetime, timezone
from pathlib import Path

os.environ["MOCK_AWS"] = "true"
sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "src"))

from common.db import LocalMemoryRepository
from common.models import CreateTripRequest, InjectOverrideRequest, Leg1Info, Leg2Info, NotificationConfig
from handlers.api_handler import (
    create_trip_action,
    delete_trip_action,
    get_stations_payload,
    inject_override_action,
    tick_trip_action,
)


def _create_scenario_trip(repo: LocalMemoryRepository, scenario: str, p1: str = "3", p2: str = "5"):
    req = CreateTripRequest(
        leg1=Leg1Info(
            train_id="12004",
            origin="New Delhi (NDLS)",
            interchange="CNB",
            scheduled_arrival=datetime(2026, 12, 17, 18, 22, tzinfo=timezone.utc),
            platform=p1,
        ),
        leg2=Leg2Info(
            train_id="12420",
            interchange="CNB",
            destination="Lucknow Jn (LKO)",
            scheduled_departure=datetime(2026, 12, 17, 18, 40, tzinfo=timezone.utc),
            platform=p2,
        ),
        mobility_profile="standard",
        demo_scenario=scenario,
        notification=NotificationConfig(channel="email", target="judge@aws.com"),
    )
    return create_trip_action(req, repo=repo)


class TestEndToEndScenarios(unittest.TestCase):
    def test_scenario_1_winter_fog_cascade(self):
        repo = LocalMemoryRepository()
        detail = _create_scenario_trip(repo, "winter_fog_cascade")
        trip_id = detail.trip.trip_id
        states = [detail.latest_assessment.risk_state]
        for _ in range(10):
            detail = tick_trip_action(trip_id, steps=1, repo=repo)
            states.append(detail.latest_assessment.risk_state)

        self.assertIn("SAFE", states)
        self.assertIn("WATCH", states)
        self.assertIn("AT_RISK", states)
        at_risk_alerts = [a for a in detail.alerts if a.alert_type == "AT_RISK"]
        self.assertEqual(len(at_risk_alerts), 1)
        self.assertGreaterEqual(len(detail.latest_assessment.next_services), 1)
        self.assertGreaterEqual(detail.latest_assessment.next_services[0].confidence_pct, 85)

    def test_scenario_2_patchy_signal_dropout_zero_false_alarms(self):
        repo = LocalMemoryRepository()
        detail = _create_scenario_trip(repo, "patchy_signal_dropout", p1="3", p2="3")
        trip_id = detail.trip.trip_id
        states = [detail.latest_assessment.risk_state]
        for _ in range(8):
            detail = tick_trip_action(trip_id, steps=1, repo=repo)
            states.append(detail.latest_assessment.risk_state)

        self.assertIn("SAFE", states)
        self.assertIn("WATCH", states)
        self.assertEqual(states[-1], "SAFE")
        self.assertEqual(len(detail.alerts), 0)

    def test_scenario_3_platform_swap_crunch(self):
        repo = LocalMemoryRepository()
        detail = _create_scenario_trip(repo, "platform_swap_crunch", p1="2", p2="2")
        trip_id = detail.trip.trip_id
        # Ticks 0..2 SAFE, Tick 3 swaps Plat 2 -> Plat 9 -> immediate AT_RISK
        for _ in range(3):
            detail = tick_trip_action(trip_id, steps=1, repo=repo)
        self.assertEqual(detail.latest_assessment.risk_state, "AT_RISK")
        self.assertEqual(len(detail.alerts), 1)
        self.assertEqual(detail.alerts[0].alert_type, "AT_RISK")

    def test_scenario_4_backup_train_escalation(self):
        repo = LocalMemoryRepository()
        detail = _create_scenario_trip(repo, "backup_train_escalation")
        trip_id = detail.trip.trip_id
        for _ in range(5):
            detail = tick_trip_action(trip_id, steps=1, repo=repo)

        alert_types = [a.alert_type for a in detail.alerts]
        self.assertIn("AT_RISK", alert_types)
        self.assertIn("ESCALATION", alert_types)
        # Escalated alert must recommend 11109 after 12180 is cancelled
        self.assertIn("11109", detail.alerts[-1].body)

    def test_api_stations_inject_and_delete(self):
        stations = get_stations_payload()
        self.assertGreaterEqual(len(stations["stations"]), 2)
        self.assertEqual(len(stations["scenarios"]), 6)

        repo = LocalMemoryRepository()
        detail = _create_scenario_trip(repo, "winter_fog_cascade")
        tid = detail.trip.trip_id
        injected = inject_override_action(
            tid,
            InjectOverrideRequest(leg1_delay_min=14, leg2_platform="9", visibility="FOG"),
            repo=repo,
        )
        self.assertIn(injected.latest_assessment.risk_state, ("AT_RISK", "MISSED"))
        deleted = delete_trip_action(tid, repo=repo)
        self.assertEqual(deleted["status"], "COMPLETED")


if __name__ == "__main__":
    unittest.main()
