"""Protected-directory floor: local/env overrides may only ADD, never remove default guards."""
from __future__ import annotations

import json
import os
from pathlib import Path

import pytest
import yaml

from photo_engine import config as config_mod
from photo_engine import paths as paths_mod
from photo_engine.errors import EngineError


@pytest.fixture(autouse=True)
def _clean_protection_env(monkeypatch):
    for name in ("PHOTO_ENGINE_LOCAL_CONFIG", "PHOTO_ENGINE_PROTECTED_DIRECTORIES",
                 "PGR_SCRIPTS_DIR", "P5_SOURCES_DIR"):
        monkeypatch.delenv(name, raising=False)


def _default_dirs() -> list[str]:
    data = yaml.safe_load(config_mod.config_path().read_text(encoding="utf-8"))
    return list(data["engine"]["security"]["protected_directories"])


def _norm_set(items) -> set[str]:
    return {paths_mod._norm(str(p)) for p in items}


def _assert_all_defaults_protected(defaults: list[str]) -> None:
    for d in defaults:
        probe = os.path.join(d, "__config_override_nonexistent_probe__.jpg")
        with pytest.raises(EngineError) as ei:
            paths_mod.assert_path_not_protected(probe)
        assert ei.value.code == "protected_path"


def test_default_protection_list_is_intact_six_directories():
    defaults = _default_dirs()
    assert len(defaults) == 6
    assert len(_norm_set(defaults)) == 6
    assert not Path(config_mod.local_config_path()).exists()
    assert _norm_set(config_mod.load_config()["engine"]["security"]["protected_directories"]) == _norm_set(defaults)


def test_local_override_deep_merges_and_appends_protected_dirs(tmp_path, monkeypatch):
    defaults = _default_dirs()
    default_cfg = config_mod.load_config()
    extra = tmp_path / "local_only_extra"
    local = tmp_path / "local.yaml"
    local.write_text(
        "engine:\n"
        "  port: 9876\n"
        "  security:\n"
        "    protected_directories:\n"
        f"      - '{extra.as_posix()}'\n"
        "  pipeline:\n"
        "    preview_max_side: 777\n",
        encoding="utf-8",
    )
    monkeypatch.setenv("PHOTO_ENGINE_LOCAL_CONFIG", str(local))
    cfg = config_mod.load_config()
    assert cfg["engine"]["port"] == 9876
    assert cfg["engine"]["pipeline"]["preview_max_side"] == 777
    effective = cfg["engine"]["security"]["protected_directories"]
    assert _norm_set(defaults) <= _norm_set(effective)
    assert paths_mod._norm(extra) in _norm_set(effective)
    assert len(effective) == len(defaults) + 1
    assert _norm_set(paths_mod.get_protected_directories()) == _norm_set(effective)
    _assert_all_defaults_protected(defaults)
    with pytest.raises(EngineError) as ei:
        paths_mod.assert_path_not_protected(extra / "x.jpg")
    assert ei.value.code == "protected_path"
    paths_mod.assert_path_not_protected(tmp_path / "allowed.jpg")
    # keys not present in the local override are unchanged from default.yaml
    assert cfg["engine"]["pipeline"]["cpu_only_default"] == default_cfg["engine"]["pipeline"]["cpu_only_default"]
    assert cfg["mcp"] == default_cfg["mcp"]
    assert cfg["engine"]["pgr_scripts_dir"] == default_cfg["engine"]["pgr_scripts_dir"]


@pytest.mark.parametrize("env_value,has_fake", [("[]", False), ('["Z:/only_fake_dir"]', True)])
def test_env_protected_dirs_are_appended_not_replaced(env_value, has_fake, tmp_path, monkeypatch):
    defaults = _default_dirs()
    monkeypatch.setenv("PHOTO_ENGINE_PROTECTED_DIRECTORIES", env_value)
    cfg = config_mod.load_config()
    effective = cfg["engine"]["security"]["protected_directories"]
    assert _norm_set(defaults) <= _norm_set(effective)
    guard_dirs = paths_mod.get_protected_directories()
    assert _norm_set(defaults) <= _norm_set(guard_dirs)
    if has_fake:
        assert paths_mod._norm("Z:/only_fake_dir") in _norm_set(effective)
        assert paths_mod._norm("Z:/only_fake_dir") in _norm_set(guard_dirs)
        with pytest.raises(EngineError) as ei:
            paths_mod.assert_path_not_protected("Z:/only_fake_dir/x.jpg")
        assert ei.value.code == "protected_path"
    _assert_all_defaults_protected(defaults)
    paths_mod.assert_path_not_protected(tmp_path / "allowed_probe.jpg")  # not rejected


@pytest.mark.parametrize("local_body", [
    "engine:\n  security:\n    protected_directories: []\n",
    "engine:\n  security:\n    protected_directories:\n      - 'Z:/local_fake_only'\n",
])
def test_local_empty_or_fake_list_never_clears_defaults(local_body, tmp_path, monkeypatch):
    defaults = _default_dirs()
    local = tmp_path / "local.yaml"
    local.write_text(local_body, encoding="utf-8")
    monkeypatch.setenv("PHOTO_ENGINE_LOCAL_CONFIG", str(local))
    cfg = config_mod.load_config()
    assert _norm_set(defaults) <= _norm_set(cfg["engine"]["security"]["protected_directories"])
    assert _norm_set(defaults) <= _norm_set(paths_mod.get_protected_directories())
    _assert_all_defaults_protected(defaults)
    if "local_fake_only" in local_body:
        with pytest.raises(EngineError) as ei:
            paths_mod.assert_path_not_protected("Z:/local_fake_only/x.jpg")
        assert ei.value.code == "protected_path"


def test_local_extra_protected_directories_is_merged_as_append(tmp_path, monkeypatch):
    defaults = _default_dirs()
    extra = tmp_path / "extra_from_local"
    local = tmp_path / "local.yaml"
    local.write_text(
        "engine:\n  security:\n    extra_protected_directories:\n"
        f"      - '{extra.as_posix()}'\n", encoding="utf-8")
    monkeypatch.setenv("PHOTO_ENGINE_LOCAL_CONFIG", str(local))
    cfg = config_mod.load_config()
    assert _norm_set(defaults) <= _norm_set(cfg["engine"]["security"]["protected_directories"])
    assert paths_mod._norm(extra) in _norm_set(paths_mod.get_protected_directories())
    with pytest.raises(EngineError) as ei:
        paths_mod.assert_path_not_protected(extra / "x.jpg")
    assert ei.value.code == "protected_path"


def test_get_protected_directories_defends_against_direct_dict_cfg():
    defaults = _default_dirs()
    for cfg in ({}, {"engine": {}}, {"engine": {"security": {"protected_directories": []}}},
                {"engine": {"security": {"protected_directories": ["Z:/direct_fake"]}}}):
        guard = paths_mod.get_protected_directories(cfg)
        assert _norm_set(defaults) <= _norm_set(guard)
        _assert_all_defaults_protected(defaults)
        if "Z:/direct_fake" in str(cfg):
            assert paths_mod._norm("Z:/direct_fake") in _norm_set(guard)
            with pytest.raises(EngineError) as ei:
                paths_mod.assert_path_not_protected("Z:/direct_fake/x.jpg", cfg=cfg)
            assert ei.value.code == "protected_path"


def test_effective_pgr_scripts_dir_is_always_protected_from_direct_cfg(tmp_path):
    custom_scripts = tmp_path / "custom_skill" / "scripts"
    cfg = {"engine": {"security": {"protected_directories": []},
                      "pgr_scripts_dir": str(custom_scripts)}}
    guard = paths_mod.get_protected_directories(cfg)
    assert paths_mod._norm(custom_scripts) in _norm_set(guard)
    with pytest.raises(EngineError) as ei:
        paths_mod.assert_path_not_protected(custom_scripts / "do_not_touch.py", cfg=cfg)
    assert ei.value.code == "protected_path"


def test_env_invalid_entries_are_ignored_without_losing_defaults(monkeypatch):
    defaults = _default_dirs()
    monkeypatch.setenv("PHOTO_ENGINE_PROTECTED_DIRECTORIES", json.dumps(["Z:/valid_fake", 123, None, "", []]))
    cfg = config_mod.load_config()
    effective = cfg["engine"]["security"]["protected_directories"]
    assert _norm_set(defaults) <= _norm_set(effective)
    assert paths_mod._norm("Z:/valid_fake") in _norm_set(effective)
    assert len(effective) == len(defaults) + 1
    # malformed JSON is ignored entirely; the default floor still applies
    monkeypatch.setenv("PHOTO_ENGINE_PROTECTED_DIRECTORIES", "{not-json")
    assert _norm_set(config_mod.load_config()["engine"]["security"]["protected_directories"]) == _norm_set(defaults)
    _assert_all_defaults_protected(defaults)


def test_assert_path_not_protected_fails_closed_when_resolve_raises(monkeypatch, tmp_path):
    defaults = _default_dirs()

    def _boom(self, *args, **kwargs):
        raise OSError(22, "simulated resolve failure")

    monkeypatch.setattr(Path, "resolve", _boom)
    with pytest.raises(EngineError) as ei:
        paths_mod.assert_path_not_protected(os.path.join(defaults[0], "__resolve_probe__.jpg"))
    assert ei.value.code == "protected_path"
    # an allowed path still returns a usable normalized absolute Path
    allowed = paths_mod.assert_path_not_protected(tmp_path / "still_allowed.jpg")
    assert allowed.is_absolute()
