import json
import os
import sqlite3
import sys
import tempfile
import unittest
from datetime import date, datetime

import numpy as np
from helpers import ROOT, Env, utc  # helpers first: it puts tests/golden on sys.path
from fake_engine import png, vec

sys.path.insert(0, ROOT)
import manage  # noqa: E402
from server import bulk, db  # noqa: E402

LEGACY_SCHEMA = """
CREATE TABLE students (id INTEGER PRIMARY KEY AUTOINCREMENT, roll_no TEXT NOT NULL UNIQUE, name TEXT NOT NULL, department TEXT DEFAULT '',
  class_name TEXT DEFAULT '', section TEXT DEFAULT '', email TEXT DEFAULT '', phone TEXT DEFAULT '', active INTEGER NOT NULL DEFAULT 1, created_at TEXT NOT NULL);
CREATE TABLE student_photos (id INTEGER PRIMARY KEY AUTOINCREMENT, student_id INTEGER NOT NULL, path TEXT NOT NULL, emb BLOB NOT NULL, det_score REAL, created_at TEXT NOT NULL);
CREATE TABLE attendance (id INTEGER PRIMARY KEY AUTOINCREMENT, student_id INTEGER NOT NULL, day TEXT NOT NULL, first_seen TEXT NOT NULL, last_seen TEXT NOT NULL,
  status TEXT NOT NULL, method TEXT NOT NULL, camera TEXT, similarity REAL, snapshot TEXT, note TEXT, marked_by TEXT, face_px INTEGER, UNIQUE(student_id, day));
CREATE TABLE recognitions (id INTEGER PRIMARY KEY AUTOINCREMENT, ts TEXT NOT NULL, cam TEXT, track_id INTEGER, seq INTEGER, status TEXT NOT NULL, student_id INTEGER,
  candidate_id INTEGER, similarity REAL, second_best REAL, det_score REAL, face_px INTEGER, crop_path TEXT, resolved INTEGER NOT NULL DEFAULT 0);
CREATE TABLE users (id INTEGER PRIMARY KEY AUTOINCREMENT, username TEXT NOT NULL UNIQUE, full_name TEXT DEFAULT '', password_hash TEXT NOT NULL,
  role TEXT NOT NULL DEFAULT 'viewer', active INTEGER NOT NULL DEFAULT 1, must_change INTEGER NOT NULL DEFAULT 0, created_at TEXT NOT NULL, last_login TEXT);
CREATE TABLE settings (key TEXT PRIMARY KEY, value TEXT NOT NULL);
CREATE TABLE meta (key TEXT PRIMARY KEY, value TEXT NOT NULL);
CREATE TABLE audit_log (id INTEGER PRIMARY KEY AUTOINCREMENT, ts TEXT NOT NULL, username TEXT, action TEXT NOT NULL, detail TEXT);
"""


def make_legacy(path):
    c = sqlite3.connect(path)
    c.executescript(LEGACY_SCHEMA)
    embs = {}
    for i, (roll, name) in enumerate((("R-1", "Ann"), ("R-2", "Bob")), start=1):
        c.execute("INSERT INTO students(roll_no,name,department,class_name,section,created_at) VALUES(?,?,?,?,?,?)",
                  (roll, name, "Ops", "10", "B", "2026-01-05 09:00:00"))
        emb = vec(2 * i - 1).astype(np.float32).tobytes()
        embs[roll] = emb
        c.execute("INSERT INTO student_photos(student_id,path,emb,det_score,created_at) VALUES(?,?,?,?,?)",
                  (i, f"students/{i}/a.jpg", emb, 0.91, "2026-01-05 09:00:00"))
    c.execute("INSERT INTO attendance(student_id,day,first_seen,last_seen,status,method,camera,similarity,snapshot,face_px) VALUES(1,'2026-03-02','2026-03-02 08:50:00','2026-03-02 09:10:00','present','auto','gate',0.9,'shots/x.jpg',120)")
    c.execute("INSERT INTO attendance(student_id,day,first_seen,last_seen,status,method,camera) VALUES(2,'2026-03-02','2026-03-02 09:30:00','2026-03-02 09:30:00','late','auto','gate')")
    c.execute("INSERT INTO recognitions(ts,cam,track_id,seq,status,student_id,candidate_id,similarity,resolved) VALUES('2026-03-02 08:50:00','gate',1,1,'match',1,1,0.9,1)")
    c.execute("INSERT INTO users(username,password_hash,role,must_change,created_at) VALUES('boss','pbkdf2:legacyhash','admin',0,'2026-01-01 00:00:00')")
    c.execute("INSERT INTO users(username,password_hash,role,created_at) VALUES('teacher','pbkdf2:legacyhash2','viewer','2026-01-01 00:00:00')")
    c.executemany("INSERT INTO settings VALUES(?,?)", [("class_start", "08:30"), ("late_after_min", "10"), ("threshold", "0.4"), ("org_name", "Old College"), ("working_days", "0,1,2,3,4,5")])
    c.execute("INSERT INTO audit_log(ts,username,action,detail) VALUES('2026-03-02 08:00:00','boss','login','')")
    c.commit(); c.close()
    return embs


class MigrateFromSqlite(unittest.TestCase):
    def test_migration_is_faithful_and_idempotent(self):
        with Env() as e, tempfile.TemporaryDirectory() as d:
            legacy = os.path.join(d, "attendance.db")
            embs = make_legacy(legacy)
            st = manage.migrate_from_sqlite(e.db, legacy, "Asia/Karachi", "main", copy_files=False)
            self.assertEqual((st["people"], st["photos"], st["attendance"], st["recognitions"], st["users"]), (2, 2, 2, 1, 2))
            self.assertEqual(st["embeddings_identical"], "2/2")
            for roll, emb in embs.items():                      # byte-identical, same format
                got = e.db.scalar("SELECT ph.embedding FROM person_photos ph JOIN people p ON p.id=ph.person_id WHERE p.employee_code=?", (roll,))
                self.assertEqual(bytes(got), emb)
            a = e.db.one("SELECT a.*, p.name FROM attendance a JOIN people p ON p.id=a.person_id WHERE p.employee_code='R-1'")
            self.assertEqual(a["first_in"], utc(2026, 3, 2, 3, 50), "naive legacy 08:50 Karachi == 03:50 UTC")
            self.assertEqual((a["day"], a["status"], a["first_in_camera"], a["face_px"]), (date(2026, 3, 2), "present", "gate", 120))
            p = e.db.one("SELECT * FROM people WHERE employee_code='R-1'")
            self.assertEqual((p["kind"], p["department"], p["attrs"]["class_name"], p["attrs"]["section"]), ("employee", "Ops", "10", "B"))
            s = db.get_settings(e.db, e.office, fresh=True)
            self.assertEqual((s["work_start"], s["grace_minutes"], s["threshold"], s["work_days"]), ("08:30", 10, 0.4, "0,1,2,3,4,5"))
            self.assertEqual(db.get_global(e.db)["org_name"], "Old College")
            self.assertEqual(e.db.scalar("SELECT password_hash FROM users WHERE username='boss'"), "pbkdf2:legacyhash")
            self.assertEqual(e.db.scalar("SELECT COUNT(*) FROM user_offices"), 1, "the legacy viewer is scoped to the office; admin is global")
            st2 = manage.migrate_from_sqlite(e.db, legacy, "Asia/Karachi", "main", copy_files=False)
            self.assertEqual((st2["people"], st2["photos"], st2["attendance"], st2["recognitions"], st2["users"], st2["audit"]), (0, 0, 0, 0, 0, 0), "idempotent")
            self.assertEqual(e.db.scalar("SELECT COUNT(*) FROM attendance"), 2)

    def test_migrated_gallery_recognises_people(self):
        with Env() as e, tempfile.TemporaryDirectory() as d:
            legacy = os.path.join(d, "attendance.db")
            make_legacy(legacy)
            manage.migrate_from_sqlite(e.db, legacy, "UTC", "main", copy_files=False)
            e.camera("gate", "entry")
            r = e.see(1, "gate", utc(2026, 3, 3, 8, 0))             # ident 1 == Ann's migrated embedding vec(1)
            self.assertEqual((r["status"], r["name"], r["roll"]), ("match", "Ann", "R-1"))

    def test_new_code_refuses_to_open_a_legacy_database_file(self):
        with tempfile.TemporaryDirectory() as d:
            legacy = os.path.join(d, "attendance.db")
            make_legacy(legacy)
            c = db.SqliteConn(legacy)
            with self.assertRaises(RuntimeError) as cm:
                db.migrate(c)
            self.assertIn("migrate-from-sqlite", str(cm.exception))
            self.assertEqual(c.scalar("SELECT COUNT(*) FROM students"), 2, "legacy data untouched")


class BulkAndImport(unittest.TestCase):
    def test_bulk_enrol_folder_csv_and_rules(self):
        with Env() as e, tempfile.TemporaryDirectory() as d:
            for name, ident in (("CS-1__Ann Lee", 1), ("Bob Ray", 3)):
                os.makedirs(os.path.join(d, name))
                with open(os.path.join(d, name, "1.png"), "wb") as f:
                    f.write(png(ident))
            with open(os.path.join(d, "Carl.png"), "wb") as f:
                f.write(png(5))
            with open(os.path.join(d, "dup.png"), "wb") as f:                    # same face as Carl: refused without --force
                f.write(png(5))
            r = bulk.enroll(e.db, e.app.service, bulk.scan_folder(d), e.office, log=lambda *_: None)
            self.assertEqual(r["people"], 4 - 1 + 0, r)                          # Ann, Bob, Carl, dup -> dup refused
            self.assertEqual(e.db.scalar("SELECT employee_code FROM people WHERE name='Ann Lee'"), "CS-1")
            self.assertTrue(e.db.scalar("SELECT employee_code FROM people WHERE name='Bob Ray'").startswith("AUTO-"))
            self.assertEqual(e.db.scalar("SELECT COUNT(*) FROM people WHERE name='dup'"), 0, "no empty person left behind")
            r2 = bulk.enroll(e.db, e.app.service, bulk.scan_folder(d), e.office, log=lambda *_: None)      # re-run: adds nothing twice
            self.assertEqual(e.db.scalar("SELECT COUNT(*) FROM people"), 3)
            csvp = os.path.join(d, "people.csv")
            with open(os.path.join(d, "z.png"), "wb") as f:
                f.write(png(9))
            with open(csvp, "w") as f:
                f.write("employee_code,name,department,email,phone,photos\nZ-9,Zed,Ops,z@x.io,123,z.png\n")
            bulk.enroll(e.db, e.app.service, bulk.scan_csv(csvp), e.office, log=lambda *_: None)
            self.assertEqual(dict(e.db.one("SELECT department,email FROM people WHERE employee_code='Z-9'")), {"department": "Ops", "email": "z@x.io"})

    def test_import_cameras_and_create_admin(self):
        with Env() as e, tempfile.TemporaryDirectory() as d:
            cj = os.path.join(d, "cameras.json")
            json.dump({"defaults": {"fps": 12}, "cameras": [{"id": "Gate One", "src": "rtsp://u:p@10.0.0.5/s", "theta": 0.02},
                                                           {"id": "back", "src": "/tmp/v.mp4", "loop": True, "role": "exit"}]}, open(cj, "w"))
            class A:                                            # argparse namespace stand-in
                file, office, update = cj, "main", False
            manage.cmd_import_cameras(A)
            rows = {r["code"]: r for r in e.db.all("SELECT * FROM cameras")}
            self.assertEqual(set(rows), {"gate-one", "back"})
            self.assertEqual((rows["gate-one"]["fps"], rows["gate-one"]["motion"], rows["back"]["role"], rows["back"]["loop_file"]), (12, {"theta": 0.02}, "exit", True))
            self.assertNotIn("u:p", rows["gate-one"]["src_encrypted"])
            manage.cmd_import_cameras(A)                        # idempotent
            self.assertEqual(e.db.scalar("SELECT COUNT(*) FROM cameras"), 2)

            class B:
                username, password, role, offices, force_change = "ops", "long-enough-1", "manager", "main", False
            manage.cmd_create_admin(B)
            self.assertEqual(e.db.one("SELECT role FROM users WHERE username='ops'")["role"], "manager")
            self.assertEqual(e.db.scalar("SELECT COUNT(*) FROM user_offices"), 1)
            c = e.new_client("ops", "long-enough-1")
            self.assertEqual(c.get("/people").status_code, 200)


if __name__ == "__main__":
    unittest.main()
