"""Phase 5: thin Skill + docs consistency tests (runtime sets vs docs)."""
from __future__ import annotations

import json
import re
import sys
from pathlib import Path

import pytest

from photo_engine.errors import ERROR_SPECS
from photo_engine.editstack import SLOT_ORDER
from photo_engine.mcp_stdio import TOOL_NAMES
from photo_engine.schemas import COMMAND_DESCRIPTIONS

REPO = Path(__file__).resolve().parents[1]
SKILL = REPO / "skills" / "photo-engine" / "SKILL.md"
PROTOCOL = REPO / "docs" / "PROTOCOL.md"
README = REPO / "README.md"


def _skill_text() -> str:
    return SKILL.read_text(encoding="utf-8")


def test_skill_exists_frontmatter_and_line_count():
    assert SKILL.is_file()
    text = _skill_text()
    lines = text.splitlines()
    assert lines[0].strip() == "---"
    fm_end = lines.index("---", 1)
    fm = "\n".join(lines[1:fm_end])
    assert re.search(r"^name:\s*photo-engine\s*$", fm, re.M)
    assert re.search(r"^description:\s*\S+", fm, re.M)
    assert 180 <= len(lines) <= 400, len(lines)
    assert len(lines) <= 320 + 80  # target 180-320, hard upper guard 400 per task book


def test_skill_contains_required_keywords_and_sop_tokens():
    text = _skill_text()
    for kw in (
        "batch_propose", "batch_deliver_previews", "batch_approve", "batch_finalize", "schema_get",
        "state_token", "P5_自然曲线精修", "skin_protection", "indoor", "unknown",
        "object_prepare_masks", "object_apply_cleanup", "portrait_retouch", "color_apply", "snow_apply", "export_image",
    ):
        assert kw in text, kw
    for kw in (
        "P6S_侧转脸顺线A", "P6S_正脸柔塑B", "P6S_侧转脸顺线C", "P6S_正脸柔塑D",
        "contour_enable", "body_enable", "skin_enable", "contour_amount", "body_amount",
        "metadata_source_path", "skin → contour → body_contour", "retouch → color",
    ):
        assert kw in text, kw
    assert "不负责落雪合成" in text and "不内置自动去路人功能" in text
    assert "去路人在调用本引擎之前" in text and "加雪等合成在引擎成片之后" in text
    # typical skin protection range & warning are taught
    assert "0.72" in text and "0.76" in text
    assert "orange.hue" in text


def test_skill_states_same_turn_no_approve_and_image_sharing_rules():
    text = _skill_text()
    # require the literal rule semantics: same turn forbid deliver/approve, must wait for next user turn
    assert "发图同一轮禁止" in text
    assert "batch_deliver_previews" in text and "batch_approve" in text
    assert "等待用户下一轮回复" in text
    assert "<RichMediaCard>" in text
    assert "present" in text and "Markdown" in text
    assert "切勿在 DSH 输出 `<RichMediaCard>`" in text
    assert "若当前模型没有视觉能力" in text or "没有视觉能力" in text
    # installation without authorization is forbidden
    assert "未经授权" in text and "技能目录" in text
    assert "不要覆盖现有" in text or "不要覆盖" in text


def test_skill_mcp_config_json_paths_exist_on_disk():
    text = _skill_text()
    # extract the first ```json fenced block
    blocks = re.findall(r"```json\s*(\{.*?\})\s*```", text, re.S)
    assert blocks, "no JSON config block in SKILL.md"
    cfg = json.loads(blocks[0])
    srv = cfg["mcpServers"]["photo-engine"]
    # Public template uses {PYTHON} and {REPO} placeholders; substitute real interpreter and this checkout
    srv = json.loads(
        json.dumps(srv)
        .replace("{PYTHON}", Path(sys.executable).as_posix())
        .replace("{REPO}", REPO.as_posix())
    )
    assert srv["type"] == "stdio"
    command = Path(srv["command"])
    assert command.is_file(), command
    assert srv["args"][:1] == ["-X"] and "--mode" in srv["args"] and "local" in srv["args"]
    assert "photo_engine.mcp_stdio" in srv["args"]
    env = srv["env"]
    assert Path(env["PYTHONPATH"]).is_dir() and (Path(env["PYTHONPATH"]) / "photo_engine" / "mcp_stdio.py").is_file()
    assert env["PYTHONUTF8"] == "1" and env["PYTHONDONTWRITEBYTECODE"] == "1"
    # http mode documented too
    assert "--mode http" in text or '"--mode", "http"' in text


def test_protocol_mcp_tool_names_match_runtime_18():
    text = PROTOCOL.read_text(encoding="utf-8")
    names = re.findall(r"^\|\s*\d+\s*\|\s*`([a-z_]+)`\s*\|", text, re.M)
    assert len(names) == 18, names
    assert set(names) == set(TOOL_NAMES)
    assert len(set(TOOL_NAMES)) == 18
    for n in TOOL_NAMES:
        assert n in text
    # NDJSON, no Content-Length framing header, 18 tools, state token rule
    assert "NDJSON" in text and "Content-Length" in text
    assert "expected_state_token" in text and "-32602" in text and "-32700" in text


def test_protocol_and_readme_document_errors_enums_and_slot_order():
    proto = PROTOCOL.read_text(encoding="utf-8")
    for code in ERROR_SPECS:
        assert f"`{code}`" in proto, code
    for enum in ("awaiting_selection", "approved", "completed", "completed_with_errors", "batch.status"):
        assert enum in proto, enum
    assert " → ".join(f"`{s}`" for s in SLOT_ORDER) in proto or " → ".join(SLOT_ORDER) in proto
    assert "cleanup" in proto and "retouch" in proto and "snow" in proto
    # every bus command appears in PROTOCOL (description coverage via the schema/commands list)
    for command in COMMAND_DESCRIPTIONS:
        assert command in proto, command

    readme = README.read_text(encoding="utf-8")
    for kw in (
        "PHOTO_ENGINE_RUNTIME_DIR", "PHOTO_ENGINE_PORT", "PHOTO_ENGINE_PROJECTS_DIR",
        "daemon start", "daemon stop", "mcpServers", "photo_engine.mcp_stdio",
        "--params-file", "RichMediaCard", "present", "未经授权",
        "awaiting_selection", "batch_deliver_previews", "batch_approve", "batch_finalize",
        "PHOTO_ENGINE_PROJECTS_DIR", "pth", "httpx==0.27.2",
    ):
        assert kw in readme, kw
    # copy-install commands exist but are gated by user confirmation wording
    assert "Copy-Item" in readme and "用户明确说" in readme
    assert ".dsh\\skills" in readme or ".dsh/skills" in readme


def test_skill_and_docs_do_not_claim_gui_or_embed_llm():
    for p in (SKILL, PROTOCOL, README):
        t = p.read_text(encoding="utf-8")
        assert "PySide6" in t or "PyQt" in t or p is SKILL or p is PROTOCOL  # readme mentions the no-GUI rule
    skill = _skill_text()
    assert "不接任何云端" in skill or "不接任何云端 LLM" in skill or "引擎不接任何云端" in skill
