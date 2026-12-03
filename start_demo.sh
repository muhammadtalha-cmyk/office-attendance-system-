#!/usr/bin/env bash
set -euo pipefail
cd "$(dirname "$0")"

if [[ "${1:-}" == "rehearsal" ]]; then
  export MG_DATABASE_URL="postgresql://motiongate:motiongate@127.0.0.1:5433/motiongate_rehearsal"
  export MG_DATA_DIR="data_rehearsal"
  export MG_RECORDINGS_DIR="recordings_rehearsal"
  export MG_CLIPS_DIR="clips_rehearsal"
  echo "Mode: REHEARSAL ($MG_DATA_DIR)"
else
  echo "Mode: DEMO"
fi

docker compose up -d db

echo "Waiting for PostgreSQL to become healthy..."
for i in $(seq 1 30); do
  if docker compose ps db 2>/dev/null | grep -q "healthy"; then
    break
  fi
  if [[ "$i" -eq 30 ]]; then
    echo "ERROR: PostgreSQL did not become healthy within 60s." >&2
    exit 1
  fi
  sleep 2
done

echo "Dashboard URL: http://localhost:8000"
exec python3 run.py
