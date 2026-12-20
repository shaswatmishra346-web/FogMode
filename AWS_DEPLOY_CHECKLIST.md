# AWS Deployment Checklist (AWS Winter Hackathon)

The hackathon requires using **AWS services or AWS open-source tools** to win a prize. With the updated `template.yaml` and `api_handler.py`, **one single `sam deploy`** gives you a live public HTTPS URL serving the **entire Passenger App (`/`)**, **private trip links (`/trip/{token}`)**, **3D Judge Demo (`/advanced?mode=demo`)**, and **every REST API** on real AWS infrastructure.

## AWS Services Used (Deployed by `template.yaml`)
| AWS Service | Role in Fog Mode |
| :--- | :--- |
| **Amazon API Gateway (HTTP API)** | Public HTTPS endpoint (`$default` route serving UI + REST API) |
| **AWS Lambda (Python 3.12)** | `ApiHandlerFunction`, `TripEvaluatorFunction`, `HistoryCollectorFunction`, `AlertDispatcherFunction`, `EscalationStepFunction` |
| **Amazon DynamoDB** | Single-table design (`TRIP#`, `EVAL#`, `ALERT#`, `HISTORY#`, `CALIBRATION#`, `IDEMP#`), GSI1, TTL, paginated queries |
| **Amazon EventBridge** | 1-min evaluator schedule + 5-min history collector schedule + custom `FogModeBus` routing `ConnectionRiskChanged` |
| **AWS Step Functions** | `CriticalEscalationStateMachine` (SMS → Wait 180s → Hindi Voice → Wait 180s → Family Notice) |
| **Amazon SNS** | Real email/SMS connection-risk alerts (`FogModeAlertsTopic`) |
| **Amazon SQS + CloudWatch Alarm** | Dead-letter queue (`AlertDispatcherDLQ`) alerting on any failed notification |
| **Amazon CloudWatch Dashboard + EMF** | Live domain KPIs (`TripsEvaluated`, `AlertsEmitted`, `FalseAlarmsSuppressed`, `DeadlineBypasses`, `StrandedEscalations`) |
| **Amazon Bedrock (optional/default on)** | Hinglish/Hindi alert rewrites protected by deterministic `verify_bedrock_preserves_facts` guardrail |
| **Amazon Polly** | Hindi (`hi-IN`, voice `Aditi`) speech synthesis for last-train CRITICAL escalation |

---

## Step-by-Step Deployment on Windows (~10 minutes)

### 1. Create / Sign in to AWS Free Tier
- Go to https://aws.amazon.com/free/ and sign in (new accounts get up to **$200 in credits**).
- Note: Fog Mode runs well within Free Tier / pennies (~$0.19 per 1,000 trips without SMS).

### 2. Install AWS CLI & SAM CLI
Run these two commands in PowerShell (or download the MSI installers):
```powershell
winget install Amazon.AWSCLI
winget install Amazon.SAM-CLI
```
*(You already have **Docker Desktop** installed — make sure Docker Desktop is open before step 4 so `sam build --use-container` packages Linux wheels for Python 3.12.)*

### 3. Configure AWS Credentials (once)
In AWS Console → IAM → Users → create a user (or use AWS IAM Identity Center / SSO) with deploy permissions, then run:
```powershell
aws configure
```
- Default region: `ap-south-1` (Mumbai — closest to Indian Railways users)
- Output format: `json`

Verify login:
```powershell
aws sts get-caller-identity
```

### 4. Deploy Everything in 1 Click
Double-click **`deploy_aws.bat`** (or run):
```powershell
sam build --use-container
sam deploy --guided
```
Suggested prompts during `sam deploy --guided`:
- Stack Name: `fog-mode-hackathon`
- AWS Region: `ap-south-1`
- Parameter `AlertEmail`: *(your real email address — click the confirmation link AWS sends you!)*
- Parameter `UseBedrockCopy`: `true` *(automatically falls back cleanly if Bedrock model access isn't enabled yet)*
- Parameter `BedrockModelId`: `amazon.nova-lite-v1:0`
- Parameter `BedrockRegion`: `us-east-1` *(or `ap-south-1` if enabled in Mumbai)*
- Confirm changes / allow IAM role creation: `y`

### 5. Copy Your Live Outputs (for Submission + Video)
CloudFormation prints:
- **`PassengerAppUrl`** — live HTTPS app to submit to judges
- **`JudgeDemoUrl`** — live 3D winter-fog demo on AWS
- **`CloudWatchDashboardName`** — open in AWS Console → CloudWatch → Dashboards during your demo video!
- **`CriticalEscalationStateMachineArn`** — open in AWS Console → Step Functions!

---

## AWS Free Tier & Cost Breakdown (Stay Near $0)
| Service | Cost |
| :--- | :--- |
| **AWS Lambda (×5)** | **Free** (1M requests/month Always Free) |
| **Amazon DynamoDB** | **Free** (25 GB storage Always Free) |
| **Amazon API Gateway (HTTP API)** | **Free** (1M calls/month Free Tier / credits) |
| **Amazon EventBridge** | **Free** (scheduled rules & events) |
| **Amazon SQS** | **Free** (1M requests/month Always Free) |
| **AWS Step Functions** | **Free** (4,000 state transitions/month Always Free) |
| **Amazon SNS — Email** | **Free** (1,000 emails/month Always Free) |
| **Amazon SNS — SMS** | **Paid per SMS** (use sandbox/credits for testing; use SNS Email for $0 demos) |
| **Amazon Bedrock / Polly** | Tiny usage cost (covered by **$200** new-account credits; set `UseBedrockCopy=false` for $0) |
| **Open-Meteo Fog Weather** | **100% Free** (no card, no API key) |

**Safety tip:** In AWS Console → **Billing → Budgets**, set a **$1 budget alert**.

---

## Optional: Clean Up After Hackathon
To avoid any future charges:
```powershell
sam delete --stack-name fog-mode-hackathon
```

## Pro Tip for the 3-Minute Demo Video (Judging Criteria)
Show these 4 things on camera:
1. **Idea & Impact (0:00–0:25):** Who it's for (winter-fog Indian Railways passengers transferring between trains) and the one-line hook.
2. **Design & Usability (0:25–1:00):** Open **`PassengerAppUrl`** (clean, bilingual EN/हिन्दी UI).
3. **Working Execution (1:00–2:15):** Click **`Live winter-fog demo →`** (`/advanced?mode=demo`), show stale-feed suppression, Decision Deadline, Stay vs. Switch (IST), and Backup Train / Last-Train Escalation.
4. **Built on AWS Proof (2:15–3:00):** Briefly show your live **execute-api URL**, **CloudWatch Dashboard** (`FalseAlarmsSuppressed` EMF metric), **DynamoDB table items**, and **Step Functions visual graph**!
