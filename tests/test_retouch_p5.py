"""Phase 2: real P5-wrapped official retouch tests (real MediaPipe + P5 outer contour, no mocks)."""
from __future__ import annotations

import hashlib
from pathlib import Path

import numpy as np
import pytest
from PIL import Image

import synth_fixtures as sf
from photo_engine.bus import dispatch
from photo_engine.project import ProjectStore

MAX_SIDE = 1000


def _open(portrait_path, pid="p_ret"):
    r = dispatch("project.open", {"source_path": str(portrait_path), "project_id": pid, "max_working_side": MAX_SIDE})
    assert r["ok"], r
    return r


def _sha(path) -> str:
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


@pytest.fixture
def portrait_file(tmp_path):
    return sf.portrait_img(tmp_path)


def test_retouch_default_params_pass_quality_gate(portrait_file):
    opened = _open(portrait_file)
    pid, tok = opened["data"]["project_id"], opened["state"]["state_token"]
    r = dispatch("portrait.retouch", {"project_id": pid, "params": {}, "max_side": MAX_SIDE, "expected_state_token": tok})
    assert r["ok"], r
    qg = r["metrics"]["retouch_quality_gate"]
    assert qg["pass"] is True
    for key in ("identity", "texture", "semantic", "normal", "change_budget"):
        assert qg[key] is True, key
    assert r["metrics"]["faces_detected"] == 1
    assert r["metrics"]["outer_contour_preset"] == "P6S_正脸柔塑B"
    assert r["data"]["contour_preset"] == "P6S_正脸柔塑B"
    for key in ("preview", "comparison", "detail"):
        assert r["artifacts"].get(key) and Path(r["artifacts"][key]).is_file(), key
    with Image.open(r["artifacts"]["preview"]) as im:
        assert im.size == (1000, 909)


def test_outer_contour_metrics_within_hard_gates(portrait_file):
    opened = _open(portrait_file, "p_ret2")
    pid, tok = opened["data"]["project_id"], opened["state"]["state_token"]
    r = dispatch("portrait.retouch", {"project_id": pid, "params": {}, "max_side": MAX_SIDE, "expected_state_token": tok})
    assert r["ok"], r
    geo = r["metrics"]["p5_geometry"]
    faces = geo["faces"]
    assert faces, geo
    f0 = faces[0]
    assert f0["feature_core_map_shift_px"] <= 1e-4
    assert f0["jac_min"] >= 0.70 and f0["jac_max"] <= 1.78
    chin = f0.get("chin_dv_pct_fw", f0.get("chin_disp_pct_fw"))
    assert chin is not None and abs(chin) <= 0.6
    assert f0.get("governor_scale") is not None
    assert r["metrics"]["retouch_report"]["outer_contour_sculpt"]["preset"] == "P6S_正脸柔塑B"
    assert r["metrics"]["retouch_submodules"]["order"] == ["skin", "contour", "body_contour"]


def test_non_whitelisted_contour_preset_rejected_no_silent_fallback(portrait_file):
    opened = _open(portrait_file, "p_ret3")
    pid, tok = opened["data"]["project_id"], opened["state"]["state_token"]
    state_path = Path(opened["data"]["project_dir"]) / "state.json"
    before = state_path.read_bytes()
    schema = dispatch("schema.get")["data"]["contour"]
    bad = "P9_不存在的轮廓预设"
    r = dispatch(
        "portrait.retouch",
        {"project_id": pid, "contour_preset": bad, "max_side": MAX_SIDE, "expected_state_token": tok},
    )
    assert r["ok"] is False and r["error"]["code"] == "validation_error"
    assert r["error"]["details"]["allowed_presets"] == schema["whitelist"]
    assert r["error"]["details"]["requested"] == bad
    assert state_path.read_bytes() == before


def test_explicit_face_slim_0_6_rejected(portrait_file):
    opened = _open(portrait_file, "p_ret4")
    pid, tok = opened["data"]["project_id"], opened["state"]["state_token"]
    r = dispatch(
        "portrait.retouch",
        {"project_id": pid, "params": {"face_slim": 0.6}, "max_side": MAX_SIDE, "expected_state_token": tok},
    )
    assert r["ok"] is False and r["error"]["code"] == "validation_error"
    assert "face_slim" in r["error"]["message"]
    assert r["error"]["details"].get("key") == "face_slim"
    assert dispatch("editstack.get", {"project_id": pid})["data"]["active_branch_ops"] == []


def test_repeated_replace_keeps_single_retouch_card_and_identical_pixels(portrait_file):
    opened = _open(portrait_file, "p_ret5")
    pid, tok = opened["data"]["project_id"], opened["state"]["state_token"]
    r1 = dispatch("portrait.retouch", {"project_id": pid, "params": {}, "max_side": MAX_SIDE, "expected_state_token": tok})
    assert r1["ok"], r1
    sha1 = _sha(r1["artifacts"]["preview"])
    r2 = dispatch(
        "portrait.retouch",
        {"project_id": pid, "params": {}, "mode": "replace", "max_side": MAX_SIDE, "expected_state_token": r1["state"]["state_token"]},
    )
    assert r2["ok"], r2
    ops = dispatch("editstack.get", {"project_id": pid})["data"]["active_branch_ops"]
    assert [op["kind"] for op in ops] == ["retouch"]
    assert ops[0]["params"]["params"]["face_slim"] == 0.0
    assert ops[0]["params"]["contour_preset"] == "P6S_正脸柔塑B"
    assert _sha(r2["artifacts"]["preview"]) == sha1  # no double-slim / no second retouch pass


def test_retouch_no_face_scene_does_not_crash(tmp_path):
    scene = sf.plain_scene_img(tmp_path, "warm_interior")
    opened = dispatch("project.open", {"source_path": str(scene), "project_id": "p_noface", "max_working_side": 700})
    assert opened["ok"]
    pid, tok = opened["data"]["project_id"], opened["state"]["state_token"]
    r = dispatch("portrait.retouch", {"project_id": pid, "params": {}, "max_side": 700, "expected_state_token": tok})
    assert r["ok"], r
    assert r["metrics"]["faces_detected"] == 0 or r["metrics"]["retouch_quality_gate"]["pass"] is True
    assert r["metrics"]["retouch_quality_gate"]["pass"] is True
    assert Path(r["artifacts"]["preview"]).is_file()
    with Image.open(r["artifacts"]["preview"]) as im:
        im.verify()


def test_retouch_push_mode_adds_card_while_effective_uses_last(portrait_file):
    opened = _open(portrait_file, "p_ret7")
    pid, tok = opened["data"]["project_id"], opened["state"]["state_token"]
    r1 = dispatch("portrait.retouch", {"project_id": pid, "params": {}, "max_side": MAX_SIDE, "expected_state_token": tok})
    assert r1["ok"]
    r2 = dispatch(
        "portrait.retouch",
        {"project_id": pid, "params": {}, "mode": "push", "max_side": MAX_SIDE, "expected_state_token": r1["state"]["state_token"]},
    )
    assert r2["ok"], r2
    ops = dispatch("editstack.get", {"project_id": pid})["data"]["active_branch_ops"]
    assert [op["kind"] for op in ops] == ["retouch", "retouch"]
    view = r2["data"] if "effective_view" in r2["data"] else None
    proj = ProjectStore().load(pid)
    effective = proj.stack().effective_stack_view()
    assert effective["retouch"]["op_id"] == ops[-1]["op_id"]


def test_retouch_strength_linear_blend_is_half_the_effect(portrait_file):
    opened = _open(portrait_file, "p_ret8")
    pid, tok = opened["data"]["project_id"], opened["state"]["state_token"]
    r1 = dispatch("portrait.retouch", {"project_id": pid, "params": {}, "strength": 1.0, "max_side": MAX_SIDE, "expected_state_token": tok})
    assert r1["ok"], r1
    proj = ProjectStore().load(pid)
    from photo_engine.pipeline.decode import load_working_rgb
    from photo_engine.pipeline.render import render_project

    working = load_working_rgb(proj)
    full = render_project(proj, max_side=MAX_SIDE, include_snow=False)["final_rgb"]
    assert full.shape == working.shape
    op_id = r1["data"]["op_id"]
    s = dispatch("editstack.set_strength", {"project_id": pid, "op_id": op_id, "strength": 0.5, "max_side": MAX_SIDE})
    assert s["ok"]
    proj = ProjectStore().load(pid)
    half = render_project(proj, max_side=MAX_SIDE, include_snow=False)["final_rgb"]
    d_full = float(np.mean(np.abs(full - working)))
    d_half = float(np.mean(np.abs(half - working)))
    assert d_full > 1e-4
    ratio = d_half / d_full
    assert 0.35 <= ratio <= 0.65, ratio
    assert s["metrics"]["retouch_quality_gate"]["pass"] is True
