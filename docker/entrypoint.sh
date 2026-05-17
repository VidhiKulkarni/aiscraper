#!/bin/sh
set -e
# If DATABASE_URL is set, we use Postgres and do not require a disk for SQLite.
# Otherwise we default to a writable /data directory for SQLite + downloads.
if [ -n "${DATABASE_URL:-}" ]; then
  export STARTUPS_DB_PATH="${DATABASE_URL}"
else
  mkdir -p "${DISCOVERY_DATA_DIR:-/data}"
  export STARTUPS_DB_PATH="${STARTUPS_DB_PATH:-/data/startups.db}"
  export DISCOVERY_DATA_DIR="${DISCOVERY_DATA_DIR:-/data}"
fi

PORT="${PORT:-8501}"

if [ "${DISCOVERY_RUN_SCHEDULER:-1}" = "1" ]; then
  streamlit run streamlit_app/Home.py \
    --server.port "$PORT" \
    --server.address 0.0.0.0 \
    --server.headless true \
    --server.enableCORS false \
    --server.enableXsrfProtection false \
    --browser.gatherUsageStats false &
  exec python scheduler.py
else
  exec streamlit run streamlit_app/Home.py \
    --server.port "$PORT" \
    --server.address 0.0.0.0 \
    --server.headless true \
    --server.enableCORS false \
    --server.enableXsrfProtection false \
    --browser.gatherUsageStats false
fi
