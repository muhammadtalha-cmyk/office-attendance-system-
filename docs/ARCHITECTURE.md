# Architecture

```mermaid
flowchart LR
  subgraph Cameras
    C1[RTSP camera / file]
  end
  C1 -->|ONE connection| F[ffmpeg - one process per camera]
  F -->|output 1: stream copy, no re-encode| REC[(recordings/office/camera/YYYYMMDDTHHMMSSZ.mp4)]
  F -->|output 2: fps-capped MJPEG on a pipe| GO
  subgraph GO[Go supervisor - one process, NO database]
    direction TB
    M[motion gate] --> P[MediaPipe call] --> T[tracker] --> B[best-shot picker]
    T --> Z[zone engine: foot point, O tracks x zones]
    B -->|JPEG, only while unidentified, max 4/person| Q[bounded queue + worker]
    Z --> EV[event batcher: 50 events or 1 s, bounded ring, retry]
    SUP[supervisor: polls camera config, hot-reload]
  end
  MP[MediaPipe service :8765] <--> P
  Q -->|POST /api/internal/recognize| API
  EV -->|POST /api/internal/events| API
  SUP <-->|GET /api/internal/cameras ETag, POST heartbeat| API
  GO -->|live snapshot JPEG every 3 s| SNAP[(data/snapshots)]
  subgraph API[Python server :8000 - Flask + Waitress]
    R[recognition: InsightFace, logic UNCHANGED] --> A[attendance by camera role]
    R --> U[unknown clustering]
    EVI[event ingest] --> AL[alert engine + webhook]
    MT[maintenance thread: janitor, clip export, retention, camera health]
    UI[Web UI + REST /api/v1 + OpenAPI]
  end
  API --> PG[(PostgreSQL)]
  MT --> REC
  MT --> CLIPS[(clips/)]
  UI -->|Range requests| REC
```

## Process model
`run.py` starts, in order: (PostgreSQL must be up) -> **MediaPipe service** (:8765) -> **attendance server** (:8000: UI, REST API, recognition, maintenance thread) -> **Go supervisor** (monitor UI :8080). It waits for `/health` on each. The Go process never touches the database.

## Hot-path rules (Priority B)
| Rule | How it is met |
|---|---|
| One RTSP connection + one decode per camera | recording is a **second output of the same ffmpeg process** (`recorder.go`), stream copy. Measured: +0.0 % CPU, +0.4 MB RSS (`docs/BENCHMARK.md`). |
| Go stays DB-free; no per-frame I/O | events go to the API in batches (<=1 s / 50 events) from their own goroutine; the frame loop only does `OnFrame` (two atomics + a non-blocking channel send) and `Observe` (O(tracks x zones), no I/O). Snapshots are written by a separate goroutine. |
| Bounded everything | queue (existing drop-oldest), snapshot channel (cap 1), event channel (cap 1024, drop+count), batcher ring (5 000, drops OLDEST), track/zone state expires 3 s after a track disappears. |
| Recognition stays event-driven | unchanged: shots only while a track is unidentified; trail updates for identified tracks come from track events (enter / 10 s beat / leave), never from re-recognising. |
| Gallery in RAM | `AttendanceService._index` keeps the normalised matrix; reloads only when `meta.emb_version` changes (works across processes). |
| DB writes batched and off the hot path | Go batcher + one transaction per batch; the recognition path writes in short transactions. |

## Internal protocol (Go <-> API; localhost + header `X-Internal-Token`)
* `GET /api/internal/cameras` -> `{version, cameras[{id, src, fps, width, loop, record, role, rec_subdir, zones[...], <motion overrides>}], seg_seconds, snapshot_interval_s, recordings_dir, snapshots_dir}` with `ETag`. The `version` is a hash of everything the supervisor cares about, so *any* change (URL, fps, zone, record flag, disk guard) changes it.
* Supervisor diff (`diffCameras`): new -> start, removed/disabled -> stop (SIGINT then kill), changed -> restart **only that camera**. Polling every `CAMERA_POLL_S`.
* `POST /api/internal/events` `{batch, events:[{t:"track"|"zone", cam, track, zone?, ev, ts(ms)}]}`. One transaction per batch; a re-sent `batch` id is ignored (safe retries after a 503).
* `POST /api/internal/heartbeat` `{cameras:[{code, state, fps, last_frame_ms}]}` every 5 s -> camera status, fps, last frame; `camera_offline` alert after `CAMERA_OFFLINE_S` of silence.
* `POST /api/internal/recognize?cam=&track=&seq=` (JPEG body) and the legacy `/recognize` - unchanged contract, plus `person_id`.

## Identity of a zone/track event
Go knows track ids. The server maps `(camera, track) -> person` from the recognition result of that track. Events of a not-yet-identified track are stored with `person_id NULL` and **back-filled** when the track is identified. A restricted-zone entry by an unidentified track is judged after a 3 s grace (`events.RESTRICTED_GRACE_S`); if still unidentified it raises an "unidentified person" alert.

## Attendance (office time zone)
`entry` camera (or any camera if the office has none) sets `first_in`; `exit` camera sets `last_out` (only for an existing day); `inside`/`restricted`/`other` cameras keep the day alive and feed the trail but never create attendance when the office has an entry camera. A later non-exit sighting (>= cool-down) clears `last_out` (re-entry). `auto_checkout_after` closes open days at the last sighting. Manual marks need a reason and are audited.

## Recording
Segments `recordings/<office_code>/<camera_code>/YYYYMMDDTHHMMSSZ.mp4` (UTC; `TZ=UTC` for the ffmpeg process). The maintenance thread (Python, every 30 s - D3) deletes segments older than `BUFFER_SECONDS + SEG_SECONDS`, but never the segment being written, one a pending clip needs, or - for truncated crash leftovers - only after `ffprobe` shows it unreadable. Event clips: `[t - pre, t + post]` concatenated with `-c copy`, copied out of the buffer, retained for `CLIP_RETENTION_SECONDS`. Disk guard: below `DISK_MIN_FREE_GB` the config sent to the supervisor switches `record` off and a `disk` alert is raised.

## Failure behaviour
| Failure | Behaviour |
|---|---|
| Camera drops | per-camera ffmpeg restarts after 3 s (original behaviour kept); heartbeat -> `offline`/`reconnecting`; alert after 60 s |
| ffmpeg crash | only that camera's loop restarts; a hard-killed recording leaves one truncated segment that is detected and never used |
| PostgreSQL down | API answers 503 (`/health`, events, heartbeat, config); Go keeps running cameras, buffers events in a bounded ring (drops oldest) and retries with back-off; nothing crashes |
| MediaPipe / recognition restart | existing client timeouts/retries in the Go worker (unchanged) |
| Disk full | recording stops, `disk` alert; no crash |
| Clock changes | Go durations use monotonic time; server debounce uses event timestamps (a large jump can delay or duplicate one trail row) |
