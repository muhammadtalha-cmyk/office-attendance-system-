"""Attendance + presence server: web UI, REST API (/api/v1) and the internal API used by the Go pipeline.

    python -m server.app --port 8000
"""
import argparse
import os
import secrets
import threading
import time
from datetime import date, datetime, timedelta

from flask import (Flask, abort, flash, g, jsonify, redirect, render_template, request, send_from_directory,
                   session, url_for)
from werkzeug.security import check_password_hash, generate_password_hash

from . import auth, config, db, reports
from . import web as w
from .service import AttendanceService, cleanup_old_snapshots

INTERNAL_PREFIXES = ("/recognize", "/api/internal/")
_fails = {}            # ip -> (count, locked_until)
_fails_lock = threading.Lock()
MEDIA_PREFIXES = ("people/", "students/", "shots/")


api_error = w.api_error


def create_app(engine=None):
    app = Flask(__name__)
    db.init_db()
    app.secret_key = config.flask_secret()
    app.config.update(SESSION_COOKIE_HTTPONLY=True, SESSION_COOKIE_SAMESITE="Lax",
                      MAX_CONTENT_LENGTH=60 * 1024 * 1024, PERMANENT_SESSION_LIFETIME=timedelta(hours=12))
    app.service = AttendanceService(engine)
    app.engine_ready = engine is not None

    @app.teardown_appcontext
    def _close(_exc):
        c = g.pop("db", None)
        if c is not None:
            c.close()

    # ============================================================ request guard
    from . import internal

    @app.before_request
    def _guard():
        g.user, g.office, g.via_token, g.offices = None, None, False, []
        p = request.path
        if p.startswith(INTERNAL_PREFIXES):
            return internal.guard()
        ah = request.headers.get("Authorization", "")
        if ah.startswith("Bearer "):
            u = auth.user_from_token(w.conn(), ah[7:].strip())
            if u is None:
                return api_error(401, "unauthorized", "Invalid, expired or revoked token.")
            g.user, g.via_token = u, True
        elif session.get("uid"):
            u = w.conn().one("SELECT * FROM users WHERE id=? AND active=TRUE", (session["uid"],))
            if u is None:
                session.clear()
            else:
                g.user = u
        # CSRF protects cookie sessions. Anonymous /api calls skip it so they get a proper 401 instead of a 400.
        if (request.method in ("POST", "PUT", "PATCH", "DELETE") and not g.via_token
                and (g.user or not p.startswith("/api/"))):
            sent = request.form.get("_csrf") or request.headers.get("X-CSRF-Token")
            if not sent or not secrets.compare_digest(sent, session.get("csrf", "")):
                abort(400, "Security token missing or expired - reload the page and try again.")
        if g.user:
            _select_office()
            if (g.user["must_change"] and not g.via_token and
                    request.endpoint not in ("password", "logout", "static", "health")):
                return redirect(url_for("password"))

    def _select_office():
        allowed = w.allowed_ids()
        rows = [o for o in w.conn().all("SELECT * FROM offices WHERE active=TRUE ORDER BY name")
                if allowed is None or o["id"] in allowed]
        g.offices = rows
        asked = request.args.get("office", type=int)
        want = asked or session.get("office_id")
        o = next((o for o in rows if o["id"] == want), rows[0] if rows else None)
        if o and asked and not g.via_token:
            session["office_id"] = o["id"]
        g.office = o
        g.tz = db.tz_of(o["timezone"]) if o else db.UTC
        g.cfg = db.get_settings(w.conn(), o["id"]) if o else {}

    @app.after_request
    def _headers(resp):
        resp.headers.setdefault("X-Content-Type-Options", "nosniff")
        resp.headers.setdefault("X-Frame-Options", "SAMEORIGIN")
        if request.endpoint not in ("static", "media"):
            resp.headers["Cache-Control"] = "no-store"
        return resp

    @app.context_processor
    def _ctx():
        d = {"csrf_token": w.csrf_token, "user": g.get("user"), "office": g.get("office"), "offices": g.get("offices", []),
             "cfg": {**db.get_global(w.conn()), **g.get("cfg", {})}, "review_count": 0, "alert_count": 0,
             "can_write": bool(g.get("user")) and auth.can_write(g.user), "is_admin": bool(g.get("user")) and g.user["role"] == "admin",
             "today": reports.today_in(g.get("tz", db.UTC)).strftime(reports.DAY_FMT)}
        if g.get("user") and g.get("office"):
            c, oid = w.conn(), g.office["id"]
            d["review_count"] = c.scalar(
                "SELECT COUNT(*) FROM recognitions WHERE resolved=FALSE AND status IN ('unknown','review') AND crop_path IS NOT NULL "
                "AND ts >= ? AND (office_id=? OR office_id IS NULL)", (db.utcnow() - timedelta(days=3), oid))
            d["alert_count"] = c.scalar("SELECT COUNT(*) FROM alerts WHERE office_id=? AND status='open'", (oid,))
        return d

    @app.template_filter("hhmm")
    def _hhmm(v):
        return reports.hhmm(v, g.get("tz", db.UTC)) if v else ""

    @app.template_filter("dt")
    def _dt(v, fmt="%Y-%m-%d %H:%M"):
        return v.astimezone(g.get("tz", db.UTC)).strftime(fmt) if v else ""

    @app.template_filter("dayfrac")
    def _dayfrac(v):
        lt = v.astimezone(g.get("tz", db.UTC))
        return round((lt.hour * 3600 + lt.minute * 60 + lt.second) / 864.0, 2)

    @app.template_filter("pct")
    def _pct(v):
        return "-" if v is None else f"{v:.0f}%"

    @app.template_filter("ago")
    def _ago(v):
        if not v:
            return "never"
        s = int((db.utcnow() - db.as_dt(v)).total_seconds())
        return "just now" if s < 10 else f"{s}s ago" if s < 90 else f"{s // 60} min ago" if s < 5400 else \
            f"{s // 3600} h ago" if s < 172800 else f"{s // 86400} d ago"

    app.jinja_env.globals["media"] = lambda p: url_for("media", rel=p) if p else ""

    @app.errorhandler(400)
    @app.errorhandler(401)
    @app.errorhandler(403)
    @app.errorhandler(404)
    @app.errorhandler(429)
    def _err(e):
        msg = getattr(e, "description", "")
        if request.path.startswith("/api/"):
            return api_error(e.code, {400: "bad_request", 401: "unauthorized", 403: "forbidden", 404: "not_found",
                                      429: "rate_limited"}.get(e.code, "error"), msg)
        return render_template("error.html", code=e.code, msg=msg), e.code

    # ============================================================ auth
    @app.route("/login", methods=["GET", "POST"])
    def login():
        if g.user:
            return redirect(url_for("dashboard"))
        w.csrf_token()
        if request.method == "POST":
            ip = request.remote_addr
            with _fails_lock:
                cnt, until = _fails.get(ip, (0, 0))
            if until > time.time():
                flash(f"Too many failed attempts. Try again in {int(until - time.time()) // 60 + 1} minute(s).", "error")
                return render_template("login.html"), 429
            u = w.conn().one("SELECT * FROM users WHERE username=? AND active=TRUE", (request.form.get("username", "").strip(),))
            if u and check_password_hash(u["password_hash"], request.form.get("password", "")):
                with _fails_lock:
                    _fails.pop(ip, None)
                session.clear()
                session.permanent = True
                session["uid"] = u["id"]
                w.csrf_token()
                w.conn().execute("UPDATE users SET last_login=? WHERE id=?", (db.utcnow(), u["id"]))
                db.audit(w.conn(), u["username"], "login")
                nxt = request.args.get("next", "")
                return redirect(nxt if nxt.startswith("/") and not nxt.startswith("//") else url_for("dashboard"))
            with _fails_lock:
                cnt += 1
                _fails[ip] = (cnt, time.time() + 300 if cnt >= 5 else 0)
            time.sleep(0.6)
            flash("Wrong username or password.", "error")
        return render_template("login.html")

    @app.route("/logout", methods=["POST"])
    def logout():
        session.clear()
        return redirect(url_for("login"))

    @app.route("/account/password", methods=["GET", "POST"])
    @w.login_required
    def password():
        if request.method == "POST":
            cur, new, new2 = (request.form.get(k, "") for k in ("current", "new", "confirm"))
            if not check_password_hash(g.user["password_hash"], cur):
                flash("Current password is wrong.", "error")
            elif len(new) < 8:
                flash("New password must be at least 8 characters.", "error")
            elif new != new2:
                flash("The two new passwords do not match.", "error")
            elif new == "admin123":
                flash("Choose a password other than the default.", "error")
            else:
                w.conn().execute("UPDATE users SET password_hash=?, must_change=FALSE WHERE id=?",
                                 (generate_password_hash(new), g.user["id"]))
                w.log("password changed")
                flash("Password updated.", "ok")
                return redirect(url_for("dashboard"))
        return render_template("password.html")

    @app.route("/health")
    def health():
        try:
            n = w.conn().scalar("SELECT COUNT(*) FROM people WHERE active=TRUE")
        except Exception as e:                                   # database down -> 503, never crash
            return jsonify(ok=False, error="database unavailable", detail=str(e)[:120]), 503
        return jsonify(ok=True, engine=app.engine_ready, people=n, backend=w.conn().backend)

    # ============================================================ dashboard + live
    @app.route("/")
    @w.login_required
    def dashboard():
        if not g.office:
            return render_template("error.html", code=403, msg="No office is assigned to your account yet."), 403
        c, day = w.conn(), reports.today_in(g.tz)
        tr = reports.trend(c, g.office["id"], day, 7)
        from . import kpis
        return render_template("dashboard.html", counts=reports.day_counts(c, g.office["id"], day), trend=tr,
                               peak=max([t["count"] for t in tr] + [1]), now_kpis=kpis.now_summary(c, g.office, g.cfg))

    @app.route("/api/live")
    @w.login_required
    def api_live():
        if not g.office:
            return jsonify(error="no office"), 403
        c, oid = w.conn(), g.office["id"]
        day = reports.today_in(g.tz)
        counts = reports.day_counts(c, oid, day)
        rows = c.all(
            "SELECT a.id, a.status, a.first_in, a.similarity, a.method, a.snapshot, s.id pid, s.name, s.employee_code,"
            " s.department, " + reports.REF_PHOTO + " AS ref_photo FROM attendance a JOIN people s ON s.id=a.person_id "
            "WHERE a.office_id=? AND a.day=? AND a.status IN ('present','late') ORDER BY a.first_in DESC LIMIT 12", (oid, day))
        unknown = c.scalar("SELECT COUNT(*) FROM recognitions WHERE resolved=FALSE AND status IN ('unknown','review') "
                           "AND crop_path IS NOT NULL AND ts >= ? AND (office_id=? OR office_id IS NULL)",
                           (datetime.combine(day, datetime.min.time(), tzinfo=g.tz), oid))
        now = time.time()
        cams = {k: round(now - v, 1) for k, v in app.service.heartbeat.items()}
        online = any(v < 15 for v in cams.values())
        return jsonify(counts=counts, unknown=unknown, pipeline={"online": online, "cams": cams},
                       recent=[{"id": r["id"], "sid": r["pid"], "name": r["name"], "roll": r["employee_code"] or "",
                                "dept": r["department"] or "", "time": reports.hhmm(r["first_in"], g.tz), "status": r["status"],
                                "method": r["method"], "sim": r["similarity"],
                                "ref": url_for("media", rel=r["ref_photo"]) if r["ref_photo"] else "",
                                "snap": url_for("media", rel=r["snapshot"]) if r["snapshot"] else ""} for r in rows])

    @app.route("/media/<path:rel>")
    @w.login_required
    def media(rel):
        if not rel.startswith(MEDIA_PREFIXES):
            abort(404)
        resp = send_from_directory(config.data_dir(), rel, max_age=3600)
        resp.headers["Cache-Control"] = "private, max-age=3600"
        return resp

    @app.route("/live")
    @w.login_required
    def live():
        return render_template("live.html", gate_port=request.args.get("port", 8080, type=int))

    # ============================================================ feature modules
    from . import api_v1, ui_admin, ui_attendance, ui_ops, ui_people
    from . import attendance_ui
    attendance_ui.register(app)
    internal.register(app)
    ui_people.register(app)
    ui_attendance.register(app)
    ui_ops.register(app)
    ui_admin.register(app)
    api_v1.register(app)

    wire_hooks(app.service)
    return app


def wire_hooks(service):
    """Attach the production post-decision hooks (trail + unknown clustering). They run AFTER a recognition decision is made
    and can never change it; errors inside them are swallowed. Tests/benchmarks call this too, so they cover the real path."""
    from . import sightings, unknowns
    service.on_match = sightings.on_match
    service.on_unknown = unknowns.on_unknown
    return service


# ====================================================================== entry point
def main():
    ap = argparse.ArgumentParser(description="Attendance + presence server with face recognition")
    ap.add_argument("--host", default="127.0.0.1", help="use 0.0.0.0 to open the dashboard to your LAN")
    ap.add_argument("--port", type=int, default=8000)
    ap.add_argument("--model", default="buffalo_l", help="InsightFace model pack")
    args = ap.parse_args()

    print(f"Database: {config.database_url().split('@')[-1] if '@' in config.database_url() else config.database_url()}  "
          f"(profile: {config.profile()})", flush=True)
    print("Loading face model (first run downloads ~280 MB to ~/.insightface) ...", flush=True)
    from .engine import InsightEngine
    app = create_app(InsightEngine(args.model))
    c = db.connect()
    n = cleanup_old_snapshots(c, db.get_global(c)["retention_days"])
    admin_default = c.one("SELECT 1 FROM users WHERE username='admin' AND must_change=TRUE")
    c.close()
    if n:
        print(f"Cleaned {n} old unmatched snapshots.")
    from . import maintenance
    maintenance.start(app)
    print(f"\n  Dashboard:  http://{'localhost' if args.host in ('127.0.0.1', '0.0.0.0') else args.host}:{args.port}")
    if admin_default:
        print("  First login: username 'admin'  password 'admin123'  (you will be asked to change it)")
    print(flush=True)
    try:
        from waitress import serve
        serve(app, host=args.host, port=args.port, threads=8)
    except ImportError:
        app.run(host=args.host, port=args.port, threaded=True)


if __name__ == "__main__":
    main()
