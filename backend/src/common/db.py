"""DynamoDB single-table repository + SQLite local persistence + in-memory repository for unit tests."""
from __future__ import annotations

import json
import os
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Optional

from common.config import settings
from common.models import AlertRecord, RiskAssessment, TripState


class LocalMemoryRepository:
    """Thread-safe in-memory repository mirroring FogModeTable PK/SK structure."""

    def __init__(self) -> None:
        self._trips: dict[str, TripState] = {}
        self._evaluations: dict[str, list[RiskAssessment]] = {}
        self._alerts: dict[str, list[AlertRecord]] = {}
        self._idempotency_keys: set[str] = set()
        self._walk_profiles: dict[str, float] = {}
        self._route_history: dict[str, dict[str, float]] = {}
        self._history_samples: dict[str, list[dict[str, Any]]] = {}
        self._calibration_records: list[dict[str, Any]] = []

    def save_trip(self, trip: TripState) -> None:
        self._trips[trip.trip_id] = trip.model_copy(deep=True)
        self._evaluations.setdefault(trip.trip_id, [])
        self._alerts.setdefault(trip.trip_id, [])

    def get_trip(self, trip_id: str) -> Optional[TripState]:
        t = self._trips.get(trip_id)
        return t.model_copy(deep=True) if t else None

    def get_trip_by_token(self, token: str) -> Optional[TripState]:
        if not token:
            return None
        if token in self._trips:
            return self._trips[token].model_copy(deep=True)
        for t in self._trips.values():
            if t.access_token and t.access_token == token:
                return t.model_copy(deep=True)
        return None

    def list_trips(self, active_only: bool = False) -> list[TripState]:
        trips = list(self._trips.values())
        if active_only:
            trips = [t for t in trips if t.status == "ACTIVE"]
        trips.sort(key=lambda t: t.updated_at, reverse=True)
        return [t.model_copy(deep=True) for t in trips]

    def save_evaluation(self, trip_id: str, assessment: RiskAssessment) -> None:
        evals = self._evaluations.setdefault(trip_id, [])
        evals.append(assessment.model_copy(deep=True))
        if len(evals) > 50:
            del evals[:-50]

    def get_evaluations(self, trip_id: str) -> list[RiskAssessment]:
        return [e.model_copy(deep=True) for e in self._evaluations.get(trip_id, [])]

    def save_alert(self, trip_id: str, alert: AlertRecord) -> None:
        self._alerts.setdefault(trip_id, []).append(alert.model_copy(deep=True))

    def get_alerts(self, trip_id: str) -> list[AlertRecord]:
        return [a.model_copy(deep=True) for a in self._alerts.get(trip_id, [])]

    def try_claim_alert_idempotency(self, trip_id: str, idempotency_key: str) -> bool:
        full_key = f"{trip_id}#{idempotency_key}"
        if full_key in self._idempotency_keys:
            return False
        self._idempotency_keys.add(full_key)
        return True

    def get_user_walk_multiplier(self, user_key: str) -> float:
        return self._walk_profiles.get(user_key, 1.0)

    def update_user_walk_multiplier(self, user_key: str, multiplier: float) -> float:
        clamped = round(max(0.65, min(1.75, multiplier)), 3)
        self._walk_profiles[user_key] = clamped
        return clamped

    def get_route_history(self, train_id: str) -> Optional[dict[str, float]]:
        return self._route_history.get(train_id)

    def save_history_sample(
        self,
        train_id: str,
        timestamp: datetime,
        delay_min: float,
        staleness_min: float,
        source: str = "live",
    ) -> dict[str, Any]:
        key = str(train_id).strip()
        sample = {
            "train_id": key,
            "timestamp": timestamp.isoformat(),
            "delay_min": round(float(delay_min), 2),
            "staleness_min": round(float(staleness_min), 2),
            "source": source,
        }
        items = self._history_samples.setdefault(key, [])
        items.append(sample)
        if len(items) > 200:
            del items[:-200]
        return sample

    def get_history_samples(self, train_id: str, limit: int = 100) -> list[dict[str, Any]]:
        key = str(train_id).strip()
        return list(self._history_samples.get(key, []))[-limit:]

    def save_calibration_record(
        self,
        trip_id: str,
        predicted_make_prob: float,
        made_connection: bool,
        recorded_at: Optional[datetime] = None,
    ) -> dict[str, Any]:
        rec = {
            "trip_id": trip_id,
            "predicted_make_prob": round(max(0.0, min(1.0, float(predicted_make_prob))), 4),
            "made_connection": bool(made_connection),
            "recorded_at": (recorded_at or datetime.now(timezone.utc)).isoformat(),
        }
        self._calibration_records.append(rec)
        return rec

    def get_calibration_records(self, limit: int = 500) -> list[dict[str, Any]]:
        return list(self._calibration_records)[-limit:]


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

    def get_trip_by_token(self, token: str) -> Optional[TripState]:
        direct = self.get_trip(token)
        if direct:
            return direct
        for t in self.list_trips(active_only=False):
            if t.access_token == token:
                return t
        return None

    def list_trips(self, active_only: bool = False) -> list[TripState]:
        from boto3.dynamodb.conditions import Key

        statuses = ["ACTIVE"] if active_only else ["ACTIVE", "COMPLETED"]
        results: list[TripState] = []
        for st in statuses:
            query_kwargs: dict[str, Any] = {
                "IndexName": "GSI1",
                "KeyConditionExpression": Key("GSI1PK").eq(f"STATUS#{st}"),
            }
            while True:
                resp = self._table.query(**query_kwargs)
                for item in resp.get("Items", []):
                    results.append(TripState.model_validate_json(item["payload"]))
                last_key = resp.get("LastEvaluatedKey")
                if not last_key:
                    break
                query_kwargs["ExclusiveStartKey"] = last_key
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

        items: list[dict[str, Any]] = []
        kwargs: dict[str, Any] = {
            "KeyConditionExpression": Key("PK").eq(f"TRIP#{trip_id}") & Key("SK").begins_with("EVAL#"),
        }
        while True:
            resp = self._table.query(**kwargs)
            items.extend(resp.get("Items", []))
            last_key = resp.get("LastEvaluatedKey")
            if not last_key:
                break
            kwargs["ExclusiveStartKey"] = last_key
        return [RiskAssessment.model_validate_json(i["payload"]) for i in items]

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

        items: list[dict[str, Any]] = []
        kwargs: dict[str, Any] = {
            "KeyConditionExpression": Key("PK").eq(f"TRIP#{trip_id}") & Key("SK").begins_with("ALERT#"),
        }
        while True:
            resp = self._table.query(**kwargs)
            items.extend(resp.get("Items", []))
            last_key = resp.get("LastEvaluatedKey")
            if not last_key:
                break
            kwargs["ExclusiveStartKey"] = last_key
        return [AlertRecord.model_validate_json(i["payload"]) for i in items]

    def try_claim_alert_idempotency(self, trip_id: str, idempotency_key: str) -> bool:
        from botocore.exceptions import ClientError

        ttl = int(time.time()) + 86400
        try:
            self._table.put_item(
                Item={
                    "PK": f"IDEMP#{trip_id}",
                    "SK": idempotency_key,
                    "expires_at": ttl,
                },
                ConditionExpression="attribute_not_exists(PK)",
            )
            return True
        except ClientError as exc:
            if exc.response.get("Error", {}).get("Code") == "ConditionalCheckFailedException":
                return False
            raise

    def get_user_walk_multiplier(self, user_key: str) -> float:
        resp = self._table.get_item(Key={"PK": f"USER#{user_key}", "SK": "WALK_PROFILE"})
        item = resp.get("Item")
        return float(item["multiplier"]) if item and "multiplier" in item else 1.0

    def update_user_walk_multiplier(self, user_key: str, multiplier: float) -> float:
        clamped = round(max(0.65, min(1.75, multiplier)), 3)
        self._table.put_item(
            Item={"PK": f"USER#{user_key}", "SK": "WALK_PROFILE", "multiplier": str(clamped)}
        )
        return clamped

    def get_route_history(self, train_id: str) -> Optional[dict[str, float]]:
        resp = self._table.get_item(Key={"PK": f"ROUTE#{train_id}", "SK": "HIST_DELAY"})
        item = resp.get("Item")
        if not item:
            return None
        return {"mean_min": float(item["mean_min"]), "std_min": float(item["std_min"])}

    def save_history_sample(
        self,
        train_id: str,
        timestamp: datetime,
        delay_min: float,
        staleness_min: float,
        source: str = "live",
    ) -> dict[str, Any]:
        key = str(train_id).strip()
        ttl = int(time.time()) + 30 * 86400
        sample = {
            "train_id": key,
            "timestamp": timestamp.isoformat(),
            "delay_min": round(float(delay_min), 2),
            "staleness_min": round(float(staleness_min), 2),
            "source": source,
        }
        self._table.put_item(
            Item={
                "PK": f"HISTORY#{key}",
                "SK": f"TS#{timestamp.isoformat()}",
                "payload": json.dumps(sample),
                "expires_at": ttl,
            }
        )
        return sample

    def get_history_samples(self, train_id: str, limit: int = 100) -> list[dict[str, Any]]:
        from boto3.dynamodb.conditions import Key

        key = str(train_id).strip()
        resp = self._table.query(
            KeyConditionExpression=Key("PK").eq(f"HISTORY#{key}") & Key("SK").begins_with("TS#"),
            ScanIndexForward=False,
            Limit=limit,
        )
        return [json.loads(i["payload"]) for i in reversed(resp.get("Items", []))]

    def save_calibration_record(
        self,
        trip_id: str,
        predicted_make_prob: float,
        made_connection: bool,
        recorded_at: Optional[datetime] = None,
    ) -> dict[str, Any]:
        ts = recorded_at or datetime.now(timezone.utc)
        rec = {
            "trip_id": trip_id,
            "predicted_make_prob": round(max(0.0, min(1.0, float(predicted_make_prob))), 4),
            "made_connection": bool(made_connection),
            "recorded_at": ts.isoformat(),
        }
        self._table.put_item(
            Item={
                "PK": "CALIBRATION#ALL",
                "SK": f"REC#{ts.isoformat()}#{trip_id}",
                "payload": json.dumps(rec),
                "expires_at": int(time.time()) + 90 * 86400,
            }
        )
        return rec

    def get_calibration_records(self, limit: int = 500) -> list[dict[str, Any]]:
        from boto3.dynamodb.conditions import Key

        resp = self._table.query(
            KeyConditionExpression=Key("PK").eq("CALIBRATION#ALL") & Key("SK").begins_with("REC#"),
            ScanIndexForward=False,
            Limit=limit,
        )
        return [json.loads(i["payload"]) for i in reversed(resp.get("Items", []))]


_LOCAL_SINGLETON: Optional[LocalMemoryRepository] = None
_SQLITE_SINGLETON: Any = None
_SQLITE_SINGLETON_PATH: Optional[str] = None


def get_repository():
    global _LOCAL_SINGLETON, _SQLITE_SINGLETON, _SQLITE_SINGLETON_PATH
    use_mock = os.getenv("MOCK_AWS", str(settings.MOCK_AWS)).lower() in ("1", "true", "yes")
    use_sqlite = os.getenv("USE_SQLITE", "false").lower() in ("1", "true", "yes")
    if use_mock and use_sqlite:
        from common.sqlite_repo import SQLiteRepository

        backend_dir = Path(__file__).resolve().parent.parent.parent
        project_root = backend_dir.parent
        default_db = backend_dir / "data" / "fog_mode.db"
        raw_db_path = os.getenv("SQLITE_DB_PATH", "").strip()
        if raw_db_path:
            candidate = Path(raw_db_path)
            if not candidate.is_absolute():
                candidate = (project_root / candidate).resolve()
            db_path = str(candidate)
        else:
            db_path = str(default_db)
        if _SQLITE_SINGLETON is None or _SQLITE_SINGLETON_PATH != db_path:
            _SQLITE_SINGLETON = SQLiteRepository(db_path)
            _SQLITE_SINGLETON_PATH = db_path
        return _SQLITE_SINGLETON
    if use_mock:
        if _LOCAL_SINGLETON is None:
            _LOCAL_SINGLETON = LocalMemoryRepository()
        return _LOCAL_SINGLETON
    return DynamoDBRepository()
