#!/usr/bin/env python3
"""Baseline for the MediaPipe person+face service: starts it, feeds the fixture video as 15 fps / 960 px JPEGs
(exactly what the Go source emits), reports per-frame latency, frames/s, CPU seconds and RSS of the service.

    python bench/bench_mediapipe.py [--video tests/fixtures/video.mp4] [--frames 150]
"""
import argparse
import json
import os
import statistics
import subprocess
import sys
import time
import urllib.request

import psutil

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def jpegs(video, fps, width, limit):
    p = subprocess.Popen(["ffmpeg", "-hide_banner", "-loglevel", "error", "-i", video, "-an", "-vf", f"fps={fps},scale={width}:-2",
                          "-pix_fmt", "yuvj420p", "-q:v", "4", "-f", "image2pipe", "-c:v", "mjpeg", "pipe:1"], stdout=subprocess.PIPE)
    buf, n = b"", 0
    while n < limit:
        chunk = p.stdout.read(65536)
        if not chunk:
            break
        buf += chunk
        while True:
            s = buf.find(b"\xff\xd8")
            e = buf.find(b"\xff\xd9", s + 2) if s >= 0 else -1
            if s < 0 or e < 0:
                break
            yield buf[s:e + 2]
            buf = buf[e + 2:]
            n += 1
            if n >= limit:
                break
    p.kill()


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--video", default=os.path.join(ROOT, "tests", "fixtures", "video.mp4"))
    ap.add_argument("--frames", type=int, default=150)
    ap.add_argument("--port", type=int, default=8765)
    ap.add_argument("--out")
    a = ap.parse_args()
    svc = subprocess.Popen([sys.executable, os.path.join(ROOT, "mediapipe_service.py"), "--port", str(a.port)],
                           cwd=ROOT, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    try:
        for _ in range(60):
            try:
                urllib.request.urlopen(f"http://127.0.0.1:{a.port}/health", timeout=1).read()
                break
            except Exception:
                time.sleep(1)
        else:
            sys.exit("service did not start")
        ps = psutil.Process(svc.pid)
        cpu0 = sum(ps.cpu_times()[:2])
        lat, found, faces, peak = [], 0, 0, 0
        t0 = time.perf_counter()
        for jpg in jpegs(a.video, 15, 960, a.frames):
            t = time.perf_counter()
            req = urllib.request.Request(f"http://127.0.0.1:{a.port}/detect", data=jpg, headers={"Content-Type": "image/jpeg"})
            res = json.loads(urllib.request.urlopen(req, timeout=10).read())
            lat.append((time.perf_counter() - t) * 1000)
            found += len(res)
            faces += sum(1 for r in res if r.get("face"))
            peak = max(peak, ps.memory_info().rss)
        wall = time.perf_counter() - t0
        out = {"frames": len(lat), "wall_s": round(wall, 2), "frames_per_s": round(len(lat) / wall, 1),
               "latency_p50_ms": round(statistics.median(lat), 1), "latency_p95_ms": round(sorted(lat)[int(.95 * len(lat)) - 1], 1),
               "service_cpu_s": round(sum(ps.cpu_times()[:2]) - cpu0, 2),
               "service_cpu_pct_of_one_core": round(100 * (sum(ps.cpu_times()[:2]) - cpu0) / wall, 1),
               "service_peak_rss_mb": round(peak / 2 ** 20, 1), "persons_found": found, "faces_found": faces}
        print(json.dumps(out, indent=1))
        if a.out:
            json.dump(out, open(a.out, "w"), indent=1)
    finally:
        svc.terminate()


if __name__ == "__main__":
    main()
