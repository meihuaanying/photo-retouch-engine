"""P0 RAW decode regressions: darktable 5.8 argv order, true native dims, no 6000/thumbnail caps."""
from __future__ import annotations

import os
from pathlib import Path

import pytest
from PIL import Image

from photo_engine.pipeline.decode import (
    decode_to_working_png,
    prepare_export_working,
    upright_dimensions,
)
from photo_engine.pipeline.raw_decode import build_darktable_command, darktable_cli_path

SMOKE = Path(os.environ.get("PHOTO_ENGINE_TEST_RAW_DIR", str(Path(__file__).resolve().parents[1] / "sample_raw")))


def test_darktable_argv_puts_export_width_before_core():
    cmd = build_darktable_command("darktable-cli.exe", "in.NEF", "out.tif", 800)
    assert cmd[:3] == ["darktable-cli.exe", "in.NEF", "out.tif"]
    assert cmd[cmd.index("--width") + 1] == "800"
    assert cmd[cmd.index("--height") + 1] == "800"
    # CLI options must be parsed before --core; core options after.
    assert cmd.index("--width") < cmd.index("--height") < cmd.index("--core")
    assert cmd.index("--core") < cmd.index("--disable-opencl") < cmd.index("--conf")
    assert cmd[-1] == "plugins/imageio/format/jpeg/quality=94"
    assert cmd.count("--core") == 1

    full = build_darktable_command("darktable-cli.exe", "in.NEF", "out.tif", None)
    assert "--width" not in full and "--height" not in full
    assert "--core" in full


def test_default_darktable_path_comes_from_config_not_shim(monkeypatch):
    monkeypatch.delenv("PHOTO_DARKTABLE", raising=False)
    monkeypatch.delenv("DARKTABLE_CLI", raising=False)
    p = darktable_cli_path()
    assert Path(p).is_file()
    assert "darktable" in str(p).lower()


@pytest.mark.skipif(not (SMOKE / "DSC_7745.NEF").is_file(), reason="sample RAW not present (set PHOTO_ENGINE_TEST_RAW_DIR)")
def test_nef_orientation6_native_dimensions_not_thumbnail(tmp_path):
    raw = SMOKE / "DSC_7745.NEF"
    assert upright_dimensions(raw) is None  # never PIL IFD0 160x120 thumbnail for RAW
    out = tmp_path / "nef_work_800.png"
    info = decode_to_working_png(raw, out, 800)
    assert info["original_dimensions"] == [3728, 5600]
    assert info["working_dimensions"] == [533, 800]
    assert info["decode_backend"] == "darktable_raw_native"
    with Image.open(out) as im:
        assert im.size == (533, 800)


@pytest.mark.skipif(not (SMOKE / "IMG_7873.CR3").is_file(), reason="sample RAW not present (set PHOTO_ENGINE_TEST_RAW_DIR)")
def test_canon_native_developed_array_not_capped_to_6000(tmp_path):
    raw = SMOKE / "IMG_7873.CR3"
    # This is the path that previously compared 5600 against the 160x120 PIL thumbnail and refused.
    meta = prepare_export_working(raw, tmp_path / "project")
    # Darktable 5.8 developed pixel array is 6984x4660 (EXIF viewport 6960 is not the array).
    assert meta["output_dimensions"] == [6984, 4660]
    assert meta["original_dimensions"] == [6984, 4660]
    assert meta["export_max_side"] is None
    assert meta["version"] == "upright-original-v2"
    with Image.open(meta["working_path"]) as im:
        assert im.size == (6984, 4660)
