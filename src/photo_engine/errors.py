"""Engine error type and the single authoritative error -> HTTP / CLI exit code table."""
from __future__ import annotations

from typing import Any

# code -> {"http_status": int, "cli_exit": int}
ERROR_SPECS: dict[str, dict[str, int]] = {
    "unknown_command": {"http_status": 400, "cli_exit": 2},
    "validation_error": {"http_status": 422, "cli_exit": 2},
    "unknown_param": {"http_status": 422, "cli_exit": 2},
    "project_not_found": {"http_status": 404, "cli_exit": 6},
    "batch_not_found": {"http_status": 404, "cli_exit": 6},
    "stale_state": {"http_status": 409, "cli_exit": 3},
    "busy": {"http_status": 409, "cli_exit": 3},
    "protected_path": {"http_status": 403, "cli_exit": 2},
    "quality_gate_failed": {"http_status": 422, "cli_exit": 5},
    "distinctness_failed": {"http_status": 422, "cli_exit": 5},
    "approval_required": {"http_status": 403, "cli_exit": 4},
    "approval_state_invalid": {"http_status": 409, "cli_exit": 3},
    "manifest_mismatch": {"http_status": 409, "cli_exit": 3},
    "internal_error": {"http_status": 500, "cli_exit": 1},
    "unauthorized": {"http_status": 401, "cli_exit": 1},
    "daemon_not_running": {"http_status": 503, "cli_exit": 6},
    "batch_cancelled": {"http_status": 409, "cli_exit": 3},
}

DEFAULT_HTTP_STATUS = 500
DEFAULT_CLI_EXIT = 1


def error_http_status(code: str) -> int:
    return int(ERROR_SPECS.get(code, {}).get("http_status", DEFAULT_HTTP_STATUS))


def error_cli_exit(code: str) -> int:
    return int(ERROR_SPECS.get(code, {}).get("cli_exit", DEFAULT_CLI_EXIT))


class EngineError(Exception):
    """A business / validation failure that is safe to show to an external AI agent."""

    def __init__(
        self,
        code: str,
        message: str,
        details: dict[str, Any] | None = None,
        *,
        http_status: int | None = None,
        cli_exit: int | None = None,
        state: dict[str, Any] | None = None,
    ) -> None:
        super().__init__(message)
        self.code = str(code)
        self.message = str(message)
        self.details = details if isinstance(details, dict) else ({} if details is None else {"value": details})
        self.http_status = int(http_status) if http_status is not None else error_http_status(self.code)
        self.cli_exit = int(cli_exit) if cli_exit is not None else error_cli_exit(self.code)
        self.state = state if isinstance(state, dict) else None

    def to_dict(self) -> dict[str, Any]:
        return {"code": self.code, "message": self.message, "details": self.details}

    def __repr__(self) -> str:  # pragma: no cover - debugging aid
        return f"EngineError(code={self.code!r}, message={self.message!r}, details={self.details!r})"
