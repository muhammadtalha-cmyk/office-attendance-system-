package main

import (
	"testing"
	"time"
)

// These tests mirror tests/test_zones_alerts.py (the Python reference implementation) number for number.

func TestPointInPolygon(t *testing.T) {
	sq := []pt{{.2, .2}, {.8, .2}, {.8, .8}, {.2, .8}}
	if !pointInPolygon(.5, .5, sq) {
		t.Error("centre should be inside")
	}
	if pointInPolygon(.9, .5, sq) || pointInPolygon(.2, .9, sq) {
		t.Error("outside points reported inside")
	}
}

func TestCrossingBothDirectionsAndDebounce(t *testing.T) {
	a, b := pt{.5, 0}, pt{.5, 1}
	cases := []struct {
		name      string
		prev, cur pt
		dir, want string
	}{
		{"left to right is in", pt{.4, .5}, pt{.6, .5}, "left_to_right", "cross_in"},
		{"right to left is out", pt{.6, .5}, pt{.4, .5}, "left_to_right", "cross_out"},
		{"mirrored direction", pt{.4, .5}, pt{.6, .5}, "right_to_left", "cross_out"},
		{"jitter on the line", pt{.4995, .5}, pt{.5005, .5}, "left_to_right", ""},
		{"same side", pt{.4, .5}, pt{.45, .6}, "left_to_right", ""},
	}
	for _, c := range cases {
		if got := crossing(a, b, c.prev, c.cur, c.dir, 0.002); got != c.want {
			t.Errorf("%s: got %q want %q", c.name, got, c.want)
		}
	}
	// movement that passes beside the end of a short segment is not a crossing
	if got := crossing(pt{.5, .4}, pt{.5, .6}, pt{.4, .1}, pt{.6, .1}, "left_to_right", 0.002); got != "" {
		t.Errorf("passing beside the segment counted as %q", got)
	}
	if got := crossing(pt{.5, .5}, pt{.5, .5}, pt{.4, .5}, pt{.6, .5}, "left_to_right", 0.002); got != "" {
		t.Errorf("zero-length line must never trigger, got %q", got)
	}
}

type recorder struct{ evs []PipeEvent }

func (r *recorder) emit(e PipeEvent) { r.evs = append(r.evs, e) }
func (r *recorder) kinds() []string {
	var out []string
	for _, e := range r.evs {
		out = append(out, e.T+":"+e.Ev)
	}
	return out
}

func eq(a, b []string) bool {
	if len(a) != len(b) {
		return false
	}
	for i := range a {
		if a[i] != b[i] {
			return false
		}
	}
	return true
}

// a 1000x1000 frame; a track whose foot (bottom-centre) is at (fx, fy) in 0-1 coordinates
func trackAt(id int, fx, fy float64) []TrackBox {
	return []TrackBox{{ID: id, X: int(fx*1000) - 50, Y: int(fy*1000) - 200, W: 100, H: 200}}
}

func TestAreaEnterDwellExit(t *testing.T) {
	r := &recorder{}
	zs := []ZoneCfg{{ID: 7, Kind: "restricted", DwellS: 5,
		Geometry: ZoneGeom{Points: [][]float64{{.2, .2}, {.8, .2}, {.8, .8}, {.2, .8}}}}}
	e := newCamEvents("door", zs, r.emit)
	t0 := time.Unix(1000, 0)
	e.Observe(t0, trackAt(1, .1, .5), 1000, 1000)                      // outside
	e.Observe(t0.Add(time.Second), trackAt(1, .5, .5), 1000, 1000)     // enters
	e.Observe(t0.Add(3*time.Second), trackAt(1, .5, .5), 1000, 1000)   // inside, 2 s: no dwell yet
	e.Observe(t0.Add(7*time.Second), trackAt(1, .5, .5), 1000, 1000)   // inside, 6 s >= 5: dwell once
	e.Observe(t0.Add(8*time.Second), trackAt(1, .5, .5), 1000, 1000)   // no second dwell
	e.Observe(t0.Add(9*time.Second), trackAt(1, .95, .5), 1000, 1000)  // leaves
	want := []string{"track:enter", "zone:enter", "zone:dwell", "zone:exit"}
	if got := r.kinds(); !eq(got, want) {
		t.Errorf("events %v want %v", got, want)
	}
	for _, ev := range r.evs {
		if ev.Zone != 0 && ev.Zone != 7 {
			t.Errorf("wrong zone id %d", ev.Zone)
		}
	}
}

func TestFlipDebounce(t *testing.T) {
	r := &recorder{}
	zs := []ZoneCfg{{ID: 1, Kind: "area", Geometry: ZoneGeom{Points: [][]float64{{.2, .2}, {.8, .2}, {.8, .8}, {.2, .8}}}}}
	e := newCamEvents("c", zs, r.emit)
	t0 := time.Unix(1000, 0)
	// foot jitters across the edge every 200 ms: only the first enter is reported until flipGap (1.5 s) has passed
	for i := 0; i < 6; i++ {
		fx := .79
		if i%2 == 1 {
			fx = .81
		}
		e.Observe(t0.Add(time.Duration(i)*200*time.Millisecond), trackAt(1, fx, .5), 1000, 1000)
	}
	n := 0
	for _, ev := range r.evs {
		if ev.T == "zone" {
			n++
		}
	}
	if n != 1 {
		t.Errorf("jitter produced %d zone events, want 1 (%v)", n, r.kinds())
	}
}

func TestLineCrossingThroughObserve(t *testing.T) {
	r := &recorder{}
	zs := []ZoneCfg{{ID: 3, Kind: "line", Direction: "left_to_right", Geometry: ZoneGeom{A: []float64{.5, 0}, B: []float64{.5, 1}}}}
	e := newCamEvents("door", zs, r.emit)
	t0 := time.Unix(1000, 0)
	e.Observe(t0, trackAt(1, .4, .5), 1000, 1000)
	e.Observe(t0.Add(500*time.Millisecond), trackAt(1, .6, .5), 1000, 1000)   // in
	e.Observe(t0.Add(3*time.Second), trackAt(1, .4, .5), 1000, 1000)         // back out (after the flip gap)
	var zone []string
	for _, ev := range r.evs {
		if ev.T == "zone" {
			zone = append(zone, ev.Ev)
		}
	}
	if !eq(zone, []string{"cross_in", "cross_out"}) {
		t.Errorf("got %v", zone)
	}
}

func TestTrackLifecycleBeatAndLeave(t *testing.T) {
	r := &recorder{}
	zs := []ZoneCfg{{ID: 1, Kind: "area", Geometry: ZoneGeom{Points: [][]float64{{0, 0}, {1, 0}, {1, 1}, {0, 1}}}}}
	e := newCamEvents("c", zs, r.emit)
	t0 := time.Unix(1000, 0)
	e.Observe(t0, trackAt(1, .5, .5), 1000, 1000)
	e.Observe(t0.Add(5*time.Second), trackAt(1, .5, .5), 1000, 1000)    // before the 10 s heartbeat
	e.Observe(t0.Add(11*time.Second), trackAt(1, .5, .5), 1000, 1000)   // heartbeat
	e.Observe(t0.Add(12*time.Second), nil, 1000, 1000)                  // gone for 1 s: still "visible"
	e.Observe(t0.Add(15*time.Second), nil, 1000, 1000)                  // gone for 4 s > 3 s: leaves
	want := []string{"track:enter", "zone:enter", "track:beat", "zone:exit", "track:leave"}
	if got := r.kinds(); !eq(got, want) {
		t.Errorf("events %v want %v", got, want)
	}
	if len(e.tracks) != 0 {
		t.Error("expired track must be removed (bounded state)")
	}
}

func TestCloseAllAndBadZonesIgnored(t *testing.T) {
	r := &recorder{}
	zs := []ZoneCfg{
		{ID: 1, Kind: "area", Geometry: ZoneGeom{Points: [][]float64{{0, 0}, {1, 0}, {1, 1}, {0, 1}}}},
		{ID: 2, Kind: "area", Geometry: ZoneGeom{Points: [][]float64{{0, 0}, {1, 1}}}}, // < 3 points
		{ID: 3, Kind: "line", Geometry: ZoneGeom{A: []float64{.5}}},                    // malformed
		{ID: 4, Kind: "mystery"},
	}
	e := newCamEvents("c", zs, r.emit)
	if len(e.zones) != 1 {
		t.Fatalf("kept %d zones, want 1", len(e.zones))
	}
	e.Observe(time.Unix(1000, 0), trackAt(1, .5, .5), 1000, 1000)
	e.CloseAll(time.Unix(1001, 0))
	want := []string{"track:enter", "zone:enter", "zone:exit", "track:leave"}
	if got := r.kinds(); !eq(got, want) {
		t.Errorf("events %v want %v", got, want)
	}
	e.Observe(time.Unix(1002, 0), nil, 0, 0) // zero frame size must not panic or emit
}
