# Motiongate - multi-office presence & attendance

Face-recognition **attendance** for one or many offices, evolved from the original single-gate system: multiple offices, multiple cameras per office (managed live from the web UI), per-person **trails** and "last seen on camera X at T", **unknown-people tracking**, **zones / lines / restricted areas** with alerts, attendance + KPIs, a **rolling video buffer** with event clips, PostgreSQL, a versioned REST API and a lightweight web UI.

> **Read first - verification status.** This version was built in a sandbox with no Go compiler, PostgreSQL, InsightFace model or browser. The Python side is covered by 79 passing tests (SQLite backend) and the recorder was tested with real ffmpeg. **The Go code (about 1,260 new lines) has never been compiled or run, the PostgreSQL driver path has never been executed, and the real-face accuracy golden has not been recorded.** Run `python tests/run_all.py` on your machine before trusting it, then see `PLAN.md`, `docs/LIMITATIONS.md`, `docs/BENCHMARK.md`. Recognition logic is unchanged (see Accuracy).

## Quick start (5 commands)
```bash
python setup_env.py                                   # creates .venv-mp and .venv-app (Python 3.9-3.12; syntax-scanned for 3.9, only run on 3.12)
cp .env.example .env && docker compose up -d db       # PostgreSQL 16 (or "Native PostgreSQL" below)
python tests/run_all.py                               # verify this machine (python tests + go vet/build/test + golden)
python run.py --src tests/fixtures/video.mp4 --fast   # a recorded video as camera "gate"; add --loop to repeat
# open http://localhost:8000   login: admin / admin123   (you must change it at first login - do it)
```
Needs: Python 3.9-3.12, **Go 1.22+**, **ffmpeg + ffprobe** in PATH, Docker (or a native PostgreSQL). First start downloads the ~280 MB InsightFace model.
Real cameras: `python run.py --src "rtsp://user:pass@192.168.1.50:554/stream1" --cam lobby` or just `python run.py` and add cameras in **Cameras** (credentials are stored encrypted, never shown again). `run.py --static ...` runs the original single-process mode.

| URL | What |
|---|---|
| http://localhost:8000 | dashboard, UI, `/api/v1`, `/api/v1/docs`, `/api/v1/openapi.json`, `/health` |
| http://localhost:8080 | Go pipeline live monitor (as before) |
| 127.0.0.1:5432 | PostgreSQL (compose; local only) |
| 127.0.0.1:6060 | Go pprof, only with `--pprof` |

Default credentials: web `admin` / `admin123` (forced change), PostgreSQL `motiongate` / `motiongate` (local compose only - change in `.env` for anything else).

## Platforms
Windows, macOS, Linux (`python run.py`). On Windows use `py -3.12`, install Go and ffmpeg, and `tzdata` comes from `requirements-app.txt`. Native PostgreSQL: install PostgreSQL 14+, then `createuser motiongate -P; createdb -O motiongate motiongate` and set `MG_DATABASE_URL=postgresql://motiongate:<pw>@127.0.0.1:5432/motiongate` in `.env`.

## Profiles and retention (`MG_PROFILE`, all values overridable by environment)
| Setting | `test` (default) | `prod` example |
|---|---|---|
| `BUFFER_SECONDS` (rolling video per camera) | **300** | 3600 |
| `CLIP_RETENTION_SECONDS` | 300 | 604800 |
| `SIGHTING_RETENTION_DAYS` | 1 | 90 |
| `UNKNOWN_RETENTION_HOURS` | 1 | 72 |
| `SEG_SECONDS` / `SNAPSHOT_INTERVAL_S` / `CAMERA_POLL_S` | 10 / 3 / 5 | 10 / 5 / 5 |
| `DISK_MIN_FREE_GB` | 2 | 20 |

## What it does
* **Offices & cameras** - per-office time zone and rules; camera roles drive attendance: `entry` = check-in, `exit` = check-out, `inside` = trail only, `restricted` = alerts. Add/edit/disable live; "Test connection" grabs one frame.
* **Trails** - every sighting with camera and time; person page timeline; *Who is where*; last-seen is O(1).
* **Unknown people** - clustered into "Unknown #N", with trails; promote to a person (their faces join the gallery), merge, delete; auto-expire.
* **Zones** - draw polygons/lines on the live snapshot; enter/exit/dwell, crossing in/out, restricted areas (allowed people/departments/hours) with alerts, cool-down, webhook and a linked clip.
* **Attendance & KPIs** - automatic + manual (reason required, audited), lateness in office time, hours on site, headcount now, entries/exits per hour, dwell per zone, camera uptime, recognition quality, alerts by type, busiest hours; CSV exports.
* **Video** - rolling stream-copy buffer inside the same ffmpeg process (one RTSP connection, one decode), event clips, cleanup, disk guard, range playback.
* **REST API** `/api/v1`, tokens, roles + office scoping, OpenAPI.

## Accuracy (Priority A)
Thresholds, voting, margin, best-shot selection and the embedding format are untouched (`server/service.py` keeps the original code; only tables, office/time-zone context and post-decision hooks changed). `tests/golden_test.py` replays a 24-decision scenario recorded from the **original** code and requires identical results; see `tests/golden/README.md`. The real-photo golden is a script you run once on a machine with InsightFace.

## Layout
`server/` Python (app, service, api_v1, ui_*, internal, events, sightings, unknowns, zones, alerts, kpis, clips, cameras, maintenance, db) · `migrations/` SQL · `*.go` pipeline (+ new: `supervisor`, `zones`, `events`, `recorder`, `hooks`, `apiclient`, `pprof`) · `manage.py` admin CLI · `tests/` · `bench/` · `docs/` (ARCHITECTURE, SCHEMA, API, DECISIONS, BENCHMARK, LIMITATIONS, RUNBOOK) · `scripts/`.

`manage.py`: `migrate`, `migrate-from-sqlite`, `import-cameras`, `enroll-bulk`, `create-admin`, `cleanup`.
Tests: `python tests/run_all.py` (or `python -m unittest discover -s tests`); against PostgreSQL: `MG_TEST_DATABASE_URL=postgresql://... python tests/run_all.py` (**drops and recreates the tables in that database**).

## Security notes
Passwords hashed; forced first-login change; CSRF on forms and cookie-auth API writes; login lockout (5 tries / 5 min); API tokens hashed; camera URLs encrypted with a key derived from `data/secret.key` (back it up, never commit it); the internal API is localhost + token only (do not proxy `/api/internal/*`); sessions `HttpOnly`/`SameSite=Lax`. Details and gaps: `docs/RUNBOOK.md`, `docs/LIMITATIONS.md`.

Note: the optional SQLite dev mode needs SQLite >= 3.35 (`RETURNING`); PostgreSQL has no such requirement.
