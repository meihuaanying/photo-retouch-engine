"""Read-only loading of external skill / P5 sources and one-time P5 wrapper installation.

IMPORTANT: this module must be imported BEFORE any external module is imported, because
bytecode writing has to be disabled before those read-only directories land on sys.path.
"""
from __future__ import annotations

import importlib
import os
import sys
import threading
from pathlib import Path
from types import SimpleNamespace
from typing import Any

# --- must come first (read-only source directories: never create __pycache__) -------------
sys.dont_write_bytecode = True
os.environ["PYTHONDONTWRITEBYTECODE"] = "1"
# -------------------------------------------------------------------------------------------

from .paths import repo_root, src_root  # noqa: E402
from .config import DEFAULT_CONTOUR_PRESET, contour_use_speedup, load_config  # noqa: E402

_REQUIRED_SOURCE_FILES = (
    ("pgr_scripts_dir", "photo_workflow.py"),
)

_BOOTSTRAP_LOCK = threading.RLock()
_P5_LOCK = threading.Lock()
_BOOTSTRAPPED = False
_P5_INSTALLED = False
_P5_PRESET: str | None = None
_EXTERNAL: SimpleNamespace | None = None


def _source_paths(cfg: dict[str, Any]) -> dict[str, Path]:
    engine = cfg.get("engine", {})
    return {
        "src": src_root(),
        "pgr_scripts_dir": Path(str(engine.get("pgr_scripts_dir", ""))),
        "p5_sources_dir": Path(str(engine.get("p5_sources_dir", ""))),
    }


def ensure_bootstrap() -> dict[str, Any]:
    """Validate external read-only sources exist and put src, pgr_scripts, p5_sources at the front of sys.path."""
    global _BOOTSTRAPPED
    with _BOOTSTRAP_LOCK:
        cfg = load_config()
        paths = _source_paths(cfg)
        for env_key, filename in _REQUIRED_SOURCE_FILES:
            candidate = paths[env_key] / filename
            if not candidate.is_file():
                raise RuntimeError(
                    f"外部只读源码缺失：{candidate}。请检查 configs/default.yaml，"
                    f"或通过环境变量 PGR_SCRIPTS_DIR / P5_SOURCES_DIR 覆盖目录。"
                )

        src_s, pgr_s = str(paths["src"]), str(paths["pgr_scripts_dir"])
        for entry in (src_s, pgr_s):
            while entry in sys.path:
                sys.path.remove(entry)
        # Core bootstrap only needs src + pgr_scripts (core color/retouch/metadata modules).
        # Legacy P5 wrapper helpers add p5_sources_dir lazily if anyone explicitly calls them.
        sys.path.insert(0, pgr_s)
        sys.path.insert(0, src_s)
        _BOOTSTRAPPED = True
        return cfg


def _retouch_wrapped_flags() -> tuple[bool, bool]:
    """Return (memo_cache_flag, outer_contour_flag) found on ppe.retouch_professional.

    The memo-cache layer wraps the outer-contour layer, so the OUTER function only carries
    `_contour_memo_cache_installed`; the inner layer carries `_outer_contour_sculpt_installed`.
    We therefore accept either flag as evidence that the wrapper chain was installed.
    """
    try:
        ppe = sys.modules.get("portrait_pro_engine")
        if ppe is None:
            return False, False
        cur = getattr(ppe, "retouch_professional", None)
        return (
            bool(getattr(cur, "_contour_memo_cache_installed", False)),
            bool(getattr(cur, "_outer_contour_sculpt_installed", False)),
        )
    except Exception:
        return False, False


def _is_p5_wrapped() -> bool:
    memo, outer = _retouch_wrapped_flags()
    return bool(memo or outer)


def ensure_p5_installed(
    preset_name: str | None = None,
    params_override: dict[str, float] | None = None,
    use_speedup: bool | None = None,
) -> dict[str, Any]:
    """Install the P5 outer-contour wrapper + consistency wrappers ONCE per process (idempotent)."""
    global _P5_INSTALLED, _P5_PRESET
    cfg = ensure_bootstrap()
    # Only the explicitly legacy P5 wrapper path needs the external P5 source dir.
    p5_s = str(_source_paths(cfg)["p5_sources_dir"])
    if p5_s not in sys.path:
        sys.path.insert(2 if len(sys.path) >= 2 else len(sys.path), p5_s)
    preset = preset_name or DEFAULT_CONTOUR_PRESET
    speedup = contour_use_speedup(cfg) if use_speedup is None else bool(use_speedup)
    with _P5_LOCK:
        if _P5_INSTALLED or _is_p5_wrapped():
            _P5_INSTALLED = True
            if preset_name and _P5_PRESET and preset_name != _P5_PRESET:
                # Switching preset only updates the active preset global; never re-wrap.
                installer = sys.modules.get("轮廓修容一致性安装器")
                if installer is not None:
                    installer.ACTIVE_PRESET = preset_name
                _P5_PRESET = preset_name
            return {"installed": True, "preset": active_contour_preset(), "use_speedup": speedup, "reused": True}

        try:
            driver = importlib.import_module("_官方轮廓修容统一驱动")
            driver.install_official_contour(
                preset_name=preset,
                params_override=params_override if params_override is not None else {},
                use_speedup=speedup,
            )
            importlib.import_module("portrait_pro_engine")
            memo, outer = _retouch_wrapped_flags()
            if not (memo or outer):
                raise RuntimeError("P5 包装安装后未检测到 _contour_memo_cache_installed/_outer_contour_sculpt_installed 标记")
        except Exception as exc:  # clear message, do NOT mark as installed
            raise RuntimeError(f"P5 轮廓修容一致性安装失败（preset={preset!r}）：{exc}") from exc

        _P5_INSTALLED = True
        _P5_PRESET = preset
        return {"installed": True, "preset": preset, "use_speedup": speedup, "reused": False}


def is_p5_installed() -> bool:
    return bool(_P5_INSTALLED or _is_p5_wrapped())


def active_contour_preset() -> str:
    installer = sys.modules.get("轮廓修容一致性安装器")
    if installer is not None:
        return str(getattr(installer, "ACTIVE_PRESET", _P5_PRESET or DEFAULT_CONTOUR_PRESET))
    return str(_P5_PRESET or DEFAULT_CONTOUR_PRESET)


_LAZY_MODULE_NAMES = {
    "snow_engine": "snow_engine",
    "lama_engine": "lama_engine",
    "photo_workflow": "photo_workflow",
    "design_workflow": "design_workflow",
    "contour_installer": "轮廓修容一致性安装器",
    "contour_driver": "_官方轮廓修容统一驱动",
    "contour_consistency": "官方安全修图一致性包装",
    "contour_v5": "轮廓曲线引擎V5",
}


class _ExternalNamespace(SimpleNamespace):
    """Core modules eager; snow/lama/legacy P5 modules imported only on first attribute access."""

    def __getattr__(self, name: str) -> Any:
        lazy = self.__dict__.get("_lazy_names") or {}
        if name in lazy:
            mod = importlib.import_module(lazy[name])
            setattr(self, name, mod)
            return mod
        raise AttributeError(name)


def external_modules() -> SimpleNamespace:
    """Import and cache only the CORE external modules (color/retouch/metadata/io chain).

    snow_engine and lama_engine are optional lazy attributes: a fresh core SOP never imports
    them; legacy snow/cleanup commands still work when those modules are installed.
    """
    global _EXTERNAL
    if _EXTERNAL is not None:
        return _EXTERNAL
    ensure_bootstrap()
    with _BOOTSTRAP_LOCK:
        if _EXTERNAL is not None:
            return _EXTERNAL
        color_engine = importlib.import_module("color_engine")
        region_color_engine = importlib.import_module("region_color_engine")
        retouch_engine = importlib.import_module("retouch_engine")
        portrait_pro_engine = importlib.import_module("portrait_pro_engine")
        metadata_engine = importlib.import_module("metadata_engine")
        io_utils = importlib.import_module("io_utils")
        _EXTERNAL = _ExternalNamespace(
            color_engine=color_engine,
            region_color_engine=region_color_engine,
            retouch_engine=retouch_engine,
            portrait_pro_engine=portrait_pro_engine,
            ppe=portrait_pro_engine,
            metadata_engine=metadata_engine,
            io_utils=io_utils,
        )
        _EXTERNAL._lazy_names = dict(_LAZY_MODULE_NAMES)
        return _EXTERNAL


def bootstrap_status() -> dict[str, Any]:
    cfg = load_config()
    paths = _source_paths(cfg)
    return {
        "repo_root": str(repo_root()),
        "pgr_scripts_dir": str(paths["pgr_scripts_dir"]),
        "p5_sources_dir": str(paths["p5_sources_dir"]),
        "bootstrapped": _BOOTSTRAPPED,
        "p5_installed": is_p5_installed(),
        "active_preset": active_contour_preset() if is_p5_installed() else None,
    }
