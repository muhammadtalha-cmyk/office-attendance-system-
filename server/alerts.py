"""Alert engine: create (with cool-down / de-dup), notify (webhook, optional SMTP), link a clip, ack/close."""
import json
import os
import smtplib
import threading
import urllib.request
from email.message import EmailMessage

from . import db

KINDS = ("restricted_zone", "unknown_person", "unattended_object", "camera_offline", "after_hours", "disk")
SEVERITY = {"restricted_zone": "critical", "unattended_object": "warning", "unknown_person": "warning",
            "camera_offline": "warning", "after_hours": "info", "disk": "critical"}
clip_requester = None        # set by clips.py: fn(conn, camera_id, ts, reason, linked_kind, linked_id) -> clip_id


def raise_alert(conn, office_id, kind, *, camera_id=None, zone_id=None, person_id=None, snapshot=None, details=None,
                dedupe=None, cooldown_s=300, ts=None, webhook=""):
    """Create an alert unless the same dedupe key fired within `cooldown_s`. Returns the alert id or None."""
    ts = ts or db.utcnow()
    key = f"{kind}|{office_id}|{dedupe}" if dedupe is not None else None
    if key and cooldown_s > 0:
        last = conn.scalar("SELECT MAX(ts) FROM alerts WHERE dedupe_key=?", (key,))
        last = db.as_dt(last)
        if last and (ts - last).total_seconds() < cooldown_s:
            return None
    aid = conn.insert("INSERT INTO alerts(ts, office_id, camera_id, zone_id, person_id, kind, severity, snapshot, details, dedupe_key)"
                      " VALUES(?,?,?,?,?,?,?,?,?,?)",
                      (ts, office_id, camera_id, zone_id, person_id, kind, SEVERITY.get(kind, "warning"), snapshot,
                       details or {}, key))
    if clip_requester and camera_id and kind in ("restricted_zone", "unattended_object", "unknown_person"):
        try:
            clip_id = clip_requester(conn, camera_id, ts, f"alert:{kind}", "alert", aid)
            if clip_id:
                conn.execute("UPDATE alerts SET clip_id=? WHERE id=?", (clip_id, aid))
        except Exception as e:                       # a missing recording must not lose the alert
            print(f"[alerts] clip request failed: {e!r}", flush=True)
    if webhook:
        notify_async(webhook, {"id": aid, "kind": kind, "office_id": office_id, "camera_id": camera_id, "zone_id": zone_id,
                               "person_id": person_id, "ts": ts.isoformat(), "details": details or {}})
    return aid


# ---------------------------------------------------------------- notifiers (small + pluggable; none are required)
def post_webhook(url, payload, timeout=5):
    req = urllib.request.Request(url, data=json.dumps(payload).encode(), headers={"Content-Type": "application/json"})
    urllib.request.urlopen(req, timeout=timeout).read()


def send_email(payload, to):
    host = os.environ.get("MG_SMTP_HOST")
    if not host or not to:
        return
    m = EmailMessage()
    m["Subject"], m["From"], m["To"] = f"[alert] {payload['kind']}", os.environ.get("MG_SMTP_FROM", "alerts@localhost"), to
    m.set_content(json.dumps(payload, indent=2))
    with smtplib.SMTP(host, int(os.environ.get("MG_SMTP_PORT", "25")), timeout=10) as s:
        if os.environ.get("MG_SMTP_USER"):
            s.starttls()
            s.login(os.environ["MG_SMTP_USER"], os.environ.get("MG_SMTP_PASS", ""))
        s.send_message(m)


NOTIFIERS = [lambda url, p: post_webhook(url, p)]


def notify_async(url, payload):
    def run():
        for n in NOTIFIERS:
            try:
                n(url, payload)
            except Exception as e:
                print(f"[alerts] notifier failed: {e!r}", flush=True)
    threading.Thread(target=run, daemon=True).start()


def set_status(conn, alert_id, status, user):
    if status not in ("ack", "closed", "open"):
        raise ValueError("status must be ack, closed or open")
    now = db.utcnow()
    if status == "ack":
        conn.execute("UPDATE alerts SET status='ack', acked_by=?, acked_at=? WHERE id=?", (user, now, alert_id))
    elif status == "closed":
        conn.execute("UPDATE alerts SET status='closed', closed_at=?, acked_by=COALESCE(acked_by, ?) WHERE id=?", (now, user, alert_id))
    else:
        conn.execute("UPDATE alerts SET status='open', closed_at=NULL WHERE id=?", (alert_id,))
