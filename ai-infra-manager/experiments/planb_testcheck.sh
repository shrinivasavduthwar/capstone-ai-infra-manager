#!/usr/bin/env bash
# Collect and check a plan (b) run's S3 files (used for the test run planbtest2): ./experiments/planb_testcheck.sh <run>
set -euo pipefail
cd "$(dirname "$0")/.."
run=${1:?run}
B=$(.venv/bin/python -c 'from core.config import settings; print(settings.audit_bucket)')
D=experiments/results/planb_$run
mkdir -p "$D"
aws s3 cp "s3://$B/experiments/planb/$run/" "$D/" --recursive --only-show-errors
ls "$D"
.venv/bin/python -m experiments.planb report "$D" | head -40
.venv/bin/python - "$D" <<'EOF'
import sys
import pandas as pd
s = pd.read_csv(f"{sys.argv[1]}/planb_samples.csv")
print(s[["rps", "p95", "replicas_available"]].describe().loc[["count", "mean", "max"]].round(3).to_string())
for k in ("rps_by_node", "ready_by_node", "p95_by_node"):
    x = s[s.kind == "node"][k].dropna()
    print(k, "non-empty", int((x != "{}").sum()), "of", len(x), "| e.g.", x.iloc[len(x) // 2][:140])
r = s[s.kind == "ramp"][["offered_rps_plan", "rps", "p95"]]
print("ramp offered/served/p95 (every 4th):", r.iloc[::4].round(2).values.tolist()[:10])
EOF
