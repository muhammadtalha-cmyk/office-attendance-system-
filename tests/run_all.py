#!/usr/bin/env python3
"""Runs everything that can run on this machine and prints one summary:

    python tests/run_all.py                    # unit + integration + golden + smoke (+ Go checks when Go is installed)
    MG_TEST_DATABASE_URL=postgresql://... python tests/run_all.py     # the same suite against a REAL PostgreSQL

Go: if the `go` tool is present it runs `go vet ./... && go build ./... && go test ./...`; otherwise it runs the heuristic
scripts/golint_lite.py and says so (that is NOT a compile)."""
import os
import shutil
import subprocess
import sys
import time
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
sys.path.insert(0, HERE)


def main():
    t0 = time.time()
    backend = "PostgreSQL" if os.environ.get("MG_TEST_DATABASE_URL") else "SQLite (stand-in for PostgreSQL; see docs/DECISIONS.md D1)"
    print(f"== Python tests - database backend: {backend}")
    suite = unittest.defaultTestLoader.discover(HERE, pattern="test_*.py")
    suite.addTests(unittest.defaultTestLoader.discover(HERE, pattern="smoke_test.py"))
    res = unittest.TextTestRunner(verbosity=1).run(suite)
    ok = res.wasSuccessful()
    print(f"\n== Python: {res.testsRun} tests, {len(res.failures)} failures, {len(res.errors)} errors, {len(res.skipped)} skipped")
    print("== Go")
    if shutil.which("go"):
        for cmd in (["go", "vet", "./..."], ["go", "build", "./..."], ["go", "test", "./..."]):
            r = subprocess.run(cmd, cwd=ROOT)
            ok = ok and r.returncode == 0
            print(f"   {' '.join(cmd)}: {'ok' if r.returncode == 0 else 'FAILED'}")
    else:
        r = subprocess.run([sys.executable, os.path.join(ROOT, "scripts", "golint_lite.py"), ROOT])
        ok = ok and r.returncode == 0
        print("   !! `go` is not installed here: the Go code was NOT compiled or tested (heuristic check only).")
    print(f"\n{'ALL PASSED' if ok else 'FAILED'}  ({time.time() - t0:.0f}s)")
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
