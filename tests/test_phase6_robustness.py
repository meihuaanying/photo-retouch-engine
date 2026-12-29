"""Robustness of the Phase 6 audit: lexical path comparison + per-check exception isolation."""
from __future__ import annotations

import importlib.util
import json
import os
import subprocess
import uuid
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[1]
PHASE6 = REPO / "scripts" / "verify" / "phase6_check.py"


def _load_phase6():
    """Load a fresh module instance so module-level CHECKS cannot leak between tests."""
    spec = importlib.util.spec_from_file_location(f"phase6_check_under_test_{uuid.uuid4().hex}", PHASE6)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def _current_head() -> str:
    cp = subprocess.run(["git", "-C", str(REPO), "rev-parse", "HEAD"], capture_output=True, text=True)
    assert cp.returncode == 0
    return cp.stdout.strip()


def _fake_junit(tmp_path: Path, tests: int = 169) -> Path:
    junit = tmp_path / "pytest_junit.xml"
    cases = "".join(f'<testcase classname="fake" name="test_{i}" time="0.001"/>' for i in range(tests))
    junit.write_text(
        f'<testsuites><testsuite name="pytest" tests="{tests}" failures="0" errors="0" '
        f'skipped="0" time="1.0" timestamp="2026-12-27T20:00:00">{cases}</testsuite></testsuites>',
        encoding="utf-8")
    return junit


def _fake_sidecar(tmp_path: Path, junit: Path, head: str | None = None) -> Path:
    sidecar = tmp_path / "pytest_junit.head.json"
    sidecar.write_text(json.dumps({
        "head": head or _current_head(), "junit_xml": str(junit), "returncode": 0,
        "command": ["pytest", f"--junitxml={junit}"], "finished_at": "2026-12-27T20:00:01+08:00",
    }, ensure_ascii=False), encoding="utf-8")
    return sidecar


def _assert_full_result_shape(mod, result: dict) -> None:
    assert set(result) == set(mod.RESULT_KEYS)
    assert set(result["checks"]) == set(mod.EXPECTED_CHECKS)
    assert isinstance(result["failed_checks"], list)
    assert result["failed_checks"] == sorted(k for k, v in result["checks"].items() if not v.get("pass"))
    assert not any(v.get("error") == "check_not_executed" for v in result["checks"].values())


def test_phase6_completes_all_checks_when_Path_resolve_raises(tmp_path, monkeypatch):
    """Simulate this machine's NTFS WinError-0 failure for Path.resolve()."""
    mod = _load_phase6()
    junit = _fake_junit(tmp_path, 169)
    sidecar = _fake_sidecar(tmp_path, junit)
    monkeypatch.setattr(mod, "_collect_count", lambda: 169)

    def _boom(self, *args, **kwargs):
        raise OSError(22, "simulated GetFinalPathNameByHandleW failure")

    monkeypatch.setattr(Path, "resolve", _boom)
    result = mod.run(junit_path=junit, head_json_path=sidecar)

    _assert_full_result_shape(mod, result)
    checks = result["checks"]
    assert checks["junit_head_sidecar_valid"]["pass"] is True
    assert checks["junit_head_sidecar_valid"]["junit_matches"] is True
    assert checks["junit_head_matches_git_head"]["pass"] is True
    assert checks["decisions_has_phase6_record"]["pass"] is True
    assert checks["pytest_collection_count_at_least_125"]["pass"] is True
    assert checks["junit_tests_count_matches_collection"]["pass"] is True
    assert checks["full_pytest_passed"]["pass"] is True
    # the full run reached the last two protection-floor checks after the raise was armed
    assert checks["protected_directories_include_defaults"]["pass"] is True
    assert checks["protected_directories_cannot_be_cleared_by_env"]["pass"] is True


def test_phase6_continues_after_collect_count_exception(tmp_path, monkeypatch):
    mod = _load_phase6()
    junit = _fake_junit(tmp_path, 169)
    sidecar = _fake_sidecar(tmp_path, junit)

    def _boom():
        raise RuntimeError("simulated collect-only failure")

    monkeypatch.setattr(mod, "_collect_count", _boom)
    result = mod.run(junit_path=junit, head_json_path=sidecar)

    _assert_full_result_shape(mod, result)
    failed = result["checks"]["pytest_collection_count_at_least_125"]
    assert failed["pass"] is False and "simulated collect-only failure" in failed.get("error", "")
    # the checks after the failed block still ran and were recorded
    assert result["checks"]["junit_evidence_file_exists"]["pass"] is True
    assert result["checks"]["junit_head_sidecar_valid"]["pass"] is True
    assert result["checks"]["protected_directories_include_defaults"]["pass"] is True
    assert "pytest_collection_count_at_least_125" in result["failed_checks"]
    assert result["pass"] is False


def test_check_helper_turns_any_exception_into_failed_check():
    mod = _load_phase6()

    def bad():
        raise ValueError("synthetic check failure")

    ok = mod._check("some_check", bad)
    assert ok is False
    assert mod.CHECKS["some_check"]["pass"] is False
    assert "synthetic check failure" in mod.CHECKS["some_check"]["error"]
    # a following check still runs normally
    assert mod._check("next_check", lambda: (True, {"value": 1})) is True
    assert mod.CHECKS["next_check"] == {"pass": True, "value": 1}


def test_main_fatal_fallback_prints_full_schema_single_json_line(monkeypatch, capsys):
    mod = _load_phase6()

    def _explode(*args, **kwargs):
        raise RuntimeError("simulated run() explosion")

    monkeypatch.setattr(mod, "run", _explode)
    rc = mod.main(["--junit-xml", str(Path(os.environ.get("TEMP", ".")) / "nope.xml")])
    captured = capsys.readouterr()
    lines = [ln for ln in captured.out.splitlines() if ln.strip()]
    assert rc == 1
    assert len(lines) == 1
    result = json.loads(lines[0])
    assert set(result) == set(mod.RESULT_KEYS)
    assert result["pass"] is False
    assert result["error"] and "simulated run() explosion" in result["error"]
    assert isinstance(result["checks"], dict) and result["checks"]
    assert set(result["checks"]) == set(mod.EXPECTED_CHECKS)
    assert isinstance(result["failed_checks"], list) and result["failed_checks"]
    assert result["failed_checks"] == sorted(k for k, v in result["checks"].items() if not v.get("pass"))
    assert "simulated run() explosion" in captured.err  # traceback goes to stderr only
    # every required top-level section is present with a usable shape
    for key in ("phase", "generated_at", "repo", "git", "baseline", "pytest_junit",
                "external_new_p5_py", "runtime_files", "summary"):
        assert key in result
    assert isinstance(result["git"], dict) and isinstance(result["baseline"], dict)
    assert isinstance(result["pytest_junit"], dict) and isinstance(result["runtime_files"], list)


def test_norm_path_is_lexical_and_does_not_call_resolve(monkeypatch, tmp_path):
    mod = _load_phase6()

    def _boom(self, *args, **kwargs):
        raise OSError(22, "resolve must not be used")

    monkeypatch.setattr(Path, "resolve", _boom)
    p = tmp_path / "sub" / ".." / "junit.xml"
    got = mod._norm_path(p)
    expected = os.path.normcase(os.path.normpath(os.path.abspath(str(p))))
    assert got == expected
    assert mod._norm_path("") == ""
    assert mod._norm_path(None) == ""
