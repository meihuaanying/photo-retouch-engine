"""Thin CLI: `python -m photo_engine.cli <subcommand>`; stdout is ALWAYS exactly one JSON envelope."""
from __future__ import annotations

import argparse
import sys
from typing import Any


class _CliArgError(Exception):
    pass


def _build_parser() -> argparse.ArgumentParser:
    class Parser(argparse.ArgumentParser):
        def error(self, message):  # noqa: D401 - argparse override
            raise _CliArgError(message)

    parser = Parser(prog="photo_engine.cli")
    sub = parser.add_subparsers(dest="group", required=True, parser_class=Parser)

    daemon = sub.add_parser("daemon")
    dsub = daemon.add_subparsers(dest="action", required=True, parser_class=Parser)
    st = dsub.add_parser("start")
    st.add_argument("--foreground", action="store_true")
    st.add_argument("--port", type=int, default=None)
    dsub.add_parser("status")
    dsub.add_parser("stop")
    dsub.add_parser("health")

    call = sub.add_parser("call")
    call.add_argument("command")
    call.add_argument("--params", default=None)
    call.add_argument("--params-file", default=None)
    call.add_argument("--expected-state-token", default=None)
    call.add_argument("--local", action="store_true")
    call.add_argument("--no-auto-start", action="store_true")

    sch = sub.add_parser("schema")
    sch.add_argument("--command", default=None)
    return parser


def _ok(command: str, data: dict[str, Any] | None = None) -> dict[str, Any]:
    from .bus import _envelope

    return _envelope(command, True, data=data or {})


def _err(command: str, code: str, message: str, details: dict[str, Any] | None = None) -> dict[str, Any]:
    from .bus import _envelope
    from .errors import EngineError

    err = EngineError(code, message, details or {})
    return _envelope(command, False, error=err.to_dict())


def _run_call(args: argparse.Namespace) -> dict[str, Any]:
    from .cli_io import merge_cli_params
    from .errors import EngineError

    params = merge_cli_params(args.params_file, args.params)
    if args.expected_state_token is not None:
        params["expected_state_token"] = args.expected_state_token
    if args.local:
        from . import bootstrap

        bootstrap.ensure_bootstrap()
        from .bus import dispatch

        return dispatch(args.command, params, ctx={"transport": "cli"})
    from . import client

    if not args.no_auto_start:
        client.ensure_daemon_started()
    return client.call(args.command, params)


def _run_daemon(args: argparse.Namespace) -> dict[str, Any]:
    from . import client
    from .errors import EngineError

    action = args.action
    if action == "start":
        res = client.ensure_daemon_started(port=args.port)
        return _ok("daemon.start", res)
    if action == "status":
        st = client.daemon_status()
        if st.get("running"):
            return _ok("daemon.status", st)
        return _err(
            "daemon.status",
            "daemon_not_running",
            "daemon 未运行（daemon.json 缺失、PID 不存活或 /health 不可达）",
            {"status": st},
        )
    if action == "stop":
        res = client.stop_daemon()
        return _ok("daemon.stop", res)
    if action == "health":
        st = client.daemon_status()
        if st.get("health"):
            return _ok("daemon.health", {"health": st["health"], "port": st.get("port"), "pid": st.get("daemon", {}).get("pid")})
        return _err("daemon.health", "daemon_not_running", "daemon /health 不可达", {"status": st})
    raise EngineError("validation_error", f"未知 daemon 子命令：{action}")


def main(argv: list[str] | None = None) -> int:
    from .stdout_isolation import install_stdout_isolation

    isolation = install_stdout_isolation()
    parser = _build_parser()
    try:
        args = parser.parse_args(argv)
    except _CliArgError as exc:
        env = _err("cli", "validation_error", f"命令行参数错误：{exc}", {"cli_error": str(exc)})
        isolation.write_json(env)
        return 2

    from .errors import EngineError, error_cli_exit

    # foreground daemon start: block in-process (no JSON envelope; logs go to stderr)
    if args.group == "daemon" and args.action == "start" and args.foreground:
        from .daemon import main as daemon_main

        argv2 = ["--host", "127.0.0.1"] + (["--port", str(args.port)] if args.port else [])
        return int(daemon_main.main(argv2))

    command_label = "cli"
    try:
        if args.group == "call":
            command_label = args.command
            env = _run_call(args)
        elif args.group == "daemon":
            command_label = f"daemon.{args.action}"
            env = _run_daemon(args)
        elif args.group == "schema":
            from .bus import dispatch

            command_label = "schema.get"
            env = dispatch("schema.get", {"command": args.command}, ctx={"transport": "cli"})
        else:  # pragma: no cover
            env = _err("cli", "validation_error", f"未知命令组：{args.group}")
    except EngineError as exc:
        env = _err(command_label, exc.code, exc.message, exc.details)
    except Exception as exc:  # never leak traceback to stdout
        import traceback

        traceback.print_exc(file=sys.stderr)
        env = _err(command_label, "internal_error", f"{type(exc).__name__}: {exc}", {"error_type": type(exc).__name__})

    if not isinstance(env, dict):
        env = _err(command_label, "internal_error", "非信封返回值")
    try:
        isolation.write_json(env, indent=2)
    except Exception:
        sys.stderr.write(str(env) + "\n")
        return 1
    if env.get("ok"):
        return 0
    return error_cli_exit(str((env.get("error") or {}).get("code") or "internal_error"))


if __name__ == "__main__":
    sys.exit(main())
