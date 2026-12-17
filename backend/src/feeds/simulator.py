"""Deterministic hackathon demo simulator for patchy winter-fog rail telemetry."""
from __future__ import annotations

from datetime import datetime, timedelta

from common.models import TelemetryPacket, TripState
from feeds.base import TransitFeedProvider

SCENARIOS_META = [
    {
        "id": "winter_fog_cascade",
        "name": "Winter Fog Cascade",
        "summary": "Leg 1 delay climbs as fog thickens and telemetry turns patchy; triggers timely AT_RISK alert with backup train.",
    },
    {
        "id": "patchy_signal_dropout",
        "name": "Patchy Signal Dropout (Anti-Spam)",
        "summary": "Feed drops for 12 min far from interchange; system holds in WATCH without false alarm, then clears when fresh GPS arrives.",
    },
    {
        "id": "platform_swap_crunch",
        "name": "Last-Minute Platform Swap",
        "summary": "Moderate delay combined with sudden platform reassignment (Plat 2 -> Plat 9) triggers immediate AT_RISK alert.",
    },
    {
        "id": "backup_train_escalation",
        "name": "Backup Train Escalation",
        "summary": "After initial alert, the recommended backup train also gets delayed; engine bypasses cooldown to escalate.",
    },
]


class SimulatedFogFeedProvider(TransitFeedProvider):
    """Generates reproducible tick-by-tick telemetry for all 4 hackathon demo scenarios."""

    def get_telemetry(self, trip: TripState, tick: int) -> tuple[TelemetryPacket, datetime]:
        scenario = trip.demo_scenario or "winter_fog_cascade"
        base_now = trip.leg1.scheduled_arrival - timedelta(minutes=35)
        now = base_now + timedelta(minutes=tick * 2)

        if scenario == "patchy_signal_dropout":
            pkt = self._patchy_signal_dropout(trip, tick, now)
        elif scenario == "platform_swap_crunch":
            pkt = self._platform_swap_crunch(trip, tick, now)
        elif scenario == "backup_train_escalation":
            pkt = self._backup_train_escalation(trip, tick, now)
        else:
            pkt = self._winter_fog_cascade(trip, tick, now)

        ov = trip.manual_overrides or {}
        if "leg1_delay_min" in ov and ov["leg1_delay_min"] is not None:
            pkt.leg1_reported_delay_min = float(ov["leg1_delay_min"])
        if "leg1_staleness_min" in ov and ov["leg1_staleness_min"] is not None:
            staleness = float(ov["leg1_staleness_min"])
            pkt.leg1_last_updated_at = now - timedelta(minutes=staleness)
            if staleness > 10:
                pkt.leg1_source_confidence = "LOW"
            elif staleness > 3:
                pkt.leg1_source_confidence = "MEDIUM"
            else:
                pkt.leg1_source_confidence = "HIGH"
        if "leg1_platform" in ov and ov["leg1_platform"] is not None:
            pkt.leg1_platform = None if ov["leg1_platform"] == "TBD" else str(ov["leg1_platform"])
        if "leg2_platform" in ov and ov["leg2_platform"] is not None:
            pkt.leg2_platform = None if ov["leg2_platform"] == "TBD" else str(ov["leg2_platform"])
        if "leg2_delay_min" in ov and ov["leg2_delay_min"] is not None:
            pkt.leg2_reported_delay_min = float(ov["leg2_delay_min"])
        if "visibility" in ov and ov["visibility"] is not None:
            pkt.visibility = ov["visibility"]

        return pkt, now

    def _winter_fog_cascade(self, trip: TripState, tick: int, now: datetime) -> TelemetryPacket:
        schedule = [
            (2.0, 1.0, "HIGH", 0.05, "CLEAR"),
            (3.5, 1.5, "HIGH", 0.10, "CLEAR"),
            (7.5, 4.0, "MEDIUM", 0.18, "FOG"),
            (9.0, 5.5, "MEDIUM", 0.20, "FOG"),
            (12.5, 6.0, "MEDIUM", 0.25, "FOG"),
            (13.5, 7.0, "MEDIUM", 0.25, "FOG"),
            (14.0, 4.0, "MEDIUM", 0.20, "FOG"),
        ]
        idx = min(tick, len(schedule) - 1)
        delay, stale, conf, vel, vis = schedule[idx]
        return TelemetryPacket(
            leg1_reported_delay_min=delay,
            leg1_last_updated_at=now - timedelta(minutes=stale),
            leg1_source_confidence=conf,
            leg1_delay_velocity_per_min=vel,
            leg1_platform=trip.leg1.platform,
            leg2_reported_delay_min=0.0,
            leg2_last_updated_at=now - timedelta(minutes=1),
            leg2_source_confidence="HIGH",
            leg2_platform=trip.leg2.platform,
            visibility=vis,
        )

    def _patchy_signal_dropout(self, trip: TripState, tick: int, now: datetime) -> TelemetryPacket:
        # Tick 0-1: LIVE & SAFE
        # Tick 2: Sudden STALE dropout (13m old) while 31m away -> single-spike guard holds WATCH (no false alarm)
        # Tick 3+: Fresh GPS returns with 2m delay -> SAFE (0 alerts sent!)
        if tick <= 1:
            delay, stale, conf, vel, vis = (2.0, 1.0, "HIGH", 0.0, "CLEAR")
        elif tick == 2:
            delay, stale, conf, vel, vis = (12.0, 13.0, "LOW", 0.30, "FOG")
        else:
            delay, stale, conf, vel, vis = (2.0, 1.0, "HIGH", 0.0, "CLEAR")
        return TelemetryPacket(
            leg1_reported_delay_min=delay,
            leg1_last_updated_at=now - timedelta(minutes=stale),
            leg1_source_confidence=conf,
            leg1_delay_velocity_per_min=vel,
            leg1_platform="3",
            leg2_reported_delay_min=0.0,
            leg2_last_updated_at=now - timedelta(minutes=1),
            leg2_source_confidence="HIGH",
            leg2_platform="3",
            visibility=vis,
        )

    def _platform_swap_crunch(self, trip: TripState, tick: int, now: datetime) -> TelemetryPacket:
        # Tick 0-2: Moderate 7m delay, same platform (Plat 2 -> Plat 2) -> SAFE
        # Tick 3+: Leg 2 swapped to Plat 9 (south concourse, +7m walk in fog) -> immediate AT_RISK
        if tick <= 2:
            delay, p1, p2, vis = (7.0, "2", "2", "CLEAR")
        else:
            delay, p1, p2, vis = (8.5, "2", "9", "FOG")
        return TelemetryPacket(
            leg1_reported_delay_min=delay,
            leg1_last_updated_at=now - timedelta(minutes=1.5),
            leg1_source_confidence="HIGH",
            leg1_delay_velocity_per_min=0.10,
            leg1_platform=p1,
            leg2_reported_delay_min=0.0,
            leg2_last_updated_at=now - timedelta(minutes=1.0),
            leg2_source_confidence="HIGH",
            leg2_platform=p2,
            visibility=vis,
        )

    def _backup_train_escalation(self, trip: TripState, tick: int, now: datetime) -> TelemetryPacket:
        if tick == 0:
            delay, stale, conf, vis, disrupted = (2.0, 1.0, "HIGH", "CLEAR", {})
        elif tick <= 2:
            delay, stale, conf, vis, disrupted = (13.0, 5.0, "MEDIUM", "FOG", {})
        else:
            delay, stale, conf, vis, disrupted = (
                14.0,
                5.0,
                "MEDIUM",
                "FOG",
                {"12180": -1.0, "12050": -1.0},
            )
        return TelemetryPacket(
            leg1_reported_delay_min=delay,
            leg1_last_updated_at=now - timedelta(minutes=stale),
            leg1_source_confidence=conf,
            leg1_delay_velocity_per_min=0.20,
            leg1_platform=trip.leg1.platform,
            leg2_reported_delay_min=0.0,
            leg2_last_updated_at=now - timedelta(minutes=1.0),
            leg2_source_confidence="HIGH",
            leg2_platform=trip.leg2.platform,
            visibility=vis,
            disrupted_backup_trains=disrupted,
        )
