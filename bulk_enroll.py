#!/usr/bin/env python3
"""Kept for compatibility. Bulk enrolment now lives in manage.py (folder AND CSV import, per-office):

    python manage.py enroll-bulk --dir tests/fixtures/enroll_photos [--csv people.csv] [--office main] [--force]

This wrapper simply forwards to it.   Run with the app venv:  .venv-app/bin/python bulk_enroll.py [options]
"""
import os
import sys

ROOT = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, ROOT)
import manage  # noqa: E402

if __name__ == "__main__":
    sys.argv = [sys.argv[0], "enroll-bulk"] + sys.argv[1:]
    manage.main()
