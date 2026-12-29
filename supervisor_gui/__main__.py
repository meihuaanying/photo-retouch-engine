"""CLI entry point: python -m supervisor_gui [--self-test] ..."""
from __future__ import annotations

import argparse
import json
import os
import sys
from pathlib import Path


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(description="修图引擎只读 PySide6 监工窗口（不参与审美决策、不写项目状态）")
    p.add_argument("--self-test", action="store_true", help="离屏渲染自检并输出 JSON 结果（不弹可见窗口）")
    p.add_argument("--screenshot-dir", default="", help="自检模式截图输出目录")
    p.add_argument("--projects-path", action="append", default=[], help="额外监看项目目录或项目根目录（可重复）")
    p.add_argument("--batch-path", action="append", default=[], help="额外监看批量目录或批量根目录（兼容参数，与 --projects-path 合并为统一监看列表）")
    p.add_argument("--repo-root", default=str(Path(__file__).resolve().parent.parent), help="仓库根目录")
    return p


def main(argv: list[str] | None = None) -> int:
    sys.dont_write_bytecode = True
    args = build_parser().parse_args(argv)
    if args.self_test:
        os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
        win_fonts = Path(os.environ.get("WINDIR", r"C:\Windows")) / "Fonts"
        if win_fonts.is_dir():
            os.environ.setdefault("QT_QPA_FONTDIR", str(win_fonts))
    os.environ.setdefault("PYTHONDONTWRITEBYTECODE", "1")

    from .app import SupervisorWindow, create_application

    app = create_application(["supervisor_gui"])
    extra = list(args.projects_path) + list(args.batch_path)
    win = SupervisorWindow(repo_root=Path(args.repo_root), extra_paths=extra, auto_refresh_seconds=0 if args.self_test else 5)

    if args.self_test:
        try:
            result = win.run_self_test(screenshot_dir=args.screenshot_dir or None)
            print(json.dumps(result, ensure_ascii=False, indent=2))
            return 0 if result.get("ok") else 1
        except Exception as exc:
            print(json.dumps({"ok": False, "error": f"{type(exc).__name__}: {exc}"}, ensure_ascii=False))
            return 2
        finally:
            win.close()

    win.show()
    return int(app.exec())


if __name__ == "__main__":
    raise SystemExit(main())
