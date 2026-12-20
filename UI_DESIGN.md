# UI_DESIGN.md — Visual Design System & UX Blueprint

Build the frontend to look like a **precision rail operations & winter commuter instrument**—not a generic purple-gradient AI template. Judges should understand *the hard part* (patchy signal uncertainty + variable platform transfer) within 5 seconds of looking at the screen.

## 1. Visual Identity & Palette

**Theme:** *Winter Fog Control Room* (crisp dark slate canvas, mist-tinted cards, high-contrast transit-board typography).

| Role | Token / Hex | Usage |
| :--- | :--- | :--- |
| Canvas Background | `#0B1117` | Main app background |
| Surface Card | `#131B24` | Primary cards with `1px solid #243242` border |
| Elevated Surface | `#1A2532` | Hover states, active scenario pill, code/metric chips |
| Primary Text | `#F1F5F9` | Headlines, train numbers, primary metrics |
| Muted Text | `#94A3B8` | Labels, timestamps, secondary explanations |
| `SAFE` Accent | `#22C55E` | Safe status badge, positive slack bar |
| `WATCH` Accent | `#F59E0B` | Watch badge, patchy/stale telemetry warning |
| `AT_RISK` / `MISSED` | `#EF4444` | At-risk alert badge, negative slack, SNS alert callout |
| Signal / Fog Accent | `#38BDF8` | Live EventBridge pulse, active route highlights |

**Typography:**
- UI & Headings: `Inter` or system sans-serif (`font-semibold`, tight tracking on headings).
- Numbers, Train IDs, Platforms, Times, Probabilities: `JetBrains Mono` / `ui-monospace` with `tabular-nums` so numbers never jitter when stepping ticks.

## 2. Page Layout (Desktop 1280px+ & Responsive)

Use a clean **2-column operations layout** with a compact top header:

1. **Top Bar (56px):**
   - Left: **Fog Mode** logo + subtle status pill (`AWS SAM` or `Local Mock Mode` badge).
   - Center: Active AWS pipeline indicator showing 4 lit pills: `EventBridge (1m)` -> `Lambda` -> `DynamoDB` -> `SNS` (briefly pulse the active pills whenever a tick or alert fires!).
   - Right: `+ New Trip` button.

2. **Left Column (340px fixed on desktop) — Setup & Judge Controls:**
   - **Trip Selector / Setup (`TripForm.tsx`):** Quick preset journey picker (1-click load) + editable Leg 1/Leg 2 fields + Mobility segmented control (`Fast` / `Standard` / `Accessible`) + Email input.
   - **Hackathon Demo Control Panel (`DemoControlPanel.tsx`):**
     - 4 clickable scenario cards (`Winter Fog Cascade`, `Patchy Signal Dropout`, `Platform Swap Crunch`, `Backup Train Escalation`).
     - Playback bar: **`Step +1 Min`** primary button + **`Auto-Play (2s)`** toggle + `Reset`.
     - **Live Chaos Sliders (collapsible or compact):**
       - Leg 1 Delay (`0–25 min`)
       - Signal Staleness (`0–20 min`)
       - Leg 2 Platform selector (`Plat 1` to `Plat 9`, plus `Unannounced`)
       - Fog Visibility toggle (`CLEAR` / `FOG`)
       - Changing any slider calls `POST /trips/{id}/inject` so judges can test the algorithm live.

3. **Right Column (Fluid main workspace) — Live Risk & Decision View:**
   - **Hero Risk Strip (`RiskDashboard.tsx`):**
     - Large Status Badge (`SAFE`, `WATCH`, `AT_RISK`, `MISSED`) + `P(miss)` large monospace percentage (e.g., `82%`).
     - **Telemetry Freshness Pill:** `LIVE (1m ago)` (green dot), `PATCHY (6m ago)` (amber dot), or `STALE (13m ago)` (red dashed pill).
     - Plain-English **Decision Reason Banner** explaining *why* the system alerted or intentionally held back (e.g., *"Held in WATCH — signal dropped out 12 min ago while train is 35 min away; waiting for confirmation to avoid false alarm."*).
   - **Connection Timeline & Uncertainty Bar (`TransferBreakdown.tsx`):**
     - A clean horizontal visual bar (custom SVG/HTML, no heavy chart library needed) showing:
       - Leg 1 predicted arrival marker **with a shaded ±1σ uncertainty band** (visibly widens when signal goes stale!).
       - Platform transfer block (`Plat 3 -> Plat 7: 7.5m`).
       - Leg 2 departure vertical line.
       - Immediately makes it obvious *visually* when the arrival+transfer bar overlaps Leg 2 departure!
     - 4 compact metric tiles below the bar: `Reported Delay`, `Fog Drift`, `Platform Transfer`, `Expected Slack`.
   - **Next Viable Service Card (`NextServiceCard.tsx`):**
     - Visually elevated card when `WATCH` / `AT_RISK` / `MISSED` showing the recommended backup train (`Train 12180`, departure time, platform, wait minutes, and `96% Catch Confidence` badge), plus secondary fallback option if available.
   - **EventBridge & SNS Audit Log (`AlertTimeline.tsx`):**
     - Split or tabbed feed showing:
       - **SNS Alerts Sent:** Styled like actual incoming notification cards (timestamp, channel, subject, exact body, SNS MessageId).
       - **EventBridge Tick Log:** Compact reverse-chronological table of every evaluation tick (`Tick`, `State`, `P(miss)`, `Slack`, `Staleness`, `Action: Suppressed / Alert Sent`).

## 3. Anti-Clutter Rules

- **Auto-load a ready trip on first visit** (or offer 1-click "Launch Winter Fog Demo") so a judge opening the URL never stares at an empty form.
- **No decorative charts or fake KPIs.** Every single number on screen must come directly from `TripDetail` in `API_CONTRACT.md`.
- **Clear loading & error states:** Subtle inline spinners on `Step +1 Min` and clean toast banner if backend is unreachable.
