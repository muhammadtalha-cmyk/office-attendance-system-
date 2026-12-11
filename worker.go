package main

import (
	"context"
	"encoding/json"
	"log"
	"time"
)

// runWorker pulls best-shot crops from the queue and sends them to the attendance server
// (server/app.py), which recognises the face and marks attendance.
func runWorker(ctx context.Context, q *memQueue, c *Global, s *Stats, hub *Hub, store *ShotStore) {
	for {
		select {
		case <-ctx.Done():
			return
		case f := <-q.ch:
			if c.Rec != nil && (f.Reason == "bestshot" || f.Reason == "upgrade") {
				// A shot of a person who was already identified while this one waited in the queue.
				// Upgrade shots are allowed through even if resolved to upgrade the stored snapshot.
				if f.Reason == "bestshot" && c.IsSettled(f.CamID, f.TrackID) {
					store.RemoveShot(f.CamID, f.TrackID, f.Seq)
					store.BroadcastShotRemove(hub, f.CamID, f.TrackID, f.Seq)
					s.Processed.Add(1)
					continue
				}
				// Recognition is slow on weak CPUs. A shot that has waited too long in the queue is
				// stale: the person has walked on, and every second spent on it delays newer shots.
				if c.ShotMaxAge > 0 && !f.At.IsZero() && time.Since(f.At) > time.Duration(c.ShotMaxAge*float64(time.Second)) {
					log.Printf("[%s] track=%d seq=%d -> dropped, waited %.1fs in queue (recogniser is behind)",
						f.CamID, f.TrackID, f.Seq, time.Since(f.At).Seconds())
					store.RemoveShot(f.CamID, f.TrackID, f.Seq)
					store.BroadcastShotRemove(hub, f.CamID, f.TrackID, f.Seq)
					s.Processed.Add(1)
					continue
				}
				handleShot(ctx, c, f, hub, store)
			}
			s.Processed.Add(1)
		}
	}
}

func handleShot(ctx context.Context, c *Global, f Frame, hub *Hub, store *ShotStore) {
	res, err := c.Rec.Recognize(ctx, f.JPEG, f.CamID, f.TrackID, f.Seq)
	if err == nil && (res.Status == "no_face" || res.Status == "no face found") {
		log.Printf("[%s] track=%d seq=%d -> recognizer found no face; removing from gallery", f.CamID, f.TrackID, f.Seq)
		store.RemoveShot(f.CamID, f.TrackID, f.Seq)
		store.BroadcastShotRemove(hub, f.CamID, f.TrackID, f.Seq)
		return
	}

	ev := RecogEvent{Type: "recog", Cam: f.CamID, ID: f.TrackID, Seq: f.Seq, T: time.Now().UnixMilli()}
	if err != nil {
		log.Printf("[%s] recognition error (track=%d seq=%d): %v", f.CamID, f.TrackID, f.Seq, err)
		ev.Status = "error"
	} else {
		ev.Status = res.Status
		ev.Name = res.Name
		ev.Roll = res.Roll
		ev.Similarity = res.Similarity
		ev.Closest = res.Closest
		log.Printf("[%s] track=%d seq=%d (%s) -> %s name=%s roll=%s sim=%.3f resolved=%v server=%.0fms total-since-queued=%.0fms",
			f.CamID, f.TrackID, f.Seq, f.Reason, res.Status, res.Name, res.Roll, res.Similarity, res.Resolved,
			res.Ms, float64(time.Since(f.At).Milliseconds()))
		if res.Resolved {
			c.ResolveTrack(f.CamID, f.TrackID) // stop sending more shots of this person
		} else if res.Status == "unknown" || res.Status == "low_quality" {
			if n := c.NoteUnresolved(f.CamID, f.TrackID); c.MaxUnknown > 0 && n == c.MaxUnknown {
				log.Printf("[%s] track=%d unknown %d times -> no more shots unless the face gets much bigger", f.CamID, f.TrackID, n)
			}
		}
	}
	if b, err := json.Marshal(ev); err == nil {
		hub.PublishRecog(b)
	}
}
