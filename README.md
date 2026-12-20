<div align="center">

<img src="assets/logo.png" alt="Fog Mode Logo" width="132" />

# Fog Mode

### Real-Time Connecting-Train Rescue Engine for Indian Railways

> *"We don't just tell you a train is late — we give you a decision: **stay**, **switch**, or **get off here**."*

[![Python 3.12](https://img.shields.io/badge/Python-3.12-3776AB?logo=python&logoColor=white)](https://www.python.org/)
[![FastAPI](https://img.shields.io/badge/FastAPI-Backend-009688?logo=fastapi&logoColor=white)](https://fastapi.tiangolo.com/)
[![AWS Serverless](https://img.shields.io/badge/AWS-SAM%20%7C%20Lambda%20%7C%20DynamoDB-FF9900?logo=amazonaws&logoColor=white)](template.yaml)
[![Tests](https://img.shields.io/badge/Tests-656%2F656%20Passing-2EA44F)](#running-tests)
[![Languages](https://img.shields.io/badge/UI%20%26%20Alerts-English%20%7C%20%E0%A4%B9%E0%A4%BF%E0%A4%A8%E0%A5%8D%E0%A4%A6%E0%A5%80-6C63FF)](#features)

[Quick Start](#quick-start) · [Architecture](#architecture) · [Edge-Case Hardening](#edge-case--real-world-hardening) · [API Reference](#api-reference) · [Deployment](#deployment)

</div>

---

## Why Fog Mode?

During North India's winter fog season, knowing *"Train 19166 is 42 minutes late"* is not enough for a passenger holding a connecting ticket. Missing a connection means getting stranded overnight, losing money, or scrambling across unfamiliar platforms.

**Fog Mode** continuously evaluates **two-train connections** using live rail telemetry, patchy-signal uncertainty modeling, variable platform walking times, and 1,000-sample Monte Carlo simulations — then sends **early, plain-language alerts** in **English and हिन्दी** via WhatsApp, SMS, Email, or Browser Push *before* the point of no return passes.

---

## Table of Contents

- [Features](#features)
- [Architecture](#architecture)
- [Edge-Case & Real-World Hardening](#edge-case--real-world-hardening)
- [Quick Start](#quick-start)
- [Configuration](#configuration)
- [API Reference](#api-reference)
- [Project Structure](#project-structure)
- [Running Tests](#running-tests)
- [Deployment](#deployment)
- [Security](#security)
- [Documentation](#documentation)

---

## Features

| View / Module | Description |
| :--- | :--- |
| **Dashboard (`/`)** | Light/Dark SaaS UI (English & हिन्दी) with KPI cards, live IST clock, instant **Check Your Connection** form (auto live-delay fetch & inline timing preview), **Test Live WhatsApp Alert**, and recent monitored trips. |
| **Live Trip Monitor (`/trip/{token}`)** | Shareable private trip link with risk status hero (*Safe / Watch / At Risk / Missed*), circular **Catch Chance %** gauge, exact **IST date + time** breakdown, visual **Connection Window** bar, **Stay vs Switch** comparison, automatic backup trains, collapsible **`Why this decision?`** decision trace, and live **Refresh** re-evaluation (`POST /api/trips/{token}/tick`). |
| **Watch New Trip Wizard** | 3-step alert setup (*Your journey → Alerts & traveller → Review & start*) with 8,600+ stations & 11,000+ trains autocomplete, explicit multi-day selectors, and mobility profiles (`fast`, `standard`, `luggage`, `senior`, `accessible`, `wheelchair`). |
| **My Trips** | Searchable, filterable directory of monitored connections. |
| **Backup Trains Finder** | Real onward trains with IST departure/arrival, midnight rollover support, wait times, and 1-click *Use as 2nd Train*. |
| **Train Status Check** | Full-route static timetable paired with real live running status and station-by-station delays. |
| **Live Station Board** | Upcoming arrivals/departures, platform numbers, live delays (`1–6 hr` window), and **Cancelled / Partially Cancelled Trains** tracker. |
| **Technical / Judge View (`/advanced`)** | Architecture diagnostics including Monte Carlo slack histograms, stress lab, historical backtest replay, and calibration metrics. |

---

## Architecture

Fog Mode runs identically in two modes: a **single-server local FastAPI + SQLite app** for instant demos and an **event-driven AWS Serverless stack** (`template.yaml`).

```mermaid
flowchart LR
    U["Passenger / Browser UI<br/>(EN & HI)"] --> API["FastAPI / API Gateway<br/>HTTP API"]
    API --> TE["Trip Evaluator<br/>(Lambda / Scheduler)"]

    subgraph Core["Pure Risk & Decision Engine"]
        UNC["Uncertainty Model<br/>(LIVE / PATCHY / STALE)"]
        XFER["Transfer Estimator<br/>(Platform + Mobility + IST Peak)"]
        MC["Monte Carlo Simulator<br/>(1,000 samples)"]
        PB["Plan B & Decision<br/>Deadline Engine"]
        RE["State Machine &<br/>Expected-Cost Gate"]
    end

    TE --> Core
    TE --> FEEDS["Live Rail Feeds<br/>(irctc.dev / RapidAPI / Open-Meteo Fog)"]
    TE --> DB["SQLite / DynamoDB<br/>(Single-Table + Idempotency)"]
    Core -->|"Risk Changed / Escalation"| EB["EventBridge / Dispatcher"]
    EB --> NOTIF["WhatsApp · SMS · Email<br/>Web Push (Twilio / SNS / SMTP)"]
    EB --> SFN["Step Functions<br/>(Stranded Escalation)"]
```

### Core Engineering Highlights
- **Real-Time Fog Detection (Zero API Key)**: Uses Open-Meteo IMD-aligned visibility thresholds (`<200m` Very Dense Fog → `>2000m` Clear) directly inside `LiveRailFeedProvider` and `risk_engine`, automatically applying `+1.5m` platform fog penalty and higher delay drift velocity (`0.10–0.30 min/min`) when live fog is detected at the interchange.
- **Single Source of Truth Probability**: 1,000-sample Monte Carlo simulation combining reported delay, staleness-widened uncertainty (`σ`), delay velocity trend, and variable transfer time.
- **Anti-Spam Hysteresis & Cooldown**: Single-spike stale debounce, alert cooldowns, 2-tick recovery confirmation (`All Clear`), and idempotent alert keys to prevent duplicate notifications.
- **Expected-Cost Alert Gate**: Raises alerts earlier on last-train-of-day connections (`P(miss) × C_miss > (1 - P(miss)) × C_false`).
- **Point-of-No-Return Bypass**: Immediately bypasses cooldown when the early-alight Plan B decision deadline will pass before the next evaluation tick.
- **Responsible GenAI Guardrails**: Optional Hinglish/Hindi alert rewrites are verified by deterministic fact-integrity checking (`verify_bedrock_preserves_facts`).
- **CloudWatch EMF Observability**: Emits `TripsEvaluated`, `AlertsEmitted`, `FalseAlarmsSuppressed`, `DeadlineBypasses`, and `StrandedEscalations`.

---

## Edge-Case & Real-World Hardening

Every critical failure mode a passenger or reviewer can hit is explicitly handled and covered by automated tests:

- **Overnight & Multi-Day Connections (`Day +1 / +2`)**: Explicit arrival/departure day selectors replace naive `+24h` wraparound. A train arriving *tomorrow* (`20 Dec 17:08 IST`) paired with a connection departing *today* (`19 Dec 10:45 IST` or `22:45 IST`) is immediately flagged **`IMPOSSIBLE CONNECTION → MISSED (0%, RED)`** regardless of telemetry freshness (`LIVE` or `STALE`).
- **Live En-Route Past-Arrival Guard**: If live telemetry shows Leg 1 is still en-route past its saved scheduled arrival time (e.g., still near origin at `22:05 IST` when saved arrival says `17:08 IST` today), the engine detects that the real arrival is **tomorrow (`+1 day`)** instead of falsely reporting `100% SAFE`.
- **Exact IST Dates Everywhere**: Arrival, departure, and timeline headers always display **time + IST date** (`17:08 IST (20 Dec)` vs `22:45 IST (19 Dec)`), along with `Scheduled arrival passed` / `Already departed` indicators.
- **IST Peak-Hour Detection**: Transfer crowding calculates peak hours in **IST (`UTC+05:30`)**, not UTC.
- **Platform Normalization**: `"PF 03"`, `"Platform 3"`, `"03"`, and `"3"` normalize identically so same-platform transfers never incur unnecessary walk, luggage, or lift-outage penalties.
- **Route & Schedule Validation**: Detects and warns on **non-daily trains** not running on the chosen date (`runs_on_date: false`), **off-route interchange stations** (`to_station_matched: false`), **duplicate train numbers** (`Leg 1 == Leg 2`), **same interchange & destination**, **0-minute gaps**, and **24h+ layovers**.
- **Midnight-Crossing Backup Search**: Searches next-day schedules after `16:00 IST` and deduplicates candidates so post-midnight backups are never missed.
- **Timezone & Numeric Safety**: Normalizes naive vs UTC-aware datetimes cleanly; supports extreme winter fog delays up to **12 hours (720 min)** and negative early-running delays without `NaN`/`Inf` or out-of-bounds probabilities.

---

## Quick Start

### 1-Click Local Start
- **Windows**: Double-click **`start.bat`**
- **macOS / Linux**:
  ```bash
  chmod +x start.sh && ./start.sh
  ```

The startup script creates `.venv`, installs dependencies, loads `.env` if present, starts the server at **`http://127.0.0.1:8000`**, and opens your browser.

### Manual Setup
```bash
git clone https://github.com/shaswatmishra346-web/FogMode.git
cd FogMode

# Copy environment template
cp .env.example .env

# Create virtual environment and install dependencies
python -m venv .venv
source .venv/bin/activate        # Windows: .venv\Scripts\activate
pip install -r backend/requirements.txt

# Start FastAPI server
python -m uvicorn local_server:app --app-dir backend --host 127.0.0.1 --port 8000 --reload
```

---

## Configuration

Copy `.env.example` to `.env` and add only the providers you want to enable. All secrets remain server-side and are never sent to the browser or committed to git.

| Variable | Purpose | Required |
| :--- | :--- | :---: |
| `PORT` | Local HTTP port (default `8000`) | No |
| `MOCK_AWS` | Run locally without AWS credentials (`true` / `false`) | No |
| `USE_SQLITE` | Persist trips locally in SQLite (`true` / `false`) | No |
| `IRCTC_API_KEY` | Enables live running status, routes, station board, cancelled trains & backups via `irctc.dev` | Optional |
| `IRCTC_LIVE_PATH` | Configurable live endpoint path (e.g. `/api/v1/live/{train_no}`) | Optional |
| `RAPIDAPI_KEY` / `RAPIDAPI_HOST` | Fallback live train status provider | Optional |
| `TWILIO_ACCOUNT_SID` / `TWILIO_AUTH_TOKEN` / `TWILIO_FROM` | Real WhatsApp & SMS alerting | Optional |
| `SMTP_HOST` / `SMTP_PORT` / `SMTP_USER` / `SMTP_PASS` / `SMTP_FROM` | Real email alerts (e.g. Gmail App Password) | Optional |

---

## API Reference

| Method | Endpoint | Description |
| :--- | :--- | :--- |
| `GET` | `/health` | Service health check |
| `POST` | `/api/trips` | Create and evaluate a new connecting-train trip |
| `GET` | `/api/trips` | List monitored trips |
| `GET` | `/api/trips/{trip_id}` | Fetch trip state, latest risk assessment, evaluations & alerts |
| `PATCH` | `/api/trips/{trip_id}` | Update timings, platforms, mobility, or alert preferences |
| `POST` | `/api/trips/{trip_id}/tick` | Re-evaluate trip immediately with latest telemetry |
| `POST` | `/api/trips/{trip_id}/telemetry` | Push single or multi-source live rail telemetry |
| `DELETE` | `/api/trips/{trip_id}` | Delete a trip |
| `GET` | `/api/trains/{train_no}/schedule` | Fetch timetable with day offsets, `runs_on_date` & route-match flags |
| `GET` | `/api/backups` | Find viable onward backup trains (midnight-rollover aware) |
| `GET` | `/api/irctc/live/{train_no}` | Live running status proxy with caching |
| `GET` | `/api/metrics` | False-alarms-suppressed and alert metrics |

Full contract: [`API_CONTRACT.md`](API_CONTRACT.md)

---

## Project Structure

```text
FogMode/
├── backend/
│   ├── local_server.py            # FastAPI server, static UI & REST API
│   ├── requirements.txt           # Backend dependencies
│   ├── static/
│   │   ├── index.html             # Passenger dashboard, wizard & live monitor (EN/HI)
│   │   └── advanced.html          # Technical / judge diagnostics view
│   ├── src/
│   │   ├── common/                # Config, Pydantic models, security, SQLite/DynamoDB repo
│   │   ├── engine/                # Risk engine, Monte Carlo, transfer time, uncertainty, Plan B, recommender
│   │   ├── feeds/                 # Live rail provider, timetable service, weather & simulator
│   │   └── handlers/              # API handler, trip evaluator, alert dispatcher, scheduler, escalation
│   └── tests/                     # 84 unit, E2E, upgrade & judge edge-case tests
├── tools/                         # Helper CLI scripts (live endpoint discovery)
├── .env.example                   # Safe environment variable template
├── .gitignore                     # Blocks .env, .venv, local DBs & secrets
├── Dockerfile                     # Container build
├── render.yaml                    # Render deployment blueprint
├── template.yaml                  # AWS SAM serverless stack
├── start.bat / start.sh           # 1-click local launchers
└── README.md
```

---

## Running Tests

Run the full test suite (no external API keys or AWS account required):

```bash
# Windows (PowerShell)
$env:PYTHONPATH="backend\src;backend"
.venv\Scripts\python.exe -m unittest discover -s backend\tests

# macOS / Linux
PYTHONPATH=backend/src:backend python -m unittest discover -s backend/tests
```

Latest result:
```text
Ran 656 tests in 7.0s
OK
```

Includes dedicated regression & stress suites:
- `test_edge_cases.py` — overnight impossible connections, naive/aware datetimes, platform normalization, IST peak hours, midnight-crossing backups
- `test_judge_edge_cases.py` — live en-route past-arrival guard, 6-hour fog delay, early-running trains, mutual fog delay, zero-minute gap, off-route stations, non-daily trains, probability/CI invariant sweeps
- `test_weather_fog_integration.py` — IMD-aligned Open-Meteo fog classification, live visibility → transfer penalty & drift velocity integration, offline fallback, Lambda + FastAPI `/api/weather/fog` parity
- `test_live_status_glitch_fixes.py` — `startDay=0→1→2` fallback, HTTP 200 error-envelope rejection, retry on transient timeouts, 10-min train-detail cache
- `test_hackathon_winning_fixes.py` — station-code resolution, Plan B routing, wheelchair/senior FOB outage penalties, Monte Carlo drift fix, Bedrock fact-integrity guardrail, CloudWatch EMF payload, AWS Lambda UI/API parity
- `test_exhaustive_fog_and_transfer.py` — 160+ fog classification, visibility format, station code, platform normalization, mobility/coach/peak-hour transfer grids & monotonicity invariants
- `test_exhaustive_timetable_and_live.py` — 130+ weekday/format running-day checks, IST/UTC year-rollover round-trips, noisy delay parsing, URL builders, midnight-halt tracking
- `test_exhaustive_engine_and_alerts.py` — 125+ risk engine sweep invariants, cost gate, delay trend, adaptive polling, Plan B & deadline matrix, Bedrock guardrail, EN/HI alerts & calibration
- `test_exhaustive_security_storage_api.py` — 90+ phone/email validation, masking, rate-limiter pruning, sensor fusion, SQLite caps & full AWS Lambda REST/UI lifecycle
- `test_aws_sns_integration.py` — AWS SNS topic email publish, direct SMS publish, `subscribe_to_sns_topic` (pending/confirmed/mock), error handling, and `/health` `sns_configured` flag

---

## Deployment

Deployment guides and infrastructure templates are included:
- **Render / Railway**: See [`DEPLOY.md`](DEPLOY.md) and [`render.yaml`](render.yaml)
- **Docker**: Build and run with [`Dockerfile`](Dockerfile)
- **AWS Serverless (SAM)**: Deploy API Gateway, EventBridge, 5× Lambdas, DynamoDB, SNS (Email/SMS publish + `POST /api/alerts/sns/subscribe`), SQS DLQ, CloudWatch EMF Dashboard, Bedrock (fact-integrity guardrail), Polly, and Step Functions via [`template.yaml`](template.yaml). Runs cleanly inside AWS Free Tier / **$200** new-account credits (see [`AWS_DEPLOY_CHECKLIST.md`](AWS_DEPLOY_CHECKLIST.md) for the full cost breakdown, $1 budget alert tip, and `sam delete` cleanup).

---

## Security

- **Zero Secrets in Git**: `.env`, `.env.*`, `*.pem`, `*.key`, `secrets.json`, `.venv/`, and local SQLite databases (`*.db`, `backend/data/`) are excluded via [`.gitignore`](.gitignore).
- **Contact Masking & Rate Limiting**: Phone numbers/emails are masked in logs/responses and endpoints apply built-in rate limiting (`backend/src/common/security.py`).
- **Private Trip Links**: Each trip generates a unique access token for `/trip/{token}`.

---

## Documentation

| Document | Contents |
| :--- | :--- |
| [`SPEC.md`](SPEC.md) | Product specification & requirements |
| [`API_CONTRACT.md`](API_CONTRACT.md) | REST API schema & contract |
| [`AWS_ARCHITECTURE.md`](AWS_ARCHITECTURE.md) | Serverless AWS design & scaling notes |
| [`DEPLOY.md`](DEPLOY.md) | Step-by-step cloud deployment guide |
| [`TEST_CASES.md`](TEST_CASES.md) | Scenario matrix & verification cases |
| [`AWS_DEPLOY_CHECKLIST.md`](AWS_DEPLOY_CHECKLIST.md) | 1-click Windows AWS SAM deployment & demo video checklist |
| [`UI_DESIGN.md`](UI_DESIGN.md) | Passenger UI/UX design guide |

---

## AI Tools Used (Hackathon Disclosure)

Per the hackathon rules, the following AI coding tools were used during development:
- **Claude** (planning, scaffolding, and documentation)
- **Antigravity (Google DeepMind)** (codebase audit, bug fixing, Open-Meteo fog risk integration, AWS Lambda/SAM hardening, Bedrock guardrail, CloudWatch EMF observability, and automated test expansion)

All architecture decisions, real-world testing, and final submission verification were performed by the author.

---

## Third-Party Libraries, APIs & Credits

- **Python packages (open-source)**: [FastAPI](https://fastapi.tiangolo.com/) (MIT), [Uvicorn](https://www.uvicorn.org/) (BSD-3-Clause), [Pydantic](https://docs.pydantic.dev/) (MIT), [Boto3](https://aws.amazon.com/sdk-for-python/) (Apache-2.0), [httpx](https://www.python-httpx.org/) (BSD-3-Clause)
- **Live weather & fog visibility**: [Open-Meteo Weather & Geocoding API](https://open-meteo.com/) (free, no API key required; data licensed under CC BY 4.0)
- **Frontend assets (Judge View `/advanced` & typography)**: [Three.js](https://threejs.org/) r128 (MIT), [Tailwind CSS](https://tailwindcss.com/) (MIT), Google Fonts (`Noto Sans`, `Noto Sans Devanagari`, `Inter`, `JetBrains Mono` — SIL Open Font License 1.1)
- **Optional user-configured APIs**: `irctc.dev` / RapidAPI (timetable & live train running status), Twilio / SMTP (real WhatsApp/SMS/email alerts)
- **AWS Serverless services**: API Gateway HTTP API, AWS Lambda, Amazon DynamoDB, Amazon EventBridge, AWS Step Functions, Amazon SNS, Amazon SQS, Amazon CloudWatch, Amazon Bedrock, and Amazon Polly (via AWS SAM `template.yaml`)
