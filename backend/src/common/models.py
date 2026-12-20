"""Pydantic schemas matching API_CONTRACT.md + live WhatsApp/SMS, bilingual, Decision Deadline, Stay-vs-Switch & Passenger App."""
from __future__ import annotations

from datetime import datetime
from typing import Literal, Optional
from pydantic import BaseModel, Field


MobilityProfile = Literal["fast", "standard", "accessible", "senior", "luggage", "wheelchair"]
CoachPosition = Literal["front", "middle", "rear"]
RiskState = Literal["SAFE", "WATCH", "AT_RISK", "MISSED", "COMPLETED"]
FreshnessLevel = Literal["LIVE", "PATCHY", "STALE"]
SourceConfidence = Literal["HIGH", "MEDIUM", "LOW"]
VisibilityLevel = Literal["CLEAR", "FOG"]
AlertType = Literal["AT_RISK", "MISSED", "ESCALATION", "RECOVERY"]
NotificationChannel = Literal["email", "sms", "whatsapp", "twilio_whatsapp", "twilio_sms", "web_push"]
AlertLanguage = Literal["en", "hi"]
TripStatus = Literal["ACTIVE", "COMPLETED"]
RecommendedAction = Literal["STAY", "SWITCH", "GET_OFF_HERE"]
DataMode = Literal["LIVE_DATA", "TIMETABLE_ONLY", "DEMO_SIMULATED"]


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
    email: Optional[str] = None
    api_key: Optional[str] = None
    language: AlertLanguage = "en"
    family_contact: Optional[str] = None


class TestAlertRequest(BaseModel):
    channel: NotificationChannel = "whatsapp"
    target: str
    email: Optional[str] = None
    api_key: Optional[str] = None
    language: AlertLanguage = "en"
    family_contact: Optional[str] = None
    leg1_train_id: str = "12180"
    leg2_train_id: str = "12380"
    interchange: str = "Kanpur Central (CNB)"
    destination: str = "Lucknow Jn (LKO)"


class CreateTripRequest(BaseModel):
    leg1: Leg1Info
    leg2: Leg2Info
    mobility_profile: MobilityProfile = "standard"
    heavy_luggage: bool = False
    fob_outage: bool = False
    coach_position: CoachPosition = "middle"
    green_threshold_pct: float = 80.0
    yellow_threshold_pct: float = 50.0
    decision_buffer_min: float = 8.0
    cost_false_alarm: float = 1.0
    cost_missed_connection: float = 5.0
    demo_scenario: str = "winter_fog_cascade"
    travel_date: Optional[str] = None
    consent_given: bool = False
    auto_monitor: bool = False
    notification: NotificationConfig = Field(default_factory=NotificationConfig)


class UpdateTripRequest(BaseModel):
    """Passenger-friendly partial update for an active trip."""
    mobility_profile: Optional[MobilityProfile] = None
    heavy_luggage: Optional[bool] = None
    leg1_scheduled_arrival: Optional[datetime] = None
    leg2_scheduled_departure: Optional[datetime] = None
    leg1_platform: Optional[str] = None
    leg2_platform: Optional[str] = None
    notification_channel: Optional[NotificationChannel] = None
    notification_target: Optional[str] = None
    notification_email: Optional[str] = None
    notification_language: Optional[AlertLanguage] = None
    family_contact: Optional[str] = None


class InjectOverrideRequest(BaseModel):
    leg1_delay_min: Optional[float] = None
    leg1_staleness_min: Optional[float] = None
    leg1_platform: Optional[str] = None
    leg2_platform: Optional[str] = None
    leg2_delay_min: Optional[float] = None
    leg2_cancelled: Optional[bool] = None
    heavy_luggage: Optional[bool] = None
    fob_outage: Optional[bool] = None
    coach_position: Optional[CoachPosition] = None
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
    leg2_cancelled: bool = False
    heavy_luggage: bool = False
    fob_outage: bool = False
    coach_position: CoachPosition = "middle"
    source_disagreement_min: float = 0.0
    visibility: VisibilityLevel = "CLEAR"
    disrupted_backup_trains: dict[str, float] = Field(default_factory=dict)
    is_live_data: bool = False
    data_mode: DataMode = "DEMO_SIMULATED"
    data_mode_note: Optional[str] = None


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
    leg2_cancelled: bool = False
    visibility: VisibilityLevel
    is_live_data: bool = False


class TransferEstimate(BaseModel):
    from_platform: Optional[str] = None
    to_platform: Optional[str] = None
    base_min: float
    mobility_multiplier: float
    fog_crowding_min: float
    unknown_platform_penalty_min: float
    heavy_luggage_min: float = 0.0
    fob_outage_min: float = 0.0
    coach_walk_min: float = 0.0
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
    cdf_miss_probability: Optional[float] = None
    probability_source: str = "MONTE_CARLO"
    expected_slack_min: float
    total_sigma_min: float
    should_alert: bool
    alert_type: Optional[AlertType] = None
    suppression_reason: Optional[str] = None
    explanation: str
    decision_trace: list[str] = Field(default_factory=list)
    stranded_risk: bool = False
    low_telemetry_confidence: bool = False
    leg2_cancelled: bool = False
    tdr_deadline_utc: Optional[datetime] = None
    fallback_advice: Optional[str] = None
    make_probability_pct: float = 100.0
    ci_low_pct: float = 95.0
    ci_high_pct: float = 100.0
    status_color: Literal["GREEN", "YELLOW", "RED"] = "GREEN"
    delay_trend: Literal["INCREASING", "DECREASING", "STABLE"] = "STABLE"
    trend_slope_min: float = 0.0
    adaptive_poll_interval_min: int = 15
    explainable_one_liner: str = ""
    historical_data_label: str = "Simulated baseline (seeded defaults)"
    historical_sample_count: int = 0
    telemetry_is_live: bool = False
    data_mode: DataMode = "DEMO_SIMULATED"
    data_mode_note: Optional[str] = None
    decision_deadline_time: Optional[datetime] = None
    minutes_to_decide: Optional[float] = None
    decision_deadline_message: Optional[str] = None
    decision_deadline_message_hi: Optional[str] = None
    stay_vs_switch: Optional[dict] = None
    recommended_action: RecommendedAction = "STAY"
    recommended_action_reason: str = ""
    cost_threshold_pmiss: Optional[float] = None
    plan_b: Optional[dict] = None
    critical_escalation: Optional[dict] = None
    slack_histogram: list[dict] = Field(default_factory=list)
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
    access_token: Optional[str] = None
    status: TripStatus = "ACTIVE"
    mobility_profile: MobilityProfile = "standard"
    heavy_luggage: bool = False
    fob_outage: bool = False
    coach_position: CoachPosition = "middle"
    green_threshold_pct: float = 80.0
    yellow_threshold_pct: float = 50.0
    decision_buffer_min: float = 8.0
    cost_false_alarm: float = 1.0
    cost_missed_connection: float = 5.0
    learned_walk_multiplier: float = 1.0
    delay_history: list[float] = Field(default_factory=list)
    crowd_reports: list[dict] = Field(default_factory=list)
    demo_scenario: str = "winter_fog_cascade"
    demo_tick: int = 0
    travel_date: Optional[str] = None
    consent_given: bool = False
    auto_monitor: bool = False
    data_mode: DataMode = "DEMO_SIMULATED"
    data_mode_note: Optional[str] = None
    last_polled_at: Optional[datetime] = None
    next_poll_at: Optional[datetime] = None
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
    access_token: Optional[str] = None
    status: TripStatus
    risk_state: RiskState
    miss_probability: float
    leg1_train_id: str
    leg2_train_id: str
    interchange: str
    demo_scenario: str
    demo_tick: int
    data_mode: DataMode = "DEMO_SIMULATED"
    updated_at: datetime


class TripDetailResponse(BaseModel):
    trip: TripState
    latest_assessment: Optional[RiskAssessment] = None
    evaluations: list[RiskAssessment] = Field(default_factory=list)
    alerts: list[AlertRecord] = Field(default_factory=list)


class TelemetrySourceSample(BaseModel):
    source_name: str = "ntes"
    delay_min: float
    last_updated_at: datetime
    confidence: SourceConfidence = "MEDIUM"


class WebhookTelemetryRequest(BaseModel):
    """Push real-time single or multi-source rail telemetry into an active trip."""
    sources: list[TelemetrySourceSample] = Field(default_factory=list)
    leg1_delay_min: Optional[float] = None
    leg1_staleness_min: float = 1.0
    leg1_platform: Optional[str] = None
    leg2_delay_min: float = 0.0
    leg2_platform: Optional[str] = None
    leg2_cancelled: bool = False
    visibility: VisibilityLevel = "FOG"


class FeedbackRequest(BaseModel):
    made_connection: bool
    actual_transfer_min: Optional[float] = None


class CrowdReportRequest(BaseModel):
    reporter_count: int = Field(default=4, ge=1, le=50)
    reported_delay_min: float = Field(ge=0.0, le=720.0)
    station_hint: str = "Etawah Jn (ETW)"
