"""Phase 2 revision: full-resolution export policy, mask margins and cleanup boundary residue metrics."""
from __future__ import annotations

import hashlib
import json
from pathlib import Path

import cv2
import numpy as np
import pytest
from PIL import Image

import synth_fixtures as sf
from photo_engine.bus import dispatch
from photo_engine.export import exporter as exporter_mod
from photo_engine.pipeline.cleanup import boundary_residue_check


def _open(src, pid: str, max_working_side: int = 320, scene: str = "indoor"):
    r = dispatch("project.open", {"source_path": str(src), "project_id": pid, "max_working_side": max_working_side, "scene": scene})
    assert r["ok"], r
    return r


def _export(pid: str, out_dir, **kw):
    tok = dispatch("project.get", {"project_id": pid})["state"]["state_token"]
    return dispatch("export.image", {"project_id": pid, "out_dir": str(out_dir), **kw, "expected_state_token": tok})


@pytest.fixture()
def opened_portrait(tmp_path):
    src = sf.portrait_img(tmp_path, "fullres.jpg")
    opened = _open(src, "p_fullres", max_working_side=320)
    return src, opened


# ------------------------------------------------------------------ export resolution policy


def test_export_default_ignores_small_working_cache(opened_portrait, tmp_path):
    src, opened = opened_portrait
    assert opened["data"]["original_dimensions"] == [1100, 1000]
    assert opened["data"]["working_dimensions"] == [320, 291]
    r = _export("p_fullres", tmp_path / "out_full")
    assert r["ok"], r
    d = r["data"]
    assert (d["width"], d["height"]) == (1100, 1000)
    assert d["original_dimensions"] == [1100, 1000]
    assert d["output_dimensions"] == [1100, 1000]
    assert d["full_resolution"] is True and d["export_max_side"] is None
    assert d["output_size_policy"] == "upright_original"
    assert d["final_pixel_dimensions"] == [1100, 1000] and d["readback_dimensions"] == [1100, 1000]
    with Image.open(d["output_path"]) as im:
        assert im.size == (1100, 1000)
    pipe = r["metrics"]["pipeline"]
    assert pipe["target_dimensions"] == [1100, 1000] and pipe["working_dimensions"] == [1100, 1000]
    assert pipe["working_source"] == "override" and pipe["max_side"] is None
    assert exporter_mod.verify_metadata_only(src, d["output_path"], 1100, 1000)["ok"] is True


def test_export_max_side_caps_and_reports_dimensions(opened_portrait, tmp_path):
    _src, _opened = opened_portrait
    r = _export("p_fullres", tmp_path / "out_cap", export_max_side=400, filename="capped.jpg")
    assert r["ok"], r
    d = r["data"]
    assert d["output_dimensions"][0] == 400 and abs(d["output_dimensions"][1] - 364) <= 1
    assert d["original_dimensions"] == [1100, 1000]
    assert d["full_resolution"] is False and d["export_max_side"] == 400
    assert [d["width"], d["height"]] == d["output_dimensions"]
    with Image.open(d["output_path"]) as im:
        assert list(im.size) == d["output_dimensions"]
    assert r["metrics"]["pipeline"]["working_dimensions"] == d["output_dimensions"]


def test_export_cap_above_original_does_not_upscale(opened_portrait, tmp_path):
    _src, _opened = opened_portrait
    r = _export("p_fullres", tmp_path / "out_capbig", export_max_side=5000, filename="capbig.jpg")
    assert r["ok"], r
    d = r["data"]
    assert d["output_dimensions"] == [1100, 1000]
    assert d["full_resolution"] is True and d["export_max_side"] == 5000


def test_export_max_side_out_of_schema_range_rejected(opened_portrait, tmp_path):
    _src, _opened = opened_portrait
    bad = _export("p_fullres", tmp_path / "out_bad", export_max_side=10)
    assert bad["ok"] is False and bad["error"]["code"] == "validation_error"


# ------------------------------------------------------------------ mask margins


def test_prepare_masks_default_expand_margin_and_zero_margin_warning(tmp_path):
    src = sf.portrait_with_passerby(tmp_path, "mask_src.jpg")
    opened = _open(src, "p_mask_margin", max_working_side=800)
    w, h = opened["data"]["working_dimensions"]
    boxes = sf.passerby_boxes_norm()
    pm = dispatch("object.prepare_masks", {"project_id": "p_mask_margin", "boxes_norm": boxes, "expected_state_token": opened["state"]["state_token"]})
    assert pm["ok"], pm
    item = pm["data"]["cleanup_item"]
    assert item["expand_ratio"] == 0.08 and item["dilate_px"] == 0
    assert not any("cleanup_mask_no_margin" in w_ for w_ in pm["warnings"])
    mask = cv2.imread(pm["data"]["mask_path"], cv2.IMREAD_GRAYSCALE)
    ys, xs = np.nonzero(mask > 0)
    x0, y0, x1, y1 = boxes[0]
    bw, bh = (x1 - x0) * w, (y1 - y0) * h
    exp_left = max(0.0, x0 * w - bw * 0.08)
    exp_right = min(float(w), x1 * w + bw * 0.08) - 1
    assert abs(int(xs.min()) - int(round(exp_left))) <= 1
    assert abs(int(xs.max()) - int(round(exp_right))) <= 1
    raw_pixels = int(round(x1 * w) - round(x0 * w)) * int(round(y1 * h) - round(y0 * h))
    assert int((mask > 0).sum()) > raw_pixels

    # expand_ratio=0 + dilate_px=0 removes the margin -> explicit warning, mask hugs the raw box
    pm0 = dispatch(
        "object.prepare_masks",
        {"project_id": "p_mask_margin", "boxes_norm": boxes, "expand_ratio": 0.0, "dilate_px": 0, "expected_state_token": pm["state"]["state_token"]},
    )
    assert pm0["ok"], pm0
    assert any("cleanup_mask_no_margin" in w_ for w_ in pm0["warnings"])
    assert pm0["data"]["cleanup_item"]["expand_ratio"] == 0.0 and pm0["data"]["cleanup_item"]["dilate_px"] == 0
    mask0 = cv2.imread(pm0["data"]["mask_path"], cv2.IMREAD_GRAYSCALE)
    _ys0, xs0 = np.nonzero(mask0 > 0)
    assert abs(int(xs0.min()) - int(round(x0 * w))) <= 1

    # explicit dilate_px grows the zero-margin mask a few pixels outward and clears the warning
    pm5 = dispatch(
        "object.prepare_masks",
        {"project_id": "p_mask_margin", "boxes_norm": boxes, "expand_ratio": 0.0, "dilate_px": 5, "expected_state_token": pm0["state"]["state_token"]},
    )
    assert pm5["ok"], pm5
    assert pm5["data"]["cleanup_item"]["dilate_px"] == 5
    assert not any("cleanup_mask_no_margin" in w_ for w_ in pm5["warnings"])
    mask5 = cv2.imread(pm5["data"]["mask_path"], cv2.IMREAD_GRAYSCALE)
    _ys5, xs5 = np.nonzero(mask5 > 0)
    assert abs(int(xs5.min()) - (int(round(x0 * w)) - 5)) <= 1


def test_polygon_masks_get_automatic_dilation(tmp_path):
    src = sf.portrait_img(tmp_path, "poly_src.jpg")
    opened = _open(src, "p_mask_poly", max_working_side=800)
    w, h = opened["data"]["working_dimensions"]
    poly = [[[0.4, 0.4], [0.5, 0.4], [0.5, 0.5], [0.4, 0.5]]]
    pm = dispatch("object.prepare_masks", {"project_id": "p_mask_poly", "polygons_norm": poly, "expected_state_token": opened["state"]["state_token"]})
    assert pm["ok"], pm
    item = pm["data"]["cleanup_item"]
    assert item["dilate_px"] == max(2, min(48, int(round(max(w, h) * 0.006))))
    assert item["dilate_px"] >= 2
    assert not any("cleanup_mask_no_margin" in w_ for w_ in pm["warnings"])
    mask = cv2.imread(pm["data"]["mask_path"], cv2.IMREAD_GRAYSCALE)
    ys, xs = np.nonzero(mask > 0)
    assert int(xs.min()) <= int(round(0.4 * (w - 1))) - 2
    assert int(ys.min()) <= int(round(0.4 * (h - 1))) - 2


# ------------------------------------------------------------------ boundary residue metric


def test_boundary_residue_metric_flags_inner_red_rim():
    h = w = 120
    mask = np.zeros((h, w), dtype=np.uint8)
    mask[30:90, 30:90] = 255
    clean = np.zeros((h, w, 3), dtype=np.float32)
    clean[:] = [0.75, 0.70, 0.65]
    ok = boundary_residue_check(clean, clean, mask)
    assert ok is not None and ok["level"] == "ok" and abs(ok["redness_excess_p95"]) < 5.0
    assert ok["inner_pixels"] > 0 and ok["outer_pixels"] > 0

    reddish = clean.copy()
    reddish[30:36, 30:90] = [1.0, 0.1, 0.1]  # bright red rim left inside the mask boundary
    bad = boundary_residue_check(clean, reddish, mask)
    assert bad is not None and bad["level"] == "suspected"
    assert bad["inner_redness_p95"] - bad["outer_redness_p95"] >= 10.0
    assert bad["redness_excess_p95"] == pytest.approx(bad["inner_redness_p95"] - bad["outer_redness_p95"], abs=0.01)


# ------------------------------------------------------------------ P0-1: 2400x1600 EXIF Orientation=6


@pytest.fixture(scope="module")
def big_exif_src(tmp_path_factory):
    """2400x1600 upright synthetic JPEG stored rotated (1600x2400) with EXIF Orientation=6."""
    root = tmp_path_factory.mktemp("big_exif")
    h, w = 1600, 2400
    xs = np.linspace(0.0, 1.0, w, dtype=np.float32)[None, :]
    ys = np.linspace(0.0, 1.0, h, dtype=np.float32)[:, None]
    img = np.zeros((h, w, 3), dtype=np.float32)
    img[..., 0] = 45 + 165 * xs + 25 * ys
    img[..., 1] = 55 + 115 * ys + 45 * (1.0 - xs)
    img[..., 2] = 60 + 175 * (1.0 - xs) * (0.55 + 0.45 * ys)
    upright = np.clip(img, 0, 255).astype(np.uint8)
    stored = np.ascontiguousarray(np.rot90(upright, k=1))
    path = root / "原图 2400x1600 方向6.jpg"
    sf._save_jpg_with_icc(stored, path, quality=95)
    sf._write_exif(path, orientation=6, gps=True)
    return path


def test_export_2400x1600_orientation6_default_is_upright_original(big_exif_src, tmp_path):
    with Image.open(big_exif_src) as im:
        assert im.size == (1600, 2400)  # stored pixels are rotated; EXIF says Orientation=6
    source_sha = hashlib.sha256(Path(big_exif_src).read_bytes()).hexdigest()
    opened = _open(big_exif_src, "p_big_fullres", max_working_side=800)
    assert opened["data"]["original_dimensions"] == [2400, 1600]
    assert opened["data"]["working_dimensions"] == [800, 533]  # working cache is small; never the export size
    r = _export("p_big_fullres", tmp_path / "big_out")
    assert r["ok"], r
    d = r["data"]
    assert d["original_dimensions"] == [2400, 1600]
    assert d["output_dimensions"] == [2400, 1600]
    assert [d["width"], d["height"]] == [2400, 1600]
    assert d["full_resolution"] is True and d["export_max_side"] is None
    assert d["output_size_policy"] == "upright_original"
    with Image.open(d["output_path"]) as im:
        assert im.size == (2400, 1600)
        assert im.getexif().get(274) == 1
    er = d["exif_report"]
    assert er["ok"] is True and er["orientation_out"] == 1 and er["orientation_ok"] is True
    assert er["exif_dims_ok"] is True and er["pixel_dimensions"] == [2400, 1600]
    assert exporter_mod.verify_metadata_only(big_exif_src, d["output_path"], 2400, 1600)["ok"] is True
    assert hashlib.sha256(Path(big_exif_src).read_bytes()).hexdigest() == source_sha


def test_batch_2400x1600_orientation6_fullres_and_resume_invalidated_by_size_policy(big_exif_src, tmp_path):
    bdir = tmp_path / "big_batch"
    schemes = [
        {"id": "A", "name": "方案A 净白微粉", "preset_id": "porcelain_rosy", "contour_preset": "P5_自然曲线精修"},
        {"id": "B", "name": "方案B 元气粉白", "preset_id": "vital_cream_rosy", "contour_preset": "P5_自然曲线精修"},
    ]
    source_sha = hashlib.sha256(Path(big_exif_src).read_bytes()).hexdigest()
    r = dispatch(
        "batch.propose",
        {
            "batch_dir": str(bdir),
            "image_paths": [str(big_exif_src)],
            "schemes": schemes,
            "scene_map": {"img_0001": "indoor"},
            "representative_ids": ["img_0001"],
            "max_working_side": 800,
            "preview_max_side": 640,
        },
    )
    assert r["ok"], r
    job = json.loads((bdir / "job.json").read_text(encoding="utf-8"))
    assert job["max_working_side"] == 800 and job["preview_max_side"] == 640
    assert job["images"][0]["id"] == "img_0001"
    d = dispatch(
        "batch.deliver_previews",
        {"batch_dir": str(bdir), "confirmation": "已通过测试渠道把方案总览与方案对比图发给用户", "delivery_channel": "pytest_channel"},
    )
    assert d["ok"], d
    a = dispatch("batch.approve", {"batch_dir": str(bdir), "scheme_id": "A", "user_confirmation": "确认选方案A"})
    assert a["ok"], a

    fin = dispatch("batch.finalize", {"batch_dir": str(bdir), "out_dir": "final", "resume": True})
    assert fin["ok"], fin
    rep = json.loads(Path(fin["data"]["report_path"]).read_text(encoding="utf-8"))
    assert rep["full_resolution"] is True and rep["export_max_side"] is None
    assert rep["output_size_policy"] == "upright_original"
    img_rep = rep["images"][0]
    assert img_rep["original_dimensions"] == [2400, 1600]
    assert img_rep["output_dimensions"] == [2400, 1600] and img_rep["reused"] is False
    out_path = Path(img_rep["output_path"])
    with Image.open(out_path) as im:
        assert im.size == (2400, 1600)
        assert im.getexif().get(274) == 1
    assert exporter_mod.verify_metadata_only(big_exif_src, out_path, 2400, 1600)["ok"] is True
    sha_full = img_rep["file_sha256"]
    assert hashlib.sha256(out_path.read_bytes()).hexdigest() == sha_full

    # Changing the output size parameter must invalidate resume reuse even though the target exists & is intact.
    fin2 = dispatch("batch.finalize", {"batch_dir": str(bdir), "out_dir": "final", "resume": True, "export_max_side": 1600})
    assert fin2["ok"], fin2
    rep2 = json.loads(Path(fin2["data"]["report_path"]).read_text(encoding="utf-8"))
    img2 = rep2["images"][0]
    assert img2["reused"] is False and img2["status"] == "ok"
    assert img2["original_dimensions"] == [2400, 1600]
    assert img2["output_dimensions"] == [1600, 1067]
    assert rep2["full_resolution"] is False and rep2["export_max_side"] == 1600
    assert img2["file_sha256"] != sha_full
    with Image.open(img2["output_path"]) as im:
        assert im.size == (1600, 1067)
    assert hashlib.sha256(Path(big_exif_src).read_bytes()).hexdigest() == source_sha
