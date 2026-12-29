"""Configuration loading: configs/default.yaml plus environment overrides (fresh each call)."""
from __future__ import annotations

import copy
import json
import os
from pathlib import Path
from typing import Any, Iterable

import yaml

from .paths import repo_root
from .retouch.registry import DEFAULT_CONTOUR_PRESET


def config_path() -> Path:
    return repo_root() / "configs" / "default.yaml"


def local_config_path() -> Path:
    """Optional untracked local override (gitignored configs/local.yaml, or PHOTO_ENGINE_LOCAL_CONFIG)."""
    env = os.environ.get("PHOTO_ENGINE_LOCAL_CONFIG", "").strip()
    if env:
        return Path(env)
    return repo_root() / "configs" / "local.yaml"


def _deep_merge(base: dict[str, Any], override: dict[str, Any]) -> dict[str, Any]:
    """Recursively merge dicts; non-dict values replace the base value.

    ``engine.security.protected_directories`` is the one exception handled after the merge:
    it is a hard-floor union (defaults + local + env + extras) and can never shrink.
    """
    out = copy.deepcopy(base)
    for key, value in override.items():
        if isinstance(value, dict) and isinstance(out.get(key), dict):
            out[key] = _deep_merge(out[key], value)
        else:
            out[key] = copy.deepcopy(value)
    return out


def _string_items(value: Any) -> list[str]:
    """Return only real, non-empty string entries from a list-like override value."""
    if not isinstance(value, list):
        return []
    return [item for item in value if isinstance(item, str) and item.strip()]


def _dedupe_paths(*groups: Iterable[str]) -> list[str]:
    """Ordered de-duplication by the same normalization used by the path guard."""
    from .paths import _norm

    out: list[str] = []
    seen: set[str] = set()
    for group in groups:
        for raw in group:
            if not isinstance(raw, str) or not raw.strip():
                continue
            key = _norm(raw)
            if key not in seen:
                seen.add(key)
                out.append(raw)
    return out


def _env_protected_list() -> list[str]:
    raw = os.environ.get("PHOTO_ENGINE_PROTECTED_DIRECTORIES", "").strip()
    if not raw:
        return []
    try:
        parsed = json.loads(raw)
    except (json.JSONDecodeError, TypeError):
        return []
    return _string_items(parsed)


def load_config() -> dict[str, Any]:
    """Load default.yaml, an optional local override, then environment overrides.

    Precedence (low -> high): configs/default.yaml -> configs/local.yaml (gitignored) or
    PHOTO_ENGINE_LOCAL_CONFIG -> PGR_SCRIPTS_DIR / P5_SOURCES_DIR / PHOTO_ENGINE_PORT /
    PHOTO_ENGINE_PROTECTED_DIRECTORIES (JSON list).  Protected directories are a hard-floor
    union: default.yaml + local ``security.protected_directories`` +
    ``security.extra_protected_directories`` + the env list.  A list override (including
    ``[]``) can only add; it can never remove a default entry.  Invalid entries are ignored.
    Returns a fresh deep copy.
    """
    path = config_path()
    with path.open("r", encoding="utf-8") as handle:
        cfg = yaml.safe_load(handle) or {}
    if not isinstance(cfg, dict):
        cfg = {}
    default_engine = cfg.get("engine") if isinstance(cfg.get("engine"), dict) else {}
    default_security = default_engine.get("security") if isinstance(default_engine.get("security"), dict) else {}
    default_protected = _string_items(default_security.get("protected_directories"))
    default_extra = _string_items(default_security.get("extra_protected_directories"))
    local_protected: list[str] = []
    local_extra: list[str] = []
    local = local_config_path()
    if local.is_file():
        with local.open("r", encoding="utf-8") as handle:
            override = yaml.safe_load(handle) or {}
        if isinstance(override, dict):
            override_engine = override.get("engine") if isinstance(override.get("engine"), dict) else {}
            override_security = override_engine.get("security") if isinstance(override_engine.get("security"), dict) else {}
            local_protected = _string_items(override_security.get("protected_directories"))
            local_extra = _string_items(override_security.get("extra_protected_directories"))
            cfg = _deep_merge(cfg, override)
    engine = cfg.setdefault("engine", {})
    if not isinstance(engine, dict):
        engine = {}
        cfg["engine"] = engine
    if os.environ.get("PGR_SCRIPTS_DIR"):
        engine["pgr_scripts_dir"] = os.environ["PGR_SCRIPTS_DIR"]
    if os.environ.get("P5_SOURCES_DIR"):
        engine["p5_sources_dir"] = os.environ["P5_SOURCES_DIR"]
    if os.environ.get("PHOTO_ENGINE_PORT"):
        try:
            engine["port"] = int(os.environ["PHOTO_ENGINE_PORT"])
        except ValueError:
            pass
    env_protected = _env_protected_list()
    security = engine.get("security")
    if not isinstance(security, dict):
        security = {}
        engine["security"] = security
    merged_protected = _string_items(security.get("protected_directories"))
    merged_extra = _string_items(security.get("extra_protected_directories"))
    merged_extra += _string_items(engine.get("extra_protected_directories"))
    # ``_deep_merge`` replaces lists, so re-apply the non-negotiable floor.  Order is
    # defaults -> local -> env -> extras, with normalized duplicates removed.
    security["protected_directories"] = _dedupe_paths(
        default_protected,
        local_protected,
        env_protected,
        default_extra,
        local_extra,
        merged_protected,
        merged_extra,
    )
    return copy.deepcopy(cfg)


def get_config() -> dict[str, Any]:
    return load_config()


def contour_whitelist(cfg: dict[str, Any] | None = None) -> list[str]:
    """Names in the native P6S registry (+ optional config `engine.contour.profiles`)."""
    if cfg is None:
        cfg = load_config()
    from .retouch.registry import contour_profile_names

    return contour_profile_names(cfg)


def contour_use_speedup(cfg: dict[str, Any] | None = None) -> bool:
    cfg = cfg or load_config()
    return bool(cfg.get("engine", {}).get("contour", {}).get("use_speedup", True))


def preview_default_max_side(cfg: dict[str, Any] | None = None) -> int:
    cfg = cfg or load_config()
    try:
        return int(cfg.get("engine", {}).get("pipeline", {}).get("preview_max_side", 1600))
    except (TypeError, ValueError):
        return 1600


def snow_force_skip_scenes(cfg: dict[str, Any] | None = None) -> list[str]:
    cfg = cfg or load_config()
    return list(cfg.get("engine", {}).get("snow", {}).get("force_skip_scenes", ["indoor", "unknown"]) or [])


def snow_defaults(cfg: dict[str, Any] | None = None) -> dict[str, Any]:
    cfg = cfg or load_config()
    return copy.deepcopy(cfg.get("engine", {}).get("snow", {}).get("defaults", {}) or {})


def require_state_token_on_mcp(cfg: dict[str, Any] | None = None) -> bool:
    cfg = cfg or load_config()
    return bool(cfg.get("mcp", {}).get("require_state_token_on_mcp", True))


def cpu_only() -> bool:
    """PHOTO_CPU=1 forces CPU (tests); PHOTO_CPU=0 explicitly requests GPU when config allows it."""
    env = os.environ.get("PHOTO_CPU")
    if env is not None and env.strip() != "":
        return env.strip().lower() not in {"0", "false", "no", "off"}
    cfg = load_config()
    return bool(cfg.get("engine", {}).get("pipeline", {}).get("cpu_only_default", True))


def load_skill_tool_paths() -> dict[str, str]:
    from .paths import read_skill_tool_config

    return read_skill_tool_config(load_config())
