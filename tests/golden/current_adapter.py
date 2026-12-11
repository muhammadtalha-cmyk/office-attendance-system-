"""Adapter that drives the CURRENT code (people/offices/Postgres-or-SQLite). Used by golden_test.py and the bench."""
import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(os.path.dirname(HERE))
sys.path.insert(0, ROOT)
sys.path.insert(0, HERE)


class CurrentAdapter:
    def __init__(self, data_dir, engine_factory=None):
        os.environ["MG_DATA_DIR"] = data_dir
        import server.config  # ensure .env is loaded before overriding MG_DATABASE_URL
        os.environ.pop("MG_DATABASE_URL", None)
        os.environ["MG_DEFAULT_TZ"] = "UTC"
        if os.environ.get("MG_TEST_DATABASE_URL"):
            os.environ["MG_DATABASE_URL"] = os.environ["MG_TEST_DATABASE_URL"]
        from server import db
        from server.engine import Face
        from server.service import AttendanceService
        from fake_engine import make_engine
        self.db = db
        if os.environ.get("MG_TEST_DATABASE_URL"):
            c = db.connect()
            for t in ("alerts", "zone_events", "sightings", "person_last_seen", "unknown_embeddings", "unknown_clusters", "video_clips",
                      "camera_uptime", "zones", "cameras", "attendance", "recognitions", "person_photos", "people", "api_tokens",
                      "user_offices", "users", "audit_log", "office_settings", "offices", "settings", "meta", "schema_migrations"):
                c.execute(f"DROP TABLE IF EXISTS {t} CASCADE")
            c.close()
        db.init_db()
        self.conn = db.connect()
        self.office = self.conn.scalar("SELECT MIN(id) FROM offices")
        from server.app import wire_hooks       # the PRODUCTION hooks (trail, unknown clustering) must be in the measured/guarded path
        self.svc = wire_hooks(AttendanceService(engine_factory(Face) if engine_factory else make_engine(Face)))

    def add_person(self, code, name):
        with self.conn:
            return self.conn.insert("INSERT INTO people(employee_code,name,office_id,created_at) VALUES(?,?,?,?)",
                                    (code, name, self.office, self.db.utcnow()))

    def enrol(self, pid, blobs, force=False):
        return self.svc.add_photos(self.conn, pid, blobs, force=force)

    def delete_person(self, pid):
        with self.conn:
            self.conn.execute("DELETE FROM people WHERE id=?", (pid,))
        self.db.bump_emb_version(self.conn)

    def deactivate(self, pid):
        with self.conn:
            self.conn.execute("UPDATE people SET active=FALSE WHERE id=?", (pid,))
        self.db.bump_emb_version(self.conn)

    def recognize(self, data, ts, cam, track, seq):
        from datetime import timezone
        return self.svc.recognize(data, cam, track, seq, now=ts.replace(tzinfo=timezone.utc))

    def attendance_rows(self):
        rows = self.conn.all(
            "SELECT p.name, a.day, a.status, a.method, a.first_in, a.last_seen, a.similarity, a.snapshot, a.face_px "
            "FROM attendance a JOIN people p ON p.id=a.person_id ORDER BY a.day, a.first_in, p.name")
        return [{"name": r["name"], "day": r["day"].isoformat(), "status": r["status"], "method": r["method"],
                 "first": r["first_in"].strftime("%H:%M:%S"), "last": r["last_seen"].strftime("%H:%M:%S"),
                 "similarity": None if r["similarity"] is None else round(r["similarity"], 4),
                 "has_snapshot": bool(r["snapshot"]), "face_px": r["face_px"]} for r in rows]

    def recognition_rows(self):
        rows = self.conn.all(
            "SELECT r.*, s.name sname, c.name cname FROM recognitions r LEFT JOIN people s ON s.id=r.person_id "
            "LEFT JOIN people c ON c.id=r.candidate_id ORDER BY r.id")
        return [{"ts": r["ts"].strftime("%Y-%m-%d %H:%M:%S"), "status": r["status"], "name": r["sname"],
                 "candidate": r["cname"], "similarity": r["similarity"], "second": r["second_best"],
                 "det": r["det_score"], "face_px": r["face_px"], "has_crop": bool(r["crop_path"]),
                 "resolved": bool(r["resolved"])} for r in rows]
