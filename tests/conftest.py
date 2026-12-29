"""Global pytest setup: force CPU, no bytecode, isolated engine dirs, blacklist sanity.

No test may read/write the user's protected photo directories or online jobs.
"""
from __future__ import annotations

import os
import sys

sys.dont_write_bytecode = True
os.environ["PHOTO_CPU"] = "1"
os.environ["PYTHONDONTWRITEBYTECODE"] = "1"
os.environ.setdefault("PYTHONUTF8", "1")
os.environ.setdefault("PYTHONIOENCODING", "utf-8")

from pathlib import Path  # noqa: E402

import pytest  # noqa: E402

REPO_ROOT = Path(__file__).resolve().parents[1]
SRC_ROOT = REPO_ROOT / "src"
if str(SRC_ROOT) not in sys.path:
    sys.path.insert(0, str(SRC_ROOT))


@pytest.fixture(autouse=True)
def isolated_engine_dirs(tmp_path, monkeypatch):
    """Every test gets its own runtime/projects dir (never touches <REPO>/runtime or <REPO>/projects)."""
    runtime = tmp_path / "_runtime"
    projects = tmp_path / "_projects"
    runtime.mkdir(parents=True, exist_ok=True)
    projects.mkdir(parents=True, exist_ok=True)
    monkeypatch.setenv("PHOTO_ENGINE_RUNTIME_DIR", str(runtime))
    monkeypatch.setenv("PHOTO_ENGINE_PROJECTS_DIR", str(projects))

    # blacklist protection assertion: isolated test dirs must never resolve inside a protected directory
    from photo_engine.paths import assert_path_not_protected

    assert_path_not_protected(tmp_path, mode="project_dir")
    yield


@pytest.fixture
def tiny_image(tmp_path):
    """A small deterministic RGB gradient image usable for state-machine tests (no real photo needed)."""
    PIL = pytest.importorskip("PIL.Image")
    import numpy as np

    arr = np.zeros((64, 96, 3), dtype=np.uint8)
    xs = np.linspace(0, 200, 96, dtype=np.uint8)
    arr[:, :, 0] = xs[None, :]
    arr[:, :, 1] = 120
    arr[:, :, 2] = np.linspace(40, 200, 64, dtype=np.uint8)[:, None]
    path = tmp_path / "tiny_gradient.png"
    PIL.fromarray(arr).save(path)
    return path
