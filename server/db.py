"""Storage layer: ONE connection API over PostgreSQL (psycopg 3) and SQLite.

* PostgreSQL is the production backend (MG_DATABASE_URL=postgresql://...).
* SQLite (sqlite:///path) is the zero-install dev / unit-test backend. See docs/DECISIONS.md D1.

Rules that make both behave the same:
  - SQL uses '?' placeholders (translated for psycopg) and portable syntax only (RETURNING, ON CONFLICT, LIKE on LOWER()).
  - Connections are autocommit; `with conn:` is a real transaction (BEGIN ... COMMIT/ROLLBACK), nestable.
  - Timestamps are timezone-AWARE datetimes in UTC (naive ones are rejected). DATE/BOOLEAN/JSONB round-trip as Python types.
  - Catch IntegrityError OUTSIDE a `with conn:` block (PostgreSQL aborts the transaction on error).
"""
import json
import os
import re
import sqlite3
import threading
import time
from datetime import date, datetime, timezone
from zoneinfo import ZoneInfo

from werkzeug.security import generate_password_hash

from . import config

UTC = timezone.utc
MIGRATIONS_DIR = os.path.join(config.ROOT, "migrations")


class IntegrityError(Exception):
    pass


def utcnow():
    return datetime.now(UTC)


def as_dt(v):
    """SQLite returns aggregates (MAX(ts)) as text; PostgreSQL as datetime. Normalise."""
    if v is None or isinstance(v, datetime):
        return v
    return datetime.fromisoformat(str(v).replace("Z", "+00:00"))


def as_date(v):
    if v is None or (isinstance(v, date) and not isinstance(v, datetime)):
        return v
    return date.fromisoformat(str(v)[:10])


def tz_of(name):
    try:
        return ZoneInfo(name or "UTC")
    except Exception:
        return ZoneInfo("UTC")


# ---------------------------------------------------------------- sqlite type bridge
def _adapt_dt(d):
    if d.tzinfo is None:
        raise ValueError("naive datetime given to the database - use timezone-aware UTC")
    return d.astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%S.%f+00:00")


sqlite3.register_adapter(datetime, _adapt_dt)
sqlite3.register_adapter(date, lambda d: d.isoformat())
sqlite3.register_converter("TIMESTAMPTZ", lambda b: datetime.fromisoformat(b.decode()))
sqlite3.register_converter("DATE", lambda b: date.fromisoformat(b.decode()[:10]))
sqlite3.register_converter("BOOLEAN", lambda b: bool(int(b)))
sqlite3.register_converter("JSONB", lambda b: json.loads(b.decode()))


class Row:
    """Row with both row['col'] and row[0] access, dict(row), unpacking, and Jinja attribute access."""
    __slots__ = ("_d", "_v")

    def __init__(self, names, vals):
        self._v = tuple(vals)
        self._d = dict(zip(names, self._v))

    def __getitem__(self, k):
        return self._v[k] if isinstance(k, int) else self._d[k]

    def get(self, k, default=None):
        return self._d.get(k, default)

    def keys(self):
        return self._d.keys()

    def __iter__(self):
        return iter(self._v)

    def __len__(self):
        return len(self._v)

    def __repr__(self):
        return f"Row({self._d})"


class Result:
    def __init__(self, names, rows, rowcount):
        self._rows = [Row(names, r) for r in rows] if names else []
        self.rowcount = rowcount

    def fetchone(self):
        return self._rows[0] if self._rows else None

    def fetchall(self):
        return self._rows

    def __iter__(self):
        return iter(self._rows)


def _prep(params):
    out = []
    for p in params:
        if isinstance(p, datetime) and p.tzinfo is None:
            raise ValueError("naive datetime given to the database - use timezone-aware UTC")
        if isinstance(p, (dict, list)):
            p = json.dumps(p, separators=(",", ":"), default=str)
        elif isinstance(p, memoryview):
            p = bytes(p)
        out.append(p)
    return out


class Conn:
    backend = ""

    def __init__(self):
        self._depth = 0

    # -- driver hooks
    def _run(self, sql, params):          # -> (names|None, rows, rowcount)
        raise NotImplementedError

    def _begin(self):
        raise NotImplementedError

    def _commit(self):
        raise NotImplementedError

    def _rollback(self):
        raise NotImplementedError

    def close(self):
        raise NotImplementedError

    # -- API
    def execute(self, sql, params=()):
        names, rows, n = self._run(sql, _prep(params))
        return Result(names, rows, n)

    def executemany(self, sql, seq):
        for p in seq:
            self._run(sql, _prep(p))

    def rows(self, sql, params=()):
        """Plain tuples, no Row wrapping (hot paths such as loading the face gallery)."""
        return self._run(sql, _prep(params))[1]

    def insert(self, sql, params=()):
        """INSERT ... -> new id (RETURNING id works on PostgreSQL and SQLite >= 3.35)."""
        r = self.execute(sql.rstrip().rstrip(";") + " RETURNING id", params).fetchone()
        return r[0]

    def one(self, sql, params=()):
        return self.execute(sql, params).fetchone()

    def all(self, sql, params=()):
        return self.execute(sql, params).fetchall()

    def scalar(self, sql, params=()):
        r = self.execute(sql, params).fetchone()
        return None if r is None else r[0]

    def __enter__(self):
        if self._depth == 0:
            self._begin()
        self._depth += 1
        return self

    def __exit__(self, et, ev, tb):
        self._depth -= 1
        if self._depth == 0:
            self._rollback() if et else self._commit()
        return False


class SqliteConn(Conn):
    backend = "sqlite"

    def __init__(self, path):
        super().__init__()
        os.makedirs(os.path.dirname(path) or ".", exist_ok=True)
        self.c = sqlite3.connect(path, timeout=15, detect_types=sqlite3.PARSE_DECLTYPES, isolation_level=None,
                                 check_same_thread=False)
        self.c.execute("PRAGMA journal_mode=WAL")
        self.c.execute("PRAGMA synchronous=NORMAL")
        self.c.execute("PRAGMA foreign_keys=ON")
        self.c.execute("PRAGMA busy_timeout=15000")

    def _run(self, sql, params):
        try:
            cur = self.c.execute(sql, params)
        except sqlite3.IntegrityError as e:
            raise IntegrityError(str(e)) from e
        names = [d[0] for d in cur.description] if cur.description else None
        return names, (cur.fetchall() if names else []), cur.rowcount

    def _begin(self):
        self.c.execute("BEGIN IMMEDIATE")

    def _commit(self):
        self.c.execute("COMMIT")

    def _rollback(self):
        try:
            self.c.execute("ROLLBACK")
        except sqlite3.Error:
            pass

    def close(self):
        try:
            self.c.close()
        except sqlite3.Error:
            pass


def _to_pg(sql):
    out, quoted = [], False
    for ch in sql:
        if ch == "'":
            quoted = not quoted
            out.append(ch)
        elif ch == "?" and not quoted:
            out.append("%s")
        elif ch == "%":
            out.append("%%")
        else:
            out.append(ch)
    return "".join(out)


_pool = {"obj": None, "url": None}
_pool_lock = threading.Lock()


def _get_pool(url):
    with _pool_lock:
        if _pool["obj"] is None or _pool["url"] != url:
            from psycopg_pool import ConnectionPool      # pip install "psycopg[binary]" psycopg_pool
            _pool["obj"] = ConnectionPool(url, min_size=1, max_size=int(os.environ.get("MG_DB_POOL", "12")),
                                          kwargs={"autocommit": True}, open=True)
            _pool["url"] = url
        return _pool["obj"]


class PgConn(Conn):
    """PostgreSQL via psycopg 3 + psycopg_pool.  NOTE: written without a PostgreSQL server available to the author;
    exercise it with MG_TEST_DATABASE_URL (see docs/DECISIONS.md D1)."""
    backend = "postgres"

    def __init__(self, url):
        super().__init__()
        self._pool = _get_pool(url)
        self.c = self._pool.getconn()

    def _run(self, sql, params):
        import psycopg
        try:
            cur = self.c.execute(_to_pg(sql), params)
        except psycopg.errors.IntegrityError as e:
            raise IntegrityError(str(e)) from e
        names = [d.name for d in cur.description] if cur.description else None
        return names, (cur.fetchall() if names else []), cur.rowcount

    def _begin(self):
        self.c.execute("BEGIN")

    def _commit(self):
        self.c.execute("COMMIT")

    def _rollback(self):
        try:
            self.c.execute("ROLLBACK")
        except Exception:
            pass

    def close(self):
        if self.c is not None:
            self._pool.putconn(self.c)
            self.c = None


def connect(url=None):
    url = url or config.database_url()
    if url.startswith("sqlite:///"):
        return SqliteConn(url[len("sqlite:///"):])
    if url.startswith(("postgresql://", "postgres://")):
        return PgConn(url)
    raise ValueError("MG_DATABASE_URL must start with postgresql:// or sqlite:///")


# ---------------------------------------------------------------- migrations
_TOKENS = {"sqlite": {"{PK}": "INTEGER PRIMARY KEY AUTOINCREMENT", "{BPK}": "INTEGER PRIMARY KEY AUTOINCREMENT"},
           "postgres": {"{PK}": "SERIAL PRIMARY KEY", "{BPK}": "BIGSERIAL PRIMARY KEY"}}


def _statements(text, backend):
    for k, v in _TOKENS[backend].items():
        text = text.replace(k, v)
    text = re.sub(r"--[^\n]*", "", text)
    return [s.strip() for s in re.split(r";\s*(?:\n|$)", text) if s.strip()]


def migrate(conn=None):
    """Apply migrations/NNN_name.sql in order. Returns the list of versions applied now."""
    own = conn is None
    conn = conn or connect()
    done = []
    try:
        if conn.backend == "sqlite" and conn.scalar("SELECT COUNT(*) FROM sqlite_master WHERE name='students'") \
                and not conn.scalar("SELECT COUNT(*) FROM sqlite_master WHERE name='schema_migrations'"):
            raise RuntimeError("This SQLite file is a LEGACY (single-office 'students') database. Do not open it directly - run:\n"
                               "    python manage.py migrate-from-sqlite <that file>\nto import it into the new database.")
        conn.execute("CREATE TABLE IF NOT EXISTS schema_migrations (version TEXT PRIMARY KEY, applied_at TIMESTAMPTZ NOT NULL)")
        have = {r[0] for r in conn.rows("SELECT version FROM schema_migrations")}
        for fn in sorted(os.listdir(MIGRATIONS_DIR)):
            if not fn.endswith(".sql") or fn in have:
                continue
            with open(os.path.join(MIGRATIONS_DIR, fn), encoding="utf-8") as f:
                stmts = _statements(f.read(), conn.backend)
            with conn:
                for s in stmts:
                    conn.execute(s)
                conn.execute("INSERT INTO schema_migrations(version, applied_at) VALUES(?,?)", (fn, utcnow()))
            done.append(fn)
    finally:
        if own:
            conn.close()
    return done


def init_db(conn=None):
    """Migrate, then seed the default office, global settings and the first admin (idempotent)."""
    own = conn is None
    conn = conn or connect()
    try:
        migrate(conn)
        conn.execute("INSERT INTO meta(key,value) VALUES('emb_version','1') ON CONFLICT(key) DO NOTHING")
        conn.execute("INSERT INTO meta(key,value) VALUES('unknown_seq','0') ON CONFLICT(key) DO NOTHING")
        if conn.scalar("SELECT COUNT(*) FROM offices") == 0:
            conn.insert("INSERT INTO offices(code, name, timezone, created_at) VALUES(?,?,?,?)",
                        ("main", "Main office", os.environ.get("MG_DEFAULT_TZ", "UTC"), utcnow()))
        if conn.scalar("SELECT COUNT(*) FROM users") == 0:
            conn.execute("INSERT INTO users(username, full_name, password_hash, role, must_change, created_at) "
                         "VALUES(?,?,?,?,?,?)", ("admin", "Administrator", generate_password_hash("admin123"), "admin", True, utcnow()))
    finally:
        if own:
            conn.close()


# ---------------------------------------------------------------- settings
# key: (default, type, label, help).  Recognition keys keep their ORIGINAL names (docs/DECISIONS.md D4).
SETTING_DEFS = {
    "work_start":       ("09:00", str, "Work start (HH:MM, office time)", "People arriving after start + grace are marked Late."),
    "grace_minutes":    (15, int, "Grace period (minutes)", "Minutes after the start time before an arrival counts as Late."),
    "work_days":        ("0,1,2,3,4", str, "Working days", "Comma separated, Monday=0 ... Sunday=6. Other days are not counted as absences."),
    "auto_checkout_after": (600, int, "Auto check-out after (minutes without a sighting)", "Closes the day at the last sighting when no exit camera saw the person. 0 = never."),
    "threshold":        (0.35, float, "Match threshold (cosine similarity)", "Minimum similarity to accept a face as a person. Higher = stricter."),
    "margin":           (0.05, float, "Match margin", "The best person must beat the 2nd best by this much (prevents look-alike mix-ups)."),
    "strong_sim":       (0.50, float, "Strong match similarity", "At or above this a single sighting is enough to mark attendance."),
    "confirm_hits":     (2, int, "Sightings needed for a weaker match", "Between threshold and strong match, the same person must be seen this many times."),
    "confirm_window_s": (20, int, "Confirmation window (seconds)", "Time in which those repeated sightings must happen."),
    "min_det":          (0.50, float, "Minimum face detection confidence", "Faces detected with lower confidence are ignored."),
    "min_face":         (24, int, "Minimum face width (pixels)", "Smaller faces are ignored."),
    "cooldown_s":       (60, int, "Repeat sighting cool-down (seconds)", "A person already marked is not re-logged (with a new snapshot) more often than this."),
    "dup_enroll_sim":   (0.60, float, "Duplicate-enrolment similarity", "Refuse to enrol a face that is this similar to another person."),
    "sighting_interval_s": (30, int, "Trail resolution (seconds)", "While a person stays in view, at most one trail row is written per camera every N seconds."),
    "presence_window_min": (30, int, "'Who is where' window (minutes)", "A person counts as currently around if last seen within this many minutes."),
    "unknown_threshold": (0.50, float, "Unknown-person clustering similarity", "Conservative: two unknown faces join one cluster only at or above this similarity."),
    "unknown_alert":    (0, int, "Alert on unknown person (0/1)", "Raise an alert the first time a new unknown person is seen."),
    "alert_cooldown_s": (300, int, "Alert cool-down (seconds)", "The same rule for the same person/camera does not alert again within this time."),
    "after_hours_alert": (0, int, "Alert on after-hours presence (0/1)", "Alert when a person is seen outside work days or before/after the working window."),
    "work_end":         ("18:00", str, "Work end (HH:MM, office time)", "Used for after-hours alerts."),
    "webhook_url":      ("", str, "Alert webhook URL", "Alerts are POSTed here as JSON (optional)."),
}
GLOBAL_DEFS = {
    "org_name":       ("Office Presence", str, "Organisation name", "Shown in the header and on exports."),
    "retention_days": (14, int, "Keep unmatched snapshots (days)", "Unknown / unconfirmed snapshots older than this are deleted."),
}
_cache = {}
_cache_lock = threading.Lock()


def _coerce(defs, key, raw):
    default, typ = defs[key][0], defs[key][1]
    try:
        return typ(raw)
    except (TypeError, ValueError):
        return default


def get_settings(conn, office_id, fresh=False):
    """Typed settings of one office (cached 3 s so the recognition path stays cheap)."""
    with _cache_lock:
        hit = _cache.get(office_id)
        if hit and not fresh and time.time() - hit[0] < 3:
            return dict(hit[1])
    rows = {r[0]: r[1] for r in conn.rows("SELECT key, value FROM office_settings WHERE office_id=?", (office_id,))}
    out = {k: (_coerce(SETTING_DEFS, k, rows[k]) if k in rows else d[0]) for k, d in SETTING_DEFS.items()}
    with _cache_lock:
        _cache[office_id] = (time.time(), dict(out))
    return out


def save_settings(conn, office_id, values):
    with conn:
        for k, v in values.items():
            if k in SETTING_DEFS:
                conn.execute("INSERT INTO office_settings(office_id,key,value) VALUES(?,?,?) "
                             "ON CONFLICT(office_id,key) DO UPDATE SET value=excluded.value", (office_id, k, str(v)))
    with _cache_lock:
        _cache.pop(office_id, None)


def get_global(conn):
    rows = {r[0]: r[1] for r in conn.rows("SELECT key, value FROM settings")}
    return {k: (_coerce(GLOBAL_DEFS, k, rows[k]) if k in rows else d[0]) for k, d in GLOBAL_DEFS.items()}


def save_global(conn, values):
    with conn:
        for k, v in values.items():
            if k in GLOBAL_DEFS:
                conn.execute("INSERT INTO settings(key,value) VALUES(?,?) ON CONFLICT(key) DO UPDATE SET value=excluded.value",
                             (k, str(v)))


def working_days(cfg):
    out = set()
    for p in str(cfg.get("work_days", "")).split(","):
        p = p.strip()
        if p.isdigit() and 0 <= int(p) <= 6:
            out.add(int(p))
    return out or {0, 1, 2, 3, 4}


# ---------------------------------------------------------------- misc
def audit(conn, username, action, detail="", office_id=None):
    conn.execute("INSERT INTO audit_log(ts, username, action, detail, office_id) VALUES(?,?,?,?,?)",
                 (utcnow(), username, action, detail, office_id))


def bump_emb_version(conn):
    conn.execute("UPDATE meta SET value = CAST(CAST(value AS INTEGER) + 1 AS TEXT) WHERE key='emb_version'")


def emb_version(conn):
    r = conn.rows("SELECT value FROM meta WHERE key='emb_version'")
    return int(r[0][0]) if r else 0
