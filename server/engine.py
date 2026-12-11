"""Thin wrapper around InsightFace (SCRFD detector + ArcFace embeddings, CPU only).

Anything that offers `faces(bgr_image) -> [Face, ...]` can be plugged into AttendanceService,
which is how the test-suite runs without the 280 MB model pack.
"""
import os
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
    def __init__(self, model="buffalo_l", det_size=(640, 640), fast_det_size=None):
        from insightface.app import FaceAnalysis  # imported here so tests need not have it

        providers = ["CPUExecutionProvider"]
        try:
            # skip landmark/gender/age models: we only need detection + recognition (faster, less RAM)
            self.app = FaceAnalysis(name=model, allowed_modules=["detection", "recognition"], providers=providers)
        except TypeError:
            self.app = FaceAnalysis(name=model, providers=providers)
        self.app.prepare(ctx_id=-1, det_size=det_size)
        self._lock = threading.Lock()
        self._det_size = tuple(det_size)
        # Gate crops are small head-and-shoulders images, so the detector does not need 640x640
        # (4x the work of 320x320 on a CPU). Enrolment photos still use the full size.
        if fast_det_size is None:
            n = int(os.environ.get("MG_FAST_DET", "320") or 0)
            fast_det_size = (n, n) if n >= 160 else self._det_size
        self._fast_det_size = tuple(fast_det_size)

    def _set_det_size(self, size):
        det = getattr(self.app, "det_model", None)
        if det is not None and tuple(getattr(det, "input_size", ()) or ()) != tuple(size):
            det.input_size = tuple(size)

    def faces(self, bgr, fast=False):
        with self._lock:
            self._set_det_size(self._fast_det_size if fast else self._det_size)
            found = self.app.get(bgr)
        out = []
        for f in found:
            e = np.asarray(f.normed_embedding, dtype=np.float32)
            n = float(np.linalg.norm(e))
            if n > 0:
                e = e / n
            out.append(Face(tuple(float(v) for v in f.bbox), float(f.det_score), e))
        return out
