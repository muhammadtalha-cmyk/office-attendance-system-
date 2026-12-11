"""Deterministic fake face engine shared by the golden test and the unit tests.

A synthetic "face image" is a solid colour block. The centre pixel (B, G, R) encodes everything:
    B / 10  -> identity index i          (unit vector e_i)
    G       -> angle in degrees toward identity i+1:  v = cos(G) e_i + sin(G) e_(i+1)
    R       -> 0: det 0.90 | 1: two faces in the picture | 10..99: det = R/100
    B > 250 -> white image, no face
Cosine similarity between two probes is therefore exactly controllable (PNG is lossless).
"""
import math

import numpy as np
import cv2


def vec(ident, angle_deg=0.0):
    v = np.zeros(512, np.float32)
    a = math.radians(angle_deg)
    v[ident] = math.cos(a)
    if angle_deg:
        v[ident + 1] = math.sin(a)
    return v / np.linalg.norm(v)


def png(ident, angle=0, size=200, r=0, white=False):
    px = (255, 255, 255) if white else (ident * 10, angle, r)
    ok, buf = cv2.imencode(".png", np.full((size, size, 3), px, np.uint8))
    assert ok
    return buf.tobytes()


def make_engine(Face):
    class FakeEngine:
        def faces(self, bgr, fast=False):
            h, w = bgr.shape[:2]
            b, g, r = (float(x) for x in bgr[h // 2, w // 2])
            if b > 250:
                return []
            ident = int(round(b / 10.0))
            v = vec(ident, g)
            if r == 1:
                return [Face((w * .2, h * .2, w * .8, h * .8), 0.9, v),
                        Face((0, 0, w * .7, h * .7), 0.9, vec(ident + 7))]
            det = 0.9 if r == 0 else r / 100.0
            return [Face((w * .2, h * .2, w * .8, h * .8), det, v)]
    return FakeEngine()
