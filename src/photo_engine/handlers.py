"""Command handlers for the unified bus (Phase 1: state machine + validation; pixel pipeline is wired in Phase 2).

Each handler receives the validated request dict and ctx, and returns a dict with any of:
data / metrics / artifacts / state / clamped / warnings.
"""
from __future__ import annotations

import copy
import logging
import math
import uuid
from contextlib import contextmanager
from pathlib import Path
from typing import Any, Iterator

from . import config, schemas
from .bootstrap import active_contour_preset, external_modules, is_p5_installed
from .editstack import EditStack, deep_merge
from .errors import EngineError
from .export import exporter as exporter_mod
from .batch import approvals as batch_approvals
from .batch import proposals as batch_proposals
from .paths import (
    assert_path_not_protected,
    projects_root,
    read_skill_tool_config,
    validate_output_dir,
    validate_source_image,
)
from .pipeline import analyze as analyze_mod
from .pipeline import masks as masks_mod
from .pipeline import render as render_mod
from .pipeline.decode import prepare_working_image
from .presets import BUILTIN_PRESETS, list_presets, resolve_preset_planned_grade
from .project import (
    Project,
    ProjectStore,
    call_render_preview_hook,
    empty_state_summary,
    new_project_state,
    project_state_summary,
)
from .ranges import GRADE_NUMERIC_RANGES, NEUTRAL_GRADE_WARNING
from .schemas import (
    assemble_planned_grade,
    base_planned_for_color,
    build_schema_get,
    default_snow_config,
    normalize_retouch_overrides,
    validate_contour_preset,
    validate_planned_grade_external,
    validate_snow_config,
)
from .store import canonical_sha256, iso_now, sha256_file
from .tokens import project_write_guard, verify_expected_token
from .version import __version__

logger = logging.getLogger("photo_engine.handlers")

_STORE = ProjectStore()


def store() -> ProjectStore:
    return _STORE


# ------------------------------------------------------------------------------- helpers


def _summary(project: Project) -> dict[str, Any]:
    return project_state_summary(project)


@contextmanager
def _guarded(project_id: str, command: str, expected_state_token: str | None) -> Iterator[tuple[Project, list[str]]]:
    """Load -> non-blocking guard -> reload inside guard -> verify token. Yields (project, warnings)."""
    pre = _STORE.load(project_id)
    with project_write_guard(str(pre.project_dir), pre.busy_lock_path(), command):
        project = _STORE.load(project_id)
        warnings = project.take_warnings()
        verify_expected_token(expected_state_token, project.state_token(), _summary(project))
        yield project, warnings


def _clamp01(value: float) -> tuple[float, bool]:
    applied = min(1.0, max(0.0, float(value)))
    return applied, applied != float(value)


def _strength(value: Any, *, default: float = 1.0, key: str = "strength") -> tuple[float, dict | None]:
    if value is None:
        return float(default), None
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(float(value)):
        raise EngineError("validation_error", f"{key} 必须是有限数值", details={"errors": [{"loc": [key], "msg": "not a finite number", "type": "number_type"}]})
    requested = float(value)
    applied, clamped_flag = _clamp01(requested)
    if clamped_flag:
        return applied, {"key": key, "requested": requested, "applied": applied, "min": 0.0, "max": 1.0}
    return applied, None


def _merge_render(render: dict[str, Any], state: dict[str, Any], extra: dict[str, Any] | None = None) -> dict[str, Any]:
    out: dict[str, Any] = {
        "data": dict(extra or {}),
        "metrics": render.get("metrics") or {},
        "artifacts": render.get("artifacts") or {},
        "state": state,
        "warnings": list(render.get("warnings") or []),
        "clamped": [],
    }
    if isinstance(render.get("data"), dict):
        out["data"].update(render["data"])
    return out


# ------------------------------------------------------------------------------- meta


def handle_engine_health(req: dict, ctx: dict) -> dict:
    import platform

    out: dict[str, Any] = {
        "engine_version": __version__,
        "python": platform.python_version(),
        "platform": platform.platform(),
        "external_modules_loaded": False,
        "p5_installed": is_p5_installed(),
        "active_contour_preset": active_contour_preset() if is_p5_installed() else None,
        "exiftool": {"ready": False},
        "active_projects": len({p.project_id for _, p in _STORE.cache.values()}),
        "busy": [],
    }
    ext = None
    try:
        ext = external_modules()
        out["external_modules_loaded"] = True
    except Exception as exc:
        out["external_modules_error"] = f"{type(exc).__name__}: {exc}"
    if ext is not None:
        try:
            out["exiftool"] = {
                "ready": True,
                "version": ext.metadata_engine.exiftool_version(),
                "path": str(ext.metadata_engine.find_exiftool()),
            }
        except Exception as exc:
            out["exiftool"] = {"ready": False, "error": str(exc)}
    tool_paths = read_skill_tool_config(config.load_config())
    out["darktable_cli"] = {"path": tool_paths["darktable_cli"], "exists": Path(tool_paths["darktable_cli"]).is_file()}
    tool_home = Path(tool_paths["tool_home"])
    out["tool_home"] = {"path": str(tool_home), "exists": tool_home.is_dir()}
    out["models_dir"] = {"path": str(tool_home / "models"), "exists": (tool_home / "models").is_dir()}
    out["cpu_only"] = config.cpu_only()
    if req.get("deep"):
        if ext is None:
            out["doctor"] = {"error": "external modules not loaded"}
        else:
            try:
                out["doctor"] = ext.photo_workflow.doctor()
            except Exception as exc:
                out["doctor"] = {"error": f"{type(exc).__name__}: {exc}"}
    return {"data": out}


def handle_schema_get(req: dict, ctx: dict) -> dict:
    return {"data": build_schema_get(req.get("command"))}


def handle_presets_list(req: dict, ctx: dict) -> dict:
    return {"data": {"presets": list_presets(), "count": len(BUILTIN_PRESETS)}}


# ---------------------------------------------------------------------------- project


def handle_project_open(req: dict, ctx: dict) -> dict:
    cfg = config.load_config()
    source = validate_source_image(req["source_path"], cfg)
    source_sha = sha256_file(source)
    metadata_path = (
        validate_source_image(req["metadata_source_path"], cfg)
        if req.get("metadata_source_path")
        else None
    )
    pid = req.get("project_id") or f"p_{source_sha[:8]}_{uuid.uuid4().hex[:6]}"
    warnings: list[str] = []
    root_arg = req.get("project_root")
    if root_arg:
        root = Path(root_arg).expanduser().resolve(strict=False)
        assert_path_not_protected(root, cfg, "project_dir")
        root.mkdir(parents=True, exist_ok=True)
    else:
        root = projects_root()
        root.mkdir(parents=True, exist_ok=True)
    project_dir = root / pid

    state_path = project_dir / "state.json"
    if state_path.is_file() or (project_dir / "state.json.bak").is_file():
        existing = _STORE.load_dir(project_dir)
        if existing.source_sha256 != source_sha:
            raise EngineError(
                "validation_error",
                "目标项目目录已存在且源文件 SHA-256 不一致，拒绝覆盖已有项目",
                details={"project_id": pid, "project_dir": str(project_dir)},
            )
        existing_meta = existing.state.get("metadata_source_path")
        if metadata_path is not None:
            if existing_meta is None:
                existing.state["metadata_source_path"] = str(metadata_path)
                _STORE.save(existing)
            elif Path(str(existing_meta)).resolve() != metadata_path:
                raise EngineError(
                    "validation_error",
                    "已有项目的 metadata_source_path 与本次请求不一致，拒绝覆盖",
                    details={"existing_metadata_source_path": str(existing_meta), "requested": str(metadata_path)},
                )
        warnings = existing.take_warnings() + ["opened_existing_project"]
        render = call_render_preview_hook(existing, None, True)
        data = {
            "project_id": pid,
            "source_sha256": source_sha,
            "original_dimensions": existing.state.get("original_dimensions"),
            "stored_dimensions": existing.state.get("stored_dimensions"),
            "working_dimensions": existing.state.get("working_dimensions"),
            "scene": existing.state.get("scene", "unknown"),
            "project_root": str(root),
            "project_dir": str(project_dir),
            "working_cache_path": existing.state.get("working_cache_path"),
            "metadata_source_path": existing.state.get("metadata_source_path"),
            "reopened": True,
        }
        result = _merge_render(render, _summary(existing), data)
        result["warnings"] = warnings + result["warnings"]
        return result

    if project_dir.exists() and any(project_dir.iterdir()):
        raise EngineError(
            "validation_error",
            f"目标项目目录非空且不是本引擎项目，拒绝覆盖：{project_dir}",
            details={"project_id": pid, "project_dir": str(project_dir)},
        )
    project_dir.mkdir(parents=True, exist_ok=True)
    with project_write_guard(str(project_dir), project_dir / "BUSY.lock", "project.open"):
        state = new_project_state(
            pid,
            str(source),
            source_sha,
            scene=req.get("scene", "unknown"),
            max_working_side=int(req.get("max_working_side", 6000)),
        )
        project = Project(state, project_dir)
        try:
            decode_info = prepare_working_image(source, project_dir, int(req.get("max_working_side", 6000)))
        except Exception:
            _STORE.evict(pid)
            raise
        state["working_cache_path"] = decode_info["working_cache_path"]
        state["working_dimensions"] = decode_info["working_dimensions"]
        state["original_dimensions"] = decode_info["original_dimensions"]
        state["stored_dimensions"] = decode_info.get("stored_dimensions")
        state["decode_backend"] = decode_info.get("decode_backend")
        state["metadata_source_path"] = str(metadata_path) if metadata_path else None
        _STORE.create(project)

    warnings.extend(project.take_warnings())
    render = call_render_preview_hook(project, None, True)
    data = {
        "project_id": pid,
        "source_sha256": source_sha,
        "original_dimensions": project.state.get("original_dimensions"),
        "stored_dimensions": project.state.get("stored_dimensions"),
        "working_dimensions": project.state.get("working_dimensions"),
        "scene": project.state.get("scene", "unknown"),
        "project_root": str(root),
        "project_dir": str(project_dir),
        "working_cache_path": project.state.get("working_cache_path"),
        "metadata_source_path": project.state.get("metadata_source_path"),
        "reopened": False,
    }
    result = _merge_render(render, _summary(project), data)
    result["warnings"] = warnings + result["warnings"]
    return result


def handle_project_get(req: dict, ctx: dict) -> dict:
    project = _STORE.load(req["project_id"])
    warnings = project.take_warnings()
    return {"data": project.public_state(), "state": _summary(project), "warnings": warnings}


def handle_project_list(req: dict, ctx: dict) -> dict:
    projects = _STORE.list_projects()
    return {"data": {"projects": projects, "count": len(projects), "projects_root": str(_STORE.default_root())}, "state": empty_state_summary()}


def handle_project_set_scene(req: dict, ctx: dict) -> dict:
    pid = req["project_id"]
    with _guarded(pid, "project.set_scene", req.get("expected_state_token")) as (project, warnings):
        project.state["scene"] = req["scene"]
        project.state["scene_source"] = "external_ai"
        project.state["scene_reason"] = str(req.get("reason") or "")
        _STORE.save(project)
        render = call_render_preview_hook(project, None, True)
        result = _merge_render(
            render,
            _summary(project),
            {"project_id": pid, "scene": project.state["scene"], "scene_source": "external_ai", "scene_reason": project.state["scene_reason"]},
        )
        result["warnings"] = warnings + result["warnings"]
    return result


def handle_project_close(req: dict, ctx: dict) -> dict:
    pid = req["project_id"]
    delete_files = bool(req.get("delete_files"))
    confirm = bool(req.get("confirm"))
    if delete_files and not confirm:
        raise EngineError("validation_error", "delete_files=true 需要同时传 confirm=true", details={"delete_files": True, "confirm": confirm})
    project = _STORE.load(pid)
    state_before = _summary(project)
    with project_write_guard(str(project.project_dir), project.busy_lock_path(), "project.close"):
        project = _STORE.load(pid)
        verify_expected_token(req.get("expected_state_token"), project.state_token(), _summary(project))
        _STORE.evict(pid)
    deleted = False
    if delete_files:
        _STORE.delete_files(project)
        deleted = True
    return {
        "data": {"project_id": pid, "closed": True, "deleted": deleted},
        "state": empty_state_summary() if deleted else state_before,
    }


def handle_image_analyze(req: dict, ctx: dict) -> dict:
    project = _STORE.load(req["project_id"])
    warnings = project.take_warnings()
    res = analyze_mod.analyze_project(project, use_current_stack=bool(req.get("use_current_stack", True)))
    res["warnings"] = warnings + list(res.get("warnings") or [])
    res["state"] = _summary(project)
    return res


# --------------------------------------------------------------------------- editstack


def _editstack_view(project: Project) -> dict:
    view = project.stack_view()
    view["state_token"] = project.state_token()
    view["revision"] = int(project.state.get("revision", 0))
    return view


def handle_editstack_get(req: dict, ctx: dict) -> dict:
    project = _STORE.load(req["project_id"])
    warnings = project.take_warnings()
    return {"data": _editstack_view(project), "state": _summary(project), "warnings": warnings}


def _handle_history(req: dict, ctx: dict, direction: str) -> dict:
    pid = req["project_id"]
    cmd = f"editstack.{direction}"
    with _guarded(pid, cmd, req.get("expected_state_token")) as (project, warnings):
        stack = project.stack()
        warning = stack.undo(int(req.get("steps", 1))) if direction == "undo" else stack.redo(int(req.get("steps", 1)))
        project.sync_stack(stack)
        _STORE.save(project)
        render = call_render_preview_hook(project, req.get("max_side"), True)
        if warning:
            warnings.append(warning)
        result = _merge_render(
            render, _summary(project), {"project_id": pid, "direction": direction, "steps": int(req.get("steps", 1)), "cursor": stack.active["cursor"]}
        )
        result["warnings"] = warnings + result["warnings"]
    return result


def handle_editstack_undo(req: dict, ctx: dict) -> dict:
    return _handle_history(req, ctx, "undo")


def handle_editstack_redo(req: dict, ctx: dict) -> dict:
    return _handle_history(req, ctx, "redo")


def handle_editstack_branch(req: dict, ctx: dict) -> dict:
    pid = req["project_id"]
    action = req.get("action")
    if action == "list":
        project = _STORE.load(pid)
        return {"data": {"project_id": pid, "branches": project.stack().branch_list(), "active_branch": project.state["active_branch"]}, "state": _summary(project)}
    name = req.get("name")
    if not name:
        raise EngineError("validation_error", f"editstack.branch action={action} 需要 name", details={"action": action})
    with _guarded(pid, "editstack.branch", req.get("expected_state_token")) as (project, warnings):
        stack = project.stack()
        if action == "create":
            stack.branch_create(name)
            label = f"create branch {name}"
        elif action == "switch":
            stack.branch_switch(name)
            label = f"switch branch {name}"
        elif action == "delete":
            stack.branch_delete(name)
            label = f"delete branch {name}"
        else:  # pragma: no cover - pydantic Literal guards this
            raise EngineError("validation_error", f"未知 branch action：{action}")
        project.sync_stack(stack)
        _STORE.save(project)
        render = call_render_preview_hook(project, None, True)
        result = _merge_render(render, _summary(project), {"project_id": pid, "action": action, "name": name, "active_branch": stack.active_branch, "branches": stack.branch_list()})
        result["warnings"] = warnings + result["warnings"]
    return result


def handle_editstack_set_strength(req: dict, ctx: dict) -> dict:
    pid = req["project_id"]
    with _guarded(pid, "editstack.set_strength", req.get("expected_state_token")) as (project, warnings):
        stack = project.stack()
        clamp = stack.set_strength(req["op_id"], req["strength"])
        project.sync_stack(stack)
        _STORE.save(project)
        render = call_render_preview_hook(project, req.get("max_side"), True)
        result = _merge_render(render, _summary(project), {"project_id": pid, "op_id": req["op_id"], "strength": float(stack.find_op(req["op_id"])[0].get("strength", 1.0))})
        result["warnings"] = warnings + result["warnings"]
        result["clamped"] = [clamp] if clamp else []
    return result


def handle_editstack_toggle(req: dict, ctx: dict) -> dict:
    pid = req["project_id"]
    with _guarded(pid, "editstack.toggle", req.get("expected_state_token")) as (project, warnings):
        stack = project.stack()
        op = stack.toggle(req["op_id"], req["enabled"])
        project.sync_stack(stack)
        _STORE.save(project)
        render = call_render_preview_hook(project, req.get("max_side"), True)
        result = _merge_render(render, _summary(project), {"project_id": pid, "op_id": req["op_id"], "enabled": bool(op.get("enabled"))})
        result["warnings"] = warnings + result["warnings"]
    return result


def handle_editstack_reset(req: dict, ctx: dict) -> dict:
    pid = req["project_id"]
    with _guarded(pid, "editstack.reset", req.get("expected_state_token")) as (project, warnings):
        stack = project.stack()
        stack.reset(bool(req.get("confirm")))
        project.sync_stack(stack)
        _STORE.save(project)
        render = call_render_preview_hook(project, req.get("max_side"), True)
        result = _merge_render(render, _summary(project), {"project_id": pid, "reset": True, "active_branch": stack.active_branch})
        result["warnings"] = warnings + result["warnings"]
    return result


# ------------------------------------------------------------------------ object masks


def _require_nonempty_masks(req: dict) -> None:
    has_boxes = bool(req.get("boxes_norm"))
    has_polys = bool(req.get("polygons_norm"))
    has_path = bool(req.get("mask_path"))
    if sum([has_boxes, has_polys, has_path]) != 1:
        raise EngineError(
            "validation_error",
            "object.prepare_masks 需要且只能提供 boxes_norm / polygons_norm / mask_path 三者之一",
            details={"boxes_norm": has_boxes, "polygons_norm": has_polys, "mask_path": has_path},
        )


def handle_object_prepare_masks(req: dict, ctx: dict) -> dict:
    _require_nonempty_masks(req)
    pid = req["project_id"]
    with _guarded(pid, "object.prepare_masks", req.get("expected_state_token")) as (project, warnings):
        res = masks_mod.prepare_masks_for_project(project, req)
        item = res["item"]
        project.add_cleanup_item(item)
        _STORE.save(project)
        result = {
            "data": {
                "project_id": pid,
                "cleanup_id": item["id"],
                "mask_sha256": item["mask_sha256"],
                "mask_path": str(project.project_dir / item["mask_path"]),
                "approved": False,
                "cleanup_item": item,
                "mask_pixels": item["mask_pixels"],
                "dilate_px": item.get("dilate_px"),
                "mask_overlay": res["mask_overlay"],
            },
            "artifacts": {"mask_overlay": res["mask_overlay"]},
            "state": _summary(project),
            "warnings": list(warnings) + list(res.get("warnings") or []),
        }
    return result


def handle_object_approve_masks(req: dict, ctx: dict) -> dict:
    pid = req["project_id"]
    with _guarded(pid, "object.approve_masks", req.get("expected_state_token")) as (project, warnings):
        ids = list(req.get("cleanup_ids") or [])
        missing = [cid for cid in ids if project.find_cleanup_item(cid) is None]
        if missing:
            raise EngineError("validation_error", f"cleanup_ids 不存在：{missing}", details={"missing": missing})
        for cid in ids:
            project.find_cleanup_item(cid)["approved"] = bool(req.get("approved", True))
        _STORE.save(project)
        result = {
            "data": {
                "project_id": pid,
                "approved": bool(req.get("approved", True)),
                "cleanup_ids": ids,
                "cleanup_items": project.state.get("cleanup_items", []),
            },
            "state": _summary(project),
            "warnings": warnings,
        }
    return result


def _resolve_cleanup_ids(project: Project, ids: list[str] | None, *, require_approved: bool) -> list[str]:
    items = project.state.get("cleanup_items", [])
    if ids is None:
        ids = [it["id"] for it in items if it.get("approved")]
    ids = [str(x) for x in (ids or [])]
    if not ids:
        raise EngineError(
            "validation_error",
            "没有可用的 cleanup_ids（请先 object.prepare_masks 并 object.approve_masks）",
            details={"cleanup_ids": ids},
        )
    for cid in ids:
        item = project.find_cleanup_item(cid)
        if item is None:
            raise EngineError("validation_error", f"cleanup_id 不存在：{cid}", details={"cleanup_id": cid})
        if require_approved and not item.get("approved"):
            raise EngineError(
                "approval_required",
                f"蒙版 {cid} 尚未 approved=true：请先用视觉确认 mask_overlay 并调用 object.approve_masks",
                details={"cleanup_id": cid, "approved": bool(item.get("approved"))},
                state=_summary(project),
            )
    return ids


def handle_object_apply_cleanup(req: dict, ctx: dict) -> dict:
    pid = req["project_id"]
    trial = bool(req.get("trial"))
    strength, clamp_rec = _strength(req.get("strength"), default=1.0)
    if trial:
        project = _STORE.load(pid)
        warnings = project.take_warnings()
        verify_expected_token(req.get("expected_state_token"), project.state_token(), _summary(project))
        ids = _resolve_cleanup_ids(project, req.get("cleanup_ids"), require_approved=False)
        temp_state = copy.deepcopy(project.state)
        temp = Project(temp_state, project.project_dir)
        stack = temp.stack()
        op = stack.push_op("cleanup", "试算清理", {"cleanup_ids": ids}, strength=strength)
        temp.sync_stack(stack)
        render = render_mod.render_project(
            temp,
            max_side=int(req.get("max_side") or config.preview_default_max_side()),
            include_snow=True,
            enforce_color_gate=False,
            tag="trial_cleanup",
            right_label="清理试算预览",
        )
        result = _merge_render(
            render,
            _summary(project),
            {"project_id": pid, "trial": True, "op_id": op["op_id"], "cleanup_ids": ids, "committed": False, "strength": strength},
        )
        result["warnings"] = warnings + result["warnings"]
        result["clamped"] = [clamp_rec] if clamp_rec else []
        return result

    with _guarded(pid, "object.apply_cleanup", req.get("expected_state_token")) as (project, warnings):
        ids = _resolve_cleanup_ids(project, req.get("cleanup_ids"), require_approved=True)
        snapshot = copy.deepcopy(project.state)
        stack = project.stack()
        op = stack.push_op("cleanup", str(req.get("label") or "Big-LaMa 清理"), {"cleanup_ids": ids}, strength=strength)
        project.sync_stack(stack)
        try:
            render = render_mod.render_project(
                project,
                max_side=int(req.get("max_side") or config.preview_default_max_side()),
                include_snow=True,
                enforce_color_gate=False,
            )
        except Exception:
            project.state = snapshot
            raise
        _STORE.save(project)
        result = _merge_render(
            render,
            _summary(project),
            {"project_id": pid, "trial": False, "op_id": op["op_id"], "cleanup_ids": ids, "strength": strength, "committed": True},
        )
        result["warnings"] = warnings + result["warnings"]
        result["clamped"] = [clamp_rec] if clamp_rec else []
    return result


# ------------------------------------------------------------------ pixel-ish commands


def handle_portrait_retouch(req: dict, ctx: dict) -> dict:
    pid = req["project_id"]
    with _guarded(pid, "portrait.retouch", req.get("expected_state_token")) as (project, warnings):
        params = normalize_retouch_overrides(req.get("params") or {})
        preset = validate_contour_preset(req.get("contour_preset"))
        strength, clamp_rec = _strength(req.get("strength"), default=1.0)
        snapshot = copy.deepcopy(project.state)
        stack = project.stack()
        effective = [op for op in stack.active_ops() if op.get("kind") == "retouch" and op.get("enabled", True)]
        label = str(req.get("label") or f"P6S 原生修容·{preset}")
        if req.get("mode", "replace") == "replace" and effective:
            op = effective[-1]
            op["params"] = {"params": params, "contour_preset": preset}
            op["strength"] = strength
            op["label"] = label
            op["enabled"] = True
        else:
            op = stack.push_op("retouch", label=label, params={"params": params, "contour_preset": preset}, strength=strength)
        project.sync_stack(stack)
        try:
            render = render_mod.render_project(
                project,
                max_side=int(req.get("max_side") or config.preview_default_max_side()),
                include_snow=True,
                enforce_color_gate=False,
            )
        except Exception:
            project.state = snapshot
            raise
        _STORE.save(project)
        result = _merge_render(
            render,
            _summary(project),
            {"project_id": pid, "op_id": op["op_id"], "contour_preset": preset, "retouch_params": params, "mode": req.get("mode", "replace")},
        )
        result["warnings"] = warnings + result["warnings"]
        result["clamped"] = [clamp_rec] if clamp_rec else []
    return result


def handle_color_apply(req: dict, ctx: dict) -> dict:
    pid = req["project_id"]
    with _guarded(pid, "color.apply", req.get("expected_state_token")) as (project, warnings):
        stack = project.stack()
        view = stack.effective_stack_view()
        base = base_planned_for_color(req.get("mode", "merge"), req.get("preset_id"), view.get("color"))
        planned, clamped, warnings_c = assemble_planned_grade(base, req)
        warnings.extend(warnings_c)
        effective = [op for op in stack.active_ops() if op.get("kind") == "color" and op.get("enabled", True)]
        default_strength = float(effective[-1].get("strength", 1.0)) if effective else 1.0
        strength, clamp_rec = _strength(req.get("strength"), default=default_strength)
        if clamp_rec:
            clamped.append(clamp_rec)
        label = str(req.get("label") or (f"调色·{req['preset_id']}" if req.get("preset_id") else "调色"))
        snapshot = copy.deepcopy(project.state)
        if effective:
            op = effective[-1]
            op["params"] = planned
            op["strength"] = strength
            op["label"] = label
            op["enabled"] = True
        else:
            op = stack.push_op("color", label=label, params=planned, strength=strength)
        project.sync_stack(stack)
        try:
            render = render_mod.render_project(
                project,
                max_side=int(req.get("max_side") or config.preview_default_max_side()),
                include_snow=True,
                enforce_color_gate=True,
                allow_color_gate_override=bool(req.get("override_quality_gate")),
            )
        except Exception:
            project.state = snapshot
            raise
        _STORE.save(project)
        result = _merge_render(
            render,
            _summary(project),
            {
                "project_id": pid,
                "op_id": op["op_id"],
                "preset_id": req.get("preset_id"),
                "planned_grade": planned,
                "strength": strength,
                "mode": req.get("mode", "merge"),
                "override_quality_gate": bool(req.get("override_quality_gate")),
            },
        )
        result["warnings"] = warnings + result["warnings"]
        result["clamped"] = clamped
    return result


def handle_color_grade(req: dict, ctx: dict) -> dict:
    pid = req["project_id"]
    project = _STORE.load(pid)
    warnings = project.take_warnings()
    stack = project.stack()
    view = stack.effective_stack_view()
    base = base_planned_for_color(req.get("mode", "merge"), req.get("preset_id"), view.get("color"))
    planned, clamped, warnings_c = assemble_planned_grade(base, req)
    warnings.extend(warnings_c)
    strength, clamp_rec = _strength(req.get("strength"), default=float(view.get("color_strength", 1.0)))
    if clamp_rec:
        clamped.append(clamp_rec)
    # Trial renders never mutate state_token.  Include every normalized trial input (and the
    # assembled planned grade) so two different trial grades at the same token can never share
    # a preview/comparison/detail path and overwrite each other.
    trial_key = canonical_sha256(
        {
            "preset_id": req.get("preset_id"),
            "grade": req.get("grade") or {},
            "grade_delta": req.get("grade_delta") or {},
            "regions": req.get("regions") or {},
            "regions_delta": req.get("regions_delta") or {},
            "mode": req.get("mode", "merge"),
            "strength": strength,
            "planned": planned,
        }
    )
    render = render_mod.render_project(
        project,
        max_side=int(req.get("max_side") or config.preview_default_max_side()),
        include_snow=True,
        color_override=planned,
        color_strength_override=strength,
        enforce_color_gate=False,
        tag="trial",
        right_label="调色试算预览",
        trial_key=trial_key,
    )
    result = _merge_render(
        render,
        _summary(project),
        {
            "project_id": pid,
            "trial": True,
            "planned_grade": planned,
            "preset_id": req.get("preset_id"),
            "strength": strength,
            "mode": req.get("mode", "merge"),
            "committed": False,
        },
    )
    result["warnings"] = warnings + result["warnings"]
    result["clamped"] = clamped
    return result


def handle_snow_apply(req: dict, ctx: dict) -> dict:
    pid = req["project_id"]
    with _guarded(pid, "snow.apply", req.get("expected_state_token")) as (project, warnings):
        merged_input = dict(config.snow_defaults())
        merged_input.update(req.get("snow") or {})
        snow_cfg = validate_snow_config(merged_input)
        strength, clamp_rec = _strength(req.get("strength"), default=1.0)
        snapshot = copy.deepcopy(project.state)
        stack = project.stack()
        effective = [op for op in stack.active_ops() if op.get("kind") == "snow" and op.get("enabled", True)]
        label = str(req.get("label") or "雪花")
        if effective:
            op = effective[-1]
            op["params"] = snow_cfg
            op["strength"] = strength
            op["label"] = label
            op["enabled"] = True
        else:
            op = stack.push_op("snow", label=label, params=snow_cfg, strength=strength)
        project.sync_stack(stack)
        try:
            render = render_mod.render_project(
                project,
                max_side=int(req.get("max_side") or config.preview_default_max_side()),
                include_snow=True,
                enforce_color_gate=False,
            )
        except Exception:
            project.state = snapshot
            raise
        _STORE.save(project)
        result = _merge_render(
            render,
            _summary(project),
            {"project_id": pid, "op_id": op["op_id"], "snow": snow_cfg, "strength": strength, "snow_report": result_snow_report(render)},
        )
        result["warnings"] = warnings + result["warnings"]
        result["clamped"] = [clamp_rec] if clamp_rec else []
    return result


def result_snow_report(render: dict) -> dict:
    return dict((render.get("metrics") or {}).get("snow_report") or {})


def handle_render_preview(req: dict, ctx: dict) -> dict:
    project = _STORE.load(req["project_id"])
    with project_write_guard(str(project.project_dir), project.busy_lock_path(), "render.preview"):
        project = _STORE.load(req["project_id"])
        warnings = project.take_warnings()
        ms = req.get("max_side") or config.preview_default_max_side()
        render = render_mod.render_project(
            project,
            max_side=int(ms),
            include_snow=bool(req.get("include_snow", True)),
            enforce_color_gate=False,
        )
        result = _merge_render(render, _summary(project), {"project_id": project.project_id})
        result["warnings"] = warnings + result["warnings"]
    return result


def handle_export_image(req: dict, ctx: dict) -> dict:
    pid = req["project_id"]
    project = _STORE.load(pid)
    with project_write_guard(str(project.project_dir), project.busy_lock_path(), "export.image"):
        project = _STORE.load(pid)
        warnings = project.take_warnings()
        verify_expected_token(req.get("expected_state_token"), project.state_token(), _summary(project))
        res = exporter_mod.export_project_image(project, req)
        res["warnings"] = warnings + list(res.get("warnings") or [])
        res["state"] = _summary(project)
    return res


# ----------------------------------------------------------------------------- batch


def handle_batch_propose(req: dict, ctx: dict) -> dict:
    return batch_proposals.propose_batch(req["batch_dir"], req, config.load_config())


def handle_batch_deliver_previews(req: dict, ctx: dict) -> dict:
    return batch_approvals.deliver_previews(req["batch_dir"], req)


def handle_batch_approve(req: dict, ctx: dict) -> dict:
    return batch_approvals.approve_batch(req["batch_dir"], req)


def handle_batch_finalize(req: dict, ctx: dict) -> dict:
    return batch_approvals.finalize_batch(req["batch_dir"], req)


def handle_batch_status(req: dict, ctx: dict) -> dict:
    return batch_approvals.status_batch(req["batch_dir"], req)


def handle_batch_cancel(req: dict, ctx: dict) -> dict:
    return batch_approvals.cancel_batch(req["batch_dir"], req)


def mcp_object_apply_cleanup(payload: dict) -> dict:
    """MCP adapter: approve_ids -> apply_cleanup inside ONE project_write_guard / one state_token.

    approval + cleanup happen atomically for the caller's expected_state_token: if anything fails the
    in-memory state is restored (approved flags are not persisted either).
    """
    pid = payload["project_id"]
    trial = bool(payload.get("trial"))
    approve_ids = [str(x) for x in (payload.get("approve_ids") or [])]
    strength, clamp_rec = _strength(payload.get("strength"), default=1.0)
    project = _STORE.load(pid)
    with project_write_guard(str(project.project_dir), project.busy_lock_path(), "object.apply_cleanup"):
        project = _STORE.load(pid)
        warnings = project.take_warnings()
        verify_expected_token(payload.get("expected_state_token"), project.state_token(), _summary(project))
        for cid in approve_ids:
            if project.find_cleanup_item(cid) is None:
                raise EngineError("validation_error", f"approve_ids 中的 cleanup_id 不存在：{cid}", details={"cleanup_id": cid})
        snapshot = copy.deepcopy(project.state)
        try:
            for cid in approve_ids:
                project.find_cleanup_item(cid)["approved"] = True
            ids = _resolve_cleanup_ids(project, payload.get("cleanup_ids"), require_approved=not trial)
            ms = int(payload.get("max_side") or config.preview_default_max_side())
            if trial:
                temp = Project(copy.deepcopy(project.state), project.project_dir)
                st = temp.stack()
                op = st.push_op("cleanup", "试算清理", {"cleanup_ids": ids}, strength=strength)
                temp.sync_stack(st)
                render = render_mod.render_project(
                    temp, max_side=ms, include_snow=True, enforce_color_gate=False,
                    tag="trial_cleanup", right_label="清理试算预览",
                )
                project.state = snapshot  # trial never persists approvals
                result = _merge_render(
                    render, _summary(project),
                    {"project_id": pid, "trial": True, "op_id": op["op_id"], "cleanup_ids": ids, "committed": False, "strength": strength, "approved_ids": approve_ids},
                )
            else:
                st = project.stack()
                op = st.push_op("cleanup", str(payload.get("label") or "Big-LaMa 清理"), {"cleanup_ids": ids}, strength=strength)
                project.sync_stack(st)
                render = render_mod.render_project(
                    project, max_side=ms, include_snow=True, enforce_color_gate=False,
                )
                _STORE.save(project)
                result = _merge_render(
                    render, _summary(project),
                    {"project_id": pid, "trial": False, "op_id": op["op_id"], "cleanup_ids": ids, "strength": strength, "committed": True, "approved_ids": approve_ids},
                )
        except Exception:
            project.state = snapshot
            raise
        result["warnings"] = warnings + result["warnings"]
        result["clamped"] = [clamp_rec] if clamp_rec else []
    return result


HANDLERS = {
    "engine.health": handle_engine_health,
    "schema.get": handle_schema_get,
    "presets.list": handle_presets_list,
    "project.open": handle_project_open,
    "project.get": handle_project_get,
    "project.list": handle_project_list,
    "project.set_scene": handle_project_set_scene,
    "project.close": handle_project_close,
    "image.analyze": handle_image_analyze,
    "object.prepare_masks": handle_object_prepare_masks,
    "object.approve_masks": handle_object_approve_masks,
    "object.apply_cleanup": handle_object_apply_cleanup,
    "portrait.retouch": handle_portrait_retouch,
    "color.apply": handle_color_apply,
    "color.grade": handle_color_grade,
    "snow.apply": handle_snow_apply,
    "render.preview": handle_render_preview,
    "editstack.get": handle_editstack_get,
    "editstack.undo": handle_editstack_undo,
    "editstack.redo": handle_editstack_redo,
    "editstack.branch": handle_editstack_branch,
    "editstack.set_strength": handle_editstack_set_strength,
    "editstack.toggle": handle_editstack_toggle,
    "editstack.reset": handle_editstack_reset,
    "export.image": handle_export_image,
    "batch.propose": handle_batch_propose,
    "batch.deliver_previews": handle_batch_deliver_previews,
    "batch.approve": handle_batch_approve,
    "batch.finalize": handle_batch_finalize,
    "batch.status": handle_batch_status,
    "batch.cancel": handle_batch_cancel,
}
