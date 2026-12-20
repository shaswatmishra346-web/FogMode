"""End-to-end tests proving real weather fog detection directly drives Fog Mode risk & APIs."""
from __future__ import annotations

import json
import os
import sys
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import patch

BACKEND_DIR = Path(__file__).resolve().parent.parent
SRC_DIR = BACKEND_DIR / "src"
for p in (str(BACKEND_DIR), str(SRC_DIR)):
    if p not in sys.path:
        sys.path.insert(0, p)

os.environ["MOCK_AWS"] = "true"
os.environ["DISABLE_BACKGROUND_SCHEDULER"] = "true"

from common.models import Leg1Info, Leg2Info, NotificationConfig, TripState
from engine.risk_engine import evaluate_trip
from feeds.live_rail_provider import LiveRailFeedProvider, resolve_live_fog_context
from feeds.weather_service import classify_fog
from handlers.api_handler import lambda_handler as api_lambda_handler

UTC = timezone.utc


def _make_live_trip(now: datetime) -> TripState:
    return TripState(
        trip_id="trp_fog_test",
        status="ACTIVE",
        demo_scenario="live_irctc",
        auto_monitor=True,
        leg1=Leg1Info(
            train_id="12004",
            origin="NDLS",
            interchange="Kanpur Central (CNB)",
            scheduled_arrival=now + timedelta(minutes=30),
            platform="3",
        ),
        leg2=Leg2Info(
            train_id="12380",
            interchange="Kanpur Central (CNB)",
            destination="Lucknow Jn (LKO)",
            scheduled_departure=now + timedelta(minutes=45),
            platform="7",
        ),
        notification=NotificationConfig(channel="email", target="fog@example.com"),
        created_at=now - timedelta(hours=1),
        updated_at=now,
    )


def _dense_fog_sample(_station: str) -> dict:
    return {
        "found": True,
        "station_code": "CNB",
        "station_name": "Kanpur Central",
        "visibility_m": 150.0,
        "visibility_label": "150 m",
        **classify_fog(150.0, 45),
    }


def _clear_weather_sample(_station: str) -> dict:
    return {
        "found": True,
        "station_code": "CNB",
        "station_name": "Kanpur Central",
        "visibility_m": 8000.0,
        "visibility_label": "8.0 km",
        **classify_fog(8000.0, 0),
    }


class TestWeatherFogIntegration(unittest.TestCase):
    def test_imd_fog_classification_thresholds(self):
        self.assertEqual(classify_fog(120, 45)["fog_level"], "VERY_DENSE_FOG")
        self.assertEqual(classify_fog(350, 45)["fog_level"], "DENSE_FOG")
        self.assertEqual(classify_fog(750, 0)["fog_level"], "MODERATE_FOG")
        self.assertEqual(classify_fog(1800, 0)["fog_level"], "LIGHT_FOG")
        self.assertEqual(classify_fog(5000, 45)["fog_level"], "LIGHT_FOG")  # WMO fog code overrides visibility
        self.assertEqual(classify_fog(8000, 0)["fog_level"], "CLEAR")
        self.assertEqual(classify_fog(None, None)["fog_level"], "UNKNOWN")

    def test_resolve_live_fog_context_and_offline_fallback(self):
        vis_fog, vel_fog, note_fog = resolve_live_fog_context("CNB", delay_min=2.0, weather_fetcher=_dense_fog_sample)
        self.assertEqual(vis_fog, "FOG")
        self.assertEqual(vel_fog, 0.30)
        self.assertIn("Very Dense Fog", note_fog)
        self.assertIn("150 m", note_fog)

        vis_clr, vel_clr, _ = resolve_live_fog_context("CNB", delay_min=2.0, weather_fetcher=_clear_weather_sample)
        self.assertEqual(vis_clr, "CLEAR")
        self.assertEqual(vel_clr, 0.05)

        def _boom(_s: str):
            raise RuntimeError("Open-Meteo down")

        vis_fb, vel_fb, note_fb = resolve_live_fog_context("CNB", delay_min=12.0, weather_fetcher=_boom)
        self.assertEqual(vis_fb, "FOG")
        self.assertEqual(vel_fb, 0.15)
        self.assertIsNone(note_fb)

    def test_real_dense_fog_increases_transfer_time_and_miss_risk_even_with_low_delay(self):
        """Train running only 4m late in Very Dense Fog (150m) must have higher transfer time & miss risk than CLEAR."""
        now = datetime(2026, 12, 20, 14, 0, tzinfo=UTC)
        trip = _make_live_trip(now)
        fake_live = {"source": "irctc.dev", "delay_min": 4.0, "staleness_min": 6.0, "platform": "3", "cancelled": False, "current_station": "Etawah"}

        with patch.dict(os.environ, {"IRCTC_API_KEY": "test-key"}), patch(
            "feeds.live_rail_provider.fetch_live_train_status", return_value=fake_live
        ):
            pkt_fog, now_fog = LiveRailFeedProvider(strict_honest=True, weather_fetcher=_dense_fog_sample).get_telemetry(trip, tick=1)
            pkt_clr, now_clr = LiveRailFeedProvider(strict_honest=True, weather_fetcher=_clear_weather_sample).get_telemetry(trip, tick=1)

        self.assertEqual(pkt_fog.visibility, "FOG")
        self.assertEqual(pkt_clr.visibility, "CLEAR")
        self.assertGreater(pkt_fog.leg1_delay_velocity_per_min, pkt_clr.leg1_delay_velocity_per_min)
        self.assertIn("Very Dense Fog", pkt_fog.data_mode_note or "")

        a_fog, _ = evaluate_trip(trip, pkt_fog, now=now_fog, tick=1)
        a_clr, _ = evaluate_trip(trip, pkt_clr, now=now_clr, tick=1)
        self.assertGreater(a_fog.transfer.fog_crowding_min, a_clr.transfer.fog_crowding_min)
        self.assertGreater(a_fog.transfer.total_mu_min, a_clr.transfer.total_mu_min)
        self.assertGreater(a_fog.miss_probability, a_clr.miss_probability)

    def test_timetable_only_honest_mode_still_surfaces_live_fog_warning(self):
        now = datetime(2026, 12, 20, 14, 0, tzinfo=UTC)
        trip = _make_live_trip(now)
        with patch.dict(os.environ, {"IRCTC_API_KEY": "", "RAPIDAPI_KEY": "", "RAIL_API_URL": ""}):
            pkt, _ = LiveRailFeedProvider(strict_honest=True, weather_fetcher=_dense_fog_sample).get_telemetry(trip, tick=0)
        self.assertEqual(pkt.data_mode, "TIMETABLE_ONLY")
        self.assertFalse(pkt.is_live_data)
        self.assertEqual(pkt.visibility, "FOG")
        self.assertIn("Very Dense Fog", pkt.data_mode_note or "")

    def test_weather_fog_api_works_on_lambda_and_fastapi(self):
        with patch("handlers.api_handler.get_station_fog_weather", side_effect=_dense_fog_sample):
            resp = api_lambda_handler(
                {
                    "requestContext": {"http": {"method": "GET", "path": "/api/weather/fog"}},
                    "queryStringParameters": {"station": "CNB"},
                }
            )
        self.assertEqual(resp["statusCode"], 200)
        data = json.loads(resp["body"])
        self.assertTrue(data["found"])
        self.assertEqual(data["fog_level"], "VERY_DENSE_FOG")

        from fastapi.testclient import TestClient
        import local_server

        with patch("local_server.get_station_fog_weather", side_effect=_dense_fog_sample):
            r = TestClient(local_server.app).get("/api/weather/fog?station=CNB")
        self.assertEqual(r.status_code, 200)
        self.assertEqual(r.json()["fog_level"], "VERY_DENSE_FOG")


if __name__ == "__main__":
    unittest.main()
