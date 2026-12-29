"""Phase 3: real subprocess CLI tests (stdout purity, param files, exit codes, daemon lifecycle)."""
from __future__ import annotations

import contextlib
import json
import os
import socket
import subprocess
import sys
import time
from pathlib import Path

import psutil
import pytest
from PIL import Image

REPO = Path(__file__).resolve().parents[1]
SRC = REPO / "src"


def _env(**extra) -> dict:
    env = dict(os.environ)
    parts = [str(SRC)]
    if env.get("PYTHONPATH"):
        parts.append(env["PYTHONPATH"])
    env["PYTHONPATH"] = os.pathsep.join(parts)
    env["PYTHONUTF8"] = "1"
    env["PYTHONIOENCODING"] = "utf-8"
    env["PYTHONDONTWRITEBYTECODE"] = "1"
    env["PHOTO_CPU"] = "1"
    env.update({k: str(v) for k, v in extra.items()})
    return env


def run_cli(*args: str, timeout: float = 300.0, env: dict | None = None):
    p = subprocess.run(
        [sys.executable, "-X", "utf8", "-m", "photo_engine.cli", *args],
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        env=env or _env(),
        cwd=str(REPO),
        timeout=timeout,
    )
    try:
        data = json.loads(p.stdout)
    except Exception:
        data = None
    return p.returncode, data, p.stdout, p.stderr


def _free_port() -> int:
    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    port = s.getsockname()[1]
    s.close()
    return port


@contextlib.contextmanager
def _running_daemon():
    port = _free_port()
    env = _env(PHOTO_ENGINE_PORT=port)
    rc, start, out, err = run_cli("daemon", "start", timeout=120.0, env=env)
    assert rc == 0 and start["ok"] is True, (rc, out, err)
    try:
        yield {"port": port, "env": env, "start": start}
    finally:
        try:
            run_cli("daemon", "stop", timeout=120.0, env=env)
        except Exception:
            pass


def test_schema_subcommand_exit0_and_single_json(tmp_path):
    rc, data, out, err = run_cli("schema", "--command", "color.apply")
    assert rc == 0 and data is not None
    assert data["ok"] is True and data["command"] == "schema.get"
    assert list(data["data"]["commands"]) == ["color.apply"]
    assert out.strip().startswith("{") and out.strip().endswith("}")
    assert "usage:" not in out.lower()


def test_call_local_with_chinese_params_file(tmp_path):
    f = tmp_path / "参数 文件.json"
    f.write_text(json.dumps({"command": "color.apply"}, ensure_ascii=False), encoding="utf-8")
    rc, data, out, err = run_cli("call", "schema.get", "--params-file", str(f), "--local")
    assert rc == 0 and data is not None and data["ok"] is True
    assert list(data["data"]["commands"]) == ["color.apply"]


def test_chinese_unknown_key_roundtrip_is_exact(tmp_path):
    f = tmp_path / "中文键.json"
    f.write_text(json.dumps({"测试键": 1}, ensure_ascii=False), encoding="utf-8")
    rc, data, out, err = run_cli("call", "schema.get", "--params-file", str(f), "--local")
    assert rc == 2 and data is not None and data["ok"] is False
    assert data["error"]["code"] == "unknown_param"
    assert data["error"]["details"]["unknown_keys"] == ["测试键"]


def test_invalid_json_params_gives_exit2_and_json_envelope():
    rc, data, out, err = run_cli("call", "schema.get", "--params", "{bad json", "--local")
    assert rc == 2 and data is not None
    assert data["ok"] is False and data["error"]["code"] == "validation_error"
    assert "json" in data["error"]["message"].lower() or "JSON" in data["error"]["message"]


def test_inline_params_override_params_file_and_expected_token_injection(tmp_path):
    img = tmp_path / "tiny_cli.png"
    Image.new("RGB", (96, 64), (120, 130, 140)).save(img)
    rc, opened, out, err = run_cli(
        "call", "project.open", "--local",
        "--params", json.dumps({"source_path": str(img), "project_id": "p_cli", "max_working_side": 128}),
    )
    assert rc == 0 and opened["ok"] is True, (out, err)
    tok = opened["state"]["state_token"]
    pf = tmp_path / "调色 参数.json"
    pf.write_text(
        json.dumps(
            {
                "project_id": "p_cli",
                "mode": "replace",
                "grade": {"exposure": 1.0, "skin_protection": 0.72},
                "override_quality_gate": True,
            },
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )
    inline = json.dumps({"grade": {"exposure": 9.0, "skin_protection": 0.72}})
    rc2, r2, out2, err2 = run_cli(
        "call", "color.apply", "--params-file", str(pf), "--params", inline,
        "--expected-state-token", tok, "--local",
    )
    assert rc2 == 0 and r2["ok"] is True, (out2, err2)
    by_key = {c["key"]: c for c in r2["clamped"]}
    # inline grade (exposure 9.0) overrode the file value (1.0), was clamped to 3.0
    assert by_key["exposure"] == {"key": "exposure", "requested": 9.0, "applied": 3.0, "min": -3.0, "max": 3.0}
    assert r2["data"]["planned_grade"]["exposure"] == 3.0
    assert any("override_quality_gate" in w for w in r2["warnings"])


def test_exit_code_mapping_across_error_codes(tmp_path):
    rc, data, _, _ = run_cli("call", "totally.unknown.cmd", "--local")
    assert rc == 2 and data["error"]["code"] == "unknown_command"
    from photo_engine.paths import get_protected_directories as _get_prot

    protected = str(Path(_get_prot()[0]) / "constructed-only.jpg")
    rc, data, _, _ = run_cli("call", "project.open", "--local", "--params", json.dumps({"source_path": protected}))
    assert rc == 2 and data["error"]["code"] == "protected_path"
    rc, data, _, _ = run_cli("call", "project.get", "--local", "--params", json.dumps({"project_id": "p_missing_cli"}))
    assert rc == 6 and data["error"]["code"] == "project_not_found"
    img = tmp_path / "tiny_codes.png"
    Image.new("RGB", (64, 48), (90, 110, 130)).save(img)
    rc, opened, out, err = run_cli(
        "call", "project.open", "--local",
        "--params", json.dumps({"source_path": str(img), "project_id": "p_codes", "max_working_side": 128}),
    )
    assert rc == 0 and opened["ok"] is True, (out, err)
    tok = opened["state"]["state_token"]
    rc, first, _, _ = run_cli("call", "project.set_scene", "--local", "--expected-state-token", tok,
                              "--params", json.dumps({"project_id": "p_codes", "scene": "outdoor"}))
    assert rc == 0 and first["ok"] is True
    rc, stale, _, _ = run_cli("call", "project.set_scene", "--local", "--expected-state-token", tok,
                              "--params", json.dumps({"project_id": "p_codes", "scene": "indoor"}))
    assert rc == 3 and stale["error"]["code"] == "stale_state"
    tok2 = first["state"]["state_token"]
    rc, bad, _, _ = run_cli("call", "portrait.retouch", "--local", "--expected-state-token", tok2,
                            "--params", json.dumps({"project_id": "p_codes", "params": {"face_slim": 0.5}}))
    assert rc == 2 and bad["error"]["code"] == "validation_error"


def test_unknown_subcommand_and_bad_arguments_are_json_exit2():
    rc, data, out, err = run_cli("nonsense-subcommand")
    assert rc == 2 and data is not None and data["ok"] is False
    assert data["error"]["code"] == "validation_error"
    assert "usage:" not in out.lower()
    rc2, data2, out2, err2 = run_cli("call")  # missing positional command
    assert rc2 == 2 and data2 is not None and data2["ok"] is False


def test_call_no_auto_start_without_daemon_returns_6():
    rc, data, out, err = run_cli("call", "presets.list", "--no-auto-start")
    assert rc == 6 and data is not None and data["error"]["code"] == "daemon_not_running"
    rc2, data2, _, _ = run_cli("daemon", "health")
    assert rc2 == 6 and data2["error"]["code"] == "daemon_not_running"


def test_daemon_start_status_health_stop_cycle():
    with _running_daemon() as d:
        pid = d["start"]["data"]["pid"]
        assert isinstance(pid, int) and psutil.pid_exists(pid)
        assert d["start"]["data"]["port"] == d["port"]
        rc, st, out, err = run_cli("daemon", "status", env=d["env"])
        assert rc == 0 and st["ok"] is True and st["data"]["running"] is True, (out, err)
        assert st["data"]["daemon"]["pid"] == pid
        rc, h, _, _ = run_cli("daemon", "health", env=d["env"])
        assert rc == 0 and h["data"]["health"]["ok"] is True
        rc, stop, out, err = run_cli("daemon", "stop", env=d["env"], timeout=120.0)
        assert rc == 0 and stop["ok"] is True and stop["data"]["stopped"] is True, (out, err)
        assert stop["data"]["pid"] == pid
        rc2, st2, _, _ = run_cli("daemon", "status", env=d["env"])
        assert rc2 == 6 and st2["error"]["code"] == "daemon_not_running"


def test_daemon_start_is_idempotent():
    with _running_daemon() as d:
        pid = d["start"]["data"]["pid"]
        rc, again, out, err = run_cli("daemon", "start", env=d["env"], timeout=120.0)
        assert rc == 0 and again["ok"] is True
        assert again["data"]["already_running"] is True
        assert again["data"]["pid"] == pid
        rc2, st, _, _ = run_cli("daemon", "status", env=d["env"])
        assert rc2 == 0 and st["data"]["daemon"]["pid"] == pid


def test_call_over_http_when_daemon_running():
    with _running_daemon() as d:
        rc, data, out, err = run_cli("call", "presets.list", env=d["env"], timeout=120.0)
        assert rc == 0 and data is not None and data["ok"] is True, (out, err)
        assert data["data"]["count"] == 4
        rc2, data2, _, err2 = run_cli("call", "schema.get", "--params", '{"command":"color.apply"}', env=d["env"], timeout=120.0)
        assert rc2 == 0 and data2["ok"] is True and list(data2["data"]["commands"]) == ["color.apply"]


def test_daemon_stop_does_not_touch_other_python_processes():
    others: set[int] = {os.getpid()}
    try:
        for conn in psutil.net_connections(kind="inet"):
            if conn.status == psutil.CONN_LISTEN and conn.lport in (8190, 8901, 8188) and conn.pid:
                others.add(int(conn.pid))
    except Exception:
        pass
    others = {pid for pid in others if psutil.pid_exists(pid)}
    with _running_daemon() as d:
        assert psutil.pid_exists(d["start"]["data"]["pid"])
    after = {pid for pid in others if psutil.pid_exists(pid)}
    assert others <= after
