# syntax=docker/dockerfile:1

# ── build ───────────────────────────────────────────────────────────────────
FROM python:3.12-slim AS build

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1

WORKDIR /build

# Build toolchain lives only in this stage and never ships in the final image.
RUN apt-get update && apt-get install -y --no-install-recommends \
        build-essential libpq-dev \
    && rm -rf /var/lib/apt/lists/*

COPY requirements.txt .
RUN python -m venv /opt/venv \
    && /opt/venv/bin/pip install --no-cache-dir -r requirements.txt

# Warm the tiktoken BPE cache at build time. Without it the first request in a
# fresh container makes an outbound download, which fails on a locked-down
# egress policy and silently drops token counting to an approximation.
ENV TIKTOKEN_CACHE_DIR=/opt/tiktoken
RUN mkdir -p /opt/tiktoken \
    && /opt/venv/bin/python -c "import tiktoken; tiktoken.get_encoding('o200k_base')" \
    || echo "warning: could not pre-cache tiktoken; token counts will be approximate"

# ── runtime ─────────────────────────────────────────────────────────────────
FROM python:3.12-slim AS runtime

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PATH="/opt/venv/bin:$PATH" \
    TIKTOKEN_CACHE_DIR=/opt/tiktoken \
    UPLOAD_DIR=/data/uploads

RUN apt-get update && apt-get install -y --no-install-recommends \
        libpq5 curl \
    && rm -rf /var/lib/apt/lists/* \
    && useradd --create-home --uid 10001 luna

COPY --from=build /opt/venv /opt/venv
COPY --from=build /opt/tiktoken /opt/tiktoken

WORKDIR /app
COPY --chown=luna:luna . .

RUN mkdir -p /data/uploads && chown -R luna:luna /data/uploads /app

# Never run as root: a container escape should not land on uid 0.
USER luna

EXPOSE 8000

HEALTHCHECK --interval=30s --timeout=5s --start-period=20s --retries=3 \
    CMD curl -fsS http://localhost:8000/health || exit 1

# Migrations deliberately do NOT run here. With more than one instance every
# replica would race `alembic upgrade head` on startup. Run them as a separate
# release step (see infra/cloudbuild.yaml) or `make migrate` locally.
CMD ["sh", "-c", "exec uvicorn app.main:app --host 0.0.0.0 --port ${PORT:-8000} --workers ${WEB_CONCURRENCY:-2} --timeout-graceful-shutdown 30 --no-access-log"]
