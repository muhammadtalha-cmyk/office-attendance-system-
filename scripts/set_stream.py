#!/usr/bin/env python3
"""Test an RTSP URL (or video file) and save/update it as a camera for the running pipeline."""
import argparse
import os
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

from server import cameras, config, db  # noqa: E402, F401


def main():
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("url", help="rtsp:// URL or video file path")
    ap.add_argument("--code", default="gate")
    ap.add_argument("--name", default="Entrance")
    ap.add_argument("--role", default="entry")
    ap.add_argument("--width", type=int, default=960)
    ap.add_argument("--fps", type=int, default=15)
    ap.add_argument("--no-record", action="store_true")
    a = ap.parse_args()

    res = cameras.test_connection(a.url)
    if not res.get("ok"):
        print(f"FAIL: {res.get('error', 'connection failed')}")
        sys.exit(1)
    print(f"OK ({res.get('width')}x{res.get('height')}, {res.get('ms')} ms)")

    db.init_db()
    conn = db.connect()
    try:
        office_id = conn.scalar("SELECT MIN(id) FROM offices")
        existing = conn.one("SELECT id FROM cameras WHERE office_id=? AND code=?", (office_id, a.code))
        rec = not a.no_record
        if existing:
            cameras.update(conn, existing["id"], name=a.name, role=a.role, src=a.url,
                           fps=a.fps, width=a.width, enabled=True, record_enabled=rec)
        else:
            with conn:
                cameras.create(conn, office_id, a.code, a.name, a.role, a.url,
                               fps=a.fps, width=a.width, enabled=True, record=rec)
    finally:
        conn.close()
    print("Saved. The running pipeline picks this up within 10 seconds. Open http://localhost:8000/cameras")


if __name__ == "__main__":
    main()
