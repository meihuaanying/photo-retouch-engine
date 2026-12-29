"""Phase 1 pure-logic tests for the EditStack, preset resolution and planned-grade assembly."""
from __future__ import annotations

import pytest

from photo_engine.editstack import EditStack, deep_merge
from photo_engine.errors import EngineError
from photo_engine.presets import resolve_preset_planned_grade
from photo_engine.schemas import assemble_planned_grade, apply_clamps


def _stack_with_ops():
    s = EditStack.new()
    s.push_op("color", "c1", {"exposure": 0.1})
    s.push_op("retouch", "rt", {"params": {"smoothing": 0.2}, "contour_preset": "P5_自然曲线精修"})
    s.push_op("snow", "snow", {"density": 1.0})
    return s


def test_push_op_cursor_and_fields():
    s = EditStack.new()
    assert s.active_branch == "main"
    op = s.push_op("color", "调色", {"exposure": 0.2}, strength=0.5)
    assert s.active["cursor"] == 1 and len(s.active["ops"]) == 1
    assert op["op_id"].startswith("op_") and len(op["op_id"]) == 15
    assert op["kind"] == "color" and op["enabled"] is True and op["strength"] == 0.5
    assert op["label"] == "调色" and op["params"] == {"exposure": 0.2}
    with pytest.raises(EngineError) as ei:
        s.push_op("not_a_kind", "", {})
    assert ei.value.code == "validation_error"


def test_undo_redo_cycle():
    s = _stack_with_ops()
    assert s.active["cursor"] == 3
    assert s.undo(2) is None
    assert s.active["cursor"] == 1
    assert s.redo(1) is None
    assert s.active["cursor"] == 2
    assert s.undo(99) is None
    assert s.active["cursor"] == 0


def test_undo_at_bottom_is_idempotent_warning():
    s = EditStack.new()
    assert s.undo(1) == "already_at_stack_bottom"
    assert s.active["cursor"] == 0
    with pytest.raises(EngineError) as ei:
        s.undo(0)
    assert ei.value.code == "validation_error"


def test_redo_at_top_is_idempotent_warning():
    s = _stack_with_ops()
    assert s.redo(1) == "already_at_stack_top"
    assert s.active["cursor"] == 3


def test_push_after_undo_truncates_redo_tail():
    s = EditStack.new()
    s.push_op("color", "a", {"exposure": 0.1})
    s.push_op("color", "b", {"exposure": 0.2})
    s.push_op("color", "c", {"exposure": 0.3})
    s.undo(2)
    assert s.active["cursor"] == 1
    new_op = s.push_op("color", "d", {"exposure": 0.4})
    assert [op["label"] for op in s.active["ops"]] == ["a", "d"]
    assert s.active["cursor"] == 2
    assert s.active["ops"][-1]["op_id"] == new_op["op_id"]


def test_branch_create_copies_only_active_slice_and_is_independent():
    s = _stack_with_ops()
    s.undo(1)  # cursor 2: color + retouch active, snow in redo tail
    s.branch_create("alt")
    alt = s.branches["alt"]
    assert s.active_branch == "alt" and alt["parent"] == "main"
    assert alt["cursor"] == 2 and [op["label"] for op in alt["ops"]] == ["c1", "rt"]
    s.push_op("color", "alt_only", {"exposure": 0.9})
    assert len(s.branches["alt"]["ops"]) == 3
    s.branch_switch("main")
    assert len(s.branches["main"]["ops"]) == 3 and s.branches["main"]["cursor"] == 2
    # mutating main must not touch alt
    s.push_op("color", "main_only", {"exposure": 0.05})
    assert [op["label"] for op in s.branches["main"]["ops"]] == ["c1", "rt", "main_only"]
    assert [op["label"] for op in s.branches["alt"]["ops"]] == ["c1", "rt", "alt_only"]
    # mutating an op on alt after switching back is isolated
    s.branch_switch("alt")
    op_id = s.branches["alt"]["ops"][0]["op_id"]
    s.set_strength(op_id, 0.2)
    assert s.branches["alt"]["ops"][0]["strength"] == 0.2
    assert s.branches["main"]["ops"][0]["strength"] == 1.0
    with pytest.raises(EngineError) as ei:
        s.branch_create("alt")
    assert ei.value.code == "validation_error"
    with pytest.raises(EngineError):
        s.branch_create("bad/name")


def test_cannot_delete_main_and_deleting_active_falls_back_to_main():
    s = _stack_with_ops()
    with pytest.raises(EngineError) as ei:
        s.branch_delete("main")
    assert ei.value.code == "validation_error"
    s.branch_create("alt")
    assert s.active_branch == "alt"
    s.branch_delete("alt")
    assert s.active_branch == "main" and "alt" not in s.branches
    with pytest.raises(EngineError):
        s.branch_switch("missing")
    with pytest.raises(EngineError):
        s.branch_delete("missing")
    listed = s.branch_list()
    assert listed == [{"name": "main", "active": True, "parent": None, "ops": 3, "cursor": 3}]


def test_set_strength_clamps_and_reports():
    s = _stack_with_ops()
    op_id = s.active["ops"][0]["op_id"]
    rec = s.set_strength(op_id, 1.7)
    assert rec == {"key": f"ops.{op_id}.strength", "requested": 1.7, "applied": 1.0, "min": 0.0, "max": 1.0}
    assert s.active["ops"][0]["strength"] == 1.0
    rec2 = s.set_strength(op_id, -0.3)
    assert rec2["applied"] == 0.0 and s.active["ops"][0]["strength"] == 0.0
    assert s.set_strength(op_id, 0.35) is None
    assert s.active["ops"][0]["strength"] == 0.35
    with pytest.raises(EngineError) as ei:
        s.set_strength("op_missing", 0.5)
    assert ei.value.code == "validation_error" and ei.value.details.get("op_id") == "op_missing"


def test_reset_requires_confirm():
    s = _stack_with_ops()
    with pytest.raises(EngineError) as ei:
        s.reset(False)
    assert ei.value.code == "validation_error"
    assert s.active["cursor"] == 3
    s.reset(True)
    assert s.active["ops"] == [] and s.active["cursor"] == 0


def test_toggle_and_multi_color_deep_merge():
    s = EditStack.new()
    s.push_op(
        "color",
        "c1",
        {"exposure": 0.2, "hsl": {"orange": {"hue": 0.0, "saturation": 4.0}}, "regions": {"skin": {"tint": 3.0, "exposure": 0.04}}},
    )
    s.push_op(
        "color",
        "c2",
        {"exposure": 0.5, "regions": {"skin": {"tint": 5.0}, "background": {"highlights": -10.0}}},
    )
    view = s.effective_stack_view()
    assert view["color"]["exposure"] == 0.5
    assert view["color"]["regions"]["skin"] == {"tint": 5.0, "exposure": 0.04}
    assert view["color"]["regions"]["background"] == {"highlights": -10.0}
    assert view["color"]["hsl"]["orange"]["saturation"] == 4.0
    assert view["color_strength"] == 1.0
    second_op = s.active["ops"][1]["op_id"]
    s.set_strength(second_op, 0.4)
    assert s.effective_stack_view()["color_strength"] == 0.4
    s.toggle(second_op, False)
    v2 = s.effective_stack_view()
    assert v2["color"]["exposure"] == 0.2
    assert v2["color"]["regions"]["skin"] == {"tint": 3.0, "exposure": 0.04}
    assert v2["color_strength"] == 1.0
    s.toggle(second_op, True)
    assert s.effective_stack_view()["color"]["exposure"] == 0.5


def test_effective_stack_view_uses_fixed_four_slots_regardless_of_push_order():
    def build(order):
        s = EditStack.new()
        makers = {
            "snow": lambda: s.push_op("snow", "snow", {"density": 1.2}),
            "color": lambda: s.push_op("color", "color", {"exposure": 0.3}),
            "cleanup": lambda: s.push_op("cleanup", "cleanup", {"cleanup_ids": ["c1"]}),
            "retouch": lambda: s.push_op("retouch", "rt", {"params": {"smoothing": 0.3}, "contour_preset": "P5_自然曲线精修"}),
        }
        for k in order:
            makers[k]()
        return s.effective_stack_view()

    v1 = build(["snow", "color", "cleanup", "retouch"])
    v2 = build(["retouch", "cleanup", "color", "snow"])
    assert v1["slot_order"] == ["cleanup", "retouch", "color", "snow"]
    assert v1["retouch"]["params"] == {"smoothing": 0.3}
    assert v1["color"]["exposure"] == 0.3
    assert v1["snow"]["density"] == 1.2
    assert v1["cleanup_ops"][0]["cleanup_ids"] == ["c1"]
    assert [{"cleanup_ids": c["cleanup_ids"], "strength": c["strength"]} for c in v1["cleanup_ops"]] == [
        {"cleanup_ids": c["cleanup_ids"], "strength": c["strength"]} for c in v2["cleanup_ops"]
    ]
    assert {k: v1[k] for k in ("color", "snow", "color_strength", "snow_strength")} == {
        k: v2[k] for k in ("color", "snow", "color_strength", "snow_strength")
    }
    assert v1["retouch"]["params"] == v2["retouch"]["params"]


def test_effective_view_takes_last_retouch_only():
    s = EditStack.new()
    s.push_op("retouch", "r1", {"params": {"smoothing": 0.1}, "contour_preset": "P5_自然曲线精修"}, strength=0.4)
    s.push_op("retouch", "r2", {"params": {"smoothing": 0.3}, "contour_preset": "P5_自然曲线精修"}, strength=0.8)
    view = s.effective_stack_view()
    assert view["retouch"]["params"] == {"smoothing": 0.3}
    assert view["retouch"]["strength"] == 0.8


def test_assemble_planned_grade_delta_and_region_deep_merge():
    base = resolve_preset_planned_grade("cream_warm_base")
    payload = {
        "grade": {"saturation": 18.0, "hsl": {"orange": {"luminance": 10.0}}},
        "grade_delta": {"temperature": -5.0, "hsl": {"orange": {"saturation": -2.0}}},
        "regions": {"skin": {"tint": 2.0}},
        "regions_delta": {"skin": {"tint": 1.5, "exposure": 0.01}},
    }
    planned, clamped, warnings = assemble_planned_grade(base, payload)
    assert planned["saturation"] == 18.0  # absolute override, not added
    assert planned["temperature"] == 5.0  # 10 + (-5)
    assert planned["hsl"]["orange"]["luminance"] == 10.0
    assert planned["hsl"]["orange"]["saturation"] == 2.0  # 4 + (-2)
    assert planned["regions"]["skin"]["tint"] == 3.5  # 0 + abs 2 + delta 1.5
    assert abs(planned["regions"]["skin"]["exposure"] - 0.09) < 1e-9  # base 0.08 + 0.01
    assert planned["regions"]["skin"]["highlights"] == -8.0  # untouched base key preserved
    assert planned["regions"]["background"]["saturation"] == -10.0  # untouched region preserved
    assert allocated_ok(planned)


def allocated_ok(planned):
    # external validator accepts the resulting planned grade
    from photo_engine.schemas import validate_planned_grade_external

    validate_planned_grade_external(planned)
    return True


def test_assemble_rejects_unknown_region_hsl_and_brightness_keys():
    base = resolve_preset_planned_grade("cream_warm_base")
    with pytest.raises(EngineError) as ei:
        assemble_planned_grade(base, {"grade": {"hsl": {"orange": {"sat": -5.0}}}})
    assert ei.value.code == "unknown_param" and ei.value.details["unknown_keys"] == ["sat"]
    assert "saturation" in ei.value.details["allowed_keys"]
    with pytest.raises(EngineError) as ei2:
        assemble_planned_grade(base, {"regions": {"face": {"tint": 4.0}}})
    assert ei2.value.code == "unknown_param" and ei2.value.details["unknown_keys"] == ["face"]
    assert "skin" in ei2.value.details["allowed_keys"]
    with pytest.raises(EngineError) as ei3:
        assemble_planned_grade(base, {"regions": {"skin": {"brightness": 0.1}}})
    assert ei3.value.code == "unknown_param" and "exposure" in ei3.value.details["allowed_keys"]


def test_all_zero_region_is_removed_not_rejected():
    planned, clamped, warnings = assemble_planned_grade({}, {"regions": {"skin": {"tint": 0.0}}})
    assert planned.get("regions", {}) == {}
    planned2, _, _ = assemble_planned_grade({}, {"regions": {"skin": {"tint": 4.0}}})
    assert planned2["regions"]["skin"]["tint"] == 4.0
    # absolute zeroing on top of a base that has skin.tint also removes the region once everything is zero
    base = {"regions": {"skin": {"tint": 4.0}}}
    planned3, _, _ = assemble_planned_grade(base, {"regions": {"skin": {"tint": 0.0}}})
    assert planned3.get("regions", {}) == {}


def test_skin_protection_below_threshold_warns():
    planned, clamped, warnings = assemble_planned_grade({}, {"grade": {"skin_protection": 0.2}})
    assert planned["skin_protection"] == 0.2
    assert any("skin_protection 低于 0.4" in w for w in warnings)
    planned_hi, _, warnings_hi = assemble_planned_grade({}, {"grade": {"skin_protection": 0.72}})
    assert not any("skin_protection" in w for w in warnings_hi)


def test_apply_clamps_edge_values_and_returns_records():
    planned, records, warnings = apply_clamps(
        {
            "exposure": 4.5,
            "fade": -3.0,
            "grain": 150.0,
            "grain_seed": 99999999999,
            "split_tone": {"strength": 120.0},
            "hsl": {"orange": {"saturation": 150.0}},
            "skin_protection": 1.5,
            "regions": {"skin": {"feather": 250.0, "exposure": 5.0}},
        }
    )
    assert planned["exposure"] == 3.0 and planned["fade"] == 0.0 and planned["grain"] == 100.0
    assert planned["grain_seed"] == 2147483647
    assert planned["split_tone"]["strength"] == 100.0
    assert planned["hsl"]["orange"]["saturation"] == 100.0
    assert planned["skin_protection"] == 1.0
    assert planned["regions"]["skin"]["feather"] == 200.0
    assert planned["regions"]["skin"]["exposure"] == 3.0
    by_key = {r["key"]: r for r in records}
    assert by_key["exposure"] == {"key": "exposure", "requested": 4.5, "applied": 3.0, "min": -3.0, "max": 3.0}
    assert by_key["fade"]["applied"] == 0.0
    assert by_key["hsl.orange.saturation"]["applied"] == 100.0
    assert by_key["regions.skin.feather"]["applied"] == 200.0


def test_resolve_presets_inheritance_values_and_validation():
    base = resolve_preset_planned_grade("cream_warm_base")
    assert base["exposure"] == 0.36 and base["temperature"] == 10.0 and base["skin_protection"] == 0.72
    assert base["split_tone"] == {"shadows": "#35566b", "highlights": "#ffe7cd", "strength": 14.0}
    assert base["regions"]["skin"]["exposure"] == 0.08
    natural = resolve_preset_planned_grade("natural_clear_base")
    assert natural["exposure"] == 0.28 and natural["highlights"] == -30.0 and natural["whites"] == 10.0
    assert natural["temperature"] == 10.0 and natural["skin_protection"] == 0.72
    a = resolve_preset_planned_grade("porcelain_rosy")
    assert a["temperature"] == -2.0 and a["tint"] == 3.0 and a["whites"] == 18.0
    assert a["exposure"] == pytest.approx(0.39)
    assert a["highlights"] == pytest.approx(-39.0) and a["shadows"] == 4.0
    assert a["saturation"] == 12.0 and a["vibrance"] == 0.0 and a["contrast"] == -5.0
    assert a["skin_protection"] == 0.72
    assert a["split_tone"] == {"shadows": "#254a80", "highlights": "#eef2ff", "strength": 16.0}
    assert a["hsl"]["orange"] == {"hue": 0.0, "saturation": -2.0, "luminance": 13.0}
    assert a["hsl"]["yellow"] == {"hue": 0.0, "saturation": -10.0, "luminance": 3.0}
    assert a["regions"]["skin"]["tint"] == 3.0
    assert a["regions"]["skin"]["exposure"] == pytest.approx(0.12)
    assert a["regions"]["skin"]["temperature"] == 2.0
    b = resolve_preset_planned_grade("vital_cream_rosy")
    assert b["temperature"] == 2.3 and b["saturation"] == 10.5 and b["vibrance"] == 0.0 and b["contrast"] == 9.5
    assert b["exposure"] == pytest.approx(0.48) and b["tint"] == 5.5 and b["whites"] == 21.0
    assert b["highlights"] == -38.0 and b["shadows"] == 3.0
    assert b["split_tone"] == {"shadows": "#3a5268", "highlights": "#ffe9c8", "strength": 18.0}
    assert b["hsl"]["orange"] == {"hue": 0.0, "saturation": -18.0, "luminance": 14.0}
    assert b["hsl"]["yellow"] == {"hue": 0.0, "saturation": -24.0, "luminance": 5.0}
    assert b["hsl"]["red"] == {"hue": 0.0, "saturation": -2.0, "luminance": 5.0}
    assert b["hsl"]["blue"] == {"hue": 0.0, "saturation": 20.0, "luminance": 0.0}
    assert b["hsl"]["green"]["saturation"] == 30.0 and b["hsl"]["cyan"]["saturation"] == 20.0
    assert b["regions"]["skin"]["tint"] == 2.6 and b["regions"]["skin"]["temperature"] == -9.2
    assert b["regions"]["skin"]["saturation"] == -7.0 and b["regions"]["skin"]["exposure"] == pytest.approx(0.11)
    assert b["regions"]["skin"]["highlights"] == -10.0 and b["skin_protection"] == 0.72
    assert b["regions"]["background"]["temperature"] == 3.0 and b["regions"]["background"]["saturation"] == -2.0
    assert b["regions"]["background"]["tint"] == 3.0 and b["regions"]["background"]["highlights"] == -10.0
    for planned in (base, natural, a, b):
        allocated_ok(planned)
    with pytest.raises(EngineError) as ei:
        resolve_preset_planned_grade("does_not_exist")
    assert ei.value.code == "validation_error" and "available_presets" in ei.value.details


def test_deep_merge_is_non_mutating_and_overrides_scalars():
    base = {"a": {"b": 1, "c": 2}, "list": [1, 2]}
    merged = deep_merge(base, {"a": {"b": 9}, "list": [3]})
    assert merged == {"a": {"b": 9, "c": 2}, "list": [3]}
    assert base == {"a": {"b": 1, "c": 2}, "list": [1, 2]}


def test_non_vital_builtin_presets_planned_hashes_unchanged():
    """Rest of the built-in presets (and default retouch) must resolve byte-identically to the pre-fix baseline."""
    import hashlib
    import json

    from photo_engine.presets import _DEFAULT_RETOUCH

    expected = {
        "cream_warm_base": "1663ef39f6bf71bf56e64bb25d9ed43506968d224171bce4a05c5f950d77b1c2",
        "natural_clear_base": "4db2a726770e0f00389ebb95d69fa0c2aa1fbdbe836776a6e569f61d14ef0005",
        "porcelain_rosy": "9ee32c33579458bd8db3cbd3377830ce6bc8d7a40e7f5e3455cbb905c6bcbe8e",
    }
    for preset_id, expected_sha in expected.items():
        planned = resolve_preset_planned_grade(preset_id)
        canonical = json.dumps(planned, sort_keys=True, ensure_ascii=False, separators=(",", ":"))
        assert hashlib.sha256(canonical.encode("utf-8")).hexdigest() == expected_sha, preset_id
    assert _DEFAULT_RETOUCH == {
        "engine": "professional", "face_slim": 0.0, "nose_slim": 0.0, "eye_enlarge": 0.0,
        "body_slim": 0.0, "normal_relight": 0.0, "identity_guard": 1.0,
    }
