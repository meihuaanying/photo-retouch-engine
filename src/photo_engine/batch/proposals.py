"""batch.propose: 2-4 real rendered schemes, hard quality/distinctness gates, staging + atomic swap."""
from __future__ import annotations

import copy
import json
import secrets
import shutil
import uuid
from pathlib import Path
from typing import Any

import numpy as np

from .. import config, runtime_ext
from ..errors import EngineError
from ..presets import get_preset, resolve_preset_planned_grade
from ..schemas import (
    SCHEME_ID_RE,
    assemble_planned_grade,
    normalize_retouch_overrides,
    validate_contour_preset,
    validate_snow_config,
)
from ..store import atomic_write_json, canonical_sha256, iso_now, sha256_file
from . import guard as G
from . import panels
from ..pipeline.cache import StageCache, read_png_rgb
from ..pipeline.decode import decode_to_working_png
from ..pipeline.render import _resize_quantized, write_face_detail

SCHEME_KEYS = {"id", "name", "grade", "regions", "retouch", "contour_preset", "snow", "preset_id", "description"}


def snow_line(report: dict[str, Any]) -> str:
    if report.get("enabled") is True and report.get("skipped") is not True:
        return "雪花: 本张已添加 (效果示意)"
    reason = report.get("reason") or "unknown"
    return f"雪花: 跳过 ({reason})"


def normalize_scheme(item: Any, index: int = 0) -> dict[str, Any]:
    if not isinstance(item, dict):
        raise EngineError("validation_error", f"schemes[{index}] 必须是对象")
    unknown = sorted(set(item) - SCHEME_KEYS)
    if unknown:
        raise EngineError(
            "unknown_param",
            f"schemes[{index}] 出现未声明的键：{unknown}",
            details={"unknown_keys": unknown, "allowed_keys": sorted(SCHEME_KEYS)},
        )
    sid = item.get("id")
    if not isinstance(sid, str) or not SCHEME_ID_RE.match(sid):
        raise EngineError("validation_error", f"schemes[{index}].id 非法（需 ^[A-Za-z0-9_-]{{1,64}}$）：{sid!r}", details={"index": index})
    name = str(item.get("name") or sid)
    preset_id = item.get("preset_id")
    if preset_id is not None:
        get_preset(str(preset_id))  # raises validation_error with available_presets
    base = resolve_preset_planned_grade(str(preset_id)) if preset_id is not None else {}
    grade = item.get("grade") or {}
    regions = item.get("regions") or {}
    if not isinstance(grade, dict) or not isinstance(regions, dict):
        raise EngineError("validation_error", f"schemes[{index}].grade / regions 必须是对象")
    planned, _clamped, _warn = assemble_planned_grade(base, {"grade": grade, "regions": regions})
    retouch = normalize_retouch_overrides(item.get("retouch") or {})
    contour_preset = validate_contour_preset(item.get("contour_preset"))
    snow_input = dict(config.snow_defaults())
    if item.get("snow"):
        if not isinstance(item["snow"], dict):
            raise EngineError("validation_error", f"schemes[{index}].snow 必须是对象")
        snow_input.update(copy.deepcopy(item["snow"]))
    snow_cfg = validate_snow_config(snow_input)
    return {
        "id": sid,
        "name": name,
        "preset_id": str(preset_id) if preset_id is not None else None,
        "grade": planned,
        "retouch": retouch,
        "contour_preset": contour_preset,
        "snow": snow_cfg,
    }


def stored_scheme(scheme: dict[str, Any]) -> dict[str, Any]:
    return {k: scheme[k] for k in ("id", "name", "preset_id", "grade", "retouch", "contour_preset", "snow")}


def ensure_working(image: dict[str, Any], cache_dir: Path, max_working_side: int) -> tuple[Path, np.ndarray, str]:
    wp = Path(cache_dir) / f"working_{image['id']}.png"
    if not wp.is_file():
        decode_to_working_png(image["source"], wp, max_working_side)
    return wp, read_png_rgb(wp), sha256_file(wp)


def render_scheme_for_image(
    working_rgb: np.ndarray,
    working_sha: str,
    scheme: dict[str, Any],
    *,
    scene: str,
    source_sha: str,
    stage_cache: StageCache,
    max_side: int | None,
    include_snow: bool = True,
) -> dict[str, Any]:
    """Full batch-quality render: retouch gate + colour gate + grade-change gate + scene-gated snow."""
    from ..pipeline.grade import run_color_stage
    from ..pipeline.retouch import run_retouch_stage
    from ..pipeline.snow import detect_face_boxes, run_snow_stage, scale_boxes, scene_gate_reason

    retouched, _rsha, retouch_summary = run_retouch_stage(
        working_rgb, scheme["retouch"], scheme["contour_preset"], 1.0, stage_cache, working_sha
    )
    work_h, work_w = retouched.shape[:2]
    if max_side is None:
        target_w, target_h, scale = work_w, work_h, 1.0
    else:
        scale = min(1.0, float(max_side) / float(max(work_w, work_h)))
        target_w, target_h = max(1, int(round(work_w * scale))), max(1, int(round(work_h * scale)))
    base_small = _resize_quantized(retouched, target_w, target_h)
    before_small = _resize_quantized(working_rgb, target_w, target_h)
    graded, color_metrics = run_color_stage(
        base_small, scheme["grade"], 1.0, enforce_gate=True, allow_override=False, enforce_grade_change=True
    )
    boxes = scale_boxes(retouch_summary.get("face_boxes") or [], scale, target_w, target_h)
    if include_snow and scene_gate_reason(scene) is None and scheme["snow"].get("enabled") is not False and not boxes:
        boxes = detect_face_boxes(graded)
    final, snow_report = run_snow_stage(
        graded, scheme["snow"], 1.0, scene=scene, seed_key=source_sha, face_boxes=boxes, include_snow=include_snow
    )
    return {
        "rgb": final,
        "pre_snow_rgb": graded,
        "before_rgb": before_small,
        "snow_report": snow_report,
        "retouch": retouch_summary,
        "color_metrics": color_metrics,
        "face_boxes_small": boxes,
        "target_dimensions": [target_w, target_h],
        "scale": scale,
    }


def _remove(path: Path) -> None:
    if path.is_dir():
        shutil.rmtree(path, ignore_errors=True)
    elif path.exists():
        try:
            path.unlink()
        except OSError:
            pass


def propose_batch(batch_dir: str, req: dict[str, Any], cfg: dict[str, Any] | None = None) -> dict[str, Any]:
    cfg = cfg or config.load_config()
    bdir = G.resolve_batch_dir(batch_dir, cfg, create=True)
    with G.batch_guard(bdir, "batch.propose"):
        G.ensure_batch_dir_usable(bdir)
        images, input_dir_str = G.resolve_images(req, cfg)
        reps = G.select_representatives(images, req.get("representative_ids"))
        raw_schemes = req.get("schemes") or []
        if not (2 <= len(raw_schemes) <= 4):
            raise EngineError("validation_error", "batch.propose 需要 2–4 套方案", details={"count": len(raw_schemes)})
        schemes = [normalize_scheme(s, i) for i, s in enumerate(raw_schemes)]
        ids = [s["id"] for s in schemes]
        if len(set(ids)) != len(ids):
            raise EngineError("validation_error", f"方案 id 重复：{ids}", details={"scheme_ids": ids})

        preview_side = int(req.get("preview_max_side") or config.preview_default_max_side())
        max_working_side = int(req.get("max_working_side") or 1600)
        rep_imgs = [img for img in images if img["representative"]]
        cache_dir = bdir / "cache"
        cache_dir.mkdir(parents=True, exist_ok=True)
        stage_cache = StageCache(cache_dir / "stages")

        run_id = uuid.uuid4().hex[:12]
        staging = bdir / f"._staging_{run_id}"
        staging.mkdir(parents=True, exist_ok=False)
        previews_dir = staging / "proposal-previews"
        schemes_dir = staging / "schemes"
        previews_dir.mkdir()
        schemes_dir.mkdir()

        try:
            # ---- decode representative working images (persisted cache for finalize reuse) ----
            work: dict[str, dict[str, Any]] = {}
            for img in rep_imgs:
                wp, wrgb, wsha = ensure_working(img, cache_dir, max_working_side)
                work[img["id"]] = {"png": wp, "rgb": wrgb, "sha": wsha}

            # ---- render every scheme x representative ----
            renders: dict[str, dict[str, np.ndarray]] = {sid: {} for sid in ids}
            per_rep: dict[str, dict[str, Any]] = {img["id"]: {"schemes": {}} for img in rep_imgs}
            for img in rep_imgs:
                rid = img["id"]
                w = work[rid]
                for scheme in schemes:
                    sid = scheme["id"]
                    rr = render_scheme_for_image(
                        w["rgb"], w["sha"], scheme, scene=img["scene"], source_sha=img["source_sha256"],
                        stage_cache=stage_cache, max_side=preview_side, include_snow=True,
                    )
                    line = snow_line(rr["snow_report"])
                    ba_rel = f"proposal-previews/{sid}-{rid}.jpg"
                    panels.make_before_after_panel(
                        rr["before_rgb"], rr["rgb"], staging / ba_rel, scheme["name"], line,
                        snow_enabled=bool(rr["snow_report"].get("enabled")),
                    )
                    detail_rel = None
                    if rr["face_boxes_small"]:
                        detail = write_face_detail(
                            rr["before_rgb"], rr["rgb"], rr["face_boxes_small"],
                            previews_dir / f"{sid}-{rid}-detail.jpg",
                            right_label=f"{scheme['name']} · 局部",
                        )
                        if detail is not None:
                            detail_rel = f"proposal-previews/{sid}-{rid}-detail.jpg"
                    renders[sid][rid] = runtime_ext.ext().region_color_engine.small_render(rr["pre_snow_rgb"])
                    per_rep[rid]["schemes"][sid] = {
                        "rgb": rr["rgb"],
                        "before_rgb": rr["before_rgb"],
                        "face_boxes_small": rr["face_boxes_small"],
                        "snow_report": rr["snow_report"],
                        "snow_line": line,
                        "before_after_path": ba_rel,
                        "detail_path": detail_rel,
                    }

            # ---- distinctness gate (pre-snow) ----
            rce = runtime_ext.ext().region_color_engine
            distinct = rce.distinctness_report(renders)
            if not distinct.get("pass"):
                raise EngineError(
                    "distinctness_failed",
                    "方案区分度不足：两两 pre-snow CIEDE2000 需 mean>=3.0 且 min_scene>=1.5",
                    details={
                        "stage": "distinctness",
                        "distinctness": distinct,
                        "suggestion": "拉大全局环境色温差/分离色调冷暖差/对比度差（如 A 冷调 vs B 暖调），不要降低 skin_protection",
                    },
                )

            # ---- per-representative unified face comparison strip (skip when no face at all) ----
            face_compare_files: dict[str, str | None] = {}
            union_boxes: dict[str, list[float] | None] = {}
            for img in rep_imgs:
                rid = img["id"]
                all_boxes = [b for sid in ids for b in per_rep[rid]["schemes"][sid]["face_boxes_small"]]
                if not all_boxes:
                    face_compare_files[rid] = None
                    union_boxes[rid] = None
                    continue
                xs0 = min(b[0] for b in all_boxes); ys0 = min(b[1] for b in all_boxes)
                xs1 = max(b[2] for b in all_boxes); ys1 = max(b[3] for b in all_boxes)
                bw, bh = xs1 - xs0, ys1 - ys0
                # union box expanded ~1.2x in both dimensions (task book: 1.1–1.3x)
                ex, ey = bw * 0.10, bh * 0.10
                w = per_rep[rid]["schemes"][ids[0]]["before_rgb"].shape[1]
                h = per_rep[rid]["schemes"][ids[0]]["before_rgb"].shape[0]
                box = (max(0, int(xs0 - ex)), max(0, int(ys0 - ey)), min(w, int(xs1 + ex)), min(h, int(ys1 + ey)))
                name = f"面部统一细节对比-{rid}.jpg"
                strip = panels.make_face_compare_strip(
                    per_rep[rid]["schemes"][ids[0]]["before_rgb"],
                    [per_rep[rid]["schemes"][sid]["rgb"] for sid in ids],
                    [f"{s['name']} ({s['id']})" for s in schemes],
                    box,
                    staging / name,
                )
                face_compare_files[rid] = name if strip is not None else None
                union_boxes[rid] = list(box)

            # ---- overview matrix ----
            rows = []
            for img in rep_imgs:
                rid = img["id"]
                rows.append(
                    {
                        "image_id": rid,
                        "scene": img["scene"],
                        "before": per_rep[rid]["schemes"][ids[0]]["before_rgb"],
                        "afters": [per_rep[rid]["schemes"][sid]["rgb"] for sid in ids],
                        "snow_lines": [per_rep[rid]["schemes"][sid]["snow_line"] for sid in ids],
                        "tags": ["精修 P5 + 调色"] * len(ids),
                    }
                )
            overview_rel = "方案总览.jpg"
            panels.make_overview(rows, [{"id": s["id"], "name": s["name"]} for s in schemes], staging / overview_rel)

            # ---- normalized scheme files + proposals.json (array) ----
            stored = [stored_scheme(s) for s in schemes]
            for s in stored:
                atomic_write_json(schemes_dir / f"{s['id']}.json", s)
            proposals = stored
            atomic_write_json(staging / "proposals.json", proposals)
            proposals_digest = canonical_sha256(proposals)

            # ---- preview manifest ----
            manifest_schemes = []
            for s in stored:
                sid = s["id"]
                reps_entries = []
                for img in rep_imgs:
                    rid = img["id"]
                    rec = per_rep[rid]["schemes"][sid]
                    entry = {
                        "id": rid,
                        "source_sha256": img["source_sha256"],
                        "scene": img["scene"],
                        "before_after_path": rec["before_after_path"],
                        "before_after_sha256": sha256_file(staging / rec["before_after_path"]),
                        "detail_path": rec["detail_path"],
                        "detail_sha256": sha256_file(staging / rec["detail_path"]) if rec["detail_path"] else None,
                        "face_compare_path": face_compare_files.get(rid),
                        "face_compare_sha256": sha256_file(staging / face_compare_files[rid]) if face_compare_files.get(rid) else None,
                        "snow_enabled": bool(rec["snow_report"].get("enabled")),
                        "snow_skipped": bool(rec["snow_report"].get("skipped")),
                        "snow_reason": rec["snow_report"].get("reason"),
                    }
                    reps_entries.append(entry)
                manifest_schemes.append(
                    {"id": sid, "name": s["name"], "scheme_digest": canonical_sha256(s), "representatives": reps_entries}
                )
            manifest: dict[str, Any] = {
                "version": 1,
                "proposal_run_id": run_id,
                "created_at": iso_now(),
                "contour_preset": stored[0]["contour_preset"],
                "proposals_digest": proposals_digest,
                "proposal_digest": proposals_digest,
                "representative_ids": reps,
                "face_compare_files": face_compare_files,
                "overview_path": overview_rel,
                "overview_sha256": sha256_file(staging / overview_rel),
                "schemes": manifest_schemes,
            }
            manifest["manifest_self_digest"] = canonical_sha256(manifest)
            atomic_write_json(staging / "preview-manifest.json", manifest)

            proposals_sha = sha256_file(staging / "proposals.json")
            manifest_sha = sha256_file(staging / "preview-manifest.json")

            # ---- job state ----
            old_job = G.load_job(bdir) if (bdir / "job.json").is_file() else None
            new_job = copy.deepcopy(old_job) if old_job else {
                "version": 1,
                "batch_id": "b_" + secrets.token_hex(6),
                "created_at": iso_now(),
            }
            new_job.update(
                {
                    "status": "awaiting_selection",
                    "approved": False,
                    "selected_scheme_id": None,
                    "selected_snow_scheme_id": None,
                    "preview_delivery": None,
                    "approval_token": None,
                    "approval_record": None,
                    "proposal_run_id": run_id,
                    "proposals_sha256": proposals_sha,
                    "manifest_sha256": manifest_sha,
                    "output_provenance": {},
                    "final_report": None,
                    "input_dir": input_dir_str,
                    "images": images,
                    "contour_preset": stored[0]["contour_preset"],
                    "scheme_ids": ids,
                    "representative_ids": reps,
                    "max_working_side": max_working_side,
                    "preview_max_side": preview_side,
                }
            )

            # ---- atomically swap staging into the live batch dir (backup old, restore on failure) ----
            backup = bdir / f"._backup_{run_id}"
            backup.mkdir(parents=True, exist_ok=True)
            old_job_bytes = (bdir / "job.json").read_bytes() if (bdir / "job.json").is_file() else None
            moved_new: list[Path] = []
            ok = False
            try:
                old_names = ["schemes", "proposal-previews", "proposals.json", "preview-manifest.json", "方案总览.jpg"]
                old_names += [p.name for p in bdir.glob("面部统一细节对比-*.jpg")]
                for name in old_names:
                    src = bdir / name
                    if src.exists():
                        shutil.move(str(src), str(backup / name))
                for item in sorted(staging.iterdir()):
                    dst = bdir / item.name
                    if dst.exists():
                        _remove(dst)
                    shutil.move(str(item), str(dst))
                    moved_new.append(dst)
                G.save_job(bdir, new_job)
                ok = True
            except Exception:
                for dst in moved_new:
                    _remove(dst)
                for old in list(backup.iterdir()):
                    dst = bdir / old.name
                    if dst.exists():
                        _remove(dst)
                    shutil.move(str(old), str(dst))
                if old_job_bytes is not None:
                    (bdir / "job.json").write_bytes(old_job_bytes)
                else:
                    try:
                        (bdir / "job.json").unlink(missing_ok=True)
                    except OSError:
                        pass
                raise
            finally:
                shutil.rmtree(staging, ignore_errors=True)
                if ok:
                    shutil.rmtree(backup, ignore_errors=True)

            preview_files: list[str] = [str((bdir / overview_rel).resolve())]
            for rid in reps:
                if face_compare_files.get(rid):
                    preview_files.append(str((bdir / face_compare_files[rid]).resolve()))
            for s in stored:
                for img in rep_imgs:
                    preview_files.append(str((bdir / "proposal-previews" / f"{s['id']}-{img['id']}.jpg").resolve()))
            return {
                "data": {
                    "batch_id": new_job["batch_id"],
                    "batch_dir": str(bdir),
                    "proposal_run_id": run_id,
                    "status": "awaiting_selection",
                    "representative_ids": reps,
                    "schemes": [{"id": s["id"], "name": s["name"], "scheme_digest": canonical_sha256(s)} for s in stored],
                    "distinctness": distinct,
                    "preview_files": preview_files,
                    "overview_path": str((bdir / overview_rel).resolve()),
                    "manifest_sha256": manifest_sha,
                    "proposals_sha256": proposals_sha,
                    "face_compare_files": {k: (str((bdir / v).resolve()) if v else None) for k, v in face_compare_files.items()},
                },
                "artifacts": {"overview": str((bdir / overview_rel).resolve())},
                "state": G.batch_state(new_job),
            }
        finally:
            if staging.exists():
                shutil.rmtree(staging, ignore_errors=True)
