"""Phase 2: scene-gated synthetic snow and real Big-LaMa cleanup with mask protection tests."""
from __future__ import annotations

import hashlib
from pathlib import Path

import cv2
import numpy as np
import pytest
from PIL import Image

import synth_fixtures as sf
from photo_engine import runtime_ext
from photo_engine.bus import dispatch
from photo_engine.pipeline.cache import read_png_rgb
from photo_engine.pipeline.decode import load_working_rgb
from photo_engine.pipeline.render import render_project
from photo_engine.project import ProjectStore

CE = runtime_ext.ext().color_engine
MAX_SIDE = 1000
LAMA_SIDE = 800


@pytest.fixture
def portrait_file(tmp_path):
    return sf.portrait_img(tmp_path)


@pytest.fixture
def passerby_file(tmp_path):
    return sf.portrait_with_passerby(tmp_path)


def _open(path, pid="p_snow", scene="unknown", max_side=MAX_SIDE):
    r = dispatch("project.open", {"source_path": str(path), "project_id": pid, "max_working_side": max_side, "scene": scene})
    assert r["ok"], r
    return r


def _sha(path) -> str:
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def test_snow_intensity_key_rejected(tiny_image):
    opened = _open(tiny_image, "p_t", max_side=128)
    pid, tok = "p_t", opened["state"]["state_token"]
    r = dispatch("snow.apply", {"project_id": pid, "snow": {"intensity": 0.6}, "expected_state_token": tok})
    assert r["ok"] is False and r["error"]["code"] == "unknown_param"
    assert r["error"]["details"]["unknown_keys"] == ["intensity"]
    assert "density" in r["error"]["details"]["allowed_keys"]
    r2 = dispatch("snow.apply", {"project_id": pid, "snow": {"density": -5}, "expected_state_token": tok})
    assert r2["ok"] is False and r2["error"]["code"] == "validation_error"
    r3 = dispatch("snow.apply", {"project_id": pid, "snow": {"density": 11.0}, "expected_state_token": tok})
    assert r3["ok"] is False and r3["error"]["code"] == "validation_error"


def test_snow_apply_indoor_skips_and_pixels_unchanged(portrait_file):
    opened = _open(portrait_file, "p_indoor", scene="indoor")
    tok = opened["state"]["state_token"]
    proj = ProjectStore().load("p_indoor")
    before = render_project(proj, max_side=MAX_SIDE, include_snow=True)["final_rgb"]
    r = dispatch("snow.apply", {"project_id": "p_indoor", "snow": {"density": 1.2}, "max_side": MAX_SIDE, "expected_state_token": tok})
    assert r["ok"], r
    rep = r["metrics"]["snow_report"]
    assert rep["enabled"] is False and rep["skipped"] is True
    assert rep["reason"] == "scene_indoor_skipped"
    assert r["data"]["snow_report"]["reason"] == "scene_indoor_skipped"
    proj = ProjectStore().load("p_indoor")
    after = render_project(proj, max_side=MAX_SIDE, include_snow=True)["final_rgb"]
    assert np.array_equal(after, before)


def test_snow_apply_unknown_scene_skips(portrait_file):
    opened = _open(portrait_file, "p_unknown")  # scene defaults to unknown
    tok = opened["state"]["state_token"]
    proj = ProjectStore().load("p_unknown")
    before = render_project(proj, max_side=MAX_SIDE)["final_rgb"]
    r = dispatch("snow.apply", {"project_id": "p_unknown", "snow": {"density": 1.0}, "max_side": MAX_SIDE, "expected_state_token": tok})
    assert r["ok"], r
    rep = r["metrics"]["snow_report"]
    assert rep["enabled"] is False and rep["skipped"] is True
    assert "unknown" in rep["reason"]
    after = render_project(ProjectStore().load("p_unknown"), max_side=MAX_SIDE)["final_rgb"]
    assert np.array_equal(after, before)


def test_skip_scene_override_cannot_bypass_indoor_gate(portrait_file):
    opened = _open(portrait_file, "p_indoor2", scene="indoor")
    tok = opened["state"]["state_token"]
    before = render_project(ProjectStore().load("p_indoor2"), max_side=MAX_SIDE)["final_rgb"]
    r = dispatch(
        "snow.apply",
        {"project_id": "p_indoor2", "snow": {"enabled": True, "density": 1.0, "skip_scene": []}, "max_side": MAX_SIDE, "expected_state_token": tok},
    )
    assert r["ok"], r
    assert r["data"]["snow"]["skip_scene"] == []
    rep = r["metrics"]["snow_report"]
    assert rep["enabled"] is False and rep["skipped"] is True and rep["reason"] == "scene_indoor_skipped"
    after = render_project(ProjectStore().load("p_indoor2"), max_side=MAX_SIDE)["final_rgb"]
    assert np.array_equal(after, before)


def test_snow_outdoor_applies_changes_pixels_deterministically(portrait_file):
    opened = _open(portrait_file, "p_outdoor", scene="outdoor")
    tok = opened["state"]["state_token"]
    base = render_project(ProjectStore().load("p_outdoor"), max_side=MAX_SIDE)["final_rgb"]
    r = dispatch("snow.apply", {"project_id": "p_outdoor", "snow": {"density": 1.2}, "max_side": MAX_SIDE, "expected_state_token": tok})
    assert r["ok"], r
    rep = r["metrics"]["snow_report"]
    assert rep["enabled"] is True and rep["skipped"] is False
    assert isinstance(rep["seed"], int) and rep.get("counts")
    assert rep.get("synthetic") is True
    after = render_project(ProjectStore().load("p_outdoor"), max_side=MAX_SIDE)["final_rgb"]
    assert after.shape == base.shape
    assert float(np.mean(np.abs(after - base)) * 255.0) > 0.05
    assert not np.array_equal(after, base)
    again = render_project(ProjectStore().load("p_outdoor"), max_side=MAX_SIDE)["final_rgb"]
    assert np.array_equal(after, again)  # same deterministic seed -> identical pixels


def test_scene_change_to_indoor_skips_existing_snow_op(portrait_file):
    opened = _open(portrait_file, "p_switch", scene="outdoor")
    tok = opened["state"]["state_token"]
    r = dispatch("snow.apply", {"project_id": "p_switch", "snow": {"density": 1.0}, "max_side": MAX_SIDE, "expected_state_token": tok})
    assert r["ok"] and r["metrics"]["snow_report"]["enabled"] is True
    s = dispatch("project.set_scene", {"project_id": "p_switch", "scene": "indoor", "reason": "重新目检：室内", "expected_state_token": r["state"]["state_token"]})
    assert s["ok"], s
    proj = ProjectStore().load("p_switch")
    out = render_project(proj, max_side=MAX_SIDE)
    assert out["metrics"]["snow_report"]["skipped"] is True
    assert out["metrics"]["snow_report"]["reason"] == "scene_indoor_skipped"
    base = render_project(ProjectStore().load("p_switch"), max_side=MAX_SIDE, include_snow=False)["final_rgb"]
    assert np.array_equal(out["final_rgb"], base)


def test_prepare_masks_overlay_only_inside_mask(passerby_file):
    opened = _open(passerby_file, "p_mask", max_side=LAMA_SIDE)
    tok = opened["state"]["state_token"]
    r = dispatch("object.prepare_masks", {"project_id": "p_mask", "boxes_norm": sf.passerby_boxes_norm(), "label": "右侧红方块路人", "expected_state_token": tok})
    assert r["ok"], r
    cid = r["data"]["cleanup_id"]
    assert r["data"]["approved"] is False and r["data"]["mask_sha256"]
    assert Path(r["data"]["mask_path"]).is_file()
    overlay_path = r["artifacts"]["mask_overlay"]
    assert overlay_path and Path(overlay_path).is_file()
    proj = ProjectStore().load("p_mask")
    working = load_working_rgb(proj)
    overlay = read_png_rgb(overlay_path)
    mask = cv2.imread(r["data"]["mask_path"], cv2.IMREAD_GRAYSCALE)
    assert mask.shape == working.shape[:2] and int((mask > 0).sum()) > 1000
    outside = mask == 0
    assert np.array_equal(overlay[outside], working[outside])
    inside = mask > 0
    assert float(np.mean(np.abs(overlay[inside] - working[inside]))) > 0.01
    # P0-2: clear 2-3px closed cyan outline drawn along the inner boundary.
    dist = cv2.distanceTransform(inside.astype(np.uint8), cv2.DIST_L2, 3)
    outline_px = 2 if min(mask.shape[:2]) < 400 else 3
    rim = inside & (dist <= float(outline_px))
    assert outline_px in (2, 3) and int(rim.sum()) > 500
    rim_pixels = overlay[rim]
    assert float(np.mean(rim_pixels[:, 1] - rim_pixels[:, 0])) > 0.30
    assert float(np.mean(rim_pixels[:, 2] - rim_pixels[:, 0])) > 0.25
    expected_rim = np.clip(working[rim] * 0.12 + np.array([0.05, 1.0, 0.95], dtype=np.float32) * 0.88, 0.0, 1.0)
    # PNG readback is 8-bit quantized, so allow one uint8 step.
    assert np.allclose(overlay[rim], expected_rim, atol=1.0 / 255.0 + 1e-4)
    # everything not on the thin rim but still inside keeps the translucent red fill
    deep_inside = inside & ~rim
    assert float(np.mean(np.abs(overlay[deep_inside] - working[deep_inside]))) > 0.01
    # cleanup item is registered (not approved yet)
    items = dispatch("project.get", {"project_id": "p_mask"})["data"]["cleanup_items"]
    assert len(items) == 1 and items[0]["id"] == cid and items[0]["approved"] is False
    # overlay png dimensions equal working dimensions
    with Image.open(overlay_path) as im:
        assert im.size == (working.shape[1], working.shape[0])


def test_apply_cleanup_requires_approval_and_trial_does_not_commit(passerby_file):
    opened = _open(passerby_file, "p_trial", max_side=LAMA_SIDE)
    tok = opened["state"]["state_token"]
    pm = dispatch("object.prepare_masks", {"project_id": "p_trial", "boxes_norm": sf.passerby_boxes_norm(), "expected_state_token": tok})
    assert pm["ok"], pm
    cid = pm["data"]["cleanup_id"]
    state_path = Path(opened["data"]["project_dir"]) / "state.json"
    before = state_path.read_bytes()
    bad = dispatch("object.apply_cleanup", {"project_id": "p_trial", "cleanup_ids": [cid], "expected_state_token": pm["state"]["state_token"]})
    assert bad["ok"] is False and bad["error"]["code"] == "approval_required"
    assert state_path.read_bytes() == before
    trial = dispatch(
        "object.apply_cleanup",
        {"project_id": "p_trial", "cleanup_ids": [cid], "trial": True, "max_side": LAMA_SIDE, "expected_state_token": pm["state"]["state_token"]},
    )
    assert trial["ok"], trial
    assert trial["data"]["committed"] is False and trial["data"]["trial"] is True
    assert trial["state"]["state_token"] == pm["state"]["state_token"]
    assert dispatch("editstack.get", {"project_id": "p_trial"})["data"]["active_branch_ops"] == []
    assert state_path.read_bytes() == before
    assert Path(trial["artifacts"]["preview"]).is_file()
    assert trial["metrics"]["cleanup_report"]["outside_mask_unchanged"] is True


def test_real_lama_cleanup_mask_outside_unchanged_red_block_removed_and_undo(passerby_file):
    opened = _open(passerby_file, "p_lama", max_side=LAMA_SIDE)
    tok = opened["state"]["state_token"]
    proj = ProjectStore().load("p_lama")
    before = load_working_rgb(proj)
    h, w = before.shape[:2]
    pm = dispatch("object.prepare_masks", {"project_id": "p_lama", "boxes_norm": sf.passerby_boxes_norm(), "expected_state_token": tok})
    assert pm["ok"], pm
    cid = pm["data"]["cleanup_id"]
    mask_path = pm["data"]["mask_path"]
    mask = cv2.imread(mask_path, cv2.IMREAD_GRAYSCALE)
    assert mask.shape == (h, w)
    ap = dispatch("object.approve_masks", {"project_id": "p_lama", "cleanup_ids": [cid], "approved": True, "expected_state_token": pm["state"]["state_token"]})
    assert ap["ok"]
    cl = dispatch(
        "object.apply_cleanup",
        {"project_id": "p_lama", "cleanup_ids": [cid], "max_side": LAMA_SIDE, "expected_state_token": ap["state"]["state_token"]},
    )
    assert cl["ok"], cl
    assert cl["metrics"]["cleanup_report"]["outside_mask_unchanged"] is True
    residue = cl["metrics"]["cleanup_report"]["boundary_residue"]
    assert residue["level"] in ("ok", "suspected")
    assert residue["band_px"] >= 3 and len(residue["ops"]) == 1
    assert residue["ops"][0]["inner_pixels"] > 0 and residue["ops"][0]["outer_pixels"] > 0
    print("LAMA_BOUNDARY_RESIDUE", residue["level"], residue["ops"][0]["inner_redness_p95"], residue["ops"][0]["outer_redness_p95"], residue["ops"][0]["redness_excess_p95"])
    after = render_project(ProjectStore().load("p_lama"), max_side=LAMA_SIDE)["final_rgb"]
    out_before = np.round(before * 255).astype(np.uint8)
    out_after = np.round(after * 255).astype(np.uint8)
    outside = mask == 0
    assert np.array_equal(out_after[outside], out_before[outside])  # strict bit equality outside the mask
    inside = mask > 0
    assert float(np.mean(np.abs(out_after[inside].astype(np.float32) - out_before[inside].astype(np.float32)))) > 1.0
    # red block center: redness (R - max(G,B)) must drop dramatically after real Big-LaMa cleanup
    x0, y0, x1, y1 = sf.PASSERBY_BOX_PX
    sx, sy = w / float(sf.PORTRAIT_W), h / float(sf.PORTRAIT_H)
    cx0, cx1 = int(round((x0 + 0.25 * (x1 - x0)) * sx)), int(round((x0 + 0.75 * (x1 - x0)) * sx))
    cy0, cy1 = int(round((y0 + 0.25 * (y1 - y0)) * sy)), int(round((y0 + 0.75 * (y1 - y0)) * sy))
    center_before = out_before[cy0:cy1, cx0:cx1].astype(np.float32)
    center_after = out_after[cy0:cy1, cx0:cx1].astype(np.float32)

    def redness(a):
        return float(np.mean(a[..., 0] - np.maximum(a[..., 1], a[..., 2])))

    r_before, r_after = redness(center_before), redness(center_after)
    assert r_before > 200.0, r_before
    assert r_after < 80.0, r_after
    assert r_after < r_before * 0.5
    print("LAMA_CENTER_REDNESS", r_before, "->", r_after)
    # undo restores the pre-cleanup pixels exactly
    un = dispatch("editstack.undo", {"project_id": "p_lama", "steps": 1, "max_side": LAMA_SIDE, "expected_state_token": cl["state"]["state_token"]})
    assert un["ok"], un
    undone = render_project(ProjectStore().load("p_lama"), max_side=LAMA_SIDE)["final_rgb"]
    assert np.array_equal(np.round(undone * 255).astype(np.uint8), out_before)


def test_mask_tamper_detected(passerby_file):
    opened = _open(passerby_file, "p_tamper", max_side=LAMA_SIDE)
    tok = opened["state"]["state_token"]
    pm = dispatch("object.prepare_masks", {"project_id": "p_tamper", "boxes_norm": sf.passerby_boxes_norm(), "expected_state_token": tok})
    assert pm["ok"], pm
    cid, mask_path = pm["data"]["cleanup_id"], Path(pm["data"]["mask_path"])
    ap = dispatch("object.approve_masks", {"project_id": "p_tamper", "cleanup_ids": [cid], "approved": True, "expected_state_token": pm["state"]["state_token"]})
    assert ap["ok"]
    mask = cv2.imread(str(mask_path), cv2.IMREAD_GRAYSCALE)
    tampered = np.zeros_like(mask)
    tampered[mask.shape[0] // 2 : mask.shape[0] // 2 + 40, mask.shape[1] // 2 : mask.shape[1] // 2 + 40] = 255
    cv2.imwrite(str(mask_path), tampered)
    state_path = Path(opened["data"]["project_dir"]) / "state.json"
    before = state_path.read_bytes()
    r = dispatch("object.apply_cleanup", {"project_id": "p_tamper", "cleanup_ids": [cid], "max_side": LAMA_SIDE, "expected_state_token": ap["state"]["state_token"]})
    assert r["ok"] is False and r["error"]["code"] == "validation_error"
    assert "mask_sha256" in r["error"]["message"]
    assert state_path.read_bytes() == before
    assert dispatch("editstack.get", {"project_id": "p_tamper"})["data"]["active_branch_ops"] == []
