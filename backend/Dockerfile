FROM python:3.13-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    UV_LINK_MODE=copy

WORKDIR /app

# Install sqlite3 CLI (for safe hot backups) and curl
RUN apt-get update \
    && apt-get install -y --no-install-recommends sqlite3 ca-certificates \
    && rm -rf /var/lib/apt/lists/*

# Copy uv binary from official image
COPY --from=ghcr.io/astral-sh/uv:latest /uv /usr/local/bin/uv

COPY pyproject.toml .python-version ./
COPY app ./app

RUN uv sync --no-dev

# Persistent SQLite volume mount point
RUN mkdir -p /data
ENV DB_PATH=/data/options_radar.db

EXPOSE 8000

# Single worker is REQUIRED so APScheduler runs each scheduled job exactly once
CMD ["uv", "run", "--no-dev", "uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "8000", "--workers", "1"]
