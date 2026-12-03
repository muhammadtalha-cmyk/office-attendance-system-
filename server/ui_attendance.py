"""Attendance UI: day view, manual marks, weekly grid, range reports, KPIs, who-is-where."""
from datetime import timedelta

from flask import abort, flash, g, jsonify, redirect, render_template, request, url_for

from . import attendance, db, kpis, reports, sightings
from . import web as w


def register(app):
    def filters():
        return {k: (request.values.get(k) or "").strip() for k in ("q", "department")}

    def need_office():
        if not g.office:
            abort(403)
        return g.office

    @app.route("/attendance", endpoint="attendance")
    @w.login_required
    def attendance_page():
        c, o = w.conn(), need_office()
        day = reports.parse_day(request.args.get("day"), reports.today_in(g.tz))
        f = filters()
        present = reports.present_on(c, o["id"], day, f)
        absent = reports.absent_on(c, o["id"], day, f, g.tz) if day <= reports.today_in(g.tz) else []
        return render_template("attendance.html", day=day, ds=day.strftime(reports.DAY_FMT), f=f, present=present, absent=absent,
                               counts=reports.day_counts(c, o["id"], day), working=reports.is_working(day, g.cfg),
                               deps=reports.departments(c, o["id"]), tab=request.args.get("tab", "present"),
                               prev=(day - timedelta(days=1)).strftime(reports.DAY_FMT),
                               nxt=(day + timedelta(days=1)).strftime(reports.DAY_FMT))

    @app.route("/attendance/mark", methods=["POST"])
    @w.manager_required
    def attendance_mark():
        c, o = w.conn(), need_office()
        w.office_or_404(o["id"], write=True)
        p = w.person_or_404(request.form.get("person_id", type=int) or 0)
        day = reports.parse_day(request.form.get("day"), reports.today_in(g.tz))
        status, reason = request.form.get("status", "present"), request.form.get("note", "").strip()[:200]
        try:
            how = attendance.manual_mark(c, g.tz, o["id"], p["id"], day, status, reason, g.user["username"])
        except ValueError as e:
            flash(str(e), "error")
            return redirect(request.form.get("back") or url_for("attendance", day=day.strftime(reports.DAY_FMT)))
        w.log("attendance marked", f"{p['employee_code'] or p['name']} {day} {status} ({how}): {reason}", o["id"])
        flash(f"{p['name']} marked {status} for {day}.", "ok")
        return redirect(request.form.get("back") or url_for("attendance", day=day.strftime(reports.DAY_FMT)))

    @app.route("/attendance/<int:aid>/delete", methods=["POST"])
    @w.manager_required
    def attendance_delete(aid):
        c = w.conn()
        a = c.one("SELECT a.*, s.employee_code, s.name FROM attendance a JOIN people s ON s.id=a.person_id WHERE a.id=?", (aid,)) or abort(404)
        w.office_or_404(a["office_id"], write=True)
        c.execute("DELETE FROM attendance WHERE id=?", (aid,))
        w.log("attendance removed", f"{a['employee_code'] or a['name']} {a['day']}", a["office_id"])
        flash(f"Attendance of {a['name']} on {a['day']} removed.", "ok")
        return redirect(request.form.get("back") or url_for("attendance", day=a["day"].isoformat()))

    @app.route("/attendance.csv")
    @w.login_required
    def attendance_csv():
        c, o = w.conn(), need_office()
        d1 = reports.parse_day(request.args.get("from"), reports.today_in(g.tz))
        d2 = reports.parse_day(request.args.get("to"), d1)
        f = filters()
        where, params = ["a.office_id=?", "a.day BETWEEN ? AND ?"], [o["id"], d1, d2]
        if f["q"]:
            where.append("(LOWER(s.name) LIKE ? OR LOWER(COALESCE(s.employee_code,'')) LIKE ?)")
            params += [f"%{f['q'].lower()}%"] * 2
        if f["department"]:
            where.append("s.department=?")
            params.append(f["department"])
        rows = c.all("SELECT a.day, s.employee_code, s.name, s.department, a.status, a.first_in, a.last_out, a.last_seen, a.method,"
                     " a.first_in_camera, a.last_out_camera, a.similarity, a.note FROM attendance a JOIN people s ON s.id=a.person_id "
                     "WHERE " + " AND ".join(where) + " ORDER BY a.day, s.name", params)
        t = lambda v: v.astimezone(g.tz).strftime("%H:%M:%S") if v else ""
        return w.csv_response(f"attendance_{d1}_{d2}.csv",
                              ["Date", "Employee code", "Name", "Department", "Status", "First in", "Last out", "Last seen", "Method",
                               "In camera", "Out camera", "Similarity", "Note"],
                              [[r["day"], r["employee_code"], r["name"], r["department"], r["status"], t(r["first_in"]), t(r["last_out"]),
                                t(r["last_seen"]), r["method"], r["first_in_camera"], r["last_out_camera"], r["similarity"], r["note"]] for r in rows])

    @app.route("/weekly")
    @w.login_required
    def weekly():
        c, o = w.conn(), need_office()
        start = reports.monday_of(reports.parse_day(request.args.get("week"), reports.today_in(g.tz)))
        days, grid = reports.week_grid(c, o["id"], start, filters(), g.cfg, g.tz)
        return render_template("weekly.html", days=days, grid=grid, f=filters(), deps=reports.departments(c, o["id"]), start=start,
                               prev=(start - timedelta(days=7)).strftime(reports.DAY_FMT),
                               nxt=(start + timedelta(days=7)).strftime(reports.DAY_FMT),
                               this_week=reports.monday_of(reports.today_in(g.tz)).strftime(reports.DAY_FMT))

    @app.route("/weekly.csv")
    @w.login_required
    def weekly_csv():
        o = need_office()
        start = reports.monday_of(reports.parse_day(request.args.get("week"), reports.today_in(g.tz)))
        days, grid = reports.week_grid(w.conn(), o["id"], start, filters(), g.cfg, g.tz)
        sym = {"present": "P", "late": "L", "absent": "A", "off": "-", "future": ""}
        return w.csv_response(f"weekly_{start}.csv", ["Employee code", "Name", "Department"] + [d.strftime("%a %d %b") for d in days] + ["Attended", "Working days"],
                              [[r["person"]["employee_code"], r["person"]["name"], r["person"]["department"]] + [sym[x["state"]] for x in r["cells"]]
                               + [r["attended"], r["due"]] for r in grid])

    def _range():
        today = reports.today_in(g.tz)
        d1 = reports.parse_day(request.args.get("from"), today.replace(day=1))
        d2 = reports.parse_day(request.args.get("to"), today)
        return (d1, d2) if d1 <= d2 else (d2, d1)

    @app.route("/reports")
    @w.login_required
    def reports_page():
        c, o = w.conn(), need_office()
        d1, d2 = _range()
        return render_template("reports.html", rows=reports.range_report(c, o["id"], d1, d2, filters(), g.cfg, g.tz), d1=d1, d2=d2,
                               f=filters(), deps=reports.departments(c, o["id"]))

    @app.route("/reports.csv")
    @w.login_required
    def reports_csv():
        o = need_office()
        d1, d2 = _range()
        rows = reports.range_report(w.conn(), o["id"], d1, d2, filters(), g.cfg, g.tz)
        return w.csv_response(f"report_{d1}_{d2}.csv", ["Employee code", "Name", "Department", "Working days", "Present", "Late", "Absent", "Attendance %"],
                              [[r["person"]["employee_code"], r["person"]["name"], r["person"]["department"], r["due"], r["present"], r["late"],
                                r["absent"], "" if r["pct"] is None else r["pct"]] for r in rows])

    # ============================================================ KPIs
    @app.route("/kpis")
    @w.login_required
    def kpis_page():
        o = need_office()
        d1, d2 = _range()
        return render_template("kpis.html", k=kpis.compute(w.conn(), o, g.cfg, d1, d2), d1=d1, d2=d2)

    @app.route("/kpis.csv")
    @w.login_required
    def kpis_csv():
        o = need_office()
        d1, d2 = _range()
        return w.csv_response(f"kpis_{d1}_{d2}.csv", ["metric", "value"], kpis.flat_rows(kpis.compute(w.conn(), o, g.cfg, d1, d2)))

    # ============================================================ who is where
    @app.route("/presence")
    @w.login_required
    def presence():
        c, o = w.conn(), need_office()
        win = request.args.get("window", g.cfg["presence_window_min"], type=int)
        rows = sightings.who_is_where(c, o["id"], win)
        lanes = {}
        for r in rows:
            lanes.setdefault(r["camera_name"] or "(unknown camera)", []).append(r)
        return render_template("presence.html", lanes=lanes, total=len(rows), window=win)

    @app.route("/api/presence")
    @w.login_required
    def api_presence():
        o = need_office()
        rows = sightings.who_is_where(w.conn(), o["id"], g.cfg["presence_window_min"])
        return jsonify([{"person_id": r["person_id"], "name": r["name"], "kind": r["kind"], "camera": r["camera_name"],
                         "seen": r["ts"].isoformat()} for r in rows])
