# PLAN - final state

✅ done and verified in the authoring sandbox · 🟡 written; part of it could not be verified there · ⏭ skipped

**Sandbox limits:** no Go toolchain, no PostgreSQL/psycopg, no InsightFace model, no browser, no network, 1 vCPU.

| # | Phase | Status | Verified | NOT verified (do on the target machine) |
|---|---|---|---|---|
| 0 | Baseline, golden, benchmark, Go compile check | 🟡 | git baseline; differential golden recorded from the original code (24 decisions); Python/MediaPipe/ffmpeg baselines measured; original smoke green | `go vet/build` of the original; real-face golden; Go CPU/RSS/latency baselines |
| 1 | PostgreSQL + port | 🟡 | schema + dual-backend layer on SQLite; ported service identical to the original (golden + 4 mutations); migrate-from-sqlite faithful & idempotent | **PostgreSQL driver path never executed** (run the suite with `MG_TEST_DATABASE_URL`) |
| 2 | Offices, cameras, scoping, supervisor | 🟡 | CRUD UI/API, encrypted credentials, scoping, `/api/internal/cameras` ETag + change signalling | Go `supervisor.go` + hot-reload **not compiled/run** (diff logic has a Go unit test, unrun) |
| 3 | Recorder, janitor, clips | ✅/🟡 | real ffmpeg: names, spacing, janitor safety, export, retention, truncation, CPU cost | Go side (`recorder.go`, SIGINT/mpegts fallback) not compiled; browser playback not exercised |
| 4 | Sightings, last-seen, trails, attendance, KPIs | ✅ | multi-camera trail/last-seen, time zones/day boundary, roles, KPI hand-computed values | - |
| 5 | Unknown clustering | ✅ | same unknown on 2 cameras -> one cluster, promote/merge/expiry | real-face behaviour of the 0.50 threshold |
| 6 | Zones, crossing, alerts | 🟡 | geometry both directions + debounce, restricted rules, grace/back-fill, cool-down, linked clip, webhook hook | Go zone engine + batcher **not compiled/run**; zone-editor canvas JS never run in a browser |
| 7 | REST API + OpenAPI + tokens | ✅ | contract test (docs == routes), authorisation matrix, secrets, pagination, CSRF | - |
| 8 | Unattended objects | ⏭ | skipped (experimental, off by default) | designed in `docs/LIMITATIONS.md` |
| 9 | Hardening + docs | ✅ | 79 Python tests, mutation checks, docs | final-report budget items that need Go |

Accuracy guard: `tests/golden_test.py` (identical to the original), run after the port and again with the production hooks attached.
