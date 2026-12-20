# CLAUDE.md — Fog Mode (AWS Winter Hackathon)

Read `SPEC.md`, `AWS_ARCHITECTURE.md`, `API_CONTRACT.md`, `UI_DESIGN.md`, `TEST_CASES.md`, and `BUILD_PLAN.md` before writing any code. Build this project cleanly in phases and verify each phase with tests before moving to the next.

## Project Summary

**Fog Mode** is a serverless rail-connection risk monitor built for the **AWS Winter Hackathon**. A passenger enters two legs of a train trip; when the first train runs late, the system monitors both legs and sends a timely heads-up if the connection is at risk, along with the next viable connecting service.

**Core engineering challenge:** Deciding *when* to send an alert when real-time train updates are patchy/stale and platform transfer times vary by station layout, platform pair, and passenger mobility.

**Required AWS Services:**
- **Amazon EventBridge** (1-minute scheduled evaluation trigger + custom event bus for decoupled risk-change events)
- **AWS Lambda** (Python 3.12 functions for API, risk evaluation, and alert dispatch)
- **Amazon DynamoDB** (trip state, alert history, and station transfer metadata)
- **Amazon SNS** (Email and SMS connection-risk alerts)

## Tech Stack & Conventions

- **Backend / Lambdas:** Python 3.12, `boto3`, `pydantic` (v2), `pytest`
- **Infrastructure as Code:** AWS SAM (`template.yaml`) with least-privilege IAM policies
- **Frontend:** React + Vite + TypeScript + Tailwind CSS (single-page dashboard + live hackathon demo simulator following `UI_DESIGN.md`)
- **Local Development Mode:** Must support running 100% locally without AWS credentials (`MOCK_AWS=true` using an in-memory/SQLite store + local FastAPI dev server wrapping the exact same Lambda handler functions) AND deploying cleanly to AWS via `sam build && sam deploy --guided`.

## Target Repository Structure

```text
fog-mode/
├── CLAUDE.md
├── SPEC.md
├── AWS_ARCHITECTURE.md
├── API_CONTRACT.md
├── UI_DESIGN.md
├── TEST_CASES.md
├── BUILD_PLAN.md
├── template.yaml                  # AWS SAM template (EventBridge, Lambda, DynamoDB, SNS, HTTP API)
├── samconfig.toml                 # Default SAM deploy config
├── backend/
│   ├── requirements.txt
│   ├── src/
│   │   ├── common/
│   │   │   ├── models.py          # Pydantic schemas matching API_CONTRACT.md
│   │   │   ├── config.py          # Env vars & thresholds
│   │   │   └── db.py              # DynamoDB repository + local mock repository
│   │   ├── engine/
│   │   │   ├── transfer_time.py   # Station & platform-pair transfer time estimator
│   │   │   ├── uncertainty.py     # Patchy/stale feed uncertainty & delay drift model
│   │   │   ├── risk_engine.py     # P(miss) calculation, state machine, hysteresis & anti-spam
│   │   │   └── recommender.py     # Next viable Leg 2 service finder
│   │   ├── feeds/
│   │   │   ├── base.py            # Abstract TransitFeedProvider
│   │   │   ├── simulator.py       # Deterministic hackathon demo scenarios (fog, stale feed, platform swap)
│   │   │   └── stations_data.json # Seed station layouts, platform transfer matrices, timetables
│   │   └── handlers/
│   │       ├── api_handler.py     # REST endpoints matching API_CONTRACT.md
│   │       ├── trip_evaluator.py  # EventBridge scheduled Lambda (1-min tick)
│   │       └── alert_dispatcher.py# EventBridge RiskStateChanged -> SNS publisher
│   ├── local_server.py            # FastAPI wrapper for local development without AWS
│   └── tests/
│       ├── test_transfer_time.py
│       ├── test_uncertainty.py
│       ├── test_risk_engine.py
│       ├── test_recommender.py
│       └── test_end_to_end_scenarios.py
└── frontend/
    ├── package.json
    ├── vite.config.ts
    └── src/
        ├── App.tsx
        ├── api/client.ts
        ├── components/
        │   ├── TripForm.tsx           # Enter Leg 1, Leg 2, mobility profile, alert channel
        │   ├── RiskDashboard.tsx      # Live connection probability, slack gauge, freshness indicator
        │   ├── TransferBreakdown.tsx  # Visual timeline with uncertainty band + breakdown tiles
        │   ├── NextServiceCard.tsx    # Recommended backup train with confidence & wait time
        │   ├── AlertTimeline.tsx      # Log of EventBridge ticks, state transitions, and SNS alerts
        │   └── DemoControlPanel.tsx   # One-click hackathon scenarios + manual fog/staleness sliders
        └── types.ts
```

## Non-Negotiable Engineering Rules

1. **Keep the decision engine pure and deterministic.** `backend/src/engine/` must have zero AWS SDK imports (`boto3`) and accept `now: datetime` explicitly so every edge case in `TEST_CASES.md` is unit-testable.
2. **Strict schema fidelity.** Every API response, EventBridge detail payload, and SNS message must match `API_CONTRACT.md` verbatim.
3. **Never hardcode AWS account IDs, secrets, or phone numbers.** Read all table names, topic ARNs, and bus names from environment variables injected by `template.yaml`.
4. **Never spam alerts.** All alert suppression, cooldown, and state hysteresis logic must live in `risk_engine.py` and pass every test in `TEST_CASES.md`.
5. **Show the "why" in every alert and UI card.** Always return structured reasoning (predicted arrival, platform transfer minutes, staleness uncertainty penalty, miss probability, and next service) — never an opaque boolean.
6. **Windows 11 friendly scripts.** Use cross-platform Python commands (`python -m pytest`, `npm run dev`) without Unix-only shell assumptions.

## Verification Commands

Run these before declaring any phase complete:

```bash
# Backend unit & scenario tests
cd backend && python -m pytest -v

# Validate AWS SAM template
sam validate --lint

# Frontend typecheck & production build
cd frontend && npm run build
```
