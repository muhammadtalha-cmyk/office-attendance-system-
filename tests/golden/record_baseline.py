#!/usr/bin/env python3
"""Record tests/golden/baseline.json from the ORIGINAL code (a checkout of the pristine zip).

    git worktree add /tmp/legacy <first-commit>      # or unzip the original motiongate-attendance.zip
    python tests/golden/record_baseline.py --legacy-root /tmp/legacy

Run it ONCE, before any recognition-related change is accepted. tests/golden_test.py then compares the
current code against this file after every phase.
"""
import argparse
import json
import os
import sys
import tempfile

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--legacy-root", required=True)
    ap.add_argument("--out", default=os.path.join(HERE, "baseline.json"))
    a = ap.parse_args()
    from legacy_adapter import LegacyAdapter
    import scenario
    ad = LegacyAdapter(os.path.abspath(a.legacy_root), tempfile.mkdtemp(prefix="golden_legacy_"))
    trace = scenario.run(ad)
    with open(a.out, "w") as f:
        json.dump(trace, f, indent=1, sort_keys=True)
    st = {}
    for s in trace["steps"]:
        st[s["status"]] = st.get(s["status"], 0) + 1
    print(f"recorded {len(trace['steps'])} steps, {len(trace['attendance'])} attendance rows -> {a.out}\nstatus histogram: {st}")


if __name__ == "__main__":
    main()
