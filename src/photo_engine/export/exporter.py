"""Single-image full-size export: preserve_metadata + independent read_metadata verification + provenance."""
from __future__ import annotations

import math
import os
from pathlib import Path
from typing import Any

import numpy as np
from PIL import Image

from .. import config
from ..errors import EngineError
from ..paths import repo_root, validate_output_dir, validate_source_image
from ..store import sha256_file


def _tag(key: str) -> str:
    return key.rsplit(":", 1)[-1]


def _find(meta: dict[str, Any], tag_name: str) -> tuple[Any, str | None]:
    want = tag_name.lower()
    for key, value in meta.items():
        if _tag(key).lower() == want:
            return value, key
    return None, None


def _same(a: Any, b: Any) -> bool:
    if isinstance(a, (int, float)) and isinstance(b, (int, float)) and not isinstance(a, bool) and not isinstance(b, bool):
        return math.isclose(float(a), float(b), rel_tol=1e-5, abs_tol=1e-6)
    return str(a).strip() == str(b).strip() if a is not None and b is not None else a == b


def _same_tag(tag: str, a: Any, b: Any) -> bool:
    """EXIF sample comparison; FNumber follows the EXIF one-decimal APEX rational rounding."""
    if tag == "FNumber":
        try:
            fa, fb = float(a), float(b)
        except (TypeError, ValueError):
            return False
        if not (math.isfinite(fa) and math.isfinite(fb)):
            return False
        return round(fa, 1) == round(fb, 1) and abs(fa - fb) <= 0.051
    return _same(a, b)


def retain_failed_verify(
    tmp: str | Path,
    out_dir: str | Path,
    target_name: str,
    exif_report: dict[str, Any],
    *,
    source_path: str | Path | None = None,
    metadata_source_path: str | Path | None = None,
    width: int | None = None,
    height: int | None = None,
) -> dict[str, str]:
    """Move a fully rendered candidate to ``_failed_verify`` instead of deleting it.

    A sidecar JSON stores the complete exif_report so a stricter installed ExifTool can
    be diagnosed without re-running the full-size render.  StageCache entry files are
    never touched here and remain reusable by the next attempt.
    """
    import json
    import uuid
    from datetime import datetime

    out_dir = Path(out_dir)
    target_name = Path(target_name)
    failed_dir = out_dir / "_failed_verify"
    failed_dir.mkdir(parents=True, exist_ok=True)
    stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
    token = uuid.uuid4().hex[:8]
    suffix = target_name.suffix or ".jpg"
    candidate = failed_dir / f"{target_name.stem}.failed-verify.{stamp}.{token}{suffix}"
    os.replace(tmp, candidate)
    report_path = failed_dir / f"{target_name.stem}.failed-verify.{stamp}.{token}.exif_report.json"
    payload = {
        "version": 1,
        "created_at": datetime.now().isoformat(timespec="seconds"),
        "source_path": str(source_path) if source_path is not None else None,
        "metadata_source_path": str(metadata_source_path) if metadata_source_path is not None else None,
        "intended_target": str(out_dir / target_name),
        "candidate_path": str(candidate),
        "width": width,
        "height": height,
        "exif_report": exif_report,
    }
    report_path.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
    return {"candidate_path": str(candidate), "exif_report_path": str(report_path)}


def verify_metadata_only(source: str | Path, output: str | Path, width: int, height: int) -> dict[str, Any]:
    """Read-only metadata audit (used by batch finalize resume): never rewrites the output file."""
    from .. import runtime_ext

    me = runtime_ext.ext().metadata_engine
    source = Path(source).resolve()
    output = Path(output).resolve()
    if not output.is_file():
        return {"ok": False, "reason": "output_missing", "mode": "verify_only"}
    entries = me.read_metadata(source, output)
    if not isinstance(entries, list) or len(entries) < 2:
        return {"ok": False, "reason": "read_metadata_failed", "mode": "verify_only"}
    source_meta, output_meta = entries[0], entries[1]

    orient = None
    for key, value in output_meta.items():
        if _tag(key).lower() == "orientation":
            try:
                orient = int(value)
            except (TypeError, ValueError):
                orient = None
            break
    orientation_ok = orient == 1

    try:
        with Image.open(output) as im:
            actual_w, actual_h = int(im.size[0]), int(im.size[1])
    except Exception:
        actual_w, actual_h = -1, -1
    dimensions_ok = (actual_w, actual_h) == (int(width), int(height))

    def _has_gps(meta: dict[str, Any]) -> bool:
        return any(("GPS" in key and "Latitude" in key and "Ref" not in key) for key in meta)

    source_has_gps, output_has_gps = _has_gps(source_meta), _has_gps(output_meta)
    gps_ok = (not source_has_gps) or output_has_gps

    src_icc = me._icc_fields(source_meta)
    out_icc = me._icc_fields(output_meta)
    if src_icc:
        icc_ok = bool(out_icc) and all(
            tag in out_icc and me._same_value(values, out_icc[tag], tag) for tag, values in src_icc.items()
        )
    else:
        icc_ok = True

    sample_ok = True
    for tag in ("Make", "Model", "DateTimeOriginal", "ExposureTime", "FNumber", "ISO"):
        src_val, src_key = _find(source_meta, tag)
        if src_key is None:
            continue
        out_val, _k = _find(output_meta, tag)
        if out_val is None or not _same_tag(tag, src_val, out_val):
            sample_ok = False

    ok = orientation_ok and dimensions_ok and gps_ok and icc_ok and sample_ok
    return {
        "ok": bool(ok),
        "mode": "verify_only",
        "metadata_source_path": str(source),
        "orientation_ok": bool(orientation_ok),
        "orientation_out": orient,
        "dimensions_ok": bool(dimensions_ok),
        "pixel_dimensions": [actual_w, actual_h],
        "gps_ok": bool(gps_ok),
        "icc_ok": bool(icc_ok),
        "exif_sample_ok": bool(sample_ok),
    }


def preserve_and_verify(source: str | Path, output: str | Path, width: int, height: int) -> dict[str, Any]:
    """Call read-only metadata_engine.preserve_metadata then independently re-read both files and verify."""
    from .. import runtime_ext

    me = runtime_ext.ext().metadata_engine
    source = Path(source).resolve()
    output = Path(output).resolve()
    pm = me.preserve_metadata(source, output, int(width), int(height))
    entries = me.read_metadata(source, output)
    if not isinstance(entries, list) or len(entries) < 2:
        raise EngineError("internal_error", "read_metadata 未返回两个文件条目，无法独立复核 EXIF")
    source_meta, output_meta = entries[0], entries[1]

    orientation_val, orientation_key = None, None
    for key, value in output_meta.items():
        if _tag(key).lower() == "orientation":
            orientation_val, orientation_key = value, key
            break
    try:
        orientation_out = int(orientation_val) if orientation_val is not None else None
    except (TypeError, ValueError):
        orientation_out = None
    orientation_ok = orientation_out == 1

    try:
        with Image.open(output) as im:
            actual_w, actual_h = int(im.size[0]), int(im.size[1])
    except Exception:
        actual_w, actual_h = -1, -1
    pixel_dimensions_ok = (actual_w, actual_h) == (int(width), int(height))

    exif_dims: dict[str, Any] = {}
    exif_dims_ok = True
    for tag in ("ImageWidth", "ImageHeight", "ExifImageWidth", "ExifImageHeight", "PixelXDimension", "PixelYDimension"):
        val, _k = _find(output_meta, tag)
        if val is None:
            continue
        exif_dims[tag] = val
        expected = int(width) if tag in ("ImageWidth", "ExifImageWidth", "PixelXDimension") else int(height)
        try:
            if int(val) != expected:
                exif_dims_ok = False
        except (TypeError, ValueError):
            exif_dims_ok = False
    size_ok = bool(pixel_dimensions_ok and exif_dims_ok)

    def _has_gps(meta: dict[str, Any]) -> bool:
        return any(("GPS" in key and "Latitude" in key and "Ref" not in key) for key in meta)

    source_has_gps = _has_gps(source_meta)
    output_has_gps = _has_gps(output_meta)
    gps_ok = (not source_has_gps) or output_has_gps

    def _has_icc(meta: dict[str, Any]) -> bool:
        return any(k.startswith("ICC_Profile:") or k == "ICC_Profile" for k in meta)

    source_has_icc = _has_icc(source_meta)
    output_has_icc = _has_icc(output_meta)
    icc_ok = (not source_has_icc) or (output_has_icc and bool(pm.get("icc_preserved", True)))

    sample_tags = ("Make", "Model", "DateTimeOriginal", "ExposureTime", "FNumber", "ISO")
    exif_sample: list[dict[str, Any]] = []
    exif_sample_ok = True
    for tag in sample_tags:
        src_val, src_key = _find(source_meta, tag)
        if src_key is None:
            continue  # source doesn't have this field -> never require or fabricate it
        out_val, _out_key = _find(output_meta, tag)
        match = out_val is not None and _same_tag(tag, src_val, out_val)
        exif_sample.append({"tag": tag, "source": src_val, "output": out_val, "match": bool(match)})
        if not match:
            exif_sample_ok = False

    missing_summary = {
        "exif": pm.get("missing_exif_fields", pm.get("missing_exif", [])),
        "maker": pm.get("missing_makernote_fields", pm.get("missing_maker", [])),
        "auxiliary": pm.get("missing_auxiliary_fields", pm.get("missing_auxiliary", [])),
        "required": pm.get("missing_required_fields", pm.get("missing_required", [])),
    }
    failed_checks = list(pm.get("failed_checks") or [])
    if not orientation_ok:
        failed_checks.append("orientation_out_not_1")
    if not size_ok:
        failed_checks.append("dimensions_mismatch")
    if not gps_ok:
        failed_checks.append("gps_missing_in_output")
    if not icc_ok:
        failed_checks.append("icc_missing_or_changed")
    if not exif_sample_ok:
        failed_checks.append("exif_sample_mismatch")

    ok = bool(pm.get("ok")) and orientation_ok and size_ok and gps_ok and icc_ok and exif_sample_ok
    return {
        "ok": ok,
        "metadata_source_path": str(source),
        "preserve_engine_ok": bool(pm.get("ok")),
        "orientation_ok": bool(orientation_ok),
        "orientation_out": orientation_out,
        "dimensions_ok": bool(size_ok),
        "pixel_dimensions_ok": bool(pixel_dimensions_ok),
        "exif_dims_ok": bool(exif_dims_ok),
        "exif_dims_seen": exif_dims,
        "pixel_dimensions": [actual_w, actual_h],
        "expected_dimensions": [int(width), int(height)],
        "gps_ok": bool(gps_ok),
        "source_has_gps": bool(source_has_gps),
        "output_has_gps": bool(output_has_gps),
        "icc_ok": bool(icc_ok),
        "source_has_icc": bool(source_has_icc),
        "output_has_icc": bool(output_has_icc),
        "exif_sample_ok": bool(exif_sample_ok),
        "exif_sample": exif_sample,
        "exiftool_version": me.exiftool_version(),
        "missing_summary": missing_summary,
        "failed_checks": failed_checks,
        "raw_container_note": "RAW 专有容器字段部分无法写入 JPEG 属正常差异；判定依据为 preserve_metadata.ok、Orientation=1、尺寸、ICC/GPS 保留与关键 EXIF 抽样复核",
        "preserve_report_summary": {
            "backend": pm.get("backend"),
            "source_exif_field_count": pm.get("source_exif_field_count"),
            "matched_exif_field_count": pm.get("matched_exif_field_count"),
            "missing_icc_fields": pm.get("missing_icc_fields"),
            "source_icc": pm.get("source_icc"),
            "output_icc": pm.get("output_icc"),
        },
    }


def _safe_filename(name: str, fmt: str) -> str:
    fmt_ext = ".jpg" if fmt == "jpg" else ".tiff"
    if not name or name in {".", ".."} or "/" in name or "\\" in name or ":" in name:
        raise EngineError("validation_error", f"filename 只能是安全的文件名（不含路径分隔符/盘符）：{name!r}", details={"filename": name})
    suffix = Path(name).suffix.lower()
    if suffix == "":
        return name + fmt_ext
    allowed = {".jpg", ".jpeg"} if fmt == "jpg" else {".tif", ".tiff"}
    if suffix not in allowed:
        raise EngineError("validation_error", f"filename 后缀与 output_format={fmt} 不匹配：{name}", details={"filename": name, "output_format": fmt})
    return name


def export_project_image(project, req: dict[str, Any]) -> dict[str, Any]:
    """Full working-resolution render + atomic write + preserve_and_verify. Does NOT save project state."""
    from ..pipeline.decode import OUTPUT_SIZE_POLICY, prepare_export_working
    from ..pipeline.render import render_project
    from .. import runtime_ext

    ext = runtime_ext.ensure_ready()
    ce = ext.color_engine
    cfg = config.load_config()
    raw_out = str(req["out_dir"])
    out_dir = Path(raw_out).expanduser()
    if not out_dir.is_absolute():
        out_dir = repo_root() / out_dir
    meta_arg = req.get("metadata_source_path")
    meta_source = validate_source_image(meta_arg, cfg) if meta_arg else None
    if meta_source is None:
        meta_source = validate_source_image(project.state.get("metadata_source_path") or project.source_path, cfg)
    meta_sha_before = sha256_file(meta_source)
    out_dir = validate_output_dir(out_dir, cfg, [project.source_path, meta_source], mode="output_dir")
    fmt = str(req.get("output_format") or "jpg")
    ext_suffix = ".jpg" if fmt == "jpg" else ".tiff"
    name = _safe_filename(str(req["filename"]), fmt) if req.get("filename") else (project.source_path.stem + ext_suffix)
    out_dir.mkdir(parents=True, exist_ok=True)
    target = (out_dir / name).resolve()

    src_resolved = Path(project.source_path).resolve()
    for protected_input in (src_resolved, meta_source):
        if os.path.normcase(str(target)) == os.path.normcase(str(protected_input)):
            raise EngineError(
                "protected_path",
                "导出目标不能等于输入源文件或元数据供体本身（绝不覆盖原片）",
                details={"target": str(target), "input": str(protected_input)},
            )
    if target.exists():
        if target.is_dir():
            raise EngineError("validation_error", f"导出目标是目录：{target}", details={"target": str(target)})
        if not req.get("overwrite"):
            raise EngineError(
                "validation_error",
                f"目标文件已存在：{target}；如确认覆盖请传 overwrite=true",
                details={"target": str(target), "overwrite": False},
            )

    export_max_side = req.get("export_max_side")
    export_working = prepare_export_working(project.source_path, project.project_dir, export_max_side)
    rendered = render_project(
        project,
        max_side=None,
        working_png_override=export_working["working_path"],
        include_snow=True,
        enforce_color_gate=False,
        write_previews=False,
    )
    final = rendered["final_rgb"]
    height, width = int(final.shape[0]), int(final.shape[1])
    expected_dims = export_working.get("output_dimensions") or [width, height]
    if [width, height] != [int(expected_dims[0]), int(expected_dims[1])]:
        raise EngineError(
            "internal_error",
            f"导出渲染尺寸 {[width, height]} 与导出工作图尺寸 {expected_dims} 不一致",
            details={"expected_dimensions": expected_dims, "actual_dimensions": [width, height]},
        )
    original_dims = export_working.get("original_dimensions") or [width, height]
    full_resolution = [int(original_dims[0]), int(original_dims[1])] == [width, height]

    tmp: Path | None = out_dir / f".{Path(name).stem}.writing.{os.getpid()}{ext_suffix}"
    try:
        ce.save_rgb(tmp, np.clip(final, 0, 1).astype(np.float32), None, quality=95)
        report = preserve_and_verify(meta_source, tmp, width, height)
        if not report["ok"]:
            kept = retain_failed_verify(
                tmp, out_dir, name, report, source_path=project.source_path, width=width, height=height
            )
            tmp = None
            raise EngineError(
                "internal_error",
                f"导出 EXIF/ICC/GPS 核验未通过：{report.get('failed_checks')}；候选成片已保留：{kept['candidate_path']}",
                details={"exif_report": report, **kept},
            )
        os.replace(tmp, target)
        tmp = None
    finally:
        if tmp is not None:
            try:
                tmp.unlink(missing_ok=True)
            except OSError:
                pass

    out_sha = sha256_file(target)
    try:
        with Image.open(target) as im:
            final_size = [int(im.size[0]), int(im.size[1])]
    except Exception:
        final_size = [0, 0]
    try:
        readback, _meta = ce.read_rgb(target, max_side=None)
        mean_abs = float(np.mean(np.abs(readback.astype(np.float32) - final.astype(np.float32))) * 255.0)
    except Exception:
        readback, mean_abs = None, None
    source_unchanged = source_sha256(project) == project.source_sha256
    metadata_source_unchanged = sha256_file(meta_source) == meta_sha_before
    pixel_u8 = np.round(np.clip(final, 0, 1) * 255).astype(np.uint8)
    import hashlib

    pixel_sha = hashlib.sha256(pixel_u8.tobytes()).hexdigest()

    data = {
        "project_id": project.project_id,
        "output_path": str(target),
        "output_format": fmt,
        "width": width,
        "height": height,
        "original_dimensions": [int(original_dims[0]), int(original_dims[1])],
        "output_dimensions": [width, height],
        "full_resolution": bool(full_resolution),
        "export_max_side": export_max_side,
        "output_size_policy": OUTPUT_SIZE_POLICY,
        "file_sha256": out_sha,
        "source_sha256": project.source_sha256,
        "source_unchanged": bool(source_unchanged),
        "metadata_source_path": str(meta_source),
        "metadata_source_sha256": meta_sha_before,
        "metadata_source_unchanged": bool(metadata_source_unchanged),
        "exif_report": report,
        "pixel_checksum_sha256": pixel_sha,
        "readback_mean_abs_diff_0_255": round(mean_abs, 5) if mean_abs is not None else None,
        "final_pixel_dimensions": final_size,
        "readback_dimensions": [int(readback.shape[1]), int(readback.shape[0])] if readback is not None else None,
        "output_size_bytes": target.stat().st_size,
        "rendered_metrics_summary": {
            "pipeline": rendered.get("metrics", {}).get("pipeline"),
            "snow_report": rendered.get("metrics", {}).get("snow_report"),
        },
    }
    return {
        "data": data,
        "artifacts": {"output": str(target), "preview": rendered.get("artifacts", {}).get("preview")},
        "metrics": rendered.get("metrics", {}),
        "warnings": rendered.get("warnings", []),
    }


def source_sha256(project) -> str:
    return sha256_file(project.source_path)
