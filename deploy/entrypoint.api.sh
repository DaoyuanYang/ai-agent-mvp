#!/bin/sh
set -eu

: "${DATABASE_URL:?DATABASE_URL is required}"

alembic upgrade head

# Best effort: the read-only role may not exist in local/dev setups.
python -m scripts.grant_readonly || echo "grant_readonly skipped"

exec uvicorn app.main:app \
  --host 0.0.0.0 \
  --port "${API_PORT:-8000}" \
  --workers "${API_WORKERS:-2}" \
  --proxy-headers \
  --forwarded-allow-ips "*"
