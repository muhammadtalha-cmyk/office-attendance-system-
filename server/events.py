"""Ingest of the batched track/zone events posted by the Go pipeline (POST /api/internal/events).

Event JSON (ts = unix milliseconds):
  {"t":"track","cam":"gate","track":5,"ev":"enter|beat|leave","ts":...}
  {"t":"zone","cam":"gate","track":5,"zone":12,"ev":"enter|exit|cross_in|cross_out|dwell","ts":...}
A batch carries an optional "batch" id; a re-sent batch (after a 503) is ignored, and each batch is ONE transaction.
"""
import threading
import time
from collections import OrderedDict
from datetime import datetime, timedelta

from . import alerts, db, sightings, zones

_lock = threading.Lock()
_PENDING = {}                      # (cam, track) -> [zone_event ids whose person was unknown at the time]
_DEFER = {}                        # (cam, track, zone_id) -> (ts, zone_row, event_id, ctx, cfg)   (restricted entries, grace)
_SEEN_BATCH = OrderedDict()
RESTRICTED_GRACE_S = 3.0           # wait this long for the face to be recognised before alerting as 'unidentified'


def reconcile(conn, cam, track, pid):
    """The track was just identified: back-fill person_id on its earlier events."""
    with _lock:
        ids = _PENDING.pop((cam, track), [])
    if ids:
        conn.execute(f"UPDATE zone_events SET person_id=? WHERE id IN ({','.join('?' * len(ids))}) AND person_id IS NULL",
                     [pid, *ids])


def _ts(ms, now):
    try:
        t = datetime.fromtimestamp(float(ms) / 1000.0, db.UTC)
    except (TypeError, ValueError, OverflowError, OSError):
        return now
    return t if abs((t - now).total_seconds()) < 86400 else now        # ignore absurd clocks


def _zone(conn, zid, cache):
    if zid not in cache:
        cache[zid] = conn.one("SELECT * FROM zones WHERE id=? AND active=TRUE", (zid,))
    return cache[zid]


def _evaluate(conn, zone, person_row, ts, ctx, cfg, track, snapshot_ts):
    lt = ts.astimezone(ctx["tz"])
    if zone["kind"] == "restricted":
        reason = zones.check_restricted(zone, person_row, lt)
        if reason is None:
            return
        who = person_row["id"] if person_row else f"track{track}"
        alerts.raise_alert(conn, ctx["office_id"], "restricted_zone", camera_id=ctx["camera_id"], zone_id=zone["id"],
                           person_id=person_row["id"] if person_row else None,
                           snapshot=sightings.capture_alert_snapshot(ctx["code"], snapshot_ts),
                           details={"reason": reason, "zone": zone["name"], "track": track,
                                    "person": person_row["name"] if person_row else None},
                           dedupe=f"{zone['id']}|{who}", cooldown_s=int(cfg["alert_cooldown_s"]), ts=ts,
                           webhook=cfg.get("webhook_url", ""))
    elif zone["alert_enabled"]:
        alerts.raise_alert(conn, ctx["office_id"], "restricted_zone", camera_id=ctx["camera_id"], zone_id=zone["id"],
                           person_id=person_row["id"] if person_row else None,
                           details={"reason": "zone alert", "zone": zone["name"], "track": track},
                           dedupe=f"{zone['id']}|{person_row['id'] if person_row else track}",
                           cooldown_s=int(cfg["alert_cooldown_s"]), ts=ts, webhook=cfg.get("webhook_url", ""))


def flush_deferred(conn, now=None, force=False):
    """Evaluate restricted-zone entries that were waiting for the person to be identified."""
    now = now or db.utcnow()
    with _lock:
        due = [(k, v) for k, v in _DEFER.items() if force or (now - v[0]).total_seconds() >= RESTRICTED_GRACE_S]
        for k, _ in due:
            _DEFER.pop(k, None)
    for (cam, track, _zid), (ts, zone, ev_id, ctx, cfg) in due:
        pid = sightings.person_for_track(cam, track)
        person = conn.one("SELECT id, name, department FROM people WHERE id=?", (pid,)) if pid else None
        _evaluate(conn, zone, person, ts, ctx, cfg, track, ts)
    return len(due)


def ingest(conn, service, body, now=None):
    now = now or db.utcnow()
    evs = body.get("events") or []
    bid = body.get("batch")
    with _lock:
        if bid and bid in _SEEN_BATCH:
            return {"ok": True, "duplicate": True, "n": 0}
    zcache, n = {}, 0
    with conn:
        for e in evs[:2000]:
            cam, track = str(e.get("cam", "")), int(e.get("track", 0) or 0)
            ctx = service.camera_ctx(conn, cam)
            cfg = db.get_settings(conn, ctx["office_id"])
            ts = _ts(e.get("ts"), now)
            kind, ev = e.get("t"), e.get("ev")
            pid = sightings.person_for_track(cam, track)
            if kind == "track":
                if ev in ("enter", "beat") and pid:
                    sightings.record(conn, cfg, ctx, pid, ts, None, None, track, "track_heartbeat", "beat")
                    if ctx["role"] != "exit":
                        conn.execute("UPDATE attendance SET last_seen=? WHERE person_id=? AND office_id=? AND day=? AND last_seen < ?",
                                     (ts, pid, ctx["office_id"], ts.astimezone(ctx["tz"]).date(), ts))
                elif ev == "leave":
                    sightings.forget_track(cam, track)
            elif kind == "zone":
                z = _zone(conn, int(e.get("zone", 0) or 0), zcache)
                if z is None or ev not in ("enter", "exit", "cross_in", "cross_out", "dwell"):
                    continue
                ev_id = conn.insert("INSERT INTO zone_events(ts, camera_id, zone_id, person_id, track_id, event) VALUES(?,?,?,?,?,?)",
                                    (ts, z["camera_id"], z["id"], pid, track, ev))
                if pid is None:
                    with _lock:
                        _PENDING.setdefault((cam, track), []).append(ev_id)
                if ev in ("enter", "cross_in") and pid:
                    conn.execute("UPDATE person_last_seen SET zone_id=? WHERE person_id=?", (z["id"], pid))
                if ev in ("enter", "cross_in", "dwell") and (z["kind"] == "restricted" or z["alert_enabled"]):
                    if pid is None and z["kind"] == "restricted":
                        with _lock:
                            _DEFER[(cam, track, z["id"])] = (ts, z, ev_id, ctx, cfg)
                    else:
                        person = conn.one("SELECT id, name, department FROM people WHERE id=?", (pid,)) if pid else None
                        _evaluate(conn, z, person, ts, ctx, cfg, track, ts)
            n += 1
        flush_deferred(conn, now)
    if bid:
        with _lock:
            _SEEN_BATCH[bid] = time.time()
            while len(_SEEN_BATCH) > 200:
                _SEEN_BATCH.popitem(last=False)
    return {"ok": True, "n": n}
