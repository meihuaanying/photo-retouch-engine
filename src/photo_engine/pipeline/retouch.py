"""Native P6S retouch stage: skin (official ppe) -> contour -> body_contour.

All three submodules run once inside the fixed ``retouch`` EditStack slot; contour and
body fairing are the in-repo P6S algorithm (src/photo_engine/retouch/contour_beauty.py).
Legacy P5 outer-contour wrappers are never installed or imported.
"""
from __future__ import annotations

import time
from typing import Any

import cv2
import numpy as np

from ..errors import EngineError
from ..store import canonical_sha256
from .cache import StageCache, quantize

RETOUCH_STAGE_VERSION = "p6s-native-retouch-v1"
RETOUCH_SUBMODULE_ORDER = ("skin", "contour", "body_contour")
RETOUCH_ENGINE_ONLY_KEYS = {"contour_enable", "body_enable", "skin_enable", "contour_amount", "body_amount"}

_CONTOUR_SUMMARY_SKIP_PREFIXES = ("_debug",)


def _skin_gradient_energy_ratio(before_rgb: np.ndarray, after_rgb: np.ndarray, face_boxes: list[list[float]]) -> list[float]:
    ratios: list[float] = []
    H, W = before_rgb.shape[:2]
    for b in face_boxes:
        x0, y0, x1, y1 = [float(v) for v in b[:4]]
        bw, bh = x1 - x0, y1 - y0
        cx, cy = (x0 + x1) * 0.5, (y0 + y1) * 0.5
        xa, ya = max(0, int(round(cx - 0.30 * bw))), max(0, int(round(cy - 0.32 * bh)))
        xb, yb = min(W, int(round(cx + 0.30 * bw))), min(H, int(round(cy + 0.30 * bh)))
        if xb - xa < 24 or yb - ya < 24:
            continue
        g1 = cv2.cvtColor(np.clip(np.round(before_rgb[ya:yb, xa:xb] * 255.0), 0, 255).astype(np.uint8), cv2.COLOR_RGB2GRAY).astype(np.float32)
        g2 = cv2.cvtColor(np.clip(np.round(after_rgb[ya:yb, xa:xb] * 255.0), 0, 255).astype(np.uint8), cv2.COLOR_RGB2GRAY).astype(np.float32)
        e1 = float(np.std(cv2.Laplacian(g1, cv2.CV_32F)))
        e2 = float(np.std(cv2.Laplacian(g2, cv2.CV_32F)))
        if e1 > 1e-3:
            ratios.append(round(e2 / e1, 4))
    return ratios


def _clean_face_reports(faces: Any) -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    for face in faces or []:
        if not isinstance(face, dict):
            continue
        out.append({k: v for k, v in face.items() if not str(k).startswith(_CONTOUR_SUMMARY_SKIP_PREFIXES)})
    return out


def summarize_retouch_report(report: dict[str, Any]) -> dict[str, Any]:
    """Compact, JSON-safe view of the native P6S retouch report."""
    ocs = report.get("outer_contour_sculpt") or {}
    qg = report.get("quality_gate") or {}
    post = qg.get("post_checks") or {}
    return {
        "engine": report.get("engine"),
        "elapsed_seconds": report.get("elapsed_seconds"),
        "faces_detected": int(report.get("faces_detected", 0) or 0),
        "face_boxes": report.get("face_boxes") or [],
        "outer_contour_preset": report.get("outer_contour_preset") or ocs.get("preset"),
        "outer_contour_sculpt": {
            "preset": ocs.get("preset"),
            "engine": ocs.get("engine"),
            "faces_detected": ocs.get("faces_detected"),
            "faces_sculpted": ocs.get("faces_sculpted"),
            "faces": _clean_face_reports(ocs.get("faces") or []),
            "skipped": ocs.get("skipped"),
        },
        "body_curve_beauty": report.get("body_curve_beauty") or {},
        "submodules": report.get("submodules") or {},
        "quality_gate": qg,
        "identity_check": report.get("identity_check") or {},
        "identity_check_pass": (report.get("identity_check") or {}).get("pass"),
        "mean_absolute_rgb_change": report.get("mean_absolute_rgb_change"),
        "skin_gradient_energy_ratios": post.get("skin_gradient_energy_ratios"),
        "post_mix_strength": report.get("post_mix_strength"),
        "semantic_backend": report.get("semantic_backend"),
        "skin": report.get("skin") or {},
        "skipped_zero_intensity": report.get("skipped_zero_intensity", False),
    }


def _skin_only_params(params: dict[str, Any]) -> dict[str, Any]:
    return {k: v for k, v in (params or {}).items() if k not in RETOUCH_ENGINE_ONLY_KEYS}


def _empty_skin_report(base_rgb: np.ndarray, ppe: Any) -> dict[str, Any]:
    faces = []
    try:
        faces = ppe.detect_faces(base_rgb) or []
    except Exception:
        faces = []
    boxes: list[list[float]] = []
    for f in faces:
        try:
            boxes.append([float(v) for v in ppe._face_box(f)])
        except Exception:
            pass
    return {
        "engine": "p6s-skin-disabled",
        "elapsed_seconds": 0.0,
        "faces_detected": len(faces),
        "faces": [],
        "face_boxes": boxes,
        "quality_gate": {
            "identity": True, "texture": True, "semantic": True, "normal": True,
            "change_budget": True, "pass": True,
        },
        "identity_check": {"final_faces": len(faces), "pass": True},
        "semantic_backend": "skipped_skin_disabled",
    }


def run_retouch_stage(
    base_rgb: np.ndarray,
    params: dict[str, Any],
    contour_preset: str,
    strength: float,
    cache: StageCache,
    base_file_sha: str,
) -> tuple[np.ndarray, str, dict[str, Any]]:
    """Run (or load cached) skin -> P6S contour -> body_contour in the retouch slot."""
    from .. import runtime_ext
    from ..retouch import registry
    from ..retouch.contour_beauty import apply_body_curve_smoothing, apply_face_curve_beauty

    ext = runtime_ext.ext()
    ppe = ext.ppe
    try:
        profile = registry.get_contour_profile(contour_preset)
        canonical_preset = registry.canonical_contour_preset(contour_preset)
    except KeyError:
        # Old states may carry a preset retired from the registry (or a custom one removed
        # from config).  Rendering falls back only for such stored states; MCP/CLI requests
        # are strictly validated before this stage and never silently fall back.
        canonical_preset = registry.DEFAULT_CONTOUR_PRESET
        profile = registry.get_contour_profile(canonical_preset)

    params = dict(params or {})
    skin_enable = bool(params.get("skin_enable", True))
    contour_enable = bool(params.get("contour_enable", True))
    body_enable = bool(params.get("body_enable", True))
    contour_amount = float(params.get("contour_amount", 1.0))
    body_amount = float(params.get("body_amount", 1.0))
    face_profile = dict(profile)
    face_profile["smooth_amt"] = float(face_profile.get("smooth_amt", 1.0)) * contour_amount
    face_profile["lat_pct"] = float(face_profile.get("lat_pct", 0.0)) * contour_amount
    body_profile = dict(profile)
    body_profile["body_smooth_amt"] = float(body_profile.get("body_smooth_amt", 1.0)) * body_amount

    key = canonical_sha256(
        {
            "v": RETOUCH_STAGE_VERSION,
            "base_sha": base_file_sha,
            "params": params,
            "contour_preset": canonical_preset,
            "contour_profile": profile,
            "strength": float(strength),
        }
    )
    cached = cache.load_png("retouch", key)
    cached_summary = cache.load_json("retouch", key)
    if cached is not None and cached_summary is not None and cached.shape[:2] == base_rgb.shape[:2]:
        return cached, cache.file_sha("retouch", key), cached_summary

    started = time.perf_counter()
    skin_params = _skin_only_params(params)
    skin_applied = False
    if skin_enable:
        try:
            after_official, base_report = ppe.retouch_professional(
                np.ascontiguousarray(base_rgb, dtype=np.float32), skin_params
            )
            skin_applied = True
        except EngineError:
            raise
        except Exception as exc:
            raise EngineError(
                "quality_gate_failed",
                f"皮肤精修执行失败（质量门拒止）：{type(exc).__name__}: {exc}",
                details={"stage": "retouch", "submodule": "skin", "error_type": type(exc).__name__, "error": str(exc)},
            ) from exc
    else:
        after_official = np.ascontiguousarray(base_rgb, dtype=np.float32).copy()
        base_report = _empty_skin_report(after_official, ppe)

    official_qg = dict(base_report.get("quality_gate") or {})
    face_boxes = list(base_report.get("face_boxes") or [])
    faces_before_n = int(base_report.get("faces_detected", 0) or 0)

    # --- contour submodule (independent switch / amount) ------------------------------
    contour_report: dict[str, Any] = {
        "preset": canonical_preset,
        "engine": "p6s-native-ray-skin-arclen-fairing",
        "faces_detected": faces_before_n,
        "faces_sculpted": 0,
        "faces": [],
        "enabled": bool(contour_enable and contour_amount > 0.0),
    }
    working = after_official
    if contour_enable and contour_amount > 0.0:
        working, srep = apply_face_curve_beauty(working, face_profile, ppe)
        srep = dict(srep or {})
        srep.pop("debug_curves", None)
        srep["faces"] = [f for f in (srep.get("faces") or []) if isinstance(f, dict)]
        contour_report.update(srep)
        contour_report["enabled"] = True
    else:
        contour_report["skipped"] = "contour_disabled" if not contour_enable else "contour_amount_zero"

    # --- body_contour submodule (independent switch / amount) --------------------------
    if body_enable and body_amount > 0.0:
        out_final, body_report = apply_body_curve_smoothing(working, body_profile, ppe)
        body_report = dict(body_report or {})
    else:
        out_final = working
        body_report = {"applied": False, "reason": "body_disabled" if not body_enable else "body_amount_zero"}
    out_final = np.clip(out_final, 0.0, 1.0).astype(np.float32)

    # --- P6S deterministic quality gate (1:1 with the accepted driver) ----------------
    final_faces_post = ppe.detect_faces(out_final)
    final_faces_post_n = len(final_faces_post)
    try:
        f_off = ppe.detect_faces(after_official)
        detector_drift_diag = float(ppe._stable_landmark_drift(f_off, final_faces_post)) if f_off and final_faces_post else 0.0
    except Exception:
        detector_drift_diag = 0.0
    f_entries = [f for f in (contour_report.get("faces") or []) if isinstance(f, dict) and "jac_min" in f]
    feature_shift_max = max([float(f.get("feature_core_map_shift_px", 0.0)) for f in f_entries] or [0.0])
    jac_min_all = min([float(f.get("jac_min", 1.0)) for f in f_entries] + [float(body_report.get("jac_min", 1.0))])
    jac_max_all = max([float(f.get("jac_max", 1.0)) for f in f_entries] + [float(body_report.get("jac_max", 1.0))])
    chin_shift_pct_max = max(
        [abs(float(f.get("chin_dv_pct_fw", f.get("chin_disp_pct_fw", 0.0)))) for f in f_entries] or [0.0]
    )
    energy_ratios = _skin_gradient_energy_ratio(after_official, out_final, face_boxes)
    feature_zero_ok = feature_shift_max <= 1e-4
    jac_ok = (jac_min_all >= 0.70) and (jac_max_all <= 1.78)
    chin_ok = chin_shift_pct_max <= 0.6
    detector_faces_ok = (final_faces_post_n >= faces_before_n) if faces_before_n > 0 else True
    identity_pass = bool(feature_zero_ok and jac_ok and chin_ok and detector_faces_ok)
    energy_ok = all(0.80 <= r <= 1.25 for r in energy_ratios)
    texture_pass = bool(official_qg.get("texture", True) and energy_ok)
    semantic_pass = bool(official_qg.get("semantic", True))
    normal_pass = bool(official_qg.get("normal", True))
    mean_delta = float(np.mean(np.abs(out_final.astype(np.float32) - base_rgb.astype(np.float32))))
    change_budget_pass = bool(mean_delta <= 0.20)
    qg = {
        "identity": identity_pass,
        "texture": texture_pass,
        "semantic": semantic_pass,
        "normal": normal_pass,
        "change_budget": change_budget_pass,
        "pass": bool(identity_pass and texture_pass and semantic_pass and normal_pass and change_budget_pass),
        "post_checks": {
            "feature_zero_ok": feature_zero_ok,
            "jac_ok": jac_ok,
            "chin_ok": chin_ok,
            "detector_faces_ok": detector_faces_ok,
            "energy_ok": energy_ok,
            "feature_core_map_shift_px_max": round(feature_shift_max, 6),
            "jac_min_all": round(jac_min_all, 4),
            "jac_max_all": round(jac_max_all, 4),
            "chin_shift_pct_fw_max": round(chin_shift_pct_max, 4),
            "skin_gradient_energy_ratios": energy_ratios,
            "detector_landmark_drift_diagnostic": round(detector_drift_diag, 5),
        },
    }
    identity_check = {
        "final_faces": final_faces_post_n,
        "stable_landmark_drift": round(detector_drift_diag, 5),
        "geometry_landmark_drift": 0.0,
        "drift_check": "p6s_native_fairing_deterministic_gates",
        "structural_face_change": bool(
            contour_report.get("faces_sculpted", 0) > 0 or body_report.get("applied", False)
        ),
        "pass": identity_pass,
        "feature_core_map_shift_px_max": round(feature_shift_max, 6),
        "detector_landmark_drift_diagnostic": round(detector_drift_diag, 5),
    }

    elapsed = round(time.perf_counter() - started, 3)
    submodules = {
        "order": list(RETOUCH_SUBMODULE_ORDER),
        "skin": {"enabled": bool(skin_enable), "applied": bool(skin_applied)},
        "contour": {
            "enabled": bool(contour_enable),
            "amount": contour_amount,
            "applied": bool(contour_report.get("faces_sculpted", 0) > 0),
            "preset": canonical_preset,
        },
        "body_contour": {
            "enabled": bool(body_enable),
            "amount": body_amount,
            "applied": bool(body_report.get("applied", False)),
        },
    }
    report = {
        "engine": "p6s-native-retouch-v1",
        "elapsed_seconds": elapsed,
        "faces_detected": faces_before_n,
        "face_boxes": face_boxes,
        "outer_contour_preset": canonical_preset,
        "outer_contour_sculpt": contour_report,
        "body_curve_beauty": body_report,
        "submodules": submodules,
        "quality_gate": qg,
        "identity_check": identity_check,
        "mean_absolute_rgb_change": round(mean_delta, 7),
        "post_mix_strength": float(strength) if float(strength) < 1.0 else 1.0,
        "semantic_backend": base_report.get("semantic_backend"),
        "skin": {
            "engine": base_report.get("engine"),
            "elapsed_seconds": base_report.get("elapsed_seconds"),
            "faces_detected": faces_before_n,
            "quality_gate": official_qg,
            "identity_check": base_report.get("identity_check") or {},
        },
        "geometry": {
            "applied": False,
            "official_micro_sculpt_applied": False,
            "requested_scheme_face_slim": float(params.get("face_slim", 0.0) or 0.0),
            "engine_face_slim": 0.0,
        },
    }
    if not qg["pass"]:
        failed = [k for k, v in qg.items() if k != "pass" and k != "post_checks" and v is False]
        raise EngineError(
            "quality_gate_failed",
            f"P6S 修容质量门未通过：{failed or ['quality_gate.pass']}",
            details={"stage": "retouch", "report": summarize_retouch_report(report), "failed_checks": failed},
        )

    out = out_final
    if float(strength) < 1.0:
        out = quantize(base_rgb * (1.0 - float(strength)) + out * float(strength))
    out = quantize(out)
    summary = summarize_retouch_report(report)
    cache.save_png("retouch", key, out)
    cache.save_json("retouch", key, summary)
    return out, cache.file_sha("retouch", key), summary
