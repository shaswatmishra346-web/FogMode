"""Tests for AWS SNS Email/SMS publish, direct SMS, subscribe endpoint, and /health sns_configured flag."""
from __future__ import annotations

import json
import os
import sys
import unittest
from pathlib import Path
from unittest.mock import MagicMock, patch

BACKEND_DIR = Path(__file__).resolve().parent.parent
SRC_DIR = BACKEND_DIR / "src"
for p in (str(BACKEND_DIR), str(SRC_DIR)):
    if p not in sys.path:
        sys.path.insert(0, p)

os.environ["MOCK_AWS"] = "true"
os.environ["DISABLE_BACKGROUND_SCHEDULER"] = "true"

from fastapi.testclient import TestClient

from handlers.alert_dispatcher import dispatch_alert_detail, subscribe_to_sns_topic
from handlers.api_handler import lambda_handler as api_lambda_handler

_SAMPLE_DETAIL = {
    "trip_id": "test",
    "alert_type": "AT_RISK",
    "evaluated_at": "2026-12-20T14:00:00+00:00",
    "miss_probability": 0.78,
    "expected_slack_min": -4.5,
    "transfer_min": 8.0,
    "staleness_min": 6.0,
    "freshness": "PATCHY",
    "leg1": {"train_id": "12301", "interchange": "CNB", "platform": "3"},
    "leg2": {"train_id": "12380", "destination": "LKO", "platform": "7"},
    "next_services": [],
    "notification": {"channel": "email", "target": "passenger@example.com", "language": "en"},
}


class TestAwsSnsIntegration(unittest.TestCase):
    def test_subscribe_skips_honestly_in_local_mock_mode(self):
        with patch.dict(os.environ, {"MOCK_AWS": "true", "USE_SNS": "false", "SNS_TOPIC_ARN": ""}, clear=False):
            res = subscribe_to_sns_topic("email", "passenger@example.com")
        self.assertFalse(res["subscribed"])
        self.assertEqual(res["status"], "SNS_NOT_CONFIGURED")

    def test_subscribe_email_pending_confirmation_with_sns(self):
        mock_sns = MagicMock()
        mock_sns.subscribe.return_value = {"SubscriptionArn": "pending confirmation"}
        with patch.dict(
            os.environ,
            {
                "MOCK_AWS": "true",
                "USE_SNS": "true",
                "SNS_TOPIC_ARN": "arn:aws:sns:ap-south-1:123456789012:FogModeAlerts",
            },
            clear=False,
        ), patch("boto3.client", return_value=mock_sns):
            res = subscribe_to_sns_topic("email", "passenger@example.com")
        self.assertTrue(res["subscribed"])
        self.assertEqual(res["status"], "PENDING_CONFIRMATION")
        mock_sns.subscribe.assert_called_once()

    def test_subscribe_sms_confirmed_with_sns(self):
        mock_sns = MagicMock()
        mock_sns.subscribe.return_value = {"SubscriptionArn": "arn:aws:sns:ap-south-1:123456789012:FogModeAlerts:sub1"}
        with patch.dict(
            os.environ,
            {
                "MOCK_AWS": "false",
                "SNS_TOPIC_ARN": "arn:aws:sns:ap-south-1:123456789012:FogModeAlerts",
            },
            clear=False,
        ), patch("boto3.client", return_value=mock_sns):
            res = subscribe_to_sns_topic("sms", "+919876543210")
        self.assertTrue(res["subscribed"])
        self.assertEqual(res["status"], "CONFIRMED")

    def test_dispatch_publishes_email_topic_via_sns_when_use_sns_true(self):
        mock_sns = MagicMock()
        mock_sns.publish.return_value = {"MessageId": "sns-msg-001"}
        with patch.dict(
            os.environ,
            {
                "MOCK_AWS": "true",
                "USE_SNS": "true",
                "SMTP_HOST": "",
                "TWILIO_ACCOUNT_SID": "",
                "TWILIO_AUTH_TOKEN": "",
                "SNS_TOPIC_ARN": "arn:aws:sns:ap-south-1:123456789012:FogModeAlerts",
            },
            clear=False,
        ), patch("boto3.client", return_value=mock_sns):
            rec = dispatch_alert_detail(_SAMPLE_DETAIL)
        self.assertEqual(rec.delivery_status, "AWS_SNS_DELIVERED")
        self.assertEqual(rec.sns_message_id, "sns-msg-001")
        kwargs = mock_sns.publish.call_args.kwargs
        self.assertIn("TopicArn", kwargs)

    def test_dispatch_publishes_direct_sms_via_sns_when_no_twilio(self):
        mock_sns = MagicMock()
        mock_sns.publish.return_value = {"MessageId": "sns-sms-002"}
        sms_detail = {
            **_SAMPLE_DETAIL,
            "notification": {"channel": "sms", "target": "+919876543210", "language": "hi"},
        }
        with patch.dict(
            os.environ,
            {
                "MOCK_AWS": "false",
                "TWILIO_ACCOUNT_SID": "",
                "TWILIO_AUTH_TOKEN": "",
                "SNS_TOPIC_ARN": "arn:aws:sns:ap-south-1:123456789012:FogModeAlerts",
            },
            clear=False,
        ), patch("boto3.client", return_value=mock_sns):
            rec = dispatch_alert_detail(sms_detail)
        self.assertEqual(rec.delivery_status, "AWS_SNS_DELIVERED")
        self.assertEqual(rec.sns_message_id, "sns-sms-002")
        kwargs = mock_sns.publish.call_args.kwargs
        self.assertEqual(kwargs["PhoneNumber"], "+919876543210")

    def test_dispatch_handles_sns_error_gracefully(self):
        mock_sns = MagicMock()
        mock_sns.publish.side_effect = RuntimeError("SNS throttling")
        with patch.dict(
            os.environ,
            {
                "MOCK_AWS": "false",
                "SMTP_HOST": "",
                "SNS_TOPIC_ARN": "arn:aws:sns:ap-south-1:123456789012:FogModeAlerts",
            },
            clear=False,
        ), patch("boto3.client", return_value=mock_sns):
            rec = dispatch_alert_detail(_SAMPLE_DETAIL)
        self.assertTrue(rec.delivery_status.startswith("AWS_SNS_ERROR:"))

    def test_lambda_and_fastapi_sns_subscribe_and_health_flag(self):
        with patch.dict(
            os.environ,
            {
                "MOCK_AWS": "true",
                "USE_SNS": "true",
                "SNS_TOPIC_ARN": "arn:aws:sns:ap-south-1:123456789012:FogModeAlerts",
            },
            clear=False,
        ):
            r_health = api_lambda_handler({"requestContext": {"http": {"method": "GET", "path": "/health"}}})
            self.assertTrue(json.loads(r_health["body"])["sns_configured"])

            r_bad = api_lambda_handler(
                {
                    "requestContext": {"http": {"method": "POST", "path": "/api/alerts/sns/subscribe"}},
                    "body": json.dumps({"channel": "email", "target": "not-an-email"}),
                }
            )
            self.assertEqual(r_bad["statusCode"], 422)

            import local_server

            client = TestClient(local_server.app)
            self.assertTrue(client.get("/health").json()["sns_configured"])
            r_bad_ch = client.post("/api/alerts/sns/subscribe", json={"channel": "fax", "target": "123"})
            self.assertEqual(r_bad_ch.status_code, 422)

        with patch.dict(os.environ, {"MOCK_AWS": "true", "USE_SNS": "false", "SNS_TOPIC_ARN": ""}, clear=False):
            r_off = api_lambda_handler(
                {
                    "requestContext": {"http": {"method": "POST", "path": "/api/alerts/sns/subscribe"}},
                    "body": json.dumps({"channel": "sms", "target": "9876543210"}),
                }
            )
            self.assertEqual(r_off["statusCode"], 200)
            self.assertEqual(json.loads(r_off["body"])["status"], "SNS_NOT_CONFIGURED")


if __name__ == "__main__":
    unittest.main()
