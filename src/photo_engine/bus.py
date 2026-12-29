"""Single command bus: HTTP / CLI / MCP all converge on dispatch(command, params, ctx)."""
from __future__ import annotations

import logging
import time
import traceback
from dataclasses import dataclass
from typing import Any, Callable

from pydantic import ValidationError

from . import handlers, schemas
from .errors import EngineError
from .project import empty_state_summary
from .version import __version__

logger = logging.getLogger("photo_engine.bus")


@dataclass(frozen=True)
class CommandSpec:
    name: str
    model: type
    handler: Callable[..., dict[str, Any]]
    mutates_project: bool = False
    needs_lock: bool = False
    requires_state_token_mcp: bool = False


def _build_commands() -> dict[str, CommandSpec]:
    specs: dict[str, CommandSpec] = {}
    for name, model in schemas.COMMAND_MODELS.items():
        if name not in handlers.HANDLERS:
            raise RuntimeError(f"command {name!r} has a model but no handler")
        specs[name] = CommandSpec(
            name=name,
            model=model,
            handler=handlers.HANDLERS[name],
            mutates_project=name in schemas.MUTATES_PROJECT_COMMANDS,
            needs_lock=name in schemas.MUTATES_PROJECT_COMMANDS or name in schemas.MUTATING_BATCH_COMMANDS,
            requires_state_token_mcp=name in schemas.REQUIRES_STATE_TOKEN_ON_MCP,
        )
    extra = set(handlers.HANDLERS) - set(schemas.COMMAND_MODELS)
    if extra:
        raise RuntimeError(f"handlers without request model: {sorted(extra)}")
    return specs


COMMANDS: dict[str, CommandSpec] = _build_commands()


def list_commands() -> list[str]:
    return sorted(COMMANDS)


def _envelope(
    command: str,
    ok: bool,
    *,
    data: dict | None = None,
    metrics: dict | None = None,
    artifacts: dict | None = None,
    state: dict | None = None,
    clamped: list | None = None,
    warnings: list | None = None,
    elapsed_ms: int = 0,
    error: dict | None = None,
) -> dict[str, Any]:
    env: dict[str, Any] = {
        "ok": bool(ok),
        "command": command,
        "data": data if isinstance(data, dict) else {},
        "metrics": metrics if isinstance(metrics, dict) else {},
        "artifacts": artifacts if isinstance(artifacts, dict) else {},
        "state": state if isinstance(state, dict) else empty_state_summary(),
        "clamped": clamped if isinstance(clamped, list) else [],
        "warnings": [str(w) for w in (warnings or [])],
        "elapsed_ms": int(elapsed_ms),
        "engine_version": __version__,
    }
    if not ok:
        env["error"] = error or {"code": "internal_error", "message": "unknown error", "details": {}}
    return env


def _elapsed_ms(t0: float) -> int:
    return int(round((time.perf_counter() - t0) * 1000))


def dispatch(command: str, params: dict[str, Any] | None = None, ctx: dict[str, Any] | None = None) -> dict[str, Any]:
    """Validate -> handle -> uniform envelope. Never raises for business/validation errors."""
    t0 = time.perf_counter()
    ctx = dict(ctx or {})
    try:
        cmd = str(command)
    except Exception:
        cmd = "<invalid>"

    spec = COMMANDS.get(cmd)
    if spec is None:
        env = _envelope(
            cmd,
            False,
            elapsed_ms=_elapsed_ms(t0),
            error={
                "code": "unknown_command",
                "message": f"未知命令：{cmd}",
                "details": {"available_commands": list_commands(), "requested": cmd},
            },
        )
        return env

    if params is None:
        params = {}
    if not isinstance(params, dict):
        return _envelope(
            cmd,
            False,
            elapsed_ms=_elapsed_ms(t0),
            error={"code": "validation_error", "message": "params 必须是 JSON 对象", "details": {"errors": [{"loc": ["params"], "msg": "not an object", "type": "dict_type"}]}},
        )

    try:
        validated = spec.model.model_validate(params)
    except ValidationError as exc:
        err = schemas.engine_error_from_validation(exc, spec.model)
        return _envelope(cmd, False, elapsed_ms=_elapsed_ms(t0), error=err.to_dict(), state=err.state)

    req = validated.model_dump()

    if ctx.get("transport") == "mcp":
        if spec.requires_state_token_mcp and not req.get("expected_state_token"):
            err = EngineError(
                "validation_error",
                "MCP 通道修改项目状态必须传入 expected_state_token：请先调用 project_get 获取最新 state_token 再重试",
                details={"missing_field": "expected_state_token", "command": cmd, "how_to_fix": "先调用 project_get 获取 state_token，然后作为 expected_state_token 传入"},
            )
            return _envelope(cmd, False, elapsed_ms=_elapsed_ms(t0), error=err.to_dict())
        if cmd == "editstack.branch" and req.get("action") != "list" and not req.get("expected_state_token"):
            err = EngineError(
                "validation_error",
                "MCP 通道执行分支 create/switch/delete 必须传入 expected_state_token：请先调用 project_get",
                details={"missing_field": "expected_state_token", "command": cmd},
            )
            return _envelope(cmd, False, elapsed_ms=_elapsed_ms(t0), error=err.to_dict())

    try:
        result = spec.handler(req, ctx) or {}
        if not isinstance(result, dict):
            result = {"data": result}
        return _envelope(
            cmd,
            True,
            data=result.get("data"),
            metrics=result.get("metrics"),
            artifacts=result.get("artifacts"),
            state=result.get("state"),
            clamped=result.get("clamped"),
            warnings=result.get("warnings"),
            elapsed_ms=_elapsed_ms(t0),
        )
    except EngineError as exc:
        return _envelope(cmd, False, elapsed_ms=_elapsed_ms(t0), error=exc.to_dict(), state=exc.state)
    except Exception as exc:  # unexpected -> log full traceback to stderr, simple summary to caller
        logger.error("internal error in command %s: %s\n%s", cmd, exc, traceback.format_exc())
        err = EngineError(
            "internal_error",
            f"内部错误：{type(exc).__name__}: {exc}",
            details={"error_type": type(exc).__name__},
        )
        return _envelope(cmd, False, elapsed_ms=_elapsed_ms(t0), error=err.to_dict())
