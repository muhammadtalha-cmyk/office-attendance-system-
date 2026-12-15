"""Operations UI: review queue, cameras, zone editor, alerts, recordings / clips."""
import base64
import http.client
import json
import os
import re
import threading
import time
from datetime import datetime, timedelta
from urllib.parse import urlsplit

from flask import Response, abort, current_app, flash, g, jsonify, redirect, render_template, request, send_file, stream_with_context, url_for

from . import alerts, attendance, cameras, clips, config, db, reports, sightings, zones
from . import web as w


def _gate_url():
    port = os.environ.get("MG_GATE_PORT", "8080")
    return os.environ.get("MG_GATE_URL", f"http://127.0.0.1:{port}").rstrip("/")


def _open_gate_events(gate_url, timeout=2.0):
    u = urlsplit(gate_url)
    cls = http.client.HTTPSConnection if u.scheme == "https" else http.client.HTTPConnection
    conn = cls(u.hostname or "127.0.0.1", u.port or (443 if u.scheme == "https" else 80), timeout=timeout)
    path = (u.path or "").rstrip("/") + "/events"
    conn.request("GET", path, headers={"Accept": "text/event-stream", "Cache-Control": "no-cache"})
    resp = conn.getresponse()
    if resp.status != 200:
        conn.close()
        raise OSError(f"gate monitor returned HTTP {resp.status}")
    return conn, resp


def _next_cam_jpeg(resp, cam_code, idle_limit=4.0):
    """Read de-chunked SSE lines from Go :8080 /events until a JPEG for `cam_code` arrives or `idle_limit` elapses."""
    deadline = time.monotonic() + idle_limit
    while time.monotonic() < deadline:
        try:
            line = resp.readline()
        except (TimeoutError, OSError, http.client.HTTPException):
            return None
        if not line:
            return None
        if not line.startswith(b"data: "):
            continue
        try:
            ev = json.loads(line[6:].decode("utf-8", "replace"))
        except Exception:
            continue
        if ev.get("cam") == cam_code and ev.get("jpg"):
            try:
                return base64.b64decode(ev["jpg"])
            except Exception:
                continue
    return None


def _live_registry(app):
    lock = getattr(app, "_live_lock", None)
    if lock is None:
        lock = threading.Lock()
        app._live_lock = lock
        app._live_streams = {}
    return lock, app._live_streams


def _stream_note(app, code, *, delta_active=0, got_frame=False):
    lock, streams = _live_registry(app)
    with lock:
        st = streams.setdefault(code, {"active": 0, "frames": 0, "last_frame": 0.0})
        st["active"] = max(0, st["active"] + delta_active)
        if got_frame:
            st["frames"] += 1
            st["last_frame"] = time.time()
        return dict(st)


def register(app):
    svc = lambda: app.service

    def need_office():
        if not g.office:
            abort(403)
        return g.office

    # ============================================================ review queue
    def _review_rows(c, oid):
        return c.all("SELECT r.*, s.name AS cand_name, s.employee_code AS cand_code, "
                     "(SELECT path FROM person_photos WHERE person_id=s.id ORDER BY id LIMIT 1) AS cand_photo "
                     "FROM recognitions r LEFT JOIN people s ON s.id=r.candidate_id "
                     "WHERE r.resolved=FALSE AND r.status IN ('unknown','review') AND r.crop_path IS NOT NULL AND r.ts>=? "
                     "AND (r.office_id=? OR r.office_id IS NULL) ORDER BY r.ts DESC LIMIT 100",
                     (db.utcnow() - timedelta(days=3), oid))

    @app.route("/review")
    @w.login_required
    def review():
        c, o = w.conn(), need_office()
        return render_template("review.html", rows=_review_rows(c, o["id"]),
                               people_list=c.all("SELECT id, name, employee_code FROM people WHERE active=TRUE AND kind IN ('employee','visitor') ORDER BY name"))

    @app.route("/review/<int:rid>/assign", methods=["POST"])
    @w.manager_required
    def review_assign(rid):
        c = w.conn()
        r = c.one("SELECT * FROM recognitions WHERE id=?", (rid,)) or abort(404)
        oid = r["office_id"] or need_office()["id"]
        w.office_or_404(oid, write=True)
        p = w.person_or_404(request.form.get("person_id", type=int) or 0)
        tz = db.tz_of(c.scalar("SELECT timezone FROM offices WHERE id=?", (oid,)))
        cfg = db.get_settings(c, oid)
        attendance.mark_attendance(c, cfg, tz, oid, p["id"], r["ts"], r["cam"] or "review", r["similarity"], r["crop_path"], "review",
                                   g.user["username"], "assigned from review queue", face_px=r["face_px"])
        msg = f"Marked {p['name']} present."
        if request.form.get("add_gallery") and r["crop_path"] and svc().engine is not None:
            ok, m = svc().add_photo_from_file(c, p["id"], r["crop_path"])
            msg += " " + m if ok else f" (Could not add to gallery: {m})"
        c.execute("UPDATE recognitions SET resolved=TRUE, person_id=? WHERE id=?", (p["id"], rid))
        w.log("review assigned", f"recognition {rid} -> {p['employee_code'] or p['name']}", oid)
        flash(msg, "ok")
        return redirect(url_for("review"))

    @app.route("/review/<int:rid>/dismiss", methods=["POST"])
    @w.manager_required
    def review_dismiss(rid):
        w.conn().execute("UPDATE recognitions SET resolved=TRUE WHERE id=?", (rid,))
        return redirect(url_for("review"))

    @app.route("/review/dismiss-all", methods=["POST"])
    @w.manager_required
    def review_dismiss_all():
        o = need_office()
        w.conn().execute("UPDATE recognitions SET resolved=TRUE WHERE resolved=FALSE AND status IN ('unknown','review') "
                         "AND (office_id=? OR office_id IS NULL)", (o["id"],))
        w.log("review dismissed all", "", o["id"])
        flash("Review queue cleared.", "ok")
        return redirect(url_for("review"))

    # ============================================================ cameras
    def _cam_form(form, creating):
        motion = {k: form.get(f"m_{k}") for k in cameras.MOTION_KEYS}
        return dict(name=form.get("name", "").strip(), role=form.get("role", "other"), src=form.get("src", "").strip(),
                    fps=form.get("fps", 15, type=int), width=form.get("width", 960, type=int), motion=motion,
                    enabled=bool(form.get("enabled")), record_enabled=bool(form.get("record_enabled")), loop_file=bool(form.get("loop_file")))

    @app.route("/cameras", endpoint="cameras_page")
    @w.login_required
    def cameras_list():
        o = need_office()
        rows = [cameras.public(r) for r in w.conn().all("SELECT * FROM cameras WHERE office_id=? ORDER BY name", (o["id"],))]
        return render_template("cameras.html", rows=rows, roles=cameras.ROLES, disk_low=clips.disk_low())

    @app.route("/cameras/add", methods=["POST"])
    @w.manager_required
    def camera_add():
        o = need_office()
        w.office_or_404(o["id"], write=True)
        f = _cam_form(request.form, True)
        raw_code = (request.form.get("code") or f["name"] or "").strip()
        code = re.sub(r"[^a-z0-9_-]+", "-", raw_code.lower()).strip("-")[:32] or f"cam-{int(time.time()) % 10000}"
        try:
            cid = cameras.create(w.conn(), o["id"], code, f["name"] or raw_code or code, f["role"], f["src"],
                                 f["fps"], f["width"], f["motion"], f["enabled"], f["record_enabled"], f["loop_file"])
        except ValueError as e:
            flash(str(e), "error")
        except db.IntegrityError:
            flash("A camera with that code already exists.", "error")
        else:
            svc().invalidate_cameras()
            w.log("camera added", f"{request.form.get('code')} ({f['role']})", o["id"])
            flash("Camera added. The pipeline picks it up within a few seconds - no restart needed.", "ok")
            return redirect(url_for("camera_detail", cid=cid))
        return redirect(url_for("cameras_page"))

    @app.route("/cameras/<int:cid>")
    @w.login_required
    def camera_detail(cid):
        c = w.camera_or_404(cid)
        return render_template("camera.html", cam=cameras.public(c), roles=cameras.ROLES, recent=sightings.camera_recent(w.conn(), cid),
                               zones=w.conn().all("SELECT * FROM zones WHERE camera_id=? ORDER BY id", (cid,)),
                               buf=clips.buffer_range(w.conn(), cid), has_snap=os.path.exists(cameras.snapshot_file(c["code"])))

    @app.route("/cameras/<int:cid>/edit", methods=["POST"])
    @w.manager_required
    def camera_edit(cid):
        c = w.camera_or_404(cid, write=True)
        f = _cam_form(request.form, False)
        try:
            cameras.update(w.conn(), cid, name=f["name"] or None, role=f["role"], src=f["src"] or None, fps=f["fps"], width=f["width"],
                           motion=f["motion"], enabled=f["enabled"], record_enabled=f["record_enabled"], loop_file=f["loop_file"])
        except ValueError as e:
            flash(str(e), "error")
        else:
            svc().invalidate_cameras()
            w.log("camera edited", c["code"], c["office_id"])
            flash("Saved. Changes reach the pipeline within ~5-10 s (only this camera restarts).", "ok")
        return redirect(url_for("camera_detail", cid=cid))

    @app.route("/cameras/<int:cid>/delete", methods=["POST"])
    @w.manager_required
    def camera_delete(cid):
        c = w.camera_or_404(cid, write=True)
        w.conn().execute("DELETE FROM cameras WHERE id=?", (cid,))
        svc().invalidate_cameras()
        w.log("camera deleted", c["code"], c["office_id"])
        flash(f"Camera {c['name']} removed.", "ok")
        return redirect(url_for("cameras_page"))

    @app.route("/cameras/test", methods=["POST"])
    @w.manager_required
    def camera_test():
        """Grab ONE frame. Body: src (new camera) or camera_id (use the stored, decrypted source). Never echoes credentials."""
        src = (request.form.get("src") or "").strip()
        if not src and request.form.get("camera_id", type=int):
            c = w.camera_or_404(request.form.get("camera_id", type=int), write=True)
            src = cameras.decrypt_src(c["src_encrypted"])
        if not src:
            return jsonify(ok=False, error="enter a source first"), 400
        r = cameras.test_connection(src)
        r.pop("jpeg", None)
        return jsonify(r)

    @app.route("/cameras/<int:cid>/snapshot.jpg")
    @w.login_required
    def camera_snapshot(cid):
        c = w.camera_or_404(cid)
        p = cameras.snapshot_file(c["code"])
        if not os.path.exists(p):
            abort(404)
        r = send_file(p, mimetype="image/jpeg", max_age=0)
        r.headers["Cache-Control"] = "no-store"
        return r

    @app.route("/cameras/<int:cid>/live-status")
    @w.login_required
    def camera_live_status(cid):
        c = w.camera_or_404(cid)
        code = c["code"]
        lock, streams = _live_registry(current_app._get_current_object())
        with lock:
            st = dict(streams.get(code, {"active": 0, "frames": 0, "last_frame": 0.0}))
        stream_live = st["active"] > 0 and (time.time() - st["last_frame"]) < 4.5
        has_snap = os.path.exists(cameras.snapshot_file(code))
        return jsonify(
            id=cid,
            code=code,
            name=c["name"],
            status=c["status"],
            stream_live=stream_live,
            stream_frames=st["frames"],
            last_frame_at=c["last_frame_at"].isoformat() if c["last_frame_at"] else None,
            last_seen_at=c["last_seen_at"].isoformat() if c["last_seen_at"] else None,
            has_snap=has_snap,
            snapshot_url=url_for("camera_snapshot", cid=cid),
        )

    @app.route("/cameras/<int:cid>/stream")
    @w.login_required
    def camera_stream(cid):
        c = w.camera_or_404(cid)
        code = c["code"]
        app_obj = current_app._get_current_object()
        gate_url = _gate_url()
        try:
            conn, resp = _open_gate_events(gate_url, timeout=2.0)
        except OSError:
            return Response("Camera live feed offline.", status=503, headers={"Cache-Control": "no-store"})

        first = _next_cam_jpeg(resp, code, idle_limit=4.0)
        if not first:
            try:
                conn.close()
            except Exception:
                pass
            return Response("Camera live feed unavailable.", status=503, headers={"Cache-Control": "no-store"})

        _stream_note(app_obj, code, delta_active=1, got_frame=True)

        def generate():
            try:
                yield (
                    b"--frame\r\nContent-Type: image/jpeg\r\nContent-Length: "
                    + str(len(first)).encode()
                    + b"\r\n\r\n"
                    + first
                    + b"\r\n"
                )
                while True:
                    jpg = _next_cam_jpeg(resp, code, idle_limit=4.0)
                    if not jpg:
                        break
                    _stream_note(app_obj, code, got_frame=True)
                    yield (
                        b"--frame\r\nContent-Type: image/jpeg\r\nContent-Length: "
                        + str(len(jpg)).encode()
                        + b"\r\n\r\n"
                        + jpg
                        + b"\r\n"
                    )
            finally:
                _stream_note(app_obj, code, delta_active=-1)
                try:
                    conn.close()
                except Exception:
                    pass

        return Response(
            stream_with_context(generate()),
            mimetype="multipart/x-mixed-replace; boundary=frame",
            headers={
                "Cache-Control": "no-store, no-cache, must-revalidate, max-age=0",
                "Pragma": "no-cache",
                "X-Accel-Buffering": "no",
            },
        )

    # ============================================================ zone editor
    @app.route("/cameras/<int:cid>/zones")
    @w.login_required
    def zone_editor(cid):
        c = w.camera_or_404(cid)
        return render_template("zones.html", cam=cameras.public(c), has_snap=os.path.exists(cameras.snapshot_file(c["code"])),
                               people_list=w.conn().all("SELECT id, name FROM people WHERE active=TRUE AND kind IN ('employee','visitor') ORDER BY name"),
                               deps=reports.departments(w.conn(), c["office_id"]))

    @app.route("/cameras/<int:cid>/zones.json", methods=["GET", "POST"])
    @w.login_required
    def zones_json(cid):
        c = w.camera_or_404(cid, write=request.method == "POST")
        if request.method == "GET":
            return jsonify([zones.public(z) for z in w.conn().all("SELECT * FROM zones WHERE camera_id=? ORDER BY id", (cid,))])
        if g.user["role"] == "viewer":
            abort(403)
        try:
            zid = zones.save(w.conn(), cid, request.get_json(force=True) or {})
        except (ValueError, TypeError) as e:
            return jsonify(error=str(e)), 400
        w.log("zone saved", f"{c['code']} zone {zid}", c["office_id"])
        return jsonify(id=zid)

    @app.route("/cameras/<int:cid>/zones/<int:zid>.json", methods=["PUT", "DELETE"])
    @w.manager_required
    def zone_json(cid, zid):
        c = w.camera_or_404(cid, write=True)
        if request.method == "DELETE":
            zones.remove(w.conn(), cid, zid)
            w.log("zone deleted", f"{c['code']} zone {zid}", c["office_id"])
            return jsonify(ok=True)
        try:
            zones.save(w.conn(), cid, request.get_json(force=True) or {}, zone_id=zid)
        except (ValueError, TypeError) as e:
            return jsonify(error=str(e)), 400
        w.log("zone saved", f"{c['code']} zone {zid}", c["office_id"])
        return jsonify(id=zid)

    # ============================================================ alerts
    @app.route("/alerts", endpoint="alerts")
    @w.login_required
    def alerts_page():
        o = need_office()
        st = request.args.get("status", "open")
        where, p = ["a.office_id=?"], [o["id"]]
        if st in ("open", "ack", "closed"):
            where.append("a.status=?")
            p.append(st)
        rows = w.conn().all("SELECT a.*, c.name AS camera_name, z.name AS zone_name, pe.name AS person_name, v.status AS clip_status "
                            "FROM alerts a LEFT JOIN cameras c ON c.id=a.camera_id LEFT JOIN zones z ON z.id=a.zone_id "
                            "LEFT JOIN people pe ON pe.id=a.person_id LEFT JOIN video_clips v ON v.id=a.clip_id "
                            "WHERE " + " AND ".join(where) + " ORDER BY a.ts DESC LIMIT 200", p)
        return render_template("alerts.html", rows=rows, st=st)

    @app.route("/alerts/<int:aid>/status", methods=["POST"])
    @w.manager_required
    def alert_status(aid):
        a = w.conn().one("SELECT * FROM alerts WHERE id=?", (aid,)) or abort(404)
        w.office_or_404(a["office_id"], write=True)
        try:
            alerts.set_status(w.conn(), aid, request.form.get("status", ""), g.user["username"])
        except ValueError as e:
            flash(str(e), "error")
        else:
            w.log("alert " + request.form.get("status", ""), str(aid), a["office_id"])
        return redirect(request.form.get("back") or url_for("alerts"))

    # ============================================================ recordings / clips
    def _to_utc(s):
        """'YYYY-MM-DDTHH:MM[:SS]' typed in the OFFICE time zone -> UTC."""
        try:
            return datetime.fromisoformat(s).replace(tzinfo=g.tz).astimezone(db.UTC)
        except (TypeError, ValueError):
            return db.utcnow() - timedelta(minutes=1)

    @app.route("/recordings")
    @w.login_required
    def recordings():
        o = need_office()
        c = w.conn()
        cams = [r for r in c.all("SELECT * FROM cameras WHERE office_id=? ORDER BY name", (o["id"],))]
        cid = request.args.get("camera", type=int) or (cams[0]["id"] if cams else None)
        buf = clips.buffer_range(c, cid) if cid else None
        saved = c.all("SELECT v.*, cam.name AS camera_name FROM video_clips v JOIN cameras cam ON cam.id=v.camera_id "
                      "WHERE cam.office_id=? ORDER BY v.id DESC LIMIT 30", (o["id"],))
        return render_template("recordings.html", cams=cams, cid=cid, buf=buf, saved=saved, buffer_s=config.get("BUFFER_SECONDS"),
                               seg_s=config.get("SEG_SECONDS"))

    @app.route("/api/cameras/<int:cid>/playlist")
    @w.login_required
    def api_playlist(cid):
        w.camera_or_404(cid)
        at = _to_utc(request.args.get("at", ""))
        return jsonify(at=at.isoformat(), segments=[{**s, "url": url_for("segment_stream", cid=cid, fn=s["file"])}
                                                      for s in clips.playlist(w.conn(), cid, at, request.args.get("span", 60, type=int))],
                       buffer=clips.buffer_range(w.conn(), cid))

    @app.route("/cameras/<int:cid>/segments/<fn>")
    @w.login_required
    def segment_stream(cid, fn):
        w.camera_or_404(cid)
        p = clips.segment_path(w.conn(), cid, fn)
        if not p:
            abort(404)
        # send_file(conditional=True) answers HTTP Range requests, so the <video> element can seek
        return send_file(p, mimetype=clips.mimetype(p), conditional=True, max_age=0)

    @app.route("/clips/<int:clip_id>/stream")
    @w.login_required
    def clip_stream(clip_id):
        v = w.conn().one("SELECT * FROM video_clips WHERE id=?", (clip_id,)) or abort(404)
        w.camera_or_404(v["camera_id"])
        if v["status"] != "ready" or not v["path"]:
            abort(404)
        full = os.path.normpath(os.path.join(config.clips_dir(), v["path"]))
        if not full.startswith(os.path.abspath(config.clips_dir())) or not os.path.isfile(full):
            abort(404)
        return send_file(full, mimetype="video/mp4", conditional=True, max_age=0)

    @app.route("/cameras/<int:cid>/clips", methods=["POST"])
    @w.manager_required
    def clip_create(cid):
        cam = w.camera_or_404(cid, write=True)
        at = _to_utc(request.form.get("at", ""))
        clip = clips.request_clip(w.conn(), cid, at, "manual", pre=request.form.get("pre", 10, type=int), post=request.form.get("post", 10, type=int))
        if clip is None:
            flash("This camera does not record.", "error")
        else:
            w.log("clip requested", f"{cam['code']} {at.isoformat()}", cam["office_id"])
            flash("Clip queued - it is exported once the footage is fully recorded.", "ok")
        return redirect(url_for("recordings", camera=cid))
