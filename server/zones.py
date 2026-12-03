"""Zones: validation, server-side rules, and the REFERENCE geometry (identical maths to zones.go, used by the tests).

Geometry is stored NORMALISED (0-1) so it survives resolution changes:
    area / restricted : {"points": [[x,y], ...]}                 (polygon, >= 3 points)
    line              : {"a": [x,y], "b": [x,y]}                  (segment)
Line direction: "a_to_b" means walking from the LEFT of the a->b vector to its RIGHT (cross-product sign) counts as 'in'.
The tracked point is the person's FOOT point = bottom-centre of the person box.
"""
from datetime import datetime

KINDS = ("area", "line", "restricted")
DIRECTIONS = ("left_to_right", "right_to_left")


def _pt(p):
    if not (isinstance(p, (list, tuple)) and len(p) == 2 and all(isinstance(v, (int, float)) and 0 <= v <= 1 for v in p)):
        raise ValueError("points must be [x, y] with 0 <= x, y <= 1")
    return [float(p[0]), float(p[1])]


def validate(kind, geometry, direction=None):
    if kind not in KINDS:
        raise ValueError("kind must be one of " + ", ".join(KINDS))
    g = geometry or {}
    if kind == "line":
        a, b = _pt(g.get("a")), _pt(g.get("b"))
        if a == b:
            raise ValueError("a line needs two different points")
        if direction not in DIRECTIONS:
            raise ValueError("a line needs a direction: " + " or ".join(DIRECTIONS))
        return {"a": a, "b": b}, direction
    pts = [_pt(p) for p in (g.get("points") or [])]
    if len(pts) < 3:
        raise ValueError("a zone polygon needs at least 3 points")
    if len(pts) > 64:
        raise ValueError("at most 64 points per zone")
    return {"points": pts}, None


def point_in_polygon(x, y, pts):
    inside, n, j = False, len(pts), len(pts) - 1
    for i in range(n):
        xi, yi, xj, yj = pts[i][0], pts[i][1], pts[j][0], pts[j][1]
        if (yi > y) != (yj > y) and x < (xj - xi) * (y - yi) / (yj - yi) + xi:
            inside = not inside
        j = i
    return inside


def side(a, b, p):
    """>0: p is on the left of a->b; <0: right; 0: on the line."""
    return (b[0] - a[0]) * (p[1] - a[1]) - (b[1] - a[1]) * (p[0] - a[0])


def crossing(a, b, prev, cur, direction, deadband=0.002):
    """'cross_in' | 'cross_out' | None for a foot point moving prev -> cur over the SEGMENT a-b.
    Both endpoints must be clearly (> deadband) on opposite sides (debounce against jitter on the line), and the
    movement must actually pass through the segment, not around its end."""
    s0, s1 = side(a, b, prev), side(a, b, cur)
    length = ((b[0] - a[0]) ** 2 + (b[1] - a[1]) ** 2) ** 0.5
    if abs(s0) / length <= deadband or abs(s1) / length <= deadband or (s0 > 0) == (s1 > 0):
        return None
    # movement segment must intersect the line segment
    t = (side(prev, cur, a), side(prev, cur, b))
    if (t[0] > 0) == (t[1] > 0):
        return None
    left_to_right = s0 > 0 and s1 < 0
    if direction == "left_to_right":
        return "cross_in" if left_to_right else "cross_out"
    return "cross_out" if left_to_right else "cross_in"


def check_restricted(zone, person, ts_local):
    """Server-side rules for a restricted zone. Returns None if the entry is allowed, else a reason string.
    rules: {"allowed_people":[id,...], "allowed_departments":[...], "hours":{"start":"HH:MM","end":"HH:MM"}}
    No rules at all = nobody is allowed. person None = not identified."""
    rules = zone["rules"] or {}
    ok_people, ok_dep = set(rules.get("allowed_people") or []), set(rules.get("allowed_departments") or [])
    hours = rules.get("hours") or {}
    if person is None:
        return "unidentified person"
    allowed = person["id"] in ok_people or (person["department"] and person["department"] in ok_dep)
    if not allowed:
        return "person is not on the allow-list"
    if hours.get("start") and hours.get("end"):
        hm = ts_local.strftime("%H:%M")
        if not (hours["start"] <= hm <= hours["end"]):
            return f"outside allowed hours {hours['start']}-{hours['end']}"
    return None


# ---------------------------------------------------------------- persistence (shared by the UI and the REST API)
import re as _re


def clean_rules(r):
    r = r or {}
    out = {}
    if r.get("allowed_people"):
        out["allowed_people"] = sorted({int(x) for x in r["allowed_people"]})
    if r.get("allowed_departments"):
        out["allowed_departments"] = sorted({str(x).strip() for x in r["allowed_departments"] if str(x).strip()})
    h = r.get("hours") or {}
    if h.get("start") or h.get("end"):
        if not (_re.fullmatch(r"([01]\d|2[0-3]):[0-5]\d", h.get("start", "")) and _re.fullmatch(r"([01]\d|2[0-3]):[0-5]\d", h.get("end", ""))):
            raise ValueError("hours must be HH:MM - HH:MM")
        out["hours"] = {"start": h["start"], "end": h["end"]}
    if r.get("dwell_s") not in (None, "", 0, "0"):
        d = float(r["dwell_s"])
        if d < 0 or d > 86400:
            raise ValueError("dwell seconds must be between 0 and 86400")
        out["dwell_s"] = d
    return out


def save(conn, camera_id, d, zone_id=None):
    """Create/update a zone from a dict {name, kind, geometry, direction, rules, alert_enabled, active}. -> zone id"""
    from . import cameras
    kind = d.get("kind")
    geom, direction = validate(kind, d.get("geometry"), d.get("direction"))
    rules = clean_rules(d.get("rules"))
    vals = ((d.get("name") or "").strip()[:80] or kind, kind, geom, direction, rules or None,
            bool(d.get("alert_enabled", kind == "restricted")), bool(d.get("active", True)))
    from . import db
    with conn:
        if zone_id:
            conn.execute("UPDATE zones SET name=?, kind=?, geometry=?, direction=?, rules=?, alert_enabled=?, active=? WHERE id=? AND camera_id=?",
                         vals + (zone_id, camera_id))
        else:
            zone_id = conn.insert("INSERT INTO zones(name, kind, geometry, direction, rules, alert_enabled, active, camera_id, created_at)"
                                  " VALUES(?,?,?,?,?,?,?,?,?)", vals + (camera_id, db.utcnow()))
        cameras.bump(conn, camera_id)
    return zone_id


def remove(conn, camera_id, zone_id):
    from . import cameras
    with conn:
        n = conn.execute("DELETE FROM zones WHERE id=? AND camera_id=?", (zone_id, camera_id)).rowcount
        cameras.bump(conn, camera_id)
    return n


def public(z):
    return {k: z[k] for k in z.keys()}
