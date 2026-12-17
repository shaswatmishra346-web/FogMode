"""Pydantic schemas matching API_CONTRACT.md + live WhatsApp/SMS alert channels."""
from __future__ import annotations

from datetime import datetime
from typing import Literal, Optional
from pydantic import BaseModel, Field


MobilityProfile = Literal["fast", "standard", "accessible"]
RiskState = Literal["SAFE", "WATCH", "AT_RISK", "MISSED", "COMPLETED"]
FreshnessLevel = Literal["LIVE", "PATCHY", "STALE"]
SourceConfidence = Literal["HIGH", "MEDIUM", "LOW"]
VisibilityLevel = Literal["CLEAR", "FOG"]
AlertType = Literal["AT_RISK", "MISSED", "ESCALATION", "RECOVERY"]
NotificationChannel = Literal["email", "sms", "whatsapp", "twilio_whatsapp", "twilio_sms"]
TripStatus = Literal["ACTIVE", "COMPLETED"]


class Leg1Info(BaseModel):
    train_id: str
    train_name: Optional[str] = None
    origin: str
    interchange: str
    scheduled_arrival: datetime
    platform: Optional[str] = None


class Leg2Info(BaseModel):
    train_id: str
    train_name: Optional[str] = None
    interchange: str
    destination: str
    scheduled_departure: datetime
    platform: Optional[str] = None


class NotificationConfig(BaseModel):
    channel: NotificationChannel = "email"
    target: str = "commuter@example.com"
    api_key: Optional[str] = None


class TestAlertRequest(BaseModel):
    channel: NotificationChannel = "whatsapp"
    target: str
    api_key: Optional[str] = None
    leg1_train_id: str = "12180"
    leg2_train_id: str = "12380"


class CreateTripRequest(BaseModel):
    leg1: Leg1Info
    leg2: Leg2Info
    mobility_profile: MobilityProfile = "standard"
    demo_scenario: str = "winter_fog_cascade"
    notification: NotificationConfig = Field(default_factory=NotificationConfig)


class InjectOverrideRequest(BaseModel):
    leg1_delay_min: Optional[float] = None
    leg1_staleness_min: Optional[float] = None
    leg1_platform: Optional[str] = None
    leg2_platform: Optional[str] = None
    leg2_delay_min: Optional[float] = None
    visibility: Optional[VisibilityLevel] = None
    mobility_profile: Optional[MobilityProfile] = None


class TickRequest(BaseModel):
    steps: int = Field(default=1, ge=1, le=5)


class TelemetryPacket(BaseModel):
    leg1_reported_delay_min: float = 0.0
    leg1_last_updated_at: datetime
    leg1_source_confidence: SourceConfidence = "HIGH"
    leg1_delay_velocity_per_min: float = 0.0
    leg1_platform: Optional[str] = None
    leg2_reported_delay_min: float = 0.0
    leg2_last_updated_at: datetime
    leg2_source_confidence: SourceConfidence = "HIGH"
    leg2_platform: Optional[str] = None
    visibility: VisibilityLevel = "CLEAR"
    disrupted_backup_trains: dict[str, float] = Field(default_factory=dict)


class TelemetrySummary(BaseModel):
    leg1_reported_delay_min: float
    leg1_projected_delay_min: float
    leg1_staleness_min: float
    leg1_freshness: FreshnessLevel
    leg1_source_confidence: SourceConfidence
    leg1_sigma_min: float
    leg2_reported_delay_min: float
    leg2_platform: Optional[str] = None
    leg2_sigma_min: float
    visibility: VisibilityLevel


class TransferEstimate(BaseModel):
    from_platform: Optional[str] = None
    to_platform: Optional[str] = None
    base_min: float
    mobility_multiplier: float
    fog_crowding_min: float
    unknown_platform_penalty_min: float
    total_mu_min: float
    sigma_min: float


class NextServiceOption(BaseModel):
    train_id: str
    train_name: str
    departure_time: datetime
    arrival_time: datetime
    platform: Optional[str] = None
    wait_minutes: int
    confidence_pct: int


class RiskAssessment(BaseModel):
    evaluated_at: datetime
    tick: int
    risk_state: RiskState
    miss_probability: float
    expected_slack_min: float
    total_sigma_min: float
    should_alert: bool
    alert_type: Optional[AlertType] = None
    suppression_reason: Optional[str] = None
    explanation: str
    telemetry: TelemetrySummary
    transfer: TransferEstimate
    next_services: list[NextServiceOption] = Field(default_factory=list)


class AlertRecord(BaseModel):
    alert_id: str
    sent_at: datetime
    alert_type: AlertType
    channel: NotificationChannel
    target: str
    sns_message_id: str
    delivery_status: str = "SIMULATED"
    subject: str
    body: str


class TripState(BaseModel):
    trip_id: str
    status: TripStatus = "ACTIVE"
    mobility_profile: MobilityProfile = "standard"
    demo_scenario: str = "winter_fog_cascade"
    demo_tick: int = 0
    leg1: Leg1Info
    leg2: Leg2Info
    notification: NotificationConfig
    risk_state: RiskState = "SAFE"
    miss_probability: float = 0.0
    consecutive_watch_ticks: int = 0
    consecutive_safe_ticks: int = 0
    was_alerted_at_risk: bool = False
    last_freshness: FreshnessLevel = "LIVE"
    last_alert_at: Optional[datetime] = None
    last_alert_slack_min: Optional[float] = None
    last_recommended_train_id: Optional[str] = None
    manual_overrides: dict = Field(default_factory=dict)
    created_at: datetime
    updated_at: datetime


class TripSummary(BaseModel):
    trip_id: str
    status: TripStatus
    risk_state: RiskState
    miss_probability: float
    leg1_train_id: str
    leg2_train_id: str
    interchange: str
    demo_scenario: str
    demo_tick: int
    updated_at: datetime


class TripDetailResponse(BaseModel):
    trip: TripState
    latest_assessment: Optional[RiskAssessment] = None
    evaluations: list[RiskAssessment] = Field(default_factory=list)
    alerts: list[AlertRecord] = Field(default_factory=list)
