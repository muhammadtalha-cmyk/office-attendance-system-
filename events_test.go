package main

import (
	"testing"
	"time"
)

func ev(i int) PipeEvent { return PipeEvent{T: "track", Cam: "c", Track: i, Ev: "beat", TS: int64(i)} }

func TestBatcherFlushBySize(t *testing.T) {
	b := newBatcher(3, 100, time.Hour)
	now := time.Unix(1000, 0)
	b.lastFlush = now
	b.add(ev(1))
	b.add(ev(2))
	if _, _, ok := b.take(now); ok {
		t.Fatal("2 events < maxBatch and the timer has not elapsed: nothing to send yet")
	}
	b.add(ev(3))
	batch, id, ok := b.take(now)
	if !ok || len(batch) != 3 || id == "" {
		t.Fatalf("expected a full batch of 3, got ok=%v len=%d id=%q", ok, len(batch), id)
	}
}

func TestBatcherFlushByTime(t *testing.T) {
	b := newBatcher(50, 100, time.Second)
	t0 := time.Unix(1000, 0)
	b.lastFlush = t0
	b.add(ev(1))
	if _, _, ok := b.take(t0.Add(500 * time.Millisecond)); ok {
		t.Fatal("must wait for the flush interval")
	}
	if batch, _, ok := b.take(t0.Add(1100 * time.Millisecond)); !ok || len(batch) != 1 {
		t.Fatal("must flush after the interval")
	}
}

func TestBatcherRetriesSameBatchIDAndBacksOff(t *testing.T) {
	b := newBatcher(2, 100, time.Hour)
	t0 := time.Unix(1000, 0)
	b.add(ev(1))
	b.add(ev(2))
	first, id1, _ := b.take(t0)
	b.fail(t0) // server answered 503
	if _, _, ok := b.take(t0.Add(100 * time.Millisecond)); ok {
		t.Fatal("must back off before retrying")
	}
	again, id2, ok := b.take(t0.Add(600 * time.Millisecond))
	if !ok || id2 != id1 || len(again) != len(first) {
		t.Fatalf("a failed batch must be re-sent with the SAME id (server de-duplicates): %q vs %q", id1, id2)
	}
	b.fail(t0.Add(600 * time.Millisecond))
	if b.backoff != time.Second {
		t.Errorf("backoff should double to 1s, got %v", b.backoff)
	}
	for i := 0; i < 10; i++ {
		b.fail(t0)
	}
	if b.backoff > 5*time.Second {
		t.Errorf("backoff must be capped at 5s, got %v", b.backoff)
	}
	b.ack(t0.Add(2 * time.Second))
	if b.inflight != nil || b.backoff != 0 {
		t.Error("ack must clear the in-flight batch and the backoff")
	}
}

func TestBatcherIsBoundedAndDropsOldest(t *testing.T) {
	b := newBatcher(50, 5, time.Hour)
	for i := 1; i <= 12; i++ {
		b.add(ev(i))
	}
	if b.pending() != 5 {
		t.Fatalf("pending %d, want the cap 5 (database down must not grow memory)", b.pending())
	}
	if b.dropped != 7 {
		t.Errorf("dropped %d, want 7", b.dropped)
	}
	if b.buf[0].Track != 8 || b.buf[4].Track != 12 {
		t.Errorf("must keep the NEWEST events, got tracks %d..%d", b.buf[0].Track, b.buf[4].Track)
	}
}

func TestBatcherInflightCountsTowardTheBound(t *testing.T) {
	b := newBatcher(2, 3, time.Hour)
	b.add(ev(1))
	b.add(ev(2))
	b.take(time.Unix(1000, 0)) // 2 in flight
	b.add(ev(3))
	b.add(ev(4)) // pending would be 4 > 3: oldest queued (3) is dropped
	if b.pending() > 3 {
		t.Errorf("pending %d exceeds the cap", b.pending())
	}
}

func TestEmitNeverBlocks(t *testing.T) {
	s := &EventSink{in: make(chan PipeEvent, 2)}
	done := make(chan struct{})
	go func() {
		for i := 0; i < 100; i++ {
			s.Emit(ev(i)) // nobody is draining: must drop, not block the frame loop
		}
		close(done)
	}()
	select {
	case <-done:
	case <-time.After(time.Second):
		t.Fatal("Emit blocked")
	}
	if s.dropped.Load() != 98 {
		t.Errorf("dropped %d, want 98", s.dropped.Load())
	}
}
