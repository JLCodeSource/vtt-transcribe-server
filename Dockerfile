# Multi-stage Dockerfile for vtt-transcribe-server (API and API+UI images)
# The core transcription package (vtt-transcribe) is installed from PyPI as a dependency,
# resolved in uv.lock. The CLI image lives in the public core repo.
#
# Targets:
#   api     FastAPI server only (the frontend ships separately as its own nginx image, see frontend/Dockerfile)
#   api-ui  same server with the built frontend bundled in and served at / (single container)
# Build arg SYNC_ARGS adds extras to `uv sync`; the default (empty) is the lean OpenAI-only image. For the key-free local
# engine (faster-whisper + local translation; bigger image):  --build-arg SYNC_ARGS="--extra local"
# Build arg CORE_REF: empty (default) keeps core from PyPI as locked; a git ref (branch, tag or SHA, e.g. `main`) installs
# vtt-transcribe from https://github.com/JLCodeSource/vtt-transcribe at that ref instead (edge builds, see edge.yml).
# Build args BUILD_SHA / CORE_SHA are only reported (GET /health, image env); they default to "unknown".
# Diarization is sherpa-onnx (CPU, ~46 MB models fetched on first use, no torch, no token).

# Build stage: resolve and install dependencies into /opt/venv
FROM python:3.12-slim@sha256:5b5fe805d367f8f5a359ded6ab2652b7f9a206453ee6ee789c0045ba6ec15016 AS builder

WORKDIR /app

RUN pip install --no-cache-dir uv

# The web UI reaches the image through the api-ui stage below, not through the wheel
ENV UV_PROJECT_ENVIRONMENT=/opt/venv \
    UV_LINK_MODE=copy \
    VTT_ALLOW_NO_UI=1

# Dependency layer (cached until pyproject.toml / uv.lock change)
COPY pyproject.toml uv.lock README.md ./
ARG SYNC_ARGS=""

RUN uv sync --frozen --no-dev --no-install-project ${SYNC_ARGS}

# Project source
COPY hatch_build.py ./
COPY vtt_server ./vtt_server
RUN uv sync --frozen --no-dev --no-editable ${SYNC_ARGS}

# Optional: replace the locked PyPI core with a git ref (git is installed only for this step)
ARG CORE_REF=""
RUN if [ -n "${CORE_REF}" ]; then \
        apt-get update && apt-get install -y --no-install-recommends git ca-certificates \
        && rm -rf /var/lib/apt/lists/* \
        && extras=sherpa && case "${SYNC_ARGS}" in *local*) extras=sherpa,local;; esac \
        && uv pip install --python /opt/venv/bin/python --reinstall-package vtt-transcribe \
            "vtt-transcribe[${extras}] @ git+https://github.com/JLCodeSource/vtt-transcribe@${CORE_REF}"; \
    fi

# Runtime stage: minimal image with only runtime dependencies
FROM python:3.12-slim@sha256:5b5fe805d367f8f5a359ded6ab2652b7f9a206453ee6ee789c0045ba6ec15016 AS base

# Configurable UID for non-root user (default 1000 for typical Linux desktops)
ARG USER_UID=1000

# Runtime system dependencies: curl for healthchecks only. ffmpeg is NOT installed from apt (Debian's pulls in
# ~450 MB of codec/GPU libraries); the static build bundled with imageio-ffmpeg (a direct dependency in pyproject.toml) is
# linked onto PATH in the api stage instead.
RUN apt-get update && apt-get install -y --no-install-recommends \
    curl \
    && rm -rf /var/lib/apt/lists/*

RUN useradd -m -u "$USER_UID" vttuser

ENV PATH="/opt/venv/bin:$PATH"
ENV PYTHONUNBUFFERED=1
# sherpa diarization models (~46 MB) are downloaded once on first use; mount a volume here to keep them
ENV VTT_MODEL_DIR=/app/models
# uploaded audio kept per job for speaker sample clips (deleted with the job)
ENV VTT_DATA_DIR=/app/jobs

# ============================================================================
# API Target - for FastAPI server
# ============================================================================
FROM base AS api

# What is running, shown by GET /health and the edge environment
ARG BUILD_SHA="unknown"
ARG CORE_SHA="unknown"
ENV BUILD_SHA=${BUILD_SHA} \
    CORE_SHA=${CORE_SHA}

COPY --from=builder /opt/venv /opt/venv

# core and the speaker-clip endpoint call a plain `ffmpeg`; reuse the static binary already in the venv
RUN ln -s /opt/venv/lib/python3.*/site-packages/imageio_ffmpeg/binaries/ffmpeg-* /usr/local/bin/ffmpeg && ffmpeg -version | head -1

RUN mkdir -p /app/uploads /app/logs /app/models /app/jobs && \
    chown -R vttuser:vttuser /app

WORKDIR /app
USER vttuser

EXPOSE 8000

# Rate limits key on the client address. uvicorn reads X-Forwarded-For only from the addresses in FORWARDED_ALLOW_IPS,
# so behind a reverse proxy set it to the proxy's address (never "*", which lets any client choose its own address).
ENV FORWARDED_ALLOW_IPS=127.0.0.1

CMD ["uvicorn", "vtt_server.app:app", "--host", "0.0.0.0", "--port", "8000", "--proxy-headers"]

# ============================================================================
# Frontend build (only used by the api-ui target)
# ============================================================================
FROM node:26-alpine@sha256:0b8e30cad39525bc7475b098af04fae90f37a981945a51bc129288087ec9129f AS web-builder
WORKDIR /web
COPY frontend/package.json frontend/package-lock.json ./
RUN npm ci
COPY frontend/ ./
RUN npm run build

# ============================================================================
# API + bundled UI - single container
# ============================================================================
FROM api AS api-ui
COPY --from=web-builder /web/dist /app/static
ENV VTT_STATIC_DIR=/app/static
