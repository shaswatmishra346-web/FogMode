"""Regression tests for hackathon-winning correctness, AWS observability, and Responsible GenAI fixes."""
from __future__ import annotations

import json
import os
import sys
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import patch

BACKEND_DIR = Path(__file__).resolve().parent.parent
PROJECT_ROOT = BACKEND_DIR.parent
SRC_DIR = BACKEND_DIR / "src"
for p in (str(BACKEND_DIR), str(SRC_DIR)):
    if p not in sys.path:
        sys.path.insert(0, p)

os.environ["MOCK_AWS"] = "true"
os.environ["DISABLE_BACKGROUND_SCHEDULER"] = "true"

from common.db import LocalMemoryRepository
from common.models import CreateTripRequest, Leg1Info, Leg2Info, NotificationConfig
from engine.monte_carlo import run_monte_carlo_connection
from engine.plan_b import compute_plan_b_route
from engine.transfer_time import estimate_transfer_time, extract_station_code, get_station_config
from handlers.alert_dispatcher import verify_bedrock_preserves_facts
from handlers.api_handler import create_trip_action, lambda_handler as api_lambda_handler
from handlers.trip_evaluator import build_cloudwatch_emf_payload, lambda_handler as eval_lambda_handler


class TestHackathonWinningFixes(unittest.TestCase):
    def test_station_code_extraction_fixes_plan_b_and_platform_matrix(self):
        self.assertEqual(extract_station_code("Kanpur Central (CNB)"), "CNB")
        self.assertEqual(extract_station_code("Lucknow (LKO)"), "LKO")
        self.assertEqual(extract_station_code("  pryj "), "PRYJ")

        # Autocomplete label 'Lucknow (LKO)' must resolve to LKO's real config (not generic fallback)
        lko = get_station_config("Lucknow (LKO)")
        self.assertEqual(lko["code"], "LKO")
        self.assertFalse(lko.get("is_default_profile", False))

        # Autocomplete label 'Kanpur Central (CNB)' must return Etawah Jn early-alight Plan B
        pb = compute_plan_b_route("Kanpur Central (CNB)", "Lucknow Jn (LKO)", "12380")
        self.assertIsNotNone(pb)
        self.assertIn("Etawah", pb.alight_station)

    def test_wheelchair_and_senior_fob_outage_penalties(self):
        std = estimate_transfer_time("CNB", "1", "7", mobility_profile="standard", fob_outage=True)
        sen = estimate_transfer_time("CNB", "1", "7", mobility_profile="senior", fob_outage=True)
        acc = estimate_transfer_time("CNB", "1", "7", mobility_profile="accessible", fob_outage=True)
        whc = estimate_transfer_time("CNB", "1", "7", mobility_profile="wheelchair", fob_outage=True)
        self.assertEqual(std.fob_outage_min, 3.0)
        self.assertEqual(sen.fob_outage_min, 4.0)
        self.assertEqual(acc.fob_outage_min, 4.5)
        self.assertEqual(whc.fob_outage_min, 5.0)

    def test_monte_carlo_does_not_double_count_fog_drift(self):
        # Scheduled gap = 25m, reported delay = 10m, drift_added = 4m -> raw_gap_min = 25 - 14 = 11m
        # Passing drift_added_min=4.0 must match the un-drifted baseline (raw_gap_min=15m, drift=0m)
        base = run_monte_carlo_connection(
            train_id="12180",
            reported_delay_min=10.0,
            staleness_min=1.0,
            raw_gap_min=15.0,
            transfer_mu_min=7.0,
            transfer_sigma_min=1.0,
            arrival_sigma_min=2.0,
            time_remaining_min=25.0,
            delay_history=[10.0],
            drift_added_min=0.0,
            seed=99,
        )
        drifted = run_monte_carlo_connection(
            train_id="12180",
            reported_delay_min=10.0,
            staleness_min=1.0,
            raw_gap_min=11.0,
            transfer_mu_min=7.0,
            transfer_sigma_min=1.0,
            arrival_sigma_min=2.0,
            time_remaining_min=25.0,
            delay_history=[10.0],
            drift_added_min=4.0,
            seed=99,
        )
        self.assertAlmostEqual(base.make_probability_pct, drifted.make_probability_pct, places=1)

    def test_stay_vs_switch_exposes_ist_arrival_times(self):
        repo = LocalMemoryRepository()
        now = datetime(2026, 12, 18, 13, 0, tzinfo=timezone.utc)
        req = CreateTripRequest(
            leg1=Leg1Info(
                train_id="12180",
                origin="Agra Fort (AF)",
                interchange="Kanpur Central (CNB)",
                scheduled_arrival=now + timedelta(minutes=30),
                platform="3",
            ),
            leg2=Leg2Info(
                train_id="12380",
                interchange="Kanpur Central (CNB)",
                destination="Lucknow Jn (LKO)",
                scheduled_departure=now + timedelta(minutes=50),
                platform="5",
            ),
            notification=NotificationConfig(channel="email", target="test@example.com"),
        )
        d = create_trip_action(req, repo=repo)
        svs = d.latest_assessment.stay_vs_switch
        self.assertIn("expected_arrival_ist", svs["plan_a"])
        self.assertTrue(svs["plan_a"]["expected_arrival_ist"].endswith("IST"))
        self.assertIn("IST", svs["summary_line"])
        self.assertIsNotNone(d.latest_assessment.plan_b)

    def test_bedrock_fact_integrity_guardrail(self):
        detail = {
            "alert_type": "AT_RISK",
            "miss_probability": 0.78,
            "leg1": {"train_id": "12004"},
            "leg2": {"train_id": "12380"},
            "next_services": [{"train_id": "12180"}],
        }
        good = "Train 12004 late hai -> Train 12380 chhootne ka 78% risk. Backup Train 12180 lein."
        bad_missing_train = "Train 12004 late hai -> connection chhootne ka 78% risk. Backup Train 12180 lein."
        bad_wrong_pct = "Train 12004 late hai -> Train 12380 chhootne ka 30% risk. Backup Train 12180 lein."
        self.assertTrue(verify_bedrock_preserves_facts(detail, good))
        self.assertFalse(verify_bedrock_preserves_facts(detail, bad_missing_train))
        self.assertFalse(verify_bedrock_preserves_facts(detail, bad_wrong_pct))

    def test_cloudwatch_emf_payload_and_api_health_route(self):
        emf = build_cloudwatch_emf_payload(
            evaluated=4,
            alerts_emitted=1,
            false_alarms_suppressed=2,
            deadline_bypasses=1,
            stranded_escalations=0,
            now_ms=1700000000000,
        )
        self.assertEqual(emf["_aws"]["CloudWatchMetrics"][0]["Namespace"], "FogMode")
        self.assertEqual(emf["FalseAlarmsSuppressed"], 2)
        self.assertEqual(emf["DeadlineBypasses"], 1)

        resp = api_lambda_handler({"requestContext": {"http": {"method": "GET", "path": "/health"}}})
        self.assertEqual(resp["statusCode"], 200)
        body = json.loads(resp["body"])
        self.assertEqual(body["status"], "ok")

    def test_trip_evaluator_lambda_emits_emf_metrics(self):
        with patch("builtins.print") as mock_print:
            res = eval_lambda_handler({})
        self.assertIn("false_alarms_suppressed", res)
        self.assertTrue(mock_print.called)
        logged = json.loads(mock_print.call_args[0][0])
        self.assertIn("_aws", logged)
        self.assertEqual(logged["_aws"]["CloudWatchMetrics"][0]["Namespace"], "FogMode")

    def test_live_api_config_endpoint_localhost_only(self):
        from fastapi.testclient import TestClient
        import local_server

        client = TestClient(local_server.app)
        with patch.dict(
            os.environ,
            {"IRCTC_API_KEY": "", "RAPIDAPI_KEY": "", "RAIL_API_URL": ""},
            clear=False,
        ):
            r = client.post("/config/live-api", json={"irctc_api_key": "", "feed_provider": "simulator"})
            self.assertEqual(r.status_code, 200)
            self.assertFalse(r.json()["irctc_configured"])

            with patch.dict(os.environ, {"MOCK_AWS": "false"}):
                r_denied = client.post("/config/live-api", json={"irctc_api_key": "secret"})
                self.assertEqual(r_denied.status_code, 403)

    def test_lambda_serves_ui_and_passenger_api_routes(self):
        r_home = api_lambda_handler({"requestContext": {"http": {"method": "GET", "path": "/"}}})
        self.assertEqual(r_home["statusCode"], 200)
        self.assertIn("text/html", r_home["headers"]["Content-Type"])
        self.assertIn("Fog Mode", r_home["body"])

        r_trip = api_lambda_handler({"requestContext": {"http": {"method": "GET", "path": "/trip/demo-token-123"}}})
        self.assertEqual(r_trip["statusCode"], 200)
        self.assertIn("text/html", r_trip["headers"]["Content-Type"])

        r_adv = api_lambda_handler({"requestContext": {"http": {"method": "GET", "path": "/advanced"}}})
        self.assertEqual(r_adv["statusCode"], 200)
        self.assertIn("DEMO / TECHNICAL VIEW", r_adv["body"])

        r_lookup = api_lambda_handler(
            {
                "requestContext": {"http": {"method": "GET", "path": "/api/trains/lookup"}},
                "queryStringParameters": {"q": "12004"},
            }
        )
        self.assertEqual(r_lookup["statusCode"], 200)
        self.assertEqual(json.loads(r_lookup["body"])["trains"][0]["trainNo"], "12004")

        r_sch = api_lambda_handler(
            {
                "requestContext": {"http": {"method": "GET", "path": "/api/trains/12004/schedule"}},
                "queryStringParameters": {"date": "2026-12-18"},
            }
        )
        self.assertEqual(r_sch["statusCode"], 200)
        self.assertTrue(json.loads(r_sch["body"])["found"])

        r_bk = api_lambda_handler(
            {
                "requestContext": {"http": {"method": "GET", "path": "/api/backups"}},
                "queryStringParameters": {"from": "CNB", "to": "LKO", "date": "2026-12-18", "after": "17:00"},
            }
        )
        self.assertEqual(r_bk["statusCode"], 200)
        self.assertIn("backups", json.loads(r_bk["body"]))

    def test_template_and_ui_consistency(self):
        template_text = (PROJECT_ROOT / "template.yaml").read_text(encoding="utf-8")
        self.assertIn("- PATCH", template_text)
        has_catch_all = "Path: $default" in template_text and "Method: ANY" in template_text
        self.assertTrue(has_catch_all or ("UpdateTrip:" in template_text and "GetHealth:" in template_text))
        self.assertIn("PassengerAppUrl:", template_text)
        self.assertIn("JudgeDemoUrl:", template_text)
        self.assertIn("StepFunctionsExecutionPolicy:", template_text)
        self.assertIn("SNSPublishMessagePolicy:", template_text)
        api_handler_text = (BACKEND_DIR / "src" / "handlers" / "api_handler.py").read_text(encoding="utf-8")
        self.assertIn('"/health"', api_handler_text)
        self.assertIn('method == "PATCH"', api_handler_text)
        self.assertIn("FalseAlarmsSuppressed", template_text)

        index_html = (BACKEND_DIR / "static" / "index.html").read_text(encoding="utf-8")
        self.assertIn("planA.probability_pct", index_html)
        self.assertIn("planB.probability_pct", index_html)
        self.assertIn("expected_arrival_ist", index_html)
        self.assertNotIn(': "90%"', index_html)


if __name__ == "__main__":
    unittest.main()
