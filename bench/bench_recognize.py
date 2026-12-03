#!/usr/bin/env python3
"""Micro-benchmark of the Python recognition path (the part every best-shot goes through).

    python bench/bench_recognize.py --tree legacy --legacy-root /tmp/legacy --out bench/results_legacy.json
    python bench/bench_recognize.py --tree current --out bench/results_current.json

Same adapters/scenario machinery as the golden test, so both trees are measured identically.
Fake engine = random unit vector seeded by the pixel pair (B,G), so the gallery can be large.
Measures wall latency of recognise() for: identified-person repeats ('already'), strangers ('unknown'),
and first-time matches; plus CPU seconds and peak RSS of this process.
"""
import argparse
import json
import os
import platform
import resource
import statistics
import sys
import tempfile
import time
from datetime import datetime, timedelta, timezone

import cv2
import numpy as np

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
sys.path.insert(0, os.path.join(ROOT, "tests", "golden"))


def bench_engine(Face):
    class E:
        def faces(self, bgr):
            h, w = bgr.shape[:2]
            b, g, _ = (int(x) for x in bgr[h // 2, w // 2])
            v = np.random.default_rng(b * 256 + g).standard_normal(512).astype(np.float32)
            return [Face((w * .2, h * .2, w * .8, h * .8), 0.9, v / np.linalg.norm(v))]
    return E()


def img(seed, size=200):
    ok, buf = cv2.imencode(".png", np.full((size, size, 3), (seed // 256 % 250, seed % 256, 0), np.uint8))
    return buf.tobytes()


def pct(xs, q):
    xs = sorted(xs)
    return xs[min(len(xs) - 1, int(q * len(xs)))]


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--tree", choices=["legacy", "current"], required=True)
    ap.add_argument("--legacy-root")
    ap.add_argument("--people", type=int, default=200)
    ap.add_argument("--photos", type=int, default=3)
    ap.add_argument("--n", type=int, default=300)
    ap.add_argument("--out")
    a = ap.parse_args()
    data = tempfile.mkdtemp(prefix="bench_")
    if a.tree == "legacy":
        from legacy_adapter import LegacyAdapter
        ad = LegacyAdapter(os.path.abspath(a.legacy_root), data, engine_factory=bench_engine)
    else:
        os.environ["MG_DATA_DIR"] = data
        sys.path.insert(0, ROOT)
        from current_adapter import CurrentAdapter
        ad = CurrentAdapter(data, engine_factory=bench_engine)

    t0 = time.perf_counter()
    pids = []
    for i in range(a.people):
        pid = ad.add_person(f"B{i}", f"Person {i}")
        ad.enrol(pid, [(f"{i}_{k}.png", img(1000 + i * 7 + k * 100000 // 100000, 200 + k)) for k in range(a.photos)], force=True)
        pids.append(pid)
    enrol_s = time.perf_counter() - t0

    base = datetime(2026, 3, 2, 9, 0, 0)
    lat = {"first_match": [], "already": [], "unknown": []}
    cpu0 = time.process_time()
    clock = [0]

    def call(seed, kind):
        clock[0] += 1
        ts = base + timedelta(seconds=clock[0])
        t = time.perf_counter()
        r = ad.recognize(img(seed), ts, "gate", clock[0] % 50, clock[0])
        lat[kind].append((time.perf_counter() - t) * 1000)
        return r

    for i in range(min(a.n, a.people)):
        call(1000 + i * 7, "first_match")
    for i in range(a.n):
        call(1000 + (i % 20) * 7, "already")
    for i in range(a.n):
        call(900000 + i, "unknown")
    out = {"tree": a.tree, "people": a.people, "photos_each": a.photos, "n": a.n,
           "enrol_s": round(enrol_s, 2), "cpu_s_recognition": round(time.process_time() - cpu0, 2),
           "peak_rss_mb": round(resource.getrusage(resource.RUSAGE_SELF).ru_maxrss / 1024, 1),
           "python": platform.python_version(), "machine": f"{platform.machine()} {os.cpu_count()} cpu"}
    for k, v in lat.items():
        out[k] = {"p50_ms": round(statistics.median(v), 2), "p95_ms": round(pct(v, .95), 2), "mean_ms": round(statistics.mean(v), 2)}
    print(json.dumps(out, indent=1))
    if a.out:
        json.dump(out, open(a.out, "w"), indent=1)


if __name__ == "__main__":
    main()
