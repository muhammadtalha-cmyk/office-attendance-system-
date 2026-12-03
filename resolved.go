package main

import (
	"fmt"
	"sync"
)

// resolvedSet remembers which tracks the attendance server has already identified,
// so the camera stops sending more shots for them (saves CPU, avoids duplicate work).
type resolvedSet struct {
	mu sync.Mutex
	m  map[string]struct{}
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
