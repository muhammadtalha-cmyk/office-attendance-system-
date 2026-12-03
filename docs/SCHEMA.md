# Database schema

PostgreSQL is the production database (`MG_DATABASE_URL=postgresql://...`). Migrations are plain SQL in `migrations/NNN_name.sql`,
applied in order by `python manage.py migrate` (tracked in `schema_migrations`). One SQL source with two tokens (`{PK}`, `{BPK}`) renders
to PostgreSQL (`SERIAL` / `BIGSERIAL`) or SQLite (dev/tests) - see `docs/DECISIONS.md` D1.
All timestamps are `timestamptz` stored in UTC; each office has an IANA `timezone` used for display and for **day boundaries**.

```mermaid
erDiagram
    offices ||--o{ cameras : has
    offices ||--o{ office_settings : configures
    offices ||--o{ people : "home office"
    offices ||--o{ attendance : records
    offices ||--o{ alerts : raises
    offices ||--o{ user_offices : scopes
    users ||--o{ user_offices : "assigned to"
    users ||--o{ api_tokens : owns
    cameras ||--o{ zones : defines
    cameras ||--o{ video_clips : "exports"
    cameras ||--o{ sightings : "seen on"
    cameras ||--o{ camera_uptime : "accounts"
    people ||--o{ person_photos : "face gallery"
    people ||--o{ attendance : "one row / office / day"
    people ||--o{ sightings : trail
    people ||--|| person_last_seen : "O(1) last seen"
    people ||--o| unknown_clusters : "kind = unknown"
    people ||--o{ unknown_embeddings : "unknown faces"
    zones ||--o{ zone_events : emits
    alerts }o--o| video_clips : "linked clip"
    offices { int id PK  text code UK  text timezone  bool active }
    office_settings { int office_id PK  text key PK  text value }
    cameras { int id PK  int office_id FK  text code UK  text role  text src_encrypted  jsonb motion  bool enabled  bool record_enabled  text status  timestamptz last_frame_at  int config_version }
    zones { int id PK  int camera_id FK  text kind  jsonb geometry  text direction  jsonb rules  bool alert_enabled }
    people { int id PK  int office_id FK  text kind  text employee_code UK  text name  bool active  jsonb attrs }
    person_photos { int id PK  int person_id FK  bytea embedding  float det_score }
    attendance { int id PK  int person_id FK  int office_id FK  date day  timestamptz first_in  timestamptz last_out  text status  text method }
    sightings { bigint id PK  timestamptz ts  int person_id FK  int camera_id FK  text source }
    person_last_seen { int person_id PK  int camera_id  timestamptz ts }
    zone_events { bigint id PK  int zone_id  int person_id  int track_id  text event }
    unknown_clusters { int person_id PK  int seq  bytea centroid  int member_count  timestamptz expires_at }
    alerts { int id PK  int office_id FK  text kind  text status  int clip_id  jsonb details  text dedupe_key }
    video_clips { int id PK  int camera_id FK  timestamptz start_ts  timestamptz end_ts  text status  timestamptz expires_at }
    recognitions { bigint id PK  timestamptz ts  text status  int person_id  int candidate_id  float similarity  text crop_path  bool resolved }
```

## Tables

| Table | Purpose / notes |
|---|---|
| `offices` | `code` (slug), `timezone` (IANA), `active`. |
| `office_settings` | **Typed key/value rows** per office (D4): recognition thresholds keep their original key names (`threshold`, `margin`, `strong_sim`, `confirm_hits`, `confirm_window_s`, `min_det`, `min_face`, `cooldown_s`, `dup_enroll_sim`) plus `work_start`, `grace_minutes`, `work_days`, `work_end`, `auto_checkout_after`, `sighting_interval_s`, `presence_window_min`, `unknown_threshold`, `unknown_alert`, `alert_cooldown_s`, `after_hours_alert`, `webhook_url`. Registry + validation: `server/db.py SETTING_DEFS`. |
| `settings`, `meta` | Global key/value (`org_name`, `retention_days`); `meta` holds the gallery `emb_version` counter (cross-process reload) and the unknown-person sequence. |
| `people` | `kind` = `employee` / `visitor` / `unknown`. Unknown clusters ARE people rows (kind `unknown`, name `Unknown #N`) so they get trails like anyone else; **promotion keeps the same row** (history preserved). `attrs` (JSONB) keeps legacy `class_name`/`section`/`legacy_id`. `employee_code` is unique (partial index). |
| `person_photos` | Face gallery: `embedding` = float32 x 512 little-endian, L2 as produced by InsightFace - **byte-identical to the original format**; the matrix is cached in RAM and reloaded when `meta.emb_version` changes. |
| `attendance` | `UNIQUE(person_id, office_id, day)` where `day` is the **office-local** date. `first_in` (entry camera), `last_out` (exit camera / auto-close), `last_seen`, `status` present/late/absent/leave, `method` auto/manual/review, cameras, snapshot, similarity, `note`, `marked_by`. |
| `recognitions` | The original log: every decision with scores and crop; also the source of the **review queue** (`resolved=FALSE AND status IN ('unknown','review')`) - there is no separate `review_queue` table (D5). |
| `cameras` | `code` = the id the Go pipeline uses. `src_encrypted` = Fernet token (key derived from `data/secret.key` / `MG_SECRET_KEY`). `config_version` bumps on any camera/zone change; the supervisor sees it through the `/api/internal/cameras` ETag. Health columns (`status`, `last_seen_at`, `last_frame_at`, `fps_actual`) are updated by the pipeline heartbeat. |
| `zones` | Normalised (0-1) geometry: area/restricted `{"points": [[x,y],...]}`, line `{"a": [x,y], "b": [x,y]}` + `direction`. `rules` JSONB: `allowed_people`, `allowed_departments`, `hours`, `dwell_s`. |
| `sightings` | The trail. Written **debounced** (first per person+camera, then at most one row per `sighting_interval_s`). `source` = `recognition` or `track_heartbeat`. Indexes `(person_id, ts DESC)`, `(camera_id, ts DESC)`. |
| `person_last_seen` | One row per person, upserted on every sighting (never moves backwards) -> "last seen" is O(1). |
| `zone_events` | enter / exit / cross_in / cross_out / dwell; `person_id` may be NULL until the track is identified, then back-filled. |
| `unknown_clusters`, `unknown_embeddings` | Centroid (running mean, re-normalised), member cap 20 (largest faces kept), `expires_at` retention. |
| `alerts` | `kind`: restricted_zone / unknown_person / camera_offline / after_hours / disk / unattended_object (reserved). `dedupe_key` + cool-down. `clip_id` links the exported clip. |
| `video_clips` | `pending -> ready/failed`; `expires_at` = export time + `CLIP_RETENTION_SECONDS`. |
| `camera_uptime` | Seconds online / observed per camera per UTC day (feeds the uptime KPI). |
| `users`, `user_offices`, `api_tokens`, `audit_log` | Roles admin/manager/viewer; non-admins are scoped to their offices; tokens stored as SHA-256; every create/update/delete and every manual attendance change is audited. |

## Migration from the original SQLite database

`python manage.py migrate-from-sqlite data/attendance.db --tz <zone the old naive timestamps were recorded in>`
(opens the old file read-only; idempotent; verifies every embedding is byte-identical). Mapping: `students` -> `people` (employee),
`student_photos.emb` -> `person_photos.embedding`, `attendance.first_seen` -> `first_in`, settings `class_start` / `late_after_min` / `working_days` ->
`work_start` / `grace_minutes` / `work_days`, legacy `viewer` users are scoped to the default office. The new code refuses to open a legacy file directly.
