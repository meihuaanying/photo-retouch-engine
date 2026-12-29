"""Atomic persistence helpers (temp file + os.replace with Windows retry, .bak backup, hashing)."""
from __future__ import annotations

import datetime as _dt
import hashlib
import json
import os
import tempfile
import time
from pathlib import Path
from typing import Any

from .errors import EngineError


def iso_now() -> str:
    return _dt.datetime.now(_dt.timezone.utc).astimezone().isoformat(timespec="seconds")


def sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def sha256_file(path: str | os.PathLike[str]) -> str:
    digest = hashlib.sha256()
    with Path(path).open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def canonical_json(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"), default=str)


def canonical_sha256(value: Any) -> str:
    return hashlib.sha256(canonical_json(value).encode("utf-8")).hexdigest()


def atomic_write_bytes(path: str | os.PathLike[str], data: bytes, retries: int = 5) -> Path:
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(prefix=f".{path.name}.", suffix=".tmp", dir=str(path.parent))
    tmp = Path(tmp_name)
    try:
        with os.fdopen(fd, "wb") as handle:
            handle.write(data)
            handle.flush()
            try:
                os.fsync(handle.fileno())
            except OSError:
                pass
        last_exc: Exception | None = None
        for attempt in range(max(1, int(retries))):
            try:
                os.replace(tmp, path)
                return path
            except OSError as exc:  # Windows transient sharing violation / antivirus lock
                last_exc = exc
                if attempt == retries - 1:
                    break
                time.sleep(0.05 * (2**attempt))
        raise EngineError(
            "internal_error",
            f"原子写入失败（重试 {retries} 次后仍失败）：{path}: {last_exc}",
            details={"path": str(path), "error_type": type(last_exc).__name__ if last_exc else None},
        )
    finally:
        try:
            tmp.unlink(missing_ok=True)
        except OSError:
            pass


def atomic_write_text(path: str | os.PathLike[str], text: str, retries: int = 5) -> Path:
    return atomic_write_bytes(path, text.encode("utf-8"), retries=retries)


def atomic_write_json(path: str | os.PathLike[str], value: Any, retries: int = 5) -> Path:
    return atomic_write_text(path, json.dumps(value, ensure_ascii=False, indent=2), retries=retries)


def backup_json_file(path: str | os.PathLike[str]) -> Path | None:
    """Copy the current state file bytes to `<name>.bak` (if it exists and is readable JSON)."""
    path = Path(path)
    if not path.is_file():
        return None
    backup = path.with_name(path.name + ".bak")
    try:
        raw = path.read_bytes()
    except OSError:
        return None
    # Only overwrite the previous good backup with a parseable state; never persist corruption as .bak.
    try:
        json.loads(raw.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError):
        return backup if backup.is_file() else None
    try:
        atomic_write_bytes(backup, raw)
        return backup
    except EngineError:
        return backup if backup.is_file() else None


def write_json_with_backup(path: str | os.PathLike[str], value: Any) -> Path:
    path = Path(path)
    backup_json_file(path)
    return atomic_write_json(path, value)


def read_json_with_recovery(path: str | os.PathLike[str]) -> tuple[Any, bool]:
    """Load JSON from `path`; on missing/corrupt main, recover from `.bak`. Returns (data, recovered)."""
    path = Path(path)
    backup = path.with_name(path.name + ".bak")
    main_error: Exception | None = None
    if path.is_file():
        try:
            return json.loads(path.read_text(encoding="utf-8")), False
        except (UnicodeDecodeError, json.JSONDecodeError, OSError) as exc:
            main_error = exc
    if backup.is_file():
        try:
            return json.loads(backup.read_text(encoding="utf-8")), True
        except (UnicodeDecodeError, json.JSONDecodeError, OSError):
            pass
    raise EngineError(
        "internal_error",
        f"状态文件损坏且无法从备份恢复：{path}",
        details={"path": str(path), "main_error": repr(main_error) if main_error else None, "backup_exists": backup.is_file()},
    )
