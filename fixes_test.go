package main

import "testing"

func TestHubVideoDropsButControlSurvives(t *testing.T) {
	h := newHub()
	s := h.Subscribe()
	for i := 0; i < 50; i++ {
		h.Broadcast([]byte("frame")) // a slow browser: only the first few are kept
	}
	for i := 0; i < 20; i++ {
		h.BroadcastCtl([]byte("ctl"))
	}
	if len(s.v) > 2 {
		t.Fatalf("video channel should stay small, has %d", len(s.v))
	}
	if len(s.c) != 20 {
		t.Fatalf("control messages must not be lost, got %d/20", len(s.c))
	}
}

func TestSettledAfterRepeatedUnknown(t *testing.T) {
	g := &Global{MaxUnknown: 2}
	if g.IsSettled("cam1", 7) {
		t.Fatal("fresh track must not be settled")
	}
	g.NoteUnresolved("cam1", 7)
	if g.IsSettled("cam1", 7) {
		t.Fatal("one unknown result is not enough")
	}
	g.NoteUnresolved("cam1", 7)
	if !g.IsSettled("cam1", 7) {
		t.Fatal("two unknown results should settle the track")
	}
	if g.IsSettled("cam1", 8) || g.IsSettled("cam2", 7) {
		t.Fatal("settling must be per camera and per track")
	}
	g.ResolveTrack("cam1", 8)
	if !g.IsSettled("cam1", 8) {
		t.Fatal("resolved track must be settled")
	}
}

func TestMaxUnknownZeroDisablesGiveUp(t *testing.T) {
	g := &Global{MaxUnknown: 0}
	for i := 0; i < 10; i++ {
		g.NoteUnresolved("c", 1)
	}
	if g.IsSettled("c", 1) {
		t.Fatal("-maxunknown 0 must never give up")
	}
}
