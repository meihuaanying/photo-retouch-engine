"""Native RAW decode through the configured darktable-cli (no external wrapper script).

darktable-cli 5.8 argument grammar (see ``darktable-cli --help``):

    darktable-cli [IMAGE_FILE | IMAGE_FOLDER] [XMP_FILE] DIR [OPTIONS] [--core DARKTABLE_OPTIONS]

Options such as ``--width`` / ``--height`` are *CLI* options and must appear before
``--core``.  Everything after ``--core`` is parsed by darktable's own core parser, where
``--width`` is not a known option (it would print core usage and exit 1).  ``--conf`` and
``--disable-opencl`` belong after ``--core``.  The previous wrapper placed all options after
``--core``; this module builds the order explicitly and is covered by argv unit tests.
"""
from __future__ import annotations

import os
import subprocess
from pathlib import Path
from typing import Any


def darktable_cli_path(cfg: dict[str, Any] | None = None) -> Path:
    """Resolve darktable-cli from config (skill tools config, optional engine override / env)."""
    from .. import config
    from ..paths import read_skill_tool_config

    if cfg is None:
        cfg = config.load_config()
    engine = cfg.get("engine") if isinstance(cfg.get("engine"), dict) else {}
    explicit = str(engine.get("darktable_cli") or os.environ.get("PHOTO_DARKTABLE") or "").strip()
    if explicit:
        return Path(explicit)
    return Path(read_skill_tool_config(cfg)["darktable_cli"])


def build_darktable_command(
    darktable: str | Path,
    source: str | Path,
    output: str | Path,
    max_side: int | None = None,
) -> list[str]:
    """Build a darktable-cli 5.8 argv with CLI options before ``--core``.

    ``max_side=None`` means native full resolution (no --width/--height at all).
    """
    output = Path(output)
    cmd = [
        str(darktable),
        str(source),
        str(output),
        "--hq", "true",
        "--apply-custom-presets", "false",
        "--out-ext", output.suffix.lstrip(".") or "tif",
    ]
    if max_side is not None:
        cap = int(max_side)
        if cap <= 0:
            raise ValueError(f"max_side must be positive or None, got {max_side!r}")
        # Both are darktable-cli export options and MUST stay before --core.
        cmd.extend(["--width", str(cap), "--height", str(cap)])
    cmd.extend(["--core", "--disable-opencl", "--conf", "plugins/imageio/format/jpeg/quality=94"])
    return cmd


def decode_raw_to_tiff(
    source: str | Path,
    output: str | Path,
    max_side: int | None = None,
    cfg: dict[str, Any] | None = None,
    timeout: int = 600,
) -> Path:
    """Decode a RAW copy with darktable-cli into a TIFF; return the output Path."""
    output = Path(output)
    source = Path(source)
    dt = darktable_cli_path(cfg)
    if not dt.is_file():
        raise RuntimeError(
            f"darktable-cli not found: {dt}. Configure tools config.json darktable_cli or engine.darktable_cli"
        )
    output.parent.mkdir(parents=True, exist_ok=True)
    cmd = build_darktable_command(dt, source, output, max_side)
    cp = subprocess.run(
        cmd,
        check=False,
        timeout=timeout,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
    )
    if cp.returncode != 0:
        tail = (cp.stderr or cp.stdout or "").strip().splitlines()[-6:]
        raise RuntimeError(
            f"darktable-cli failed (rc={cp.returncode}): " + " | ".join(tail)
        )
    if not output.is_file():
        raise RuntimeError(f"darktable-cli did not create {output}")
    return output
