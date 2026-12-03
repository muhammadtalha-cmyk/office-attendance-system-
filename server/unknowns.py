"""Unknown-people tracking: faces that match nobody are clustered into stable 'Unknown #N' identities.

Runs ONLY when a best-shot was sent, passed the quality gate, and failed to match (status 'unknown') - never per frame.
A separate, conservative threshold (`unknown_threshold`, default 0.50) decides whether a face joins an existing cluster.
Centroid = running mean of member embeddings, re-normalised. Members per cluster are capped. Clusters expire.
"""
import os
import shutil
import threading
import time
import uuid
from datetime import timedelta

import numpy as np

from . import alerts, config, db, sightings

MAX_MEMBERS = 20
_lock = threading.Lock()
_cache = {"M": None, "ids": None, "t": 0.0}


def _invalidate():
    with _lock:
        _cache["M"] = None


def _centroids(conn, now):
    with _lock:
        if _cache["M"] is not None and time.time() - _cache["t"] < 5:
            return _cache["M"], _cache["ids"]
    rows = conn.rows("SELECT person_id, centroid FROM unknown_clusters WHERE expires_at > ?", (now,))
    if rows:
        M = np.stack([np.frombuffer(r[1], dtype=np.float32) for r in rows]).astype(np.float32)
        ids = np.array([r[0] for r in rows], dtype=np.int64)
    else:
        M, ids = np.empty((0, 512), np.float32), np.empty((0,), np.int64)
    with _lock:
        _cache.update(M=M, ids=ids, t=time.time())
    return M, ids


def retention(cfg):
    return timedelta(hours=float(config.get("UNKNOWN_RETENTION_HOURS")))


def _norm(v):
    n = float(np.linalg.norm(v))
    return (v / n if n > 0 else v).astype(np.float32)


def assign(conn, cfg, ctx, emb, snapshot, ts, face_px, det_score, track=0):
    """-> (person_id, is_new_cluster)"""
    emb = _norm(np.asarray(emb, dtype=np.float32))
    M, ids = _centroids(conn, ts)
    pid, new = None, False
    if len(ids):
        sims = M @ emb
        j = int(np.argmax(sims))
        if float(sims[j]) >= float(cfg["unknown_threshold"]):
            pid = int(ids[j])
    with conn:
        if pid is None:
            seq = int(conn.scalar("SELECT value FROM meta WHERE key='unknown_seq'") or 0) + 1
            conn.execute("UPDATE meta SET value=? WHERE key='unknown_seq'", (str(seq),))
            pid = conn.insert("INSERT INTO people(kind, name, office_id, active, created_at) VALUES('unknown',?,?,TRUE,?)",
                              (f"Unknown #{seq}", ctx["office_id"], ts))
            conn.execute("INSERT INTO unknown_clusters(person_id, seq, centroid, member_count, first_seen, last_seen,"
                         " best_snapshot, best_face_px, expires_at) VALUES(?,?,?,?,?,?,?,?,?)",
                         (pid, seq, emb.tobytes(), 1, ts, ts, snapshot, face_px, ts + retention(cfg)))
            new = True
        else:
            c = conn.one("SELECT centroid, member_count, best_face_px FROM unknown_clusters WHERE person_id=?", (pid,))
            n = c["member_count"]
            cent = _norm(np.frombuffer(c["centroid"], dtype=np.float32) * n + emb)
            better = face_px and face_px > (c["best_face_px"] or 0)
            conn.execute("UPDATE unknown_clusters SET centroid=?, member_count=member_count+1, last_seen=?, expires_at=?"
                         + (", best_snapshot=?, best_face_px=?" if better else "") + " WHERE person_id=?",
                         [cent.tobytes(), ts, ts + retention(cfg)] + ([snapshot, face_px] if better else []) + [pid])
        conn.insert("INSERT INTO unknown_embeddings(person_id, embedding, snapshot, camera_id, ts, face_px, det_score) VALUES(?,?,?,?,?,?,?)",
                    (pid, emb.tobytes(), snapshot, ctx["camera_id"], ts, face_px, det_score))
        extra = conn.scalar("SELECT COUNT(*) FROM unknown_embeddings WHERE person_id=?", (pid,)) - MAX_MEMBERS
        if extra > 0:                                  # keep the biggest faces; drop the smallest first
            conn.execute("DELETE FROM unknown_embeddings WHERE id IN (SELECT id FROM unknown_embeddings WHERE person_id=? "
                         "ORDER BY COALESCE(face_px,0) ASC, id ASC LIMIT ?)", (pid, extra))
    _invalidate()
    return pid, new


def on_unknown(conn, cfg, ctx, face, crop, ts, track, fpx):
    """Hook called by AttendanceService for status 'unknown' (after the quality gate)."""
    pid, new = assign(conn, cfg, ctx, face.emb, crop, ts, fpx, face.det_score, track)
    sightings.record(conn, cfg, ctx, pid, ts, None, crop, track, "recognition", "unknown")
    with sightings._lock:
        sightings.TRACK_MAP[(ctx["code"], track)] = (pid, time.monotonic())
    if new and int(cfg.get("unknown_alert") or 0):
        name = conn.scalar("SELECT name FROM people WHERE id=?", (pid,))
        alerts.raise_alert(conn, ctx["office_id"], "unknown_person", camera_id=ctx["camera_id"], person_id=pid, snapshot=crop,
                           details={"name": name}, dedupe=f"{ctx['camera_id']}", cooldown_s=int(cfg["alert_cooldown_s"]),
                           ts=ts, webhook=cfg.get("webhook_url", ""))


# ---------------------------------------------------------------- management (UI / API)
def list_unknowns(conn, office_ids=None, limit=200):
    where, params = ["p.kind='unknown'"], []
    if office_ids is not None:
        if not office_ids:
            return []
        where.append(f"p.office_id IN ({','.join('?' * len(office_ids))})")
        params += list(office_ids)
    return conn.all("SELECT p.id, p.name, p.office_id, u.seq, u.member_count, u.first_seen, u.last_seen, u.best_snapshot, "
                    "u.expires_at, l.camera_id AS last_camera_id, c.name AS last_camera "
                    "FROM people p JOIN unknown_clusters u ON u.person_id=p.id LEFT JOIN person_last_seen l ON l.person_id=p.id "
                    "LEFT JOIN cameras c ON c.id=l.camera_id WHERE " + " AND ".join(where) + " ORDER BY u.last_seen DESC LIMIT ?",
                    params + [limit])


def _best_embeddings(conn, pid, k=5):
    return conn.all("SELECT embedding, snapshot, det_score FROM unknown_embeddings WHERE person_id=? "
                    "ORDER BY COALESCE(face_px,0) DESC, id DESC LIMIT ?", (pid, k))


def _copy_into_gallery(conn, rows, target):
    n = 0
    for r in rows:
        rel = f"people/{target}/{uuid.uuid4().hex[:12]}.jpg"
        src = os.path.join(config.data_dir(), r["snapshot"]) if r["snapshot"] else None
        if src and os.path.exists(src):
            os.makedirs(os.path.dirname(os.path.join(config.data_dir(), rel)), exist_ok=True)
            shutil.copyfile(src, os.path.join(config.data_dir(), rel))
        else:
            rel = r["snapshot"] or rel
        conn.insert("INSERT INTO person_photos(person_id, path, embedding, det_score, created_at) VALUES(?,?,?,?,?)",
                    (target, rel, bytes(r["embedding"]), r["det_score"], db.utcnow()))
        n += 1
    return n


def promote(conn, unknown_id, *, name=None, employee_code=None, kind="employee", department="", target_person_id=None):
    """Turn an unknown into a NEW named person (same row: its whole trail is kept) or merge it into an EXISTING one.
    Either way its best embeddings + snapshots go into the gallery so recognition improves. Returns the person id."""
    u = conn.one("SELECT p.*, c.person_id AS has_cluster FROM people p JOIN unknown_clusters c ON c.person_id=p.id WHERE p.id=? AND p.kind='unknown'", (unknown_id,))
    if not u:
        raise ValueError("not an unknown person")
    emb = _best_embeddings(conn, unknown_id)
    with conn:
        if target_person_id:
            t = conn.one("SELECT id FROM people WHERE id=? AND kind IN ('employee','visitor')", (target_person_id,))
            if not t:
                raise ValueError("target person not found")
            tid = t["id"]
            _copy_into_gallery(conn, emb, tid)
            _repoint(conn, unknown_id, tid)
            conn.execute("DELETE FROM people WHERE id=?", (unknown_id,))           # cascades cluster + embeddings
        else:
            if not (name or "").strip():
                raise ValueError("a name is required")
            if kind not in ("employee", "visitor"):
                raise ValueError("kind must be employee or visitor")
            tid = unknown_id
            try:
                conn.execute("UPDATE people SET kind=?, name=?, employee_code=?, department=?, promoted_from_unknown_id=? WHERE id=?",
                             (kind, name.strip(), (employee_code or "").strip() or None, department, unknown_id, unknown_id))
            except db.IntegrityError:
                raise ValueError("that employee code is already used")
            _copy_into_gallery(conn, emb, tid)
            conn.execute("DELETE FROM unknown_embeddings WHERE person_id=?", (unknown_id,))
            conn.execute("DELETE FROM unknown_clusters WHERE person_id=?", (unknown_id,))
        db.bump_emb_version(conn)
    _invalidate()
    return tid


def _repoint(conn, src, dst):
    for t in ("sightings", "zone_events", "alerts"):
        conn.execute(f"UPDATE {t} SET person_id=? WHERE person_id=?", (dst, src))
    a = conn.one("SELECT * FROM person_last_seen WHERE person_id=?", (src,))
    b = conn.one("SELECT ts FROM person_last_seen WHERE person_id=?", (dst,))
    if a and (not b or a["ts"] > b["ts"]):
        conn.execute("DELETE FROM person_last_seen WHERE person_id IN (?,?)", (src, dst))
        conn.execute("INSERT INTO person_last_seen(person_id, camera_id, office_id, ts, zone_id, snapshot) VALUES(?,?,?,?,?,?)",
                     (dst, a["camera_id"], a["office_id"], a["ts"], a["zone_id"], a["snapshot"]))


def merge(conn, keep_id, drop_id):
    """Merge two unknown clusters: `drop` joins `keep` (embeddings, trail, centroid)."""
    if keep_id == drop_id:
        raise ValueError("pick two different unknowns")
    a = conn.one("SELECT * FROM unknown_clusters WHERE person_id=?", (keep_id,))
    b = conn.one("SELECT * FROM unknown_clusters WHERE person_id=?", (drop_id,))
    if not a or not b:
        raise ValueError("both must be unknown people")
    with conn:
        na, nb = a["member_count"], b["member_count"]
        cent = _norm(np.frombuffer(a["centroid"], np.float32) * na + np.frombuffer(b["centroid"], np.float32) * nb)
        better_b = (b["best_face_px"] or 0) > (a["best_face_px"] or 0)
        conn.execute("UPDATE unknown_clusters SET centroid=?, member_count=?, first_seen=?, last_seen=?, expires_at=?,"
                     " best_snapshot=?, best_face_px=? WHERE person_id=?",
                     (cent.tobytes(), na + nb, min(a["first_seen"], b["first_seen"]), max(a["last_seen"], b["last_seen"]),
                      max(a["expires_at"], b["expires_at"]), b["best_snapshot"] if better_b else a["best_snapshot"],
                      max(a["best_face_px"] or 0, b["best_face_px"] or 0), keep_id))
        conn.execute("UPDATE unknown_embeddings SET person_id=? WHERE person_id=?", (keep_id, drop_id))
        _repoint(conn, drop_id, keep_id)
        conn.execute("DELETE FROM people WHERE id=?", (drop_id,))
    _invalidate()


def delete(conn, unknown_id):
    paths = [r[0] for r in conn.rows("SELECT snapshot FROM unknown_embeddings WHERE person_id=?", (unknown_id,))]
    with conn:
        conn.execute("DELETE FROM people WHERE id=? AND kind='unknown'", (unknown_id,))
    _invalidate()
    return paths


def purge_expired(conn, now=None):
    """Retention: remove expired clusters (people rows cascade) and their now-orphaned snapshot files. -> count"""
    now = now or db.utcnow()
    from .service import referenced_snapshots
    ids = [r[0] for r in conn.rows("SELECT person_id FROM unknown_clusters WHERE expires_at <= ? LIMIT 5000", (now,))]
    keep = referenced_snapshots(conn) if ids else set()
    for pid in ids:
        paths = delete(conn, pid)
        for p in paths:
            if p and p not in keep:
                try:
                    os.remove(os.path.join(config.data_dir(), p))
                except OSError:
                    pass
    return len(ids)
