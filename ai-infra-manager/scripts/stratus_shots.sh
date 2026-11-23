#!/usr/bin/env bash
# Every Stratus page at 1440x900 and 1280x720, light and dark, plus reduced motion -> docs/screenshots/.
# Needs the backend (8000) and the Vite dev server (5173). Replays fix the moment shown (?run=&at=s).
# ONLY="overview forecast decisions" limits it to those pages (their extra shots included).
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
want() { [ -z "${ONLY:-}" ] || [[ " $ONLY " == *" $1 "* ]]; }
for name in "${!P[@]}"; do
  want "$name" || continue
  for theme in light dark; do
    for size in 1440x900 1280x720; do
      specs+=("${name}_${theme}_${size}=${P[$name]}&theme=${theme}@${size}")
    done
  done
done
if want overview; then
  specs+=("overview_reduced-motion_1440x900=${P[overview]}&reduce=1@1440x900")
  specs+=("overview_dead-node_1440x900=/?run=day4_e_dead_node&at=470@1440x900")
  specs+=("overview_attack_1440x900=/?run=day7r_brute_force&at=200@1440x900")
  specs+=("overview_memory-leak_1440x900=/?run=day7c_memory_leak&at=200@1440x900")
  specs+=("overview_scaled-up_1440x900=/?run=day7_forecast_scaleup&at=840@1440x900")
  # the full forecast curve (pilot1_c: recomputed offline, every peak matched the recorded one)
  specs+=("overview_forecast-curve_1440x900=/?run=pilot1_c&at=1440@1440x900")
  specs+=("overview_forecast-curve_dark_1440x900=/?run=pilot1_c&at=1440&theme=dark@1440x900")
fi
if want decisions; then
  # the Day 7 forecast scale-up + the rules v2 fill (labels "Rules v2 + forecast" / "Rules v2")
  specs+=("decisions_day7_1440x900=/decisions?run=day7_forecast_scaleup&at=840@1440x900")
fi
if want forecast; then
  specs+=("forecast_forecast-curve_1440x900=/forecast?run=pilot1_c&at=1440@1440x900")
fi
./scripts/dashboard_shots.sh "$OUT" "${specs[@]}"
