"""Deterministic synthetic / public-domain test fixtures.

ONLY sources: skimage.data.astronaut() (bundled with scikit-image, offline) and numpy-generated geometry.
NEVER reads the user's protected photo directories or online jobs.
"""
from __future__ import annotations

from pathlib import Path
from typing import Any

import cv2
import numpy as np
from PIL import Image

PORTRAIT_W, PORTRAIT_H = 1100, 1000
PASSERBY_BOX_PX = (880, 600, 1000, 820)  # 120 x 220 pure red rectangle on the right blank area
PASSERBY_BOX_ALPHA_PX = (872, 592, 1008, 828)  # slightly larger red block for robust center assertions


def astronaut_rgb() -> np.ndarray:
    from skimage import data as skdata

    return np.asarray(skdata.astronaut(), dtype=np.uint8)


def _place_portrait_base(with_passerby: bool = False) -> np.ndarray:
    """1100x1000 canvas: 760x760 upscaled astronaut on a soft gradient background (+ optional red block)."""
    canvas = np.zeros((PORTRAIT_H, PORTRAIT_W, 3), dtype=np.uint8)
    # warm-neutral studio-like gradient background
    ys = np.linspace(0, 1, PORTRAIT_H, dtype=np.float32)[:, None]
    xs = np.linspace(0, 1, PORTRAIT_W, dtype=np.float32)[None, :]
    base = np.stack(
        [
            206 + 22 * xs - 20 * ys,
            198 + 16 * xs - 14 * ys,
            186 + 14 * xs - 10 * ys,
        ],
        axis=-1,
    )
    canvas[:] = np.clip(base, 0, 255).astype(np.uint8)
    astro = astronaut_rgb()
    astro_big = cv2.resize(astro, (760, 760), interpolation=cv2.INTER_AREA)
    x0, y0 = 28, 120
    canvas[y0 : y0 + 760, x0 : x0 + 760] = astro_big
    if with_passerby:
        bx0, by0, bx1, by1 = PASSERBY_BOX_PX
        canvas[by0:by1, bx0:bx1] = np.array([255, 0, 0], dtype=np.uint8)
    return canvas


def portrait_array(with_passerby: bool = False) -> np.ndarray:
    return _place_portrait_base(with_passerby=with_passerby)


def passerby_boxes_norm() -> list[list[float]]:
    x0, y0, x1, y1 = PASSERBY_BOX_PX
    return [[x0 / PORTRAIT_W, y0 / PORTRAIT_H, x1 / PORTRAIT_W, y1 / PORTRAIT_H]]


def _srgb_icc_bytes() -> bytes | None:
    try:
        from PIL import ImageCms

        profile = ImageCms.ImageCmsProfile(ImageCms.createProfile("sRGB"))
        return profile.tobytes()
    except Exception:
        return None


def _save_jpg_with_icc(arr: np.ndarray, path: Path, quality: int = 95) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    kwargs: dict[str, Any] = {"quality": quality, "subsampling": 0}
    icc = _srgb_icc_bytes()
    if icc:
        kwargs["icc_profile"] = icc
    Image.fromarray(arr).save(path, **kwargs)


def _exiftool():
    from photo_engine import runtime_ext

    return runtime_ext.ext().metadata_engine


def portrait_img(tmp_path: Path, name: str = "portrait.jpg") -> Path:
    """900x1100-ish human portrait fixture with EXIF Orientation=1, Make/Model/DateTimeOriginal and sRGB ICC."""
    path = Path(tmp_path) / name
    _save_jpg_with_icc(portrait_array(), path)
    _exiftool().run_exiftool(
        [
            "-EXIF:Make#=TestCamMake",
            "-EXIF:Model#=UnitTestCam X1",
            "-EXIF:DateTimeOriginal#=2026:01:02 03:04:05",
            "-EXIF:Orientation#=1",
            "-overwrite_original",
            str(path),
        ]
    )
    return path


def portrait_with_passerby(tmp_path: Path, name: str = "portrait_passerby.jpg") -> Path:
    """Portrait with a 120x220 pure-red 'passerby' block at PASSERBY_BOX_PX (see passerby_boxes_norm())."""
    path = Path(tmp_path) / name
    _save_jpg_with_icc(portrait_array(with_passerby=True), path)
    _exiftool().run_exiftool(
        [
            "-EXIF:Make#=TestCamMake",
            "-EXIF:Model#=UnitTestCam X1",
            "-EXIF:DateTimeOriginal#=2026:01:02 03:04:05",
            "-EXIF:Orientation#=1",
            "-overwrite_original",
            str(path),
        ]
    )
    return path


def plain_scene_img(tmp_path: Path, scene_kind: str = "warm_interior") -> Path:
    """No-person scene: warm interior gradient or cold outdoor sky/grass synthetic landscape."""
    w, h = 900, 600
    xs = np.linspace(0, 1, w, dtype=np.float32)[None, :]
    ys = np.linspace(0, 1, h, dtype=np.float32)[:, None]
    if scene_kind == "warm_interior":
        img = np.stack([210 - 60 * ys + 0 * xs, 150 - 50 * ys + 20 * xs, 95 - 30 * ys + 10 * xs], axis=-1)
        img += 6 * np.sin(xs * 14)[..., None]  # subtle wall pattern
    else:
        sky = np.stack([110 + 60 * (1 - ys) + 0 * xs, 170 + 40 * (1 - ys) + 0 * xs, 235 - 10 * ys + 0 * xs], axis=-1)
        ground_mask = (ys > 0.62).astype(np.float32)[..., None]
        ground = np.stack([70 + 30 * xs + 0 * ys, 150 - 30 * ys + 0 * xs, 70 + 10 * xs + 0 * ys], axis=-1)
        img = sky * (1 - ground_mask) + ground * ground_mask
    arr = np.clip(img, 0, 255).astype(np.uint8)
    path = Path(tmp_path) / f"scene_{scene_kind}.jpg"
    Image.fromarray(arr).save(path, quality=94)
    return path


def _write_exif(jpg_path: Path, *, orientation: int, gps: bool, with_icc_note: bool = False) -> None:
    args = [
        "-EXIF:Make#=TestCamMake",
        "-EXIF:Model#=UnitTestCam X1",
        "-EXIF:DateTimeOriginal#=2026:01:02 03:04:05",
        "-EXIF:ExposureTime#=1/125",
        "-EXIF:FNumber#=2.8",
        "-EXIF:ISO#=200",
        f"-EXIF:Orientation#={int(orientation)}",
    ]
    if gps:
        args += [
            "-GPS:GPSLatitudeRef=N",
            "-GPS:GPSLatitude#=23.0215",
            "-GPS:GPSLongitudeRef=E",
            "-GPS:GPSLongitude#=113.1214",
        ]
    args += ["-overwrite_original", str(jpg_path)]
    _exiftool().run_exiftool(args)


def make_exif_source(tmp_path: Path, with_icc: bool = False, gps: bool = True) -> Path:
    """Per task book §7.2: 640x480 gradient at '测试 目录/原片 样张A.jpg' with Orientation=6 + GPS + EXIF."""
    root = Path(tmp_path) / "测试 目录"
    root.mkdir(parents=True, exist_ok=True)
    arr = np.zeros((480, 640, 3), dtype=np.uint8)
    xs = np.linspace(0, 200, 640, dtype=np.float32)
    ys = np.linspace(0, 200, 480, dtype=np.float32)[:, None]
    arr[..., 0] = np.clip(120 + xs[None, :] * 0.6, 0, 255)
    arr[..., 1] = np.clip(80 + ys, 0, 255)
    arr[..., 2] = np.clip(200 - xs[None, :] * 0.4, 0, 255)
    jpg = root / ("原片 带ICC.jpg" if with_icc else ("原片 样张A.jpg" if gps else "原片 无GPS.jpg"))
    kwargs: dict[str, Any] = {"quality": 95, "subsampling": 0}
    if with_icc:
        icc = _srgb_icc_bytes()
        if icc:
            kwargs["icc_profile"] = icc
    Image.fromarray(arr).save(jpg, **kwargs)
    _write_exif(jpg, orientation=6, gps=gps)
    return jpg


def exif_rich_portrait(tmp_path: Path) -> Path:
    """Upright-after-decode portrait: pixels pre-rotated for EXIF Orientation=6 + GPS + Make/Model + sRGB ICC."""
    root = Path(tmp_path) / "exif人像 目录"
    root.mkdir(parents=True, exist_ok=True)
    upright = portrait_array(with_passerby=False)
    saved = np.ascontiguousarray(np.rot90(upright, k=1))  # decoded upright by orientation 6 (rot90 k=3)
    jpg = root / "原片 人像EXIF.jpg"
    _save_jpg_with_icc(saved, jpg, quality=95)
    _write_exif(jpg, orientation=6, gps=True)
    return jpg
