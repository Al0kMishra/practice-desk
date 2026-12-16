#!/usr/bin/env bash
# Starts the background worker (separate process, so OCR never blocks API requests)
# and the API/web server. Used by the Docker image and for local runs.
set -euo pipefail
ROOT="$(cd "$(dirname "$0")/.." && pwd)"
cd "$ROOT/backend"
export FIXTURES_DIR="${FIXTURES_DIR:-$ROOT/fixtures}"
export EMBEDDED_WORKER=0
PORT="${PORT:-8000}"

python -m app.jobs.worker &
WORKER_PID=$!
trap 'kill $WORKER_PID 2>/dev/null || true' EXIT TERM INT

exec_status=0
python -m uvicorn app.main:app --host "${HOST:-0.0.0.0}" --port "$PORT" --proxy-headers --forwarded-allow-ips='*' || exec_status=$?
exit $exec_status
