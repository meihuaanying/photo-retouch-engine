"""state_token computation and non-blocking single-flight write guards (thread + cross-process file lock)."""
from __future__ import annotations

import json
import os
import socket
import threading
import time
from contextlib import contextmanager
from pathlib import Path
from typing import Any, Iterator

from .errors import EngineError
from .store import canonical_sha256, iso_now

if os.name == "nt":  # pragma: no cover - platform branch
    import msvcrt
else:  # pragma: no cover
    import fcntl

STATE_TOKEN_FIELDS = ("project_id", "active_branch", "branches", "scene", "cleanup_items")

_TABLE_GUARD = threading.Lock()
_LOCKS: dict[str, threading.Lock] = {}


def compute_state_token(state: dict[str, Any]) -> str:
    """Semantic fingerprint of the project state (revision/timestamps excluded)."""
    payload = {key: state.get(key) for key in STATE_TOKEN_FIELDS}
    return canonical_sha256(payload)


def verify_expected_token(expected: str | None, actual: str | None, state: dict[str, Any] | None = None) -> None:
    if expected is None:
        return
    if expected != actual:
        raise EngineError(
            "stale_state",
            "state_token 已过期：当前项目已被其他操作更新，请重新获取最新状态后重试",
            details={"expected": expected, "actual": actual},
            state=state,
        )


def _holder_info(lock_file: Path) -> dict[str, Any]:
    try:
        text = lock_file.read_text(encoding="utf-8", errors="replace").strip()
        if text:
            data = json.loads(text)
            if isinstance(data, dict):
                return data
    except Exception:
        pass
    return {}


@contextmanager
def project_write_guard(lock_key: str, lock_file_path: str | os.PathLike[str], command: str = "") -> Iterator[None]:
    """Non-blocking single-flight guard: process-level threading.Lock + cross-process file lock.

    Raises EngineError("busy") immediately when another writer owns the key (never waits).
    """
    key = os.path.normcase(str(lock_key))
    with _TABLE_GUARD:
        tlock = _LOCKS.setdefault(key, threading.Lock())
    if not tlock.acquire(blocking=False):
        raise EngineError(
            "busy",
            "同一项目/任务已有写入或渲染任务正在执行，请稍后重试",
            details={"lock_key": key, "command": command, "holder": "in_process"},
        )

    lock_file = Path(lock_file_path)
    holder_path = lock_file.with_name(lock_file.name + ".holder.json")
    fd: int | None = None
    locked = False
    try:
        lock_file.parent.mkdir(parents=True, exist_ok=True)
        fd = os.open(str(lock_file), os.O_RDWR | os.O_CREAT, 0o666)
        # Ensure the file has at least one byte so the 1-byte lock range exists (Windows LockFile semantics).
        if os.fstat(fd).st_size == 0:
            os.write(fd, b"{}")
        os.lseek(fd, 0, os.SEEK_SET)

        # Acquire the lock BEFORE writing holder info: writing into a byte range locked by another
        # process raises PermissionError on Windows and would mask a busy condition as internal_error.
        try:
            if os.name == "nt":
                msvcrt.locking(fd, msvcrt.LK_NBLCK, 1)
            else:  # pragma: no cover
                fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            locked = True
        except OSError:
            os.lseek(fd, 0, os.SEEK_SET)
            holder: dict = {}
            # Byte-range locks block reads of the locked region from other processes on Windows,
            # so holder diagnostics live in a tiny sidecar written only by the successful holder.
            try:
                holder = json.loads(holder_path.read_text(encoding="utf-8"))
            except Exception:
                holder = {}
            if not holder:
                try:
                    holder_raw = os.read(fd, 8192).decode("utf-8", errors="replace")
                    holder = json.loads(holder_raw) if holder_raw else {}
                except Exception:
                    holder = {}
            details = {"lock_key": key, "command": command, "holder": holder}
            if isinstance(holder, dict) and holder.get("pid"):
                details["holder_pid"] = holder.get("pid")
            raise EngineError("busy", "同一项目/任务已被另一进程锁定（busy）", details=details)

        # We own the lock: record holder metadata for diagnostics (best effort).
        payload = json.dumps(
            {"pid": os.getpid(), "hostname": socket.gethostname(), "started_at": iso_now(), "command": command},
            ensure_ascii=False,
        ).encode("utf-8")
        try:
            os.lseek(fd, 0, os.SEEK_SET)
            os.ftruncate(fd, 0)
            os.lseek(fd, 0, os.SEEK_SET)
            os.write(fd, payload)
            os.fsync(fd)
            os.lseek(fd, 0, os.SEEK_SET)
        except OSError:
            pass
        try:
            holder_path.write_text(payload.decode("utf-8"), encoding="utf-8")
        except OSError:
            pass
        yield
    finally:
        if fd is not None:
            if locked:
                try:
                    os.lseek(fd, 0, os.SEEK_SET)
                    if os.name == "nt":
                        msvcrt.locking(fd, msvcrt.LK_UNLCK, 1)
                    else:  # pragma: no cover
                        fcntl.flock(fd, fcntl.LOCK_UN)
                except OSError:
                    pass
            try:
                os.close(fd)
            except OSError:
                pass
        tlock.release()
