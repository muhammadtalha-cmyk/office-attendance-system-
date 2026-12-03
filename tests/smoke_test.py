#!/usr/bin/env python3
"""End-to-end smoke test of the whole server (fake face engine, no model download, no camera): login -> enrol through the web
form -> pipeline calls -> dashboard -> manual marks -> cameras/zones -> review -> KPIs -> REST token -> permissions -> cascade.

    python tests/smoke_test.py          (prints 'ALL PASSED')"""
import io
import json
import os
import sys
import unittest
from datetime import date

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from helpers import Env, png, utc  # noqa: E402

from server import config, db  # noqa: E402


def J(r):
    return json.loads(r.get_data(as_text=True))


class Smoke(unittest.TestCase):
    def test_full_walkthrough(self):
        with Env() as e:
            # ---- login + forced password change
            e.db.execute("UPDATE users SET must_change=TRUE")
            c = e.new_client()
            self.assertIn("/account/password", c.get("/").headers["Location"])
            r = e.post("/account/password", client=c, current="admin123", new="Better-pass-9", confirm="Better-pass-9")
            self.assertEqual(r.status_code, 302)
            self.assertEqual(c.get("/").status_code, 200)

            # ---- enrol through the web form (two people), duplicate face refused unless forced
            def enrol(name, code, ident, force=False):
                data = {"name": name, "employee_code": code, "kind": "employee", "_csrf": e.csrf(c),
                        "photos": [(io.BytesIO(png(ident)), "a.png"), (io.BytesIO(png(ident, 0, 260)), "b.png")]}
                if force:
                    data["force"] = "1"
                return c.post("/people/add", data=data, content_type="multipart/form-data")
            self.assertEqual(enrol("Ann Lee", "E-1", 1).status_code, 302)
            self.assertEqual(enrol("Bob Ray", "E-2", 3).status_code, 302)
            self.assertEqual(enrol("Twin", "E-9", 1).status_code, 200, "same face as Ann: refused")
            self.assertEqual(e.db.scalar("SELECT COUNT(*) FROM people WHERE employee_code='E-9'"), 0)
            self.assertEqual(enrol("Twin", "E-9", 1, force=True).status_code, 302)
            twin = e.db.scalar("SELECT id FROM people WHERE employee_code='E-9'")
            self.assertEqual(e.post(f"/people/{twin}/delete", client=c).status_code, 302)

            # ---- cameras added through the UI (live), roles drive attendance
            for code, role in (("door", "entry"), ("exit1", "exit")):
                r = e.post("/cameras/add", client=c, code=code, name=code, role=role, src="/tmp/x.mp4", fps="15", width="960", enabled="1")
                self.assertEqual(r.status_code, 302)
            h = {"X-Internal-Token": config.internal_token()}
            self.assertEqual([x["id"] for x in J(e.internal().get("/api/internal/cameras", headers=h))["cameras"]], ["door", "exit1"])

            # ---- the pipeline posts shots (internal API, local only)
            ic = e.internal()
            r = J(ic.post("/api/internal/recognize?cam=door&track=1&seq=1", data=png(1)))
            self.assertEqual((r["status"], r["name"], r["resolved"]), ("match", "Ann Lee", True))
            self.assertEqual(J(ic.post("/api/internal/recognize?cam=door&track=2&seq=2", data=png(3)))["name"], "Bob Ray")
            self.assertEqual(J(ic.post("/api/internal/recognize?cam=door&track=3&seq=3", data=png(14)))["status"], "unknown")
            self.assertEqual(J(ic.post("/api/internal/recognize?cam=exit1&track=4&seq=4", data=png(1)))["status"], "already")
            self.assertEqual(ic.post("/api/internal/heartbeat", json={"cameras": [{"code": "door", "state": "online", "fps": 14.2, "last_frame_ms": 1}]}).status_code, 200)

            # ---- dashboard / live / pages
            live = J(c.get("/api/live"))
            self.assertEqual((live["counts"]["attended"], live["counts"]["enrolled"]), (2, 2))
            self.assertEqual(len(live["recent"]), 2)
            for page in ("/", "/people", "/attendance", "/weekly", "/reports", "/kpis", "/presence", "/unknowns", "/review", "/cameras",
                         "/alerts", "/recordings", "/settings", "/tokens", "/offices", "/users", "/audit"):
                self.assertEqual(c.get(page).status_code, 200, page)
            door = e.db.scalar("SELECT id FROM cameras WHERE code='door'")
            self.assertEqual(c.get(f"/cameras/{door}").status_code, 200)
            self.assertEqual(c.get(f"/cameras/{door}/zones").status_code, 200)
            self.assertIn("Ann Lee", c.get("/attendance").get_data(as_text=True))
            ann = e.db.scalar("SELECT id FROM people WHERE employee_code='E-1'")
            page = c.get(f"/people/{ann}").get_data(as_text=True)
            self.assertIn("Trail", page)

            # ---- zone through the editor endpoint, then trail/last-seen
            z = c.post(f"/cameras/{door}/zones.json", headers={"X-CSRF-Token": e.csrf(c)},
                       json={"name": "Lobby", "kind": "area", "geometry": {"points": [[.1, .1], [.9, .1], [.9, .9]]}})
            self.assertEqual(z.status_code, 200)
            self.assertEqual(len(J(c.get(f"/cameras/{door}/zones.json"))), 1)

            # ---- manual mark / remove / settings
            bob = e.db.scalar("SELECT id FROM people WHERE employee_code='E-2'")
            yesterday = "2026-03-01"
            self.assertEqual(e.post("/attendance/mark", client=c, person_id=bob, day=yesterday, status="late", note="").status_code, 302)
            self.assertEqual(e.db.scalar("SELECT COUNT(*) FROM attendance WHERE day=?", (date(2026, 3, 1),)), 0, "reason is required")
            e.post("/attendance/mark", client=c, person_id=bob, day=yesterday, status="late", note="train delay")
            self.assertEqual(e.db.scalar("SELECT method FROM attendance WHERE day=?", (date(2026, 3, 1),)), "manual")
            r = e.post("/settings", client=c, threshold="0.6", strong_sim="0.5", margin="0.05", work_start="09:00", work_end="18:00",
                       min_face="24", confirm_hits="2", unknown_threshold="0.5")
            self.assertEqual(r.status_code, 200, "invalid settings are rejected and the form is shown again")
            self.assertIn("Thresholds must satisfy", r.get_data(as_text=True))
            self.assertEqual(db.get_settings(e.db, e.office, fresh=True)["threshold"], 0.35, "nothing was saved")
            r = e.post("/settings", client=c, threshold="0.40", strong_sim="0.55", margin="0.05", work_start="08:30", work_end="18:00",
                       min_face="24", confirm_hits="2", unknown_threshold="0.5")
            self.assertEqual(r.status_code, 302)
            self.assertEqual(db.get_settings(e.db, e.office, fresh=True)["work_start"], "08:30")

            # ---- review queue: an unknown face is assigned to a person (+gallery)
            rid = e.db.scalar("SELECT id FROM recognitions WHERE status='unknown' AND crop_path IS NOT NULL")
            self.assertEqual(e.post(f"/review/{rid}/assign", client=c, person_id=bob, add_gallery="1").status_code, 302)
            self.assertEqual(e.db.scalar("SELECT resolved FROM recognitions WHERE id=?", (rid,)), True)

            # ---- REST: token auth, KPIs, role limits
            tok = J(c.post("/api/v1/tokens", json={"name": "smoke"}, headers={"X-CSRF-Token": e.csrf(c)}))["token"]
            api = e.api(tok)
            k = J(api.get(f"/api/v1/kpis?office_id={e.office}"))
            self.assertIn("on_time_rate", k)
            e.user("viewer1", "viewer", [e.office])
            v = e.new_client("viewer1", "viewer-pass-1")
            self.assertEqual(v.get("/attendance").status_code, 200)
            self.assertEqual(e.post("/settings", client=v, threshold="0.5").status_code, 403)
            self.assertEqual(v.get("/people/add").status_code, 403)

            # ---- local-only internal API
            remote = e.app.test_client(); remote.environ_base["REMOTE_ADDR"] = "8.8.8.8"
            self.assertEqual(remote.post("/recognize", data=png(1)).status_code, 403)

            # ---- deactivate -> not recognised; delete -> cascade
            self.assertEqual(e.post(f"/people/{ann}/toggle", client=c).status_code, 302)
            self.assertEqual(J(ic.post("/api/internal/recognize?cam=door&track=9&seq=9", data=png(1)))["status"], "unknown")
            self.assertEqual(e.post(f"/people/{ann}/delete", client=c).status_code, 302)
            for t in ("attendance", "sightings", "person_photos", "person_last_seen"):
                self.assertEqual(e.db.scalar(f"SELECT COUNT(*) FROM {t} WHERE person_id=?", (ann,)), 0, t)
            self.assertGreater(e.db.scalar("SELECT COUNT(*) FROM audit_log"), 5)


if __name__ == "__main__":
    r = unittest.TextTestRunner(verbosity=1).run(unittest.defaultTestLoader.loadTestsFromTestCase(Smoke))
    print("\nALL PASSED" if r.wasSuccessful() else "\nFAILED")
    sys.exit(0 if r.wasSuccessful() else 1)
