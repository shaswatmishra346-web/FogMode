export type MobilityProfile = "fast" | "standard" | "accessible";
export type RiskState = "SAFE" | "WATCH" | "AT_RISK" | "MISSED" | "COMPLETED";
export type FreshnessLevel = "LIVE" | "PATCHY" | "STALE";
export type VisibilityLevel = "CLEAR" | "FOG";

export interface Leg1Info {
  train_id: string;
  train_name?: string;
  origin: string;
  interchange: string;
  scheduled_arrival: string;
  platform?: string | null;
}

export interface Leg2Info {
  train_id: string;
  train_name?: string;
  interchange: string;
  destination: string;
  scheduled_departure: string;
  platform?: string | null;
}

export interface SampleJourney {
  label: string;
  leg1: Leg1Info;
  leg2: Leg2Info;
}

export interface StationInfo {
  code: string;
  name: string;
  platforms: string[];
  default_unknown_platform_min: number;
  sample_journeys: SampleJourney[];
}

export interface ScenarioMeta {
  id: string;
  name: string;
  summary: string;
}

export interface StationsResponse {
  stations: StationInfo[];
  scenarios: ScenarioMeta[];
}

export interface TransferEstimate {
  from_platform?: string | null;
  to_platform?: string | null;
  base_min: number;
  mobility_multiplier: number;
  fog_crowding_min: number;
  unknown_platform_penalty_min: number;
  total_mu_min: number;
  sigma_min: number;
}

export interface TelemetrySummary {
  leg1_reported_delay_min: number;
  leg1_projected_delay_min: number;
  leg1_staleness_min: number;
  leg1_freshness: FreshnessLevel;
  leg1_source_confidence: "HIGH" | "MEDIUM" | "LOW";
  leg1_sigma_min: number;
  leg2_reported_delay_min: number;
  leg2_platform?: string | null;
  leg2_sigma_min: number;
  visibility: VisibilityLevel;
}

export interface NextServiceOption {
  train_id: string;
  train_name: string;
  departure_time: string;
  arrival_time: string;
  platform?: string | null;
  wait_minutes: number;
  confidence_pct: number;
}

export interface RiskAssessment {
  evaluated_at: string;
  tick: number;
  risk_state: RiskState;
  miss_probability: number;
  expected_slack_min: number;
  total_sigma_min: number;
  should_alert: boolean;
  alert_type?: "AT_RISK" | "MISSED" | "ESCALATION" | "RECOVERY" | null;
  suppression_reason?: string | null;
  explanation: string;
  telemetry: TelemetrySummary;
  transfer: TransferEstimate;
  next_services: NextServiceOption[];
}

export interface AlertRecord {
  alert_id: string;
  sent_at: string;
  alert_type: "AT_RISK" | "MISSED" | "ESCALATION" | "RECOVERY";
  channel: "email" | "sms";
  target: string;
  sns_message_id: string;
  subject: string;
  body: string;
}

export interface TripState {
  trip_id: string;
  status: "ACTIVE" | "COMPLETED";
  mobility_profile: MobilityProfile;
  demo_scenario: string;
  demo_tick: number;
  leg1: Leg1Info;
  leg2: Leg2Info;
  notification: { channel: "email" | "sms"; target: string };
}

export interface TripDetailResponse {
  trip: TripState;
  latest_assessment: RiskAssessment | null;
  evaluations: RiskAssessment[];
  alerts: AlertRecord[];
}
