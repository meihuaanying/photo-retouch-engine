"""batch.deliver_previews / approve / finalize / status / cancel with digest binding and safety gates."""
from __future__ import annotations

import copy
import hashlib
import json
import os
import secrets
from pathlib import Path
from typing import Any

from .. import config
from ..errors import EngineError
from ..export import exporter as exporter_mod
from ..store import atomic_write_json, atomic_write_text, canonical_sha256, iso_now, sha256_file
from ..pipeline.cache import StageCache, read_png_rgb
from ..pipeline.decode import OUTPUT_SIZE_POLICY, prepare_export_working
from . import guard as G
from .proposals import ensure_working, render_scheme_for_image

FORBIDDEN_CONFIRMATION_MARKERS = ("self-test", "fixture", "模拟")
HOOK_LOG: list[str] = []


def after_image_done_hook(batch_dir: str | Path, image_id: str) -> None:
    """Called after each image in finalize. Production no-op; tests may monkeypatch to request cancel."""
    return None


def _sha256_text(text: str) -> str:
    return hashlib.sha256(str(text).encode("utf-8")).hexdigest()


def _safe_rel(batch_dir: Path, rel: Any, what: str) -> Path:
    s = str(rel or "")
    if not s or s.startswith(("/", "\\")) or ":" in s:
        raise EngineError("manifest_mismatch", f"manifest 中的 {what} 路径不安全：{rel!r}", details={"path": s})
    parts = s.replace("\\", "/").split("/")
    if any(p in ("", ".", "..") for p in parts):
        raise EngineError("manifest_mismatch", f"manifest 中的 {what} 路径含非法段：{rel!r}", details={"path": s})
    target = (batch_dir / Path(*parts)).resolve(strict=False)
    try:
        target.relative_to(batch_dir.resolve())
    except ValueError:
        raise EngineError("manifest_mismatch", f"manifest 中的 {what} 路径越出 batch_dir：{rel!r}", details={"path": s})
    return target


def _manifest_scheme_digests(manifest: dict[str, Any]) -> dict[str, str]:
    return {str(s.get("id")): str(s.get("scheme_digest")) for s in (manifest.get("schemes") or [])}


def load_manifest_raw(batch_dir: Path) -> dict[str, Any]:
    path = batch_dir / "preview-manifest.json"
    if not path.is_file():
        raise EngineError("manifest_mismatch", "缺少 preview-manifest.json（请重新 batch.propose）")
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except Exception as exc:
        raise EngineError("manifest_mismatch", f"preview-manifest.json 无法解析：{exc}")
    if not isinstance(data, dict):
        raise EngineError("manifest_mismatch", "preview-manifest.json 不是 JSON 对象")
    return data


def validate_manifest(batch_dir: Path, job: dict[str, Any]) -> dict[str, Any]:
    """Full hash-binding validation of manifest/proposals/schemes/previews/source files."""
    batch_dir = Path(batch_dir).resolve()
    manifest_path = batch_dir / "preview-manifest.json"
    if not manifest_path.is_file():
        raise EngineError("manifest_mismatch", "缺少 preview-manifest.json（请重新 batch.propose）")
    if sha256_file(manifest_path) != (job.get("manifest_sha256") or ""):
        raise EngineError(
            "manifest_mismatch",
            "preview-manifest.json 的字节哈希与 job.manifest_sha256 不一致（提案后被改动，请重新 propose/approve）",
            details={"expected": job.get("manifest_sha256"), "actual": sha256_file(manifest_path)},
        )
    manifest = load_manifest_raw(batch_dir)
    stored_self = manifest.get("manifest_self_digest")
    body = {k: v for k, v in manifest.items() if k != "manifest_self_digest"}
    if stored_self != canonical_sha256(body):
        raise EngineError("manifest_mismatch", "preview-manifest.json 的 manifest_self_digest 不自洽（内容被改动）")
    proposals_path = batch_dir / "proposals.json"
    if not proposals_path.is_file():
        raise EngineError("manifest_mismatch", "缺少 proposals.json（请重新 propose）")
    if sha256_file(proposals_path) != (job.get("proposals_sha256") or ""):
        raise EngineError(
            "manifest_mismatch",
            "proposals.json 的字节哈希与 job.proposals_sha256 不一致（提案后被改动）",
            details={"expected": job.get("proposals_sha256"), "actual": sha256_file(proposals_path)},
        )
    try:
        proposals = json.loads(proposals_path.read_text(encoding="utf-8"))
    except Exception as exc:
        raise EngineError("manifest_mismatch", f"proposals.json 无法解析：{exc}")
    if not isinstance(proposals, list) or not proposals:
        raise EngineError("manifest_mismatch", "proposals.json 必须是非空 JSON 数组")
    if canonical_sha256(proposals) != manifest.get("proposals_digest") or manifest.get("proposal_digest") != manifest.get("proposals_digest"):
        raise EngineError("manifest_mismatch", "proposals.json 规范化摘要与 manifest.proposals_digest 不一致")
    if manifest.get("proposal_run_id") != job.get("proposal_run_id"):
        raise EngineError("manifest_mismatch", "preview-manifest.json 的 proposal_run_id 与 job 不一致")
    proposal_ids = [str(p.get("id")) for p in proposals]
    manifest_ids = [str(s.get("id")) for s in (manifest.get("schemes") or [])]
    if set(proposal_ids) != set(manifest_ids) or len(proposal_ids) != len(set(proposal_ids)):
        raise EngineError("manifest_mismatch", "manifest.schemes 与 proposals.json 的方案集合不一致")
    # per scheme file digest
    for entry in manifest.get("schemes") or []:
        sid = str(entry.get("id"))
        sp = batch_dir / "schemes" / f"{sid}.json"
        if not sp.is_file():
            raise EngineError("manifest_mismatch", f"缺少方案文件 schemes/{sid}.json（请重新 propose）")
        try:
            scheme_obj = json.loads(sp.read_text(encoding="utf-8"))
        except Exception as exc:
            raise EngineError("manifest_mismatch", f"schemes/{sid}.json 无法解析：{exc}")
        if canonical_sha256(scheme_obj) != entry.get("scheme_digest"):
            raise EngineError(
                "manifest_mismatch",
                f"schemes/{sid}.json 的规范化摘要与 manifest 不一致（方案文件在渲染后被修改）",
                details={"scheme_id": sid, "expected": entry.get("scheme_digest"), "actual": canonical_sha256(scheme_obj)},
            )
        # representative entries
        for rep in entry.get("representatives") or []:
            rid = str(rep.get("id"))
            ba = _safe_rel(batch_dir, rep.get("before_after_path"), "before_after_path")
            if not ba.is_file() or sha256_file(ba) != rep.get("before_after_sha256"):
                raise EngineError("manifest_mismatch", f"预览图缺失或被修改：{rep.get('before_after_path')}", details={"scheme_id": sid, "image_id": rid})
            if rep.get("detail_path"):
                dp = _safe_rel(batch_dir, rep.get("detail_path"), "detail_path")
                if not dp.is_file() or sha256_file(dp) != rep.get("detail_sha256"):
                    raise EngineError("manifest_mismatch", f"面部局部图缺失或被修改：{rep.get('detail_path')}", details={"scheme_id": sid, "image_id": rid})
            if rep.get("face_compare_path"):
                fp = _safe_rel(batch_dir, rep.get("face_compare_path"), "face_compare_path")
                if not fp.is_file() or sha256_file(fp) != rep.get("face_compare_sha256"):
                    raise EngineError("manifest_mismatch", f"面部统一对比图缺失或被修改：{rep.get('face_compare_path')}", details={"image_id": rid})
            src = Path(rep.get("source") or "")
            # source path is looked up from job images (manifest stores id + source_sha256 only)
            job_img = next((im for im in job.get("images", []) if str(im.get("id")) == rid), None)
            if job_img is None:
                raise EngineError("manifest_mismatch", f"manifest 代表图 {rid} 不在 job.images 中")
            src_path = Path(str(job_img.get("source")))
            if not src_path.is_file():
                raise EngineError("manifest_mismatch", f"代表图源文件缺失：{src_path}", details={"image_id": rid})
            cur_sha = sha256_file(src_path)
            if cur_sha != rep.get("source_sha256") or cur_sha != job_img.get("source_sha256"):
                raise EngineError(
                    "manifest_mismatch",
                    f"代表图源图 {rid} 的 SHA-256 与提案时不一致（审批前源图被替换）",
                    details={"image_id": rid, "expected": rep.get("source_sha256"), "actual": cur_sha},
                )
    overview = _safe_rel(batch_dir, manifest.get("overview_path"), "overview_path")
    if not overview.is_file() or sha256_file(overview) != manifest.get("overview_sha256"):
        raise EngineError("manifest_mismatch", "方案总览.jpg 缺失或被修改（请重新 propose）")
    return manifest


def deliver_previews(batch_dir: str, req: dict[str, Any], cfg: dict[str, Any] | None = None) -> dict[str, Any]:
    cfg = cfg or config.load_config()
    bdir = G.resolve_batch_dir(batch_dir, cfg, create=False)
    confirmation = str(req.get("confirmation") or "").strip()
    if len(confirmation) < 4:
        raise EngineError("validation_error", "confirmation 至少 4 个字符，且必须如实描述真实发图行为", details={"length": len(confirmation)})
    low = confirmation.lower()
    for marker in FORBIDDEN_CONFIRMATION_MARKERS:
        if marker in low:
            raise EngineError("validation_error", f"confirmation 不能包含测试/模拟标记：{marker!r}（必须如实记录真实发图；自动化脚本请用诚实描述）", details={"forbidden_marker": marker})
    with G.batch_guard(bdir, "batch.deliver_previews"):
        job = G.load_job(bdir)
        if job.get("approved") is True or job.get("status") != "awaiting_selection":
            raise EngineError(
                "approval_state_invalid",
                f"当前批次状态 {job.get('status')!r} 不允许记录交付凭证（已批准或已完成需重新 propose）",
                details={"status": job.get("status"), "approved": job.get("approved")},
                state=G.batch_state(job),
            )
        validate_manifest(bdir, job)
        delivery = {
            "confirmed_at": iso_now(),
            "confirmation": confirmation,
            "delivery_channel": str(req.get("delivery_channel") or "external_agent"),
            "manifest_sha256": job.get("manifest_sha256"),
            "proposals_sha256": job.get("proposals_sha256"),
            "proposal_run_id": job.get("proposal_run_id"),
        }
        job["preview_delivery"] = delivery
        G.save_job(bdir, job)
        return {
            "data": {"batch_id": job["batch_id"], "status": job["status"], "preview_delivery": delivery, "preview_delivery_recorded": True},
            "state": G.batch_state(job),
        }


def approve_batch(batch_dir: str, req: dict[str, Any], cfg: dict[str, Any] | None = None) -> dict[str, Any]:
    cfg = cfg or config.load_config()
    bdir = G.resolve_batch_dir(batch_dir, cfg, create=False)
    with G.batch_guard(bdir, "batch.approve"):
        job = G.load_job(bdir)
        if job.get("approved") is True or job.get("status") != "awaiting_selection":
            raise EngineError(
                "approval_state_invalid",
                f"当前批次状态 {job.get('status')!r} 不允许 approve（已批准后重复 approve 或已完成）",
                details={"status": job.get("status"), "approved": job.get("approved")},
                state=G.batch_state(job),
            )
        delivery = job.get("preview_delivery")
        if not delivery:
            raise EngineError(
                "approval_required",
                "预览尚未确认交付给用户，禁止 approve：请先把方案总览/面部对比图真实发给用户，再调用 batch.deliver_previews",
                details={"status": job.get("status")},
                state=G.batch_state(job),
            )
        manifest = validate_manifest(bdir, job)
        if delivery.get("manifest_sha256") != job.get("manifest_sha256") or job.get("manifest_sha256") != sha256_file(bdir / "preview-manifest.json"):
            raise EngineError("manifest_mismatch", "预览交付凭证里的 manifest_sha256 与当前文件不一致（请重新交付/重新 propose）")
        if delivery.get("proposals_sha256") != job.get("proposals_sha256") or job.get("proposals_sha256") != sha256_file(bdir / "proposals.json"):
            raise EngineError("manifest_mismatch", "预览交付凭证里的 proposals_sha256 与当前文件不一致（请重新交付/重新 propose）")
        if delivery.get("proposal_run_id") != job.get("proposal_run_id"):
            raise EngineError("manifest_mismatch", "预览交付凭证的 proposal_run_id 与当前提案不一致")
        proposals = json.loads((bdir / "proposals.json").read_text(encoding="utf-8"))
        ids = {str(p.get("id")) for p in proposals}
        scheme_id = str(req.get("scheme_id") or "")
        if scheme_id not in ids:
            raise EngineError("validation_error", f"scheme_id 不存在：{scheme_id!r}", details={"scheme_id": scheme_id, "available": sorted(ids)})
        snow_scheme_id = req.get("snow_scheme_id")
        if snow_scheme_id is not None and str(snow_scheme_id) not in ids:
            raise EngineError("validation_error", f"snow_scheme_id 不存在：{snow_scheme_id!r}", details={"available": sorted(ids)})
        user_confirmation = str(req.get("user_confirmation") or "").strip()
        if len(user_confirmation) < 1:
            raise EngineError("validation_error", "user_confirmation 必须非空（填用户真实确认原话）")
        low = user_confirmation.lower()
        for marker in ("self-test", "fixture"):
            if marker in low:
                raise EngineError("validation_error", f"user_confirmation 不能包含 {marker!r}（必须是用户真实确认原话）")
        digests = _manifest_scheme_digests(manifest)
        scheme_digest = digests.get(scheme_id)
        scheme_obj = json.loads((bdir / "schemes" / f"{scheme_id}.json").read_text(encoding="utf-8"))
        if canonical_sha256(scheme_obj) != scheme_digest:
            raise EngineError("manifest_mismatch", f"schemes/{scheme_id}.json 与 manifest 摘要不一致（文件被篡改）")
        snow_id = str(snow_scheme_id) if snow_scheme_id is not None else scheme_id
        snow_digest = digests.get(snow_id)
        snow_obj = json.loads((bdir / "schemes" / f"{snow_id}.json").read_text(encoding="utf-8"))
        if canonical_sha256(snow_obj) != snow_digest:
            raise EngineError("manifest_mismatch", f"schemes/{snow_id}.json 与 manifest 摘要不一致（文件被篡改）")

        token = secrets.token_hex(32)
        job["approved"] = True
        job["selected_scheme_id"] = scheme_id
        job["selected_snow_scheme_id"] = str(snow_scheme_id) if snow_scheme_id is not None else None
        job["approval_token"] = token
        job["status"] = "approved"
        job["approval_record"] = {
            "approved_at": iso_now(),
            "scheme_id": scheme_id,
            "snow_scheme_id": job["selected_snow_scheme_id"],
            "user_confirmation": user_confirmation,
            "manifest_sha256": job.get("manifest_sha256"),
            "proposals_sha256": job.get("proposals_sha256"),
            "scheme_digest": scheme_digest,
            "snow_scheme_digest": snow_digest,
        }
        G.save_job(bdir, job)
        return {
            "data": {
                "batch_id": job["batch_id"],
                "scheme_id": scheme_id,
                "snow_scheme_id": job["selected_snow_scheme_id"],
                "status": "approved",
                "approval_token_sha256": _sha256_text(token),
                "approval_record": job["approval_record"],
            },
            "state": G.batch_state(job),
        }


def summarize_snow_log(audit: list[dict[str, Any]]) -> dict[str, Any]:
    outdoor = [a for a in audit if a.get("scene") == "outdoor"]
    indoor = [a for a in audit if a.get("scene") != "outdoor"]
    mismatches: list[dict[str, Any]] = []
    for a in outdoor:
        if not (a.get("snow_enabled") is True and a.get("snow_skipped") is False):
            mismatches.append({"image_id": a.get("image_id"), "scene": "outdoor", "expected": "enabled", "got": a, "reason": "outdoor_missing_snow"})
    for a in indoor:
        if not (a.get("snow_enabled") is False and a.get("snow_skipped") is True):
            mismatches.append({"image_id": a.get("image_id"), "scene": a.get("scene"), "expected": "skipped", "got": a, "reason": "indoor_or_unknown_got_snow"})
    return {
        "outdoor_total": len(outdoor),
        "outdoor_snow_enabled": sum(1 for a in outdoor if a.get("snow_enabled") is True and a.get("snow_skipped") is False),
        "indoor_or_unknown_total": len(indoor),
        "indoor_or_unknown_skipped": sum(1 for a in indoor if a.get("snow_enabled") is False and a.get("snow_skipped") is True),
        "mismatches": mismatches,
        "pass": len(mismatches) == 0,
    }


def finalize_batch(batch_dir: str, req: dict[str, Any], cfg: dict[str, Any] | None = None) -> dict[str, Any]:
    cfg = cfg or config.load_config()
    bdir = G.resolve_batch_dir(batch_dir, cfg, create=False)
    with G.batch_guard(bdir, "batch.finalize"):
        job = G.load_job(bdir)
        # stale cancel flag from a previous run is cleared at the START of every new finalize attempt
        cancel_flag = bdir / "CANCEL.requested"
        if cancel_flag.exists():
            try:
                cancel_flag.unlink()
            except OSError:
                pass
        if not (job.get("approved") is True and job.get("approval_token") and job.get("selected_scheme_id")):
            raise EngineError(
                "approval_required",
                "batch.finalize 必须先完成 deliver_previews → approve；当前批次尚未批准",
                details={"status": job.get("status"), "approved": job.get("approved")},
                state=G.batch_state(job),
            )

        token = str(job["approval_token"])
        token_sha = _sha256_text(token)
        approval = job.get("approval_record") or {}
        manifest_path = bdir / "preview-manifest.json"
        proposals_path = bdir / "proposals.json"
        cur_manifest_sha = sha256_file(manifest_path) if manifest_path.is_file() else None
        cur_proposals_sha = sha256_file(proposals_path) if proposals_path.is_file() else None
        if cur_manifest_sha != approval.get("manifest_sha256") or cur_manifest_sha != job.get("manifest_sha256"):
            raise EngineError("manifest_mismatch", "preview-manifest.json 在批准后发生变化；必须重新 propose → deliver → approve", details={"expected": approval.get("manifest_sha256"), "actual": cur_manifest_sha})
        if cur_proposals_sha != approval.get("proposals_sha256") or cur_proposals_sha != job.get("proposals_sha256"):
            raise EngineError("manifest_mismatch", "proposals.json 在批准后发生变化；必须重新 propose → deliver → approve", details={"expected": approval.get("proposals_sha256"), "actual": cur_proposals_sha})
        manifest = validate_manifest(bdir, job)

        scheme_id = str(job.get("selected_scheme_id"))
        snow_id = str(job.get("selected_snow_scheme_id") or scheme_id)
        req_snow = req.get("snow_scheme_id")
        if req_snow is not None and str(req_snow) != str(job.get("selected_snow_scheme_id")):
            raise EngineError(
                "manifest_mismatch",
                "finalize 不允许改变审批时选定的 snow_scheme（如需换方案请重新 propose → deliver → approve）",
                details={"approved_snow_scheme_id": job.get("selected_snow_scheme_id"), "requested": req_snow},
            )
        if scheme_id not in {str(p.get("id")) for p in json.loads(proposals_path.read_text(encoding="utf-8"))}:
            raise EngineError("manifest_mismatch", f"已批准的 scheme_id 不在 proposals 中：{scheme_id}")
        scheme = json.loads((bdir / "schemes" / f"{scheme_id}.json").read_text(encoding="utf-8"))
        snow_scheme = json.loads((bdir / "schemes" / f"{snow_id}.json").read_text(encoding="utf-8"))
        scheme_digest = canonical_sha256(scheme)
        snow_digest = canonical_sha256(snow_scheme)
        digests = _manifest_scheme_digests(manifest)
        if scheme_digest != approval.get("scheme_digest") or scheme_digest != digests.get(scheme_id):
            raise EngineError("manifest_mismatch", "已批准方案 scheme_digest 与当前 schemes 文件不一致（方案在审批后被改动）")
        if snow_digest != approval.get("snow_scheme_digest") or snow_digest != digests.get(snow_id):
            raise EngineError("manifest_mismatch", "已批准 snow_scheme_digest 与当前文件不一致")

        # out_dir safety first (before creating any file)
        out_dir_req = str(req.get("out_dir") or "final")
        out_norm = G.validate_out_norm(bdir, out_dir_req, [im["source"] for im in job["images"]], cfg)
        output_format = str(req.get("output_format") or "jpg")
        ext = ".jpg" if output_format == "jpg" else ".tiff"
        only = req.get("only")
        if only is not None and not isinstance(only, list):
            raise EngineError("validation_error", "only 必须是 list[str] | null")
        selected_only = {str(x) for x in (only or []) if str(x).strip()}
        images = job.get("images") or []
        by_id = {str(im["id"]): im for im in images}
        unknown_only = sorted(selected_only - set(by_id))
        if unknown_only:
            raise EngineError("validation_error", f"only 含未知图片 id：{unknown_only}", details={"unknown_ids": unknown_only})
        target_images = [im for im in images if not selected_only or str(im["id"]) in selected_only]
        partial = bool(selected_only) or out_norm != "final"

        out_root = bdir / Path(*out_norm.split("/"))
        out_root.mkdir(parents=True, exist_ok=True)
        cache_dir = bdir / "cache"
        cache_dir.mkdir(parents=True, exist_ok=True)
        stage_cache = StageCache(cache_dir / "stages")
        max_working_side = int(job.get("max_working_side") or 1600)
        export_max_side = int(req["export_max_side"]) if req.get("export_max_side") is not None else None

        # output names: source stem; collision -> stem_<id>
        stems: dict[str, list[str]] = {}
        for im in images:
            stems.setdefault(Path(str(im["source"])).stem, []).append(str(im["id"]))
        collisions = {k for k, v in stems.items() if len(v) > 1}

        def out_filename(im: dict[str, Any]) -> str:
            stem = Path(str(im["source"])).stem
            if stem in collisions:
                stem = f"{stem}_{im['id']}"
            return stem + ext

        def metadata_source_for(im: dict[str, Any]) -> Path:
            """Metadata donor for an image: item-level > job-level default > the pixel source itself.

            Empty / whitespace-only values count as absent. The resolved donor is validated like any
            other input (protected roots rejected before any metadata read).
            """
            donor = im.get("metadata_source_path")
            if donor is None or str(donor).strip() == "":
                donor = job.get("metadata_source_path")
            if donor is None or str(donor).strip() == "":
                donor = im["source"]
            return G.validate_source_image(str(donor), cfg)

        provenance_root = dict((job.get("output_provenance") or {}).get(out_norm) or {})
        audit: list[dict[str, Any]] = []
        reports: list[dict[str, Any]] = []
        errors: list[dict[str, Any]] = []
        completed: list[str] = []
        cancelled = False

        def _is_reusable(rid: str, target: Path) -> dict[str, Any] | None:
            if not req.get("resume"):
                return None
            old = provenance_root.get(rid)
            if not isinstance(old, dict):
                return None
            if old.get("approval_token_sha256") != token_sha:
                return None
            if old.get("scheme_digest") != scheme_digest or old.get("snow_scheme_digest") != snow_digest:
                return None
            if old.get("source_sha256") != by_id[rid].get("source_sha256"):
                return None
            try:
                cur_meta_source = str(metadata_source_for(by_id[rid]))
            except EngineError as exc:
                if exc.code == "protected_path":
                    raise
                return None  # invalid donor cannot be reused; the render path reports it per image
            old_meta_source = old.get("metadata_source_path") or old.get("source_path") or str(by_id[rid]["source"])
            if old_meta_source != cur_meta_source:
                return None
            if old.get("output_size_policy") != OUTPUT_SIZE_POLICY:
                return None
            if old.get("export_max_side") != export_max_side:
                return None
            if not target.is_file():
                return None
            try:
                if sha256_file(target) != old.get("file_sha256"):
                    return None
            except OSError:
                return None
            check = exporter_mod.verify_metadata_only(Path(cur_meta_source), target, int(old.get("pixel_width", 0)), int(old.get("pixel_height", 0)))
            if not check.get("ok"):
                return None
            return old

        # use snow config from the approved snow scheme if different from the main scheme
        render_scheme = dict(scheme)
        if snow_id != scheme_id:
            render_scheme["snow"] = snow_scheme.get("snow") or scheme["snow"]

        for idx, im in enumerate(target_images):
            rid = str(im["id"])
            if cancel_flag.exists():
                cancelled = True
                break
            target = out_root / out_filename(im)
            reused = _is_reusable(rid, target)
            if reused is not None:
                prov = dict(reused)
                reports.append(
                    {
                        "id": rid,
                        "status": "reused",
                        "reused": True,
                        "output_path": str(target),
                        "file_sha256": prov.get("file_sha256"),
                        "pixel_width": prov.get("pixel_width"),
                        "pixel_height": prov.get("pixel_height"),
                        "original_dimensions": prov.get("original_dimensions"),
                        "output_dimensions": prov.get("output_dimensions"),
                        "output_size_policy": prov.get("output_size_policy"),
                        "metadata_ok": True,
                        "metadata_source_path": prov.get("metadata_source_path") or prov.get("source_path"),
                        "quality_gate_pass": bool(prov.get("quality_gate_pass", True)),
                        "snow_enabled": prov.get("snow_enabled"),
                        "snow_skipped": prov.get("snow_skipped"),
                        "snow_reason": prov.get("snow_reason"),
                    }
                )
                audit.append(
                    {
                        "image_id": rid,
                        "source": im["source"],
                        "scene": im.get("scene", "unknown"),
                        "snow_enabled": bool(prov.get("snow_enabled")),
                        "snow_skipped": bool(prov.get("snow_skipped")),
                        "reason": prov.get("snow_reason"),
                    }
                )
                completed.append(rid)
                after_image_done_hook(bdir, rid)
                continue

            tmp = out_root / f".{Path(out_filename(im)).stem}.writing.{os.getpid()}{ext}"
            try:
                export_working = prepare_export_working(Path(str(im["source"])), cache_dir, export_max_side)
                working_rgb = read_png_rgb(export_working["working_path"])
                working_sha = export_working["working_sha256"]
                rr = render_scheme_for_image(
                    working_rgb,
                    working_sha,
                    render_scheme,
                    scene=str(im.get("scene") or "unknown"),
                    source_sha=str(im["source_sha256"]),
                    stage_cache=stage_cache,
                    max_side=None,
                    include_snow=True,
                )
                final = rr["rgb"]
                h, w = int(final.shape[0]), int(final.shape[1])
                original_dims = export_working.get("original_dimensions") or [w, h]
                original_dims = [int(original_dims[0]), int(original_dims[1])]
                if [w, h] != [int(export_working["output_dimensions"][0]), int(export_working["output_dimensions"][1])]:
                    raise EngineError(
                        "internal_error",
                        f"导出渲染尺寸 {[w, h]} 与导出工作图尺寸 {export_working['output_dimensions']} 不一致",
                        details={"expected_dimensions": export_working["output_dimensions"], "actual_dimensions": [w, h]},
                    )
                meta_source = metadata_source_for(im)
                ce = __import__("photo_engine.runtime_ext", fromlist=["ext"]).ext().color_engine
                ce.save_rgb(tmp, final, None, quality=95)
                meta = exporter_mod.preserve_and_verify(meta_source, tmp, w, h)
                if not meta.get("ok"):
                    kept = exporter_mod.retain_failed_verify(
                        tmp, out_root, target.name, meta, source_path=im["source"], metadata_source_path=meta_source, width=w, height=h
                    )
                    tmp = None
                    raise EngineError(
                        "quality_gate_failed",
                        f"导出 EXIF/ICC/GPS 核验未通过：{meta.get('failed_checks')}；候选成片已保留：{kept['candidate_path']}",
                        details={"image_id": rid, "exif_report": meta, **kept},
                    )
                os.replace(tmp, target)
                tmp = None
                file_sha = sha256_file(target)
                sr = rr["snow_report"]
                prov = {
                    "file_path": f"{out_norm}/{target.name}",
                    "file_sha256": file_sha,
                    "scheme_digest": scheme_digest,
                    "snow_scheme_digest": snow_digest,
                    "approval_token_sha256": token_sha,
                    "source_sha256": im.get("source_sha256"),
                    "source_path": im["source"],
                    "metadata_source_path": str(meta_source),
                    "pixel_width": w,
                    "pixel_height": h,
                    "original_dimensions": original_dims,
                    "output_dimensions": [w, h],
                    "output_size_policy": OUTPUT_SIZE_POLICY,
                    "export_max_side": export_max_side,
                    "snow_enabled": bool(sr.get("enabled")),
                    "snow_skipped": bool(sr.get("skipped")),
                    "snow_reason": sr.get("reason"),
                    "quality_gate_pass": True,
                    "metadata_ok": True,
                    "rendered_at": iso_now(),
                    "reused": False,
                }
                provenance_root[rid] = prov
                audit.append(
                    {
                        "image_id": rid,
                        "source": im["source"],
                        "scene": im.get("scene", "unknown"),
                        "snow_enabled": bool(sr.get("enabled")),
                        "snow_skipped": bool(sr.get("skipped")),
                        "reason": sr.get("reason"),
                    }
                )
                reports.append(
                    {
                        "id": rid,
                        "status": "ok",
                        "reused": False,
                        "output_path": str(target),
                        "file_sha256": file_sha,
                        "pixel_width": w,
                        "pixel_height": h,
                        "original_dimensions": original_dims,
                        "output_dimensions": [w, h],
                        "metadata_ok": True,
                        "metadata_source_path": str(meta_source),
                        "quality_gate_pass": True,
                        "snow_report": sr,
                    }
                )
                completed.append(rid)
            except EngineError as exc:
                errors.append({"id": rid, "code": exc.code, "message": exc.message, "details": exc.details})
                reports.append({"id": rid, "status": "error", "reused": False, "code": exc.code, "message": exc.message})
            except Exception as exc:  # unexpected per-image failure is recorded, batch continues
                errors.append({"id": rid, "code": "internal_error", "message": f"{type(exc).__name__}: {exc}"})
                reports.append({"id": rid, "status": "error", "reused": False, "code": "internal_error", "message": str(exc)})
            finally:
                if tmp is not None:
                    try:
                        tmp.unlink(missing_ok=True)
                    except OSError:
                        pass
            after_image_done_hook(bdir, rid)

        remaining = [str(im["id"]) for im in target_images if str(im["id"]) not in set(completed)]
        prov_store = dict(job.get("output_provenance") or {})
        prov_store[out_norm] = provenance_root
        job["output_provenance"] = prov_store
        snow_summary = summarize_snow_log(audit)
        if not snow_summary["pass"]:
            errors.append({"id": "snow_summary", "code": "snow_gate_failed", "message": "snow_summary.pass=false（雪花场景门禁不一致）", "details": snow_summary["mismatches"]})
        # snow-audit.jsonl: append one JSON line per processed image
        try:
            with (bdir / "snow-audit.jsonl").open("a", encoding="utf-8") as fh:
                for a in audit:
                    fh.write(json.dumps(a, ensure_ascii=False) + "\n")
        except OSError:
            pass

        if cancelled:
            slug = out_norm.replace("/", "_")
            report_path = bdir / f"final-report-{slug}-partial.json"
            job["status"] = "approved"  # cancelled/partial never becomes completed
        elif partial:
            slug = out_norm.replace("/", "_")
            report_path = bdir / f"final-report-{slug}-partial.json"
            job["status"] = "approved"
        else:
            report_path = bdir / "final-report.json"
            all_ok = not errors and len(completed) == len(target_images)
            job["status"] = "completed" if all_ok else "completed_with_errors"
            job["final_report"] = str(report_path.resolve())
        job["last_report"] = str(report_path.resolve())

        full_resolution = bool(reports) and all(
            r.get("status") in ("ok", "reused") and r.get("original_dimensions") == r.get("output_dimensions")
            for r in reports
        )
        report = {
            "version": 1,
            "batch_id": job["batch_id"],
            "proposal_run_id": job.get("proposal_run_id"),
            "scheme_id": scheme_id,
            "snow_scheme_id": snow_id,
            "output_format": output_format,
            "output_size_policy": OUTPUT_SIZE_POLICY,
            "export_max_side": export_max_side,
            "full_resolution": bool(full_resolution),
            "out_dir": out_norm,
            "output_dir": str(out_root.resolve()),
            "partial": bool(partial),
            "cancelled": bool(cancelled),
            "resume": bool(req.get("resume")),
            "only": sorted(selected_only) if selected_only else None,
            "generated_at": iso_now(),
            "approval_token_sha256": token_sha,
            "manifest_sha256": cur_manifest_sha,
            "proposals_sha256": cur_proposals_sha,
            "images": reports,
            "completed": completed,
            "remaining": remaining,
            "errors": errors,
            "snow_audit": audit,
            "snow_summary": snow_summary,
            "counts": {
                "total": len(target_images),
                "completed": len(completed),
                "reused": sum(1 for r in reports if r.get("reused")),
                "rendered": sum(1 for r in reports if r.get("status") == "ok"),
                "errors": len(errors),
            },
        }
        atomic_write_json(report_path, report)
        G.save_job(bdir, job)
        try:
            cancel_flag.unlink(missing_ok=True)
        except OSError:
            pass

        if cancelled:
            raise EngineError(
                "batch_cancelled",
                "批量任务在安全阶段边界被取消（CANCEL.requested）；已完成部分已落盘，状态保持 approved，可 resume 继续",
                details={"report_path": str(report_path.resolve()), "completed": completed, "remaining": remaining, "counts": report["counts"]},
                state=G.batch_state(job),
            )
        return {
            "data": {
                "batch_id": job["batch_id"],
                "status": job["status"],
                "batch_dir": str(bdir),
                "out_dir": out_norm,
                "output_dir": str(out_root.resolve()),
                "report_path": str(report_path.resolve()),
                "partial": bool(partial),
                "cancelled": False,
                "counts": report["counts"],
                "snow_summary": snow_summary,
                "output_size_policy": OUTPUT_SIZE_POLICY,
                "export_max_side": export_max_side,
                "full_resolution": bool(full_resolution),
                "errors": errors,
                "ready_for_partial": bool(partial),
            },
            "artifacts": {"report": str(report_path.resolve()), "output_dir": str(out_root.resolve())},
            "state": G.batch_state(job),
        }


def status_batch(batch_dir: str, req: dict[str, Any], cfg: dict[str, Any] | None = None) -> dict[str, Any]:
    cfg = cfg or config.load_config()
    bdir = G.resolve_batch_dir(batch_dir, cfg, create=False)
    job = G.load_job(bdir)
    token = job.get("approval_token")
    pub = copy.deepcopy(job)
    pub.pop("approval_token", None)
    pub["approval_token_sha256"] = _sha256_text(token) if token else None
    snow_summary = None
    final_report = job.get("final_report")
    report_src = Path(final_report) if final_report else None
    if report_src is None:
        lr = job.get("last_report")
        if lr and Path(lr).is_file():
            report_src = Path(lr)
    if report_src is not None and report_src.is_file():
        try:
            rep = json.loads(report_src.read_text(encoding="utf-8"))
            snow_summary = rep.get("snow_summary")
            pub["last_report_summary"] = {
                "path": str(report_src),
                "partial": rep.get("partial"),
                "cancelled": rep.get("cancelled"),
                "counts": rep.get("counts"),
                "generated_at": rep.get("generated_at"),
            }
        except Exception:
            pass
    pub["snow_summary"] = snow_summary
    return {"data": pub, "state": G.batch_state(job)}


def cancel_batch(batch_dir: str, req: dict[str, Any], cfg: dict[str, Any] | None = None) -> dict[str, Any]:
    cfg = cfg or config.load_config()
    bdir = G.resolve_batch_dir(batch_dir, cfg, create=False)
    with G.batch_guard(bdir, "batch.cancel"):
        job = G.load_job(bdir)
        flag = bdir / "CANCEL.requested"
        atomic_write_text(flag, iso_now())
        return {
            "data": {"batch_id": job["batch_id"], "status": job["status"], "cancel_requested": True, "flag_file": str(flag)},
            "state": G.batch_state(job),
        }
