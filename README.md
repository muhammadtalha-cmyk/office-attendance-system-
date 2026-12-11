# Motiongate - multi-office presence & attendance (`optimized v1`)

Face-recognition **attendance** for one or many offices: multiple cameras per office (managed live from the web UI), per-person **trails** and live same-origin camera streams, **unknown-people tracking**, **zones / lines / restricted areas** with alerts, attendance + KPIs, a **rolling video buffer** with event clips, PostgreSQL, a versioned REST API, and the Attendance React UI.

For beginner step-by-step installation from GitHub on a brand-new machine, see **[DEPLOY.md](DEPLOY.md)**.

## Quick start (5 commands)
```bash
git clone https://github.com/muhammadtalha-cmyk/office-attendance-system-.git && cd office-attendance-system-
python3 setup_env.py                                  # creates .venv-mp and .venv-app (Python 3.9-3.12)
cp .env.example .env && docker compose up -d db       # PostgreSQL 16 (or native PostgreSQL)
.venv-app/bin/python manage.py migrate                # initialize DB tables + default admin user
python3 run.py --width 640 --fps 8 --extra "-mpevery 2"
# open http://localhost:8000   login: admin / admin123   (you will be asked to change it)
```
For a quick test with the included sample clip: `python3 run.py --src tests/fixtures/video.mp4 --fast --loop`.
Needs: Python 3.9–3.12, **Go 1.22+**, **ffmpeg + ffprobe** in PATH, Docker (or native PostgreSQL). First start downloads the ~280 MB InsightFace model.
Real cameras: `python3 run.py --src "rtsp://user:pass@192.168.1.50:554/stream1" --cam lobby` or run `python3 run.py` and add cameras in **Cameras** (credentials are stored encrypted, never shown again; encode `@` in passwords as `%40`). `run.py --static ...` runs the original single-process mode.

## Performance on slow laptops (Go pipeline flags via `--extra`)
Recognition runs on the CPU, so the pipeline protects itself against frame backlog and repeat unknown storms:

| Flag | Default | What it does |
|---|---|---|
| `-hwaccel` | `auto` | ffmpeg hardware decoding (`auto`, `d3d11va`, `dxva2`, `qsv`, `cuda`, or `none`). Big CPU saving on H.264/H.265 cameras. |
| `-minface` | `36` | Faces narrower than this (px) are never sent; ArcFace is unreliable on tiny faces. |
| `-shotage` | `8` | Queued shots older than this many seconds are dropped as stale (`0` = never). |
| `-maxunknown` | `2` | Stop sending shots for a track after this many unknown/low-quality results unless its face grows ~1.4x larger (`0` = never give up). |

Also: live RTSP cameras drain queued backlog to the newest frame, gate crops run InsightFace detection at `320x320` (`MG_FAST_DET=640` restores full size; enrolment always uses `640`), and the `:8080` live monitor streams frames on a separate droppable channel from incremental gallery/recognition updates.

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
