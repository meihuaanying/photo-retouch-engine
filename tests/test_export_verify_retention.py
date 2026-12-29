"""P0 0b: EXIF FNumber rational rounding, and never deleting a rendered candidate on verify failure."""
from __future__ import annotations

import copy
import json
from types import SimpleNamespace

import pytest
from PIL import Image

from photo_engine.export import exporter as exporter_mod
from photo_engine.export.exporter import (
    _same_tag,
    preserve_and_verify,
    retain_failed_verify,
    verify_metadata_only,
)


def test_fnumber_rounding_accepts_exif_one_decimal_but_rejects_next_step():
    assert _same_tag("FNumber", 1.68179283050743, 1.7) is True
    assert _same_tag("FNumber", 2.0, 2.0) is True
    assert _same_tag("FNumber", 1.7, 1.8) is False
    assert _same_tag("FNumber", 2.8, 2.0) is False
    assert _same_tag("FNumber", "bad", 1.7) is False
    # Non-FNumber numerics stay strict (no accidental global tolerance loosening).
    assert exporter_mod._same(0.004, 0.004) is True
    assert exporter_mod._same(0.004, 0.008) is False


def _sample_meta(fnum: float) -> dict:
    return {
        "EXIF:Make": "NIKON CORPORATION",
        "EXIF:Model": "NIKON Z fc",
        "EXIF:DateTimeOriginal": "2021:01:01 09:20:37",
        "EXIF:ExposureTime": 0.004,
        "EXIF:FNumber": fnum,
        "EXIF:ISO": 100,
        "EXIF:Orientation": 1,
        "EXIF:ExifImageWidth": 10,
        "EXIF:ExifImageHeight": 10,
    }


def _fake_ext(monkeypatch, source_meta: dict, output_meta: dict):
    from photo_engine import runtime_ext

    calls = {}

    class FakeME:
        def read_metadata(self, source, output):
            calls["read"] = (str(source), str(output))
            return [source_meta, output_meta]

        def _icc_fields(self, meta):
            return {}

        def preserve_metadata(self, source, output, width, height):
            return {"ok": True, "backend": "fake_for_test"}

        def exiftool_version(self):
            return "fake-1.0"

    fake = SimpleNamespace(metadata_engine=FakeME())
    monkeypatch.setattr(runtime_ext, "ext", lambda: fake)
    return calls


def test_verify_metadata_only_accepts_raw_fnumber_rounded_to_jpeg(tmp_path, monkeypatch):
    out = tmp_path / "out.jpg"
    Image.new("RGB", (10, 10), (128, 128, 128)).save(out)
    src = tmp_path / "src.NEF"
    src.write_bytes(b"placeholder")
    _fake_ext(monkeypatch, _sample_meta(1.68179283050743), _sample_meta(1.7))
    ok = verify_metadata_only(src, out, 10, 10)
    assert ok["ok"] is True and ok["exif_sample_ok"] is True
    assert ok["orientation_out"] == 1

    _fake_ext(monkeypatch, _sample_meta(1.7), _sample_meta(1.8))
    bad = verify_metadata_only(src, out, 10, 10)
    assert bad["ok"] is False and bad["exif_sample_ok"] is False


def test_preserve_and_verify_fnumber_pair_and_mismatch(tmp_path, monkeypatch):
    src = tmp_path / "src.NEF"
    src.write_bytes(b"placeholder")
    out = tmp_path / "out.jpg"
    Image.new("RGB", (10, 10), (128, 128, 128)).save(out)
    _fake_ext(monkeypatch, _sample_meta(1.68179283050743), _sample_meta(1.7))
    good = preserve_and_verify(src, out, 10, 10)
    assert good["ok"] is True and good["exif_sample_ok"] is True
    assert good["metadata_source_path"] == str(src.resolve())
    fnum = [s for s in good["exif_sample"] if s["tag"] == "FNumber"][0]
    assert fnum["match"] is True

    _fake_ext(monkeypatch, _sample_meta(1.7), _sample_meta(1.8))
    bad = preserve_and_verify(src, out, 10, 10)
    assert bad["ok"] is False and bad["exif_sample_ok"] is False
    assert "exif_sample_mismatch" in bad["failed_checks"]
    assert bad["exif_sample"][4]["tag"] == "FNumber" and bad["exif_sample"][4]["match"] is False


def test_retain_failed_verify_moves_candidate_and_keeps_full_report(tmp_path):
    tmp = tmp_path / "out" / ".target.writing.1.jpg"
    tmp.parent.mkdir(parents=True, exist_ok=True)
    tmp.write_bytes(b"a-fully-rendered-candidate")
    report = {"ok": False, "failed_checks": ["exif_sample_mismatch"], "exif_sample": [{"tag": "FNumber"}]}
    kept = retain_failed_verify(tmp, tmp_path / "out", "target.jpg", report, source_path="raw.nef", width=10, height=10)
    assert not tmp.exists()
    from pathlib import Path

    cpath = Path(kept["candidate_path"])
    rpath = Path(kept["exif_report_path"])
    assert cpath.is_file() and cpath.read_bytes() == b"a-fully-rendered-candidate"
    assert rpath.is_file()
    payload = json.loads(rpath.read_text(encoding="utf-8"))
    assert payload["exif_report"] == report
    assert payload["candidate_path"] == str(cpath)
    assert payload["width"] == 10 and payload["height"] == 10


def test_export_failed_verification_keeps_candidate_instead_of_unlinking(tmp_path, monkeypatch):
    from photo_engine.bus import dispatch

    img = tmp_path / "tiny.png"
    Image.new("RGB", (96, 64), (120, 110, 100)).save(img)
    opened = dispatch("project.open", {"source_path": str(img), "project_id": "p_keep_failed", "max_working_side": 96})
    assert opened["ok"], opened
    monkeypatch.setattr(
        exporter_mod,
        "preserve_and_verify",
        lambda *a, **k: {"ok": False, "failed_checks": ["exif_sample_mismatch"], "exif_sample": [{"tag": "FNumber", "match": False}]},
    )
    out_dir = tmp_path / "export_out"
    res = dispatch(
        "export.image",
        {"project_id": "p_keep_failed", "out_dir": str(out_dir), "filename": "kept.jpg",
         "expected_state_token": opened["state"]["state_token"]},
    )
    assert res["ok"] is False and res["error"]["code"] == "internal_error"
    details = res["error"]["details"]
    assert details["exif_report"]["failed_checks"] == ["exif_sample_mismatch"]
    cpath = details["candidate_path"]
    from pathlib import Path

    assert Path(cpath).is_file() and Path(cpath).stat().st_size > 0
    assert "_failed_verify" in Path(cpath).parts
    rpath = Path(details["exif_report_path"])
    assert rpath.is_file() and json.loads(rpath.read_text(encoding="utf-8"))["exif_report"]["failed_checks"] == ["exif_sample_mismatch"]
    assert not (out_dir / "kept.jpg").exists()
