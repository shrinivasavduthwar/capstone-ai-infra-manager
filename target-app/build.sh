#!/usr/bin/env bash
# Build and push all target-app images (linux/amd64).
# Usage: ./build.sh            build + push
#        ./build.sh --no-push  build only (for local testing)
set -euo pipefail
cd "$(dirname "$0")"

# DOCKERHUB_USER comes from ../.env (gitignored)
set -a; source ../.env; set +a
: "${DOCKERHUB_USER:?set DOCKERHUB_USER in .env}"

REPO="$DOCKERHUB_USER/web"
OLD_BASE="python:3.8-slim-buster"   # EOL base so Trivy reports real CVEs
PUSH=true
[[ "${1:-}" == "--no-push" ]] && PUSH=false

build() {  # build <tag> [extra docker build args...]
  local tag=$1; shift
  echo "==> building $REPO:$tag"
  docker build --platform linux/amd64 -t "$REPO:$tag" "$@" .
}

build v1            --build-arg APP_VERSION=v1
build v2-broken     --build-arg APP_VERSION=v2-broken --build-arg CRASH_ON_START=true
build v1-leaky      --build-arg APP_VERSION=v1-leaky
build v1-vulnerable --build-arg APP_VERSION=v1-vulnerable --build-arg BASE_IMAGE="$OLD_BASE" \
                    --build-arg REQS=requirements-old.txt

if $PUSH; then
  for tag in v1 v2-broken v1-leaky v1-vulnerable; do
    echo "==> pushing $REPO:$tag"
    docker push "$REPO:$tag"
  done
fi
echo "done"
