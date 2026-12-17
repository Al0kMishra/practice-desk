#!/usr/bin/env bash
# Starts the background worker (separate process, so OCR never blocks API requests)
# and the API/web server. Used by the Docker image and for local runs.
#
# If either process exits, the other is stopped and the script exits non-zero, so the container
# restarts (restart policy) instead of serving uploads that no worker will ever process.
set -uo pipefail
ROOT="$(cd "$(dirname "$0")/.." && pwd)"
cd "$ROOT/backend"
export FIXTURES_DIR="${FIXTURES_DIR:-$ROOT/fixtures}"
export EMBEDDED_WORKER=0
PORT="${PORT:-8000}"
# Only these addresses may set X-Forwarded-For / X-Forwarded-Proto. Anything wider lets a client
# spoof its IP and dodge the per-IP login rate limit. Set it to your reverse proxy's address
# (the Oracle Cloud compose file sets the Caddy container's fixed IP). Set it to an empty value to trust
# no proxy at all, for example behind a forwarder whose header handling is unknown (Codespaces).
FORWARDED_ALLOW_IPS="${FORWARDED_ALLOW_IPS-127.0.0.1}"

python -m app.jobs.worker &
WORKER_PID=$!
python -m uvicorn app.main:app --host "${HOST:-0.0.0.0}" --port "$PORT" \
    --proxy-headers --forwarded-allow-ips="$FORWARDED_ALLOW_IPS" &
API_PID=$!

stop() { kill -TERM "$WORKER_PID" "$API_PID" 2>/dev/null || true; wait 2>/dev/null; }
trap 'stop; exit 0' TERM INT

wait -n "$WORKER_PID" "$API_PID"
status=$?
if kill -0 "$WORKER_PID" 2>/dev/null; then who=api; else who=worker; fi
echo "start.sh: the $who process exited (status $status); stopping so the container restarts" >&2
stop
exit $(( status == 0 ? 1 : status ))
