"""Deterministic hackathon demo simulator for patchy winter-fog rail telemetry (6 real-world scenarios)."""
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
        "summary": "Feed drops for 13 min far from interchange; system holds in WATCH without false alarm, then clears when fresh GPS arrives.",
    },
    {
        "id": "platform_swap_crunch",
        "name": "Last-Minute Platform Swap",
        "summary": "Moderate delay combined with sudden platform reassignment (Plat 2 -> Plat 9) triggers immediate AT_RISK alert.",
    },
    {
        "id": "backup_train_escalation",
        "name": "Backup Train Escalation",
        "summary": "After initial alert, the recommended backup train also gets delayed/cancelled; engine bypasses cooldown to escalate.",
    },
    {
        "id": "mutual_fog_recovery",
        "name": "Both Delayed (All Clear Recovery)",
        "summary": "Leg 1 runs 13m late triggering AT_RISK, then Leg 2 also gets delayed 16m in the same fog corridor -> confirmed RECOVERY alert!",
    },
    {
        "id": "leg2_cancelled_stranded",
        "name": "Leg 2 Cancelled + Last Train Emergency",
        "summary": "Connecting train is cancelled & backups disrupted -> instant MISSED alert, IRCTC 3h TDR refund deadline & stranded fallback.",
    },
]


class SimulatedFogFeedProvider(TransitFeedProvider):
    """Generates reproducible tick-by-tick telemetry for all 6 hackathon demo scenarios."""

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
        elif scenario == "mutual_fog_recovery":
            pkt = self._mutual_fog_recovery(trip, tick, now)
        elif scenario == "leg2_cancelled_stranded":
            pkt = self._leg2_cancelled_stranded(trip, tick, now)
        else:
            pkt = self._winter_fog_cascade(trip, tick, now)

        pkt.heavy_luggage = bool(trip.heavy_luggage)
        pkt.fob_outage = bool(trip.fob_outage)
        pkt.coach_position = trip.coach_position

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
        if "leg2_cancelled" in ov and ov["leg2_cancelled"] is not None:
            pkt.leg2_cancelled = bool(ov["leg2_cancelled"])
        if "heavy_luggage" in ov and ov["heavy_luggage"] is not None:
            pkt.heavy_luggage = bool(ov["heavy_luggage"])
        if "fob_outage" in ov and ov["fob_outage"] is not None:
            pkt.fob_outage = bool(ov["fob_outage"])
        if "coach_position" in ov and ov["coach_position"] is not None:
            pkt.coach_position = ov["coach_position"]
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

    def _mutual_fog_recovery(self, trip: TripState, tick: int, now: datetime) -> TelemetryPacket:
        # Tick 0: SAFE
        # Tick 1: Leg 1 spikes to 14m late -> AT_RISK alert emitted!
        # Tick 2: Leg 2 also gets delayed 18m in fog -> SAFE (1/2 confirmation ticks, no premature All Clear)
        # Tick 3+: Leg 2 stays delayed 18m -> SAFE (2/2 confirmation ticks) -> RECOVERY (All Clear) alert sent!
        if tick == 0:
            d1, d2, stale, conf, vis = (2.0, 0.0, 1.0, "HIGH", "CLEAR")
        elif tick == 1:
            d1, d2, stale, conf, vis = (14.0, 0.0, 4.0, "MEDIUM", "FOG")
        else:
            d1, d2, stale, conf, vis = (14.0, 18.0, 1.5, "HIGH", "FOG")
        return TelemetryPacket(
            leg1_reported_delay_min=d1,
            leg1_last_updated_at=now - timedelta(minutes=stale),
            leg1_source_confidence=conf,
            leg1_delay_velocity_per_min=0.05,
            leg1_platform=trip.leg1.platform,
            leg2_reported_delay_min=d2,
            leg2_last_updated_at=now - timedelta(minutes=1.0),
            leg2_source_confidence="HIGH",
            leg2_platform=trip.leg2.platform,
            visibility=vis,
        )

    def _leg2_cancelled_stranded(self, trip: TripState, tick: int, now: datetime) -> TelemetryPacket:
        # Tick 0: SAFE
        # Tick 1+: Leg 2 suddenly CANCELLED + all evening backups disrupted -> instant MISSED + stranded fallback + IRCTC TDR deadline
        cancelled = tick >= 1
        disrupted = (
            {
                "12180": -1.0,
                "11109": -1.0,
                "12594": -1.0,
                "15066": -1.0,
                "04214": -1.0,
                "12420": -1.0,
                "12050": -1.0,
                "12280": -1.0,
            }
            if tick >= 2
            else {}
        )
        return TelemetryPacket(
            leg1_reported_delay_min=6.0 if tick == 0 else 11.0,
            leg1_last_updated_at=now - timedelta(minutes=2.0),
            leg1_source_confidence="HIGH",
            leg1_delay_velocity_per_min=0.10,
            leg1_platform=trip.leg1.platform,
            leg2_reported_delay_min=0.0,
            leg2_last_updated_at=now - timedelta(minutes=1.0),
            leg2_source_confidence="HIGH",
            leg2_platform=trip.leg2.platform,
            leg2_cancelled=cancelled,
            visibility="FOG" if cancelled else "CLEAR",
            disrupted_backup_trains=disrupted,
        )
