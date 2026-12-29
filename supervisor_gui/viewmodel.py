"""Pure-Python read-only aggregation for the supervisor window (no Qt, no heavy model imports).

All file reads are limited to engine bookkeeping and already-rendered artifacts:
- state.json / job.json / proposals.json / preview-manifest.json / final-report.json
- cache/retouch_*.json and previews/*.{jpg,png} (never raw source RAW files)
- BUSY.lock / BUSY.lock.holder.json (process liveness checked via psutil/WinAPI, never signals)
"""
from __future__ import annotations

import ctypes
import json
import os
import time
from datetime import datetime
from pathlib import Path
from typing import Any, Iterable
from urllib.request import urlopen

from photo_engine.paths import get_protected_directories
from photo_engine.tokens import compute_state_token

PREVIEW_IMAGE_EXTS = {".jpg", ".jpeg", ".png"}
SLOT_ORDER = ("cleanup", "retouch", "color", "snow")


def norm_key(path: str | os.PathLike[str]) -> str:
    return os.path.normcase(os.path.normpath(str(path)))


def path_is_inside(child: Path, parent: Path) -> bool:
    """Pure lexical containment check (no resolve/symlink IO on protected trees)."""
    c = norm_key(os.path.abspath(str(child)))
    p = norm_key(os.path.abspath(str(parent)))
    if c == p:
        return True
    sep = os.sep
    return c.startswith(p.rstrip(sep) + sep)


def is_under_protected(path: Path, protected_roots: Iterable[Path]) -> bool:
    for root in protected_roots:
        try:
            if path_is_inside(path, root):
                return True
        except Exception:
            continue
    return False


def read_json_safe(path: Path) -> tuple[Any | None, str | None]:
    try:
        if not path.is_file():
            return None, "文件不存在"
        text = path.read_text(encoding="utf-8", errors="replace")
        return json.loads(text), None
    except Exception as exc:
        return None, f"{type(exc).__name__}: {exc}"


def is_pid_alive(pid: Any) -> bool | None:
    """Read-only PID liveness probe. Never calls os.kill on Windows."""
    try:
        p = int(pid)
    except Exception:
        return None
    if p <= 0:
        return False
    try:
        import psutil

        return bool(psutil.pid_exists(p))
    except Exception:
        pass
    if os.name == "nt":  # pragma: no cover - fallback only
        try:
            handle = ctypes.windll.kernel32.OpenProcess(0x1000, False, p)
            if not handle:
                return False
            ctypes.windll.kernel32.CloseHandle(handle)
            return True
        except Exception:
            return None
    return None


def lock_status(target_dir: Path) -> dict[str, Any]:
    lock_path = target_dir / "BUSY.lock"
    if not lock_path.exists():
        return {"locked": False, "stale": False, "pid": None, "command": "", "text": "空闲", "holder": {}}
    holder, _ = read_json_safe(target_dir / "BUSY.lock.holder.json")
    if not isinstance(holder, dict):
        holder = {}
        try:
            txt = lock_path.read_text(encoding="utf-8", errors="replace").strip()
            if txt.startswith("{"):
                parsed = json.loads(txt)
                if isinstance(parsed, dict):
                    holder = parsed
        except Exception:
            pass
    pid = holder.get("pid")
    alive = is_pid_alive(pid) if pid is not None else None
    command = str(holder.get("command") or "")[:120]
    if alive is True:
        text = f"运行占用中 (PID {pid})"
        stale = False
    elif alive is False:
        text = f"残留锁 (原 PID {pid} 已退出)"
        stale = True
    else:
        text = "锁文件存在 (持有者信息未知)"
        stale = False
    return {
        "locked": True,
        "stale": stale,
        "pid": pid,
        "pid_alive": alive,
        "command": command,
        "holder": holder,
        "text": text,
    }


def _fmt_ts(value: Any) -> str:
    if value is None or value == "":
        return "-"
    s = str(value)
    return s.replace("T", " ")[:19]


def _fmt_mtime(ts: float) -> str:
    return datetime.fromtimestamp(ts).strftime("%Y-%m-%d %H:%M:%S")


def _dims_text(dims: Any) -> str:
    if isinstance(dims, (list, tuple)) and len(dims) == 2:
        try:
            w, h = int(dims[0]), int(dims[1])
            mp = (w * h) / 1_000_000.0
            return f"{w}×{h} ({mp:.1f}MP)"
        except Exception:
            pass
    return str(dims or "未知")


def summarize_op_params(op: dict[str, Any]) -> str:
    kind = str(op.get("kind") or "")
    params = op.get("params") or {}
    inner = params.get("params") if isinstance(params.get("params"), dict) else {}
    bits: list[str] = []
    if kind == "retouch":
        preset = params.get("contour_preset") or inner.get("contour_preset")
        if preset:
            bits.append(f"轮廓={preset}")
        eng = params.get("engine") or inner.get("engine")
        if eng:
            bits.append(f"引擎={eng}")
        for k, label in (("blemish", "瑕疵"), ("smoothing", "匀肤"), ("contour_amount", "轮廓量")):
            v = params.get(k, inner.get(k))
            if v is not None:
                bits.append(f"{label}={v}")
    elif kind == "color":
        for k, label in (("exposure", "曝光"), ("temperature", "色温"), ("tint", "色调"), ("skin_protection", "护肤色")):
            if k in params:
                bits.append(f"{label}={params[k]}")
        custom = params.get("custom_final")
        if isinstance(custom, dict) and custom:
            bits.append(f"微调{len(custom)}项")
    elif kind == "cleanup":
        ids = params.get("cleanup_ids") or []
        bits.append(f"清理项={len(ids)}个")
    elif kind == "snow":
        bits.append(f"密度={params.get('density', '-')}")
    return " · ".join(bits) if bits else "(默认参数)"


def build_project_summary(pdir: Path) -> dict[str, Any] | None:
    pdir = Path(pdir)
    state_path = pdir / "state.json"
    used_backup = False
    state, err = read_json_safe(state_path)
    if not isinstance(state, dict):
        state, err2 = read_json_safe(pdir / "state.json.bak")
        used_backup = isinstance(state, dict)
        if not used_backup:
            return None

    project_id = str(state.get("project_id") or pdir.name)
    try:
        token = compute_state_token(state)
    except Exception:
        token = "(token 计算失败)"

    active_branch = str(state.get("active_branch") or "main")
    branches = state.get("branches") if isinstance(state.get("branches"), dict) else {}
    branch_info = branches.get(active_branch) if isinstance(branches.get(active_branch), dict) else {}
    all_ops = branch_info.get("ops") if isinstance(branch_info.get("ops"), list) else []
    try:
        cursor = int(branch_info.get("cursor", len(all_ops)))
    except Exception:
        cursor = len(all_ops)
    cursor = max(0, min(cursor, len(all_ops)))
    active_ops = all_ops[:cursor]

    op_rows: list[dict[str, Any]] = []
    for idx, op in enumerate(active_ops, 1):
        if not isinstance(op, dict):
            continue
        op_rows.append(
            {
                "index": idx,
                "op_id": str(op.get("op_id") or ""),
                "kind": str(op.get("kind") or ""),
                "label": str(op.get("label") or ""),
                "enabled": bool(op.get("enabled", True)),
                "strength": op.get("strength", 1.0),
                "summary": summarize_op_params(op),
                "beyond_cursor": False,
            }
        )
    redo_count = max(0, len(all_ops) - cursor)

    # Latest retouch cache report
    cache_dir = pdir / "cache"
    retouch_report: dict[str, Any] = {}
    retouch_files: list[Path] = []
    if cache_dir.is_dir():
        try:
            retouch_files = sorted(
                [p for p in cache_dir.glob("retouch_*.json") if p.is_file()],
                key=lambda p: p.stat().st_mtime,
                reverse=True,
            )
        except OSError:
            retouch_files = []
    if retouch_files:
        latest = retouch_files[0]
        data, rerr = read_json_safe(latest)
        if isinstance(data, dict):
            qg = data.get("quality_gate") if isinstance(data.get("quality_gate"), dict) else {}
            post = qg.get("post_checks") if isinstance(qg.get("post_checks"), dict) else {}
            subs = data.get("submodules") if isinstance(data.get("submodules"), dict) else {}
            sub_summary: list[str] = []
            for sname in subs.get("order") or ("skin", "contour", "body_contour"):
                sinfo = subs.get(sname) if isinstance(subs.get(sname), dict) else {}
                mark = "应用" if sinfo.get("applied") else ("启用未应用" if sinfo.get("enabled") else "关闭")
                sub_summary.append(f"{sname}:{mark}")
            retouch_report = {
                "available": True,
                "file_name": latest.name,
                "mtime_text": _fmt_mtime(latest.stat().st_mtime),
                "engine": str(data.get("engine") or ""),
                "elapsed_seconds": data.get("elapsed_seconds"),
                "faces_detected": data.get("faces_detected"),
                "contour_preset": data.get("outer_contour_preset") or "",
                "gate_pass": qg.get("pass"),
                "gate_flags": {k: qg.get(k) for k in ("identity", "texture", "semantic", "normal", "change_budget")},
                "post_checks": {k: post.get(k) for k in ("feature_core_map_shift_px_max", "jac_min_all", "jac_max_all", "chin_shift_pct_fw_max") if k in post},
                "skin_gradient_energy_ratios": data.get("skin_gradient_energy_ratios") or post.get("skin_gradient_energy_ratios"),
                "submodules_text": "  |  ".join(sub_summary),
            }
        else:
            retouch_report = {"available": False, "error": rerr or "解析失败"}

    # Previews grouping (already-rendered artifacts only)
    previews_dir = pdir / "previews"
    groups: dict[str, list[str]] = {"detail": [], "compare": [], "preview": [], "working": []}

    def _collect_by_mtime(files: Iterable[Path]) -> list[str]:
        items: list[tuple[float, str]] = []
        for f in files:
            try:
                if f.is_file():
                    items.append((f.stat().st_mtime, str(f)))
            except OSError:
                continue
        items.sort(key=lambda x: x[0], reverse=True)
        return [p for _, p in items[:30]]

    if previews_dir.is_dir():
        try:
            jpegs = [p for p in previews_dir.iterdir() if p.suffix.lower() in PREVIEW_IMAGE_EXTS]
            groups["detail"] = _collect_by_mtime([p for p in jpegs if p.name.startswith("detail_")])
            groups["compare"] = _collect_by_mtime([p for p in previews_dir.iterdir() if p.name.startswith("compare_") and p.suffix.lower() in PREVIEW_IMAGE_EXTS])
            groups["preview"] = _collect_by_mtime([p for p in previews_dir.iterdir() if p.name.startswith("preview_") and p.suffix.lower() in PREVIEW_IMAGE_EXTS])
        except OSError:
            pass
    for sub_rel in ("cache/working.png", "cache/export/working_full.png"):
        wp = pdir / sub_rel
        if wp.is_file():
            groups["working"].append(str(wp))

    source_path = str(state.get("source_path") or "")
    source_exists = False
    try:
        # Existence stat only; never open/read source image bytes.
        source_exists = bool(source_path and Path(source_path).is_file())
    except OSError:
        pass

    st_mtime = 0.0
    try:
        st_mtime = state_path.stat().st_mtime
    except OSError:
        pass

    return {
        "kind": "project",
        "project_id": project_id,
        "project_dir": str(pdir),
        "project_dir_name": pdir.name,
        "source_path": source_path,
        "source_name": Path(source_path).name if source_path else "(未知)",
        "source_exists": source_exists,
        "metadata_source_path": state.get("metadata_source_path") or "(默认源文件)",
        "source_sha256": str(state.get("source_sha256") or ""),
        "original_dimensions": _dims_text(state.get("original_dimensions")),
        "working_dimensions": _dims_text(state.get("working_dimensions")),
        "scene": str(state.get("scene") or "unknown"),
        "decode_backend": str(state.get("decode_backend") or ""),
        "active_branch": active_branch,
        "branch_names": sorted(str(k) for k in branches.keys()),
        "branch_count": len(branches),
        "revision": state.get("revision", 0),
        "state_token": token,
        "created_at_text": _fmt_ts(state.get("created_at")),
        "updated_at_text": _fmt_ts(state.get("updated_at")),
        "state_mtime_text": _fmt_mtime(st_mtime) if st_mtime else "-",
        "sort_ts": max(st_mtime, float(state.get("updated_at_epoch") or 0) or 0.0),
        "used_backup": used_backup,
        "busy": lock_status(pdir),
        "ops": op_rows,
        "active_op_count": len(op_rows),
        "enabled_op_count": sum(1 for r in op_rows if r["enabled"]),
        "redo_tail_count": redo_count,
        "retouch_report": retouch_report,
        "preview_groups": groups,
        "preview_total": sum(len(v) for v in groups.values()),
    }


def batch_stage_info(job: dict[str, Any]) -> tuple[int, str]:
    """Return (step 1..4, human readable stage text). Read-only interpretation of job.json."""
    status = str(job.get("status") or "unknown")
    approved = job.get("approved") is True
    pd = job.get("preview_delivery")
    pd_delivered = bool(pd.get("delivered") or pd.get("confirmed") or pd.get("at") or pd.get("message_id")) if isinstance(pd, dict) else bool(pd)
    selected = job.get("selected_scheme_id")

    if status == "completed":
        return 4, "④ 全部完成：已全尺寸导出并生成核验报告"
    if status == "completed_with_errors":
        return 4, "④ 导出结束但存在失败项：请查看 final-report.json 与错误明细"
    if status in ("cancelled", "canceled"):
        return 3 if approved else 2, f"已取消（status={status}）"
    if approved or status == "approved":
        return 3, f"③ 用户已批准方案 {selected or ''}，待外部 Agent 执行 finalize 导出"
    if status == "awaiting_selection" and pd_delivered:
        return 2, "② 预览已登记交付给用户，等待用户在对话中选定方案"
    if status == "awaiting_selection":
        return 1, "① 已生成方案预览，尚未登记真实发图（须在对话中发图后再选）"
    return 1, f"状态：{status}"


def build_batch_summary(bdir: Path) -> dict[str, Any] | None:
    bdir = Path(bdir)
    job, _ = read_json_safe(bdir / "job.json")
    if not isinstance(job, dict):
        job, _ = read_json_safe(bdir / "job.json.bak")
    if not isinstance(job, dict):
        return None

    proposals, _ = read_json_safe(bdir / "proposals.json")
    schemes: list[dict[str, Any]] = []
    if isinstance(proposals, list):
        for s in proposals:
            if isinstance(s, dict):
                schemes.append(
                    {
                        "id": str(s.get("id") or ""),
                        "name": str(s.get("name") or s.get("id") or ""),
                        "preset_id": str(s.get("preset_id") or ""),
                        "contour_preset": str(s.get("contour_preset") or ""),
                    }
                )

    manifest, _ = read_json_safe(bdir / "preview-manifest.json")
    if not isinstance(manifest, dict):
        manifest = {}

    report, _ = read_json_safe(bdir / "final-report.json")
    if not isinstance(report, dict):
        report = {}

    preview_choices: list[tuple[str, str]] = []
    overview = manifest.get("overview_path")
    if overview and (bdir / str(overview)).is_file():
        preview_choices.append((f"方案总览 · {overview}", str((bdir / str(overview)).resolve())))
    fcf = manifest.get("face_compare_files")
    if isinstance(fcf, dict):
        for iid, rel in sorted(fcf.items()):
            if rel and (bdir / str(rel)).is_file():
                preview_choices.append((f"面部细节统一对比 · {iid}", str((bdir / str(rel)).resolve())))
    # Also include any overview/compare jpg in batch root not already listed
    try:
        for p in sorted(bdir.glob("*.jpg")):
            sp = str(p.resolve())
            if all(sp != path for _, path in preview_choices) and ("总览" in p.name or "对比" in p.name or "compare" in p.name.lower()):
                preview_choices.append((p.name, sp))
    except OSError:
        pass

    report_summary: dict[str, Any] = {"available": bool(report)}
    if report:
        imgs = report.get("images") if isinstance(report.get("images"), list) else []
        same_dim = sum(
            1 for im in imgs
            if isinstance(im, dict) and im.get("original_dimensions") is not None
            and list(im.get("original_dimensions") or []) == list(im.get("output_dimensions") or [])
        )
        meta_ok = sum(1 for im in imgs if isinstance(im, dict) and im.get("metadata_ok") is True)
        errs = report.get("errors") if isinstance(report.get("errors"), list) else []
        report_summary = {
            "available": True,
            "partial": bool(report.get("partial")),
            "cancelled": bool(report.get("cancelled")),
            "completed_count": len(report.get("completed") or []) if isinstance(report.get("completed"), list) else report.get("completed"),
            "remaining_count": len(report.get("remaining") or []) if isinstance(report.get("remaining"), list) else report.get("remaining"),
            "counts": report.get("counts") or {},
            "images_count": len(imgs),
            "same_dimensions_count": same_dim,
            "metadata_ok_count": meta_ok,
            "errors_count": len(errs),
            "scheme_id": str(report.get("scheme_id") or ""),
            "output_dir": str(report.get("output_dir") or report.get("out_dir") or ""),
            "generated_at": _fmt_ts(report.get("generated_at")),
        }

    step, stage_text = batch_stage_info(job)
    try:
        mtime = (bdir / "job.json").stat().st_mtime
    except OSError:
        mtime = 0.0

    approval = job.get("approval_record")
    confirm_snippet = ""
    if isinstance(approval, dict):
        confirm_snippet = str(approval.get("user_confirmation") or approval.get("confirmation") or "")[:200]

    return {
        "kind": "batch",
        "batch_id": str(job.get("batch_id") or bdir.name),
        "batch_dir": str(bdir),
        "batch_dir_name": bdir.name,
        "status": str(job.get("status") or "unknown"),
        "approved": bool(job.get("approved") is True),
        "selected_scheme_id": str(job.get("selected_scheme_id") or ""),
        "preview_delivery_text": ("已登记" if job.get("preview_delivery") else "未登记"),
        "step": step,
        "stage_text": stage_text,
        "images_count": len(job.get("images") or []) if isinstance(job.get("images"), list) else 0,
        "representative_ids": [str(x) for x in (job.get("representative_ids") or [])] if isinstance(job.get("representative_ids"), list) else [],
        "created_at_text": _fmt_ts(job.get("created_at")),
        "updated_at_text": _fmt_ts(job.get("updated_at")),
        "mtime_text": _fmt_mtime(mtime) if mtime else "-",
        "sort_ts": mtime,
        "busy": lock_status(bdir),
        "schemes": schemes,
        "report": report_summary,
        "confirm_snippet": confirm_snippet,
        "preview_choices": preview_choices,
    }


def discover_projects(
    repo_root: Path,
    extra_paths: Iterable[str | os.PathLike[str]] = (),
    protected_roots: Iterable[Path] | None = None,
    per_root_cap: int = 300,
) -> tuple[list[dict[str, Any]], list[str]]:
    repo_root = Path(repo_root)
    prot = list(protected_roots) if protected_roots is not None else [Path(p) for p in get_protected_directories()]
    errors: list[str] = []

    roots_to_scan: list[Path] = []
    explicit_project_dirs: list[Path] = []
    seen_root: set[str] = set()

    def add_root(r: Path) -> None:
        k = norm_key(r)
        if k not in seen_root:
            seen_root.add(k)
            roots_to_scan.append(r)

    default_projects = repo_root / "projects"
    env_proj = os.environ.get("PHOTO_ENGINE_PROJECTS_DIR", "").strip()
    if env_proj:
        add_root(Path(env_proj))
    add_root(default_projects)

    for extra in extra_paths:
        ep = Path(str(extra))
        if not ep.exists():
            errors.append(f"监看路径不存在：{ep}")
            continue
        if is_under_protected(ep, prot):
            errors.append(f"路径位于受保护原片目录内，已拒绝扫描：{ep}")
            continue
        if (ep / "state.json").is_file() or (ep / "state.json.bak").is_file():
            explicit_project_dirs.append(ep)
        elif ep.is_dir():
            add_root(ep)

    # Project index maps project_id -> arbitrary external project dir
    idx_candidates = [repo_root / "runtime" / "project_index.json"]
    env_rt = os.environ.get("PHOTO_ENGINE_RUNTIME_DIR", "").strip()
    if env_rt:
        idx_candidates.append(Path(env_rt) / "project_index.json")
    for idx_path in idx_candidates:
        idx, _ = read_json_safe(idx_path)
        if isinstance(idx, dict):
            for v in idx.values():
                if not v:
                    continue
                vp = Path(str(v))
                try:
                    if (vp / "state.json").is_file() or (vp / "state.json.bak").is_file():
                        explicit_project_dirs.append(vp)
                except OSError:
                    continue

    project_dirs: dict[str, Path] = {}
    for ep in explicit_project_dirs:
        if is_under_protected(ep, prot):
            errors.append(f"项目目录受保护，跳过读取：{ep}")
            continue
        project_dirs[norm_key(ep)] = ep

    for r in roots_to_scan:
        if not r.is_dir() or is_under_protected(r, prot):
            continue
        try:
            children = sorted(r.iterdir(), key=lambda p: p.stat().st_mtime if p.exists() else 0, reverse=True)
        except OSError as exc:
            errors.append(f"读取项目根目录失败 {r}：{exc}")
            continue
        count = 0
        for child in children:
            if count >= per_root_cap:
                break
            try:
                if not child.is_dir() or is_under_protected(child, prot):
                    continue
                if (child / "state.json").is_file() or (child / "state.json.bak").is_file():
                    project_dirs[norm_key(child)] = child
                    count += 1
            except OSError:
                continue

    summaries: list[dict[str, Any]] = []
    for pdir in project_dirs.values():
        try:
            s = build_project_summary(pdir)
            if s is not None:
                summaries.append(s)
        except Exception as exc:
            errors.append(f"读取项目失败 {pdir}：{type(exc).__name__}: {exc}")
    summaries.sort(key=lambda x: x.get("updated_at_text", ""), reverse=True)
    return summaries, errors


def discover_batches(
    repo_root: Path,
    extra_paths: Iterable[str | os.PathLike[str]] = (),
    protected_roots: Iterable[Path] | None = None,
    per_root_cap: int = 200,
) -> tuple[list[dict[str, Any]], list[str]]:
    repo_root = Path(repo_root)
    prot = list(protected_roots) if protected_roots is not None else [Path(p) for p in get_protected_directories()]
    errors: list[str] = []
    roots: list[Path] = []
    explicit: list[Path] = []
    seen: set[str] = set()

    def add_root(r: Path) -> None:
        k = norm_key(r)
        if k not in seen:
            seen.add(k)
            roots.append(r)

    default_b = repo_root / "batch_jobs"
    if default_b.is_dir():
        add_root(default_b)

    for extra in extra_paths:
        ep = Path(str(extra))
        if not ep.exists():
            errors.append(f"批量监看路径不存在：{ep}")
            continue
        if is_under_protected(ep, prot):
            errors.append(f"路径位于受保护目录内，已拒绝扫描：{ep}")
            continue
        if (ep / "job.json").is_file() or (ep / "job.json.bak").is_file():
            explicit.append(ep)
        elif ep.is_dir():
            add_root(ep)

    batch_dirs: dict[str, Path] = {}
    for b in explicit:
        batch_dirs[norm_key(b)] = b
    for r in roots:
        if not r.is_dir() or is_under_protected(r, prot):
            continue
        try:
            children = sorted(r.iterdir(), key=lambda p: p.stat().st_mtime if p.exists() else 0, reverse=True)
        except OSError as exc:
            errors.append(f"读取批量根目录失败 {r}：{exc}")
            continue
        cnt = 0
        for child in children:
            if cnt >= per_root_cap:
                break
            try:
                if child.is_dir() and not is_under_protected(child, prot) and (
                    (child / "job.json").is_file() or (child / "job.json.bak").is_file()
                ):
                    batch_dirs[norm_key(child)] = child
                    cnt += 1
            except OSError:
                continue

    out: list[dict[str, Any]] = []
    for bdir in batch_dirs.values():
        try:
            s = build_batch_summary(bdir)
            if s is not None:
                out.append(s)
        except Exception as exc:
            errors.append(f"读取批量失败 {bdir}：{type(exc).__name__}: {exc}")
    out.sort(key=lambda x: x.get("updated_at_text", ""), reverse=True)
    return out, errors


def collect_daemon_status(repo_root: Path, check_http: bool = True) -> dict[str, Any]:
    env_rt = os.environ.get("PHOTO_ENGINE_RUNTIME_DIR", "").strip()
    rt = Path(env_rt) if env_rt else (Path(repo_root) / "runtime")
    info_path = rt / "daemon.json"
    data, err = read_json_safe(info_path)
    if not isinstance(data, dict):
        return {
            "present": False,
            "running": False,
            "text": "daemon 未运行（使用 --local 本地直跑模式时属正常状态）",
            "detail": "",
            "http_ok": None,
        }
    pid = data.get("pid")
    host = str(data.get("host") or "127.0.0.1")
    port = data.get("port")
    alive = is_pid_alive(pid)
    http_ok: bool | None = None
    health_detail = ""
    if alive and check_http and port:
        try:
            with urlopen(f"http://{host}:{int(port)}/health", timeout=0.6) as resp:
                raw = resp.read(4096).decode("utf-8", errors="replace")
            http_ok = 200 <= int(getattr(resp, "status", 200)) < 300
            health_detail = raw[:200]
        except Exception as exc:
            http_ok = False
            health_detail = f"{type(exc).__name__}: {exc}"
    running = bool(alive) and (http_ok is not False)
    text = f"daemon 运行中 (PID {pid}, {host}:{port})" if running else f"daemon 记录存在但不可用 (PID {pid}, 存活={alive}, HTTP={http_ok})"
    return {
        "present": True,
        "pid": pid,
        "port": port,
        "pid_alive": alive,
        "http_ok": http_ok,
        "running": running,
        "text": text,
        "detail": health_detail,
    }


def collect_engine_processes(exclude_pid: int | None = None, include_probe: bool = False) -> list[dict[str, Any]]:
    me = int(exclude_pid or os.getpid())
    procs: list[dict[str, Any]] = []
    try:
        import psutil
    except Exception:
        return procs
    now = time.time()
    # Pass 1: (pid, name) only — never touch memory_info on all 500 system processes
    # (touching working set of paged-out heavy processes stalls Windows kernel for seconds).
    candidates: list[Any] = []
    for p in psutil.process_iter(["pid", "name"]):
        try:
            name = str(p.info.get("name") or "").lower()
            if name.startswith("python"):
                candidates.append(p)
        except Exception:
            continue

    matched: list[tuple[Any, int, str, str]] = []
    for p in candidates:
        try:
            pid = int(p.info["pid"])
            if pid == me:
                continue
            cmd_s = " ".join(str(c) for c in (p.cmdline() or []))
            if "supervisor_gui" in cmd_s:
                continue
            is_probe = "--photo_engine_supervisor_selftest_probe" in cmd_s
            if is_probe and not include_probe:
                continue
            if "photo_engine" not in cmd_s and not is_probe:
                continue
            matched.append((p, pid, cmd_s))
        except Exception:
            continue

    # Re-evaluate with probe allowed (probe is for self-test only via allow_probe flag)
    return _build_proc_rows(matched, now)


def _build_proc_rows(matched: list[tuple], now: float) -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    for item in matched:
        p, pid, cmd_s = item[0], item[1], item[2]
        try:
            role = "引擎相关"
            if "daemon.main" in cmd_s:
                role = "daemon 常驻服务"
            elif "mcp_stdio" in cmd_s:
                role = "MCP stdio 服务"
            elif "photo_engine.cli" in cmd_s:
                role = "CLI 单步/子进程"
            mem_mb = 0.0
            elapsed_min = 0.0
            try:
                mem_mb = round(float(p.memory_info().rss) / (1024 * 1024), 1)
            except Exception:
                pass
            try:
                elapsed_min = round(max(0.0, (now - float(p.create_time())) / 60.0), 1)
            except Exception:
                pass
            out.append({"pid": pid, "role": role, "rss_mb": mem_mb, "elapsed_min": elapsed_min, "cmdline": cmd_s[:260]})
        except Exception:
            continue
    out.sort(key=lambda x: x["pid"])
    return out


def collect_snapshot(repo_root: Path, extra_paths: list[str], check_http: bool = False) -> dict[str, Any]:
    t0 = time.perf_counter()
    projs, err1 = discover_projects(repo_root, extra_paths)
    t1 = time.perf_counter()
    bats, err2 = discover_batches(repo_root, extra_paths)
    t2 = time.perf_counter()
    d_status = collect_daemon_status(repo_root, check_http=check_http)
    t3 = time.perf_counter()
    procs = collect_engine_processes()
    t4 = time.perf_counter()
    return {
        "projects": projs,
        "batches": bats,
        "errors": list(err1) + list(err2),
        "daemon_status": d_status,
        "processes": procs,
        "timings_ms": {
            "projects": round((t1 - t0) * 1000, 1),
            "batches": round((t2 - t1) * 1000, 1),
            "daemon": round((t3 - t2) * 1000, 1),
            "processes": round((t4 - t3) * 1000, 1),
            "total": round((t4 - t0) * 1000, 1),
        },
    }


def filter_items(items: list[dict[str, Any]], query: str, fields: tuple[str, ...]) -> list[dict[str, Any]]:
    q = (query or "").strip().lower()
    if not q:
        return list(items)
    return [it for it in items if any(q in str(it.get(f, "")).lower() for f in fields)]
