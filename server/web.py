"""Helpers shared by the UI and API blueprints (request-scoped DB connection, auth guards, office scoping)."""
import csv
import io
import secrets
from functools import wraps

from flask import Response, abort, flash, g, jsonify, redirect, request, session, url_for

from . import auth, db


def conn():
    if "db" not in g:
        g.db = db.connect()
    return g.db


def csrf_token():
    if "csrf" not in session:
        session["csrf"] = secrets.token_urlsafe(24)
    return session["csrf"]


def log(action, detail="", office_id=None):
    db.audit(conn(), g.user["username"] if g.get("user") else "system", action, detail,
             office_id if office_id is not None else (g.office["id"] if g.get("office") else None))


def login_required(fn):
    @wraps(fn)
    def wrap(*a, **k):
        if not g.user:
            return redirect(url_for("login", next=request.full_path.rstrip("?")))
        return fn(*a, **k)
    return wrap


def manager_required(fn):
    """admin or manager (office checks are done with office_or_404(write=True))."""
    @wraps(fn)
    def wrap(*a, **k):
        if not g.user:
            return redirect(url_for("login", next=request.full_path.rstrip("?")))
        if not auth.can_write(g.user):
            abort(403)
        return fn(*a, **k)
    return wrap


def admin_required(fn):
    @wraps(fn)
    def wrap(*a, **k):
        if not g.user:
            return redirect(url_for("login", next=request.full_path.rstrip("?")))
        if g.user["role"] != "admin":
            abort(403)
        return fn(*a, **k)
    return wrap


def allowed_ids():
    """None = every office."""
    if "allowed" not in g:
        g.allowed = auth.office_ids(conn(), g.user) if g.user else set()
    return g.allowed


def office_visible(office_id):
    a = allowed_ids()
    return a is None or office_id in a


def office_or_404(office_id, write=False):
    """Invisible office -> 404 (never reveal that it exists); visible but read-only role -> 403."""
    o = conn().one("SELECT * FROM offices WHERE id=?", (office_id,)) if office_id else None
    if o is None or not office_visible(o["id"]):
        abort(404)
    if write and not auth.can_write(g.user):
        abort(403)
    return o


def camera_or_404(cam_id, write=False):
    c = conn().one("SELECT * FROM cameras WHERE id=?", (cam_id,)) or abort(404)
    office_or_404(c["office_id"], write)
    return c


def person_visible(p):
    """A person is visible if their home office is visible, they have no home office, or they were seen in a visible office."""
    a = allowed_ids()
    if a is None or p["office_id"] is None or p["office_id"] in a:
        return True
    ph = ",".join("?" * len(a)) or "NULL"
    return bool(conn().scalar(f"SELECT 1 FROM attendance WHERE person_id=? AND office_id IN ({ph}) LIMIT 1", [p["id"], *a]))


def person_or_404(pid):
    p = conn().one("SELECT * FROM people WHERE id=?", (pid,)) or abort(404)
    if not person_visible(p):
        abort(404)
    return p


def csv_response(name, header, rows):
    buf = io.StringIO()
    w = csv.writer(buf)
    w.writerow(header)
    w.writerows(rows)
    return Response("\ufeff" + buf.getvalue(), mimetype="text/csv",
                    headers={"Content-Disposition": f"attachment; filename={name}"})


def page_args(total, per=25):
    page = max(1, request.args.get("page", 1, type=int))
    pages = max(1, (total + per - 1) // per)
    page = min(page, pages)
    return page, pages, (page - 1) * per, per


def flash_errors(errs):
    for e in errs:
        flash(e, "error")


def api_error(status, code, message, details=None):
    r = jsonify(error={"code": code, "message": message, "details": details})
    r.status_code = status
    return r
