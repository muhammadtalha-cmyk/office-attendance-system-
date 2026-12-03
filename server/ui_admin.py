"""Administration UI: office settings, offices, users (+ office assignment), API tokens, audit log."""
from zoneinfo import ZoneInfo

from flask import abort, flash, g, redirect, render_template, request, url_for
from werkzeug.security import generate_password_hash

from . import auth, db
from . import web as w


def valid_tz(name):
    try:
        ZoneInfo(name)
        return True
    except Exception:
        return False


def check_settings(chk):
    """Cross-field validation of a complete office-settings dict -> list of error strings (shared by the UI and the API)."""
    errs = []
    if not (0.0 < chk["threshold"] <= chk["strong_sim"] <= 1.0):
        errs.append("Thresholds must satisfy 0 < match <= strong match <= 1.")
    if chk["margin"] < 0 or chk["min_face"] < 1 or chk["confirm_hits"] < 1:
        errs.append("Margin >= 0, minimum face >= 1 and sightings needed >= 1.")
    if not (0.0 < chk["unknown_threshold"] <= 1.0):
        errs.append("Unknown-person similarity must be between 0 and 1.")
    for k in ("work_start", "work_end"):
        try:
            hh, mm = str(chk[k]).split(":")
            assert 0 <= int(hh) < 24 and 0 <= int(mm) < 60
        except Exception:
            errs.append(f"{k} must be HH:MM.")
    return errs


def register(app):
    # ============================================================ settings
    @app.route("/settings", methods=["GET", "POST"])
    @w.login_required
    def settings():
        if not g.office:
            abort(403)
        c, oid = w.conn(), g.office["id"]
        if request.method == "POST":
            if not auth.can_write(g.user):
                abort(403)
            w.office_or_404(oid, write=True)
            vals, errs = {}, []
            for k, (default, typ, label, _h) in db.SETTING_DEFS.items():
                raw = request.form.get(k, "").strip()
                if raw == "" and typ is not str:
                    continue
                try:
                    vals[k] = typ(raw)
                except ValueError:
                    errs.append(f"{label}: invalid value.")
            if not errs:
                errs += check_settings({**g.cfg, **vals})
            if errs:
                w.flash_errors(errs)
            else:
                db.save_settings(c, oid, vals)
                if g.user["role"] == "admin":
                    gl = {k: request.form[k] for k in db.GLOBAL_DEFS if request.form.get(k, "").strip()}
                    db.save_global(c, gl)
                w.log("settings saved", ", ".join(f"{k}={v}" for k, v in vals.items() if g.cfg.get(k) != v), oid)
                flash("Settings saved.", "ok")
                return redirect(url_for("settings"))
        return render_template("settings.html", defs=db.SETTING_DEFS, gdefs=db.GLOBAL_DEFS, gvals=db.get_global(c),
                               vals=db.get_settings(c, oid, fresh=True))

    # ============================================================ offices
    @app.route("/offices", methods=["GET", "POST"])
    @w.admin_required
    def offices():
        c = w.conn()
        if request.method == "POST":
            code, name, tz = (request.form.get(k, "").strip() for k in ("code", "name", "timezone"))
            if not code.replace("-", "").replace("_", "").isalnum() or not name:
                flash("Code (letters/digits) and name are required.", "error")
            elif not valid_tz(tz):
                flash("Unknown time zone - use an IANA name like Asia/Karachi.", "error")
            else:
                try:
                    c.insert("INSERT INTO offices(code, name, timezone, address, created_at) VALUES(?,?,?,?,?)",
                             (code.lower(), name, tz, request.form.get("address", "").strip(), db.utcnow()))
                    w.log("office added", code)
                    flash("Office added.", "ok")
                except db.IntegrityError:
                    flash("An office with that code already exists.", "error")
            return redirect(url_for("offices"))
        return render_template("offices.html", rows=c.all(
            "SELECT o.*, (SELECT COUNT(*) FROM cameras WHERE office_id=o.id) AS n_cams FROM offices o ORDER BY o.name"))

    @app.route("/offices/<int:oid>/edit", methods=["POST"])
    @w.admin_required
    def office_edit(oid):
        o = w.office_or_404(oid)
        tz = request.form.get("timezone", "").strip()
        if not valid_tz(tz) or not request.form.get("name", "").strip():
            flash("Name and a valid IANA time zone are required.", "error")
        else:
            w.conn().execute("UPDATE offices SET name=?, timezone=?, address=?, active=? WHERE id=?",
                             (request.form["name"].strip(), tz, request.form.get("address", "").strip(), bool(request.form.get("active")), oid))
            app.service.invalidate_cameras()
            w.log("office edited", o["code"], oid)
            flash("Office updated.", "ok")
        return redirect(url_for("offices"))

    # ============================================================ users
    @app.route("/users", methods=["GET", "POST"])
    @w.admin_required
    def users():
        c = w.conn()
        if request.method == "POST":
            un, pw, role = request.form.get("username", "").strip(), request.form.get("password", ""), request.form.get("role", "viewer")
            if not un or len(pw) < 8 or role not in auth.ROLES:
                flash("Username, a role and a password of at least 8 characters are required.", "error")
            else:
                try:
                    uid = c.insert("INSERT INTO users(username, full_name, password_hash, role, must_change, created_at) VALUES(?,?,?,?,TRUE,?)",
                                   (un, request.form.get("full_name", "").strip(), generate_password_hash(pw), role, db.utcnow()))
                    auth.set_user_offices(c, uid, request.form.getlist("offices"))
                    w.log("user created", f"{un} ({role})")
                    flash(f"User {un} created - they must change the password at first login.", "ok")
                except db.IntegrityError:
                    flash("That username already exists.", "error")
            return redirect(url_for("users"))
        rows = c.all("SELECT * FROM users ORDER BY username")
        assigned = {}
        for r in c.rows("SELECT user_id, office_id FROM user_offices"):
            assigned.setdefault(r[0], set()).add(r[1])
        return render_template("users.html", rows=rows, assigned=assigned, all_offices=c.all("SELECT * FROM offices ORDER BY name"), roles=auth.ROLES)

    def _user(uid):
        return w.conn().one("SELECT * FROM users WHERE id=?", (uid,)) or abort(404)

    @app.route("/users/<int:uid>/edit", methods=["POST"])
    @w.admin_required
    def user_edit(uid):
        u = _user(uid)
        role = request.form.get("role", u["role"])
        if role not in auth.ROLES:
            abort(400)
        if u["id"] == g.user["id"] and role != "admin":
            flash("You cannot remove your own admin role.", "error")
        else:
            w.conn().execute("UPDATE users SET role=?, full_name=? WHERE id=?", (role, request.form.get("full_name", u["full_name"]).strip(), uid))
            auth.set_user_offices(w.conn(), uid, request.form.getlist("offices"))
            w.log("user edited", f"{u['username']} role={role}")
            flash("User updated.", "ok")
        return redirect(url_for("users"))

    @app.route("/users/<int:uid>/reset", methods=["POST"])
    @w.admin_required
    def user_reset(uid):
        u, pw = _user(uid), request.form.get("password", "")
        if len(pw) < 8:
            flash("Password must be at least 8 characters.", "error")
        else:
            w.conn().execute("UPDATE users SET password_hash=?, must_change=TRUE WHERE id=?", (generate_password_hash(pw), uid))
            w.log("password reset", u["username"])
            flash(f"Password for {u['username']} reset.", "ok")
        return redirect(url_for("users"))

    @app.route("/users/<int:uid>/toggle", methods=["POST"])
    @w.admin_required
    def user_toggle(uid):
        u = _user(uid)
        if u["id"] == g.user["id"]:
            flash("You cannot disable your own account.", "error")
        else:
            w.conn().execute("UPDATE users SET active=? WHERE id=?", (not u["active"], uid))
            w.log("user " + ("disabled" if u["active"] else "enabled"), u["username"])
        return redirect(url_for("users"))

    @app.route("/users/<int:uid>/delete", methods=["POST"])
    @w.admin_required
    def user_delete(uid):
        u = _user(uid)
        if u["id"] == g.user["id"]:
            flash("You cannot delete your own account.", "error")
        else:
            w.conn().execute("DELETE FROM users WHERE id=?", (uid,))
            w.log("user deleted", u["username"])
            flash(f"User {u['username']} deleted.", "ok")
        return redirect(url_for("users"))

    # ============================================================ API tokens (own tokens; admin may revoke any)
    @app.route("/tokens", methods=["GET", "POST"])
    @w.login_required
    def tokens():
        c = w.conn()
        new = None
        if request.method == "POST":
            name = request.form.get("name", "").strip()[:60]
            if not name:
                flash("Give the token a name.", "error")
            else:
                days = request.form.get("days", type=int) or None
                new = auth.create_token(c, g.user["id"], name, days)
                w.log("api token created", name)
        where = "" if g.user["role"] == "admin" else "WHERE t.user_id=?"
        rows = c.all("SELECT t.*, u.username FROM api_tokens t JOIN users u ON u.id=t.user_id " + where + " ORDER BY t.id DESC",
                     () if g.user["role"] == "admin" else (g.user["id"],))
        return render_template("tokens.html", rows=rows, new=new)

    @app.route("/tokens/<int:tid>/revoke", methods=["POST"])
    @w.login_required
    def token_revoke(tid):
        t = w.conn().one("SELECT * FROM api_tokens WHERE id=?", (tid,)) or abort(404)
        if t["user_id"] != g.user["id"] and g.user["role"] != "admin":
            abort(403)
        w.conn().execute("UPDATE api_tokens SET revoked=TRUE WHERE id=?", (tid,))
        w.log("api token revoked", t["name"])
        flash("Token revoked.", "ok")
        return redirect(url_for("tokens"))

    # ============================================================ audit
    @app.route("/audit")
    @w.admin_required
    def audit():
        c = w.conn()
        total = c.scalar("SELECT COUNT(*) FROM audit_log")
        page, pages, off, per = w.page_args(total, 50)
        return render_template("audit.html", rows=c.all("SELECT * FROM audit_log ORDER BY id DESC LIMIT ? OFFSET ?", (per, off)),
                               page=page, pages=pages)
