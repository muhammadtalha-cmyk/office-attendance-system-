# DECISIONS, ASSUMPTIONS AND DEVIATIONS

Each item: what was decided and why. **Deviations from the specification are marked DEVIATION.**

## Tooling constraints of the authoring sandbox (drive D1-D3)
No Go compiler, no PostgreSQL/psycopg, no InsightFace model, no network, 1 CPU. Everything that could be verified was; everything else is labelled.

**D1 - Dual-backend data layer (DEVIATION: SQLite is also supported).** PostgreSQL is the production backend. `server/db.py` exposes one connection API over psycopg 3 (+pool) and SQLite so the business logic (attendance, clustering, KPIs, auth, API) could be *tested*. Portable SQL only (`?` placeholders translated, `RETURNING`, `ON CONFLICT`, `LOWER() LIKE`); autocommit + explicit transactions; aware-UTC datetimes enforced. The PostgreSQL driver class and the Postgres rendering of the migrations were **written but never executed** by the author. Guards: a lint test of the Postgres rendering, a review pass that removed two constructs Postgres rejects (`x IS ?`, `? != ''`), and `MG_TEST_DATABASE_URL` to run the identical suite against a real PostgreSQL (it DROPs the tables). `run.py` defaults to SQLite only when `MG_DATABASE_URL` is unset (dev); `.env.example` / compose set PostgreSQL.

**D2 - Golden test is differential, with a deterministic fake engine.** No ArcFace model offline, so the decision logic (thresholds, strong/weak, vote window, margin, quality gates, cooldown, upgrade, late edge, enrolment rules) is locked by a 24-step scenario whose baseline was recorded from the **pristine original code**. The real-photo `video.mp4` golden must still be recorded on the target machine (`tests/golden/record_video_golden.py`, untested).

**D3 - DEVIATION: janitor and clip exporter are Python (maintenance thread), not Go goroutines.** They only touch files every 30 s; keeping them out of Go leaves the Go hot path untouched and let them be verified with real ffmpeg. They never run in the frame loop.

## Data model
**D4** Office settings are typed key/value rows (spec lists columns). One registry validates/types every value and recognition keys keep their ORIGINAL names so the recognition code is line-for-line unchanged. Mapping: match=`threshold`, strong=`strong_sim`, `min_face_px`=`min_face`, `work_start`/`grace_minutes`/`work_days`/`auto_checkout_after`.
**D5** DEVIATION: no separate `review_queue` table - the queue is the filtered view of `recognitions` (`resolved=FALSE AND status IN ('unknown','review')`), exactly as the original.
**D6** Unknown clusters are `people` rows (`kind='unknown'`) + `unknown_clusters`/`unknown_embeddings`; *promote* keeps the same row so the whole trail survives.
**D7** `attendance` gained `last_seen`, `snapshot`, `similarity`, `face_px`, `first_in_camera/last_out_camera` (needed to keep the original UI behaviour). Upgrading a snapshot no longer deletes the old file (trails/alerts may reference it); orphan files are removed by retention using a reference check.
**D8** `employee_code` is globally unique (a person may be seen in any office). `people.attrs` keeps legacy `class_name`/`section`.
**D9** Recognition-time office context: camera code -> (office, role, time zone), cached 5 s. An unknown camera code (the legacy `gate`) falls back to the first active office with role `entry`, reproducing the original behaviour.

## Behaviour
**D10** Attendance by role is literal to the spec. An `inside` sighting never creates attendance when the office has an `entry` camera; status `seen` (resolved) is returned so the pipeline stops sending shots. A non-exit sighting >= cool-down after `last_out` clears it (re-entry).
**D11** Manual marks: present/late/leave/absent, reason required, `method=manual`, audited (UI and API).
**D12** Existence is never revealed: an office/camera/person outside the caller's offices answers **404** (403 only when visible but the role is read-only).
**D13** `unknown_person` alerts fire on a *new cluster* (not on every sighting) with cool-down; `after_hours` on the first sighting row per person per day outside the working window.
**D14** Restricted zone with an unidentified track: 3 s grace for the face to be recognised, then an "unidentified person" alert; earlier events are back-filled with the person once known.
**D15** Internal API: localhost AND token for all new endpoints; the legacy `/recognize` + heartbeat accept localhost without the token unless `MG_INTERNAL_STRICT=1` (so an unmodified Go binary keeps working).

## Go (uncompiled)
**D16** Go changes are additive and isolated (new files `apiclient/events/hooks/pprof/recorder/supervisor/zones.go` + tests; small edits to `main.go`, `source.go`, `camera.go`, `recognizer.go`). With recording off and no supervisor, the ffmpeg command line is byte-identical to the original. Review/static-check findings fixed: a `type Event` name collision with `web.go` (would not compile), a `defer` whose arguments were evaluated at start (tracks never closed after 1 h), and a back-off that exceeded its cap.
**D17** Original code review (rule 10): no compile errors found by reading; `go vet/build` could not be run.
**D18** `source.go` now returns ffmpeg's exit error (log message only) so an unsupported codec for mp4 is detected and recording falls back to MPEG-TS.
**D19** Recording uses plain mp4 + `ffprobe` validation of every segment before use (a killed ffmpeg leaves an unreadable last file - verified). Fragmented mp4 would keep a truncated tail partly playable but was not needed once truncated files are excluded.
**D20** Live snapshots are written by Go to `data/snapshots/<code>.jpg` (a separate goroutine, temp file + rename), as the spec asks; health goes through the heartbeat.

## Misc
**D21** Default SQLite file is `data/motiongate.db`; the new code refuses to open a legacy `attendance.db`.
**D22** Legacy timestamps are naive server-local; `migrate-from-sqlite --tz` states which zone to interpret them in (default UTC).
**D23** Phase 8 (unattended objects) is **skipped** - see `docs/LIMITATIONS.md`.
**D24** `tzdata` is a dependency (Windows has no IANA database). Python >= 3.9 (`zoneinfo`).

## Proposed improvements (NOT applied - recognition logic is frozen)
* Weight votes by face size/quality instead of counting sightings; keep the per-person best-N gallery by quality.
* A per-person centroid check as a second margin test against look-alikes.
* Move the in-process caches (track map, unknown centroids, deferred checks) into the database so several server workers can run.
* Office-scope `/media`; signed webhooks with a retry queue; fragmented-mp4 option for partial playback of the live segment.
