"""image.analyze: objective metrics (percentiles, clipping, colour analysis, skin Lab, face boxes, rules)."""
from __future__ import annotations

from typing import Any

import numpy as np

from .. import config
from .cache import rgb_to_u8
from .decode import load_working_rgb

LUMA_W = np.array([0.2126, 0.7152, 0.0722], dtype=np.float32)


def _resize_for_analysis(rgb: np.ndarray, max_side: int = 1600) -> np.ndarray:
    import cv2

    h, w = rgb.shape[:2]
    scale = min(1.0, max_side / float(max(h, w)))
    if scale >= 1.0:
        return rgb
    tw, th = max(1, int(round(w * scale))), max(1, int(round(h * scale)))
    return cv2.resize(rgb_to_u8(rgb), (tw, th), interpolation=cv2.INTER_AREA).astype(np.float32) / 255.0


def _faces_info(rgb: np.ndarray) -> dict[str, Any]:
    from .. import runtime_ext

    try:
        faces = runtime_ext.ext().ppe.detect_faces(rgb)
    except Exception:
        return {"count": 0, "boxes_norm": [], "error": "detect_faces_failed"}
    h, w = rgb.shape[:2]
    boxes: list[list[float]] = []
    for face in faces or []:
        pts = np.asarray(face, dtype=np.float32).reshape(-1, 2)
        if pts.size == 0:
            continue
        boxes.append(
            [
                round(float(pts[:, 0].min()) / w, 6),
                round(float(pts[:, 1].min()) / h, 6),
                round(float(pts[:, 0].max()) / w, 6),
                round(float(pts[:, 1].max()) / h, 6),
            ]
        )
    return {"count": len(boxes), "boxes_norm": boxes}


def _skin_metrics(rgb: np.ndarray, source_rgb: np.ndarray) -> dict[str, Any]:
    from .. import runtime_ext
    from .grade import _skin_candidate_mask

    ext = runtime_ext.ext()
    rce = ext.region_color_engine
    method = None
    skin_mask = None
    backend = None
    person_warnings: list[str] = []
    try:
        labels, backend, person_warnings, faces_n, pose = rce._person_labels(rgb, "auto")
        candidate = rce._region_mask(labels, "skin")
        if int(candidate.sum()) >= 64:
            skin_mask = candidate
            method = "mediapipe_person_labels"
    except Exception as exc:  # fallback below
        person_warnings.append(f"person_labels_failed: {type(exc).__name__}: {exc}")
    if skin_mask is None:
        candidate = _skin_candidate_mask(rgb)
        if int(candidate.sum()) >= 64:
            skin_mask = candidate
            method = "ycbcr_fallback"
    if skin_mask is None:
        return {"available": False, "reason": "no_skin_region", "notes": person_warnings}
    n = int(skin_mask.sum())
    lab_now = rce.rgb_to_lab(rgb[skin_mask]).mean(axis=0)
    lab_src = rce.rgb_to_lab(source_rgb[skin_mask]).mean(axis=0)
    return {
        "available": True,
        "method": method,
        "backend": backend,
        "skin_pixels": n,
        "skin_mean_lab": [round(float(v), 4) for v in lab_now],
        "source_skin_mean_lab": [round(float(v), 4) for v in lab_src],
        "skin_delta_lab": {
            "dL": round(float(lab_now[0] - lab_src[0]), 4),
            "da": round(float(lab_now[1] - lab_src[1]), 4),
            "db": round(float(lab_now[2] - lab_src[2]), 4),
        },
        "notes": person_warnings,
    }


def _rules_advice(metrics: dict[str, Any], faces: dict[str, Any], scene: str) -> list[str]:
    advice: list[str] = []
    hl = metrics["highlight_clip_pct"]
    sh = metrics["shadow_clip_pct"]
    med = metrics["luma_percentiles"]["p50"] / 100.0
    if sh > 8.0:
        advice.append(f"暗部裁切 {sh:.2f}% 偏高：可提高 shadows 或检查 exposure，避免黑位糊死")
    if hl > 5.0:
        advice.append(f"高光裁切 {hl:.2f}% 偏高：可降低 highlights / whites，保留皮肤高光层次")
    if med < 0.30:
        advice.append(f"中位亮度 {med:.2f} 偏低：可考虑小幅提高 exposure（人像建议 0.32–0.50）")
    elif med > 0.68:
        advice.append(f"中位亮度 {med:.2f} 偏高：可考虑降低 exposure 或 highlights")
    skin = metrics.get("skin") or {}
    if skin.get("available"):
        d = skin["skin_delta_lab"]
        if d["db"] > 2.5:
            advice.append("肤色黄度上升较多，检查全局 saturation/色温渗入，确认 skin_protection 未被调低并保持 HSL orange.hue=0")
        if d["dL"] < -2.0:
            advice.append("肤色明度下降，可检查全局 exposure 或 skin.exposure 是否被压暗")
        if abs(d["da"]) > 3.0:
            advice.append("肤色 a* 红绿轴偏移较大，检查 tint / HSL red / regions.skin.tint 是否过量")
    if faces.get("count", 0) == 0:
        advice.append("未检测到人脸：P5 修容按无人脸保护规则跳过，不会强行形变")
    if scene != "outdoor":
        advice.append("场景不是 outdoor：snow.apply 会被引擎强制跳过；请先目检图片并 project.set_scene 写明 indoor/outdoor/unknown")
    if not advice:
        advice.append("当前曝光与肤色指标无明显规则告警，可进入下一轮试算/看图确认")
    return advice


def analyze_project(project, use_current_stack: bool = True) -> dict[str, Any]:
    from .. import runtime_ext
    from .render import render_project

    ext = runtime_ext.ensure_ready()
    warnings: list[str] = []
    artifacts: dict[str, Any] = {}
    used_stack = False
    source_full = load_working_rgb(project)
    if use_current_stack and project.stack().active_ops():
        rendered = render_project(
            project,
            max_side=config.preview_default_max_side(),
            include_snow=True,
            enforce_color_gate=False,
            write_comparison=True,
        )
        rgb = rendered["final_rgb"]
        artifacts.update(rendered.get("artifacts") or {})
        warnings.extend(rendered.get("warnings") or [])
        used_stack = True
        # resize source to same analysis dims for fair skin delta
        import cv2

        src_arr = cv2.resize(rgb_to_u8(source_full), (rgb.shape[1], rgb.shape[0]), interpolation=cv2.INTER_AREA).astype(np.float32) / 255.0
    else:
        rgb = _resize_for_analysis(source_full, 1600)
        import cv2

        src_arr = cv2.resize(rgb_to_u8(source_full), (rgb.shape[1], rgb.shape[0]), interpolation=cv2.INTER_AREA).astype(np.float32) / 255.0
        preview = project.preview_dir() / "analyze_source.jpg"
        from .cache import save_jpeg_atomic

        save_jpeg_atomic(preview, rgb, quality=95)
        artifacts["preview"] = str(preview)

    ce = ext.color_engine
    rce = ext.region_color_engine
    luma = np.sum(rgb * LUMA_W, axis=2)
    luma_percentiles = {f"p{p}": round(float(np.percentile(luma, p)) * 100.0, 4) for p in (1, 5, 50, 95, 99)}
    highlight_clip_pct = round(float((luma >= 250.0 / 255.0).mean()) * 100.0, 4)
    shadow_clip_pct = round(float((luma <= 5.0 / 255.0).mean()) * 100.0, 4)
    hist = np.histogram(luma, bins=16, range=(0.0, 1.0))[0].astype(int).tolist()
    color_analyze = ce.analyze_rgb(rgb)
    faces = _faces_info(rgb)
    skin = _skin_metrics(rgb, src_arr)
    metrics: dict[str, Any] = {
        "luma_percentiles": luma_percentiles,
        "highlight_clip_pct": highlight_clip_pct,
        "shadow_clip_pct": shadow_clip_pct,
        "luma_histogram_16": hist,
        "color_analyze": color_analyze,
        "skin": skin,
        "faces": faces,
    }
    metrics["rules_advice"] = _rules_advice(metrics, faces, str(project.state.get("scene") or "unknown"))
    return {
        "metrics": metrics,
        "artifacts": artifacts,
        "warnings": warnings,
        "data": {
            "project_id": project.project_id,
            "use_current_stack": used_stack,
            "analysis_dimensions": [int(rgb.shape[1]), int(rgb.shape[0])],
            "source_path": str(project.source_path),
            "preview_path": artifacts.get("preview"),
            "scene": project.state.get("scene", "unknown"),
        },
    }
