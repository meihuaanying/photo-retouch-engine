"""Real Big-LaMa cleanup stage at fixed working resolution, with strict outside-mask pixel protection."""
from __future__ import annotations

from pathlib import Path
from typing import Any

import cv2
import numpy as np

from ..errors import EngineError
from ..store import canonical_sha256, sha256_file
from .cache import StageCache, quantize

CLEANUP_STAGE_VERSION = "big-lama-protected-v2"


def _redness_255(rgb: np.ndarray) -> np.ndarray:
    """Simple red-cast indicator R - max(G,B) on a 0..255 scale (works for white / red patches)."""
    arr = np.clip(rgb, 0.0, 1.0).astype(np.float32) * 255.0
    return arr[..., 0] - np.maximum(arr[..., 1], arr[..., 2])


def boundary_residue_check(before: np.ndarray, after: np.ndarray, mask: np.ndarray) -> dict[str, Any] | None:
    """Cheap boundary-residue risk metric for one cleanup op (0..255 colour scale).

    Inpainting a too-tight mask often leaves a rim of the removed object inside the
    mask edge: the inner ring is redder than the just-outside background.  Measure
    the p95 redness of a thin inner ring vs a thin outer ring, plus the mean Lab
    shift.  It is a risk indicator, not a hard quality gate.
    """
    inside = mask > 0
    height, width = mask.shape[:2]
    if not inside.any() or bool(inside.all()):
        return None
    band_px = max(3, min(24, int(round(max(height, width) * 0.006))))
    inside_u8 = inside.astype(np.uint8)
    dist_in = cv2.distanceTransform(inside_u8, cv2.DIST_L2, 5)
    dist_out = cv2.distanceTransform(1 - inside_u8, cv2.DIST_L2, 5)
    inner = inside & (dist_in <= float(band_px))
    outer = (~inside) & (dist_out <= float(band_px))
    if not inner.any() or not outer.any():
        return None
    red = _redness_255(after)
    inner_p95 = float(np.percentile(red[inner], 95))
    outer_p95 = float(np.percentile(red[outer], 95))
    excess = inner_p95 - outer_p95
    before_inner_p95 = float(np.percentile(_redness_255(before)[inner], 95))
    # mean Lab distance between the two rings (same 0..255-ish scale is not comparable to deltaE00,
    # so it is reported as a plain lab_distance field, only as a secondary hint).
    try:
        lab_after = cv2.cvtColor(np.clip(after, 0.0, 1.0).astype(np.float32), cv2.COLOR_RGB2LAB)
        lab_inner = lab_after[inner].mean(axis=0)
        lab_outer = lab_after[outer].mean(axis=0)
        lab_gap = float(np.linalg.norm(lab_inner - lab_outer))
    except Exception:  # pragma: no cover - defensive
        lab_gap = 0.0
    suspected = bool(excess >= 10.0 and inner_p95 >= 15.0)
    return {
        "band_px": band_px,
        "inner_pixels": int(inner.sum()),
        "outer_pixels": int(outer.sum()),
        "inner_redness_p95": round(inner_p95, 3),
        "outer_redness_p95": round(outer_p95, 3),
        "redness_excess_p95": round(excess, 3),
        "before_inner_redness_p95": round(before_inner_p95, 3),
        "inner_outer_lab_distance": round(lab_gap, 3),
        "level": "suspected" if suspected else "ok",
    }


def _boundary_warning(entry: dict[str, Any], index: int) -> str:
    return (
        f"cleanup_boundary_residue_suspected: op[{index}] 蒙版内边界红色残留 p95={entry['inner_redness_p95']:.1f}/255，"
        f"外侧背景 p95={entry['outer_redness_p95']:.1f}/255（excess={entry['redness_excess_p95']:.1f}）；"
        "建议增大 expand_ratio/dilate_px、检查蒙版是否只圈住目标物，或人工复核该处边界"
    )


def _load_mask(project, item: dict[str, Any]) -> np.ndarray:
    mask_path = project.project_dir / str(item.get("mask_path", ""))
    if not mask_path.is_file():
        raise EngineError(
            "validation_error",
            f"蒙版文件不存在：{mask_path}",
            details={"cleanup_id": item.get("id"), "mask_path": str(mask_path)},
        )
    current_sha = sha256_file(mask_path)
    expected = str(item.get("mask_sha256") or "")
    if current_sha != expected:
        raise EngineError(
            "validation_error",
            "蒙版文件字节已被修改（mask_sha256 与登记不一致），拒绝清理；请重新 object.prepare_masks 并重新批准",
            details={"cleanup_id": item.get("id"), "expected_sha256": expected, "actual_sha256": current_sha},
        )
    data = np.fromfile(str(mask_path), dtype=np.uint8)
    mask = cv2.imdecode(data, cv2.IMREAD_GRAYSCALE)
    if mask is None:
        raise EngineError("validation_error", f"蒙版无法解码：{mask_path}", details={"cleanup_id": item.get("id")})
    return mask


def run_cleanup_stage(
    project,
    base_rgb: np.ndarray,
    cleanup_ops: list[dict[str, Any]],
    cache: StageCache,
    base_file_sha: str,
) -> tuple[np.ndarray, str, dict[str, Any]]:
    """Apply cleanup ops in order on the working-res RGB array. Returns (rgb, result_png_sha, report)."""
    from .. import runtime_ext

    ext = runtime_ext.ext()
    items = {str(it.get("id")): it for it in project.state.get("cleanup_items", [])}
    height, width = base_rgb.shape[:2]

    op_specs: list[dict[str, Any]] = []
    masks_per_op: list[np.ndarray] = []
    for op in cleanup_ops:
        ids = [str(cid) for cid in (op.get("cleanup_ids") or [])]
        entries = []
        union = np.zeros((height, width), dtype=np.uint8)
        for cid in ids:
            item = items.get(cid)
            if item is None:
                raise EngineError("validation_error", f"cleanup_id 不存在：{cid}", details={"cleanup_id": cid})
            mask = _load_mask(project, item)
            if mask.shape[:2] != (height, width):
                mask = cv2.resize(mask, (width, height), interpolation=cv2.INTER_NEAREST)
            union = np.maximum(union, mask)
            entries.append({"id": cid, "mask_sha256": item.get("mask_sha256")})
        if not entries:
            raise EngineError("validation_error", "cleanup op 没有 cleanup_ids", details={"op_id": op.get("op_id")})
        op_specs.append({"cleanup_ids": ids, "mask_shas": [e["mask_sha256"] for e in entries], "strength": float(op.get("strength", 1.0))})
        masks_per_op.append(union)

    key = canonical_sha256({"v": CLEANUP_STAGE_VERSION, "base_sha": base_file_sha, "ops": op_specs})
    cached = cache.load_png("cleanup", key)
    cached_report = cache.load_json("cleanup", key)
    if cached is not None and cached_report is not None and cached.shape[:2] == (height, width):
        return cached, cache.file_sha("cleanup", key), cached_report

    rgb = base_rgb.astype(np.float32, copy=True)
    reports: list[dict[str, Any]] = []
    residue_ops: list[dict[str, Any]] = []
    for op, mask, spec in zip(cleanup_ops, masks_per_op, op_specs):
        mask_u8 = (mask > 0).astype(np.uint8) * 255
        before = rgb
        if not mask_u8.any():
            reports.append({"op_id": op.get("op_id"), "cleanup_ids": spec["cleanup_ids"], "mask_pixels": 0, "changed_pixels": 0, "strength": spec["strength"]})
            continue
        inpainted = np.asarray(ext.lama_engine.inpaint(before, mask_u8), dtype=np.float32)
        if inpainted.shape[:2] != before.shape[:2]:
            inpainted = cv2.resize(inpainted, (before.shape[1], before.shape[0]), interpolation=cv2.INTER_CUBIC)
        inpainted = np.clip(inpainted, 0.0, 1.0)
        strength = float(spec["strength"])
        target = before * (1.0 - strength) + inpainted * strength
        m3 = (mask.astype(np.float32) / 255.0)[..., None]
        mixed = before * (1.0 - m3) + target * m3
        new_rgb = quantize(mixed)
        outside = mask == 0
        new_rgb[outside] = before[outside]
        if not np.array_equal(new_rgb[outside], before[outside]):  # pragma: no cover - defensive
            raise EngineError("quality_gate_failed", "清理阶段蒙版外像素发生改变（保护失败）", details={"stage": "cleanup"})
        changed = int(np.any(np.abs(new_rgb - before) > 1e-6, axis=2).sum())
        entry = {
            "op_id": op.get("op_id"),
            "cleanup_ids": spec["cleanup_ids"],
            "mask_pixels": int((mask > 0).sum()),
            "changed_pixels": changed,
            "strength": strength,
            "outside_mask_unchanged": True,
        }
        residue = boundary_residue_check(before, new_rgb, mask)
        if residue is not None:
            residue = {"op_id": op.get("op_id"), **residue}
            residue_ops.append(residue)
            entry["boundary_residue"] = {k: v for k, v in residue.items() if k != "op_id"}
        reports.append(entry)
        rgb = new_rgb

    warnings: list[str] = []
    for i, entry in enumerate(residue_ops):
        if entry.get("level") == "suspected":
            warnings.append(_boundary_warning(entry, i))
    suspected_any = any(e.get("level") == "suspected" for e in residue_ops)
    boundary_summary = {
        "level": ("suspected" if suspected_any else ("ok" if residue_ops else "unavailable")),
        "suspected": suspected_any,
        "band_px": max((int(e.get("band_px", 0)) for e in residue_ops), default=0),
        "max_redness_excess_p95": max((float(e.get("redness_excess_p95", 0.0)) for e in residue_ops), default=0.0),
        "ops": residue_ops,
        "warnings": warnings,
    }
    report = {
        "stage": "cleanup",
        "backend": "standalone_big_lama_jit",
        "ops": reports,
        "outside_mask_unchanged": True,
        "boundary_residue": boundary_summary,
        "cache_key": key,
        "version": CLEANUP_STAGE_VERSION,
    }
    cache.save_png("cleanup", key, rgb)
    cache.save_json("cleanup", key, report)
    return rgb, cache.file_sha("cleanup", key), report
