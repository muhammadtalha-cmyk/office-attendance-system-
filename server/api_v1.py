"""Versioned REST API  /api/v1  (JSON only).

Auth: `Authorization: Bearer mgt_...` (tokens: UI -> API tokens) or the UI session cookie (+ X-CSRF-Token on writes).
Roles/offices are enforced on EVERY endpoint: admin = all; manager = write in assigned offices; viewer = read in them.
Errors: {"error": {"code", "message", "details"}}.  Lists: ?limit=&cursor=  ->  {"items": [...], "next_cursor": id|null}.
The OpenAPI 3 document at /api/v1/openapi.json is generated from the SAME route registry that registers the routes.
"""
import re
from datetime import date, datetime
from functools import wraps

from flask import g, jsonify, request, send_file

from . import alerts, attendance, auth, cameras, clips, config, db, events, kpis, reports, sightings, unknowns, zones
from . import web as w
from .ui_admin import check_settings, valid_tz
from .web import api_error

REGISTRY = []
SECRET_FIELDS = {"password_hash", "src_encrypted", "token_hash", "embedding", "centroid"}


# ---------------------------------------------------------------- serialisation / helpers
def ser(v):
    if isinstance(v, db.Row):
        return {k: ser(v[k]) for k in v.keys() if k not in SECRET_FIELDS}
    if isinstance(v, dict):
        return {k: ser(x) for k, x in v.items() if k not in SECRET_FIELDS}
    if isinstance(v, (list, tuple)):
        return [ser(x) for x in v]
    if isinstance(v, (datetime, date)):
        return v.isoformat()
    if isinstance(v, (bytes, memoryview)):
        return None
    return v


def page(rows, limit, key="id"):
    nxt = rows[limit - 1][key] if len(rows) > limit else None
    return jsonify(items=ser(rows[:limit]), next_cursor=nxt)


def limit_arg(default=50):
    return max(1, min(request.args.get("limit", default, type=int), 200))


def body():
    d = request.get_json(silent=True)
    if not isinstance(d, dict):
        raise ApiError(400, "bad_request", "A JSON object body is required.")
    return d


class ApiError(Exception):
    def __init__(self, status, code, message, details=None):
        self.status, self.code, self.message, self.details = status, code, message, details


def scope_sql(col, alias_null=False):
    """(sql fragment, params) restricting `col` to the offices the caller may see."""
    a = w.allowed_ids()
    if a is None:
        return "1=1", []
    if not a:
        return "1=0", []
    frag = f"{col} IN ({','.join('?' * len(a))})"
    return (f"({frag} OR {col} IS NULL)" if alias_null else frag), list(a)


def iso(s, name):
    try:
        d = datetime.fromisoformat(s.replace("Z", "+00:00"))
        return d if d.tzinfo else d.replace(tzinfo=db.UTC)
    except (AttributeError, ValueError):
        raise ApiError(400, "bad_request", f"{name} must be an ISO-8601 timestamp.")


def day_arg(name, default):
    s = request.args.get(name)
    if not s:
        return default
    try:
        return date.fromisoformat(s)
    except ValueError:
        raise ApiError(400, "bad_request", f"{name} must be YYYY-MM-DD.")


def route(path, methods, summary, tag, *, write=False, admin=False, body_schema=None, query=None, anyone=False):
    """Register a Flask rule AND an OpenAPI operation. write -> manager/admin; admin -> admin only."""
    def deco(fn):
        @wraps(fn)
        def wrapper(*a, **k):
            if not g.user:
                return api_error(401, "unauthorized", "Authentication required (Bearer token or session).")
            if admin and g.user["role"] != "admin":
                return api_error(403, "forbidden", "Administrator role required.")
            if write and not auth.can_write(g.user):
                return api_error(403, "forbidden", "Your role is read-only.")
            try:
                return fn(*a, **k)
            except ApiError as e:
                return api_error(e.status, e.code, e.message, e.details)
            except ValueError as e:
                return api_error(400, "bad_request", str(e))
        wrapper.__name__ = "api_v1_" + fn.__name__
        for m in methods:
            REGISTRY.append({"path": path, "method": m.lower(), "summary": summary, "tag": tag, "write": write, "admin": admin,
                             "body": body_schema, "query": query or {}, "op": wrapper.__name__})
        g_app["app"].add_url_rule("/api/v1" + path, wrapper.__name__, wrapper, methods=methods)
        return fn
    return deco


g_app = {}


def need_office(oid, write=False):
    o = c_().one("SELECT * FROM offices WHERE id=?", (oid,)) if isinstance(oid, int) and oid else None
    if o is None or not w.office_visible(o["id"]):
        raise ApiError(404, "not_found", "Office not found.")
    if write and not auth.can_write(g.user):
        raise ApiError(403, "forbidden", "Your role is read-only.")
    return o


def c_():
    return w.conn()


def get_or_404(row):
    if row is None:
        raise ApiError(404, "not_found", "Not found.")
    return row


def camera(cid, write=False):
    c = get_or_404(w.conn().one("SELECT * FROM cameras WHERE id=?", (cid,)))
    need_office(c["office_id"], write)
    return c


def person(pid):
    p = get_or_404(w.conn().one("SELECT * FROM people WHERE id=?", (pid,)))
    if not w.person_visible(p):
        raise ApiError(404, "not_found", "Not found.")
    return p


def person_write(p):
    if p["office_id"] is None:
        if g.user["role"] != "admin":
            raise ApiError(403, "forbidden", "Only an administrator can change people without a home office.")
    else:
        need_office(p["office_id"], True)


def register(app):
    REGISTRY.clear()
    g_app["app"] = app
    svc = app.service
    c = w.conn
    DAY, TS = "YYYY-MM-DD", "ISO-8601"

    # ============================================================ offices
    @route("/offices", ["GET"], "List offices you can see", "offices")
    def offices_list():
        a = w.allowed_ids()
        rows = c().all("SELECT * FROM offices ORDER BY name")
        return jsonify(items=ser([r for r in rows if a is None or r["id"] in a]))

    @route("/offices", ["POST"], "Create an office", "offices", admin=True, body_schema={"code": "string", "name": "string", "timezone": "string", "address": "string"})
    def offices_create():
        d = body()
        if not valid_tz(d.get("timezone", "UTC")) or not d.get("name") or not re.fullmatch(r"[a-z0-9_-]{1,32}", d.get("code", "")):
            raise ApiError(400, "bad_request", "code (a-z0-9_-), name and a valid IANA timezone are required.")
        try:
            oid = c().insert("INSERT INTO offices(code, name, timezone, address, created_at) VALUES(?,?,?,?,?)",
                             (d["code"], d["name"], d.get("timezone", "UTC"), d.get("address", ""), db.utcnow()))
        except db.IntegrityError:
            raise ApiError(409, "conflict", "Office code already exists.")
        w.log("office added (api)", d["code"], oid)
        return jsonify(ser(c().one("SELECT * FROM offices WHERE id=?", (oid,)))), 201

    @route("/offices/<int:oid>", ["GET"], "Get an office", "offices")
    def office_get(oid):
        return jsonify(ser(need_office(oid)))

    @route("/offices/<int:oid>", ["PUT"], "Update an office (idempotent)", "offices", admin=True, body_schema={"name": "string", "timezone": "string", "address": "string", "active": "boolean"})
    def office_put(oid):
        o, d = need_office(oid), body()
        tz = d.get("timezone", o["timezone"])
        if not valid_tz(tz):
            raise ApiError(400, "bad_request", "Unknown IANA timezone.")
        c().execute("UPDATE offices SET name=?, timezone=?, address=?, active=? WHERE id=?",
                    (d.get("name", o["name"]), tz, d.get("address", o["address"]), bool(d.get("active", o["active"])), oid))
        svc.invalidate_cameras()
        w.log("office edited (api)", o["code"], oid)
        return jsonify(ser(c().one("SELECT * FROM offices WHERE id=?", (oid,))))

    @route("/offices/<int:oid>/settings", ["GET"], "Office settings (typed)", "offices")
    def office_settings_get(oid):
        need_office(oid)
        return jsonify(db.get_settings(c(), oid, fresh=True))

    @route("/offices/<int:oid>/settings", ["PUT"], "Change office settings (partial, idempotent)", "offices", write=True,
           body_schema={"<setting>": "value"})
    def office_settings_put(oid):
        need_office(oid, True)
        d, vals = body(), {}
        for k, v in d.items():
            if k not in db.SETTING_DEFS:
                raise ApiError(400, "bad_request", f"Unknown setting '{k}'.", {"allowed": sorted(db.SETTING_DEFS)})
            try:
                vals[k] = db.SETTING_DEFS[k][1](v)
            except (TypeError, ValueError):
                raise ApiError(400, "bad_request", f"Invalid value for '{k}'.")
        errs = check_settings({**db.get_settings(c(), oid, fresh=True), **vals})
        if errs:
            raise ApiError(400, "invalid_settings", "; ".join(errs), errs)
        db.save_settings(c(), oid, vals)
        w.log("settings saved (api)", ", ".join(vals), oid)
        return jsonify(db.get_settings(c(), oid, fresh=True))

    # ============================================================ cameras
    @route("/cameras", ["GET"], "List cameras (source URLs are masked)", "cameras", query={"office_id": "integer"})
    def cameras_list():
        frag, p = scope_sql("office_id")
        q = "SELECT * FROM cameras WHERE " + frag
        if request.args.get("office_id", type=int):
            q, p = q + " AND office_id=?", p + [request.args.get("office_id", type=int)]
        return jsonify(items=ser([cameras.public(r) for r in c().all(q + " ORDER BY name", p)]))

    @route("/cameras", ["POST"], "Add a camera (live, no restart)", "cameras", write=True,
           body_schema={"office_id": "integer", "code": "string", "name": "string", "role": "entry|exit|inside|restricted|other",
                        "src": "string (rtsp:// URL or file path; stored encrypted)", "fps": "integer", "width": "integer",
                        "motion": "object", "enabled": "boolean", "record_enabled": "boolean", "loop_file": "boolean"})
    def cameras_create():
        d = body()
        need_office(d.get("office_id"), True)
        try:
            cid = cameras.create(c(), d["office_id"], d.get("code", ""), d.get("name"), d.get("role", "other"), d.get("src", ""),
                                 d.get("fps", 15), d.get("width", 960), d.get("motion"), d.get("enabled", True),
                                 d.get("record_enabled", True), d.get("loop_file", False))
        except db.IntegrityError:
            raise ApiError(409, "conflict", "Camera code already exists.")
        svc.invalidate_cameras()
        w.log("camera added (api)", d.get("code", ""), d["office_id"])
        return jsonify(ser(cameras.public(c().one("SELECT * FROM cameras WHERE id=?", (cid,))))), 201

    @route("/cameras/<int:cid>", ["GET"], "Get a camera", "cameras")
    def camera_get(cid):
        return jsonify(ser(cameras.public(camera(cid))))

    @route("/cameras/<int:cid>", ["PUT"], "Update a camera (idempotent; only that camera restarts)", "cameras", write=True,
           body_schema={"name": "string", "role": "string", "src": "string", "fps": "integer", "width": "integer", "motion": "object",
                        "enabled": "boolean", "record_enabled": "boolean", "loop_file": "boolean"})
    def camera_put(cid):
        cam, d = camera(cid, True), body()
        cameras.update(c(), cid, **{k: d.get(k) for k in ("name", "role", "src", "fps", "width", "motion", "enabled", "record_enabled", "loop_file") if k in d})
        svc.invalidate_cameras()
        w.log("camera edited (api)", cam["code"], cam["office_id"])
        return jsonify(ser(cameras.public(c().one("SELECT * FROM cameras WHERE id=?", (cid,)))))

    @route("/cameras/<int:cid>", ["DELETE"], "Delete a camera", "cameras", write=True)
    def camera_delete(cid):
        cam = camera(cid, True)
        c().execute("DELETE FROM cameras WHERE id=?", (cid,))
        svc.invalidate_cameras()
        w.log("camera deleted (api)", cam["code"], cam["office_id"])
        return "", 204

    @route("/cameras/<int:cid>/test", ["POST"], "Test the connection (grabs one frame)", "cameras", write=True)
    def camera_test(cid):
        cam = camera(cid, True)
        r = cameras.test_connection(cameras.decrypt_src(cam["src_encrypted"]))
        r.pop("jpeg", None)
        return jsonify(r)

    @route("/cameras/<int:cid>/snapshot", ["GET"], "Latest live snapshot (JPEG)", "cameras")
    def camera_snapshot(cid):
        import os
        p = cameras.snapshot_file(camera(cid)["code"])
        if not os.path.exists(p):
            raise ApiError(404, "not_found", "No snapshot yet.")
        return send_file(p, mimetype="image/jpeg", max_age=0)

    @route("/cameras/<int:cid>/playlist", ["GET"], "Buffer segments covering a time", "clips", query={"at": TS, "span": "seconds"})
    def camera_playlist(cid):
        camera(cid)
        at = iso(request.args.get("at", ""), "at")
        return jsonify(at=at.isoformat(), segments=clips.playlist(c(), cid, at, request.args.get("span", 60, type=int)),
                       buffer=clips.buffer_range(c(), cid))

    @route("/cameras/<int:cid>/clips", ["POST"], "Request an event clip [t-pre, t+post]", "clips", write=True,
           body_schema={"at": TS, "pre": "seconds", "post": "seconds"})
    def camera_clip(cid):
        camera(cid, True)
        d = body()
        cid_ = clips.request_clip(c(), cid, iso(d.get("at", ""), "at"), "manual", pre=int(d.get("pre", 10)), post=int(d.get("post", 10)))
        if cid_ is None:
            raise ApiError(409, "conflict", "This camera does not record.")
        return jsonify(ser(c().one("SELECT * FROM video_clips WHERE id=?", (cid_,)))), 202

    # ============================================================ zones
    @route("/zones", ["GET"], "List zones of a camera", "zones", query={"camera_id": "integer"})
    def zones_list():
        camera(request.args.get("camera_id", type=int) or 0)
        return jsonify(items=ser(c().all("SELECT * FROM zones WHERE camera_id=? ORDER BY id", (request.args.get("camera_id", type=int),))))

    @route("/zones", ["POST"], "Create a zone (normalised 0-1 geometry)", "zones", write=True,
           body_schema={"camera_id": "integer", "name": "string", "kind": "area|line|restricted", "geometry": "{points:[[x,y]..]} | {a:[x,y],b:[x,y]}",
                        "direction": "left_to_right|right_to_left (lines)", "rules": "{allowed_people,allowed_departments,hours,dwell_s}",
                        "alert_enabled": "boolean", "active": "boolean"})
    def zones_create():
        d = body()
        camera(d.get("camera_id") or 0, True)
        zid = zones.save(c(), d["camera_id"], d)
        return jsonify(ser(c().one("SELECT * FROM zones WHERE id=?", (zid,)))), 201

    def zone_of(zid, write):
        z = get_or_404(c().one("SELECT * FROM zones WHERE id=?", (zid,)))
        camera(z["camera_id"], write)
        return z

    @route("/zones/<int:zid>", ["PUT"], "Replace a zone (idempotent)", "zones", write=True, body_schema={"name": "string", "kind": "string", "geometry": "object"})
    def zones_put(zid):
        z = zone_of(zid, True)
        zones.save(c(), z["camera_id"], {**ser(z), **body()}, zone_id=zid)
        return jsonify(ser(c().one("SELECT * FROM zones WHERE id=?", (zid,))))

    @route("/zones/<int:zid>", ["DELETE"], "Delete a zone", "zones", write=True)
    def zones_delete(zid):
        z = zone_of(zid, True)
        zones.remove(c(), z["camera_id"], zid)
        return "", 204

    # ============================================================ people
    @route("/people", ["GET"], "List people (employees, visitors; unknowns via /unknowns)", "people",
           query={"q": "string", "kind": "employee|visitor", "office_id": "integer", "active": "boolean", "limit": "integer", "cursor": "integer"})
    def people_list():
        frag, p = scope_sql("office_id", alias_null=True)
        where = [frag, "kind IN ('employee','visitor')"]
        if request.args.get("q"):
            where.append("(LOWER(name) LIKE ? OR LOWER(COALESCE(employee_code,'')) LIKE ?)")
            p += [f"%{request.args['q'].lower()}%"] * 2
        if request.args.get("kind") in ("employee", "visitor"):
            where.append("kind=?")
            p.append(request.args["kind"])
        if request.args.get("office_id", type=int):
            where.append("office_id=?")
            p.append(request.args.get("office_id", type=int))
        if request.args.get("active") in ("true", "false"):
            where.append("active=?")
            p.append(request.args["active"] == "true")
        if request.args.get("cursor", type=int):
            where.append("id < ?")
            p.append(request.args.get("cursor", type=int))
        lim = limit_arg()
        return page(c().all("SELECT * FROM people WHERE " + " AND ".join(where) + " ORDER BY id DESC LIMIT ?", p + [lim + 1]), lim)

    @route("/people", ["POST"], "Create a person (upload photos at /people/{id}/photos)", "people", write=True,
           body_schema={"office_id": "integer", "name": "string", "employee_code": "string", "kind": "employee|visitor",
                        "department": "string", "email": "string", "phone": "string"})
    def people_create():
        d = body()
        need_office(d.get("office_id"), True)
        if not (d.get("name") or "").strip() or d.get("kind", "employee") not in ("employee", "visitor"):
            raise ApiError(400, "bad_request", "name and kind (employee|visitor) are required.")
        try:
            pid = c().insert("INSERT INTO people(office_id, kind, employee_code, name, department, email, phone, created_at) VALUES(?,?,?,?,?,?,?,?)",
                             (d["office_id"], d.get("kind", "employee"), d.get("employee_code") or None, d["name"].strip(),
                              d.get("department", ""), d.get("email", ""), d.get("phone", ""), db.utcnow()))
        except db.IntegrityError:
            raise ApiError(409, "conflict", "employee_code already exists.")
        w.log("person added (api)", d["name"], d["office_id"])
        return jsonify(ser(c().one("SELECT * FROM people WHERE id=?", (pid,)))), 201

    @route("/people/<int:pid>", ["GET"], "Get a person", "people")
    def people_get(pid):
        p = person(pid)
        return jsonify({**ser(p), "photos": ser(c().all("SELECT id, path, det_score, created_at FROM person_photos WHERE person_id=? ORDER BY id", (pid,)))})

    @route("/people/<int:pid>", ["PUT"], "Update a person (idempotent)", "people", write=True,
           body_schema={"name": "string", "employee_code": "string", "department": "string", "email": "string", "phone": "string", "active": "boolean"})
    def people_put(pid):
        p, d = person(pid), body()
        person_write(p)
        try:
            c().execute("UPDATE people SET name=?, employee_code=?, department=?, email=?, phone=?, active=? WHERE id=?",
                        (d.get("name", p["name"]), d.get("employee_code", p["employee_code"]) or None, d.get("department", p["department"]),
                         d.get("email", p["email"]), d.get("phone", p["phone"]), bool(d.get("active", p["active"])), pid))
        except db.IntegrityError:
            raise ApiError(409, "conflict", "employee_code already exists.")
        db.bump_emb_version(c())
        return jsonify(ser(c().one("SELECT * FROM people WHERE id=?", (pid,))))

    @route("/people/<int:pid>", ["DELETE"], "Delete a person and all their records", "people", write=True)
    def people_delete(pid):
        p = person(pid)
        person_write(p)
        paths = [r[0] for r in c().rows("SELECT path FROM person_photos WHERE person_id=?", (pid,))]
        c().execute("DELETE FROM people WHERE id=?", (pid,))
        svc.delete_files(paths)
        db.bump_emb_version(c())
        w.log("person deleted (api)", p["name"])
        return "", 204

    @route("/people/<int:pid>/photos", ["POST"], "Enrol photos (multipart field 'photos'; ?force=1 overrides the duplicate-face refusal)", "people", write=True)
    def people_photos(pid):
        p = person(pid)
        person_write(p)
        if svc.engine is None:
            raise ApiError(503, "unavailable", "Face engine is not loaded.")
        blobs = [(f.filename, f.read()) for f in request.files.getlist("photos") if f and f.filename]
        if not blobs:
            raise ApiError(400, "bad_request", "Upload at least one photo in the 'photos' field.")
        res = svc.add_photos(c(), pid, blobs, force=request.args.get("force") == "1")
        return jsonify(results=[{"file": n, "ok": ok, "message": m} for n, ok, m in res]), (201 if any(r[1] for r in res) else 422)

    @route("/people/<int:pid>/trail", ["GET"], "Ordered sightings with camera, time, similarity, snapshot", "people",
           query={"from": TS, "to": TS, "limit": "integer"})
    def people_trail(pid):
        person(pid)
        t1 = iso(request.args["from"], "from") if request.args.get("from") else None
        t2 = iso(request.args["to"], "to") if request.args.get("to") else None
        rows = sightings.trail(c(), pid, t1, t2, limit_arg(500), w.allowed_ids())
        return jsonify(items=ser(rows))

    @route("/people/<int:pid>/last-seen", ["GET"], "Where and when this person was last seen", "people")
    def people_last_seen(pid):
        person(pid)
        r = sightings.last_seen(c(), pid)
        if not r or (w.allowed_ids() is not None and r["office_id"] not in w.allowed_ids()):
            raise ApiError(404, "not_found", "Never seen (in an office you can access).")
        d = ser(r)
        d["seconds_ago"] = int((db.utcnow() - r["ts"]).total_seconds())
        return jsonify(d)

    # ============================================================ unknowns
    @route("/unknowns", ["GET"], "Unknown-person clusters", "unknowns")
    def unknowns_list():
        return jsonify(items=ser(unknowns.list_unknowns(c(), w.allowed_ids())))

    def unknown_of(uid):
        p = person(uid)
        if p["kind"] != "unknown":
            raise ApiError(404, "not_found", "Not an unknown person.")
        if p["office_id"] is not None:
            need_office(p["office_id"], True)
        return p

    @route("/unknowns/<int:uid>/promote", ["POST"], "Promote to a new person, or into an existing one (target_person_id)", "unknowns", write=True,
           body_schema={"name": "string", "employee_code": "string", "kind": "employee|visitor", "department": "string", "target_person_id": "integer"})
    def unknowns_promote(uid):
        unknown_of(uid)
        d = body()
        tid = unknowns.promote(c(), uid, name=d.get("name"), employee_code=d.get("employee_code"), kind=d.get("kind", "employee"),
                               department=d.get("department", ""), target_person_id=d.get("target_person_id"))
        w.log("unknown promoted (api)", f"{uid} -> {tid}")
        return jsonify(ser(c().one("SELECT * FROM people WHERE id=?", (tid,))))

    @route("/unknowns/<int:uid>/merge", ["POST"], "Merge this unknown INTO another unknown", "unknowns", write=True, body_schema={"into": "integer"})
    def unknowns_merge(uid):
        unknown_of(uid)
        into = body().get("into")
        unknown_of(into or 0)
        unknowns.merge(c(), into, uid)
        return jsonify(ok=True, into=into)

    @route("/unknowns/<int:uid>", ["DELETE"], "Delete an unknown person", "unknowns", write=True)
    def unknowns_delete(uid):
        unknown_of(uid)
        svc.delete_files(unknowns.delete(c(), uid))
        return "", 204

    # ============================================================ sightings / attendance / kpis
    @route("/sightings", ["GET"], "Sightings (trail rows), newest first", "sightings",
           query={"person_id": "integer", "camera_id": "integer", "from": TS, "to": TS, "limit": "integer", "cursor": "integer"})
    def sightings_list():
        frag, p = scope_sql("s.office_id")
        where = [frag]
        for k, col in (("person_id", "s.person_id"), ("camera_id", "s.camera_id")):
            if request.args.get(k, type=int):
                where.append(f"{col}=?")
                p.append(request.args.get(k, type=int))
        if request.args.get("from"):
            where.append("s.ts >= ?")
            p.append(iso(request.args["from"], "from"))
        if request.args.get("to"):
            where.append("s.ts <= ?")
            p.append(iso(request.args["to"], "to"))
        if request.args.get("cursor", type=int):
            where.append("s.id < ?")
            p.append(request.args.get("cursor", type=int))
        lim = limit_arg()
        return page(c().all("SELECT s.* FROM sightings s WHERE " + " AND ".join(where) + " ORDER BY s.id DESC LIMIT ?", p + [lim + 1]), lim)

    @route("/attendance", ["GET"], "Attendance rows", "attendance",
           query={"office_id": "integer", "from": DAY, "to": DAY, "person_id": "integer", "limit": "integer", "cursor": "integer"})
    def attendance_list():
        frag, p = scope_sql("a.office_id")
        where = [frag]
        today = date.today()
        d1, d2 = day_arg("from", today), day_arg("to", day_arg("from", today))
        where.append("a.day BETWEEN ? AND ?")
        p += [d1, d2]
        for k, col in (("office_id", "a.office_id"), ("person_id", "a.person_id")):
            if request.args.get(k, type=int):
                where.append(f"{col}=?")
                p.append(request.args.get(k, type=int))
        if request.args.get("cursor", type=int):
            where.append("a.id < ?")
            p.append(request.args.get("cursor", type=int))
        lim = limit_arg()
        return page(c().all("SELECT a.*, s.name AS person_name FROM attendance a JOIN people s ON s.id=a.person_id WHERE "
                            + " AND ".join(where) + " ORDER BY a.id DESC LIMIT ?", p + [lim + 1]), lim)

    @route("/attendance", ["PUT"], "Manual mark (idempotent per person/office/day). A reason is required and audited.", "attendance", write=True,
           body_schema={"office_id": "integer", "person_id": "integer", "day": DAY, "status": "present|late|absent|leave", "reason": "string"})
    def attendance_put():
        d = body()
        o = need_office(d.get("office_id"), True)
        p = person(d.get("person_id") or 0)
        try:
            day = date.fromisoformat(d.get("day", ""))
        except ValueError:
            raise ApiError(400, "bad_request", "day must be YYYY-MM-DD.")
        how = attendance.manual_mark(c(), db.tz_of(o["timezone"]), o["id"], p["id"], day, d.get("status", ""), d.get("reason", ""), g.user["username"])
        w.log("attendance marked (api)", f"{p['name']} {day} {d['status']} ({how}): {d['reason']}", o["id"])
        return jsonify(ser(c().one("SELECT * FROM attendance WHERE person_id=? AND office_id=? AND day=?", (p["id"], o["id"], day)))), (201 if how == "created" else 200)

    @route("/attendance/<int:aid>", ["DELETE"], "Delete an attendance row (audited)", "attendance", write=True)
    def attendance_delete(aid):
        a = get_or_404(c().one("SELECT * FROM attendance WHERE id=?", (aid,)))
        need_office(a["office_id"], True)
        c().execute("DELETE FROM attendance WHERE id=?", (aid,))
        w.log("attendance removed (api)", f"person {a['person_id']} {a['day']}", a["office_id"])
        return "", 204

    @route("/attendance.csv", ["GET"], "Attendance export (CSV)", "attendance", query={"office_id": "integer", "from": DAY, "to": DAY})
    def attendance_csv():
        o = need_office(request.args.get("office_id", type=int) or 0)
        tz, d1 = db.tz_of(o["timezone"]), day_arg("from", date.today())
        rows = c().all("SELECT a.day, s.employee_code, s.name, a.status, a.first_in, a.last_out, a.method FROM attendance a JOIN people s ON s.id=a.person_id "
                       "WHERE a.office_id=? AND a.day BETWEEN ? AND ? ORDER BY a.day, s.name", (o["id"], d1, day_arg("to", d1)))
        t = lambda v: v.astimezone(tz).strftime("%H:%M:%S") if v else ""
        return w.csv_response("attendance.csv", ["date", "employee_code", "name", "status", "first_in", "last_out", "method"],
                              [[r["day"], r["employee_code"], r["name"], r["status"], t(r["first_in"]), t(r["last_out"]), r["method"]] for r in rows])

    @route("/kpis", ["GET"], "Office KPIs for a date range", "kpis", query={"office_id": "integer (required)", "from": DAY, "to": DAY})
    def kpis_get():
        o = need_office(request.args.get("office_id", type=int) or 0)
        today = reports.today_in(db.tz_of(o["timezone"]))
        d1, d2 = day_arg("from", today), day_arg("to", today)
        return jsonify(ser(kpis.compute(c(), o, db.get_settings(c(), o["id"]), d1, d2)))

    # ============================================================ alerts / clips / review
    @route("/alerts", ["GET"], "Alerts", "alerts", query={"office_id": "integer", "status": "open|ack|closed", "limit": "integer", "cursor": "integer"})
    def alerts_list():
        frag, p = scope_sql("office_id")
        where = [frag]
        if request.args.get("office_id", type=int):
            where.append("office_id=?")
            p.append(request.args.get("office_id", type=int))
        if request.args.get("status") in ("open", "ack", "closed"):
            where.append("status=?")
            p.append(request.args["status"])
        if request.args.get("cursor", type=int):
            where.append("id < ?")
            p.append(request.args.get("cursor", type=int))
        lim = limit_arg()
        return page(c().all("SELECT * FROM alerts WHERE " + " AND ".join(where) + " ORDER BY id DESC LIMIT ?", p + [lim + 1]), lim)

    def alert_status(aid, status):
        a = get_or_404(c().one("SELECT * FROM alerts WHERE id=?", (aid,)))
        need_office(a["office_id"], True)
        alerts.set_status(c(), aid, status, g.user["username"])
        w.log(f"alert {status} (api)", str(aid), a["office_id"])
        return jsonify(ser(c().one("SELECT * FROM alerts WHERE id=?", (aid,))))

    @route("/alerts/<int:aid>/ack", ["POST"], "Acknowledge an alert", "alerts", write=True)
    def alert_ack(aid):
        return alert_status(aid, "ack")

    @route("/alerts/<int:aid>/close", ["POST"], "Close an alert", "alerts", write=True)
    def alert_close(aid):
        return alert_status(aid, "closed")

    @route("/clips", ["GET"], "Event clips", "clips", query={"camera_id": "integer"})
    def clips_list():
        frag, p = scope_sql("cam.office_id")
        q = "SELECT v.* FROM video_clips v JOIN cameras cam ON cam.id=v.camera_id WHERE " + frag
        if request.args.get("camera_id", type=int):
            q, p = q + " AND v.camera_id=?", p + [request.args.get("camera_id", type=int)]
        return jsonify(items=ser(c().all(q + " ORDER BY v.id DESC LIMIT 100", p)))

    @route("/clips/<int:clip_id>/stream", ["GET"], "Stream a ready clip (HTTP Range supported)", "clips")
    def clips_stream(clip_id):
        import os
        v = get_or_404(c().one("SELECT * FROM video_clips WHERE id=?", (clip_id,)))
        camera(v["camera_id"])
        full = os.path.normpath(os.path.join(config.clips_dir(), v["path"] or "x"))
        if v["status"] != "ready" or not full.startswith(os.path.abspath(config.clips_dir())) or not os.path.isfile(full):
            raise ApiError(404, "not_found", "Clip is not ready.")
        return send_file(full, mimetype="video/mp4", conditional=True, max_age=0)

    @route("/review", ["GET"], "Unconfirmed / unknown faces awaiting review", "review", query={"office_id": "integer"})
    def review_list():
        o = need_office(request.args.get("office_id", type=int) or (g.office["id"] if g.office else 0))
        rows = c().all("SELECT id, ts, cam, status, candidate_id, similarity, crop_path FROM recognitions WHERE resolved=FALSE AND "
                       "status IN ('unknown','review') AND crop_path IS NOT NULL AND (office_id=? OR office_id IS NULL) ORDER BY ts DESC LIMIT 100", (o["id"],))
        return jsonify(items=ser(rows))

    @route("/review/<int:rid>/assign", ["POST"], "Assign a review item to a person (marks attendance)", "review", write=True,
           body_schema={"person_id": "integer", "add_to_gallery": "boolean"})
    def review_assign(rid):
        r = get_or_404(c().one("SELECT * FROM recognitions WHERE id=?", (rid,)))
        oid = r["office_id"] or (g.office["id"] if g.office else 0)
        o = need_office(oid, True)
        d = body()
        p = person(d.get("person_id") or 0)
        attendance.mark_attendance(c(), db.get_settings(c(), oid), db.tz_of(o["timezone"]), oid, p["id"], r["ts"], r["cam"] or "review",
                                   r["similarity"], r["crop_path"], "review", g.user["username"], "assigned from review queue", face_px=r["face_px"])
        if d.get("add_to_gallery") and r["crop_path"] and svc.engine is not None:
            svc.add_photo_from_file(c(), p["id"], r["crop_path"])
        c().execute("UPDATE recognitions SET resolved=TRUE, person_id=? WHERE id=?", (p["id"], rid))
        w.log("review assigned (api)", f"{rid} -> {p['name']}", oid)
        return jsonify(ok=True)

    @route("/review/<int:rid>/dismiss", ["POST"], "Dismiss a review item", "review", write=True)
    def review_dismiss(rid):
        r = get_or_404(c().one("SELECT * FROM recognitions WHERE id=?", (rid,)))
        need_office(r["office_id"] or (g.office["id"] if g.office else 0), True)
        c().execute("UPDATE recognitions SET resolved=TRUE WHERE id=?", (rid,))
        return jsonify(ok=True)

    # ============================================================ users / tokens / audit
    @route("/users", ["GET"], "List users", "users", admin=True)
    def users_list():
        a = {}
        for r in c().rows("SELECT user_id, office_id FROM user_offices"):
            a.setdefault(r[0], []).append(r[1])
        return jsonify(items=[{**ser(u), "offices": a.get(u["id"], [])} for u in c().all("SELECT * FROM users ORDER BY username")])

    @route("/users", ["POST"], "Create a user", "users", admin=True, body_schema={"username": "string", "password": "string (>=8)", "role": "admin|manager|viewer", "offices": "[integer]"})
    def users_create():
        d = body()
        if not d.get("username") or len(d.get("password", "")) < 8 or d.get("role", "viewer") not in auth.ROLES:
            raise ApiError(400, "bad_request", "username, role and a password of >= 8 characters are required.")
        from werkzeug.security import generate_password_hash
        try:
            uid = c().insert("INSERT INTO users(username, full_name, password_hash, role, must_change, created_at) VALUES(?,?,?,?,TRUE,?)",
                             (d["username"], d.get("full_name", ""), generate_password_hash(d["password"]), d.get("role", "viewer"), db.utcnow()))
        except db.IntegrityError:
            raise ApiError(409, "conflict", "username already exists.")
        auth.set_user_offices(c(), uid, d.get("offices", []))
        w.log("user created (api)", d["username"])
        return jsonify(ser(c().one("SELECT * FROM users WHERE id=?", (uid,)))), 201

    @route("/users/<int:uid>", ["PUT"], "Change role / offices / active", "users", admin=True, body_schema={"role": "string", "offices": "[integer]", "active": "boolean"})
    def users_put(uid):
        u, d = get_or_404(c().one("SELECT * FROM users WHERE id=?", (uid,))), body()
        role = d.get("role", u["role"])
        if role not in auth.ROLES or (u["id"] == g.user["id"] and (role != "admin" or d.get("active") is False)):
            raise ApiError(400, "bad_request", "Invalid role, or you tried to demote/disable yourself.")
        c().execute("UPDATE users SET role=?, active=? WHERE id=?", (role, bool(d.get("active", u["active"])), uid))
        if "offices" in d:
            auth.set_user_offices(c(), uid, d["offices"])
        w.log("user edited (api)", u["username"])
        return jsonify(ser(c().one("SELECT * FROM users WHERE id=?", (uid,))))

    @route("/users/<int:uid>", ["DELETE"], "Delete a user", "users", admin=True)
    def users_delete(uid):
        u = get_or_404(c().one("SELECT * FROM users WHERE id=?", (uid,)))
        if u["id"] == g.user["id"]:
            raise ApiError(400, "bad_request", "You cannot delete yourself.")
        c().execute("DELETE FROM users WHERE id=?", (uid,))
        w.log("user deleted (api)", u["username"])
        return "", 204

    @route("/tokens", ["GET"], "Your API tokens (hashes are never returned)", "tokens")
    def tokens_list():
        return jsonify(items=ser(c().all("SELECT id, name, prefix, created_at, last_used_at, expires_at, revoked FROM api_tokens WHERE user_id=? ORDER BY id DESC", (g.user["id"],))))

    @route("/tokens", ["POST"], "Create a token (the secret is shown ONCE)", "tokens", body_schema={"name": "string", "days": "integer (optional expiry)"})
    def tokens_create():
        d = body()
        if not (d.get("name") or "").strip():
            raise ApiError(400, "bad_request", "name is required.")
        tok = auth.create_token(c(), g.user["id"], d["name"].strip()[:60], d.get("days"))
        w.log("api token created (api)", d["name"])
        return jsonify(token=tok, note="Store it now - it cannot be shown again."), 201

    @route("/tokens/<int:tid>", ["DELETE"], "Revoke a token", "tokens")
    def tokens_revoke(tid):
        t = get_or_404(c().one("SELECT * FROM api_tokens WHERE id=?", (tid,)))
        if t["user_id"] != g.user["id"] and g.user["role"] != "admin":
            raise ApiError(403, "forbidden", "Not your token.")
        c().execute("UPDATE api_tokens SET revoked=TRUE WHERE id=?", (tid,))
        return "", 204

    @route("/audit", ["GET"], "Audit log", "audit", admin=True, query={"limit": "integer", "cursor": "integer"})
    def audit_list():
        p, where = [], ""
        if request.args.get("cursor", type=int):
            where, p = "WHERE id < ?", [request.args.get("cursor", type=int)]
        lim = limit_arg()
        return page(c().all(f"SELECT * FROM audit_log {where} ORDER BY id DESC LIMIT ?", p + [lim + 1]), lim)

    # ============================================================ OpenAPI
    def openapi():
        paths = {}
        for r in REGISTRY:
            p = re.sub(r"<(?:int:)?(\w+)>", r"{\1}", r["path"])
            op = {"operationId": r["op"], "summary": r["summary"], "tags": [r["tag"]],
                  "security": [{"bearerAuth": []}, {"sessionCookie": []}],
                  "parameters": [{"name": n, "in": "path", "required": True, "schema": {"type": "integer"}} for n in re.findall(r"<(?:int:)?(\w+)>", r["path"])] +
                                [{"name": n, "in": "query", "required": False, "schema": {"type": "string", "description": d}} for n, d in r["query"].items()],
                  "responses": {"200": {"description": "OK"}, "400": {"$ref": "#/components/responses/Error"},
                                "401": {"$ref": "#/components/responses/Error"}, "403": {"$ref": "#/components/responses/Error"},
                                "404": {"$ref": "#/components/responses/Error"}}}
            if r["method"] in ("post", "put"):
                op["requestBody"] = {"content": {"application/json": {"schema": {"type": "object", "properties": {k: {"description": str(v)} for k, v in (r["body"] or {}).items()}}}}}
            paths.setdefault(p, {})[r["method"]] = op
        return {"openapi": "3.0.3",
                "info": {"title": "Motiongate Office Presence API", "version": "1.0.0",
                         "description": "Offices, cameras, zones, people, trails, unknown people, attendance, KPIs, alerts, clips. "
                                        "Roles: admin (all), manager (write in assigned offices), viewer (read). "
                                        "Internal pipeline endpoints (/api/internal/*) are intentionally not documented."},
                "servers": [{"url": "/api/v1"}], "paths": {p: v for p, v in sorted(paths.items())},
                "components": {"securitySchemes": {"bearerAuth": {"type": "http", "scheme": "bearer"},
                                                   "sessionCookie": {"type": "apiKey", "in": "cookie", "name": "session"}},
                               "responses": {"Error": {"description": "Error", "content": {"application/json": {"schema": {
                                   "type": "object", "properties": {"error": {"type": "object", "properties": {
                                       "code": {"type": "string"}, "message": {"type": "string"}, "details": {}}}}}}}}}}}

    @app.route("/api/v1/openapi.json")
    def openapi_json():
        return jsonify(openapi())

    @app.route("/api/v1/docs")
    def openapi_docs():
        spec = openapi()
        rows = "".join(f"<tr><td><code>{m.upper()}</code></td><td><code>/api/v1{p}</code></td><td>{o['summary']}</td></tr>"
                       for p, v in spec["paths"].items() for m, o in v.items())
        return (f"<!doctype html><meta charset=utf-8><title>API</title><style>body{{font:14px system-ui;margin:2rem}}td{{padding:.3rem .8rem;border-bottom:1px solid #ddd}}</style>"
                f"<h1>Motiongate Office Presence API v1</h1><p>Authorization: <code>Bearer mgt_…</code> · OpenAPI: <a href=openapi.json>openapi.json</a></p><table>{rows}</table>")
