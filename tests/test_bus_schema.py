"""Phase 1 bus / schema / clamp / warning contract tests (state-level; no pixel rendering required)."""
from __future__ import annotations

import json

import pytest

from photo_engine import schemas
from photo_engine.bus import COMMANDS, dispatch, list_commands
from photo_engine.cli_io import merge_cli_params
from photo_engine.errors import EngineError

EXPECTED_COMMANDS = {
    "engine.health", "schema.get", "presets.list", "project.open", "project.get", "project.list",
    "project.set_scene", "project.close", "image.analyze", "object.prepare_masks",
    "object.approve_masks", "object.apply_cleanup", "portrait.retouch", "color.apply",
    "color.grade", "snow.apply", "render.preview", "editstack.get", "editstack.undo",
    "editstack.redo", "editstack.branch", "editstack.set_strength", "editstack.toggle",
    "editstack.reset", "export.image", "batch.propose", "batch.deliver_previews",
    "batch.approve", "batch.finalize", "batch.status", "batch.cancel",
}
SUCCESS_KEYS = {"ok", "command", "data", "metrics", "artifacts", "state", "clamped", "warnings", "elapsed_ms", "engine_version"}
STATE_KEYS = {"project_id", "state_token", "revision", "branch", "batch_id", "batch_status"}


def _open(tiny_image, project_id="p_bus"):
    r = dispatch("project.open", {"source_path": str(tiny_image), "project_id": project_id})
    assert r["ok"], r
    return r


def test_command_names_exactly_31():
    assert set(list_commands()) == EXPECTED_COMMANDS
    assert len(list_commands()) == 31 == len(COMMANDS)
    assert len(schemas.COMMAND_MODELS) == 31
    assert set(schemas.COMMAND_MODELS) == EXPECTED_COMMANDS
    r = dispatch("schema.get")
    assert r["ok"] and set(r["data"]["available_commands"]) == EXPECTED_COMMANDS


def test_unknown_command_lists_available_commands():
    r = dispatch("does.not.exist")
    assert r["ok"] is False and r["command"] == "does.not.exist"
    assert r["error"]["code"] == "unknown_command"
    assert set(r["error"]["details"]["available_commands"]) == EXPECTED_COMMANDS


def test_unknown_top_level_param_reports_unknown_keys_and_allowed_keys():
    r = dispatch("schema.get", {"not_a_real_key": 1})
    assert r["ok"] is False and r["error"]["code"] == "unknown_param"
    assert r["error"]["details"]["unknown_keys"] == ["not_a_real_key"]
    assert r["error"]["details"]["allowed_keys"] == ["command"]
    r2 = dispatch("project.open", {"source_path": "x", "extra_field": 2})
    assert r2["error"]["code"] == "unknown_param"
    assert "extra_field" in r2["error"]["details"]["unknown_keys"]
    assert "max_working_side" in r2["error"]["details"]["allowed_keys"]


def test_grade_values_are_clamped_with_records(tiny_image):
    opened = _open(tiny_image)
    pid = opened["data"]["project_id"]
    r = dispatch(
        "color.apply",
        {
            "project_id": pid,
            "mode": "replace",
            "grade": {"exposure": 9.0, "saturation": -999.0, "temperature": 150.0},
            "regions": {"background": {"exposure": 7.5}},
            "override_quality_gate": True,
        },
    )
    assert r["ok"], r
    assert any("override_quality_gate" in w for w in r["warnings"])
    by_key = {c["key"]: c for c in r["clamped"]}
    assert by_key["exposure"] == {"key": "exposure", "requested": 9.0, "applied": 3.0, "min": -3.0, "max": 3.0}
    assert by_key["saturation"]["applied"] == -100.0 and by_key["saturation"]["min"] == -100.0
    assert by_key["temperature"]["applied"] == 100.0
    assert by_key["regions.background.exposure"]["applied"] == 3.0
    planned = r["data"]["planned_grade"]
    assert planned["exposure"] == 3.0 and planned["saturation"] == -100.0 and planned["temperature"] == 100.0
    assert planned["regions"]["background"]["exposure"] == 3.0
    # persisted values are the clamped absolute values
    g = dispatch("editstack.get", {"project_id": pid})
    assert g["data"]["effective_view"]["color"]["exposure"] == 3.0


def test_face_slim_nonzero_is_rejected_without_side_effects(tiny_image):
    opened = _open(tiny_image)
    pid = opened["data"]["project_id"]
    from pathlib import Path

    state_path = Path(opened["data"]["project_dir"]) / "state.json"
    before = state_path.read_bytes()
    r = dispatch("portrait.retouch", {"project_id": pid, "params": {"face_slim": 0.5}})
    assert r["ok"] is False and r["error"]["code"] == "validation_error"
    assert "face_slim" in r["error"]["message"]
    assert state_path.read_bytes() == before


def test_non_whitelisted_contour_preset_rejected_no_silent_fallback(tiny_image):
    opened = _open(tiny_image)
    pid = opened["data"]["project_id"]
    schema = dispatch("schema.get")
    contour = schema["data"]["contour"]
    from photo_engine.retouch import registry

    assert contour["whitelist"] == list(registry.BUILTIN_CONTOUR_PROFILES)
    assert contour["default_preset"] == registry.DEFAULT_CONTOUR_PRESET
    assert contour["registry"] == "native_p6s"
    bad = "P9_不存在的轮廓预设"
    r = dispatch("portrait.retouch", {"project_id": pid, "contour_preset": bad})
    assert r["ok"] is False and r["error"]["code"] == "validation_error"
    assert r["error"]["details"]["allowed_presets"] == list(registry.BUILTIN_CONTOUR_PROFILES)
    assert r["error"]["details"]["requested"] == bad


def test_unknown_preset_id_rejected(tiny_image):
    opened = _open(tiny_image)
    pid = opened["data"]["project_id"]
    r = dispatch("color.apply", {"project_id": pid, "preset_id": "no_such_preset"})
    assert r["ok"] is False and r["error"]["code"] == "validation_error"
    assert "porcelain_rosy" in r["error"]["details"]["available_presets"]


def test_skin_protection_below_0_4_is_allowed_but_warns(tiny_image):
    opened = _open(tiny_image)
    pid = opened["data"]["project_id"]
    r = dispatch("color.apply", {"project_id": pid, "mode": "replace", "grade": {"skin_protection": 0.2}})
    assert r["ok"] is True
    assert any("skin_protection 低于 0.4" in w and "橘脸" in w for w in r["warnings"])
    assert r["data"]["planned_grade"]["skin_protection"] == 0.2


def test_envelope_required_keys_for_success_and_error(tiny_image):
    opened = _open(tiny_image)
    assert SUCCESS_KEYS <= set(opened)
    assert "error" not in opened
    assert STATE_KEYS <= set(opened["state"])
    assert opened["state"]["state_token"] and opened["state"]["revision"] == 0
    assert isinstance(opened["clamped"], list) and isinstance(opened["warnings"], list)
    assert set(opened["artifacts"]) == {"preview", "comparison", "mask_overlay", "detail"}
    from pathlib import Path as _P

    assert _P(opened["artifacts"]["preview"]).is_file()

    bad = dispatch("nope")
    assert SUCCESS_KEYS | {"error"} <= set(bad)
    assert STATE_KEYS <= set(bad["state"]) and isinstance(bad["clamped"], list) and isinstance(bad["warnings"], list)
    assert set(bad["error"]) == {"code", "message", "details"}
    bad2 = dispatch("schema.get", {"nope": 1})
    assert SUCCESS_KEYS | {"error"} <= set(bad2)
    assert bad2["error"]["code"] == "unknown_param"


def test_schema_get_every_command_input_schema_is_self_describing():
    r = dispatch("schema.get")
    assert r["ok"]
    commands = r["data"]["commands"]
    assert set(commands) == EXPECTED_COMMANDS
    for name, entry in commands.items():
        schema = entry["input_schema"]
        assert schema["type"] == "object", name
        assert schema.get("additionalProperties") is False, name
        assert entry["description"], name
        assert "mutates_project" in entry and "requires_state_token_mcp" in entry
    assert r["data"]["grade_ranges"]["exposure"] == [-3.0, 3.0]
    assert r["data"]["grade_ranges"]["fade"] == [0.0, 100.0]
    assert len(r["data"]["presets"]) == 4
    assert "contour" in r["data"]


def test_schema_get_single_command_and_unknown_command():
    r = dispatch("schema.get", {"command": "color.apply"})
    assert r["ok"] and list(r["data"]["commands"]) == ["color.apply"]
    assert r["data"]["command"] == "color.apply"
    bad = dispatch("schema.get", {"command": "nope"})
    assert bad["ok"] is False and bad["error"]["code"] == "unknown_command"
    assert "available_commands" in bad["error"]["details"]


def test_exported_schema_snapshot_matches_runtime():
    from pathlib import Path

    repo = Path(__file__).resolve().parents[1]
    exported = json.loads((repo / "schemas" / "commands.schema.json").read_text(encoding="utf-8"))
    assert exported == schemas.build_schema_snapshot()
    assert set(exported["commands"]) == EXPECTED_COMMANDS
    assert exported["engine_version"] == "0.1.0"


def test_cli_params_file_merge_helper(tmp_path):
    params_file = tmp_path / "中文 参数.json"
    params_file.write_text(json.dumps({"command": "presets.list", "label": "中文标签"}, ensure_ascii=False), encoding="utf-8")
    merged = merge_cli_params(params_file, '{"command": "schema.get"}')
    assert merged["command"] == "schema.get"
    assert merged["label"] == "中文标签"
    assert merge_cli_params(params_file)["label"] == "中文标签"
    assert merge_cli_params(None, '{"a": 1}') == {"a": 1}
    bad = tmp_path / "bad.json"
    bad.write_text("{not json", encoding="utf-8")
    with pytest.raises(EngineError) as ei:
        merge_cli_params(bad)
    assert ei.value.code == "validation_error"
    arr = tmp_path / "arr.json"
    arr.write_text("[1,2]", encoding="utf-8")
    with pytest.raises(EngineError):
        merge_cli_params(arr)
    with pytest.raises(EngineError) as ei2:
        merge_cli_params(None, "{bad")
    assert ei2.value.code == "validation_error"


def test_snow_unknown_key_intensity_rejected(tiny_image):
    opened = _open(tiny_image)
    pid = opened["data"]["project_id"]
    r = dispatch("snow.apply", {"project_id": pid, "snow": {"intensity": 0.6}})
    assert r["ok"] is False and r["error"]["code"] == "unknown_param"
    assert r["error"]["details"]["unknown_keys"] == ["intensity"]
    assert "density" in r["error"]["details"]["allowed_keys"]
    r2 = dispatch("snow.apply", {"project_id": pid, "snow": {"density": -5}})
    assert r2["ok"] is False and r2["error"]["code"] == "validation_error"
    r3 = dispatch("snow.apply", {"project_id": pid, "snow": {"density": 12.5}})
    assert r3["ok"] is False and r3["error"]["code"] == "validation_error"


def test_all_zero_region_cleaning_and_unknown_region_or_hsl_keys(tiny_image):
    opened = _open(tiny_image)
    pid = opened["data"]["project_id"]
    r1 = dispatch("color.apply", {"project_id": pid, "mode": "replace", "regions": {"background": {"saturation": 4.0}}})
    assert r1["ok"], r1
    assert r1["data"]["planned_grade"]["regions"]["background"]["saturation"] == 4.0
    r2 = dispatch("color.apply", {"project_id": pid, "mode": "replace", "regions": {"background": {"saturation": 0.0}}})
    assert r2["ok"], r2
    assert r2["data"]["planned_grade"]["regions"] == {}
    assert r2["state"]["state_token"] != r1["state"]["state_token"]
    r3 = dispatch("color.apply", {"project_id": pid, "mode": "replace", "regions": {"face": {"tint": 4.0}}})
    assert r3["ok"] is False and r3["error"]["code"] == "unknown_param"
    assert "skin" in r3["error"]["details"]["allowed_keys"]
    r4 = dispatch("color.apply", {"project_id": pid, "mode": "replace", "grade": {"hsl": {"orange": {"sat": -5.0}}}})
    assert r4["ok"] is False and r4["error"]["code"] == "unknown_param"
    assert r4["error"]["details"]["unknown_keys"] == ["sat"]
    r5 = dispatch("color.apply", {"project_id": pid, "mode": "replace", "regions": {"skin": {"brightness": 0.2}}})
    assert r5["ok"] is False and r5["error"]["code"] == "unknown_param"


def test_set_strength_clamped_via_bus(tiny_image):
    opened = _open(tiny_image)
    pid = opened["data"]["project_id"]
    r = dispatch("color.apply", {"project_id": pid, "mode": "replace", "grade": {"exposure": 0.2}})
    assert r["ok"]
    op_id = r["data"]["op_id"]
    s = dispatch("editstack.set_strength", {"project_id": pid, "op_id": op_id, "strength": 5.0})
    assert s["ok"] and s["clamped"] == [{"key": "ops.%s.strength" % op_id, "requested": 5.0, "applied": 1.0, "min": 0.0, "max": 1.0}]
    assert s["data"]["strength"] == 1.0
    s2 = dispatch("editstack.set_strength", {"project_id": pid, "op_id": op_id, "strength": -2.0})
    assert s2["ok"] and s2["clamped"][0]["applied"] == 0.0
    s3 = dispatch("editstack.set_strength", {"project_id": pid, "op_id": "op_nope", "strength": 0.5})
    assert s3["ok"] is False and s3["error"]["code"] == "validation_error"
    assert s3["error"]["details"]["op_id"] == "op_nope"


def test_mcp_requires_state_token_for_mutating_commands(tiny_image):
    opened = _open(tiny_image)
    pid = opened["data"]["project_id"]
    token = opened["state"]["state_token"]
    r = dispatch("project.set_scene", {"project_id": pid, "scene": "outdoor"}, ctx={"transport": "mcp"})
    assert r["ok"] is False and r["error"]["code"] == "validation_error"
    assert r["error"]["details"]["missing_field"] == "expected_state_token"
    r2 = dispatch("project.set_scene", {"project_id": pid, "scene": "outdoor", "expected_state_token": token}, ctx={"transport": "mcp"})
    assert r2["ok"] is True
    r3 = dispatch("project.set_scene", {"project_id": pid, "scene": "indoor", "expected_state_token": token}, ctx={"transport": "mcp"})
    assert r3["ok"] is False and r3["error"]["code"] == "stale_state"
    # non-mutating command needs no token through MCP
    assert dispatch("schema.get", {}, ctx={"transport": "mcp"})["ok"] is True
    assert dispatch("editstack.branch", {"project_id": pid, "action": "list"}, ctx={"transport": "mcp"})["ok"] is True
    r4 = dispatch("editstack.branch", {"project_id": pid, "action": "create", "name": "x"}, ctx={"transport": "mcp"})
    assert r4["ok"] is False and r4["error"]["code"] == "validation_error"


def test_scene_enum_and_type_validation_errors(tiny_image):
    r = dispatch("project.open", {"source_path": str(tiny_image), "scene": "beach"})
    assert r["ok"] is False and r["error"]["code"] == "validation_error"
    assert r["error"]["details"]["errors"][0]["loc"][-1] == "scene"
    r2 = dispatch("project.set_scene", {"project_id": "p", "scene": "indoor", "reason": 5})
    assert r2["ok"] is False and r2["error"]["code"] == "validation_error"


def test_retouch_internal_and_unknown_keys_rejected(tiny_image):
    opened = _open(tiny_image)
    pid = opened["data"]["project_id"]
    r = dispatch("portrait.retouch", {"project_id": pid, "params": {"_hidden": 1}})
    assert r["ok"] is False and r["error"]["code"] == "validation_error"
    r2 = dispatch("portrait.retouch", {"project_id": pid, "params": {"typo_key": 0.1}})
    assert r2["ok"] is False and r2["error"]["code"] == "unknown_param"
    assert "smoothing" in r2["error"]["details"]["allowed_keys"]
    r3 = dispatch("portrait.retouch", {"project_id": pid, "params": {"identity_guard": 0.5}})
    assert r3["ok"] is False and r3["error"]["code"] == "validation_error"


def test_presets_list_contains_four_recipes():
    r = dispatch("presets.list", {})
    assert r["ok"] and r["data"]["count"] == 4
    ids = {p["id"] for p in r["data"]["presets"]}
    assert ids == {"cream_warm_base", "natural_clear_base", "porcelain_rosy", "vital_cream_rosy"}
    by_id = {p["id"]: p for p in r["data"]["presets"]}
    assert by_id["porcelain_rosy"]["base_preset"] == "cream_warm_base"
    assert "description" in by_id["cream_warm_base"] and "recommended_scene" in by_id["cream_warm_base"]
