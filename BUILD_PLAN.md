# BUILD_PLAN.md — Step-by-Step Build & Hackathon Demo Plan

Execute these phases in order. Do not skip tests.

## Phase 1: Pure Python Risk & Alert Decision Engine

1. Create `backend/src/common/models.py` with Pydantic models for `Trip`, `TrainLeg`, `TelemetryPacket`, `TransferEstimate`, `RiskAssessment`, `NextServiceOption`, and `AlertRecord`.

2. Create `backend/src/feeds/stations_data.json` with realistic station platform layouts (include at least 2 major interchange hubs with cross-platform, footbridge, and distant-concourse pairs, plus 6–8 scheduled Leg 2 services across a 3-hour window).

3. Implement `backend/src/engine/transfer_time.py` (platform-pair lookup, unknown-platform penalty, mobility multipliers, fog crowding factor).

4. Implement `backend/src/engine/uncertainty.py` (staleness calculation, freshness classification, fog delay drift projection, arrival/departure variance).

5. Implement `backend/src/engine/risk_engine.py` (`math.erf` normal CDF for `P(miss)`, state machine `SAFE/WATCH/AT_RISK/MISSED/COMPLETED`, single-spike debounce, urgency override, 10-min cooldown, escalation & recovery triggers).

6. Implement `backend/src/engine/recommender.py` (next viable Leg 2 service search & ranking).

7. Implement `backend/src/feeds/simulator.py` with all 4 demo scenarios (`winter_fog_cascade`, `patchy_signal_dropout`, `platform_swap_crunch`, `backup_train_escalation`).

8. Write comprehensive unit tests in `backend/tests/` and verify `python -m pytest -v` passes 100%.

## Phase 2: AWS Serverless Backend & Local Mock Server

1. Implement `backend/src/common/db.py` supporting both `boto3` DynamoDB (`FogModeTable` + `GSI1`) and a local JSON/in-memory mock store when `MOCK_AWS=true`.

2. Implement the three Lambda handlers:

   * `backend/src/handlers/api_handler.py`

   * `backend/src/handlers/trip_evaluator.py`

   * `backend/src/handlers/alert_dispatcher.py`

3. Create `backend/local_server.py` (FastAPI) that routes HTTP requests to `api_handler` and triggers `trip_evaluator` + `alert_dispatcher` in-process when `MOCK_AWS=true`, so the entire app works locally in 1 command.

4. Create `template.yaml` and `samconfig.toml` defining `FogModeTable`, `FogModeEventBus`, `FogModeAlertsTopic`, `FogModePollerRule`, `FogModeAlertRule`, HTTP API, and all 3 Lambdas with least-privilege IAM policies.

5. Verify `sam validate --lint` (if SAM CLI is installed) and end-to-end API tests.

## Phase 3: Interactive Frontend Dashboard

1. Scaffold `frontend/` with Vite + React + TypeScript + Tailwind CSS.

2. Build a crisp, winter-fog-themed dark/slate UI (high contrast, clean typography, zero clutter) with:

   * **Trip Setup Panel (`TripForm.tsx`):** Select route/trains, mobility profile (`Fast`, `Standard`, `Accessible`), alert email, and demo scenario.

   * **Live Connection Gauge (`RiskDashboard.tsx`):** Big risk badge (`SAFE` / `WATCH` / `AT_RISK` / `MISSED`), `P(miss)%`, expected slack minutes, and telemetry freshness pill (`LIVE` / `PATCHY` / `STALE`).

   * **Decision Explainer (`TransferBreakdown.tsx`):** Visual breakdown showing *why* the engine decided to alert or hold: Reported Delay + Drift Projection + Platform Transfer Time + Staleness Uncertainty Margin.

   * **Next Service Card (`NextServiceCard.tsx`):** Highlighted backup train with departure time, platform, wait time, and confidence %.

   * **EventBridge & SNS Timeline (`AlertTimeline.tsx`):** Live stream of every 1-minute evaluation tick, state transition, and dispatched SNS alert message.

   * **Judge Demo Controls (`DemoControlPanel.tsx`):** Buttons for "Step +1 Min", "Auto-Play", scenario switcher, and live override sliders (Leg 1 Delay, Signal Staleness, Leg 2 Platform Swap) so judges can stress-test the algorithm interactively.

3. Run `npm run build` to verify zero TypeScript or bundle errors.

## Phase 4: README & Judge Demo Guide

1. Write a clean root `README.md` with:

   * Quickstart (Local Mode in 2 commands + AWS SAM Deploy in 2 commands)

   * Architecture diagram (Mermaid)

   * Explanation of the patchy-data & variable-transfer decision math

   * 2-minute live pitch walkthrough using the 4 built-in scenarios

## Prompt to Kick Off Claude

Once you open this folder in Claude Code (or upload these 4 `.md` files to Claude), send this prompt:

> Read `CLAUDE.md`, `SPEC.md`, `AWS_ARCHITECTURE.md`, and `BUILD_PLAN.md`. Start with Phase 1: build the complete Python risk engine, simulator scenarios, and unit tests, and run `pytest` until all tests pass. Then proceed through Phases 2, 3, and 4 step by step, verifying each phase before moving on.