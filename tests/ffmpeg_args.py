"""Python MIRROR of the ffmpeg command line that source.go + recorder.go build for a recording camera.
tests/test_recorder.py::test_go_source_contains_every_flag_of_the_mirror guards against the two drifting apart."""
import os

FLAGS_RECORD = ["-map", "0:v", "-c:v", "copy", "-f", "segment", "-segment_time", "-segment_format", "-reset_timestamps", "1",
                "-strftime", "-segment_atclocktime"]
FLAGS_PIPE = ["-vf", "-pix_fmt", "yuvj420p", "-q:v", "image2pipe", "mjpeg", "pipe:1"]


def build(src, rec_dir, seg=2, fps=10, width=320, loop=True, realtime=True, ffmpeg="ffmpeg", fmt="mp4"):
    a = [ffmpeg, "-hide_banner", "-loglevel", "error"]
    if realtime:
        a += ["-re"]
    if loop:
        a += ["-stream_loop", "-1"]
    a += ["-i", src]
    ext = ".ts" if fmt == "mpegts" else ".mp4"
    a += ["-map", "0:v", "-c:v", "copy", "-f", "segment", "-segment_time", str(seg), "-segment_format", fmt,
          "-reset_timestamps", "1", "-strftime", "1", "-segment_atclocktime", "1", os.path.join(rec_dir, "%Y%m%dT%H%M%SZ" + ext)]
    a += ["-map", "0:v", "-vf", f"fps={fps},scale={width}:-2", "-pix_fmt", "yuvj420p", "-q:v", "4", "-f", "image2pipe", "-c:v", "mjpeg", "pipe:1"]
    return a
