"""Attendance rules. All day boundaries and the Late rule use the OFFICE time zone (stored times are UTC)."""
from datetime import datetime, timedelta

from . import db

STATUSES = ("present", "late", "absent", "leave")


def office_day(ts, tz):
    return ts.astimezone(tz).date()


def compute_status(ts, cfg, tz):
    """'present' on time, 'late' strictly after work_start + grace (office local time)."""
    lt = ts.astimezone(tz)
    try:
        h, m = [int(x) for x in str(cfg["work_start"]).split(":")[:2]]
    except (ValueError, KeyError):
        h, m = 9, 0
    limit = lt.replace(hour=h, minute=m, second=0, microsecond=0) + timedelta(minutes=int(cfg["grace_minutes"]))
    return "late" if lt > limit else "present"


def mark_attendance(conn, cfg, tz, office_id, pid, ts, cam, sim, snapshot, method="auto", by=None, note=None,
                    status=None, face_px=None):
    """Create the day's row if there is none, or upgrade the snapshot if this face is larger (same flow as the
    original). Returns 'new' | 'upgraded' | 'already'. One row per person per office per day."""
    day = ts.astimezone(tz).date()
    st = status or compute_status(ts, cfg, tz)
    try:
        with conn:
            ex = conn.one("SELECT id, last_out, face_px, similarity FROM attendance WHERE person_id=? AND office_id=? AND day=?",
                          (pid, office_id, day))
            if not ex:
                conn.insert("INSERT INTO attendance(person_id, office_id, day, first_in, last_seen, status, method,"
                            " first_in_camera, similarity, snapshot, note, marked_by, face_px) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?)",
                            (pid, office_id, day, ts, ts, st, method, cam, sim, snapshot, note, by, face_px))
                return "new"
            old_fpx, new_fpx = ex["face_px"] or 0, face_px or 0
            reentered = ex["last_out"] is not None and (ts - ex["last_out"]).total_seconds() >= int(cfg["cooldown_s"])
            clear = ", last_out=NULL, last_out_camera=NULL" if reentered else ""
            if snapshot and new_fpx > old_fpx:
                new_sim = max(ex["similarity"] or 0.0, sim or 0.0)
                conn.execute(f"UPDATE attendance SET last_seen=?, snapshot=?, similarity=?, face_px=?{clear} WHERE id=?",
                             (ts, snapshot, new_sim, new_fpx, ex["id"]))
                return "upgraded"
            conn.execute(f"UPDATE attendance SET last_seen=?{clear} WHERE id=?", (ts, ex["id"]))
            return "already"
    except db.IntegrityError:          # two sightings raced to create the same day's row
        return "already"


def apply_sighting(conn, cfg, ctx, pid, ts, sim, snapshot, face_px):
    """Role-aware attendance for a confirmed face.
       entry (or any camera when the office has no entry camera) -> check-in  ('new'|'upgraded'|'already')
       exit                                                      -> check-out of an existing day ('already' | 'seen')
       inside/restricted/other (when the office has an entry cam) -> keeps the day alive, never creates it ('already'|'seen')"""
    tz, office_id, role, code = ctx["tz"], ctx["office_id"], ctx["role"], ctx["code"]
    if role == "entry" or (role != "exit" and not ctx["office_has_entry"]):
        return mark_attendance(conn, cfg, tz, office_id, pid, ts, code, sim, snapshot, "auto", face_px=face_px)
    day = ts.astimezone(tz).date()
    ex = conn.one("SELECT id, first_in, last_out FROM attendance WHERE person_id=? AND office_id=? AND day=?", (pid, office_id, day))
    if not ex or ex["first_in"] is None:
        return "seen"
    if role == "exit":
        conn.execute("UPDATE attendance SET last_out=?, last_out_camera=?, last_seen=? WHERE id=?", (ts, code, ts, ex["id"]))
    else:
        reentered = ex["last_out"] is not None and (ts - ex["last_out"]).total_seconds() >= int(cfg["cooldown_s"])
        conn.execute("UPDATE attendance SET last_seen=?" + (", last_out=NULL, last_out_camera=NULL" if reentered else "") +
                     " WHERE id=?", (ts, ex["id"]))
    return "already"


def manual_mark(conn, tz, office_id, pid, day, status, reason, user, now=None):
    """Manual present/late/leave/absent with a REQUIRED reason. Returns 'created' | 'updated'. Caller audits."""
    if status not in STATUSES:
        raise ValueError("status must be one of " + ", ".join(STATUSES))
    if not (reason or "").strip():
        raise ValueError("a reason is required for manual attendance changes")
    now = now or db.utcnow()
    first_in = None
    if status in ("present", "late"):
        local_now = now.astimezone(tz)
        first_in = datetime.combine(day, local_now.time(), tzinfo=tz).astimezone(db.UTC) if day != local_now.date() else now
    with conn:
        ex = conn.one("SELECT id FROM attendance WHERE person_id=? AND office_id=? AND day=?", (pid, office_id, day))
        if ex:
            conn.execute("UPDATE attendance SET status=?, method='manual', note=?, marked_by=?,"
                         " first_in=COALESCE(first_in, ?) WHERE id=?", (status, reason.strip(), user, first_in, ex["id"]))
            return "updated"
        conn.insert("INSERT INTO attendance(person_id, office_id, day, first_in, last_seen, status, method, note, marked_by)"
                    " VALUES(?,?,?,?,?,?,'manual',?,?)", (pid, office_id, day, first_in, first_in, status, reason.strip(), user))
        return "created"


def auto_close(conn, office_id, cfg, now=None):
    """Close open days (no exit sighting) once nobody saw the person for auto_checkout_after minutes:
    last_out = last_seen. Returns the number of rows closed."""
    mins = int(cfg.get("auto_checkout_after") or 0)
    if mins <= 0:
        return 0
    cutoff = (now or db.utcnow()) - timedelta(minutes=mins)
    r = conn.execute("UPDATE attendance SET last_out=last_seen, last_out_camera='auto' WHERE office_id=? AND last_out IS NULL "
                     "AND first_in IS NOT NULL AND last_seen IS NOT NULL AND last_seen < ?", (office_id, cutoff))
    return r.rowcount
