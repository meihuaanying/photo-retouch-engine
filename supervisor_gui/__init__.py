"""Read-only PySide6 supervisor window for the external-Agent-driven photo retouch engine.

This package lives outside src/, scripts/, skills/, and tests/ on purpose:
- The engine core remains strictly headless (no Qt imports in pipeline/bus/daemon).
- The supervisor window is an optional human observation tool only; it never writes
  project state, never changes state_token, never approves batches on the user's behalf.
"""
from __future__ import annotations

import sys
from pathlib import Path

sys.dont_write_bytecode = True

REPO_ROOT = Path(__file__).resolve().parent.parent
_SRC = str(REPO_ROOT / "src")
if _SRC not in sys.path:
    sys.path.insert(0, _SRC)

__version__ = "0.1.0"
