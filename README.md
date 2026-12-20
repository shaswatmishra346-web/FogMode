# Fog Mode — Connecting Train Monitor

> *"We don't just tell you a train is late — we give you a decision: stay, switch, or get off here."*

Fog Mode is a real-time Indian Railways connecting-train monitor and AWS-ready backend that watches two-train connections, accounts for patchy signal updates and variable platform walk times, and sends early plain-language alerts (English & हिन्दी) via Twilio WhatsApp/SMS.

## 1-Click Local Start (No Terminal Needed)
- **Windows**: Double-click **`start.bat`**. It automatically creates `.venv`, installs dependencies, loads `.env`, starts the server on `http://127.0.0.1:8000`, and opens your browser.
- **Mac / Linux**: Run `./start.sh`.

## Main Dashboard Views (`/`)
1. **Dashboard (`/`)**: Clean Light/Dark SaaS dashboard (English & हिन्दी) with real KPI cards, live IST clock, instant **Check Your Connection** form (with auto live-delay fetch & inline timing preview), **Test Live WhatsApp Alert** box, and recent monitored trips.
2. **Live Trip Monitor (`/trip/{token}`)**: Shareable private link with color-coded status hero (*Safe / Be ready / At risk / Likely missed*), circular **Catch Chance %** gauge, **Your Journey Timing Breakdown**, visual **Connection Window** bar, live **Cancelled Today** warning banner, **Stay vs Switch** comparison, automatic real `irctc.dev` **Backup Trains**, collapsible **`Why this decision?`** reasoning card, **`Send to WhatsApp`**, **`Copy summary`**, and browser notifications.
3. **Watch New Trip**: 3-step alert setup wizard (*Your journey → Alerts & traveller → Review and start*) with full 8,600+ stations & 11,000+ trains autocomplete, mobility profiles, and consent.
4. **My Trips**: Searchable, filterable directory of all real user-monitored connections.
5. **Backup Trains Finder**: Real `irctc.dev` onward trains with IST departure/arrival and wait times, plus 1-click `Use as 2nd Train`.
6. **Train Status Check**: Official full-route timetable (`GET /api/v1/trains/{no}`) alongside real **Live Running Feed** (`GET /api/v1/live/{no}`) with station-by-station live delays.
7. **Live Station Board**: Real upcoming arrivals/departures, platform numbers (`PF`), and live delays for any station (`1–6 hr` window), plus **Today's Cancelled & Partially Cancelled Trains** tracker and 1-click `Check`.
8. **Technical / Judge View (`/advanced`)**: Still available directly at `/advanced` for architecture diagnostics (Monte Carlo curves, stress lab, backtest replay, calibration).

## Configuration (`.env`)
Copy `.env.example` to `.env` and fill in your server-side keys (never sent to the browser or committed to git):
- `IRCTC_API_KEY` + `IRCTC_LIVE_PATH=/api/v1/live/{train_no}` (real live running status, full routes, station board, cancelled trains, backups, and search via `irctc.dev`)
- `RAPIDAPI_KEY` (optional live running status fallback)
- `TWILIO_ACCOUNT_SID`, `TWILIO_AUTH_TOKEN`, `TWILIO_FROM`, `TWILIO_CONTENT_SID` (real WhatsApp/SMS alerts)
- `SMTP_HOST`, `SMTP_PORT`, `SMTP_USER`, `SMTP_PASS`, `SMTP_FROM` (optional real email alerts)

## Running Tests (68/68 Passing)
```bash
cd backend
MOCK_AWS=true python -m unittest discover -s tests
```

## AWS Architecture Highlights (`template.yaml`)
- **Serverless Core**: API Gateway HTTP API (`GET /health`, `PATCH /trips/{trip_id}`), **EventBridge** (1-min evaluator + 5-min history collector + custom bus), **Lambda ×5** (Python 3.12), **DynamoDB** single-table (`GSI1`, TTL, conditional alert idempotency), **SNS**, SQS DLQ + Alarm, and Step Functions (`CriticalEscalationStateMachine`).
- **Hard Part Engineering**: Staleness-widened uncertainty bands (`LIVE / PATCHY / STALE`), anti-spam hysteresis, cooldown, 2-tick recovery, and variable platform-pair + mobility transfer estimation.
- **Responsible GenAI (Amazon Bedrock Guardrails)**: Hinglish/Hindi alert rewrites are verified by deterministic fact-integrity checking (`verify_bedrock_preserves_facts`).
- **CloudWatch EMF Observability**: Emits `TripsEvaluated`, `AlertsEmitted`, `FalseAlarmsSuppressed`, `DeadlineBypasses`, and `StrandedEscalations`.

## Always-On Deployment
See **`DEPLOY.md`**, **`Dockerfile`**, **`render.yaml`**, and **`template.yaml`** for deploying to Render, Railway, or AWS SAM.
