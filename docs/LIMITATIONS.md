# Limitations and honest caveats

## What could not be verified where this was built
The code was written in a sandbox with **no Go toolchain, no PostgreSQL, no InsightFace model and no browser**. See `PLAN.md` / `docs/BENCHMARK.md`. In short: the Python logic is tested (77 tests on SQLite), the recorder is tested with real ffmpeg, but **the Go code has never been compiled or run, the PostgreSQL driver path has never been executed, the real-face golden has not been recorded, and the pages' JavaScript has never run in a browser.** Run `python tests/run_all.py` on the target machine first (it runs `go vet / build / test` when Go is present).

## Product limits
* **Trails are not cross-camera tracking.** A trail is built from *face-confirmed sightings* plus *track events per camera*. Between two cameras there is a gap: nobody is tracked there, and a person who walks in without showing a recognisable face is not in the trail. Last-seen means "last *confirmed* on that camera".
* **Zone identity depends on the face.** An unidentified track in a restricted area alerts as "unidentified person" after a 3 s grace; people recognised only after that grace get an alert that turns out to be about an allowed person (acknowledge/close it).
* **Foot point geometry.** Zones are judged on the bottom-centre of the person box. Cropped feet (person at the frame edge) or a camera looking down steeply shift it; draw zones with that in mind. Line crossings are debounced (1.5 s per track/zone) so someone pacing on the line produces few events.
* **Unknown-person clustering is conservative** (`unknown_threshold` 0.50). The same person at very different angles/lighting can split into 2-3 clusters (use *Merge*); look-alikes can merge. Clusters expire (`UNKNOWN_RETENTION_HOURS`).
* **Attendance rules are literal.** In an office that has an `entry` camera, a sighting on an `inside` camera never creates attendance (someone who bypasses the entry camera stays "absent" until marked manually). `auto_checkout_after` defaults to 600 min of silence. Days end at *office* midnight, so night shifts split across two days.
* **Roles/offices:** `/media/...` (snapshots, photos) is served to any logged-in user who knows the (random) file path - it is not per-office filtered. Clip/segment playback *is* camera/office scoped.
* **Alerts:** webhooks are fire-and-forget (5 s timeout, no retry queue, no signature). E-mail needs `MG_SMTP_*`.
* **Single server process.** Debounce caches, the track->person map, deferred restricted-zone checks and unknown centroids are in-process. Run **one** server process (Waitress threads are fine); several worker processes would need these moved to the database.
* `GET /api/v1/attendance` without dates defaults to the *server's* today, not the office's.

## Recording
* **Segment length = max(`SEG_SECONDS`, camera key-frame interval)** because stream copy can only cut on key frames. A camera with a 4 s GOP and `SEG_SECONDS=2` writes 4 s segments (verified). Seek granularity and retention precision are one segment.
* The timestamp is the file name / database only (never burned in: that would force re-encoding). It is the wall-clock time when the segment started (+/- one GOP).
* **Codecs that cannot be stream-copied into mp4:** Go falls back to MPEG-TS segments (`.ts`). Those are retained/exported, but browsers cannot play `.ts` or a clip built from it inline - download them. (H.264/H.265 normally work in mp4; audio is not recorded.)
* A killed ffmpeg leaves a truncated last segment. It is detected with `ffprobe` and skipped/removed; footage of the final seconds before a crash is lost.
* **"Test connection" opens a second, very short RTSP connection.** Some cameras allow only one or two clients; testing while recording may fail or briefly disturb the stream. Use it when adding a camera or when the camera is offline.
* Disk sizing: ~0.45 GB per hour per Mbit/s of camera bitrate (e.g. 4 Mbit/s -> 1.8 GB/h). Production profile (1 h buffer) at 4 Mbit/s: ~1.8 GB per camera plus clips; 10 cameras ~ 18 GB. The test profile keeps 5 minutes (~150 MB/camera).

## Phase 8 - unattended/unknown objects: NOT implemented
It is experimental, off by default and excluded from the performance budget in the specification; it was skipped to protect the schedule for the verified parts. `alerts.kind = unattended_object` is reserved in the schema/engine. Intended design: per-camera flag; run `efficientdet_lite0.tflite` (already shipped) every Nth frame **only inside configured zones**; track non-person boxes of configured classes (backpack, suitcase, handbag, ...); alert when a box is stationary for N s with no person within R px; attach a clip. Expected false alarms: bags put down briefly, objects occluded by passers-by, shadows/reflections on glossy floors, static clutter at start-up (needs a learning period), small objects at low resolution, crowded scenes where "no person nearby" is rarely true. It would add real CPU per camera and must be benchmarked before enabling.

## Performance caveats
See `docs/BENCHMARK.md`. The Python recognition path got ~0.4 ms (+21 %) slower on the identified path in a micro-benchmark with a zero-cost fake engine; in production that sits behind MediaPipe (~55 ms) and real ArcFace inference, but the **end-to-end +10 % budget and the Go process CPU/RSS budget could not be measured here**.
