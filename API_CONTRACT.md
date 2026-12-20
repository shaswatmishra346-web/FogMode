# API_CONTRACT.md — Exact REST, EventBridge & SNS Schemas

Both `backend/src/handlers/api_handler.py` (AWS Lambda + HTTP API) and `frontend/src/api/client.ts` MUST strictly follow these exact JSON contracts so there are zero integration mismatches.

All timestamps are ISO-8601 UTC strings (e.g., `"2026-12-17T18:22:00Z"`).

## 1. REST Endpoints

### `GET /stations`
Returns supported interchange hubs, platform transfer matrices, and selectable sample journeys for the UI dropdowns.

**Response `200 OK`:**
```json
{
  "stations": [
    {
      "code": "CNB",
      "name": "Kanpur Central",
      "platforms": ["1", "2", "3", "4", "5", "6", "7", "8", "9"],
      "default_unknown_platform_min": 6.5,
      "sample_journeys": [
        {
          "label": "New Delhi -> Kanpur Central -> Lucknow Jn (Winter Express)",
          "leg1": {
            "train_id": "12004",
            "train_name": "Lucknow Swarna Shatabdi",
            "origin": "New Delhi (NDLS)",
            "interchange": "Kanpur Central (CNB)",
            "scheduled_arrival": "2026-12-17T18:22:00Z",
            "platform": "3"
          },
          "leg2": {
            "train_id": "12420",
            "train_name": "Gomti Express",
            "interchange": "Kanpur Central (CNB)",
            "destination": "Lucknow Jn (LKO)",
            "scheduled_departure": "2026-12-17T18:35:00Z",
            "platform": "7"
          }
        }
      ]
    }
  ],
  "scenarios": [
    {
      "id": "winter_fog_cascade",
      "name": "Winter Fog Cascade",
      "summary": "Leg 1 delay climbs as fog thickens and telemetry turns patchy; triggers timely AT_RISK alert with backup train."
    },
    {
      "id": "patchy_signal_dropout",
      "name": "Patchy Signal Dropout (Anti-Spam)",
      "summary": "Feed drops for 12 min far from interchange; system holds in WATCH without false alarm, then clears when fresh GPS arrives."
    },
    {
      "id": "platform_swap_crunch",
      "name": "Last-Minute Platform Swap",
      "summary": "Moderate 5 min delay combined with sudden platform reassignment (Plat 2 -> Plat 9) triggers immediate AT_RISK alert."
    },
    {
      "id": "backup_train_escalation",
      "name": "Backup Train Escalation",
      "summary": "After initial alert, the recommended backup train also gets delayed; engine bypasses cooldown to escalate."
    }
  ]
}
```

### `POST /trips`
Creates a monitored two-leg trip and runs the initial (`tick = 0`) evaluation immediately.

**Request Body:**
```json
{
  "leg1": {
    "train_id": "12004",
    "origin": "New Delhi (NDLS)",
    "interchange": "CNB",
    "scheduled_arrival": "2026-12-17T18:22:00Z",
    "platform": "3"
  },
  "leg2": {
    "train_id": "12420",
    "interchange": "CNB",
    "destination": "Lucknow Jn (LKO)",
    "scheduled_departure": "2026-12-17T18:35:00Z",
    "platform": "7"
  },
  "mobility_profile": "standard",
  "demo_scenario": "winter_fog_cascade",
  "notification": {
    "channel": "email",
    "target": "commuter@example.com"
  }
}
```

**Response `201 Created`:** Returns the full `TripDetail` object (same schema as `GET /trips/{trip_id}`).

### `GET /trips`
Lists active and recently completed trips.

**Response `200 OK`:**
```json
{
  "trips": [
    {
      "trip_id": "trp_9f8a21",
      "status": "ACTIVE",
      "risk_state": "WATCH",
      "miss_probability": 0.48,
      "leg1_train_id": "12004",
      "leg2_train_id": "12420",
      "interchange": "CNB",
      "demo_scenario": "winter_fog_cascade",
      "demo_tick": 3,
      "updated_at": "2026-12-17T17:50:00Z"
    }
  ]
}
```

### `GET /trips/{trip_id}`
Returns full trip metadata, latest risk breakdown, evaluation timeline, and alert log.

**Response `200 OK` (`TripDetail`):**
```json
{
  "trip": {
    "trip_id": "trp_9f8a21",
    "status": "ACTIVE",
    "mobility_profile": "standard",
    "demo_scenario": "winter_fog_cascade",
    "demo_tick": 4,
    "leg1": {
      "train_id": "12004",
      "origin": "New Delhi (NDLS)",
      "interchange": "CNB",
      "scheduled_arrival": "2026-12-17T18:22:00Z",
      "platform": "3"
    },
    "leg2": {
      "train_id": "12420",
      "interchange": "CNB",
      "destination": "Lucknow Jn (LKO)",
      "scheduled_departure": "2026-12-17T18:35:00Z",
      "platform": "7"
    },
    "notification": {
      "channel": "email",
      "target": "commuter@example.com"
    }
  },
  "latest_assessment": {
    "evaluated_at": "2026-12-17T17:54:00Z",
    "tick": 4,
    "risk_state": "AT_RISK",
    "miss_probability": 0.82,
    "expected_slack_min": -4.5,
    "total_sigma_min": 4.9,
    "should_alert": true,
    "alert_type": "AT_RISK",
    "suppression_reason": null,
    "explanation": "Leg 1 is 11 min late with patchy telemetry (6 min old, +1.5 min drift). Platform 3 to 7 transfer takes ~7.5 min, leaving -4.5 min slack.",
    "telemetry": {
      "leg1_reported_delay_min": 11.0,
      "leg1_projected_delay_min": 12.5,
      "leg1_staleness_min": 6.0,
      "leg1_freshness": "PATCHY",
      "leg1_source_confidence": "MEDIUM",
      "leg1_sigma_min": 3.8,
      "leg2_reported_delay_min": 0.0,
      "leg2_platform": "7",
      "leg2_sigma_min": 1.0,
      "visibility": "FOG"
    },
    "transfer": {
      "from_platform": "3",
      "to_platform": "7",
      "base_min": 6.0,
      "mobility_multiplier": 1.0,
      "fog_crowding_min": 1.5,
      "unknown_platform_penalty_min": 0.0,
      "total_mu_min": 7.5,
      "sigma_min": 1.0
    },
    "next_services": [
      {
        "train_id": "12180",
        "train_name": "Agra-Lucknow Intercity",
        "departure_time": "2026-12-17T18:55:00Z",
        "arrival_time": "2026-12-17T20:20:00Z",
        "platform": "5",
        "wait_minutes": 20,
        "confidence_pct": 96
      }
    ]
  },
  "evaluations": [],
  "alerts": [
    {
      "alert_id": "alt_001",
      "sent_at": "2026-12-17T17:54:01Z",
      "alert_type": "AT_RISK",
      "channel": "email",
      "target": "commuter@example.com",
      "sns_message_id": "mock-sns-001",
      "subject": "[Fog Mode] Connection at risk at Kanpur Central",
      "body": "..."
    }
  ]
}
```

### `POST /trips/{trip_id}/tick`
Advances the trip's evaluation by 1 minute (simulating an EventBridge 1-minute scheduled tick), persists the evaluation snapshot, and fires `ConnectionRiskChanged` -> `alert_dispatcher` if `should_alert == true`.

**Request Body (optional):** `{"steps": 1}` (default `1`, max `5`).
**Response `200 OK`:** Updated `TripDetail`.

### `POST /trips/{trip_id}/inject`
Lets judges manually inject edge-case conditions on top of the active trip and immediately re-evaluate.

**Request Body (all fields optional):**
```json
{
  "leg1_delay_min": 14,
  "leg1_staleness_min": 12,
  "leg1_platform": "3",
  "leg2_platform": "9",
  "leg2_delay_min": 0,
  "visibility": "FOG",
  "mobility_profile": "accessible"
}
```
**Response `200 OK`:** Updated `TripDetail`.

### `DELETE /trips/{trip_id}`
Marks trip `status = "COMPLETED"` so the EventBridge poller stops evaluating it.
**Response `200 OK`:** `{"trip_id": "trp_9f8a21", "status": "COMPLETED"}`

---

## 2. EventBridge Event Schema (`ConnectionRiskChanged`)

Published to custom bus `FogModeEventBus`:

```json
{
  "Source": "fogmode.evaluator",
  "DetailType": "ConnectionRiskChanged",
  "EventBusName": "FogModeEventBus",
  "Detail": {
    "trip_id": "trp_9f8a21",
    "alert_type": "AT_RISK",
    "previous_state": "WATCH",
    "new_state": "AT_RISK",
    "evaluated_at": "2026-12-17T17:54:00Z",
    "miss_probability": 0.82,
    "expected_slack_min": -4.5,
    "transfer_min": 7.5,
    "staleness_min": 6.0,
    "freshness": "PATCHY",
    "explanation": "Leg 1 is 11 min late with patchy telemetry (6 min old, +1.5 min drift). Platform 3 to 7 transfer takes ~7.5 min, leaving -4.5 min slack.",
    "leg1": {"train_id": "12004", "interchange": "Kanpur Central (CNB)", "platform": "3"},
    "leg2": {"train_id": "12420", "destination": "Lucknow Jn (LKO)", "platform": "7"},
    "next_services": [
      {
        "train_id": "12180",
        "train_name": "Agra-Lucknow Intercity",
        "departure_time": "2026-12-17T18:55:00Z",
        "platform": "5",
        "wait_minutes": 20,
        "confidence_pct": 96
      }
    ],
    "notification": {"channel": "email", "target": "commuter@example.com"}
  }
}
```

Valid `alert_type` values: `"AT_RISK"`, `"MISSED"`, `"ESCALATION"`, `"RECOVERY"`.

---

## 3. SNS Alert Templates

### `AT_RISK` / `MISSED`
- **Subject:** `[Fog Mode] Connection {alert_type}: {leg1.train_id} -> {leg2.train_id}`
- **Body:**
  ```text
  FOG MODE ALERT ({alert_type})
  Route: {leg1.train_id} -> {leg2.train_id} at {leg1.interchange}
  Miss Probability: {miss_probability_pct}% | Expected Slack: {expected_slack_min:+.1f} min
  Transfer: Plat {from_platform} -> Plat {to_platform} (~{transfer_min:.1f} min)
  Signal Status: {freshness} (last update {staleness_min:.0f} min ago)

  Why: {explanation}

  NEXT VIABLE SERVICE:
  - Train {next.train_id} ({next.train_name}) at {next.departure_time_local}, Platform {next.platform} ({next.wait_minutes} min wait, {next.confidence_pct}% confidence)
  ```

### `RECOVERY`
- **Subject:** `[Fog Mode] All Clear: Your connection is back on track`
- **Body:**
  ```text
  FOG MODE UPDATE (ALL CLEAR)
  Your connection {leg1.train_id} -> {leg2.train_id} at {leg1.interchange} is back to SAFE ({miss_probability_pct}% miss risk, {expected_slack_min:+.1f} min slack).
  ```
