import os
import re
import unittest
from datetime import date, datetime, timedelta

from helpers import Env, utc

from server import alerts, clips, config, db, maintenance


class DbLayer(unittest.TestCase):
    def test_placeholder_translation_for_postgres(self):
        self.assertEqual(db._to_pg("SELECT 1 WHERE a=? AND b LIKE '%x?%' AND c=?"), "SELECT 1 WHERE a=%s AND b LIKE '%%x?%%' AND c=%s")
        self.assertEqual(db._to_pg("SELECT '100%' , ?"), "SELECT '100%%' , %s")

    def test_postgres_rendering_of_migrations_is_clean(self):
        """The PostgreSQL path cannot be executed in every environment, so at least lint what it would run."""
        for fn in sorted(os.listdir(db.MIGRATIONS_DIR)):
            with open(os.path.join(db.MIGRATIONS_DIR, fn), encoding="utf-8") as f:
                raw = re.sub(r"--[^\n]*", "", f.read())                   # tokens mentioned in comments do not count
            stmts = db._statements(raw, "postgres")
            self.assertTrue(stmts and all(s.split()[0] in ("CREATE", "ALTER", "INSERT") for s in stmts), fn)
            joined = "\n".join(stmts)
            for bad in ("AUTOINCREMENT", "PRAGMA", "{PK}", "{BPK}", "INSERT OR", "IFNULL(", "datetime('now')"):
                self.assertNotIn(bad, joined, f"{fn}: {bad}")
            self.assertEqual(joined.count("SERIAL PRIMARY KEY"), len(re.findall(r"\{B?PK\}", raw)))
            for s in stmts:
                if s.startswith("CREATE TABLE"):                       # every table has a primary key
                    self.assertIn("PRIMARY KEY", s, s[:60])
        with open(os.path.join(db.MIGRATIONS_DIR, "001_core.sql"), encoding="utf-8") as f:
            sq = "\n".join(db._statements(f.read(), "sqlite"))
        self.assertIn("INTEGER PRIMARY KEY AUTOINCREMENT", sq)

    def test_types_roundtrip(self):
        with Env() as e:
            c = e.db
            t = utc(2026, 3, 2, 8, 0, 5)
            pid = c.insert("INSERT INTO people(name,attrs,active,created_at) VALUES(?,?,?,?)", ("A", {"k": [1, 2], "s": "é"}, False, t))
            c.execute("INSERT INTO attendance(person_id,office_id,day,first_in,status,method,similarity) VALUES(?,?,?,?,?,?,?)",
                      (pid, e.office, date(2026, 3, 2), t, "present", "auto", 0.5))
            p = c.one("SELECT * FROM people WHERE id=?", (pid,))
            a = c.one("SELECT * FROM attendance")
            self.assertEqual((p["attrs"], p["active"], p["created_at"]), ({"k": [1, 2], "s": "é"}, False, t))
            self.assertEqual((a["day"], a["first_in"], a["similarity"]), (date(2026, 3, 2), t, 0.5))
            self.assertIsInstance(a["day"], date); self.assertNotIsInstance(a["day"], datetime)
            blob = bytes(range(256)) * 8
            c.insert("INSERT INTO person_photos(person_id,path,embedding,created_at) VALUES(?,?,?,?)", (pid, "x", blob, t))
            self.assertEqual(c.one("SELECT embedding FROM person_photos")["embedding"], blob)
            self.assertEqual(c.one("SELECT 1 AS one, 'x' AS two").keys().__len__(), 2)
            r = c.one("SELECT id, name FROM people WHERE id=?", (pid,))
            self.assertEqual((r[0], r["name"], dict(r)), (pid, "A", {"id": pid, "name": "A"}))
            with self.assertRaises(ValueError):
                c.execute("INSERT INTO people(name,created_at) VALUES(?,?)", ("n", datetime(2026, 1, 1)))

    def test_transactions(self):
        with Env() as e:
            c = e.db
            n0 = c.scalar("SELECT COUNT(*) FROM people")
            with self.assertRaises(RuntimeError):
                with c:
                    c.insert("INSERT INTO people(name,created_at) VALUES(?,?)", ("x", db.utcnow()))
                    raise RuntimeError("boom")
            self.assertEqual(c.scalar("SELECT COUNT(*) FROM people"), n0, "rolled back")
            with c:
                with c:                                                  # nested: only the outermost commits
                    c.insert("INSERT INTO people(name,created_at) VALUES(?,?)", ("y", db.utcnow()))
            self.assertEqual(c.scalar("SELECT COUNT(*) FROM people"), n0 + 1)
            other = db.connect()
            self.assertEqual(other.scalar("SELECT COUNT(*) FROM people"), n0 + 1, "visible to other connections once committed")
            other.close()
            with self.assertRaises(db.IntegrityError):
                with c:
                    c.insert("INSERT INTO offices(code,name,created_at) VALUES(?,?,?)", ("main", "dup", db.utcnow()))
            self.assertEqual(c.scalar("SELECT COUNT(*) FROM offices"), 1)

    def test_migrations_idempotent_and_recorded(self):
        with Env() as e:
            self.assertEqual(db.migrate(e.db), [])
            self.assertEqual([r[0] for r in e.db.rows("SELECT version FROM schema_migrations ORDER BY version")],
                             sorted(f for f in os.listdir(db.MIGRATIONS_DIR) if f.endswith(".sql")))
            db.init_db(e.db)
            self.assertEqual(e.db.scalar("SELECT COUNT(*) FROM users"), 1, "seed is idempotent")

    def test_embedding_index_reloads_when_another_process_changes_the_gallery(self):
        from helpers import png
        with Env() as e:
            e.camera("door", "entry"); e.person("Ann", 1)
            self.assertEqual(e.see(1, "door", utc(2026, 3, 2, 8))["status"], "match")
            other = db.connect()                                           # e.g. `manage.py enroll-bulk` in another process
            pid = other.insert("INSERT INTO people(name,office_id,created_at) VALUES(?,?,?)", ("Bob", e.office, db.utcnow()))
            e.app.service.add_photos(other, pid, [("b.png", png(3))], force=True, cfg=db.get_settings(other, e.office))
            other.close()
            self.assertEqual(e.see(3, "door", utc(2026, 3, 2, 8, 1), track=2)["name"], "Bob", "gallery reloaded via the version counter")


class Maintenance(unittest.TestCase):
    def test_batched_retention(self):
        with Env() as e:
            p = e.person("Ann", 1)
            for i in range(7):
                e.db.insert("INSERT INTO sightings(ts,person_id,source) VALUES(?,?,?)", (utc(2026, 1, 1) + timedelta(hours=i), p, "recognition"))
            self.assertEqual(maintenance.batched_delete(e.db, "sightings", "ts", utc(2026, 1, 1, 4), batch=2), 4)
            self.assertEqual(e.db.scalar("SELECT COUNT(*) FROM sightings"), 3)

    def test_retention_follows_configuration(self):
        with Env(extra_env={"SIGHTING_RETENTION_DAYS": "1", "UNKNOWN_RETENTION_HOURS": "1"}) as e:
            e.camera("door", "entry"); p = e.person("Ann", 1)
            now = utc(2026, 3, 10, 12)
            e.db.insert("INSERT INTO sightings(ts,person_id,source) VALUES(?,?,?)", (now - timedelta(days=2), p, "recognition"))
            e.db.insert("INSERT INTO sightings(ts,person_id,source) VALUES(?,?,?)", (now - timedelta(hours=3), p, "recognition"))
            out = maintenance.retention(e.db, now)
            self.assertEqual(out["sightings"], 1)
            self.assertEqual(e.db.scalar("SELECT COUNT(*) FROM sightings"), 1)

    def test_camera_offline_alert_and_uptime(self):
        with Env() as e:
            cam = e.camera("door", "entry")
            t0 = utc(2026, 3, 2, 10)
            e.db.execute("UPDATE cameras SET status='online', last_seen_at=? WHERE id=?", (t0, cam))
            maintenance._state["last"] = None
            maintenance.camera_health(e.db, t0 + timedelta(seconds=10))
            maintenance.camera_health(e.db, t0 + timedelta(seconds=40))                    # still within 60 s
            self.assertEqual(e.db.scalar("SELECT COUNT(*) FROM alerts"), 0)
            maintenance.camera_health(e.db, t0 + timedelta(seconds=100))                   # silent > 60 s
            self.assertEqual(e.db.scalar("SELECT status FROM cameras WHERE id=?", (cam,)), "offline")
            self.assertEqual(e.db.scalar("SELECT kind FROM alerts"), "camera_offline")
            maintenance.camera_health(e.db, t0 + timedelta(seconds=130))                   # no second alert (cool-down)
            self.assertEqual(e.db.scalar("SELECT COUNT(*) FROM alerts"), 1)
            u = e.db.one("SELECT online_s, total_s FROM camera_uptime")
            # ticks: +10 s (reference, no time counted), +40 s (30 s online), +100 s (60 s, silent -> offline), +130 s (30 s offline)
            self.assertEqual((u["online_s"], u["total_s"]), (30.0, 120.0))

    def test_disk_guard_stops_recording_and_alerts(self):
        with Env() as e:
            cam = e.camera("door", "entry")
            orig = clips.disk_low
            clips.disk_low = lambda path=None: True
            try:
                self.assertTrue(maintenance.disk_guard(e.db, utc(2026, 3, 2, 10)))
                self.assertEqual(e.db.scalar("SELECT kind FROM alerts"), "disk")
                from server import cameras
                cfg = cameras.go_config(e.db, record_allowed=False)
                self.assertFalse(cfg["cameras"][0]["record"], "supervisor is told to stop recording")
            finally:
                clips.disk_low = orig
            self.assertTrue(cameras.go_config(e.db)["cameras"][0]["record"])

    def test_tick_runs_every_step_and_isolates_failures(self):
        with Env() as e:
            out = maintenance.tick(e.db, utc(2026, 3, 2, 10))
            self.assertEqual({"deferred_alerts", "clips", "janitor", "camera_health", "disk", "auto_close", "retention", "snapshots"} - set(out), set())
            self.assertFalse([k for k, v in out.items() if str(v).startswith("error")], out)
            orig = clips.run_janitor
            clips.run_janitor = lambda *a, **k: (_ for _ in ()).throw(OSError("disk gone"))
            try:
                out = maintenance.tick(e.db, utc(2026, 3, 2, 10, 1))
            finally:
                clips.run_janitor = orig
            self.assertTrue(out["janitor"].startswith("error"))
            self.assertNotIn("error", str(out["clips"]), "one failing step must not stop the others")


if __name__ == "__main__":
    unittest.main()


class FailureHandling(unittest.TestCase):
    def test_health_reports_503_not_a_crash_when_the_database_is_down(self):
        from server import web
        with Env() as e:
            self.assertEqual(e.internal().get("/health").status_code, 200)
            orig = web.conn
            def down():
                raise RuntimeError("connection refused")
            web.conn = down
            try:
                r = e.app.test_client().get("/health")
            finally:
                web.conn = orig
            self.assertEqual(r.status_code, 503)
            self.assertFalse(r.get_json()["ok"])

    def test_heartbeat_and_cameras_endpoints_degrade_to_503(self):
        from server import cameras, config
        with Env() as e:
            h = {"X-Internal-Token": config.internal_token()}
            orig = cameras.go_config
            cameras.go_config = lambda *a, **k: (_ for _ in ()).throw(RuntimeError("db down"))
            try:
                r = e.internal().get("/api/internal/cameras", headers=h)
            finally:
                cameras.go_config = orig
            self.assertEqual(r.status_code, 503, "the supervisor keeps its running cameras and retries")
