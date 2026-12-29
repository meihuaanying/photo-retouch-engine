"""Working-image decode: EXIF orientation normalized float RGB -> lossless 8-bit working.png."""
from __future__ import annotations

import json
import tempfile
from pathlib import Path
from typing import Any

import numpy as np
from PIL import Image

from ..errors import EngineError
from ..paths import RAW_EXTENSIONS
from ..store import atomic_write_json, sha256_file
from .cache import read_png_rgb, write_png_atomic
from .raw_decode import decode_raw_to_tiff

EXPORT_WORKING_VERSION = "upright-original-v2"
OUTPUT_SIZE_POLICY = "upright_original"


def is_raw(path: str | Path) -> bool:
    return Path(path).suffix.lower() in RAW_EXTENSIONS


def _original_dimensions(source: Path) -> list[int] | None:
    try:
        with Image.open(source) as im:
            return [int(im.size[0]), int(im.size[1])]
    except Exception:
        return None


def upright_dimensions(source: str | Path) -> list[int] | None:
    """Width/height of a non-RAW image *after* EXIF orientation has been applied.

    RAW files are explicitly unsupported here: PIL reads IFD0's embedded thumbnail size
    (e.g. 160x120 for a Nikon NEF) instead of the developed pixel array.  For RAW the
    authoritative dimensions come from the full darktable-cli decode (see below).
    """
    if is_raw(source):
        return None
    stored = _original_dimensions(Path(source))
    if stored is None:
        return None
    try:
        with Image.open(source) as im:
            try:
                orientation = int(im.getexif().get(0x0112, 1) or 1)
            except Exception:
                orientation = 1
    except Exception:
        return stored
    if orientation in (5, 6, 7, 8):
        return [stored[1], stored[0]]
    return stored


def decode_to_working_png(source: str | Path, working_png: str | Path, max_working_side: int | None) -> dict[str, Any]:
    """Decode source (non-RAW via color_engine.read_rgb; RAW via darktable-cli) into working.png.

    ``max_working_side=None`` means no long-side cap: RAW is decoded at its native
    developed pixel array (darktable-cli without --width/--height), never an implicit 6000.
    For RAW the caller receives the authoritative EXIF-upright native dimensions measured
    from the full TIFF before any requested working-size downscale.
    """
    from .. import runtime_ext

    source = Path(source).resolve()
    working_png = Path(working_png)
    working_png.parent.mkdir(parents=True, exist_ok=True)
    ext = runtime_ext.ext()
    ce = ext.color_engine
    max_side = int(max_working_side) if max_working_side else None
    original = None
    stored = None
    backend = "pillow_rgb"
    if is_raw(source):
        tif_path = working_png.parent / "working_source.tif"
        try:
            # Always decode the native full array so original_dimensions is the true
            # darktable-developed upright size (NEF 5600x3728 / rotated 3728x5600;
            # Canon R7 developed array 6984x4660 / rotated 4660x6984), then optionally
            # downscale only the working copy via color_engine.read_rgb(max_side=...).
            decode_raw_to_tiff(source, tif_path, None)
            with Image.open(tif_path) as tif_im:
                original = [int(tif_im.size[0]), int(tif_im.size[1])]
            arr, _meta = ce.read_rgb(tif_path, max_side=None)
            if max_side is not None and max(arr.shape[:2]) > max_side:
                import cv2

                scale = float(max_side) / float(max(arr.shape[:2]))
                arr = cv2.resize(arr, None, fx=scale, fy=scale, interpolation=cv2.INTER_AREA)
        except Exception as exc:
            raise EngineError(
                "validation_error",
                f"RAW 解码失败：{source.name}: {exc}",
                details={"source_path": str(source), "error_type": type(exc).__name__},
            ) from exc
        backend = "darktable_raw_native"
    else:
        stored = _original_dimensions(source)
        original = upright_dimensions(source) or stored
        try:
            arr, _meta = ce.read_rgb(source, max_side=max_side)
        except Exception as exc:
            raise EngineError("validation_error", f"图片解码失败：{source.name}: {exc}", details={"source_path": str(source)}) from exc
    h, w = arr.shape[:2]
    write_png_atomic(working_png, arr)
    return {
        "working_cache_path": working_png.name if working_png.parent.name != "cache" else f"cache/{working_png.name}",
        "working_dimensions": [int(w), int(h)],
        "original_dimensions": original,
        "stored_dimensions": stored,
        "upright_dimensions": original,
        "decode_backend": backend,
        "decoded_shape": [int(h), int(w), 3],
    }


def prepare_working_image(source: str | Path, project_dir: str | Path, max_working_side: int) -> dict[str, Any]:
    working_png = Path(project_dir) / "cache" / "working.png"
    result = decode_to_working_png(source, working_png, max_working_side)
    result["working_cache_path"] = "cache/working.png"
    return result


def export_working_paths(project_dir: str | Path, export_max_side: int | None = None) -> tuple[Path, Path]:
    tag = "full" if export_max_side is None else str(int(export_max_side))
    base = Path(project_dir) / "cache" / "export"
    return base / f"working_{tag}.png", base / f"working_{tag}.json"


def prepare_export_working(source: str | Path, project_dir: str | Path, export_max_side: int | None = None) -> dict[str, Any]:
    """Decode one export-resolution working PNG (EXIF-upright).

    ``export_max_side=None`` decodes at the source's upright original pixel size
    (never a downscaled preview proxy); an explicit value caps the long side.
    Cached under ``<project_dir>/cache/export`` and keyed by source sha + cap.
    """
    source = Path(source).resolve()
    cap = int(export_max_side) if export_max_side is not None else None
    png_path, meta_path = export_working_paths(project_dir, cap)
    source_sha = sha256_file(source)
    if meta_path.is_file() and png_path.is_file():
        try:
            meta = json.loads(meta_path.read_text(encoding="utf-8"))
        except Exception:
            meta = None
        if (
            isinstance(meta, dict)
            and meta.get("version") == EXPORT_WORKING_VERSION
            and meta.get("source_sha256") == source_sha
            and meta.get("export_max_side") == cap
            and meta.get("working_sha256") == sha256_file(png_path)
        ):
            return meta
    raw_source = is_raw(source)
    # Never call the PIL-thumbnail probe on RAW; the decoded TIFF is authoritative.
    upright = None if raw_source else upright_dimensions(source)
    decode_cap = cap  # None => native full decode (no 6000 / 30000 hard cap)
    png_path.parent.mkdir(parents=True, exist_ok=True)
    info = decode_to_working_png(source, png_path, decode_cap)
    dims = [int(info["working_dimensions"][0]), int(info["working_dimensions"][1])]
    if upright is not None and (dims[0] > upright[0] or dims[1] > upright[1]):
        raise EngineError(
            "internal_error",
            f"导出解码尺寸 {dims} 超过原图转正尺寸 {upright}，拒绝放大",
            details={"source_path": str(source), "upright_dimensions": upright, "decoded_dimensions": dims},
        )
    original_dims = info.get("original_dimensions") or upright or dims
    result = {
        "version": EXPORT_WORKING_VERSION,
        "source_sha256": source_sha,
        "export_max_side": cap,
        "decode_cap": decode_cap,
        "decode_backend": info.get("decode_backend"),
        "output_dimensions": dims,
        "original_dimensions": [int(original_dims[0]), int(original_dims[1])],
        "working_path": str(png_path),
        "working_png_name": png_path.name,
        "working_sha256": sha256_file(png_path),
    }
    atomic_write_json(meta_path, result)
    return result


def probe_original_dimensions(source: str | Path) -> list[int] | None:
    """Read-only source-dimension probe used to backfill legacy projects.

    Non-RAW -> PIL/EXIF-upright dimensions.  RAW -> a full darktable-cli decode into a
    temporary TIFF (header size only; no external wrapper).  Never writes the source.
    """
    source = Path(source)
    if not is_raw(source):
        return upright_dimensions(source)
    with tempfile.TemporaryDirectory(prefix="photo_engine_dim_probe_") as td:
        tif = Path(td) / "probe_full.tif"
        decode_raw_to_tiff(source, tif, None)
        with Image.open(tif) as im:
            return [int(im.size[0]), int(im.size[1])]


def load_working_rgb(project) -> np.ndarray:  # project: photo_engine.project.Project
    path = project.working_cache_path
    if path is None or not Path(path).is_file():
        raise EngineError(
            "internal_error",
            "项目缺少工作图缓存（working.png）；请重新 project.open 同一 source 或检查项目目录",
            details={"project_id": project.project_id, "working_cache_path": str(path) if path else None},
        )
    return read_png_rgb(path)


def prepare_standalone_working(source: str | Path, work_dir: str | Path, max_working_side: int) -> tuple[Path, dict[str, Any]]:
    """Used by batch processing: decode into <work_dir>/working.png and return its path + metadata."""
    working_png = Path(work_dir) / "working.png"
    meta = decode_to_working_png(source, working_png, max_working_side)
    return working_png, meta
