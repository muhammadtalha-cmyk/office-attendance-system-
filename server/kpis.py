"""Office KPIs (API + dashboard). Everything is computed in the OFFICE time zone from stored UTC times."""
from collections import defaultdict
from datetime import datetime, time as dtime, timedelta

from . import db, reports


def _bounds(d1, d2, tz):
    return (datetime.combine(d1, dtime.min, tzinfo=tz).astimezone(db.UTC),
            datetime.combine(d2 + timedelta(days=1), dtime.min, tzinfo=tz).astimezone(db.UTC))


def _hm(minutes):
    return None if minutes is None else f"{int(minutes) // 60:02d}:{int(minutes) % 60:02d}"


def now_summary(conn, office, cfg):
    tz, oid = db.tz_of(office["timezone"]), office["id"]
    day = reports.today_in(tz)
    counts = reports.day_counts(conn, oid, day)
    mins = int(cfg.get("auto_checkout_after") or 0)
    where, params = "office_id=? AND day=? AND status IN ('present','late') AND last_out IS NULL AND first_in IS NOT NULL", [oid, day]
    if mins > 0:
        where += " AND last_seen >= ?"
        params.append(db.utcnow() - timedelta(minutes=mins))
    start, _ = _bounds(day, day, tz)
    return {"headcount_now": conn.scalar(f"SELECT COUNT(*) FROM attendance WHERE {where}", params), **counts,
            "unknown_today": conn.scalar("SELECT COUNT(*) FROM unknown_clusters u JOIN people p ON p.id=u.person_id "
                                         "WHERE p.office_id=? AND u.last_seen >= ?", (oid, start)),
            "open_alerts": conn.scalar("SELECT COUNT(*) FROM alerts WHERE office_id=? AND status='open'", (oid,)),
            "cameras_online": conn.scalar("SELECT COUNT(*) FROM cameras WHERE office_id=? AND enabled=TRUE AND status='online'", (oid,)),
            "cameras_total": conn.scalar("SELECT COUNT(*) FROM cameras WHERE office_id=? AND enabled=TRUE", (oid,))}


def compute(conn, office, cfg, d1, d2, now=None):
    tz, oid = db.tz_of(office["timezone"]), office["id"]
    t0, t1 = _bounds(d1, d2, tz)
    now = now or db.utcnow()
    out = {"office_id": oid, "from": d1.isoformat(), "to": d2.isoformat(), "timezone": office["timezone"]}

    # ---- attendance-derived
    rows = conn.all("SELECT a.person_id, a.day, a.status, a.first_in, a.last_out, a.last_seen, p.name FROM attendance a "
                    "JOIN people p ON p.id=a.person_id WHERE a.office_id=? AND a.day BETWEEN ? AND ?", (oid, d1, d2))
    attended = [r for r in rows if r["status"] in ("present", "late") and r["first_in"]]
    on_time = sum(1 for r in attended if r["status"] == "present")
    arr = [(lambda t: t.hour * 60 + t.minute)(r["first_in"].astimezone(tz)) for r in attended]
    dep = [(lambda t: t.hour * 60 + t.minute)(r["last_out"].astimezone(tz)) for r in attended if r["last_out"]]
    hours = defaultdict(float)
    for r in attended:
        end = r["last_out"] or r["last_seen"] or r["first_in"]
        if r["last_out"] is None and db.as_date(r["day"]) == reports.today_in(tz):
            end = now
        hours[r["person_id"]] += max(0.0, (end - r["first_in"]).total_seconds() / 3600.0)
    names = {r["person_id"]: r["name"] for r in rows}
    out.update(
        present=sum(1 for r in rows if r["status"] == "present"), late=sum(1 for r in rows if r["status"] == "late"),
        leave=sum(1 for r in rows if r["status"] == "leave"), attended_days=len(attended),
        on_time_rate=round(100.0 * on_time / len(attended), 1) if attended else None,
        avg_arrival=_hm(sum(arr) / len(arr)) if arr else None, avg_departure=_hm(sum(dep) / len(dep)) if dep else None,
        hours_on_site=sorted(({"person_id": k, "name": names.get(k), "hours": round(v, 2)} for k, v in hours.items()),
                             key=lambda x: -x["hours"])[:50],
        avg_hours_per_day=round(sum(hours.values()) / len(attended), 2) if attended else None)
    out["today"] = now_summary(conn, office, cfg)

    # ---- entries / exits per local hour (today): attendance first_in/last_out + line crossings
    today = reports.today_in(tz)
    ts0, ts1 = _bounds(today, today, tz)
    ent, ext = [0] * 24, [0] * 24
    for r in conn.all("SELECT first_in, last_out FROM attendance WHERE office_id=? AND day=?", (oid, today)):
        if r["first_in"]:
            ent[r["first_in"].astimezone(tz).hour] += 1
        if r["last_out"]:
            ext[r["last_out"].astimezone(tz).hour] += 1
    cin, cout = [0] * 24, [0] * 24
    for r in conn.all("SELECT e.ts, e.event FROM zone_events e JOIN cameras c ON c.id=e.camera_id WHERE c.office_id=? "
                      "AND e.event IN ('cross_in','cross_out') AND e.ts >= ? AND e.ts < ?", (oid, ts0, ts1)):
        (cin if r["event"] == "cross_in" else cout)[r["ts"].astimezone(tz).hour] += 1
    out["hourly_today"] = {"entries": ent, "exits": ext, "line_in": cin, "line_out": cout}

    # ---- average dwell per zone (enter -> exit of the same track)
    open_at, dwell = {}, defaultdict(list)
    for r in conn.all("SELECT e.zone_id, e.track_id, e.camera_id, e.event, e.ts FROM zone_events e JOIN cameras c ON c.id=e.camera_id "
                      "WHERE c.office_id=? AND e.event IN ('enter','exit') AND e.ts >= ? AND e.ts < ? ORDER BY e.ts LIMIT 50000",
                      (oid, t0, t1)):
        k = (r["zone_id"], r["camera_id"], r["track_id"])
        if r["event"] == "enter":
            open_at[k] = r["ts"]
        elif k in open_at:
            dwell[r["zone_id"]].append((r["ts"] - open_at.pop(k)).total_seconds())
    zn = {z["id"]: z["name"] for z in conn.all("SELECT z.id, z.name FROM zones z JOIN cameras c ON c.id=z.camera_id WHERE c.office_id=?", (oid,))}
    out["zone_dwell"] = [{"zone_id": k, "zone": zn.get(k), "visits": len(v), "avg_seconds": round(sum(v) / len(v), 1)} for k, v in dwell.items()]

    # ---- unknowns, cameras, recognition quality, alerts
    out["unknown_people"] = conn.scalar("SELECT COUNT(*) FROM unknown_clusters u JOIN people p ON p.id=u.person_id WHERE p.office_id=? "
                                        "AND u.last_seen >= ? AND u.first_seen < ?", (oid, t0, t1))
    out["unknown_top_cameras"] = [{"camera": r["name"], "sightings": r["n"]} for r in conn.all(
        "SELECT c.name, COUNT(*) n FROM sightings s JOIN people p ON p.id=s.person_id JOIN cameras c ON c.id=s.camera_id "
        "WHERE p.kind='unknown' AND s.office_id=? AND s.ts >= ? AND s.ts < ? GROUP BY c.name ORDER BY n DESC LIMIT 5", (oid, t0, t1))]
    up = conn.all("SELECT c.id, c.name, COALESCE(SUM(u.online_s),0) o, COALESCE(SUM(u.total_s),0) t FROM cameras c "
                  "LEFT JOIN camera_uptime u ON u.camera_id=c.id AND u.day BETWEEN ? AND ? WHERE c.office_id=? GROUP BY c.id, c.name",
                  (d1, d2, oid))
    out["camera_uptime"] = [{"camera_id": r["id"], "camera": r["name"], "uptime_pct": round(100.0 * r["o"] / r["t"], 1) if r["t"] > 0 else None} for r in up]
    q = {r["status"]: r["n"] for r in conn.all("SELECT status, COUNT(*) n FROM recognitions WHERE office_id=? AND ts >= ? AND ts < ? GROUP BY status", (oid, t0, t1))}
    good = sum(q.get(k, 0) for k in ("match", "already", "upgraded", "seen"))
    judged = good + q.get("review", 0) + q.get("unknown", 0)
    out["recognition_quality"] = {"counts": q, "matched_pct": round(100.0 * good / judged, 1) if judged else None,
                                  "review_pct": round(100.0 * q.get("review", 0) / judged, 1) if judged else None,
                                  "unknown_pct": round(100.0 * q.get("unknown", 0) / judged, 1) if judged else None}
    out["alerts_by_type"] = {r["kind"]: r["n"] for r in conn.all(
        "SELECT kind, COUNT(*) n FROM alerts WHERE office_id=? AND ts >= ? AND ts < ? GROUP BY kind", (oid, t0, t1))}

    # ---- busiest hours heat-map: distinct (person, day, hour) per weekday x hour, local time
    seen, grid = set(), [[0] * 24 for _ in range(7)]
    for r in conn.all("SELECT person_id, ts FROM sightings WHERE office_id=? AND ts >= ? AND ts < ? LIMIT 200000", (oid, t0, t1)):
        lt = r["ts"].astimezone(tz)
        k = (r["person_id"], lt.date(), lt.hour)
        if k not in seen:
            seen.add(k)
            grid[lt.weekday()][lt.hour] += 1
    out["busiest_hours"] = grid
    return out


def flat_rows(k):
    """KPI dict -> [(metric, value)] for CSV export."""
    rows = [(m, k.get(m)) for m in ("present", "late", "leave", "attended_days", "on_time_rate", "avg_arrival", "avg_departure",
                                    "avg_hours_per_day", "unknown_people")]
    rows += [(f"headcount_now", k["today"]["headcount_now"])]
    rows += [(f"hours_on_site:{h['name']}", h["hours"]) for h in k["hours_on_site"]]
    rows += [(f"zone_dwell_avg_s:{z['zone']}", z["avg_seconds"]) for z in k["zone_dwell"]]
    rows += [(f"camera_uptime_pct:{c['camera']}", c["uptime_pct"]) for c in k["camera_uptime"]]
    rows += [(f"alerts:{a}", n) for a, n in k["alerts_by_type"].items()]
    rows += [(f"recognition:{a}", n) for a, n in k["recognition_quality"]["counts"].items()]
    return rows
