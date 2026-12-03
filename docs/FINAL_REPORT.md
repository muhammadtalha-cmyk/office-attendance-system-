# Final report

## 1. Phases
| # | Phase | Result |
|---|---|---|
| 0 | Baseline, golden, benchmark, Go compile check | **Partly.** Done: git baseline, fixtures moved, differential golden recorded from the original code, Python/MediaPipe/ffmpeg baselines, original smoke green. Not possible (no Go, no InsightFace): `go vet/build`, real-face golden, Go CPU/RSS/latency baselines. |
| 1 | PostgreSQL + port | **Partly.** Schema, migrations, dual-backend layer, ported service (golden-identical), `migrate-from-sqlite` (tested), compose - verified on SQLite. **PostgreSQL driver path never executed.** |
| 2 | Offices/cameras/scoping/supervisor | **Partly.** Python side verified; Go supervisor written, **not compiled**. |
| 3 | Recorder/janitor/clips | **Done (Python, real ffmpeg); Go side not compiled.** |
| 4 | Sightings/last-seen/trails/attendance/KPIs | **Done**, verified incl. time zones and hand-computed KPIs. |
| 5 | Unknown clustering | **Done**, verified. |
| 6 | Zones/alerts | **Partly.** Server side + geometry verified; Go zone engine/batcher **not compiled**; canvas JS never run in a browser. |
| 7 | REST API/OpenAPI/tokens | **Done**, contract + authorisation tests. |
| 8 | Unattended objects | **Skipped** (experimental/off by default; design in LIMITATIONS). |
| 9 | Hardening/docs | **Done** (docs, runbook, mutation-checked tests). |

## 2. Accuracy
Differential golden (24 decisions + 8 attendance rows + 24 log rows + enrolment rules) recorded from the pristine original: **identical** on the current code, also with the production hooks attached. Mutation-checked (margin, strong threshold, vote window, min face all fail it). Recognition logic: `server/service.py` keeps the original `_rank`, `choose_face`, thresholds, margin, voting, strong/weak rule, quality gates, cooldown/upgrade verbatim. Edits touching that file: table/column names, office/camera context (settings + time zone per office), role-aware attendance call, post-decision hooks (cannot alter a decision), snapshot-file deletion on upgrade removed (D7). No threshold, margin, vote, best-shot (Go) or embedding-format change. **Real-photo/video golden: NOT recorded.**

## 3. Performance (sandbox: 1 vCPU - see docs/BENCHMARK.md)
| Item | Baseline | Final | Budget +10 % |
|---|---|---|---|
| ffmpeg decode CPU (1 camera) | 5.77 s | 5.76 s (+recording) | **held** (-0.2 %, RSS +0.4 MB) |
| Python recognition, identified / first match / unknown (p50) | 1.75 / 1.93 / 1.68 ms | 2.12 / 2.29 / 3.05 ms | micro-benchmark **exceeds** (+21 / +19 / +82 %); +0.4 to +1.4 ms absolute, behind ~55 ms MediaPipe + ArcFace |
| MediaPipe service | 17 fps, p50 54.5 ms, 74 % core, 285 MB | unchanged code | n/a |
| Go CPU / RSS per camera, e2e latency, drops, 4-camera & 10-camera runs | **not measured** | **not measured** | **unverified** |

## 4. Tests
* **Python: 79 tests, 0 failures** (SQLite backend): attendance rules 8, trails 4, unknowns 9, zones/alerts/events 10, KPIs 3, API/authz/contract/security 18, DB/maintenance/failure 13, manage/migration/bulk 5, recorder (real ffmpeg) 7, golden 1, smoke 1.
* **Mutation checks:** 21 deliberate bugs injected. Two initial misses: a credential-leak mutation neutralised by a second defence layer (replaced by 4 stronger credential mutations, all caught) and the janitor's "never delete the in-progress segment" guard (a real test gap -> deterministic test added -> caught).
* **Go:** `go vet/build/test` **not run** (no toolchain). 16 Go unit tests written (zones 7, batcher 6, supervisor/record-args 3), never executed. `scripts/golint_lite.py` (heuristic) found one real compile error (type `Event` redeclared) - fixed; review found two logic bugs (a `defer` evaluating arguments at start, a back-off exceeding its cap) - fixed. Original Go code: no compile fix was made or needed as far as reading shows; **not compiled**.
* Other defects found and fixed while testing: office existence leaked by 403 (now 404), anonymous API writes answered 400 not 401, two PostgreSQL-incompatible SQL constructs, benchmark/golden adapters not exercising the production hooks, truncated MP4 after a kill (segment validation added).

## 5. Assumptions and open risks
* Assumptions: `docs/DECISIONS.md` (D1-D24).
* Codecs: stream copy needs a key frame to cut; segment length = max(`SEG_SECONDS`, GOP). Cameras whose codec cannot go into mp4 fall back to MPEG-TS (not browser-playable). H.265 in mp4 may not play in all browsers.
* Camera connection limits: recording adds no second connection, but **"Test connection" does open a short second one**.
* Disk: ~0.45 GB/hour per Mbit/s of bitrate (4 Mbit/s = 1.8 GB/h per camera); test profile 5 min ~ 150 MB/camera.
* Biggest risks: (1) Go never compiled; (2) PostgreSQL path never run; (3) end-to-end performance budget unmeasured; (4) real-face accuracy golden not recorded; (5) UI JavaScript (zone editor, player) never run in a browser; (6) single server process assumption.

## 6. Run it in 5 commands
```
python setup_env.py
cp .env.example .env && docker compose up -d db
python tests/run_all.py
python run.py --src tests/fixtures/video.mp4 --fast
# http://localhost:8000  admin / admin123 (forced change - do it)  |  pipeline monitor http://localhost:8080
```
Default PostgreSQL credentials `motiongate/motiongate` are for local compose only - change them.
