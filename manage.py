#!/usr/bin/env python3
"""Administration commands.

    python manage.py migrate                                  create/upgrade the database schema
    python manage.py create-admin --username root --password '...'   create or reset a user
    python manage.py import-cameras cameras.json [--office main] [--update]
    python manage.py enroll-bulk --dir tests/fixtures/enroll_photos [--csv people.csv] [--office main] [--force]
    python manage.py migrate-from-sqlite data/attendance.db [--tz Asia/Karachi] [--office main]
    python manage.py cleanup                                  retention sweep (sightings, unknowns, snapshots, buffer, clips)
"""
import argparse
import json
import os
import re
import shutil
import sqlite3
import sys
from datetime import date, datetime

ROOT = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, ROOT)

from server import auth, config, db  # noqa: E402

UTC = db.UTC


def office_id(conn, code, tz=None, create=True):
    r = conn.one("SELECT id FROM offices WHERE code=?", (code,))
    if r:
        return r["id"]
    if not create:
        sys.exit(f"No office with code '{code}'.")
    return conn.insert("INSERT INTO offices(code, name, timezone, created_at) VALUES(?,?,?,?)",
                       (code, code.title(), tz or "UTC", db.utcnow()))


# ------------------------------------------------------------------ commands
def cmd_migrate(a):
    conn = db.connect()
    done = db.migrate(conn)
    db.init_db(conn)
    print("applied:", ", ".join(done) if done else "nothing to do (schema is up to date)")
    print("backend:", conn.backend)


def cmd_create_admin(a):
    from werkzeug.security import generate_password_hash
    if len(a.password) < 8:
        sys.exit("Password must be at least 8 characters.")
    conn = db.connect()
    db.init_db(conn)
    ph = generate_password_hash(a.password)
    u = conn.one("SELECT id FROM users WHERE username=?", (a.username,))
    if u:
        conn.execute("UPDATE users SET password_hash=?, role=?, active=TRUE, must_change=? WHERE id=?", (ph, a.role, a.force_change, u["id"]))
        uid = u["id"]
        print(f"updated user {a.username}")
    else:
        uid = conn.insert("INSERT INTO users(username, full_name, password_hash, role, must_change, created_at) VALUES(?,?,?,?,?,?)",
                          (a.username, a.username, ph, a.role, a.force_change, db.utcnow()))
        print(f"created user {a.username} ({a.role})")
    if a.offices:
        ids = [office_id(conn, c.strip(), create=False) for c in a.offices.split(",")]
        auth.set_user_offices(conn, uid, ids)


def slug(s):
    return re.sub(r"[^a-z0-9_-]+", "-", s.lower()).strip("-")[:32] or "cam"


def cmd_import_cameras(a):
    from server import cameras
    conn = db.connect()
    db.init_db(conn)
    oid = office_id(conn, a.office)
    with open(a.file, encoding="utf-8") as f:
        data = json.load(f)
    defaults, added, updated = data.get("defaults", {}), 0, 0
    for i, raw in enumerate(data.get("cameras", [])):
        c = {**defaults, **raw}
        code = slug(str(c.get("id") or f"cam{i + 1}"))
        motion = {k: c[k] for k in cameras.MOTION_KEYS if k in c}
        fields = dict(name=c.get("name") or c.get("id") or code, role=c.get("role", "entry" if len(data.get("cameras", [])) == 1 else "other"),
                      fps=int(c.get("fps", 15)), width=int(c.get("width", 960)), motion=motion,
                      record_enabled=bool(c.get("record", "://" in str(c.get("src", "")))), loop_file=bool(c.get("loop", False)))
        ex = conn.one("SELECT id FROM cameras WHERE code=?", (code,))
        if ex and a.update:
            cameras.update(conn, ex["id"], src=c["src"], **fields)
            updated += 1
        elif not ex:
            cameras.create(conn, oid, code, fields["name"], fields["role"], c["src"], fields["fps"], fields["width"], motion, True,
                           fields["record_enabled"], fields["loop_file"])
            added += 1
    print(f"cameras: {added} added, {updated} updated, {len(data.get('cameras', [])) - added - updated} already present")


def cmd_enroll_bulk(a):
    from server import bulk
    conn = db.connect()
    db.init_db(conn)
    oid = office_id(conn, a.office)
    items = bulk.scan_csv(a.csv) if a.csv else bulk.scan_folder(a.dir)
    if not items:
        sys.exit("No photos found.")
    print("Loading face model ...", flush=True)
    from server.engine import InsightEngine
    from server.service import AttendanceService
    r = bulk.enroll(conn, AttendanceService(InsightEngine(a.model)), items, oid, a.force)
    print(f"\nDone: {r['people']} person(s), {r['photos']} photo(s) enrolled, {r['skipped']} skipped.")


def cmd_cleanup(a):
    from server import clips, maintenance
    from server.service import cleanup_old_snapshots
    conn = db.connect()
    db.init_db(conn)
    print("retention:", maintenance.retention(conn))
    print("snapshots:", cleanup_old_snapshots(conn, db.get_global(conn)["retention_days"]))
    print("recordings/clips:", clips.run_janitor(conn))


# ------------------------------------------------------------------ SQLite (legacy single-office) -> new schema
def migrate_from_sqlite(conn, legacy_path, tz_name="UTC", office_code="main", copy_files=True, log=print):
    """Idempotent. students -> people (employee), photos+embeddings byte-identical, attendance, recognitions, users, settings,
    audit. Legacy timestamps are naive SERVER-LOCAL times: they are interpreted in `tz_name` and stored as UTC."""
    from zoneinfo import ZoneInfo
    tz = ZoneInfo(tz_name)
    src = sqlite3.connect(f"file:{os.path.abspath(legacy_path)}?mode=ro", uri=True)
    src.row_factory = sqlite3.Row

    def ts(v):
        if not v:
            return None
        return datetime.strptime(v[:19], "%Y-%m-%d %H:%M:%S").replace(tzinfo=tz).astimezone(UTC)

    db.migrate(conn)
    st = {"people": 0, "photos": 0, "attendance": 0, "recognitions": 0, "users": 0, "audit": 0}
    oid = office_id(conn, office_code, tz_name)
    idmap, emb_same, emb_total = {}, 0, 0
    with conn:
        for s in src.execute("SELECT * FROM students ORDER BY id"):
            ex = conn.one("SELECT id FROM people WHERE employee_code=?", (s["roll_no"],))
            if ex:
                idmap[s["id"]] = ex["id"]
                continue
            attrs = {"legacy_id": s["id"], "class_name": s["class_name"], "section": s["section"]}
            idmap[s["id"]] = conn.insert(
                "INSERT INTO people(office_id, kind, employee_code, name, department, email, phone, attrs, active, created_at)"
                " VALUES(?,?,?,?,?,?,?,?,?,?)", (oid, "employee", s["roll_no"], s["name"], s["department"] or "", s["email"] or "",
                                                 s["phone"] or "", attrs, bool(s["active"]), ts(s["created_at"])))
            st["people"] += 1
        for p in src.execute("SELECT * FROM student_photos ORDER BY id"):
            pid = idmap.get(p["student_id"])
            if pid is None or conn.one("SELECT 1 FROM person_photos WHERE person_id=? AND path=?", (pid, p["path"])):
                continue
            conn.insert("INSERT INTO person_photos(person_id, path, embedding, det_score, created_at) VALUES(?,?,?,?,?)",
                        (pid, p["path"], bytes(p["emb"]), p["det_score"], ts(p["created_at"])))
            st["photos"] += 1
        for a in src.execute("SELECT * FROM attendance ORDER BY id"):
            pid = idmap.get(a["student_id"])
            if pid is None:
                continue
            n = conn.execute(
                "INSERT INTO attendance(person_id, office_id, day, first_in, last_seen, status, method, first_in_camera, similarity,"
                " snapshot, note, marked_by, face_px) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?) ON CONFLICT(person_id, office_id, day) DO NOTHING",
                (pid, oid, date.fromisoformat(a["day"]), ts(a["first_seen"]), ts(a["last_seen"]), a["status"], a["method"], a["camera"],
                 a["similarity"], a["snapshot"], a["note"], a["marked_by"], a["face_px"])).rowcount
            st["attendance"] += max(n, 0)
        marker = f"legacy_recognitions:{os.path.abspath(legacy_path)}"
        if not conn.one("SELECT 1 FROM meta WHERE key=?", (marker,)):
            for r in src.execute("SELECT * FROM recognitions ORDER BY id"):
                conn.execute("INSERT INTO recognitions(ts, office_id, cam, track_id, seq, status, person_id, candidate_id, similarity,"
                             " second_best, det_score, face_px, crop_path, resolved) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                             (ts(r["ts"]), oid, r["cam"], r["track_id"], r["seq"], r["status"], idmap.get(r["student_id"]),
                              idmap.get(r["candidate_id"]), r["similarity"], r["second_best"], r["det_score"], r["face_px"],
                              r["crop_path"], bool(r["resolved"])))
                st["recognitions"] += 1
            conn.execute("INSERT INTO meta(key, value) VALUES(?, ?)", (marker, db.utcnow().isoformat()))
        for u in src.execute("SELECT * FROM users ORDER BY id"):
            if conn.one("SELECT 1 FROM users WHERE username=?", (u["username"],)):
                continue
            uid = conn.insert("INSERT INTO users(username, full_name, password_hash, role, active, must_change, created_at, last_login)"
                              " VALUES(?,?,?,?,?,?,?,?)", (u["username"], u["full_name"] or "", u["password_hash"], u["role"], bool(u["active"]),
                                                          bool(u["must_change"]), ts(u["created_at"]), ts(u["last_login"])))
            if u["role"] != "admin":
                conn.execute("INSERT INTO user_offices(user_id, office_id) VALUES(?,?)", (uid, oid))
            st["users"] += 1
        key_map = {"class_start": "work_start", "late_after_min": "grace_minutes", "working_days": "work_days"}
        for s in src.execute("SELECT * FROM settings"):
            k = key_map.get(s["key"], s["key"])
            if k in db.SETTING_DEFS:
                conn.execute("INSERT INTO office_settings(office_id, key, value) VALUES(?,?,?) ON CONFLICT(office_id, key) DO NOTHING",
                             (oid, k, s["value"]))
            elif k in db.GLOBAL_DEFS:
                conn.execute("INSERT INTO settings(key, value) VALUES(?,?) ON CONFLICT(key) DO NOTHING", (k, s["value"]))
        for r in src.execute("SELECT * FROM audit_log ORDER BY id"):
            who = ("username=?", [r["username"]]) if r["username"] is not None else ("username IS NULL", [])
            if not conn.one(f"SELECT 1 FROM audit_log WHERE ts=? AND action=? AND {who[0]}", [ts(r["ts"]), r["action"], *who[1]]):
                conn.execute("INSERT INTO audit_log(ts, username, action, detail, office_id) VALUES(?,?,?,?,?)",
                             (ts(r["ts"]), r["username"], r["action"], r["detail"], oid))
                st["audit"] += 1
        db.bump_emb_version(conn)
    # verify: every embedding byte-identical
    for p in src.execute("SELECT p.path, p.emb, s.roll_no FROM student_photos p JOIN students s ON s.id=p.student_id"):
        row = conn.one("SELECT ph.embedding FROM person_photos ph JOIN people pe ON pe.id=ph.person_id WHERE pe.employee_code=? AND ph.path=?",
                       (p["roll_no"], p["path"]))
        emb_total += 1
        emb_same += int(bool(row) and bytes(row["embedding"]) == bytes(p["emb"]))
    st["embeddings_identical"] = f"{emb_same}/{emb_total}"
    if copy_files:
        legacy_dir = os.path.dirname(os.path.abspath(legacy_path))
        if os.path.abspath(legacy_dir) != os.path.abspath(config.data_dir()):
            for sub in ("students", "shots"):
                s_dir = os.path.join(legacy_dir, sub)
                if os.path.isdir(s_dir):
                    shutil.copytree(s_dir, os.path.join(config.data_dir(), sub), dirs_exist_ok=True)
                    log(f"copied {sub}/ into {config.data_dir()}")
    src.close()
    return st


def cmd_migrate_from_sqlite(a):
    if not os.path.isfile(a.path):
        sys.exit(f"File not found: {a.path}")
    conn = db.connect()
    st = migrate_from_sqlite(conn, a.path, a.tz, a.office, not a.no_copy)
    db.init_db(conn)
    print("migrated:", json.dumps(st))
    if not st["embeddings_identical"].split("/")[0] == st["embeddings_identical"].split("/")[1]:
        sys.exit("!! some embeddings differ - do NOT switch over, report this")
    print("OK - embeddings are byte-identical. Old file untouched (opened read-only).")


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)
    sub.add_parser("migrate").set_defaults(fn=cmd_migrate)
    p = sub.add_parser("create-admin")
    p.add_argument("--username", required=True); p.add_argument("--password", required=True)
    p.add_argument("--role", default="admin", choices=auth.ROLES); p.add_argument("--offices", default="")
    p.add_argument("--force-change", action="store_true", help="require a password change at first login")
    p.set_defaults(fn=cmd_create_admin)
    p = sub.add_parser("import-cameras"); p.add_argument("file"); p.add_argument("--office", default="main")
    p.add_argument("--update", action="store_true"); p.set_defaults(fn=cmd_import_cameras)
    p = sub.add_parser("enroll-bulk"); p.add_argument("--dir", default=os.path.join("tests", "fixtures", "enroll_photos"))
    p.add_argument("--csv"); p.add_argument("--office", default="main"); p.add_argument("--force", action="store_true")
    p.add_argument("--model", default="buffalo_l"); p.set_defaults(fn=cmd_enroll_bulk)
    p = sub.add_parser("migrate-from-sqlite"); p.add_argument("path"); p.add_argument("--tz", default=os.environ.get("MG_DEFAULT_TZ", "UTC"),
                                                                                         help="time zone the legacy (naive) timestamps were recorded in")
    p.add_argument("--office", default="main"); p.add_argument("--no-copy", action="store_true", help="do not copy photo/snapshot files")
    p.set_defaults(fn=cmd_migrate_from_sqlite)
    sub.add_parser("cleanup").set_defaults(fn=cmd_cleanup)
    a = ap.parse_args()
    a.fn(a)


if __name__ == "__main__":
    main()
