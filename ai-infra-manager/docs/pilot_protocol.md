# Pilot protocol: three full autoscaling stacks, one at a time (unattended, in-cluster)

Goal: a fair first comparison of complete stacks (pods + nodes) on the same real traffic, before the final
experiments (which use the reserved days 2026-11-14..21; NOT used here).

## Methods

| | pods | nodes |
|---|---|---|
| **a** | threshold: every 30 s web CPU / requested CPU > 0.80 -> +1 pod (max 10); < 0.40 for 5 min -> -1 (min 3); 60 s after any change | **AWS ASG target tracking** (real AWS policy) on the server's `CPUUtilization` (AWS/EC2, 1-min detailed monitoring), target 70 %, max 2 workers incl. the load generator, the load generator protected from scale-in |
| **b** | **Kubernetes HPA** autoscaling/v2, CPU 80 % of requests, min 3, max 10, default behaviour | same AWS target tracking as (a) |
| **c** | **our system**: in-cluster agent loop, `hybrid_p1`, live forecaster `seasonal_naive` with its trust gate, AUTONOMOUS | the same loop (core.actions `scale_nodes`, guardrails, cooldowns, audit) |

Why the server's CPU for target tracking: the web load runs on the k3s server, which is not in the ASG; the
ASG's own average CPU (the load generator + web workers) cannot see the overload that should trigger the first
web worker. Same node limit for all: at most one web worker (ASG max 2 including the load generator).

## Workload and fairness

- Trace `experiments/traces/pilot_trace.json`: Night 4 day 1 (2026-10-14, W) + day 2 (2026-10-15, D), the
  same compression as night4_trace.json (60 min per day, 15-s steps, flash sale 12:30). Never a reserved day,
  not the Day 7 days. One injected spike in D at trace hour 18.0 (+120 req/s, 20 s up, 150 s hold, 30 s down,
  capped at 330), identical for all methods.
- Each method replays W + D from its own TRACE_START (Locust `trace`, throughput mode, reconnect every 20).
- W = warm-up, identical for all: web fixed at 8 pods + one web worker, no autoscaler, loop idle. It gives our
  forecaster its one compressed day of history (minimal warm-up; the baselines do not use it).
- Boundary (W -> D), identical for all: web -> 3 pods, the web worker removed (audited core.actions), then the
  method is switched on. Same start state for every method: 3 pods, no web worker.
- Only one method active at a time; the others are switched off (HPA deleted, threshold thread stopped, target
  tracking policy deleted, loop `loop_location=none`, i.e. idle and unable to act: lease guard).
- Order a, b, c (each ~2 h 5 min). Same instance types, zone 1a.

## Metrics (measured during D only)

SLA violation time (p95 > 300 ms, 15-s samples), p95 median / max, served vs offered req/s, web-worker hours and
cost (EC2 Pricing API), number and kind of actions (pods / nodes), node add -> Ready and remove timing, behaviour
around the spike, Locust failures.

## Fail-safes

Absolute stop: the Job's activeDeadlineSeconds and Locust STOP_AT per method; saves every 30 min + per method
to S3 (`experiments/pilot/<run>/`) and ConfigMap `planb-status`; SIGTERM / error / deadline -> cleanup (target
tracking policy deleted, HPA deleted, loop idle + recommend) + safe state (Locust 0, cycler 0, web v1.1 x3, web
worker removed); then the teardown Job -> ASG 0 (audited). The driver runs on the server (instance role);
only the loop and the driver may reach instance metadata (NetworkPolicy).

## AWS changes (approved 2026-11-22)

Launch template v3 (worker instance profile), inline policy `capstone-pilot-asg` (PutScalingPolicy /
DeletePolicy / SetInstanceProtection on the capstone-workers ASG only), detailed monitoring on the server, the
target-tracking policy during (a) and (b) only, ASG up to 2, audited removals to 0. Removed at finish:
`capstone-pilot-asg`, detailed monitoring (`scripts/pilot_aws.sh remove`). Estimated cost ~ $1.05.
