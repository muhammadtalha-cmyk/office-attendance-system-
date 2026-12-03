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

## Step 3 - Python Environments
- Status: DONE
- Ran `python3 setup_env.py`.
- Note: `cryptography 51.0.0` attempted to build from source without Rust (`cargo`/`rustc` not installed); installed prebuilt wheel (`cryptography 48.0.1`) via `--only-binary=:all:` and re-ran `python3 setup_env.py` cleanly.
- Verified `.venv-app` (`app ok`) and `.venv-mp` (`mp ok`).

## Step 4 - Download Models & Docker Image
- Status: DONE
- Verified `InsightEngine('buffalo_l')` -> `model ready`.
- `~/.insightface/models/buffalo_l` size: `325M` (contains `1k3d68.onnx`, `2d106det.onnx`, `det_10g.onnx`, `genderage.onnx`, `w600k_r50.onnx`).
- Pulled `docker.io/library/postgres:16`.

## Step 5 - Config and Databases
- Status: DONE
- Copied `.env.example` to `.env`, kept `MG_PROFILE=test`, set `MG_DEFAULT_TZ=Asia/Karachi`.
- Port `5432` was already in use by an existing container (`luna_postgres`), so configured `POSTGRES_PORT=5433` and `MG_DATABASE_URL=postgresql://motiongate:motiongate@127.0.0.1:5433/motiongate` in `.env`.
- Started `docker compose up -d db` (`motiongate-office-db-1` healthy on `127.0.0.1:5433->5432/tcp`).
- Created `motiongate_test` and `motiongate_rehearsal` databases and verified all 3 databases with `\l`.

## Step 6 - Compile the Go Code
- Status: DONE
- `go vet ./...`: passed with 0 errors.
- `go build -o motiongate .`: compiled cleanly with 0 errors.
- `go test -v ./...`: all 16 tests passed (`ok motiongate 1.071s`).
- No Go code fixes were needed.

## Step 7 - Python Tests (SQLite & PostgreSQL)
- Status: DONE
- **Fix:** `tests/golden/current_adapter.py` (`CurrentAdapter.__init__`): ensured `server.config` loads `.env` first, then cleared `MG_DATABASE_URL` (or set it to `MG_TEST_DATABASE_URL` when provided, dropping tables with `CASCADE` before `db.init_db()`). Previously, having `.env` present caused `test_golden.py` to write to the `motiongate` database and fail on the second run with `uq_people_code` (`E-A` duplicate). Reset `motiongate` DB after fixing.
- **SQLite:** 79 tests, 0 failures, 0 errors, 0 skipped + Go vet/build/test (`ALL PASSED`, 49s).
- **PostgreSQL (`motiongate_test`):** 79 tests, 0 failures, 0 errors, 0 skipped + Go vet/build/test (`ALL PASSED`, 84s).
- **Optional real-face golden:** skipped (original `motiongate-attendance-clean.zip` not provided).

## Step 8 - Rehearsal with Sample Video
- Status: DONE
- Enrolled 5 sample photos (`hassnain`, `hussain`, `person1`, `person2`, `talha`) into `motiongate_rehearsal` (`data_rehearsal/`).
- Ran `python3 run.py --src tests/fixtures/video.mp4 --loop` for 2+ minutes with zero errors or tracebacks in terminal logs.
- Browser checks (`http://localhost:8000` and `http://localhost:8080`, zero console errors):
  - Dashboard shows `talha` arriving with enrolled + capture photos; People shows all 5 with photos.
  - Attendance shows `1 present (1 late)`; Person page (`/people/5`) shows Trail and Last seen.
  - KPIs page opened cleanly; `:8080` pipeline monitor showed live video with green detection box and best-shot thumbnails.
  - Caught & fixed `.env` `MG_DEFAULT_TZ` trailing inline comment (`# ...`) which `server/config.py` passed verbatim into `offices.timezone` (cleaned `.env` and updated `motiongate_rehearsal`).
- **Measured 60s CPU% and RSS (1 camera):**
  - `motiongate` (Go): CPU% avg `12.3%` (max `75.4%`), RSS avg `30.7 MB` (max `50.6 MB`; snapshot `50.6 MB`, `24.2%` CPU)
  - `mediapipe_service.py`: CPU% avg `64.5%` (max `72.5%`), RSS avg `419.5 MB` (max `435.3 MB`)
  - `server.app` (Python): CPU% avg `70.1%` (max `421.8%` during inference bursts), RSS avg `1356.6 MB` (max `1365.7 MB`)

## Step 9 - One-Command Tools
- Status: DONE
- Created `scripts/set_stream.py` (49 lines), `start_demo.sh`, and `stop_demo.sh` (`DEMO_RUNBOOK.md` scheduled in Step 13).
- Verified `set_stream.py` with `rtsp://127.0.0.1:1/none` -> printed `FAIL` and exited with code `1` without saving.
- Verified `set_stream.py` with `tests/fixtures/video.mp4` (in rehearsal DB) -> printed `OK (478x850, 113 ms)` and `Saved.`. Demo DB `motiongate` remains clean with zero cameras.

## Step 10 - Rehearsal with Fake RTSP Stream (MediaMTX)
- Status: DONE
- Downloaded MediaMTX `v1.22.1` (`darwin_amd64`) and published `tests/fixtures/video.mp4` via `ffmpeg` (`-g 30 -keyint_min 30 -sc_threshold 0 -rtsp_transport tcp`) to `rtsp://127.0.0.1:8554/test`.
- Started `./start_demo.sh rehearsal` and ran `set_stream.py "rtsp://127.0.0.1:8554/test" --code gate` (`OK 478x850, 1410 ms`).
- Verified:
  - Cameras page shows `gate` `online`, live snapshot on `/cameras/1`, and dashboard updates with live recognitions.
  - Segments written every ~10s in `recordings_rehearsal/main/gate/*.mp4`.
  - Recordings page "Play from here" plays and seeks (`206 Partial Content`); "Save event clip" reaches `ready` within ~30s and plays.
  - Hot-reload: changed `fps` to `12` (restarted only `gate`), unticked `enabled` (stopped), re-enabled (restarted and came back `online`).
  - Reconnect: stopped MediaMTX -> pipeline logged `stream dropped ... reconnecting in 3s`; restarted MediaMTX + publisher -> recovered automatically.
  - Updated via `set_stream.py "rtsp://127.0.0.1:8554/test" --fps 10` -> updated `fps=10` without creating a duplicate camera.
