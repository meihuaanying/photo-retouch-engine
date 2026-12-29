"""FastAPI daemon application factory: token auth, JSON envelopes, HTTP status mapping.

All pixel work is synchronous; endpoints are plain `def` so Starlette runs them in its threadpool.
"""
from __future__ import annotations

import os
import secrets
import threading
import time
from pathlib import Path
from typing import Any

from fastapi import Body, FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from pydantic import BaseModel, ConfigDict, Field
from starlette.exceptions import HTTPException as StarletteHTTPException

from .. import config as config_mod
from ..bus import _envelope, dispatch, list_commands
from ..errors import EngineError, error_http_status
from ..paths import runtime_dir as default_runtime_dir
from ..project import empty_state_summary
from ..store import atomic_write_text
from ..version import __version__


class CallBody(BaseModel):
    model_config = ConfigDict(extra="forbid")
    command: str = Field(min_length=1)
    params: dict[str, Any] = Field(default_factory=dict)


class SchemaBody(BaseModel):
    model_config = ConfigDict(extra="forbid")
    command: str | None = None


def _error_envelope(command: str, code: str, message: str, details: dict[str, Any] | None = None) -> dict[str, Any]:
    return {
        "ok": False,
        "command": command,
        "data": {},
        "metrics": {},
        "artifacts": {},
        "state": empty_state_summary(),
        "clamped": [],
        "warnings": [],
        "elapsed_ms": 0,
        "engine_version": __version__,
        "error": {"code": code, "message": message, "details": details or {}},
    }


def _http_status(env: dict[str, Any]) -> int:
    if env.get("ok"):
        return 200
    code = str((env.get("error") or {}).get("code") or "internal_error")
    return error_http_status(code)


def create_app(
    config: dict[str, Any] | None = None,
    port_for_shutdown: int | None = None,
    *,
    token: str | None = None,
    runtime_dir: str | Path | None = None,
) -> FastAPI:
    cfg = config or config_mod.load_config()
    rt = Path(runtime_dir) if runtime_dir is not None else default_runtime_dir()
    rt.mkdir(parents=True, exist_ok=True)
    token_file = rt / "daemon.token"
    if token is None:
        env_token = (os.environ.get("PHOTO_ENGINE_TOKEN") or "").strip()
        if env_token:
            token = env_token
        elif token_file.is_file():
            token = token_file.read_text(encoding="utf-8").strip()
        if not token:
            token = secrets.token_hex(32)
    token = str(token)
    try:
        if not token_file.is_file() or token_file.read_text(encoding="utf-8").strip() != token:
            atomic_write_text(token_file, token)
    except OSError:
        pass

    app = FastAPI(title="photo-retouch-engine", version=__version__, docs_url=None, redoc_url=None, openapi_url=None)
    app.state.engine_token = token
    app.state.runtime_dir = rt
    app.state.port_for_shutdown = port_for_shutdown
    app.state.server = None
    app.state.shutdown_requested = False

    def _authorized(request: Request) -> bool:
        supplied = request.headers.get("x-photo-engine-token")
        if not supplied:
            return False
        try:
            return secrets.compare_digest(supplied, app.state.engine_token)
        except TypeError:
            return False

    @app.middleware("http")
    async def _auth_middleware(request: Request, call_next):
        # the ONLY unauthenticated endpoint is GET /health
        if request.method == "GET" and request.url.path == "/health":
            return await call_next(request)
        if not _authorized(request):
            env = _error_envelope(
                "http.request",
                "unauthorized",
                "缺少或错误的 X-Photo-Engine-Token 请求头（HTTP 401）",
                {"path": request.url.path},
            )
            return JSONResponse(status_code=401, content=env)
        return await call_next(request)

    # ---------------------------------------------------------------- endpoints (def, not async)

    @app.get("/health")
    def health():
        return {
            "ok": True,
            "engine_version": __version__,
            "pid": os.getpid(),
            "contour_preset_default": config_mod.DEFAULT_CONTOUR_PRESET,
        }

    @app.get("/v1/commands")
    def commands():
        env = _envelope("commands.list", True, data={"commands": list_commands()})
        return JSONResponse(status_code=200, content=env)

    @app.post("/v1/call")
    def call(body: CallBody):
        env = dispatch(body.command, body.params, ctx={"transport": "http"})
        return JSONResponse(status_code=_http_status(env), content=env)

    @app.post("/v1/schema")
    def schema(body: SchemaBody):
        env = dispatch("schema.get", {"command": body.command}, ctx={"transport": "http"})
        return JSONResponse(status_code=_http_status(env), content=env)

    def _schedule_shutdown() -> None:
        time.sleep(0.2)
        app.state.shutdown_requested = True
        server = getattr(app.state, "server", None)
        if server is not None:
            try:
                server.should_exit = True
            except Exception:
                pass

    @app.post("/v1/admin/shutdown")
    def admin_shutdown(body: dict[str, Any] | None = Body(default=None)):
        env = _envelope(
            "admin.shutdown",
            True,
            data={"shutting_down": True, "port_for_shutdown": app.state.port_for_shutdown},
        )
        threading.Thread(target=_schedule_shutdown, name="photo-engine-shutdown", daemon=True).start()
        return JSONResponse(status_code=200, content=env)

    # ------------------------------------------------------------- unified JSON error handlers

    @app.exception_handler(RequestValidationError)
    async def _validation_handler(request: Request, exc: RequestValidationError):
        try:
            errors = exc.errors(include_url=False)
        except TypeError:
            try:
                errors = exc.errors()
            except Exception:
                errors = [{"loc": (), "msg": str(exc), "type": "validation_error"}]
        except Exception:
            errors = [{"loc": (), "msg": str(exc), "type": "validation_error"}]
        serializable = [
            {"loc": [str(x) for x in (e.get("loc") or ())], "msg": str(e.get("msg", "")), "type": str(e.get("type", ""))}
            for e in errors
        ]
        unknown = [str(e["loc"][-1]) for e in serializable if e.get("type") == "extra_forbidden" and e.get("loc")]
        command = "http.request"
        try:
            payload = await request.json()
            if isinstance(payload, dict) and isinstance(payload.get("command"), str):
                command = payload["command"]
        except Exception:
            pass
        code = "unknown_param" if unknown else "validation_error"
        details: dict[str, Any] = {"errors": serializable}
        if unknown:
            details["unknown_keys"] = unknown
        first = serializable[0] if serializable else {"loc": [], "msg": str(exc)}
        message = f"HTTP 请求参数校验失败（{'.'.join(first.get('loc') or []) or 'body'}）：{first.get('msg')}"
        if unknown:
            message = f"HTTP 请求体出现 Schema 未声明的键：{unknown}"
        env = _error_envelope(command, code, message, details)
        return JSONResponse(status_code=422, content=env)

    @app.exception_handler(StarletteHTTPException)
    async def _http_exception_handler(request: Request, exc: StarletteHTTPException):
        if exc.status_code == 404:
            code, message = "unknown_command", f"HTTP 路由不存在：{request.url.path}"
        elif exc.status_code == 405:
            code, message = "validation_error", f"HTTP 方法不允许：{request.method} {request.url.path}"
        else:
            code, message = "internal_error", f"HTTP {exc.status_code}: {exc.detail}"
        env = _error_envelope("http.request", code, message, {"status_code": exc.status_code, "path": request.url.path})
        return JSONResponse(status_code=int(exc.status_code), content=env)

    @app.exception_handler(Exception)
    async def _unhandled_handler(request: Request, exc: Exception):
        import traceback

        traceback.print_exc(file=sys_stderr())
        env = _error_envelope("http.request", "internal_error", f"服务器内部错误：{type(exc).__name__}: {exc}", {"error_type": type(exc).__name__})
        return JSONResponse(status_code=500, content=env)

    return app


def sys_stderr():
    import sys

    return sys.stderr
