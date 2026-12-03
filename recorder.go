package main

import (
	"os"
	"path/filepath"
	"strconv"
)

// recordArgs returns the ffmpeg OUTPUT options that write the rolling buffer for one camera:
// stream copy (no re-encode), time-aligned segments named in UTC. They are added to the SAME ffmpeg process that
// decodes the MJPEG stream for the pipeline, so a camera still has exactly ONE RTSP connection and ONE decode.
// Returns nil when this camera is not recording (the original command line is then used unchanged).
//
// format is "mp4" or, for codecs that cannot be stream-copied into mp4, "mpegts" (see runSource).
// Note: with stream copy ffmpeg can only cut on key frames, so a segment lasts max(segment_time, camera GOP interval).
func recordArgs(g *Global, c *CamConfig, format string) []string {
	if !c.Record || g.RecDir == "" || c.RecSub == "" {
		return nil
	}
	dir := filepath.Join(g.RecDir, filepath.FromSlash(c.RecSub))
	if err := os.MkdirAll(dir, 0o755); err != nil {
		return nil
	}
	seg := g.SegSeconds
	if seg < 2 {
		seg = 10
	}
	ext := ".mp4"
	if format == "mpegts" {
		ext = ".ts"
	}
	return []string{
		"-map", "0:v", "-c:v", "copy",
		"-f", "segment", "-segment_time", strconv.Itoa(seg), "-segment_format", format,
		"-reset_timestamps", "1", "-strftime", "1", "-segment_atclocktime", "1",
		filepath.Join(dir, "%Y%m%dT%H%M%SZ"+ext),
	}
}
