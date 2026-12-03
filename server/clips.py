"""Rolling video buffer + event clips (server side, files only - never in the Go frame loop; docs/DECISIONS.md D3).

Layout written by the single per-camera ffmpeg process (stream copy, NO re-encode, NO burned-in timestamp):
    recordings/<office_code>/<camera_code>/YYYYMMDDTHHMMSSZ.mp4        (UTC in the file name)
The newest file of a camera is still being written (an mp4 segment is only valid once closed): it is never listed
for playback, never exported, never deleted.
"""
import os
import shutil
import subprocess
import tempfile
from datetime import datetime, timedelta

from . import alerts, config, db

SEG_RE_FMT = "%Y%m%dT%H%M%SZ"
EXTS = (".mp4", ".mkv", ".ts")


def cam_dir(office_code, cam_code, root=None):
    return os.path.join(root or config.recordings_dir(), office_code, cam_code)


def parse_start(fn):
    base, ext = os.path.splitext(fn)
    if ext not in EXTS:
        return None
    try:
        return datetime.strptime(base, SEG_RE_FMT).replace(tzinfo=db.UTC)
    except ValueError:
        return None


def list_segments(directory):
    """[(start_ts, path, mtime)] oldest -> newest."""
    out = []
    try:
        names = os.listdir(directory)
    except OSError:
        return out
    for fn in names:
        t = parse_start(fn)
        if t:
            p = os.path.join(directory, fn)
            try:
                out.append((t, p, os.path.getmtime(p)))
            except OSError:
                pass
    return sorted(out)


_valid_cache = {}


def segment_ok(path, ffprobe="ffprobe"):
    """A segment that ffprobe cannot read is truncated (ffmpeg was killed mid-write: 'moov atom not found').
    Cached per (path, size, mtime). If ffprobe is missing we cannot check and assume the file is fine."""
    try:
        st = os.stat(path)
    except OSError:
        return False
    key = (path, st.st_size, int(st.st_mtime))
    if key in _valid_cache:
        return _valid_cache[key]
    try:
        r = subprocess.run([ffprobe, "-v", "error", "-show_entries", "format=duration", "-of", "csv=p=0", path],
                           capture_output=True, timeout=15)
        ok = r.returncode == 0 and not r.stderr.strip() and r.stdout.strip() not in (b"", b"N/A")
    except FileNotFoundError:
        return True
    except subprocess.TimeoutExpired:
        ok = False
    if len(_valid_cache) > 4000:
        _valid_cache.clear()
    _valid_cache[key] = ok
    return ok


def in_progress(segs, now_ts, seg_seconds):
    """The newest segment is being written iff it was touched recently."""
    if not segs:
        return None
    t, p, mt = segs[-1]
    return p if now_ts - mt < seg_seconds * 2.5 else None


def completed(segs, now_ts, seg_seconds, validate=False):
    """Segments that are finished (not the one being written) and, with validate=True, readable."""
    ip = in_progress(segs, now_ts, seg_seconds)
    out = [s for s in segs if s[1] != ip]
    return [s for s in out if segment_ok(s[1])] if validate else out


def covering(segs, start, end, seg_seconds):
    """Segments overlapping [start, end]. A segment covers [its start, next start) (last one: start + seg_seconds)."""
    out = []
    for i, (t, p, _) in enumerate(segs):
        nxt = segs[i + 1][0] if i + 1 < len(segs) else t + timedelta(seconds=seg_seconds)
        if t < end and nxt > start:
            out.append((t, p, nxt))
    return out


# ---------------------------------------------------------------- clips
def request_clip(conn, camera_id, ts, reason="manual", linked_kind=None, linked_id=None, pre=10, post=10):
    """Queue an export of [ts-pre, ts+post]. -> clip id (None when the camera does not record)."""
    cam = conn.one("SELECT record_enabled FROM cameras WHERE id=?", (camera_id,))
    if not cam or not cam["record_enabled"]:
        return None
    return conn.insert("INSERT INTO video_clips(camera_id, start_ts, end_ts, reason, linked_kind, linked_id, status, created_at)"
                       " VALUES(?,?,?,?,?,?,'pending',?)",
                       (camera_id, ts - timedelta(seconds=pre), ts + timedelta(seconds=post), reason, linked_kind, linked_id,
                        db.utcnow()))


alerts.clip_requester = request_clip


def _ffmpeg_concat(paths, out, ffmpeg="ffmpeg"):
    with tempfile.NamedTemporaryFile("w", suffix=".txt", delete=False) as f:
        for p in paths:
            f.write("file '" + p.replace("'", r"'\''") + "'\n")
        lst = f.name
    try:
        os.makedirs(os.path.dirname(out), exist_ok=True)
        r = subprocess.run([ffmpeg, "-hide_banner", "-loglevel", "error", "-y", "-f", "concat", "-safe", "0", "-i", lst,
                            "-c", "copy", "-movflags", "+faststart", out], capture_output=True, timeout=120)
        if r.returncode != 0:
            raise RuntimeError(r.stderr.decode(errors="replace")[-300:])
    finally:
        os.remove(lst)


def process_pending(conn, now=None, ffmpeg="ffmpeg"):
    """Export every pending clip whose window has fully been recorded. -> number exported"""
    now = now or db.utcnow()
    seg_s = config.get("SEG_SECONDS")
    done = 0
    for c in conn.all("SELECT v.*, cam.code AS cam_code, o.code AS office_code FROM video_clips v JOIN cameras cam ON cam.id=v.camera_id "
                      "JOIN offices o ON o.id=cam.office_id WHERE v.status='pending' ORDER BY v.id LIMIT 20"):
        if (now - c["end_ts"]).total_seconds() < seg_s * 1.5:
            continue                                            # the last covering segment is not closed yet
        segs = list_segments(cam_dir(c["office_code"], c["cam_code"]))
        cov = covering(completed(segs, now.timestamp(), seg_s, validate=True), c["start_ts"], c["end_ts"], seg_s)
        if not cov:
            if (now - c["end_ts"]).total_seconds() > seg_s * 4 + 30:
                conn.execute("UPDATE video_clips SET status='failed', error=? WHERE id=?",
                             ("no recording covers this period (buffer expired or recording off)", c["id"]))
            continue
        name = f"{cov[0][0]:%Y%m%dT%H%M%SZ}_{c['reason'].replace(':', '-')}_{c['id']}.mp4"
        out = os.path.join(config.clips_dir(), c["office_code"], c["cam_code"], name)
        try:
            _ffmpeg_concat([p for _, p, _ in cov], out, ffmpeg)
            conn.execute("UPDATE video_clips SET status='ready', path=?, size_bytes=?, expires_at=?, start_ts=?, end_ts=? WHERE id=?",
                         (os.path.relpath(out, config.clips_dir()), os.path.getsize(out),
                          now + timedelta(seconds=config.get("CLIP_RETENTION_SECONDS")), cov[0][0], cov[-1][2], c["id"]))
            done += 1
        except Exception as e:
            conn.execute("UPDATE video_clips SET status='failed', error=? WHERE id=?", (str(e)[:300], c["id"]))
    return done


# ---------------------------------------------------------------- janitor
def disk_low(path=None):
    p = path or config.recordings_dir()
    os.makedirs(p, exist_ok=True)
    return shutil.disk_usage(p).free < config.get("DISK_MIN_FREE_GB") * 1e9


def run_janitor(conn, now=None):
    """Delete expired buffer segments, expired clips and stale rows. Never touches the in-progress segment or one that a
    pending clip still needs. -> dict(segments, clips)"""
    now = now or db.utcnow()
    seg_s, keep_s = config.get("SEG_SECONDS"), config.get("BUFFER_SECONDS")
    cutoff = now - timedelta(seconds=keep_s + seg_s)
    pending = conn.all("SELECT camera_id, start_ts, end_ts FROM video_clips WHERE status='pending'")
    removed = 0
    for cam in conn.all("SELECT c.id, c.code, o.code AS office_code FROM cameras c JOIN offices o ON o.id=c.office_id"):
        segs = list_segments(cam_dir(cam["office_code"], cam["code"]))
        ip = in_progress(segs, now.timestamp(), seg_s)
        need = set()
        for pc in (p for p in pending if p["camera_id"] == cam["id"]):
            need.update(p for _, p, _ in covering(segs, pc["start_ts"], pc["end_ts"], seg_s))
        for t, p, mt in segs:
            if p == ip or p in need:
                continue
            stale = t < cutoff
            truncated = (not stale) and now.timestamp() - mt > seg_s * 3 and not segment_ok(p)   # crash leftovers
            if stale or truncated:
                try:
                    os.remove(p)
                    removed += 1
                except OSError:
                    pass
    clips = 0
    for c in conn.all("SELECT id, path FROM video_clips WHERE expires_at IS NOT NULL AND expires_at < ?", (now,)):
        if c["path"]:
            try:
                os.remove(os.path.join(config.clips_dir(), c["path"]))
            except OSError:
                pass
        conn.execute("DELETE FROM video_clips WHERE id=?", (c["id"],))
        clips += 1
    return {"segments": removed, "clips": clips}


# ---------------------------------------------------------------- playback
def playlist(conn, camera_id, at, span_s=60, now=None):
    """Completed buffer segments covering [at, at+span]."""
    cam = conn.one("SELECT c.code, o.code AS office_code FROM cameras c JOIN offices o ON o.id=c.office_id WHERE c.id=?", (camera_id,))
    if not cam:
        return []
    now = now or db.utcnow()
    seg_s = config.get("SEG_SECONDS")
    segs = completed(list_segments(cam_dir(cam["office_code"], cam["code"])), now.timestamp(), seg_s, validate=True)
    return [{"start": t.isoformat(), "end": n.isoformat(), "file": os.path.basename(p)}
            for t, p, n in covering(segs, at, at + timedelta(seconds=span_s), seg_s)]


def buffer_range(conn, camera_id, now=None):
    cam = conn.one("SELECT c.code, o.code AS office_code FROM cameras c JOIN offices o ON o.id=c.office_id WHERE c.id=?", (camera_id,))
    if not cam:
        return None
    segs = completed(list_segments(cam_dir(cam["office_code"], cam["code"])), (now or db.utcnow()).timestamp(), config.get("SEG_SECONDS"), validate=True)
    return {"from": segs[0][0].isoformat(), "to": segs[-1][0].isoformat(), "count": len(segs)} if segs else None


def segment_path(conn, camera_id, filename):
    """Resolve a segment file name safely (no path traversal) -> absolute path or None."""
    cam = conn.one("SELECT c.code, o.code AS office_code FROM cameras c JOIN offices o ON o.id=c.office_id WHERE c.id=?", (camera_id,))
    if not cam or os.path.basename(filename) != filename or parse_start(filename) is None:
        return None
    p = os.path.join(cam_dir(cam["office_code"], cam["code"]), filename)
    return p if os.path.isfile(p) else None


def mimetype(path):
    return {".mp4": "video/mp4", ".mkv": "video/x-matroska", ".ts": "video/mp2t"}.get(os.path.splitext(path)[1], "application/octet-stream")
