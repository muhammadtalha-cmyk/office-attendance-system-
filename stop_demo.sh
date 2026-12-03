#!/usr/bin/env bash
set -euo pipefail

# Send SIGINT (Ctrl+C equivalent) to run.py so it cleanly terminates child processes.
pkill -INT -f "python3 run.py" 2>/dev/null || true
pkill -INT -f "run.py" 2>/dev/null || true
sleep 2

# Ensure no orphaned pipeline processes remain; leave the db container running.
pkill -TERM -f "mediapipe_service\.py|server\.app|motiongate -mp" 2>/dev/null || true
echo "Motiongate processes stopped (PostgreSQL container left running)."
