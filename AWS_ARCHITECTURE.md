# AWS_ARCHITECTURE.md — Serverless Design & SAM Blueprint

## 1. High-Level Architecture

Fog Mode uses an event-driven serverless architecture built around the four hackathon services: **Amazon EventBridge**, **AWS Lambda**, **Amazon DynamoDB**, and **Amazon SNS**, fronted by an **API Gateway HTTP API**.

```mermaid
flowchart LR
    UI["Web Frontend (React/Vite)"] --> APIGW["API Gateway (HTTP API)"]
    APIGW --> API["Lambda: api_handler"]
    API <--> DDB["DynamoDB (Trips & Alerts)"]

    EB_SCHED["EventBridge Schedule (rate 1 min)"] --> EVAL["Lambda: trip_evaluator"]
    EVAL <--> DDB
    EVAL --> FEED["Transit Feed / Fog Simulator"]
    EVAL -->|"PutEvents: RiskStateChanged"| EB_BUS["EventBridge Custom Bus (fog-mode-bus)"]

    EB_BUS -->|"Rule: AT_RISK / MISSED / RECOVERY"| DISP["Lambda: alert_dispatcher"]
    DISP --> SNS["Amazon SNS (FogModeAlerts Topic)"]
    DISP --> DDB
    SNS --> USER["Passenger (Email / SMS)"]
```

---

## 2. DynamoDB Schema (Single-Table Design)

Table Name: `FogModeTable` (Billing Mode: `PAY_PER_REQUEST`, TTL attribute: `expires_at`).

| Entity | `PK` | `SK` | Purpose |
| :--- | :--- | :--- | :--- |
| **Trip** | `TRIP#<trip_id>` | `METADATA` | Stores Leg 1, Leg 2, mobility profile, contact, current risk state, `consecutive_watch_ticks`, `last_alert_at`, `last_recommended_train_id` |
| **Evaluation Snapshot** | `TRIP#<trip_id>` | `EVAL#<iso_timestamp>` | Time-series history of risk probability, slack, staleness, and transfer minutes for the UI timeline |
| **Alert Log** | `TRIP#<trip_id>` | `ALERT#<iso_timestamp>` | Audit record of every SNS message sent (type, reason, message ID, recommended backup) |

**Global Secondary Index (`GSI1`):**
- `GSI1PK`: `STATUS#<ACTIVE|COMPLETED>`
- `GSI1SK`: `ARRIVAL#<leg1_scheduled_arrival_iso>`
- **Why:** Allows `trip_evaluator` to query *only* `STATUS#ACTIVE` trips on every 1-minute EventBridge tick without scanning the table.

### Example Trip Item JSON

```json
{
  "PK": "TRIP#trp_9f8a21",
  "SK": "METADATA",
  "GSI1PK": "STATUS#ACTIVE",
  "GSI1SK": "ARRIVAL#2026-12-17T18:22:00Z",
  "trip_id": "trp_9f8a21",
  "status": "ACTIVE",
  "mobility_profile": "standard",
  "demo_scenario": "winter_fog_cascade",
  "demo_tick": 4,
  "leg1": {
    "train_id": "12004",
    "origin": "New Delhi",
    "interchange": "Kanpur Central",
    "scheduled_arrival": "2026-12-17T18:22:00Z",
    "platform": "3"
  },
  "leg2": {
    "train_id": "12420",
    "interchange": "Kanpur Central",
    "destination": "Lucknow Jn",
    "scheduled_departure": "2026-12-17T18:35:00Z",
    "platform": "7"
  },
  "notification": {
    "channel": "email",
    "target": "commuter@example.com"
  },
  "risk_state": "WATCH",
  "miss_probability": 0.48,
  "consecutive_watch_ticks": 2,
  "last_alert_at": null,
  "last_recommended_train_id": "12180",
  "expires_at": 1766500000
}
```

---

## 3. EventBridge Design

1. **Scheduled Polling Rule (`FogModePollerRule`):**
   - Schedule expression: `rate(1 minute)`
   - Target: `trip_evaluator` Lambda
   - Behavior: Queries `GSI1PK = STATUS#ACTIVE`, evaluates each active trip against the transit feed, writes an `EVAL#` snapshot, and updates `METADATA`.
2. **Custom Event Bus (`FogModeEventBus`):**
   - Whenever `trip_evaluator` determines an alertable state change (`AT_RISK`, `MISSED`, `ESCALATION`, or `RECOVERY`), it calls `events.put_events()` with:
     - `Source`: `"fogmode.evaluator"`
     - `DetailType`: `"ConnectionRiskChanged"`
     - `Detail`: JSON payload with `trip_id`, `alert_type`, `previous_state`, `new_state`, `miss_probability`, `expected_slack_min`, `transfer_min`, `staleness_min`, `reason`, `next_services`, and `notification`.
3. **Alert Routing Rule (`FogModeAlertRule`):**
   - Event Pattern: `{"source": ["fogmode.evaluator"], "detail-type": ["ConnectionRiskChanged"]}`
   - Target: `alert_dispatcher` Lambda

---

## 4. Lambda Functions (Python 3.12)

### A. `api_handler` (HTTP API)
Exposes REST endpoints for the frontend:
- `POST /trips` — Create a monitored two-leg trip (optionally auto-subscribes email to SNS topic for demo convenience)
- `GET /trips` — List active & recent trips
- `GET /trips/{trip_id}` — Get full trip metadata, latest risk breakdown, `EVAL#` timeline, and `ALERT#` log
- `POST /trips/{trip_id}/tick` — Manually advance 1 evaluation tick (for live hackathon demos without waiting 60s)
- `POST /trips/{trip_id}/inject` — Override delay, staleness, or platform for interactive judge testing
- `DELETE /trips/{trip_id}` — Mark trip `COMPLETED` / stop monitoring
- `GET /stations` — Return available stations, platform transfer matrices, and sample trains

### B. `trip_evaluator` (EventBridge Schedule)
- Invoked every 1 minute by EventBridge.
- Fetches all `STATUS#ACTIVE` trips from `GSI1`.
- Calls `TransitFeedProvider.get_leg_status()` for Leg 1 & Leg 2.
- Runs `risk_engine.evaluate_trip()` + `recommender.find_next_services()`.
- Persists snapshot + updated trip state to DynamoDB.
- Emits `ConnectionRiskChanged` event to EventBridge if `should_alert == True`.

### C. `alert_dispatcher` (EventBridge Event)
- Triggered by `ConnectionRiskChanged` events.
- Formats a clear, scannable plain-text alert:
  ```text
  [FOG MODE - CONNECTION AT RISK]
  Leg 1 (12004) is running 11 min late (Signal: Patchy, 6m old).
  Transfer at Kanpur Central (Plat 3 -> Plat 7): ~7.5 min.
  Connection miss risk: 82% (Expected slack: -4.5 min).

  NEXT VIABLE SERVICE:
  Train 12180 departing 18:55 from Platform 5 (22 min wait, 96% confidence).
  ```
- Publishes to `FogModeAlertsTopic` via `sns.publish()` with message attributes (`trip_id`, `alert_type`).
- Writes an `ALERT#<timestamp>` record to DynamoDB with the returned SNS `MessageId`.

---

## 5. Amazon SNS Configuration

- **Topic:** `FogModeAlertsTopic` (Standard SNS topic)
- **Subscriptions:**
  - Email subscription (works immediately in AWS Free Tier after clicking AWS confirmation link—ideal for live hackathon demo).
  - Optional SMS subscription (note: AWS SNS SMS sandbox requires verifying destination phone numbers in the AWS Console first).
- **Local Mock Mode:** When `MOCK_AWS=true`, `alert_dispatcher` logs the formatted SNS payload directly to the local `ALERT#` store so the UI displays the exact alert instantaneously without requiring AWS credentials.

---

## 6. AWS SAM (`template.yaml`) Checklist

When generating `template.yaml`, include:
- `Globals.Function`: `Runtime: python3.12`, `Timeout: 15`, `MemorySize: 256`, common `Environment.Variables` (`TABLE_NAME`, `EVENT_BUS_NAME`, `SNS_TOPIC_ARN`, `FEED_PROVIDER=simulator`).
- Least-privilege IAM policies per Lambda:
  - `api_handler`: `DynamoDBCrudPolicy` on `FogModeTable` + `EventBridgePutEventsPolicy` (for manual demo tick) + `SNSCrudPolicy` (optional email subscribe).
  - `trip_evaluator`: `DynamoDBCrudPolicy` on `FogModeTable` + `EventBridgePutEventsPolicy` on `FogModeEventBus`.
  - `alert_dispatcher`: `SNSPublishMessagePolicy` on `FogModeAlertsTopic` + `DynamoDBWritePolicy` on `FogModeTable`.
- CORS enabled on the HTTP API (`AllowOrigins: ['*']`, `AllowMethods: ['*']`, `AllowHeaders: ['*']`) so the Vite frontend connects smoothly.
- `Outputs` exporting `ApiUrl`, `DynamoDBTableName`, `EventBusName`, and `SnsTopicArn`.
