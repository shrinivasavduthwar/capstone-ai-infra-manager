#!/usr/bin/env bash
# Full-resolution dashboard screenshots with headless Edge (Windows), from WSL.
#   ./scripts/dashboard_shots.sh <out_dir> <name>=<path>[@WIDTHxHEIGHT] ...
#   e.g. ./scripts/dashboard_shots.sh docs/dashboard_directions a=/directions/a b=/directions/b@1440x1700
# Needs the backend (port 8000) and the Vite dev server (port 5173) running. A 10-minute VIEWER token
# is minted locally and passed in the URL hash (never sent to a server); nothing is printed.
set -euo pipefail
cd "$(dirname "$0")/.."
out=${1:?out dir}; shift
mkdir -p "$out"
EDGE="/mnt/c/Program Files (x86)/Microsoft/Edge/Application/msedge.exe"
token=$(.venv/bin/python -c 'from backend.auth import make_token; print(make_token("screenshots", "viewer", 10))')
profile=$(mktemp -d)
for spec in "$@"; do
  name=${spec%%=*}; rest=${spec#*=}
  path=${rest%%@*}; size=1440x900; [[ $rest == *@* ]] && size=${rest#*@}
  win=$(wslpath -w "$(realpath "$out")")\\$name.png
  "$EDGE" --headless=new --disable-gpu --hide-scrollbars --no-first-run --user-data-dir="$(wslpath -w "$profile")" \
    --window-size="${size/x/,}" --virtual-time-budget=12000 --screenshot="$win" \
    "http://localhost:5173${path}#token=${token}" >/dev/null 2>&1 || true
  [[ -s "$out/$name.png" ]] && echo "saved $out/$name.png ($size)" || echo "FAILED $name"
done
rm -rf "$profile"
