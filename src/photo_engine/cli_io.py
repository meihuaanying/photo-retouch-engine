"""Shared CLI parameter-file parsing helpers (UTF-8 JSON object, inline --params overrides top-level)."""
from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from .errors import EngineError


def load_params_file(path: str | Path) -> dict[str, Any]:
    p = Path(path)
    try:
        text = p.read_text(encoding="utf-8-sig")
    except OSError as exc:
        raise EngineError("validation_error", f"无法读取 --params-file：{p}: {exc}", details={"params_file": str(p)})
    try:
        data = json.loads(text)
    except json.JSONDecodeError as exc:
        raise EngineError(
            "validation_error",
            f"--params-file 不是合法 JSON：{exc}",
            details={"params_file": str(p), "json_error": str(exc)},
        )
    if not isinstance(data, dict):
        raise EngineError("validation_error", f"--params-file 顶层必须是 JSON 对象：{p}", details={"params_file": str(p)})
    return data


def parse_params_text(text: str) -> dict[str, Any]:
    try:
        data = json.loads(text)
    except json.JSONDecodeError as exc:
        raise EngineError("validation_error", f"--params 不是合法 JSON：{exc}", details={"json_error": str(exc)})
    if not isinstance(data, dict):
        raise EngineError("validation_error", "--params 顶层必须是 JSON 对象", details={"json_error": "not an object"})
    return data


def merge_cli_params(params_file: str | Path | None = None, params_text: str | None = None) -> dict[str, Any]:
    """Load params-file (if any), then shallow-merge inline --params on top (inline wins top-level keys)."""
    merged: dict[str, Any] = {}
    if params_file is not None:
        merged.update(load_params_file(params_file))
    if params_text is not None:
        merged.update(parse_params_text(params_text))
    return merged
