#!/usr/bin/env python3
"""Starts everything: (PostgreSQL must be up) -> MediaPipe service -> attendance server/dashboard -> Go supervisor.

    python run.py --src tests/fixtures/video.mp4 --fast     # try it with a recorded video
    python run.py --src "rtsp://user:pass@192.168.1.50:554/stream1" --cam lobby
    python run.py --config cameras.json                      # import several cameras (then manage them in the web UI)
    python run.py                                            # cameras are managed in the web UI (Cameras page); hot-reloaded
    python run.py --dashboard-only                           # no cameras / pipeline, just admin and enrolment work

Dashboard: http://localhost:8000   (first login admin / admin123 - you must change it)
Pipeline monitor: http://localhost:8080
Database: MG_DATABASE_URL (PostgreSQL, see .env.example / docker-compose.yml). Unset = a local SQLite file (dev only).
"""
import argparse
import json
import os
import shutil
import signal
import subprocess
import sys
import threading
import time
import urllib.request

ROOT = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, ROOT)
EXE = os.path.join(ROOT, "motiongate" + (".exe" if os.name == "nt" else ""))
procs = []


def venv_python(name):
    p = os.path.join(ROOT, name, "Scripts" if os.name == "nt" else "bin", "python.exe" if os.name == "nt" else "python")
    return p if os.path.exists(p) else None


def pump(proc, tag):
    for line in iter(proc.stdout.readline, b""):
        sys.stdout.write(f"[{tag}] " + line.decode(errors="replace"))
        sys.stdout.flush()


def start(tag, cmd, env=None):
    p = subprocess.Popen(cmd, cwd=ROOT, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                         env={**os.environ, "PYTHONUNBUFFERED": "1", **(env or {})})
    procs.append(p)
    threading.Thread(target=pump, args=(p, tag), daemon=True).start()
    return p


def wait_http(url, proc, tag, timeout):
    t0 = time.time()
    while time.time() - t0 < timeout:
        if proc.poll() is not None:
            sys.exit(f"\n{tag} stopped unexpectedly (see its log above).")
        try:
            urllib.request.urlopen(url, timeout=2).read()
            return
        except Exception:
            time.sleep(1)
    sys.exit(f"\n{tag} did not become ready within {timeout}s.")


def stop_all(*_):
    for p in procs:
        if p.poll() is None:
            p.terminate()
    time.sleep(1)
    for p in procs:
        if p.poll() is None:
            p.kill()


def manage(app_py, *args, check=True):
    return subprocess.run([app_py, "manage.py", *args], cwd=ROOT, check=check)


def wait_database(app_py, timeout=40):
    """PostgreSQL may still be starting (docker compose up -d db). Retry `manage.py migrate` for a while."""
    url = os.environ.get("MG_DATABASE_URL", "")
    if not url.startswith("postgres"):
        print("Database: local SQLite file (development only). For production set MG_DATABASE_URL to PostgreSQL - see .env.example.")
        return
    t0 = time.time()
    while True:
        r = subprocess.run([app_py, "manage.py", "migrate"], cwd=ROOT, capture_output=True, text=True)
        if r.returncode == 0:
            print("Database: PostgreSQL ready -", r.stdout.strip().splitlines()[0] if r.stdout.strip() else "migrated")
            return
        if time.time() - t0 > timeout:
            sys.exit("PostgreSQL is not reachable:\n" + (r.stderr or r.stdout)[-600:] +
                     "\nStart it with:  docker compose up -d db     (or see 'Native PostgreSQL' in README.md)")
        time.sleep(2)


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--src", help="video file or rtsp:// URL (imported as a camera)")
    ap.add_argument("--config", help="cameras.json (imported as cameras; later edits are made in the web UI)")
    ap.add_argument("--cam", default="gate", help="camera code for --src (default: gate)")
    ap.add_argument("--role", default="entry", help="role for --src: entry|exit|inside|restricted|other (default entry)")
    ap.add_argument("--loop", action="store_true", help="loop a video file")
    ap.add_argument("--fast", action="store_true", help="play video files as fast as possible instead of real time")
    ap.add_argument("--width", type=int, default=960, help="processing width; use 1280 if faces are small")
    ap.add_argument("--fps", type=int, default=15)
    ap.add_argument("--port", type=int, default=8000, help="dashboard port")
    ap.add_argument("--gate-port", type=int, default=8080, help="pipeline monitor port")
    ap.add_argument("--public", action="store_true", help="make dashboard + monitor reachable from other PCs on the LAN")
    ap.add_argument("--dashboard-only", action="store_true")
    ap.add_argument("--static", action="store_true",
                    help="ORIGINAL mode: cameras from --src/--config only, no hot-reload / recording / zones (fallback, baseline benchmarks)")
    ap.add_argument("--pprof", default="", help="serve Go pprof, e.g. 127.0.0.1:6060 (off by default)")
    ap.add_argument("--profile", choices=["test", "prod"], help="MG_PROFILE (retention/buffer defaults); default test")
    ap.add_argument("--extra", default="", help="extra flags for the Go pipeline, e.g. \"-theta 0.008 -hold 3\"")
    a = ap.parse_args()
    if a.profile:
        os.environ["MG_PROFILE"] = a.profile

    mp_py, app_py = venv_python(".venv-mp"), venv_python(".venv-app")
    if not mp_py or not app_py:
        sys.exit("Virtual environments missing. Run first:  python setup_env.py")
    if not a.dashboard_only:
        if a.src and "://" not in a.src and not os.path.exists(a.src):
            sys.exit(f"Video file not found: {a.src}")
        if a.static and not (a.src or a.config):
            sys.exit("--static needs --src or --config")
        if shutil.which("go") is None:
            sys.exit("Go is not installed (need 1.22+): https://go.dev/dl")
        if shutil.which("ffmpeg") is None:
            sys.exit("ffmpeg is not installed / not in PATH: https://ffmpeg.org")

    from server import config      # stdlib only
    host = "0.0.0.0" if a.public else "127.0.0.1"
    signal.signal(signal.SIGINT, lambda *x: (stop_all(), sys.exit(0)))
    signal.signal(signal.SIGTERM, lambda *x: (stop_all(), sys.exit(0)))
    try:
        wait_database(app_py)
        manage(app_py, "migrate")
        if not a.dashboard_only and not a.static:
            if a.src:                         # a quick-start camera, stored like any other (credentials encrypted)
                cj = os.path.join(config.data_dir(), "run_camera.json")
                with open(cj, "w", encoding="utf-8") as f:
                    json.dump({"cameras": [{"id": a.cam, "src": a.src, "fps": a.fps, "width": a.width, "loop": a.loop,
                                            "role": a.role, "record": "://" in a.src}]}, f)
                manage(app_py, "import-cameras", cj, "--update")
            if a.config:
                manage(app_py, "import-cameras", a.config, "--update")

        if not a.dashboard_only:
            print("Starting MediaPipe service ...")
            mp = start("mediapipe", [mp_py, "mediapipe_service.py", "--port", "8765"])
            wait_http("http://127.0.0.1:8765/health", mp, "MediaPipe service", 90)

        print("Starting attendance server (first run downloads the ~280 MB face model - please wait) ...")
        srv = start("server", [app_py, "-m", "server.app", "--host", host, "--port", str(a.port)])
        wait_http(f"http://127.0.0.1:{a.port}/health", srv, "Attendance server", 900)

        if not a.dashboard_only:
            print("Building pipeline ...")
            subprocess.check_call(["go", "build", "-o", EXE, "."], cwd=ROOT)
            cmd = [EXE, "-mp", "http://127.0.0.1:8765", "-face", "-rec", f"http://127.0.0.1:{a.port}",
                   "-width", str(a.width), "-fps", str(a.fps), "-addr", f"{'0.0.0.0' if a.public else '127.0.0.1'}:{a.gate_port}",
                   "-seg", str(config.get("SEG_SECONDS"))]
            if a.static:
                cmd += ["-config", a.config] if a.config else ["-src", a.src, "-cam", a.cam]
                if a.loop:
                    cmd.append("-loop")
            else:                              # supervisor mode: the server owns the camera list (hot-reload)
                cmd += ["-api", f"http://127.0.0.1:{a.port}", "-poll", f"{config.get('CAMERA_POLL_S')}s"]
            if a.fast:
                cmd.append("-realtime=false")
            if a.pprof:
                cmd += ["-pprof", a.pprof]
            if a.extra:
                cmd += a.extra.split()
            start("pipeline", cmd, env={"MG_INTERNAL_TOKEN": config.internal_token(), "TZ": "UTC"})

        print(f"\n  Dashboard:         http://localhost:{a.port}")
        if not a.dashboard_only:
            print(f"  Pipeline monitor:  http://localhost:{a.gate_port}")
        print(f"  Profile: {config.profile()}  |  buffer {config.get('BUFFER_SECONDS')} s  |  Press Ctrl+C to stop everything.\n")
        pipe = procs[-1] if not a.dashboard_only else None
        services = [p for p in procs if p is not pipe]
        told = False
        while all(p.poll() is None for p in services):
            if pipe is not None and pipe.poll() is not None and not told:
                told = True
                print("\nPipeline finished (video ended?). The dashboard keeps running - Ctrl+C to quit.")
            time.sleep(1)
        print("\nA background service stopped - shutting down.")
    finally:
        stop_all()


if __name__ == "__main__":
    main()
