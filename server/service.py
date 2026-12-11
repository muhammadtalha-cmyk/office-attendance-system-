"""Recognition + attendance logic (no web code in here, so it can be unit-tested).

The recognition decision code below (_rank, choose_face, thresholds, margin, voting, strong/weak rule, quality gates,
cooldown/upgrade) is carried over from the original line for line. What changed: tables (people/person_photos), the
office/camera context (settings + time zone per office) and what happens AFTER a decision (attendance by camera role,
sightings, unknown clustering via optional hooks that can never alter a decision).
tests/golden_test.py proves the decisions are identical to the original.
"""
import os
import re
import threading
import time
import uuid
from datetime import timedelta

import cv2
import numpy as np

from . import attendance, config, db

EMB_DIM = 512


# ------------------------------------------------------------------ helpers
def choose_face(faces, shape):
    """Several faces in one crop (people walking side by side): take the one nearest the centre
    among the reasonably large ones, otherwise the largest."""
    biggest = max(f.area for f in faces)
    cands = [f for f in faces if f.area >= 0.4 * biggest]
    h, w = shape[:2]
    cx, cy = w / 2.0, h / 2.0

    def dist(f):
        fx, fy = (f.bbox[0] + f.bbox[2]) / 2.0, (f.bbox[1] + f.bbox[3]) / 2.0
        return (fx - cx) ** 2 + (fy - cy) ** 2

    return min(cands, key=dist)


def _safe(s):
    return re.sub(r"[^A-Za-z0-9_-]+", "_", str(s))[:32] or "x"


def write_file(rel, data):
    full = os.path.join(config.data_dir(), rel)
    os.makedirs(os.path.dirname(full), exist_ok=True)
    with open(full, "wb") as f:
        f.write(data)


class AttendanceService:
    def __init__(self, engine):
        self.engine = engine
        self._lock = threading.Lock()
        self._M = np.empty((0, EMB_DIM), dtype=np.float32)
        self._owners = np.empty((0,), dtype=np.int64)
        self._ver = -1
        self._votes = {}       # (cam, person_id) -> [timestamps]
        self.heartbeat = {}    # cam -> last heartbeat time
        self._cams = None      # camera code -> context (refreshed every 5 s)
        self._cams_t = 0.0
        self.on_match = None   # optional hooks (sightings, ...): fn(conn, cfg, ctx, pid, ts, sim, crop, track, status, fpx)
        self.on_unknown = None  # fn(conn, cfg, ctx, face, crop, ts, track) -> None; errors are swallowed

    # ------------------------------------------------------------ camera/office context
    def camera_ctx(self, conn, code):
        """Which office/camera/role does this camera code belong to. Unknown codes (e.g. the legacy single-camera
        'gate') fall back to the first active office with the 'entry' role, exactly like the original gate behaviour."""
        now = time.time()
        with self._lock:
            stale = self._cams is None or now - self._cams_t > 5
        if stale:
            rows = conn.rows("SELECT c.id, c.code, c.role, c.office_id, o.timezone, c.enabled FROM cameras c "
                             "JOIN offices o ON o.id = c.office_id")
            entry_offices = {r[3] for r in rows if r[2] == "entry" and r[5]}
            cams = {r[1]: {"camera_id": r[0], "code": r[1], "role": r[2], "office_id": r[3], "tz": db.tz_of(r[4]),
                           "office_has_entry": r[3] in entry_offices} for r in rows}
            o = conn.rows("SELECT id, timezone FROM offices WHERE active = TRUE ORDER BY id LIMIT 1")
            default = {"camera_id": None, "code": "", "role": "entry", "office_id": o[0][0], "tz": db.tz_of(o[0][1]),
                       "office_has_entry": True} if o else None
            with self._lock:
                self._cams, self._cams_t = (cams, default), now
        cams, default = self._cams
        if code in cams:
            return cams[code]
        return {**default, "code": code}

    def invalidate_cameras(self):
        with self._lock:
            self._cams = None

    # ------------------------------------------------------------ index
    def _index(self, conn):
        """Embedding matrix of all ACTIVE people. Reloads itself when the DB version changes,
        even if the change was made by another process (e.g. the bulk-enrol script)."""
        ver = db.emb_version(conn)
        with self._lock:
            if ver != self._ver:
                rows = conn.rows("SELECT p.person_id, p.embedding FROM person_photos p "
                                 "JOIN people s ON s.id = p.person_id WHERE s.active = TRUE ORDER BY p.id")
                if rows:
                    mat = np.stack([np.frombuffer(r[1], dtype=np.float32) for r in rows]).astype(np.float32)
                    norms = np.linalg.norm(mat, axis=1, keepdims=True)
                    norms[norms == 0] = 1.0
                    self._M = mat / norms
                    self._owners = np.array([r[0] for r in rows], dtype=np.int64)
                else:
                    self._M = np.empty((0, EMB_DIM), dtype=np.float32)
                    self._owners = np.empty((0,), dtype=np.int64)
                self._ver = ver
            return self._M, self._owners

    @staticmethod
    def _rank(M, owners, emb):
        """-> (best_person_id, s1, second_best_person_sim or None)"""
        sims = M @ emb
        order = np.argsort(-sims)
        best = int(owners[order[0]])
        s1, s2 = float(sims[order[0]]), None
        for j in order[1:]:
            if int(owners[j]) != best:
                s2 = float(sims[j])
                break
        return best, s1, s2

    # ------------------------------------------------------------ files
    @staticmethod
    def _write(rel, data):
        write_file(rel, data)

    def _save_crop(self, data, ts, cam, track):
        lt = ts.astimezone(db.UTC)
        rel = "/".join(["shots", lt.strftime("%Y%m%d"),
                        f"{lt.strftime('%H%M%S')}_{_safe(cam)}_t{track}_{uuid.uuid4().hex[:6]}.jpg"])
        self._write(rel, data)
        return rel

    # ------------------------------------------------------------ recognition
    def recognize(self, data, cam="gate", track=0, seq=0, now=None):
        t0 = time.time()
        bgr = cv2.imdecode(np.frombuffer(data, np.uint8), cv2.IMREAD_COLOR)
        if bgr is None:
            return {"status": "error", "error": "bad image"}
        conn = db.connect()
        try:
            ctx = self.camera_ctx(conn, cam)
            cfg = db.get_settings(conn, ctx["office_id"])
            res = self._recognize(conn, cfg, bgr, data, now or db.utcnow(), cam, track, seq, ctx)
        finally:
            conn.close()
        res["ms"] = round((time.time() - t0) * 1000.0, 1)
        return res

    def _log(self, conn, ctx, ts, cam, track, seq, status, pid, cand, s1, s2, det, fpx, crop, resolved):
        with conn:
            return conn.insert(
                "INSERT INTO recognitions(ts, office_id, camera_id, cam, track_id, seq, status, person_id, candidate_id,"
                " similarity, second_best, det_score, face_px, crop_path, resolved) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                (ts, ctx["office_id"], ctx["camera_id"], cam, track, seq, status, pid, cand,
                 None if s1 is None else round(s1, 4), None if s2 is None else round(s2, 4),
                 None if det is None else round(det, 3), fpx, crop, bool(resolved)))

    def _recognize(self, conn, cfg, bgr, raw, ts, cam, track, seq, ctx):
        out = {"id": None, "status": None, "name": None, "roll": None, "student_id": None, "person_id": None,
               "similarity": None, "second": None, "closest": None, "det_score": None, "face_px": None,
               "resolved": False}

        # tiny head crops: upscale so the detector / aligner have something to work with
        h, w = bgr.shape[:2]
        scale, work = 1.0, bgr
        if max(h, w) < 256:
            scale = 320.0 / max(h, w)
            work = cv2.resize(bgr, None, fx=scale, fy=scale, interpolation=cv2.INTER_CUBIC)

        faces = self.engine.faces(work, fast=True)
        if not faces:
            out.update(status="no_face", id=self._log(conn, ctx, ts, cam, track, seq, "no_face", None, None,
                                                       None, None, None, None, None, True))
            return out

        face = choose_face(faces, work.shape)
        fpx = int(round(face.width / scale))
        out["det_score"], out["face_px"] = round(face.det_score, 3), fpx
        if face.det_score < cfg["min_det"] or fpx < cfg["min_face"]:
            out.update(status="low_quality", id=self._log(conn, ctx, ts, cam, track, seq, "low_quality", None, None,
                                                           None, None, face.det_score, fpx, None, True))
            return out

        M, owners = self._index(conn)
        if len(owners) == 0:
            crop = self._save_crop(raw, ts, cam, track)
            out.update(status="unknown", id=self._log(conn, ctx, ts, cam, track, seq, "unknown", None, None, None,
                                                       None, face.det_score, fpx, crop, False))
            self._unknown_hook(conn, cfg, ctx, face, crop, ts, track, fpx)
            return out

        pid, s1, s2 = self._rank(M, owners, face.emb)
        per = conn.one("SELECT id, name, employee_code FROM people WHERE id=?", (pid,))
        out.update(similarity=round(s1, 3), second=None if s2 is None else round(s2, 3))

        matched = s1 >= cfg["threshold"] and (s2 is None or (s1 - s2) >= cfg["margin"])
        if not matched:
            crop = self._save_crop(raw, ts, cam, track)
            out.update(status="unknown", closest=per["name"] if per else None,
                       id=self._log(conn, ctx, ts, cam, track, seq, "unknown", None, pid, s1, s2, face.det_score,
                                    fpx, crop, False))
            self._unknown_hook(conn, cfg, ctx, face, crop, ts, track, fpx)
            return out

        # matched: strong single sighting, or repeated sightings of the same person
        now = time.time()
        with self._lock:
            key = (cam, pid)
            hits = [t for t in self._votes.get(key, []) if now - t <= cfg["confirm_window_s"]] + [now]
            self._votes[key] = hits
            if len(self._votes) > 2000:   # housekeeping
                self._votes = {k: v for k, v in self._votes.items() if v and now - v[-1] <= 600}
        confirmed = s1 >= cfg["strong_sim"] or len(hits) >= cfg["confirm_hits"]

        out.update(name=per["name"], roll=per["employee_code"], student_id=pid, person_id=pid)
        if not confirmed:
            crop = self._save_crop(raw, ts, cam, track)
            out.update(status="review", closest=per["name"],
                       id=self._log(conn, ctx, ts, cam, track, seq, "review", None, pid, s1, s2, face.det_score,
                                    fpx, crop, False))
            return out

        # ---- confirmed -> attendance (by camera role) + trail
        today = ts.astimezone(ctx["tz"]).date()
        existing = conn.one("SELECT id, last_seen, face_px FROM attendance WHERE person_id=? AND office_id=? AND day=?",
                            (pid, ctx["office_id"], today))
        need_crop = True
        if existing:
            if existing["last_seen"] is not None:
                need_crop = (ts - existing["last_seen"]).total_seconds() >= cfg["cooldown_s"]
            if fpx > (existing["face_px"] or 0):
                need_crop = True
        crop = self._save_crop(raw, ts, cam, track) if need_crop else None
        action = attendance.apply_sighting(conn, cfg, ctx, pid, ts, s1, crop, fpx)
        with conn:  # earlier "maybe" sightings of this person are now explained
            conn.execute("UPDATE recognitions SET resolved=TRUE WHERE resolved=FALSE AND candidate_id=? "
                         "AND status='review' AND ts>=?", (pid, ts - timedelta(seconds=120)))
        status = {"new": "match", "upgraded": "upgraded", "already": "already", "seen": "seen"}[action]
        out.update(status=status, resolved=True, closest=None,
                   id=self._log(conn, ctx, ts, cam, track, seq, status, pid, pid, s1, s2, face.det_score, fpx, crop, True))
        if self.on_match is not None:
            try:
                self.on_match(conn, cfg, ctx, pid, ts, s1, crop, track, status, fpx)
            except Exception as e:                       # the trail must never break recognition
                print(f"[service] on_match hook failed: {e!r}", flush=True)
        return out

    def _unknown_hook(self, conn, cfg, ctx, face, crop, ts, track, fpx):
        if self.on_unknown is None:
            return
        try:
            self.on_unknown(conn, cfg, ctx, face, crop, ts, track, fpx)
        except Exception as e:
            print(f"[service] on_unknown hook failed: {e!r}", flush=True)

    # ------------------------------------------------------------ enrolment
    def analyze_photo(self, data, min_det=0.60):
        """Validate an enrolment photo. -> dict(ok, error | (emb, det, jpeg))"""
        img = cv2.imdecode(np.frombuffer(data, np.uint8), cv2.IMREAD_COLOR)
        if img is None:
            return {"ok": False, "error": "Not a valid image file."}
        h, w = img.shape[:2]
        if max(h, w) > 1600:
            f = 1600.0 / max(h, w)
            img = cv2.resize(img, None, fx=f, fy=f, interpolation=cv2.INTER_AREA)
        faces = sorted(self.engine.faces(img), key=lambda f: f.area, reverse=True)
        if not faces:
            return {"ok": False, "error": "No face found - use a clear, front-facing photo."}
        best = faces[0]
        if best.det_score < min_det:
            return {"ok": False, "error": f"Face is not clear enough (confidence {best.det_score:.2f})."}
        if len(faces) > 1 and faces[1].area >= 0.5 * best.area and faces[1].det_score >= 0.6:
            return {"ok": False, "error": "More than one face in the photo - use a photo of one person."}
        ok, jpg = cv2.imencode(".jpg", img, [cv2.IMWRITE_JPEG_QUALITY, 92])
        return {"ok": True, "emb": best.emb, "det": best.det_score, "jpeg": jpg.tobytes()}

    def find_duplicate(self, conn, emb, exclude_pid, thr):
        M, owners = self._index(conn)
        if len(owners) == 0:
            return None
        sims = M @ emb
        for j in np.argsort(-sims):
            if int(owners[j]) != exclude_pid:
                if float(sims[j]) >= thr:
                    r = conn.one("SELECT name, employee_code FROM people WHERE id=?", (int(owners[j]),))
                    return (r["name"], r["employee_code"] or "", float(sims[j])) if r else None
                return None
        return None

    def add_photos(self, conn, pid, blobs, force=False, cfg=None):
        """Enrol several photos for one person. -> list of (filename, ok, message)"""
        if cfg is None:
            home = conn.scalar("SELECT office_id FROM people WHERE id=?", (pid,))
            cfg = db.get_settings(conn, home or conn.scalar("SELECT MIN(id) FROM offices"))
        results, added = [], 0
        for fname, data in blobs:
            a = self.analyze_photo(data)
            if not a["ok"]:
                results.append((fname, False, a["error"]))
                continue
            if not force:
                dup = self.find_duplicate(conn, a["emb"], pid, cfg["dup_enroll_sim"])
                if dup:
                    results.append((fname, False, f"This face looks like {dup[0]} ({dup[1]}), similarity "
                                                  f"{dup[2]:.2f}. Tick 'enrol anyway' if they are different people."))
                    continue
            rel = f"people/{pid}/{uuid.uuid4().hex[:12]}.jpg"
            self._write(rel, a["jpeg"])
            conn.insert("INSERT INTO person_photos(person_id, path, embedding, det_score, created_at) VALUES(?,?,?,?,?)",
                        (pid, rel, a["emb"].astype(np.float32).tobytes(), a["det"], db.utcnow()))
            added += 1
            results.append((fname, True, "Enrolled"))
        if added:
            db.bump_emb_version(conn)
        return results

    def add_photo_from_file(self, conn, pid, rel_path):
        with open(os.path.join(config.data_dir(), rel_path), "rb") as f:
            data = f.read()
        a = self.analyze_photo(data, min_det=0.5)
        if not a["ok"]:
            return False, a["error"]
        rel = f"people/{pid}/{uuid.uuid4().hex[:12]}.jpg"
        self._write(rel, a["jpeg"])
        conn.insert("INSERT INTO person_photos(person_id, path, embedding, det_score, created_at) VALUES(?,?,?,?,?)",
                    (pid, rel, a["emb"].astype(np.float32).tobytes(), a["det"], db.utcnow()))
        db.bump_emb_version(conn)
        return True, "Added to the person's face gallery."

    @staticmethod
    def delete_files(paths):
        for p in paths:
            if p:
                try:
                    os.remove(os.path.join(config.data_dir(), p))
                except OSError:
                    pass


# ------------------------------------------------------------------ maintenance
def referenced_snapshots(conn):
    """Every image path still referenced by something that must keep working (attendance, trails, alerts, unknowns)."""
    keep = set()
    for sql in ("SELECT snapshot FROM attendance WHERE snapshot IS NOT NULL",
                "SELECT snapshot FROM sightings WHERE snapshot IS NOT NULL",
                "SELECT snapshot FROM person_last_seen WHERE snapshot IS NOT NULL",
                "SELECT snapshot FROM unknown_embeddings WHERE snapshot IS NOT NULL",
                "SELECT best_snapshot FROM unknown_clusters WHERE best_snapshot IS NOT NULL",
                "SELECT snapshot FROM alerts WHERE snapshot IS NOT NULL",
                "SELECT snapshot FROM zone_events WHERE snapshot IS NOT NULL"):
        keep.update(r[0] for r in conn.rows(sql))
    return keep


def cleanup_old_snapshots(conn, days):
    """Delete unmatched snapshots (and their rows) older than `days`. Anything still referenced is kept."""
    if days <= 0:
        return 0
    cutoff = db.utcnow() - timedelta(days=days)
    keep = referenced_snapshots(conn)
    rows = conn.rows("SELECT id, crop_path FROM recognitions WHERE ts < ? AND status NOT IN ('match','already','seen','upgraded')",
                     (cutoff,))
    n = 0
    for _id, p in rows:
        if p and p not in keep:
            try:
                os.remove(os.path.join(config.data_dir(), p))
            except OSError:
                pass
        n += 1
    if n:
        with conn:
            conn.execute("DELETE FROM recognitions WHERE ts < ? AND status NOT IN ('match','already','seen','upgraded')", (cutoff,))
    return n
