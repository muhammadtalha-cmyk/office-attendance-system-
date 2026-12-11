package main

import (
	_ "embed"
	"encoding/json"
	"fmt"
	"log"
	"net/http"
	"strings"
	"sync"
)

//go:embed web/index.html
var indexHTML []byte

// Snapshot = numbers shared by all cameras; CamSnap = this camera's counters.
type Snapshot struct {
	Processed uint64 `json:"processed"`
	Overflow  uint64 `json:"overflow"`
	Depth     int    `json:"depth"`
}

type CamSnap struct {
	In      uint64 `json:"in"`
	Passed  uint64 `json:"passed"`
	Dropped uint64 `json:"dropped"`
}

type Event struct {
	Cam    string     `json:"cam"`
	Seq    uint64     `json:"seq"`
	JPEG   []byte     `json:"jpg"` // base64 in JSON
	Boxes  []Box      `json:"boxes"`
	Tracks []TrackBox `json:"tracks"`
	Motion bool       `json:"motion"`
	Sent   bool       `json:"sent"`
	State  string     `json:"state"`
	Reason string     `json:"reason"`
	Score  float64    `json:"score"`
	Theta  float64    `json:"theta"`
	CS     CamSnap    `json:"cs"`
	Stats  Snapshot   `json:"stats"`
	Rec    bool       `json:"rec"`
}

type RecogEvent struct {
	Type       string  `json:"type"` // always "recog"
	Cam        string  `json:"cam"`
	ID         int     `json:"id"`
	Seq        uint64  `json:"seq"`
	Status     string  `json:"status"`
	Name       string  `json:"name"`
	Roll       string  `json:"roll"`
	Similarity float64 `json:"similarity"`
	Closest    string  `json:"closest"`
	T          int64   `json:"t"`
}

// sub is one connected browser. Video frames and small control messages (recognition results,
// gallery changes) use separate channels, so a burst of big video frames can never push out a
// control message, and a slow browser just skips video frames.
type sub struct {
	v chan []byte // video frames: droppable
	c chan []byte // control messages: small, kept
}

type Hub struct {
	mu     sync.Mutex
	subs   map[*sub]struct{}
	recogs [][]byte
}

func newHub() *Hub {
	return &Hub{
		subs:   map[*sub]struct{}{},
		recogs: make([][]byte, 0, 100),
	}
}

func (h *Hub) Subscribe() *sub {
	s := &sub{v: make(chan []byte, 2), c: make(chan []byte, 256)}
	h.mu.Lock()
	h.subs[s] = struct{}{}
	h.mu.Unlock()
	return s
}
func (h *Hub) Unsubscribe(s *sub) {
	h.mu.Lock()
	delete(h.subs, s)
	h.mu.Unlock()
}
func (h *Hub) HasSubs() bool {
	h.mu.Lock()
	defer h.mu.Unlock()
	return len(h.subs) > 0
}

// Broadcast sends a video frame; slow browsers skip it.
func (h *Hub) Broadcast(b []byte) {
	h.mu.Lock()
	defer h.mu.Unlock()
	for s := range h.subs {
		select {
		case s.v <- b:
		default: // slow browser: skip this frame for it
		}
	}
}

// BroadcastCtl sends a small control message (recognition result, gallery add/remove).
func (h *Hub) BroadcastCtl(b []byte) {
	h.mu.Lock()
	defer h.mu.Unlock()
	for s := range h.subs {
		select {
		case s.c <- b:
		default: // only if the browser is hopelessly stuck
		}
	}
}

// PublishRecog appends the recognition event (up to 100) then broadcasts it outside the lock.
func (h *Hub) PublishRecog(b []byte) {
	h.mu.Lock()
	h.recogs = append(h.recogs, b)
	if len(h.recogs) > 100 {
		h.recogs = h.recogs[len(h.recogs)-100:]
	}
	h.mu.Unlock()
	h.BroadcastCtl(b)
}

func (h *Hub) GetRecogs() [][]byte {
	h.mu.Lock()
	defer h.mu.Unlock()
	out := make([][]byte, len(h.recogs))
	copy(out, h.recogs)
	return out
}

func serveWeb(addr string, hub *Hub, store *ShotStore) {
	mux := http.NewServeMux()
	mux.HandleFunc("/", func(w http.ResponseWriter, r *http.Request) {
		if r.URL.Path != "/" {
			http.NotFound(w, r)
			return
		}
		w.Header().Set("Content-Type", "text/html; charset=utf-8")
		w.Write(indexHTML)
	})
	mux.HandleFunc("/bestshots", func(w http.ResponseWriter, r *http.Request) {
		store.sentLogMu.Lock()
		log2 := make([]*SentBestShot, len(store.sentLog))
		copy(log2, store.sentLog)
		store.sentLogMu.Unlock()
		w.Header().Set("Content-Type", "application/json")
		json.NewEncoder(w).Encode(log2)
	})
	mux.HandleFunc("/events", func(w http.ResponseWriter, r *http.Request) {
		fl, ok := w.(http.Flusher)
		if !ok {
			http.Error(w, "streaming unsupported", 500)
			return
		}
		w.Header().Set("Content-Type", "text/event-stream")
		w.Header().Set("Cache-Control", "no-cache")
		sb := hub.Subscribe()
		defer hub.Unsubscribe(sb)

		// Replay stored recognition events
		for _, b := range hub.GetRecogs() {
			fmt.Fprintf(w, "data: %s\n\n", b)
		}
		fl.Flush()

		for {
			select {
			case <-r.Context().Done():
				return
			case b := <-sb.c:
				fmt.Fprintf(w, "data: %s\n\n", b)
				fl.Flush()
			case b := <-sb.v:
				fmt.Fprintf(w, "data: %s\n\n", b)
				fl.Flush()
			}
		}
	})
	shown := addr
	if strings.HasPrefix(shown, ":") {
		shown = "localhost" + shown
	}
	log.Printf("web UI: http://%s", shown)
	log.Fatal(http.ListenAndServe(addr, mux))
}
