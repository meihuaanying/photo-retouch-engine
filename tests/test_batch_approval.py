"""Phase 2B: strict batch approval state machine with real pixels, digest binding, resume and audits."""
from __future__ import annotations

import copy
import hashlib
import json
import os
import shutil
from pathlib import Path

import numpy as np
import pytest
from PIL import Image, ImageDraw

import synth_fixtures as sf
from photo_engine.batch import approvals as approvals_mod
from photo_engine.batch.guard import validate_out_norm
from photo_engine.bus import dispatch
from photo_engine.errors import EngineError
from photo_engine.presets import resolve_preset_planned_grade

MAX_SIDE = 800


def _sha(path) -> str:
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def _job(bdir) -> dict:
    return json.loads((Path(bdir) / "job.json").read_text(encoding="utf-8"))


def _manifest(bdir) -> dict:
    return json.loads((Path(bdir) / "preview-manifest.json").read_text(encoding="utf-8"))


def _deliver(bdir, text="已通过测试渠道把方案总览与面部对比图发给用户"):
    r = dispatch("batch.deliver_previews", {"batch_dir": str(bdir), "confirmation": text, "delivery_channel": "pytest_channel"})
    assert r["ok"], r
    return r


def _approve(bdir, sid="A", text="选 A"):
    r = dispatch("batch.approve", {"batch_dir": str(bdir), "scheme_id": sid, "user_confirmation": text})
    assert r["ok"], r
    return r


def _fresh_copy(src, tmp_path, name="batch_copy"):
    dest = tmp_path / name
    shutil.copytree(src, dest)
    return dest


@pytest.fixture(scope="module")
def assets(tmp_path_factory):
    root = tmp_path_factory.mktemp("batch_assets")
    imgdir = root / "imgs"
    imgdir.mkdir(parents=True, exist_ok=True)
    a = sf.portrait_array()
    Image.fromarray(a).save(imgdir / "out01.jpg", quality=95)
    Image.fromarray(np.clip(a.astype(np.int16) + 8, 0, 255).astype(np.uint8)).save(imgdir / "out02.jpg", quality=95)
    Image.fromarray(np.rot90(a, 2).copy()).save(imgdir / "in03.jpg", quality=95)
    shutil.copy(sf.plain_scene_img(root, "warm_interior"), imgdir / "in04.jpg")
    scene_map = {"out01": "outdoor", "out02": "outdoor", "in03": "indoor", "in04": "indoor"}
    sha_map = {p.name: _sha(p) for p in imgdir.iterdir()}
    return {"root": root, "imgdir": imgdir, "scene_map": scene_map, "sha_map": sha_map}


def _schemes():
    return [
        {"id": "A", "name": "方案A 净白微粉", "preset_id": "porcelain_rosy", "contour_preset": "P5_自然曲线精修"},
        {"id": "B", "name": "方案B 元气粉白", "preset_id": "vital_cream_rosy", "contour_preset": "P5_自然曲线精修"},
    ]


@pytest.fixture(scope="module")
def template_batch(assets, tmp_path_factory):
    bdir = Path(tmp_path_factory.mktemp("batch_tpl")) / "batch"
    r = dispatch(
        "batch.propose",
        {
            "batch_dir": str(bdir),
            "input_dir": str(assets["imgdir"]),
            "schemes": _schemes(),
            "scene_map": assets["scene_map"],
            "max_working_side": MAX_SIDE,
            "preview_max_side": MAX_SIDE,
        },
    )
    assert r["ok"], r
    return {"batch_dir": bdir, "propose": r}


@pytest.fixture(scope="module")
def finalized_batch(template_batch, tmp_path_factory):
    bdir = Path(tmp_path_factory.mktemp("batch_fin")) / "batch"
    shutil.copytree(template_batch["batch_dir"], bdir)
    _deliver(bdir)
    _approve(bdir, "A", "选 A")
    r = dispatch("batch.finalize", {"batch_dir": str(bdir), "out_dir": "final", "resume": True})
    assert r["ok"], r
    return {"batch_dir": bdir, "finalize": r}


def test_propose_success_status_and_preview_files(template_batch):
    data = template_batch["propose"]["data"]
    bdir = template_batch["batch_dir"]
    job = _job(bdir)
    assert job["status"] == "awaiting_selection" and job["approved"] is False
    assert job["preview_delivery"] is None and job["selected_scheme_id"] is None and job["approval_token"] is None
    assert data["status"] == "awaiting_selection"
    assert data["representative_ids"] == ["img_0001", "img_0002", "img_0003", "img_0004"]
    assert [s["id"] for s in data["schemes"]] == ["A", "B"]
    previews = [Path(p) for p in data["preview_files"]]
    assert previews and all(p.is_file() for p in previews)
    names = {p.name for p in previews}
    assert "方案总览.jpg" in names
    assert any(n.startswith("面部统一细节对比-") for n in names)
    assert "A-img_0001.jpg" in names and "B-img_0004.jpg" in names
    assert (bdir / "方案总览.jpg").is_file()
    assert (bdir / "schemes" / "A.json").is_file() and (bdir / "schemes" / "B.json").is_file()
    assert (bdir / "proposals.json").is_file() and (bdir / "preview-manifest.json").is_file()
    assert data["distinctness"]["pass"] is True
    with Image.open(bdir / "方案总览.jpg") as im:
        assert im.size[0] > 600 and im.size[1] > 400
        arr = np.asarray(im.convert("RGB"))
    assert arr[0:60].astype(np.float32).std() > 1.0  # header strip is not blank


def test_no_face_representative_face_compare_is_null_but_overview_present(template_batch):
    bdir = template_batch["batch_dir"]
    manifest = _manifest(bdir)
    face_files = manifest["face_compare_files"]
    # sorted filename order: img_0001=in03(portrait), img_0002=in04(landscape no face), img_0003=out01, img_0004=out02
    assert face_files["img_0002"] is None
    assert not (bdir / "面部统一细节对比-img_0002.jpg").exists()
    for rid in ("img_0001", "img_0003", "img_0004"):
        assert face_files[rid] and (bdir / face_files[rid]).is_file()
    for s in manifest["schemes"]:
        rep = next(r for r in s["representatives"] if r["id"] == "img_0002")
        assert rep["face_compare_path"] is None
        assert (bdir / rep["before_after_path"]).is_file()
        assert rep["before_after_sha256"] == _sha(bdir / rep["before_after_path"])
    assert (bdir / "方案总览.jpg").is_file()


def test_scheme_count_below_2_or_above_4_rejected(assets, tmp_path):
    bdir = tmp_path / "b_count"
    one = dispatch("batch.propose", {"batch_dir": str(bdir), "input_dir": str(assets["imgdir"]), "schemes": _schemes()[:1]})
    assert one["ok"] is False and one["error"]["code"] == "validation_error"
    many = _schemes() + [
        {"id": "C", "name": "C", "preset_id": "porcelain_rosy"},
        {"id": "D", "name": "D", "preset_id": "vital_cream_rosy"},
        {"id": "E", "name": "E", "preset_id": "natural_clear_base"},
    ]
    five = dispatch("batch.propose", {"batch_dir": str(bdir), "input_dir": str(assets["imgdir"]), "schemes": many})
    assert five["ok"] is False and five["error"]["code"] == "validation_error"


def test_scene_map_typo_key_is_rejected(assets, tmp_path):
    bdir = tmp_path / "b_typo"
    bad_map = dict(assets["scene_map"])
    bad_map["out99"] = "outdoor"
    r = dispatch("batch.propose", {"batch_dir": str(bdir), "input_dir": str(assets["imgdir"]), "schemes": _schemes(), "scene_map": bad_map})
    assert r["ok"] is False and r["error"]["code"] == "validation_error"
    assert "out99" in r["error"]["details"]["unknown_keys"]
    assert not (bdir / "job.json").exists()


def test_distinctness_failure_preserves_old_proposal_and_cleans_staging(template_batch, assets, tmp_path):
    bdir = _fresh_copy(template_batch["batch_dir"], tmp_path, "b_distinct")
    before_manifest = _sha(bdir / "preview-manifest.json")
    before_proposals = _sha(bdir / "proposals.json")
    before_schemes = {p.name: _sha(p) for p in (bdir / "schemes").iterdir()}
    before_job = (bdir / "job.json").read_bytes()
    base = resolve_preset_planned_grade("cream_warm_base")
    s1 = {"id": "A", "name": "几乎相同A", "grade": copy.deepcopy(base)}
    s2 = {"id": "B", "name": "几乎相同B", "grade": copy.deepcopy(base)}
    s2["grade"]["temperature"] = float(base["temperature"]) + 0.05
    r = dispatch(
        "batch.propose",
        {"batch_dir": str(bdir), "input_dir": str(assets["imgdir"]), "schemes": [s1, s2], "scene_map": assets["scene_map"], "max_working_side": MAX_SIDE, "preview_max_side": MAX_SIDE},
    )
    assert r["ok"] is False and r["error"]["code"] == "distinctness_failed"
    assert "distinctness" in r["error"]["details"] and r["error"]["details"]["distinctness"]["pass"] is False
    assert _sha(bdir / "preview-manifest.json") == before_manifest
    assert _sha(bdir / "proposals.json") == before_proposals
    assert {p.name: _sha(p) for p in (bdir / "schemes").iterdir()} == before_schemes
    assert (bdir / "job.json").read_bytes() == before_job
    leftovers = [p.name for p in bdir.iterdir() if p.name.startswith("._staging_") or p.name.startswith("._backup_")]
    assert leftovers == []


def test_repropose_after_approve_resets_approval(template_batch, assets, tmp_path):
    bdir = _fresh_copy(template_batch["batch_dir"], tmp_path, "b_repropose")
    _deliver(bdir)
    _approve(bdir, "A", "选 A")
    assert _job(bdir)["approved"] is True
    r = dispatch(
        "batch.propose",
        {"batch_dir": str(bdir), "input_dir": str(assets["imgdir"]), "schemes": _schemes(), "scene_map": assets["scene_map"], "max_working_side": MAX_SIDE, "preview_max_side": MAX_SIDE},
    )
    assert r["ok"], r
    job = _job(bdir)
    assert job["approved"] is False and job["approval_token"] is None and job["preview_delivery"] is None
    assert job["status"] == "awaiting_selection" and job["selected_scheme_id"] is None and job["approval_record"] is None
    assert job["proposal_run_id"] == r["data"]["proposal_run_id"]


def test_approve_without_deliver_rejected_without_byte_change(template_batch, tmp_path):
    bdir = _fresh_copy(template_batch["batch_dir"], tmp_path, "b_nodeliver")
    before = (bdir / "job.json").read_bytes()
    r = dispatch("batch.approve", {"batch_dir": str(bdir), "scheme_id": "A", "user_confirmation": "选 A"})
    assert r["ok"] is False and r["error"]["code"] == "approval_required"
    assert (bdir / "job.json").read_bytes() == before


def test_deliver_rejects_empty_or_mock_confirmation(template_batch, tmp_path):
    bdir = _fresh_copy(template_batch["batch_dir"], tmp_path, "b_baddeliver")
    before = (bdir / "job.json").read_bytes()
    for text in ("", "   ", "abc", "self-test", "fixture-test", "模拟交付给用户"):
        r = dispatch("batch.deliver_previews", {"batch_dir": str(bdir), "confirmation": text})
        assert r["ok"] is False and r["error"]["code"] == "validation_error", text
    assert (bdir / "job.json").read_bytes() == before


def test_deliver_then_approve_success_and_status_redacts_plaintext_token(template_batch, tmp_path):
    bdir = _fresh_copy(template_batch["batch_dir"], tmp_path, "b_approve")
    d = _deliver(bdir)
    assert d["data"]["preview_delivery"]["confirmation"]
    assert d["data"]["preview_delivery"]["manifest_sha256"] == _job(bdir)["manifest_sha256"]
    a = _approve(bdir, "A", "选 A")
    assert a["data"]["status"] == "approved" and a["state"]["batch_status"] == "approved"
    job = _job(bdir)
    token = job["approval_token"]
    assert token and len(token) == 64
    assert job["approved"] is True and job["selected_scheme_id"] == "A"
    assert job["approval_record"]["user_confirmation"] == "选 A"
    assert a["data"]["approval_token_sha256"] == hashlib.sha256(token.encode()).hexdigest()
    assert a["data"].get("approval_token") is None  # plaintext token is never returned to the caller
    st = dispatch("batch.status", {"batch_dir": str(bdir)})
    assert st["ok"]
    blob = json.dumps(st, ensure_ascii=False)
    assert token not in blob
    assert st["data"]["approval_token_sha256"] == hashlib.sha256(token.encode()).hexdigest()
    assert "approval_token" not in st["data"]


def test_repeat_approve_is_invalid_and_keeps_token(template_batch, tmp_path):
    bdir = _fresh_copy(template_batch["batch_dir"], tmp_path, "b_repeat")
    _deliver(bdir)
    _approve(bdir, "A", "选 A")
    token = _job(bdir)["approval_token"]
    r = dispatch("batch.approve", {"batch_dir": str(bdir), "scheme_id": "B", "user_confirmation": "再选 B"})
    assert r["ok"] is False and r["error"]["code"] == "approval_state_invalid"
    assert _job(bdir)["approval_token"] == token
    assert _job(bdir)["selected_scheme_id"] == "A"


def test_tamper_scheme_file_after_deliver_blocks_approve(template_batch, tmp_path):
    bdir = _fresh_copy(template_batch["batch_dir"], tmp_path, "b_tamper_scheme")
    _deliver(bdir)
    sp = bdir / "schemes" / "A.json"
    obj = json.loads(sp.read_text(encoding="utf-8"))
    obj["name"] = obj["name"] + "（篡改）"
    sp.write_text(json.dumps(obj, ensure_ascii=False), encoding="utf-8")
    r = dispatch("batch.approve", {"batch_dir": str(bdir), "scheme_id": "A", "user_confirmation": "选 A"})
    assert r["ok"] is False and r["error"]["code"] == "manifest_mismatch"
    assert _job(bdir)["approved"] is False


def test_tamper_proposals_or_manifest_after_approve_blocks_finalize(template_batch, tmp_path):
    # case 1: proposals.json byte append after approval
    b1 = _fresh_copy(template_batch["batch_dir"], tmp_path, "b_tamper_prop")
    _deliver(b1)
    _approve(b1, "A", "选 A")
    (b1 / "proposals.json").write_bytes((b1 / "proposals.json").read_bytes() + b"\n")
    r1 = dispatch("batch.finalize", {"batch_dir": str(b1), "out_dir": "final"})
    assert r1["ok"] is False and r1["error"]["code"] == "manifest_mismatch"
    # case 2: preview-manifest.json byte change after approval
    b2 = _fresh_copy(template_batch["batch_dir"], tmp_path, "b_tamper_manifest")
    _deliver(b2)
    _approve(b2, "A", "选 A")
    (b2 / "preview-manifest.json").write_bytes((b2 / "preview-manifest.json").read_bytes() + b"\n")
    r2 = dispatch("batch.finalize", {"batch_dir": str(b2), "out_dir": "final"})
    assert r2["ok"] is False and r2["error"]["code"] == "manifest_mismatch"


def test_finalize_before_approve_requires_approval(template_batch, tmp_path):
    bdir = _fresh_copy(template_batch["batch_dir"], tmp_path, "b_unapproved")
    r = dispatch("batch.finalize", {"batch_dir": str(bdir), "out_dir": "final"})
    assert r["ok"] is False and r["error"]["code"] == "approval_required"


def test_full_finalize_success_snow_audit_and_exif(finalized_batch, assets):
    fin = finalized_batch["finalize"]["data"]
    bdir = finalized_batch["batch_dir"]
    job = _job(bdir)
    report_path = Path(fin["report_path"])
    assert report_path.name == "final-report.json" and report_path.is_file()
    assert job["status"] == "completed" and job["final_report"] == str(report_path.resolve())
    report = json.loads(report_path.read_text(encoding="utf-8"))
    assert report["partial"] is False and report["cancelled"] is False
    assert report["counts"] == {"total": 4, "completed": 4, "reused": 0, "rendered": 4, "errors": 0}
    ss = report["snow_summary"]
    assert ss["pass"] is True and ss["mismatches"] == []
    assert ss["outdoor_total"] == 2 and ss["outdoor_snow_enabled"] == 2
    assert ss["indoor_or_unknown_total"] == 2 and ss["indoor_or_unknown_skipped"] == 2
    assert len(report["images"]) == 4
    for rep in report["images"]:
        assert rep["status"] == "ok" and rep["metadata_ok"] is True and rep["quality_gate_pass"] is True
        assert Path(rep["output_path"]).is_file()
    out_dir = Path(report["output_dir"])
    assert (out_dir / "in03.jpg").is_file() and (out_dir / "in04.jpg").is_file()
    assert (out_dir / "out01.jpg").is_file() and (out_dir / "out02.jpg").is_file()
    out_hashes_before = _sha(out_dir / "out01.jpg")
    # independent EXIF check: Orientation must be 1, sizes must be the upright original (1100x1000) and sources unchanged
    meta = approvals_mod.exporter_mod.verify_metadata_only(assets["imgdir"] / "out01.jpg", out_dir / "out01.jpg", 1100, 1000)
    assert meta["ok"] is True and meta["orientation_out"] == 1
    assert report["output_size_policy"] == "upright_original" and report["full_resolution"] is True
    assert report["export_max_side"] is None
    for rep in report["images"]:
        assert rep["original_dimensions"] == rep["output_dimensions"]
        with Image.open(rep["output_path"]) as im:
            assert list(im.size) == rep["output_dimensions"]
    assert _sha(assets["imgdir"] / "out01.jpg") == assets["sha_map"]["out01.jpg"]
    # snow-audit.jsonl is present with 4 valid JSON lines
    audit_lines = [json.loads(line) for line in (bdir / "snow-audit.jsonl").read_text(encoding="utf-8").splitlines() if line.strip()]
    assert len(audit_lines) == 4
    for a in audit_lines:
        if a["scene"] == "outdoor":
            assert a["snow_enabled"] is True and a["snow_skipped"] is False
        else:
            assert a["snow_enabled"] is False and a["snow_skipped"] is True and a["reason"] == "scene_indoor_skipped"
    assert out_hashes_before == _sha(out_dir / "out01.jpg")


def test_partial_rules_then_full_completion(template_batch, tmp_path):
    bdir = _fresh_copy(template_batch["batch_dir"], tmp_path, "b_partial")
    _deliver(bdir)
    _approve(bdir, "A", "选 A")
    p1 = dispatch("batch.finalize", {"batch_dir": str(bdir), "only": ["img_0001"], "out_dir": "final", "resume": True})
    assert p1["ok"], p1
    assert Path(p1["data"]["report_path"]).name == "final-report-final-partial.json"
    assert p1["data"]["partial"] is True and p1["data"]["status"] == "approved"
    assert p1["data"]["counts"]["total"] == 1 and p1["data"]["counts"]["completed"] == 1
    assert _job(bdir)["status"] == "approved"
    assert not (bdir / "final-report.json").exists()
    p2 = dispatch("batch.finalize", {"batch_dir": str(bdir), "only": None, "out_dir": "custom_out", "resume": True})
    assert p2["ok"], p2
    assert Path(p2["data"]["report_path"]).name == "final-report-custom_out-partial.json"
    assert p2["data"]["partial"] is True and p2["data"]["status"] == "approved"
    assert (bdir / "custom_out").is_dir()
    assert _job(bdir)["status"] == "approved"
    full = dispatch("batch.finalize", {"batch_dir": str(bdir), "only": None, "out_dir": "final", "resume": True})
    assert full["ok"], full
    assert Path(full["data"]["report_path"]).name == "final-report.json"
    assert full["data"]["partial"] is False and full["data"]["status"] == "completed"
    assert _job(bdir)["status"] == "completed"
    assert _job(bdir)["final_report"] == str((bdir / "final-report.json").resolve())
    assert full["data"]["snow_summary"]["pass"] is True
    assert full["data"]["counts"]["completed"] == 4


def test_resume_is_idempotent_and_tampered_output_is_rerendered(finalized_batch, tmp_path):
    bdir = _fresh_copy(finalized_batch["batch_dir"], tmp_path, "b_resume")
    out = bdir / "final"
    before = {p.name: _sha(p) for p in out.iterdir() if p.is_file()}
    r1 = dispatch("batch.finalize", {"batch_dir": str(bdir), "out_dir": "final", "resume": True})
    assert r1["ok"], r1
    assert r1["data"]["counts"]["reused"] == 4 and r1["data"]["counts"]["rendered"] == 0
    assert {p.name: _sha(p) for p in out.iterdir() if p.is_file()} == before
    rep1 = json.loads((bdir / "final-report.json").read_text(encoding="utf-8"))
    assert all(im["reused"] is True for im in rep1["images"])
    # tamper one output (draw black stroke) -> resume must detect sha mismatch and re-render only that one
    target = out / "out01.jpg"
    with Image.open(target) as im:
        im2 = im.convert("RGB")
    d = ImageDraw.Draw(im2)
    d.rectangle([10, 10, 200, 120], fill=(0, 0, 0))
    im2.save(target, quality=90)
    tampered_sha = _sha(target)
    assert tampered_sha != before["out01.jpg"]
    r2 = dispatch("batch.finalize", {"batch_dir": str(bdir), "out_dir": "final", "resume": True})
    assert r2["ok"], r2
    assert r2["data"]["counts"]["rendered"] == 1 and r2["data"]["counts"]["reused"] == 3
    assert _sha(target) == before["out01.jpg"]
    rep2 = json.loads((bdir / "final-report.json").read_text(encoding="utf-8"))
    statuses = {im["id"]: im for im in rep2["images"]}
    assert statuses["img_0003"]["reused"] is False and statuses["img_0003"]["status"] == "ok"  # out01 is img_0003
    assert all(statuses[k]["reused"] is True for k in ("img_0001", "img_0002", "img_0004"))


def test_out_dir_safety_and_input_dir_protected_without_listing(template_batch, tmp_path, monkeypatch):
    bdir = _fresh_copy(template_batch["batch_dir"], tmp_path, "b_safety")
    sources = [str(bdir / "final" / "x.jpg")]
    for bad in ("../outside", "C:\\temp\\x", "/abs/path", "a/../b", ".", "", "schemes", "proposal-previews"):
        with pytest.raises(EngineError) as ei:
            validate_out_norm(bdir, bad, sources)
        assert ei.value.code in {"validation_error", "protected_path"}, bad
    # out_dir equal to an input image's directory is rejected
    with pytest.raises(EngineError) as ei2:
        validate_out_norm(bdir, "final", [str(bdir / "final" / "in03.jpg")])
    assert ei2.value.code == "protected_path"
    assert validate_out_norm(bdir, "final", []) == "final"

    from photo_engine import paths as paths_mod

    cfg = paths_mod.get_protected_directories()
    protected_input_dir = str(cfg[0])
    calls = []
    real_scandir = os.scandir

    def spy_scandir(path="."):
        calls.append(str(path))
        return real_scandir(path)

    monkeypatch.setattr(os, "scandir", spy_scandir)
    nb = tmp_path / "b_protected"
    r = dispatch("batch.propose", {"batch_dir": str(nb), "input_dir": protected_input_dir, "schemes": _schemes()})
    assert r["ok"] is False and r["error"]["code"] == "protected_path"
    assert not any(os.path.normcase(os.path.abspath(str(protected_input_dir))) in os.path.normcase(os.path.abspath(c)) for c in calls), calls[:5]
    assert not (nb / "job.json").exists()


def test_cancel_during_finalize_stops_at_safe_boundary_and_resume_completes(template_batch, tmp_path, monkeypatch):
    bdir = _fresh_copy(template_batch["batch_dir"], tmp_path, "b_cancel")
    _deliver(bdir)
    _approve(bdir, "A", "选 A")
    state = {"n": 0}

    def hook(batch_dir, image_id):
        state["n"] += 1
        if state["n"] == 1:
            (Path(batch_dir) / "CANCEL.requested").write_text("cancel-after-first", encoding="utf-8")

    monkeypatch.setattr(approvals_mod, "after_image_done_hook", hook)
    r = dispatch("batch.finalize", {"batch_dir": str(bdir), "out_dir": "final", "resume": True})
    assert r["ok"] is False and r["error"]["code"] == "batch_cancelled"
    report_path = Path(r["error"]["details"]["report_path"])
    assert report_path.is_file()
    report = json.loads(report_path.read_text(encoding="utf-8"))
    assert report["cancelled"] is True
    assert len(report["completed"]) == 1 and len(report["remaining"]) == 3
    assert report["counts"]["total"] == 4 and report["counts"]["completed"] == 1
    job = _job(bdir)
    assert job["status"] != "completed"
    assert job["status"] == "approved"
    assert not (bdir / "CANCEL.requested").exists()
    assert (bdir / "final" / "in03.jpg").is_file()
    # resume after cancel: one reused + three rendered -> completed
    monkeypatch.setattr(approvals_mod, "after_image_done_hook", lambda batch_dir, image_id: None)
    r2 = dispatch("batch.finalize", {"batch_dir": str(bdir), "out_dir": "final", "resume": True})
    assert r2["ok"], r2
    assert r2["data"]["status"] == "completed"
    assert r2["data"]["counts"]["reused"] == 1 and r2["data"]["counts"]["rendered"] == 3
    assert r2["data"]["snow_summary"]["pass"] is True


def test_batch_status_and_cancel_flag(template_batch, tmp_path):
    bdir = _fresh_copy(template_batch["batch_dir"], tmp_path, "b_status")
    st = dispatch("batch.status", {"batch_dir": str(bdir)})
    assert st["ok"] and st["data"]["status"] == "awaiting_selection" and st["data"]["approved"] is False
    assert st["state"]["batch_id"] == st["data"]["batch_id"] and st["state"]["batch_status"] == "awaiting_selection"
    c = dispatch("batch.cancel", {"batch_dir": str(bdir)})
    assert c["ok"] and c["data"]["cancel_requested"] is True
    assert (bdir / "CANCEL.requested").is_file()
    # stale flag is cleared when a new finalize starts (still unapproved here -> approval_required but flag cleared)
    f = dispatch("batch.finalize", {"batch_dir": str(bdir), "out_dir": "final"})
    assert f["ok"] is False and f["error"]["code"] == "approval_required"
    assert not (bdir / "CANCEL.requested").exists()
    missing = dispatch("batch.status", {"batch_dir": str(tmp_path / "does_not_exist")})
    assert missing["ok"] is False and missing["error"]["code"] == "batch_not_found"


def test_finalize_metadata_source_path_donor_priority_and_fallback(template_batch, assets, tmp_path, monkeypatch):
    """batch.finalize verifies EXIF against im/job metadata_source_path donors, else falls back to im['source']."""
    donor_item = tmp_path / "donor_item.jpg"
    donor_job = tmp_path / "donor_job.jpg"
    shutil.copy(assets["imgdir"] / "out01.jpg", donor_item)
    shutil.copy(assets["imgdir"] / "out02.jpg", donor_job)

    preserve_calls: list[Path] = []
    verify_calls: list[Path] = []

    def _fake_prepare(source, cache_dir, export_max_side):
        return {
            "working_path": str(tmp_path / "unused_working.png"),
            "working_sha256": "0" * 64,
            "original_dimensions": [16, 16],
            "output_dimensions": [16, 16],
        }

    def _fake_render(working_rgb, working_sha, scheme, **kwargs):
        return {
            "rgb": np.full((16, 16, 3), 0.5, dtype=np.float32),
            "snow_report": {"enabled": False, "skipped": True, "reason": "test_stub"},
        }

    def _fake_preserve(source, output, width, height):
        preserve_calls.append(Path(source))
        return {"ok": True, "metadata_source_path": str(Path(source).resolve()), "failed_checks": []}

    def _fake_verify(source, output, width, height):
        verify_calls.append(Path(source))
        return {"ok": True, "mode": "verify_only", "metadata_source_path": str(Path(source).resolve())}

    monkeypatch.setattr(approvals_mod, "prepare_export_working", _fake_prepare)
    monkeypatch.setattr(approvals_mod, "read_png_rgb", lambda path: np.zeros((16, 16, 3), dtype=np.float32))
    monkeypatch.setattr(approvals_mod, "render_scheme_for_image", _fake_render)
    monkeypatch.setattr(approvals_mod.exporter_mod, "preserve_and_verify", _fake_preserve)
    monkeypatch.setattr(approvals_mod.exporter_mod, "verify_metadata_only", _fake_verify)

    def _prepared(name, mutate):
        bdir = _fresh_copy(template_batch["batch_dir"], tmp_path, name)
        _deliver(bdir)
        _approve(bdir, "A", "选 A")
        job = _job(bdir)
        mutate(job)
        (bdir / "job.json").write_text(json.dumps(job, ensure_ascii=False, indent=2), encoding="utf-8")
        return bdir

    # --- run 1: item-level donor, empty value and missing key fall back to the pixel source ------
    def _mutate_items(job):
        job["images"][0]["metadata_source_path"] = str(donor_item)
        job["images"][1]["metadata_source_path"] = ""
        # images[2] has no key at all
        assert "metadata_source_path" not in job and all("metadata_source_path" not in im for im in job["images"][2:])

    b1 = _prepared("b_donor_item", _mutate_items)
    srcs = {im["id"]: str(Path(im["source"]).resolve()) for im in _job(b1)["images"]}
    only = ["img_0001", "img_0002", "img_0003"]
    r = dispatch("batch.finalize", {"batch_dir": str(b1), "out_dir": "final", "only": only})
    assert r["ok"], r
    assert preserve_calls == [donor_item.resolve(), Path(srcs["img_0002"]), Path(srcs["img_0003"])]
    report = json.loads(Path(r["data"]["report_path"]).read_text(encoding="utf-8"))
    by_id = {im["id"]: im for im in report["images"]}
    assert by_id["img_0001"]["metadata_source_path"] == str(donor_item.resolve())
    assert by_id["img_0002"]["metadata_source_path"] == srcs["img_0002"]
    assert by_id["img_0003"]["metadata_source_path"] == srcs["img_0003"]
    prov = _job(b1)["output_provenance"]["final"]
    assert prov["img_0001"]["metadata_source_path"] == str(donor_item.resolve())
    # provenance keeps source_path as the pixel source (existing field semantics unchanged)
    assert prov["img_0001"]["source_path"] == srcs["img_0001"]
    assert prov["img_0002"]["metadata_source_path"] == srcs["img_0002"]
    for rid in only:
        assert (b1 / "final" / Path(srcs[rid]).with_suffix(".jpg").name).is_file()

    # resume with the same donors reuses outputs and verifies metadata against the donors
    preserve_calls.clear()
    verify_calls.clear()
    r2 = dispatch("batch.finalize", {"batch_dir": str(b1), "out_dir": "final", "only": only, "resume": True})
    assert r2["ok"], r2
    assert r2["data"]["counts"]["reused"] == 3 and r2["data"]["counts"]["rendered"] == 0
    assert preserve_calls == []
    assert verify_calls == [donor_item.resolve(), Path(srcs["img_0002"]), Path(srcs["img_0003"])]

    # --- run 2: job-level default donor; a non-empty item donor still wins over it ---------------
    def _mutate_job(job):
        job["metadata_source_path"] = str(donor_job)
        job["images"][0]["metadata_source_path"] = "   "
        job["images"][1]["metadata_source_path"] = str(donor_item)
        # images[2] keeps no key -> inherits the job-level default

    b2 = _prepared("b_donor_job", _mutate_job)
    preserve_calls.clear()
    r3 = dispatch("batch.finalize", {"batch_dir": str(b2), "out_dir": "final", "only": only})
    assert r3["ok"], r3
    assert preserve_calls == [donor_job.resolve(), donor_item.resolve(), donor_job.resolve()]
