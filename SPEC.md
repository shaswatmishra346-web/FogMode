# SPEC.md — Fog Mode Functional & Algorithmic Specification

## 1. Problem Statement

When winter fog disrupts rail networks, a passenger taking a two-leg train journey faces two compounding problems:

1. **Patchy telemetry:** Live train feeds go silent for 5–20 minutes, report stale timestamps, or oscillate between conflicting delay estimates.
2. **Variable transfer times:** Changing platforms can take 2 minutes (cross-platform) or 12+ minutes (distant concourse, footbridge congestion, unannounced platform, or step-free access needs).

**Fog Mode** lets a passenger enter both legs of their trip and monitors the connection continuously. Instead of firing naive alerts whenever `delay > scheduled_buffer`, it models **data staleness uncertainty** and **platform-specific transfer times** to decide *precisely* when to send an actionable alert containing the **next viable service**.

---

## 2. User Journey

1. **Create Trip:** User enters:
   - Leg 1: Origin station, Interchange station, Train ID / Scheduled departure & arrival
   - Leg 2: Interchange station, Destination station, Train ID / Scheduled departure
   - Transfer profile: `fast` (sprint/light bag), `standard` (average commuter), or `accessible` (step-free/luggage/family)
   - Notification contact: Email address or SMS phone number (for SNS)
2. **Continuous Monitoring:** Every 1 minute (via EventBridge), Fog Mode evaluates all active trips.
3. **Live Risk Dashboard:** Shows current risk state (`SAFE`, `WATCH`, `AT_RISK`, `MISSED`), miss probability (`0%–100%`), data freshness badge (`Live`, `Patchy`, `Stale`), platform transfer breakdown, and next backup service.
4. **Smart Alerting (SNS):** Sends a concise alert only when the decision engine confirms genuine connection risk—including the exact reason and the best next train to catch.
5. **Recovery or Escalation:**
   - If Leg 1 recovers (or Leg 2 is also delayed) so the connection becomes safe again, send a single **All Clear** recovery update.
   - If the previously recommended backup train also becomes at risk, send an **Escalation** with the subsequent backup train.

---

## 3. Core Algorithm: Solving "The Hard Part"

The decision engine (`backend/src/engine/`) computes connection risk in four transparent stages.

### Stage A: Variable Platform Transfer Time Model (`transfer_time.py`)

Transfer time is modeled as a mean duration $\mu_{\text{xfer}}$ and standard deviation $\sigma_{\text{xfer}}$ (in minutes):

1. **Base Platform-Pair Lookup:** Each interchange station in `stations_data.json` defines:
   - `same_platform_min` (e.g., 1.5 min)
   - `adjacent_platform_min` (e.g., 3.5 min)
   - `platform_zones` / `transfer_matrix` (e.g., Platforms 1–4 to 5–8 via footbridge = 6.0 min; Mainline to Suburban concourse = 9.5 min)
   - `default_unknown_platform_min` (used when arrival or departure platform is not yet announced)
2. **Mobility & Context Multipliers:**
   - `fast`: `0.8x`
   - `standard`: `1.0x`
   - `accessible`: `1.45x` (adds lift/ramp wait time)
   - **Fog / Peak Crowding Factor:** `+1.5 min` when station visibility is flagged as `FOG` or during peak hours (`07:30–09:30`, `17:00–19:30`).
3. **Transfer Uncertainty ($\sigma_{\text{xfer}}$):**
   - Both platforms confirmed: $\sigma_{\text{xfer}} = 1.0\text{ min}$
   - One or both platforms unannounced: add `+2.5 min` to $\mu_{\text{xfer}}$ (conservative shift) and set $\sigma_{\text{xfer}} = 2.5\text{ min}$.

### Stage B: Patchy & Stale Telemetry Model (`uncertainty.py`)

Each train leg's latest feed packet includes:
- `reported_delay_min` (int)
- `last_updated_at` (ISO timestamp)
- `source_confidence` (`HIGH` = live GPS/track circuit, `MEDIUM` = last station pass, `LOW` = schedule/estimated)
- `delay_velocity_min_per_10m` (rate of delay growth over recent updates, e.g., `+2.0 min` per 10 min in heavy fog)

Compute **staleness** $s = \max(0, \text{now} - \text{last\_updated\_at})$ in minutes:

1. **Freshness Classification:**
   - `LIVE`: $s \le 3\text{ min}$
   - `PATCHY`: $3 < s \le 10\text{ min}$
   - `STALE`: $s > 10\text{ min}$
2. **Delay Drift Projection:**
   If a train is already running late in fog and updates go quiet, delays tend to grow rather than vanish:
   $$\hat{d}_1 = d_{\text{reported}} + \text{clamp}(\text{delay\_velocity}, 0, 0.5) \times \min(s, 15)$$
3. **Arrival Uncertainty ($\sigma_{\text{arr}}$):**
   Uncertainty widens with staleness and time remaining until interchange arrival ($t_{\text{rem}}$):
   $$\sigma_{\text{arr}} = \sigma_{\text{base}} + 0.35 \cdot \sqrt{s} + 0.08 \cdot \min(t_{\text{rem}}, 60)$$
   Where $\sigma_{\text{base}} = 1.0$ (`HIGH`), $2.0$ (`MEDIUM`), or $3.5$ (`LOW`).
   (Apply the same logic to Leg 2 departure uncertainty $\sigma_{\text{dep2}}$, typically smaller at $0.5\text{–}1.5\text{ min}$ if originating at the interchange.)

### Stage C: Connection Miss Probability (`risk_engine.py`)

Define **expected slack** (in minutes):
$$\mu_{\text{slack}} = \hat{T}_{\text{dep2}} - \hat{T}_{\text{arr1}} - \mu_{\text{xfer}}$$

Combined standard deviation (assuming independent variance sources):
$$\sigma_{\text{total}} = \sqrt{\sigma_{\text{arr1}}^2 + \sigma_{\text{dep2}}^2 + \sigma_{\text{xfer}}^2}$$

Using the standard normal CDF $\Phi$:
$$P(\text{miss}) = \Phi\left(\frac{-\mu_{\text{slack}}}{\sigma_{\text{total}}}\right)$$

*(Implemented using Python's built-in `math.erf`—no heavy `scipy` dependency required in Lambda!)*

### Stage D: Alert Decision State Machine & Anti-Spam Rules (`risk_engine.py`)

To prevent false alarms from patchy data while still warning passengers early enough to act:

| State | Entry Condition | Alert Action |
| :--- | :--- | :--- |
| `SAFE` | $P(\text{miss}) < 0.30$ and $\mu_{\text{slack}} \ge 4\text{ min}$ | No alert (or send 1 **All Clear** if previously alerted `AT_RISK` and safe for 2 consecutive ticks) |
| `WATCH` | $0.30 \le P(\text{miss}) < 0.65$ | Dashboard warning only; increment `consecutive_watch_ticks`. Do **not** spam SNS yet. |
| `AT_RISK` | $P(\text{miss}) \ge 0.65$, OR `consecutive_watch_ticks >= 3` with $t_{\text{rem}} \le 25\text{ min}$, OR $\mu_{\text{slack}} \le 0$ | **Send SNS Alert** with next viable service (subject to staleness guard & cooldown) |
| `MISSED` | $\hat{T}_{\text{arr1}} > \hat{T}_{\text{dep2}}$ with `LIVE` data or train departed | **Send SNS Alert** (if not already alerted) prioritizing next viable service |
| `COMPLETED` | $\text{now} > \hat{T}_{\text{dep2}} + 15\text{ min}$ (or user marks done) | Stop polling (`status = COMPLETED`) |

**Patchy-Data Alert Guards (The Secret Sauce):**
1. **Single-Spike Debounce:** If telemetry just flipped from `LIVE` to `STALE` on a single tick and $t_{\text{rem}} > 20\text{ min}$, hold in `WATCH` for 1 tick before firing `AT_RISK` so brief feed dropouts don't cause panic.
2. **Urgency Override:** If $t_{\text{rem}} \le 15\text{ min}$ and $P(\text{miss}) \ge 0.55$, bypass the debounce—the passenger needs to know *now* while they can still decide whether to stay on or plan the next train.
3. **Cooldown & Deduplication:** Never send more than one `AT_RISK` SNS alert within a 10-minute cooldown window **unless**:
   - The previously recommended next service is now also at risk ($P(\text{miss}_{\text{backup}}) \ge 0.60$), OR
   - A confirmed platform change reduces $\mu_{\text{slack}}$ by $\ge 3\text{ min}$.

---

## 4. Next-Service Recommendation Engine (`recommender.py`)

When risk reaches `WATCH`, `AT_RISK`, or `MISSED`, query all upcoming Leg 2 services from the same interchange station to the destination within the next 3 hours:

1. Filter services where `scheduled_departure + estimated_delay >= predicted_leg1_arrival + mu_xfer + 2.0`.
2. Rank candidates by:
   - Earliest arrival at final destination
   - Connection confidence $1 - P(\text{miss}_{\text{candidate}}) \ge 0.85$
3. Return top 2 candidates (primary recommendation + fallback) with:
   - `train_id`, `operator`, `departure_time`, `arrival_time`, `platform`, `wait_minutes`, `confidence_pct`.

---

## 5. Built-In Hackathon Demo Scenarios (`simulator.py`)

Because live rail APIs can be quiet or unreliable during a live hackathon pitch, include a deterministic `SimulatedFogFeedProvider` with **4 selectable demo scenarios** controllable from the UI:

1. **Winter Fog Cascade (Happy Path):** Leg 1 starts 4 min late (`SAFE`), fog thickens and delay climbs to 11 min while updates turn `PATCHY` (`WATCH` -> `AT_RISK`). System fires SNS alert with a backup train 18 minutes later.
2. **Patchy Signal Dropout (Anti-Spam Proof):** Feed drops out for 12 minutes while train is 35 min away. Uncertainty widens (`WATCH`), dashboard explains "Stale signal — monitoring before alerting," then fresh GPS arrives showing only 3 min delay (`SAFE`). **Zero false alarms sent.**
3. **Last-Minute Platform Swap:** Leg 1 is only 5 min late, but Leg 2 moves from Platform 2 (adjacent) to Platform 9 (far concourse, +7 min walk). Transfer model catches the hidden crunch and fires an immediate `AT_RISK` alert.
4. **Backup Train Also Delayed (Escalation):** Passenger is already alerted `AT_RISK`, then the recommended backup train gets delayed/cancelled; system bypasses cooldown to send an escalation with the next viable service.

Include a **"Step +1 Min"** button and an **"Auto-Play (1 tick = 2s)"** toggle in the UI so judges can watch EventBridge ticks, DynamoDB updates, and SNS alerts happen live.
