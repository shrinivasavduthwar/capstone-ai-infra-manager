# Why AI Activity shows "monitoring: critical" and "security: critical" on almost every check

Written 2026-11-25. **Read-only investigation, nothing in the agents was changed.** Data: the cluster Postgres
(`loop_passes.summary`, `agent_reports`), read from the backend pod. Every number below is **measured** from
those rows, except where it says otherwise.

Windows:
- **Day 7 live test**: autonomous, hybrid_p1. 379 passes, 2026-11-19 20:46:00 to 11-20 00:05:25 UTC.
- **Current live run**: recommend mode, about 30 req/s of demo test traffic on 3 app copies. 365 passes,
  2026-11-24 17:49:16 to 20:51:16 UTC. This was the run's state when queried; the run is still going.

## 1. What the statuses were

| | Day 7 (379 passes) | Current run (365 passes) |
|---|---|---|
| monitoring | critical 280, warning 40, normal 59 | critical 355, warning 8, normal 2 |
| monitoring critical **with p95 ≤ 300 ms** | **279 of 280** | **355 of 355** |
| security | critical 379 of 379 | critical 365 of 365 |
| cost | warning 155, normal 224 | normal 365 |

## 2. What makes **monitoring** critical: CPU measured against the pods' CPU *request*

The recorded reason (`summary.monitoring.problems`) is the same line in every critical pass:
`cpu_util=<v> is critical (warning 0.7, critical 0.9)` (280 of 280 on Day 7, 355 of 355 now).
- `cpu_util` = cores used by the web pods / cores *requested* (3 × 200m). The thresholds are `th_cpu_util = (0.70, 0.90)`
  in `core/config.py`.
- cpu_util over the passes (p10 / p50 / p90): Day 7 0.62 / 1.40 / 1.80; current run 0.95 / 1.06 / 1.13. That is at
  about 30 req/s on 3 copies, so about 10 req/s per copy, a fifth of the measured ~52 req/s per copy.
- From the capacity test (overload1, `capacity.csv`): **a copy at its measured response-time limit uses about 2× its
  200m request** (CLAUDE.md, "Measured capacity"). The request is a scheduling reservation, not a ceiling: the
  pods' CPU limit is above it.

The other lines are rarer and real:
- `login_fail_rate_max` warning (215 Day 7 passes): the Day 7 run injected brute-force faults, and Locust also makes
  login typos.
- `node_cpu` warning or critical (76 passes).
- `p95_latency` warning (3 passes).
- the anomaly score above its threshold (68 passes). This is evidence only and never sets the status
  (`agents/monitoring.py` docstring).

**Verdict: a calibration bug.** The CPU thresholds were set as if the request were the most a pod can use. With
the measured ~2× headroom, 0.9 × request is reached at light load. So "critical" says nothing about risk: on 634
of 635 critical passes, response time was within the target.

## 3. What makes **security** critical: one constant account finding

`summary.security` records only counts. It is `{"critical": 1, "warning": 10–13, "info": 9–11}` on every pass in
both windows. The finding behind the critical count is in `agent_reports` (agent `security`), the same on Day 7 and
now:

> `iam_wildcard_action` · `user:shrinivas-admin` · AdministratorAccess: Action "*" on Resource ['*'] (full access)

It is not a scan finding: Trivy rates `web:v1.1` "warn", which is a *warning* (`image_vulnerabilities`). It is not
the load generator's single IP either: there are no brute-force findings in these passes. The warnings are:
- S3 account-level Block Public Access not configured;
- `missing_limits` on the monitoring stack's pods (7);
- `may_run_as_root` on `loadgen/demo-traffic`;
- the image-scan warning.

**Verdict: not a detection bug.** The finding is true: an IAM user with full admin access is a real security
posture issue. The design gap is that the agent's single status is the **worst finding of any kind**. So a
static, account-level posture finding pins it at "critical" on every pass and hides a real runtime threat, such as
a brute force, which would also be "critical".

## 4. Did these severities affect any decision?

**No**, from the code and from the records:
- `agents/decision.py` and `agents/policy_v2.py` never read `monitoring.status` or `security.status`.
  - From the monitoring report they use only `findings.forecast` (forecast demand) and `findings.anomaly_score`
    (one reason line, "evidence only, never acts alone").
  - CPU appears only as the reason line `CPU … x request (info only, not used alone)` (decision.py:155).
  - From the security report they use only `findings.proposals` (block_ip) and `findings.vetoes`.
- Security proposals and vetoes were empty on all 379 Day 7 passes and all 365 current passes. The Day 7 re-test
  that blocked an attacker is a separate run.
- The failure and recovery agents have their own findings; they do not read the monitoring status.

Where the status IS used:
- the dashboard: AI Activity chips and the Security page chip;
- `experiments/fault_analysis.py`, which reports "monitoring first non-normal after N s" for each fault. **With
  monitoring critical from CPU before every fault, that number is not a detection time.** Any write-up that
  quotes it should be checked.

## 5. What changed today (display only)

The dashboard now shows the recorded reason next to each chip, as a tooltip and on keyboard focus. For example:
- "monitoring: critical — CPU use 1.06× the app copies' requested CPU (critical at ≥ 0.9×; a copy at its measured
  response-time limit uses ~2× its request)"
- "security: critical — IAM permissions: user:shrinivas-admin / AdministratorAccess / -: Action "*" on Resource ['*']
  (full access)"

The backend reads the reasons from the pass summary (monitoring) and from that pass's `agent_reports` row (security,
cost). Older replays without agent reports say "their details are not part of this recording". No thresholds or
agent code changed.

## 6. Proposed fixes (for your decision after the guide meeting)

| # | fix | effect | risk |
|---|---|---|---|
| M1 | Calibrate `th_cpu_util` to the measured headroom: warning **1.6**, critical **1.9** × request (80 % / 95 % of the ~2× measured at the SLA limit). One config change. | Recounted from the recorded `cpu_util` **[M]**: Day 7 would have had 11 critical passes (was 280) and 63 warning ones. The one Day 7 pass with p95 > 300 ms is among the 11. The current run (396 passes at the recount): 0 critical, 0 warning (was 355 critical). | Low for decisions: the status feeds no decision. It changes the statuses recorded from then on and `fault_analysis.py`'s "first non-normal" times, so it has to go into the frozen image **before** the validation run on 11-25, or wait until after the final runs. |
| M2 | Or drop `cpu_util` from the status and judge `node_cpu` (machine busy) plus p95 only. | Same idea, using a measure with a real ceiling (100 % of the machine). | Low; slightly more code than M1. |
| S1 | Split the security status: **threat** (brute force, a new critical image finding) sets the agent status; **posture** (IAM, S3 account settings, pod specs) is shown separately as "posture: 1 critical". | The chip turns critical only for something happening now. | Low for decisions (status unused; proposals and vetoes unchanged). Needs a schema addition in the summary and a dashboard change. |
| S2 | Fix the finding itself: stop using `shrinivas-admin` with AdministratorAccess (a least-privilege user or role for the CLI). | Removes the only critical posture finding. | **An AWS IAM change**: it can lock you out of setup and teardown commands if done wrong. Your decision; not before the final runs. |

My recommendation: **M1 + S1 after the final experiments** (11-27), or before the 11-25 validation only if the image
is rebuilt and frozen with them. Neither changes a decision, so the experiment results do not depend on them. S2
is your call as the account owner.
