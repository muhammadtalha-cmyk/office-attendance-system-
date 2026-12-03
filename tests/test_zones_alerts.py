import json
import unittest
from datetime import timedelta

from helpers import Env, utc

from server import alerts, db, events, zones


def zone_ev(cam, track, zone, ev, when):
    return {"t": "zone", "cam": cam, "track": track, "zone": zone, "ev": ev, "ts": int(when.timestamp() * 1000)}


class ZoneValidation(unittest.TestCase):
    def test_validate(self):
        sq = {"points": [[.1, .1], [.9, .1], [.9, .9]]}
        self.assertEqual(zones.validate("area", sq)[0]["points"][0], [.1, .1])
        for kind, geom, d in [("area", {"points": [[0, 0], [1, 1]]}, None), ("area", {"points": [[0, 0], [1, 1], [2, 2]]}, None),
                              ("line", {"a": [0, 0], "b": [1, 1]}, None), ("line", {"a": [.5, .5], "b": [.5, .5]}, "left_to_right"),
                              ("blob", sq, None), ("restricted", {}, None)]:
            with self.assertRaises(ValueError, msg=(kind, geom, d)):
                zones.validate(kind, geom, d)

    def test_geometry_both_directions_and_debounce(self):
        a, b = [.5, 0.0], [.5, 1.0]
        self.assertEqual(zones.crossing(a, b, [.4, .5], [.6, .5], "left_to_right"), "cross_in")
        self.assertEqual(zones.crossing(a, b, [.6, .5], [.4, .5], "left_to_right"), "cross_out")
        self.assertEqual(zones.crossing(a, b, [.4, .5], [.6, .5], "right_to_left"), "cross_out")
        self.assertIsNone(zones.crossing(a, b, [.4995, .5], [.5005, .5], "left_to_right"), "jitter on the line is ignored")
        self.assertIsNone(zones.crossing([.5, .4], [.5, .6], [.4, .1], [.6, .1], "left_to_right"), "passes beside the segment")
        sq = [[.2, .2], [.8, .2], [.8, .8], [.2, .8]]
        self.assertTrue(zones.point_in_polygon(.5, .5, sq)); self.assertFalse(zones.point_in_polygon(.9, .5, sq))

    def test_rules_cleaning(self):
        self.assertEqual(zones.clean_rules({"allowed_people": ["3", 3, 1], "hours": {"start": "09:00", "end": "18:00"}, "dwell_s": "30"}),
                         {"allowed_people": [1, 3], "hours": {"start": "09:00", "end": "18:00"}, "dwell_s": 30.0})
        with self.assertRaises(ValueError):
            zones.clean_rules({"hours": {"start": "9am", "end": "6pm"}})


class RestrictedZoneFlow(unittest.TestCase):
    def setup_env(self):
        e = Env()
        e.camera("door", "entry"); e.cam_r = e.camera("vault", "restricted")
        e.ann, e.bob = e.person("Ann", 1), e.person("Bob", 3)
        e.zone = zones.save(e.db, e.cam_r, {"name": "Vault", "kind": "restricted", "geometry": {"points": [[.1, .1], [.9, .1], [.9, .9], [.1, .9]]},
                                            "rules": {"allowed_people": [e.ann]}})
        return e

    def ingest(self, e, evs, now, batch=None):
        return events.ingest(e.db, e.app.service, {"events": evs, **({"batch": batch} if batch else {})}, now=now)

    def test_allowed_vs_not_allowed_with_cooldown_and_clip(self):
        with self.setup_env() as e:
            t = utc(2026, 3, 2, 10, 0)
            e.see(1, "vault", t, track=5); e.see(3, "vault", t, track=6)                       # tracks identified
            self.ingest(e, [zone_ev("vault", 5, e.zone, "enter", t)], t)
            self.assertEqual(e.db.scalar("SELECT COUNT(*) FROM alerts"), 0, "Ann is on the allow-list")
            self.ingest(e, [zone_ev("vault", 6, e.zone, "enter", t)], t)
            a = e.db.one("SELECT * FROM alerts")
            self.assertEqual((a["kind"], a["person_id"], a["severity"], a["status"]), ("restricted_zone", e.bob, "critical", "open"))
            self.assertIn("allow-list", a["details"]["reason"])
            self.assertIsNotNone(a["clip_id"], "alert is linked to a clip request")
            clip = e.db.one("SELECT * FROM video_clips WHERE id=?", (a["clip_id"],))
            self.assertEqual((clip["status"], clip["end_ts"] - clip["start_ts"]), ("pending", timedelta(seconds=20)))
            self.ingest(e, [zone_ev("vault", 6, e.zone, "enter", t + timedelta(seconds=60))], t + timedelta(seconds=60))
            self.assertEqual(e.db.scalar("SELECT COUNT(*) FROM alerts"), 1, "cool-down: one event must not spam")
            self.ingest(e, [zone_ev("vault", 6, e.zone, "enter", t + timedelta(seconds=400))], t + timedelta(seconds=400))
            self.assertEqual(e.db.scalar("SELECT COUNT(*) FROM alerts"), 2)
            self.assertEqual(e.db.scalar("SELECT COUNT(*) FROM zone_events WHERE zone_id=?", (e.zone,)), 4, "every event is recorded")

    def test_unresolved_track_waits_for_identification_then_back_fills(self):
        with self.setup_env() as e:
            t = utc(2026, 3, 2, 10, 0)
            self.ingest(e, [zone_ev("vault", 9, e.zone, "enter", t)], t)                       # nobody knows track 9 yet
            self.assertEqual(e.db.scalar("SELECT COUNT(*) FROM alerts"), 0, "grace period before judging")
            self.assertIsNone(e.db.one("SELECT person_id FROM zone_events")["person_id"])
            e.see(1, "vault", t + timedelta(seconds=1), track=9)                              # Ann is recognised on track 9
            self.assertEqual(e.db.one("SELECT person_id FROM zone_events")["person_id"], e.ann, "earlier event reconciled")
            events.flush_deferred(e.db, t + timedelta(seconds=10))
            self.assertEqual(e.db.scalar("SELECT COUNT(*) FROM alerts"), 0, "identified as an allowed person -> no alert")

    def test_still_unidentified_after_grace_alerts_without_person(self):
        with self.setup_env() as e:
            t = utc(2026, 3, 2, 10, 0)
            self.ingest(e, [zone_ev("vault", 9, e.zone, "enter", t)], t)
            self.assertEqual(events.flush_deferred(e.db, t + timedelta(seconds=1)), 0)
            self.assertEqual(events.flush_deferred(e.db, t + timedelta(seconds=4)), 1)
            a = e.db.one("SELECT * FROM alerts")
            self.assertEqual((a["person_id"], a["details"]["reason"]), (None, "unidentified person"))

    def test_hours_rule(self):
        with self.setup_env() as e:
            zones.save(e.db, e.cam_r, {"name": "Vault", "kind": "restricted", "geometry": {"points": [[.1, .1], [.9, .1], [.9, .9]]},
                                       "rules": {"allowed_people": [e.ann], "hours": {"start": "09:00", "end": "18:00"}}}, zone_id=e.zone)
            for h, expect in ((10, 0), (20, 1)):
                t = utc(2026, 3, 2, h, 0)
                e.see(1, "vault", t, track=h)
                self.ingest(e, [zone_ev("vault", h, e.zone, "enter", t)], t)
                self.assertEqual(e.db.scalar("SELECT COUNT(*) FROM alerts"), expect)
            self.assertIn("outside allowed hours", e.db.one("SELECT details FROM alerts")["details"]["reason"])

    def test_batch_is_idempotent_and_garbage_is_ignored(self):
        with self.setup_env() as e:
            t = utc(2026, 3, 2, 10, 0)
            evs = [zone_ev("vault", 5, e.zone, "cross_in", t), zone_ev("vault", 5, 99999, "enter", t), {"t": "zone", "cam": "vault", "track": 1, "zone": e.zone, "ev": "explode", "ts": 1},
                   {"t": "wat"}]
            self.assertEqual(self.ingest(e, evs, t, batch="b1")["n"], 2)       # cross_in counted; unknown zone/event skipped
            self.assertTrue(self.ingest(e, evs, t, batch="b1")["duplicate"], "a re-sent batch (after a 503) is not applied twice")
            self.assertEqual(e.db.scalar("SELECT COUNT(*) FROM zone_events"), 1)

    def test_webhook_notifier_called(self):
        with self.setup_env() as e:
            got = []
            orig = alerts.notify_async
            alerts.notify_async = lambda url, payload: got.append((url, payload))
            try:
                db.save_settings(e.db, e.office, {"webhook_url": "http://hook.invalid/x"})
                t = utc(2026, 3, 2, 10, 0)
                e.see(3, "vault", t, track=6); self.ingest(e, [zone_ev("vault", 6, e.zone, "enter", t)], t)
            finally:
                alerts.notify_async = orig
            self.assertEqual(got[0][0], "http://hook.invalid/x")
            self.assertEqual(got[0][1]["kind"], "restricted_zone")

    def test_internal_events_endpoint_auth_and_503_when_db_is_down(self):
        from server import config
        with self.setup_env() as e:
            c = e.internal()
            body = json.dumps({"events": []})
            self.assertEqual(c.post("/api/internal/events", data=body, content_type="application/json").status_code, 403, "token required")
            h = {"X-Internal-Token": config.internal_token()}
            self.assertEqual(c.post("/api/internal/events", data=body, content_type="application/json", headers=h).status_code, 200)
            remote = e.app.test_client(); remote.environ_base["REMOTE_ADDR"] = "10.0.0.9"
            self.assertEqual(remote.post("/api/internal/events", data=body, content_type="application/json", headers=h).status_code, 403, "localhost only")
            orig = events.ingest
            events.ingest = lambda *a, **k: (_ for _ in ()).throw(RuntimeError("connection refused"))
            try:
                r = c.post("/api/internal/events", data=body, content_type="application/json", headers=h)
            finally:
                events.ingest = orig
            self.assertEqual((r.status_code, r.headers.get("Retry-After")), (503, "2"), "the supervisor keeps the batch and retries")


if __name__ == "__main__":
    unittest.main()
