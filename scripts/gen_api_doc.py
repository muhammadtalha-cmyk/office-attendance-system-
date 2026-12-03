#!/usr/bin/env python3
"""Regenerates docs/API.md from the live OpenAPI document (so the doc cannot drift from the code).   python scripts/gen_api_doc.py"""
import os
import sys
import tempfile

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
sys.path.insert(0, os.path.join(ROOT, "tests"))
sys.path.insert(0, os.path.join(ROOT, "tests", "golden"))
from helpers import Env  # noqa: E402

with Env() as e:
    spec = e.new_client().get("/api/v1/openapi.json").get_json()

out = ["# REST API v1", "", "Generated from `/api/v1/openapi.json` by `scripts/gen_api_doc.py` - do not edit by hand.",
       "Interactive list: `GET /api/v1/docs`. Machine-readable: `GET /api/v1/openapi.json` (OpenAPI 3.0.3).", "",
       "## Conventions", "",
       "* **Auth:** `Authorization: Bearer mgt_...` (create tokens in the UI: *API tokens*, or `POST /api/v1/tokens`) or the UI session cookie "
       "(then writes also need the `X-CSRF-Token` header). Tokens are stored hashed and shown once.",
       "* **Roles:** `admin` = everything, all offices. `manager` = read/write inside assigned offices. `viewer` = read-only inside assigned offices. "
       "Anything outside your offices answers **404** (existence is not revealed); a read-only role answers **403** on writes.",
       "* **Errors:** always `{\"error\": {\"code\", \"message\", \"details\"}}` with the HTTP status (400 bad_request / 401 unauthorized / 403 forbidden / 404 not_found / 409 conflict / 429 rate_limited / 503 unavailable).",
       "* **Lists:** `?limit=` (max 200, default 50) and `?cursor=<id>` -> `{\"items\": [...], \"next_cursor\": id|null}`; newest first.",
       "* **Times** are ISO-8601 UTC. **Days** (`YYYY-MM-DD`) are in the office's time zone. `PUT` is idempotent.",
       "* Camera source URLs are never returned; only a masked form (`rtsp://***@host/path`).",
       "* The internal pipeline endpoints (`/api/internal/*`, `/recognize`) are localhost + shared-token only and deliberately **not** documented here (see `docs/ARCHITECTURE.md`).", ""]
by_tag = {}
for path, ops in spec["paths"].items():
    for method, op in ops.items():
        by_tag.setdefault(op["tags"][0], []).append((path, method, op))
for tag in sorted(by_tag):
    out += [f"## {tag}", "", "| Method | Path | Description | Body / query |", "|---|---|---|---|"]
    for path, method, op in sorted(by_tag[tag]):
        extra = []
        q = [p["name"] for p in op["parameters"] if p["in"] == "query"]
        if q:
            extra.append("query: " + ", ".join(f"`{n}`" for n in q))
        props = (op.get("requestBody", {}).get("content", {}).get("application/json", {}).get("schema", {}).get("properties", {}))
        if props:
            extra.append("body: " + ", ".join(f"`{k}`" for k in props))
        out.append(f"| `{method.upper()}` | `/api/v1{path}` | {op['summary']} | {'; '.join(extra)} |")
    out.append("")
with open(os.path.join(ROOT, "docs", "API.md"), "w", encoding="utf-8") as f:
    f.write("\n".join(out))
print("docs/API.md written:", sum(len(v) for v in by_tag.values()), "operations")
