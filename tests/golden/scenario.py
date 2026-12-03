"""Tree-agnostic golden scenario: drives an *adapter* through a fixed script and returns a trace.

The same script is run against (a) the ORIGINAL code, once, to record tests/golden/baseline.json and
(b) the CURRENT code on every phase (tests/golden_test.py). Any change in a recognition decision shows up as a diff.
It covers: strong/weak match, 2-sighting confirmation + window expiry, margin rule, threshold edges, quality gates,
no-face, multi-face choice, cooldown + snapshot upgrade, late rule edges, next day, deactivation and enrolment rules.
"""
import re
import time
from datetime import datetime, timedelta
from unittest import mock

from fake_engine import png


class Clock:
    def __init__(self, dt):
        self.dt = dt

    def set(self, dt):
        self.dt = dt

    @property
    def t(self):                       # what time.time() returns (naive-UTC datetime -> epoch)
        return (self.dt - datetime(1970, 1, 1)).total_seconds()


D0 = datetime(2026, 3, 2, 8, 50, 0)    # a Monday, office time == UTC in this scenario


def at(h, m, s=0, day=0):
    return D0.replace(hour=h, minute=m, second=s) + timedelta(days=day)


def run(ad):
    """ad: adapter (see legacy_adapter.py / current_adapter.py). Returns a JSON-serialisable trace."""
    clock = Clock(D0)
    trace = {"enrol": [], "steps": []}
    seq = [0]

    def step(label, img, when, cam="gate", track=1):
        clock.set(when)
        seq[0] += 1
        with mock.patch.object(time, "time", lambda: clock.t):
            r = ad.recognize(img, when, cam, track, seq[0])
        trace["steps"].append({
            "label": label, "t": when.strftime("%Y-%m-%d %H:%M:%S"), "status": r.get("status"),
            "name": r.get("name"), "closest": r.get("closest"), "resolved": bool(r.get("resolved")),
            "similarity": r.get("similarity"), "second": r.get("second"),
            "det_score": r.get("det_score"), "face_px": r.get("face_px")})

    def enrol(label, pid, blobs, force=False):
        res = ad.enrol(pid, blobs, force=force)
        out = []
        for fname, ok, msg in res:
            m = re.search(r"similarity ([0-9]+\.[0-9]+)", msg or "")
            out.append({"file": fname, "ok": bool(ok), "dup_sim": float(m.group(1)) if m else None,
                        "msg_kind": ("ok" if ok else ("dup" if "looks like" in msg else
                                     "noface" if "No face" in msg else "multi" if "More than one" in msg else
                                     "unclear" if "not clear" in msg else "other"))})
        trace["enrol"].append({"label": label, "results": out})

    # ---------------------------------------------------------------- people + enrolment
    A, B, D, E, F, G, H, I, P = (ad.add_person(c, n) for c, n in [
        ("E-A", "Alice"), ("E-B", "Bilal"), ("E-D", "Dina"), ("E-E", "Esra"), ("E-F", "Farid"),
        ("E-G", "Gul"), ("E-H", "Hamza"), ("E-I", "Iman"), ("E-P", "Parked")])
    enrol("A 2 photos", A, [("a1.png", png(1)), ("a2.png", png(1, 0, 260))])
    enrol("B", B, [("b.png", png(3))])
    enrol("D", D, [("d.png", png(5))])
    enrol("E", E, [("e.png", png(6))])
    enrol("F", F, [("f.png", png(8))])
    enrol("G", G, [("g.png", png(10))])
    enrol("H", H, [("h.png", png(12))])
    enrol("I", I, [("i.png", png(16))])
    enrol("P", P, [("p.png", png(18))])
    twin = ad.add_person("E-T", "Twin of A")
    enrol("twin refused (dup face)", twin, [("t.png", png(1))])
    enrol("twin forced", twin, [("t.png", png(1))], force=True)
    ad.delete_person(twin)
    enrol("no face", A, [("w.png", png(0, white=True))])
    enrol("two faces in photo", A, [("m.png", png(2, 0, 200, r=1))])
    enrol("unclear face (det .55)", A, [("u.png", png(2, 0, 200, r=55))])
    ad.deactivate(P)

    # ---------------------------------------------------------------- matching + attendance (Mon 2026-03-02)
    step("A strong -> match", png(1), at(8, 50, 0), track=1)
    step("A again +5s -> already, no new crop", png(1), at(8, 50, 5), track=1)
    step("A again +70s -> already, new crop", png(1), at(8, 51, 10), track=2)
    step("A larger face -> upgraded", png(1, 0, 400), at(8, 51, 20), track=2)
    step("B weak 65deg -> review", png(3, 65), at(8, 55, 0), track=3)
    step("B weak again within window -> confirmed", png(3, 65), at(8, 55, 10), track=3)
    step("stranger -> unknown", png(14), at(8, 56, 0), track=4)
    step("D/E 44deg -> margin -> unknown", png(5, 44), at(8, 57, 0), track=5)
    step("D/E 40deg -> match D", png(5, 40), at(8, 57, 5), track=5)
    step("E/D 46deg -> margin -> unknown", png(5, 46), at(8, 57, 10), track=6)
    step("F 69deg (cos .358) -> review", png(8, 69), at(8, 58, 0), track=7)
    step("F 70deg (cos .342) -> unknown", png(8, 70), at(8, 58, 5), track=7)
    step("H weak #1", png(12, 65), at(8, 59, 0), track=8)
    step("H weak #2 after window (25s) -> review again", png(12, 65), at(8, 59, 25), track=8)
    step("H weak #3 within window -> confirmed", png(12, 65), at(8, 59, 30), track=8)
    step("det .30 -> low_quality", png(1, 0, 200, r=30), at(9, 0, 0), track=9)
    step("tiny face -> low_quality", png(1, 0, 30), at(9, 0, 5), track=9)
    step("white -> no_face", png(0, white=True), at(9, 0, 10), track=9)
    step("two faces in crop -> centre face (Alice)", png(1, 0, 200, r=1), at(9, 0, 20), track=10)
    step("G at 09:15:00 exactly -> present", png(10), at(9, 15, 0), track=11)
    step("I at 09:15:01 -> late", png(16), at(9, 15, 1), track=12)
    step("deactivated person -> unknown", png(18), at(9, 20, 0), track=13)
    step("A next day -> match", png(1), at(8, 55, 0, day=1), track=14)
    step("camera 'lobby' (unseen code) still works", png(5), at(9, 30, 0, day=1), cam="lobby", track=15)

    trace["attendance"] = ad.attendance_rows()
    trace["recognitions"] = ad.recognition_rows()
    return trace
