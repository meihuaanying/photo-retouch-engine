"""The single pixel render orchestrator shared by previews, export and batch.

Fixed slots (independent of EditStack push order):
  A cleanup (working res, cached) -> B retouch (working res, cached)
  -> resize to target -> C color (one apply_designed_grade, region_masks=None)
  -> D snow (hard scene gate).
"""
from __future__ import annotations

from pathlib import Path
from typing import Any

import cv2
import numpy as np
from PIL import Image, ImageDraw

from .. import config
from ..errors import EngineError
from ..store import canonical_sha256, sha256_file
from .cache import StageCache, read_png_rgb, rgb_to_u8, save_jpeg_atomic
from .cleanup import run_cleanup_stage
from .grade import run_color_stage
from .retouch import run_retouch_stage
from .snow import detect_face_boxes, run_snow_stage, scale_boxes, scene_gate_reason

PIPELINE_VERSION = "photo-engine-pipeline-v3"


def _resize_quantized(arr: np.ndarray, width: int, height: int) -> np.ndarray:
    u8 = rgb_to_u8(arr)
    if (u8.shape[1], u8.shape[0]) != (int(width), int(height)):
        u8 = cv2.resize(u8, (int(width), int(height)), interpolation=cv2.INTER_AREA)
    return np.ascontiguousarray(u8).astype(np.float32) / 255.0


def _cjk_font(size: int):
    try:
        from .. import runtime_ext

        return runtime_ext.ext().color_engine._cjk_font(size)
    except Exception:
        from PIL import ImageFont

        return ImageFont.load_default(), False


def _union_box(boxes: list[list[float]], width: int, height: int) -> tuple[int, int, int, int] | None:
    xs0, ys0, xs1, ys1 = [], [], [], []
    for b in boxes:
        try:
            x0, y0, x1, y1 = [float(v) for v in b[:4]]
        except Exception:
            continue
        xs0.append(max(0.0, min(float(width), x0)))
        ys0.append(max(0.0, min(float(height), y0)))
        xs1.append(max(0.0, min(float(width), x1)))
        ys1.append(max(0.0, min(float(height), y1)))
    if not xs0:
        return None
    x0, y0, x1, y1 = min(xs0), min(ys0), max(xs1), max(ys1)
    if x1 - x0 < 4 or y1 - y0 < 4:
        return None
    return int(round(x0)), int(round(y0)), int(round(x1)), int(round(y1))


def write_face_detail(before: np.ndarray, after: np.ndarray, boxes: list[list[float]], output: Path, right_label: str = "修后局部") -> Path | None:
    """Crop the union face box (+pad) from before/after, place side by side with headers. Returns path or None."""
    h, w = after.shape[:2]
    ub = _union_box(boxes, w, h)
    if ub is None:
        return None
    x0, y0, x1, y1 = ub
    bw, bh = x1 - x0, y1 - y0
    pad = int(round(max(bw, bh) * 0.28))
    cx0, cy0 = max(0, x0 - pad), max(0, y0 - pad)
    cx1, cy1 = min(w, x1 + pad), min(h, y1 + pad)
    if cx1 - cx0 < 16 or cy1 - cy0 < 16:
        return None
    b = rgb_to_u8(before[cy0:cy1, cx0:cx1])
    a = rgb_to_u8(after[cy0:cy1, cx0:cx1])
    target_h = 520
    scale = target_h / float(a.shape[0])
    target_w = max(32, int(round(a.shape[1] * scale)))
    b = cv2.resize(b, (target_w, target_h), interpolation=cv2.INTER_AREA if scale < 1 else cv2.INTER_LINEAR)
    a = cv2.resize(a, (target_w, target_h), interpolation=cv2.INTER_AREA if scale < 1 else cv2.INTER_LINEAR)
    gutter, header = 14, 52
    canvas = Image.new("RGB", (target_w * 2 + gutter, target_h + header), "#17191D")
    canvas.paste(Image.fromarray(b), (0, header))
    canvas.paste(Image.fromarray(a), (target_w + gutter, header))
    draw = ImageDraw.Draw(canvas)
    font, _cjk = _cjk_font(22)
    draw.text((14, 14), "原图局部", font=font, fill="#E6E9EF")
    draw.text((target_w + gutter + 14, 14), right_label, font=font, fill="#E6E9EF")
    output.parent.mkdir(parents=True, exist_ok=True)
    tmp = output.with_name(f".{output.name}.tmp{output.suffix}")
    canvas.save(tmp, quality=92)
    import os

    os.replace(tmp, output)
    return output


def render_project(
    project,
    *,
    max_side: int | None = None,
    working_png_override: str | Path | None = None,
    include_snow: bool = True,
    color_override: dict[str, Any] | None = None,
    color_strength_override: float | None = None,
    snow_override: dict[str, Any] | None = None,
    snow_strength_override: float | None = None,
    enforce_color_gate: bool = True,
    allow_color_gate_override: bool = False,
    enforce_grade_change: bool = False,
    write_previews: bool = True,
    write_comparison: bool = True,
    tag: str = "preview",
    right_label: str = "调色修图预览",
    trial_key: str | None = None,
) -> dict[str, Any]:
    """Run the fixed-slot pipeline for a Project and save preview/comparison/facial-detail artifacts.

    max_side=None means FULL working resolution (used by export / batch finalize).
    color_override / snow_override enable trial renders without touching project state.
    """
    from .. import runtime_ext

    ext = runtime_ext.ensure_ready()
    view = project.stack().effective_stack_view()
    cache = StageCache(project.cache_dir())
    warnings: list[str] = []

    working_png = working_png_override if working_png_override is not None else project.working_cache_path
    if working_png is None or not Path(working_png).is_file():
        raise EngineError(
            "internal_error",
            "项目缺少工作图缓存 working.png（请重新 project.open 或检查项目目录）",
            details={"project_id": project.project_id},
        )
    working_sha = sha256_file(working_png)
    work_rgb = read_png_rgb(working_png)
    work_h, work_w = work_rgb.shape[:2]
    stage_rgb = work_rgb
    stage_sha = working_sha
    cleanup_report = None
    retouch_summary = None

    # ---- A: cleanup at fixed working resolution --------------------------------------
    if view.get("cleanup_ops"):
        stage_rgb, stage_sha, cleanup_report = run_cleanup_stage(project, stage_rgb, view["cleanup_ops"], cache, stage_sha)

    # ---- B: official retouch + P5 outer contour, once, at working resolution ---------
    if view.get("retouch") is not None:
        rc = view["retouch"]
        stage_rgb, stage_sha, retouch_summary = run_retouch_stage(
            stage_rgb,
            rc.get("params") or {},
            rc.get("contour_preset") or config.DEFAULT_CONTOUR_PRESET,
            float(rc.get("strength", 1.0)),
            cache,
            stage_sha,
        )

    # ---- target resolution -----------------------------------------------------------
    if max_side is None:
        target_w, target_h, scale = work_w, work_h, 1.0
    else:
        scale = min(1.0, float(max_side) / float(max(work_w, work_h)))
        target_w = max(1, int(round(work_w * scale)))
        target_h = max(1, int(round(work_h * scale)))
    base_small = _resize_quantized(stage_rgb, target_w, target_h)
    before_small = _resize_quantized(work_rgb, target_w, target_h)

    metrics: dict[str, Any] = {}
    if retouch_summary is not None:
        metrics["retouch_quality_gate"] = retouch_summary.get("quality_gate")
        metrics["retouch_report"] = retouch_summary
        metrics["faces_detected"] = retouch_summary.get("faces_detected")
        metrics["outer_contour_preset"] = retouch_summary.get("outer_contour_preset")
        metrics["retouch_submodules"] = retouch_summary.get("submodules")
        metrics["body_curve_beauty"] = retouch_summary.get("body_curve_beauty")
        metrics["p5_geometry"] = retouch_summary.get("outer_contour_sculpt")
    if cleanup_report is not None:
        metrics["cleanup_report"] = cleanup_report
        for residue_warning in (cleanup_report.get("boundary_residue") or {}).get("warnings") or []:
            warnings.append(str(residue_warning))

    # ---- C: colour (single apply_designed_grade; region_masks=None keeps official protection) ----
    planned = color_override if color_override is not None else view.get("color")
    color_strength = float(
        color_strength_override if color_strength_override is not None else view.get("color_strength", 1.0)
    )
    final = base_small
    if planned:
        final, color_metrics = run_color_stage(
            base_small,
            planned,
            color_strength,
            enforce_gate=bool(enforce_color_gate),
            allow_override=bool(allow_color_gate_override),
            enforce_grade_change=bool(enforce_grade_change),
            warnings=warnings,
        )
        metrics.update(color_metrics)

    # ---- D: scene-gated snow ---------------------------------------------------------
    snow_cfg = snow_override if snow_override is not None else view.get("snow")
    snow_strength = float(
        snow_strength_override if snow_strength_override is not None else view.get("snow_strength", 1.0)
    )
    scene = str(project.state.get("scene") or "unknown")
    snow_report: dict[str, Any]
    if snow_cfg is None:
        snow_report = {"enabled": False, "skipped": True, "reason": "no_snow_op"}
    else:
        face_boxes_target: list[list[float]] = []
        if include_snow and scene_gate_reason(scene) is None and snow_cfg.get("enabled") is not False:
            if retouch_summary is not None and retouch_summary.get("face_boxes"):
                face_boxes_target = scale_boxes(retouch_summary["face_boxes"], scale, target_w, target_h)
            if not face_boxes_target:
                face_boxes_target = detect_face_boxes(final)
        final, snow_report = run_snow_stage(
            final,
            snow_cfg,
            snow_strength,
            scene=scene,
            seed_key=project.source_sha256,
            face_boxes=face_boxes_target,
            include_snow=bool(include_snow),
        )
    metrics["snow_report"] = snow_report
    metrics["pipeline"] = {
        "version": PIPELINE_VERSION,
        "target_dimensions": [int(target_w), int(target_h)],
        "working_dimensions": [int(work_w), int(work_h)],
        "scale": round(float(scale), 6),
        "max_side": max_side,
        "working_source": "override" if working_png_override is not None else "project",
        "include_snow": bool(include_snow),
        "stage_sha16": stage_sha[:16],
        "slot_order": ["cleanup", "retouch", "color", "snow"],
    }

    # ---- preview artifacts -----------------------------------------------------------
    token = project.state_token()
    digest = canonical_sha256(
        {
            "v": PIPELINE_VERSION,
            "state_token": token,
            "max_side": max_side,
            "working_source": "override" if working_png_override is not None else "project",
            "include_snow": bool(include_snow),
            "color_override": color_override is not None,
            "color_override_sha": canonical_sha256(color_override) if color_override is not None else None,
            "snow_override": snow_override is not None,
            "trial_key": trial_key,
            "color_strength": round(color_strength, 6),
            "snow_strength": round(snow_strength, 6),
            "tag": tag,
        }
    )[:12]
    artifacts: dict[str, Any] = {"preview": None, "comparison": None, "mask_overlay": None, "detail": None}
    preview_path = None
    if write_previews:
        preview_path = project.preview_dir() / f"{tag}_{digest}.jpg"
        save_jpeg_atomic(preview_path, final, quality=95)
        artifacts["preview"] = str(preview_path)
        if write_comparison:
            cmp_path = project.preview_dir() / f"compare_{digest}.jpg"
            try:
                ext.color_engine.comparison(before_small, final, cmp_path, title="人像调色修图", right_label=right_label)
                artifacts["comparison"] = str(cmp_path)
            except Exception as exc:  # preview comparison failure must not destroy a good render
                warnings.append(f"comparison_preview_failed: {type(exc).__name__}: {exc}")
        if retouch_summary is not None and retouch_summary.get("face_boxes"):
            boxes_small = scale_boxes(retouch_summary["face_boxes"], scale, target_w, target_h)
            detail = write_face_detail(
                before_small,
                final,
                boxes_small,
                project.preview_dir() / f"detail_{digest}.jpg",
                right_label=right_label,
            )
            artifacts["detail"] = str(detail) if detail else None

    return {
        "artifacts": artifacts,
        "metrics": metrics,
        "warnings": warnings,
        "data": {
            "render": {
                "digest": digest,
                "preview_path": str(preview_path) if preview_path else None,
                "target_dimensions": [int(target_w), int(target_h)],
                "max_side": max_side,
                "include_snow": bool(include_snow),
            }
        },
        # raw arrays for in-process tests / batch compositing (never serialized into envelopes)
        "final_rgb": final,
        "before_rgb": before_small,
        "stage_rgb_work": stage_rgb,
    }


def preview_hook(project, max_side: int | None = None, include_snow: bool = True) -> dict[str, Any]:
    """Called by handlers after state-only mutations (enforce_color_gate=False: state was already gated at commit)."""
    ms = int(max_side) if max_side else config.preview_default_max_side()
    return render_project(project, max_side=ms, include_snow=include_snow, enforce_color_gate=False)


# register the hook seam (Phase 2 replaces the Phase-1 placeholder)
from ..project import set_render_preview_hook  # noqa: E402

set_render_preview_hook(preview_hook)
