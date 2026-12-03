#!/usr/bin/env python3
"""Cost of the rolling recorder: ONE ffmpeg process decoding to the MJPEG pipe (what the Go source does today) versus the same
process ALSO writing stream-copy segments (what recorder.go adds). Reports child CPU seconds, wall time and peak RSS.

    python bench/bench_record.py [--runs 3] [--loops 3]
"""
import argparse
import json
import os
import resource
import statistics
import subprocess
import sys
import tempfile
import time

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
VIDEO = os.path.join(ROOT, "tests", "fixtures", "video.mp4")
CHILD = r'''
import json, os, resource, subprocess, sys, time
args = json.loads(sys.argv[1]); t = time.time()
p = subprocess.Popen(args, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, env={**os.environ, "TZ": "UTC"})
n = 0
while True:
    b = p.stdout.read(1 << 20)
    if not b: break
    n += len(b)
p.wait(); r = resource.getrusage(resource.RUSAGE_CHILDREN)
print(json.dumps({"cpu": r.ru_utime + r.ru_stime, "wall": time.time() - t, "rss_mb": r.ru_maxrss / 1024, "pipe_mb": n / 1e6}))
'''


def once(record, loops, tmp):
    a = ["ffmpeg", "-hide_banner", "-loglevel", "error", "-stream_loop", str(loops - 1), "-i", VIDEO]
    pipe = ["-vf", "fps=15,scale=960:-2", "-pix_fmt", "yuvj420p", "-q:v", "4", "-f", "image2pipe", "-c:v", "mjpeg", "pipe:1"]
    if record:
        a += ["-map", "0:v", "-c:v", "copy", "-f", "segment", "-segment_time", "10", "-segment_format", "mp4", "-reset_timestamps", "1",
              "-strftime", "1", "-segment_atclocktime", "1", os.path.join(tmp, "%Y%m%dT%H%M%SZ.mp4"), "-map", "0:v"] + pipe
    else:
        a += ["-an"] + pipe
    r = subprocess.run([sys.executable, "-c", CHILD, json.dumps(a)], capture_output=True, text=True)
    return json.loads(r.stdout)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--runs", type=int, default=3)
    ap.add_argument("--loops", type=int, default=3)
    ap.add_argument("--out")
    a = ap.parse_args()
    res = {"decode_only": [], "decode_plus_record": []}
    for i in range(a.runs):                                # interleave to cancel drift
        for k, rec in (("decode_only", False), ("decode_plus_record", True)):
            with tempfile.TemporaryDirectory() as d:
                res[k].append(once(rec, a.loops, d))
    out = {}
    for k, v in res.items():
        out[k] = {m: round(statistics.median(x[m] for x in v), 2) for m in ("cpu", "wall", "rss_mb", "pipe_mb")}
        out[k]["cpu_runs"] = [round(x["cpu"], 2) for x in v]
    out["record_cpu_delta_pct"] = round(100 * (out["decode_plus_record"]["cpu"] / out["decode_only"]["cpu"] - 1), 1)
    out["record_rss_delta_mb"] = round(out["decode_plus_record"]["rss_mb"] - out["decode_only"]["rss_mb"], 1)
    print(json.dumps(out, indent=1))
    if a.out:
        json.dump(out, open(a.out, "w"), indent=1)


if __name__ == "__main__":
    main()
