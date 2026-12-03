#!/usr/bin/env python3
"""Accuracy guard (Priority A): replay the golden scenario on the CURRENT code and compare with the baseline recorded
from the ORIGINAL code. Identical statuses/people required; similarities within +-0.005.

    python tests/golden_test.py
"""
import json
import os
import sys
import tempfile

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, "golden"))


def diff(a, b, path, tol, out):
    if isinstance(a, dict) and isinstance(b, dict):
        for k in sorted(set(a) | set(b)):
            if k not in a or k not in b:
                out.append(f"{path}.{k}: missing on one side")
            else:
                diff(a[k], b[k], f"{path}.{k}", tol, out)
    elif isinstance(a, list) and isinstance(b, list):
        if len(a) != len(b):
            out.append(f"{path}: length {len(a)} != {len(b)}")
        for i, (x, y) in enumerate(zip(a, b)):
            diff(x, y, f"{path}[{i}]", tol, out)
    elif isinstance(a, float) and isinstance(b, (int, float)) and not isinstance(b, bool):
        if abs(a - b) > tol:
            out.append(f"{path}: {a} != {b}")
    elif a != b:
        out.append(f"{path}: {a!r} != {b!r}")


def compare():
    """-> (list of differences, baseline). Empty list = recognition behaviour identical to the original code."""
    from current_adapter import CurrentAdapter
    import scenario
    with open(os.path.join(HERE, "golden", "baseline.json")) as f:
        base = json.load(f)
    cur = json.loads(json.dumps(scenario.run(CurrentAdapter(tempfile.mkdtemp(prefix="golden_cur_")))))
    out = []
    for part in ("enrol", "steps", "attendance", "recognitions"):
        diff(base[part], cur[part], part, 0.005, out)
    return out, base


def main():
    out, base = compare()
    if out:
        print("GOLDEN FAILED - recognition behaviour changed:")
        for line in out[:40]:
            print("  ", line)
        sys.exit(1)
    print(f"GOLDEN OK: {len(base['steps'])} decisions, {len(base['attendance'])} attendance rows, "
          f"{len(base['recognitions'])} log rows identical to the original code")


if __name__ == "__main__":
    main()
