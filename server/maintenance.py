"""Background housekeeping (one daemon thread in the API process, every 30 s). Each step is isolated: one failing step
never stops the others, and nothing here is on the recognition hot path."""
import os
import threading
import time
from datetime import timedelta

from . import alerts, attendance, clips, config, db, events, unknowns
from .service import cleanup_old_snapshots

OFFLINE_AFTER_S = int(os.environ.get("CAMERA_OFFLINE_S", "60"))
_state = {"last": None, "snap_day": None}


def batched_delete(conn, table, col, cutoff, batch=5000):
    """DELETE in small batches so a big retention sweep never holds a long lock."""
    total = 0
    while True:
        n = conn.execute(f"DELETE FROM {table} WHERE id IN (SELECT id FROM {table} WHERE {col} < ? LIMIT {batch})", (cutoff,)).rowcount
        total += max(n, 0)
        if n < batch:
            return total


def retention(conn, now=None):
    now = now or db.utcnow()
    days = config.get("SIGHTING_RETENTION_DAYS")
    cut = now - timedelta(days=days)
    out = {"sightings": batched_delete(conn, "sightings", "ts", cut), "zone_events": batched_delete(conn, "zone_events", "ts", cut)}
    keep = max(days, db.get_global(conn)["retention_days"])
    out["recognitions"] = batched_delete(conn, "recognitions", "ts", now - timedelta(days=keep))
    out["unknowns"] = unknowns.purge_expired(conn, now)
    return out


def camera_health(conn, now=None):
    """Mark silent cameras offline (+ alert) and account uptime. Only cameras the pipeline has reported at least once."""
    now = now or db.utcnow()
    last = _state["last"]
    _state["last"] = now
    dt = min((now - last).total_seconds(), 120.0) if last else 0.0
    for c in conn.all("SELECT c.id, c.name, c.office_id, c.status, c.last_seen_at FROM cameras c WHERE c.enabled=TRUE AND c.last_seen_at IS NOT NULL"):
        silent = (now - c["last_seen_at"]).total_seconds() > OFFLINE_AFTER_S
        if silent and c["status"] != "offline":
            conn.execute("UPDATE cameras SET status='offline' WHERE id=?", (c["id"],))
            cfg = db.get_settings(conn, c["office_id"])
            alerts.raise_alert(conn, c["office_id"], "camera_offline", camera_id=c["id"], details={"camera": c["name"]},
                               dedupe=str(c["id"]), cooldown_s=int(cfg["alert_cooldown_s"]), ts=now, webhook=cfg.get("webhook_url", ""))
        if dt > 0:
            online = 0.0 if silent or c["status"] != "online" else dt
            conn.execute("INSERT INTO camera_uptime(camera_id, day, online_s, total_s) VALUES(?,?,?,?) "
                         "ON CONFLICT(camera_id, day) DO UPDATE SET online_s=camera_uptime.online_s+excluded.online_s, "
                         "total_s=camera_uptime.total_s+excluded.total_s", (c["id"], now.date(), online, dt))


def disk_guard(conn, now=None):
    if not clips.disk_low():
        return False
    for o in conn.all("SELECT id FROM offices WHERE active=TRUE"):
        cfg = db.get_settings(conn, o["id"])
        alerts.raise_alert(conn, o["id"], "disk", details={"free_gb_min": config.get("DISK_MIN_FREE_GB"), "action": "recording stopped"},
                           dedupe="disk", cooldown_s=3600, ts=now, webhook=cfg.get("webhook_url", ""))
    return True


def tick(conn, now=None, ffmpeg="ffmpeg"):
    """One maintenance pass. Returns {step: result|'error: ...'} (also used by the tests)."""
    now = now or db.utcnow()
    out = {}
    steps = [("deferred_alerts", lambda: events.flush_deferred(conn, now)),
             ("clips", lambda: clips.process_pending(conn, now, ffmpeg)),
             ("janitor", lambda: clips.run_janitor(conn, now)),
             ("camera_health", lambda: camera_health(conn, now)),
             ("disk", lambda: disk_guard(conn, now)),
             ("auto_close", lambda: sum(attendance.auto_close(conn, o["id"], db.get_settings(conn, o["id"], fresh=True), now)
                                        for o in conn.all("SELECT id FROM offices WHERE active=TRUE")))]
    if _state["snap_day"] != now.date():                    # heavy retention sweep once a day (and at start-up)
        steps.append(("retention", lambda: retention(conn, now)))
        steps.append(("snapshots", lambda: cleanup_old_snapshots(conn, db.get_global(conn)["retention_days"])))
    for name, fn in steps:
        try:
            out[name] = fn()
        except Exception as e:
            out[name] = f"error: {e!r}"
    if _state["snap_day"] != now.date() and not any(str(out.get(k, "")).startswith("error") for k in ("retention", "snapshots")):
        _state["snap_day"] = now.date()
    return out


def start(app, interval=30):
    def loop():
        while True:
            try:
                c = db.connect()
                try:
                    res = tick(c)
                finally:
                    c.close()
                bad = {k: v for k, v in res.items() if str(v).startswith("error")}
                if bad:
                    print(f"[maintenance] {bad}", flush=True)
            except Exception as e:                           # database down: keep trying
                print(f"[maintenance] cycle failed: {e!r}", flush=True)
            time.sleep(interval)
    threading.Thread(target=loop, daemon=True, name="maintenance").start()
