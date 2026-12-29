"""P1: core SOP works with snow/lama unimportable; metadata_source_path inherits RAW EXIF."""
from __future__ import annotations

import importlib
import os
import sys
from pathlib import Path

import pytest
from PIL import Image

import synth_fixtures as sf
from photo_engine.bus import dispatch


def test_core_chain_survives_when_snow_and_lama_cannot_be_imported(tmp_path, monkeypatch):
    import photo_engine.bootstrap as bootstrap
    from photo_engine import runtime_ext

    real_import = importlib.import_module

    def blocked(name, package=None):
        if name in ("snow_engine", "lama_engine"):
            raise ImportError(f"blocked optional module: {name}")
        return real_import(name, package=package)

    monkeypatch.setattr(bootstrap.importlib, "import_module", blocked)
    monkeypatch.setattr(bootstrap, "_EXTERNAL", None)
    monkeypatch.setattr(bootstrap, "_P5_INSTALLED", False)
    for name in ("snow_engine", "lama_engine"):
        monkeypatch.delitem(sys.modules, name, raising=False)

    bootstrap.ensure_bootstrap()
    bootstrap.external_modules()
    assert runtime_ext.assert_external_ready()["ready"] is True
    assert "snow_engine" not in sys.modules and "lama_engine" not in sys.modules

    img = sf.portrait_img(tmp_path, "core_without_lama_snow.jpg")
    opened = dispatch("project.open", {"source_path": str(img), "project_id": "p_core_no_lama", "max_working_side": 800})
    assert opened["ok"], opened
    pid, tok = opened["data"]["project_id"], opened["state"]["state_token"]
    rt = dispatch("portrait.retouch", {"project_id": pid, "params": {}, "max_side": 800, "expected_state_token": tok})
    assert rt["ok"], rt
    tok = rt["state"]["state_token"]
    ca = dispatch("color.apply", {"project_id": pid, "preset_id": "porcelain_rosy", "max_side": 800, "expected_state_token": tok})
    assert ca["ok"], ca
    tok = ca["state"]["state_token"]
    out_dir = tmp_path / "output_no_lama_snow"
    ex = dispatch("export.image", {"project_id": pid, "out_dir": str(out_dir), "filename": "core.jpg", "expected_state_token": tok})
    assert ex["ok"], ex
    assert ex["data"]["exif_report"]["ok"] is True
    assert ex["data"]["full_resolution"] is True and ex["data"]["original_dimensions"] == [1100, 1000]
    assert ex["data"]["metadata_source_path"] == str(img.resolve())
    # The core chain must not have tried to import either optional engine.
    assert "snow_engine" not in sys.modules and "lama_engine" not in sys.modules


SMOKE_RAW = Path(os.environ.get("PHOTO_ENGINE_TEST_RAW_DIR", str(Path(__file__).resolve().parents[1] / "sample_raw")))


@pytest.mark.skipif(
    not (SMOKE_RAW / "DSC_7588.NEF").is_file(),
    reason="sample RAW donor not present (set PHOTO_ENGINE_TEST_RAW_DIR)",
)
def test_metadata_source_path_inherits_raw_exif_without_upscaling(tmp_path):
    raw = (SMOKE_RAW / "DSC_7588.NEF").resolve()
    clean = tmp_path / "clean_from_external_tool.png"
    Image.fromarray(sf.portrait_array()).save(clean)  # no EXIF / ICC
    opened = dispatch(
        "project.open",
        {"source_path": str(clean), "metadata_source_path": str(raw),
         "project_id": "p_meta_inherit", "max_working_side": 400},
    )
    assert opened["ok"], opened
    assert opened["data"]["original_dimensions"] == [1100, 1000]  # bitmap pixels, not RAW native
    assert opened["data"]["metadata_source_path"] == str(raw)
    ex = dispatch(
        "export.image",
        {"project_id": "p_meta_inherit", "out_dir": str(tmp_path / "out"), "filename": "inherited.jpg",
         "expected_state_token": opened["state"]["state_token"]},
    )
    assert ex["ok"], ex
    d = ex["data"]
    assert d["width"] == 1100 and d["height"] == 1000  # never upscaled to RAW 5600x3728
    assert d["original_dimensions"] == d["output_dimensions"] == [1100, 1000]
    assert d["full_resolution"] is True
    assert d["metadata_source_path"] == str(raw)
    assert d["metadata_source_unchanged"] is True and d["source_unchanged"] is True
    er = d["exif_report"]
    assert er["ok"] is True and er["metadata_source_path"] == str(raw)
    sample = {s["tag"]: s for s in er["exif_sample"]}
    assert sample["Make"]["output"] == "NIKON CORPORATION"
    assert sample["Model"]["output"] == "NIKON Z fc"
    assert sample["FNumber"]["match"] is True
    with Image.open(d["output_path"]) as im:
        assert im.size == (1100, 1000)
