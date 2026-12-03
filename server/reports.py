"""Read-only queries behind the dashboard, weekly grid and reports (office-scoped, office-time-zone aware)."""
from datetime import date, datetime, time as dtime, timedelta

from . import db

DAY_FMT = "%Y-%m-%d"
ACTIVE_KINDS = "('employee','visitor')"


def parse_day(s, default=None):
    try:
        return datetime.strptime(s, DAY_FMT).date()
    except (TypeError, ValueError):
        return default or date.today()


def today_in(tz):
    return db.utcnow().astimezone(tz).date()


def monday_of(d):
    return d - timedelta(days=d.weekday())


def is_working(d, cfg):
    return d.weekday() in db.working_days(cfg)


def day_end(d, tz):
    return datetime.combine(d, dtime.max, tzinfo=tz)


def hhmm(dt, tz):
    return dt.astimezone(tz).strftime("%H:%M") if dt else ""


# ------------------------------------------------------------------ people filters
def person_where(f, office_id, alias="s"):
    """Home-office people (or people without a home office). f: q, department, kind, all."""
    where = [f"{alias}.kind IN {ACTIVE_KINDS}", f"({alias}.office_id = ? OR {alias}.office_id IS NULL)"]
    params = [office_id]
    if not f.get("all"):
        where.append(f"{alias}.active=TRUE")
    if f.get("q"):
        where.append(f"(LOWER({alias}.name) LIKE ? OR LOWER(COALESCE({alias}.employee_code,'')) LIKE ?)")
        params += [f"%{f['q'].lower()}%"] * 2
    if f.get("department"):
        where.append(f"{alias}.department=?")
        params.append(f["department"])
    if f.get("kind") in ("employee", "visitor"):
        where.append(f"{alias}.kind=?")
        params.append(f["kind"])
    return " AND ".join(where), params


def departments(conn, office_id):
    return [r[0] for r in conn.rows(
        "SELECT DISTINCT department FROM people WHERE department != '' AND (office_id=? OR office_id IS NULL) "
        "AND kind IN ('employee','visitor') ORDER BY department", (office_id,))]


REF_PHOTO = "(SELECT path FROM person_photos WHERE person_id = s.id ORDER BY id LIMIT 1)"


# ------------------------------------------------------------------ one day
def present_on(conn, office_id, day, f):
    where, params = ["a.office_id=?", "a.day=?", "a.status IN ('present','late')"], [office_id, day]
    if f.get("q"):
        where.append("(LOWER(s.name) LIKE ? OR LOWER(COALESCE(s.employee_code,'')) LIKE ?)")
        params += [f"%{f['q'].lower()}%"] * 2
    if f.get("department"):
        where.append("s.department=?")
        params.append(f["department"])
    return conn.all(
        f"SELECT a.*, s.name, s.employee_code, s.department, s.active, {REF_PHOTO} AS ref_photo "
        f"FROM attendance a JOIN people s ON s.id = a.person_id WHERE {' AND '.join(where)} ORDER BY a.first_in DESC", params)


def absent_on(conn, office_id, day, f, tz):
    w, p = person_where(f, office_id)
    return conn.all(
        f"SELECT s.*, {REF_PHOTO} AS ref_photo, "
        f"(SELECT status FROM attendance WHERE person_id=s.id AND office_id=? AND day=?) AS marked FROM people s "
        f"WHERE {w} AND s.created_at <= ? AND s.id NOT IN "
        f"(SELECT person_id FROM attendance WHERE office_id=? AND day=? AND status IN ('present','late')) ORDER BY s.name",
        [office_id, day] + p + [day_end(day, tz), office_id, day])


def day_counts(conn, office_id, day):
    enrolled = conn.scalar(f"SELECT COUNT(*) FROM people WHERE active=TRUE AND kind IN {ACTIVE_KINDS} "
                           "AND (office_id=? OR office_id IS NULL)", (office_id,))
    rows = conn.all("SELECT a.status, COUNT(*) c FROM attendance a JOIN people s ON s.id=a.person_id "
                    "WHERE a.office_id=? AND a.day=? AND s.active=TRUE GROUP BY a.status", (office_id, day))
    c = {r["status"]: r["c"] for r in rows}
    present, late = c.get("present", 0), c.get("late", 0)
    return {"enrolled": enrolled, "present": present, "late": late, "attended": present + late,
            "leave": c.get("leave", 0), "absent": max(0, enrolled - present - late - c.get("leave", 0))}


def trend(conn, office_id, end_day, n=7):
    days = [end_day - timedelta(days=i) for i in range(n - 1, -1, -1)]
    rows = conn.all("SELECT day, COUNT(*) c FROM attendance WHERE office_id=? AND status IN ('present','late') "
                    "AND day BETWEEN ? AND ? GROUP BY day", (office_id, days[0], days[-1]))
    m = {db.as_date(r["day"]): r["c"] for r in rows}
    return [{"day": d.strftime(DAY_FMT), "label": d.strftime("%a"), "count": m.get(d, 0)} for d in days]


# ------------------------------------------------------------------ weekly grid
def week_grid(conn, office_id, week_start, f, cfg, tz):
    days = [week_start + timedelta(days=i) for i in range(7)]
    today = today_in(tz)
    w, p = person_where(f, office_id)
    people = conn.all(f"SELECT s.id, s.name, s.employee_code, s.department, {REF_PHOTO} AS ref_photo "
                      f"FROM people s WHERE {w} ORDER BY s.name", p)
    rows = conn.all("SELECT person_id, day, status, first_in FROM attendance WHERE office_id=? AND day BETWEEN ? AND ?",
                    (office_id, days[0], days[-1]))
    att = {(r["person_id"], db.as_date(r["day"])): r for r in rows}
    grid = []
    for s in people:
        cells, got, due = [], 0, 0
        for d in days:
            r = att.get((s["id"], d))
            if r and r["status"] in ("present", "late"):
                state, tip = r["status"], hhmm(r["first_in"], tz)
                got += 1
                due += 1 if is_working(d, cfg) else 0
            elif r and r["status"] == "leave":
                state, tip = "off", "on leave"
            elif d > today:
                state, tip = "future", ""
            elif not is_working(d, cfg):
                state, tip = "off", "non-working day"
            else:
                state, tip = "absent", ""
                due += 1
            cells.append({"state": state, "tip": tip})
        grid.append({"student": s, "person": s, "cells": cells, "attended": got, "due": due})
    return days, grid


# ------------------------------------------------------------------ range report
def range_report(conn, office_id, d1, d2, f, cfg, tz):
    end = min(d2, today_in(tz))
    w, p = person_where(f, office_id)
    people = conn.all(f"SELECT s.id, s.name, s.employee_code, s.department, s.created_at FROM people s WHERE {w} ORDER BY s.name", p)
    rows = conn.all("SELECT person_id, status, COUNT(*) c FROM attendance WHERE office_id=? AND day BETWEEN ? AND ? "
                    "GROUP BY person_id, status", (office_id, d1, d2))
    cnt = {}
    for r in rows:
        cnt.setdefault(r["person_id"], {})[r["status"]] = r["c"]
    wd = db.working_days(cfg)
    out = []
    for s in people:
        start = max(d1, s["created_at"].astimezone(tz).date())
        due, d = 0, start
        while d <= end:
            due += 1 if d.weekday() in wd else 0
            d += timedelta(days=1)
        c = cnt.get(s["id"], {})
        present, late = c.get("present", 0), c.get("late", 0)
        attended = present + late
        out.append({"person": s, "due": due, "present": present, "late": late, "absent": max(0, due - attended - c.get("leave", 0)),
                    "pct": round(100.0 * min(attended, due) / due, 1) if due else None})
    return out


# ------------------------------------------------------------------ person detail
def person_history(conn, pid, limit=60):
    return conn.all("SELECT a.*, o.name AS office_name FROM attendance a JOIN offices o ON o.id=a.office_id "
                    "WHERE a.person_id=? ORDER BY a.day DESC LIMIT ?", (pid, limit))


def person_stats(conn, pid, office_id, cfg, tz, days=30):
    end = today_in(tz)
    start = end - timedelta(days=days - 1)
    s = conn.one("SELECT created_at FROM people WHERE id=?", (pid,))
    if s:
        start = max(start, s["created_at"].astimezone(tz).date())
    wd = db.working_days(cfg)
    due, d = 0, start
    while d <= end:
        due += 1 if d.weekday() in wd else 0
        d += timedelta(days=1)
    rows = conn.all("SELECT status, COUNT(*) c FROM attendance WHERE person_id=? AND office_id=? AND day BETWEEN ? AND ? "
                    "GROUP BY status", (pid, office_id, start, end))
    c = {r["status"]: r["c"] for r in rows}
    attended = c.get("present", 0) + c.get("late", 0)
    return {"days": days, "due": due, "present": c.get("present", 0), "late": c.get("late", 0),
            "absent": max(0, due - attended - c.get("leave", 0)),
            "pct": round(100.0 * min(attended, due) / due, 1) if due else None}
