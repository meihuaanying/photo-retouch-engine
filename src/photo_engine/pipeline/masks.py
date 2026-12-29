"""Cleanup mask rasterisation from normalized boxes / polygons / mask_path, feathered overlay preview.

The box/polygon is a *core* region, not the final mask: boxes expand outward by
``expand_ratio`` (default 0.08) and raster masks are dilated a little before
feathering so the inpainting context sees the whole object plus its soft edge.
"""
from __future__ import annotations

import secrets
from pathlib import Path
from typing import Any

import cv2
import numpy as np
from PIL import Image

from ..errors import EngineError
from ..store import atomic_write_bytes, iso_now, sha256_file
from .cache import read_png_rgb, write_png_atomic
from .decode import load_working_rgb


DEFAULT_EXPAND_RATIO = 0.08


def effective_expand_ratio(req: dict[str, Any]) -> float:
    value = req.get("expand_ratio")
    return DEFAULT_EXPAND_RATIO if value is None else float(value)


def resolve_dilate_px(req: dict[str, Any], width: int, height: int) -> int:
    """Dilation after rasterisation. Explicit value wins; polygons / mask_path get an auto margin.

    Pure boxes rely on ``expand_ratio`` (relative margin) so their auto dilation is 0;
    when both are zero the caller should surface a margin warning.
    """
    value = req.get("dilate_px")
    if value is not None:
        return int(value)
    if req.get("polygons_norm") or req.get("mask_path"):
        return max(2, min(48, int(round(max(width, height) * 0.006))))
    return 0


def mask_margin_warnings(ratio: float, dilate_px: int) -> list[str]:
    if ratio <= 0.0 and dilate_px <= 0:
        return [
            "cleanup_mask_no_margin: expand_ratio=0 且 dilate_px=0，蒙版紧贴物体边缘；"
            "LaMa 修复容易在边界留下色边/鬼影，建议 expand_ratio>=0.05 或 dilate_px>0"
        ]
    return []


def _is_num(v: Any) -> bool:
    return isinstance(v, (int, float)) and not isinstance(v, bool) and np.isfinite(float(v))


def _validate_boxes(boxes: Any) -> list[list[float]]:
    if not isinstance(boxes, list) or not boxes:
        raise EngineError("validation_error", "boxes_norm 必须是非空数组 [[x0,y0,x1,y1], ...]")
    out: list[list[float]] = []
    for i, box in enumerate(boxes):
        if not isinstance(box, (list, tuple)) or len(box) != 4 or not all(_is_num(v) for v in box):
            raise EngineError("validation_error", f"boxes_norm[{i}] 必须是 4 个 [0,1] 浮点数", details={"index": i})
        x0, y0, x1, y1 = [float(v) for v in box]
        if min(x0, y0, x1, y1) < 0.0 or max(x0, y0, x1, y1) > 1.0:
            raise EngineError("validation_error", f"boxes_norm[{i}] 超出 [0,1] 归一化范围", details={"index": i, "box": [x0, y0, x1, y1]})
        if x1 <= x0 or y1 <= y0:
            raise EngineError("validation_error", f"boxes_norm[{i}] 需要 x1>x0 且 y1>y0", details={"index": i, "box": [x0, y0, x1, y1]})
        out.append([x0, y0, x1, y1])
    return out


def _validate_polygons(polygons: Any) -> list[list[list[float]]]:
    if not isinstance(polygons, list) or not polygons:
        raise EngineError("validation_error", "polygons_norm 必须是非空数组 [[[x,y], ...], ...]")
    out: list[list[list[float]]] = []
    for i, poly in enumerate(polygons):
        if not isinstance(poly, (list, tuple)) or len(poly) < 3:
            raise EngineError("validation_error", f"polygons_norm[{i}] 至少需要 3 个点", details={"index": i})
        pts: list[list[float]] = []
        for j, point in enumerate(poly):
            if not isinstance(point, (list, tuple)) or len(point) != 2 or not all(_is_num(v) for v in point):
                raise EngineError("validation_error", f"polygons_norm[{i}][{j}] 必须是 [x,y]", details={"index": i, "point": j})
            x, y = float(point[0]), float(point[1])
            if not (0.0 <= x <= 1.0 and 0.0 <= y <= 1.0):
                raise EngineError("validation_error", f"polygons_norm[{i}][{j}] 超出 [0,1] 范围", details={"index": i, "point": j})
            pts.append([x, y])
        out.append(pts)
    return out


def build_mask_array(req: dict[str, Any], width: int, height: int) -> np.ndarray:
    """Return a uint8 mask (same HxW as the working image): 0=keep, 255=full cleanup, 1..254=feather."""
    mask = np.zeros((height, width), dtype=np.uint8)
    drew = False
    if req.get("boxes_norm"):
        boxes = _validate_boxes(req["boxes_norm"])
        ratio = effective_expand_ratio(req)
        for x0, y0, x1, y1 in boxes:
            bw, bh = (x1 - x0) * width, (y1 - y0) * height
            ex, ey = bw * ratio, bh * ratio
            ax0 = int(round(max(0.0, x0 * width - ex)))
            ay0 = int(round(max(0.0, y0 * height - ey)))
            ax1 = int(round(min(float(width), x1 * width + ex)))
            ay1 = int(round(min(float(height), y1 * height + ey)))
            if ax1 > ax0 and ay1 > ay0:
                cv2.rectangle(mask, (ax0, ay0), (ax1 - 1, ay1 - 1), 255, thickness=-1)
                drew = True
    if req.get("polygons_norm"):
        polygons = _validate_polygons(req["polygons_norm"])
        for poly in polygons:
            pts = np.array([[int(round(x * (width - 1))), int(round(y * (height - 1)))] for x, y in poly], dtype=np.int32)
            if len(pts) >= 3:
                cv2.fillPoly(mask, [pts], 255)
                drew = True
    if req.get("mask_path"):
        mp = Path(str(req["mask_path"])).expanduser()
        if not mp.is_file():
            raise EngineError("validation_error", f"mask_path 不存在：{mp}", details={"mask_path": str(mp)})
        try:
            with Image.open(mp) as im:
                arr = np.asarray(im.convert("L"), dtype=np.uint8)
        except Exception as exc:
            raise EngineError("validation_error", f"无法读取 mask_path：{mp}: {exc}", details={"mask_path": str(mp)})
        if arr.shape[:2] != (height, width):
            arr = cv2.resize(arr, (width, height), interpolation=cv2.INTER_NEAREST)
        mask = np.maximum(mask, arr)
        drew = True

    if not drew or int(mask.max()) == 0:
        raise EngineError("validation_error", "生成的蒙版为空（boxes_norm/polygons_norm/mask_path 未覆盖任何像素）")
    dilate_px = resolve_dilate_px(req, width, height)
    if dilate_px > 0:
        core = (mask > 0).astype(np.uint8) * 255
        kernel = cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (2 * dilate_px + 1, 2 * dilate_px + 1))
        mask = cv2.dilate(core, kernel)
    feather = float(req.get("feather") or 0.0)
    if feather > 0:
        blurred = cv2.GaussianBlur(mask.astype(np.float32), (0, 0), sigmaX=feather)
        mask = np.round(np.clip(blurred, 0, 255)).astype(np.uint8)
        if int(mask.max()) == 0:
            raise EngineError("validation_error", "羽化后蒙版为空")
    return mask


def make_mask_overlay(orig_rgb: np.ndarray, mask: np.ndarray) -> np.ndarray:
    """Semi-transparent red fill + 2-3px bright cyan outline, ONLY on mask>0 pixels.

    The outline is a closed band measured from the inner edge of the mask
    (distance transform <= 2px for small images, 3px otherwise).  Bright cyan
    stays visible against red/cyan/white clutter.  Pixels outside the mask are
    bit-identical to the original image, so the overlay can be used to audit
    exactly which pixels cleanup is allowed to touch.
    """
    alpha = (mask.astype(np.float32) / 255.0)[..., None] * 0.5
    color = np.array([1.0, 0.16, 0.14], dtype=np.float32)
    out = orig_rgb * (1.0 - alpha) + color * alpha
    inside = mask > 0
    outline_px = 0
    if inside.any():
        outline_px = 2 if min(mask.shape[:2]) < 400 else 3
        dist = cv2.distanceTransform(inside.astype(np.uint8), cv2.DIST_L2, 3)
        rim_mask = inside & (dist <= float(outline_px))
        rim = np.array([0.05, 1.0, 0.95], dtype=np.float32)
        out[rim_mask] = orig_rgb[rim_mask] * 0.12 + rim * 0.88
    # punch-through exact copy outside to guarantee bit equality
    outside = ~inside
    out[outside] = orig_rgb[outside]
    return np.clip(out, 0.0, 1.0).astype(np.float32)


def write_mask_png(path: Path, mask: np.ndarray) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    ok, buf = cv2.imencode(".png", mask)
    if not ok:
        raise RuntimeError("mask png encode failed")
    atomic_write_bytes(path, buf.tobytes())


def prepare_masks_for_project(project, req: dict[str, Any]) -> dict[str, Any]:
    dims = project.state.get("working_dimensions")
    if not dims:
        raise EngineError("internal_error", "项目缺少 working_dimensions，无法生成蒙版")
    width, height = int(dims[0]), int(dims[1])
    ratio = effective_expand_ratio(req)
    dilate_px = resolve_dilate_px(req, width, height)
    mask = build_mask_array(req, width, height)
    cleanup_id = "c_" + secrets.token_hex(4)
    mask_dir = project.project_dir / "masks"
    mask_path = mask_dir / f"{cleanup_id}.png"
    write_mask_png(mask_path, mask)
    mask_sha = sha256_file(mask_path)
    orig = load_working_rgb(project)
    if orig.shape[:2] != mask.shape[:2]:
        raise EngineError("internal_error", f"工作图与蒙版尺寸不一致：{orig.shape[:2]} vs {mask.shape[:2]}")
    overlay = make_mask_overlay(orig, mask)
    overlay_path = project.preview_dir() / f"mask_overlay_{cleanup_id}.png"
    write_png_atomic(overlay_path, overlay)
    item = {
        "id": cleanup_id,
        "mask_path": f"masks/{cleanup_id}.png",
        "mask_sha256": mask_sha,
        "approved": False,
        "created_at": iso_now(),
        "label": str(req.get("label") or ""),
        "boxes_norm": req.get("boxes_norm"),
        "polygons_norm": req.get("polygons_norm"),
        "mask_source_path": req.get("mask_path"),
        "expand_ratio": ratio,
        "dilate_px": dilate_px,
        "effective_margin": {
            "box_expand_ratio": ratio,
            "dilate_px": dilate_px,
            "feather": float(req.get("feather") or 0.0),
        },
        "feather": float(req.get("feather") or 0.0),
        "mask_pixels": int((mask > 0).sum()),
        "dimensions": [width, height],
        "mask_overlay": str(overlay_path),
    }
    return {
        "item": item,
        "mask_overlay": str(overlay_path),
        "warnings": mask_margin_warnings(ratio, dilate_px),
    }
