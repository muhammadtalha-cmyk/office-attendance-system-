"""Adapter that drives the ORIGINAL (SQLite, 'students') code. Only used by record_baseline.py."""
import os
import sys

import cv2
import numpy as np


class LegacyAdapter:
    def __init__(self, legacy_root, data_dir, engine_factory=None):
        os.environ["ATTENDANCE_DATA"] = data_dir
        sys.path.insert(0, legacy_root)
        sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
        from server import db
        from server.engine import Face
        from server.service import AttendanceService
        from fake_engine import make_engine
        self.db = db
        db.init_db()
        self.conn = db.connect()
        self.svc = AttendanceService(engine_factory(Face) if engine_factory else make_engine(Face))

    def add_person(self, code, name):
        with self.conn:
            return self.conn.execute("INSERT INTO students(roll_no,name,created_at) VALUES(?,?,?)",
                                     (code, name, self.db.now_str())).lastrowid

    def enrol(self, pid, blobs, force=False):
        return self.svc.add_photos(self.conn, pid, blobs, force=force, cfg=self.db.get_settings(self.conn, fresh=True))

    def delete_person(self, pid):
        with self.conn:
            self.conn.execute("DELETE FROM students WHERE id=?", (pid,))
        self.db.bump_emb_version(self.conn)

    def deactivate(self, pid):
        with self.conn:
            self.conn.execute("UPDATE students SET active=0 WHERE id=?", (pid,))
        self.db.bump_emb_version(self.conn)

    def recognize(self, data, ts, cam, track, seq):
        cfg = self.db.get_settings(self.conn, fresh=True)
        bgr = cv2.imdecode(np.frombuffer(data, np.uint8), cv2.IMREAD_COLOR)
        return self.svc._recognize(self.conn, cfg, bgr, data, ts, cam, track, seq)

    def attendance_rows(self):
        rows = self.conn.execute(
            "SELECT s.name, a.day, a.status, a.method, a.first_seen, a.last_seen, a.similarity, a.snapshot, a.face_px "
            "FROM attendance a JOIN students s ON s.id=a.student_id ORDER BY a.day, a.first_seen, s.name").fetchall()
        return [{"name": r["name"], "day": r["day"], "status": r["status"], "method": r["method"],
                 "first": r["first_seen"][11:], "last": r["last_seen"][11:],
                 "similarity": None if r["similarity"] is None else round(r["similarity"], 4),
                 "has_snapshot": bool(r["snapshot"]), "face_px": r["face_px"]} for r in rows]

    def recognition_rows(self):
        rows = self.conn.execute(
            "SELECT r.*, s.name sname, c.name cname FROM recognitions r LEFT JOIN students s ON s.id=r.student_id "
            "LEFT JOIN students c ON c.id=r.candidate_id ORDER BY r.id").fetchall()
        return [{"ts": r["ts"], "status": r["status"], "name": r["sname"], "candidate": r["cname"],
                 "similarity": r["similarity"], "second": r["second_best"], "det": r["det_score"],
                 "face_px": r["face_px"], "has_crop": bool(r["crop_path"]), "resolved": bool(r["resolved"])}
                for r in rows]
