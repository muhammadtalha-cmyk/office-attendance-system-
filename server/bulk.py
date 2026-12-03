"""Bulk enrolment from a folder of photos and/or a CSV. Same quality gate and duplicate-face refusal as the web form
(admin override = force=True). Used by `manage.py enroll-bulk` (and unit-tested with the fake engine).

Folder layouts (mix freely):
    dir/talha.jpeg                      -> person "talha"        (employee code auto-generated)
    dir/Ali Khan/1.jpg, 2.jpg           -> person "Ali Khan"     (several photos = better)
    dir/CS-101__Ali Khan/1.jpg          -> code "CS-101", name "Ali Khan"
    dir/CS-101__Ali Khan.jpg            -> same, single photo
CSV (header row): employee_code,name,department,email,phone,photos    (photos = file names relative to the CSV, '|' separated)
"""
import csv
import os

from . import db

EXTS = {".jpg", ".jpeg", ".png", ".webp", ".bmp"}


def split_name(stem):
    if "__" in stem:
        code, name = stem.split("__", 1)
        return code.strip(), name.strip()
    return None, stem.strip()


def scan_folder(folder):
    items = []   # dict(code, name, files, extra)
    for entry in sorted(os.listdir(folder)):
        full = os.path.join(folder, entry)
        if entry.startswith(".") or entry.lower().endswith((".txt", ".csv")):
            continue
        if os.path.isdir(full):
            files = [os.path.join(full, f) for f in sorted(os.listdir(full)) if os.path.splitext(f)[1].lower() in EXTS]
            if files:
                items.append({"code": split_name(entry)[0], "name": split_name(entry)[1], "files": files})
        elif os.path.splitext(entry)[1].lower() in EXTS:
            code, name = split_name(os.path.splitext(entry)[0])
            items.append({"code": code, "name": name, "files": [full]})
    return items


def scan_csv(path):
    base, items = os.path.dirname(os.path.abspath(path)), []
    with open(path, newline="", encoding="utf-8-sig") as f:
        for r in csv.DictReader(f):
            files = [os.path.join(base, p.strip()) for p in (r.get("photos") or "").split("|") if p.strip()]
            if r.get("name") and files:
                items.append({"code": (r.get("employee_code") or "").strip() or None, "name": r["name"].strip(), "files": files,
                              "department": (r.get("department") or "").strip(), "email": (r.get("email") or "").strip(),
                              "phone": (r.get("phone") or "").strip()})
    return items


def enroll(conn, svc, items, office_id, force=False, log=print):
    """-> dict(people, photos, skipped)"""
    cfg = db.get_settings(conn, office_id, fresh=True)
    people = photos = skipped = 0
    for it in items:
        code, name = it["code"], it["name"]
        # (no "? != ''" tricks: PostgreSQL cannot infer a parameter type from a bare literal comparison)
        if code:
            row = conn.one("SELECT id FROM people WHERE employee_code=? OR (name=? AND kind IN ('employee','visitor'))", (code, name))
        else:
            row = conn.one("SELECT id FROM people WHERE name=? AND kind IN ('employee','visitor')", (name,))
        if row:
            pid, created = row["id"], False
        else:
            if not code:
                n = conn.scalar("SELECT COUNT(*) FROM people") + 1
                code = f"AUTO-{n:04d}"
                while conn.one("SELECT 1 FROM people WHERE employee_code=?", (code,)):
                    n += 1
                    code = f"AUTO-{n:04d}"
            pid = conn.insert("INSERT INTO people(office_id, kind, employee_code, name, department, email, phone, created_at)"
                              " VALUES(?,?,?,?,?,?,?,?)", (office_id, "employee", code, name, it.get("department", ""),
                                                           it.get("email", ""), it.get("phone", ""), db.utcnow()))
            created = True
        blobs = []
        for fpath in it["files"]:
            with open(fpath, "rb") as fh:
                blobs.append((os.path.basename(fpath), fh.read()))
        results = svc.add_photos(conn, pid, blobs, force=force, cfg=cfg)
        good = sum(1 for r in results if r[1])
        for fname, ok, msg in results:
            log(f"  [{'OK' if ok else 'SKIP'}] {name} / {fname}: {msg}")
        photos += good
        skipped += len(results) - good
        if good:
            people += 1
        elif created:                      # nothing usable: do not leave an unrecognisable empty person behind
            conn.execute("DELETE FROM people WHERE id=?", (pid,))
    return {"people": people, "photos": photos, "skipped": skipped}
