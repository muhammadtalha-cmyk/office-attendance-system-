package main

import (
	"os"
	"path/filepath"
	"strings"
	"testing"
)

func TestDiffCameras(t *testing.T) {
	running := map[string]string{"a": "1", "b": "1", "c": "1"}
	want := map[string]string{"a": "1", "b": "2", "d": "1"}
	start, stop, restart := diffCameras(running, want)
	if len(start) != 1 || start[0] != "d" {
		t.Errorf("start %v, want [d]", start)
	}
	if len(stop) != 1 || stop[0] != "c" {
		t.Errorf("stop %v, want [c] (removed/disabled)", stop)
	}
	if len(restart) != 1 || restart[0] != "b" {
		t.Errorf("restart %v, want [b] (changed); unchanged camera a must not be touched", restart)
	}
}

func TestDiffCamerasNothingToDo(t *testing.T) {
	m := map[string]string{"a": "x", "b": "y"}
	s, p, r := diffCameras(m, map[string]string{"a": "x", "b": "y"})
	if len(s)+len(p)+len(r) != 0 {
		t.Errorf("identical config must change nothing: %v %v %v", s, p, r)
	}
	s, p, r = diffCameras(map[string]string{}, map[string]string{})
	if len(s)+len(p)+len(r) != 0 {
		t.Error("empty sets must change nothing")
	}
}

func TestRecordArgs(t *testing.T) {
	dir := t.TempDir()
	g := &Global{RecDir: dir, SegSeconds: 10}
	c := &CamConfig{ID: "door", Record: true, RecSub: "main/door"}
	args := strings.Join(recordArgs(g, c, "mp4"), " ")
	for _, must := range []string{"-map 0:v", "-c:v copy", "-f segment", "-segment_time 10", "-segment_format mp4",
		"-reset_timestamps 1", "-strftime 1", "-segment_atclocktime 1", "%Y%m%dT%H%M%SZ.mp4"} {
		if !strings.Contains(args, must) {
			t.Errorf("record args lack %q: %s", must, args)
		}
	}
	if strings.Contains(args, "libx264") || strings.Contains(args, "-c:v mjpeg") {
		t.Error("recording must be a stream copy, never a re-encode")
	}
	if _, err := os.Stat(filepath.Join(dir, "main", "door")); err != nil {
		t.Error("the camera directory must be created")
	}
	if ts := strings.Join(recordArgs(g, c, "mpegts"), " "); !strings.Contains(ts, "-segment_format mpegts") || !strings.Contains(ts, ".ts") {
		t.Errorf("mpegts fallback wrong: %s", ts)
	}
	if recordArgs(g, &CamConfig{ID: "x", RecSub: "main/x"}, "mp4") != nil {
		t.Error("a camera with Record=false must keep the ORIGINAL command line (nil record args)")
	}
	if recordArgs(&Global{}, c, "mp4") != nil {
		t.Error("no recordings dir -> no recording")
	}
}
