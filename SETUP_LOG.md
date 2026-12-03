# Motiongate Office - Setup & Rehearsal Log

## Step 0 - Environment & Answers
- **Operating System:** macOS 26.7.3 (`x86_64`) (confirmed by user)
- **Demo Site Time Zone (IANA):** `Asia/Karachi` (default; user clock is `PKT +0500`, no override provided)
- **Demo People Photos:** User stated photos will be added later, and placed `test.jpeg` in the project root as `test` to optionally enroll.
- **Original Zip (`motiongate-attendance-clean.zip`):** Not provided (optional; skipping optional real-face golden comparison unless needed).

## Step 1 - Unzip and Read
- Status: DONE
- Verified directory layout (`run.py`, `manage.py`, `setup_env.py`, `docker-compose.yml`, `*.go`, `server/`, `tests/`).
- Read `README.md`, `PLAN.md`, `docs/RUNBOOK.md`, `docs/LIMITATIONS.md`.
- Initialized git repository with initial commit `as delivered`.

## Step 2 - Prerequisites
- Status: DONE
- `python3 --version`: `Python 3.12.0` (`python` command not in PATH; `python3` is Python 3.12.0, also `python3.11` available)
- `go version`: `go version go1.26.5 darwin/amd64`
- `ffmpeg -version`: `ffmpeg version 9.0.1`
- `ffprobe -version`: `ffprobe version 9.0.1`
- `docker --version`: `Docker version 29.6.2, build dfc4efb`
- `docker compose version`: `Docker Compose version v5.3.1`
- Started Docker Desktop (`open -a Docker`) and verified `docker info` succeeds.
