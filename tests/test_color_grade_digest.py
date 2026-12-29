"""P0 2: different color.grade trials at the same state token must never overwrite each other."""
from __future__ import annotations

import hashlib
from pathlib import Path

import numpy as np
from PIL import Image

import synth_fixtures as sf
from photo_engine.bus import dispatch


def _pixels(path: str) -> np.ndarray:
    with Image.open(path) as im:
        return np.asarray(im.convert("RGB"), dtype=np.uint8)


def test_color_grade_trial_artifacts_follow_full_trial_parameters(tmp_path):
    img = sf.portrait_img(tmp_path, "trial_digest.jpg")
    opened = dispatch("project.open", {"source_path": str(img), "project_id": "p_trial_digest", "max_working_side": 1000})
    assert opened["ok"], opened
    pid, tok = opened["data"]["project_id"], opened["state"]["state_token"]
    rt = dispatch("portrait.retouch", {"project_id": pid, "params": {}, "max_side": 1000, "expected_state_token": tok})
    assert rt["ok"], rt
    tok = rt["state"]["state_token"]

    r1 = dispatch(
        "color.grade",
        {"project_id": pid, "preset_id": "porcelain_rosy", "grade_delta": {"exposure": 0.03}, "max_side": 600},
    )
    assert r1["ok"], r1
    a1 = r1["artifacts"]
    assert all(a1.get(k) for k in ("preview", "comparison", "detail")), a1
    p1 = Path(a1["preview"])
    first_hash = hashlib.sha256(p1.read_bytes()).hexdigest()

    r2 = dispatch(
        "color.grade",
        {"project_id": pid, "preset_id": "porcelain_rosy",
         "grade_delta": {"exposure": 0.03, "temperature": -6.0}, "max_side": 600},
    )
    assert r2["ok"], r2
    a2 = r2["artifacts"]
    for key in ("preview", "comparison", "detail"):
        assert a1[key] != a2[key], (key, a1[key], a2[key])
        assert Path(a1[key]).is_file() and Path(a2[key]).is_file()
    assert hashlib.sha256(p1.read_bytes()).hexdigest() == first_hash  # first trial not overwritten
    assert not np.array_equal(_pixels(a1["preview"]), _pixels(a2["preview"]))

    # state must be unchanged by both trial renders (same token, same revision)
    cur = dispatch("project.get", {"project_id": pid})
    assert cur["state"]["state_token"] == tok
    assert r1["state"]["state_token"] == r2["state"]["state_token"] == tok
