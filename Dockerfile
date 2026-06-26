# syntax=docker/dockerfile:1.7
FROM python:3.12-slim AS base

# ----------------------------------------------------------------------------
# Environment
# ----------------------------------------------------------------------------
ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1 \
    PORT=8000

# ----------------------------------------------------------------------------
# System dependencies (curl for HEALTHCHECK)
# ----------------------------------------------------------------------------
RUN apt-get update \
 && apt-get install -y --no-install-recommends curl \
 && rm -rf /var/lib/apt/lists/*

# ----------------------------------------------------------------------------
# Non-root user
# ----------------------------------------------------------------------------
RUN groupadd --system app && useradd --system --gid app --create-home --home-dir /app app
WORKDIR /app

# ----------------------------------------------------------------------------
# Dependencies first (better layer cache)
# ----------------------------------------------------------------------------
COPY --chown=app:app requirements.txt /app/requirements.txt
RUN pip install -r /app/requirements.txt

# ----------------------------------------------------------------------------
# Application
# ----------------------------------------------------------------------------
COPY --chown=app:app app/ /app/app/

USER app

EXPOSE 8000

HEALTHCHECK --interval=30s --timeout=5s --start-period=10s --retries=3 \
    CMD curl --fail --silent http://127.0.0.1:8000/health || exit 1

# ----------------------------------------------------------------------------
# Entrypoint — uvicorn with a single worker (the app is stateless and
# investigation workloads are short). Scale by running more containers.
# ----------------------------------------------------------------------------
CMD ["uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "8000", "--proxy-headers", "--forwarded-allow-ips=*"]