# TEST_CASES.md — Acceptance Tests for "The Hard Part"

Every case below MUST be implemented in `backend/tests/` and pass under `python -m pytest -v`. These tests prove to hackathon judges that Fog Mode genuinely solves patchy telemetry and variable platform transfers instead of using naive `delay > buffer` logic.

## 1. Transfer Time Tests (`test_transfer_time.py`)

| ID | Scenario | Inputs | Expected Behavior | 
| ----- | ----- | ----- | ----- | 
| `T1` | Same-platform cross-transfer | `Plat 3 -> Plat 3`, `standard`, `CLEAR` | `total_mu_min <= 2.0`, `sigma_min == 1.0` | 
| `T2` | Distant concourse + fog + accessible | `Plat 2 -> Plat 9`, `accessible`, `FOG` | `total_mu_min >= 12.0` (base \* 1.45 + fog crowding) | 
| `T3` | Unannounced departure platform | `Plat 3 -> None`, `standard`, `CLEAR` | Adds `+2.5 min` conservative penalty and `sigma_min == 2.5` | 

## 2. Patchy Telemetry & Uncertainty Tests (`test_uncertainty.py`)

| ID | Scenario | Inputs | Expected Behavior | 
| ----- | ----- | ----- | ----- | 
| `U1` | Live GPS packet | `staleness = 1 min`, `HIGH`, `delay = 5`, `velocity = 0.2/min` | Freshness is `LIVE`; projected delay near `5.2`; small `sigma_arr` (`< 3.0`) | 
| `U2` | Stale packet in fog | `staleness = 14 min`, `LOW`, `delay = 6`, `velocity = 0.2/min` | Freshness is `STALE`; drift adds `2.8 min` (`projected = 8.8`); `sigma_arr` widens significantly (`> 5.0`) | 
| `U3` | Negative velocity clamped | `velocity = -0.3/min`, `staleness = 10 min` | Drift projection never subtracts delay (`projected >= reported_delay`) so stale feeds stay conservative | 

## 3. Decision Engine & Anti-Spam Tests (`test_risk_engine.py`)

| ID | Scenario | Setup | Expected Outcome | 
| ----- | ----- | ----- | ----- | 
| `R1` | Comfortable connection | `slack = +9.0 min`, `LIVE` signal | `risk_state == "SAFE"`, `should_alert == False` | 
| `R2` | Single-spike stale dropout (Anti-Spam) | `t_rem = 35 min`, signal flips `LIVE -> STALE` on tick 1 pushing `P(miss) = 0.68` | Debounce holds in `WATCH`, `should_alert == False`, `suppression_reason` explains single-spike stale guard | 
| `R3` | Urgency override near station | `t_rem = 12 min`, `STALE` signal, `P(miss) = 0.60` | Bypasses debounce -> `risk_state == "AT_RISK"`, `should_alert == True`, `alert_type == "AT_RISK"` | 
| `R4` | Cooldown prevents duplicate spam | Already sent `AT_RISK` alert 4 min ago; next tick still `AT_RISK` with same backup train | `should_alert == False`, `suppression_reason` mentions cooldown | 
| `R5` | Platform swap bypasses cooldown | Already sent `AT_RISK` 4 min ago, then Leg 2 moves from `Plat 3` to `Plat 9` (`slack` drops by `>= 3 min`) | `should_alert == True`, `alert_type == "ESCALATION"` | 
| `R6` | Backup train becomes at risk | Already alerted with backup `12180`; next tick `12180` is delayed/cancelled so backup `P(miss) >= 0.60` | Bypasses cooldown -> `should_alert == True`, `alert_type == "ESCALATION"`, recommends next backup | 
| `R7` | Recovery sends single All Clear | Previously alerted `AT_RISK`; Leg 2 gets delayed so connection is `SAFE` for 2 consecutive ticks | Tick 1: `SAFE`, `should_alert == False`; Tick 2: `SAFE`, `should_alert == True`, `alert_type == "RECOVERY"` | 

## 4. End-to-End Demo Scenario Tests (`test_end_to_end_scenarios.py`)

Run all 4 built-in simulator scenarios from `tick = 0` to `tick = 12` and assert:

1. `winter_fog_cascade`: Transitions `SAFE -> WATCH -> AT_RISK`, fires **exactly 1** `AT_RISK` alert with at least 1 valid `next_services` candidate (`confidence_pct >= 85`).

2. `patchy_signal_dropout`: Transitions `SAFE -> WATCH -> SAFE`, fires **0 alerts** (proving anti-spam under patchy telemetry).

3. `platform_swap_crunch`: Fires `AT_RISK` immediately on the tick where Leg 2 platform swaps to the distant concourse.

4. `backup_train_escalation`: Fires initial `AT_RISK` alert, then fires a second `ESCALATION` alert recommending a different train ID when the first backup is disrupted.