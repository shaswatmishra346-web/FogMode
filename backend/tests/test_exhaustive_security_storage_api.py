"""Exhaustive edge-case tests for Security Validators, Rate Limiter, Sensor Fusion, SQLite Repo & API Handler."""
from __future__ import annotations

import json
import os
import sys
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "src"))
os.environ["MOCK_AWS"] = "true"
os.environ["DISABLE_LIVE_WEATHER"] = "true"

from common.models import AlertRecord, CreateTripRequest, Leg1Info, Leg2Info, NotificationConfig
from common.security import SlidingWindowRateLimiter, generate_trip_token, mask_contact, validate_email, validate_phone
from common.sqlite_repo import SQLiteRepository
from engine.uncertainty import fuse_telemetry_sources
from handlers.api_handler import create_trip_action, lambda_handler as api_lambda_handler

UTC = timezone.utc


class TestExhaustiveSecurityStorageApi(unittest.TestCase):
    pass


# --- 1. Phone Validator (20 tests) ---
_PHONE_CASES = [
    ("9876543210", True, "+919876543210"),
    ("09876543210", True, "+919876543210"),
    ("919876543210", True, "+919876543210"),
    ("+919876543210", True, "+919876543210"),
    ("+91 98765-43210", True, "+919876543210"),
    ("(+91) 98765 43210", True, "+919876543210"),
    ("+14155238886", True, "+14155238886"),
    ("+447911123456", True, "+447911123456"),
    ("+911234567890", True, "+911234567890"),
    ("98765 43210", True, "+919876543210"),
    ("", False, None),
    ("   ", False, None),
    ("12345", False, None),
    ("987654321", False, None),
    ("9876543210123456789", False, None),
    ("abcdefghij", False, None),
    ("+12345", False, None),
    ("+abc1234567890", False, None),
    ("++++", False, None),
    ("000000", False, None),
]
for _i, (_raw, _ok, _norm) in enumerate(_PHONE_CASES):
    def _mk(raw=_raw, ok=_ok, norm=_norm):
        def _t(self):
            got_ok, got_val = validate_phone(raw)
            self.assertEqual(got_ok, ok)
            if ok:
                self.assertEqual(got_val, norm)
        return _t
    setattr(TestExhaustiveSecurityStorageApi, f"test_phone_{_i:02d}", _mk())

# --- 2. Email Validator (16 tests) ---
_EMAIL_CASES = [
    ("a@b.co", True),
    ("user@example.com", True),
    ("User.Name+tag@sub.example.in", True),
    ("  hello@domain.org  ", True),
    ("test_123@my-domain.com", True),
    ("A@B.IO", True),
    ("", False),
    ("   ", False),
    ("notanemail", False),
    ("@example.com", False),
    ("user@", False),
    ("user@domain", False),
    ("user@domain.c", False),
    ("user name@example.com", False),
    ("a" * 250 + "@b.com", False),
    ("user@@example.com", False),
]
for _i, (_raw, _ok) in enumerate(_EMAIL_CASES):
    def _mk(raw=_raw, ok=_ok):
        def _t(self):
            got_ok, got_val = validate_email(raw)
            self.assertEqual(got_ok, ok)
            if ok:
                self.assertEqual(got_val, raw.strip().lower())
        return _t
    setattr(TestExhaustiveSecurityStorageApi, f"test_email_{_i:02d}", _mk())

# --- 3. Contact Masking & Tokens (10 tests) ---
for _i, (_raw, _must_not_contain) in enumerate([
    ("+919876543210", "987654"),
    ("9876543210", "987654"),
    ("alice@example.com", "alice"),
    ("b@example.com", "b@"),
    ("12345", "12345"),
    ("", "dummy"),
    (None, "dummy"),
]):
    def _mk(raw=_raw, bad=_must_not_contain):
        def _t(self):
            m = mask_contact(raw)
            self.assertIsInstance(m, str)
            if raw:
                self.assertNotIn(bad, m)
        return _t
    setattr(TestExhaustiveSecurityStorageApi, f"test_mask_{_i:02d}", _mk())

setattr(TestExhaustiveSecurityStorageApi, "test_tokens_unique", lambda self: self.assertEqual(
    len({generate_trip_token() for _ in range(50)}), 50
))
def _test_rate_limiter_prunes(self):
    rl = SlidingWindowRateLimiter()
    for i in range(1050):
        rl.allow(f"ip_{i}:b", max_requests=5, window_seconds=0.01)
    self.assertTrue(rl.allow("fresh:b", max_requests=5, window_seconds=60.0)[0])


def _test_rate_limiter_blocks(self):
    rl = SlidingWindowRateLimiter()
    self.assertTrue(rl.allow("k", 2, 60.0)[0])
    self.assertTrue(rl.allow("k", 2, 60.0)[0])
    self.assertFalse(rl.allow("k", 2, 60.0)[0])
    rl.reset()
    self.assertTrue(rl.allow("k", 2, 60.0)[0])


setattr(TestExhaustiveSecurityStorageApi, "test_rate_limiter_prunes_large_table", _test_rate_limiter_prunes)
setattr(TestExhaustiveSecurityStorageApi, "test_rate_limiter_blocks_over_limit", _test_rate_limiter_blocks)

# --- 4. Sensor Fusion Edge Cases (8 tests) ---
_NOW = datetime(2026, 12, 20, 12, 0, tzinfo=UTC)
for _i, (_srcs, _exp_conf) in enumerate([
    ([], "LOW"),
    ([{"delay_min": 5, "last_updated_at": _NOW - timedelta(minutes=1), "confidence": "HIGH"}], "HIGH"),
    ([{"delay_min": 5, "last_updated_at": _NOW - timedelta(minutes=6), "confidence": "MEDIUM"}], "MEDIUM"),
    ([{"delay_min": 5, "last_updated_at": _NOW - timedelta(minutes=15), "confidence": "LOW"}], "LOW"),
    ([
        {"delay_min": 10, "last_updated_at": _NOW - timedelta(minutes=1), "confidence": "HIGH"},
        {"delay_min": 11, "last_updated_at": _NOW - timedelta(minutes=2), "confidence": "HIGH"},
    ], "HIGH"),
    ([
        {"delay_min": 2, "last_updated_at": _NOW - timedelta(minutes=1), "confidence": "HIGH"},
        {"delay_min": 25, "last_updated_at": _NOW - timedelta(minutes=1), "confidence": "HIGH"},
    ], "LOW"),  # big spread forces LOW confidence!
    ([{"delay_min": 12, "last_updated_at": (_NOW - timedelta(minutes=2)).isoformat(), "confidence": "HIGH"}], "HIGH"),
    ([
        {"delay_min": 4, "last_updated_at": _NOW - timedelta(minutes=1), "confidence": "HIGH"},
        {"delay_min": 20, "last_updated_at": _NOW - timedelta(minutes=20), "confidence": "LOW"},
    ], "LOW"),
]):
    def _mk(srcs=_srcs, ec=_exp_conf):
        def _t(self):
            fused = fuse_telemetry_sources(srcs, _NOW)
            self.assertEqual(fused.source_confidence, ec)
            self.assertEqual(fused.sources_used, len(srcs))
        return _t
    setattr(TestExhaustiveSecurityStorageApi, f"test_fusion_{_i:02d}", _mk())

# --- 5. API Handler Lambda Routes Matrix (22 tests) ---
_GET_ROUTES = [
    ("/", 200),
    ("/trip/some-token", 200),
    ("/advanced", 200),
    ("/favicon.ico", 200),
    ("/health", 200),
    ("/api/health", 200),
    ("/stations", 200),
    ("/api/stations?q=kanpur", 200),
    ("/metrics", 200),
    ("/backtest", 200),
    ("/benchmark", 200),
    ("/calibration", 200),
    ("/trips", 200),
    ("/api/trains/lookup?q=12301", 200),
    ("/api/trains/12004/schedule", 200),
    ("/api/backups?from=CNB&to=LKO", 200),
    ("/api/irctc/live/12301", 200),
    ("/trips/does-not-exist", 404),
    ("/nonexistent-route", 404),
]
for _i, (_path, _code) in enumerate(_GET_ROUTES):
    def _mk(path=_path, code=_code):
        def _t(self):
            p, _, qs_raw = path.partition("?")
            qs = dict(kv.split("=", 1) for kv in qs_raw.split("&") if "=" in kv)
            resp = api_lambda_handler({
                "requestContext": {"http": {"method": "GET", "path": p}},
                "queryStringParameters": qs,
            })
            self.assertEqual(resp["statusCode"], code, f"Unexpected status for {path}: {resp}")
        return _t
    setattr(TestExhaustiveSecurityStorageApi, f"test_api_get_{_i:02d}", _mk())

setattr(TestExhaustiveSecurityStorageApi, "test_api_options_cors", lambda self: self.assertEqual(
    api_lambda_handler({"requestContext": {"http": {"method": "OPTIONS", "path": "/trips"}}})["statusCode"], 200
))
setattr(TestExhaustiveSecurityStorageApi, "test_api_invalid_json_400", lambda self: self.assertEqual(
    api_lambda_handler({"requestContext": {"http": {"method": "POST", "path": "/trips"}}, "body": "{bad"})["statusCode"], 400
))
def _test_api_cancelled_and_board(self):
    self.assertEqual(
        api_lambda_handler({"requestContext": {"http": {"method": "GET", "path": "/api/trains/cancelled"}}})["statusCode"], 200
    )
    self.assertEqual(
        api_lambda_handler({"requestContext": {"http": {"method": "GET", "path": "/api/live/station/CNB"}}})["statusCode"], 200
    )


setattr(TestExhaustiveSecurityStorageApi, "test_api_cancelled_and_station_board_mocked", _test_api_cancelled_and_board)

# --- 6. SQLite Full CRUD + Caps + Idempotency (1 test covering full lifecycle) ---
def _test_sqlite_caps_and_lifecycle(self):
    with tempfile.TemporaryDirectory() as tmpdir:
        repo = SQLiteRepository(Path(tmpdir) / "life.db")
        now = datetime(2026, 12, 20, 12, 0, tzinfo=UTC)
        req = CreateTripRequest(
            leg1=Leg1Info(train_id="12004", origin="NDLS", interchange="CNB", scheduled_arrival=now + timedelta(hours=1)),
            leg2=Leg2Info(train_id="12380", interchange="CNB", destination="LKO", scheduled_departure=now + timedelta(hours=1, minutes=30)),
            notification=NotificationConfig(channel="email", target="sq@example.com"),
        )
        d = create_trip_action(req, repo=repo)
        tid = d.trip.trip_id
        # Save 60 evaluations -> capped at 50
        base_ev = d.latest_assessment
        for i in range(60):
            repo.save_evaluation(tid, base_ev.model_copy(update={"tick": i}))
        self.assertEqual(len(repo.get_evaluations(tid)), 50)
        # Walk multiplier clamps cleanly
        self.assertEqual(repo.update_user_walk_multiplier("u1", 9.9), 1.75)
        self.assertEqual(repo.update_user_walk_multiplier("u1", 0.1), 0.65)
        # History samples cap at 200
        for i in range(210):
            repo.save_history_sample("12004", now + timedelta(minutes=i), float(i % 30), 1.0)
        self.assertEqual(len(repo.get_history_samples("12004", limit=500)), 200)
        # Calibration records persist
        repo.save_calibration_record(tid, 0.8, True, now)
        self.assertEqual(len(repo.get_calibration_records()), 1)
        # Alert persistence
        repo.save_alert(tid, AlertRecord(
            alert_id="a1", sent_at=now, alert_type="AT_RISK", channel="email",
            target="sq@example.com", sns_message_id="m1", subject="S", body="B",
        ))
        self.assertEqual(len(repo.get_alerts(tid)), 1)
        repo.close()

setattr(TestExhaustiveSecurityStorageApi, "test_sqlite_caps_and_lifecycle", _test_sqlite_caps_and_lifecycle)

# --- 7. Full Lambda Trip Lifecycle (create -> get -> patch -> tick -> inject -> feedback -> crowd -> preview -> send-wa -> delete) ---
def _test_lambda_full_trip_lifecycle(self):
    def _post(path, body):
        return api_lambda_handler({"requestContext": {"http": {"method": "POST", "path": path}}, "body": json.dumps(body)})
    def _get(path):
        return api_lambda_handler({"requestContext": {"http": {"method": "GET", "path": path}}})
    def _patch(path, body):
        return api_lambda_handler({"requestContext": {"http": {"method": "PATCH", "path": path}}, "body": json.dumps(body)})
    def _del(path):
        return api_lambda_handler({"requestContext": {"http": {"method": "DELETE", "path": path}}})

    now = datetime.now(UTC)
    r = _post("/api/trips", {
        "leg1": {"train_id": "12004", "origin": "NDLS", "interchange": "CNB", "scheduled_arrival": (now + timedelta(hours=2)).isoformat()},
        "leg2": {"train_id": "12380", "interchange": "CNB", "destination": "LKO", "scheduled_departure": (now + timedelta(hours=2, minutes=25)).isoformat()},
        "notification": {"channel": "email", "target": "lc@example.com"},
    })
    self.assertEqual(r["statusCode"], 201)
    tid = json.loads(r["body"])["trip"]["trip_id"]
    self.assertEqual(_get(f"/api/trips/{tid}")["statusCode"], 200)
    self.assertEqual(_patch(f"/api/trips/{tid}", {"notification_language": "hi"})["statusCode"], 200)
    self.assertEqual(_post(f"/api/trips/{tid}/tick", {"steps": 1})["statusCode"], 200)
    self.assertEqual(_post(f"/api/trips/{tid}/inject", {"leg1_delay_min": 12.0, "visibility": "FOG"})["statusCode"], 200)
    self.assertEqual(_post(f"/api/trips/{tid}/feedback", {"made_connection": True})["statusCode"], 200)
    self.assertEqual(_post(f"/api/trips/{tid}/crowd-report", {"reported_delay_min": 14.0})["statusCode"], 200)
    self.assertEqual(_post(f"/api/trips/{tid}/alert-preview", {"language": "hi"})["statusCode"], 200)
    self.assertEqual(_post(f"/api/trips/{tid}/send-whatsapp", {"phone": "bad"})["statusCode"], 422)
    self.assertEqual(_post(f"/api/trips/{tid}/send-whatsapp", {"phone": "+919876543210"})["statusCode"], 200)
    self.assertEqual(_del(f"/api/trips/{tid}")["statusCode"], 200)

setattr(TestExhaustiveSecurityStorageApi, "test_lambda_full_trip_lifecycle", _test_lambda_full_trip_lifecycle)


if __name__ == "__main__":
    unittest.main()
