"""Shared test fixtures: a fresh app + database per test, fake face engine, handy builders."""
import os
import re
import shutil
import sys
import tempfile
from datetime import datetime, timezone

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
sys.path.insert(0, ROOT)
sys.path.insert(0, os.path.join(HERE, "golden"))

from fake_engine import make_engine, png  # noqa: E402

UTC = timezone.utc


def utc(y, mo, d, h=0, mi=0, s=0):
    return datetime(y, mo, d, h, mi, s, tzinfo=UTC)


def reset_globals():
    from server import db, events, sightings, unknowns
    db._cache.clear()
    sightings.reset_cache()
    unknowns._invalidate()
    events._PENDING.clear()
    events._DEFER.clear()
    events._SEEN_BATCH.clear()


class Env:
    """with Env() as e:  e.app, e.db (connection), e.client (logged-in admin), e.office (id)"""

    def __init__(self, tz="UTC", engine=True, profile="test", extra_env=None):
        self.tmp = tempfile.mkdtemp(prefix="mgtest_")
        self.saved = dict(os.environ)
        os.environ.update(MG_DATA_DIR=os.path.join(self.tmp, "data"), MG_RECORDINGS_DIR=os.path.join(self.tmp, "rec"),
                          MG_CLIPS_DIR=os.path.join(self.tmp, "clips"), MG_PROFILE=profile, MG_DEFAULT_TZ=tz)
        os.environ.pop("MG_DATABASE_URL", None)
        if os.environ.get("MG_TEST_DATABASE_URL"):       # run the suite against real PostgreSQL
            os.environ["MG_DATABASE_URL"] = os.environ["MG_TEST_DATABASE_URL"]
        os.environ.update(extra_env or {})
        reset_globals()
        from server import db
        from server.app import create_app
        from server.engine import Face
        if os.environ.get("MG_TEST_DATABASE_URL"):
            c = db.connect()
            for t in ("alerts", "zone_events", "sightings", "person_last_seen", "unknown_embeddings", "unknown_clusters", "video_clips",
                      "camera_uptime", "zones", "cameras", "attendance", "recognitions", "person_photos", "people", "api_tokens",
                      "user_offices", "users", "audit_log", "office_settings", "offices", "settings", "meta", "schema_migrations"):
                c.execute(f"DROP TABLE IF EXISTS {t} CASCADE")
            c.close()
        self.app = create_app(make_engine(Face) if engine else None)
        self.app.config["TESTING"] = True
        self.db = db.connect()
        self.db.execute("UPDATE users SET must_change=FALSE")
        self.office = self.db.scalar("SELECT MIN(id) FROM offices")
        self._client = None

    def __enter__(self):
        return self

    def __exit__(self, *a):
        self.db.close()
        os.environ.clear()
        os.environ.update(self.saved)
        shutil.rmtree(self.tmp, ignore_errors=True)

    # ---- http
    def new_client(self, user="admin", password="admin123", local=True):
        c = self.app.test_client()
        env = {"REMOTE_ADDR": "127.0.0.1" if local else "10.1.2.3"}
        c.environ_base.update(env)
        r = c.get("/login")
        html = r.get_data(as_text=True)
        m = re.search(r'name="_csrf" value="([^"]+)"', html) or re.search(r'"csrf":\s*"([^"]+)"', html)
        tok = m.group(1)
        c.post("/login", data={"username": user, "password": password, "_csrf": tok})
        return c

    @property
    def client(self):
        if self._client is None:
            self._client = self.new_client()
        return self._client

    def csrf(self, client):
        with client.session_transaction() as s:
            return s.get("csrf", "")

    def post(self, path, client=None, **data):
        client = client or self.client
        return client.post(path, data={**data, "_csrf": self.csrf(client)})

    def internal(self, client=None):
        c = client or self.app.test_client()
        c.environ_base["REMOTE_ADDR"] = "127.0.0.1"
        return c

    # ---- builders
    def office2(self, code="lhr", name="Lahore", tz="Asia/Karachi"):
        return self.db.insert("INSERT INTO offices(code,name,timezone,created_at) VALUES(?,?,?,?)", (code, name, tz, utc(2026, 1, 1)))

    def set_tz(self, office, tz):
        self.db.execute("UPDATE offices SET timezone=? WHERE id=?", (tz, office))
        self.app.service.invalidate_cameras()

    def camera(self, code, role="entry", office=None, record=True, src="/tmp/none.mp4"):
        from server import cameras
        cid = cameras.create(self.db, office or self.office, code, code.title(), role, src, record=record)
        self.app.service.invalidate_cameras()
        return cid

    def person(self, name, ident, office=None, code=None, department=""):
        from server import db
        pid = self.db.insert("INSERT INTO people(office_id,employee_code,name,department,created_at) VALUES(?,?,?,?,?)",
                             (office or self.office, code or f"E{ident}", name, department, db.utcnow()))
        res = self.app.service.add_photos(self.db, pid, [("p.png", png(ident))], force=True,
                                          cfg=db.get_settings(self.db, office or self.office))
        assert res[0][1], res
        return pid

    def see(self, ident, cam="gate", when=None, track=1, angle=0, size=200, seq=0):
        return self.app.service.recognize(png(ident, angle, size), cam, track, seq, now=when)

    def user(self, username, role, offices=(), password="viewer-pass-1"):
        from server import auth
        from werkzeug.security import generate_password_hash
        from server import db
        uid = self.db.insert("INSERT INTO users(username,password_hash,role,created_at) VALUES(?,?,?,?)",
                             (username, generate_password_hash(password), role, db.utcnow()))
        auth.set_user_offices(self.db, uid, offices)
        return uid

    def token(self, username):
        from server import auth
        uid = self.db.scalar("SELECT id FROM users WHERE username=?", (username,))
        return auth.create_token(self.db, uid, "t")

    def api(self, token):
        c = self.app.test_client()
        c.environ_base["REMOTE_ADDR"] = "127.0.0.1"
        c.environ_base["HTTP_AUTHORIZATION"] = f"Bearer {token}"
        return c
