package main

import (
	"context"
	"log"
	"os"
	"path/filepath"
	"sync/atomic"
	"time"
)

// CamHooks are the optional per-camera extras used in supervisor mode (health counters, live snapshot, track/zone
// events). Every method is O(1) or O(tracks x zones), allocation-light, and NEVER blocks the frame loop:
// no disk, network or database call happens in here - those live in other goroutines fed through bounded channels.
type CamHooks struct {
	frames    atomic.Uint64
	lastFrame atomic.Int64 // unix ms of the newest decoded frame
	snap      chan []byte  // capacity 1: a busy writer simply skips a snapshot
	snapEvery time.Duration
	lastSnap  time.Time // touched only by the camera goroutine
	ev        *camEvents
}

func newCamHooks(g *Global, c CamConfig, emit func(PipeEvent)) *CamHooks {
	return &CamHooks{
		snap:      make(chan []byte, 1),
		snapEvery: g.SnapEvery,
		ev:        newCamEvents(c.ID, c.Zones, emit),
	}
}

// OnFrame counts the frame and, every snapEvery, hands the already-encoded JPEG to the snapshot goroutine
// (non-blocking; the slice is never modified after readJPEGs created it, so sharing it is safe).
func (h *CamHooks) OnFrame(jpeg []byte) {
	h.frames.Add(1)
	now := time.Now()
	h.lastFrame.Store(now.UnixMilli())
	if h.snapEvery > 0 && now.Sub(h.lastSnap) >= h.snapEvery {
		h.lastSnap = now
		select {
		case h.snap <- jpeg:
		default:
		}
	}
}

// runSnapshots writes <dir>/<camID>.jpg atomically (temp file + rename) for the web UI / zone editor.
func runSnapshots(ctx context.Context, dir, camID string, ch <-chan []byte) {
	if dir == "" {
		return
	}
	if err := os.MkdirAll(dir, 0o755); err != nil {
		log.Printf("[%s] snapshot dir: %v", camID, err)
		return
	}
	final := filepath.Join(dir, camID+".jpg")
	tmp := final + ".tmp"
	for {
		select {
		case <-ctx.Done():
			return
		case b := <-ch:
			if err := os.WriteFile(tmp, b, 0o644); err != nil {
				continue
			}
			_ = os.Rename(tmp, final)
		}
	}
}
