"""Phase 1 state_token, single-flight lock, persistence recovery and concurrency tests."""
from __future__ import annotations

import json
import os
import subprocess
import sys
import threading
import time
from pathlib import Path

import pytest
from PIL import Image

from photo_engine import project as project_module
from photo_engine.bus import dispatch
from photo_engine.errors import EngineError
from photo_engine.project import ProjectStore, empty_state_summary
from photo_engine.schemas import engine_error_from_validation
from photo_engine.tokens import compute_state_token, project_write_guard


def _open(tiny_image, project_id="p_lock"):
    r = dispatch("project.open", {"source_path": str(tiny_image), "project_id": project_id})
    assert r["ok"], r
    return r


def _state_path(opened):
    return Path(opened["data"]["project_dir"]) / "state.json"


def test_stale_state_has_zero_side_effects(tiny_image):
    opened = _open(tiny_image)
    pid = opened["data"]["project_id"]
    good = opened["state"]["state_token"]
    first = dispatch("project.set_scene", {"project_id": pid, "scene": "outdoor", "expected_state_token": good})
    assert first["ok"]
    before = _state_path(opened).read_bytes()
    r = dispatch("project.set_scene", {"project_id": pid, "scene": "indoor", "reason": "should not apply", "expected_state_token": good})
    assert r["ok"] is False and r["error"]["code"] == "stale_state"
    assert r["error"]["details"]["expected"] == good
    assert r["error"]["details"]["actual"] == first["state"]["state_token"]
    assert r["state"]["state_token"] == first["state"]["state_token"]
    assert _state_path(opened).read_bytes() == before
    got = dispatch("project.get", {"project_id": pid})
    assert got["data"]["scene"] == "outdoor" and got["data"]["revision"] == 1


def test_valid_token_changes_state_token_and_revision(tiny_image):
    opened = _open(tiny_image)
    pid = opened["data"]["project_id"]
    t0, r0 = opened["state"]["state_token"], opened["state"]["revision"]
    res = dispatch("project.set_scene", {"project_id": pid, "scene": "indoor", "expected_state_token": t0})
    assert res["ok"] and res["state"]["state_token"] != t0 and res["state"]["revision"] == r0 + 1
    assert res["data"]["scene"] == "indoor" and res["data"]["scene_source"] == "external_ai"
    got = dispatch("project.get", {"project_id": pid})
    assert got["data"]["scene_reason"] == ""
    assert got["data"]["state_token"] == res["state"]["state_token"]


def test_mcp_transport_without_token_is_rejected(tiny_image):
    opened = _open(tiny_image)
    pid = opened["data"]["project_id"]
    r = dispatch("project.set_scene", {"project_id": pid, "scene": "outdoor"}, ctx={"transport": "mcp"})
    assert r["ok"] is False and r["error"]["code"] == "validation_error"
    assert r["error"]["details"]["missing_field"] == "expected_state_token"


def test_same_project_lock_returns_busy_immediately(tiny_image):
    opened = _open(tiny_image)
    pid = opened["data"]["project_id"]
    token = opened["state"]["state_token"]
    pdir = Path(opened["data"]["project_dir"])
    with project_write_guard(str(pdir), pdir / "BUSY.lock", "test.hold"):
        t0 = time.perf_counter()
        r = dispatch("project.set_scene", {"project_id": pid, "scene": "outdoor", "expected_state_token": token})
        elapsed = time.perf_counter() - t0
    assert r["ok"] is False and r["error"]["code"] == "busy"
    assert elapsed < 0.5
    assert r["error"]["details"]["lock_key"]
    # released -> works again
    assert dispatch("project.set_scene", {"project_id": pid, "scene": "outdoor", "expected_state_token": token})["ok"]


def test_two_threads_one_success_one_busy(tiny_image, monkeypatch):
    opened = _open(tiny_image)
    pid = opened["data"]["project_id"]
    token = opened["state"]["state_token"]
    entered, release = threading.Event(), threading.Event()

    def slow_hook(project, max_side=None, include_snow=True):
        entered.set()
        assert release.wait(timeout=10)
        return {"artifacts": {}, "metrics": {}, "warnings": [], "data": {}}

    monkeypatch.setattr(project_module, "_render_preview_hook", slow_hook)
    box: dict = {}

    def worker():
        box["r"] = dispatch("project.set_scene", {"project_id": pid, "scene": "outdoor", "expected_state_token": token})

    th = threading.Thread(target=worker)
    th.start()
    assert entered.wait(timeout=10), "first writer never entered preview hook"
    t0 = time.perf_counter()
    second = dispatch("project.set_scene", {"project_id": pid, "scene": "indoor", "expected_state_token": token})
    elapsed = time.perf_counter() - t0
    release.set()
    th.join(timeout=15)
    assert not th.is_alive()
    assert box["r"]["ok"] is True
    assert second["ok"] is False and second["error"]["code"] == "busy"
    assert elapsed < 0.5


def test_different_projects_do_not_block_each_other(tiny_image, tmp_path):
    opened_a = _open(tiny_image, "p_a")
    other = tmp_path / "other.png"
    Image.new("RGB", (32, 32), (10, 200, 30)).save(other)
    opened_b = dispatch("project.open", {"source_path": str(other), "project_id": "p_b"})
    assert opened_b["ok"]
    pdir = Path(opened_a["data"]["project_dir"])
    with project_write_guard(str(pdir), pdir / "BUSY.lock", "test.hold"):
        rb = dispatch("project.set_scene", {"project_id": "p_b", "scene": "outdoor"})
        assert rb["ok"] is True
        ra = dispatch("project.set_scene", {"project_id": "p_a", "scene": "outdoor"})
        assert ra["ok"] is False and ra["error"]["code"] == "busy"


def test_corrupt_state_json_recovers_from_backup_with_warning(tiny_image):
    opened = _open(tiny_image)
    pid = opened["data"]["project_id"]
    rev1 = dispatch("project.set_scene", {"project_id": pid, "scene": "outdoor"})
    assert rev1["ok"] and rev1["state"]["revision"] == 1
    state_path = _state_path(opened)
    backup = state_path.with_name("state.json.bak")
    assert backup.is_file()
    backup_bytes = backup.read_bytes()
    state_path.write_text('{"schema_version": 1, "broken": ', encoding="utf-8")
    got = dispatch("project.get", {"project_id": pid})
    assert got["ok"], got
    assert "state_recovered_from_backup" in got["warnings"]
    assert got["data"]["scene"] == "unknown"  # .bak holds the revision-0 state
    assert got["data"]["revision"] == 0
    # main state file is healed and valid JSON again
    healed = json.loads(state_path.read_text(encoding="utf-8"))
    assert healed["project_id"] == pid
    assert backup.read_bytes() == backup_bytes
    # and the recovered state can be mutated using its token
    again = dispatch("project.set_scene", {"project_id": pid, "scene": "indoor", "expected_state_token": got["state"]["state_token"]})
    assert again["ok"]


def test_external_process_holding_lock_returns_busy_with_holder_pid(tiny_image):
    opened = _open(tiny_image)
    pid = opened["data"]["project_id"]
    lock_path = Path(opened["data"]["project_dir"]) / "BUSY.lock"
    child_code = r'''
import msvcrt, os, sys, time, json
fd = os.open(sys.argv[1], os.O_RDWR | os.O_CREAT)
payload = json.dumps({"pid": os.getpid(), "hostname": "child"}).encode()
os.lseek(fd, 0, 0)
try:
    os.ftruncate(fd, 0)
except OSError:
    pass
os.lseek(fd, 0, 0)
os.write(fd, payload)
os.fsync(fd)
os.lseek(fd, 0, 0)
msvcrt.locking(fd, msvcrt.LK_NBLCK, 1)
with open(sys.argv[1] + ".holder.json", "w", encoding="utf-8") as fh:
    fh.write(payload.decode("utf-8"))
print("LOCKED", os.getpid(), flush=True)
time.sleep(20)
'''
    proc = subprocess.Popen([sys.executable, "-c", child_code, str(lock_path)], stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
    try:
        line = proc.stdout.readline().strip()
        assert line.startswith("LOCKED"), line
        child_pid = int(line.split()[1])
        t0 = time.perf_counter()
        r = dispatch("project.set_scene", {"project_id": pid, "scene": "outdoor"})
        elapsed = time.perf_counter() - t0
        assert r["ok"] is False and r["error"]["code"] == "busy"
        assert r["error"]["details"].get("holder_pid") == child_pid
        assert elapsed < 0.5
    finally:
        proc.kill()
        proc.wait(timeout=10)


def test_validation_error_ctx_with_unserializable_object_is_json_safe():
    from pydantic import BaseModel, ValidationError, field_validator

    class Boom:
        def __repr__(self):
            return "<Boom object>"

    class M(BaseModel):
        x: int

        @field_validator("x")
        @classmethod
        def _v(cls, v):
            raise ValueError(Boom())

    with pytest.raises(ValidationError) as excinfo:
        M(x=1)
    err = engine_error_from_validation(excinfo.value, M)
    assert err.code == "validation_error"
    text = json.dumps(err.details, ensure_ascii=False)
    assert "errors" in json.loads(text)
    assert text  # serializable (ValueError(ctx) objects were stringified/dropped safely)


def test_state_token_is_semantic_and_ignores_revision_or_timestamps():
    base = {
        "project_id": "p1",
        "active_branch": "main",
        "branches": {"main": {"name": "main", "parent": None, "ops": [], "cursor": 0, "created_at": "t"}},
        "scene": "unknown",
        "cleanup_items": [],
    }
    t1 = compute_state_token(base)
    t2 = compute_state_token(dict(base, revision=99, updated_at="2099-01-01T00:00:00+00:00"))
    assert t1 == t2
    t3 = compute_state_token(dict(base, scene="outdoor"))
    assert t3 != t1
    branches = dict(base["branches"])
    branches["main"] = dict(branches["main"], cursor=1)
    assert compute_state_token(dict(base, branches=branches)) != t1
    assert compute_state_token(dict(base, cleanup_items=[{"id": "c1", "approved": True}])) != t1


def test_project_not_found_returns_404_mapped_error():
    r = dispatch("project.get", {"project_id": "p_missing"})
    assert r["ok"] is False and r["error"]["code"] == "project_not_found"
    from photo_engine.errors import ERROR_SPECS

    assert ERROR_SPECS["project_not_found"]["http_status"] == 404
    assert ERROR_SPECS["project_not_found"]["cli_exit"] == 6
    assert ERROR_SPECS["stale_state"]["http_status"] == 409 and ERROR_SPECS["stale_state"]["cli_exit"] == 3
    assert ERROR_SPECS["busy"]["http_status"] == 409 and ERROR_SPECS["busy"]["cli_exit"] == 3
    assert ERROR_SPECS["protected_path"]["http_status"] == 403
    assert ERROR_SPECS["quality_gate_failed"]["cli_exit"] == 5
    assert ERROR_SPECS["approval_required"]["cli_exit"] == 4
    assert ERROR_SPECS["unauthorized"]["http_status"] == 401
    assert ERROR_SPECS["batch_cancelled"]["http_status"] == 409
    assert ERROR_SPECS["daemon_not_running"]["http_status"] == 503


def test_lock_is_released_after_handler_exception(tiny_image):
    opened = _open(tiny_image)
    pid = opened["data"]["project_id"]
    token = opened["state"]["state_token"]
    bad = dispatch("portrait.retouch", {"project_id": pid, "params": {"face_slim": 0.5}, "expected_state_token": token})
    assert bad["ok"] is False and bad["error"]["code"] == "validation_error"
    good = dispatch("project.set_scene", {"project_id": pid, "scene": "outdoor", "expected_state_token": token})
    assert good["ok"] is True


def test_project_open_idempotent_reopen_and_conflicting_source(tiny_image, tmp_path):
    opened = _open(tiny_image, "p_idem")
    again = dispatch("project.open", {"source_path": str(tiny_image), "project_id": "p_idem"})
    assert again["ok"] and "opened_existing_project" in again["warnings"]
    assert again["state"]["state_token"] == opened["state"]["state_token"]
    other = tmp_path / "other2.png"
    Image.new("RGB", (20, 20), (1, 2, 3)).save(other)
    conflict = dispatch("project.open", {"source_path": str(other), "project_id": "p_idem"})
    assert conflict["ok"] is False and conflict["error"]["code"] == "validation_error"


def test_empty_state_summary_has_fixed_keys():
    assert set(empty_state_summary()) == {"project_id", "state_token", "revision", "branch", "batch_id", "batch_status"}
    assert all(v is None for v in empty_state_summary().values())
