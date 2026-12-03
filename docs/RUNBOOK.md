# Runbook

## First start
```
python setup_env.py                          # two virtualenvs (.venv-mp, .venv-app)
cp .env.example .env && docker compose up -d db      # PostgreSQL (or see "Native PostgreSQL" in README.md)
python tests/run_all.py                      # verify THIS machine: python tests + go vet/build/test + golden
python run.py --src tests/fixtures/video.mp4 --fast
```
Open http://localhost:8000, log in `admin` / `admin123` (you are forced to change it). **Change the default password immediately.**

## Day-to-day
| Task | How |
|---|---|
| Add / edit / disable a camera | UI *Cameras* (no restart; the supervisor applies it within `CAMERA_POLL_S`, only that camera restarts) |
| Draw zones / lines / restricted areas | *Cameras -> Zones* (needs a live snapshot, i.e. the camera must have been online once) |
| Import cameras from a file | `python manage.py import-cameras cameras.json --office main [--update]` |
| Bulk enrol | `python manage.py enroll-bulk --dir <folder> [--csv people.csv] [--office main] [--force]` |
| Reset an admin password | `python manage.py create-admin --username admin --password '<new>'` |
| Retention sweep now | `python manage.py cleanup` (also runs automatically: janitor every 30 s, retention daily) |
| Switch to production retention | `MG_PROFILE=prod` (or individual `BUFFER_SECONDS=...` etc., see `.env.example`) |
| Profile the Go pipeline | `python run.py --pprof 127.0.0.1:6060` then `go tool pprof http://127.0.0.1:6060/debug/pprof/profile` |
| Fall back to the original single-process mode | `python run.py --static --src ... ` (no hot-reload / recording / zones) |

## Backups (what to back up)
1. **PostgreSQL**: `pg_dump motiongate > backup.sql` (people, embeddings, attendance, everything).
2. **`data/`** (photos, snapshots) **including `data/secret.key`** - without that key (or `MG_SECRET_KEY`) the stored camera URLs cannot be decrypted and sessions are invalidated. Keep it out of git and out of shared backups.
3. `recordings/` and `clips/` are a rolling buffer and short-lived clips - normally not backed up.

## Upgrade
`git pull` / replace files -> `python manage.py migrate` (also runs at server start; idempotent) -> restart. Migrations only ever add files; never edit an applied one.

## Moving from the original single-office SQLite version
1. Stop the old system. Keep `data/attendance.db`.
2. `python manage.py migrate-from-sqlite data/attendance.db --tz <time zone the old times were recorded in> --office main`
3. It prints counts and `embeddings_identical: N/N` (it aborts the switch-over if any embedding differs). The old file is opened read-only and is not modified. Photos/snapshots in `data/students|shots` keep working in place.

## Putting it behind HTTPS / a reverse proxy
Terminate TLS in the proxy and forward to :8000. **Do not forward `/api/internal/*` or `/recognize`**: they are trusted by source address (localhost) plus a token, and behind a same-host proxy every request looks local - block those paths at the proxy. Set `MG_INTERNAL_STRICT=1` to also require the token on the legacy calls. Set the session cookie `Secure` flag at the proxy.

## Sizing
Recording ~0.45 GB per hour per Mbit/s (4 Mbit/s = 1.8 GB/h). Buffer disk = cameras x bitrate x `BUFFER_SECONDS`. Keep `DISK_MIN_FREE_GB` above what the janitor + clips can consume between 30 s sweeps. One MediaPipe pass is ~55 ms on the reference 1-core sandbox; motion gating means a camera only costs that while something moves - measure on your hardware with `bench/`.

## Troubleshooting
| Symptom | Check |
|---|---|
| `PostgreSQL is not reachable` at start | `docker compose ps`; `MG_DATABASE_URL`; port 5432 free |
| Camera stays `offline` | *Test connection* (when not recording); URL/credentials; `-rtsp_transport tcp`; camera client limit |
| No recordings | camera `record` flag; `DISK_MIN_FREE_GB`; the camera's key-frame interval (long GOP -> long segments); ffmpeg errors in the pipeline log |
| Recordings play nowhere | codec fell back to MPEG-TS (`.ts`) - see `docs/LIMITATIONS.md` |
| Zone alerts never fire | camera role/zone `active`; zone drawn on the current resolution (normalised, so fine); track must reach the zone with the foot point; `alert_cooldown_s` |
| Someone is `absent` though seen | they were only seen on `inside` cameras in an office that has an `entry` camera -> mark manually / add an entry camera |
| "This SQLite file is a LEGACY database" | run `manage.py migrate-from-sqlite` instead of pointing the new server at the old file |
