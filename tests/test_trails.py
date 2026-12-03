import unittest
from datetime import timedelta

from helpers import Env, utc

from server import db, events, sightings


class Trails(unittest.TestCase):
    def test_multi_camera_trail_last_seen_and_who_is_where(self):
        with Env() as e:
            cams = {c: e.camera(c, r) for c, r in (("door", "entry"), ("hall", "inside"), ("lab", "inside"))}
            ann, bob = e.person("Ann", 1), e.person("Bob", 3)
            t0 = utc(2026, 3, 2, 8, 0)
            e.see(1, "door", t0); e.see(1, "hall", t0 + timedelta(minutes=5), track=2); e.see(1, "lab", t0 + timedelta(minutes=20), track=3)
            e.see(3, "door", t0 + timedelta(minutes=2), track=4)
            tr = sightings.trail(e.db, ann)
            self.assertEqual([t["camera_code"] for t in tr], ["door", "hall", "lab"])
            self.assertEqual([t["ts"] for t in tr], [t0, t0 + timedelta(minutes=5), t0 + timedelta(minutes=20)], "ordered by time")
            ls = sightings.last_seen(e.db, ann)
            self.assertEqual((ls["camera_code"], ls["ts"]), ("lab", t0 + timedelta(minutes=20)))
            now = t0 + timedelta(minutes=25)
            w = {r["person_id"]: r["camera_name"] for r in sightings.who_is_where(e.db, e.office, 30, now)}
            self.assertEqual(w, {ann: "Lab", bob: "Door"})
            w = {r["person_id"] for r in sightings.who_is_where(e.db, e.office, 10, now)}          # Bob is outside a 10-min window
            self.assertEqual(w, {ann})

    def test_trail_rows_are_debounced(self):
        with Env() as e:
            e.camera("door", "entry"); p = e.person("Ann", 1)
            t0 = utc(2026, 3, 2, 8, 0)
            ctx = e.app.service.camera_ctx(e.db, "door")
            cfg = db.get_settings(e.db, e.office)
            for s in (0, 5, 10, 29, 31, 40, 61):
                e.app.service.on_match(e.db, cfg, ctx, p, t0 + timedelta(seconds=s), 0.9, None, 1, "already", 100)
            rows = [t["ts"] for t in sightings.trail(e.db, p)]
            self.assertEqual(rows, [t0, t0 + timedelta(seconds=31), t0 + timedelta(seconds=61)])

    def test_last_seen_never_moves_backwards(self):
        with Env() as e:
            e.camera("door", "entry"); e.camera("hall", "inside"); p = e.person("Ann", 1)
            e.see(1, "hall", utc(2026, 3, 2, 9, 0)); e.see(1, "door", utc(2026, 3, 2, 8, 0), track=2)     # older event arrives late
            self.assertEqual(sightings.last_seen(e.db, p)["camera_code"], "hall")

    def test_track_heartbeat_extends_trail_without_recognition(self):
        with Env() as e:
            e.camera("hall", "inside"); e.camera("door", "entry"); p = e.person("Ann", 1)
            e.see(1, "door", utc(2026, 3, 2, 8, 0), track=7)                    # identifies track 7 on 'door'
            now = utc(2026, 3, 2, 8, 5)
            body = {"events": [{"t": "track", "cam": "door", "track": 7, "ev": "beat", "ts": int(now.timestamp() * 1000)}]}
            events.ingest(e.db, e.app.service, body, now=now)
            tr = sightings.trail(e.db, p)
            self.assertEqual([t["source"] for t in tr], ["recognition", "track_heartbeat"])
            self.assertEqual(e.db.scalar("SELECT last_seen FROM attendance") , now, "heartbeat keeps the day alive")


if __name__ == "__main__":
    unittest.main()
