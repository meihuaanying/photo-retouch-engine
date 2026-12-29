"""Phase 3: FastAPI daemon API/auth/contract tests plus real uvicorn subprocess lifecycle tests."""
from __future__ import annotations

import json
import os
import socket
import subprocess
import sys
import time
from pathlib import Path

import httpx
import psutil
import pytest
from fastapi.testclient import TestClient
from PIL import Image

from photo_engine.bus import dispatch, list_commands
from photo_engine.daemon.server import create_app
from photo_engine.paths import runtime_dir

REPO = Path(__file__).resolve().parents[1]
SRC = REPO / "src"
TOKEN = "test-token-123"


@pytest.fixture
def client_and_app(tmp_path):
    app = create_app(token=TOKEN, runtime_dir=tmp_path / "rt")
    return TestClient(app), app


def _free_port() -> int:
    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    port = s.getsockname()[1]
    s.close()
    return port


def _spawn_daemon(port: int) -> subprocess.Popen:
    env = dict(os.environ)
    env["PYTHONPATH"] = str(SRC)
    env["PYTHONUTF8"] = "1"
    env["PYTHONDONTWRITEBYTECODE"] = "1"
    env["PHOTO_CPU"] = "1"
    rt = runtime_dir()
    rt.mkdir(parents=True, exist_ok=True)
    log = open(rt / f"test_daemon_{port}.log", "ab")
    try:
        proc = subprocess.Popen(
            [sys.executable, "-X", "utf8", "-m", "photo_engine.daemon.main", "--port", str(port)],
            cwd=str(REPO),
            env=env,
            stdin=subprocess.DEVNULL,
            stdout=log,
            stderr=log,
        )
    finally:
        log.close()
    return proc


def _wait_health(port: int, timeout: float = 30.0) -> dict:
    deadline = time.time() + timeout
    last = None
    while time.time() < deadline:
        try:
            with httpx.Client(trust_env=False, timeout=1.0) as c:
                r = c.get(f"http://127.0.0.1:{port}/health")
                if r.status_code == 200:
                    return r.json()
        except Exception as exc:  # noqa: PERF203
            last = exc
        time.sleep(0.2)
    raise AssertionError(f"daemon on {port} did not become healthy: {last}")


def _token() -> str:
    return (runtime_dir() / "daemon.token").read_text(encoding="utf-8").strip()


def _http_call(port: int, command: str, params: dict | None = None) -> httpx.Response:
    with httpx.Client(trust_env=False, timeout=100.0) as c:
        return c.post(
            f"http://127.0.0.1:{port}/v1/call",
            headers={"X-Photo-Engine-Token": _token()},
            json={"command": command, "params": params or {}},
        )


def _shutdown_http(port: int) -> None:
    try:
        with httpx.Client(trust_env=False, timeout=5.0) as c:
            c.post(f"http://127.0.0.1:{port}/v1/admin/shutdown", headers={"X-Photo-Engine-Token": _token()}, json={})
    except Exception:
        pass


def _stop_proc(proc: subprocess.Popen, port: int) -> None:
    if proc.poll() is None:
        _shutdown_http(port)
        try:
            proc.wait(timeout=12)
        except subprocess.TimeoutExpired:
            proc.kill()
            proc.wait(timeout=10)


def test_health_no_token_200(client_and_app):
    from photo_engine import config

    c, _app = client_and_app
    r = c.get("/health")
    assert r.status_code == 200
    d = r.json()
    assert d["ok"] is True and d["engine_version"] == "0.1.0"
    assert isinstance(d["pid"], int) and d["contour_preset_default"] == config.DEFAULT_CONTOUR_PRESET
    assert set(d) == {"ok", "engine_version", "pid", "contour_preset_default"}


def test_v1_commands_requires_token(client_and_app):
    c, _app = client_and_app
    r = c.get("/v1/commands")
    assert r.status_code == 401 and r.json()["error"]["code"] == "unauthorized"
    assert r.json()["ok"] is False
    r2 = c.get("/v1/commands", headers={"X-Photo-Engine-Token": "wrong-token"})
    assert r2.status_code == 401 and r2.json()["error"]["code"] == "unauthorized"
    r3 = c.get("/v1/commands", headers={"X-Photo-Engine-Token": TOKEN})
    assert r3.status_code == 200 and r3.json()["ok"] is True
    assert r3.json()["data"]["commands"] == list_commands()
    assert len(r3.json()["data"]["commands"]) == 31


def test_call_schema_get_with_token_200(client_and_app):
    c, _app = client_and_app
    r = c.post("/v1/call", headers={"X-Photo-Engine-Token": TOKEN}, json={"command": "schema.get", "params": {"command": "color.apply"}})
    assert r.status_code == 200
    env = r.json()
    assert env["ok"] is True and env["command"] == "schema.get"
    assert list(env["data"]["commands"]) == ["color.apply"]
    for key in ("data", "metrics", "artifacts", "state", "clamped", "warnings", "elapsed_ms", "engine_version"):
        assert key in env


def test_call_unknown_command_400(client_and_app):
    c, _app = client_and_app
    r = c.post("/v1/call", headers={"X-Photo-Engine-Token": TOKEN}, json={"command": "no.such.command"})
    assert r.status_code == 400
    env = r.json()
    assert env["ok"] is False and env["error"]["code"] == "unknown_command"
    assert "available_commands" in env["error"]["details"]


def test_call_body_extra_field_422_unified_envelope(client_and_app):
    c, _app = client_and_app
    r = c.post("/v1/call", headers={"X-Photo-Engine-Token": TOKEN}, json={"command": "schema.get", "extra_field": 1})
    assert r.status_code == 422
    env = r.json()
    assert "detail" not in env  # never FastAPI's raw {"detail": ...}
    assert env["ok"] is False and env["error"]["code"] == "unknown_param"
    assert "extra_field" in env["error"]["details"]["unknown_keys"]
    r2 = c.post("/v1/call", headers={"X-Photo-Engine-Token": TOKEN}, json={"params": {}})
    assert r2.status_code == 422 and r2.json()["error"]["code"] == "validation_error"
    r3 = c.post("/v1/call", headers={"X-Photo-Engine-Token": TOKEN}, json={"command": "schema.get", "params": "not-a-dict"})
    assert r3.status_code == 422 and r3.json()["error"]["code"] == "validation_error"


def test_bus_dispatch_and_http_contract_equivalence(client_and_app):
    c, _app = client_and_app
    for command, params in (("schema.get", {}), ("schema.get", {"command": "presets.list"}), ("presets.list", {})):
        direct = dispatch(command, params)
        r = c.post("/v1/call", headers={"X-Photo-Engine-Token": TOKEN}, json={"command": command, "params": params})
        assert r.status_code == 200
        via_http = r.json()
        for key in ("data", "metrics", "clamped", "warnings", "state", "artifacts", "command", "ok"):
            assert via_http[key] == direct[key], (command, params, key)


def test_unknown_http_route_returns_envelope(client_and_app):
    c, _app = client_and_app
    assert c.get("/nope").status_code == 401
    r = c.get("/nope", headers={"X-Photo-Engine-Token": TOKEN})
    assert r.status_code == 404 and r.json()["ok"] is False
    assert r.json()["error"]["code"] == "unknown_command"


def test_create_app_writes_generated_token_file(tmp_path):
    rt = tmp_path / "rt_new"
    a1 = create_app(runtime_dir=rt)
    t1 = (rt / "daemon.token").read_text(encoding="utf-8").strip()
    assert len(t1) == 64 and a1.state.engine_token == t1
    a2 = create_app(runtime_dir=rt)
    assert a2.state.engine_token == t1  # reuses the persisted token


def test_real_uvicorn_subprocess_health_daemon_json_and_shutdown(tmp_path):
    port = _free_port()
    proc = _spawn_daemon(port)
    try:
        health = _wait_health(port)
        assert health["ok"] is True
        info = json.loads((runtime_dir() / "daemon.json").read_text(encoding="utf-8"))
        assert info["port"] == port
        assert info["host"] == "127.0.0.1"
        assert info["engine_version"] == "0.1.0"
        # Windows venv python.exe is a launcher that spawns the real interpreter: allow either identity,
        # but the recorded PID must be alive and be this daemon process tree.
        p = psutil.Process(info["pid"])
        assert p.is_running() and (info["pid"] == proc.pid or p.ppid() == proc.pid)
        assert health["pid"] == info["pid"]
        # admin shutdown -> 200, process exits by itself within 10s, port released
        r = _shutdown_http(port)
        proc.wait(timeout=10)
        assert proc.returncode == 0
        assert not (runtime_dir() / "daemon.json").exists()
        s = socket.socket()
        try:
            s.bind(("127.0.0.1", port))
        finally:
            s.close()
    finally:
        _stop_proc(proc, port)


def test_second_daemon_exits_nonzero_single_instance_lock():
    port = _free_port()
    proc = _spawn_daemon(port)
    try:
        _wait_health(port)
        # same runtime dir + same port
        proc2 = _spawn_daemon(port)
        rc2 = proc2.wait(timeout=15)
        assert rc2 != 0 and rc2 == 3
        # different port, same runtime dir: must still be blocked by the same lock
        port3 = _free_port()
        proc3 = _spawn_daemon(port3)
        rc3 = proc3.wait(timeout=15)
        assert rc3 == 3
        # first daemon is still healthy
        assert _wait_health(port, timeout=5)["ok"] is True
        assert proc.poll() is None
    finally:
        _stop_proc(proc, port)


def test_restart_recovery_of_project_state(tmp_path):
    port = _free_port()
    proc = _spawn_daemon(port)
    try:
        _wait_health(port)
        img = tmp_path / "tiny_restart.png"
        Image.new("RGB", (96, 64), (120, 140, 160)).save(img)
        r = _http_call(port, "project.open", {"source_path": str(img), "project_id": "p_restart", "max_working_side": 128})
        assert r.status_code == 200, r.text
        tok = r.json()["state"]["state_token"]
        r2 = _http_call(port, "project.set_scene", {"project_id": "p_restart", "scene": "outdoor", "expected_state_token": tok})
        assert r2.status_code == 200, r2.text
        tok = r2.json()["state"]["state_token"]
        r3 = _http_call(port, "color.apply", {"project_id": "p_restart", "mode": "replace", "grade": {"exposure": 0.2}, "max_side": 128, "expected_state_token": tok})
        assert r3.status_code == 200, r3.text
        state_before = r3.json()["state"]
        stack_before = _http_call(port, "editstack.get", {"project_id": "p_restart"}).json()["data"]
        # graceful shutdown via admin endpoint
        _shutdown_http(port)
        proc.wait(timeout=10)
        assert not (runtime_dir() / "daemon.json").exists()
    finally:
        _stop_proc(proc, port)

    port2 = _free_port()
    proc2 = _spawn_daemon(port2)
    try:
        _wait_health(port2)
        got = _http_call(port2, "project.get", {"project_id": "p_restart"})
        assert got.status_code == 200 and got.json()["ok"] is True, got.text
        assert got.json()["state"]["state_token"] == state_before["state_token"]
        assert got.json()["state"]["revision"] == state_before["revision"]
        assert got.json()["data"]["scene"] == "outdoor"
        stack_after = _http_call(port2, "editstack.get", {"project_id": "p_restart"}).json()["data"]
        assert [op["kind"] for op in stack_after["active_branch_ops"]] == ["color"]
        assert [op["op_id"] for op in stack_after["active_branch_ops"]] == [op["op_id"] for op in stack_before["active_branch_ops"]]
        assert stack_after["state_token"] == stack_before["state_token"]
    finally:
        _stop_proc(proc2, port2)


def test_daemon_host_must_be_loopback(tmp_path):
    env = dict(os.environ, PYTHONPATH=str(SRC), PYTHONUTF8="1", PYTHONDONTWRITEBYTECODE="1")
    p = subprocess.run(
        [sys.executable, "-X", "utf8", "-m", "photo_engine.daemon.main", "--host", "0.0.0.0", "--port", str(_free_port())],
        capture_output=True, text=True, encoding="utf-8", env=env, timeout=60,
    )
    assert p.returncode == 2
    assert "127.0.0.1" in p.stderr
