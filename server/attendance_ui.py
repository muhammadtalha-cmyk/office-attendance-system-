"""Read-only adapter from Motion Gate office reports to the attendance React views."""
from datetime import datetime, time, timedelta
from flask import abort, g, jsonify, request, url_for
from . import reports, db, kpis, web as w


def stamp(value):
    return db.as_dt(value).isoformat() if value else None


def photo(path):
    return url_for("media", rel=path) if path else None


def employee(r):
    return dict(id=str(r["id"]), name=r["name"], code=r.get("employee_code") or "",
                sub_company=r.get("department") or "Unassigned", role_title=r.get("kind") or "",
                face_palette="#0891b2", avatar_url=photo(r.get("ref_photo")), email=r.get("email"),
                joined_on=str(r.get("created_at") or "")[:10], is_active=r.get("active", True),
                shift_start="", shift_end="", face_samples=[], luna_face_id=None)


def register(app):
    @app.get("/attendance-ui/data/<path:view>")
    @w.login_required
    def attendance_ui_data(view):
        if not g.office:
            abort(403)
        c, oid, tz = w.conn(), g.office["id"], g.tz
        today = reports.today_in(tz)
        day = reports.parse_day(request.args.get("date"), today)
        start = datetime.combine(today, time.min, tzinfo=tz)
        def cameras():
            rows = c.all("SELECT c.id,c.code,c.name,c.status,c.last_seen_at,c.role, "
                         "(SELECT COUNT(*) FROM recognitions r WHERE r.office_id=c.office_id AND r.camera_id=c.id AND r.ts>=?) n "
                         "FROM cameras c WHERE c.office_id=? ORDER BY c.name", (start,oid))
            return [dict(id=str(r["id"]), label=r["name"],source=r["code"],kind=r["role"],location=g.office["name"],
                         stream_id="", is_active=r["status"]=="online",detections_today=r["n"],last_seen_at=stamp(r["last_seen_at"])) for r in rows]
        if view=="cameras":
            return jsonify(cameras())
        if view=="employees":
            where,args=reports.person_where({},oid)
            return jsonify([employee(r) for r in c.all(f"SELECT s.*, {reports.REF_PHOTO} AS ref_photo FROM people s WHERE {where} ORDER BY s.name",args)])
        if view=="analytics/dashboard":
            counts=kpis.now_summary(c,g.office,g.cfg)
            trend=[]
            for i in range(6,-1,-1):
                d=today-timedelta(days=i)
                n=reports.day_counts(c,oid,d)
                trend.append(dict(day=d.strftime("%a"),date_iso=d.isoformat(),present=n["attended"],late=n["late"],absent=n["absent"]))
            hourly=[0]*24
            for r in reports.present_on(c,oid,today,{}):
                if r["first_in"]: hourly[r["first_in"].astimezone(tz).hour]+=1
            unknown=[0]*24
            for r in c.all("SELECT ts FROM recognitions WHERE office_id=? AND status='unknown' AND ts>=?",(oid,start)):
                unknown[r["ts"].astimezone(tz).hour]+=1
            groups=c.all("SELECT s.department, COUNT(*) total, SUM(CASE WHEN a.status IN ('present','late') THEN 1 ELSE 0 END) present, SUM(CASE WHEN a.status='leave' THEN 1 ELSE 0 END) leaves FROM people s LEFT JOIN attendance a ON a.person_id=s.id AND a.office_id=? AND a.day=? WHERE (s.office_id=? OR s.office_id IS NULL) AND s.active=TRUE AND s.kind IN ('employee','visitor') GROUP BY s.department ORDER BY s.department",(oid,today,oid))
            return jsonify(today=today.isoformat(),total_employees=counts["enrolled"],present=counts["attended"],on_time=counts["present"],
                           late=counts["late"],absent=counts["absent"],overtime=None,security_alerts_open=counts["open_alerts"],
                           cameras_online=counts["cameras_online"],cameras_total=counts["cameras_total"],daily_trend=trend,
                           hourly_arrivals=hourly,unknown_hourly_24h=unknown,subcompanies=[dict(name=r["department"] or "Unassigned",total=r["total"],present=r["present"],absent=r["total"]-r["present"]-r["leaves"],rate_pct=round(100*r["present"]/r["total"])) for r in groups])
        if view=="analytics/kpi":
            first=today-timedelta(days=29)
            k=kpis.compute(c,g.office,g.cfg,first,today)
            rr=reports.range_report(c,oid,first,today,{},g.cfg,tz)
            return jsonify(attendance_rate_pct=round(sum(min(r["present"]+r["late"],r["due"]) for r in rr)*100/max(1,sum(r["due"] for r in rr)),1) if rr else 0,
                           avg_arrival=k["avg_arrival"] or "—",late_incidents=k["late"],total_detections=sum(k["recognition_quality"]["counts"].values()))
        if view=="attendance":
            rows=[]
            for present, records in [(True,reports.present_on(c,oid,day,{})),(False,reports.absent_on(c,oid,day,{},tz))]:
                for r in records:
                    pid=r["person_id"] if present else r["id"]
                    a,b=r.get("first_in"),r.get("last_out")
                    status=r["status"] if present else r.get("marked") or "absent"
                    if request.args.get("status") not in (None,"all",status): continue
                    rows.append(dict(id=f"{pid}-{day}",employee=employee(dict(r,id=pid)),record_date=day.isoformat(),
                                     check_in_at=stamp(a),check_out_at=stamp(b),check_in_camera=r.get("first_in_camera"),check_out_camera=r.get("last_out_camera"),
                                     last_camera=r.get("last_out_camera") or r.get("first_in_camera"),status=status,late_minutes=None,duration_hours=(b-a).total_seconds()/3600 if a and b else None))
            return jsonify(rows)
        if view=="events" or view.startswith("attendance/"):
            parts=view.split("/")
            if len(parts)>1 and (not parts[1].isdigit() or len(parts) not in (2,4)): abort(404)
            if len(parts)==2:
                rows=c.all("SELECT * FROM attendance WHERE person_id=? AND office_id=? AND day>=? ORDER BY day DESC",(int(parts[1]),oid,today-timedelta(days=29)))
                return jsonify([dict(id=str(r["id"]),record_date=str(r["day"]),status=r["status"],check_in_at=stamp(r["first_in"]),check_out_at=stamp(r["last_out"]),duration_hours=(r["last_out"]-r["first_in"]).total_seconds()/3600 if r["last_out"] and r["first_in"] else None) for r in rows])
            where=["r.office_id=?"]; args=[oid]
            if len(parts)==4:
                d=reports.parse_day(parts[3],today)
                where+=["r.person_id=?","r.ts>=?","r.ts<?"];args.extend([int(parts[1]),datetime.combine(d,time.min,tzinfo=tz),datetime.combine(d+timedelta(days=1),time.min,tzinfo=tz)])
            good="('match','already','upgraded','seen')"
            rejected="('no_face','low_quality')"
            kind=request.args.get("kind")
            include_rejected=request.args.get("include_rejected","").lower() in ("1","true","yes")
            if kind=="rejected": where.append("r.status IN "+rejected)
            elif kind=="matched": where.append("r.status IN "+good)
            elif kind=="unknown":
                where.append("r.status NOT IN "+good)
                if not include_rejected: where.append("r.status NOT IN "+rejected)
            elif not include_rejected:
                where.append("r.status NOT IN "+rejected)
            args.append(min(500,max(1,request.args.get("limit",100,type=int))))
            rows=c.all(f"SELECT r.*,s.name,s.employee_code,s.department,{reports.REF_PHOTO} AS ref_photo,c.name AS cam_name,c.role FROM recognitions r LEFT JOIN people s ON r.person_id=s.id LEFT JOIN cameras c ON r.camera_id=c.id WHERE "+" AND ".join(where)+" ORDER BY r.ts DESC,r.id DESC LIMIT ?",args)
            return jsonify([dict(id=str(r["id"]),occurred_at=stamp(r["ts"]),status=r["status"],event_type="check_in" if r["role"]=="entry" else "check_out" if r["role"]=="exit" else "sighting",
                            employee=employee(dict(r,id=r["person_id"])) if r["name"] and r["status"] in ("match","already","upgraded","seen") else None,
                            camera=dict(stream_id=r["cam"] or "",id=str(r["camera_id"] or ""),label=r["cam_name"] or r["cam"] or "Camera",source=r["cam"] or ""),
                            camera_id=r["cam_name"] or r["cam"],sample_url=photo(r["crop_path"]),avatar_url=None,frame_url=None,bbox=None,top_match_label=r["name"],luna_track_id=str(r["track_id"] or "")) for r in rows])
        if view=="alerts":
            rows=c.all("SELECT a.*, c.name AS camera_name FROM alerts a LEFT JOIN cameras c ON a.camera_id=c.id WHERE a.office_id=? AND a.status='open' ORDER BY a.ts DESC",(oid,))
            return jsonify([dict(id=str(r["id"]),camera=dict(label=r["camera_name"] or "Office",source=r["camera_name"] or ""),status="open",occurred_at=stamp(r["ts"]),face_palette="#0891b2",sample_url=photo(r["snapshot"]),frame_url=None) for r in rows])
        if view=="audit":
            if g.user["role"]!="admin": abort(403)
            return jsonify([dict(id=str(r["id"]),actor_label=r["username"],action=r["action"],entity="Office",target="",detail=r["detail"],occurred_at=stamp(r["ts"])) for r in c.all("SELECT * FROM audit_log WHERE office_id=? ORDER BY id DESC LIMIT 200",(oid,))])
        abort(404)
