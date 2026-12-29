"""Scene-gated deterministic synthetic snow stage (indoor/unknown ALWAYS skip; engine gate > snow.skip_scene)."""
from __future__ import annotations

from typing import Any

import numpy as np

from .cache import quantize

SNOW_STAGE_VERSION = "snow-scene-gate-v1"


def scene_gate_reason(scene: str | None) -> str | None:
    """Engine-level hard gate: only an explicit 'outdoor' scene may receive snow."""
    text = str(scene or "").strip().lower()
    if text == "indoor":
        return "scene_indoor_skipped"
    if text == "outdoor":
        return None
    return "scene_unknown_skipped"


def _boxes_from_landmarks(faces: list) -> list[list[float]]:
    boxes: list[list[float]] = []
    for face in faces:
        pts = np.asarray(face, dtype=np.float32).reshape(-1, 2)
        if pts.size == 0:
            continue
        boxes.append([float(pts[:, 0].min()), float(pts[:, 1].min()), float(pts[:, 0].max()), float(pts[:, 1].max())])
    return boxes


def detect_face_boxes(rgb: np.ndarray) -> list[list[float]]:
    from .. import runtime_ext

    try:
        faces = runtime_ext.ext().ppe.detect_faces(rgb)
        return _boxes_from_landmarks(faces or [])
    except Exception:
        return []


def scale_boxes(boxes: list[list[float]] | None, scale: float, width: int, height: int) -> list[list[float]]:
    out: list[list[float]] = []
    for b in boxes or []:
        try:
            x0, y0, x1, y1 = [float(v) for v in b[:4]]
        except Exception:
            continue
        out.append([max(0.0, x0 * scale), max(0.0, y0 * scale), min(float(width), x1 * scale), min(float(height), y1 * scale)])
    return out


def run_snow_stage(
    rgb: np.ndarray,
    snow_cfg: dict[str, Any] | None,
    strength: float,
    *,
    scene: str | None,
    seed_key: str,
    face_boxes: list[list[float]] | None,
    include_snow: bool = True,
) -> tuple[np.ndarray, dict[str, Any]]:
    """Apply snow only when scene is outdoor and config enabled. Report always carries enabled/skipped/reason."""
    if snow_cfg is None:
        return rgb, {"enabled": False, "skipped": True, "reason": "no_snow_op"}
    if not include_snow:
        return rgb, {"enabled": False, "skipped": True, "reason": "snow_not_included"}
    reason = scene_gate_reason(scene)
    if reason is not None:
        return rgb, {"enabled": False, "skipped": True, "reason": reason, "scene": str(scene or "unknown")}
    if snow_cfg.get("enabled") is False:
        return rgb, {"enabled": False, "skipped": True, "reason": "snow_disabled", "scene": "outdoor"}
    if float(snow_cfg.get("density", 0.0) or 0.0) <= 0.0:
        return rgb, {"enabled": False, "skipped": True, "reason": "density_zero", "scene": "outdoor"}

    from .. import runtime_ext

    ext = runtime_ext.ensure_ready()
    seed = int(ext.snow_engine.stable_seed(f"{seed_key}|snow_v1"))
    try:
        out, report = ext.photo_workflow.apply_snow(
            np.ascontiguousarray(rgb, dtype=np.float32), dict(snow_cfg), seed=seed, face_boxes=list(face_boxes or [])
        )
    except Exception as exc:
        return rgb, {
            "enabled": False, "skipped": True, "reason": "snow_stage_error",
            "scene": "outdoor", "error": f"{type(exc).__name__}: {exc}",
        }
    out = np.asarray(out, dtype=np.float32)
    if float(strength) < 1.0:
        out = quantize(rgb * (1.0 - float(strength)) + out * float(strength))
    else:
        out = quantize(out)
    report = dict(report or {})
    report["enabled"] = True
    report["skipped"] = False
    report["reason"] = None
    report["scene"] = "outdoor"
    report["seed"] = seed
    report["synthetic"] = True
    report["synthetic_note"] = "合成降雪效果示意，非真实拍摄降雪记录"
    report["strength"] = float(strength)
    return out, report
