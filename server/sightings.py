"""Sightings (the trail), person_last_seen (O(1) 'last seen'), 'who is where', per-camera recent people.

Trails are built from FACE-CONFIRMED sightings plus TRACK events from each camera; gaps between cameras are real and
documented (docs/LIMITATIONS.md). Writes are debounced: the first sighting per person per camera, then at most one row
every `sighting_interval_s` while the person stays in view.
"""
import shutil
import threading
import time
from datetime import timedelta

from . import alerts, config, db

_lock = threading.Lock()
_last = {}            # (person_id, camera_id) -> ts of the last row written
TRACK_MAP = {}        # (camera_code, track_id) -> (person_id, monotonic time)


def _prune(d, limit=5000):
    if len(d) > limit:
        for k in list(d)[: len(d) - limit // 2]:
            d.pop(k, None)


def record(conn, cfg, ctx, pid, ts, sim, snapshot, track, source, status=None):
    """Debounced trail row + unconditional last-seen upsert. Returns True when a row was written."""
    key = (pid, ctx["camera_id"])
    with _lock:
        last = _last.get(key)
    wrote = False
    if last is None or (ts - last).total_seconds() >= int(cfg["sighting_interval_s"]):
        conn.insert("INSERT INTO sightings(ts, person_id, camera_id, office_id, track_id, similarity, snapshot, source, status)"
                    " VALUES(?,?,?,?,?,?,?,?,?)",
                    (ts, pid, ctx["camera_id"], ctx["office_id"], track, sim, snapshot, source, status))
        with _lock:
            _last[key] = ts
            _prune(_last)
        wrote = True
        _after_hours(conn, cfg, ctx, pid, ts, snapshot)
    conn.execute(
        "INSERT INTO person_last_seen(person_id, camera_id, office_id, ts, snapshot) VALUES(?,?,?,?,?) "
        "ON CONFLICT(person_id) DO UPDATE SET camera_id=excluded.camera_id, office_id=excluded.office_id, ts=excluded.ts, "
        "snapshot=COALESCE(excluded.snapshot, person_last_seen.snapshot) WHERE excluded.ts >= person_last_seen.ts",
        (pid, ctx["camera_id"], ctx["office_id"], ts, snapshot))
    return wrote


def _after_hours(conn, cfg, ctx, pid, ts, snapshot):
    if not int(cfg.get("after_hours_alert") or 0):
        return
    lt = ts.astimezone(ctx["tz"])
    hm = lt.strftime("%H:%M")
    off = lt.weekday() not in db.working_days(cfg) or hm < str(cfg["work_start"]) or hm > str(cfg["work_end"])
    if off:
        alerts.raise_alert(conn, ctx["office_id"], "after_hours", camera_id=ctx["camera_id"], person_id=pid, snapshot=snapshot,
                           details={"local_time": lt.strftime("%Y-%m-%d %H:%M")}, dedupe=f"{pid}|{lt.date()}",
                           cooldown_s=int(cfg["alert_cooldown_s"]), ts=ts, webhook=cfg.get("webhook_url", ""))


def on_match(conn, cfg, ctx, pid, ts, sim, crop, track, status, fpx):
    """Hook called by AttendanceService after a confirmed match."""
    with _lock:
        TRACK_MAP[(ctx["code"], track)] = (pid, time.monotonic())
        _prune(TRACK_MAP)
    record(conn, cfg, ctx, pid, ts, sim, crop, track, "recognition", status)
    from . import events
    events.reconcile(conn, ctx["code"], track, pid)


def person_for_track(code, track):
    with _lock:
        v = TRACK_MAP.get((code, track))
    return v[0] if v else None


def forget_track(code, track):
    with _lock:
        TRACK_MAP.pop((code, track), None)


def reset_cache():
    with _lock:
        _last.clear()
        TRACK_MAP.clear()


# ---------------------------------------------------------------- queries
def last_seen(conn, pid):
    r = conn.one("SELECT l.*, c.name AS camera_name, c.code AS camera_code, o.name AS office_name FROM person_last_seen l "
                 "LEFT JOIN cameras c ON c.id=l.camera_id LEFT JOIN offices o ON o.id=l.office_id WHERE l.person_id=?", (pid,))
    return r


def trail(conn, pid, t_from=None, t_to=None, limit=500, allowed_offices=None):
    where, params = ["s.person_id=?"], [pid]
    if t_from:
        where.append("s.ts >= ?")
        params.append(t_from)
    if t_to:
        where.append("s.ts <= ?")
        params.append(t_to)
    if allowed_offices is not None:
        if not allowed_offices:
            return []
        where.append(f"s.office_id IN ({','.join('?' * len(allowed_offices))})")
        params += list(allowed_offices)
    return conn.all("SELECT s.*, c.name AS camera_name, c.code AS camera_code, c.role AS camera_role FROM sightings s "
                    "LEFT JOIN cameras c ON c.id=s.camera_id WHERE " + " AND ".join(where) + " ORDER BY s.ts ASC LIMIT ?",
                    params + [limit])


def who_is_where(conn, office_id, window_min, now=None):
    """Everyone last seen in this office within the window, with the camera they were last on."""
    cutoff = (now or db.utcnow()) - timedelta(minutes=window_min)
    return conn.all(
        "SELECT l.person_id, l.ts, l.snapshot, p.name, p.kind, p.employee_code, c.id AS camera_id, c.name AS camera_name "
        "FROM person_last_seen l JOIN people p ON p.id=l.person_id LEFT JOIN cameras c ON c.id=l.camera_id "
        "WHERE l.office_id=? AND l.ts >= ? AND p.active=TRUE ORDER BY c.name, l.ts DESC", (office_id, cutoff))


def camera_recent(conn, camera_id, n=20):
    return conn.all("SELECT s.ts, s.similarity, s.snapshot, s.source, p.id AS person_id, p.name, p.kind FROM sightings s "
                    "JOIN people p ON p.id=s.person_id WHERE s.camera_id=? ORDER BY s.ts DESC LIMIT ?", (camera_id, n))


def capture_alert_snapshot(code, ts):
    """Copy the camera's latest live snapshot next to the alert (None if the camera has none)."""
    import os
    src = os.path.join(config.snapshots_dir(), f"{code}.jpg")
    if not os.path.exists(src):
        return None
    lt = ts.astimezone(db.UTC)
    rel = f"shots/alerts/{lt:%Y%m%d}/{lt:%H%M%S}_{code}.jpg"
    dst = os.path.join(config.data_dir(), rel)
    os.makedirs(os.path.dirname(dst), exist_ok=True)
    try:
        shutil.copyfile(src, dst)
    except OSError:
        return None
    return rel
