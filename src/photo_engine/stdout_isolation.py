"""OS file-descriptor level stdout isolation for MCP stdio / CLI JSON protocols.

MediaPipe / LiteRT / TensorFlow C++ libraries write to fd 1 (and Win32 STD_OUTPUT_HANDLE) directly.
This module duplicates the original fd 1 as the protocol stream, then redirects fd 1 and the Win32
stdout handle to stderr so native INFO:/WARNING: logs can NEVER corrupt protocol frames.
"""
from __future__ import annotations

import json
import os
import sys
from typing import Any


class StdoutIsolation:
    def __init__(self) -> None:
        self.proto_stream = None
        self._old_stdout_handle = None

    def install(self) -> "StdoutIsolation":
        # 1) duplicate the real fd 1 for protocol frames only
        proto_fd = os.dup(1)
        try:
            os.set_inheritable(proto_fd, False)
        except OSError:
            pass
        self.proto_stream = os.fdopen(proto_fd, "wb", buffering=0)

        # 2) redirect Python/CRT fd 1 to stderr (fd 2)
        try:
            sys.stdout.flush()
        except Exception:
            pass
        os.dup2(2, 1)
        sys.stdout = open(1, "w", encoding="utf-8", errors="replace", buffering=1, closefd=False)

        # 3) Windows: also redirect Win32 STD_OUTPUT_HANDLE (-11) to STDERR_HANDLE (-12)
        if os.name == "nt":
            try:
                import ctypes
                import msvcrt

                kernel32 = ctypes.windll.kernel32
                kernel32.SetStdHandle.argtypes = [ctypes.c_ulong, ctypes.c_void_p]
                kernel32.SetStdHandle.restype = ctypes.c_int
                stderr_os_handle = msvcrt.get_osfhandle(2)
                kernel32.SetStdHandle(ctypes.c_ulong((-11) & 0xFFFFFFFF), ctypes.c_void_p(stderr_os_handle))
            except Exception as exc:  # never silent: warn on stderr
                sys.stderr.write(f"[WARN] stdout handle isolation failed: {exc}\n")
        return self

    def write_bytes(self, data: bytes) -> None:
        stream = self.proto_stream
        if stream is None:
            raise RuntimeError("StdoutIsolation.install() must be called first")
        stream.write(data)
        stream.flush()

    def write_json_line(self, obj: Any) -> None:
        self.write_bytes((json.dumps(obj, ensure_ascii=False) + "\n").encode("utf-8"))

    def write_json(self, obj: Any, indent: int = 2) -> None:
        self.write_bytes((json.dumps(obj, ensure_ascii=False, indent=indent) + "\n").encode("utf-8"))


_INSTANCE: StdoutIsolation | None = None


def install_stdout_isolation() -> StdoutIsolation:
    """Install once per process; returns the isolation object whose proto_stream carries protocol output."""
    global _INSTANCE
    if _INSTANCE is None:
        _INSTANCE = StdoutIsolation().install()
    return _INSTANCE
