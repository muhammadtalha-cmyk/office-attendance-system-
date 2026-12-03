You are setting up and running a project that is already in the current folder (Motiongate Attendance: a Go + Python college gate attendance system using face recognition). Do NOT rewrite the project. Your job is to install, build, run and verify it, fixing only genuine environment/compile problems.

## 1. Check prerequisites (report versions)
- Python 3.9–3.12 (MediaPipe does not support 3.13+). If the default python is newer, find/install 3.11 or 3.12 and use it below.
- Go 1.22+  (`go version`)
- ffmpeg in PATH  (`ffmpeg -version`)
Install anything missing (Windows: winget/choco; macOS: brew; Linux: apt). On Windows, `pip install insightface` needs "Microsoft C++ Build Tools"; if it fails, install them (or a prebuilt insightface wheel for that Python version) and retry.

## 2. Install
`python setup_env.py`  (creates .venv-mp for MediaPipe and .venv-app for the Flask server + InsightFace; two venvs on purpose).

## 3. Verify without any model download
`.venv-app/bin/python tests/smoke_test.py`  (Windows: `.venv-app\Scripts\python tests\smoke_test.py`) — must end with ALL PASSED.

## 4. Compile-check the Go pipeline
`go vet ./... && go build -o motiongate .`
The Go code was edited without a compiler available. If there are compile errors, fix them with the smallest possible change (files: camera.go, main.go, worker.go, recognizer.go, resolved.go) and tell me exactly what you changed. Do not change behaviour.

## 5. Run the dashboard and enrol a test student
`python run.py --dashboard-only`  (first start downloads ~280 MB InsightFace model; wait for it).
Open http://localhost:8000, log in `admin` / `admin123`, set a new password, then enrol a student with 2–3 clear face photos (or put photos in enroll_photos/ and run `.venv-app/bin/python bulk_enroll.py`). Stop with Ctrl+C.

## 6. Run the full pipeline on a test video
I will provide a phone video of me walking/looking away. Run:
`python run.py --src <path-to-video> --fast`   (add `--loop` to repeat; drop `--fast` for real-time)
Watch the logs: `[gate] ... shot #1`, then `[gate] track=.. -> match name=...`. Then open http://localhost:8000 → "Today's attendance" and confirm my row shows the enrolled photo beside the gate snapshot.

## 7. If recognition misses or mis-labels
Do not change code first. Use Dashboard → Settings (threshold 0.30–0.45, margin) and enrol 3–5 photos with slight head turns; try `--width 1280`; run with `DEBUG_BESTSHOT=1` to see why best shots are skipped. Report findings.

## 8. Final report
List: versions found, anything installed, any code change (file + why), smoke-test result, whether the Go build passed, and the URLs. Do not commit secrets; leave the default admin password change to me.
