"""Integration test with REAL ffmpeg/ffprobe: two looped cameras write the rolling buffer through the same command the Go
pipeline builds; we then check names, spacing, the janitor (never touches the in-progress or still-needed segment), clip
export (stream copy, playable), clip retention and truncated-segment handling."""
import os
import shutil
import subprocess
import tempfile
import time
import unittest
from datetime import timedelta

from helpers import HERE, ROOT, Env, utc

import ffmpeg_args
from server import clips, db

HAVE = bool(shutil.which("ffmpeg") and shutil.which("ffprobe"))
VIDEO = os.path.join(HERE, "fixtures", "video.mp4")


def read(name):
    with open(os.path.join(ROOT, name), encoding="utf-8") as f:
        return f.read()


def probe(path, entries="format=duration"):
    r = subprocess.run(["ffprobe", "-v", "error", "-show_entries", entries, "-of", "csv=p=0", path], capture_output=True, text=True)
    return r.stdout.strip(), r.stderr.strip()


class GoSourceMirror(unittest.TestCase):
    def test_go_source_contains_every_flag_of_the_mirror(self):
        src = "".join(read(f) for f in ("recorder.go", "source.go"))
        for tok in set(ffmpeg_args.FLAGS_RECORD + ffmpeg_args.FLAGS_PIPE):
            self.assertIn(f'"{tok}"', src, f"Go source no longer contains the ffmpeg token {tok!r}")
        self.assertIn('"TZ=UTC"', src, "segment names must be UTC")
        self.assertNotIn("libx264", src, "recording must never re-encode")
        self.assertIn("%Y%m%dT%H%M%SZ", src)

    def test_recording_off_keeps_the_original_command_line(self):
        s = read("source.go")
        self.assertIn('args = append(args, "-an")', s, "non-recording cameras keep the original '-an' output")
        self.assertIn("rec := recordArgs(g, c, recFmt)", s)


@unittest.skipUnless(HAVE, "ffmpeg/ffprobe not installed")
class RecorderIntegration(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.mkdtemp(prefix="gop_")
        cls.gop = os.path.join(cls.tmp, "gop.mp4")      # the fixture has ONE key frame; stream-copy needs a regular GOP like a real camera
        subprocess.run(["ffmpeg", "-hide_banner", "-loglevel", "error", "-y", "-i", VIDEO, "-c:v", "libx264", "-preset", "ultrafast",
                        "-g", "30", "-keyint_min", "30", "-sc_threshold", "0", "-an", "-t", "10", cls.gop], check=True)

    @classmethod
    def tearDownClass(cls):
        shutil.rmtree(cls.tmp, ignore_errors=True)

    def test_two_cameras_buffer_janitor_clip_and_retention(self):
        env = {"BUFFER_SECONDS": "6", "SEG_SECONDS": "2", "CLIP_RETENTION_SECONDS": "3"}
        with Env(extra_env=env) as e:
            c1, c2 = e.camera("cam1", "entry"), e.camera("cam2", "inside")
            rec = os.environ["MG_RECORDINGS_DIR"]
            procs = []
            for code in ("cam1", "cam2"):
                d = clips.cam_dir("main", code, rec)
                os.makedirs(d)
                procs.append(subprocess.Popen(ffmpeg_args.build(self.gop, d), stdin=subprocess.PIPE, stdout=subprocess.DEVNULL,
                                              stderr=subprocess.DEVNULL, env={**os.environ, "TZ": "UTC"}))
            try:
                time.sleep(17)
                now = db.utcnow()
                d1, d2 = clips.cam_dir("main", "cam1", rec), clips.cam_dir("main", "cam2", rec)
                s1, s2 = clips.list_segments(d1), clips.list_segments(d2)
                # --- names are UTC timestamps, recent, ~2 s apart, one directory per office/camera
                self.assertGreaterEqual(len(s1), 6); self.assertGreaterEqual(len(s2), 6)
                for t, p, _ in s1 + s2:
                    self.assertLess(abs((now - t).total_seconds()), 25, f"{p}: file name time must be real UTC time")
                gaps = [(b[0] - a[0]).total_seconds() for a, b in zip(s1, s1[1:])]
                self.assertTrue(all(1.0 <= g <= 4.0 for g in gaps), gaps)
                # --- the newest file is being written: never listed as completed
                newest = s1[-1][1]
                self.assertEqual(clips.in_progress(s1, now.timestamp(), 2), newest)
                self.assertNotIn(newest, [p for _, p, _ in clips.completed(s1, now.timestamp(), 2)])
                # --- a clip request for old footage: janitor must keep the segments it needs, delete other old ones
                clip_id = clips.request_clip(e.db, c1, now - timedelta(seconds=12), "test", pre=3, post=3)      # window [now-15, now-9]
                cutoff = now - timedelta(seconds=8)
                old1 = [p for t, p, _ in s1 if t < cutoff]
                old2 = [p for t, p, _ in s2 if t < cutoff]
                self.assertTrue(old1 and old2)
                needed = {p for _, p, _ in clips.covering(s1, now - timedelta(seconds=15), now - timedelta(seconds=9), 2)}
                self.assertTrue(needed)
                r = clips.run_janitor(e.db, now)
                self.assertGreater(r["segments"], 0)
                self.assertTrue(all(os.path.exists(p) for p in needed), "segments needed by a pending clip are protected")
                self.assertFalse(any(os.path.exists(p) for p in old2), "old buffer segments of the other camera are deleted")
                self.assertTrue(os.path.exists(newest), "the in-progress segment is never deleted")
                # --- export: stream copy, playable
                self.assertEqual(clips.process_pending(e.db, now), 1)
                v = e.db.one("SELECT * FROM video_clips WHERE id=?", (clip_id,))
                self.assertEqual(v["status"], "ready", v["error"])
                clip_path = os.path.join(os.environ["MG_CLIPS_DIR"], v["path"])
                dur, err = probe(clip_path)
                self.assertEqual(err, "")
                self.assertGreaterEqual(float(dur), 4.0, "pre+post window covered by the concatenated segments")
                frames, _ = probe(clip_path, "stream=nb_read_frames")
                self.assertTrue(subprocess.run(["ffprobe", "-v", "error", "-count_frames", "-select_streams", "v", "-show_entries",
                                                "stream=nb_read_frames,codec_name", "-of", "csv=p=0", clip_path], capture_output=True, text=True).stdout.startswith("h264"))
                # --- copied OUT of the buffer: survives its cleanup
                clips.run_janitor(e.db, now + timedelta(seconds=1))
                self.assertFalse(any(os.path.exists(p) for p in needed), "buffer segments go once the clip is exported")
                self.assertTrue(os.path.exists(clip_path), "the clip survives")
                # --- seek by time: playlist returns existing, completed segments
                pl = clips.playlist(e.db, c1, now - timedelta(seconds=4), 4, now)
                self.assertTrue(pl and all(os.path.exists(os.path.join(d1, s["file"])) for s in pl))
                self.assertIsNone(clips.segment_path(e.db, c1, "../cam2/" + os.path.basename(newest)), "no path traversal")
                self.assertIsNotNone(clips.segment_path(e.db, c1, os.path.basename(newest)))
            finally:
                for p in procs:
                    try:
                        p.stdin.write(b"q"); p.stdin.flush()
                    except Exception:
                        pass
                for p in procs:
                    try:
                        p.wait(timeout=10)
                    except subprocess.TimeoutExpired:
                        p.kill()
                    p.stdin.close()
            # --- after a graceful stop every segment is complete and valid
            for d in (d1, d2):
                for _, p, _ in clips.list_segments(d):
                    self.assertTrue(clips.segment_ok(p), p)
            # --- clip retention (CLIP_RETENTION_SECONDS=3): expired clip and file are removed
            clips.run_janitor(e.db, db.utcnow() + timedelta(seconds=10))
            self.assertEqual(e.db.scalar("SELECT COUNT(*) FROM video_clips"), 0)
            self.assertFalse(os.path.exists(clip_path))

    def test_truncated_segment_is_detected_and_never_exported(self):
        with Env(extra_env={"SEG_SECONDS": "2", "BUFFER_SECONDS": "60"}) as e:
            cam = e.camera("cam1", "entry")
            d = clips.cam_dir("main", "cam1", os.environ["MG_RECORDINGS_DIR"])
            os.makedirs(d)
            subprocess.run(["ffmpeg", "-hide_banner", "-loglevel", "error", "-y", "-i", self.gop, "-t", "2", "-c", "copy",
                            os.path.join(d, "20260302T100000Z.mp4")], check=True)
            good = os.path.join(d, "20260302T100000Z.mp4")
            bad = os.path.join(d, "20260302T100002Z.mp4")
            with open(good, "rb") as f, open(bad, "wb") as g:
                g.write(f.read()[:30000])                                  # ffmpeg killed mid-write: no moov atom
            newer = os.path.join(d, "20260302T100004Z.mp4")
            shutil.copy(good, newer)
            self.assertTrue(clips.segment_ok(good)); self.assertFalse(clips.segment_ok(bad))
            segs = clips.list_segments(d)
            ok = [p for _, p, _ in clips.completed(segs, time.time() + 3600, 2, validate=True)]
            self.assertEqual(sorted(os.path.basename(p) for p in ok), ["20260302T100000Z.mp4", "20260302T100004Z.mp4"])
            cid = clips.request_clip(e.db, cam, utc(2026, 3, 2, 10, 0, 3), "t", pre=3, post=3)
            self.assertEqual(clips.process_pending(e.db, utc(2026, 3, 2, 10, 5)), 1, "exports from the valid neighbours only")
            self.assertEqual(e.db.scalar("SELECT status FROM video_clips WHERE id=?", (cid,)), "ready")

    def test_clip_for_period_with_no_recording_fails_cleanly(self):
        with Env(extra_env={"SEG_SECONDS": "2"}) as e:
            cam = e.camera("cam1", "entry")
            cid = clips.request_clip(e.db, cam, utc(2026, 3, 2, 10), "t")
            self.assertEqual(clips.process_pending(e.db, utc(2026, 3, 2, 10, 5)), 0)
            v = e.db.one("SELECT * FROM video_clips WHERE id=?", (cid,))
            self.assertEqual(v["status"], "failed"); self.assertIn("no recording", v["error"])
            nr = e.camera("cam2", "entry", record=False)
            self.assertIsNone(clips.request_clip(e.db, nr, utc(2026, 3, 2, 10), "t"), "a non-recording camera creates no clip")


if __name__ == "__main__":
    unittest.main()


class JanitorSafetyUnit(unittest.TestCase):
    """Deterministic (no ffmpeg needed). With stream copy a segment lasts max(SEG_SECONDS, camera key-frame interval), so the file
    being written can be OLDER than the retention cut-off by name while still growing. It must survive; so must anything a
    pending clip export still needs; everything else past the window must go."""

    def make(self, d, name_age_s, mtime_age_s, now):
        t = now - timedelta(seconds=name_age_s)
        p = os.path.join(d, f"{t:%Y%m%dT%H%M%SZ}.mp4")
        with open(p, "wb") as f:
            f.write(b"x" * 100)
        os.utime(p, (now.timestamp() - mtime_age_s, now.timestamp() - mtime_age_s))
        return p

    def test_in_progress_and_needed_segments_survive_everything_else_expires(self):
        with Env(extra_env={"BUFFER_SECONDS": "0", "SEG_SECONDS": "2"}) as e:
            cam = e.camera("cam1", "entry")
            d = clips.cam_dir("main", "cam1", os.environ["MG_RECORDINGS_DIR"])
            os.makedirs(d)
            now = db.utcnow().replace(microsecond=0)
            old_a = self.make(d, 60, 60, now)
            needed = self.make(d, 40, 40, now)
            old_b = self.make(d, 20, 20, now)
            writing = self.make(d, 6, 0.5, now)          # started 6 s ago (long GOP) and still being written -> mtime is fresh
            e.db.insert("INSERT INTO video_clips(camera_id,start_ts,end_ts,reason,status,created_at) VALUES(?,?,?,?,?,?)",
                        (cam, now - timedelta(seconds=38), now - timedelta(seconds=36), "t", "pending", now))   # inside [T-40, T-20) only
            r = clips.run_janitor(e.db, now)
            self.assertFalse(os.path.exists(old_a)); self.assertFalse(os.path.exists(old_b))
            self.assertTrue(os.path.exists(needed), "referenced by a pending clip export")
            self.assertTrue(os.path.exists(writing), "currently being written")
            self.assertEqual(r["segments"], 2)

    def test_stale_newest_file_is_not_considered_in_progress(self):
        with Env(extra_env={"BUFFER_SECONDS": "0", "SEG_SECONDS": "2"}) as e:
            e.camera("cam1", "entry")
            d = clips.cam_dir("main", "cam1", os.environ["MG_RECORDINGS_DIR"])
            os.makedirs(d)
            now = db.utcnow().replace(microsecond=0)
            last = self.make(d, 60, 60, now)             # camera went away a minute ago: nothing is writing this any more
            clips.run_janitor(e.db, now)
            self.assertFalse(os.path.exists(last))
