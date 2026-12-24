"""Gate 2 boundary challenger regression tests for licensing, risk auditing, and effect timeline bounds."""

from __future__ import annotations

from dataclasses import replace
from pathlib import Path

from tools.video_editor.config import load_config
from tools.video_editor.global_library import (
    audit_used_assets_for_risk,
    enforce_copyright_free,
    resolve_ambient_path,
)
from tools.video_editor.schemas import EditBlueprint, EditCut, MediaItem, ProjectManifest, SfxTrigger
from tools.video_editor.workflow_gates import select_catalog_effects_for_blueprint


def test_audit_used_assets_flags_disallowed_project_audio_and_overlay_in_longform(tmp_path: Path) -> None:
    """Project-local 01_input/audio & 01_input/overlays files with shortform/unknown names must be flagged in long-form."""
    cfg_base = load_config()
    cfg = replace(
        cfg_base,
        repo_root=tmp_path,
        storage_root=tmp_path / "storage",
        projects_root=tmp_path / "storage" / "projects",
    )
    proj = cfg.projects_root / "proj_risk"
    (proj / "01_input" / "audio").mkdir(parents=True, exist_ok=True)
    (proj / "01_input" / "overlays").mkdir(parents=True, exist_ok=True)
    (proj / "01_input" / "raw").mkdir(parents=True, exist_ok=True)
    (proj / "04_output").mkdir(parents=True, exist_ok=True)

    (proj / "01_input" / "audio" / "giphy_whoosh.wav").write_bytes(b"RIFF0000WAVEfmt ")
    (proj / "01_input" / "audio" / "unknown_track.mp3").write_bytes(b"ID3" + b"\x00" * 32)
    (proj / "01_input" / "overlays" / "giphy_ov.mp4").write_bytes(b"0" * 128)

    mf = ProjectManifest(
        project_slug="proj_risk",
        target_format="format_2_youtube",
        items=[
            MediaItem(
                clip_id="raw_001",
                category="raw",
                orig_filename="r.mp4",
                relative_path="01_input/raw/r.mp4",
                duration_sec=5.0,
            ),
        ],
    )
    bp = EditBlueprint(
        project_slug="proj_risk",
        target_format="format_2_youtube",
        cuts=[EditCut(clip_id="raw_001", source_start=0.0, source_end=4.0)],
        sfx=[SfxTrigger(sfx_name="giphy_whoosh", timeline_at=1.0)],
        music_track="unknown_track",
        texture_overlay="01_input/overlays/giphy_ov.mp4",
        mentor_council=["qa"],
        lead_editor="qa",
    )
    res_off = audit_used_assets_for_risk(bp, mf, proj, cfg, target_format="format_2_youtube")
    assert res_off["blocked"] is False
    cfg_on = replace(cfg, enforce_license_gate=True)
    res = audit_used_assets_for_risk(bp, mf, proj, cfg_on, target_format="format_2_youtube")
    flagged_roles = {a["role"] for a in res["unknown_assets"]}
    assert res["blocked"] is True
    assert {"sfx", "music", "texture_overlay"}.issubset(flagged_roles), res


def test_resolve_ambient_path_enforces_copyright_gate_on_project_audio(tmp_path: Path) -> None:
    """resolve_ambient_path must block clip_cafe across all formats and shortform-only names in long-form."""
    cfg_base = load_config()
    cfg = replace(
        cfg_base,
        repo_root=tmp_path,
        storage_root=tmp_path / "storage",
        projects_root=tmp_path / "storage" / "projects",
    )
    proj = cfg.projects_root / "proj_amb"
    (proj / "01_input" / "audio").mkdir(parents=True, exist_ok=True)
    (proj / "01_input" / "audio" / "clip_cafe_amb.wav").write_bytes(b"RIFF0000WAVEfmt ")
    (proj / "01_input" / "audio" / "giphy_amb.wav").write_bytes(b"RIFF0000WAVEfmt ")

    assert resolve_ambient_path("clip_cafe_amb", proj, cfg, target_format="format_1_shorts") is not None
    cfg_on = replace(cfg, enforce_license_gate=True)
    assert resolve_ambient_path("clip_cafe_amb", proj, cfg_on, target_format="format_1_shorts") is None
    assert resolve_ambient_path("giphy_amb", proj, cfg_on, target_format="format_2_youtube") is None


def test_enforce_copyright_free_handles_multi_whitespace_not_copyrighted() -> None:
    """Collapsed whitespace in license blobs must still recognize 'not  copyrighted' as cleared."""
    for fmt in ("format_2_youtube", "format_3_podcast", "format_4_faceless"):
        ok, reason = enforce_copyright_free(fmt, "not  copyrighted", cleared=True)
        assert ok is True, f"{fmt}: {reason}"


def test_select_catalog_effects_dm_cta_bounded_inside_short_timeline(tmp_path: Path) -> None:
    """Closing dm_cta effect duration must never exceed total_dur - timeline_at on short clips."""
    proj = tmp_path / "proj_cta_short"
    (proj / "03_blueprint").mkdir(parents=True, exist_ok=True)
    bp = EditBlueprint(
        project_slug="proj_cta_short",
        target_format="format_1_shorts",
        cuts=[EditCut(clip_id="raw_001", source_start=0.0, source_end=1.5)],
        cta_style="comment_keyword",
        cta_keyword="GROW",
        mentor_council=["qa"],
        lead_editor="qa",
    )
    choices, _ = select_catalog_effects_for_blueprint(bp, [], proj)
    for ec in choices:
        assert ec.timeline_at + ec.duration <= 1.5 + 1e-6, (
            f"{ec.effect_name} overflows 1.5s timeline: timeline_at={ec.timeline_at}, duration={ec.duration}"
        )
