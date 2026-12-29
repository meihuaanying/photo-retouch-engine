"""Phase 2: EXIF / GPS / ICC preservation and independent verification through real ExifTool."""
from __future__ import annotations

import hashlib
from pathlib import Path

import numpy as np
import pytest
from PIL import Image

import synth_fixtures as sf
from photo_engine import runtime_ext
from photo_engine.bus import dispatch
from photo_engine.export.exporter import preserve_and_verify

ME = runtime_ext.ext().metadata_engine


def _sha(path) -> str:
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def _open(src, pid="p_exif", max_side=2000):
    r = dispatch("project.open", {"source_path": str(src), "project_id": pid, "max_working_side": max_side, "scene": "indoor"})
    assert r["ok"], r
    return r


def _export(pid, out_dir, **kw):
    tok = dispatch("project.get", {"project_id": pid})["state"]["state_token"]
    return dispatch("export.image", {"project_id": pid, "out_dir": str(out_dir), **kw, "expected_state_token": tok})


def _meta(path):
    entries = ME.read_metadata(Path(path))
    return entries[0]


def test_export_orientation6_gps_exif_preserved(tmp_path):
    src = sf.make_exif_source(tmp_path, gps=True)
    opened = _open(src)
    src_sha = _sha(src)
    r = _export("p_exif", tmp_path / "delivered")
    assert r["ok"], r
    out = Path(r["data"]["output_path"])
    assert out.is_file() and out.suffix == ".jpg"
    with Image.open(out) as im:
        assert im.size == (480, 640)  # orientation 6 rotated upright: source 640x480 -> 480x640
    er = r["data"]["exif_report"]
    assert er["ok"] is True and er["preserve_engine_ok"] is True
    assert er["orientation_ok"] is True and er["orientation_out"] == 1
    assert er["dimensions_ok"] is True and er["pixel_dimensions"] == [480, 640]
    assert er["gps_ok"] is True and er["source_has_gps"] is True and er["output_has_gps"] is True
    assert er["exif_sample_ok"] is True
    matches = {s["tag"]: s["match"] for s in er["exif_sample"]}
    for tag in ("Make", "Model", "DateTimeOriginal", "ExposureTime", "FNumber", "ISO"):
        assert matches.get(tag) is True, (tag, er["exif_sample"])
    out_meta = _meta(out)
    orient = [v for k, v in out_meta.items() if k.split(":")[-1] == "Orientation"]
    assert orient and int(orient[0]) == 1
    assert any("GPSLatitude" in k and "Ref" not in k for k in out_meta)
    assert _sha(src) == src_sha  # source untouched
    assert r["data"]["source_unchanged"] is True
    assert r["data"]["readback_dimensions"] == [480, 640]
    assert r["data"]["readback_mean_abs_diff_0_255"] is not None


def test_export_without_gps_does_not_fabricate(tmp_path):
    src = sf.make_exif_source(tmp_path, gps=False)
    _open(src, "p_nogps")
    r = _export("p_nogps", tmp_path / "delivered_nogps")
    assert r["ok"], r
    er = r["data"]["exif_report"]
    assert er["source_has_gps"] is False
    assert er["output_has_gps"] is False
    assert er["gps_ok"] is True
    out_meta = _meta(r["data"]["output_path"])
    assert not any("GPS" in k and "Latitude" in k for k in out_meta)


def test_export_with_icc_preserved(tmp_path):
    src = sf.make_exif_source(tmp_path, with_icc=True)
    assert any(k.startswith("ICC_Profile:") for k in _meta(src)), "fixture must embed a real sRGB ICC profile"
    _open(src, "p_icc")
    r = _export("p_icc", tmp_path / "delivered_icc")
    assert r["ok"], r
    er = r["data"]["exif_report"]
    assert er["source_has_icc"] is True
    assert er["output_has_icc"] is True
    assert er["icc_ok"] is True
    out_meta = _meta(r["data"]["output_path"])
    assert any(k.startswith("ICC_Profile:") for k in out_meta)


def test_stripped_output_exif_is_detected_then_repaired(tmp_path):
    src = sf.make_exif_source(tmp_path, gps=True)
    _open(src, "p_strip")
    r = _export("p_strip", tmp_path / "delivered_strip")
    assert r["ok"], r
    out = Path(r["data"]["output_path"])
    # simulate a manual "strip metadata" edit of the output file
    with Image.open(out) as im:
        rgb = np.asarray(im.convert("RGB"))
    Image.fromarray(rgb).save(out, quality=95)
    stripped_meta = _meta(out)
    assert not any(k.split(":")[-1] == "Orientation" for k in stripped_meta)
    assert not any("GPSLatitude" in k and "Ref" not in k for k in stripped_meta)
    # preserve_and_verify must detect + repair by re-copying from the source and re-verifying
    with Image.open(out) as im:
        w, h = im.size
    report = preserve_and_verify(src, out, w, h)
    assert report["ok"] is True, report
    assert report["orientation_ok"] is True and report["gps_ok"] is True
    repaired_meta = _meta(out)
    assert any(k.split(":")[-1] == "Orientation" and int(v) == 1 for k, v in repaired_meta.items())
    assert any("GPSLatitude" in k and "Ref" not in k for k in repaired_meta)


def test_chinese_paths_export_and_missing_required_empty(tmp_path):
    src = sf.make_exif_source(tmp_path, gps=True)
    assert "测试 目录" in str(src) and "原片 样张A.jpg" in src.name
    opened = _open(src, "p_cn")
    out_dir = tmp_path / "交付 目录" / "最终 成片"
    r = _export("p_cn", out_dir)
    assert r["ok"], r
    out = Path(r["data"]["output_path"])
    assert "交付 目录" in str(out) and out.is_file()
    er = r["data"]["exif_report"]
    assert er["ok"] is True
    assert er["missing_summary"]["required"] == []
    assert er["missing_summary"]["exif"] == []
    assert er["exiftool_version"] not in (None, "", "unknown")
    assert r["data"]["final_pixel_dimensions"] == [480, 640]


def test_export_overwrite_guard_and_source_dir_protection(tmp_path):
    src = sf.make_exif_source(tmp_path, gps=True)
    _open(src, "p_guard")
    out_dir = tmp_path / "delivered_guard"
    first = _export("p_guard", out_dir)
    assert first["ok"], first
    second = _export("p_guard", out_dir)
    assert second["ok"] is False and second["error"]["code"] == "validation_error"
    assert "overwrite" in second["error"]["message"]
    third = _export("p_guard", out_dir, overwrite=True)
    assert third["ok"], third
    assert third["data"]["output_path"] == first["data"]["output_path"]
    # out_dir equal to the source directory is rejected before creating anything (never overwrite originals)
    bad = _export("p_guard", src.parent)
    assert bad["ok"] is False and bad["error"]["code"] == "protected_path"
    # filename pointing at the source filename inside a different safe dir is fine, but out_dir==source parent is blocked
    assert sorted(p.name for p in out_dir.iterdir()) == ["原片 样张A.jpg"]
