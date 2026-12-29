"""Phase 2: real pixel pipeline tests (decode, analyze, retouch/color/snow stage caching, trial, ordering, export)."""
from __future__ import annotations

import hashlib
import json
from pathlib import Path

import cv2
import numpy as np
import pytest
from PIL import Image

import synth_fixtures as sf
from photo_engine import runtime_ext
from photo_engine.bus import dispatch
from photo_engine.errors import EngineError
from photo_engine.paths import assert_path_not_protected
from photo_engine.pipeline.cache import read_png_rgb
from photo_engine.pipeline.decode import load_working_rgb
from photo_engine.pipeline.render import render_project
from photo_engine.project import ProjectStore

MAX_SIDE = 1000
EXT = runtime_ext.ext()
CE = EXT.color_engine
RCE = EXT.region_color_engine


def _open(path, pid="p_pix", scene="unknown", max_side=MAX_SIDE):
    r = dispatch("project.open", {"source_path": str(path), "project_id": pid, "max_working_side": max_side, "scene": scene})
    assert r["ok"], r
    return r


def _rgb(path) -> np.ndarray:
    arr, _meta = CE.read_rgb(path, max_side=None)
    return arr


def _sha(path) -> str:
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


@pytest.fixture
def portrait_file(tmp_path):
    return sf.portrait_img(tmp_path)


def test_project_open_creates_working_cache_and_token(portrait_file):
    r = _open(portrait_file)
    data = r["data"]
    assert data["project_id"] == "p_pix"
    assert data["source_sha256"] == hashlib.sha256(portrait_file.read_bytes()).hexdigest()
    assert data["original_dimensions"] == [1100, 1000]
    assert data["working_dimensions"] == [1000, 909]
    working = Path(data["project_dir"]) / data["working_cache_path"]
    assert working.is_file() and working.name == "working.png"
    assert r["state"]["state_token"] and len(r["state"]["state_token"]) == 64
    assert r["state"]["revision"] == 0
    assert Path(r["artifacts"]["preview"]).is_file()
    assert Path(r["artifacts"]["comparison"]).is_file()
    got = dispatch("project.get", {"project_id": "p_pix"})
    assert got["ok"] and got["data"]["state_token"] == r["state"]["state_token"]


def test_image_analyze_returns_percentiles_faces_and_advice(portrait_file):
    _open(portrait_file)
    r = dispatch("image.analyze", {"project_id": "p_pix"})
    assert r["ok"], r
    m = r["metrics"]
    lp = m["luma_percentiles"]
    assert lp["p5"] <= lp["p50"] <= lp["p95"]
    assert 0.0 <= m["highlight_clip_pct"] <= 100.0 and 0.0 <= m["shadow_clip_pct"] <= 100.0
    assert "luminance" in m["color_analyze"]
    assert m["faces"]["count"] == 1 and len(m["faces"]["boxes_norm"]) == 1
    box = m["faces"]["boxes_norm"][0]
    assert 0 <= box[0] < box[2] <= 1 and 0 <= box[1] < box[3] <= 1
    assert isinstance(m["rules_advice"], list) and len(m["rules_advice"]) >= 1
    assert all(isinstance(x, str) for x in m["rules_advice"])
    assert m["skin"].get("available") is True
    assert m["skin"]["skin_pixels"] > 0 and len(m["skin"]["skin_mean_lab"]) == 3
    assert m["skin"]["method"] in {"mediapipe_person_labels", "ycbcr_fallback"}
    assert len(m["luma_histogram_16"]) == 16
    # read-only: analyze does not change revision/token
    assert r["state"]["revision"] == 0
    got = dispatch("project.get", {"project_id": "p_pix"})
    assert got["state"]["state_token"] == r["state"]["state_token"]


def test_set_scene_updates_revision_and_token_and_preview(portrait_file):
    opened = _open(portrait_file)
    tok = opened["state"]["state_token"]
    r = dispatch("project.set_scene", {"project_id": "p_pix", "scene": "outdoor", "reason": "外部AI目检：室外逆光草地", "expected_state_token": tok})
    assert r["ok"], r
    assert r["state"]["revision"] == 1
    assert r["state"]["state_token"] != tok
    assert r["data"]["scene"] == "outdoor" and r["data"]["scene_reason"].startswith("外部AI目检")
    assert Path(r["artifacts"]["preview"]).is_file()


def test_temperature_warm_vs_cool_changes_rb_mean(portrait_file):
    opened = _open(portrait_file)
    tok = opened["state"]["state_token"]
    warm = dispatch("color.apply", {"project_id": "p_pix", "mode": "replace", "grade": {"temperature": 30.0}, "override_quality_gate": True, "max_side": MAX_SIDE, "expected_state_token": tok})
    assert warm["ok"], warm
    cool = dispatch("color.apply", {"project_id": "p_pix", "mode": "replace", "grade": {"temperature": -30.0}, "override_quality_gate": True, "max_side": MAX_SIDE, "expected_state_token": warm["state"]["state_token"]})
    assert cool["ok"], cool
    a_warm, a_cool = _rgb(warm["artifacts"]["preview"]), _rgb(cool["artifacts"]["preview"])
    rb_warm = float(np.mean(a_warm[..., 0] - a_warm[..., 2]))
    rb_cool = float(np.mean(a_cool[..., 0] - a_cool[..., 2]))
    assert rb_warm - rb_cool > 0.03, (rb_warm, rb_cool)
    # not identical pixels
    assert not np.allclose(a_warm, a_cool)


def test_hsl_orange_saturation_affects_skin(portrait_file):
    opened = _open(portrait_file)
    tok = opened["state"]["state_token"]
    base_rgb = _rgb(opened["artifacts"]["preview"])
    r = dispatch(
        "color.apply",
        {
            "project_id": "p_pix",
            "mode": "replace",
            "grade": {"hsl": {"orange": {"hue": 0.0, "saturation": -35.0, "luminance": 0.0}}},
            "override_quality_gate": True,
            "max_side": MAX_SIDE,
            "expected_state_token": tok,
        },
    )
    assert r["ok"], r
    after = _rgb(r["artifacts"]["preview"])
    from photo_engine.pipeline.grade import _skin_candidate_mask

    mask = _skin_candidate_mask(base_rgb)
    assert int(mask.sum()) > 500
    sat_before = float(cv2.cvtColor(base_rgb, cv2.COLOR_RGB2HSV)[..., 1][mask].mean())
    sat_after = float(cv2.cvtColor(after, cv2.COLOR_RGB2HSV)[..., 1][mask].mean())
    assert sat_after < sat_before - 0.005, (sat_before, sat_after)
    # HSL change is visible in the metrics' CIEDE2000 and not silently swallowed
    assert r["metrics"]["color_mean_delta_e00"] > 0.5


def test_porcelain_and_vital_pass_color_gate_apply_skin_and_keep_protection(portrait_file):
    opened = _open(portrait_file)
    tok = opened["state"]["state_token"]
    previews = []
    for preset in ("porcelain_rosy", "vital_cream_rosy"):
        r = dispatch("color.apply", {"project_id": "p_pix", "preset_id": preset, "mode": "replace", "max_side": MAX_SIDE, "expected_state_token": tok})
        assert r["ok"], r
        tok = r["state"]["state_token"]
        m = r["metrics"]
        assert m["color_quality_gate"]["pass"] is True, (preset, m["color_quality_gate"])
        assert m["regions_status"].get("skin") == "applied", (preset, m["regions_status"])
        assert m["skin_protection"]["amount"] == 0.72 and m["skin_protection"]["status"] == "applied"
        assert m["skin_lab_delta"] is not None
        assert Path(r["artifacts"]["preview"]).is_file()
        previews.append((preset, r["artifacts"]["preview"], r["data"]["planned_grade"]))
    assert _sha(previews[0][1]) != _sha(previews[1][1])
    assert previews[0][2] != previews[1][2]
    assert previews[0][2]["skin_protection"] == 0.72 and previews[1][2]["skin_protection"] == 0.72


def test_preset_distinctness_precheck_passes(portrait_file, tmp_path):
    _open(portrait_file)
    portrait = load_working_rgb(ProjectStore().load("p_pix"))
    imgs = {"portrait": portrait}
    for kind in ("warm_interior", "outdoor"):
        imgs[kind] = _rgb(sf.plain_scene_img(tmp_path, kind))
    from photo_engine.presets import resolve_preset_planned_grade

    renders: dict[str, dict[str, np.ndarray]] = {}
    for preset in ("porcelain_rosy", "vital_cream_rosy"):
        planned = resolve_preset_planned_grade(preset)
        renders[preset] = {}
        for image_id, img in imgs.items():
            out, _rep = RCE.apply_designed_grade(img, dict(planned), semantic="auto", region_masks=None)
            renders[preset][image_id] = RCE.small_render(out)
    report = RCE.distinctness_report(renders)
    pair = report["pairs"][0]
    assert report["pass"] is True, pair
    assert pair["mean_delta_e00"] >= 3.0 and pair["min_scene_delta_e00"] >= 1.5, pair
    assert report["thresholds"] == {"min_mean_delta_e": 3.0, "min_scene_delta_e": 1.5}
    # record measured values for DECISIONS (also visible with pytest -s)
    print("DISTINCTNESS_MEASURED", json.dumps(pair, ensure_ascii=False))


def test_skin_protection_076_vs_000_changes_skin_and_low_value_warns(portrait_file):
    _open(portrait_file)
    proj = ProjectStore().load("p_pix")
    base = load_working_rgb(proj)
    labels, _backend, _warn, faces_n, _pose = RCE._person_labels(base, "auto")
    skin_mask = RCE._region_mask(labels, "skin")
    assert int(skin_mask.sum()) >= 64
    # NOTE (read from region_color_engine.py L106): explicit skin_protection alone with EMPTY regions
    # yields needs_labels=False (all() over empty regions is True) -> protection is "not_applicable".
    # Real presets always carry regions (skin/background); mirror that so the protection really runs.
    regions = {"skin": {"exposure": 0.05, "feather": 24.0, "on_missing": "report"}}
    planned_a = {
        "exposure": 0.2, "saturation": 60.0, "temperature": 20.0, "contrast": 10.0,
        "skin_protection": 0.76, "regions": regions,
    }
    planned_b = dict(planned_a, skin_protection=0.0)
    out_a, rep_a = RCE.apply_designed_grade(base, dict(planned_a), semantic="auto", region_masks=None)
    out_b, rep_b = RCE.apply_designed_grade(base, dict(planned_b), semantic="auto", region_masks=None)
    assert rep_a["skin_protection"]["status"] == "applied" and rep_a["skin_protection"]["amount"] == 0.76
    assert rep_b["skin_protection"]["status"] not in {"applied"}
    lab_a = RCE.rgb_to_lab(out_a[skin_mask])
    lab_b = RCE.rgb_to_lab(out_b[skin_mask])
    mean_de = float(np.mean(RCE.delta_e_2000(lab_a, lab_b)))
    assert mean_de > 1.0, mean_de
    print("SKIN_PROTECTION_MEAN_DE00", round(mean_de, 4))
    # explicit low value through the bus is allowed but warns
    r = dispatch("color.apply", {"project_id": "p_pix", "mode": "replace", "grade": {"skin_protection": 0.2, "exposure": 0.1}, "override_quality_gate": True, "max_side": MAX_SIDE})
    assert r["ok"], r
    assert any("skin_protection 低于 0.4" in w for w in r["warnings"])
    assert r["data"]["planned_grade"]["skin_protection"] == 0.2


def test_color_grade_trial_leaves_state_unchanged_and_matches_commit(portrait_file):
    opened = _open(portrait_file)
    pid = opened["data"]["project_id"]
    state_path = Path(opened["data"]["project_dir"]) / "state.json"
    before_bytes = state_path.read_bytes()
    token_before = opened["state"]["state_token"]
    req = {"project_id": pid, "preset_id": "porcelain_rosy", "mode": "replace", "max_side": MAX_SIDE}
    trial = dispatch("color.grade", req)
    assert trial["ok"], trial
    assert state_path.read_bytes() == before_bytes
    assert trial["state"]["state_token"] == token_before
    trial_preview = Path(trial["artifacts"]["preview"])
    assert trial_preview.is_file() and trial_preview.name.startswith("trial_")
    assert Path(trial["artifacts"]["comparison"]).is_file()
    commit = dispatch("color.apply", dict(req, expected_state_token=token_before))
    assert commit["ok"], commit
    a_trial, a_commit = _rgb(trial_preview), _rgb(commit["artifacts"]["preview"])
    assert a_trial.shape == a_commit.shape
    max_diff = float(np.max(np.abs(a_trial - a_commit)) * 255.0)
    assert max_diff <= 2.0, max_diff
    assert commit["state"]["state_token"] != token_before


def test_undo_redo_strength_branch_and_repeat_render_cache(portrait_file):
    opened = _open(portrait_file)
    tok = opened["state"]["state_token"]
    rt = dispatch("portrait.retouch", {"project_id": "p_pix", "params": {}, "max_side": MAX_SIDE, "expected_state_token": tok})
    assert rt["ok"], rt
    co = dispatch("color.apply", {"project_id": "p_pix", "preset_id": "porcelain_rosy", "mode": "replace", "max_side": MAX_SIDE, "expected_state_token": rt["state"]["state_token"]})
    assert co["ok"], co
    p1 = _sha(co["artifacts"]["preview"])
    tok1 = co["state"]["state_token"]
    un = dispatch("editstack.undo", {"project_id": "p_pix", "steps": 1, "max_side": MAX_SIDE, "expected_state_token": tok1})
    assert un["ok"] and un["state"]["state_token"] != tok1
    p_undo = _sha(un["artifacts"]["preview"])
    re = dispatch("editstack.redo", {"project_id": "p_pix", "steps": 1, "max_side": MAX_SIDE, "expected_state_token": un["state"]["state_token"]})
    assert re["ok"] and re["state"]["state_token"] == tok1
    assert _sha(re["artifacts"]["preview"]) == p1
    op_id = co["data"]["op_id"]
    st = dispatch("editstack.set_strength", {"project_id": "p_pix", "op_id": op_id, "strength": 0.5, "max_side": MAX_SIDE, "expected_state_token": re["state"]["state_token"]})
    assert st["ok"]
    assert _sha(st["artifacts"]["preview"]) not in {p1, p_undo}
    br = dispatch("editstack.branch", {"project_id": "p_pix", "action": "create", "name": "alt", "expected_state_token": st["state"]["state_token"]})
    assert br["ok"] and br["state"]["branch"] == "alt" and br["state"]["state_token"] != st["state"]["state_token"]
    bl = dispatch("editstack.branch", {"project_id": "p_pix", "action": "list"})
    assert {b["name"] for b in bl["data"]["branches"]} == {"main", "alt"}
    rp1 = dispatch("render.preview", {"project_id": "p_pix", "max_side": MAX_SIDE})
    rp2 = dispatch("render.preview", {"project_id": "p_pix", "max_side": MAX_SIDE})
    assert rp1["ok"] and rp2["ok"]
    assert rp1["artifacts"]["preview"] == rp2["artifacts"]["preview"]
    assert _sha(rp1["artifacts"]["preview"]) == _sha(rp2["artifacts"]["preview"])
    assert rp1["state"]["revision"] == rp2["state"]["revision"]


def test_slot_order_retouch_color_commute(portrait_file):
    a = _open(portrait_file, "p_order_a")
    tok = a["state"]["state_token"]
    ra = dispatch("portrait.retouch", {"project_id": "p_order_a", "params": {}, "max_side": MAX_SIDE, "expected_state_token": tok})
    assert ra["ok"], ra
    ca = dispatch("color.apply", {"project_id": "p_order_a", "preset_id": "porcelain_rosy", "mode": "replace", "max_side": MAX_SIDE, "expected_state_token": ra["state"]["state_token"]})
    assert ca["ok"], ca

    b = _open(portrait_file, "p_order_b")
    cb = dispatch("color.apply", {"project_id": "p_order_b", "preset_id": "porcelain_rosy", "mode": "replace", "max_side": MAX_SIDE, "expected_state_token": b["state"]["state_token"]})
    assert cb["ok"], cb
    rb = dispatch("portrait.retouch", {"project_id": "p_order_b", "params": {}, "max_side": MAX_SIDE, "expected_state_token": cb["state"]["state_token"]})
    assert rb["ok"], rb
    pa, pb = _rgb(ca["artifacts"]["preview"]), _rgb(rb["artifacts"]["preview"])
    assert pa.shape == pb.shape
    max_diff = float(np.max(np.abs(pa - pb)) * 255.0)
    assert max_diff <= 1.0, max_diff
    # op push order really differs, yet the pixels are fixed-slot equal
    ops_a = [op["kind"] for op in dispatch("editstack.get", {"project_id": "p_order_a"})["data"]["active_branch_ops"]]
    ops_b = [op["kind"] for op in dispatch("editstack.get", {"project_id": "p_order_b"})["data"]["active_branch_ops"]]
    assert ops_a == ["retouch", "color"] and ops_b == ["color", "retouch"]


def test_project_close_deletes_files_and_protected_path_rejected(tiny_image):
    opened = _open(tiny_image, "p_close", max_side=128)
    pdir = Path(opened["data"]["project_dir"])
    assert pdir.is_dir()
    r = dispatch("project.close", {"project_id": "p_close", "delete_files": True, "confirm": True})
    assert r["ok"] and r["data"]["deleted"] is True
    assert not pdir.exists()
    from photo_engine.paths import get_protected_directories as _get_prot

    _prot = _get_prot()
    with pytest.raises(EngineError) as ei:
        assert_path_not_protected(str(Path(_prot[0]) / "construct-only.jpg"), mode="input_image")
    assert ei.value.code == "protected_path"
    with pytest.raises(EngineError):
        assert_path_not_protected(str(Path(_prot[2]) / "job.json"), mode="project_dir")


def test_region_zero_cleanup_and_invalid_region_hsl(portrait_file):
    opened = _open(portrait_file)
    pid = "p_pix"
    tok = opened["state"]["state_token"]
    r1 = dispatch("color.apply", {"project_id": pid, "mode": "replace", "regions": {"skin": {"tint": 4.0}}, "override_quality_gate": True, "max_side": MAX_SIDE, "expected_state_token": tok})
    assert r1["ok"], r1
    assert r1["data"]["planned_grade"]["regions"]["skin"]["tint"] == 4.0
    r2 = dispatch("color.apply", {"project_id": pid, "mode": "replace", "regions": {"skin": {"tint": 0.0}}, "override_quality_gate": True, "max_side": MAX_SIDE, "expected_state_token": r1["state"]["state_token"]})
    assert r2["ok"], r2
    assert r2["data"]["planned_grade"]["regions"] == {}
    r3 = dispatch("color.apply", {"project_id": pid, "mode": "replace", "regions": {"face": {"tint": 4.0}}})
    assert r3["ok"] is False and r3["error"]["code"] == "unknown_param"
    r4 = dispatch("color.apply", {"project_id": pid, "mode": "replace", "grade": {"hsl": {"orange": {"sat": -5.0}}}})
    assert r4["ok"] is False and r4["error"]["code"] == "unknown_param"
    assert r4["error"]["details"]["unknown_keys"] == ["sat"]


def test_preview_vs_export_consistency(portrait_file, tmp_path):
    opened = _open(portrait_file, scene="outdoor")
    tok = opened["state"]["state_token"]
    rt = dispatch("portrait.retouch", {"project_id": "p_pix", "params": {}, "max_side": MAX_SIDE, "expected_state_token": tok})
    assert rt["ok"], rt
    co = dispatch("color.apply", {"project_id": "p_pix", "preset_id": "porcelain_rosy", "mode": "replace", "max_side": MAX_SIDE, "expected_state_token": rt["state"]["state_token"]})
    assert co["ok"], co
    sn = dispatch("snow.apply", {"project_id": "p_pix", "snow": {"density": 1.0}, "max_side": MAX_SIDE, "expected_state_token": co["state"]["state_token"]})
    assert sn["ok"] and sn["metrics"]["snow_report"]["enabled"] is True
    pv = dispatch("render.preview", {"project_id": "p_pix", "max_side": 800})
    assert pv["ok"], pv
    preview_rgb = _rgb(pv["artifacts"]["preview"])
    assert preview_rgb.shape[:2] == (727, 800)
    out_dir = tmp_path / "交付 目录" / "exported"
    ex = dispatch("export.image", {"project_id": "p_pix", "out_dir": str(out_dir)})
    assert ex["ok"], ex
    exported = _rgb(ex["data"]["output_path"])
# P0-1: the preview working cache is 1000x909, but export must default to the
    # EXIF-upright original pixels (1100x1000), never the downscaled working proxy.
    assert exported.shape[:2] == (1000, 1100)
    assert ex["data"]["original_dimensions"] == [1100, 1000]
    assert ex["data"]["output_dimensions"] == [1100, 1000]
    assert ex["data"]["full_resolution"] is True
    assert ex["data"]["output_size_policy"] == "upright_original"
    assert ex["data"]["export_max_side"] is None
    small = cv2.resize(np.round(exported * 255).astype(np.uint8), (800, 727), interpolation=cv2.INTER_AREA).astype(np.float32) / 255.0
    mean_abs = float(np.mean(np.abs(small - preview_rgb)) * 255.0)
    assert mean_abs < 4.0, mean_abs
    assert ex["data"]["exif_report"]["ok"] is True
    print("PREVIEW_EXPORT_MEAN_ABS_DIFF_0_255", round(mean_abs, 4))
