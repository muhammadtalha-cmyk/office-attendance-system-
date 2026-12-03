-- Sightings / trails, last-seen, zone events, unknown clusters, alerts.

CREATE TABLE sightings (
    id {BPK},
    ts TIMESTAMPTZ NOT NULL,
    person_id INTEGER NOT NULL REFERENCES people(id) ON DELETE CASCADE,
    camera_id INTEGER REFERENCES cameras(id) ON DELETE SET NULL,
    office_id INTEGER,
    zone_id INTEGER,
    track_id INTEGER,
    similarity DOUBLE PRECISION,
    snapshot TEXT,
    source TEXT NOT NULL,
    status TEXT
);
CREATE INDEX idx_sight_person ON sightings(person_id, ts DESC);
CREATE INDEX idx_sight_cam ON sightings(camera_id, ts DESC);
CREATE INDEX idx_sight_ts ON sightings(ts);

CREATE TABLE person_last_seen (
    person_id INTEGER PRIMARY KEY REFERENCES people(id) ON DELETE CASCADE,
    camera_id INTEGER,
    office_id INTEGER,
    ts TIMESTAMPTZ NOT NULL,
    zone_id INTEGER,
    snapshot TEXT
);

CREATE TABLE zone_events (
    id {BPK},
    ts TIMESTAMPTZ NOT NULL,
    camera_id INTEGER NOT NULL,
    zone_id INTEGER NOT NULL,
    person_id INTEGER,
    track_id INTEGER,
    event TEXT NOT NULL,
    snapshot TEXT
);
CREATE INDEX idx_zev_cam ON zone_events(camera_id, ts DESC);
CREATE INDEX idx_zev_track ON zone_events(camera_id, track_id);

CREATE TABLE unknown_clusters (
    person_id INTEGER PRIMARY KEY REFERENCES people(id) ON DELETE CASCADE,
    seq INTEGER NOT NULL,
    centroid BYTEA NOT NULL,
    member_count INTEGER NOT NULL,
    first_seen TIMESTAMPTZ NOT NULL,
    last_seen TIMESTAMPTZ NOT NULL,
    best_snapshot TEXT,
    best_face_px INTEGER,
    expires_at TIMESTAMPTZ NOT NULL
);
CREATE INDEX idx_unk_expires ON unknown_clusters(expires_at);

CREATE TABLE unknown_embeddings (
    id {PK},
    person_id INTEGER NOT NULL REFERENCES people(id) ON DELETE CASCADE,
    embedding BYTEA NOT NULL,
    snapshot TEXT,
    camera_id INTEGER,
    ts TIMESTAMPTZ NOT NULL,
    face_px INTEGER,
    det_score DOUBLE PRECISION
);
CREATE INDEX idx_unkemb_person ON unknown_embeddings(person_id);

CREATE TABLE alerts (
    id {PK},
    ts TIMESTAMPTZ NOT NULL,
    office_id INTEGER NOT NULL REFERENCES offices(id) ON DELETE CASCADE,
    camera_id INTEGER,
    zone_id INTEGER,
    person_id INTEGER,
    kind TEXT NOT NULL,
    severity TEXT NOT NULL DEFAULT 'warning',
    status TEXT NOT NULL DEFAULT 'open',
    clip_id INTEGER,
    snapshot TEXT,
    details JSONB,
    dedupe_key TEXT,
    acked_by TEXT,
    acked_at TIMESTAMPTZ,
    closed_at TIMESTAMPTZ
);
CREATE INDEX idx_alerts_office ON alerts(office_id, status, ts DESC);
CREATE INDEX idx_alerts_dedupe ON alerts(dedupe_key, ts DESC);
