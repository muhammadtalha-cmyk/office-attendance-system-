-- Cameras (per office), zones/lines (per camera), video clips.

CREATE TABLE cameras (
    id {PK},
    office_id INTEGER NOT NULL REFERENCES offices(id) ON DELETE CASCADE,
    code TEXT NOT NULL UNIQUE,
    name TEXT NOT NULL,
    role TEXT NOT NULL DEFAULT 'other',
    src_encrypted TEXT NOT NULL,
    fps INTEGER NOT NULL DEFAULT 15,
    width INTEGER NOT NULL DEFAULT 960,
    motion JSONB,
    enabled BOOLEAN NOT NULL DEFAULT TRUE,
    record_enabled BOOLEAN NOT NULL DEFAULT TRUE,
    loop_file BOOLEAN NOT NULL DEFAULT FALSE,
    status TEXT NOT NULL DEFAULT 'unknown',
    last_seen_at TIMESTAMPTZ,
    last_frame_at TIMESTAMPTZ,
    fps_actual DOUBLE PRECISION,
    snapshot_path TEXT,
    config_version INTEGER NOT NULL DEFAULT 1,
    created_at TIMESTAMPTZ NOT NULL
);
CREATE INDEX idx_cameras_office ON cameras(office_id);

CREATE TABLE zones (
    id {PK},
    camera_id INTEGER NOT NULL REFERENCES cameras(id) ON DELETE CASCADE,
    name TEXT NOT NULL,
    kind TEXT NOT NULL,
    geometry JSONB NOT NULL,
    direction TEXT,
    rules JSONB,
    alert_enabled BOOLEAN NOT NULL DEFAULT FALSE,
    active BOOLEAN NOT NULL DEFAULT TRUE,
    created_at TIMESTAMPTZ NOT NULL
);
CREATE INDEX idx_zones_camera ON zones(camera_id);

CREATE TABLE video_clips (
    id {PK},
    camera_id INTEGER NOT NULL REFERENCES cameras(id) ON DELETE CASCADE,
    start_ts TIMESTAMPTZ NOT NULL,
    end_ts TIMESTAMPTZ NOT NULL,
    path TEXT,
    reason TEXT NOT NULL DEFAULT 'manual',
    linked_kind TEXT,
    linked_id INTEGER,
    size_bytes BIGINT,
    expires_at TIMESTAMPTZ,
    status TEXT NOT NULL DEFAULT 'pending',
    error TEXT,
    created_at TIMESTAMPTZ NOT NULL
);
CREATE INDEX idx_clips_camera ON video_clips(camera_id, start_ts);
