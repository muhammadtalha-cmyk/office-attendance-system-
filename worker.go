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
				if f.Reason == "bestshot" && c.IsResolved(f.CamID, f.TrackID) {
					store.RemoveShot(f.CamID, f.TrackID, f.Seq)
					store.BroadcastGallery(hub, true)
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
		store.BroadcastGallery(hub, true)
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
		log.Printf("[%s] track=%d seq=%d (%s) -> %s name=%s roll=%s sim=%.3f resolved=%v",
			f.CamID, f.TrackID, f.Seq, f.Reason, res.Status, res.Name, res.Roll, res.Similarity, res.Resolved)
		if res.Resolved {
			c.ResolveTrack(f.CamID, f.TrackID) // stop sending more shots of this person
		}
	}
	if b, err := json.Marshal(ev); err == nil {
		hub.PublishRecog(b)
	}
}
