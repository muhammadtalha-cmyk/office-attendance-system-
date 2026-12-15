package main

import (
	"bufio"
	"context"
	"fmt"
	"io"
	"log"
	"os"
	"os/exec"
	"strings"
	"time"
)

type Frame struct {
	Seq     uint64
	CamID   string
	TrackID int
	JPEG    []byte
	Reason  string
	Score   float64
	Tracks  string    // JSON list of {id,x,y,w,h} for confirmed moving objects
	At      time.Time // when this shot was queued (used to drop stale shots)
}

// runSource launches ffmpeg (decodes RTSP/file -> MJPEG on stdout) and emits frames.
// RTSP streams reconnect automatically; files end (or loop with -loop).
// With recording on, the SAME ffmpeg process also writes the rolling buffer (stream copy): one connection, one decode.
func runSource(ctx context.Context, g *Global, c *CamConfig, out chan<- Frame) {
	var seq uint64
	isRTSP := strings.HasPrefix(c.Src, "rtsp://") || strings.HasPrefix(c.Src, "rtsps://")
	recFmt := "mp4"
	for ctx.Err() == nil {
		started, before := time.Now(), seq
		err := runFFmpeg(ctx, g, c, isRTSP, &seq, out, recFmt)
		if ctx.Err() != nil {
			return
		}
		// A codec that cannot be stream-copied into mp4 makes ffmpeg fail before the first frame: use MPEG-TS segments.
		if c.Record && recFmt == "mp4" && seq == before && err != nil && time.Since(started) < 10*time.Second {
			recFmt = "mpegts"
			log.Printf("[%s] recording: mp4 stream-copy failed (%v); falling back to MPEG-TS segments", c.ID, err)
			continue
		}
		if !isRTSP {
			if err != nil {
				log.Printf("[%s] ffmpeg: %v", c.ID, err)
			}
			return
		}
		log.Printf("[%s] stream dropped (%v), reconnecting in 3s", c.ID, err)
		select {
		case <-ctx.Done():
			return
		case <-time.After(3 * time.Second):
		}
	}
}

func runFFmpeg(ctx context.Context, g *Global, c *CamConfig, isRTSP bool, seq *uint64, out chan<- Frame, recFmt string) error {
	args := []string{"-hide_banner", "-loglevel", "error"}
	if isRTSP {
		args = append(args, "-rtsp_transport", "tcp", "-timeout", "5000000",
			"-fflags", "nobuffer", "-flags", "low_delay", "-max_delay", "500000",
			"-analyzeduration", "1000000", "-probesize", "1000000")
	} else {
		if g.Realtime {
			args = append(args, "-re")
		}
		if c.Loop {
			args = append(args, "-stream_loop", "-1")
		}
	}
	// Hardware decoding (d3d11va/dxva2/qsv/cuda/videotoolbox...) takes H.264/H.265 decoding off the CPU.
	// "auto" falls back to software if the machine has no usable decoder; "none" turns it off.
	if hw := strings.TrimSpace(g.HWAccel); hw != "" && hw != "none" {
		args = append(args, "-hwaccel", hw)
	}
	args = append(args, "-threads", "2", "-i", c.Src)
	rec := recordArgs(g, c, recFmt)
	if rec != nil {
		// output 1: rolling buffer (stream copy), output 2: the MJPEG pipe below - both from the one decoded input
		args = append(args, rec...)
		args = append(args, "-map", "0:v")
	} else {
		args = append(args, "-an")
	}
	args = append(args,
		"-vf", fmt.Sprintf("fps=%d,scale=%d:-2", c.FPS, c.Width),
		"-pix_fmt", "yuvj420p", "-q:v", "4",
		"-f", "image2pipe", "-c:v", "mjpeg", "pipe:1")

	cmd := exec.CommandContext(ctx, g.FFmpeg, args...)
	cmd.Stderr = os.Stderr
	if rec != nil {
		cmd.Env = append(os.Environ(), "TZ=UTC") // segment file names are UTC
		// Stop gracefully (SIGINT lets ffmpeg close the current segment); fall back to kill (always on Windows).
		cmd.Cancel = func() error {
			if err := cmd.Process.Signal(os.Interrupt); err != nil {
				return cmd.Process.Kill()
			}
			return nil
		}
		cmd.WaitDelay = 4 * time.Second
	}
	stdout, err := cmd.StdoutPipe()
	if err != nil {
		return err
	}
	if err := cmd.Start(); err != nil {
		return fmt.Errorf("cannot start ffmpeg (is it installed?): %w", err)
	}
	rerr := readJPEGs(stdout, func(j []byte) bool {
		*seq++
		select {
		case out <- Frame{Seq: *seq, CamID: c.ID, JPEG: j}:
			return true
		case <-ctx.Done():
			return false
		}
	})
	werr := cmd.Wait()
	if rerr == io.EOF {
		rerr = nil
	}
	if rerr == nil && werr != nil && ctx.Err() == nil {
		rerr = werr // ffmpeg exited with an error (bad URL, unsupported codec ...): report it
	}
	return rerr
}

// readJPEGs splits a concatenated MJPEG stream into single JPEGs (FFD8 ... FFD9).
func readJPEGs(r io.Reader, emit func([]byte) bool) error {
	br := bufio.NewReaderSize(r, 1<<20)
	var buf []byte
	in := false
	var prev byte
	for {
		b, err := br.ReadByte()
		if err != nil {
			return err
		}
		if !in {
			if prev == 0xFF && b == 0xD8 {
				buf = append(buf[:0], 0xFF, 0xD8)
				in = true
			}
		} else {
			buf = append(buf, b)
			if prev == 0xFF && b == 0xD9 {
				frame := make([]byte, len(buf))
				copy(frame, buf)
				in = false
				prev = 0
				if !emit(frame) {
					return nil
				}
				continue
			}
		}
		prev = b
	}
}
