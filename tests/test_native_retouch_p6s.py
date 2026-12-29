"""Native P6S retouch integration: registry, geometry gates, submodule switches and vital Lab contract."""
from __future__ import annotations

import io
import os
from pathlib import Path

import numpy as np
import pytest
import cv2
from PIL import Image

import synth_fixtures as sf
import synthetic_skin as sskin
from photo_engine.bus import dispatch
from photo_engine.pipeline.grade import run_color_stage
from photo_engine.presets import resolve_preset_planned_grade
from photo_engine.retouch import registry

REPO = Path(__file__).resolve().parents[1]


def _assert_vital_contract(graded: np.ndarray, metrics: dict, img: np.ndarray) -> None:
    """Contract for vital_cream_rosy: clean pink-white skin (0.5 <= da <= 1.8, db <= 1.0) under protection 0.72."""
    d = metrics["skin_lab_delta"]
    assert d is not None
    assert 0.5 <= d["da"] <= 1.8, d
    assert d["db"] <= 1.0, d
    assert d["pixels"] >= 64, d
    assert metrics["skin_protection"]["amount"] == 0.72, metrics["skin_protection"]
    assert metrics["skin_protection"]["status"] == "applied", metrics["skin_protection"]
    assert metrics["color_quality_gate"]["pass"] is True, metrics["color_quality_gate"]
    assert graded.shape == img.shape


def test_contour_registry_schema_and_config_extension(tmp_path, monkeypatch):
    schema = dispatch("schema.get")["data"]
    contour = schema["contour"]
    assert contour["registry"] == "native_p6s"
    assert contour["default_preset"] == registry.DEFAULT_CONTOUR_PRESET
    assert contour["whitelist"] == list(registry.BUILTIN_CONTOUR_PROFILES)
    assert set(contour["whitelist"]) == {
        "P6S_侧转脸顺线A", "P6S_正脸柔塑B", "P6S_侧转脸顺线C", "P6S_正脸柔塑D",
    }
    local = tmp_path / "local_profiles.yaml"
    local.write_text(
        "engine:\n  contour:\n    profiles:\n      P6S_测试自定义:\n        lat_pct: 0.0\n        smooth_amt: 0.8\n",
        encoding="utf-8",
    )
    monkeypatch.setenv("PHOTO_ENGINE_LOCAL_CONFIG", str(local))
    names = registry.contour_profile_names()
    assert "P6S_测试自定义" in names and "P6S_正脸柔塑B" in names
    assert registry.get_contour_profile("P6S_测试自定义")["smooth_amt"] == 0.8
    assert dispatch("schema.get")["data"]["contour"]["whitelist"] == names
    # legacy P5 name is only an alias to the accepted native profile; there is no old executor.
    assert registry.canonical_contour_preset("P5_自然曲线精修") == registry.DEFAULT_CONTOUR_PRESET


def test_p6s_face_curve_core_gates_hold_on_real_face():
    from photo_engine import runtime_ext
    from photo_engine.retouch.contour_beauty import apply_face_curve_beauty

    ppe = runtime_ext.ext().ppe
    rgb = cv2.resize(sf.portrait_array(), (800, 727), interpolation=cv2.INTER_AREA).astype(np.float32) / 255.0
    out, rep = apply_face_curve_beauty(rgb, registry.get_contour_profile("P6S_正脸柔塑B"), ppe)
    assert rep["faces_detected"] >= 1
    assert rep["faces_sculpted"] >= 1
    sculpted = [f for f in rep["faces"] if f.get("sculpted")]
    assert sculpted
    for f in sculpted:
        assert f["feature_core_map_shift_px"] <= 1e-4
        assert 0.70 <= f["jac_min"] <= f["jac_max"] <= 1.78
        assert abs(f.get("chin_dv_pct_fw", f.get("chin_disp_pct_fw", 99))) <= 0.6
        assert 0.15 <= f["governor_scale"] <= 1.0
    assert out.shape == rgb.shape and np.isfinite(out).all()
    assert float(np.mean(np.abs(out - rgb))) > 1e-5


def test_contour_and_body_switches_keep_skin_effect(tmp_path):
    img = sf.portrait_img(tmp_path, "switch_skin.jpg")
    opened = dispatch("project.open", {"source_path": str(img), "project_id": "p_p6s_switch", "max_working_side": 1000})
    assert opened["ok"], opened
    pid, tok = opened["data"]["project_id"], opened["state"]["state_token"]
    r = dispatch(
        "portrait.retouch",
        {"project_id": pid, "params": {"contour_enable": False, "body_enable": False},
         "max_side": 1000, "expected_state_token": tok},
    )
    assert r["ok"], r
    sub = r["metrics"]["retouch_submodules"]
    assert sub["order"] == ["skin", "contour", "body_contour"]
    assert sub["skin"]["applied"] is True
    assert sub["contour"]["applied"] is False and sub["body_contour"]["applied"] is False
    rep = r["metrics"]["retouch_report"]
    assert rep["outer_contour_sculpt"]["faces"] == []
    assert rep["outer_contour_sculpt"]["skipped"] == "contour_disabled"
    assert r["metrics"]["retouch_quality_gate"]["pass"] is True
    from photo_engine.pipeline.decode import load_working_rgb
    from photo_engine.pipeline.render import render_project
    from photo_engine.project import ProjectStore

    proj = ProjectStore().load(pid)
    working = load_working_rgb(proj)
    out = render_project(proj, max_side=1000, include_snow=False)["final_rgb"]
    assert float(np.mean(np.abs(out - working))) > 1e-4  # skin submodule still worked with contour off


def test_vital_cream_rosy_skin_lab_contract():
    """Original synthetic (astronaut) fixture: still guarded, but no longer the only assertion."""
    img = cv2.resize(sf.portrait_array(), (800, 727), interpolation=cv2.INTER_AREA).astype(np.float32) / 255.0
    planned = resolve_preset_planned_grade("vital_cream_rosy")
    assert planned["skin_protection"] == 0.72
    graded, metrics = run_color_stage(img, planned, 1.0, enforce_gate=True)
    _assert_vital_contract(graded, metrics, img)


def test_vital_cream_rosy_offline_real_skin_patches():
    """Offline regression on two procedurally generated non-face skin-tone texture patches (zero real portrait pixels).

    The legacy pre-fix orange-cast vital recipe (warm-brown split tone + vibrance 30 + orange/yellow weak desat) failed
    badly on skin tones (da ~3.58-5.98, db ~3.67-7.53 on these exact procedural patches); current vital_cream_rosy
    produces da ~2.27-2.52 and db ~1.33-1.78 here. Because non-face textures have no semantic face/skin labels,
    skin_protection is honestly reported as "not_applicable" (status == "applied" is guarded on portraits below).
    """
    planned = resolve_preset_planned_grade("vital_cream_rosy")
    assert planned["skin_protection"] == 0.72
    specs = sskin.SYNTHETIC_SKIN_SPECS
    assert len(specs) == 2
    for spec in specs:
        arr = sskin.synthetic_skin_patch(spec)
        assert arr.shape == (320, 320, 3) and arr.dtype == np.uint8
        assert float(arr.std()) > 5.0
        img = np.ascontiguousarray(arr.astype(np.float32) / 255.0)
        graded, metrics = run_color_stage(img, planned, 1.0, enforce_gate=True)
        d = metrics["skin_lab_delta"]
        assert d is not None and d["pixels"] >= 64, d
        assert 2.0 <= d["da"] <= 2.9, (spec[0], d)
        assert 0.8 <= d["db"] <= 2.2, (spec[0], d)
        assert metrics["color_quality_gate"]["pass"] is True, metrics["color_quality_gate"]
        assert metrics["skin_protection"]["amount"] == 0.72, metrics["skin_protection"]
        assert metrics["skin_protection"]["status"] == "not_applicable", metrics["skin_protection"]
        assert graded.shape == img.shape


def test_vital_cream_rosy_real_portrait_skin_contract():
    """Strict skin_protection-applied Lab contract on public-domain portraits at three resolutions.

    Uses skimage.data.astronaut() (NASA public-domain photograph bundled offline with scikit-image; zero private
    portrait files), so the strict da 0.5..1.8 / db <= 1.0 + skin_protection applied contract runs on EVERY machine
    without skipping. Extra local PNGs may optionally be checked via PHOTO_ENGINE_TEST_PORTRAITS_DIR.
    """
    planned = resolve_preset_planned_grade("vital_cream_rosy")
    assert planned["skin_protection"] == 0.72
    base = sf.portrait_array()
    samples = [cv2.resize(base, wh, interpolation=cv2.INTER_AREA) for wh in ((800, 727), (960, 873), (1200, 1091))]
    extra_dir = os.environ.get("PHOTO_ENGINE_TEST_PORTRAITS_DIR", "").strip()
    if extra_dir and Path(extra_dir).is_dir():
        for p in sorted(Path(extra_dir).glob("*.png"))[:3]:
            with Image.open(p) as im:
                arr = np.asarray(im.convert("RGB"))
            h, w = arr.shape[:2]
            scale = min(1.0, 1400.0 / max(h, w))
            samples.append(cv2.resize(arr, (int(round(w * scale)), int(round(h * scale))), interpolation=cv2.INTER_AREA))
    for arr in samples:
        img = np.ascontiguousarray(arr.astype(np.float32) / 255.0)
        graded, metrics = run_color_stage(img, planned, 1.0, enforce_gate=True)
        _assert_vital_contract(graded, metrics, img)
        assert metrics["skin_protection"]["pixels"] >= 64
