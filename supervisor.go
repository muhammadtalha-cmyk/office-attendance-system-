package main

import (
	"context"
	"encoding/json"
	"log"
	"sort"
	"sync"
	"time"
)

// Supervisor polls the API for the camera list (ETag, every few seconds) and keeps exactly one worker per enabled camera:
// new -> start, removed/disabled -> stop gracefully, changed (URL, fps, width, motion, zones, record...) -> restart ONLY that
// camera. Other cameras are never touched. The Go process never talks to the database; everything goes through the API.

type remoteConfig struct {
	Version           string            `json:"version"`
	Cameras           []json.RawMessage `json:"cameras"`
	SegSeconds        int               `json:"seg_seconds"`
	SnapshotIntervalS float64           `json:"snapshot_interval_s"`
	RecordingsDir     string            `json:"recordings_dir"`
	SnapshotsDir      string            `json:"snapshots_dir"`
}

type camWorker struct {
	cancel  context.CancelFunc
	done    chan struct{}
	sig     string
	started time.Time
	hooks   *CamHooks
	lastN   uint64
	lastAt  time.Time
}

type Supervisor struct {
	g       *Global
	base    CamConfig // command-line defaults for fields the server does not send
	api     *APIClient
	q       Queue
	hub     *Hub
	stats   *Stats
	store   *ShotStore
	sink    *EventSink
	mu      sync.Mutex
	workers map[string]*camWorker
	etag    string
	lastErr time.Time
}

func newSupervisor(g *Global, base CamConfig, api *APIClient, q Queue, hub *Hub, stats *Stats, store *ShotStore) *Supervisor {
	return &Supervisor{g: g, base: base, api: api, q: q, hub: hub, stats: stats, store: store,
		sink: NewEventSink(api), workers: map[string]*camWorker{}}
}

// diffCameras compares the running set (id -> signature) with the wanted set. Pure function, unit-tested.
func diffCameras(running, want map[string]string) (start, stop, restart []string) {
	for id, sig := range want {
		if old, ok := running[id]; !ok {
			start = append(start, id)
		} else if old != sig {
			restart = append(restart, id)
		}
	}
	for id := range running {
		if _, ok := want[id]; !ok {
			stop = append(stop, id)
		}
	}
	sort.Strings(start)
	sort.Strings(stop)
	sort.Strings(restart)
	return start, stop, restart
}

func (s *Supervisor) Run(ctx context.Context, poll time.Duration) {
	go s.sink.Run(ctx)
	go s.heartbeats(ctx)
	tk := time.NewTicker(poll)
	defer tk.Stop()
	for {
		s.poll(ctx)
		select {
		case <-ctx.Done():
			s.stopAll()
			return
		case <-tk.C:
		}
	}
}

func (s *Supervisor) poll(ctx context.Context) {
	body, etag, notModified, err := s.api.Get("/api/internal/cameras", s.etag)
	if err != nil {
		if time.Since(s.lastErr) > 30*time.Second { // keep running what we have; never crash because the API is away
			log.Printf("supervisor: cannot fetch camera config: %v (keeping current cameras)", err)
			s.lastErr = time.Now()
		}
		return
	}
	if notModified {
		return
	}
	var rc remoteConfig
	if err := json.Unmarshal(body, &rc); err != nil {
		log.Printf("supervisor: bad camera config: %v", err)
		return
	}
	if rc.SegSeconds > 0 {
		s.g.SegSeconds = rc.SegSeconds
	}
	if rc.RecordingsDir != "" && s.g.RecDir == "" {
		s.g.RecDir = rc.RecordingsDir
	}
	if rc.SnapshotsDir != "" && s.g.SnapDir == "" {
		s.g.SnapDir = rc.SnapshotsDir
	}
	if rc.SnapshotIntervalS > 0 && s.g.SnapEvery == 0 {
		s.g.SnapEvery = time.Duration(rc.SnapshotIntervalS * float64(time.Second))
	}
	wantCfg := map[string]CamConfig{}
	wantSig := map[string]string{}
	for i, raw := range rc.Cameras {
		c := s.base
		if err := json.Unmarshal(raw, &c); err != nil || c.ID == "" || c.Src == "" || c.FPS < 1 || c.Width < 16 {
			log.Printf("supervisor: skipping camera #%d (bad settings)", i+1)
			continue
		}
		sig, _ := json.Marshal(c)
		wantCfg[c.ID], wantSig[c.ID] = c, string(sig)
	}
	s.mu.Lock()
	running := map[string]string{}
	for id, w := range s.workers {
		running[id] = w.sig
	}
	start, stop, restart := diffCameras(running, wantSig)
	for _, id := range stop {
		log.Printf("supervisor: stopping camera %s", id)
		s.stopLocked(id)
	}
	for _, id := range restart {
		log.Printf("supervisor: camera %s changed -> restarting only this camera", id)
		s.stopLocked(id)
		s.startLocked(ctx, wantCfg[id], wantSig[id])
	}
	for _, id := range start {
		log.Printf("supervisor: starting camera %s", id)
		s.startLocked(ctx, wantCfg[id], wantSig[id])
	}
	s.mu.Unlock()
	s.etag = etag
}

func (s *Supervisor) startLocked(ctx context.Context, c CamConfig, sig string) {
	wctx, cancel := context.WithCancel(ctx)
	w := &camWorker{cancel: cancel, done: make(chan struct{}), sig: sig, started: time.Now(), lastAt: time.Now()}
	w.hooks = newCamHooks(s.g, c, s.sink.Emit)
	go runSnapshots(wctx, s.g.SnapDir, c.ID, w.hooks.snap)
	go func() {
		defer close(w.done)
		runCamera(wctx, s.g, c, s.q, s.hub, s.stats, s.store, w.hooks)
	}()
	s.workers[c.ID] = w
}

func (s *Supervisor) stopLocked(id string) {
	w := s.workers[id]
	if w == nil {
		return
	}
	w.cancel()
	select {
	case <-w.done:
	case <-time.After(8 * time.Second):
		log.Printf("supervisor: camera %s did not stop within 8s", id)
	}
	delete(s.workers, id)
}

func (s *Supervisor) stopAll() {
	s.mu.Lock()
	defer s.mu.Unlock()
	for id := range s.workers {
		s.stopLocked(id)
	}
}

type camHealth struct {
	Code        string  `json:"code"`
	State       string  `json:"state"`
	FPS         float64 `json:"fps"`
	LastFrameMS int64   `json:"last_frame_ms"`
}

// heartbeats reports per-camera health (state, actual fps, last frame time) to the server every 5 s.
func (s *Supervisor) heartbeats(ctx context.Context) {
	tk := time.NewTicker(5 * time.Second)
	defer tk.Stop()
	for {
		select {
		case <-ctx.Done():
			return
		case <-tk.C:
		}
		now := time.Now()
		var out []camHealth
		var stalled []string
		s.mu.Lock()
		for id, w := range s.workers {
			n := w.hooks.frames.Load()
			last := w.hooks.lastFrame.Load()
			fps := 0.0
			if dt := now.Sub(w.lastAt).Seconds(); dt > 0 {
				fps = float64(n-w.lastN) / dt
			}
			w.lastN, w.lastAt = n, now
			state := "offline"
			switch {
			case last > 0 && now.UnixMilli()-last < 10000:
				state = "online"
			case last == 0 && now.Sub(w.started) < 20*time.Second:
				state = "reconnecting"
			}
			// Self-healing watchdog: if a previously active camera produces no frames for >30s, restart it.
			if last > 0 && now.UnixMilli()-last > 30000 && now.Sub(w.started) > 30*time.Second {
				stalled = append(stalled, id)
			}
			out = append(out, camHealth{Code: id, State: state, FPS: fps, LastFrameMS: last})
		}
		for _, id := range stalled {
			if w := s.workers[id]; w != nil {
				log.Printf("watchdog: camera %s stalled (>30s without frames) -> restarting worker", id)
				cfgRaw := w.sig
				s.stopLocked(id)
				var cfg CamConfig
				if err := json.Unmarshal([]byte(cfgRaw), &cfg); err == nil && cfg.ID != "" {
					s.startLocked(ctx, cfg, cfgRaw)
				}
			}
		}
		s.mu.Unlock()
		if len(out) > 0 {
			_ = s.api.PostJSON("/api/internal/heartbeat", map[string]interface{}{"cameras": out})
		}
	}
}
