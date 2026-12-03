"""Cameras: CRUD helpers, credential encryption/masking, config handed to the Go supervisor, connection test."""
import hashlib
import json
import os
import re
import subprocess
import time
from urllib.parse import urlsplit, urlunsplit

from cryptography.fernet import Fernet

from . import config, db

ROLES = ("entry", "exit", "inside", "restricted", "other")
MOTION_KEYS = {"tau": int, "theta": float, "hold": float, "step": int, "block": int, "blockfrac": float, "iou": float}


def encrypt_src(src):
    return Fernet(config.fernet_key()).encrypt(src.encode()).decode()


def decrypt_src(token):
    return Fernet(config.fernet_key()).decrypt(token.encode()).decode()


def mask_src(src):
    """rtsp://user:pw@host:554/path -> rtsp://***@host:554/path  (file paths are returned unchanged)."""
    if "://" not in src:
        return src
    u = urlsplit(src)
    if "@" in u.netloc:
        u = u._replace(netloc="***@" + u.netloc.rsplit("@", 1)[1])
    return urlunsplit(u)


def scrub(text, src):
    """Remove credentials / the raw URL from an error message before it reaches a user."""
    if not text:
        return ""
    out = text.replace(src, mask_src(src))
    return re.sub(r"(\w+://)[^/\s@]*@", r"\1***@", out)


def clean_motion(d):
    out = {}
    for k, typ in MOTION_KEYS.items():
        if d and d.get(k) not in (None, ""):
            out[k] = typ(d[k])
    return out


def public(row):
    """API/UI representation: NEVER includes the real source URL."""
    d = {k: row[k] for k in row.keys() if k != "src_encrypted"}
    try:
        d["src_masked"] = mask_src(decrypt_src(row["src_encrypted"]))
    except Exception:
        d["src_masked"] = "(unreadable - re-enter the URL)"
    return d


def bump(conn, camera_id):
    conn.execute("UPDATE cameras SET config_version = config_version + 1 WHERE id=?", (camera_id,))


def valid_code(code):
    return bool(re.fullmatch(r"[a-z0-9][a-z0-9_-]{0,31}", code or ""))


def create(conn, office_id, code, name, role, src, fps=15, width=960, motion=None, enabled=True, record=True, loop=False):
    if role not in ROLES:
        raise ValueError("role must be one of " + ", ".join(ROLES))
    if not valid_code(code):
        raise ValueError("camera code: 1-32 chars, lowercase letters, digits, dash or underscore")
    if not src:
        raise ValueError("a source (rtsp:// URL or file path) is required")
    if not (1 <= int(fps) <= 60) or not (160 <= int(width) <= 3840):
        raise ValueError("fps must be 1-60 and width 160-3840")
    return conn.insert(
        "INSERT INTO cameras(office_id, code, name, role, src_encrypted, fps, width, motion, enabled, record_enabled,"
        " loop_file, created_at) VALUES(?,?,?,?,?,?,?,?,?,?,?,?)",
        (office_id, code, name or code, role, encrypt_src(src), int(fps), int(width), clean_motion(motion) or None,
         bool(enabled), bool(record), bool(loop), db.utcnow()))


def update(conn, camera_id, **f):
    """Fields: name, role, src (re-encrypted), fps, width, motion, enabled, record_enabled, loop_file."""
    sets, params = [], []
    for k, v in f.items():
        if v is None:
            continue
        if k == "src":
            if v:
                sets.append("src_encrypted=?")
                params.append(encrypt_src(v))
            continue
        if k == "role" and v not in ROLES:
            raise ValueError("bad role")
        if k == "motion":
            v = clean_motion(v) or None
        if k in ("name", "role", "fps", "width", "motion", "enabled", "record_enabled", "loop_file"):
            sets.append(f"{k}=?")
            params.append(v)
    if sets:
        sets.append("config_version = config_version + 1")
        with conn:
            conn.execute(f"UPDATE cameras SET {', '.join(sets)} WHERE id=?", params + [camera_id])


def go_config(conn, record_allowed=True):
    """What the Go supervisor polls. Includes the decrypted source: internal endpoint only (localhost + token)."""
    rows = conn.all("SELECT c.*, o.code AS office_code FROM cameras c JOIN offices o ON o.id=c.office_id "
                    "WHERE c.enabled=TRUE AND o.active=TRUE ORDER BY c.id")
    zones = {}
    for z in conn.all("SELECT * FROM zones WHERE active=TRUE ORDER BY id"):
        rules = z["rules"] or {}
        zones.setdefault(z["camera_id"], []).append(
            {"id": z["id"], "kind": z["kind"], "geometry": z["geometry"], "direction": z["direction"] or "",
             "dwell_s": float(rules.get("dwell_s") or 0)})
    cams = []
    for r in rows:
        m = r["motion"] or {}
        c = {"id": r["code"], "src": decrypt_src(r["src_encrypted"]), "fps": r["fps"], "width": r["width"], "loop": r["loop_file"],
             "record": bool(r["record_enabled"]) and record_allowed, "role": r["role"], "office": r["office_code"],
             "rec_subdir": f"{r['office_code']}/{r['code']}",
             "zones": zones.get(r["id"], [])}
        c.update(m)
        cams.append(c)
    body = json.dumps(cams, sort_keys=True, default=str)
    return {"version": hashlib.sha1(body.encode()).hexdigest()[:16], "cameras": cams,
            "seg_seconds": config.get("SEG_SECONDS"), "snapshot_interval_s": config.get("SNAPSHOT_INTERVAL_S"),
            "recordings_dir": config.recordings_dir(), "snapshots_dir": config.snapshots_dir()}


def test_connection(src, timeout=12, ffmpeg="ffmpeg"):
    """Grab ONE frame with ffmpeg. -> dict(ok, width, height, ms, error)"""
    args = [ffmpeg, "-hide_banner", "-loglevel", "error"]
    if src.startswith(("rtsp://", "rtsps://")):
        args += ["-rtsp_transport", "tcp", "-timeout", str(int(timeout * 1_000_000 * 0.8))]
    args += ["-i", src, "-frames:v", "1", "-f", "image2pipe", "-c:v", "mjpeg", "pipe:1"]
    t0 = time.time()
    try:
        p = subprocess.run(args, capture_output=True, timeout=timeout)
    except FileNotFoundError:
        return {"ok": False, "error": "ffmpeg is not installed / not in PATH"}
    except subprocess.TimeoutExpired:
        return {"ok": False, "error": f"no frame within {timeout}s"}
    ms = int((time.time() - t0) * 1000)
    if p.returncode != 0 or not p.stdout.startswith(b"\xff\xd8"):
        return {"ok": False, "ms": ms, "error": scrub(p.stderr.decode(errors="replace").strip()[-300:], src) or "no frame received"}
    try:
        import cv2
        import numpy as np
        img = cv2.imdecode(np.frombuffer(p.stdout, np.uint8), cv2.IMREAD_COLOR)
        h, w = img.shape[:2]
    except Exception:
        w = h = None
    return {"ok": True, "ms": ms, "width": w, "height": h, "jpeg": p.stdout}


def snapshot_file(code):
    return os.path.join(config.snapshots_dir(), f"{code}.jpg")
