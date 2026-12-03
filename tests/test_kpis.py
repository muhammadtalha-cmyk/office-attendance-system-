import unittest
from datetime import date, timedelta

from helpers import Env, utc

from server import db, kpis, zones


class KpiValues(unittest.TestCase):
    """Hand-computed expectations. Office UTC, start 09:00, grace 15 min; the range is a past day so no 'now' maths leaks in."""

    def test_attendance_kpis(self):
        with Env() as e:
            e.camera("door", "entry"); e.camera("exit1", "exit")
            a, b, c = e.person("Ann", 1), e.person("Bob", 3), e.person("Cy", 5)
            D = (2026, 3, 2)
            e.see(1, "door", utc(*D, 8, 50)); e.see(1, "exit1", utc(*D, 17, 50), track=2)       # on time, 9.0 h
            e.see(3, "door", utc(*D, 9, 30), track=3); e.see(3, "exit1", utc(*D, 17, 30), track=4)  # late, 8.0 h
            e.see(5, "door", utc(*D, 8, 0), track=5); e.see(5, "door", utc(*D, 12, 0), track=6)      # never exits: last seen 12:00 -> 4.0 h
            office = e.db.one("SELECT * FROM offices WHERE id=?", (e.office,))
            k = kpis.compute(e.db, office, db.get_settings(e.db, e.office), date(*D), date(*D), now=utc(2026, 3, 5, 12))
            self.assertEqual((k["present"], k["late"], k["attended_days"]), (2, 1, 3))
            self.assertEqual(k["on_time_rate"], 66.7)                                            # 2 of 3
            self.assertEqual(k["avg_arrival"], "08:46")                                          # (530+570+480)/3 = 526.7 min
            self.assertEqual(k["avg_departure"], "17:40")                                        # (1070+1050)/2 = 1060 min
            self.assertEqual({h["name"]: h["hours"] for h in k["hours_on_site"]}, {"Ann": 9.0, "Bob": 8.0, "Cy": 4.0})
            self.assertEqual(k["avg_hours_per_day"], 7.0)                                        # 21 h / 3

    def test_zone_dwell_unknowns_uptime_quality_alerts_heatmap(self):
        with Env() as e:
            cam = e.camera("door", "entry"); e.person("Ann", 1)
            z = zones.save(e.db, cam, {"name": "Lobby", "kind": "area", "geometry": {"points": [[0, 0], [1, 0], [1, 1]]}})
            t = utc(2026, 3, 2, 10, 0)
            for track, dur in ((1, 60), (2, 120)):                                                # dwell 60 s and 120 s -> avg 90
                e.db.insert("INSERT INTO zone_events(ts,camera_id,zone_id,track_id,event) VALUES(?,?,?,?,?)", (t, cam, z, track, "enter"))
                e.db.insert("INSERT INTO zone_events(ts,camera_id,zone_id,track_id,event) VALUES(?,?,?,?,?)", (t + timedelta(seconds=dur), cam, z, track, "exit"))
            e.see(14, "door", t, track=7); e.see(14, "door", t + timedelta(seconds=40), track=8)  # 1 unknown person (2 sightings, debounced to 2 rows? 30 s interval)
            e.see(1, "door", t + timedelta(minutes=5), track=9)                                 # a match
            e.db.execute("INSERT INTO camera_uptime(camera_id,day,online_s,total_s) VALUES(?,?,?,?)", (cam, date(2026, 3, 2), 50.0, 100.0))
            e.db.execute("INSERT INTO alerts(ts,office_id,kind) VALUES(?,?,?)", (t, e.office, "restricted_zone"))
            office = e.db.one("SELECT * FROM offices WHERE id=?", (e.office,))
            k = kpis.compute(e.db, office, db.get_settings(e.db, e.office), date(2026, 3, 2), date(2026, 3, 2), now=utc(2026, 3, 5))
            self.assertEqual(k["zone_dwell"], [{"zone_id": z, "zone": "Lobby", "visits": 2, "avg_seconds": 90.0}])
            self.assertEqual(k["unknown_people"], 1)
            self.assertEqual(k["unknown_top_cameras"][0]["camera"], "Door")
            self.assertEqual([c["uptime_pct"] for c in k["camera_uptime"]], [50.0])
            self.assertEqual(k["recognition_quality"]["counts"].get("unknown"), 2)
            self.assertEqual(k["recognition_quality"]["counts"].get("match"), 1)
            self.assertEqual(k["recognition_quality"]["matched_pct"], 33.3)                     # 1 of 3 judged
            self.assertEqual(k["alerts_by_type"], {"restricted_zone": 1})
            heat = k["busiest_hours"]                                                           # 2 March 2026 is a Monday; hour 10
            self.assertEqual(heat[0][10], 2, "Ann + the unknown, each counted once per hour")
            self.assertEqual(sum(map(sum, heat)), 2)

    def test_now_summary_headcount(self):
        with Env() as e:
            e.camera("door", "entry"); e.camera("exit1", "exit")
            for n, i in (("A", 1), ("B", 3), ("C", 5)):
                e.person(n, i)
            from server import reports
            today = reports.today_in(db.tz_of("UTC"))
            now = db.utcnow()
            t = now.replace(microsecond=0) - timedelta(minutes=30)
            for i, tr in ((1, 1), (3, 2), (5, 3)):
                e.see(i, "door", t, track=tr)
            e.see(3, "exit1", t + timedelta(minutes=10), track=4)                              # B has left
            office = e.db.one("SELECT * FROM offices WHERE id=?", (e.office,))
            s = kpis.now_summary(e.db, office, db.get_settings(e.db, e.office))
            if now.date() == today and t.date() == today:                                       # (skip across a midnight boundary)
                self.assertEqual((s["headcount_now"], s["attended"], s["enrolled"]), (2, 3, 3))


if __name__ == "__main__":
    unittest.main()
