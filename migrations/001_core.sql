-- Core: offices, settings, people + face gallery, attendance, recognition log, users, tokens, audit.
-- Dialect tokens: {PK} = auto-increment primary key, {BPK} = same for high-volume tables.

CREATE TABLE offices (
    id {PK},
    code TEXT NOT NULL UNIQUE,
    name TEXT NOT NULL,
    timezone TEXT NOT NULL DEFAULT 'UTC',
    address TEXT NOT NULL DEFAULT '',
    active BOOLEAN NOT NULL DEFAULT TRUE,
    created_at TIMESTAMPTZ NOT NULL
);

CREATE TABLE office_settings (
    office_id INTEGER NOT NULL REFERENCES offices(id) ON DELETE CASCADE,
    key TEXT NOT NULL,
    value TEXT NOT NULL,
    PRIMARY KEY (office_id, key)
);

CREATE TABLE settings (key TEXT PRIMARY KEY, value TEXT NOT NULL);
CREATE TABLE meta (key TEXT PRIMARY KEY, value TEXT NOT NULL);

CREATE TABLE people (
    id {PK},
    office_id INTEGER REFERENCES offices(id) ON DELETE SET NULL,
    kind TEXT NOT NULL DEFAULT 'employee',
    employee_code TEXT,
    name TEXT NOT NULL,
    department TEXT NOT NULL DEFAULT '',
    email TEXT NOT NULL DEFAULT '',
    phone TEXT NOT NULL DEFAULT '',
    attrs JSONB,
    active BOOLEAN NOT NULL DEFAULT TRUE,
    created_at TIMESTAMPTZ NOT NULL,
    promoted_from_unknown_id INTEGER
);
CREATE UNIQUE INDEX uq_people_code ON people(employee_code) WHERE employee_code IS NOT NULL;
CREATE INDEX idx_people_kind ON people(kind, active);

CREATE TABLE person_photos (
    id {PK},
    person_id INTEGER NOT NULL REFERENCES people(id) ON DELETE CASCADE,
    path TEXT NOT NULL,
    embedding BYTEA NOT NULL,
    det_score DOUBLE PRECISION,
    created_at TIMESTAMPTZ NOT NULL
);
CREATE INDEX idx_photos_person ON person_photos(person_id);

CREATE TABLE attendance (
    id {PK},
    person_id INTEGER NOT NULL REFERENCES people(id) ON DELETE CASCADE,
    office_id INTEGER NOT NULL REFERENCES offices(id) ON DELETE CASCADE,
    day DATE NOT NULL,
    first_in TIMESTAMPTZ,
    last_out TIMESTAMPTZ,
    last_seen TIMESTAMPTZ,
    status TEXT NOT NULL,
    method TEXT NOT NULL,
    first_in_camera TEXT,
    last_out_camera TEXT,
    similarity DOUBLE PRECISION,
    snapshot TEXT,
    face_px INTEGER,
    note TEXT,
    marked_by TEXT,
    UNIQUE (person_id, office_id, day)
);
CREATE INDEX idx_att_office_day ON attendance(office_id, day);

CREATE TABLE recognitions (
    id {BPK},
    ts TIMESTAMPTZ NOT NULL,
    office_id INTEGER,
    camera_id INTEGER,
    cam TEXT,
    track_id INTEGER,
    seq INTEGER,
    status TEXT NOT NULL,
    person_id INTEGER,
    candidate_id INTEGER,
    similarity DOUBLE PRECISION,
    second_best DOUBLE PRECISION,
    det_score DOUBLE PRECISION,
    face_px INTEGER,
    crop_path TEXT,
    resolved BOOLEAN NOT NULL DEFAULT FALSE
);
CREATE INDEX idx_rec_ts ON recognitions(ts);

CREATE TABLE users (
    id {PK},
    username TEXT NOT NULL UNIQUE,
    full_name TEXT NOT NULL DEFAULT '',
    password_hash TEXT NOT NULL,
    role TEXT NOT NULL DEFAULT 'viewer',
    active BOOLEAN NOT NULL DEFAULT TRUE,
    must_change BOOLEAN NOT NULL DEFAULT FALSE,
    created_at TIMESTAMPTZ NOT NULL,
    last_login TIMESTAMPTZ
);

CREATE TABLE user_offices (
    user_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    office_id INTEGER NOT NULL REFERENCES offices(id) ON DELETE CASCADE,
    PRIMARY KEY (user_id, office_id)
);

CREATE TABLE api_tokens (
    id {PK},
    user_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    name TEXT NOT NULL,
    token_hash TEXT NOT NULL UNIQUE,
    prefix TEXT NOT NULL,
    created_at TIMESTAMPTZ NOT NULL,
    last_used_at TIMESTAMPTZ,
    expires_at TIMESTAMPTZ,
    revoked BOOLEAN NOT NULL DEFAULT FALSE
);

CREATE TABLE audit_log (
    id {BPK},
    ts TIMESTAMPTZ NOT NULL,
    username TEXT,
    action TEXT NOT NULL,
    detail TEXT,
    office_id INTEGER
);
