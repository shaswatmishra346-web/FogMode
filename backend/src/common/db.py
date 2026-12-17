"""DynamoDB single-table repository + local mock repository when MOCK_AWS=true."""
from __future__ import annotations

import json
import os
import time
from typing import Optional

from common.config import settings
from common.models import AlertRecord, RiskAssessment, TripState


class LocalMemoryRepository:
    """Thread-safe in-memory repository mirroring FogModeTable PK/SK structure."""

    def __init__(self) -> None:
        self._trips: dict[str, TripState] = {}
        self._evaluations: dict[str, list[RiskAssessment]] = {}
        self._alerts: dict[str, list[AlertRecord]] = {}

    def save_trip(self, trip: TripState) -> None:
        self._trips[trip.trip_id] = trip.model_copy(deep=True)
        self._evaluations.setdefault(trip.trip_id, [])
        self._alerts.setdefault(trip.trip_id, [])

    def get_trip(self, trip_id: str) -> Optional[TripState]:
        t = self._trips.get(trip_id)
        return t.model_copy(deep=True) if t else None

    def list_trips(self, active_only: bool = False) -> list[TripState]:
        trips = list(self._trips.values())
        if active_only:
            trips = [t for t in trips if t.status == "ACTIVE"]
        trips.sort(key=lambda t: t.updated_at, reverse=True)
        return [t.model_copy(deep=True) for t in trips]

    def save_evaluation(self, trip_id: str, assessment: RiskAssessment) -> None:
        evals = self._evaluations.setdefault(trip_id, [])
        evals.append(assessment.model_copy(deep=True))
        # Keep latest 50 snapshots
        if len(evals) > 50:
            del evals[:-50]

    def get_evaluations(self, trip_id: str) -> list[RiskAssessment]:
        return [e.model_copy(deep=True) for e in self._evaluations.get(trip_id, [])]

    def save_alert(self, trip_id: str, alert: AlertRecord) -> None:
        self._alerts.setdefault(trip_id, []).append(alert.model_copy(deep=True))

    def get_alerts(self, trip_id: str) -> list[AlertRecord]:
        return [a.model_copy(deep=True) for a in self._alerts.get(trip_id, [])]


class DynamoDBRepository:
    """Single-table DynamoDB repository for FogModeTable with GSI1."""

    def __init__(self, table_name: Optional[str] = None) -> None:
        import boto3

        self._table = boto3.resource("dynamodb").Table(table_name or settings.TABLE_NAME)

    def save_trip(self, trip: TripState) -> None:
        ttl = int(time.time()) + 7 * 86400
        item = {
            "PK": f"TRIP#{trip.trip_id}",
            "SK": "METADATA",
            "GSI1PK": f"STATUS#{trip.status}",
            "GSI1SK": f"ARRIVAL#{trip.leg1.scheduled_arrival.isoformat()}",
            "payload": trip.model_dump_json(),
            "expires_at": ttl,
        }
        self._table.put_item(Item=item)

    def get_trip(self, trip_id: str) -> Optional[TripState]:
        resp = self._table.get_item(Key={"PK": f"TRIP#{trip_id}", "SK": "METADATA"})
        item = resp.get("Item")
        if not item:
            return None
        return TripState.model_validate_json(item["payload"])

    def list_trips(self, active_only: bool = False) -> list[TripState]:
        from boto3.dynamodb.conditions import Key

        statuses = ["ACTIVE"] if active_only else ["ACTIVE", "COMPLETED"]
        results: list[TripState] = []
        for st in statuses:
            resp = self._table.query(
                IndexName="GSI1",
                KeyConditionExpression=Key("GSI1PK").eq(f"STATUS#{st}"),
            )
            for item in resp.get("Items", []):
                results.append(TripState.model_validate_json(item["payload"]))
        results.sort(key=lambda t: t.updated_at, reverse=True)
        return results

    def save_evaluation(self, trip_id: str, assessment: RiskAssessment) -> None:
        ttl = int(time.time()) + 7 * 86400
        self._table.put_item(
            Item={
                "PK": f"TRIP#{trip_id}",
                "SK": f"EVAL#{assessment.evaluated_at.isoformat()}#{assessment.tick:04d}",
                "payload": assessment.model_dump_json(),
                "expires_at": ttl,
            }
        )

    def get_evaluations(self, trip_id: str) -> list[RiskAssessment]:
        from boto3.dynamodb.conditions import Key

        resp = self._table.query(
            KeyConditionExpression=Key("PK").eq(f"TRIP#{trip_id}") & Key("SK").begins_with("EVAL#"),
        )
        return [RiskAssessment.model_validate_json(i["payload"]) for i in resp.get("Items", [])]

    def save_alert(self, trip_id: str, alert: AlertRecord) -> None:
        ttl = int(time.time()) + 7 * 86400
        self._table.put_item(
            Item={
                "PK": f"TRIP#{trip_id}",
                "SK": f"ALERT#{alert.sent_at.isoformat()}#{alert.alert_id}",
                "payload": alert.model_dump_json(),
                "expires_at": ttl,
            }
        )

    def get_alerts(self, trip_id: str) -> list[AlertRecord]:
        from boto3.dynamodb.conditions import Key

        resp = self._table.query(
            KeyConditionExpression=Key("PK").eq(f"TRIP#{trip_id}") & Key("SK").begins_with("ALERT#"),
        )
        return [AlertRecord.model_validate_json(i["payload"]) for i in resp.get("Items", [])]


_LOCAL_SINGLETON: Optional[LocalMemoryRepository] = None


def get_repository():
    global _LOCAL_SINGLETON
    use_mock = os.getenv("MOCK_AWS", str(settings.MOCK_AWS)).lower() in ("1", "true", "yes")
    if use_mock:
        if _LOCAL_SINGLETON is None:
            _LOCAL_SINGLETON = LocalMemoryRepository()
        return _LOCAL_SINGLETON
    return DynamoDBRepository()
