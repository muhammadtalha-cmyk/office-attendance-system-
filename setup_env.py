#!/usr/bin/env python3
"""One-time setup: creates the two virtual environments and installs everything.

    python setup_env.py
"""
import os
import shutil
import subprocess
import sys

ROOT = os.path.dirname(os.path.abspath(__file__))


def venv_python(name):
    return os.path.join(ROOT, name, "Scripts" if os.name == "nt" else "bin", "python.exe" if os.name == "nt" else "python")


def run(cmd):
    print("  $", " ".join(cmd), flush=True)
    subprocess.check_call(cmd, cwd=ROOT)


def main():
    print(f"Python {sys.version.split()[0]} at {sys.executable}")
    if not ((3, 9) <= sys.version_info[:2] <= (3, 12)):
        print("!! MediaPipe supports Python 3.9 - 3.12. Install one of those and re-run with it "
              "(e.g.  py -3.11 setup_env.py  on Windows,  python3.11 setup_env.py  elsewhere).")
        sys.exit(1)
    missing = [t for t in ("ffmpeg", "go") if shutil.which(t) is None]
    for t in missing:
        print(f"!! '{t}' not found in PATH - install it (ffmpeg: https://ffmpeg.org  |  Go 1.22+: https://go.dev/dl)")
    for name, req in ((".venv-mp", "requirements.txt"), (".venv-app", "requirements-app.txt")):
        print(f"\n== {name} ({req})")
        if not os.path.exists(venv_python(name)):
            run([sys.executable, "-m", "venv", name])
        run([venv_python(name), "-m", "pip", "install", "--upgrade", "pip"])
        run([venv_python(name), "-m", "pip", "install", "-r", req])
    print("\nSetup finished." + ("  (Still missing: " + ", ".join(missing) + ")" if missing else ""))
    print("Next:  python run.py --src your_video.mp4")


if __name__ == "__main__":
    main()
