"""Built-in colour recipes (from real-world validated parameters) and preset inheritance resolution."""
from __future__ import annotations

import copy
import math
from typing import Any

from .editstack import deep_merge
from .errors import EngineError
from .ranges import (
    GRAIN_SEED_RANGE,
    GRADE_NUMERIC_RANGES,
    HSL_KEYS,
    HSL_SUBKEYS,
    REGION_ADJUST_KEYS,
    REGION_ORDER,
)

_DEFAULT_RETOUCH = {
    "engine": "professional",
    "face_slim": 0.0,
    "nose_slim": 0.0,
    "eye_enlarge": 0.0,
    "body_slim": 0.0,
    "normal_relight": 0.0,
    "identity_guard": 1.0,
}

BUILTIN_PRESETS: dict[str, dict[str, Any]] = {
    "cream_warm_base": {
        "id": "cream_warm_base",
        "name": "奶油暖透·方案2底（基础底稿）",
        "description": "逐张调色底稿：暖奶油色温 + 柔和高光，皮肤保护罩 0.72，白里透红方案 A/B 均以此派生。",
        "base_preset": None,
        "recommended_scene": "indoor/outdoor",
        "grade": {
            "exposure": 0.36,
            "highlights": -35.0,
            "whites": 13.0,
            "saturation": 16.0,
            "temperature": 10.0,
            "tint": 4.0,
            "contrast": 0.0,
            "shadows": 0.0,
            "vibrance": 0.0,
            "skin_protection": 0.72,
        },
        "split_tone": {"shadows": "#35566b", "highlights": "#ffe7cd", "strength": 14.0},
        "hsl": {
            "orange": {"hue": 0.0, "saturation": 4.0, "luminance": 8.0},
            "red": {"hue": 0.0, "saturation": 4.0, "luminance": 4.0},
            "blue": {"hue": 0.0, "saturation": -8.0, "luminance": 0.0},
        },
        "regions": {
            "skin": {
                "exposure": 0.08,
                "highlights": -8.0,
                "temperature": 2.0,
                "saturation": 4.0,
                "feather": 24.0,
                "on_missing": "report",
            },
            "background": {
                "saturation": -10.0,
                "highlights": -12.0,
                "temperature": -4.0,
                "feather": 30.0,
                "on_missing": "report",
            },
        },
        "retouch_defaults": _DEFAULT_RETOUCH,
        "contour_preset": "P6S_正脸柔塑B",
    },
    "natural_clear_base": {
        "id": "natural_clear_base",
        "name": "自然清透底（继承奶油暖透，略低曝光/高光）",
        "description": "继承 cream_warm_base，仅把曝光 0.36→0.28、高光 -35→-30、白阶 13→10，观感更清透。",
        "base_preset": "cream_warm_base",
        "recommended_scene": "indoor/outdoor",
        "grade": {"exposure": 0.28, "highlights": -30.0, "whites": 10.0},
        "retouch_defaults": _DEFAULT_RETOUCH,
        "contour_preset": "P6S_正脸柔塑B",
    },
    "porcelain_rosy": {
        "id": "porcelain_rosy",
        "name": "方案A 净白微粉（冷白皮）",
        "description": "奶油暖透底上：环境更清透偏冷、降对比，橙色降饱和提亮去黄，皮肤 tint 增量 +3 自然透粉；skin_protection 保留底稿 0.72。",
        "base_preset": "cream_warm_base",
        "recommended_scene": "indoor/outdoor",
        "grade_delta": {
            "temperature": -12.0,
            "tint": -1.0,
            "whites": 5.0,
            "highlights": -4.0,
            "shadows": 4.0,
            "saturation": -4.0,
            "vibrance": 0.0,
            "contrast": -5.0,
            "exposure": 0.03,
        },
        "split_tone": {"highlights": "#eef2ff", "shadows": "#254a80", "strength": 16.0},
        "hsl_delta": {
            "orange": {"hue": 0.0, "saturation": -6.0, "luminance": 5.0},
            "yellow": {"hue": 0.0, "saturation": -10.0, "luminance": 3.0},
            "red": {"hue": 0.0, "saturation": -3.0, "luminance": 1.0},
        },
        "regions_delta": {
            "skin": {"exposure": 0.04, "tint": 3.0, "temperature": 0.0, "saturation": -4.0, "highlights": -2.0}
        },
        "retouch_defaults": _DEFAULT_RETOUCH,
        "contour_preset": "P6S_正脸柔塑B",
    },
    "vital_cream_rosy": {
        "id": "vital_cream_rosy",
        "name": "方案B 元气粉白（奶油暖融肌）",
        "description": (
            "方案B 元气粉白（奶油暖融肌）：奶油暖透底上做微暖高对比的净白透粉，与冷白低对比的 porcelain_rosy 区分。"
            "grade_delta（相对 cream_warm_base 底稿的增量→合并后 planned 终值）：temperature -7.7→+2.3、tint +1.5→5.5、"
            "saturation -5.5→10.5、vibrance 0→0、contrast +9.5→+9.5、exposure +0.12→0.48、whites +8→21、highlights -3→-38、shadows +3→+3；"
            "split_tone（绝对值）：暖奶油高光 #ffe9c8 + 冷蓝灰阴影 #3a5268、strength 18（不再用暖棕阴影压肤）；"
            "hsl_delta（相对底稿增量→终值）：orange 饱和 -22→-18 / 明度 +6→+14、yellow 饱和 -24→-24 / 明度 +5→+5、"
            "red 饱和 -6→-2 / 明度 +1→+5、blue 饱和 +28→+20、green 饱和 +30→+30、cyan 饱和 +20→+20；"
            "regions_delta.skin（增量→终值）：temperature -11.2→-9.2、saturation -11→-7、tint +2.6→2.6、exposure +0.03→0.11、highlights -2→-10；"
            "regions_delta.background（增量→终值）：temperature +7→+3、saturation +8→-2、highlights +2→-10、tint +3→3，"
            "只做温和微暖奶油背景，不再靠 background temperature=-40 猛压冷或拉高饱和硬凑区分度。"
            "目标：奶油暖环境 + 净白透粉，mean skin Lab da +0.5~+1.8 / db <= +1.0；skin_protection 保持 0.72。"
        ),
        "base_preset": "cream_warm_base",
        "recommended_scene": "indoor/outdoor",
        "grade_delta": {
            "temperature": -7.7,
            "tint": 1.5,
            "whites": 8.0,
            "highlights": -3.0,
            "shadows": 3.0,
            "saturation": -5.5,
            "vibrance": 0.0,
            "contrast": 9.5,
            "exposure": 0.12,
        },
        "split_tone": {"highlights": "#ffe9c8", "shadows": "#3a5268", "strength": 18.0},
        "hsl_delta": {
            "orange": {"hue": 0.0, "saturation": -22.0, "luminance": 6.0},
            "yellow": {"hue": 0.0, "saturation": -24.0, "luminance": 5.0},
            "red": {"hue": 0.0, "saturation": -6.0, "luminance": 1.0},
            "blue": {"hue": 0.0, "saturation": 28.0, "luminance": 0.0},
            "green": {"hue": 0.0, "saturation": 30.0, "luminance": 0.0},
            "cyan": {"hue": 0.0, "saturation": 20.0, "luminance": 0.0},
        },
        "regions_delta": {
            "skin": {"exposure": 0.03, "tint": 2.6, "temperature": -11.2, "saturation": -11.0, "highlights": -2.0},
            "background": {"temperature": 7.0, "saturation": 8.0, "highlights": 2.0, "tint": 3.0}
        },
        "retouch_defaults": _DEFAULT_RETOUCH,
        "contour_preset": "P6S_正脸柔塑B",
    },
}


def get_preset(preset_id: str) -> dict[str, Any]:
    if preset_id not in BUILTIN_PRESETS:
        raise EngineError(
            "validation_error",
            f"不存在的内置预设：{preset_id!r}",
            details={"preset_id": preset_id, "available_presets": sorted(BUILTIN_PRESETS)},
        )
    return BUILTIN_PRESETS[preset_id]


def list_presets() -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    for preset in BUILTIN_PRESETS.values():
        out.append(
            {
                "id": preset["id"],
                "name": preset["name"],
                "description": preset["description"],
                "base_preset": preset.get("base_preset"),
                "recommended_scene": preset.get("recommended_scene", "unknown"),
                "retouch_defaults": copy.deepcopy(preset.get("retouch_defaults", _DEFAULT_RETOUCH)),
                "contour_preset": preset.get("contour_preset", "P6S_正脸柔塑B"),
            }
        )
    return out


def _clip(value: float, lo: float, hi: float) -> float:
    return float(lo) if value < lo else float(hi) if value > hi else float(value)


def _add_grade_numbers(target: dict[str, Any], delta: dict[str, Any]) -> None:
    for key, value in delta.items():
        if key in GRADE_NUMERIC_RANGES:
            lo, hi = GRADE_NUMERIC_RANGES[key]
            target[key] = round(_clip(float(target.get(key, 0.0) or 0.0) + float(value), lo, hi), 6)
        elif key == "grain_seed":
            lo, hi = GRAIN_SEED_RANGE
            target[key] = int(_clip(float(target.get(key, 42) or 42) + float(value), lo, hi))
        elif key == "skin_protection":
            target[key] = round(_clip(float(target.get(key, 0.65) or 0.0) + float(value), 0.0, 1.0), 6)
        elif key == "hsl":
            _add_hsl(target, value)
        elif key == "split_tone":
            _add_split_tone(target, value)
        elif key == "regions":
            _add_regions(target, value)
        else:  # pragma: no cover - guarded by validate_planned_grade later
            target[key] = copy.deepcopy(value)


def _add_hsl(target: dict[str, Any], delta: dict[str, Any]) -> None:
    hsl = target.setdefault("hsl", {})
    for color, adjustments in (delta or {}).items():
        if color not in HSL_KEYS:
            raise EngineError("unknown_param", f"不支持的 HSL 颜色：{color}", details={"allowed_keys": sorted(HSL_KEYS)})
        dst = hsl.setdefault(color, {})
        for sub, value in (adjustments or {}).items():
            if sub not in HSL_SUBKEYS:
                raise EngineError(
                    "unknown_param", f"HSL {color} 只接受 hue/saturation/luminance，收到 {sub!r}", details={"allowed_keys": sorted(HSL_SUBKEYS)}
                )
            dst[sub] = round(_clip(float(dst.get(sub, 0.0) or 0.0) + float(value), -100.0, 100.0), 6)


def _add_split_tone(target: dict[str, Any], delta: dict[str, Any]) -> None:
    st = target.setdefault("split_tone", {"shadows": "#000000", "highlights": "#000000", "strength": 0.0})
    for key, value in (delta or {}).items():
        if key == "strength":
            st["strength"] = round(_clip(float(st.get("strength", 0.0) or 0.0) + float(value), 0.0, 100.0), 6)
        else:
            st[key] = value


def _add_regions(target: dict[str, Any], delta: dict[str, Any]) -> None:
    regions = target.setdefault("regions", {})
    for region, adjustments in (delta or {}).items():
        if region not in REGION_ORDER:
            raise EngineError("unknown_param", f"不支持的区域：{region}", details={"allowed_keys": list(REGION_ORDER)})
        dst = regions.setdefault(region, {})
        for key, value in (adjustments or {}).items():
            if key in REGION_ADJUST_KEYS:
                lo, hi = GRADE_NUMERIC_RANGES[key]
                dst[key] = round(_clip(float(dst.get(key, 0.0) or 0.0) + float(value), lo, hi), 6)
            elif key == "feather":
                dst[key] = round(_clip(float(dst.get(key, 24.0) or 0.0) + float(value), 0.0, 200.0), 6)
            else:
                dst[key] = copy.deepcopy(value)


def _preset_chain(preset_id: str) -> list[dict[str, Any]]:
    chain: list[dict[str, Any]] = []
    seen: set[str] = set()
    current: str | None = preset_id
    while current:
        if current in seen:
            raise EngineError("internal_error", f"预设继承出现循环：{preset_id}")
        seen.add(current)
        preset = get_preset(current)
        chain.append(preset)
        current = preset.get("base_preset")
    chain.reverse()
    return chain


def resolve_preset_planned_grade(preset_id: str) -> dict[str, Any]:
    """Resolve inheritance -> full self-contained absolute planned_grade (clamped, regions cleaned)."""
    chain = _preset_chain(preset_id)
    planned: dict[str, Any] = {}

    for preset in chain:
        # absolute values
        if preset.get("grade"):
            for key, value in preset["grade"].items():
                if key in {"hsl", "split_tone", "regions"} and isinstance(value, dict):
                    planned[key] = deep_merge(planned.get(key) or {}, value)
                else:
                    planned[key] = copy.deepcopy(value)
        for key in ("split_tone", "hsl", "regions"):
            if preset.get(key):
                planned[key] = deep_merge(planned.get(key) or {}, preset[key])
        # additive deltas applied in chain order
        if preset.get("grade_delta"):
            _add_grade_numbers(planned, preset["grade_delta"])
        if preset.get("hsl_delta"):
            _add_hsl(planned, preset["hsl_delta"])
        if preset.get("regions_delta"):
            _add_regions(planned, preset["regions_delta"])

    # make it self-contained: fill neutral defaults for missing grade numeric keys
    for key, (lo, _hi) in GRADE_NUMERIC_RANGES.items():
        planned.setdefault(key, float(lo) if lo > 0 else 0.0)
    planned.setdefault("grain_seed", 42)
    planned.setdefault("skin_protection", 0.65)
    planned.setdefault("split_tone", {"shadows": "#000000", "highlights": "#000000", "strength": 0.0})
    planned.setdefault("hsl", {})
    planned.setdefault("regions", {})

    # clean all-zero / disabled regions (external validate_region_adjustments rejects all-zero regions)
    cleaned_regions: dict[str, dict] = {}
    for region, adjustments in planned.get("regions", {}).items():
        if not isinstance(adjustments, dict):
            continue
        if adjustments.get("enabled") is False:
            continue
        nonzero = any(
            isinstance(adjustments.get(k), (int, float)) and not isinstance(adjustments.get(k), bool) and float(adjustments.get(k)) != 0.0
            for k in REGION_ADJUST_KEYS
        )
        if not nonzero:
            continue
        cleaned_regions[region] = adjustments
    planned["regions"] = cleaned_regions
    return planned
