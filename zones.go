package main

import (
	"math"
	"time"
)

// Zone engine + track events. It runs on TRACKS only (never per pixel): for every tracked person it takes the FOOT point
// (bottom-centre of the person box) in normalised 0-1 coordinates and does a point-in-polygon / segment-side test.
// Cost per frame is O(tracks x zones) with tiny constants; geometry is pre-computed when the camera config loads.
// The maths mirrors server/zones.py (the reference implementation that the Python tests exercise).

type ZoneGeom struct {
	Points [][]float64 `json:"points"`
	A      []float64   `json:"a"`
	B      []float64   `json:"b"`
}

type ZoneCfg struct {
	ID        int      `json:"id"`
	Kind      string   `json:"kind"` // area | line | restricted
	Geometry  ZoneGeom `json:"geometry"`
	Direction string   `json:"direction"` // lines: left_to_right | right_to_left
	DwellS    float64  `json:"dwell_s"`
}

type pt struct{ X, Y float64 }

func pointInPolygon(x, y float64, poly []pt) bool {
	inside := false
	j := len(poly) - 1
	for i := 0; i < len(poly); i++ {
		xi, yi, xj, yj := poly[i].X, poly[i].Y, poly[j].X, poly[j].Y
		if (yi > y) != (yj > y) && x < (xj-xi)*(y-yi)/(yj-yi)+xi {
			inside = !inside
		}
		j = i
	}
	return inside
}

// side > 0: p is on the left of a->b; < 0: right; 0: on the line.
func side(a, b, p pt) float64 { return (b.X-a.X)*(p.Y-a.Y) - (b.Y-a.Y)*(p.X-a.X) }

// crossing returns "cross_in", "cross_out" or "" for a foot point moving prev -> cur over the segment a-b.
// Both ends must be clearly (> deadband) on opposite sides (debounce against jitter) and the movement must pass
// through the segment itself, not around its end.
func crossing(a, b, prev, cur pt, direction string, deadband float64) string {
	length := math.Hypot(b.X-a.X, b.Y-a.Y)
	if length == 0 {
		return ""
	}
	s0, s1 := side(a, b, prev), side(a, b, cur)
	if math.Abs(s0)/length <= deadband || math.Abs(s1)/length <= deadband || (s0 > 0) == (s1 > 0) {
		return ""
	}
	t0, t1 := side(prev, cur, a), side(prev, cur, b)
	if (t0 > 0) == (t1 > 0) {
		return ""
	}
	leftToRight := s0 > 0 && s1 < 0
	if direction == "left_to_right" {
		if leftToRight {
			return "cross_in"
		}
		return "cross_out"
	}
	if leftToRight {
		return "cross_out"
	}
	return "cross_in"
}

type zoneRT struct {
	cfg  ZoneCfg
	poly []pt
	a, b pt
}

type trackRT struct {
	lastSeen time.Time
	lastBeat time.Time
	prev     pt
	hasPrev  bool
	inside   map[int]time.Time // zone id -> entered at
	dwelled  map[int]bool
	lastFlip map[int]time.Time // zone id -> last transition (debounce)
}

type camEvents struct {
	cam        string
	zones      []zoneRT
	tracks     map[int]*trackRT
	emit       func(PipeEvent)
	beatEvery  time.Duration // "still visible" heartbeat for the trail
	leaveAfter time.Duration // a track unseen for this long has left
	flipGap    time.Duration // minimum time between two transitions of the same track in the same zone
}

func newCamEvents(cam string, zs []ZoneCfg, emit func(PipeEvent)) *camEvents {
	e := &camEvents{cam: cam, tracks: map[int]*trackRT{}, emit: emit,
		beatEvery: 10 * time.Second, leaveAfter: 3 * time.Second, flipGap: 1500 * time.Millisecond}
	for _, z := range zs {
		rt := zoneRT{cfg: z}
		switch z.Kind {
		case "line":
			if len(z.Geometry.A) != 2 || len(z.Geometry.B) != 2 {
				continue
			}
			rt.a, rt.b = pt{z.Geometry.A[0], z.Geometry.A[1]}, pt{z.Geometry.B[0], z.Geometry.B[1]}
		case "area", "restricted":
			if len(z.Geometry.Points) < 3 {
				continue
			}
			ok := true
			for _, p := range z.Geometry.Points {
				if len(p) != 2 {
					ok = false
					break
				}
				rt.poly = append(rt.poly, pt{p[0], p[1]})
			}
			if !ok {
				continue
			}
		default:
			continue
		}
		e.zones = append(e.zones, rt)
	}
	return e
}

// Observe is called once per decoded frame with the confirmed tracks (pixel boxes) and the frame size.
func (e *camEvents) Observe(now time.Time, tracks []TrackBox, w, h int) {
	if w <= 0 || h <= 0 || (len(tracks) == 0 && len(e.tracks) == 0) {
		return
	}
	ms := now.UnixMilli()
	for i := range tracks {
		t := &tracks[i]
		foot := pt{(float64(t.X) + float64(t.W)/2) / float64(w), float64(t.Y+t.H) / float64(h)}
		tr := e.tracks[t.ID]
		if tr == nil {
			tr = &trackRT{lastBeat: now, inside: map[int]time.Time{}, dwelled: map[int]bool{}, lastFlip: map[int]time.Time{}}
			e.tracks[t.ID] = tr
			e.emit(PipeEvent{T: "track", Cam: e.cam, Track: t.ID, Ev: "enter", TS: ms})
		}
		tr.lastSeen = now
		if now.Sub(tr.lastBeat) >= e.beatEvery {
			tr.lastBeat = now
			e.emit(PipeEvent{T: "track", Cam: e.cam, Track: t.ID, Ev: "beat", TS: ms})
		}
		for zi := range e.zones {
			e.observeZone(now, t.ID, tr, &e.zones[zi], foot)
		}
		tr.prev, tr.hasPrev = foot, true
	}
	for id, tr := range e.tracks {
		if now.Sub(tr.lastSeen) > e.leaveAfter {
			for zid := range tr.inside {
				e.emit(PipeEvent{T: "zone", Cam: e.cam, Track: id, Zone: zid, Ev: "exit", TS: ms})
			}
			e.emit(PipeEvent{T: "track", Cam: e.cam, Track: id, Ev: "leave", TS: ms})
			delete(e.tracks, id)
		}
	}
}

// CloseAll ends every open track (zone "exit" for zones it was inside, then track "leave"), e.g. when the camera stops.
func (e *camEvents) CloseAll(now time.Time) {
	ms := now.UnixMilli()
	for id, tr := range e.tracks {
		for zid := range tr.inside {
			e.emit(PipeEvent{T: "zone", Cam: e.cam, Track: id, Zone: zid, Ev: "exit", TS: ms})
		}
		e.emit(PipeEvent{T: "track", Cam: e.cam, Track: id, Ev: "leave", TS: ms})
		delete(e.tracks, id)
	}
}

func (e *camEvents) observeZone(now time.Time, id int, tr *trackRT, z *zoneRT, foot pt) {
	zid := z.cfg.ID
	ms := now.UnixMilli()
	if z.cfg.Kind == "line" {
		if !tr.hasPrev {
			return
		}
		if last, ok := tr.lastFlip[zid]; ok && now.Sub(last) < e.flipGap {
			return
		}
		if ev := crossing(z.a, z.b, tr.prev, foot, z.cfg.Direction, 0.002); ev != "" {
			tr.lastFlip[zid] = now
			e.emit(PipeEvent{T: "zone", Cam: e.cam, Track: id, Zone: zid, Ev: ev, TS: ms})
		}
		return
	}
	in := pointInPolygon(foot.X, foot.Y, z.poly)
	since, was := tr.inside[zid]
	switch {
	case in && !was:
		if last, ok := tr.lastFlip[zid]; ok && now.Sub(last) < e.flipGap {
			return
		}
		tr.inside[zid], tr.lastFlip[zid] = now, now
		e.emit(PipeEvent{T: "zone", Cam: e.cam, Track: id, Zone: zid, Ev: "enter", TS: ms})
	case !in && was:
		if now.Sub(tr.lastFlip[zid]) < e.flipGap {
			return
		}
		delete(tr.inside, zid)
		delete(tr.dwelled, zid)
		tr.lastFlip[zid] = now
		e.emit(PipeEvent{T: "zone", Cam: e.cam, Track: id, Zone: zid, Ev: "exit", TS: ms})
	case in && z.cfg.DwellS > 0 && !tr.dwelled[zid] && now.Sub(since).Seconds() >= z.cfg.DwellS:
		tr.dwelled[zid] = true
		e.emit(PipeEvent{T: "zone", Cam: e.cam, Track: id, Zone: zid, Ev: "dwell", TS: ms})
	}
}
