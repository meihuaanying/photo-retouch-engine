"""Pydantic v2 request models for all 31 bus commands, clamping helpers and JSON Schema export."""
from __future__ import annotations

import argparse
import copy
import json
import math
import re
import sys
from pathlib import Path
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, ValidationError, field_validator

from . import config
from .editstack import deep_merge
from .errors import EngineError
from .paths import read_skill_tool_config
from .presets import list_presets, resolve_preset_planned_grade
from .ranges import (
    GRAIN_SEED_RANGE,
    GRADE_ALL_KEYS,
    GRADE_DESIGNED_KEYS,
    GRADE_NUMERIC_RANGES,
    GRADE_TOP_KEYS,
    HEX_RE,
    HSL_KEYS,
    HSL_SUBKEYS,
    NEUTRAL_GRADE_WARNING,
    REGION_ADJUST_KEYS,
    REGION_ALL_KEYS,
    REGION_FEATHER_RANGE,
    REGION_ON_MISSING_VALUES,
    REGION_ORDER,
    RETOUCH_ALLOWED_KEYS,
    RETOUCH_BOOL_KEYS,
    RETOUCH_ENGINE_ONLY_KEYS,
    RETOUCH_ENGINES,
    RETOUCH_FLOAT_RANGES,
    RETOUCH_GEOMETRY_ZERO_KEYS,
    RETOUCH_SEMANTIC_VALUES,
    SKIN_PROTECTION_LOW,
    SKIN_PROTECTION_WARNING,
    SNOW_LAYER_KEYS,
    SNOW_TOP_KEYS,
    SPLIT_TONE_KEYS,
)
from .version import __version__

PROJECT_ID_RE = re.compile(r"^[A-Za-z0-9_-]{1,64}$")
SCHEME_ID_RE = re.compile(r"^[A-Za-z0-9_-]{1,64}$")
Scene = Literal["indoor", "outdoor", "unknown"]


class StrictModel(BaseModel):
    model_config = ConfigDict(extra="forbid", validate_assignment=False)


# ----------------------------------------------------------------------------- models


class EngineHealthReq(StrictModel):
    deep: bool = False


class SchemaGetReq(StrictModel):
    command: str | None = None


class PresetsListReq(StrictModel):
    pass


class ProjectOpenReq(StrictModel):
    source_path: str = Field(min_length=1)
    metadata_source_path: str | None = Field(
        default=None,
        description="可选只读元数据供体（原始 RAW/原图）。画面像素来自 source_path；EXIF/ICC/GPS 从本路径迁移。",
    )
    project_id: str | None = None
    project_root: str | None = None
    scene: Scene = "unknown"
    max_working_side: int = Field(default=6000, ge=64, le=30000)

    @field_validator("project_id")
    @classmethod
    def _pid(cls, v: str | None) -> str | None:
        if v is not None and not PROJECT_ID_RE.match(v):
            raise ValueError("project_id 只允许字母数字下划线中划线，长度 1-64")
        return v


class ProjectGetReq(StrictModel):
    project_id: str


class ProjectListReq(StrictModel):
    pass


class ProjectSetSceneReq(StrictModel):
    project_id: str
    scene: Scene
    reason: str = ""
    expected_state_token: str | None = None


class ProjectCloseReq(StrictModel):
    project_id: str
    delete_files: bool = False
    confirm: bool = False
    expected_state_token: str | None = None


class ImageAnalyzeReq(StrictModel):
    project_id: str
    use_current_stack: bool = True


class ObjectPrepareMasksReq(StrictModel):
    project_id: str
    boxes_norm: list[list[float]] | None = None
    polygons_norm: list[list[list[float]]] | None = None
    mask_path: str | None = None
    expand_ratio: float = Field(
        default=0.08,
        ge=0.0,
        le=0.5,
        description="按 box 宽/高的比例向四周外扩（默认 0.08，给 LaMa 留边界余量）；0 表示不外扩",
    )
    dilate_px: int | None = Field(
        default=None,
        ge=0,
        le=128,
        description="栅格化后膨胀的像素半径；缺省时仅 polygons_norm/mask_path 自动膨胀，boxes 依赖 expand_ratio",
    )
    feather: float = Field(default=0.0, ge=0.0, le=50.0)
    label: str = ""
    expected_state_token: str | None = None


class ObjectApproveMasksReq(StrictModel):
    project_id: str
    cleanup_ids: list[str]
    approved: bool = True
    expected_state_token: str | None = None


class ObjectApplyCleanupReq(StrictModel):
    project_id: str
    cleanup_ids: list[str] | None = None
    trial: bool = False
    strength: float = 1.0
    max_side: int | None = Field(default=None, ge=64, le=30000)
    label: str = ""
    expected_state_token: str | None = None


class PortraitRetouchReq(StrictModel):
    project_id: str
    params: dict[str, Any] = Field(default_factory=dict)
    contour_preset: str | None = None
    strength: float = 1.0
    mode: Literal["replace", "push"] = "replace"
    max_side: int | None = Field(default=None, ge=64, le=30000)
    label: str = ""
    expected_state_token: str | None = None


class _ColorPayload(StrictModel):
    preset_id: str | None = None
    grade: dict[str, Any] = Field(default_factory=dict)
    grade_delta: dict[str, Any] = Field(default_factory=dict)
    regions: dict[str, Any] = Field(default_factory=dict)
    regions_delta: dict[str, Any] = Field(default_factory=dict)
    mode: Literal["merge", "replace"] = "merge"
    strength: float | None = None
    max_side: int | None = Field(default=None, ge=64, le=30000)
    override_quality_gate: bool = False


class ColorApplyReq(_ColorPayload):
    project_id: str
    label: str = ""
    expected_state_token: str | None = None


class ColorGradeReq(_ColorPayload):
    project_id: str


class SnowApplyReq(StrictModel):
    project_id: str
    snow: dict[str, Any] = Field(default_factory=dict)
    strength: float = 1.0
    max_side: int | None = Field(default=None, ge=64, le=30000)
    label: str = ""
    expected_state_token: str | None = None


class RenderPreviewReq(StrictModel):
    project_id: str
    max_side: int | None = Field(default=None, ge=64, le=30000)
    include_snow: bool = True


class EditstackGetReq(StrictModel):
    project_id: str


class EditstackUndoReq(StrictModel):
    project_id: str
    steps: int = Field(default=1, ge=1, le=1000)
    max_side: int | None = Field(default=None, ge=64, le=30000)
    expected_state_token: str | None = None


class EditstackRedoReq(StrictModel):
    project_id: str
    steps: int = Field(default=1, ge=1, le=1000)
    max_side: int | None = Field(default=None, ge=64, le=30000)
    expected_state_token: str | None = None


class EditstackBranchReq(StrictModel):
    project_id: str
    action: Literal["create", "switch", "list", "delete"]
    name: str | None = None
    expected_state_token: str | None = None


class EditstackSetStrengthReq(StrictModel):
    project_id: str
    op_id: str
    strength: float
    max_side: int | None = Field(default=None, ge=64, le=30000)
    expected_state_token: str | None = None


class EditstackToggleReq(StrictModel):
    project_id: str
    op_id: str
    enabled: bool
    max_side: int | None = Field(default=None, ge=64, le=30000)
    expected_state_token: str | None = None


class EditstackResetReq(StrictModel):
    project_id: str
    confirm: bool = False
    max_side: int | None = Field(default=None, ge=64, le=30000)
    expected_state_token: str | None = None


class ExportImageReq(StrictModel):
    project_id: str
    out_dir: str = Field(min_length=1)
    metadata_source_path: str | None = Field(
        default=None,
        description="可选覆盖：本次导出的 EXIF/ICC/GPS 供体路径；缺省沿用 project.open 记录或 source_path。",
    )
    output_format: Literal["jpg", "tiff"] = "jpg"
    filename: str | None = None
    overwrite: bool = False
    export_max_side: int | None = Field(
        default=None,
        ge=64,
        le=30000,
        description="导出长边像素上限；缺省 = 按 EXIF 转正后的原图全分辨率（不平缩放）",
    )
    expected_state_token: str | None = None


class BatchProposeReq(StrictModel):
    batch_dir: str = Field(min_length=1)
    image_paths: list[str] | None = None
    input_dir: str | None = None
    schemes: list[dict[str, Any]] = Field(min_length=2, max_length=4)
    scene_map: dict[str, Scene] | None = None
    representative_ids: list[str] | None = None
    max_working_side: int = Field(default=1600, ge=64, le=30000)
    preview_max_side: int | None = Field(default=None, ge=64, le=30000)


class BatchDeliverPreviewsReq(StrictModel):
    batch_dir: str = Field(min_length=1)
    confirmation: str
    delivery_channel: str = "external_agent"


class BatchApproveReq(StrictModel):
    batch_dir: str = Field(min_length=1)
    scheme_id: str
    user_confirmation: str
    snow_scheme_id: str | None = None


class BatchFinalizeReq(StrictModel):
    batch_dir: str = Field(min_length=1)
    output_format: Literal["jpg", "tiff"] = "jpg"
    out_dir: str = "final"
    resume: bool = False
    only: list[str] | None = None
    snow_scheme_id: str | None = None
    export_max_side: int | None = Field(
        default=None,
        ge=64,
        le=30000,
        description="导出长边像素上限；缺省 = 按 EXIF 转正后的原图全分辨率",
    )


class BatchStatusReq(StrictModel):
    batch_dir: str = Field(min_length=1)


class BatchCancelReq(StrictModel):
    batch_dir: str = Field(min_length=1)


COMMAND_MODELS: dict[str, type[BaseModel]] = {
    "engine.health": EngineHealthReq,
    "schema.get": SchemaGetReq,
    "presets.list": PresetsListReq,
    "project.open": ProjectOpenReq,
    "project.get": ProjectGetReq,
    "project.list": ProjectListReq,
    "project.set_scene": ProjectSetSceneReq,
    "project.close": ProjectCloseReq,
    "image.analyze": ImageAnalyzeReq,
    "object.prepare_masks": ObjectPrepareMasksReq,
    "object.approve_masks": ObjectApproveMasksReq,
    "object.apply_cleanup": ObjectApplyCleanupReq,
    "portrait.retouch": PortraitRetouchReq,
    "color.apply": ColorApplyReq,
    "color.grade": ColorGradeReq,
    "snow.apply": SnowApplyReq,
    "render.preview": RenderPreviewReq,
    "editstack.get": EditstackGetReq,
    "editstack.undo": EditstackUndoReq,
    "editstack.redo": EditstackRedoReq,
    "editstack.branch": EditstackBranchReq,
    "editstack.set_strength": EditstackSetStrengthReq,
    "editstack.toggle": EditstackToggleReq,
    "editstack.reset": EditstackResetReq,
    "export.image": ExportImageReq,
    "batch.propose": BatchProposeReq,
    "batch.deliver_previews": BatchDeliverPreviewsReq,
    "batch.approve": BatchApproveReq,
    "batch.finalize": BatchFinalizeReq,
    "batch.status": BatchStatusReq,
    "batch.cancel": BatchCancelReq,
}

COMMAND_DESCRIPTIONS: dict[str, str] = {
    "engine.health": "引擎健康检查：版本、外部模块加载状态、P5 安装状态、ExifTool 版本、darktable 存在性、模型目录就绪与活跃项目/busy 列表（deep=true 才跑 doctor 模型哈希自检）",
    "schema.get": "获取全部或指定命令的 JSON Schema、数值范围表、内置预设列表与 P5 候选预设白名单",
    "presets.list": "列出内置风格配方（id/name/description/base_preset/recommended_scene 等）",
    "project.open": "打开一张本地图片创建非破坏项目；解码生成工作缓存与首图预览",
    "project.get": "获取项目完整状态、EditStack、scene、蒙版列表、state_token、revision",
    "project.list": "列出当前引擎项目根下已持久化项目摘要",
    "project.set_scene": "外部 AI 看图后设置场景 indoor/outdoor/unknown 与判断依据 reason",
    "project.close": "从内存缓存移除项目（磁盘保留）；delete_files=true 需 confirm=true 且目录不受保护才删除",
    "image.analyze": "返回曝光/直方图/肤色 Lab/人脸框等客观指标与纯规则建议",
    "object.prepare_masks": "根据 boxes_norm / polygons_norm / mask_path 生成清理候选蒙版与半透明叠加确认图",
    "object.approve_masks": "外部 AI 看图确认后把指定 cleanup_ids 标为 approved=True（或 False 撤销）",
    "object.apply_cleanup": "将已批准的清理蒙版通过 Big-LaMa 入 EditStack 并返回预览；trial=true 仅试算不入栈",
    "portrait.retouch": "官方磨皮匀肤 + 白名单 P5 自然曲线轮廓修容，推入/更新 retouch 层并返回 P5 门指标",
    "color.apply": "应用/合并 global + HSL + split_tone + regions 调色参数（绝对值为默认，grade_delta/regions_delta 为增量），入栈并返回预览与指标",
    "color.grade": "只试算不入栈的调色（不改 state_token / state.json）",
    "snow.apply": "应用/更新 snow 层（场景硬门禁：indoor/unknown 强制跳过），返回预览与 snow_report",
    "render.preview": "按当前分支有效 EditStack 渲染最新预览（不改参数）",
    "editstack.get": "读取 EditStack 完整状态（project.get 的栈快捷入口）",
    "editstack.undo": "后退 steps 步并返回新预览与最新 state_token",
    "editstack.redo": "前进 steps 步并返回新预览与最新 state_token",
    "editstack.branch": "分支管理 action=create|switch|list|delete（list 为只读）",
    "editstack.set_strength": "设置某 op 的浓淡 strength（0-1，越界夹紧并记入 clamped）",
    "editstack.toggle": "启用/禁用某 op 并重渲预览",
    "editstack.reset": "confirm=true 清空当前分支 EditStack",
    "export.image": "全尺寸导出单图到安全输出目录（JPG 质量 95 / TIFF），preserve_metadata + 独立复核",
    "batch.propose": "批量提案：2-4 套方案真实渲染预览、质量门与 CIEDE2000 区分度门禁、staging 原子替换、生成方案总览",
    "batch.deliver_previews": "外部 AI 真实发预览给用户后记录交付凭证（绑定 manifest/proposals 哈希）",
    "batch.approve": "用户明确选定后调用，校验交付凭证与全部哈希绑定，写入选定方案与 approval_token",
    "batch.finalize": "批准后全尺寸批量导出（resume/only/out_dir/output_format），逐张 EXIF 核验与雪花审计",
    "batch.status": "读取批量任务状态、交付/审批摘要（不输出明文 token）、进度与报告路径",
    "batch.cancel": "写 CANCEL.requested 标志，正在运行的批量任务在安全阶段边界停止",
}

MUTATES_PROJECT_COMMANDS = {
    "project.open", "project.set_scene", "project.close", "object.prepare_masks",
    "object.approve_masks", "object.apply_cleanup", "portrait.retouch", "color.apply",
    "snow.apply", "editstack.undo", "editstack.redo", "editstack.branch",
    "editstack.set_strength", "editstack.toggle", "editstack.reset",
}
REQUIRES_STATE_TOKEN_ON_MCP = {
    "project.set_scene", "project.close", "object.prepare_masks", "object.approve_masks",
    "object.apply_cleanup", "portrait.retouch", "color.apply", "snow.apply",
    "editstack.undo", "editstack.redo", "editstack.set_strength", "editstack.toggle",
    "editstack.reset",
}
# project.open creates a new project_id (no token exists yet); batch.* uses manifest/approval binding.
MUTATING_BATCH_COMMANDS = {"batch.propose", "batch.deliver_previews", "batch.approve", "batch.finalize", "batch.cancel"}


# ----------------------------------------------------------------- validation helpers


def _jsonable_error(errors: list[dict[str, Any]]) -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    for err in errors:
        out.append(
            {
                "loc": [str(x) for x in (err.get("loc") or ())],
                "msg": str(err.get("msg", "")),
                "type": str(err.get("type", "")),
            }
        )
    return out


def engine_error_from_validation(exc: ValidationError, model: type[BaseModel] | None = None) -> EngineError:
    """Convert Pydantic ValidationError to a safe EngineError (unknown_param when extra keys exist)."""
    try:
        errors = exc.errors(include_url=False)
    except Exception:  # pragma: no cover
        errors = [{"loc": (), "msg": str(exc), "type": "validation_error"}]
    unknown_keys: list[str] = []
    for err in errors:
        if err.get("type") == "extra_forbidden":
            loc = err.get("loc") or ()
            if loc:
                unknown_keys.append(str(loc[-1]))
    serializable = _jsonable_error(errors)
    if unknown_keys:
        allowed = sorted(model.model_fields.keys()) if model is not None else []
        return EngineError(
            "unknown_param",
            f"参数里出现 Schema 未声明的键：{sorted(set(unknown_keys))}",
            details={"unknown_keys": sorted(set(unknown_keys)), "allowed_keys": allowed, "errors": serializable},
        )
    first = serializable[0] if serializable else {"loc": [], "msg": str(exc), "type": "validation_error"}
    loc_text = ".".join(first.get("loc") or [])
    return EngineError(
        "validation_error",
        f"参数校验失败（{loc_text or 'params'}）：{first.get('msg')}",
        details={"errors": serializable},
    )


def _is_number(value: Any) -> bool:
    return isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(float(value))


def _clamp_record(key: str, requested: float, applied: float, low: float, high: float) -> dict[str, Any]:
    return {"key": key, "requested": requested, "applied": applied, "min": float(low), "max": float(high)}


def _clamp_numeric(container: dict[str, Any], key: str, rec_key: str, low: float, high: float, clamped: list[dict]) -> None:
    if key not in container:
        return
    value = container[key]
    if not _is_number(value):
        raise EngineError(
            "validation_error",
            f"{rec_key} 必须是有限数值，收到 {value!r}",
            details={"errors": [{"loc": rec_key.split("."), "msg": "not a finite number", "type": "number_type"}]},
        )
    number = float(value)
    applied = min(max(number, float(low)), float(high))
    if applied != number:
        clamped.append(_clamp_record(rec_key, number, applied, low, high))
    container[key] = applied


def apply_clamps(planned_grade: dict[str, Any]) -> tuple[dict[str, Any], list[dict[str, Any]], list[str]]:
    """Clamp numeric grade values to the read-only source ranges, reject unknown keys, clean regions.

    Returns (clamped_planned_grade, clamped_records, warnings). Never mutates the input.
    """
    if not isinstance(planned_grade, dict):
        raise EngineError("validation_error", "grade 必须是 JSON 对象", details={"errors": [{"loc": ["grade"], "msg": "not an object", "type": "dict_type"}]})
    planned = copy.deepcopy(planned_grade)
    clamped: list[dict[str, Any]] = []
    warnings: list[str] = []

    unknown = sorted(set(planned) - GRADE_ALL_KEYS)
    if unknown:
        raise EngineError(
            "unknown_param",
            f"grade 中出现未声明的键：{unknown}",
            details={"unknown_keys": unknown, "allowed_keys": sorted(GRADE_ALL_KEYS)},
        )

    for key, (low, high) in GRADE_NUMERIC_RANGES.items():
        _clamp_numeric(planned, key, key, low, high, clamped)

    if "grain_seed" in planned:
        value = planned["grain_seed"]
        if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(float(value)) or float(value) != int(value):
            raise EngineError("validation_error", "grade.grain_seed 必须是整数", details={"errors": [{"loc": ["grain_seed"], "msg": "not an integer", "type": "int_type"}]})
        seed = int(value)
        applied = int(min(max(seed, GRAIN_SEED_RANGE[0]), GRAIN_SEED_RANGE[1]))
        if applied != seed:
            clamped.append(_clamp_record("grain_seed", seed, applied, *GRAIN_SEED_RANGE))
        planned["grain_seed"] = applied

    if "split_tone" in planned:
        st = planned["split_tone"]
        if not isinstance(st, dict):
            raise EngineError("validation_error", "grade.split_tone 必须是对象", details={"errors": [{"loc": ["split_tone"], "msg": "not an object", "type": "dict_type"}]})
        unknown_st = sorted(set(st) - SPLIT_TONE_KEYS)
        if unknown_st:
            raise EngineError(
                "unknown_param",
                f"split_tone 只接受 shadows/highlights/strength，收到未知键 {unknown_st}",
                details={"unknown_keys": unknown_st, "allowed_keys": sorted(SPLIT_TONE_KEYS)},
            )
        for color_key in ("shadows", "highlights"):
            if color_key in st and (not isinstance(st[color_key], str) or not HEX_RE.match(st[color_key])):
                raise EngineError("validation_error", f"grade.split_tone.{color_key} 必须是 #rrggbb 或 rrggbb 十六进制颜色", details={"errors": [{"loc": ["split_tone", color_key], "msg": "invalid hex color", "type": "value_error"}]})
        _clamp_numeric(st, "strength", "split_tone.strength", 0.0, 100.0, clamped)

    if "hsl" in planned:
        hsl = planned["hsl"]
        if not isinstance(hsl, dict):
            raise EngineError("validation_error", "grade.hsl 必须是对象", details={"errors": [{"loc": ["hsl"], "msg": "not an object", "type": "dict_type"}]})
        unknown_colors = sorted(set(hsl) - HSL_KEYS)
        if unknown_colors:
            raise EngineError(
                "unknown_param",
                f"hsl 中出现未知颜色：{unknown_colors}",
                details={"unknown_keys": unknown_colors, "allowed_keys": sorted(HSL_KEYS)},
            )
        for color, adjustments in hsl.items():
            if not isinstance(adjustments, dict):
                raise EngineError("validation_error", f"hsl.{color} 必须是对象", details={"errors": [{"loc": ["hsl", color], "msg": "not an object", "type": "dict_type"}]})
            unknown_sub = sorted(set(adjustments) - HSL_SUBKEYS)
            if unknown_sub:
                raise EngineError(
                    "unknown_param",
                    f"hsl.{color} 只接受 hue/saturation/luminance（不接受 sat/lum 简写），收到 {unknown_sub}",
                    details={"unknown_keys": unknown_sub, "allowed_keys": sorted(HSL_SUBKEYS)},
                )
            for sub in list(adjustments.keys()):
                _clamp_numeric(adjustments, sub, f"hsl.{color}.{sub}", -100.0, 100.0, clamped)

    if "skin_protection" in planned:
        _clamp_numeric(planned, "skin_protection", "skin_protection", 0.0, 1.0, clamped)
        if float(planned["skin_protection"]) < SKIN_PROTECTION_LOW:
            warnings.append(SKIN_PROTECTION_WARNING)

    if "regions" in planned:
        regions = planned["regions"]
        if not isinstance(regions, dict):
            raise EngineError("validation_error", "grade.regions 必须是对象", details={"errors": [{"loc": ["regions"], "msg": "not an object", "type": "dict_type"}]})
        unknown_regions = sorted(set(regions) - set(REGION_ORDER))
        if unknown_regions:
            raise EngineError(
                "unknown_param",
                f"regions 中出现未知区域：{unknown_regions}（没有 face 区域，面部属于 skin）",
                details={"unknown_keys": unknown_regions, "allowed_keys": list(REGION_ORDER)},
            )
        cleaned: dict[str, Any] = {}
        for region, adjustment in regions.items():
            if not isinstance(adjustment, dict):
                raise EngineError("validation_error", f"regions.{region} 必须是对象", details={"errors": [{"loc": ["regions", region], "msg": "not an object", "type": "dict_type"}]})
            unknown_adj = sorted(set(adjustment) - REGION_ALL_KEYS)
            if unknown_adj:
                raise EngineError(
                    "unknown_param",
                    f"regions.{region} 中出现未声明的键：{unknown_adj}（区域内没有 brightness 键，提亮请用 exposure）",
                    details={"unknown_keys": unknown_adj, "allowed_keys": sorted(REGION_ALL_KEYS)},
                )
            for key in REGION_ADJUST_KEYS:
                if key in adjustment:
                    low, high = GRADE_NUMERIC_RANGES[key]
                    _clamp_numeric(adjustment, key, f"regions.{region}.{key}", low, high, clamped)
            _clamp_numeric(adjustment, "feather", f"regions.{region}.feather", *REGION_FEATHER_RANGE, clamped)
            if "enabled" in adjustment and not isinstance(adjustment["enabled"], bool):
                raise EngineError("validation_error", f"regions.{region}.enabled 必须是布尔值", details={"errors": [{"loc": ["regions", region, "enabled"], "msg": "not a bool", "type": "bool_type"}]})
            if "on_missing" in adjustment and adjustment["on_missing"] not in REGION_ON_MISSING_VALUES:
                raise EngineError("validation_error", f"regions.{region}.on_missing 只能是 report 或 error", details={"errors": [{"loc": ["regions", region, "on_missing"], "msg": "invalid enum", "type": "literal_error"}]})
            if "description" in adjustment and not isinstance(adjustment["description"], str):
                raise EngineError("validation_error", f"regions.{region}.description 必须是字符串", details={"errors": [{"loc": ["regions", region, "description"], "msg": "not a string", "type": "string_type"}]})
            if adjustment.get("enabled") is False:
                continue
            nonzero = any(_is_number(adjustment.get(k)) and float(adjustment[k]) != 0.0 for k in REGION_ADJUST_KEYS if k in adjustment)
            if not nonzero:
                # all-zero adjustments are rejected by the external validator -> drop the region entirely
                continue
            cleaned[region] = adjustment
        planned["regions"] = cleaned

    return planned, clamped, warnings


def validate_planned_grade_external(planned: dict[str, Any]) -> None:
    """Second validation pass through the read-only source validators (never silently accepts typos)."""
    from . import bootstrap

    ext = bootstrap.external_modules()
    try:
        ext.color_engine.validate_grade_overrides(planned, allow_designed=True)
    except ValueError as exc:
        raise EngineError("validation_error", f"外部 color_engine 校验失败：{exc}", details={"errors": [{"loc": ["grade"], "msg": str(exc), "type": "value_error"}]})
    for region, adjustment in (planned.get("regions") or {}).items():
        try:
            ext.region_color_engine.validate_region_adjustments(region, adjustment)
        except ValueError as exc:
            raise EngineError("validation_error", f"外部 region_color_engine 校验失败（{region}）：{exc}", details={"errors": [{"loc": ["regions", region], "msg": str(exc), "type": "value_error"}]})


def normalize_retouch_overrides(params: dict[str, Any] | None) -> dict[str, Any]:
    """Force professional engine + face_slim=0 + geometry zeros; validate via read-only retouch_engine."""
    if params is None:
        params = {}
    if not isinstance(params, dict):
        raise EngineError("validation_error", "retouch params 必须是对象")
    bad_internal = [str(k) for k in params if str(k).startswith("_") or k == "allow_restricted_research"]
    if bad_internal:
        raise EngineError(
            "validation_error",
            f"retouch 参数不允许内部键：{sorted(bad_internal)}",
            details={"unknown_keys": sorted(bad_internal), "allowed_keys": sorted(RETOUCH_ALLOWED_KEYS)},
        )
    unknown = sorted(set(params) - RETOUCH_ALLOWED_KEYS)
    if unknown:
        raise EngineError(
            "unknown_param",
            f"retouch 参数出现未声明的键：{unknown}",
            details={"unknown_keys": unknown, "allowed_keys": sorted(RETOUCH_ALLOWED_KEYS)},
        )
    engine = params.get("engine")
    if engine is not None and (not isinstance(engine, str) or engine.lower() not in RETOUCH_ENGINES):
        raise EngineError("validation_error", f"retouch.engine 只能是 professional 系引擎，收到 {engine!r}", details={"allowed_engines": sorted(RETOUCH_ENGINES)})
    if "semantic" in params and params["semantic"] not in RETOUCH_SEMANTIC_VALUES:
        raise EngineError("validation_error", f"retouch.semantic 只能是 {sorted(RETOUCH_SEMANTIC_VALUES)}", details={"allowed_semantics": sorted(RETOUCH_SEMANTIC_VALUES)})
    for key in RETOUCH_BOOL_KEYS:
        if key in params and not isinstance(params[key], bool):
            raise EngineError(
                "validation_error",
                f"retouch.{key} 必须是布尔值 true/false",
                details={"key": key, "requested": params[key]},
            )
    for key in RETOUCH_GEOMETRY_ZERO_KEYS:
        if key in params and params[key] != 0 and params[key] != 0.0:
            raise EngineError(
                "validation_error",
                "本引擎轮廓统一由原生 P6S 曲线/形体子模块负责，请保持 face_slim=0，避免五官变形；如需调整轮廓请用 contour_preset / contour_enable / contour_amount / body_enable",
                details={"key": key, "requested": params[key], "required": 0.0},
            )
    if "identity_guard" in params and float(params["identity_guard"]) != 1.0:
        raise EngineError("validation_error", "retouch.identity_guard 在生产模式下必须保持 1.0", details={"key": "identity_guard", "requested": params["identity_guard"], "required": 1.0})

    clean: dict[str, Any] = {
        "engine": "professional",
        "face_slim": 0.0,
        "nose_slim": 0.0,
        "eye_enlarge": 0.0,
        "body_slim": 0.0,
        "normal_relight": 0.0,
        "identity_guard": 1.0,
        "skin_enable": True,
        "contour_enable": True,
        "body_enable": True,
        "contour_amount": 1.0,
        "body_amount": 1.0,
    }
    for key, value in params.items():
        if key in ("engine",) or value is None:
            continue
        if key == "semantic":
            clean["semantic"] = value
            continue
        if key in RETOUCH_BOOL_KEYS:
            clean[key] = bool(value)
            continue
        if key in RETOUCH_FLOAT_RANGES:
            if not _is_number(value):
                raise EngineError("validation_error", f"retouch.{key} 必须是有限数值", details={"errors": [{"loc": ["params", key], "msg": "not a finite number", "type": "number_type"}]})
            clean[key] = float(value)

    from . import bootstrap

    ext = bootstrap.external_modules()
    try:
        # Engine-side P6S switches/amounts are intentionally outside the external ppe schema.
        external_input = {k: v for k, v in clean.items() if k not in RETOUCH_ENGINE_ONLY_KEYS}
        validated = ext.retouch_engine.validate_retouch_overrides(external_input, strict_v2=True)
    except ValueError as exc:
        raise EngineError("validation_error", f"外部 retouch_engine 校验失败：{exc}", details={"errors": [{"loc": ["params"], "msg": str(exc), "type": "value_error"}]})
    # ensure identity_guard stays 1.0 (external validator would reject otherwise)
    validated["identity_guard"] = 1.0
    for key in RETOUCH_BOOL_KEYS:
        validated[key] = bool(clean[key])
    for key in ("contour_amount", "body_amount"):
        validated[key] = float(clean[key])
    return validated


def validate_contour_preset(name: str | None) -> str:
    from .retouch import registry

    preset = config.DEFAULT_CONTOUR_PRESET if name is None else str(name)
    canonical = registry.canonical_contour_preset(preset)
    allowed = config.contour_whitelist()
    if canonical not in allowed:
        raise EngineError(
            "validation_error",
            f"contour_preset {preset!r} 不在已注册轮廓方案内（绝不静默回退默认 preset）",
            details={"requested": preset, "allowed_presets": allowed},
        )
    return canonical


def validate_snow_config(snow: dict[str, Any] | None) -> dict[str, Any]:
    """Validate & merge snow config via read-only snow_engine.merged_snow (unknown keys rejected)."""
    from . import bootstrap

    if snow is None:
        snow = {}
    if not isinstance(snow, dict):
        raise EngineError("validation_error", "snow 必须是 JSON 对象")
    ext = bootstrap.external_modules()
    unknown = sorted(set(snow) - SNOW_TOP_KEYS)
    if unknown:
        raise EngineError(
            "unknown_param",
            f"snow 中出现未声明的键：{unknown}（注意强度键是 density，不是 intensity）",
            details={"unknown_keys": unknown, "allowed_keys": sorted(SNOW_TOP_KEYS)},
        )
    if "layers" in snow and isinstance(snow["layers"], list):
        for i, layer in enumerate(snow["layers"]):
            if isinstance(layer, dict):
                bad = sorted(set(layer) - SNOW_LAYER_KEYS)
                if bad:
                    raise EngineError(
                        "unknown_param",
                        f"snow.layers[{i}] 出现未声明的键：{bad}",
                        details={"unknown_keys": bad, "allowed_keys": sorted(SNOW_LAYER_KEYS)},
                    )
    try:
        return ext.snow_engine.merged_snow(copy.deepcopy(snow))
    except ValueError as exc:
        msg = str(exc)
        code = "unknown_param" if "Unsupported snow" in msg else "validation_error"
        raise EngineError(code, f"snow 配置非法：{msg}", details={"errors": [{"loc": ["snow"], "msg": msg, "type": "value_error"}]})


def default_snow_config() -> dict[str, Any]:
    cfg = config.snow_defaults()
    return validate_snow_config(cfg)


# ------------------------------------------------------------- colour request assembly


def _apply_grade_absolute(planned: dict[str, Any], patch: dict[str, Any]) -> None:
    for key, value in (patch or {}).items():
        if key in {"hsl", "split_tone", "regions"} and isinstance(value, dict):
            planned[key] = deep_merge(planned.get(key) or {}, value)
        else:
            planned[key] = copy.deepcopy(value)


def _apply_regions_absolute(planned: dict[str, Any], regions: dict[str, Any]) -> None:
    if not regions:
        return
    dst = planned.setdefault("regions", {})
    for region, adjustment in regions.items():
        if isinstance(adjustment, dict):
            dst[region] = deep_merge(dst.get(region) or {}, adjustment)
        else:
            dst[region] = copy.deepcopy(adjustment)


def assemble_planned_grade(base: dict[str, Any], payload: dict[str, Any]) -> tuple[dict[str, Any], list[dict[str, Any]], list[str]]:
    """Merge absolute grade/regions then additive deltas on a base planned_grade; clamp + validate."""
    from .presets import _add_grade_numbers, _add_regions

    planned = copy.deepcopy(base or {})
    _apply_grade_absolute(planned, payload.get("grade") or {})
    _apply_regions_absolute(planned, payload.get("regions") or {})
    if payload.get("grade_delta"):
        _add_grade_numbers(planned, payload["grade_delta"])
    if payload.get("regions_delta"):
        # validate region names first (unknown_param instead of silently adding a bogus region)
        for region in (payload["regions_delta"] or {}):
            if region not in REGION_ORDER:
                raise EngineError(
                    "unknown_param",
                    f"regions_delta 中出现未知区域：{region}（没有 face 区域，面部属于 skin）",
                    details={"unknown_keys": [region], "allowed_keys": list(REGION_ORDER)},
                )
        _add_regions(planned, payload["regions_delta"])

    planned, clamped, warnings = apply_clamps(planned)
    validate_planned_grade_external(planned)

    from . import bootstrap

    ext = bootstrap.external_modules()
    try:
        if not ext.color_engine.grade_has_effective_adjustment(planned):
            warnings.append(NEUTRAL_GRADE_WARNING)
    except Exception:
        pass
    return planned, clamped, warnings


def base_planned_for_color(mode: str, preset_id: str | None, current_planned: dict[str, Any] | None) -> dict[str, Any]:
    """Choose the base planned_grade for color.apply / color.grade.

    - preset_id given  -> resolved preset (self-contained) is the base (mode only affects subsequent overlay)
    - no preset_id, mode=merge -> current effective colour layer, else cream_warm_base
    - no preset_id, mode=replace -> empty base
    """
    if preset_id is not None:
        return resolve_preset_planned_grade(preset_id)
    if mode == "replace":
        return {}
    if current_planned:
        return copy.deepcopy(current_planned)
    return resolve_preset_planned_grade("cream_warm_base")


# ------------------------------------------------------------------- schema export


def _whitelist_info() -> dict[str, Any]:
    from .retouch import registry

    wl = config.contour_whitelist()
    return {
        "default_preset": config.DEFAULT_CONTOUR_PRESET,
        "whitelist": wl,
        "registry": "native_p6s",
        "legacy_aliases": dict(registry.LEGACY_CONTOUR_ALIASES),
    }


def command_schema_entries() -> dict[str, dict[str, Any]]:
    from .bus import COMMANDS

    entries: dict[str, dict[str, Any]] = {}
    for name in sorted(COMMAND_MODELS):
        model = COMMAND_MODELS[name]
        spec = COMMANDS.get(name) if isinstance(COMMANDS, dict) else None
        entries[name] = {
            "description": COMMAND_DESCRIPTIONS.get(name, ""),
            "input_schema": model.model_json_schema(),
            "mutates_project": bool(getattr(spec, "mutates_project", name in MUTATES_PROJECT_COMMANDS)),
            "requires_state_token_mcp": bool(getattr(spec, "requires_state_token_mcp", name in REQUIRES_STATE_TOKEN_ON_MCP)),
        }
    return entries


def build_schema_get(command: str | None = None) -> dict[str, Any]:
    from .bus import list_commands

    all_commands = list_commands()
    if command is not None:
        if command not in COMMAND_MODELS:
            raise EngineError(
                "unknown_command",
                f"未知命令：{command}",
                details={"available_commands": all_commands},
            )
        selected = [command]
    else:
        selected = all_commands

    entries = command_schema_entries()
    commands = {name: entries[name] for name in selected if name in entries}
    return {
        "command": command,
        "commands": commands,
        "available_commands": all_commands,
        "grade_ranges": {k: [float(v[0]), float(v[1])] for k, v in GRADE_NUMERIC_RANGES.items()},
        "presets": list_presets(),
        "contour": _whitelist_info(),
        "mcp_require_state_token": config.require_state_token_on_mcp(),
        "engine_version": __version__,
    }


def build_schema_snapshot() -> dict[str, Any]:
    """The exported schemas/commands.schema.json content (must equal runtime generation)."""

    def _no_bus() -> dict[str, Any]:
        entries: dict[str, Any] = {}
        for name in sorted(COMMAND_MODELS):
            model = COMMAND_MODELS[name]
            entries[name] = {
                "description": COMMAND_DESCRIPTIONS.get(name, ""),
                "input_schema": model.model_json_schema(),
                "mutates_project": name in MUTATES_PROJECT_COMMANDS,
                "requires_state_token_mcp": name in REQUIRES_STATE_TOKEN_ON_MCP,
            }
        return entries

    return {
        "engine_version": __version__,
        "commands": _no_bus(),
        "grade_ranges": {k: [float(v[0]), float(v[1])] for k, v in GRADE_NUMERIC_RANGES.items()},
    }


def write_schema_snapshot(path: str | Path) -> Path:
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(build_schema_snapshot(), ensure_ascii=False, indent=2, sort_keys=True), encoding="utf-8")
    return path


def _main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="python -m photo_engine.schemas")
    parser.add_argument("--export", default=None)
    args = parser.parse_args(argv)
    if args.export:
        out = write_schema_snapshot(args.export)
        sys.stdout.write(json.dumps({"ok": True, "exported": str(Path(out).resolve())}, ensure_ascii=False) + "\n")
        return 0
    sys.stdout.write(json.dumps(build_schema_snapshot(), ensure_ascii=False) + "\n")
    return 0


if __name__ == "__main__":
    sys.exit(_main())
