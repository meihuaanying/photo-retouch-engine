"""Tests for the read-only PySide6 supervisor window (supervisor_gui package).

IMPORTANT: tests/ is scanned by scripts/verify/phase6_check.py `no_gui_imports` gate.
This file therefore NEVER contains a PySide6/PyQt import statement at module or function line start.
Qt GUI verification runs via `python -m supervisor_gui --self-test` in a subprocess.
"""
from __future__ import annotations

import json
import os
import re
import subprocess
import sys
import time
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[1]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from supervisor_gui import viewmodel as vm  # noqa: E402
from photo_engine.tokens import compute_state_token  # noqa: E402
from photo_engine.store import canonical_json  # noqa: E402


def _make_synthetic_project(pdir: Path, *, pid_override: str = "p_supervisor_demo") -> dict:
    from PIL import Image

    (pdir / "cache").mkdir(parents=True, exist_ok=True)
    (pdir / "previews").mkdir(parents=True, exist_ok=True)

    ops = [
        {"op_id": "op_1", "kind": "cleanup", "label": "清理路人", "enabled": False, "strength": 1.0, "params": {"cleanup_ids": ["c1"]}},
        {"op_id": "op_2", "kind": "retouch", "label": "P6S 原生修容", "enabled": True, "strength": 1.0,
         "params": {"engine": "professional", "contour_preset": "P6S_正脸柔塑B", "params": {"blemish": 0.4}}},
        {"op_id": "op_3", "kind": "color", "label": "调色·porcelain_rosy", "enabled": True, "strength": 1.0,
         "params": {"exposure": 0.3, "temperature": -3.0, "skin_protection": 0.72}},
        {"op_id": "op_4_redo_tail", "kind": "color", "label": "撤销尾分支", "enabled": True, "strength": 1.0, "params": {"exposure": 0.9}},
    ]
    state = {
        "schema_version": 1,
        "project_id": pid_override,
        "source_path": str(pdir / "nonexistent_source_file.NEF"),
        "source_sha256": "a" * 64,
        "working_cache_path": "cache/working.png",
        "original_dimensions": [5600, 3728],
        "working_dimensions": [1600, 1065],
        "scene": "outdoor",
        "cleanup_items": [],
        "active_branch": "main",
        "branches": {"main": {"name": "main", "parent": None, "ops": ops, "cursor": 3, "created_at": "2026-12-29T10:00:00+08:00"}},
        "revision": 3,
        "created_at": "2026-12-29T10:00:00+08:00",
        "updated_at": "2026-12-29T10:05:00+08:00",
        "metadata_source_path": str(pdir / "donor.jpg"),
    }
    (pdir / "state.json").write_text(json.dumps(state, ensure_ascii=False, indent=2), encoding="utf-8")

    # Synthetic retouch report
    retouch = {
        "engine": "p6s-native-retouch-v1",
        "elapsed_seconds": 12.3,
        "faces_detected": 1,
        "outer_contour_preset": "P6S_正脸柔塑B",
        "submodules": {"order": ["skin", "contour", "body_contour"], "skin": {"enabled": True, "applied": True},
                       "contour": {"enabled": True, "applied": True}, "body_contour": {"enabled": True, "applied": True}},
        "quality_gate": {"pass": True, "identity": True, "texture": True, "semantic": True, "normal": True, "change_budget": True,
                         "post_checks": {"jac_min_all": 0.88, "jac_max_all": 1.12, "feature_core_map_shift_px_max": 0.0, "chin_shift_pct_fw_max": 0.2}},
        "skin_gradient_energy_ratios": [0.99],
    }
    (pdir / "cache" / "retouch_abc123.json").write_text(json.dumps(retouch, ensure_ascii=False), encoding="utf-8")

    # Rendered preview artifacts (synthetic colored images, NOT any real portrait)
    for prefix, color in (("preview", (90, 120, 180)), ("compare", (120, 150, 190)), ("detail", (170, 140, 130))):
        im = Image.new("RGB", (640, 420), color)
        im.save(pdir / "previews" / f"{prefix}_abc123.jpg", quality=90)
    return state


def _make_synthetic_batch(bdir: Path, status: str = "completed", approved: bool = True) -> dict:
    from PIL import Image

    bdir.mkdir(parents=True, exist_ok=True)
    job = {
        "batch_id": "b_supervisor_demo",
        "status": status,
        "approved": approved,
        "selected_scheme_id": "A" if approved else None,
        "preview_delivery": {"delivered": True, "at": "2026-12-29T10:01:00+08:00"},
        "images": [{"id": "img_0001", "source": "s1.jpg"}, {"id": "img_0002", "source": "s2.jpg"}],
        "representative_ids": ["img_0001", "img_0002"],
        "created_at": "2026-12-29T10:00:00+08:00",
        "updated_at": "2026-12-29T10:06:00+08:00",
        "approval_record": {"user_confirmation": "选A方案，全尺寸导出"} if approved else None,
    }
    (bdir / "job.json").write_text(json.dumps(job, ensure_ascii=False), encoding="utf-8")
    (bdir / "proposals.json").write_text(
        json.dumps([{"id": "A", "name": "方案A 净白微粉", "preset_id": "porcelain_rosy"}, {"id": "B", "name": "方案B 元气粉白", "preset_id": "vital_cream_rosy"}], ensure_ascii=False),
        encoding="utf-8",
    )
    overview_name = "overview.jpg"
    Image.new("RGB", (800, 600), (80, 110, 150)).save(bdir / overview_name)
    (bdir / "preview-manifest.json").write_text(
        json.dumps({"overview_path": overview_name, "face_compare_files": {"img_0001": None}}, ensure_ascii=False), encoding="utf-8"
    )
    report = {
        "scheme_id": "A",
        "partial": False,
        "cancelled": False,
        "completed": ["img_0001", "img_0002"],
        "remaining": [],
        "counts": {"total": 2, "completed": 2, "errors": 0},
        "errors": [],
        "generated_at": "2026-12-29T10:06:00+08:00",
        "output_dir": str(bdir / "final"),
        "images": [
            {"id": "img_0001", "status": "ok", "original_dimensions": [4000, 3000], "output_dimensions": [4000, 3000], "metadata_ok": True},
            {"id": "img_0002", "status": "ok", "original_dimensions": [3000, 2000], "output_dimensions": [3000, 2000], "metadata_ok": True},
        ],
    }
    (bdir / "final-report.json").write_text(json.dumps(report, ensure_ascii=False), encoding="utf-8")
    return job


def test_test_file_contains_no_gui_import_lines() -> None:
    src = Path(__file__).read_text(encoding="utf-8")
    assert re.search(r"^\s*(?:import|from)\s+(?:PySide6|PyQt5|PyQt6)\b", src, flags=re.M) is None


def test_project_summary_state_token_and_cursor_match_engine(tmp_path: Path) -> None:
    pdir = tmp_path / "p_demo"
    state = _make_synthetic_project(pdir)
    before_sha = vm.canonical_json if False else (pdir / "state.json").read_bytes()
    before_mtime = (pdir / "state.json").stat().st_mtime_ns

    s = vm.build_project_summary(pdir)
    assert s is not None
    assert s["state_token"] == compute_state_token(state)
    assert s["active_op_count"] == 3
    assert s["redo_tail_count"] == 1
    assert s["enabled_op_count"] == 2  # cleanup disabled, retouch & color enabled
    assert s["ops"][1]["kind"] == "retouch"
    assert s["ops"][2]["summary"].find("护肤色=0.72") >= 0
    assert s["retouch_report"]["gate_pass"] is True
    assert "P6S_正脸柔塑B" in s["retouch_report"]["contour_preset"]
    assert s["preview_total"] >= 3
    assert len(s["preview_groups"]["detail"]) == 1
    assert s["source_exists"] is False  # RAW never opened, nonexistent path handled cleanly

    # Strict read-only check: state.json byte-identical and mtime unchanged
    assert (pdir / "state.json").read_bytes() == before_sha
    assert (pdir / "state.json").stat().st_mtime_ns == before_mtime


def test_discover_projects_protected_roots_and_backup_fallback(tmp_path: Path) -> None:
    prot = tmp_path / "protected_zone"
    prot_proj = prot / "p_should_be_blocked"
    _make_synthetic_project(prot_proj, pid_override="p_blocked")
    assert prot_proj.is_dir()

    # Normal parent root discovery (one level only, skips protected children)
    roots = tmp_path / "normal_projects"
    _make_synthetic_project(roots / "p_ok", pid_override="p_ok")

    projs, errs = vm.discover_projects(tmp_path / "empty_repo", [prot, roots], protected_roots=[prot])
    ids = [p["project_id"] for p in projs]
    assert "p_ok" in ids
    assert "p_blocked" not in ids
    assert any("受保护" in e for e in errs)

    # Also check single explicit project root discovery without explicit protected list uses engine floor (non-protected tmp works)
    projs2, _ = vm.discover_projects(tmp_path / "empty_repo", [prot_proj], protected_roots=[tmp_path / "other_place"])
    assert [p["project_id"] for p in projs2] == ["p_blocked"]

    # Backup fallback: corrupt state.json with valid state.json.bak
    bak_pdir = tmp_path / "p_backup"
    _make_synthetic_project(bak_pdir, pid_override="p_backup_ok")
    (bak_pdir / "state.json.bak").write_bytes((bak_pdir / "state.json").read_bytes())
    (bak_pdir / "state.json").write_text("{broken json", encoding="utf-8")
    s_bak = vm.build_project_summary(bak_pdir)
    assert s_bak is not None and s_bak["project_id"] == "p_backup_ok" and s_bak["used_backup"] is True


def test_busy_lock_status_never_uses_os_kill(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    def forbidden_kill(*args, **kwargs):
        raise AssertionError("supervisor must NEVER call os.kill")

    monkeypatch.setattr(os, "kill", forbidden_kill)

    # Alive PID = current test process
    (tmp_path / "BUSY.lock").write_text("{}", encoding="utf-8")
    (tmp_path / "BUSY.lock.holder.json").write_text(json.dumps({"pid": os.getpid(), "command": "retouch.run"}), encoding="utf-8")
    st_alive = vm.lock_status(tmp_path)
    assert st_alive["locked"] is True and st_alive["stale"] is False and st_alive["pid_alive"] is True

    # Dead PID = find an unused pid
    dead_pid = None
    for cand in range(450001, 450200):
        if vm.is_pid_alive(cand) is False:
            dead_pid = cand
            break
    assert dead_pid is not None
    (tmp_path / "BUSY.lock.holder.json").write_text(json.dumps({"pid": dead_pid, "command": "export.image"}), encoding="utf-8")
    st_dead = vm.lock_status(tmp_path)
    assert st_dead["locked"] is True and st_dead["stale"] is True and st_dead["pid_alive"] is False


def test_batch_stage_machine_and_summary(tmp_path: Path) -> None:
    cases = [
        ("awaiting_selection", False, None, 1),
        ("awaiting_selection", False, {"delivered": True}, 2),
        ("approved", True, {"delivered": True}, 3),
        ("completed", True, {"delivered": True}, 4),
        ("completed_with_errors", True, {"delivered": True}, 4),
    ]
    for status, approved, pd, expected_step in cases:
        step, text = vm.batch_stage_info({"status": status, "approved": approved, "preview_delivery": pd, "selected_scheme_id": "A"})
        assert step == expected_step, f"status={status} got step {step}, text={text}"
        assert text

    bdir = tmp_path / "batch_demo"
    _make_synthetic_batch(bdir)
    s = vm.build_batch_summary(bdir)
    assert s is not None
    assert s["step"] == 4 and s["approved"] is True
    assert len(s["schemes"]) == 2
    assert s["report"]["same_dimensions_count"] == 2
    assert s["report"]["metadata_ok_count"] == 2
    assert len(s["preview_choices"]) == 1
    assert Path(s["preview_choices"][0][1]).is_file()


def test_engine_process_collection_fast_and_bounded() -> None:
    # Warm call (psutil caches internal maps)
    vm.collect_engine_processes()
    t0 = time.perf_counter()
    rows = vm.collect_engine_processes()
    dt = time.perf_counter() - t0
    assert isinstance(rows, list)
    assert dt < 3.0, f"collect_engine_processes too slow: {dt:.2f}s (must not scan memory_info across all system processes)"


def test_offscreen_gui_selftest_and_no_leftover_probe(tmp_path: Path) -> None:
    # Isolated repo_root so real runtime/project_index.json does not change project counts
    fake_repo = tmp_path / "repo_root"
    (fake_repo / "projects").mkdir(parents=True)
    pdir = fake_repo / "projects" / "p_gui_test"
    _make_synthetic_project(pdir)
    bdir = fake_repo / "batch_jobs" / "b_gui_test"
    _make_synthetic_batch(bdir)

    # Record project state fingerprint before GUI subprocess runs to prove zero writes
    state_bytes_before = (pdir / "state.json").read_bytes()
    job_bytes_before = (bdir / "job.json").read_bytes()

    shot_dir = tmp_path / "shots"
    env = dict(os.environ)
    env["PYTHONDONTWRITEBYTECODE"] = "1"
    env["PYTHONUTF8"] = "1"
    env.pop("PHOTO_ENGINE_PROJECTS_DIR", None)
    env.pop("PHOTO_ENGINE_RUNTIME_DIR", None)

    cmd = [
        sys.executable, "-X", "utf8", "-B", "-m", "supervisor_gui", "--self-test",
        "--repo-root", str(fake_repo),
        "--screenshot-dir", str(shot_dir),
    ]
    proc = subprocess.run(
        cmd, cwd=str(REPO_ROOT), env=env, capture_output=True, text=True, timeout=60,
        creationflags=(subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0),
    )
    assert proc.returncode == 0, f"stdout={proc.stdout}\nstderr={proc.stderr}"
    # Parse last JSON object from stdout
    start_idx = proc.stdout.rfind("\n{")
    payload_text = proc.stdout[start_idx + 1:] if start_idx >= 0 else proc.stdout
    payload = json.loads(payload_text)
    assert payload["ok"] is True
    assert payload["heavy_modules_loaded_in_gui"] == []
    assert payload["process_probe_detected"] is True
    assert payload["projects_found"] == 1
    assert payload["batches_found"] == 1
    assert len(payload["screenshots"]) == 3

    from PIL import Image

    for sp in payload["screenshots"]:
        path = Path(sp["path"])
        assert path.is_file() and path.stat().st_size > 15000
        with Image.open(path) as im:
            assert im.size[0] >= 1200 and im.size[1] >= 800

    # Zero state writes & zero leftover probe processes
    assert (pdir / "state.json").read_bytes() == state_bytes_before
    assert (bdir / "job.json").read_bytes() == job_bytes_before
    time.sleep(0.5)
    leftover = vm.collect_engine_processes(include_probe=True)
    assert not any("selftest_probe" in str(r.get("cmdline", "")) for r in leftover)
