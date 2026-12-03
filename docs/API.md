# REST API v1

Generated from `/api/v1/openapi.json` by `scripts/gen_api_doc.py` - do not edit by hand.
Interactive list: `GET /api/v1/docs`. Machine-readable: `GET /api/v1/openapi.json` (OpenAPI 3.0.3).

## Conventions

* **Auth:** `Authorization: Bearer mgt_...` (create tokens in the UI: *API tokens*, or `POST /api/v1/tokens`) or the UI session cookie (then writes also need the `X-CSRF-Token` header). Tokens are stored hashed and shown once.
* **Roles:** `admin` = everything, all offices. `manager` = read/write inside assigned offices. `viewer` = read-only inside assigned offices. Anything outside your offices answers **404** (existence is not revealed); a read-only role answers **403** on writes.
* **Errors:** always `{"error": {"code", "message", "details"}}` with the HTTP status (400 bad_request / 401 unauthorized / 403 forbidden / 404 not_found / 409 conflict / 429 rate_limited / 503 unavailable).
* **Lists:** `?limit=` (max 200, default 50) and `?cursor=<id>` -> `{"items": [...], "next_cursor": id|null}`; newest first.
* **Times** are ISO-8601 UTC. **Days** (`YYYY-MM-DD`) are in the office's time zone. `PUT` is idempotent.
* Camera source URLs are never returned; only a masked form (`rtsp://***@host/path`).
* The internal pipeline endpoints (`/api/internal/*`, `/recognize`) are localhost + shared-token only and deliberately **not** documented here (see `docs/ARCHITECTURE.md`).

## alerts

| Method | Path | Description | Body / query |
|---|---|---|---|
| `GET` | `/api/v1/alerts` | Alerts | query: `office_id`, `status`, `limit`, `cursor` |
| `POST` | `/api/v1/alerts/{aid}/ack` | Acknowledge an alert |  |
| `POST` | `/api/v1/alerts/{aid}/close` | Close an alert |  |

## attendance

| Method | Path | Description | Body / query |
|---|---|---|---|
| `GET` | `/api/v1/attendance` | Attendance rows | query: `office_id`, `from`, `to`, `person_id`, `limit`, `cursor` |
| `PUT` | `/api/v1/attendance` | Manual mark (idempotent per person/office/day). A reason is required and audited. | body: `day`, `office_id`, `person_id`, `reason`, `status` |
| `GET` | `/api/v1/attendance.csv` | Attendance export (CSV) | query: `office_id`, `from`, `to` |
| `DELETE` | `/api/v1/attendance/{aid}` | Delete an attendance row (audited) |  |

## audit

| Method | Path | Description | Body / query |
|---|---|---|---|
| `GET` | `/api/v1/audit` | Audit log | query: `limit`, `cursor` |

## cameras

| Method | Path | Description | Body / query |
|---|---|---|---|
| `GET` | `/api/v1/cameras` | List cameras (source URLs are masked) | query: `office_id` |
| `POST` | `/api/v1/cameras` | Add a camera (live, no restart) | body: `code`, `enabled`, `fps`, `loop_file`, `motion`, `name`, `office_id`, `record_enabled`, `role`, `src`, `width` |
| `DELETE` | `/api/v1/cameras/{cid}` | Delete a camera |  |
| `GET` | `/api/v1/cameras/{cid}` | Get a camera |  |
| `PUT` | `/api/v1/cameras/{cid}` | Update a camera (idempotent; only that camera restarts) | body: `enabled`, `fps`, `loop_file`, `motion`, `name`, `record_enabled`, `role`, `src`, `width` |
| `GET` | `/api/v1/cameras/{cid}/snapshot` | Latest live snapshot (JPEG) |  |
| `POST` | `/api/v1/cameras/{cid}/test` | Test the connection (grabs one frame) |  |

## clips

| Method | Path | Description | Body / query |
|---|---|---|---|
| `POST` | `/api/v1/cameras/{cid}/clips` | Request an event clip [t-pre, t+post] | body: `at`, `post`, `pre` |
| `GET` | `/api/v1/cameras/{cid}/playlist` | Buffer segments covering a time | query: `at`, `span` |
| `GET` | `/api/v1/clips` | Event clips | query: `camera_id` |
| `GET` | `/api/v1/clips/{clip_id}/stream` | Stream a ready clip (HTTP Range supported) |  |

## kpis

| Method | Path | Description | Body / query |
|---|---|---|---|
| `GET` | `/api/v1/kpis` | Office KPIs for a date range | query: `office_id`, `from`, `to` |

## offices

| Method | Path | Description | Body / query |
|---|---|---|---|
| `GET` | `/api/v1/offices` | List offices you can see |  |
| `POST` | `/api/v1/offices` | Create an office | body: `address`, `code`, `name`, `timezone` |
| `GET` | `/api/v1/offices/{oid}` | Get an office |  |
| `PUT` | `/api/v1/offices/{oid}` | Update an office (idempotent) | body: `active`, `address`, `name`, `timezone` |
| `GET` | `/api/v1/offices/{oid}/settings` | Office settings (typed) |  |
| `PUT` | `/api/v1/offices/{oid}/settings` | Change office settings (partial, idempotent) | body: `<setting>` |

## people

| Method | Path | Description | Body / query |
|---|---|---|---|
| `GET` | `/api/v1/people` | List people (employees, visitors; unknowns via /unknowns) | query: `q`, `kind`, `office_id`, `active`, `limit`, `cursor` |
| `POST` | `/api/v1/people` | Create a person (upload photos at /people/{id}/photos) | body: `department`, `email`, `employee_code`, `kind`, `name`, `office_id`, `phone` |
| `DELETE` | `/api/v1/people/{pid}` | Delete a person and all their records |  |
| `GET` | `/api/v1/people/{pid}` | Get a person |  |
| `PUT` | `/api/v1/people/{pid}` | Update a person (idempotent) | body: `active`, `department`, `email`, `employee_code`, `name`, `phone` |
| `GET` | `/api/v1/people/{pid}/last-seen` | Where and when this person was last seen |  |
| `POST` | `/api/v1/people/{pid}/photos` | Enrol photos (multipart field 'photos'; ?force=1 overrides the duplicate-face refusal) |  |
| `GET` | `/api/v1/people/{pid}/trail` | Ordered sightings with camera, time, similarity, snapshot | query: `from`, `to`, `limit` |

## review

| Method | Path | Description | Body / query |
|---|---|---|---|
| `GET` | `/api/v1/review` | Unconfirmed / unknown faces awaiting review | query: `office_id` |
| `POST` | `/api/v1/review/{rid}/assign` | Assign a review item to a person (marks attendance) | body: `add_to_gallery`, `person_id` |
| `POST` | `/api/v1/review/{rid}/dismiss` | Dismiss a review item |  |

## sightings

| Method | Path | Description | Body / query |
|---|---|---|---|
| `GET` | `/api/v1/sightings` | Sightings (trail rows), newest first | query: `person_id`, `camera_id`, `from`, `to`, `limit`, `cursor` |

## tokens

| Method | Path | Description | Body / query |
|---|---|---|---|
| `GET` | `/api/v1/tokens` | Your API tokens (hashes are never returned) |  |
| `POST` | `/api/v1/tokens` | Create a token (the secret is shown ONCE) | body: `days`, `name` |
| `DELETE` | `/api/v1/tokens/{tid}` | Revoke a token |  |

## unknowns

| Method | Path | Description | Body / query |
|---|---|---|---|
| `GET` | `/api/v1/unknowns` | Unknown-person clusters |  |
| `DELETE` | `/api/v1/unknowns/{uid}` | Delete an unknown person |  |
| `POST` | `/api/v1/unknowns/{uid}/merge` | Merge this unknown INTO another unknown | body: `into` |
| `POST` | `/api/v1/unknowns/{uid}/promote` | Promote to a new person, or into an existing one (target_person_id) | body: `department`, `employee_code`, `kind`, `name`, `target_person_id` |

## users

| Method | Path | Description | Body / query |
|---|---|---|---|
| `GET` | `/api/v1/users` | List users |  |
| `POST` | `/api/v1/users` | Create a user | body: `offices`, `password`, `role`, `username` |
| `DELETE` | `/api/v1/users/{uid}` | Delete a user |  |
| `PUT` | `/api/v1/users/{uid}` | Change role / offices / active | body: `active`, `offices`, `role` |

## zones

| Method | Path | Description | Body / query |
|---|---|---|---|
| `GET` | `/api/v1/zones` | List zones of a camera | query: `camera_id` |
| `POST` | `/api/v1/zones` | Create a zone (normalised 0-1 geometry) | body: `active`, `alert_enabled`, `camera_id`, `direction`, `geometry`, `kind`, `name`, `rules` |
| `DELETE` | `/api/v1/zones/{zid}` | Delete a zone |  |
| `PUT` | `/api/v1/zones/{zid}` | Replace a zone (idempotent) | body: `geometry`, `kind`, `name` |
