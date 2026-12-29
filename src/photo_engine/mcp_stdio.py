"""Zero-dependency MCP stdio server (NDJSON JSON-RPC 2.0, protocols 2024-11-05 / 2025-03-26) for the photo retouch engine.

Modes: --mode local (default, in-process bus after FD-level stdout isolation) | --mode http (forward to daemon).
"""
from __future__ import annotations

import argparse
import copy
import hashlib
import json
import os
import sys
import time
from pathlib import Path
from typing import Any, Literal

from pydantic import Field, ValidationError

from .errors import EngineError
from .schemas import (
    BatchApproveReq,
    BatchDeliverPreviewsReq,
    BatchFinalizeReq,
    BatchProposeReq,
    EngineHealthReq,
    ExportImageReq,
    ImageAnalyzeReq,
    ObjectPrepareMasksReq,
    PortraitRetouchReq,
    ProjectGetReq,
    ProjectOpenReq,
    ProjectSetSceneReq,
    SchemaGetReq,
    SnowApplyReq,
    StrictModel,
    engine_error_from_validation,
)
from .stdout_isolation import StdoutIsolation, install_stdout_isolation  # re-exported per spec
from .version import __version__

INSTRUCTIONS = "AI 视觉大脑调色修图引擎。先用 schema_get 获取参数 Schema，所有改参数的工具调用请先读图分析；修改项目 EditStack 后更新返回的 state_token。"
SUPPORTED_PROTOCOL_VERSIONS = ("2024-11-05", "2025-03-26")
DEFAULT_PROTOCOL_VERSION = "2024-11-05"
CONTENT_TEXT_LIMIT = 24000


class ObjectApplyCleanupArgs(StrictModel):
    project_id: str
    cleanup_ids: list[str] | None = None
    approve_ids: list[str] = Field(default_factory=list)
    trial: bool = False
    strength: float = 1.0
    max_side: int | None = Field(default=None, ge=64, le=30000)
    label: str = ""
    expected_state_token: str | None = None


class ColorApplyArgs(StrictModel):
    project_id: str
    preset_id: str | None = None
    grade: dict[str, Any] = Field(default_factory=dict)
    grade_delta: dict[str, Any] = Field(default_factory=dict)
    regions: dict[str, Any] = Field(default_factory=dict)
    regions_delta: dict[str, Any] = Field(default_factory=dict)
    mode: Literal["merge", "replace"] = "merge"
    strength: float | None = None
    max_side: int | None = Field(default=None, ge=64, le=30000)
    override_quality_gate: bool = False
    label: str = ""
    expected_state_token: str | None = None
    trial: bool = False


class EditstackControlArgs(StrictModel):
    project_id: str
    action: Literal[
        "get", "undo", "redo", "branch_create", "branch_switch", "branch_list", "branch_delete",
        "set_strength", "toggle", "reset", "preview",
    ]
    name: str | None = None
    op_id: str | None = None
    strength: float | None = None
    enabled: bool | None = None
    confirm: bool | None = None
    steps: int | None = Field(default=None, ge=1, le=1000)
    max_side: int | None = Field(default=None, ge=64, le=30000)
    include_snow: bool = True
    expected_state_token: str | None = None


class BatchControlArgs(StrictModel):
    batch_dir: str
    action: Literal["status", "cancel"] = "status"


# name -> (args model, description, direct bus command or None for custom adapters)
TOOL_TABLE: list[tuple[str, type, str, str | None]] = [
    ("engine_health", EngineHealthReq, "引擎健康：版本、外部只读模块与 P5 安装状态、ExifTool/darktable/模型目录、活跃项目（deep=true 才跑模型哈希 doctor）", "engine.health"),
    ("schema_get", SchemaGetReq, "获取全部或指定总线命令的 JSON Schema、数值范围、内置预设与 P5 白名单；改参数前先看 Schema", "schema.get"),
    ("project_open", ProjectOpenReq, "打开单张本地图片创建非破坏项目（受保护目录黑名单拒绝），返回 project_id / state_token / 预览图", "project.open"),
    ("project_get", ProjectGetReq, "取项目完整状态、EditStack、场景、蒙版列表与最新 state_token", "project.get"),
    ("project_set_scene", ProjectSetSceneReq, "外部 AI 看图后设置场景 indoor/outdoor/unknown 与判断依据（需要 expected_state_token）", "project.set_scene"),
    ("image_analyze", ImageAnalyzeReq, "返回亮度百分位/裁切/直方图/色彩分析/皮肤 Lab/人脸框与纯规则建议，用于看图前判断", "image.analyze"),
    ("object_prepare_masks", ObjectPrepareMasksReq, "用 boxes_norm / polygons_norm / mask_path 生成清理候选蒙版与半透明 mask_overlay 确认图（需要 expected_state_token）", "object.prepare_masks"),
    ("object_apply_cleanup", ObjectApplyCleanupArgs, "外部 AI 看过 mask_overlay 确认后一次原子完成 approve_ids 批准 + Big-LaMa 清理入栈；未批准的 cleanup_ids 会被 approval_required 拒绝", None),
    ("portrait_retouch", PortraitRetouchReq, "官方磨皮匀肤 + 白名单 P5 自然曲线轮廓修容（默认 face_slim=0），返回 P5 质量门与面部局部对比图", "portrait.retouch"),
    ("color_apply", ColorApplyArgs, "调色：trial=true 只试算预览不入栈（state_token 不变），trial=false 正式入栈；支持 preset_id/grade/grade_delta/regions/regions_delta", None),
    ("snow_apply", SnowApplyReq, "合成飘雪：仅 outdoor 生效；indoor/unknown 引擎硬门禁强制跳过并返回 snow_report 原因", "snow.apply"),
    ("editstack_control", EditstackControlArgs, "高层编辑栈控制：get/undo/redo/branch_create/branch_switch/branch_list/branch_delete/set_strength/toggle/reset/preview", None),
    ("export_image", ExportImageReq, "全尺寸导出到指定安全输出目录（JPG q95 / TIFF），自动 preserve_metadata + 独立 EXIF/ICC/GPS 复核", "export.image"),
    ("batch_propose", BatchProposeReq, "批量提案：2–4 套方案真实渲染预览、质量门与 CIEDE2000 区分度门禁、生成方案总览与面部统一对比图", "batch.propose"),
    ("batch_deliver_previews", BatchDeliverPreviewsReq, "外部 AI 真实把预览发给用户后记录交付凭证（绑定 manifest/proposals 哈希，不可伪造）", "batch.deliver_previews"),
    ("batch_approve", BatchApproveReq, "用户明确选定后调用：校验交付凭证与全部哈希绑定，写入选定方案并生成 approval_token", "batch.approve"),
    ("batch_finalize", BatchFinalizeReq, "批准后全尺寸批量出片（resume/only/out_dir/output_format），逐张 EXIF 核验、雪花审计与 provenance", "batch.finalize"),
    ("batch_control", BatchControlArgs, "批量控制：action=status 查询状态/进度/报告（屏蔽明文 token）或 action=cancel 写 CANCEL.requested 安全取消", None),
]

TOOL_NAMES: list[str] = [row[0] for row in TOOL_TABLE]
TOOL_MODELS: dict[str, type] = {row[0]: row[1] for row in TOOL_TABLE}
TOOL_DESCRIPTIONS: dict[str, str] = {row[0]: row[2] for row in TOOL_TABLE}
TOOL_BUS: dict[str, str | None] = {row[0]: row[3] for row in TOOL_TABLE}
assert len(TOOL_NAMES) == 18 and len(set(TOOL_NAMES)) == 18


def deref_schema(schema: dict[str, Any]) -> dict[str, Any]:
    """Inline Pydantic $defs/$ref so every MCP inputSchema is self-contained JSON."""
    schema = copy.deepcopy(schema)
    defs = schema.get("$defs") or {}

    def resolve(obj: Any, depth: int = 0) -> Any:
        if depth > 40:
            return obj
        if isinstance(obj, list):
            return [resolve(x, depth + 1) for x in obj]
        if not isinstance(obj, dict):
            return obj
        if "$ref" in obj:
            ref = str(obj["$ref"])
            name = ref.rsplit("/", 1)[-1]
            target = resolve(copy.deepcopy(defs.get(name, {})), depth + 1)
            merged = dict(target) if isinstance(target, dict) else {}
            for k, v in obj.items():
                if k != "$ref":
                    merged[k] = resolve(v, depth + 1)
            return merged
        return {k: resolve(v, depth + 1) for k, v in obj.items() if k != "$defs"}

    out = resolve(schema, 0)
    if not isinstance(out, dict):
        return {"type": "object", "properties": {}}
    out.pop("$defs", None)
    return out


def build_tool_defs() -> list[dict[str, Any]]:
    defs: list[dict[str, Any]] = []
    for name, model, desc, _bus in TOOL_TABLE:
        schema = deref_schema(model.model_json_schema())
        schema["type"] = "object"
        defs.append({"name": name, "description": desc, "inputSchema": schema})
    return defs


TOOL_DEFS: list[dict[str, Any]] = build_tool_defs()


# ----------------------------------------------------------------------------- envelopes


def _error_envelope(command: str, err: EngineError) -> dict[str, Any]:
    from .bus import _envelope

    return _envelope(command, False, error=err.to_dict(), state=err.state)


def _validation_error_envelope(command: str, exc: ValidationError, model: type) -> dict[str, Any]:
    err = engine_error_from_validation(exc, model)
    return _error_envelope(command, err)


def _missing_token_env(command: str) -> dict[str, Any]:
    err = EngineError(
        "validation_error",
        "MCP 通道修改项目状态必须传入 expected_state_token：请先调用 project_get 获取最新 state_token 再重试",
        details={"missing_field": "expected_state_token", "command": command, "how_to_fix": "先调用 project_get 获取 state_token，然后作为 expected_state_token 传入"},
    )
    return _error_envelope(command, err)


def _envelope_from_result(command: str, result: dict[str, Any], elapsed_ms: int) -> dict[str, Any]:
    from .bus import _envelope

    if isinstance(result, dict) and "ok" in result and "jsonrpc" not in result and "engine_version" in result:
        return result  # already a full envelope
    return _envelope(
        command,
        True,
        data=result.get("data"),
        metrics=result.get("metrics"),
        artifacts=result.get("artifacts"),
        state=result.get("state"),
        clamped=result.get("clamped"),
        warnings=result.get("warnings"),
        elapsed_ms=elapsed_ms,
    )


def _invoke_bus(command: str, params: dict[str, Any], mode: str, ctx: dict[str, Any]) -> dict[str, Any]:
    if mode == "http":
        from . import client

        return client.call(command, params)
    from .bus import dispatch

    return dispatch(command, params, ctx=ctx)


def _mcp_token_precheck(command: str, params: dict[str, Any]) -> dict[str, Any] | None:
    """Enforce MCP expected_state_token rule for BOTH local and http mode (daemon ctx is transport=http)."""
    from .bus import COMMANDS

    spec = COMMANDS.get(command)
    if spec is not None and spec.requires_state_token_mcp and not params.get("expected_state_token"):
        return _missing_token_env(command)
    if command == "editstack.branch" and params.get("action") != "list" and not params.get("expected_state_token"):
        return _missing_token_env(command)
    return None


def _run_direct(name: str, req: dict[str, Any], mode: str, ctx: dict[str, Any]) -> dict[str, Any]:
    command = TOOL_BUS[name]
    pre = _mcp_token_precheck(command, req)
    if pre is not None:
        return pre
    try:
        return _invoke_bus(command, req, mode, ctx)
    except EngineError as exc:
        return _error_envelope(command, exc)


def _run_object_apply_cleanup(req: dict[str, Any], mode: str, ctx: dict[str, Any]) -> dict[str, Any]:
    if not req.get("expected_state_token"):
        return _missing_token_env("object.apply_cleanup")
    if mode == "http":
        from . import client

        try:
            # HTTP mode cannot share a process lock across two bus calls; approve first, then apply with the new token.
            tok = req.get("expected_state_token")
            if req.get("approve_ids"):
                first = client.call(
                    "object.approve_masks",
                    {"project_id": req["project_id"], "cleanup_ids": req["approve_ids"], "approved": True, "expected_state_token": tok},
                )
                if not first.get("ok"):
                    return first
                tok = (first.get("state") or {}).get("state_token") or tok
            params = {
                "project_id": req["project_id"],
                "cleanup_ids": req.get("cleanup_ids"),
                "trial": bool(req.get("trial")),
                "strength": req.get("strength", 1.0),
                "max_side": req.get("max_side"),
                "label": req.get("label") or "",
                "expected_state_token": tok,
            }
            return client.call("object.apply_cleanup", params)
        except EngineError as exc:
            return _error_envelope("object.apply_cleanup", exc)
        except Exception as exc:
            return _error_envelope("object.apply_cleanup", EngineError("internal_error", f"{type(exc).__name__}: {exc}"))

    # local mode: atomic approve + apply inside ONE project_write_guard / one token
    from .handlers import mcp_object_apply_cleanup

    t0 = time.perf_counter()
    try:
        result = mcp_object_apply_cleanup(req)
    except EngineError as exc:
        return _error_envelope("object.apply_cleanup", exc)
    except Exception as exc:
        import traceback

        traceback.print_exc(file=sys.stderr)
        return _error_envelope("object.apply_cleanup", EngineError("internal_error", f"{type(exc).__name__}: {exc}"))
    return _envelope_from_result("object.apply_cleanup", result, int((time.perf_counter() - t0) * 1000))


def _run_color_apply(req: dict[str, Any], mode: str, ctx: dict[str, Any]) -> dict[str, Any]:
    trial = bool(req.get("trial"))
    if trial:
        params = {
            k: req[k]
            for k in (
                "project_id", "preset_id", "grade", "grade_delta", "regions", "regions_delta",
                "mode", "strength", "max_side", "override_quality_gate",
            )
        }
        try:
            return _invoke_bus("color.grade", params, mode, ctx)
        except EngineError as exc:
            return _error_envelope("color.grade", exc)
    params = {k: v for k, v in req.items() if k != "trial"}
    return _run_direct("color_apply", params, mode, ctx)


def _run_editstack_control(req: dict[str, Any], mode: str, ctx: dict[str, Any]) -> dict[str, Any]:
    action = req["action"]
    project_id = req["project_id"]
    token = req.get("expected_state_token")
    max_side = req.get("max_side")
    try:
        if action == "get":
            return _invoke_bus("editstack.get", {"project_id": project_id}, mode, ctx)
        if action == "branch_list":
            return _invoke_bus("editstack.branch", {"project_id": project_id, "action": "list"}, mode, ctx)
        if action == "preview":
            params: dict[str, Any] = {"project_id": project_id, "include_snow": bool(req.get("include_snow", True))}
            if max_side is not None:
                params["max_side"] = max_side
            return _invoke_bus("render.preview", params, mode, ctx)

        if not token:
            return _missing_token_env("editstack." + action)
        if action in ("undo", "redo"):
            command = "editstack." + action
            params = {"project_id": project_id, "steps": int(req.get("steps") or 1), "expected_state_token": token}
            if max_side is not None:
                params["max_side"] = max_side
            pre = _mcp_token_precheck(command, params)
            if pre is not None:
                return pre
            return _invoke_bus(command, params, mode, ctx)
        if action in ("branch_create", "branch_switch", "branch_delete"):
            command = "editstack.branch"
            params = {
                "project_id": project_id,
                "action": {"branch_create": "create", "branch_switch": "switch", "branch_delete": "delete"}[action],
                "name": req.get("name"),
                "expected_state_token": token,
            }
            pre = _mcp_token_precheck(command, params)
            if pre is not None:
                return pre
            return _invoke_bus(command, params, mode, ctx)
        if action == "set_strength":
            command = "editstack.set_strength"
            params = {"project_id": project_id, "op_id": req.get("op_id"), "strength": req.get("strength"), "expected_state_token": token}
            if max_side is not None:
                params["max_side"] = max_side
            pre = _mcp_token_precheck(command, params)
            if pre is not None:
                return pre
            return _invoke_bus(command, params, mode, ctx)
        if action == "toggle":
            command = "editstack.toggle"
            params = {"project_id": project_id, "op_id": req.get("op_id"), "enabled": req.get("enabled"), "expected_state_token": token}
            if max_side is not None:
                params["max_side"] = max_side
            pre = _mcp_token_precheck(command, params)
            if pre is not None:
                return pre
            return _invoke_bus(command, params, mode, ctx)
        if action == "reset":
            command = "editstack.reset"
            params = {"project_id": project_id, "confirm": bool(req.get("confirm") or False), "expected_state_token": token}
            if max_side is not None:
                params["max_side"] = max_side
            pre = _mcp_token_precheck(command, params)
            if pre is not None:
                return pre
            return _invoke_bus(command, params, mode, ctx)
        return _error_envelope("editstack_control", EngineError("validation_error", f"未知 action：{action}"))
    except EngineError as exc:
        return _error_envelope("editstack." + action, exc)


def _run_batch_control(req: dict[str, Any], mode: str, ctx: dict[str, Any]) -> dict[str, Any]:
    command = "batch.status" if req["action"] == "status" else "batch.cancel"
    try:
        return _invoke_bus(command, {"batch_dir": req["batch_dir"]}, mode, ctx)
    except EngineError as exc:
        return _error_envelope(command, exc)


def execute_tool(name: str, arguments: dict[str, Any], mode: str = "local") -> dict[str, Any]:
    """Validate MCP tool arguments, run the mapped bus flow, return the engine envelope (never raises)."""
    ctx = {"transport": "mcp"}
    if name not in TOOL_MODELS:
        err = EngineError(
            "unknown_command",
            f"未知 MCP 工具：{name}",
            details={"available_tools": TOOL_NAMES, "requested": name},
        )
        return _error_envelope(name, err)
    model = TOOL_MODELS[name]
    try:
        validated = model.model_validate(arguments if isinstance(arguments, dict) else {})
        req = validated.model_dump()
    except ValidationError as exc:
        return _validation_error_envelope(name, exc, model)

    if name == "object_apply_cleanup":
        return _run_object_apply_cleanup(req, mode, ctx)
    if name == "color_apply":
        return _run_color_apply(req, mode, ctx)
    if name == "editstack_control":
        return _run_editstack_control(req, mode, ctx)
    if name == "batch_control":
        return _run_batch_control(req, mode, ctx)
    return _run_direct(name, req, mode, ctx)


# ------------------------------------------------------------------------ content helpers


def _trim(value: Any, depth: int = 0) -> Any:
    if depth > 3:
        return "..."
    if isinstance(value, dict):
        out: dict[str, Any] = {}
        for i, (k, v) in enumerate(value.items()):
            if i >= 24:
                out["_truncated_keys"] = len(value)
                break
            out[str(k)] = _trim(v, depth + 1)
        return out
    if isinstance(value, (list, tuple)):
        out = [_trim(v, depth + 1) for v in list(value)[:3]]
        if len(value) > 3:
            out.append(f"... ({len(value)} items total)")
        return out
    if isinstance(value, str) and len(value) > 300:
        return value[:300] + "…"
    return value


def _short_summary(value: Any, depth: int = 0) -> Any:
    """Bounded copy that keeps every dict key and every boolean, shortening only long strings/lists."""
    if value is None or isinstance(value, (bool, int, float)):
        return value
    if isinstance(value, str):
        return value if len(value) <= 260 else value[:260] + "…"
    if isinstance(value, dict):
        if depth >= 5:
            return {"_omitted_nested_dict_keys": len(value)}
        return {str(k): _short_summary(v, depth + 1) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        vals = [_short_summary(v, depth + 1) for v in list(value)[:3]]
        if len(value) > 3:
            vals.append(f"... ({len(value)} items total)")
        return vals
    return str(value)[:200]


def _collect_booleans(value: Any, prefix: str, out: dict[str, bool]) -> None:
    if len(out) >= 600:
        return
    if isinstance(value, bool):
        out[prefix] = value
        return
    if isinstance(value, dict):
        for k, v in value.items():
            _collect_booleans(v, f"{prefix}.{k}" if prefix else str(k), out)
    elif isinstance(value, (list, tuple)):
        for i, v in enumerate(list(value)[:4]):
            if isinstance(v, (dict, list, tuple)):
                _collect_booleans(v, f"{prefix}[{i}]", out)


def _compact_metrics(metrics: Any) -> Any:
    """Legacy-text-safe metrics: every boolean gate/pass flag is kept in `booleans` (dotted path -> bool),
    and gate/quality/snow_report/exif_report subtrees are included as bounded full-key summaries."""
    if not isinstance(metrics, dict):
        return _short_summary(metrics)
    bools: dict[str, bool] = {}
    _collect_booleans(metrics, "", bools)
    out: dict[str, Any] = {"booleans": bools}
    hints = ("gate", "quality", "cleanup_report", "retouch", "snow_report", "exif_report", "boundary_residue", "pipeline")
    for k, v in metrics.items():
        if isinstance(v, bool):
            continue
        if any(h in str(k).lower() for h in hints):
            out[str(k)] = _short_summary(v)
    out["_note"] = "metrics 精简：booleans 保留全部布尔门/通过标志（点分路径），其余为 gate/snow_report/exif_report 摘要"
    return out


def _is_safe_path_component(value: Any) -> bool:
    return (
        isinstance(value, str) and bool(value) and value not in (".", "..")
        and "/" not in value and "\\" not in value and value == Path(value).name
    )


def _full_report_dir(envelope: dict[str, Any]) -> Path | None:
    """previews dir of the project; for batch calls the batch previews dir; runtime fallback."""
    state = envelope.get("state") if isinstance(envelope.get("state"), dict) else {}
    data = envelope.get("data") if isinstance(envelope.get("data"), dict) else {}
    pid = state.get("project_id") or data.get("project_id")
    if _is_safe_path_component(pid):
        try:
            from .paths import projects_root

            pdir = projects_root() / str(pid)
            if pdir.is_dir():
                return pdir / "previews"
        except Exception:
            pass
    bdir = data.get("batch_dir") or state.get("batch_dir")
    if isinstance(bdir, str) and bdir and Path(bdir).is_dir():
        return Path(bdir) / "proposal-previews"
    try:
        from .paths import runtime_dir

        return runtime_dir() / "mcp_full_reports"
    except Exception:
        return None


def _write_full_report(envelope: dict[str, Any], full: str) -> str | None:
    """Persist the complete envelope when its text had to be compacted; return the absolute path."""
    d = _full_report_dir(envelope)
    if d is None:
        return None
    try:
        d.mkdir(parents=True, exist_ok=True)
        p = d / f"mcp_full_envelope_{hashlib.sha256(full.encode('utf-8')).hexdigest()[:12]}.json"
        tmp = p.with_name(f".{p.name}.writing.{os.getpid()}")
        tmp.write_text(full, encoding="utf-8")
        os.replace(tmp, p)
        return str(p.resolve())
    except OSError:
        return None


def content_text(envelope: dict[str, Any]) -> str:
    full = json.dumps(envelope, ensure_ascii=False)
    if len(full) <= CONTENT_TEXT_LIMIT:
        return full
    full_report_path = _write_full_report(envelope, full)
    compact = {
        "ok": envelope.get("ok"),
        "command": envelope.get("command"),
        "engine_version": envelope.get("engine_version"),
        "data": _short_summary(envelope.get("data")),
        "state": envelope.get("state"),
        "error": envelope.get("error"),
        "clamped": envelope.get("clamped"),
        "warnings": envelope.get("warnings"),
        "artifacts": envelope.get("artifacts"),
        "metrics": _compact_metrics(envelope.get("metrics") or {}),
        "metrics_truncated": True,
        "note": "完整信封超过 24000 字符，text 保留 ok/command/state/error/warnings/clamped/artifacts 与全部布尔标志；完整 JSON 见 full_report_path 与 structuredContent",
    }
    if full_report_path:
        compact["full_report_path"] = full_report_path
    else:
        compact["full_report_path"] = None
    return json.dumps(compact, ensure_ascii=False)


def tool_result(envelope: dict[str, Any]) -> dict[str, Any]:
    return {
        "content": [{"type": "text", "text": content_text(envelope)}],
        "structuredContent": envelope,
        "isError": bool(not envelope.get("ok")),
    }


def _jsonrpc_result(msg_id: Any, result: Any) -> dict[str, Any]:
    return {"jsonrpc": "2.0", "id": msg_id, "result": result}


def _jsonrpc_error(msg_id: Any, code: int, message: str, data: Any = None) -> dict[str, Any]:
    err: dict[str, Any] = {"code": int(code), "message": str(message)}
    if data is not None:
        err["data"] = data
    return {"jsonrpc": "2.0", "id": msg_id, "error": err}


def handle_request(obj: Any, mode: str = "local") -> dict[str, Any] | None:
    """Return a JSON-RPC response object, or None for notifications / peer responses (never reply)."""
    if not isinstance(obj, dict):
        return _jsonrpc_error(None, -32600, "Invalid Request")
    method = obj.get("method")
    if method is None:
        return None  # e.g. a response sent by the peer -> ignore
    if "id" not in obj:
        return None  # notification -> never reply
    msg_id = obj.get("id")
    params = obj.get("params")
    try:
        if method == "initialize":
            proto = DEFAULT_PROTOCOL_VERSION
            if isinstance(params, dict):
                pv = params.get("protocolVersion")
                if isinstance(pv, str) and pv in SUPPORTED_PROTOCOL_VERSIONS:
                    proto = pv
            result = {
                "protocolVersion": proto,
                "capabilities": {"tools": {"listChanged": False}},
                "serverInfo": {"name": "photo-retouch-engine", "version": __version__},
                "instructions": INSTRUCTIONS,
            }
            return _jsonrpc_result(msg_id, result)
        if method == "ping":
            return _jsonrpc_result(msg_id, {})
        if method == "tools/list":
            return _jsonrpc_result(msg_id, {"tools": TOOL_DEFS})
        if method == "tools/call":
            if not isinstance(params, dict):
                return _jsonrpc_error(msg_id, -32602, "Invalid params: params must be an object")
            name = params.get("name")
            if not isinstance(name, str) or not name:
                return _jsonrpc_error(msg_id, -32602, "Invalid params: name must be a non-empty string")
            arguments = params.get("arguments", {})
            if arguments is None:
                arguments = {}
            if not isinstance(arguments, dict):
                return _jsonrpc_error(msg_id, -32602, "Invalid params: arguments must be an object")
            envelope = execute_tool(name, arguments, mode)
            return _jsonrpc_result(msg_id, tool_result(envelope))
        return _jsonrpc_error(msg_id, -32601, f"Method not found: {method}")
    except EngineError as exc:  # unexpected EngineError bubbles from adapter
        return _jsonrpc_result(msg_id, tool_result(_error_envelope(str(method), exc)))
    except Exception as exc:  # pragma: no cover
        import traceback

        traceback.print_exc(file=sys.stderr)
        return _jsonrpc_error(msg_id, -32603, f"Internal error: {type(exc).__name__}: {exc}")


def serve(mode: str = "local", isolation: StdoutIsolation | None = None) -> int:
    """Single-threaded NDJSON loop on sys.stdin.buffer: EOF -> immediate return 0."""
    if isolation is None:
        isolation = install_stdout_isolation()
    stdin = sys.stdin.buffer
    while True:
        try:
            line = stdin.readline()
        except KeyboardInterrupt:
            break
        if not line:
            break  # EOF: exit immediately, code 0
        text = line.decode("utf-8", errors="replace").strip()
        if not text:
            continue
        try:
            obj = json.loads(text)
        except Exception:
            isolation.write_json_line(_jsonrpc_error(None, -32700, "Parse error"))
            continue
        response = handle_request(obj, mode)
        if response is not None:
            isolation.write_json_line(response)
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="photo_engine.mcp_stdio")
    parser.add_argument("--mode", choices=["local", "http"], default="local")
    args = parser.parse_args(argv)
    # MUST happen before importing anything that may pull native pixel libraries
    isolation = install_stdout_isolation()
    if args.mode == "local":
        from . import bootstrap

        bootstrap.ensure_bootstrap()
    return serve(args.mode, isolation)


if __name__ == "__main__":
    sys.exit(main())
