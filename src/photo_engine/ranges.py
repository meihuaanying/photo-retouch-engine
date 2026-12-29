"""Authoritative numeric ranges / key sets, transcribed from the read-only external sources.

Sources (read 2026-12-27):
- color_engine.py L70-85  GRADE_NUMERIC_RANGES / _HSL_KEYS / _HEX_RE
- region_color_engine.py L16-78 REGION_ORDER / REGION_META / REGION_ADJUST_KEYS
- retouch_engine.py L29-49 PRO_RANGES
- snow_engine.py L21-38, L48-115 DEFAULT_SNOW / TOP_KEYS / layer validation ranges
"""
from __future__ import annotations

import re

GRADE_NUMERIC_RANGES: dict[str, tuple[float, float]] = {
    "exposure": (-3.0, 3.0),
    "temperature": (-100.0, 100.0),
    "tint": (-100.0, 100.0),
    "contrast": (-100.0, 100.0),
    "highlights": (-100.0, 100.0),
    "shadows": (-100.0, 100.0),
    "whites": (-100.0, 100.0),
    "blacks": (-100.0, 100.0),
    "vibrance": (-100.0, 100.0),
    "saturation": (-100.0, 100.0),
    "clarity": (-100.0, 100.0),
    "fade": (0.0, 100.0),
    "grain": (0.0, 100.0),
}
GRAIN_SEED_RANGE = (0, 2147483647)
GRADE_TOP_KEYS = set(GRADE_NUMERIC_RANGES) | {"grain_seed", "split_tone", "hsl"}
GRADE_DESIGNED_KEYS = {"skin_protection", "regions"}
GRADE_ALL_KEYS = GRADE_TOP_KEYS | GRADE_DESIGNED_KEYS
SPLIT_TONE_KEYS = {"shadows", "highlights", "strength"}
HSL_KEYS = {"red", "orange", "yellow", "green", "cyan", "blue", "purple", "magenta", "aqua"}
HSL_SUBKEYS = {"hue", "saturation", "luminance"}
HEX_RE = re.compile(r"^#?[0-9a-fA-F]{6}$")

REGION_ORDER = ("background", "subject", "clothing", "hair", "skin")
REGION_META_KEYS = {"enabled", "feather", "on_missing", "description"}
REGION_ADJUST_KEYS = tuple(GRADE_NUMERIC_RANGES)
REGION_ALL_KEYS = set(REGION_ADJUST_KEYS) | REGION_META_KEYS
REGION_FEATHER_RANGE = (0.0, 200.0)
REGION_ON_MISSING_VALUES = {"report", "error"}

RETOUCH_FLOAT_RANGES: dict[str, tuple[float, float]] = {
    "blemish": (0.0, 1.0),
    "smoothing": (0.0, 1.0),
    "even_tone": (0.0, 1.0),
    "brightness": (-0.1, 0.1),
    "texture": (0.0, 1.5),
    "dodge_burn": (0.0, 1.0),
    "under_eye": (0.0, 1.0),
    "feature_clarity": (0.0, 1.0),
    "hair_detail": (0.0, 1.0),
    "hair_finish": (0.0, 1.0),
    "cloth_finish": (0.0, 1.0),
    "body_skin_finish": (0.0, 1.0),
    "background_finish": (0.0, 1.0),
    "face_slim": (0.0, 1.0),
    "nose_slim": (0.0, 1.0),
    "eye_enlarge": (0.0, 1.0),
    "body_slim": (0.0, 1.0),
    "normal_relight": (0.0, 1.0),
    "identity_guard": (0.0, 1.0),
    # P6S native contour/body submodule controls (engine-side; never passed to external ppe).
    "contour_amount": (0.0, 1.0),
    "body_amount": (0.0, 1.0),
}
RETOUCH_BOOL_KEYS = ("contour_enable", "body_enable", "skin_enable")
RETOUCH_ENGINE_ONLY_KEYS = {"contour_enable", "body_enable", "skin_enable", "contour_amount", "body_amount"}
# Geometry / reshape keys are forced 0.0 by this engine (outer contour is the native P6S fairing, not geometric warps).
RETOUCH_GEOMETRY_ZERO_KEYS = ("face_slim", "nose_slim", "eye_enlarge", "body_slim", "normal_relight")
RETOUCH_ALLOWED_KEYS = set(RETOUCH_FLOAT_RANGES) | {"engine", "semantic"} | set(RETOUCH_BOOL_KEYS)
RETOUCH_ENGINES = {"professional", "pro", "professional-natural"}
RETOUCH_SEMANTIC_VALUES = {"auto", "mediapipe"}

SNOW_TOP_KEYS = {
    "enabled", "density", "wind_angle", "gust", "face_protect", "luma_adapt",
    "layers", "skip_scene", "skip_scenes",
}
SNOW_LAYER_KEYS = {"name", "count", "radius", "opacity", "softness", "streak"}
SNOW_NUMERIC_RANGES = {
    "density": (0.0, 10.0),
    "wind_angle": (-90.0, 90.0),
    "gust": (0.0, 1.0),
    "face_protect": (0.0, 1.0),
    "luma_adapt": (0.0, 1.0),
}
SNOW_LAYER_COUNT_RANGE = (0, 100000)
SNOW_LAYER_RADIUS_RANGE = (0.1, 100.0)
SNOW_LAYER_OPACITY_RANGE = (0.0, 1.0)
SNOW_LAYER_SOFTNESS_RANGE = (0.0, 50.0)
SNOW_LAYER_STREAK_RANGE = (0.0, 50.0)

SKIN_PROTECTION_LOW = 0.4
SKIN_PROTECTION_WARNING = "skin_protection 低于 0.4，高全局饱和度或色温可能渗入皮肤导致橘脸/红脸蛋，请确认是否刻意为之"
NEUTRAL_GRADE_WARNING = "grade 全为中性值，当前分支将不产生调色变化"


def clamp_number(value: float, low: float, high: float) -> float:
    return float(low) if value < low else float(high) if value > high else float(value)
