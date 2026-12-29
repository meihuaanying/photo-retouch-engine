"""Colour stage: region-aware designed grade + objective colour gates (interactive vs batch policies)."""
from __future__ import annotations

from typing import Any

import cv2
import numpy as np

from ..errors import EngineError
from .cache import quantize


def _skin_candidate_mask(rgb: np.ndarray) -> np.ndarray:
    """YCbCr + HSV skin candidate rule (same as color_engine.analyze_rgb, vectorized)."""
    lum = np.sum(rgb * np.array([0.2126, 0.7152, 0.0722], dtype=np.float32), axis=2)
    hsv = cv2.cvtColor(rgb, cv2.COLOR_RGB2HSV)
    ycrcb = cv2.cvtColor(rgb, cv2.COLOR_RGB2YCrCb)
    return (
        (ycrcb[..., 1] >= 0.52) & (ycrcb[..., 1] <= 0.72)
        & (ycrcb[..., 2] >= 0.32) & (ycrcb[..., 2] <= 0.58)
        & (hsv[..., 1] > 0.08) & (lum > 0.12)
    )


def skin_lab_delta(before: np.ndarray, after: np.ndarray) -> dict[str, Any] | None:
    """Mean CIELAB shift over the same YCbCr skin-candidate pixels of the BEFORE image."""
    from .. import runtime_ext

    rce = runtime_ext.ext().region_color_engine
    mask = _skin_candidate_mask(before)
    n = int(mask.sum())
    if n < 64:
        return None
    lab_b = rce.rgb_to_lab(before[mask])
    lab_a = rce.rgb_to_lab(after[mask])
    mb = lab_b.mean(axis=0)
    ma = lab_a.mean(axis=0)
    return {
        "dL": round(float(ma[0] - mb[0]), 4),
        "da": round(float(ma[1] - mb[1]), 4),
        "db": round(float(ma[2] - mb[2]), 4),
        "before_lab": [round(float(v), 3) for v in mb],
        "after_lab": [round(float(v), 3) for v in ma],
        "pixels": n,
        "method": "ycbcr_skin_candidate_cielab",
    }


def run_color_stage(
    base_rgb: np.ndarray,
    planned_grade: dict[str, Any],
    strength: float,
    *,
    enforce_gate: bool = True,
    allow_override: bool = False,
    enforce_grade_change: bool = False,
    warnings: list[str] | None = None,
) -> tuple[np.ndarray, dict[str, Any]]:
    """Apply apply_designed_grade ONCE on the base (region_masks=None -> official skin protection works)."""
    from .. import runtime_ext

    ext = runtime_ext.ext()
    rce = ext.region_color_engine
    ce = ext.color_engine
    warnings = warnings if warnings is not None else []

    try:
        graded, report = rce.apply_designed_grade(base_rgb, dict(planned_grade), semantic="auto", region_masks=None)
    except ValueError as exc:
        raise EngineError("validation_error", f"调色参数被外部 region_color_engine 拒绝：{exc}", details={"stage": "color", "error": str(exc)})
    except RuntimeError as exc:
        raise EngineError(
            "quality_gate_failed",
            f"调色区域无法应用：{exc}",
            details={"stage": "color", "error": str(exc)},
            state=None,
        )

    strength = float(strength)
    if strength < 1.0:
        graded = quantize(base_rgb * (1.0 - strength) + graded * strength)
    else:
        graded = np.ascontiguousarray(np.clip(graded, 0.0, 1.0).astype(np.float32))

    gate = rce.evaluate_color_quality(base_rgb, graded)
    change = rce.evaluate_grade_change(base_rgb, graded, min_delta_e00=0.8)
    regions_status = {str(item.get("region")): item.get("status") for item in (report.get("regions") or [])}
    metrics: dict[str, Any] = {
        "color_quality_gate": gate,
        "color_grade_change": change,
        "color_report": report,
        "regions_status": regions_status,
        "skin_protection": report.get("skin_protection"),
        "skin_lab_delta": skin_lab_delta(base_rgb, graded),
        "color_mean_delta_e00": round(float(rce.mean_delta_e_2000(base_rgb, graded)), 5),
        "highlight_clip_increase_pct": gate.get("highlight_clip_increase_pct"),
        "shadow_clip_increase_pct": gate.get("shadow_clip_increase_pct"),
        "saturation_drop_ratio": gate.get("saturation_drop_ratio"),
        "color_strength": strength,
    }
    failed = [k for k, v in (gate.get("checks") or {}).items() if not v]
    if not gate.get("pass"):
        if enforce_gate and not allow_override:
            raise EngineError(
                "quality_gate_failed",
                f"色彩质量门未通过（failed_checks={failed}）；如需交互式强制采用请显式传 override_quality_gate=true",
                details={"stage": "color", "report": gate, "failed_checks": failed, "color_report": report},
            )
        if allow_override:
            warnings.append(f"color_quality_gate_override: 已显式 override_quality_gate=true 强行采用未过门色彩（failed_checks={failed}）")
    if not change.get("pass"):
        msg = f"调色前后变化过小（CIEDE2000={change.get('mean_delta_e00')} < 0.8）"
        if enforce_grade_change:
            raise EngineError(
                "quality_gate_failed",
                f"批量正式模式禁止无实质调色变化的方案：{msg}",
                details={"stage": "color_change", "report": change},
            )
        warnings.append(msg)
    return graded, metrics
