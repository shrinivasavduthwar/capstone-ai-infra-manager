# One Dockerfile for every tag.
#   BASE_IMAGE      normal: current slim Python; vulnerable: an old EOL base (pip only, no apt)
#   CRASH_ON_START  "true" bakes the crash flag into the image (v2-broken)
#   REQS            requirements file (requirements-old.txt for the vulnerable image)
ARG BASE_IMAGE=python:3.12-slim
FROM ${BASE_IMAGE}

ARG REQS=requirements.txt
ARG APP_VERSION=v1
ARG CRASH_ON_START=false
ENV APP_VERSION=${APP_VERSION} \
    CRASH_ON_START=${CRASH_ON_START} \
    DATA_DIR=/data \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1

WORKDIR /app
COPY ${REQS} requirements.txt
RUN pip install -r requirements.txt

COPY main.py .

# Non-root user with a numeric UID so Kubernetes runAsNonRoot can verify it.
RUN useradd --uid 10001 --no-create-home --shell /usr/sbin/nologin app \
    && mkdir -p /data && chown 10001:10001 /data
USER 10001

EXPOSE 8000
CMD ["uvicorn", "main:app", "--host", "0.0.0.0", "--port", "8000"]
