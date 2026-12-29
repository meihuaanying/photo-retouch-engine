"""Deterministic procedural non-face skin-tone texture fixtures (pure math, zero real portrait pixels).

These replace binary .npz crops from real portraits in the public repository. They are smooth
multi-scale shaded warm/neutral skin-tone textures with fine micro-grain and NO facial features,
eyes, nose, mouth, hair or contours, generated on the fly with fixed seeds.
"""
from __future__ import annotations

import cv2
import numpy as np

# (name, base_rgb, seed, blush_shift, warmth) - calibrated against vital_cream_rosy
SYNTHETIC_SKIN_SPECS = (
    ("synth_fair_warm", (218, 180, 156), 101, (7, -3), 0.2),
    ("synth_medium_neutral", (204, 165, 142), 202, (6, -2), 0.0),
)


def synthetic_skin_patch(spec: tuple, size: int = 320) -> np.ndarray:
    """Build one 320x320 (or size x size) RGB uint8 procedural skin-tone texture array."""
    _name, base_rgb, seed, blush_shift, warmth = spec
    h = w = int(size)
    rng = np.random.default_rng(seed)
    yy, xx = np.mgrid[0:h, 0:w].astype(np.float32)
    xn = xx / max(w - 1, 1)
    yn = yy / max(h - 1, 1)
    shading_strength = 0.22
    lobe1 = np.exp(-(((xn - 0.36) ** 2) / 0.11 + ((yn - 0.42) ** 2) / 0.14))
    lobe2 = np.exp(-(((xn - 0.70) ** 2) / 0.14 + ((yn - 0.58) ** 2) / 0.16))
    shade = 1.0 - shading_strength * (0.5 - 0.35 * (xn - 0.5) + 0.35 * (yn - 0.5)) + 0.10 * (lobe1 - lobe2)
    arr = np.zeros((h, w, 3), dtype=np.float32)
    for c in range(3):
        arr[..., c] = float(base_rgb[c]) * shade
    blush = (
        np.exp(-(((xn - 0.30) ** 2) / 0.05 + ((yn - 0.62) ** 2) / 0.06))
        + 0.8 * np.exp(-(((xn - 0.76) ** 2) / 0.05 + ((yn - 0.40) ** 2) / 0.06))
    )
    arr[..., 0] += blush_shift[0] * blush
    arr[..., 1] += blush_shift[1] * blush
    arr[..., 2] += warmth * 5.0 - 0.5 * blush
    n1 = rng.normal(0.0, 1.0, (h, w)).astype(np.float32)
    tex = cv2.GaussianBlur(n1, (0, 0), 0.7) * 2.6 + cv2.GaussianBlur(
        rng.normal(0.0, 1.0, (h, w)).astype(np.float32), (0, 0), 3.0
    ) * 3.2
    arr[..., 0] += tex
    arr[..., 1] += tex * 0.95
    arr[..., 2] += tex * 0.9
    return np.clip(arr, 0, 255).astype(np.uint8)
