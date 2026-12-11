import json
import re
import unittest
from datetime import timedelta

from helpers import Env, png, utc

from server import api_v1, config, db


def J(r):
    return json.loads(r.get_data(as_text=True))


class Contract(unittest.TestCase):
    def test_openapi_matches_registered_routes(self):
        with Env() as e:
            spec = J(e.new_client().get("/api/v1/openapi.json"))
            self.assertTrue(spec["openapi"].startswith("3."))
            documented = {(m.upper(), "/api/v1" + p) for p, ops in spec["paths"].items() for m in ops}
            real = set()
            for rule in e.app.url_map.iter_rules():
                if rule.rule.startswith("/api/v1/") and rule.rule not in ("/api/v1/openapi.json", "/api/v1/docs"):
                    for m in rule.methods - {"HEAD", "OPTIONS"}:
                        real.add((m, re.sub(r"<(?:int:)?(\w+)>", r"{\1}", rule.rule)))
            self.assertEqual(documented, real, "OpenAPI document and Flask routes must be identical")
            ids = [op["operationId"] for ops in spec["paths"].values() for op in ops.values()]
            self.assertEqual(len(ids), len(set(ids)))
            self.assertGreaterEqual(len(documented), 45)
            self.assertFalse([p for p in spec["paths"] if "internal" in p], "internal endpoints must not be documented")

    def test_unauthenticated_gets_the_standard_error_shape_everywhere(self):
        with Env() as e:
            c = e.app.test_client()
            for p, ops in J(c.get("/api/v1/openapi.json"))["paths"].items():
                for m in ops:
                    url = "/api/v1" + re.sub(r"\{\w+\}", "1", p)
                    r = getattr(c, m)(url, json={})
                    self.assertEqual(r.status_code, 401, f"{m} {url}")
                    err = J(r)["error"]
                    self.assertEqual(set(err), {"code", "message", "details"})
                    self.assertEqual(err["code"], "unauthorized")

    def test_error_format_for_404_and_400(self):
        with Env() as e:
            t = e.token("admin"); c = e.api(t)
            self.assertEqual(J(c.get("/api/v1/people/9999"))["error"]["code"], "not_found")
            r = c.post("/api/v1/people", data="not json", content_type="text/plain")
            self.assertEqual((r.status_code, J(r)["error"]["code"]), (400, "bad_request"))


class Authorization(unittest.TestCase):
    def two_offices(self):
        e = Env()
        self.o1, self.o2 = e.office, e.office2()
        self.c1, self.c2 = e.camera("hq-door", "entry", office=self.o1), e.camera("lhr-door", "entry", office=self.o2)
        self.p1 = e.person("Ann", 1, office=self.o1); self.p2 = e.person("Bob", 3, office=self.o2)
        e.see(1, "hq-door", utc(2026, 3, 2, 8)); e.see(3, "lhr-door", utc(2026, 3, 2, 8), track=2)
        e.user("mgr1", "manager", [self.o1]); e.user("view1", "viewer", [self.o1]); e.user("view2", "viewer", [self.o2])
        e.db.insert("INSERT INTO alerts(ts,office_id,kind) VALUES(?,?,?)", (utc(2026, 3, 2), self.o2, "disk"))
        return e

    def test_viewer_cannot_write_anything(self):
        with self.two_offices() as e:
            c = e.api(e.token("view1"))
            self.assertEqual(c.get("/api/v1/people").status_code, 200)
            for method, url, body in [("post", "/api/v1/offices", {}), ("post", "/api/v1/cameras", {"office_id": self.o1}),
                                      ("put", f"/api/v1/cameras/{self.c1}", {"name": "x"}), ("delete", f"/api/v1/people/{self.p1}", None),
                                      ("put", "/api/v1/attendance", {"office_id": self.o1}), ("post", "/api/v1/zones", {}),
                                      ("put", f"/api/v1/offices/{self.o1}/settings", {"margin": 0.1}), ("post", "/api/v1/users", {}),
                                      ("get", "/api/v1/users", None), ("get", "/api/v1/audit", None)]:
                r = getattr(c, method)(url, json=body)
                self.assertEqual(r.status_code, 403, (method, url))
                self.assertEqual(J(r)["error"]["code"], "forbidden")
            self.assertEqual(e.db.scalar("SELECT name FROM cameras WHERE id=?", (self.c1,)), "Hq-Door")

    def test_users_cannot_see_other_offices(self):
        with self.two_offices() as e:
            c = e.api(e.token("view1"))
            self.assertEqual([o["id"] for o in J(c.get("/api/v1/offices"))["items"]], [self.o1])
            self.assertEqual([x["code"] for x in J(c.get("/api/v1/cameras"))["items"]], ["hq-door"])
            self.assertEqual([x["name"] for x in J(c.get("/api/v1/people"))["items"]], ["Ann"])
            self.assertEqual(c.get(f"/api/v1/offices/{self.o2}").status_code, 404)
            self.assertEqual(c.get(f"/api/v1/cameras/{self.c2}").status_code, 404)
            self.assertEqual(c.get(f"/api/v1/people/{self.p2}").status_code, 404)
            self.assertEqual(c.get(f"/api/v1/people/{self.p2}/trail").status_code, 404)
            self.assertEqual(c.get(f"/api/v1/people/{self.p2}/last-seen").status_code, 404)
            self.assertEqual(c.get(f"/api/v1/kpis?office_id={self.o2}").status_code, 404)
            self.assertEqual(c.get(f"/api/v1/zones?camera_id={self.c2}").status_code, 404)
            self.assertEqual(J(c.get("/api/v1/alerts"))["items"], [], "other office's alerts are invisible")
            self.assertEqual({s["office_id"] for s in J(c.get("/api/v1/sightings"))["items"]}, {self.o1})
            self.assertEqual({a["office_id"] for a in J(c.get(f"/api/v1/attendance?from=2026-03-02&to=2026-03-02"))["items"]}, {self.o1})
            self.assertEqual(J(c.get(f"/api/v1/attendance?from=2026-03-02&to=2026-03-02&office_id={self.o2}"))["items"], [])

    def test_manager_writes_only_inside_assigned_offices(self):
        with self.two_offices() as e:
            c = e.api(e.token("mgr1"))
            self.assertEqual(c.post("/api/v1/cameras", json={"office_id": self.o1, "code": "new1", "src": "/tmp/x.mp4", "role": "inside"}).status_code, 201)
            self.assertEqual(c.post("/api/v1/cameras", json={"office_id": self.o2, "code": "new2", "src": "/tmp/x.mp4"}).status_code, 404)
            self.assertEqual(c.put(f"/api/v1/cameras/{self.c2}", json={"name": "hijack"}).status_code, 404)
            self.assertEqual(c.delete(f"/api/v1/people/{self.p2}").status_code, 404)
            self.assertEqual(c.put("/api/v1/attendance", json={"office_id": self.o2, "person_id": self.p2, "day": "2026-03-02", "status": "late", "reason": "x"}).status_code, 404)
            self.assertEqual(c.post("/api/v1/offices", json={"code": "x", "name": "x"}).status_code, 403, "creating offices is admin-only")
            self.assertEqual(c.get("/api/v1/users").status_code, 403)

    def test_admin_sees_everything(self):
        with self.two_offices() as e:
            c = e.api(e.token("admin"))
            self.assertEqual(len(J(c.get("/api/v1/offices"))["items"]), 2)
            self.assertEqual(len(J(c.get("/api/v1/cameras"))["items"]), 2)
            self.assertEqual(c.get(f"/api/v1/people/{self.p2}/trail").status_code, 200)

    def test_revoked_and_garbage_tokens(self):
        with Env() as e:
            t = e.token("admin")
            self.assertEqual(e.api(t).get("/api/v1/offices").status_code, 200)
            self.assertEqual(e.api("mgt_nope").get("/api/v1/offices").status_code, 401)
            self.assertEqual(e.api("").get("/api/v1/offices").status_code, 401)
            e.db.execute("UPDATE api_tokens SET revoked=TRUE")
            self.assertEqual(e.api(t).get("/api/v1/offices").status_code, 401)

    def test_session_writes_require_csrf_but_tokens_do_not(self):
        with Env() as e:
            c = e.client
            r = c.post("/api/v1/offices", json={"code": "zz", "name": "Zed", "timezone": "UTC"})
            self.assertEqual(r.status_code, 400, "cookie auth needs the CSRF header")
            r = c.post("/api/v1/offices", json={"code": "zz", "name": "Zed", "timezone": "UTC"}, headers={"X-CSRF-Token": e.csrf(c)})
            self.assertEqual(r.status_code, 201)


class SecretsAndCrud(unittest.TestCase):
    def test_camera_credentials_encrypted_and_never_returned(self):
        with Env() as e:
            src = "rtsp://admin:Sup3rS3cret@192.168.1.20:554/stream1"
            c = e.api(e.token("admin"))
            r = c.post("/api/v1/cameras", json={"office_id": e.office, "code": "lobby", "src": src, "role": "entry"})
            self.assertEqual(r.status_code, 201)
            body = r.get_data(as_text=True)
            self.assertNotIn("Sup3rS3cret", body); self.assertNotIn("src_encrypted", body)
            self.assertEqual(J(r)["src_masked"], "rtsp://***@192.168.1.20:554/stream1")
            raw = e.db.scalar("SELECT src_encrypted FROM cameras WHERE code='lobby'")
            self.assertNotIn("Sup3rS3cret", raw); self.assertNotIn("admin:", raw)
            for url in ("/api/v1/cameras", f"/api/v1/cameras/{J(r)['id']}"):
                self.assertNotIn("Sup3rS3cret", c.get(url).get_data(as_text=True))
            for page in ("/cameras", f"/cameras/{J(r)['id']}"):
                self.assertNotIn("Sup3rS3cret", e.client.get(page).get_data(as_text=True), "UI pages too")
            # the supervisor DOES get it (internal endpoint: localhost + token only)
            h = {"X-Internal-Token": config.internal_token()}
            cfg = J(e.internal().get("/api/internal/cameras", headers=h))
            self.assertEqual(cfg["cameras"][0]["src"], src)
            self.assertEqual(e.internal().get("/api/internal/cameras").status_code, 403)
            # test-connection error never echoes the credentials
            t = J(c.post(f"/api/v1/cameras/{J(r)['id']}/test"))
            self.assertNotIn("Sup3rS3cret", json.dumps(t))

    def test_internal_cameras_etag_and_hot_reload_signal(self):
        with Env() as e:
            h = {"X-Internal-Token": config.internal_token()}
            ic = e.internal()
            e.camera("a", "entry")
            r1 = ic.get("/api/internal/cameras", headers=h); etag = r1.headers["ETag"]
            self.assertEqual(ic.get("/api/internal/cameras", headers={**h, "If-None-Match": etag}).status_code, 304)
            cid = e.camera("b", "exit")
            r2 = ic.get("/api/internal/cameras", headers={**h, "If-None-Match": etag})
            self.assertEqual(r2.status_code, 200); self.assertNotEqual(r2.headers["ETag"], etag)
            etag2 = r2.headers["ETag"]
            e.db.execute("UPDATE cameras SET enabled=FALSE WHERE id=?", (cid,))
            r3 = ic.get("/api/internal/cameras", headers={**h, "If-None-Match": etag2})
            self.assertEqual([c["id"] for c in J(r3)["cameras"]], ["a"], "disabled camera disappears -> supervisor stops it")

    def test_token_is_stored_hashed_and_shown_once(self):
        with Env() as e:
            c = e.api(e.token("admin"))
            r = c.post("/api/v1/tokens", json={"name": "report"})
            tok = J(r)["token"]
            self.assertTrue(tok.startswith("mgt_"))
            self.assertNotIn(tok, json.dumps([dict(x) for x in e.db.all("SELECT * FROM api_tokens")], default=str))
            self.assertNotIn(tok, c.get("/api/v1/tokens").get_data(as_text=True))
            self.assertNotIn("password_hash", c.get("/api/v1/users").get_data(as_text=True))

    def test_crud_idempotent_put_pagination_and_manual_attendance_audit(self):
        with Env() as e:
            c = e.api(e.token("admin"))
            ids = [J(c.post("/api/v1/people", json={"office_id": e.office, "name": f"P{i}", "employee_code": f"C{i}"}))["id"] for i in range(5)]
            self.assertEqual(c.post("/api/v1/people", json={"office_id": e.office, "name": "dup", "employee_code": "C0"}).status_code, 409)
            seen, cur = [], None
            while True:
                d = J(c.get("/api/v1/people?limit=2" + (f"&cursor={cur}" if cur else "")))
                seen += [x["id"] for x in d["items"]]; cur = d["next_cursor"]
                if not cur: break
            self.assertEqual(seen, sorted(ids, reverse=True), "cursor pagination: complete, ordered, no duplicates")
            a = J(c.put(f"/api/v1/people/{ids[0]}", json={"department": "Ops"})); b = J(c.put(f"/api/v1/people/{ids[0]}", json={"department": "Ops"}))
            self.assertEqual(a, b, "PUT is idempotent")
            body = {"office_id": e.office, "person_id": ids[0], "day": "2026-03-02", "status": "leave", "reason": "medical"}
            self.assertEqual(c.put("/api/v1/attendance", json={**body, "reason": ""}).status_code, 400, "reason required")
            self.assertEqual(c.put("/api/v1/attendance", json=body).status_code, 201)
            self.assertEqual(c.put("/api/v1/attendance", json=body).status_code, 200)
            self.assertEqual(e.db.scalar("SELECT COUNT(*) FROM attendance"), 1)
            self.assertEqual(J(c.get("/api/v1/attendance?from=2026-03-02&to=2026-03-02"))["items"][0]["method"], "manual")
            self.assertGreaterEqual(e.db.scalar("SELECT COUNT(*) FROM audit_log WHERE action LIKE 'attendance marked%'"), 2)
            self.assertEqual(c.delete(f"/api/v1/people/{ids[1]}").status_code, 204)

    def test_zone_api_validation_and_camera_hot_reload_version(self):
        with Env() as e:
            c = e.api(e.token("admin")); cam = e.camera("door", "entry")
            bad = c.post("/api/v1/zones", json={"camera_id": cam, "kind": "area", "geometry": {"points": [[0, 0], [1, 1]]}})
            self.assertEqual(bad.status_code, 400)
            v0 = e.db.scalar("SELECT config_version FROM cameras WHERE id=?", (cam,))
            ok = c.post("/api/v1/zones", json={"camera_id": cam, "name": "In", "kind": "line", "geometry": {"a": [.5, 0], "b": [.5, 1]}, "direction": "left_to_right"})
            self.assertEqual(ok.status_code, 201)
            self.assertGreater(e.db.scalar("SELECT config_version FROM cameras WHERE id=?", (cam,)), v0, "zone change bumps the camera config")

    def test_settings_validation_and_effect_on_recognition(self):
        with Env() as e:
            c = e.api(e.token("admin"))
            self.assertEqual(c.put(f"/api/v1/offices/{e.office}/settings", json={"threshold": 0.9}).status_code, 400)      # > strong_sim
            self.assertEqual(c.put(f"/api/v1/offices/{e.office}/settings", json={"nonsense": 1}).status_code, 400)
            e.camera("door", "entry"); e.person("Ann", 1)
            self.assertEqual(e.see(1, "door", utc(2026, 3, 2, 8), angle=65)["status"], "review")          # cos 65 = .42, weak band
            r = c.put(f"/api/v1/offices/{e.office}/settings", json={"threshold": 0.45, "strong_sim": 0.5, "work_start": "08:00"})
            self.assertEqual(r.status_code, 200)
            db._cache.clear()
            self.assertEqual(e.see(1, "door", utc(2026, 3, 2, 8, 5), angle=65, track=2)["status"], "unknown", ".42 < new threshold .45")


class UiSecurity(unittest.TestCase):
    def test_login_lockout_forced_password_change_and_media_traversal(self):
        from server import app as appmod
        with Env() as e:
            appmod._fails.clear()
            c = e.app.test_client(); c.environ_base["REMOTE_ADDR"] = "10.9.9.9"
            login_html = c.get("/login").get_data(as_text=True)
            tok = (re.search(r'value="([^"]+)"', login_html) or re.search(r'"csrf":\s*"([^"]+)"', login_html)).group(1)
            codes = [c.post("/login", data={"username": "admin", "password": "wrong", "_csrf": tok}).status_code for _ in range(6)]
            self.assertEqual(codes[-1], 429, "5 failures lock the address")
            self.assertEqual(c.post("/login", data={"username": "admin", "password": "admin123", "_csrf": tok}).status_code, 429)
            appmod._fails.clear()
            e.db.execute("UPDATE users SET must_change=TRUE WHERE username='admin'")
            c2 = e.new_client()
            self.assertIn("/account/password", c2.get("/people").headers.get("Location", ""), "default password must be changed first")
            e.db.execute("UPDATE users SET must_change=FALSE")
            for bad in ("../../secret.key", "people/../../data/secret.key", "../app.py", "recordings/x", "%2e%2e/secret.key"):
                self.assertEqual(e.client.get("/media/" + bad).status_code, 404, bad)

    def test_ui_forms_need_csrf_and_viewers_cannot_write(self):
        with Env() as e:
            r = e.client.post("/people/1/toggle", data={})
            self.assertEqual(r.status_code, 400)
            e.user("v", "viewer", [e.office])
            v = e.new_client("v", "viewer-pass-1")
            self.assertEqual(v.get("/people").status_code, 200)
            self.assertEqual(v.get("/people/add").status_code, 403)
            self.assertEqual(e.post("/attendance/mark", client=v, person_id=1).status_code, 403)
            self.assertEqual(v.get("/users").status_code, 403)
            self.assertEqual(v.get("/audit").status_code, 403)

    def test_recognize_endpoint_is_local_only(self):
        with Env() as e:
            remote = e.app.test_client(); remote.environ_base["REMOTE_ADDR"] = "192.168.1.50"
            self.assertEqual(remote.post("/recognize?cam=gate", data=png(1)).status_code, 403)
            r = e.internal().post("/recognize?cam=gate&track=1", data=png(1))
            self.assertEqual(r.status_code, 200)


if __name__ == "__main__":
    unittest.main()
