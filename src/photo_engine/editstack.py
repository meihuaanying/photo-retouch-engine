"""Non-destructive EditStack: branches, undo/redo, strength/toggle and the fixed-slot effective view."""
from __future__ import annotations

import copy
import math
import secrets
from typing import Any

from .errors import EngineError
from .store import iso_now

EDIT_KINDS = ("cleanup", "retouch", "color", "snow")
# Fixed execution slot order — independent of push order:
SLOT_ORDER = ("cleanup", "retouch", "color", "snow")


def new_op_id() -> str:
    return "op_" + secrets.token_hex(6)


def deep_merge(base: Any, override: Any) -> Any:
    """Deep merge: dicts recursively merge, every other value is replaced by the override (no numeric add)."""
    if isinstance(base, dict) and isinstance(override, dict):
        out = copy.deepcopy(base)
        for key, value in override.items():
            if key in out and isinstance(out[key], dict) and isinstance(value, dict):
                out[key] = deep_merge(out[key], value)
            else:
                out[key] = copy.deepcopy(value)
        return out
    return copy.deepcopy(override)


class EditStack:
    """branches: {name: {name, parent, ops, cursor, created_at}}; active_branch: str."""

    def __init__(self, active_branch: str = "main", branches: dict[str, dict] | None = None) -> None:
        if branches is None:
            branches = {"main": self._new_branch("main", None)}
        if active_branch not in branches:
            active_branch = "main" if "main" in branches else next(iter(branches))
        self.active_branch = active_branch
        self.branches = branches

    @staticmethod
    def _new_branch(name: str, parent: str | None) -> dict:
        return {"name": name, "parent": parent, "ops": [], "cursor": 0, "created_at": iso_now()}

    @classmethod
    def new(cls) -> "EditStack":
        return cls()

    # --- serialization ---------------------------------------------------------------
    def to_dict(self) -> dict[str, Any]:
        return {"active_branch": self.active_branch, "branches": copy.deepcopy(self.branches)}

    @classmethod
    def from_dict(cls, data: dict[str, Any] | None) -> "EditStack":
        if not data or not isinstance(data.get("branches"), dict) or not data["branches"]:
            return cls.new()
        return cls(active_branch=str(data.get("active_branch") or "main"), branches=copy.deepcopy(data["branches"]))

    # --- helpers ---------------------------------------------------------------------
    @property
    def active(self) -> dict:
        return self.branches[self.active_branch]

    def active_ops(self) -> list[dict]:
        return self.active["ops"][: int(self.active.get("cursor", 0))]

    def _require_branch(self, name: str) -> dict:
        if name not in self.branches:
            raise EngineError(
                "validation_error",
                f"分支不存在：{name}",
                details={"branch": name, "available_branches": sorted(self.branches)},
            )
        return self.branches[name]

    def find_op(self, op_id: str) -> tuple[dict, dict]:
        """Find an op by id in the active branch's full ops list (including the redo tail)."""
        for op in self.active["ops"]:
            if op.get("op_id") == op_id:
                return op, self.active
        raise EngineError(
            "validation_error",
            f"op_id 不存在：{op_id}",
            details={"op_id": op_id, "available_op_ids": [o.get("op_id") for o in self.active["ops"]]},
        )

    # --- mutations -------------------------------------------------------------------
    def push_op(self, kind: str, label: str = "", params: dict[str, Any] | None = None, strength: float = 1.0, enabled: bool = True) -> dict:
        if kind not in EDIT_KINDS:
            raise EngineError("validation_error", f"非法 EditOp kind：{kind!r}", details={"allowed_kinds": list(EDIT_KINDS)})
        branch = self.active
        cursor = int(branch.get("cursor", 0))
        if cursor < len(branch["ops"]):
            branch["ops"] = branch["ops"][:cursor]  # drop the redo tail before pushing
        op = {
            "op_id": new_op_id(),
            "kind": kind,
            "label": str(label or kind),
            "enabled": bool(enabled),
            "strength": float(max(0.0, min(1.0, float(strength)))),
            "params": copy.deepcopy(params or {}),
        }
        branch["ops"].append(op)
        branch["cursor"] = cursor + 1
        return op

    def undo(self, steps: int = 1) -> str | None:
        if not isinstance(steps, int) or isinstance(steps, bool) or steps < 1:
            raise EngineError("validation_error", "steps 必须是 >= 1 的整数", details={"steps": steps})
        branch = self.active
        before = int(branch["cursor"])
        branch["cursor"] = max(0, before - steps)
        return "already_at_stack_bottom" if branch["cursor"] == before else None

    def redo(self, steps: int = 1) -> str | None:
        if not isinstance(steps, int) or isinstance(steps, bool) or steps < 1:
            raise EngineError("validation_error", "steps 必须是 >= 1 的整数", details={"steps": steps})
        branch = self.active
        before = int(branch["cursor"])
        branch["cursor"] = min(len(branch["ops"]), before + steps)
        return "already_at_stack_top" if branch["cursor"] == before else None

    def branch_create(self, name: str) -> None:
        if not isinstance(name, str) or not name.strip():
            raise EngineError("validation_error", "分支名不能为空", details={"name": name})
        if "/" in name or "\\" in name:
            raise EngineError("validation_error", "分支名不能包含 / 或 \\", details={"name": name})
        if name in self.branches:
            raise EngineError("validation_error", f"分支已存在：{name}", details={"name": name})
        parent_name = self.active_branch
        parent = self.active
        cursor = int(parent.get("cursor", 0))
        new_branch = self._new_branch(name, parent_name)
        new_branch["ops"] = copy.deepcopy(parent["ops"][:cursor])
        new_branch["cursor"] = len(new_branch["ops"])
        self.branches[name] = new_branch
        self.active_branch = name

    def branch_switch(self, name: str) -> None:
        self._require_branch(name)
        self.active_branch = name

    def branch_delete(self, name: str) -> None:
        if name == "main":
            raise EngineError("validation_error", "不允许删除 main 分支", details={"name": name})
        self._require_branch(name)
        del self.branches[name]
        if self.active_branch == name:
            self.active_branch = "main"

    def branch_list(self) -> list[dict[str, Any]]:
        return [
            {
                "name": b["name"],
                "active": b["name"] == self.active_branch,
                "parent": b.get("parent"),
                "ops": len(b.get("ops", [])),
                "cursor": int(b.get("cursor", 0)),
            }
            for b in self.branches.values()
        ]

    def set_strength(self, op_id: str, strength: float) -> dict[str, Any] | None:
        if isinstance(strength, bool) or not isinstance(strength, (int, float)) or not math.isfinite(float(strength)):
            raise EngineError("validation_error", "strength 必须是有限数值", details={"op_id": op_id, "strength": strength})
        op, _ = self.find_op(op_id)
        requested = float(strength)
        applied = max(0.0, min(1.0, requested))
        op["strength"] = applied
        if applied != requested:
            return {"key": f"ops.{op_id}.strength", "requested": requested, "applied": applied, "min": 0.0, "max": 1.0}
        return None

    def toggle(self, op_id: str, enabled: bool) -> dict:
        op, _ = self.find_op(op_id)
        op["enabled"] = bool(enabled)
        return op

    def reset(self, confirm: bool = False) -> None:
        if confirm is not True:
            raise EngineError("validation_error", "editstack.reset 需要 confirm=true 确认", details={"confirm": confirm})
        branch = self.active
        branch["ops"] = []
        branch["cursor"] = 0

    # --- fixed-slot effective view ---------------------------------------------------
    def effective_stack_view(self) -> dict[str, Any]:
        """Evaluate active ops[:cursor] into four fixed slots: cleanup -> retouch -> color -> snow.

        - cleanup_ops: list of {op_id, cleanup_ids, strength} in op order
        - retouch: LAST enabled retouch op (single retouch pass; no double-smoothing)
        - color: deep-merged planned_grade across all enabled color ops; color_strength = last one's strength
        - snow: params of the LAST enabled snow op; snow_strength = its strength
        """
        enabled = [op for op in self.active_ops() if op.get("enabled", True)]
        cleanup_ops: list[dict] = []
        retouch: dict | None = None
        color: dict | None = None
        color_strength = 1.0
        snow: dict | None = None
        snow_strength = 1.0

        for op in enabled:
            kind = op.get("kind")
            params = op.get("params") or {}
            strength = float(op.get("strength", 1.0))
            if kind == "cleanup":
                cleanup_ops.append(
                    {"op_id": op.get("op_id"), "cleanup_ids": list(params.get("cleanup_ids") or []), "strength": strength}
                )
            elif kind == "retouch":
                retouch = {
                    "op_id": op.get("op_id"),
                    "label": op.get("label"),
                    "params": copy.deepcopy(params.get("params") or {}),
                    "contour_preset": params.get("contour_preset"),
                    "strength": strength,
                }
            elif kind == "color":
                color = deep_merge(color or {}, params)
                color_strength = strength
            elif kind == "snow":
                snow = copy.deepcopy(params)
                snow_strength = strength

        return {
            "slot_order": list(SLOT_ORDER),
            "cleanup_ops": cleanup_ops,
            "retouch": retouch,
            "color": color,
            "color_strength": color_strength,
            "snow": snow,
            "snow_strength": snow_strength,
        }
