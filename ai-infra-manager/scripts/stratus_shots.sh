#!/usr/bin/env bash
# Every Stratus page at 1440x900 and 1280x720, light and dark, plus reduced motion -> docs/screenshots/.
# Needs the backend (8000) and the Vite dev server (5173). Replays fix the moment shown (?run=&at=s).
set -euo pipefail
cd "$(dirname "$0")/.."
OUT=docs/screenshots
mkdir -p "$OUT"
declare -A P=(
  [overview]="/?run=day7_forecast_scaleup&at=640"
  [ai-activity]="/ai-activity?run=day7r_bad_version&at=230"
  [forecast]="/forecast?run=day7_forecast_scaleup&at=2000"
  [security]="/security?run=day7r_brute_force&at=200"
  [decisions]="/decisions?run=day4_e_dead_node&at=700"
  [ask]="/ask?run=day7_forecast_scaleup&at=640"
  [what-if]="/what-if?run=day7_forecast_scaleup&at=840"
  [results]="/results?run=pilot1_c&at=600"
  [fault-lab]="/fault-lab?run=day7r_bad_version&at=230"
  [replay]="/replay?run=day7_forecast_scaleup&at=640"
  [audit]="/audit?run=day7r_bad_version&at=230"
)
specs=()
for name in "${!P[@]}"; do
  for theme in light dark; do
    for size in 1440x900 1280x720; do
      specs+=("${name}_${theme}_${size}=${P[$name]}&theme=${theme}@${size}")
    done
  done
done
specs+=("overview_reduced-motion_1440x900=${P[overview]}&reduce=1@1440x900")
specs+=("overview_dead-node_1440x900=/?run=day4_e_dead_node&at=470@1440x900")
specs+=("overview_attack_1440x900=/?run=day7r_brute_force&at=200@1440x900")
specs+=("overview_memory-leak_1440x900=/?run=day7c_memory_leak&at=200@1440x900")
specs+=("overview_scaled-up_1440x900=/?run=day7_forecast_scaleup&at=840@1440x900")
./scripts/dashboard_shots.sh "$OUT" "${specs[@]}"
