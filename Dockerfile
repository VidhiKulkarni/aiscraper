# AI company discovery — Streamlit + APScheduler in one container (shared SQLite).
# Build:  docker build -t yourorg/ai-company-discovery:latest .
# Run:    docker run -p 8501:8501 -v discovery-data:/data yourorg/ai-company-discovery:latest

FROM python:3.12-slim-bookworm

ENV PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1 \
    PYTHONDONTWRITEBYTECODE=1 \
    STARTUPS_DB_PATH=/data/startups.db \
    DISCOVERY_DATA_DIR=/data \
    DISCOVERY_RUN_SCHEDULER=1

WORKDIR /app

RUN apt-get update && apt-get install -y --no-install-recommends \
    ca-certificates \
    && rm -rf /var/lib/apt/lists/*

COPY pyproject.toml README.md ./
COPY discovery ./discovery/
COPY streamlit_app ./streamlit_app/
COPY scheduler.py ./
COPY docker/entrypoint.sh /entrypoint.sh
RUN chmod +x /entrypoint.sh

RUN pip install --upgrade pip && pip install -e .

VOLUME ["/data"]
EXPOSE 8501

ENTRYPOINT ["/entrypoint.sh"]
