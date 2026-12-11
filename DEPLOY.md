# MotionGate Office — Beginner Deployment Guide (`optimized v1`)

Follow these steps from start to finish on a fresh macOS, Linux/Ubuntu, or Windows machine. Everything needed (including the pre-built Attendance Web UI) is already in the repository — **no Node.js / npm required**.

---

## Step 1 — Install Prerequisites (once per machine)

1. **Git** (`git --version`)
2. **Python 3.9 – 3.12** *(use **3.11 or 3.12**; MediaPipe does not support Python 3.13+)*
   - macOS: `brew install python@3.12`
   - Ubuntu / Debian: `sudo apt update && sudo apt install -y python3.12 python3.12-venv`
   - Windows: Install Python 3.12 from python.org (`py -3.12 --version`)
3. **Go 1.22+** — https://go.dev/dl (`go version` to verify)
4. **FFmpeg & FFprobe** in `PATH` (`ffmpeg -version`)
   - macOS: `brew install ffmpeg`
   - Ubuntu / Debian: `sudo apt install -y ffmpeg`
   - Windows: `winget install Gyan.FFmpeg` (then open a new terminal)
5. **Docker Desktop / Docker Engine** *(recommended for PostgreSQL 16)*, **or** native PostgreSQL 14+

---

## Step 2 — Download the Code

```bash
git clone https://github.com/muhammadtalha-cmyk/office-attendance-system-.git
cd office-attendance-system-
```
*(Or if deploying from `MotionGate-Office-Deploy.zip`, run `unzip MotionGate-Office-Deploy.zip -d office-attendance-system- && cd office-attendance-system-`.)*

---

## Step 3 — Create Your `.env` Config

```bash
cp .env.example .env
```
*(Windows PowerShell: `Copy-Item .env.example .env`)*

Optional edits in `.env`:
- `MG_DEFAULT_TZ=Asia/Karachi` (set your office timezone, e.g., `UTC`, `Asia/Dubai`, `America/New_York`)
- `MG_PROFILE=prod` for production retention (default `test` keeps shorter buffers)
- If PostgreSQL port `5432` is already busy on this machine, set `POSTGRES_PORT=5433` and change `:5432` to `:5433` in `MG_DATABASE_URL`.

---

## Step 4 — Start PostgreSQL

**Using Docker (easiest):**
```bash
docker compose up -d db
```

*(Without Docker: install PostgreSQL locally, run `createuser motiongate -P` with password `motiongate`, `createdb -O motiongate motiongate`, and keep `MG_DATABASE_URL=postgresql://motiongate:motiongate@127.0.0.1:5432/motiongate` in `.env`.)*

---

## Step 5 — One-Time Python Setup

Creates `.venv-mp` (MediaPipe) and `.venv-app` (Flask + InsightFace + PostgreSQL) and installs all dependencies:

```bash
python3 setup_env.py
```
*(Windows: `py -3.12 setup_env.py`)*

Run database migrations to initialize tables and the default `admin` account:
```bash
.venv-app/bin/python manage.py migrate
```
*(Windows: `.venv-app\Scripts\python.exe manage.py migrate`)*

---

## Step 6 — Start MotionGate

### Quick test with sample video:
```bash
python3 run.py --src tests/fixtures/video.mp4 --loop --fast
```

### Standard multi-camera startup (recommended for office / laptops):
```bash
python3 run.py --width 640 --fps 8 --extra "-mpevery 2"
```

On first start:
- The Go binary (`motiongate`) compiles automatically for your OS/CPU.
- InsightFace downloads the `buffalo_l` model (~280 MB) into `~/.insightface`.

Useful `--extra` performance flags (already enabled with sensible defaults):
- `-hwaccel auto` (hardware decode for H.264/H.265; pass `-hwaccel none` if a GPU driver has trouble)
- `-minface 36` (skip tiny faces `<36px`)
- `-shotage 8` (drop stale queued shots older than 8s)
- `-maxunknown 2` (stop re-sending unknown tracks unless face grows ~1.4x bigger)
- Environment variable `MG_FAST_DET=320` (default; speeds up gate crop face detection ~4x on CPU)

---

## Step 7 — Log In & Add Cameras

1. Open **http://localhost:8000** in your browser.
2. Sign in with:
   - **Username:** `admin`
   - **Password:** `admin123`
   - Set your new password when prompted.
3. Go to **Cameras → Add camera**:
   - Paste your RTSP URL, e.g. `rtsp://admin:pass@192.168.1.50:554/stream1`
   - **Tip:** If your camera password has `@` in it, write `%40` instead (example: `hik@12345` → `hik%4012345`).
   - Pick the role: `entry` (check-in), `exit` (check-out), `inside` (trail), or `restricted` (alerts).
   - Click **Open live camera** on any camera card to verify live moving video.
4. Go to **People → Enrol person** (or bulk enroll):
   ```bash
   .venv-app/bin/python manage.py enroll-bulk --dir path/to/photos --office main
   ```

---

## Step 8 — Stop, Verify, or Update Later

- **Stop cleanly:** Press `Ctrl+C` in the terminal running `run.py`, or run `./stop_demo.sh` (macOS/Linux).
- **Run all self-tests:**
  ```bash
  .venv-app/bin/python tests/run_all.py
  ```
- **Pull future updates from GitHub:**
  ```bash
  ./stop_demo.sh
  git pull origin main
  .venv-app/bin/python manage.py migrate
  python3 run.py --width 640 --fps 8 --extra "-mpevery 2"
  ```
