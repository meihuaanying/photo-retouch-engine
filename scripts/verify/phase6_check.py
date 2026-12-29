#!/usr/bin/env python3
"""Phase 6 final machine audit.

Evidence policy (revised after the user's P1-3 review, documented in docs/DECISIONS.md D-022):

* The read-only external directory baseline is read ONLY from the git-tracked
  ``docs/integrity_baseline.json`` - never from the gitignored ``scratch/`` directory.
  It carries the untouched 124-file rev1 snapshot, the 125-file rev2 snapshot and the
  user-acknowledged external delta (both rev1 and rev2 digests).
* Hard gates cover deterministic facts: every baseline file exists with identical sha256
  and mtime_ns, the SKILL_ROOT collected set is exactly the rev2 set, and no new .pyc
  appeared in either external directory.  Top-level P5_DIR .py files added after rev2 by
  the concurrent external session are reported as informational ``external_new_p5_py``
  only (dynamic, never pass/fail).
* The full-suite evidence is the pytest-generated ``--junitxml`` report plus the HEAD
  sidecar written by scripts/verify/run_full_pytest.py.  The old hand-written
  ``scratch/pytest_full_summary.json`` is NOT read.

Robustness (added after the 2026-12-27 external review): path comparisons never call
``Path.resolve()`` (on this machine NTFS can raise ``OSError: [WinError 0]`` even for an
existing report file).  Every check runs under its own ``try/except``; a failure is
recorded and the remaining checks still run.  ``main()`` always emits one JSON line with
the full result schema, even after an unexpected exception.

Usage:
    python scripts/verify/run_full_pytest.py            # writes scratch/pytest_junit.xml + .head.json
    python scripts/verify/phase6_check.py [--junit-xml PATH] [--head-json PATH]

Prints a single-line JSON summary; exit 0 iff all checks pass.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import subprocess
import sys
import traceback
import xml.etree.ElementTree as ET
from datetime import datetime, timezone
from pathlib import Path

REPO = Path(os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "..")))
SRC = REPO / "src"
if str(SRC) not in sys.path:
    sys.path.insert(0, str(SRC))

BASELINE_REL = "docs/integrity_baseline.json"
DEFAULT_JUNIT = REPO / "scratch" / "pytest_junit.xml"
DEFAULT_HEAD_JSON = REPO / "scratch" / "pytest_junit.head.json"
MIN_TESTS = 125

CHECKS: dict[str, dict] = {}

EXPECTED_CHECKS: tuple[str, ...] = (
    "baseline_file_is_git_tracked",
    "baseline_file_valid",
    "baseline_contains_rev1_124_rev2_125",
    "baseline_acknowledged_delta_matches_revisions",
    "baseline_files_all_exist",
    "baseline_files_sha256_unchanged",
    "baseline_files_mtime_ns_unchanged",
    "baseline_files_fully_matched",
    "skill_root_fileset_exactly_equal_baseline",
    "skill_pycache_unchanged",
    "p5_pycache_unchanged",
    "p5_baseline_top_py_all_present",
    "no_gui_imports",
    "protected_path_literals_only_in_allowlist",
    "protected_path_allowlisted_files_exist",
    "git_toplevel_is_repo",
    "no_unrelated_repo_siblings",
    "schema_snapshot_matches_runtime",
    "git_status_clean",
    "git_history_has_phase_commits",
    "git_branch_main_and_head",
    "license_mit",
    "production_runtime_no_daemon_json",
    "no_leftover_engine_processes",
    "no_engine_listening_ports",
    "pytest_collection_count_at_least_125",
    "junit_evidence_parseable",
    "junit_evidence_file_exists",
    "full_pytest_passed",
    "junit_tests_count_matches_collection",
    "junit_testcase_elements_match_tests_attr",
    "junit_head_sidecar_valid",
    "junit_head_matches_git_head",
    "decisions_has_phase6_record",
    "protected_directories_include_defaults",
    "protected_directories_cannot_be_cleared_by_env",
)

RESULT_KEYS: frozenset[str] = frozenset({
    "phase", "pass", "generated_at", "repo", "git", "baseline", "external_new_p5_py",
    "external_new_p5_py_note", "pytest_junit", "runtime_files", "checks", "failed_checks",
    "summary", "error",
})

_PROTECTED_ENV_CHILD = r'''
import json, os, sys
from photo_engine import paths

data = json.loads(sys.stdin.read())
probes = data["probes"]
defaults = data["defaults"]
extra = data.get("extra") or ""
failures = []

for probe in probes:
    try:
        paths.assert_path_not_protected(probe)
    except Exception as exc:
        if getattr(exc, "code", None) != "protected_path":
            failures.append({"probe": probe, "error": repr(exc)})
    else:
        failures.append({"probe": probe, "error": "not_rejected"})

cfg = {"engine": {"security": {"protected_directories": [], "extra_protected_directories": []}}}
have = {paths._norm(p) for p in paths.get_protected_directories(cfg)}
missing = [d for d in defaults if paths._norm(d) not in have]
if missing:
    failures.append({"cfg_dict": "lost_defaults", "missing_count": len(missing)})

if extra:
    probe = os.path.join(extra, "__phase6_nonexistent_probe__.jpg")
    try:
        paths.assert_path_not_protected(probe)
    except Exception as exc:
        if getattr(exc, "code", None) != "protected_path":
            failures.append({"probe": probe, "error": repr(exc)})
    else:
        failures.append({"probe": probe, "error": "not_rejected"})

print(json.dumps({"ok": not failures, "probe_count": len(probes), "failures": failures}))
'''


def chk(name: str, ok: bool, **detail) -> bool:
    CHECKS[name] = {"pass": bool(ok), **detail}
    return bool(ok)


def _check(name: str, func) -> bool:
    """Run one named check under its own exception boundary and always record it."""
    try:
        result = func()
        if isinstance(result, tuple) and len(result) == 2:
            ok, detail = result
        else:
            ok, detail = result, {}
        if detail is None:
            detail = {}
        if not isinstance(detail, dict):
            detail = {"detail": detail}
        return chk(name, bool(ok), **detail)
    except Exception as exc:  # noqa: BLE001 - a broken check must fail, not abort the audit
        CHECKS[name] = {"pass": False, "error": repr(exc)}
        return False


def _finalize_checks() -> None:
    """Any expected check that was never written (crash/early exit) is a FAILURE, never absent."""
    for name in EXPECTED_CHECKS:
        CHECKS.setdefault(name, {"pass": False, "error": "check_not_executed"})


def _sha256(path: Path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def _git(*args: str) -> subprocess.CompletedProcess:
    return subprocess.run(
        ["git", "-C", str(REPO), *args],
        capture_output=True, text=True, encoding="utf-8", errors="replace",
    )


def _norm_path(path) -> str:
    """Canonical lexical absolute path.  Never calls Path.resolve()."""
    try:
        raw = os.fspath(path)
    except TypeError:
        return ""
    if isinstance(raw, bytes):
        raw = os.fsdecode(raw)
    if not raw:
        return ""
    try:
        return os.path.normcase(os.path.normpath(os.path.abspath(raw)))
    except OSError:
        # Pure string fallback (e.g. cwd inaccessible); still safe for comparisons.
        return os.path.normcase(os.path.normpath(raw.replace("/", os.sep)))


def _as_dict(value) -> dict:
    return value if isinstance(value, dict) else {}


def _collect_external(skill_root: Path, p5_dir: Path) -> tuple[dict[str, list[str]], dict[str, dict]]:
    """Enumerate exactly the Phase-0 scope: SKILL.md, references/*.md, scripts/*.py + pycache;
    P5_DIR TOP-LEVEL *.py + P5_DIR/__pycache__/*.pyc. Never recurses into photo subdirs."""
    groups: dict[str, list[str]] = {
        "skill_scripts_py": [],
        "skill_pycache_pyc": [],
        "p5_top_py": [],
        "p5_pycache_pyc": [],
    }
    files: dict[str, dict] = {}

    def add(p: Path, group: str | None = None) -> None:
        if p.is_file():
            st = p.stat()
            files[str(p)] = {"sha256": _sha256(p), "mtime_ns": int(st.st_mtime_ns)}
            if group:
                groups[group].append(p.name)

    add(skill_root / "SKILL.md")
    refs = skill_root / "references"
    if refs.is_dir():
        for p in sorted(refs.glob("*.md")):
            add(p)
    scripts = skill_root / "scripts"
    if scripts.is_dir():
        for p in sorted(scripts.glob("*.py")):
            add(p, "skill_scripts_py")
        pc = scripts / "__pycache__"
        if pc.is_dir():
            for p in sorted(pc.glob("*.pyc")):
                add(p, "skill_pycache_pyc")
    # P5_DIR TOP-LEVEL *.py only - never recurse into the formal photo subdirectories.
    for p in sorted(x for x in p5_dir.iterdir() if x.is_file() and x.suffix == ".py"):
        add(p, "p5_top_py")
    p5pc = p5_dir / "__pycache__"
    if p5pc.is_dir():
        for p in sorted(p5pc.glob("*.pyc")):
            add(p, "p5_pycache_pyc")
    return {k: sorted(v) for k, v in groups.items()}, files


def _parse_junit(junit_path: Path) -> dict:
    """Return the summed tests/failures/errors/skipped counts from a pytest --junitxml file."""
    root = ET.parse(junit_path).getroot()
    if root.tag == "testsuite":
        suites = [root]
    elif root.tag == "testsuites":
        suites = list(root.findall("testsuite"))
    else:  # defensive: any testsuite descendants
        suites = list(root.iter("testsuite"))
    counts = {"tests": 0, "failures": 0, "errors": 0, "skipped": 0, "time": 0.0, "suites": len(suites)}
    for s in suites:
        for k in ("tests", "failures", "errors", "skipped"):
            counts[k] += int(s.attrib.get(k, 0))
        counts["time"] += float(s.attrib.get("time", 0.0) or 0.0)
    counts["passed"] = counts["tests"] - counts["failures"] - counts["errors"] - counts["skipped"]
    counts["name"] = root.attrib.get("name", suites[0].attrib.get("name", "") if suites else "")
    counts["timestamp"] = root.attrib.get("timestamp", suites[0].attrib.get("timestamp", "") if suites else "")
    counts["testcase_count"] = sum(1 for _ in root.iter("testcase"))
    return counts


def _collect_count() -> int | None:
    env = {**os.environ, "PYTHONPATH": str(SRC), "PYTHONUTF8": "1",
           "PYTHONDONTWRITEBYTECODE": "1", "PHOTO_CPU": "1"}
    collect = subprocess.run(
        [sys.executable, "-X", "utf8", "-m", "pytest", "-p", "no:cacheprovider", "tests",
         "--collect-only", "-q"],
        capture_output=True, text=True, encoding="utf-8", errors="replace", cwd=str(REPO),
        env=env, timeout=300,
    )
    for line in reversed(collect.stdout.splitlines()):
        m = re.search(r"(\d+)\s+tests?\s+collected", line)
        if m:
            return int(m.group(1))
        m2 = re.match(r"^(\d+)\s+test", line.strip())
        if m2:
            return int(m2.group(1))
    return None


def _default_protection_settings() -> tuple[list[str], str]:
    """Direct read of configs/default.yaml (the immutable protection floor)."""
    import yaml

    data = yaml.safe_load((REPO / "configs" / "default.yaml").read_text(encoding="utf-8")) or {}
    engine = _as_dict(data).get("engine")
    engine = engine if isinstance(engine, dict) else {}
    security = engine.get("security")
    security = security if isinstance(security, dict) else {}
    dirs: list[str] = []
    for key in ("protected_directories", "extra_protected_directories"):
        value = security.get(key)
        if isinstance(value, list):
            dirs.extend(item for item in value if isinstance(item, str) and item.strip())
    pgr = engine.get("pgr_scripts_dir")
    return dirs, pgr if isinstance(pgr, str) and pgr.strip() else ""


def run(junit_path: Path | None = None, head_json_path: Path | None = None) -> dict:
    CHECKS.clear()
    junit_path = Path(junit_path) if junit_path else DEFAULT_JUNIT
    head_json_path = Path(head_json_path) if head_json_path else DEFAULT_HEAD_JSON
    state: dict = {
        "base": None, "base_error": None, "scan": None, "scan_error": None,
        "external": None, "external_error": None, "cur_groups": {}, "cur_files": {},
        "rev2_files": {}, "base_groups": {}, "external_new": [],
        "junit": None, "junit_error": None, "collected": None, "collect_error": None,
        "leftover": None, "leftover_error": None, "runtime_files": [],
        "junit_path": junit_path, "head_json_path": head_json_path, "fatal_error": None,
    }
    base_path = REPO / BASELINE_REL

    # ------------------------------------------------------------ 1) git-tracked integrity baseline
    def c_baseline_tracked():
        cp = _git("ls-files", "--error-unmatch", BASELINE_REL)
        tracked = cp.returncode == 0
        exists = base_path.is_file()
        return tracked and exists, {"path": BASELINE_REL, "tracked": tracked, "exists": exists}

    _check("baseline_file_is_git_tracked", c_baseline_tracked)

    try:
        if not base_path.is_file():
            state["base_error"] = FileNotFoundError(f"tracked baseline file missing: {base_path}")
        else:
            loaded = json.loads(base_path.read_text(encoding="utf-8"))
            if not isinstance(loaded, dict):
                raise ValueError("baseline json must be an object")
            state["base"] = loaded
    except Exception as exc:  # noqa: BLE001
        state["base_error"] = exc

    def _need_base():
        if state.get("base_error") is not None:
            raise state["base_error"]
        base = state.get("base")
        if base is None:
            raise RuntimeError("baseline unavailable")
        return base

    def _need_revs():
        base = _need_base()
        revs = base.get("revisions")
        if not isinstance(revs, dict):
            raise ValueError("baseline.revisions missing or not an object")
        rev1, rev2 = revs.get("1"), revs.get("2")
        if not isinstance(rev1, dict) or not isinstance(rev2, dict):
            raise ValueError("baseline revisions 1/2 missing or not objects")
        return rev1, rev2

    def _need_rev2_files():
        _rev1, rev2 = _need_revs()
        files = rev2.get("files")
        if not isinstance(files, dict):
            raise ValueError("baseline rev2 files missing or not an object")
        return files

    def c_contains():
        rev1, rev2 = _need_revs()
        base = _need_base()
        rev1_files, rev2_files = rev1.get("files"), rev2.get("files")
        if not isinstance(rev1_files, dict) or not isinstance(rev2_files, dict):
            raise ValueError("baseline revision files missing or not objects")
        rev1_ok = len(rev1_files) == 124
        rev2_ok = len(rev2_files) == 125 and int(base.get("baseline_revision", 0)) == 2
        return rev1_ok and rev2_ok, {
            "rev1_files": len(rev1_files), "rev2_files": len(rev2_files),
            "baseline_revision": base.get("baseline_revision"),
            "rev1_created_at": rev1.get("created_at"), "rev2_created_at": rev2.get("created_at"),
            "rev2_has_reason": bool(rev2.get("rebaseline_reason")),
        }

    _check("baseline_contains_rev1_124_rev2_125", c_contains)

    def c_valid():
        base = _need_base()
        rev2_files = _need_rev2_files()
        ok = (bool(str(base.get("skill_root") or "").strip())
              and bool(str(base.get("p5_dir") or "").strip())
              and len(rev2_files) == 125 and int(base.get("baseline_revision", 0)) == 2)
        return ok, {"skill_root": base.get("skill_root"), "p5_dir": base.get("p5_dir"),
                    "baseline_revision": base.get("baseline_revision")}

    _check("baseline_file_valid", c_valid)

    def c_ack_delta():
        rev1_files = _need_revs()[0].get("files")
        rev2_files = _need_rev2_files()
        base = _need_base()
        ack = base.get("user_acknowledged_external_delta") or {}
        if not isinstance(rev1_files, dict) or not isinstance(ack, dict):
            raise ValueError("rev1 files or acknowledged delta malformed")
        added = {e["path"]: e for e in (ack.get("added") or [])}
        modified = {e["path"]: e for e in (ack.get("modified") or [])}
        rev1_to_rev2_added = sorted(set(rev2_files) - set(rev1_files))
        rev1_to_rev2_modified = sorted(k for k in set(rev1_files) & set(rev2_files) if rev1_files[k] != rev2_files[k])
        rev2_removed = sorted(set(rev1_files) - set(rev2_files))
        ok = not rev2_removed and rev1_to_rev2_added == sorted(added) and rev1_to_rev2_modified == sorted(modified)
        for path in rev1_to_rev2_added:
            e = added.get(path, {})
            ok = ok and e.get("rev1") is None and e.get("rev2") == rev2_files[path]
        for path in rev1_to_rev2_modified:
            e = modified.get(path, {})
            ok = ok and e.get("rev1") == rev1_files[path] and e.get("rev2") == rev2_files[path]
        return ok, {"added_count": len(rev1_to_rev2_added), "modified_count": len(rev1_to_rev2_modified),
                    "added": [Path(p).name for p in rev1_to_rev2_added],
                    "modified": [Path(p).name for p in rev1_to_rev2_modified]}

    _check("baseline_acknowledged_delta_matches_revisions", c_ack_delta)

    # ------------------------------------------------------------ 2) hard gates: every baseline file identical
    try:
        rev2_files = _need_rev2_files()
        state["rev2_files"] = rev2_files
        _rev1, rev2 = _need_revs()
        state["base_groups"] = {k: list(v) for k, v in (rev2.get("groups") or {}).items()}
        missing, sha_changed, mtime_changed, matched = [], [], [], 0
        for path, meta in rev2_files.items():
            p = Path(path)
            if not p.is_file():
                missing.append(path)
                continue
            if _sha256(p) != meta.get("sha256"):
                sha_changed.append(path)
                continue
            if int(p.stat().st_mtime_ns) != int(meta.get("mtime_ns", -1)):
                mtime_changed.append(path)
                continue
            matched += 1
        state["scan"] = {"missing": missing, "sha_changed": sha_changed,
                         "mtime_changed": mtime_changed, "matched": matched}
    except Exception as exc:  # noqa: BLE001
        state["scan_error"] = exc

    def _need_scan():
        if state.get("scan_error") is not None:
            raise state["scan_error"]
        scan = state.get("scan")
        if not isinstance(scan, dict):
            raise RuntimeError("baseline scan unavailable")
        return scan

    _check("baseline_files_all_exist", lambda: (not _need_scan()["missing"], {
        "missing_count": len(_need_scan()["missing"]), "missing": _need_scan()["missing"][:20]}))
    _check("baseline_files_sha256_unchanged", lambda: (not _need_scan()["sha_changed"], {
        "changed_count": len(_need_scan()["sha_changed"]), "changed": _need_scan()["sha_changed"][:20]}))
    _check("baseline_files_mtime_ns_unchanged", lambda: (not _need_scan()["mtime_changed"], {
        "changed_count": len(_need_scan()["mtime_changed"]), "changed": _need_scan()["mtime_changed"][:20]}))
    _check("baseline_files_fully_matched", lambda: (
        _need_scan()["matched"] == len(state.get("rev2_files") or {}),
        {"matched": _need_scan()["matched"], "total": len(state.get("rev2_files") or {})}))

    try:
        base = _need_base()
        raw_skill = str(base.get("skill_root") or "").strip()
        raw_p5 = str(base.get("p5_dir") or "").strip()
        if not raw_skill or not raw_p5:
            raise ValueError("baseline skill_root/p5_dir missing")
        skill_root, p5_dir = Path(raw_skill), Path(raw_p5)
        groups, files = _collect_external(skill_root, p5_dir)
        state["external"] = {"skill_root": skill_root, "p5_dir": p5_dir, "groups": groups, "files": files}
        state["cur_groups"] = groups
        state["cur_files"] = files
        state["external_new"] = sorted(set(groups.get("p5_top_py", [])) - set(state.get("base_groups", {}).get("p5_top_py", [])))
    except Exception as exc:  # noqa: BLE001
        state["external_error"] = exc

    def _need_external():
        if state.get("external_error") is not None:
            raise state["external_error"]
        ext = state.get("external")
        if not isinstance(ext, dict):
            raise RuntimeError("external directory scan unavailable")
        return ext

    def c_skill_set():
        ext = _need_external()
        prefix = str(ext["skill_root"]) + os.sep
        rev2_files = state.get("rev2_files") or {}
        base_skill_paths = {p for p in rev2_files if p.startswith(prefix)}
        cur_skill_paths = {p for p in ext["files"] if p.startswith(prefix)}
        return cur_skill_paths == base_skill_paths, {
            "baseline": len(base_skill_paths), "current": len(cur_skill_paths),
            "new": sorted(Path(p).name for p in cur_skill_paths - base_skill_paths),
            "missing": sorted(Path(p).name for p in base_skill_paths - cur_skill_paths)}

    _check("skill_root_fileset_exactly_equal_baseline", c_skill_set)
    _check("skill_pycache_unchanged", lambda: (
        state.get("cur_groups", {}).get("skill_pycache_pyc", []) == state.get("base_groups", {}).get("skill_pycache_pyc", []),
        {"count": len(state.get("cur_groups", {}).get("skill_pycache_pyc", [])),
         "new": sorted(set(state.get("cur_groups", {}).get("skill_pycache_pyc", [])) - set(state.get("base_groups", {}).get("skill_pycache_pyc", [])))}))
    _check("p5_pycache_unchanged", lambda: (
        state.get("cur_groups", {}).get("p5_pycache_pyc", []) == state.get("base_groups", {}).get("p5_pycache_pyc", []),
        {"count": len(state.get("cur_groups", {}).get("p5_pycache_pyc", [])),
         "new": sorted(set(state.get("cur_groups", {}).get("p5_pycache_pyc", [])) - set(state.get("base_groups", {}).get("p5_pycache_pyc", [])))}))

    def c_p5_present():
        _need_external()
        scan = _need_scan()
        base_p5_missing = sorted(set(state.get("rev2_files") or {}) - set(state.get("cur_files") or {})
                                 - set(scan["sha_changed"]) - set(scan["mtime_changed"]))
        return not base_p5_missing, {"missing": base_p5_missing[:20], "missing_count": len(base_p5_missing)}

    _check("p5_baseline_top_py_all_present", c_p5_present)

    # ------------------------------------------------------------ 3) static red lines
    def c_no_gui():
        forbidden_imports = []
        for d in (SRC, REPO / "tests", REPO / "skills", REPO / "scripts"):
            if not d.is_dir():
                continue
            for py in sorted(d.rglob("*.py")):
                try:
                    text = py.read_text(encoding="utf-8", errors="replace")
                except OSError:
                    continue
                for i, line in enumerate(text.splitlines(), 1):
                    if re.match(r"^\s*(import|from)\s+(PySide6|PyQt5|PyQt6)\b", line):
                        forbidden_imports.append(f"{py.relative_to(REPO)}:{i}")
        return not forbidden_imports, {"hits": forbidden_imports}

    _check("no_gui_imports", c_no_gui)

    tokens = ["Z" + ":/protected_examples"]
    allowed_files = {"configs/default.yaml"}

    def c_literals():
        tracked = _git("ls-files").stdout.splitlines()
        hits: dict[str, list[int]] = {}
        for rel in tracked:
            p = REPO / rel
            if not p.is_file() or p.suffix.lower() not in {".py", ".md", ".yaml", ".yml", ".ps1", ".json", ".toml", ".ini", ".txt"}:
                continue
            t = p.read_text(encoding="utf-8", errors="replace")
            for tok in tokens:
                if tok in t:
                    hits.setdefault(rel, [])
                    for i, line in enumerate(t.splitlines(), 1):
                        if tok in line:
                            hits[rel].append(i)
                    break
        unexpected_hit_files = sorted(set(hits) - allowed_files)
        return not unexpected_hit_files, {"files": sorted(hits), "unexpected": unexpected_hit_files}

    _check("protected_path_literals_only_in_allowlist", c_literals)

    def c_allowlist_exist():
        tracked = _git("ls-files").stdout.splitlines()
        return allowed_files <= set(tracked), {"missing": sorted(allowed_files - set(tracked))}

    _check("protected_path_allowlisted_files_exist", c_allowlist_exist)

    def c_toplevel():
        cp = _git("rev-parse", "--show-toplevel")
        top = cp.stdout.strip()
        same = bool(top) and _norm_path(top) == _norm_path(REPO)
        return cp.returncode == 0 and same, {"toplevel": top}

    _check("git_toplevel_is_repo", c_toplevel)

    def c_siblings():
        sibling_repos = sorted(p.name for p in REPO.parent.iterdir() if p.is_dir() and (p / ".git").exists())
        return set(sibling_repos) <= {REPO.name}, {"siblings": sibling_repos}

    _check("no_unrelated_repo_siblings", c_siblings)

    def c_schema():
        from photo_engine.schemas import build_schema_snapshot
        live = build_schema_snapshot()
        snap = json.loads((REPO / "schemas" / "commands.schema.json").read_text(encoding="utf-8"))
        return live == snap, {"live_keys": len(live), "snapshot_keys": len(snap)}

    _check("schema_snapshot_matches_runtime", c_schema)

    # ------------------------------------------------------------ 4) git state / history / license
    def c_status():
        cp = _git("status", "--short")
        status = cp.stdout.strip()
        return cp.returncode == 0 and status == "", {"status_sample": status.splitlines()[:20]}

    _check("git_status_clean", c_status)

    def c_history():
        cp = _git("log", "--oneline", "-40")
        log = cp.stdout
        return cp.returncode == 0 and all(f"phase{i}" in log for i in range(0, 6)), {"log_head": log.splitlines()[:10]}

    _check("git_history_has_phase_commits", c_history)

    def c_branch():
        head_cp = _git("rev-parse", "HEAD")
        branch_cp = _git("rev-parse", "--abbrev-ref", "HEAD")
        head, branch = head_cp.stdout.strip(), branch_cp.stdout.strip()
        return head_cp.returncode == 0 and branch_cp.returncode == 0 and branch == "main" and len(head) == 40, {
            "branch": branch, "head": head}

    _check("git_branch_main_and_head", c_branch)

    def c_license():
        lic = (REPO / "LICENSE").read_text(encoding="utf-8", errors="replace") if (REPO / "LICENSE").is_file() else ""
        return "MIT" in lic, {"length": len(lic)}

    _check("license_mit", c_license)

    # ------------------------------------------------------------ 5) runtime cleanliness
    runtime = REPO / "runtime"
    daemon_json = runtime / "daemon.json"
    _check("production_runtime_no_daemon_json", lambda: (
        not daemon_json.exists(), {"runtime_dir_exists": runtime.is_dir()}))
    try:
        import psutil

        leftover = []
        for proc in psutil.process_iter(["pid", "name", "cmdline"]):
            try:
                cl = " ".join(proc.info.get("cmdline") or [])
            except Exception:  # noqa: BLE001
                continue
            if "photo_engine" in cl and any(x in cl for x in ("daemon.main", "mcp_stdio", "photo_engine.cli")):
                leftover.append({"pid": proc.info.get("pid"), "name": proc.info.get("name"), "cmdline": cl[:200]})
        state["leftover"] = leftover
    except Exception as exc:  # noqa: BLE001
        state["leftover_error"] = exc
    try:
        state["runtime_files"] = sorted(p.name for p in runtime.iterdir()) if runtime.is_dir() else []
    except Exception:  # noqa: BLE001
        state["runtime_files"] = []

    def c_leftover():
        if state.get("leftover_error") is not None:
            raise state["leftover_error"]
        leftover = state.get("leftover")
        if leftover is None:
            raise RuntimeError("process audit unavailable")
        return not leftover, {"processes": leftover}

    _check("no_leftover_engine_processes", c_leftover)

    def c_ports():
        if state.get("leftover_error") is not None:
            raise state["leftover_error"]
        import psutil
        listening_pids = set()
        try:
            for c in psutil.net_connections(kind="inet"):
                if c.status == psutil.CONN_LISTEN and c.pid:
                    listening_pids.add(c.pid)
        except Exception:  # noqa: BLE001
            pass
        engine_pids = {x["pid"] for x in (state.get("leftover") or [])}
        return not (listening_pids & engine_pids), {"engine_pids": sorted(engine_pids)}

    _check("no_engine_listening_ports", c_ports)

    # ------------------------------------------------------------ 6) pytest --junitxml evidence + HEAD sidecar
    try:
        state["collected"] = _collect_count()
    except Exception as exc:  # noqa: BLE001
        state["collect_error"] = exc

    def c_collected():
        if state.get("collect_error") is not None:
            raise state["collect_error"]
        collected = state.get("collected")
        return bool(collected and collected >= MIN_TESTS), {"collected": collected}

    _check("pytest_collection_count_at_least_125", c_collected)

    try:
        if junit_path.is_file():
            try:
                state["junit"] = _parse_junit(junit_path)
            except Exception as exc:  # noqa: BLE001
                state["junit_error"] = exc
    except Exception as exc:  # noqa: BLE001
        state["junit_error"] = exc

    def c_junit_exists():
        return junit_path.is_file(), {"path": str(junit_path),
            "note": "pytest --junitxml report; old scratch/pytest_full_summary.json is not used"}

    _check("junit_evidence_file_exists", c_junit_exists)

    def c_junit_parseable():
        junit = state.get("junit")
        if junit is None:
            if state.get("junit_error") is not None:
                return False, {"error": repr(state["junit_error"]), "path": str(junit_path)}
            return False, {"path": str(junit_path), "error": "junitxml evidence missing"}
        return True, {"tests": junit["tests"], "failures": junit["failures"], "errors": junit["errors"],
                      "skipped": junit["skipped"], "time": junit["time"], "suites": junit["suites"],
                      "timestamp": junit["timestamp"]}

    _check("junit_evidence_parseable", c_junit_parseable)

    def c_full_passed():
        junit = state.get("junit")
        if junit is None:
            return False, {"error": "junitxml evidence missing or unparseable: run scripts/verify/run_full_pytest.py"}
        ok = (junit["failures"] == 0 and junit["errors"] == 0
              and junit["tests"] >= MIN_TESTS and junit["passed"] >= MIN_TESTS)
        return ok, {"source": "pytest --junitxml", "tests": junit["tests"], "passed": junit["passed"],
                    "failures": junit["failures"], "errors": junit["errors"], "skipped": junit["skipped"],
                    "time": junit["time"], "timestamp": junit["timestamp"]}

    _check("full_pytest_passed", c_full_passed)

    def c_tests_match_collection():
        junit = state.get("junit")
        collected = state.get("collected")
        if junit is None:
            return False, {"junit_tests": None, "collected": collected, "error": "junitxml evidence missing"}
        return collected is not None and junit["tests"] == collected, {
            "junit_tests": junit["tests"], "collected": collected, "passed": junit["passed"],
            "failures": junit["failures"], "errors": junit["errors"], "skipped": junit["skipped"]}

    _check("junit_tests_count_matches_collection", c_tests_match_collection)

    def c_testcase_elements():
        junit = state.get("junit")
        if junit is None:
            return False, {"testcase_elements": None, "tests_attr": None, "error": "junitxml evidence missing"}
        return junit["testcase_count"] == junit["tests"], {
            "testcase_elements": junit["testcase_count"], "tests_attr": junit["tests"]}

    _check("junit_testcase_elements_match_tests_attr", c_testcase_elements)

    def c_sidecar_valid():
        if state.get("junit") is None:
            return False, {"path": str(head_json_path), "error": "junitxml evidence missing; sidecar not accepted"}
        if not head_json_path.is_file():
            return False, {"path": str(head_json_path), "error": "HEAD sidecar missing"}
        meta = json.loads(head_json_path.read_text(encoding="utf-8"))
        if not isinstance(meta, dict):
            return False, {"path": str(head_json_path), "error": "HEAD sidecar is not a JSON object"}
        same_file = bool(meta.get("junit_xml")) and _norm_path(meta.get("junit_xml")) == _norm_path(junit_path)
        recorded = str(meta.get("head") or "")
        return bool(recorded) and same_file, {
            "path": str(head_json_path), "recorded_head": meta.get("head"), "junit_matches": same_file,
            "recorded_at": meta.get("finished_at"), "returncode": meta.get("returncode")}

    _check("junit_head_sidecar_valid", c_sidecar_valid)

    def c_head_matches():
        try:
            meta = json.loads(head_json_path.read_text(encoding="utf-8")) if head_json_path.is_file() else {}
        except Exception:  # noqa: BLE001
            meta = {}
        recorded = str(meta.get("head") or "") if isinstance(meta, dict) else ""
        cp = _git("rev-parse", "HEAD")
        head = cp.stdout.strip()
        return bool(recorded) and cp.returncode == 0 and recorded == head, {
            "sidecar_head": recorded or None, "git_head": head}

    _check("junit_head_matches_git_head", c_head_matches)

    def c_decisions():
        dec = (REPO / "docs" / "DECISIONS.md").read_text(encoding="utf-8")
        return "Phase 6" in dec, {"has_d6": "Phase 6" in dec}

    _check("decisions_has_phase6_record", c_decisions)

    # ------------------------------------------------------------ 7) protection-floor hard checks (Task A)
    def c_protected_defaults():
        from photo_engine import paths as paths_mod
        defaults, pgr = _default_protection_settings()
        if not defaults:
            raise ValueError("default protected_directories is empty")
        active = paths_mod.get_protected_directories()
        active_norm = [_norm_path(x) for x in active]
        missing = [d for d in defaults if _norm_path(d) not in active_norm]
        pgr_ok = bool(pgr) and any(paths_mod.path_within(pgr, a) for a in active)
        return bool(defaults) and not missing and pgr_ok, {
            "default_count": len(defaults), "active_count": len(active), "missing_count": len(missing),
            "pgr_scripts_dir_protected": pgr_ok}

    _check("protected_directories_include_defaults", c_protected_defaults)

    def c_protected_env():
        defaults, pgr = _default_protection_settings()
        if not defaults:
            raise ValueError("default protected_directories is empty")
        probes: list[str] = []
        seen: set[str] = set()
        for root in [*defaults, *([pgr] if pgr else [])]:
            probe = os.path.join(root, "__phase6_nonexistent_probe__.jpg")
            key = _norm_path(probe)
            if key not in seen:
                seen.add(key)
                probes.append(probe)
        variants = []
        all_ok = True
        for env_value, extra in (("[]", ""), ('["Z:/only_fake_dir"]', "Z:/only_fake_dir")):
            env = {**os.environ, "PHOTO_ENGINE_PROTECTED_DIRECTORIES": env_value,
                   "PYTHONPATH": str(SRC), "PYTHONUTF8": "1",
                   "PYTHONDONTWRITEBYTECODE": "1", "PHOTO_CPU": "1"}
            payload = {"probes": probes, "defaults": defaults, "extra": extra}
            proc = subprocess.run(
                [sys.executable, "-X", "utf8", "-c", _PROTECTED_ENV_CHILD],
                input=json.dumps(payload), capture_output=True, text=True, encoding="utf-8",
                errors="replace", cwd=str(REPO), env=env, timeout=180,
            )
            child = None
            if proc.returncode == 0:
                lines = [ln for ln in proc.stdout.splitlines() if ln.strip()]
                if lines:
                    try:
                        child = json.loads(lines[-1])
                    except Exception:  # noqa: BLE001
                        child = None
            ok = bool(proc.returncode == 0 and isinstance(child, dict) and child.get("ok"))
            variant = {"env": env_value, "returncode": proc.returncode, "ok": ok,
                       "probe_count": child.get("probe_count") if isinstance(child, dict) else len(probes),
                       "failures": child.get("failures") if isinstance(child, dict) else []}
            if not ok:
                variant["stderr_tail"] = (proc.stderr or "")[-500:]
            variants.append(variant)
            all_ok = all_ok and ok
        return all_ok and len(variants) == 2, {"variants": variants, "probe_count": len(probes),
                                                "default_count": len(defaults)}

    _check("protected_directories_cannot_be_cleared_by_env", c_protected_env)

    return _result(state)


def _result(state: dict | None = None) -> dict:
    state = state if isinstance(state, dict) else {}
    _finalize_checks()
    checks_pass = bool(CHECKS) and all(bool(v.get("pass")) for v in CHECKS.values())

    def _git_ok(*args: str) -> tuple[bool, str]:
        try:
            cp = _git(*args)
            return cp.returncode == 0, cp.stdout.strip()
        except Exception:  # noqa: BLE001
            return False, ""

    head_ok, head = _git_ok("rev-parse", "HEAD")
    branch_ok, branch = _git_ok("rev-parse", "--abbrev-ref", "HEAD")
    status_ok, status = _git_ok("status", "--short")
    log_ok, log = _git_ok("log", "--oneline", "-40")
    tracked_ok, _ = _git_ok("ls-files", "--error-unmatch", BASELINE_REL)

    base = _as_dict(state.get("base"))
    revs = _as_dict(base.get("revisions"))
    rev2 = _as_dict(revs.get("2"))
    rev2_files = _as_dict(rev2.get("files"))
    skill_root = str(base.get("skill_root") or "")
    scan = _as_dict(state.get("scan"))
    base_groups = _as_dict(state.get("base_groups"))
    cur_groups = _as_dict(state.get("cur_groups"))
    missing = scan.get("missing") or []
    sha_changed = scan.get("sha_changed") or []
    mtime_changed = scan.get("mtime_changed") or []
    matched = int(scan.get("matched") or 0)
    external = state.get("external_new") if isinstance(state.get("external_new"), list) else []
    junit = state.get("junit")
    junit_counts = junit if isinstance(junit, dict) else None

    info = {
        "baseline_file": BASELINE_REL,
        "baseline_revision": base.get("baseline_revision"),
        "baseline_tracked": tracked_ok,
        "recorded_files": len(rev2_files),
        "matched": matched,
        "sha_changed": len(sha_changed),
        "mtime_changed": len(mtime_changed),
        "missing": len(missing),
        "skill_files_baseline": sum(1 for p in rev2_files if skill_root and p.startswith(skill_root + os.sep)),
        "p5_top_py_baseline": len(base_groups.get("p5_top_py", [])),
        "p5_top_py_current": len(cur_groups.get("p5_top_py", [])),
        "external_new_p5_py": external,
        "external_new_p5_py_note": "informational only: created by the concurrent external session after rev2; dynamic; not part of pass/fail and never required to persist",
    }
    for key in ("base_error", "scan_error", "external_error", "collect_error", "junit_error", "leftover_error"):
        if state.get(key) is not None:
            info[key] = repr(state[key])

    failed = sorted(k for k, v in CHECKS.items() if not v.get("pass"))
    if checks_pass:
        summary = "Phase 6 最终审计通过：git 跟踪基线 125 文件 sha256+mtime 全等；SKILL_ROOT 集合与基线完全一致；无新增 pyc；保护名单默认底线完整；Schema 同步；git 干净；无残留 daemon；全量 pytest --junitxml 通过且 HEAD 一致。"
    else:
        sample = ", ".join(failed[:8])
        summary = f"Phase 6 最终审计未通过：{len(failed)} 项检查失败（{sample}）。"

    return {
        "phase": 6,
        "pass": bool(checks_pass),
        "generated_at": datetime.now(timezone.utc).astimezone().isoformat(timespec="seconds"),
        "repo": str(REPO),
        "error": state.get("fatal_error"),
        "git": {
            "head": head if head_ok else "",
            "branch": branch if branch_ok else "",
            "status_clean": bool(status_ok and status == ""),
            "commits": log.splitlines()[:12] if log_ok else [],
        },
        "baseline": info,
        "external_new_p5_py": external,
        "external_new_p5_py_note": info["external_new_p5_py_note"],
        "pytest_junit": {
            "path": str(state.get("junit_path") or DEFAULT_JUNIT),
            "collected": state.get("collected"),
            "counts": junit_counts,
        },
        "runtime_files": state.get("runtime_files") if isinstance(state.get("runtime_files"), list) else [],
        "checks": CHECKS,
        "failed_checks": failed,
        "summary": summary,
    }


def _fatal_result(exc: BaseException) -> dict:
    """Full-schema failure result used if run() itself throws (should be rare by design)."""
    try:
        _finalize_checks()
    except Exception:  # noqa: BLE001
        pass
    try:
        if not any(not v.get("pass") for v in CHECKS.values()):
            chk("phase6_main_completed", False, error=repr(exc))
    except Exception:  # noqa: BLE001
        CHECKS["phase6_main_completed"] = {"pass": False, "error": repr(exc)}
    return _result({"fatal_error": repr(exc)})


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="Phase 6 final audit (reads git-tracked baseline + pytest --junitxml evidence)")
    ap.add_argument("--junit-xml", default=str(DEFAULT_JUNIT))
    ap.add_argument("--head-json", default=str(DEFAULT_HEAD_JSON))
    args = ap.parse_args(argv)
    try:
        result = run(Path(args.junit_xml), Path(args.head_json))
    except Exception as exc:  # noqa: BLE001
        traceback.print_exc(file=sys.stderr)
        try:
            result = _fatal_result(exc)
        except Exception as fatal_exc:  # noqa: BLE001 - last resort must still emit the full schema
            traceback.print_exc(file=sys.stderr)
            _finalize_checks()
            if not any(not v.get("pass") for v in CHECKS.values()):
                chk("phase6_main_completed", False, error=repr(fatal_exc))
            result = _result({"fatal_error": repr(fatal_exc)})
    try:
        line = json.dumps(result, ensure_ascii=False, default=str)
    except Exception:  # noqa: BLE001
        line = json.dumps(_fatal_result(RuntimeError("result not JSON serializable")), ensure_ascii=False, default=str)
        result = json.loads(line)
    sys.stdout.write(line + "\n")
    sys.stdout.flush()
    return 0 if result.get("pass") is True else 1


if __name__ == "__main__":
    sys.exit(main())
