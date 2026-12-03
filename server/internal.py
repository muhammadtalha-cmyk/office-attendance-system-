"""Internal API used by the Go pipeline (localhost + shared token). NOT part of the public OpenAPI document.

  POST /recognize                 (legacy path, kept for compatibility)   body = JPEG, ?cam=&track=&seq=
  POST /api/internal/recognize    same
  POST /api/internal/heartbeat    {"cams":[...]} (legacy)  or  {"cameras":[{"code","state","fps","last_frame_ms"}]}
  GET  /api/internal/cameras      camera + zone config, ETag/If-None-Match (the supervisor polls this)
  POST /api/internal/events       batched track/zone events (one transaction; 503 when the database is down)
Token: header X-Internal-Token. The legacy /recognize + heartbeat calls are accepted from localhost without it unless
MG_INTERNAL_STRICT=1; the new endpoints always require it.
"""
import os
import secrets
import time

from flask import abort, current_app, jsonify, make_response, request

from datetime import datetime
from . import cameras, clips, config, db, events
from . import web as w

LOCAL_ADDRS = {"127.0.0.1", "::1", "::ffff:127.0.0.1"}
LEGACY_OPEN = ("/recognize", "/api/internal/recognize", "/api/internal/heartbeat")


def guard():
    if request.remote_addr not in LOCAL_ADDRS:
        abort(403)
    sent = request.headers.get("X-Internal-Token", "")
    strict = os.environ.get("MG_INTERNAL_STRICT") == "1" or request.path not in LEGACY_OPEN
    if sent:
        if not secrets.compare_digest(sent, config.internal_token()):
            abort(403)
    elif strict:
        abort(403)


def register(app):
    def _recognize():
        if app.service.engine is None:
            return jsonify(error="face engine not loaded"), 503
        res = app.service.recognize(request.get_data(), request.args.get("cam", "gate"),
                                    request.args.get("track", 0, type=int), request.args.get("seq", 0, type=int))
        return (jsonify(res), 400) if res.get("status") == "error" else jsonify(res)

    app.add_url_rule("/recognize", "recognize", _recognize, methods=["POST"])
    app.add_url_rule("/api/internal/recognize", "recognize_internal", _recognize, methods=["POST"])

    @app.route("/api/internal/heartbeat", methods=["POST"])
    def heartbeat():
        body = request.get_json(silent=True) or {}
        now = db.utcnow()
        for code in body.get("cams", []):
            app.service.heartbeat[str(code)] = time.time()
        rows = body.get("cameras", [])
        try:
            c = w.conn()
            for r in rows[:200]:
                code = str(r.get("code", ""))
                app.service.heartbeat[code] = time.time()
                last = r.get("last_frame_ms")
                lf = datetime.fromtimestamp(last / 1000.0, db.UTC) if isinstance(last, (int, float)) and last > 0 else None
                snap = cameras.snapshot_file(code)
                c.execute("UPDATE cameras SET status=?, last_seen_at=?, last_frame_at=COALESCE(?, last_frame_at), fps_actual=?,"
                          " snapshot_path=? WHERE code=?",
                          (str(r.get("state", "online"))[:16], now, lf, r.get("fps"), snap if os.path.exists(snap) else None, code))
        except Exception as e:
            return jsonify(ok=False, error=str(e)[:100]), 503
        return jsonify(ok=True)

    @app.route("/api/internal/cameras")
    def internal_cameras():
        try:
            cfg = cameras.go_config(w.conn(), record_allowed=not clips.disk_low())
        except Exception as e:
            return jsonify(error="database unavailable", detail=str(e)[:100]), 503
        etag = f'"{cfg["version"]}"'
        if request.headers.get("If-None-Match") == etag:
            r = make_response("", 304)
        else:
            r = make_response(jsonify(cfg))
        r.headers["ETag"] = etag
        return r

    @app.route("/api/internal/events", methods=["POST"])
    def internal_events():
        body = request.get_json(silent=True)
        if not isinstance(body, dict):
            return jsonify(error="JSON object expected"), 400
        try:
            return jsonify(events.ingest(w.conn(), app.service, body))
        except Exception as e:                                 # DB down / transient: the supervisor keeps the batch and retries
            r = jsonify(ok=False, error="temporarily unavailable", detail=str(e)[:100])
            r.status_code = 503
            r.headers["Retry-After"] = "2"
            return r
