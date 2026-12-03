import unittest
from datetime import timedelta

import numpy as np
from helpers import Env, png, utc

from server import db, sightings, unknowns


class UnknownClustering(unittest.TestCase):
    def env(self):
        e = Env()
        e.camera("door", "entry"); e.camera("lab", "inside")
        e.ann = e.person("Ann", 1)                     # a non-empty gallery, so strangers go through the 'unknown' path
        return e

    def test_same_unknown_on_two_cameras_is_one_cluster_different_is_another(self):
        with self.env() as e:
            t = utc(2026, 3, 2, 10, 0)
            r1 = e.see(14, "door", t, track=1)
            r2 = e.see(14, "lab", t + timedelta(minutes=3), track=2, angle=40, size=240)   # cos 40deg = .77 >= .50 -> same
            r3 = e.see(16, "lab", t + timedelta(minutes=4), track=3)                        # orthogonal -> another person
            self.assertEqual((r1["status"], r2["status"], r3["status"]), ("unknown", "unknown", "unknown"))
            cl = e.db.all("SELECT c.*, p.name FROM unknown_clusters c JOIN people p ON p.id=c.person_id ORDER BY c.seq")
            self.assertEqual([(c["name"], c["member_count"]) for c in cl], [("Unknown #1", 2), ("Unknown #2", 1)])
            trail = sightings.trail(e.db, cl[0]["person_id"])
            self.assertEqual([x["camera_code"] for x in trail], ["door", "lab"], "one identity, trail across both cameras")
            self.assertAlmostEqual(float(np.linalg.norm(np.frombuffer(cl[0]["centroid"], np.float32))), 1.0, places=4)

    def test_threshold_is_separate_and_configurable(self):
        with self.env() as e:
            t = utc(2026, 3, 2, 10, 0)
            e.see(14, "door", t); e.see(14, "door", t + timedelta(seconds=40), track=2, angle=70)     # cos 70deg = .34 < .50
            self.assertEqual(e.db.scalar("SELECT COUNT(*) FROM unknown_clusters"), 2)
            db.save_settings(e.db, e.office, {"unknown_threshold": 0.30})
            e.see(14, "door", t + timedelta(seconds=80), track=3, angle=70)
            self.assertEqual(e.db.scalar("SELECT COUNT(*) FROM unknown_clusters"), 2, "now joins an existing cluster")

    def test_known_people_are_never_clustered(self):
        with self.env() as e:
            e.see(1, "door", utc(2026, 3, 2, 10, 0))
            self.assertEqual(e.db.scalar("SELECT COUNT(*) FROM unknown_clusters"), 0)
            e.see(1, "door", utc(2026, 3, 2, 10, 0, 5), track=1, angle=65)                           # weak match -> review, not unknown
            self.assertEqual(e.db.scalar("SELECT COUNT(*) FROM unknown_clusters"), 0)

    def test_member_cap(self):
        with self.env() as e:
            for i in range(25):
                e.see(14, "door", utc(2026, 3, 2, 10, 0) + timedelta(seconds=i), track=i, size=200 + i)
            self.assertLessEqual(e.db.scalar("SELECT COUNT(*) FROM unknown_embeddings"), unknowns.MAX_MEMBERS)
            self.assertEqual(e.db.scalar("SELECT member_count FROM unknown_clusters"), 25)

    def test_promote_to_new_person_keeps_trail_and_improves_recognition(self):
        with self.env() as e:
            t = utc(2026, 3, 2, 10, 0)
            e.see(14, "door", t); e.see(14, "lab", t + timedelta(minutes=2), track=2)
            uid = e.db.scalar("SELECT person_id FROM unknown_clusters")
            tid = unknowns.promote(e.db, uid, name="Zed", employee_code="Z-1")
            p = e.db.one("SELECT * FROM people WHERE id=?", (tid,))
            self.assertEqual((p["kind"], p["name"], p["employee_code"]), ("employee", "Zed", "Z-1"))
            self.assertGreater(e.db.scalar("SELECT COUNT(*) FROM person_photos WHERE person_id=?", (tid,)), 0)
            self.assertEqual(e.db.scalar("SELECT COUNT(*) FROM unknown_clusters"), 0)
            self.assertEqual(len(sightings.trail(e.db, tid)), 2, "history is kept")
            r = e.see(14, "door", t + timedelta(hours=1), track=9)
            self.assertEqual((r["status"], r["name"]), ("match", "Zed"), "after promotion the face is recognised")

    def test_promote_into_existing_person_repoints_history(self):
        with self.env() as e:
            e.see(14, "door", utc(2026, 3, 2, 10, 0))
            uid = e.db.scalar("SELECT person_id FROM unknown_clusters")
            before = e.db.scalar("SELECT COUNT(*) FROM person_photos WHERE person_id=?", (e.ann,))
            unknowns.promote(e.db, uid, target_person_id=e.ann)
            self.assertIsNone(e.db.one("SELECT 1 FROM people WHERE id=?", (uid,)))
            self.assertEqual(len(sightings.trail(e.db, e.ann)), 1)
            self.assertGreater(e.db.scalar("SELECT COUNT(*) FROM person_photos WHERE person_id=?", (e.ann,)), before)
            with self.assertRaises(ValueError):
                unknowns.promote(e.db, e.ann, name="x")                 # a real person is not an unknown

    def test_merge_two_clusters(self):
        with self.env() as e:
            e.see(14, "door", utc(2026, 3, 2, 10, 0)); e.see(16, "lab", utc(2026, 3, 2, 10, 5), track=2)
            a, b = [r[0] for r in e.db.rows("SELECT person_id FROM unknown_clusters ORDER BY seq")]
            unknowns.merge(e.db, a, b)
            self.assertEqual(e.db.scalar("SELECT COUNT(*) FROM unknown_clusters"), 1)
            self.assertEqual(e.db.scalar("SELECT member_count FROM unknown_clusters"), 2)
            self.assertEqual(len(sightings.trail(e.db, a)), 2)
            with self.assertRaises(ValueError):
                unknowns.merge(e.db, a, a)

    def test_expiry_retention(self):
        with Env(extra_env={"UNKNOWN_RETENTION_HOURS": "1"}) as e:
            e.camera("door", "entry"); e.person("Ann", 1)
            t = utc(2026, 3, 2, 10, 0)
            e.see(14, "door", t)
            self.assertEqual(unknowns.purge_expired(e.db, t + timedelta(minutes=59)), 0)
            self.assertEqual(unknowns.purge_expired(e.db, t + timedelta(minutes=61)), 1)
            self.assertEqual(e.db.scalar("SELECT COUNT(*) FROM people WHERE kind='unknown'"), 0)
            self.assertEqual(e.db.scalar("SELECT COUNT(*) FROM unknown_embeddings"), 0)
            self.assertEqual(e.db.scalar("SELECT COUNT(*) FROM sightings WHERE person_id NOT IN (SELECT id FROM people)"), 0)

    def test_new_unknown_alert_with_cooldown(self):
        with self.env() as e:
            db.save_settings(e.db, e.office, {"unknown_alert": 1})
            t = utc(2026, 3, 2, 10, 0)
            e.see(14, "door", t); e.see(16, "door", t + timedelta(seconds=30), track=2)      # 2nd NEW cluster inside the cool-down
            e.see(18, "door", t + timedelta(seconds=400), track=3)                           # after 300 s -> alerts again
            self.assertEqual(e.db.scalar("SELECT COUNT(*) FROM alerts WHERE kind='unknown_person'"), 2)


if __name__ == "__main__":
    unittest.main()
