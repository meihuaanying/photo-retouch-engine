"""Batch directory safety, input resolution, scene mapping, representative selection and job I/O."""
from __future__ import annotations

import copy
import json
import os
from pathlib import Path
from typing import Any

from .. import config
from ..errors import EngineError
from ..paths import (
    ALLOWED_IMAGE_EXTENSIONS,
    assert_path_not_protected,
    path_within,
    validate_input_dir,
    validate_source_image,
)
from ..store import atomic_write_json, iso_now, read_json_with_recovery, sha256_file, write_json_with_backup
from ..tokens import project_write_guard

INTERNAL_DIRS = {"schemes", "proposal-previews", "cache", "previews"}


def batch_state(job: dict[str, Any] | None) -> dict[str, Any]:
    return {
        "project_id": None,
        "state_token": None,
        "revision": None,
        "branch": None,
        "batch_id": (job or {}).get("batch_id"),
        "batch_status": (job or {}).get("status"),
    }


def resolve_batch_dir(batch_dir: str | os.PathLike[str], cfg: dict[str, Any] | None = None, *, create: bool = False) -> Path:
    cfg = cfg or config.load_config()
    raw = Path(str(batch_dir)).expanduser()
    if not raw.is_absolute():
        raise EngineError("validation_error", f"batch_dir 必须是绝对路径：{batch_dir}", details={"batch_dir": str(batch_dir)})
    resolved = assert_path_not_protected(raw, cfg, mode="batch_dir")
    if create:
        resolved.mkdir(parents=True, exist_ok=True)
    elif not resolved.is_dir():
        raise EngineError("batch_not_found", f"批量任务目录不存在：{resolved}", details={"batch_dir": str(resolved)})
    return resolved


def ensure_batch_dir_usable(batch_dir: Path) -> None:
    """A non-empty batch_dir is only usable when it is an engine-created job (job.json marker)."""
    if not batch_dir.exists():
        return
    if not batch_dir.is_dir():
        raise EngineError("validation_error", f"batch_dir 不是目录：{batch_dir}")
    items = [p for p in batch_dir.iterdir() if p.name != "BUSY.lock" and not p.name.endswith(".holder.json")]
    if not items:
        return
    job_path = batch_dir / "job.json"
    if not job_path.is_file():
        raise EngineError(
            "validation_error",
            "batch_dir 已存在且非空、但没有本引擎的 job.json 标记，拒绝覆盖用户目录",
            details={"batch_dir": str(batch_dir), "top_level": [p.name for p in items][:20]},
        )
    try:
        data = json.loads(job_path.read_text(encoding="utf-8"))
    except Exception as exc:
        raise EngineError("validation_error", f"batch_dir 的 job.json 无法解析，拒绝覆盖：{exc}", details={"batch_dir": str(batch_dir)})
    if not isinstance(data, dict) or not str(data.get("batch_id", "")).startswith("b_") or int(data.get("version", 0) or 0) != 1:
        raise EngineError("validation_error", "batch_dir 的 job.json 不是本引擎 batch 任务标记，拒绝覆盖", details={"batch_dir": str(batch_dir)})


def job_path(batch_dir: Path) -> Path:
    return Path(batch_dir) / "job.json"


def load_job(batch_dir: str | os.PathLike[str]) -> dict[str, Any]:
    path = job_path(Path(batch_dir))
    if not path.is_file() and not path.with_name("job.json.bak").is_file():
        raise EngineError("batch_not_found", f"批量任务不存在（缺少 job.json）：{batch_dir}", details={"batch_dir": str(batch_dir)})
    data, recovered = read_json_with_recovery(path)
    if not isinstance(data, dict) or not str(data.get("batch_id", "")).startswith("b_"):
        raise EngineError("internal_error", f"job.json 内容不是有效的本引擎批量任务：{path}")
    if recovered:
        write_json_with_backup(path, data)
    return data


def save_job(batch_dir: str | os.PathLike[str], job: dict[str, Any]) -> None:
    job["updated_at"] = iso_now()
    write_json_with_backup(job_path(Path(batch_dir)), job)


def batch_guard(batch_dir: str | os.PathLike[str], command: str):
    return project_write_guard(str(Path(batch_dir).resolve()), Path(batch_dir) / "BUSY.lock", command)


def validate_out_norm(
    batch_dir: str | os.PathLike[str],
    out_dir: str,
    source_paths: list[str] | list[os.PathLike[str]],
    cfg: dict[str, Any] | None = None,
) -> str:
    """Validate a RELATIVE safe out_dir inside batch_dir; returns normalized posix string (e.g. 'final')."""
    cfg = cfg or config.load_config()
    batch_dir = Path(batch_dir).resolve()
    if not isinstance(out_dir, str) or out_dir.strip() == "" or out_dir.strip() == ".":
        raise EngineError("validation_error", "out_dir 不能为空或 '.'", details={"out_dir": out_dir})
    value = out_dir.strip()
    if ":" in value:
        raise EngineError("validation_error", f"out_dir 不能含盘符或冒号：{value}", details={"out_dir": out_dir})
    if value.startswith(("/", "\\")):
        raise EngineError("validation_error", f"out_dir 必须是 batch_dir 内的相对子目录：{value}", details={"out_dir": out_dir})
    parts = value.replace("\\", "/").split("/")
    if any(p in ("", ".", "..") for p in parts):
        raise EngineError("validation_error", f"out_dir 不能包含空段/. /.. 路径段：{value}", details={"out_dir": out_dir})
    if any(p.startswith(".") for p in parts) or parts[0].lower() in INTERNAL_DIRS:
        raise EngineError("validation_error", f"out_dir 不能指向批量任务内部目录：{value}", details={"out_dir": out_dir, "internal_dirs": sorted(INTERNAL_DIRS)})
    out_norm = "/".join(parts)
    target = (batch_dir / Path(*parts)).resolve(strict=False)
    if not path_within(target, batch_dir):
        raise EngineError("protected_path", f"out_dir 解析后必须位于 batch_dir 内：{target}", details={"out_dir": out_dir})
    assert_path_not_protected(target, cfg, mode="output_dir")
    for src in source_paths:
        sp = Path(str(src)).resolve(strict=False)
        if os.path.normcase(str(target)) == os.path.normcase(str(sp.parent)):
            raise EngineError(
                "protected_path",
                f"out_dir 不能等于输入原片所在目录（防止覆盖原片）：{target}",
                details={"out_dir": out_norm, "source_parent": str(sp.parent)},
            )
    return out_norm


def resolve_images(req: dict[str, Any], cfg: dict[str, Any] | None = None) -> tuple[list[dict[str, Any]], str | None]:
    """Resolve input_dir or image_paths into sorted image records (protected roots rejected before disk scans)."""
    cfg = cfg or config.load_config()
    image_paths = req.get("image_paths")
    input_dir = req.get("input_dir")
    has_paths = image_paths is not None and len(image_paths or []) > 0
    has_dir = input_dir is not None and str(input_dir).strip() != ""
    if has_paths == has_dir:
        raise EngineError(
            "validation_error",
            "image_paths 与 input_dir 必须二选一（不能同时给或同时缺省）",
            details={"has_image_paths": has_paths, "has_input_dir": has_dir},
        )
    input_dir_str: str | None = None
    files: list[Path] = []
    if has_dir:
        d = validate_input_dir(str(input_dir), cfg)  # protected check happens BEFORE any listing
        input_dir_str = str(d)
        files = sorted(
            [p for p in d.iterdir() if p.is_file() and p.suffix.lower() in ALLOWED_IMAGE_EXTENSIONS and not p.name.startswith(".")],
            key=lambda p: (p.name.casefold(), str(p)),
        )
        if not files:
            raise EngineError("validation_error", f"input_dir 第一层没有支持的图片文件：{d}", details={"input_dir": str(d)})
    else:
        files = [validate_source_image(p, cfg) for p in image_paths or []]
        files.sort(key=lambda p: (p.name.casefold(), str(p)))
    seen: set[str] = set()
    for p in files:
        key = os.path.normcase(str(p.resolve()))
        if key in seen:
            raise EngineError("validation_error", f"输入图片重复：{p}", details={"path": str(p)})
        seen.add(key)

    images: list[dict[str, Any]] = []
    for i, p in enumerate(files, start=1):
        images.append(
            {
                "id": f"img_{i:04d}",
                "source": str(p.resolve()),
                "source_sha256": sha256_file(p),
                "scene": "unknown",
                "representative": False,
                "group": "unknown",
                "stem": p.stem,
            }
        )

    scene_map = req.get("scene_map") or {}
    if scene_map:
        if not isinstance(scene_map, dict):
            raise EngineError("validation_error", "scene_map 必须是对象")
        known: set[str] = set()
        for img in images:
            known.add(img["id"])
            known.add(img["stem"])
        unknown_keys = sorted(str(k) for k in scene_map if k not in known)
        if unknown_keys:
            raise EngineError(
                "validation_error",
                f"scene_map 含拼写错误/未知的图片 id 或文件名 stem：{unknown_keys}",
                details={"unknown_keys": unknown_keys, "known_keys_sample": sorted(known)[:12]},
            )
        for img in images:
            if img["id"] in scene_map:
                img["scene"] = str(scene_map[img["id"]])
            elif img["stem"] in scene_map:
                img["scene"] = str(scene_map[img["stem"]])
            img["group"] = img["scene"]
    return images, input_dir_str


def select_representatives(images: list[dict[str, Any]], representative_ids: list[str] | None = None) -> list[str]:
    """Mark representative flags and return the ordered representative id list.

    Default: cover every non-empty scene category, round-robin, total <= 7.
    """
    if not images:
        raise EngineError("validation_error", "没有输入图片")
    ids = [img["id"] for img in images]
    if representative_ids:
        unknown = [rid for rid in representative_ids if rid not in ids]
        if unknown:
            raise EngineError("validation_error", f"representative_ids 含未知 id：{unknown}", details={"unknown_ids": unknown})
        # preserve image order, dedupe
        chosen = [img["id"] for img in images if img["id"] in set(representative_ids)]
    else:
        limit = min(7, len(images))
        buckets: dict[str, list[str]] = {}
        order: list[str] = []
        for img in images:
            sc = img["scene"]
            if sc not in buckets:
                buckets[sc] = []
                order.append(sc)
            buckets[sc].append(img["id"])
        chosen: list[str] = []
        for sc in order:
            if buckets[sc] and len(chosen) < limit:
                chosen.append(buckets[sc].pop(0))
        progressed = True
        while len(chosen) < limit and progressed:
            progressed = False
            for sc in order:
                if buckets[sc] and len(chosen) < limit:
                    chosen.append(buckets[sc].pop(0))
                    progressed = True
        # restore image order
        chosen_set = set(chosen)
        chosen = [i for i in ids if i in chosen_set]
    chosen_set = set(chosen)
    for img in images:
        img["representative"] = img["id"] in chosen_set
    return chosen
