package main

import (
	"fmt"
	"sync"
)

// resolvedSet remembers which tracks the attendance server has already identified,
// so the camera stops sending more shots for them (saves CPU, avoids duplicate work).
type resolvedSet struct {
	mu  sync.Mutex
	m   map[string]struct{}
	unk map[string]int // consecutive unknown / low-quality results per track
}

func trackKey(cam string, id int) string { return fmt.Sprintf("%s#%d", cam, id) }

func (g *Global) ResolveTrack(cam string, id int) {
	g.res.mu.Lock()
	defer g.res.mu.Unlock()
	if g.res.m == nil {
		g.res.m = make(map[string]struct{})
	}
	g.res.m[trackKey(cam, id)] = struct{}{}
}

func (g *Global) IsResolved(cam string, id int) bool {
	g.res.mu.Lock()
	defer g.res.mu.Unlock()
	_, ok := g.res.m[trackKey(cam, id)]
	return ok
}

// NoteUnresolved counts an unknown / low-quality recognition result for a track and returns the new count.
func (g *Global) NoteUnresolved(cam string, id int) int {
	g.res.mu.Lock()
	defer g.res.mu.Unlock()
	if g.res.unk == nil {
		g.res.unk = make(map[string]int)
	}
	k := trackKey(cam, id)
	g.res.unk[k]++
	return g.res.unk[k]
}

// IsSettled: the track is either identified, or has been unknown often enough that re-running the
// (slow, CPU-only) recogniser on more of the same shots is pointless. Settled tracks only get a new
// shot when their face becomes much larger ("upgrade").
func (g *Global) IsSettled(cam string, id int) bool {
	g.res.mu.Lock()
	defer g.res.mu.Unlock()
	k := trackKey(cam, id)
	if _, ok := g.res.m[k]; ok {
		return true
	}
	return g.MaxUnknown > 0 && g.res.unk[k] >= g.MaxUnknown
}
