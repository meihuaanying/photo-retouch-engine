"""P0 3: legacy state.json with original_dimensions=null is probed read-only and persisted."""
from __future__ import annotations

import json
from pathlib import Path

from PIL import Image

from photo_engine.bus import dispatch
from photo_engine.project import ProjectStore


def test_legacy_original_dimensions_null_is_backfilled_and_persisted(tmp_path):
    img = tmp_path / "legacy_dims.png"
    Image.new("RGB", (96, 64), (120, 110, 100)).save(img)
    opened = dispatch("project.open", {"source_path": str(img), "project_id": "p_legacy_dims", "max_working_side": 96})
    assert opened["ok"], opened
    state_path = Path(opened["data"]["project_dir"]) / "state.json"
    data = json.loads(state_path.read_text(encoding="utf-8"))
    assert data["original_dimensions"] == [96, 64]
    data["original_dimensions"] = None
    state_path.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")

    store = ProjectStore()
    store.evict("p_legacy_dims")
    proj = store.load("p_legacy_dims")
    assert proj.state["original_dimensions"] == [96, 64]
    on_disk = json.loads(state_path.read_text(encoding="utf-8"))
    assert on_disk["original_dimensions"] == [96, 64]
    assert "original_dimensions_backfilled_from_source" in proj.take_warnings()

    got = dispatch("project.get", {"project_id": "p_legacy_dims"})
    assert got["data"]["original_dimensions"] == [96, 64]
