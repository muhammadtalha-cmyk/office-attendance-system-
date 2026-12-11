// motiongate: RTSP/video sources -> motion gate -> person+face detection -> tracker -> best shots
// -> recognition/attendance server (server/app.py).
package main

import (
	"context"
	"encoding/json"
	"flag"
	"fmt"
	"log"
	"os"
	"os/signal"
	"sync"
	"sync/atomic"
	"syscall"
	"time"
)

// CamConfig is per camera. In cameras.json any field you leave out falls back to the command-line value.
type CamConfig struct {
	ID        string  `json:"id"`
	Src       string  `json:"src"`
	FPS       int     `json:"fps"`
	Width     int     `json:"width"`
	Tau       int     `json:"tau"`
	Theta     float64 `json:"theta"`
	Step      int     `json:"step"`
	Block     int     `json:"block"`
	BlockFrac float64 `json:"blockfrac"`
	Hold      float64 `json:"hold"` // seconds to keep sending after motion stops
	Loop      bool    `json:"loop"`
	IOU       float64 `json:"iou"` // tracker: min box overlap to count as the same object

	// supervisor mode (all optional; zero values keep the original behaviour)
	Role   string    `json:"role"`       // entry | exit | inside | restricted | other (used by the server)
	Record bool      `json:"record"`     // keep a rolling stream-copy buffer
	RecSub string    `json:"rec_subdir"` // <office>/<camera> below -recdir
	Zones  []ZoneCfg `json:"zones"`
}

type Global struct {
	Addr     string
	QueueCap int
	FFmpeg   string
	Realtime bool
	MPURL    string
	MPEvery  int
	KeepStill bool
	FaceOnly bool
	MinShot    float64
	ShotGap    float64 // seconds between follow-up shots of the same person
	MaxShots   int     // max best shots sent per track
	HWAccel    string  // ffmpeg -hwaccel value ("auto", "d3d11va", "none"...)
	MinFace    int     // skip faces narrower than this many pixels (useless for recognition)
	ShotMaxAge float64 // seconds: a queued shot older than this is dropped instead of recognised
	MaxUnknown int     // stop sending shots of a track after this many unknown/low-quality results
	FirstHits  int     // good frames to collect before the first shot is sent
	MP       *PersonClient
	RecURL   string
	Rec      *RecClient
	res      resolvedSet

	// supervisor mode
	APIURL     string
	RecDir     string
	SnapDir    string
	SegSeconds int
	SnapEvery  time.Duration
}

type Stats struct{ Processed, Overflow atomic.Uint64 }

func loadCameras(path string, base CamConfig) ([]CamConfig, error) {
	data, err := os.ReadFile(path)
	if err != nil {
		return nil, err
	}
	var f struct {
		Defaults json.RawMessage   `json:"defaults"`
		Cameras  []json.RawMessage `json:"cameras"`
	}
	if err := json.Unmarshal(data, &f); err != nil {
		return nil, fmt.Errorf("%s: %w", path, err)
	}
	if len(f.Defaults) > 0 {
		if err := json.Unmarshal(f.Defaults, &base); err != nil {
			return nil, fmt.Errorf("defaults: %w", err)
		}
	}
	var cams []CamConfig
	for i, raw := range f.Cameras {
		c := base
		if err := json.Unmarshal(raw, &c); err != nil {
			return nil, fmt.Errorf("camera %d: %w", i+1, err)
		}
		if c.ID == "" {
			c.ID = fmt.Sprintf("cam%d", i+1)
		}
		cams = append(cams, c)
	}
	return cams, nil
}

func main() {
	var g Global
	var base CamConfig
	var cfgPath string
	flag.StringVar(&cfgPath, "config", "", "cameras.json with many cameras (otherwise use -src for one)")
	flag.StringVar(&base.Src, "src", "", "single camera: video file or rtsp:// URL")
	flag.StringVar(&base.ID, "cam", "cam1", "single camera: id")
	flag.IntVar(&base.FPS, "fps", 15, "frames per second to read")
	flag.IntVar(&base.Width, "width", 640, "frame width in px (this is also what YOLO receives)")
	flag.IntVar(&base.Tau, "tau", 25, "pixel counts as changed if |diff| > tau (0-255)")
	flag.Float64Var(&base.Theta, "theta", 0.01, "motion if fraction of changed pixels > theta (0.01 = 1%)")
	flag.IntVar(&base.Step, "step", 2, "compare every Nth pixel (speed)")
	flag.IntVar(&base.Block, "block", 8, "box grid size (in compared pixels)")
	flag.Float64Var(&base.BlockFrac, "blockfrac", 0.10, "a block is 'moving' if this fraction of it changed")
	flag.Float64Var(&base.Hold, "hold", 2.0, "keep sending frames this many seconds after motion stops")
	flag.Float64Var(&base.IOU, "iou", 0.15, "tracker: min overlap (0-1) to keep the same ID")
	flag.BoolVar(&base.Loop, "loop", false, "loop video files forever")
	flag.BoolVar(&g.Realtime, "realtime", true, "play files at real speed (like a camera)")
	flag.StringVar(&g.Addr, "addr", ":8080", "web UI address")
	flag.IntVar(&g.QueueCap, "qcap", 500, "in-memory queue capacity (frames)")
	flag.StringVar(&g.MPURL, "mp", "", "MediaPipe person service URL, e.g. http://localhost:8765 (enables person mode)")
	flag.IntVar(&g.MPEvery, "mpevery", 1, "person mode: run MediaPipe on every Nth open-gate frame (1 = every frame)")
	flag.BoolVar(&g.KeepStill, "keepstill", false, "person mode: also keep boxing people who are not moving (sends frames continuously)")
	flag.BoolVar(&g.FaceOnly, "face", false, "person mode: only box/track/queue people whose FACE is visible (needs -mp)")
	flag.Float64Var(&g.MinShot, "minshot", 0.12, "minimum best-shot quality to send (0-1)")
	flag.Float64Var(&g.ShotGap, "shotgap", 0.8, "seconds between follow-up shots of the same person (until recognised)")
	flag.IntVar(&g.MaxShots, "maxshots", 4, "max best shots sent per person track")
	flag.IntVar(&g.FirstHits, "firsthits", 3, "good face frames to collect before the first shot is sent")
	flag.StringVar(&g.HWAccel, "hwaccel", "auto", "ffmpeg hardware decoding: auto, d3d11va, dxva2, qsv, cuda, or none")
	flag.IntVar(&g.MinFace, "minface", 36, "skip faces narrower than this many pixels (ArcFace needs roughly 60px+ to be reliable)")
	flag.Float64Var(&g.ShotMaxAge, "shotage", 8, "drop queued shots older than this many seconds instead of recognising them (0 = never)")
	flag.IntVar(&g.MaxUnknown, "maxunknown", 2, "stop sending more shots of a track after this many unknown/low-quality results (unless the face gets much bigger)")
	flag.StringVar(&g.RecURL, "rec", "", "recognition service URL, e.g. http://localhost:8766")
	flag.StringVar(&g.FFmpeg, "ffmpeg", "ffmpeg", "ffmpeg binary")
	var poll time.Duration
	var pprofAddr string
	flag.StringVar(&g.APIURL, "api", "", "supervisor mode: attendance server URL, e.g. http://127.0.0.1:8000 (cameras come from the server and are hot-reloaded)")
	flag.StringVar(&g.RecDir, "recdir", "", "rolling recordings directory (default: given by the server)")
	flag.StringVar(&g.SnapDir, "snapdir", "", "live snapshot directory (default: given by the server)")
	flag.IntVar(&g.SegSeconds, "seg", 10, "recording segment length in seconds")
	flag.DurationVar(&poll, "poll", 5*time.Second, "supervisor mode: how often to poll the camera list")
	flag.StringVar(&pprofAddr, "pprof", "", "serve Go pprof on this address, e.g. 127.0.0.1:6060 (off by default)")
	flag.Parse()
	startPprof(pprofAddr)
	if g.APIURL != "" && g.RecURL == "" {
		g.RecURL = g.APIURL
	}

	var cams []CamConfig
	if cfgPath != "" {
		var err error
		if cams, err = loadCameras(cfgPath, base); err != nil {
			log.Fatal(err)
		}
	} else if base.Src != "" {
		cams = []CamConfig{base}
	}
	if len(cams) == 0 && g.APIURL == "" {
		fmt.Fprintln(os.Stderr, "give -src <video|rtsp://...> or -config cameras.json")
		flag.Usage()
		os.Exit(2)
	}
	seen := map[string]bool{}
	for _, c := range cams {
		if c.Src == "" || c.FPS < 1 || c.Step < 1 || c.Block < 1 || c.Width < 16 {
			log.Fatalf("camera %q: bad or missing settings (src/fps/step/block/width)", c.ID)
		}
		if seen[c.ID] {
			log.Fatalf("duplicate camera id %q", c.ID)
		}
		seen[c.ID] = true
	}

	if g.MPURL != "" {
		g.MP = NewPersonClient(g.MPURL)
		if err := g.MP.Health(); err != nil {
			log.Fatalf("MediaPipe service not reachable at %s (%v). Start it first: python3 mediapipe_service.py", g.MPURL, err)
		}
		log.Println("person mode: MediaPipe on, only people are boxed, tracked and queued")
	}
	if g.FaceOnly && g.MP == nil {
		log.Fatal("-face needs -mp")
	}
	if g.FaceOnly {
		log.Println("face mode: people without a visible face are ignored")
	}

	if g.RecURL != "" {
		g.Rec = NewRecClient(g.RecURL)
		if err := g.Rec.Health(); err != nil {
			log.Fatalf("recognition service not reachable at %s: %v. Start it first: python run.py (or python -m server.app)", g.RecURL, err)
		}
		log.Println("recognition on")
	}

	ctx, stop := signal.NotifyContext(context.Background(), os.Interrupt, syscall.SIGTERM)
	defer stop()

	hub := newHub()
	store := newShotStore()
	go serveWeb(g.Addr, hub, store)

	var stats Stats
	mq := newMemQueue(g.QueueCap, &stats)
	var q Queue = mq
	go runWorker(ctx, mq, &g, &stats, hub, store)
	defer q.Close()

	// Supervisor mode: the server owns the camera list; add / edit / disable cameras live, no restart.
	if g.APIURL != "" {
		sup := newSupervisor(&g, base, NewAPIClient(g.APIURL, os.Getenv("MG_INTERNAL_TOKEN")), q, hub, &stats, store)
		log.Printf("supervisor mode: cameras are managed by %s (checked every %s)", g.APIURL, poll)
		go sup.Run(ctx, poll)
		<-ctx.Done()
		return
	}

	// Tell the attendance server which cameras are alive (shown on the dashboard).
	if g.Rec != nil {
		ids := make([]string, 0, len(cams))
		for _, c := range cams {
			ids = append(ids, c.ID)
		}
		go func() {
			tk := time.NewTicker(5 * time.Second)
			defer tk.Stop()
			for {
				g.Rec.Heartbeat(ids)
				select {
				case <-ctx.Done():
					return
				case <-tk.C:
				}
			}
		}()
	}

	var wg sync.WaitGroup
	for _, c := range cams {
		wg.Add(1)
		go func(c CamConfig) {
			defer wg.Done()
			runCamera(ctx, &g, c, q, hub, &stats, store, nil)
		}(c)
	}
	log.Printf("%d camera(s) running", len(cams))
	go func() {
		wg.Wait()
		log.Println("all sources finished. Web UI stays up; press Ctrl+C to quit.")
	}()
	<-ctx.Done()
}
