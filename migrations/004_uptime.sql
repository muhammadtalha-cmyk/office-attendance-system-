-- Camera uptime accounting (seconds online / observed per camera per UTC day).
CREATE TABLE camera_uptime (
    camera_id INTEGER NOT NULL REFERENCES cameras(id) ON DELETE CASCADE,
    day DATE NOT NULL,
    online_s DOUBLE PRECISION NOT NULL DEFAULT 0,
    total_s DOUBLE PRECISION NOT NULL DEFAULT 0,
    PRIMARY KEY (camera_id, day)
);
