"""SQLite persistent repository for local/always-on single-server deployments.

Implements the exact same interface as LocalMemoryRepository & DynamoDBRepository
so trips, evaluations, alerts, history samples, and calibration survive restarts.
"""
from __future__ import annotations

import json
import sqlite3
import threading
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Iterator, Optional

from common.models import AlertRecord, RiskAssessment, TripState


class SQLiteRepository:
    """Thread-safe SQLite repository with WAL journal mode and deterministic connection cleanup."""

    def __init__(self, db_path: str | Path) -> None:
        self.db_path = Path(db_path)
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.Lock()
        self._init_schema()

    @contextmanager
    def _connect(self) -> Iterator[sqlite3.Connection]:
        conn = sqlite3.connect(str(self.db_path), timeout=15.0, check_same_thread=False)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA journal_mode=WAL;")
        conn.execute("PRAGMA synchronous=NORMAL;")
        try:
            yield conn
            conn.commit()
        except Exception:
            conn.rollback()
            raise
        finally:
            conn.close()

    def close(self) -> None:
        """No-op hook for API compatibility; connections are closed per operation."""
        return None

    def _init_schema(self) -> None:
        with self._lock, self._connect() as conn:
            conn.executescript(
                """
                CREATE TABLE IF NOT EXISTS trips (
                    trip_id TEXT PRIMARY KEY,
                    access_token TEXT UNIQUE,
                    status TEXT NOT NULL,
                    updated_at TEXT NOT NULL,
                    payload TEXT NOT NULL
                );
                CREATE INDEX IF NOT EXISTS idx_trips_status ON trips(status);
                CREATE INDEX IF NOT EXISTS idx_trips_token ON trips(access_token);

                CREATE TABLE IF NOT EXISTS evaluations (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    trip_id TEXT NOT NULL,
                    evaluated_at TEXT NOT NULL,
                    payload TEXT NOT NULL
                );
                CREATE INDEX IF NOT EXISTS idx_evals_trip ON evaluations(trip_id, id);

                CREATE TABLE IF NOT EXISTS alerts (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    trip_id TEXT NOT NULL,
                    sent_at TEXT NOT NULL,
                    payload TEXT NOT NULL
                );
                CREATE INDEX IF NOT EXISTS idx_alerts_trip ON alerts(trip_id, id);

                CREATE TABLE IF NOT EXISTS alert_idempotency (
                    full_key TEXT PRIMARY KEY,
                    created_at TEXT NOT NULL
                );

                CREATE TABLE IF NOT EXISTS walk_profiles (
                    user_key TEXT PRIMARY KEY,
                    multiplier REAL NOT NULL
                );

                CREATE TABLE IF NOT EXISTS history_samples (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    train_id TEXT NOT NULL,
                    timestamp TEXT NOT NULL,
                    payload TEXT NOT NULL
                );
                CREATE INDEX IF NOT EXISTS idx_history_train ON history_samples(train_id, id);

                CREATE TABLE IF NOT EXISTS calibration_records (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    recorded_at TEXT NOT NULL,
                    payload TEXT NOT NULL
                );
                """
            )

    def save_trip(self, trip: TripState) -> None:
        with self._lock, self._connect() as conn:
            conn.execute(
                """
                INSERT INTO trips (trip_id, access_token, status, updated_at, payload)
                VALUES (?, ?, ?, ?, ?)
                ON CONFLICT(trip_id) DO UPDATE SET
                    access_token = excluded.access_token,
                    status = excluded.status,
                    updated_at = excluded.updated_at,
                    payload = excluded.payload
                """,
                (
                    trip.trip_id,
                    trip.access_token,
                    trip.status,
                    trip.updated_at.isoformat(),
                    trip.model_dump_json(),
                ),
            )

    def get_trip(self, trip_id: str) -> Optional[TripState]:
        with self._lock, self._connect() as conn:
            row = conn.execute("SELECT payload FROM trips WHERE trip_id = ?", (trip_id,)).fetchone()
            if not row:
                return None
            return TripState.model_validate_json(row["payload"])

    def get_trip_by_token(self, token: str) -> Optional[TripState]:
        if not token:
            return None
        with self._lock, self._connect() as conn:
            row = conn.execute(
                "SELECT payload FROM trips WHERE access_token = ? OR trip_id = ?",
                (token, token),
            ).fetchone()
            if not row:
                return None
            return TripState.model_validate_json(row["payload"])

    def list_trips(self, active_only: bool = False) -> list[TripState]:
        with self._lock, self._connect() as conn:
            if active_only:
                rows = conn.execute(
                    "SELECT payload FROM trips WHERE status = 'ACTIVE' ORDER BY updated_at DESC"
                ).fetchall()
            else:
                rows = conn.execute("SELECT payload FROM trips ORDER BY updated_at DESC").fetchall()
            return [TripState.model_validate_json(r["payload"]) for r in rows]

    def save_evaluation(self, trip_id: str, assessment: RiskAssessment) -> None:
        with self._lock, self._connect() as conn:
            conn.execute(
                "INSERT INTO evaluations (trip_id, evaluated_at, payload) VALUES (?, ?, ?)",
                (trip_id, assessment.evaluated_at.isoformat(), assessment.model_dump_json()),
            )
            # Keep last 50 evaluations per trip
            conn.execute(
                """
                DELETE FROM evaluations
                WHERE trip_id = ? AND id NOT IN (
                    SELECT id FROM evaluations WHERE trip_id = ? ORDER BY id DESC LIMIT 50
                )
                """,
                (trip_id, trip_id),
            )

    def get_evaluations(self, trip_id: str) -> list[RiskAssessment]:
        with self._lock, self._connect() as conn:
            rows = conn.execute(
                "SELECT payload FROM evaluations WHERE trip_id = ? ORDER BY id ASC",
                (trip_id,),
            ).fetchall()
            return [RiskAssessment.model_validate_json(r["payload"]) for r in rows]

    def save_alert(self, trip_id: str, alert: AlertRecord) -> None:
        with self._lock, self._connect() as conn:
            conn.execute(
                "INSERT INTO alerts (trip_id, sent_at, payload) VALUES (?, ?, ?)",
                (trip_id, alert.sent_at.isoformat(), alert.model_dump_json()),
            )

    def get_alerts(self, trip_id: str) -> list[AlertRecord]:
        with self._lock, self._connect() as conn:
            rows = conn.execute(
                "SELECT payload FROM alerts WHERE trip_id = ? ORDER BY id ASC",
                (trip_id,),
            ).fetchall()
            return [AlertRecord.model_validate_json(r["payload"]) for r in rows]

    def try_claim_alert_idempotency(self, trip_id: str, idempotency_key: str) -> bool:
        full_key = f"{trip_id}#{idempotency_key}"
        with self._lock, self._connect() as conn:
            try:
                conn.execute(
                    "INSERT INTO alert_idempotency (full_key, created_at) VALUES (?, ?)",
                    (full_key, datetime.now(timezone.utc).isoformat()),
                )
                return True
            except sqlite3.IntegrityError:
                return False

    def get_user_walk_multiplier(self, user_key: str) -> float:
        with self._lock, self._connect() as conn:
            row = conn.execute(
                "SELECT multiplier FROM walk_profiles WHERE user_key = ?", (user_key,)
            ).fetchone()
            return float(row["multiplier"]) if row else 1.0

    def update_user_walk_multiplier(self, user_key: str, multiplier: float) -> float:
        clamped = round(max(0.65, min(1.75, multiplier)), 3)
        with self._lock, self._connect() as conn:
            conn.execute(
                """
                INSERT INTO walk_profiles (user_key, multiplier) VALUES (?, ?)
                ON CONFLICT(user_key) DO UPDATE SET multiplier = excluded.multiplier
                """,
                (user_key, clamped),
            )
        return clamped

    def get_route_history(self, train_id: str) -> Optional[dict[str, float]]:
        return None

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
        with self._lock, self._connect() as conn:
            conn.execute(
                "INSERT INTO history_samples (train_id, timestamp, payload) VALUES (?, ?, ?)",
                (key, sample["timestamp"], json.dumps(sample)),
            )
            conn.execute(
                """
                DELETE FROM history_samples
                WHERE train_id = ? AND id NOT IN (
                    SELECT id FROM history_samples WHERE train_id = ? ORDER BY id DESC LIMIT 200
                )
                """,
                (key, key),
            )
        return sample

    def get_history_samples(self, train_id: str, limit: int = 100) -> list[dict[str, Any]]:
        key = str(train_id).strip()
        with self._lock, self._connect() as conn:
            rows = conn.execute(
                """
                SELECT payload FROM (
                    SELECT id, payload FROM history_samples WHERE train_id = ? ORDER BY id DESC LIMIT ?
                ) ORDER BY id ASC
                """,
                (key, limit),
            ).fetchall()
            return [json.loads(r["payload"]) for r in rows]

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
        with self._lock, self._connect() as conn:
            conn.execute(
                "INSERT INTO calibration_records (recorded_at, payload) VALUES (?, ?)",
                (rec["recorded_at"], json.dumps(rec)),
            )
        return rec

    def get_calibration_records(self, limit: int = 500) -> list[dict[str, Any]]:
        with self._lock, self._connect() as conn:
            rows = conn.execute(
                """
                SELECT payload FROM (
                    SELECT id, payload FROM calibration_records ORDER BY id DESC LIMIT ?
                ) ORDER BY id ASC
                """,
                (limit,),
            ).fetchall()
            return [json.loads(r["payload"]) for r in rows]
