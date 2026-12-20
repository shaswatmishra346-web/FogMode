# Fog Mode — 3-Minute Hackathon Pitch Script

## 0:00 – 0:25 | The Hook
> **“Fog Mode tells you not just that your train is late, but how many minutes you have left to decide, and whether to stay, switch or get off here.”**

In North India winter fog, a 10-minute delay on Train 1 is not the real problem. The real problem is **patchy GPS updates** (10–20 minutes stale), **variable platform-change times** (same-platform 3 min vs. foot-overbridge 12+ min for a senior citizen or heavy luggage), and **missing the last station where you could have switched**.

---

## 0:25 – 1:15 | Live Demo Flow (Offline-Safe at `http://localhost:8000`)
1. **Show Live Monitor (Tab 1)**:
   - Point to the **`Simulated feed`** badge (honest labeling — flips to **`Real data`** only when live IRCTC telemetry returns).
   - Click **`+10 min`** then **`Data Goes Stale`**: show the **1,000-sample Monte Carlo** connection probability drop, confidence band widen, and **single-spike stale guard** hold in `WATCH` instead of spamming a false alarm.
   - Click **`+30 min`**: watch the **Decision Deadline Banner** turn red:
     - **Action**: `GET OFF HERE`
     - **Countdown**: *"Decide within 14 min: after Etawah Jn you cannot switch."*
   - Point to **Stay vs. Switch**: side-by-side Plan A (Stay) vs. Plan B (Switch) with success %, expected home arrival, and P90 worst-case arrival.
   - Click **Preview Alert** (English / Hinglish toggle) to show the exact passenger message without needing live Twilio sandbox delivery.

---

## 1:15 – 2:00 | Winning Edge (Tab 2 & Tab 3)
2. **Last-Train Emergency (Tab 2 — Plan B & Stress Lab)**:
   - Switch scenario to **Last Train Risk**. Show the **Expected-Cost Alert Gate** automatically tighten (`cost_missed = 15x` for last train vs. `5x` normal) so the passenger is warned much earlier.
   - Show the **3-Tier CRITICAL Escalation** (SMS → Hindi Voice Call via Amazon Polly/Connect — click **Play Hindi Voice** → Family Contact) and the **IRCTC 3-hour Linked-PNR TDR** refund deadline.
   - Click **"Yes / No"** on **"Did you make it?"** to show personal walking speed learning + real calibration outcome logging.
3. **Proof & Calibration (Tab 3 — Backtest & Proof)**:
   - Show the **Simulated Replay Backtest** (25 winter-fog trips, honestly labeled `Simulated replay`), the **Probability Calibration Curve & Brier Score** (auto-switches from `Simulated` to `Real data` once ≥5 real feedback outcomes are logged), and the **Fog Mode vs. Naive Delay App** benchmark (0 false alarms vs. 5 false/spam alerts + 1 missed platform-swap emergency).

---

## 2:00 – 2:45 | AWS Serverless Architecture & Cost
- **100% Serverless (`template.yaml`, 1-command `sam build && sam deploy`)**:
  - **EventBridge** (1-min evaluator + 5-min real `HISTORY#` delay collector + custom bus)
  - **Lambda (Python 3.12)** + **DynamoDB** single-table (GSI1, TTL, conditional alert idempotency)
  - **AWS Step Functions** (`CriticalEscalationStateMachine`: SMS → Wait 180s → Hindi Polly Voice → Wait 180s → Family Contact)
  - **Amazon Bedrock** for Hinglish/Hindi alert copy with a **deterministic fact-integrity guardrail** (auto-falls back if any train ID or risk % is altered)
  - **CloudWatch Operations Dashboard** reading **real EMF domain metrics** (`FalseAlarmsSuppressed`, `AlertsEmitted`, `DeadlineBypasses`, `StrandedEscalations`) + SQS Dead-Letter Queue alarm
- **Cost**: **~$0.19 per 1,000 trips** (email/push) or **~$0.89 per 1,000 trips** with SMS.

---

## 2:45 – 3:00 | Close
- **656 automated unit, invariant & integration tests passing** (`MOCK_AWS=true python -m unittest discover -s tests -q`), real Open-Meteo fog detection wired straight into risk scoring (zero API key needed), real AWS SNS Email/SMS publish & subscribe API, zero hardcoded secrets, zero SQLite handle leaks, works 100% offline or live on AWS via 1-click `deploy_aws.bat`.
- **“Fog Mode tells you not just that your train is late, but how many minutes you have left to decide, and whether to stay, switch or get off here.”**
