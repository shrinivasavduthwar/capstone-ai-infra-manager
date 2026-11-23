"""Stratus dashboard backend (2026-11-23): read-only derivations for the dashboard.

capacity  - measured capacity model (experiments/results/capacity.csv, read once)
cost      - list-price cost per hour (the static table the pilot used)
explain   - decided-by, the deterministic decision sentence + Saw/Predicted/Did/Expected/Result, outcome judging
events    - loop passes / audit rows -> the dashboard's event messages (live stream AND replay files)
infra     - read-only Kubernetes watch on Nodes and demo Pods (recorded to infra_events)
whatif    - digital twin v1 in simulation mode (no import path to core.actions)
router    - the /api/stratus REST routes

Nothing here imports core.actions except backend/stratus/operator.py (Operator-only, confirmed requests).
"""
