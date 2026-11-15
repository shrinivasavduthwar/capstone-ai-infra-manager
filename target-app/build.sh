#!/usr/bin/env bash
# Build (and push) target-app images (linux/amd64). Only the tags you name are built:
# every tag is built from the CURRENT main.py, so rebuilding an old tag would change it.
#   ./build.sh v1.1                build + push v1.1
#   ./build.sh --no-push v1.1      build only (local testing)
# Tags: v1 v2-broken v1-leaky v1-vulnerable (built from the v1 code, commit 2800eeb and
# earlier; do not rebuild them now) and v1.1 (blocklist + async /health).
set -euo pipefail
cd "$(dirname "$0")"

# DOCKERHUB_USER comes from ../.env (gitignored)
set -a; source ../.env; set +a
: "${DOCKERHUB_USER:?set DOCKERHUB_USER in .env}"

REPO="$DOCKERHUB_USER/web"
OLD_BASE="python:3.8-slim-buster"   # EOL base so Trivy reports real CVEs
PUSH=true
[[ "${1:-}" == "--no-push" ]] && { PUSH=false; shift; }
[[ $# -gt 0 ]] || { sed -n '2,8p' "$0"; exit 1; }

build() {  # build <tag> [extra docker build args...]
  local tag=$1; shift
  echo "==> building $REPO:$tag"
  docker build --platform linux/amd64 -t "$REPO:$tag" "$@" .
}

for tag in "$@"; do
  case "$tag" in
    v1|v1.1)       build "$tag" --build-arg APP_VERSION="$tag" ;;
    v2-broken)     build v2-broken --build-arg APP_VERSION=v2-broken --build-arg CRASH_ON_START=true ;;
    v1-leaky)      build v1-leaky --build-arg APP_VERSION=v1-leaky ;;
    v1-vulnerable) build v1-vulnerable --build-arg APP_VERSION=v1-vulnerable --build-arg BASE_IMAGE="$OLD_BASE" \
                         --build-arg REQS=requirements-old.txt ;;
    *) echo "unknown tag $tag"; exit 1 ;;
  esac
done

if $PUSH; then
  for tag in "$@"; do
    echo "==> pushing $REPO:$tag"
    docker push "$REPO:$tag"
  done
fi
echo "done"
