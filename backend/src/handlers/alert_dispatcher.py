"""AWS Lambda: alert_dispatcher — consumes ConnectionRiskChanged and sends real WhatsApp / SMS / AWS SNS."""
from __future__ import annotations

import os
import sys
import urllib.parse
import urllib.request
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

SRC_DIR = str(Path(__file__).resolve().parent.parent)
if SRC_DIR not in sys.path:
    sys.path.insert(0, SRC_DIR)

from common.config import settings
from common.db import get_repository
from common.models import AlertRecord


def format_alert_message(detail: dict[str, Any]) -> tuple[str, str]:
    alert_type = detail["alert_type"]
    leg1 = detail["leg1"]
    leg2 = detail["leg2"]
    p_miss_pct = int(round(float(detail["miss_probability"]) * 100))
    slack = float(detail["expected_slack_min"])

    if alert_type == "RECOVERY":
        subject = "[Fog Mode] All Clear: Your connection is back on track"
        body = (
            f"FOG MODE UPDATE (ALL CLEAR)\n"
            f"Your connection {leg1['train_id']} -> {leg2['train_id']} at {leg1['interchange']} "
            f"is back to SAFE ({p_miss_pct}% miss risk, {slack:+.1f} min slack)."
        )
        return subject, body

    subject = f"[Fog Mode] Connection {alert_type}: {leg1['train_id']} -> {leg2['train_id']}"
    next_services = detail.get("next_services") or []
    if next_services:
        lines = []
        for svc in next_services:
            dep_str = str(svc["departure_time"]).replace("T", " ").replace("+00:00", " UTC").replace("Z", " UTC")
            lines.append(
                f"- Train {svc['train_id']} ({svc['train_name']}) at {dep_str}, "
                f"Platform {svc.get('platform') or 'TBD'} ({svc['wait_minutes']} min wait, {svc['confidence_pct']}% confidence)"
            )
        next_block = "\n".join(lines)
    else:
        next_block = "- No direct connecting services found within the next 3 hours."

    body = (
        f"FOG MODE ALERT ({alert_type})\n"
        f"Train {leg1['train_id']} late -> Train {leg2['train_id']} at {leg1['interchange']} is HIGH RISK!\n"
        f"Miss Probability: {p_miss_pct}% | Expected Slack: {slack:+.1f} min\n"
        f"Transfer: Plat {leg1.get('platform') or 'TBD'} -> Plat {leg2.get('platform') or 'TBD'} "
        f"(~{float(detail['transfer_min']):.1f} min)\n"
        f"Signal: {detail['freshness']} ({float(detail['staleness_min']):.0f}m old)\n\n"
        f"ALTERNATIVE TRAIN TO CHOOSE:\n{next_block}"
    )
    return subject, body


def _send_callmebot_whatsapp(phone: str, api_key: str, text: str) -> tuple[str, str]:
    """Send real WhatsApp message via free CallMeBot API (zero credit card needed)."""
    clean_phone = "".join(ch for ch in phone if ch.isdigit() or ch == "+")
    if not clean_phone.startswith("+"):
        clean_phone = "+91" + clean_phone
    url = (
        "https://api.callmebot.com/whatsapp.php?"
        + urllib.parse.urlencode({"phone": clean_phone, "text": text, "apikey": api_key})
    )
    req = urllib.request.Request(url, headers={"User-Agent": "FogMode/1.0"})
    with urllib.request.urlopen(req, timeout=8) as resp:
        code = resp.getcode()
        if 200 <= code < 300:
            return f"whatsapp-{uuid.uuid4().hex[:8]}", "WHATSAPP_DELIVERED"
        return f"whatsapp-err-{code}", f"WHATSAPP_HTTP_{code}"


def _send_twilio_message(channel: str, to_phone: str, text: str) -> tuple[str, str]:
    """Send real WhatsApp or SMS via Twilio REST API using env vars."""
    import base64
    import json

    sid = os.getenv("TWILIO_ACCOUNT_SID", "")
    token = os.getenv("TWILIO_AUTH_TOKEN", "")
    from_num = os.getenv("TWILIO_FROM", "whatsapp:+14155238886" if channel == "twilio_whatsapp" else "")
    if not sid or not token or not from_num:
        return f"twilio-unconfigured-{uuid.uuid4().hex[:6]}", "TWILIO_ENV_MISSING"

    clean_to = "".join(ch for ch in to_phone if ch.isdigit() or ch == "+")
    if not clean_to.startswith("+"):
        clean_to = "+91" + clean_to
    if channel == "twilio_whatsapp":
        if not clean_to.startswith("whatsapp:"):
            clean_to = f"whatsapp:{clean_to}"
        if not from_num.startswith("whatsapp:"):
            from_num = f"whatsapp:{from_num}"

    url = f"https://api.twilio.com/2010-04-01/Accounts/{sid}/Messages.json"
    data = urllib.parse.urlencode({"From": from_num, "To": clean_to, "Body": text}).encode("utf-8")
    auth = base64.b64encode(f"{sid}:{token}".encode("utf-8")).decode("ascii")
    req = urllib.request.Request(
        url,
        data=data,
        headers={"Authorization": f"Basic {auth}", "Content-Type": "application/x-www-form-urlencoded"},
    )
    with urllib.request.urlopen(req, timeout=8) as resp:
        payload = json.loads(resp.read().decode("utf-8"))
        return payload.get("sid", "twilio-sent"), "TWILIO_DELIVERED"


def dispatch_alert_detail(detail: dict[str, Any], repo=None) -> AlertRecord:
    """Format, send via WhatsApp / Twilio SMS / AWS SNS (or mock), and log ALERT# record."""
    repo = repo or get_repository()
    subject, body = format_alert_message(detail)
    trip_id = detail["trip_id"]
    notif = detail.get("notification") or {"channel": "email", "target": "commuter@example.com"}
    channel = notif.get("channel", "email")
    target = notif.get("target", "commuter@example.com")
    api_key = notif.get("api_key") or os.getenv("CALLMEBOT_API_KEY", "")

    use_mock = os.getenv("MOCK_AWS", str(settings.MOCK_AWS)).lower() in ("1", "true", "yes")
    topic_arn = os.getenv("SNS_TOPIC_ARN", settings.SNS_TOPIC_ARN)

    sns_message_id = f"mock-sns-{uuid.uuid4().hex[:8]}"
    delivery_status = "SIMULATED_LOCAL"

    # 1. Real WhatsApp (CallMeBot) if user provided phone + api_key
    if channel == "whatsapp" and target and api_key:
        try:
            sns_message_id, delivery_status = _send_callmebot_whatsapp(target, api_key, body)
        except Exception as exc:
            delivery_status = f"WHATSAPP_ERROR: {str(exc)[:60]}"
    # 2. Real Twilio WhatsApp / SMS if configured
    elif channel in ("twilio_whatsapp", "twilio_sms") and target:
        try:
            sns_message_id, delivery_status = _send_twilio_message(channel, target, body)
        except Exception as exc:
            delivery_status = f"TWILIO_ERROR: {str(exc)[:60]}"
    # 3. Real AWS SNS (Email or SMS) when deployed to AWS
    elif not use_mock and topic_arn:
        import boto3

        sns = boto3.client("sns")
        resp = sns.publish(
            TopicArn=topic_arn,
            Subject=subject[:100],
            Message=body,
            MessageAttributes={
                "trip_id": {"DataType": "String", "StringValue": trip_id},
                "alert_type": {"DataType": "String", "StringValue": detail["alert_type"]},
            },
        )
        sns_message_id = resp.get("MessageId", "sns-sent")
        delivery_status = "AWS_SNS_DELIVERED"

    sent_at = datetime.now(timezone.utc)
    if detail.get("evaluated_at"):
        try:
            sent_at = datetime.fromisoformat(str(detail["evaluated_at"]).replace("Z", "+00:00"))
        except ValueError:
            pass

    record = AlertRecord(
        alert_id=f"alt_{uuid.uuid4().hex[:8]}",
        sent_at=sent_at,
        alert_type=detail["alert_type"],
        channel=channel,
        target=target,
        sns_message_id=sns_message_id,
        delivery_status=delivery_status,
        subject=subject,
        body=body,
    )
    if trip_id != "test":
        repo.save_alert(trip_id, record)
    return record


def lambda_handler(event: dict[str, Any], context: Any = None) -> dict[str, Any]:
    """AWS Lambda entrypoint for EventBridge ConnectionRiskChanged rule."""
    detail = event.get("detail") or event.get("Detail") or event
    record = dispatch_alert_detail(detail)
    return {
        "status": "dispatched",
        "alert_id": record.alert_id,
        "sns_message_id": record.sns_message_id,
        "delivery_status": record.delivery_status,
    }
