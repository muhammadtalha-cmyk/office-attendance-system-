# Benchmarks

| Script | Measures | Needs |
|---|---|---|
| `bench_recognize.py` | Python recognition path latency/CPU/RSS (identified repeat, first match, unknown), 200 people x 3 photos, fake engine | nothing extra |
| `bench_mediapipe.py` | MediaPipe service on `tests/fixtures/video.mp4` at 15 fps / 960 px: frames/s, latency, CPU, RSS | mediapipe, psutil |
| `bench_record.py` | ffmpeg CPU/RSS: decode-only vs decode + stream-copy recording in the same process | ffmpeg |

**Not covered by any script here, and not measured in the authoring sandbox:** Go process CPU/RSS per camera, end-to-end first-face -> match latency, dropped frames, the 4-camera and 10-camera runs, InsightFace service CPU/RSS. On the target machine:

```
# 1. build + run the ORIGINAL tree, record its numbers      (python run.py --static --src tests/fixtures/video.mp4 --fast)
# 2. run THIS tree the same way, and with 4 cameras:          cameras.json with 4 entries of the same file, "loop": true
python run.py --config cameras4.json --fast
# sample the Go process:  psutil.Process(pid).cpu_times()/memory_info()  or  go tool pprof (run.py --pprof 127.0.0.1:6060)
```
Compare per-camera Go CPU/RSS and end-to-end latency; the specification's budget is +10 %.
