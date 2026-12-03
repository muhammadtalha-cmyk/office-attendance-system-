package main

import (
	"context"
	"fmt"
	"log"
	"sync/atomic"
	"time"
)

// PipeEvent is one track or zone event. Wire format of POST /api/internal/events (ts = unix milliseconds).
type PipeEvent struct {
	T     string `json:"t"` // "track" | "zone"
	Cam   string `json:"cam"`
	Track int    `json:"track"`
	Zone  int    `json:"zone,omitempty"`
	Ev    string `json:"ev"`
	TS    int64  `json:"ts"`
}

// batcher is a pure state machine (no goroutines, no I/O) so it can be unit-tested: events are collected into batches
// that are flushed when maxBatch is reached or flushEvery has passed. A batch that failed to send is kept and retried with
// the SAME id (the server ignores a batch id it has already applied). Memory is bounded: when maxBuf events are pending
// the OLDEST not-yet-batched event is dropped.
type batcher struct {
	maxBatch   int
	maxBuf     int
	flushEvery time.Duration

	buf        []PipeEvent
	inflight   []PipeEvent
	inflightID string
	lastFlush  time.Time
	retryAt    time.Time
	backoff    time.Duration
	dropped    uint64
	seq        uint64
}

func newBatcher(maxBatch, maxBuf int, flushEvery time.Duration) *batcher {
	return &batcher{maxBatch: maxBatch, maxBuf: maxBuf, flushEvery: flushEvery}
}

func (b *batcher) pending() int { return len(b.buf) + len(b.inflight) }

func (b *batcher) add(e PipeEvent) {
	if b.pending() >= b.maxBuf {
		if len(b.buf) == 0 { // everything pending is in flight: nothing older to drop
			b.dropped++
			return
		}
		b.buf = b.buf[1:]
		b.dropped++
	}
	b.buf = append(b.buf, e)
}

// take returns the batch to send now (ok=false when nothing is due).
func (b *batcher) take(now time.Time) (events []PipeEvent, id string, ok bool) {
	if b.inflight != nil {
		if now.Before(b.retryAt) {
			return nil, "", false
		}
		return b.inflight, b.inflightID, true
	}
	if len(b.buf) == 0 {
		return nil, "", false
	}
	if len(b.buf) < b.maxBatch && now.Sub(b.lastFlush) < b.flushEvery {
		return nil, "", false
	}
	n := len(b.buf)
	if n > b.maxBatch {
		n = b.maxBatch
	}
	b.inflight = append([]PipeEvent(nil), b.buf[:n]...)
	b.buf = b.buf[n:]
	b.seq++
	b.inflightID = fmt.Sprintf("%d-%d", now.UnixNano(), b.seq)
	return b.inflight, b.inflightID, true
}

func (b *batcher) ack(now time.Time) {
	b.inflight, b.inflightID = nil, ""
	b.backoff = 0
	b.lastFlush = now
}

func (b *batcher) fail(now time.Time) {
	if b.backoff == 0 {
		b.backoff = 500 * time.Millisecond
	} else {
		b.backoff *= 2
	}
	if b.backoff > 5*time.Second {
		b.backoff = 5 * time.Second
	}
	b.retryAt = now.Add(b.backoff)
}

// EventSink is the goroutine wrapper: Emit never blocks the caller (a full channel drops the event and counts it).
type EventSink struct {
	in      chan PipeEvent
	api     *APIClient
	dropped atomic.Uint64
}

func NewEventSink(api *APIClient) *EventSink {
	return &EventSink{in: make(chan PipeEvent, 1024), api: api}
}

func (s *EventSink) Emit(e PipeEvent) {
	select {
	case s.in <- e:
	default:
		s.dropped.Add(1)
	}
}

func (s *EventSink) Run(ctx context.Context) {
	b := newBatcher(50, 5000, time.Second)
	tk := time.NewTicker(250 * time.Millisecond)
	defer tk.Stop()
	var lastLog time.Time
	send := func() {
		for {
			evs, id, ok := b.take(time.Now())
			if !ok {
				return
			}
			err := s.api.PostJSON("/api/internal/events", map[string]interface{}{"batch": id, "events": evs})
			if err != nil {
				b.fail(time.Now())
				if time.Since(lastLog) > 10*time.Second {
					log.Printf("events: server unavailable (%v); keeping %d event(s), retrying", err, b.pending())
					lastLog = time.Now()
				}
				return
			}
			b.ack(time.Now())
		}
	}
	for {
		select {
		case <-ctx.Done():
			send()
			return
		case e := <-s.in:
			b.add(e)
			if len(b.buf) >= b.maxBatch {
				send()
			}
		case <-tk.C:
			send()
		}
	}
}
