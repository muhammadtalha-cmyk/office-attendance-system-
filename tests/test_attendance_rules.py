import unittest
from datetime import timedelta

from helpers import Env, utc

from server import attendance, db


class AttendanceRules(unittest.TestCase):
    def test_office_timezone_day_boundary_and_late_rule(self):
        with Env(tz="Asia/Karachi") as e:                        # UTC+5, no DST
            e.camera("gate", "entry")
            a, b, c = e.person("Ann", 1), e.person("Bob", 3), e.person("Cy", 5)
            e.see(1, "gate", utc(2026, 3, 2, 3, 50))             # 08:50 local -> on time
            e.see(3, "gate", utc(2026, 3, 2, 4, 20))             # 09:20 local -> late
            e.see(5, "gate", utc(2026, 3, 1, 19, 30))            # 00:30 LOCAL on 2 March (19:30 UTC on 1 March)
            rows = {r["person_id"]: r for r in e.db.all("SELECT * FROM attendance")}
            self.assertEqual(rows[a]["status"], "present")
            self.assertEqual(rows[b]["status"], "late")
            self.assertEqual(rows[c]["day"].isoformat(), "2026-03-02", "day must follow the OFFICE time zone, not UTC")

    def test_grace_edge_is_inclusive(self):
        cfg = {"work_start": "09:00", "grace_minutes": 15}
        tz = db.tz_of("UTC")
        self.assertEqual(attendance.compute_status(utc(2026, 3, 2, 9, 15, 0), cfg, tz), "present")
        self.assertEqual(attendance.compute_status(utc(2026, 3, 2, 9, 15, 1), cfg, tz), "late")

    def test_entry_exit_roles_and_reentry(self):
        with Env() as e:
            e.camera("door", "entry"); e.camera("exit1", "exit"); e.camera("hall", "inside")
            p = e.person("Ann", 1)
            e.see(1, "door", utc(2026, 3, 2, 8, 0))
            e.see(1, "hall", utc(2026, 3, 2, 9, 0), track=2)
            e.see(1, "exit1", utc(2026, 3, 2, 12, 0), track=3)
            r = e.db.one("SELECT * FROM attendance WHERE person_id=?", (p,))
            self.assertEqual((r["first_in_camera"], r["last_out_camera"]), ("door", "exit1"))
            self.assertEqual(r["last_out"], utc(2026, 3, 2, 12, 0))
            e.see(1, "hall", utc(2026, 3, 2, 12, 0, 20), track=4)           # 20 s after exit: still leaving, stays out
            self.assertIsNotNone(e.db.one("SELECT last_out FROM attendance")["last_out"])
            e.see(1, "door", utc(2026, 3, 2, 13, 0), track=5)                # comes back
            self.assertIsNone(e.db.one("SELECT last_out FROM attendance")["last_out"], "re-entry clears check-out")
            self.assertEqual(e.db.scalar("SELECT COUNT(*) FROM attendance"), 1, "one row per person per office per day")

    def test_inside_camera_never_creates_attendance_when_office_has_entry_camera(self):
        with Env() as e:
            e.camera("door", "entry"); e.camera("hall", "inside")
            p = e.person("Dee", 7)
            r = e.see(7, "hall", utc(2026, 3, 2, 10, 0))
            self.assertEqual(r["status"], "seen")
            self.assertTrue(r["resolved"])
            self.assertEqual(e.db.scalar("SELECT COUNT(*) FROM attendance"), 0)
            self.assertEqual(e.db.scalar("SELECT COUNT(*) FROM sightings WHERE person_id=?", (p,)), 1, "still in the trail")

    def test_office_without_entry_camera_uses_any_camera(self):
        with Env() as e:
            e.camera("hall", "inside")
            e.person("Dee", 7)
            self.assertEqual(e.see(7, "hall", utc(2026, 3, 2, 10, 0))["status"], "match")

    def test_same_person_different_tracks_one_row(self):
        with Env() as e:
            e.camera("door", "entry"); e.person("Ann", 1)
            for t, s in ((1, 0), (2, 5), (9, 90)):
                e.see(1, "door", utc(2026, 3, 2, 8, 0) + timedelta(seconds=s), track=t)
            self.assertEqual(e.db.scalar("SELECT COUNT(*) FROM attendance"), 1)

    def test_auto_close_and_manual_marks(self):
        with Env() as e:
            e.camera("door", "entry"); p = e.person("Ann", 1)
            e.see(1, "door", utc(2026, 3, 2, 8, 0)); e.see(1, "door", utc(2026, 3, 2, 9, 0), track=2)
            cfg = db.get_settings(e.db, e.office, fresh=True)
            self.assertEqual(attendance.auto_close(e.db, e.office, cfg, utc(2026, 3, 2, 9, 30)), 0)     # 30 min: still around
            self.assertEqual(attendance.auto_close(e.db, e.office, cfg, utc(2026, 3, 2, 20, 0)), 1)     # 11 h > 600 min
            r = e.db.one("SELECT * FROM attendance")
            self.assertEqual((r["last_out"], r["last_out_camera"]), (utc(2026, 3, 2, 9, 0), "auto"))
            # manual
            tz = db.tz_of("UTC")
            with self.assertRaises(ValueError):
                attendance.manual_mark(e.db, tz, e.office, p, r["day"], "leave", "  ", "root")
            self.assertEqual(attendance.manual_mark(e.db, tz, e.office, p, r["day"], "late", "bus broke down", "root"), "updated")
            self.assertEqual(e.db.one("SELECT method, status, note FROM attendance").get("method"), "manual")
            with self.assertRaises(ValueError):
                attendance.manual_mark(e.db, tz, e.office, p, r["day"], "holiday", "x", "root")

    def test_two_offices_same_person_separate_rows(self):
        with Env() as e:
            o2 = e.office2()
            e.camera("hq-door", "entry"); e.camera("lhr-door", "entry", office=o2)
            p = e.person("Ann", 1)
            e.see(1, "hq-door", utc(2026, 3, 2, 4, 0)); e.see(1, "lhr-door", utc(2026, 3, 2, 5, 0), track=2)
            offices = {r["office_id"] for r in e.db.all("SELECT office_id FROM attendance WHERE person_id=?", (p,))}
            self.assertEqual(offices, {e.office, o2})


if __name__ == "__main__":
    unittest.main()
