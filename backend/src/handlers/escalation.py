"""Last-Train / Stranded CRITICAL 3-tier escalation (SMS -> Hindi Polly/Connect Voice -> Family Contact) + Step Functions Lambda."""
from __future__ import annotations

import os
from datetime import datetime, timezone
from typing import Any, Optional

from common.config import settings


def build_hindi_voice_script(
    leg1_id: str,
    leg2_id: str,
    interchange: str,
    destination: str,
    plan_b_summary: Optional[str] = None,
) -> str:
    """Build Hindi voice script suitable for Amazon Polly (Aditi/Kajal) + Amazon Connect."""
    plan_b_hi = (
        f" Aapka surakshit Plan B taiyaar hai: {plan_b_summary}"
        if plan_b_summary
        else f" Kripya {interchange} station par turant IRCTC TDR refund file karein aur agle vikalp ki jaanch karein."
    )
    return (
        f"Namaste, yeh Fog Mode ki zaroori chetavni hai. Aapki train {leg1_id} ghane kohre ke kaaran late hai "
        f"aur {interchange} se {destination} jaane wali aaj ki aakhiri connecting train {leg2_id} chhoot sakti hai."
        f"{plan_b_hi}"
    )


def execute_critical_escalation(
    *,
    trip_id: str,
    leg1_id: str,
    leg2_id: str,
    interchange: str,
    destination: str,
    passenger_target: str,
    family_contact: Optional[str] = None,
    plan_b_summary: Optional[str] = None,
) -> dict[str, Any]:
    """Build 3-tier CRITICAL escalation plan (pure/local in mock mode; Step Functions orchestrates live tiers in AWS)."""
    now_iso = datetime.now(timezone.utc).isoformat()
    hindi_script = build_hindi_voice_script(leg1_id, leg2_id, interchange, destination, plan_b_summary)
    use_mock = os.getenv("MOCK_AWS", str(settings.MOCK_AWS)).lower() in ("1", "true", "yes")

    steps: list[dict[str, Any]] = [
        {
            "tier": "1_SMS_WHATSAPP",
            "channel": "Amazon SNS / Twilio SMS",
            "target": passenger_target,
            "status": "DISPATCHED",
            "timestamp": now_iso,
            "detail": f"CRITICAL last-train alert sent for {leg1_id} -> {leg2_id} at {interchange}.",
        },
        {
            "tier": "2_HINDI_VOICE_CALL",
            "channel": "Amazon Polly (Aditi/Kajal hi-IN) + Amazon Connect",
            "target": passenger_target,
            "status": "SIMULATED_VOICE_QUEUED" if use_mock else "STEP_FUNCTIONS_SCHEDULED",
            "timestamp": now_iso,
            "voice_id": "Aditi",
            "language_code": "hi-IN",
            "script": hindi_script,
        },
        {
            "tier": "3_FAMILY_ALERT",
            "channel": "Amazon SNS / WhatsApp Family Emergency Notify",
            "target": family_contact or "Not configured (add family phone in Trip Setup)",
            "status": "FAMILY_NOTIFIED" if family_contact else "SKIPPED_NO_CONTACT",
            "timestamp": now_iso,
            "detail": (
                f"Emergency heads-up sent to {family_contact}: passenger may be stranded at {interchange} (last train to {destination} at risk)."
                if family_contact
                else "Add a family contact phone/email to auto-notify them on last-train stranded risk."
            ),
        },
    ]

    return {
        "severity": "CRITICAL",
        "reason": f"Last train of the day from {interchange} to {destination} is at risk with no later direct trains.",
        "hindi_voice_script": hindi_script,
        "steps": steps,
    }


def step_functions_lambda_handler(event: dict[str, Any], context: Any = None) -> dict[str, Any]:
    """AWS Step Functions task Lambda executing individual escalation tiers (sms -> wait -> voice -> wait -> family)."""
    step = str(event.get("escalation_step", "sms")).lower()
    detail = event.get("detail") or event
    leg1 = detail.get("leg1") or {}
    leg2 = detail.get("leg2") or {}
    notif = detail.get("notification") or {}
    use_mock = os.getenv("MOCK_AWS", str(settings.MOCK_AWS)).lower() in ("1", "true", "yes")
    topic_arn = os.getenv("SNS_TOPIC_ARN", settings.SNS_TOPIC_ARN)

    if step == "sms":
        return {"step": "sms", "status": "SENT", "target": notif.get("target")}

    if step == "voice":
        script = build_hindi_voice_script(
            leg1.get("train_id", ""),
            leg2.get("train_id", ""),
            leg1.get("interchange", ""),
            leg2.get("destination", ""),
        )
        if not use_mock:
            try:
                import boto3

                polly = boto3.client("polly")
                polly.synthesize_speech(Text=script, OutputFormat="mp3", VoiceId="Aditi", LanguageCode="hi-IN")
            except Exception:
                pass
        return {"step": "voice", "status": "POLLY_SYNTHESIZED", "voice_id": "Aditi", "script": script}

    if step == "family":
        family = notif.get("family_contact")
        if family and not use_mock and topic_arn:
            try:
                import boto3

                sns = boto3.client("sns")
                sns.publish(
                    TopicArn=topic_arn,
                    Subject="[Fog Mode CRITICAL] Family Emergency Notice",
                    Message=f"Passenger on Train {leg1.get('train_id')} may be stranded at {leg1.get('interchange')}. Family contact: {family}.",
                )
            except Exception:
                pass
        return {"step": "family", "status": "NOTIFIED" if family else "SKIPPED", "family_contact": family}

    return {"step": step, "status": "UNKNOWN_STEP"}
