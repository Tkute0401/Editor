from __future__ import annotations

import csv
from pathlib import Path
from unittest.mock import patch

import tools.video_editor.cli as cli
from tools.video_editor.config import load_config
from tools.video_editor.global_library import (
    audit_used_assets_for_risk,
    clear_global_library_asset,
    generate_license_registry,
    resolve_music_path,
    resolve_overlay_path,
    resolve_sfx_path,
    search_global_library,
)
from tools.video_editor.schemas import EditBlueprint, EditCut, MediaItem, ProjectManifest, SfxTrigger


def _setup_lib(tmp_path: Path, monkeypatch):
    monkeypatch.setenv("VIDEO_EDITOR_STORAGE_ROOT", str(tmp_path / "storage"))
    cfg = load_config()
    cfg.global_library_root.mkdir(parents=True, exist_ok=True)
    return cfg


def test_excluded_flag_set_and_resolvers_skip_excluded(tmp_path: Path, monkeypatch):
    cfg = _setup_lib(tmp_path, monkeypatch)
    proj = tmp_path / "proj"
    proj.mkdir(parents=True, exist_ok=True)

    # Create a flagged X2Download file and a Boom Library file + clean fallback
    rip_overlay = cfg.global_library_root / "packs" / "motion_background" / "x2download.app-loop.mp4"
    rip_overlay.parent.mkdir(parents=True, exist_ok=True)
    rip_overlay.write_bytes(b"fake")

    bad_sfx = cfg.global_library_root / "sfx" / "boom_library_whoosh.wav"
    bad_sfx.parent.mkdir(parents=True, exist_ok=True)
    bad_sfx.write_bytes(b"bad")

    res = generate_license_registry(cfg)
    assert res["excluded_count"] == 2
    assert res["flagged_count"] == 2

    csv_path = cfg.global_library_root / "LICENSE_REGISTRY.csv"
    with csv_path.open("r", encoding="utf-8") as fh:
        rows = {r["path"]: r for r in csv.DictReader(fh)}
    assert rows["packs/motion_background/x2download.app-loop.mp4"]["excluded"] == "true"
    assert rows["sfx/boom_library_whoosh.wav"]["excluded"] == "true"

    # Flag off by default: resolvers allow excluded assets; flag on: resolvers skip excluded files without deleting them
    assert rip_overlay.exists()
    assert bad_sfx.exists()
    assert resolve_overlay_path("x2download.app-loop.mp4", proj, cfg) == rip_overlay
    assert resolve_sfx_path("boom_library_whoosh.wav", proj, cfg) == bad_sfx

    cfg_on = cfg.__class__(**{**cfg.__dict__, "enforce_license_gate": True})
    assert resolve_overlay_path("x2download.app-loop.mp4", proj, cfg_on) is None
    assert resolve_sfx_path("boom_library_whoosh.wav", proj, cfg_on) is None
    search_res = search_global_library("boom_library", cfg_on)
    assert search_res["local"] == []


def test_library_clear_marks_cleared_and_resolver_prefers_cleared(tmp_path: Path, monkeypatch):
    cfg = _setup_lib(tmp_path, monkeypatch)
    proj = tmp_path / "proj"
    proj.mkdir(parents=True, exist_ok=True)

    # Two tracks matching "pulse" in music/ subdirs: alphabetically first is uncleared, second is cleared
    uncleared = cfg.global_library_root / "music" / "a_pack" / "pulse.wav"
    cleared = cfg.global_library_root / "music" / "z_cleared" / "pulse.wav"
    uncleared.parent.mkdir(parents=True, exist_ok=True)
    cleared.parent.mkdir(parents=True, exist_ok=True)
    uncleared.write_bytes(b"uncleared")
    cleared.write_bytes(b"cleared")

    generate_license_registry(cfg)
    # Clear the z_cleared file via API/CLI helper
    clr = clear_global_library_asset(
        "music/z_cleared/pulse.wav",
        license_kind="cc0",
        source_url="https://freesound.org/people/demo/sounds/1/",
        proof_file="proofs/freesound_1.png",
        cfg=cfg,
    )
    assert clr["ok"] is True
    assert clr["cleared"] is True

    # Re-scanning LICENSE_REGISTRY must preserve cleared=true
    res2 = generate_license_registry(cfg)
    assert res2["cleared_count"] == 1

    # Resolver must prefer the cleared asset even though a_pack sorts before z_cleared
    picked = resolve_music_path("pulse.wav", proj, cfg)
    assert picked == cleared

    # Risk audit on a blueprint using the cleared track reports 0 warnings
    bp = EditBlueprint(
        project_slug="p",
        target_format="format_1_shorts",
        mentor_council=["TestMentor"],
        lead_editor="TestLead",
        cuts=[EditCut(clip_id="raw_001", source_start=0.0, source_end=2.0)],
        music_track="pulse.wav",
        sfx=[],
    )
    man = ProjectManifest(
        project_slug="p",
        target_format="format_1_shorts",
        items=[MediaItem(clip_id="raw_001", orig_filename="a.mp4", relative_path="01_input/raw_a/a.mp4", category="raw", license="public_domain")],
    )
    audit = audit_used_assets_for_risk(bp, man, proj, cfg, write_report=True, client_delivery=True)
    assert audit["unknown_assets"] == []
    assert audit["blocked"] is False


def test_client_delivery_blocks_unknown_license_while_default_warns(tmp_path: Path, monkeypatch, capsys):
    cfg = _setup_lib(tmp_path, monkeypatch)
    proj = cfg.projects_root / "p_client"
    (proj / "01_input" / "raw_a").mkdir(parents=True, exist_ok=True)
    (proj / "02_index").mkdir(parents=True, exist_ok=True)
    (proj / "03_blueprint").mkdir(parents=True, exist_ok=True)
    (proj / "04_output").mkdir(parents=True, exist_ok=True)
    raw_file = proj / "01_input" / "raw_a" / "raw.mp4"
    raw_file.write_bytes(b"raw")

    # Uncleared SFX in global_library (UNKNOWN license)
    sfx_file = cfg.global_library_root / "sfx" / "mystery_hit.wav"
    sfx_file.parent.mkdir(parents=True, exist_ok=True)
    sfx_file.write_bytes(b"wav")
    generate_license_registry(cfg)

    man = ProjectManifest(
        project_slug="p_client",
        target_format="format_1_shorts",
        items=[MediaItem(clip_id="raw_001", orig_filename="raw.mp4", relative_path="01_input/raw_a/raw.mp4", category="raw", duration_sec=2.0)],
    )
    (proj / "02_index" / "manifest.json").write_text(man.model_dump_json(indent=2), encoding="utf-8")
    (proj / "02_index" / "transcript.json").write_text(
        "[]",
        encoding="utf-8",
    )
    bp = EditBlueprint(
        project_slug="p_client",
        target_format="format_1_shorts",
        mentor_council=["TestMentor"],
        lead_editor="TestLead",
        cuts=[EditCut(clip_id="raw_001", source_start=0.0, source_end=2.0)],
        sfx=[SfxTrigger(sfx_name="mystery_hit.wav", timeline_at=0.5)],
    )
    (proj / "03_blueprint" / "edit_blueprint.json").write_text(bp.model_dump_json(indent=2), encoding="utf-8")
    (proj / "03_blueprint" / "storyboard.md").write_text("# Storyboard\n", encoding="utf-8")
    from tools.video_editor.workflow_gates import approve_storyboard

    approve_storyboard(proj)

    # Flag off by default: neither client_delivery nor default render blocks on unknown license
    with patch("tools.video_editor.cli.render_final_mp4", return_value={"passed": True}) as mock_render, patch(
        "tools.video_editor.planner.audit_beat_sheet_coverage", return_value=[]
    ), patch("tools.video_editor.cli.run_preflight") as mock_pre:
        mock_pre.return_value.remotion_ready = False
        rc_off = cli.main(["render", "--project", "p_client", "--yes-ffmpeg-cards"])
        assert rc_off == 0
        assert mock_render.called

    # Flag ON: with --client-delivery, cli render blocks BEFORE render_final_mp4 runs
    monkeypatch.setenv("VIDEO_EDITOR_ENFORCE_LICENSE_GATE", "true")
    with patch("tools.video_editor.cli.render_final_mp4") as mock_render, patch(
        "tools.video_editor.planner.audit_beat_sheet_coverage", return_value=[]
    ):
        rc_block = cli.main(["render", "--project", "p_client", "--client-delivery", "--yes-ffmpeg-cards"])
        assert rc_block == 1
        assert not mock_render.called

        # Without --client-delivery, render proceeds (logs warning only)
        mock_render.return_value = {"passed": True}
        with patch("tools.video_editor.cli.run_preflight") as mock_pre:
            mock_pre.return_value.remotion_ready = False
            rc_warn = cli.main(["render", "--project", "p_client", "--yes-ffmpeg-cards"])
            assert rc_warn == 0
            assert mock_render.called
            out = capsys.readouterr()
            assert "ASSET_LICENSE_RISK" in out.out
