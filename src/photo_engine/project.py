"""Project aggregate root: state.json persistence with .bak recovery, state_token, lazy cache."""
from __future__ import annotations

import copy
import json
import os
import shutil
from pathlib import Path
from typing import Any, Callable

from .editstack import EditStack
from .errors import EngineError
from .paths import assert_path_not_protected, projects_root, repo_root, runtime_dir
from .store import (
    atomic_write_json,
    canonical_sha256,
    iso_now,
    read_json_with_recovery,
    sha256_file,
    write_json_with_backup,
)
from .tokens import compute_state_token

SCHEMA_VERSION = 1


def empty_state_summary() -> dict[str, Any]:
    return {
        "project_id": None,
        "state_token": None,
        "revision": None,
        "branch": None,
        "batch_id": None,
        "batch_status": None,
    }


def project_state_summary(project: "Project") -> dict[str, Any]:
    return {
        "project_id": project.project_id,
        "state_token": project.state_token(),
        "revision": int(project.state.get("revision", 0)),
        "branch": project.state.get("active_branch", "main"),
        "batch_id": None,
        "batch_status": None,
    }


def new_project_state(
    project_id: str,
    source_path: str,
    source_sha256: str,
    scene: str = "unknown",
    original_dimensions: list[int] | None = None,
    working_dimensions: list[int] | None = None,
    max_working_side: int = 6000,
) -> dict[str, Any]:
    now = iso_now()
    return {
        "schema_version": SCHEMA_VERSION,
        "project_id": project_id,
        "source_path": str(source_path),
        "source_sha256": str(source_sha256),
        "working_cache_path": None,
        "original_dimensions": original_dimensions,
        "working_dimensions": working_dimensions,
        "max_working_side": int(max_working_side),
        "scene": scene,
        "scene_source": "default" if scene == "unknown" else "external_ai",
        "scene_reason": "",
        "cleanup_items": [],
        "active_branch": "main",
        "branches": {"main": {"name": "main", "parent": None, "ops": [], "cursor": 0, "created_at": now}},
        "revision": 0,
        "created_at": now,
        "updated_at": now,
    }


class Project:
    def __init__(self, state: dict[str, Any], project_dir: Path) -> None:
        self.state = state
        self.project_dir = Path(project_dir)
        self.pending_warnings: list[str] = []

    # --- identity / paths -----------------------------------------------------------
    @property
    def project_id(self) -> str:
        return str(self.state["project_id"])

    @property
    def source_path(self) -> Path:
        return Path(str(self.state["source_path"]))

    @property
    def source_sha256(self) -> str:
        return str(self.state.get("source_sha256") or "")

    @property
    def working_cache_path(self) -> Path | None:
        rel = self.state.get("working_cache_path")
        if not rel:
            return None
        p = Path(str(rel))
        return p if p.is_absolute() else (self.project_dir / p)

    def cache_dir(self) -> Path:
        return self.project_dir / "cache"

    def preview_dir(self) -> Path:
        return self.project_dir / "previews"

    def busy_lock_path(self) -> Path:
        return self.project_dir / "BUSY.lock"

    # --- state / token --------------------------------------------------------------
    def state_token(self) -> str:
        return compute_state_token(self.state)

    def stack(self) -> EditStack:
        return EditStack(
            active_branch=str(self.state.get("active_branch", "main")),
            branches=self.state.get("branches") or {"main": {"name": "main", "parent": None, "ops": [], "cursor": 0, "created_at": iso_now()}},
        )

    def sync_stack(self, stack: EditStack) -> None:
        self.state["active_branch"] = stack.active_branch
        self.state["branches"] = stack.branches

    def take_warnings(self) -> list[str]:
        warnings = list(self.pending_warnings)
        self.pending_warnings.clear()
        return warnings

    # --- cleanup items --------------------------------------------------------------
    def find_cleanup_item(self, cleanup_id: str) -> dict | None:
        for item in self.state.get("cleanup_items", []):
            if item.get("id") == cleanup_id:
                return item
        return None

    def add_cleanup_item(self, item: dict) -> dict:
        self.state.setdefault("cleanup_items", []).append(item)
        return item

    # --- public views ---------------------------------------------------------------
    def public_state(self) -> dict[str, Any]:
        state = copy.deepcopy(self.state)
        state["state_token"] = self.state_token()
        state["editstack"] = {
            "active_branch": state.get("active_branch", "main"),
            "branches": state.get("branches", {}),
        }
        state["working_cache_path"] = str(self.working_cache_path) if self.working_cache_path else None
        state["project_dir"] = str(self.project_dir)
        state["active_branch"] = state.get("active_branch", "main")
        # remove duplicated heavy branch payload from the top-level copy? keep it (external AI needs it)
        return state

    def stack_view(self) -> dict[str, Any]:
        stack = self.stack()
        ops = stack.active_ops()
        return {
            "project_id": self.project_id,
            "active_branch": stack.active_branch,
            "branches": copy.deepcopy(stack.branches),
            "active_branch_ops": copy.deepcopy(ops),
            "effective_view": stack.effective_stack_view(),
            "state_token": self.state_token(),
            "revision": int(self.state.get("revision", 0)),
        }


# ------------------------------------------------------------------------------- store

_PROJECT_CACHE: dict[str, tuple[str, Project]] = {}
_KNOWN_ROOTS: set[str] = set()
_INDEX_LOCK_KEY = "photo_engine_project_index"


def _project_index_path() -> Path:
    return runtime_dir() / "project_index.json"


def _read_project_index() -> dict[str, str]:
    path = _project_index_path()
    try:
        if path.is_file():
            data = json.loads(path.read_text(encoding="utf-8"))
            if isinstance(data, dict):
                return {str(k): str(v) for k, v in data.items()}
    except Exception:
        pass
    return {}


def _write_project_index(index: dict[str, str]) -> None:
    try:
        atomic_write_json(_project_index_path(), index)
    except Exception:
        pass


class ProjectStore:
    """Project persistence + in-process cache validated against the on-disk state.json SHA."""

    cache = _PROJECT_CACHE
    known_roots = _KNOWN_ROOTS

    def _key(self, project_dir: str | os.PathLike[str]) -> str:
        return os.path.normcase(str(Path(project_dir).resolve()))

    def default_root(self) -> Path:
        root = projects_root()
        self.known_roots.add(self._key(root))
        return root

    def project_dir_for(self, project_id: str) -> Path:
        candidate = self.default_root() / project_id
        if (candidate / "state.json").is_file() or (candidate / "state.json.bak").is_file():
            return candidate
        index = _read_project_index()
        if project_id in index:
            cand = Path(index[project_id])
            if (cand / "state.json").is_file() or (cand / "state.json.bak").is_file():
                return cand
        for root_key in list(self.known_roots):
            cand = Path(root_key) / project_id
            if (cand / "state.json").is_file() or (cand / "state.json.bak").is_file():
                return cand
        raise EngineError(
            "project_not_found",
            f"项目不存在：{project_id}",
            details={"project_id": project_id, "projects_root": str(self.default_root())},
        )

    def remember_root(self, root: str | os.PathLike[str], project_id: str | None = None) -> None:
        self.known_roots.add(self._key(root))
        if project_id:
            index = _read_project_index()
            index[project_id] = str(Path(root).resolve() / project_id)
            _write_project_index(index)

    def _load_dir(self, project_dir: Path) -> Project:
        state_path = project_dir / "state.json"
        data, recovered = read_json_with_recovery(state_path)
        if not isinstance(data, dict):
            raise EngineError("internal_error", f"状态文件不是有效 JSON 对象：{state_path}")
        project = Project(data, project_dir)
        if data.get("original_dimensions") is None and data.get("source_path"):
            # Backward compatibility: older project states predate original_dimensions.
            # Probe the source read-only (RAW -> full darktable header) and persist the answer.
            try:
                from .pipeline.decode import probe_original_dimensions

                probed = probe_original_dimensions(data["source_path"])
            except Exception:
                probed = None
            if probed:
                data["original_dimensions"] = [int(probed[0]), int(probed[1])]
                write_json_with_backup(state_path, data)
                project.pending_warnings.append("original_dimensions_backfilled_from_source")
        if recovered:
            # auto-heal main state from .bak (bytes are rewritten atomically)
            write_json_with_backup(state_path, data)
            project.pending_warnings.append("state_recovered_from_backup")
        try:
            file_sha = sha256_file(state_path)
        except OSError:
            file_sha = canonical_sha256(data)
        key = self._key(project_dir)
        self.cache[key] = (file_sha, project)
        return project

    def load(self, project_id: str) -> Project:
        project_dir = self.project_dir_for(project_id)
        return self.load_dir(project_dir)

    def load_dir(self, project_dir: str | os.PathLike[str]) -> Project:
        pdir = Path(project_dir)
        state_path = pdir / "state.json"
        key = self._key(pdir)
        cached = self.cache.get(key)
        if cached is not None and state_path.is_file():
            try:
                disk_sha = sha256_file(state_path)
            except OSError:
                disk_sha = None
            if disk_sha == cached[0]:
                return cached[1]
        if not state_path.is_file() and not (pdir / "state.json.bak").is_file():
            raise EngineError("project_not_found", f"项目状态不存在：{pdir}", details={"project_dir": str(pdir)})
        return self._load_dir(pdir)

    def create(self, project: Project) -> Project:
        project_dir = project.project_dir
        project_dir.mkdir(parents=True, exist_ok=True)
        (project_dir / "cache").mkdir(parents=True, exist_ok=True)
        (project_dir / "previews").mkdir(parents=True, exist_ok=True)
        state_path = project_dir / "state.json"
        atomic_write_json(state_path, project.state)
        key = self._key(project_dir)
        self.cache[key] = (sha256_file(state_path), project)
        self.remember_root(project_dir.parent, project.project_id)
        return project

    def save(self, project: Project, bump_revision: bool = True) -> Project:
        if bump_revision:
            project.state["revision"] = int(project.state.get("revision", 0)) + 1
        project.state["updated_at"] = iso_now()
        state_path = project.project_dir / "state.json"
        write_json_with_backup(state_path, project.state)
        self.cache[self._key(project.project_dir)] = (sha256_file(state_path), project)
        return project

    def evict(self, project_id: str) -> None:
        for key in [k for k, (_, p) in self.cache.items() if p.project_id == project_id]:
            self.cache.pop(key, None)

    def list_projects(self) -> list[dict[str, Any]]:
        root = self.default_root()
        roots = {root, *[Path(k) for k in self.known_roots]}
        seen: set[str] = set()
        out: list[dict[str, Any]] = []
        for r in roots:
            try:
                children = sorted(r.iterdir())
            except OSError:
                continue
            for child in children:
                state_path = child / "state.json"
                if not state_path.is_file():
                    continue
                try:
                    data = json.loads(state_path.read_text(encoding="utf-8"))
                except Exception:
                    continue
                pid = str(data.get("project_id") or child.name)
                if pid in seen:
                    continue
                seen.add(pid)
                out.append(
                    {
                        "project_id": pid,
                        "project_dir": str(child.resolve()),
                        "source_name": Path(str(data.get("source_path", ""))).name,
                        "source_path": data.get("source_path"),
                        "scene": data.get("scene", "unknown"),
                        "revision": data.get("revision", 0),
                        "updated_at": data.get("updated_at"),
                        "state_token": compute_state_token(data),
                    }
                )
        out.sort(key=lambda x: str(x.get("updated_at") or ""), reverse=True)
        return out

    def delete_files(self, project: Project) -> None:
        pdir = project.project_dir.resolve()
        assert_path_not_protected(pdir, mode="project_dir")
        self.evict(project.project_id)
        if pdir.exists():
            shutil.rmtree(pdir, ignore_errors=False)
        index = _read_project_index()
        if project.project_id in index:
            index.pop(project.project_id, None)
            _write_project_index(index)


# --------------------------------------------------------------------------- hook seam
# Phase 2 assigns the real renderer here (signature: (Project, max_side, include_snow) -> dict).
# Phase 1 state-only tests may monkeypatch this callable; when None, no preview is produced.
_render_preview_hook: Callable[..., dict[str, Any]] | None = None


def set_render_preview_hook(fn: Callable[..., dict[str, Any]] | None) -> None:
    global _render_preview_hook
    _render_preview_hook = fn


def call_render_preview_hook(project: Project, max_side: int | None = None, include_snow: bool = True) -> dict[str, Any]:
    """Hook contract: returns {"artifacts": {...}, "metrics": {...}, "warnings": [...], "data": {...}}."""
    if _render_preview_hook is None:
        return {"artifacts": {}, "metrics": {}, "warnings": [], "data": {}}
    return _render_preview_hook(project, max_side=max_side, include_snow=include_snow) or {}
