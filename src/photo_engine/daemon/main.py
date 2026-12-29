"""python -m photo_engine.daemon.main: single-instance loopback uvicorn daemon entrypoint.

Exit codes: 0 normal stop, 2 forbidden --host, 3 daemon.lock already held (another daemon running).
"""
from __future__ import annotations

import argparse
import json
import os
import sys
from pathlib import Path


def _lock_lockfile(fd: int) -> None:
    if os.name == "nt":
        import msvcrt

        msvcrt.locking(fd, msvcrt.LK_NBLCK, 1)
    else:  # pragma: no cover
        import fcntl

        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="photo_engine.daemon.main")
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=None)
    args = parser.parse_args(argv)
    if args.host != "127.0.0.1":
        sys.stderr.write(f"[photo-engine] 拒绝启动：daemon 只允许绑定 127.0.0.1，收到 --host {args.host!r}\n")
        sys.stderr.flush()
        return 2

    from .. import config as config_mod
    from ..paths import repo_root, runtime_dir
    from ..store import atomic_write_json, iso_now
    from ..version import __version__

    rt = runtime_dir()
    rt.mkdir(parents=True, exist_ok=True)
    lock_path = rt / "daemon.lock"
    fd = os.open(str(lock_path), os.O_RDWR | os.O_CREAT, 0o666)
    try:
        if os.fstat(fd).st_size == 0:
            os.write(fd, b"{}")
        os.lseek(fd, 0, os.SEEK_SET)
        try:
            _lock_lockfile(fd)
        except OSError:
            sys.stderr.write(
                "[photo-engine] 检测到已有 daemon 持有 runtime/daemon.lock，拒绝启动第二个实例（exit 3）\n"
            )
            sys.stderr.flush()
            return 3
        # holder metadata (rewrite the file we exclusively locked; safe for diagnostics)
        try:
            payload = json.dumps({"pid": os.getpid(), "started_at": iso_now(), "port": args.port}).encode("utf-8")
            os.lseek(fd, 0, os.SEEK_SET)
            os.ftruncate(fd, 0)
            os.lseek(fd, 0, os.SEEK_SET)
            os.write(fd, payload)
            os.fsync(fd)
            os.lseek(fd, 0, os.SEEK_SET)
        except OSError:
            pass

        try:
            port = int(args.port or os.environ.get("PHOTO_ENGINE_PORT") or config_mod.load_config().get("engine", {}).get("port", 8765))
            import uvicorn

            from .server import create_app

            app = create_app(port_for_shutdown=port)
            server = uvicorn.Server(
                uvicorn.Config(app, host="127.0.0.1", port=port, log_level="info", access_log=False)
            )
            app.state.server = server
            info = {
                "pid": os.getpid(),
                "host": "127.0.0.1",
                "port": int(port),
                "token_file": str((rt / "daemon.token").resolve()),
                "repo_root": str(repo_root()),
                "started_at": iso_now(),
                "engine_version": __version__,
            }
            atomic_write_json(rt / "daemon.json", info)
            server.run()
            return 0
        finally:
            try:
                info_path = rt / "daemon.json"
                if info_path.is_file():
                    cur = json.loads(info_path.read_text(encoding="utf-8"))
                    if int(cur.get("pid", -1)) == os.getpid():
                        info_path.unlink()
            except Exception:
                pass
    finally:
        try:
            if os.name == "nt":
                import msvcrt

                os.lseek(fd, 0, os.SEEK_SET)
                msvcrt.locking(fd, msvcrt.LK_UNLCK, 1)
            else:  # pragma: no cover
                import fcntl

                fcntl.flock(fd, fcntl.LOCK_UN)
        except OSError:
            pass
        try:
            os.close(fd)
        except OSError:
            pass


if __name__ == "__main__":
    sys.exit(main())
