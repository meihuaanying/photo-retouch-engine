"""Native contour / body-fairing preset registry (code-registered + config-extensible)."""
from __future__ import annotations

import copy
from typing import Any

DEFAULT_CONTOUR_PRESET = "P6S_正脸柔塑B"

# 1:1 port of the four user-accepted P6S profiles from
# verified_profiles_and_params.json / _官方轮廓修容统一驱动.py.
BUILTIN_CONTOUR_PROFILES: dict[str, dict[str, Any]] = {
    "P6S_侧转脸顺线A": {
        "name": "P6S_侧转脸顺线A",
        "lat_pct": 0.0, "smooth_amt": 1.0, "max_fair_frac": 0.060,
        "fair_sigma1_frac": 0.055, "fair_sigma2_frac": 0.095,
        "body_smooth_amt": 1.0, "body_max_dx_frac": 0.012,
    },
    "P6S_正脸柔塑B": {
        "name": "P6S_正脸柔塑B",
        "lat_pct": 0.018, "smooth_amt": 1.0, "max_fair_frac": 0.060,
        "fair_sigma1_frac": 0.055, "fair_sigma2_frac": 0.095,
        "body_smooth_amt": 1.0, "body_max_dx_frac": 0.012,
    },
    "P6S_侧转脸顺线C": {
        "name": "P6S_侧转脸顺线C",
        "lat_pct": 0.0, "smooth_amt": 1.0, "max_fair_frac": 0.060,
        "fair_sigma1_frac": 0.050, "fair_sigma2_frac": 0.088,
        "body_smooth_amt": 1.0, "body_max_dx_frac": 0.012,
    },
    "P6S_正脸柔塑D": {
        "name": "P6S_正脸柔塑D",
        "lat_pct": 0.018, "smooth_amt": 1.0, "max_fair_frac": 0.060,
        "fair_sigma1_frac": 0.055, "fair_sigma2_frac": 0.095,
        "body_smooth_amt": 1.0, "body_max_dx_frac": 0.012,
    },
}

# Old saved projects may still name the retired P5 preset.  It is never executed:
# it maps to the accepted P6S default profile (no P5 dry-jaw/shadow logic anywhere).
LEGACY_CONTOUR_ALIASES: dict[str, str] = {"P5_自然曲线精修": DEFAULT_CONTOUR_PRESET}

PROFILE_NUMERIC_KEYS = (
    "lat_pct", "smooth_amt", "max_fair_frac", "fair_sigma1_frac",
    "fair_sigma2_frac", "body_smooth_amt", "body_max_dx_frac",
)
PROFILE_BOUNDS: dict[str, tuple[float, float]] = {
    "lat_pct": (0.0, 0.08),
    "smooth_amt": (0.0, 1.0),
    "max_fair_frac": (0.0, 0.15),
    "fair_sigma1_frac": (0.01, 0.15),
    "fair_sigma2_frac": (0.01, 0.25),
    "body_smooth_amt": (0.0, 1.0),
    "body_max_dx_frac": (0.0, 0.04),
}


def _custom_profiles(cfg: dict[str, Any] | None) -> dict[str, Any]:
    engine = (cfg or {}).get("engine") if isinstance(cfg, dict) else None
    contour = engine.get("contour") if isinstance(engine, dict) else None
    if not isinstance(contour, dict):
        return {}
    extra = contour.get("profiles",
                        contour.get("extra_profiles",
                                    contour.get("custom_profiles", {})))
    return extra if isinstance(extra, dict) else {}


def load_contour_profiles(cfg: dict[str, Any] | None = None) -> dict[str, dict[str, Any]]:
    """Builtin registry + optional ``engine.contour.profiles`` config extensions."""
    if cfg is None:
        from .. import config

        cfg = config.load_config()
    profiles = copy.deepcopy(BUILTIN_CONTOUR_PROFILES)
    base = BUILTIN_CONTOUR_PROFILES[DEFAULT_CONTOUR_PRESET]
    for raw_name, overrides in _custom_profiles(cfg).items():
        name = str(raw_name or "").strip()
        if not name or name.startswith("_") or not isinstance(overrides, dict):
            continue
        merged = copy.deepcopy(base)
        merged.update(overrides)
        merged["name"] = name
        ok = True
        for key in PROFILE_NUMERIC_KEYS:
            value = merged.get(key)
            lo, hi = PROFILE_BOUNDS[key]
            try:
                fv = float(value)
            except (TypeError, ValueError):
                ok = False
                break
            if not (fv >= lo and fv <= hi):
                ok = False
                break
            merged[key] = fv
        if ok:
            profiles[name] = merged
    return profiles


def contour_profile_names(cfg: dict[str, Any] | None = None) -> list[str]:
    return list(load_contour_profiles(cfg).keys())


def canonical_contour_preset(name: str | None, cfg: dict[str, Any] | None = None) -> str:
    preset = DEFAULT_CONTOUR_PRESET if name is None else str(name)
    return LEGACY_CONTOUR_ALIASES.get(preset, preset)


def get_contour_profile(name: str | None, cfg: dict[str, Any] | None = None) -> dict[str, Any]:
    profiles = load_contour_profiles(cfg)
    canonical = canonical_contour_preset(name)
    if canonical not in profiles:
        raise KeyError(canonical)
    return dict(profiles[canonical])
