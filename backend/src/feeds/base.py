"""Abstract TransitFeedProvider interface."""
from __future__ import annotations

from abc import ABC, abstractmethod
from datetime import datetime

from common.models import TelemetryPacket, TripState


class TransitFeedProvider(ABC):
    @abstractmethod
    def get_telemetry(self, trip: TripState, tick: int) -> tuple[TelemetryPacket, datetime]:
        """Return (TelemetryPacket, evaluation_now_utc) for the given trip and tick."""
        raise NotImplementedError
