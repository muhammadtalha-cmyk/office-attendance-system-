#!/usr/bin/env python3
"""UNTESTED IN THE AUTHORING SANDBOX (needs Go, ffmpeg, MediaPipe and InsightFace). Records / compares the REAL-DATA golden:
the photos in tests/fixtures/enroll_photos enrolled, tests/fixtures/video.mp4 run through the full pipeline with --fast, every
recognition decision saved. Run it FIRST on the ORIGINAL tree, then on this tree, then compare:

    python tests/golden/record_video_golden.py record --tree /path/to/ORIGINAL --kind legacy  --out /tmp/golden_legacy.json
    python tests/golden/record_video_golden.py record --tree .                  --kind current --out /tmp/golden_current.json
    python tests/golden/record_video_golden.py compare /tmp/golden_legacy.json /tmp/golden_current.json

Same people, same statuses, similarity within +-0.005 -> accuracy is preserved on real faces.
Use the app venv's python (.venv-app) so InsightFace is importable; `go`, `ffmpeg` must be on PATH.
"""
import argparse
import json
import os
import shutil
import subprocess
import sys
import tempfile
import time
import urllib.request

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
sys.path.insert(0, os.path.dirname(HERE))


def wait(url, secs=900):
    t0 = time.time()
    while time.time() - t0 < secs:
        try:
            urllib.request.urlopen(url, timeout=2).read()
            return
        except Exception:
            time.sleep(2)
    sys.exit(f"timeout waiting for {url}")


def record(a):
    tree, tmp = os.path.abspath(a.tree), tempfile.mkdtemp(prefix="vgolden_")
    fixtures = os.path.join(os.path.dirname(HERE), "fixtures")
    env = {**os.environ, "ATTENDANCE_DATA": tmp, "MG_DATA_DIR": tmp, "PYTHONUNBUFFERED": "1", "MG_DEFAULT_TZ": "UTC"}
    env.pop("MG_DATABASE_URL", None)
    py = sys.executable
    enroll = ([py, "bulk_enroll.py", "--dir", os.path.join(fixtures, "enroll_photos")] if a.kind == "legacy"
              else [py, "manage.py", "enroll-bulk", "--dir", os.path.join(fixtures, "enroll_photos")])
    subprocess.check_call(enroll, cwd=tree, env=env)
    mp = subprocess.Popen([py, "mediapipe_service.py", "--port", "8765"], cwd=tree, env=env)
    srv = subprocess.Popen([py, "-m", "server.app", "--port", "8011"], cwd=tree, env=env)
    try:
        wait("http://127.0.0.1:8765/health"); wait("http://127.0.0.1:8011/health")
        subprocess.check_call(["go", "run", ".", "-mp", "http://127.0.0.1:8765", "-face", "-rec", "http://127.0.0.1:8011",
                               "-src", os.path.join(fixtures, "video.mp4"), "-cam", "gate", "-realtime=false", "-addr", "127.0.0.1:8081"],
                              cwd=tree, env=env, timeout=1800)
        time.sleep(3)
    finally:
        for p in (srv, mp):
            p.terminate()
    if a.kind == "legacy":
        from legacy_adapter import LegacyAdapter
        ad = LegacyAdapter(tree, tmp)
    else:
        from current_adapter import CurrentAdapter
        ad = CurrentAdapter(tmp)
    rows = [{k: r[k] for k in ("status", "name", "candidate", "similarity", "second", "face_px")} for r in ad.recognition_rows()]
    out = {"recognitions": rows, "attendance": ad.attendance_rows()}
    json.dump(out, open(a.out, "w"), indent=1, default=str)
    print(f"{len(rows)} recognitions, {len(out['attendance'])} attendance rows -> {a.out}")
    shutil.rmtree(tmp, ignore_errors=True)


def compare(a):
    import golden_test
    x, y = json.load(open(a.a)), json.load(open(a.b))
    strip = lambda d: {"attendance": [{k: r[k] for k in ("name", "day", "status")} for r in d["attendance"]],
                       "statuses": sorted((r["status"], r["name"] or "") for r in d["recognitions"])}
    diffs = []
    golden_test.diff(strip(x), strip(y), "golden", 0.005, diffs)
    print("REAL-DATA GOLDEN " + ("OK - same people and statuses" if not diffs else "DIFFERS:\n  " + "\n  ".join(diffs[:30])))
    sys.exit(1 if diffs else 0)


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    sub = ap.add_subparsers(dest="cmd", required=True)
    r = sub.add_parser("record"); r.add_argument("--tree", required=True); r.add_argument("--kind", choices=["legacy", "current"], required=True)
    r.add_argument("--out", required=True); r.set_defaults(fn=record)
    c = sub.add_parser("compare"); c.add_argument("a"); c.add_argument("b"); c.set_defaults(fn=compare)
    a = ap.parse_args()
    a.fn(a)
