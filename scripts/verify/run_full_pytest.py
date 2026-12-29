#!/usr/bin/env python3
"""Run the full pytest suite with its native --junitxml output, then record the git HEAD beside it.

The JUnit XML is written by pytest itself.  A small sidecar (``pytest_junit.head.json``) records
the HEAD at start and end; if HEAD moved while the suite ran, the sidecar is NOT written.
``scripts/verify/phase6_check.py`` reads those two files as the only full-suite evidence.

Usage:
    .venv\\Scripts\\python.exe -X utf8 scripts\\verify\\run_full_pytest.py [--junit-xml PATH] [--head-json PATH] [-- extra pytest args]
"""
from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
from datetime import datetime, timezone
from pathlib import Path

REPO = Path(os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "..")))


def _git_head() -> str:
    return subprocess.run(["git", "-C", str(REPO), "rev-parse", "HEAD"], capture_output=True, text=True,
                          encoding="utf-8", errors="replace").stdout.strip()


def _now() -> str:
    return datetime.now(timezone.utc).astimezone().isoformat(timespec="seconds")


def main() -> int:
    ap = argparse.ArgumentParser(description="Full pytest -> junitxml + HEAD sidecar")
    ap.add_argument("--junit-xml", default=str(REPO / "scratch" / "pytest_junit.xml"))
    ap.add_argument("--head-json", default=None)
    args, extra = ap.parse_known_args()
    # Lexical absolute paths only: Path.resolve() can raise WinError 0 on this NTFS volume.
    junit = Path(os.path.abspath(os.fspath(Path(args.junit_xml).expanduser())))
    head_json = (Path(os.path.abspath(os.fspath(Path(args.head_json).expanduser())))
                 if args.head_json else junit.with_suffix(".head.json"))
    junit.parent.mkdir(parents=True, exist_ok=True)
    head_json.parent.mkdir(parents=True, exist_ok=True)
    head_before = _git_head()
    if not head_before:
        print("run_full_pytest: cannot resolve git HEAD", file=sys.stderr)
        return 2
    env = dict(os.environ)
    env["PYTHONPATH"] = str(REPO / "src") + (os.pathsep + env["PYTHONPATH"] if env.get("PYTHONPATH") else "")
    env["PYTHONUTF8"] = "1"
    env["PYTHONDONTWRITEBYTECODE"] = "1"
    env["PHOTO_CPU"] = "1"
    cmd = [sys.executable, "-X", "utf8", "-m", "pytest", "-p", "no:cacheprovider", "tests", "-v", "--tb=short",
           f"--junitxml={junit}", *extra]
    started = _now()
    rc = subprocess.run(cmd, cwd=str(REPO), env=env).returncode
    finished = _now()
    head_after = _git_head()
    if head_after != head_before:
        print(f"run_full_pytest: HEAD moved during the run ({head_before} -> {head_after}); sidecar NOT written",
              file=sys.stderr)
        return 3
    if not junit.is_file():
        print(f"run_full_pytest: pytest did not produce {junit}", file=sys.stderr)
        return 4
    meta = {
        "head": head_after,
        "junit_xml": str(junit),
        "command": cmd,
        "returncode": rc,
        "started_at": started,
        "finished_at": finished,
    }
    tmp = head_json.with_name(head_json.name + ".writing")
    tmp.write_text(json.dumps(meta, ensure_ascii=False, indent=2), encoding="utf-8")
    os.replace(tmp, head_json)
    return rc


if __name__ == "__main__":
    sys.exit(main())
