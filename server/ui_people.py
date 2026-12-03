"""People UI: list / enrol / detail+trail / edit / photos / deactivate / delete, and the unknown-people pages."""
from datetime import datetime, time as dtime, timedelta

from flask import abort, flash, g, redirect, render_template, request, url_for

from . import auth, db, reports, sightings, unknowns
from . import web as w


def register(app):
    svc = lambda: app.service

    def fields(form):
        return {"employee_code": form.get("employee_code", "").strip()[:40] or None, "name": form.get("name", "").strip()[:120],
                "department": form.get("department", "").strip()[:80], "email": form.get("email", "").strip()[:120],
                "phone": form.get("phone", "").strip()[:40], "kind": form.get("kind", "employee")}

    def write_ok(p):
        if p["office_id"] is None:
            if g.user["role"] != "admin":
                abort(403)
        else:
            w.office_or_404(p["office_id"], write=True)

    @app.route("/people")
    @w.login_required
    def people():
        c, oid = w.conn(), g.office["id"]
        f = {k: (request.values.get(k) or "").strip() for k in ("q", "department", "kind")}
        f["status"] = request.args.get("status", "active")
        wh, p = reports.person_where({**f, "all": f["status"] != "active"}, oid)
        if f["status"] == "inactive":
            wh += " AND s.active=FALSE"
        total = c.scalar(f"SELECT COUNT(*) FROM people s WHERE {wh}", p)
        page, pages, off, per = w.page_args(total)
        rows = c.all(f"SELECT s.*, {reports.REF_PHOTO} AS ref_photo, (SELECT COUNT(*) FROM person_photos WHERE person_id=s.id) AS n_photos,"
                     f" (SELECT status FROM attendance WHERE person_id=s.id AND office_id=? AND day=?) AS today "
                     f"FROM people s WHERE {wh} ORDER BY s.name LIMIT ? OFFSET ?",
                     [oid, reports.today_in(g.tz)] + p + [per, off])
        return render_template("people.html", rows=rows, f=f, total=total, page=page, pages=pages, deps=reports.departments(c, oid))

    @app.route("/people/add", methods=["GET", "POST"])
    @w.manager_required
    def person_add():
        c = w.conn()
        oid = request.form.get("office_id", g.office["id"], type=int)
        w.office_or_404(oid, write=True)
        if request.method == "POST":
            d = fields(request.form)
            blobs = [(f.filename, f.read()) for f in request.files.getlist("photos") if f and f.filename]
            errors = []
            if not d["name"]:
                errors.append("Name is required.")
            if d["kind"] not in ("employee", "visitor"):
                errors.append("Kind must be employee or visitor.")
            if not blobs:
                errors.append("Add at least one clear face photo.")
            if d["employee_code"] and c.one("SELECT 1 FROM people WHERE employee_code=?", (d["employee_code"],)):
                errors.append(f"Employee code {d['employee_code']} already exists.")
            if not errors and svc().engine is None:
                errors.append("Face engine is not loaded.")
            if not errors:
                try:
                    pid = c.insert("INSERT INTO people(office_id, kind, employee_code, name, department, email, phone, created_at)"
                                   " VALUES(?,?,?,?,?,?,?,?)", (oid, d["kind"], d["employee_code"], d["name"], d["department"],
                                                                d["email"], d["phone"], db.utcnow()))
                except db.IntegrityError:
                    errors.append("That employee code already exists.")
            if not errors:
                results = svc().add_photos(c, pid, blobs, force=bool(request.form.get("force")),
                                           cfg=db.get_settings(c, oid))
                ok = [r for r in results if r[1]]
                if not ok:
                    c.execute("DELETE FROM people WHERE id=?", (pid,))
                    errors += [f"{n}: {m}" for n, _, m in results]
                else:
                    for n, good, m in results:
                        if not good:
                            flash(f"Photo {n} skipped: {m}", "warn")
                    w.log("person added", f"{d['employee_code'] or '-'} {d['name']} ({len(ok)} photo(s))", oid)
                    flash(f"{d['name']} enrolled with {len(ok)} photo(s).", "ok")
                    return redirect(url_for("person_detail", pid=pid))
            w.flash_errors(errors)
            return render_template("person_form.html", s=d, mode="add", deps=reports.departments(c, oid))
        return render_template("person_form.html", s={}, mode="add", deps=reports.departments(c, oid))

    @app.route("/people/<int:pid>")
    @w.login_required
    def person_detail(pid):
        c = w.conn()
        p = w.person_or_404(pid)
        if p["kind"] == "unknown":
            return redirect(url_for("unknowns"))
        day = request.args.get("day")
        d = reports.parse_day(day, reports.today_in(g.tz))
        t0 = datetime.combine(d, dtime.min, tzinfo=g.tz)
        allowed = w.allowed_ids()
        tr = sightings.trail(c, pid, t0, t0 + timedelta(days=1), 500, allowed)
        return render_template("person.html", s=p, photos=c.all("SELECT * FROM person_photos WHERE person_id=? ORDER BY id", (pid,)),
                               hist=reports.person_history(c, pid), stats=reports.person_stats(c, pid, g.office["id"], g.cfg, g.tz),
                               last=sightings.last_seen(c, pid), trail=tr, trail_day=d,
                               prev=(d - timedelta(days=1)).strftime(reports.DAY_FMT), nxt=(d + timedelta(days=1)).strftime(reports.DAY_FMT),
                               home=c.one("SELECT name FROM offices WHERE id=?", (p["office_id"],)) if p["office_id"] else None)

    @app.route("/people/<int:pid>/edit", methods=["GET", "POST"])
    @w.manager_required
    def person_edit(pid):
        c = w.conn()
        p = w.person_or_404(pid)
        write_ok(p)
        if request.method == "POST":
            d = fields(request.form)
            if not d["name"]:
                flash("Name is required.", "error")
            elif d["kind"] not in ("employee", "visitor"):
                flash("Kind must be employee or visitor.", "error")
            else:
                try:
                    c.execute("UPDATE people SET employee_code=?, name=?, department=?, email=?, phone=?, kind=? WHERE id=?",
                              (d["employee_code"], d["name"], d["department"], d["email"], d["phone"], d["kind"], pid))
                    w.log("person edited", f"{d['employee_code'] or '-'} {d['name']}")
                    flash("Person updated.", "ok")
                    return redirect(url_for("person_detail", pid=pid))
                except db.IntegrityError:
                    flash(f"Employee code {d['employee_code']} belongs to another person.", "error")
            p = {**dict(p), **d}
        return render_template("person_form.html", s=p, mode="edit", pid=pid, deps=reports.departments(c, g.office["id"]))

    @app.route("/people/<int:pid>/photos", methods=["POST"])
    @w.manager_required
    def person_photos_add(pid):
        p = w.person_or_404(pid)
        write_ok(p)
        blobs = [(f.filename, f.read()) for f in request.files.getlist("photos") if f and f.filename]
        if not blobs:
            flash("Choose at least one photo.", "error")
        elif svc().engine is None:
            flash("Face engine is not loaded.", "error")
        else:
            for n, good, m in svc().add_photos(w.conn(), pid, blobs, force=bool(request.form.get("force"))):
                flash(f"{n}: {m}", "ok" if good else "error")
            w.log("photos added", f"person {pid}")
        return redirect(url_for("person_detail", pid=pid))

    @app.route("/people/<int:pid>/photos/<int:ph>/delete", methods=["POST"])
    @w.manager_required
    def person_photo_delete(pid, ph):
        c = w.conn()
        write_ok(w.person_or_404(pid))
        r = c.one("SELECT * FROM person_photos WHERE id=? AND person_id=?", (ph, pid)) or abort(404)
        c.execute("DELETE FROM person_photos WHERE id=?", (ph,))
        svc().delete_files([r["path"]])
        db.bump_emb_version(c)
        w.log("photo removed", f"person {pid}")
        flash("Photo removed.", "ok")
        return redirect(url_for("person_detail", pid=pid))

    @app.route("/people/<int:pid>/toggle", methods=["POST"])
    @w.manager_required
    def person_toggle(pid):
        c = w.conn()
        p = w.person_or_404(pid)
        write_ok(p)
        c.execute("UPDATE people SET active=? WHERE id=?", (not p["active"], pid))
        db.bump_emb_version(c)
        w.log("person " + ("deactivated" if p["active"] else "activated"), p["employee_code"] or p["name"])
        flash("Person deactivated - no longer recognised or counted absent." if p["active"] else "Person re-activated.", "ok")
        return redirect(url_for("person_detail", pid=pid))

    @app.route("/people/<int:pid>/delete", methods=["POST"])
    @w.manager_required
    def person_delete(pid):
        c = w.conn()
        p = w.person_or_404(pid)
        write_ok(p)
        paths = [r[0] for r in c.rows("SELECT path FROM person_photos WHERE person_id=?", (pid,))]
        c.execute("DELETE FROM people WHERE id=?", (pid,))
        svc().delete_files(paths)
        db.bump_emb_version(c)
        w.log("person deleted", f"{p['employee_code'] or '-'} {p['name']}")
        flash(f"{p['name']} and all their records were deleted.", "ok")
        return redirect(url_for("people"))

    # ============================================================ unknown people
    @app.route("/unknowns", endpoint="unknowns")
    @w.login_required
    def unknowns_page():
        c = w.conn()
        rows = unknowns.list_unknowns(c, w.allowed_ids())
        return render_template("unknowns.html", rows=rows, people_list=c.all(
            "SELECT id, name, employee_code FROM people WHERE active=TRUE AND kind IN ('employee','visitor') ORDER BY name"))

    def _unknown_or_404(pid):
        p = w.person_or_404(pid)
        if p["kind"] != "unknown":
            abort(404)
        if p["office_id"] is not None:
            w.office_or_404(p["office_id"], write=True)
        return p

    @app.route("/unknowns/<int:pid>/promote", methods=["POST"])
    @w.manager_required
    def unknown_promote(pid):
        _unknown_or_404(pid)
        target = request.form.get("target_person_id", type=int)
        try:
            tid = unknowns.promote(w.conn(), pid, name=request.form.get("name"), employee_code=request.form.get("employee_code"),
                                   kind=request.form.get("kind", "employee"), department=request.form.get("department", ""),
                                   target_person_id=target)
        except ValueError as e:
            flash(str(e), "error")
            return redirect(url_for("unknowns"))
        w.log("unknown promoted", f"unknown {pid} -> person {tid}")
        flash("Promoted. Its face photos were added to the gallery, so recognition improves.", "ok")
        return redirect(url_for("person_detail", pid=tid))

    @app.route("/unknowns/<int:pid>/merge", methods=["POST"])
    @w.manager_required
    def unknown_merge(pid):
        _unknown_or_404(pid)
        other = request.form.get("into", type=int)
        if other:
            _unknown_or_404(other)
        try:
            unknowns.merge(w.conn(), other, pid)
        except ValueError as e:
            flash(str(e), "error")
        else:
            w.log("unknown merged", f"{pid} -> {other}")
            flash("Merged.", "ok")
        return redirect(url_for("unknowns"))

    @app.route("/unknowns/<int:pid>/delete", methods=["POST"])
    @w.manager_required
    def unknown_delete(pid):
        _unknown_or_404(pid)
        svc().delete_files(unknowns.delete(w.conn(), pid))
        w.log("unknown deleted", str(pid))
        flash("Unknown person deleted.", "ok")
        return redirect(url_for("unknowns"))

    @app.route("/unknowns/<int:pid>")
    @w.login_required
    def unknown_detail(pid):
        c = w.conn()
        p = w.person_or_404(pid)
        if p["kind"] != "unknown":
            return redirect(url_for("person_detail", pid=pid))
        return render_template("unknown_detail.html", s=p, last=sightings.last_seen(c, pid),
                               trail=sightings.trail(c, pid, None, None, 300, w.allowed_ids()),
                               embs=c.all("SELECT snapshot, camera_id, ts, face_px FROM unknown_embeddings WHERE person_id=? ORDER BY ts DESC", (pid,)),
                               cluster=c.one("SELECT * FROM unknown_clusters WHERE person_id=?", (pid,)),
                               others=[r for r in unknowns.list_unknowns(c, w.allowed_ids()) if r["id"] != pid])
