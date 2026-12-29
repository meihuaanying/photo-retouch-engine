"""Path safety helpers, protected-directory guard and repository layout resolution."""
from __future__ import annotations

import os
from pathlib import Path
from typing import Any, Iterable

from .errors import EngineError

NON_RAW_EXTENSIONS = {".jpg", ".jpeg", ".png", ".tif", ".tiff", ".webp", ".bmp"}
RAW_EXTENSIONS = {".nef", ".nrw", ".raw", ".cr2", ".cr3", ".arw", ".dng", ".raf", ".orf", ".rw2"}
ALLOWED_IMAGE_EXTENSIONS = NON_RAW_EXTENSIONS | RAW_EXTENSIONS


def repo_root() -> Path:
    """Repository root: env PHOTO_ENGINE_REPO_ROOT wins, else two levels above this package."""
    env = os.environ.get("PHOTO_ENGINE_REPO_ROOT")
    if env:
        return _resolve_or_abs(Path(env).expanduser())
    return _resolve_or_abs(Path(__file__)).parents[2]


def src_root() -> Path:
    return _resolve_or_abs(Path(__file__)).parents[1]


def runtime_dir() -> Path:
    env = os.environ.get("PHOTO_ENGINE_RUNTIME_DIR")
    if env:
        return _resolve_or_abs(Path(env).expanduser())
    return repo_root() / "runtime"


def projects_root() -> Path:
    env = os.environ.get("PHOTO_ENGINE_PROJECTS_DIR")
    if env:
        return _resolve_or_abs(Path(env).expanduser())
    return repo_root() / "projects"


def _norm(path: str | os.PathLike[str]) -> str:
    return os.path.normcase(os.path.normpath(os.path.abspath(os.fspath(path))))


def _resolve_or_abs(path: str | os.PathLike[str]) -> Path:
    """Resolve when Windows lets us; otherwise fall back to a normalized absolute path.

    On this machine NTFS ``Path.resolve()`` can raise ``OSError: [WinError 0]`` even
    though the file exists.  Path *comparisons and protection checks* must not depend
    on that syscall succeeding, so an OSError/RuntimeError falls back to the same
    lexical normalization used by ``_norm``.
    """
    p = Path(path).expanduser()
    try:
        return p.resolve(strict=False)
    except (OSError, RuntimeError):
        return Path(_norm(p))


def path_within(child: str | os.PathLike[str], parent: str | os.PathLike[str]) -> bool:
    """True when `child` equals `parent` or lives inside it (drive-letter case and separators normalized)."""
    c, p = _norm(child), _norm(parent)
    try:
        return os.path.commonpath([c, p]) == p
    except ValueError:  # different drives on Windows
        return False


def _default_protection_source() -> tuple[list[str], str]:
    """Read the original default.yaml directly (not the merged config).

    The defaults are a non-negotiable floor for the blacklist; a caller-supplied
    ``cfg`` or a local/env override can add entries but cannot remove these.
    """
    import yaml

    path = repo_root() / "configs" / "default.yaml"
    with path.open("r", encoding="utf-8") as handle:
        data = yaml.safe_load(handle) or {}
    if not isinstance(data, dict):
        data = {}
    engine = data.get("engine")
    engine = engine if isinstance(engine, dict) else {}
    security = engine.get("security")
    security = security if isinstance(security, dict) else {}
    defaults: list[str] = []
    for key in ("protected_directories", "extra_protected_directories"):
        value = security.get(key)
        if isinstance(value, list):
            defaults.extend(item for item in value if isinstance(item, str) and item.strip())
    pgr = engine.get("pgr_scripts_dir")
    return defaults, pgr if isinstance(pgr, str) and pgr.strip() else ""


def _dedupe_paths(groups: Iterable[Iterable[str]]) -> list[str]:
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


def get_protected_directories(cfg: dict[str, Any] | None = None) -> list[Path]:
    """Return the effective blacklist: default floor + caller/local/env additions.

    Even when ``cfg`` is passed directly with an empty/replaced list, entries read
    straight from the original ``configs/default.yaml`` and the current
    ``pgr_scripts_dir`` remain protected.  Duplicates are compared via ``_norm``.
    """
    if cfg is None:
        from .config import load_config

        cfg = load_config()
    engine = cfg.get("engine") if isinstance(cfg, dict) else None
    engine = engine if isinstance(engine, dict) else {}
    security = engine.get("security")
    security = security if isinstance(security, dict) else {}
    default_dirs, default_pgr = _default_protection_source()
    additions: list[str] = []
    for key in ("protected_directories", "extra_protected_directories"):
        value = security.get(key)
        if isinstance(value, list):
            additions.extend(item for item in value if isinstance(item, str) and item.strip())
    value = engine.get("extra_protected_directories")
    if isinstance(value, list):
        additions.extend(item for item in value if isinstance(item, str) and item.strip())
    pgr = engine.get("pgr_scripts_dir")
    pgr = pgr if isinstance(pgr, str) and pgr.strip() else default_pgr
    merged = _dedupe_paths((default_dirs, additions))
    protected = [Path(item) for item in merged]
    if pgr and not any(path_within(pgr, item) for item in protected):
        protected.append(Path(pgr))
    return protected


def assert_path_not_protected(target: str | os.PathLike[str], cfg: dict[str, Any] | None = None, mode: str = "project_dir") -> Path:
    """Reject protected directories (and anything inside them) without touching the filesystem content."""
    try:
        resolved = Path(os.path.abspath(os.fspath(target))).resolve(strict=False)
    except (OSError, RuntimeError):
        # Fail closed: a resolve failure must never skip the blacklist check.
        resolved = Path(_norm(target))
    for protected in get_protected_directories(cfg):
        if path_within(resolved, protected):
            raise EngineError(
                "protected_path",
                f"路径命中保护黑名单，严禁作为 {mode} 使用：{resolved}（保护根：{protected}）",
                details={"mode": mode, "target": str(resolved), "protected": str(protected)},
            )
    return resolved


def validate_source_image(source_path: str | os.PathLike[str], cfg: dict[str, Any] | None = None) -> Path:
    """Validate an input image path WITHOUT reading pixels (blacklist check happens before any disk touch)."""
    resolved = assert_path_not_protected(source_path, cfg, mode="input_image")
    if resolved.suffix.lower() not in ALLOWED_IMAGE_EXTENSIONS:
        raise EngineError(
            "validation_error",
            f"不支持的图片后缀：{resolved.suffix!r}；允许：{sorted(ALLOWED_IMAGE_EXTENSIONS)}",
            details={"source_path": str(resolved), "allowed_suffixes": sorted(ALLOWED_IMAGE_EXTENSIONS)},
        )
    if not resolved.is_file():
        raise EngineError("validation_error", f"输入文件不存在或不是文件：{resolved}", details={"source_path": str(resolved)})
    return resolved


def validate_input_dir(input_dir: str | os.PathLike[str], cfg: dict[str, Any] | None = None) -> Path:
    """Validate a batch input directory, rejecting protected roots BEFORE any listing occurs."""
    resolved = assert_path_not_protected(input_dir, cfg, mode="input_dir")
    if not resolved.is_dir():
        raise EngineError("validation_error", f"输入目录不存在或不是目录：{resolved}", details={"input_dir": str(resolved)})
    return resolved


def validate_output_dir(
    out_dir: str | os.PathLike[str],
    cfg: dict[str, Any] | None = None,
    source_paths: Iterable[str | os.PathLike[str]] = (),
    mode: str = "output_dir",
) -> Path:
    """Validate an output directory: not protected, and never equal to an input source's directory."""
    resolved = assert_path_not_protected(out_dir, cfg, mode=mode)
    for source in source_paths:
        src = Path(os.path.abspath(os.fspath(source)))
        if _norm(resolved) == _norm(src.parent):
            raise EngineError(
                "protected_path",
                f"输出目录不能等于输入源图所在目录（防止覆盖原片）：{resolved}",
                details={"mode": mode, "target": str(resolved), "source_parent": str(src.parent)},
            )
        if _norm(resolved) == _norm(src):
            raise EngineError(
                "protected_path",
                f"输出路径不能等于输入源文件本身：{resolved}",
                details={"mode": mode, "target": str(resolved), "source": str(src)},
            )
    return resolved


def resolve_config_paths(cfg: dict[str, Any]) -> dict[str, Path]:
    engine = cfg.get("engine", {})
    return {
        "pgr_scripts_dir": Path(str(engine.get("pgr_scripts_dir", ""))),
        "p5_sources_dir": Path(str(engine.get("p5_sources_dir", ""))),
        "skill_config_path": Path(str(engine.get("skill_config_path", ""))),
    }


def read_skill_tool_config(cfg: dict[str, Any] | None = None) -> dict[str, str]:
    """Read ONLY the three allowed string fields from the external tool config.json (read-only)."""
    import json

    defaults = {
        "darktable_cli": r"D:\program\darktable\bin\darktable-cli.exe",
        "exiftool": r"D:\program\DoubaoPhotoTools\exiftool\exiftool.exe",
        "tool_home": r"D:\program\DoubaoPhotoTools",
    }
    if cfg is None:
        from .config import load_config

        cfg = load_config()
    path = Path(str(cfg.get("engine", {}).get("skill_config_path", "")))
    result = dict(defaults)
    try:
        if path.is_file():
            data = json.loads(path.read_text(encoding="utf-8"))
            if isinstance(data, dict):
                for key in defaults:
                    value = data.get(key)
                    if isinstance(value, str) and value:
                        result[key] = value
    except Exception:
        pass
    return result
