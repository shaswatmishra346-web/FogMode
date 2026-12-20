"""AWS Lambda: alert_dispatcher — consumes ConnectionRiskChanged, supports Amazon Bedrock Hinglish/Hindi copy + WhatsApp/SMS/SNS."""
from __future__ import annotations

import os
import sys
import urllib.parse
import urllib.request
import uuid
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

IST = timezone(timedelta(hours=5, minutes=30))


def _format_ist_timestamp(raw_ts: Any) -> str:
    """Format an ISO UTC timestamp as readable IST (e.g. '20:00 IST (20 Dec)')."""
    text = str(raw_ts or "").strip()
    if not text:
        return "TBD"
    try:
        dt = datetime.fromisoformat(text.replace("Z", "+00:00"))
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        ist_dt = dt.astimezone(IST)
        return ist_dt.strftime("%H:%M IST (%d %b)")
    except ValueError:
        return text.replace("T", " ").replace("+00:00", " UTC").replace("Z", " UTC")[:19]

SRC_DIR = str(Path(__file__).resolve().parent.parent)
if SRC_DIR not in sys.path:
    sys.path.insert(0, SRC_DIR)

from common.config import settings
from common.db import get_repository
from common.models import AlertRecord


def format_alert_message(detail: dict[str, Any]) -> tuple[str, str]:
    """Deterministic alert formatter (English & Hinglish/Hindi) with Decision Deadline & Stay-vs-Switch."""
    alert_type = detail["alert_type"]
    leg1 = detail["leg1"]
    leg2 = detail["leg2"]
    p_miss_pct = int(round(float(detail["miss_probability"]) * 100))
    slack = float(detail["expected_slack_min"])
    notif = detail.get("notification") or {}
    lang = notif.get("language", "en")
    leg2_cancelled = bool(detail.get("leg2_cancelled", False))
    stranded_risk = bool(detail.get("stranded_risk", False))
    low_conf = bool(detail.get("low_telemetry_confidence", False))
    tdr_deadline = detail.get("tdr_deadline_utc")
    fallback_advice = detail.get("fallback_advice")

    # Feature 4.1: Decision Deadline line
    dl_en = detail.get("decision_deadline_message")
    dl_hi = detail.get("decision_deadline_message_hi")
    deadline_line = ""
    if lang == "hi" and dl_hi:
        deadline_line = f"\nDECISION DEADLINE: {dl_hi}"
    elif dl_en:
        deadline_line = f"\nDECISION DEADLINE: {dl_en}"

    # Feature 4.2: Stay vs Switch comparison line
    svs = detail.get("stay_vs_switch") or {}
    rec_action = detail.get("recommended_action")
    svs_summary = svs.get("summary_line")
    svs_line = ""
    if svs_summary:
        action_prefix = f"[{rec_action}] " if rec_action else ""
        svs_line = f"\n{action_prefix}{svs_summary}"

    tdr_str = ""
    if tdr_deadline:
        clean_tdr = _format_ist_timestamp(tdr_deadline)
        tdr_str = (
            f"\nIRCTC TDR Refund Deadline (Linked PNR): {clean_tdr}"
            if lang == "en"
            else f"\nIRCTC TDR Refund Deadline (Linked PNR): {clean_tdr} tak file karein"
        )

    if alert_type == "RECOVERY":
        if lang == "hi":
            subject = f"[Fog Mode] All Clear: {leg1['train_id']} -> {leg2['train_id']} ab SAFE hai"
            body = (
                f"FOG MODE UPDATE (ALL CLEAR)\n"
                f"Khushkhabri! Aapka connection Train {leg1['train_id']} -> {leg2['train_id']} "
                f"({leg1['interchange']}) ab phir se SAFE hai ({p_miss_pct}% miss risk, {slack:+.1f} min slack). "
                f"Aap apni original train pakad sakte hain."
            )
            return subject, body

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
            dep_str = _format_ist_timestamp(svc["departure_time"])
            lines.append(
                f"- Train {svc['train_id']} ({svc['train_name']}) at {dep_str}, "
                f"Plat {svc.get('platform') or 'TBD'} ({svc['wait_minutes']}m wait, {svc['confidence_pct']}% confidence)"
            )
        next_block = "\n".join(lines)
    else:
        next_block = (
            "- Agle 3 ghante mein koi direct backup train nahi hai."
            if lang == "hi"
            else "- No direct connecting services found within the next 3 hours."
        )

    caveat = ""
    if leg2_cancelled:
        caveat = (
            "\nWARNING: Connecting train CANCEL ho gayi hai!"
            if lang == "hi"
            else "\nWARNING: Connecting train has been CANCELLED!"
        )
    elif low_conf:
        caveat = (
            "\nNOTE: GPS signal dense fog mein kaafi der se freeze hai (Low Confidence)."
            if lang == "hi"
            else "\nNOTE: Prolonged GPS blackout in dense fog (Low Telemetry Confidence)."
        )

    fallback_line = f"\nACTION: {fallback_advice}" if (stranded_risk or leg2_cancelled) and fallback_advice else ""

    if lang == "hi":
        body = (
            f"FOG MODE ALERT ({alert_type})\n"
            f"Train {leg1['train_id']} late hai -> Train {leg2['train_id']} ({leg1['interchange']}) chhootne ka {p_miss_pct}% RISK hai!\n"
            f"Expected Slack: {slack:+.1f} min | Transfer: Plat {leg1.get('platform') or 'TBD'} -> Plat {leg2.get('platform') or 'TBD'} "
            f"(~{float(detail['transfer_min']):.1f} min)\n"
            f"Signal: {detail['freshness']} ({float(detail['staleness_min']):.0f}m old){caveat}"
            f"{deadline_line}{svs_line}\n\n"
            f"ALTERNATIVE TRAIN CHOOSE KAREIN:\n{next_block}{fallback_line}{tdr_str}"
        )
        return subject, body

    body = (
        f"FOG MODE ALERT ({alert_type})\n"
        f"Train {leg1['train_id']} late -> Train {leg2['train_id']} at {leg1['interchange']} is HIGH RISK!\n"
        f"Miss Probability: {p_miss_pct}% | Expected Slack: {slack:+.1f} min\n"
        f"Transfer: Plat {leg1.get('platform') or 'TBD'} -> Plat {leg2.get('platform') or 'TBD'} "
        f"(~{float(detail['transfer_min']):.1f} min)\n"
        f"Signal: {detail['freshness']} ({float(detail['staleness_min']):.0f}m old){caveat}"
        f"{deadline_line}{svs_line}\n\n"
        f"ALTERNATIVE TRAIN TO CHOOSE:\n{next_block}{fallback_line}{tdr_str}"
    )
    return subject, body


def verify_bedrock_preserves_facts(detail: dict[str, Any], generated_text: str) -> bool:
    """Responsible-AI guardrail: ensure Bedrock rewrite preserves all critical train IDs and risk percentage."""
    if not generated_text or len(generated_text.strip()) < 20:
        return False
    text = generated_text
    required_tokens: list[str] = []
    leg1_id = str((detail.get("leg1") or {}).get("train_id") or "").strip()
    leg2_id = str((detail.get("leg2") or {}).get("train_id") or "").strip()
    if leg1_id:
        required_tokens.append(leg1_id)
    if leg2_id:
        required_tokens.append(leg2_id)
    for svc in (detail.get("next_services") or [])[:1]:
        tid = str(svc.get("train_id") or "").strip()
        if tid:
            required_tokens.append(tid)
    p_miss_pct = int(round(float(detail.get("miss_probability", 0.0)) * 100))
    if detail.get("alert_type") != "RECOVERY":
        required_tokens.append(f"{p_miss_pct}%")
    return all(tok in text for tok in required_tokens)


def generate_alert_with_bedrock(
    detail: dict[str, Any],
    fallback_subject: str,
    fallback_body: str,
) -> tuple[str, str, str]:
    """Generate concise Hinglish/Hindi passenger alert copy via Amazon Bedrock, with deterministic template fallback.

    Enforces numeric/train-ID fact-integrity verification before accepting LLM output.
    Returns (subject, body, generator_source).
    """
    use_mock = os.getenv("MOCK_AWS", str(settings.MOCK_AWS)).lower() in ("1", "true", "yes")
    use_bedrock = os.getenv("USE_BEDROCK", "false").lower() in ("1", "true", "yes")
    lang = (detail.get("notification") or {}).get("language", "en")

    if use_mock or not use_bedrock or lang != "hi":
        return fallback_subject, fallback_body, "DETERMINISTIC_TEMPLATE"

    try:
        import boto3

        model_id = os.getenv("BEDROCK_MODEL_ID", "amazon.nova-lite-v1:0")
        bedrock_region = os.getenv("BEDROCK_REGION") or os.getenv("AWS_REGION", settings.AWS_REGION)
        client = boto3.client("bedrock-runtime", region_name=bedrock_region)
        prompt = (
            "Rewrite this Indian Railways connection-rescue alert in crisp, clear, reassuring Hinglish "
            "(under 600 characters). Preserve ALL exact numbers, train numbers, platform numbers, "
            "miss risk percentage, decision deadline minutes, and Plan A vs Plan B arrival times verbatim:\n\n"
            f"{fallback_body}"
        )
        resp = client.converse(
            modelId=model_id,
            messages=[{"role": "user", "content": [{"text": prompt}]}],
            inferenceConfig={"maxTokens": 240, "temperature": 0.2},
        )
        text = resp["output"]["message"]["content"][0]["text"].strip()
        if text and verify_bedrock_preserves_facts(detail, text):
            return fallback_subject, text, f"AMAZON_BEDROCK:{model_id}"
        if text:
            return fallback_subject, fallback_body, "DETERMINISTIC_TEMPLATE_GUARDRAIL_FALLBACK"
    except Exception:
        pass
    return fallback_subject, fallback_body, "DETERMINISTIC_TEMPLATE_FALLBACK"


def _send_callmebot_whatsapp(phone: str, api_key: str, text: str) -> tuple[str, str]:
    """Send real WhatsApp message via free CallMeBot API (personal use)."""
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
    auth = base64.b64encode(f"{sid}:{token}".encode("utf-8")).decode("ascii")
    headers = {"Authorization": f"Basic {auth}", "Content-Type": "application/x-www-form-urlencoded"}
    content_sid = os.getenv("TWILIO_CONTENT_SID", "").strip()

    def _post(fields):
        import urllib.error

        req = urllib.request.Request(url, data=urllib.parse.urlencode(fields).encode("utf-8"), headers=headers)
        try:
            with urllib.request.urlopen(req, timeout=10) as resp:
                return json.loads(resp.read().decode("utf-8"))
        except urllib.error.HTTPError as http_err:
            raw_body = ""
            try:
                raw_body = http_err.read().decode("utf-8", errors="replace")
                err_json = json.loads(raw_body)
                code = err_json.get("code", http_err.code)
                msg = err_json.get("message", raw_body[:160])
                raise RuntimeError(f"Twilio {code}: {msg}") from http_err
            except ValueError:
                raise RuntimeError(f"Twilio HTTP {http_err.code}: {raw_body[:160]}") from http_err

    try:
        payload = _post({"From": from_num, "To": clean_to, "Body": text})
        return payload.get("sid", "twilio-sent"), "TWILIO_DELIVERED"
    except Exception:
        if channel == "twilio_whatsapp" and content_sid:
            payload = _post({"From": from_num, "To": clean_to, "ContentSid": content_sid})
            return payload.get("sid", "twilio-sent"), "TWILIO_TEMPLATE_DELIVERED"
        raise



def _send_smtp_email(to_email: str, subject: str, body: str) -> tuple[str, str]:
    """Send real email via SMTP (e.g. Gmail App Password) using server env vars."""
    import smtplib
    from email.message import EmailMessage

    host = os.getenv("SMTP_HOST", "").strip()
    port = int(os.getenv("SMTP_PORT", "587") or "587")
    user = os.getenv("SMTP_USER", "").strip()
    password = os.getenv("SMTP_PASS", "").strip()
    sender = os.getenv("SMTP_FROM", user).strip()
    if not host or not user or not password or not sender:
        return f"smtp-unconfigured-{uuid.uuid4().hex[:6]}", "SMTP_ENV_MISSING"

    msg = EmailMessage()
    msg["From"] = sender
    msg["To"] = to_email.strip()
    msg["Subject"] = subject[:160]
    msg.set_content(body)

    with smtplib.SMTP(host, port, timeout=10) as server:
        server.starttls()
        server.login(user, password)
        server.send_message(msg)
    return f"smtp-{uuid.uuid4().hex[:8]}", "SMTP_EMAIL_DELIVERED"


def _publish_aws_sns(
    *,
    topic_arn: str,
    channel: str,
    target: str,
    subject: str,
    body: str,
    trip_id: str,
    alert_type: str,
) -> tuple[str, str]:
    """Publish alert via AWS SNS: direct SMS PhoneNumber when channel='sms', else SNS TopicArn (Email/SMS subscribers)."""
    import boto3

    sns = boto3.client("sns", region_name=os.getenv("AWS_REGION", settings.AWS_REGION))
    if channel == "sms" and target and target.startswith("+"):
        resp = sns.publish(
            PhoneNumber=target.strip(),
            Message=body,
            MessageAttributes={
                "AWS.SNS.SMS.SMSType": {"DataType": "String", "StringValue": "Transactional"},
                "trip_id": {"DataType": "String", "StringValue": trip_id},
                "alert_type": {"DataType": "String", "StringValue": alert_type},
            },
        )
        return resp.get("MessageId", "sns-sms-sent"), "AWS_SNS_DELIVERED"

    resp = sns.publish(
        TopicArn=topic_arn,
        Subject=subject[:100],
        Message=body,
        MessageAttributes={
            "trip_id": {"DataType": "String", "StringValue": trip_id},
            "alert_type": {"DataType": "String", "StringValue": alert_type},
        },
    )
    return resp.get("MessageId", "sns-sent"), "AWS_SNS_DELIVERED"


def subscribe_to_sns_topic(channel: str, target: str) -> dict[str, Any]:
    """Subscribe an Email or E.164 phone number to FogModeAlertsTopic (honestly skips when SNS isn't enabled)."""
    use_mock = os.getenv("MOCK_AWS", str(settings.MOCK_AWS)).lower() in ("1", "true", "yes")
    use_sns = os.getenv("USE_SNS", "false").lower() in ("1", "true", "yes")
    topic_arn = os.getenv("SNS_TOPIC_ARN", settings.SNS_TOPIC_ARN).strip()
    protocol = "email" if channel == "email" else "sms"

    if not topic_arn or (use_mock and not use_sns):
        return {
            "subscribed": False,
            "status": "SNS_NOT_CONFIGURED",
            "protocol": protocol,
            "message": (
                "AWS SNS is not active in local mock mode. Deploy via deploy_aws.bat "
                "(or set SNS_TOPIC_ARN + USE_SNS=true in .env) to enable live SNS Email/SMS subscriptions."
            ),
        }

    try:
        import boto3

        sns = boto3.client("sns", region_name=os.getenv("AWS_REGION", settings.AWS_REGION))
        resp = sns.subscribe(
            TopicArn=topic_arn,
            Protocol=protocol,
            Endpoint=target.strip(),
            ReturnSubscriptionArn=True,
        )
        sub_arn = resp.get("SubscriptionArn", "pending confirmation")
        needs_confirm = protocol == "email" and "pending" in str(sub_arn).lower()
        return {
            "subscribed": True,
            "status": "PENDING_CONFIRMATION" if needs_confirm else "CONFIRMED",
            "protocol": protocol,
            "subscription_arn": sub_arn,
            "message": (
                "Confirmation email sent by AWS SNS — click the link in your inbox to activate alerts."
                if needs_confirm
                else f"Subscribed {protocol.upper()} endpoint to AWS SNS alerts."
            ),
        }
    except Exception as exc:
        return {
            "subscribed": False,
            "status": "SNS_SUBSCRIBE_ERROR",
            "protocol": protocol,
            "message": f"AWS SNS subscribe failed: {str(exc)[:160]}",
        }


def dispatch_alert_detail(detail: dict[str, Any], repo=None) -> AlertRecord:
    """Format (optionally with Amazon Bedrock for Hinglish/Hindi), send via WhatsApp/SMS/SNS, and log ALERT# record."""
    trip_id = detail["trip_id"]
    if repo is None and trip_id != "test":
        repo = get_repository()
    base_subject, base_body = format_alert_message(detail)
    subject, body, _copy_src = generate_alert_with_bedrock(detail, base_subject, base_body)
    notif = detail.get("notification") or {"channel": "email", "target": "commuter@example.com"}

    # EventBridge at-least-once retry protection (DynamoDB conditional put idempotency guard)
    idem_key = detail.get("idempotency_key")
    if trip_id != "test" and idem_key and hasattr(repo, "try_claim_alert_idempotency"):
        if not repo.try_claim_alert_idempotency(trip_id, str(idem_key)):
            return AlertRecord(
                alert_id=f"dup_{uuid.uuid4().hex[:6]}",
                sent_at=datetime.now(timezone.utc),
                alert_type=detail["alert_type"],
                channel=notif.get("channel", "email"),
                target=notif.get("target", "commuter@example.com"),
                sns_message_id="idempotent-skip",
                delivery_status="DUPLICATE_SUPPRESSED",
                subject=subject,
                body=body,
            )
    channel = notif.get("channel", "email")
    target = notif.get("target", "commuter@example.com")
    api_key = notif.get("api_key") or os.getenv("CALLMEBOT_API_KEY", "")

    # Auto-promote generic whatsapp/sms channels to Twilio when Twilio credentials are configured
    twilio_ready = bool(os.getenv("TWILIO_ACCOUNT_SID", "").strip() and os.getenv("TWILIO_AUTH_TOKEN", "").strip())
    if channel == "whatsapp" and twilio_ready and not api_key:
        channel = "twilio_whatsapp"
    elif channel == "sms" and twilio_ready:
        channel = "twilio_sms"

    use_mock = os.getenv("MOCK_AWS", str(settings.MOCK_AWS)).lower() in ("1", "true", "yes")
    use_sns = os.getenv("USE_SNS", "false").lower() in ("1", "true", "yes")
    topic_arn = os.getenv("SNS_TOPIC_ARN", settings.SNS_TOPIC_ARN).strip()
    sns_enabled = bool(topic_arn) and (not use_mock or use_sns)

    sns_message_id = f"mock-sns-{uuid.uuid4().hex[:8]}"
    delivery_status = "SIMULATED_LOCAL"

    if channel == "whatsapp" and target and api_key:
        try:
            sns_message_id, delivery_status = _send_callmebot_whatsapp(target, api_key, body)
        except Exception as exc:
            delivery_status = f"WHATSAPP_ERROR: {str(exc)[:120]}"
    elif channel in ("twilio_whatsapp", "twilio_sms") and target:
        try:
            sns_message_id, delivery_status = _send_twilio_message(channel, target, body)
        except Exception as exc:
            delivery_status = f"TWILIO_ERROR: {str(exc)[:160]}"
    elif channel == "email" and target and os.getenv("SMTP_HOST", "").strip():
        try:
            sns_message_id, delivery_status = _send_smtp_email(target, subject, body)
        except Exception as exc:
            delivery_status = f"SMTP_ERROR: {str(exc)[:60]}"
    elif sns_enabled:
        try:
            sns_message_id, delivery_status = _publish_aws_sns(
                topic_arn=topic_arn,
                channel=channel,
                target=target,
                subject=subject,
                body=body,
                trip_id=trip_id,
                alert_type=detail["alert_type"],
            )
        except Exception as exc:
            delivery_status = f"AWS_SNS_ERROR: {str(exc)[:120]}"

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
    if trip_id != "test" and repo is not None:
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
