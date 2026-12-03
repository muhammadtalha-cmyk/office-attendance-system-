"""Thin wrapper around InsightFace (SCRFD detector + ArcFace embeddings, CPU only).

Anything that offers `faces(bgr_image) -> [Face, ...]` can be plugged into AttendanceService,
which is how the test-suite runs without the 280 MB model pack.
"""
import threading

import numpy as np


class Face:
    __slots__ = ("bbox", "det_score", "emb")

    def __init__(self, bbox, det_score, emb):
        self.bbox = bbox            # (x1, y1, x2, y2)
        self.det_score = det_score  # detector confidence 0..1
        self.emb = emb              # L2-normalised float32 vector (512-D)

    @property
    def width(self):
        return self.bbox[2] - self.bbox[0]

    @property
    def area(self):
        return max(0.0, self.bbox[2] - self.bbox[0]) * max(0.0, self.bbox[3] - self.bbox[1])


class InsightEngine:
    def __init__(self, model="buffalo_l", det_size=(640, 640)):
        from insightface.app import FaceAnalysis  # imported here so tests need not have it

        providers = ["CPUExecutionProvider"]
        try:
            # skip landmark/gender/age models: we only need detection + recognition (faster, less RAM)
            self.app = FaceAnalysis(name=model, allowed_modules=["detection", "recognition"], providers=providers)
        except TypeError:
            self.app = FaceAnalysis(name=model, providers=providers)
        self.app.prepare(ctx_id=-1, det_size=det_size)
        self._lock = threading.Lock()

    def faces(self, bgr):
        with self._lock:
            found = self.app.get(bgr)
        out = []
        for f in found:
            e = np.asarray(f.normed_embedding, dtype=np.float32)
            n = float(np.linalg.norm(e))
            if n > 0:
                e = e / n
            out.append(Face(tuple(float(v) for v in f.bbox), float(f.det_score), e))
        return out
