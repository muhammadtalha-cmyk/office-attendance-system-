# Changelog

## Phase 9 - hardening, docs
* Failure-handling tests (503 instead of a crash when the DB is down), mutation-checked tests, `tests/run_all.py`, `scripts/golint_lite.py`, docs (README, ARCHITECTURE, SCHEMA, API, DECISIONS, BENCHMARK, LIMITATIONS, RUNBOOK).
## Phase 8 - SKIPPED (experimental, off by default): see docs/LIMITATIONS.md.
## Phase 7 - REST API
* `/api/v1` (53 operations), tokens (SHA-256 at rest, shown once), roles + office scoping on every endpoint, standard error format, cursor pagination, OpenAPI 3 generated from the same registry that registers the routes (contract test), `docs/API.md` generated.
## Phase 6 - zones, alerts
* Zone editor (canvas), zone CRUD with validation, Go zone engine (foot point, polygon/line, debounce, dwell) mirrored by `server/zones.py`, batched event ingest (idempotent batches), restricted-zone rules (people/departments/hours), unidentified grace + back-fill, alert engine (cool-down, webhook, SMTP hook, linked clip), alert inbox.
## Phase 5 - unknown people
* Clustering with its own threshold, running-mean centroid, member cap, promote (new/existing) / merge / delete, retention.
## Phase 4 - presence
* Debounced sightings, `person_last_seen`, trails (camera lanes), who-is-where, role-aware attendance in the office time zone, auto check-out, manual marks, KPIs (+CSV).
## Phase 3 - recording
* Single-process dual-output ffmpeg (verified), rolling buffer janitor, segment validation, clip export (stream copy), disk guard, range playback, time-based seek.
## Phase 2 - offices, cameras, supervisor
* Offices (time zone each), camera CRUD with Fernet-encrypted credentials, role/office scoping, `/api/internal/cameras` (ETag), Go supervisor with hot-reload diff, heartbeat, uptime, snapshots.
## Phase 1 - PostgreSQL
* Migrations 001-004, dual-backend DB layer, ported recognition service (golden-identical), UI port, `manage.py` (migrate, migrate-from-sqlite, import-cameras, enroll-bulk, create-admin, cleanup), docker-compose, `.env.example`.
## Phase 0 - baseline
* Original committed unchanged (`ef274f4`); fixtures moved to `tests/fixtures/`; differential golden recorded from the original; benchmarks; original smoke test green. Not possible here: `go vet/build`, real-face golden, Go CPU/RSS baseline.
