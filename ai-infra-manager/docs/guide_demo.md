# Skyward (formerly Stratus) — 7-minute demo for the guide

Everything on screen is recorded data: loop passes, the audit log, Prometheus, the result files. Nothing is
simulated except What-If (labelled). Times on screen are UTC.

## Before the demo (5 minutes)

1. **Re-add your current IP** (Wi-Fi / hotspot changes it), from WSL:
   `cd /mnt/d/capstone/target-app && ./setup.sh network --range24 --add`
2. Open `https://43.204.183.171:30800` (accept the self-signed certificate), sign in as the **viewer**.
   Check the top bar: the mode chip says **Recommending only** (the live loop is in recommend mode).
3. Browser at 100 % zoom, full screen (F11), light theme. 1440×900 fits without scrolling.
4. Open `/replay` once so the run list is cached.

Deep links (work in Live and Replay): `/?run=<run>&at=<seconds from the run start>`. Ask the AI: `/ask?ask=<question>&ask=<question>` asks them in order on open (a change request still only becomes a proposal card); what-if questions ("What if traffic doubles?") are answered by the twin and labelled as an estimate.

## The script

| Time | Page and moment | Say (one sentence) |
|---|---|---|
| 0:00–1:30 | **Overview**, Replay **"Day 7 · machine added ahead of the flash sale (forecast)"** — open `/?run=day7_forecast_scaleup&at=540`, press Play at **2×**. At 22:54:27 the pin appears: *"Added a machine because the forecast expects about 129 req/s within 10 minutes … above the rule's limit of 60% of the server's planned 208 req/s (125 req/s)"*, chip **Rules v2 + forecast**. The dashed curve is the LSTM recomputed offline (within 0.59 req/s of the recorded peaks). Watch Machine 2 join, the capacity line step up from ~211 to ~422 req/s, 4 app copies added, then **Worked** after the 3-minute check. | "The AI added capacity before the traffic arrived, because its forecast said the flash sale was coming — and every number on this screen is the recorded one." |
| 1:30–2:30 | **Decisions** — click that row: the drawer shows Saw / Predicted / Did / Expected / What happened, and **Decided by**. Toggle "Show checks with no change" to show that most checks end in "no change". | "Each decision says which part of our hybrid policy made it — Rules v2, Rules v2 + forecast, the SLA rule, the twin safety override, the RL policy, or the security / recovery agent — with the rule's own threshold, and whether it worked." |
| 2:30–3:30 | **Results** — read the headline: matched the best baseline on SLA (0 s over target) with far fewer pod changes (3 vs 8), at about 10 % higher worker cost. Point at the **Pilot run (1 repeat)** badge and the source file. | "Honest result so far: as reliable as HPA with much less churn, slightly more expensive; the final repeated runs drop in on Nov 26." |
| 3:30–4:30 | **Fault Lab** — four recorded recoveries: dead machine **2:21** (vs 6:13 without the agent), bad version **0:30**, memory leak **1:12**, attack **0:25**. Click **Watch it in Replay** on *A bad version is deployed* → Overview at the fault: the app copies turn red, the rollback decision, copies come back. | "These are measured recovery times from our live tests, and each one can be replayed." |
| 4:30–5:15 | **Security** — Replay *"Day 7 re-test · attack blocked"* (`/security?run=day7r_brute_force&at=200`): blocked address 198.51.100.77 with the reason (300 failed logins in 10 minutes) and the live expiry countdown; the red **Attack blocked** chip in the top bar. | "The security agent blocked the attacker 25 seconds after it started, and the block expires by itself." |
| 5:15–5:45 | **AI Activity** — the six steps with the real node timings; agent chips per step; Live reasoning. | "Watch, Predict, Decide, Act, Check, Explain are our real LangGraph nodes, every 30 seconds." |
| 5:45–6:15 | **What-If** — drag traffic to ~300 req/s with 4 app copies, 0 workers: the twin says a worker is needed. | "The digital twin estimates it; this page can never change anything (separate read-only endpoint)." |
| 6:15–7:00 | **Ask the AI** — "Why was the bad version rolled back?" (cites the decision). Then "Scale to 6 app copies": a **proposed action** card; as viewer the Review button is disabled — "You need the Operator role to do this." Switch the sidebar to **Live** to finish. | "The language model explains and proposes; only an Operator can confirm, and the same guardrails and audit apply." |

The full forecast curve: `/?run=pilot1_c&at=1440` (seasonal naive recomputed offline; every peak matched exactly)
and the Day 7 runs (LSTM recomputed offline; peak times identical, values within 0.59 req/s). The full curve is
on the **Forecast** page; the Overview shows the forecast peak as a flat dashed line.

## Running the loop live (recommend mode) and stopping it

Deployed image (backend + loop): `shrinivas02/ai-manager:abb28f4` (2026-11-25 IST; pulled by the cluster secret `dockerhub-pull` in a test pod before the rollout).

The loop pod (`ai-manager-loop`) already runs `agents.loop --mode recommend --policy hybrid_p1` and idles while
the control ConfigMap says `loop_location=none`. Starting it = telling it where to run; it never executes anything
in recommend mode (rows are `recommended`). From PowerShell:

- Start: `wsl bash -lc "cd /mnt/d/capstone/ai-infra-manager && ./scripts/manager.sh switch cluster && ./scripts/manager.sh status"`
- Stop: `wsl bash -lc "cd /mnt/d/capstone/ai-infra-manager && ./scripts/manager.sh switch none"` (idle at its next pass, within 30 s)

The forecast needs one compressed day (60 min) of history with a mean of at least 10 req/s, so with no test
traffic the trust chip says "Learning" — say so.

## Test traffic for Live (gentle, steady)

Live shows measured traffic only when something sends requests. `scripts/demo_traffic.sh` runs Locust in the
cluster (`loadgen/demo-traffic`, `/work` `/io` `/payload` only — never `/login` or `/leak`), 30 req/s by default,
capped at 60 (3 app copies handle ~158 req/s), auto-stop after 4 h. The chart caption then says "test traffic".

- Start (e.g. 30 req/s for 4 h): `wsl bash -lc "cd /mnt/d/capstone/ai-infra-manager && ./scripts/demo_traffic.sh start 30 4"`
- Status: `wsl bash -lc "cd /mnt/d/capstone/ai-infra-manager && ./scripts/demo_traffic.sh status"`
- Stop: `wsl bash -lc "cd /mnt/d/capstone/ai-infra-manager && ./scripts/demo_traffic.sh stop"`

Start it at least 60 minutes before the demo if the Live forecast should appear (the loop must also run).

Other good moments: `/?run=day4_e_dead_node&at=470` (machine stops → replaced), `/?run=day7c_memory_leak&at=200`
(memory leak → rollback), `/results` (three methods).

## If the live cluster is unreachable (fallback: Replay only, on the laptop)

The dashboard normally runs in the cluster. Without it, run it on the laptop; all replays are files in the repo
and the Results page is built in:

1. `wsl bash -lc "cd /mnt/d/capstone/ai-infra-manager && docker compose up -d"` (laptop Postgres, for sign-in)
2. In the Claude desktop app start the `backend` and `dashboard` previews (`.claude/launch.json`), or:
   `wsl bash -lc "cd /mnt/d/capstone/ai-infra-manager && .venv/bin/python -m backend.main"` and
   `wsl bash -lc "cd /mnt/d/capstone/ai-infra-manager/frontend && npx vite --host 127.0.0.1"`
3. Open `http://localhost:5173`, sign in with a laptop-DB user (`python -m backend.auth add-user <name> --role viewer`).
   The app starts in **Replay** automatically when no live pass is fresh. Live data and the Audit Log then show the
   laptop database, which is older — say so.

Screenshots of every page are in `docs/screenshots/` as a last resort.

## What not to claim

- Not "users" or "visitors": we measure **requests**.
- The forecast has no range band: our forecasters give one value per 15-s step.
- Replay curves are recomputed offline (labelled, with the largest difference); curves recorded live start with the
  next loop run.
- The rule limit "208 req/s" in sentences is the policy's planned capacity (4 × 52 req/s, config); the chart's
  "what we can handle" line uses the measured 52.7 req/s per copy (211 req/s). Both are real, for different uses.
- Machine and app-copy animations in these replays are **reconstructed from kube-state-metrics (15 s)**; from now
  on the backend records them directly.
- Results are **one pilot repeat**; the final runs are on Nov 26.
