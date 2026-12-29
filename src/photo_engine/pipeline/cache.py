"""Disk stage cache (lossless PNG intermediates) and JSON-safe helpers for pixel data."""
from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Any

import cv2
import numpy as np

from ..store import atomic_write_bytes, atomic_write_text, canonical_json, canonical_sha256, sha256_file


def quantize(arr: np.ndarray) -> np.ndarray:
    """Round a float RGB image to the 8-bit grid (so a PNG round-trip is exactly lossless)."""
    return (np.round(np.clip(arr, 0.0, 1.0) * 255.0).astype(np.uint8)).astype(np.float32) / 255.0


def rgb_to_u8(arr: np.ndarray) -> np.ndarray:
    return np.round(np.clip(arr, 0.0, 1.0) * 255.0).astype(np.uint8)


def read_png_rgb(path: str | os.PathLike[str]) -> np.ndarray:
    data = np.fromfile(str(path), dtype=np.uint8)
    bgr = cv2.imdecode(data, cv2.IMREAD_COLOR)
    if bgr is None:
        raise ValueError(f"cannot decode PNG cache: {path}")
    return cv2.cvtColor(bgr, cv2.COLOR_BGR2RGB).astype(np.float32) / 255.0


def write_png_atomic(path: str | os.PathLike[str], arr: np.ndarray) -> Path:
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    u8 = rgb_to_u8(arr)
    ok, buf = cv2.imencode(".png", cv2.cvtColor(u8, cv2.COLOR_RGB2BGR), [cv2.IMWRITE_PNG_COMPRESSION, 3])
    if not ok:
        raise RuntimeError(f"PNG encode failed: {path}")
    return atomic_write_bytes(path, buf.tobytes())


def save_jpeg_atomic(path: str | os.PathLike[str], arr: np.ndarray, *, quality: int = 95) -> Path:
    """Save a JPG via the read-only color_engine.save_rgb (quality 95 + subsampling=0), atomically."""
    from .. import runtime_ext

    ce = runtime_ext.ext().color_engine
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f".{path.stem}.{os.getpid()}.tmp{path.suffix}")
    try:
        ce.save_rgb(tmp, np.clip(arr, 0, 1).astype(np.float32), None, quality=quality)
        os.replace(tmp, path)
    finally:
        try:
            tmp.unlink(missing_ok=True)
        except OSError:
            pass
    return path


def json_safe(obj: Any) -> Any:
    """Recursively convert numpy scalars/arrays and other non-JSON values to safe forms."""
    if isinstance(obj, dict):
        return {str(k): json_safe(v) for k, v in obj.items()}
    if isinstance(obj, (list, tuple)):
        return [json_safe(v) for v in obj]
    if isinstance(obj, np.ndarray):
        return obj.tolist()
    if isinstance(obj, np.generic):
        return obj.item()
    if isinstance(obj, (str, int, float, bool)) or obj is None:
        return obj
    if isinstance(obj, Path):
        return str(obj)
    return str(obj)


class StageCache:
    """Content-addressed stage cache under a directory (project cache/ or batch staging cache/)."""

    def __init__(self, root: str | os.PathLike[str]) -> None:
        self.root = Path(root)
        self.root.mkdir(parents=True, exist_ok=True)

    def path(self, kind: str, key: str, suffix: str = ".png") -> Path:
        return self.root / f"{kind}_{key[:20]}{suffix}"

    def has(self, kind: str, key: str) -> bool:
        return self.path(kind, key).is_file()

    def save_png(self, kind: str, key: str, arr: np.ndarray) -> Path:
        return write_png_atomic(self.path(kind, key), arr)

    def load_png(self, kind: str, key: str) -> np.ndarray | None:
        target = self.path(kind, key)
        if not target.is_file():
            return None
        try:
            return read_png_rgb(target)
        except Exception:
            return None

    def save_json(self, kind: str, key: str, data: Any) -> Path:
        return atomic_write_text(self.path(kind, key, ".json"), json.dumps(json_safe(data), ensure_ascii=False))

    def load_json(self, kind: str, key: str) -> Any | None:
        target = self.path(kind, key, ".json")
        if not target.is_file():
            return None
        try:
            return json.loads(target.read_text(encoding="utf-8"))
        except Exception:
            return None

    def file_sha(self, kind: str, key: str) -> str:
        return sha256_file(self.path(kind, key))


def content_key(payload: Any) -> str:
    return canonical_sha256(payload)
