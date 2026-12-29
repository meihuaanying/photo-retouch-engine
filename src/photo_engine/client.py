"""HTTP client and daemon lifecycle management (runtime env: PHOTO_ENGINE_RUNTIME_DIR / PHOTO_ENGINE_PORT)."""
from __future__ import annotations

import os
import subprocess
import sys
import time
from pathlib import Path
from typing import Any

from .errors import EngineError
from .paths import repo_root, runtime_dir, src_root


def runtime_paths() -> dict[str, Path]:
    rt = runtime_dir()
    return {
        "runtime_dir": rt,
        "daemon_json": rt / "daemon.json",
        "token_file": rt / "daemon.token",
        "lock_file": rt / "daemon.lock",
        "log_file": rt / "daemon.log",
    }


def read_daemon_info() -> dict[str, Any] | None:
    path = runtime_paths()["daemon_json"]
    try:
        if not path.is_file():
            return None
        import json

        data = json.loads(path.read_text(encoding="utf-8"))
        if isinstance(data, dict) and data.get("port") and data.get("pid"):
            return data
    except Exception:
        return None
    return None


def _read_token(token_file: str | os.PathLike[str] | None = None) -> str:
    p = Path(token_file) if token_file else runtime_paths()["token_file"]
    try:
        token = p.read_text(encoding="utf-8").strip()
    except OSError:
        token = ""
    if not token:
        raise EngineError("daemon_not_running", f"无法读取 daemon token 文件：{p}", details={"token_file": str(p)})
    return token


def health(port: int, timeout: float = 2.0) -> dict[str, Any] | None:
    import httpx

    try:
        with httpx.Client(trust_env=False, timeout=float(timeout)) as client:
            resp = client.get(f"http://127.0.0.1:{int(port)}/health")
            if resp.status_code == 200:
                data = resp.json()
                if isinstance(data, dict) and data.get("ok") is True:
                    return data
    except Exception:
        return None
    return None


def call(command: str, params: dict[str, Any] | None = None, timeout: float = 3600.0) -> dict[str, Any]:
    """POST /v1/call to the running daemon and return its envelope (never raises for business errors)."""
    import httpx

    info = read_daemon_info()
    if info is None:
        raise EngineError(
            "daemon_not_running",
            "daemon 未运行（缺少 runtime/daemon.json）；请先执行 `daemon start` 或不要传 --no-auto-start",
            details={"runtime_dir": str(runtime_dir())},
        )
    port = int(info["port"])
    token_file = info.get("token_file") or str(runtime_paths()["token_file"])
    token = _read_token(token_file)
    url = f"http://127.0.0.1:{port}/v1/call"
    try:
        with httpx.Client(trust_env=False, timeout=httpx.Timeout(float(timeout), connect=10.0)) as client:
            resp = client.post(url, headers={"X-Photo-Engine-Token": token}, json={"command": command, "params": params or {}})
            try:
                data = resp.json()
            except Exception:
                raise EngineError(
                    "internal_error",
                    f"daemon 返回了非 JSON 响应（HTTP {resp.status_code}）：{resp.text[:200]}",
                    details={"status_code": resp.status_code},
                )
            if isinstance(data, dict) and "ok" in data:
                return data
            raise EngineError("internal_error", f"daemon 响应不是标准引擎信封（HTTP {resp.status_code}）", details={"status_code": resp.status_code})
    except EngineError:
        raise
    except httpx.HTTPError as exc:
        raise EngineError("daemon_not_running", f"无法连接 daemon 127.0.0.1:{port}：{type(exc).__name__}: {exc}", details={"port": port})


def _lock_is_held(lock_file: Path) -> bool:
    if not lock_file.exists():
        return False
    try:
        fd = os.open(str(lock_file), os.O_RDWR | os.O_CREAT, 0o666)
    except OSError:
        return False
    try:
        if os.fstat(fd).st_size == 0:
            try:
                os.write(fd, b"{}")
            except OSError:
                pass
        os.lseek(fd, 0, os.SEEK_SET)
        try:
            if os.name == "nt":
                import msvcrt

                msvcrt.locking(fd, msvcrt.LK_NBLCK, 1)
                msvcrt.locking(fd, msvcrt.LK_UNLCK, 1)
            else:  # pragma: no cover
                import fcntl

                fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
                fcntl.flock(fd, fcntl.LOCK_UN)
            return False
        except OSError:
            return True
    finally:
        try:
            os.close(fd)
        except OSError:
            pass


def ensure_daemon_started(port: int | None = None, timeout_s: float = 30.0) -> dict[str, Any]:
    """Ensure a loopback daemon is healthy; spawn one detached if not running (single-instance lock respected)."""
    rt = runtime_paths()
    info = read_daemon_info()
    if info is not None and health(int(info["port"])):
        return {"already_running": True, "started": False, "pid": info.get("pid"), "port": int(info["port"]), "health": health(int(info["port"]))}

    if _lock_is_held(rt["lock_file"]):
        deadline = time.time() + timeout_s
        while time.time() < deadline:
            info = read_daemon_info()
            h = health(int(info["port"])) if info else None
            if h:
                return {"already_running": True, "started": False, "pid": info.get("pid"), "port": int(info["port"]), "health": h, "waited_for_startup": True}
            time.sleep(0.25)
        raise EngineError(
            "daemon_not_running",
            f"daemon.lock 被占用但 {int(timeout_s)} 秒内 /health 未响应（可能另一个 daemon 正在启动或已挂起）",
            details={"lock_file": str(rt["lock_file"])},
        )

    from . import config as config_mod

    port_use = int(port or os.environ.get("PHOTO_ENGINE_PORT") or config_mod.load_config().get("engine", {}).get("port", 8765))
    rt["runtime_dir"].mkdir(parents=True, exist_ok=True)
    env = dict(os.environ)
    env["PYTHONPATH"] = os.pathsep.join([p for p in (str(src_root()), env.get("PYTHONPATH", "")) if p])
    env["PYTHONUTF8"] = "1"
    env["PYTHONIOENCODING"] = "utf-8"
    env["PYTHONDONTWRITEBYTECODE"] = "1"
    creationflags = 0
    if os.name == "nt":
        creationflags = subprocess.CREATE_NO_WINDOW | subprocess.CREATE_NEW_PROCESS_GROUP
    log_path = rt["log_file"]
    with open(log_path, "ab") as logf:
        proc = subprocess.Popen(
            [sys.executable, "-m", "photo_engine.daemon.main", "--port", str(port_use)],
            cwd=str(repo_root()),
            env=env,
            stdin=subprocess.DEVNULL,
            stdout=logf,
            stderr=logf,
            creationflags=creationflags,
            close_fds=True,
        )
    deadline = time.time() + timeout_s
    while time.time() < deadline:
        if proc.poll() is not None:
            tail = ""
            try:
                tail = log_path.read_text(encoding="utf-8", errors="replace")[-2000:]
            except OSError:
                pass
            raise EngineError(
                "daemon_not_running",
                f"daemon 子进程提前退出（exit {proc.returncode}）。daemon.log 末尾：{tail}",
                details={"returncode": proc.returncode, "log_tail": tail, "port": port_use},
            )
        h = health(port_use)
        if h:
            info = read_daemon_info() or {}
            return {
                "already_running": False,
                "started": True,
                "pid": info.get("pid", proc.pid),
                "port": int(info.get("port", port_use)),
                "health": h,
            }
        time.sleep(0.25)
    raise EngineError("daemon_not_running", f"daemon 启动超时（{int(timeout_s)}s 内 /health 未就绪）", details={"port": port_use, "log_tail": _tail(log_path)})


def _tail(path: Path, n: int = 2000) -> str:
    try:
        return path.read_text(encoding="utf-8", errors="replace")[-n:]
    except OSError:
        return ""


def pid_alive(pid: int | None) -> bool:
    if not pid:
        return False
    try:
        import psutil

        proc = psutil.Process(int(pid))
        return bool(proc.is_running() and proc.status() != psutil.STATUS_ZOMBIE)
    except Exception:
        return False


def daemon_status() -> dict[str, Any]:
    info = read_daemon_info()
    h = health(int(info["port"])) if info and info.get("port") else None
    alive = pid_alive(int(info["pid"])) if info and info.get("pid") else False
    running = bool(info and h and alive)
    return {
        "running": running,
        "daemon": info,
        "health": h,
        "pid_alive": alive,
        "runtime_dir": str(runtime_dir()),
        "port": int(info["port"]) if info and info.get("port") else None,
    }


def stop_daemon() -> dict[str, Any]:
    """Gracefully stop the daemon recorded in daemon.json. NEVER kills by process name; validates PID cmdline first."""
    import psutil

    rt = runtime_paths()
    info = read_daemon_info()
    if info is None:
        return {"ok": True, "already_stopped": True, "stopped": False, "running": False}
    pid = int(info.get("pid") or 0)
    port = int(info.get("port") or 0)
    shutdown_sent = False
    if port:
        try:
            token = _read_token(info.get("token_file") or rt["token_file"])
            import httpx

            with httpx.Client(trust_env=False, timeout=10.0) as client:
                resp = client.post(
                    f"http://127.0.0.1:{port}/v1/admin/shutdown",
                    headers={"X-Photo-Engine-Token": token},
                    json={},
                )
                shutdown_sent = resp.status_code == 200
        except Exception:
            shutdown_sent = False

    exited = False
    proc = None
    if pid:
        try:
            proc = psutil.Process(pid)
        except psutil.NoSuchProcess:
            proc = None
            exited = True
    if proc is not None:
        deadline = time.time() + 15.0
        while time.time() < deadline:
            try:
                if not proc.is_running() or proc.status() == psutil.STATUS_ZOMBIE:
                    exited = True
                    break
            except psutil.NoSuchProcess:
                exited = True
                break
            time.sleep(0.25)

    forced = False
    if not exited and proc is not None:
        # only a process whose command line clearly is THIS repo's daemon may be terminated
        try:
            cmdline = " ".join(proc.cmdline())
            name = proc.name().lower()
        except Exception as exc:
            raise EngineError("internal_error", f"无法读取 PID {pid} 的命令行，拒绝强杀：{exc}", details={"pid": pid})
        this_repo = str(repo_root()).lower()
        allowed = (this_repo in cmdline.lower() or "photo_engine.daemon.main" in cmdline) and name in {"python.exe", "pythonw.exe", "python", "python3"}
        if not allowed:
            raise EngineError(
                "internal_error",
                f"PID {pid} 命令行校验不通过，拒绝强杀（name={name}）",
                details={"pid": pid, "name": name, "cmdline": cmdline[:500]},
            )
        proc.terminate()
        forced = True
        try:
            proc.wait(timeout=5.0)
            exited = True
        except psutil.TimeoutExpired:
            exited = False
        if not exited:
            raise EngineError("internal_error", f"PID {pid} 未响应 terminate，未强杀，请人工检查", details={"pid": pid})

    # cleanup only the daemon.json that points at this PID
    try:
        cur = read_daemon_info()
        if cur is not None and int(cur.get("pid", -1)) == pid and pid:
            rt["daemon_json"].unlink(missing_ok=True)
    except OSError:
        pass
    return {
        "ok": True,
        "stopped": bool(pid),
        "already_stopped": False,
        "pid": pid,
        "port": port,
        "graceful": bool(shutdown_sent and not forced),
        "shutdown_sent": bool(shutdown_sent),
        "forced_terminate": bool(forced),
    }
