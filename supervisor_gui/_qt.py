"""Locate PySide6 without installing anything into the shared .venv."""
from __future__ import annotations

import importlib
import importlib.util
import os
import sys
from pathlib import Path
from typing import Any

DEFAULT_EXTERNAL_QT_DIR = Path(os.environ.get("PHOTO_ENGINE_DEFAULT_QT_DIR", "D:/pydeps/pyside6" if os.name == "nt" else "~/.local/lib/pyside6"))

_INSTALL_HINT = (
    "未找到 PySide6。请安装到独立目录（不要写共享 .venv 的 site-packages）：\n"
    "  pip install --target .pyside6_lib PySide6-Essentials\n"
    "或设置环境变量 PHOTO_ENGINE_PYSIDE6_DIR 指向已安装 PySide6 的目录。"
)


def candidate_qt_dirs(repo_root: Path | None = None) -> list[Path]:
    dirs: list[Path] = []
    env_dir = os.environ.get("PHOTO_ENGINE_PYSIDE6_DIR", "").strip()
    if env_dir:
        dirs.append(Path(env_dir))
    dirs.append(DEFAULT_EXTERNAL_QT_DIR)
    if repo_root is not None:
        dirs.append(Path(repo_root) / ".pyside6_lib")
    seen: set[str] = set()
    out: list[Path] = []
    for d in dirs:
        key = os.path.normcase(str(d))
        if key not in seen:
            seen.add(key)
            out.append(d)
    return out


def resolve_qt(repo_root: Path | None = None) -> tuple[Any, Any, Any, dict[str, str]]:
    """Return (QtCore, QtGui, QtWidgets, info). Only modifies sys.path, never installs packages."""
    search_paths: list[str] = []
    for d in candidate_qt_dirs(repo_root):
        if (d / "PySide6").is_dir() or (d / "PySide6").exists():
            s = str(d)
            if s not in sys.path:
                sys.path.insert(0, s)
            search_paths.append(s)
        elif d.is_dir() and (d / "PySide6").is_dir():
            search_paths.append(str(d))

    try:
        spec = importlib.util.find_spec("PySide6")
    except Exception as exc:  # pragma: no cover
        raise RuntimeError(f"{_INSTALL_HINT}\n导入检查异常：{exc}") from exc

    if spec is None:
        raise RuntimeError(f"{_INSTALL_HINT}\n已尝试路径：{', '.join(str(d) for d in candidate_qt_dirs(repo_root))}")

    qtcore = importlib.import_module("PySide6.QtCore")
    qtgui = importlib.import_module("PySide6.QtGui")
    qtwidgets = importlib.import_module("PySide6.QtWidgets")
    pyside = importlib.import_module("PySide6")
    info = {
        "pyside6_version": str(getattr(pyside, "__version__", "unknown")),
        "qt_version": str(qtcore.qVersion()),
        "pyside6_file": str(getattr(pyside, "__file__", "")),
    }
    return qtcore, qtgui, qtwidgets, info
