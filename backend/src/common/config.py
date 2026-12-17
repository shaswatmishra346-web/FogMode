"""Configuration and environment defaults for Fog Mode."""
from __future__ import annotations

import os


class Settings:
    """Runtime settings injected via AWS SAM template or local env."""

    TABLE_NAME: str = os.getenv("TABLE_NAME", "FogModeTable")
    EVENT_BUS_NAME: str = os.getenv("EVENT_BUS_NAME", "FogModeEventBus")
    SNS_TOPIC_ARN: str = os.getenv("SNS_TOPIC_ARN", "")
    FEED_PROVIDER: str = os.getenv("FEED_PROVIDER", "simulator")
    MOCK_AWS: bool = os.getenv("MOCK_AWS", "true").lower() in ("1", "true", "yes")
    AWS_REGION: str = os.getenv("AWS_REGION", "ap-south-1")

    # Risk thresholds
    SAFE_PMISS_MAX: float = 0.30
    SAFE_SLACK_MIN: float = 4.0
    AT_RISK_PMISS_MIN: float = 0.65
    URGENCY_TIME_MIN: float = 15.0
    URGENCY_PMISS_MIN: float = 0.55
    CONSECUTIVE_WATCH_THRESHOLD: int = 3
    CONSECUTIVE_WATCH_HORIZON_MIN: float = 25.0
    ALERT_COOLDOWN_MIN: float = 10.0
    PLATFORM_DROP_BYPASS_MIN: float = 3.0
    BACKUP_AT_RISK_PMISS_MIN: float = 0.60
    RECOVERY_CONSECUTIVE_SAFE_TICKS: int = 2
    COMPLETION_GRACE_MIN: float = 15.0


settings = Settings()
