# Deploying Fog Mode (Always-On Hosting)

Running Fog Mode locally works great while your laptop is open, but for real trips you want alerts to keep running even when your laptop is asleep. Below are the fastest ways to deploy the single-server app.

## Option 1: Render (Fastest, Free / Starter Tier)
1. Push this `fog-mode/` folder to a GitHub repository (ensure `.env` is in `.gitignore`).
2. In [Render](https://render.com), click **New + -> Web Service** and connect your repo.
3. Choose **Runtime: Docker** (uses the included `Dockerfile`).
4. Add environment variables in the Render dashboard (never commit secrets):
   - `MOCK_AWS=true`
   - `USE_SQLITE=true`
   - `IRCTC_API_KEY=...` (optional, for timetable & live lookup)
   - `IRCTC_LIVE_PATH=...` (if discovered via `tools/find_live_endpoint.py`)
   - `RAPIDAPI_KEY=...` (optional live status fallback)
   - `TWILIO_ACCOUNT_SID`, `TWILIO_AUTH_TOKEN`, `TWILIO_FROM` (for real WhatsApp/SMS alerts)
5. Optional: attach a persistent Disk mounted at `/app/data` so SQLite (`fog_mode.db`) survives redeploys.
6. Deploy — Render gives you a live HTTPS URL (`https://your-app.onrender.com`) where passengers can open `/` and receive automatic alerts 24/7.

## Option 2: Railway
1. Connect the GitHub repo in [Railway](https://railway.app) — it auto-detects `Dockerfile`.
2. Add the same environment variables in **Variables** and mount a Volume at `/app/data`.
3. Railway automatically binds `$PORT` and provides an HTTPS domain.

## Option 3: AWS Serverless (SAM)
The existing AWS SAM stack (`template.yaml` with API Gateway, EventBridge, Lambda x3, DynamoDB, SNS) remains intact:
```bash
sam build && sam deploy --guided
```
Set `MOCK_AWS=false` in Lambda environment variables to use DynamoDB + EventBridge + SNS.

## Verifying Live Status Endpoint (irctc.dev)
Before enabling live delays on `irctc.dev`, run locally:
```bash
python tools/find_live_endpoint.py 12004
```
If it prints an `IRCTC_LIVE_PATH=...` line, add that variable to your host's environment. Otherwise Fog Mode will honestly display **TIMETABLE ONLY (no live delay available)**.
