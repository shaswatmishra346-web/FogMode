import type {
  Leg1Info,
  Leg2Info,
  MobilityProfile,
  StationsResponse,
  TripDetailResponse,
  VisibilityLevel,
} from "../types";

const BASE = import.meta.env.VITE_API_URL || "/api";

async function request<T>(path: string, init?: RequestInit): Promise<T> {
  const res = await fetch(`${BASE}${path}`, {
    headers: { "Content-Type": "application/json" },
    ...init,
  });
  if (!res.ok) {
    throw new Error(`API ${res.status}: ${await res.text()}`);
  }
  return res.json() as Promise<T>;
}

export const api = {
  getStations: () => request<StationsResponse>("/stations"),
  createTrip: (payload: {
    leg1: Leg1Info;
    leg2: Leg2Info;
    mobility_profile: MobilityProfile;
    demo_scenario: string;
    notification: { channel: "email" | "sms"; target: string };
  }) => request<TripDetailResponse>("/trips", { method: "POST", body: JSON.stringify(payload) }),
  tickTrip: (tripId: string, steps = 1) =>
    request<TripDetailResponse>(`/trips/${tripId}/tick`, {
      method: "POST",
      body: JSON.stringify({ steps }),
    }),
  injectOverride: (
    tripId: string,
    payload: {
      leg1_delay_min?: number;
      leg1_staleness_min?: number;
      leg2_platform?: string;
      visibility?: VisibilityLevel;
      mobility_profile?: MobilityProfile;
    }
  ) =>
    request<TripDetailResponse>(`/trips/${tripId}/inject`, {
      method: "POST",
      body: JSON.stringify(payload),
    }),
};
