# syntax=docker/dockerfile:1.7
# ai-manager image (plan a): agent loop + backend API + built dashboard + trivy binary.
# PRIVATE registry only (shrinivas02/ai-manager is a private Docker Hub repo): the image contains the code and the
# trained models (ml/models, git-ignored). It never contains secrets: .env / *.env are excluded (.dockerignore);
# every secret comes from the Kubernetes Secret ai-manager/manager-secrets at run time.
#   .venv/bin/python scripts/venv_wheels.py wheels/          (repack the local venv: offline, same versions)
#   docker build --build-context wheels=wheels -t shrinivas02/ai-manager:<git-sha> .   (from ai-infra-manager/)
# Python packages are installed OFFLINE from those wheels (the venv every test runs against), through a BuildKit
# bind mount: they are never an image layer and nothing is downloaded from PyPI.

FROM node:22.12-bookworm-slim AS dashboard
WORKDIR /f
COPY frontend/package.json frontend/package-lock.json ./
RUN npm ci --no-audit --no-fund
COPY frontend/ ./
RUN npm run build

FROM aquasec/trivy:0.76.2 AS trivy

FROM python:3.12-slim-bookworm
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 PIP_NO_CACHE_DIR=1
RUN useradd --uid 10001 --create-home app
WORKDIR /app
COPY requirements.txt .
RUN --mount=type=bind,from=wheels,target=/wheels \
    pip install --no-index --find-links /wheels -r requirements.txt
COPY --from=trivy /usr/local/bin/trivy /usr/local/bin/trivy
COPY --chown=10001:10001 . .
COPY --from=dashboard --chown=10001:10001 /f/dist /app/frontend/dist
RUN mkdir -p /app/.cache && chown 10001:10001 /app/.cache
USER 10001
CMD ["python", "-m", "agents.loop", "--mode", "recommend"]
