#!/usr/bin/env bash
# Full-resolution dashboard screenshots with headless Chrome / Edge (Windows), from WSL.
#   ./scripts/dashboard_shots.sh <out_dir> <name>=<path>[@WIDTHxHEIGHT] ...
#   e.g. ./scripts/dashboard_shots.sh docs/dashboard_directions a=/directions/a b=/directions/b@1440x1700
# Needs the backend (port 8000) and the Vite dev server (port 5173) running. A 10-minute VIEWER token
# is minted locally and passed in the URL hash (never sent to a server); nothing is printed.
set -euo pipefail
cd "$(dirname "$0")/.."
out=${1:?out dir}; shift
mkdir -p "$out"
# Chrome when installed (headless Edge wrote no files on this laptop, 2026-11-23), else Edge
EDGE="/mnt/c/Program Files/Google/Chrome/Application/chrome.exe"
[[ -x "$EDGE" ]] || EDGE="/mnt/c/Program Files (x86)/Microsoft/Edge/Application/msedge.exe"
# TARGET=cluster: shoot the DEPLOYED dashboard (https://<server>:30800, self-signed TLS). The 10-minute VIEWER token
# is then minted inside the backend pod (its own JWT secret) and goes straight into the URL hash; never printed.
BASE=http://localhost:5173
TLS_FLAG=
if [[ "${TARGET:-local}" == cluster ]]; then
  BASE=${CLUSTER_URL:-https://43.204.183.171:30800}
  TLS_FLAG=--ignore-certificate-errors            # our own self-signed certificate (scripts/manager.sh tls)
  token=$(kubectl -n ai-manager exec deploy/ai-manager-backend -- python -c \
    'from backend.auth import make_token; print(make_token("screenshots", "viewer", 10))' 2>/dev/null | tail -1)
else
  token=$(.venv/bin/python -c 'from backend.auth import make_token; print(make_token("screenshots", "viewer", 10))')
fi
[[ -n "$token" ]] || { echo "could not mint a viewer token" >&2; exit 1; }
profile=$(mktemp -d)
for spec in "$@"; do
  name=${spec%%=*}; rest=${spec#*=}
  path=${rest%%@*}; size=1440x900; [[ $rest == *@* ]] && size=${rest#*@}
  win=$(wslpath -w "$(realpath "$out")")\\$name.png
  "$EDGE" --headless=new --disable-gpu --hide-scrollbars --no-first-run --user-data-dir="$(wslpath -w "$profile")" \
    --window-size="${size/x/,}" --virtual-time-budget=${SHOT_BUDGET_MS:-15000} --screenshot="$win" $TLS_FLAG \
    "${BASE}${path}#token=${token}" >/dev/null 2>&1 || true
  [[ -s "$out/$name.png" ]] && echo "saved $out/$name.png ($size)" || echo "FAILED $name"
done
rm -rf "$profile"
