# Benchmark

## Machine (authoring sandbox - NOT representative of a deployment)
Intel Xeon @ 2.10 GHz, **1 vCPU**, 4 GB RAM, Linux, Python 3.12.3, ffmpeg 6.1.1 (libx264), SQLite 3.45.
No Go toolchain, no InsightFace model, no PostgreSQL. Only before/after ratios measured on the SAME machine mean anything.

## Budget (specification §2): per-camera Go CPU/RSS +10 %, end-to-end match latency +10 %, no more hot-path drops
| Budget item | Status |
|---|---|
| Go process CPU / RSS per camera | **NOT MEASURED** - Go cannot be compiled here. By construction the frame loop gained `OnFrame` (2 atomic ops + a non-blocking channel send every frame, a snapshot hand-off every 3 s) and `Observe` (O(tracks x zones), no I/O); when no zones/tracks exist `Observe` returns on its first line. No allocation-heavy or I/O work was added to the loop. **Must be verified on the target machine.** |
| End-to-end latency, drops, 4-camera / 10-camera runs | **NOT MEASURED** (needs Go + InsightFace). |
| ffmpeg (decode + recording) | **MEASURED: +0.0 % CPU** (see below) |
| MediaPipe service | untouched code; baseline measured |
| Python recognition path | **MEASURED: +21 % / +19 % / +82 %** on the micro-benchmark (absolute +0.4 / +0.4 / +1.4 ms) - see below |

## Measured: recording costs nothing extra (`bench/bench_record.py`, 3 interleaved runs x 3 loops of `video.mp4`)
| | CPU s (median) | wall s | peak RSS MB | per-run CPU |
|---|---|---|---|---|
| ffmpeg decode -> MJPEG pipe (what Go does today) | 5.77 | 5.87 | 69.4 | 5.78 / 5.67 / 5.77 |
| same process + stream-copy segment output | 5.76 | 5.82 | 69.8 | 5.80 / 5.72 / 5.76 |
| **delta** | **-0.2 %** (noise) | | **+0.4 MB** | |

One RTSP connection, one decode; the recording is a second output with `-c:v copy` (no re-encode, no timestamp burn-in).

## Measured: Python recognition path (`bench/bench_recognize.py`, 200 people x 3 photos, fake zero-cost engine, 3 runs each; same adapters/scenario machinery for both trees)
| Path | original p50 ms | current p50 ms | delta | original p95 | current p95 |
|---|---|---|---|---|---|
| identified repeat ("already") | 1.75 | 2.12 | **+21 %** | 2.39 | 2.42 |
| first match (writes attendance) | 1.93 | 2.29 | **+19 %** | 2.70 | 2.68 |
| unknown (stores crop + creates a new unknown cluster) | 1.68 | 3.05 | **+82 %** | 2.34 | 3.92 |
| peak RSS of the bench process | 98.0 MB | 98.8 MB | +0.8 MB | | |

Where the time goes: trail upsert (`person_last_seen`) + a debounced `sightings` insert on matches; person + cluster + embedding + trail rows for a **new** unknown (the bench makes every stranger a new person - the worst case; a repeat visitor joins an existing cluster). In a real deployment this runs only for best-shots (<= 4 per person, only while unidentified) behind a ~55 ms MediaPipe pass and an ArcFace inference of tens to hundreds of ms, so the absolute addition is small - **but the +10 % end-to-end budget has not been demonstrated**, and the micro-benchmark itself exceeds +10 % in relative terms. Easy reductions if needed: throttle the last-seen upsert to once per 2 s per (person, camera); batch unknown-cluster writes.

## Baseline (original code), Phase 0
| Component | Metric | Value |
|---|---|---|
| MediaPipe service (`video.mp4`, 15 fps, 960 px, 150 frames) | sustained frames/s | 17.0 |
| | latency p50 / p95 | 54.5 / 69.9 ms |
| | CPU (share of one core) / peak RSS | 74 % / 285 MB |
| Python recognition | see table above | |

On this 1-core machine 4 cameras x 15 fps cannot all go through MediaPipe (17 frames/s max); motion gating is what makes multi-camera viable - the 4-camera numbers need real hardware.
