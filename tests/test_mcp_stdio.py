"""Phase 4: real MCP stdio subprocess tests (NDJSON, 18 tools, FD-level stdout isolation, EOF quick exit)."""
from __future__ import annotations

import ast
import contextlib
import json
import os
import queue
import socket
import subprocess
import sys
import threading
import time
from pathlib import Path

import httpx
import numpy as np
import pytest
from PIL import Image

import synth_fixtures as sf
from photo_engine.paths import runtime_dir

REPO = Path(__file__).resolve().parents[1]
SRC = REPO / "src"

EXPECTED_TOOLS = {
    "engine_health", "schema_get", "project_open", "project_get", "project_set_scene", "image_analyze",
    "object_prepare_masks", "object_apply_cleanup", "portrait_retouch", "color_apply", "snow_apply",
    "editstack_control", "export_image", "batch_propose", "batch_deliver_previews", "batch_approve",
    "batch_finalize", "batch_control",
}


class MCPClient:
    def __init__(self, mode: str = "local", extra_env: dict | None = None):
        env = dict(os.environ)
        env["PYTHONPATH"] = os.pathsep.join([str(SRC), env.get("PYTHONPATH", "")]).strip(os.pathsep)
        env["PYTHONUTF8"] = "1"
        env["PYTHONIOENCODING"] = "utf-8"
        env["PYTHONDONTWRITEBYTECODE"] = "1"
        env["PHOTO_CPU"] = "1"
        if extra_env:
            env.update({k: str(v) for k, v in extra_env.items()})
        self.proc = subprocess.Popen(
            [sys.executable, "-X", "utf8", "-m", "photo_engine.mcp_stdio", "--mode", mode],
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            env=env,
            cwd=str(REPO),
        )
        self._q: queue.Queue = queue.Queue()
        self._err: list[str] = []
        self._next_id = 100
        threading.Thread(target=self._read_stdout, daemon=True).start()
        threading.Thread(target=self._read_stderr, daemon=True).start()

    def _read_stdout(self):
        try:
            for raw in self.proc.stdout:
                self._q.put(raw.decode("utf-8", errors="replace").rstrip("\r\n"))
        finally:
            self._q.put(None)

    def _read_stderr(self):
        try:
            for raw in self.proc.stderr:
                self._err.append(raw.decode("utf-8", errors="replace"))
        except Exception:
            pass

    @property
    def stderr_text(self) -> str:
        return "".join(self._err)

    def send(self, obj: dict) -> None:
        self.send_raw(json.dumps(obj, ensure_ascii=False))

    def send_raw(self, text: str) -> None:
        assert self.proc.stdin is not None
        self.proc.stdin.write((text + "\n").encode("utf-8"))
        self.proc.stdin.flush()

    def recv_line(self, timeout: float = 180.0) -> str:
        try:
            line = self._q.get(timeout=timeout)
        except queue.Empty:
            self.kill()
            raise TimeoutError(f"MCP stdout line timed out after {timeout}s (stderr tail: {self.stderr_text[-500:]})")
        if line is None:
            raise EOFError("MCP stdout closed")
        return line

    def drain_until(self, msg_id, timeout: float = 180.0) -> tuple[dict, list[str]]:
        lines: list[str] = []
        deadline = time.time() + timeout
        while True:
            rem = deadline - time.time()
            if rem <= 0:
                self.kill()
                raise TimeoutError(f"no response for id={msg_id!r} (stderr tail: {self.stderr_text[-500:]})")
            line = self.recv_line(rem)
            lines.append(line)
            try:
                obj = json.loads(line)
            except Exception:
                self.kill()
                raise AssertionError(f"NON-JSON line on MCP stdout: {line[:300]!r}")
            if obj.get("id") == msg_id:
                return obj, lines

    def request(self, msg_id, method: str, params: dict | None = None, timeout: float = 180.0) -> tuple[dict, list[str]]:
        msg = {"jsonrpc": "2.0", "id": msg_id, "method": method}
        if params is not None:
            msg["params"] = params
        self.send(msg)
        return self.drain_until(msg_id, timeout)

    def notify(self, method: str, params: dict | None = None) -> None:
        msg = {"jsonrpc": "2.0", "method": method}
        if params is not None:
            msg["params"] = params
        self.send(msg)

    def initialize(self, proto: str = "2024-11-05", msg_id=1) -> dict:
        resp, _lines = self.request(
            msg_id,
            "initialize",
            {"protocolVersion": proto, "capabilities": {}, "clientInfo": {"name": "pytest", "version": "1"}},
        )
        return resp

    def initialize_full(self, proto: str = "2024-11-05", msg_id=1) -> dict:
        resp = self.initialize(proto, msg_id)
        self.notify("notifications/initialized")
        return resp

    def call_tool(self, msg_id, name: str, arguments: dict, timeout: float = 180.0) -> tuple[dict, list[str]]:
        return self.request(msg_id, "tools/call", {"name": name, "arguments": arguments}, timeout=timeout)

    def kill(self):
        try:
            self.proc.kill()
        except Exception:
            pass

    def close(self, timeout: float = 5.0):
        try:
            if self.proc.stdin and not self.proc.stdin.closed:
                self.proc.stdin.close()
        except Exception:
            pass
        try:
            self.proc.wait(timeout=timeout)
        except Exception:
            self.kill()
            try:
                self.proc.wait(timeout=5.0)
            except Exception:
                pass


@contextlib.contextmanager
def mcp_client(mode: str = "local", extra_env: dict | None = None):
    c = MCPClient(mode, extra_env)
    try:
        yield c
    finally:
        c.close()


def _assert_rpc_lines(lines: list[str]) -> None:
    for line in lines:
        obj = json.loads(line)
        assert isinstance(obj, dict) and obj.get("jsonrpc") == "2.0"
        assert "id" in obj or "method" in obj


def test_initialize_handshake_and_protocol_fields():
    with mcp_client() as c:
        resp, lines = c.request(
            1, "initialize",
            {"protocolVersion": "2024-11-05", "capabilities": {}, "clientInfo": {"name": "pytest", "version": "1"}},
        )
        assert len(lines) == 1
        assert resp["jsonrpc"] == "2.0" and resp["id"] == 1
        r = resp["result"]
        assert r["protocolVersion"] == "2024-11-05"
        assert r["serverInfo"]["name"] == "photo-retouch-engine" and r["serverInfo"]["version"] == "0.1.0"
        assert r["capabilities"]["tools"] == {"listChanged": False}
        assert r["instructions"].startswith("AI 视觉大脑调色修图引擎")
        c.notify("notifications/initialized")
        pong, plines = c.request("ping-after-init", "ping")
        assert pong["result"] == {}
        # only the ping response line arrived; the notification produced ZERO replies
        assert len(plines) == 1
        assert all(json.loads(x).get("id") == "ping-after-init" for x in plines)


def test_protocol_version_2025_03_26_is_echoed():
    with mcp_client() as c:
        resp = c.initialize("2025-03-26", 7)
        assert resp["result"]["protocolVersion"] == "2025-03-26"


def test_tools_list_exactly_18_self_contained_schemas():
    with mcp_client() as c:
        c.initialize_full()
        resp, _lines = c.request(2, "tools/list")
        tools = resp["result"]["tools"]
        assert {t["name"] for t in tools} == EXPECTED_TOOLS
        assert len(tools) == 18
        blob = json.dumps(tools, ensure_ascii=False)
        assert "$ref" not in blob
        assert '"$defs"' not in blob
        for t in tools:
            assert t["inputSchema"]["type"] == "object"
            assert t["description"] and any("\u4e00" <= ch <= "\u9fff" for ch in t["description"])
            assert "properties" in t["inputSchema"]


def test_consecutive_notifications_produce_zero_reply():
    with mcp_client() as c:
        c.initialize_full()
        for i in range(5):
            c.notify(f"notifications/whatever_{i}", {"i": i})
        c.send({"jsonrpc": "2.0", "method": "custom/no_id_1"})
        c.send({"jsonrpc": "2.0", "method": "custom/no_id_2", "params": {}})
        resp, lines = c.request("ping_99", "ping")
        assert resp["result"] == {} and resp["id"] == "ping_99"
        assert len(lines) == 1  # no stdout before the ping reply


def test_invalid_json_line_returns_parse_error_and_recovers():
    with mcp_client() as c:
        c.initialize_full()
        c.send_raw("this is not json")
        first = json.loads(c.recv_line(30))
        assert first["jsonrpc"] == "2.0" and first["id"] is None
        assert first["error"]["code"] == -32700
        resp, _lines = c.request("after-bad-line", "ping")
        assert resp["result"] == {}


def test_unknown_method_and_unknown_tool():
    with mcp_client() as c:
        c.initialize_full()
        resp, _ = c.request(11, "foo/bar", {})
        assert resp["error"]["code"] == -32601 and "foo/bar" in resp["error"]["message"]
        resp2, _ = c.call_tool(12, "not_exist_tool", {})
        assert "error" not in resp2
        res = resp2["result"]
        assert res["isError"] is True
        sc = res["structuredContent"]
        assert sc["ok"] is False and sc["error"]["code"] == "unknown_command"
        assert set(sc["error"]["details"]["available_tools"]) == EXPECTED_TOOLS
        assert len(sc["error"]["details"]["available_tools"]) == 18


def test_protocol_level_argument_errors_vs_tool_level_errors():
    with mcp_client() as c:
        c.initialize_full()
        # arguments not an object -> JSON-RPC -32602 error response
        resp, _ = c.request(13, "tools/call", {"name": "schema_get", "arguments": "bad"})
        assert "error" in resp and resp["error"]["code"] == -32602
        # valid arguments, unknown command inside schema_get -> normal result with isError
        resp2, _ = c.call_tool(14, "schema_get", {"command": "definitely.not.a.command"})
        assert "error" not in resp2
        res = resp2["result"]
        assert res["isError"] is True
        assert res["structuredContent"]["ok"] is False
        # unknown top-level argument key -> tool-level unknown_param envelope (still JSON-RPC result)
        resp3, _ = c.call_tool(15, "schema_get", {"no_such_arg": 1})
        sc3 = resp3["result"]["structuredContent"]
        assert resp3["result"]["isError"] is True and sc3["error"]["code"] == "unknown_param"


def test_schema_get_and_engine_health_real_returns():
    with mcp_client() as c:
        c.initialize_full()
        resp, lines1 = c.call_tool(21, "schema_get", {})
        _assert_rpc_lines(lines1)
        sc = resp["result"]["structuredContent"]
        assert sc["ok"] is True
        assert len(sc["data"]["available_commands"]) == 31 and "color.apply" in sc["data"]["commands"]
        resp2, lines2 = c.call_tool(22, "engine_health", {"deep": False}, timeout=240.0)
        _assert_rpc_lines(lines2)
        env2 = resp2["result"]["structuredContent"]
        assert env2["ok"] is True
        assert env2["data"]["engine_version"] == "0.1.0"
        assert env2["data"]["external_modules_loaded"] is True
        assert env2["data"]["exiftool"]["ready"] is True


def test_real_retouch_stdout_isolation_every_line_is_jsonrpc(tmp_path):
    portrait = sf.portrait_img(tmp_path)
    with mcp_client() as c:
        c.initialize_full()
        resp, lines = c.call_tool(31, "project_open", {"source_path": str(portrait), "project_id": "p_mcp_pix", "max_working_side": 1000})
        _assert_rpc_lines(lines)
        env = resp["result"]["structuredContent"]
        assert env["ok"] is True, env
        resp, lines = c.call_tool(32, "project_get", {"project_id": "p_mcp_pix"})
        _assert_rpc_lines(lines)
        tok = resp["result"]["structuredContent"]["state"]["state_token"]
        resp, lines = c.call_tool(
            33, "portrait_retouch",
            {"project_id": "p_mcp_pix", "params": {}, "max_side": 1000, "expected_state_token": tok},
            timeout=300.0,
        )
        _assert_rpc_lines(lines)  # EVERY stdout line between the request and its response is valid JSON-RPC
        res = resp["result"]
        assert res["isError"] is False
        env = res["structuredContent"]
        assert env["ok"] is True, env.get("error")
        assert env["metrics"]["retouch_quality_gate"]["pass"] is True
        assert Path(env["artifacts"]["preview"]).is_file()
        assert Path(env["artifacts"]["detail"]).is_file()
        # ping to flush: nothing non-JSON is queued behind the pixel call
        pong, lines = c.request(34, "ping")
        _assert_rpc_lines(lines)
        assert pong["result"] == {}


def test_mcp_requires_expected_state_token(tmp_path):
    img = tmp_path / "tiny_mcp.png"
    Image.new("RGB", (96, 64), (110, 120, 130)).save(img)
    with mcp_client() as c:
        c.initialize_full()
        resp, _ = c.call_tool(41, "project_open", {"source_path": str(img), "project_id": "p_mcp_tok", "max_working_side": 128})
        env = resp["result"]["structuredContent"]
        assert env["ok"] is True, env.get("error")
        token = env["state"]["state_token"]
        resp, _ = c.call_tool(42, "project_set_scene", {"project_id": "p_mcp_tok", "scene": "outdoor"})
        sc = resp["result"]["structuredContent"]
        assert resp["result"]["isError"] is True and sc["error"]["code"] == "validation_error"
        resp, _ = c.call_tool(43, "project_set_scene", {"project_id": "p_mcp_tok", "scene": "outdoor", "expected_state_token": token})
        sc = resp["result"]["structuredContent"]
        assert sc["ok"] is True and sc["state"]["state_token"] != token
        resp, _ = c.call_tool(44, "project_set_scene", {"project_id": "p_mcp_tok", "scene": "indoor", "expected_state_token": token})
        sc = resp["result"]["structuredContent"]
        assert resp["result"]["isError"] is True and sc["error"]["code"] == "stale_state"


def test_mcp_batch_approve_cannot_skip_deliver(tmp_path):
    imgdir = tmp_path / "imgs"
    imgdir.mkdir()
    a = sf.portrait_array()
    Image.fromarray(a).save(imgdir / "out01.jpg", quality=95)
    Image.fromarray(np.clip(a.astype(np.int16) + 8, 0, 255).astype(np.uint8)).save(imgdir / "out02.jpg", quality=95)
    Image.fromarray(np.rot90(a, 2).copy()).save(imgdir / "in03.jpg", quality=95)
    Image.fromarray(sf.portrait_array(with_passerby=False)[:600, :800]).save(imgdir / "in04.jpg", quality=95)
    bdir = tmp_path / "mcp_batch"
    schemes = [
        {"id": "A", "name": "方案A 净白微粉", "preset_id": "porcelain_rosy", "contour_preset": "P5_自然曲线精修"},
        {"id": "B", "name": "方案B 元气粉白", "preset_id": "vital_cream_rosy", "contour_preset": "P5_自然曲线精修"},
    ]
    with mcp_client() as c:
        c.initialize_full()
        resp, _ = c.call_tool(
            51, "batch_propose",
            {"batch_dir": str(bdir), "input_dir": str(imgdir), "schemes": schemes,
             "scene_map": {"out01": "outdoor", "out02": "outdoor", "in03": "indoor", "in04": "indoor"},
             "max_working_side": 800, "preview_max_side": 800},
            timeout=420.0,
        )
        env = resp["result"]["structuredContent"]
        assert env["ok"] is True, env.get("error")
        assert (bdir / "preview-manifest.json").is_file()
        # skip deliver_previews -> approve must be blocked
        resp2, _ = c.call_tool(52, "batch_approve", {"batch_dir": str(bdir), "scheme_id": "A", "user_confirmation": "选 A"})
        sc2 = resp2["result"]["structuredContent"]
        assert resp2["result"]["isError"] is True
        assert sc2["error"]["code"] == "approval_required"
        assert json.loads((bdir / "job.json").read_text(encoding="utf-8"))["approved"] is False


def test_stdin_eof_after_initialize_exits_within_2s():
    c = MCPClient()
    try:
        c.initialize_full()
        t0 = time.time()
        c.proc.stdin.close()
        rc = c.proc.wait(timeout=2.0)
        assert rc == 0 and time.time() - t0 < 2.0
    finally:
        c.kill()


def test_stdin_eof_after_real_pixel_tool_exits_within_2s(tmp_path):
    img = tmp_path / "tiny_eof.png"
    Image.new("RGB", (64, 48), (80, 120, 150)).save(img)
    c = MCPClient()
    try:
        c.initialize_full()
        resp, _ = c.call_tool(61, "project_open", {"source_path": str(img), "project_id": "p_eof", "max_working_side": 96})
        assert resp["result"]["structuredContent"]["ok"] is True
        resp, _ = c.call_tool(62, "image_analyze", {"project_id": "p_eof"})
        assert resp["result"]["structuredContent"]["ok"] is True
        t0 = time.time()
        c.proc.stdin.close()
        rc = c.proc.wait(timeout=2.0)
        assert rc == 0 and time.time() - t0 < 2.0
    finally:
        c.kill()


def _free_port() -> int:
    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    port = s.getsockname()[1]
    s.close()
    return port


def _wait_health(port: int, timeout: float = 120.0) -> dict:
    deadline = time.time() + timeout
    while time.time() < deadline:
        try:
            with httpx.Client(trust_env=False, timeout=1.0) as hc:
                r = hc.get(f"http://127.0.0.1:{port}/health")
                if r.status_code == 200:
                    return r.json()
        except Exception:
            pass
        time.sleep(0.2)
    raise AssertionError("daemon did not become healthy")


def test_http_mode_forwards_to_running_daemon(tmp_path):
    port = _free_port()
    env = dict(os.environ)
    env["PYTHONPATH"] = str(SRC)
    env["PYTHONUTF8"] = "1"
    env["PYTHONDONTWRITEBYTECODE"] = "1"
    env["PHOTO_ENGINE_PORT"] = str(port)
    rt = runtime_dir()
    rt.mkdir(parents=True, exist_ok=True)
    log = open(rt / "http_mode_daemon.log", "ab")
    try:
        daemon = subprocess.Popen(
            [sys.executable, "-X", "utf8", "-m", "photo_engine.daemon.main", "--port", str(port)],
            cwd=str(REPO), env=env, stdin=subprocess.DEVNULL, stdout=log, stderr=log,
        )
    finally:
        log.close()
    try:
        _wait_health(port)
        token = (rt / "daemon.token").read_text(encoding="utf-8").strip()
        with mcp_client("http", extra_env={"PHOTO_ENGINE_PORT": str(port)}) as c:
            init = c.initialize_full()
            assert init["result"]["serverInfo"]["name"] == "photo-retouch-engine"
            resp, _ = c.request(71, "tools/list")
            assert len(resp["result"]["tools"]) == 18
            resp2, lines = c.call_tool(72, "schema_get", {"command": "color.apply"}, timeout=120.0)
            _assert_rpc_lines(lines)
            sc = resp2["result"]["structuredContent"]
            assert sc["ok"] is True and list(sc["data"]["commands"]) == ["color.apply"]
        try:
            with httpx.Client(trust_env=False, timeout=5.0) as hc:
                hc.post(f"http://127.0.0.1:{port}/v1/admin/shutdown", headers={"X-Photo-Engine-Token": token}, json={})
        except Exception:
            pass
        daemon.wait(timeout=12)
    finally:
        if daemon.poll() is None:
            daemon.kill()
            daemon.wait(timeout=5)


def test_no_bare_print_calls_in_engine_sources():
    root = SRC / "photo_engine"
    violations: list[str] = []
    allowed_files = {"cli.py", "mcp_stdio.py"}
    for py in sorted(root.rglob("*.py")):
        if py.name in allowed_files:
            continue
        tree = ast.parse(py.read_text(encoding="utf-8"), filename=str(py))
        for node in ast.walk(tree):
            if isinstance(node, ast.Call) and isinstance(node.func, ast.Name) and node.func.id == "print":
                has_stderr = any(
                    kw.arg == "file" and isinstance(kw.value, ast.Attribute) and kw.value.attr == "stderr"
                    for kw in node.keywords
                )
                if not has_stderr:
                    violations.append(f"{py.relative_to(root)}:{node.lineno}")
    assert violations == [], violations


# ------------------------------------------------------------------ P1-4: protocol negotiation + lossless legacy text


def test_protocol_version_unsupported_falls_back_to_default():
    with mcp_client() as c:
        for i, proto in enumerate(("2025-11-25", "1999-01-01", "garbage", "")):
            resp = c.initialize(proto, f"unknown-{i}")
            assert resp["result"]["protocolVersion"] == "2024-11-05", proto
        # Still echo every version we actually implement.
        for i, proto in enumerate(("2024-11-05", "2025-03-26")):
            resp = c.initialize(proto, f"supported-{i}")
            assert resp["result"]["protocolVersion"] == proto


def _oversize_envelope() -> dict:
    huge = "x" * 50000
    return {
        "ok": True,
        "command": "color.apply",
        "engine_version": "0.1.0",
        "state": {"project_id": "p_big", "state_token": "tok-123", "revision": 4, "branch": "main",
                  "batch_id": None, "batch_status": None},
        "data": {"project_id": "p_big", "planned_grade": {"temperature": 0.1}},
        "error": None,
        "warnings": ["warn-a", "warn-b"],
        "clamped": [{"key": "strength", "requested": 1.5, "applied": 1.0}],
        "artifacts": {"preview": "C:/tmp/p_big/previews/preview_x.jpg", "comparison": None},
        "metrics": {
            "color_quality_gate": {"pass": True, "detail": huge,
                                   "checks": [{"name": "skin", "pass": True}, {"name": "overall", "pass": False}]},
            "snow_report": {"enabled": True, "skipped": False, "reason": None, "pass": True,
                            "counts": {"particles": 42}, "blob": huge},
            "exif_report": {"ok": True, "orientation_out": 1, "gps_ok": True, "failed_checks": [],
                            "exif_sample": [{"tag": i, "value": huge} for i in range(5)]},
            "pipeline": {"version": "photo-engine-pipeline-v2", "nested": {"deep_gate": False}},
            "boundary_residue": {"level": "ok", "suspected": False, "inner_p95": 9.0, "blob": huge},
            "blob_text": huge,
            "list_of_things": [{"ok": True, "name": "a"}, {"ok": False, "name": "b"}],
        },
    }


def test_large_envelope_legacy_protocol_text_keeps_all_decision_fields_and_full_report_path(tmp_path, monkeypatch):
    from photo_engine import mcp_stdio as ms

    projects = tmp_path / "projects"
    previews = projects / "p_big" / "previews"
    previews.mkdir(parents=True)
    monkeypatch.setenv("PHOTO_ENGINE_PROJECTS_DIR", str(projects))
    env = _oversize_envelope()
    full = json.dumps(env, ensure_ascii=False)
    assert len(full) > ms.CONTENT_TEXT_LIMIT

    # Simulate a 2024-11-05 session calling a tool whose envelope is too big for one text block.
    init = ms.handle_request({"jsonrpc": "2.0", "id": 1, "method": "initialize",
                              "params": {"protocolVersion": "2024-11-05", "capabilities": {}, "clientInfo": {"name": "t", "version": "1"}}})
    assert init["result"]["protocolVersion"] == "2024-11-05"
    monkeypatch.setattr(ms, "execute_tool", lambda name, arguments, mode: env)
    resp = ms.handle_request({"jsonrpc": "2.0", "id": 2, "method": "tools/call",
                              "params": {"name": "color_apply", "arguments": {}}}, "local")
    result = resp["result"]
    assert result["isError"] is False
    text = result["content"][0]["text"]
    assert len(text) < ms.CONTENT_TEXT_LIMIT, len(text)
    assert ("x" * 1000) not in text, "huge metric payload must not leak into the compact text"
    parsed = json.loads(text)
    # Critical fields survive in full.
    assert parsed["ok"] is True and parsed["command"] == "color.apply" and parsed["engine_version"] == "0.1.0"
    assert parsed["state"] == env["state"] and parsed["state"]["state_token"] == "tok-123"
    assert "error" in parsed and parsed["error"] is None
    assert parsed["warnings"] == ["warn-a", "warn-b"]
    assert parsed["clamped"] == env["clamped"]
    assert parsed["artifacts"] == env["artifacts"]
    assert parsed["data"] == env["data"]
    # Every gate/pass boolean survives, both in gate subtrees and as dotted paths.
    cm = parsed["metrics"]
    assert cm["color_quality_gate"]["pass"] is True
    assert [c["pass"] for c in cm["color_quality_gate"]["checks"]] == [True, False]
    assert cm["snow_report"]["enabled"] is True and cm["snow_report"]["skipped"] is False
    assert cm["snow_report"]["pass"] is True and cm["snow_report"]["counts"] == {"particles": 42}
    assert cm["exif_report"]["ok"] is True and cm["exif_report"]["gps_ok"] is True
    assert cm["exif_report"]["orientation_out"] == 1 and cm["exif_report"]["failed_checks"] == []
    assert cm["pipeline"]["nested"]["deep_gate"] is False
    assert cm["boundary_residue"]["level"] == "ok" and cm["boundary_residue"]["suspected"] is False
    b = cm["booleans"]
    assert b["color_quality_gate.pass"] is True
    assert b["color_quality_gate.checks[1].pass"] is False
    assert b["snow_report.enabled"] is True and b["snow_report.skipped"] is False
    assert b["exif_report.ok"] is True and b["exif_report.gps_ok"] is True
    assert b["pipeline.nested.deep_gate"] is False
    assert b["boundary_residue.suspected"] is False
    assert b["list_of_things[0].ok"] is True and b["list_of_things[1].ok"] is False
    # The full envelope is written beside project previews, and structuredContent stays complete.
    frp = Path(parsed["full_report_path"])
    assert frp.is_file() and frp.parent == previews.resolve()
    assert json.loads(frp.read_text(encoding="utf-8")) == env
    assert result["structuredContent"] == env
    assert "blob_text" not in cm

    # Batch calls (no project_id) put the full report in the batch's previews dir.
    bdir = tmp_path / "batch_x"
    (bdir / "proposal-previews").mkdir(parents=True)
    benv = dict(env)
    benv["state"] = {"project_id": None, "batch_id": "b_x", "batch_status": "awaiting_selection", "batch_id_distinct": True}
    benv["data"] = {"batch_dir": str(bdir)}
    btext = ms.content_text(benv)
    bp = Path(json.loads(btext)["full_report_path"])
    assert bp.is_file() and bp.parent == (bdir / "proposal-previews").resolve()
