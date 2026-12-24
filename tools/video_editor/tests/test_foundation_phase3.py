"""Phase 3 tests: manual drops, beat sourcing plan, hard gates, still motion, and render blocker."""

from __future__ import annotations

import json
from dataclasses import replace
from pathlib import Path

import pytest

from tools.video_editor import broll_sourcing, cli
from tools.video_editor.config import EditorConfig, load_config, run_subprocess
from tools.video_editor.schemas import (
    BrollOverlay,
    EditBlueprint,
    EditCut,
    MediaItem,
    ProjectManifest,
    TranscriptSegment,
)
from tools.video_editor.stock_finder import _passes_portrait_crop_rule


def _isolated_cfg(tmp_path: Path) -> EditorConfig:
    base = load_config()
    return EditorConfig(
        repo_root=base.repo_root,
        storage_root=tmp_path / "storage",
        projects_root=tmp_path / "projects",
        tools_cache_bin=base.tools_cache_bin,
        hf_home=tmp_path / "hf",
        temp_root=tmp_path / "tmp",
        remotion_cache=tmp_path / "remotion",
        pexels_api_key="",
        pixabay_api_key="",
        whisper_model_cpu="base",
        whisper_compute_cpu="int8",
        whisper_cpu_threads=4,
    )


def _make_synth_mp4(cfg: EditorConfig, dst: Path, size: str = "1080x1920", dur: float = 2.5) -> None:
    dst.parent.mkdir(parents=True, exist_ok=True)
    res = run_subprocess(
        [
            str(cfg.ffmpeg_bin),
            "-y",
            "-f",
            "lavfi",
            "-i",
            f"testsrc2=size={size}:rate=24:duration={dur}",
            "-an",
            "-c:v",
            "libx264",
            "-preset",
            "ultrafast",
            "-pix_fmt",
            "yuv420p",
            str(dst),
        ],
        timeout_sec=45,
        cfg=cfg,
    )
    assert res.returncode == 0, res.stderr


def test_portrait_crop_rule_and_hard_rejects() -> None:
    assert _passes_portrait_crop_rule(1080, 1920, "portrait") is True
    assert _passes_portrait_crop_rule(1920, 1080, "portrait") is False
    assert _passes_portrait_crop_rule(3840, 2160, "portrait") is True

    good = MediaItem(
        clip_id="stock_001",
        orig_filename="chart.mp4",
        relative_path="01_input/broll_stock/stock_001.mp4",
        category="broll_stock",
        media_kind="video",
        license_tier="pd_cc0",
        license="CC0-1.0",
        width=1080,
        height=1920,
        duration_sec=3.0,
        motion_score=0.45,
        analyzed=True,
    )
    assert broll_sourcing.evaluate_hard_rejects(good, 1080, 1920, set()) == []
    assert "reused_clip_in_edit" in broll_sourcing.evaluate_hard_rejects(good, 1080, 1920, {"stock_001"})
    assert "visible_third_party_logo_or_brand" in broll_sourcing.evaluate_hard_rejects(
        good, 1080, 1920, set(), has_third_party_logo=True
    )

    bad_res = good.model_copy(update={"width": 1920, "height": 1080})
    assert any("below_output_resolution_after_crop" in r for r in broll_sourcing.evaluate_hard_rejects(bad_res, 1080, 1920, set()))

    bad_short = good.model_copy(update={"duration_sec": 1.0})
    assert any("duration_too_short" in r for r in broll_sourcing.evaluate_hard_rejects(bad_short, 1080, 1920, set()))

    bad_frozen = good.model_copy(update={"motion_score": 0.0})
    assert any("near_zero_motion" in r for r in broll_sourcing.evaluate_hard_rejects(bad_frozen, 1080, 1920, set()))

    bad_lic = good.model_copy(update={"license": "UNKNOWN"})
    cfg_off = replace(load_config(), enforce_license_gate=False)
    cfg_on = replace(load_config(), enforce_license_gate=True)
    assert broll_sourcing.evaluate_hard_rejects(bad_lic, 1080, 1920, set(), cfg=cfg_off) == []
    assert "missing_or_unknown_license" in broll_sourcing.evaluate_hard_rejects(bad_lic, 1080, 1920, set(), cfg=cfg_on)


def test_still_motion_gate_rejects_6pct_allows_10pct() -> None:
    br = BrollOverlay(clip_id="stock_002", timeline_start=1.0, duration=2.0, placement="parallax_25d")
    still_6pct = MediaItem(
        clip_id="stock_002",
        orig_filename="photo.jpg",
        relative_path="01_input/broll_stock/stock_002.jpg",
        category="broll_stock",
        media_kind="image",
        license="CC0",
        width=1080,
        height=1920,
        analyzed=True,
        still_motion_scale=1.06,
    )
    assert len(broll_sourcing.validate_still_motion(br, still_6pct)) == 1
    still_12pct = still_6pct.model_copy(update={"still_motion_scale": 1.12})
    assert broll_sourcing.validate_still_motion(br, still_12pct) == []


def test_manual_drop_folder_reads_sources_csv_and_blocks_unknown(tmp_path: Path) -> None:
    cfg = _isolated_cfg(tmp_path)
    proj = cfg.projects_root / "manual-drop-test"
    stock_dir = proj / "01_input" / "broll_stock"
    _make_synth_mp4(cfg, stock_dir / "licensed_clip.mp4")
    _make_synth_mp4(cfg, stock_dir / "unlisted_clip.mp4")
    (stock_dir / "sources.csv").write_text(
        "filename,source_url,license,author\n"
        "licensed_clip.mp4,https://commons.wikimedia.org/wiki/File:Test.mp4,CC-BY-4.0,Test Author\n",
        encoding="utf-8",
    )

    manifest = ProjectManifest(project_slug="manual-drop-test", target_format="format_1_shorts")
    items = broll_sourcing.ingest_manual_broll_drops(proj, manifest, cfg)
    assert len(items) == 2

    by_name = {it.orig_filename: it for it in items}
    lic_item = by_name["licensed_clip.mp4"]
    unk_item = by_name["unlisted_clip.mp4"]

    assert lic_item.license == "CC-BY-4.0"
    assert lic_item.author == "Test Author"
    assert lic_item.analyzed is True
    assert lic_item.motion_score > 0.05
    assert (proj / "05_research" / "frames" / f"{lic_item.clip_id}_start.jpg").is_file()
    assert (proj / "05_research" / "frames" / f"{lic_item.clip_id}_mid.jpg").is_file()
    assert (proj / "05_research" / "frames" / f"{lic_item.clip_id}_end.jpg").is_file()

    assert unk_item.license == "UNKNOWN"

    bp = EditBlueprint(
        project_slug="manual-drop-test",
        target_format="format_1_shorts",
        cuts=[EditCut(clip_id="raw_001", source_start=0.0, source_end=4.0)],
        brolls=[BrollOverlay(clip_id=unk_item.clip_id, timeline_start=1.0, duration=2.0)],
        mentor_council=["hayden-hillier-smith"],
        lead_editor="hayden-hillier-smith",
    )
    assert broll_sourcing.validate_broll_render_gates(bp, manifest, cfg=cfg) == []
    cfg_gate = replace(cfg, enforce_license_gate=True)
    violations = broll_sourcing.validate_broll_render_gates(bp, manifest, cfg=cfg_gate)
    assert any("MISSING_OR_UNKNOWN_LICENSE" in v for v in violations)


def test_render_blocker_refuses_trade_with_edge_broll_002(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]) -> None:
    cfg = _isolated_cfg(tmp_path)
    proj = cfg.projects_root / "twe-blocker"
    (proj / "02_index").mkdir(parents=True)
    (proj / "03_blueprint").mkdir(parents=True)
    (proj / "01_input" / "raw").mkdir(parents=True)
    (proj / "01_input" / "raw" / "raw_001.mp4").write_bytes(b"stub")

    manifest = ProjectManifest(
        project_slug="twe-blocker",
        target_format="format_1_shorts",
        items=[
            MediaItem(clip_id="raw_001", orig_filename="raw.mp4", relative_path="01_input/raw/raw_001.mp4", category="raw", duration_sec=20.0),
            MediaItem(
                clip_id="broll_002",
                orig_filename="broll_order_flow.mp4",
                relative_path="01_input/broll_drive/broll_002.mp4",
                category="broll_drive",
                media_kind="video",
                width=0,
                height=0,
                duration_sec=0.0,
                motion_score=0.0,
                license="",
            ),
        ],
    )
    (proj / "02_index" / "manifest.json").write_text(manifest.model_dump_json(indent=2), encoding="utf-8")
    bp = EditBlueprint(
        project_slug="twe-blocker",
        target_format="format_1_shorts",
        cuts=[EditCut(clip_id="raw_001", source_start=0.0, source_end=10.0)],
        brolls=[
            BrollOverlay(clip_id="broll_002", timeline_start=1.0, duration=3.0, placement="parallax_25d"),
            BrollOverlay(clip_id="broll_002", timeline_start=6.0, duration=3.0, placement="parallax_25d"),
        ],
        mentor_council=["hayden-hillier-smith"],
        lead_editor="hayden-hillier-smith",
    )
    (proj / "03_blueprint" / "edit_blueprint.json").write_text(bp.model_dump_json(indent=2), encoding="utf-8")

    monkeypatch.setattr(cli, "load_config", lambda: cfg)
    rc = cli.main(["render", "--project", "twe-blocker", "--skip-storyboard-gate"])
    assert rc != 0
    err = capsys.readouterr().err
    assert "RENDER_BLOCKED" in err
    assert "broll_002" in err


def test_beat_sourcing_plan_and_shortlist(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    cfg = _isolated_cfg(tmp_path)
    proj = cfg.projects_root / "beat-plan-test"
    _make_synth_mp4(cfg, proj / "01_input" / "broll_stock" / "order_flow.mp4")
    (proj / "01_input" / "broll_stock" / "sources.csv").write_text(
        "filename,source_url,license,author\n"
        "order_flow.mp4,https://archive.org/details/test,Public Domain,Test\n",
        encoding="utf-8",
    )
    manifest = ProjectManifest(project_slug="beat-plan-test", target_format="format_1_shorts")
    segs = [
        TranscriptSegment(id=1, clip_id="raw_001", start=0.0, end=5.0, text="Institutional footprints ke through market mein order flow study karna."),
        TranscriptSegment(id=2, clip_id="raw_001", start=5.5, end=10.0, text="Price levels par focus karna chahiye."),
    ]

    def _fake_call_role(role: str, **kwargs):
        if role == "text_fast":
            return {
                "ok": True,
                "text": json.dumps([
                    {"type": "LITERAL", "query": "stock market chart"},
                    {"type": "LITERAL", "query": "financial trading screen"},
                    {"type": "METAPHOR", "query": "counting cash money"},
                    {"type": "METAPHOR", "query": "footprints on sand"},
                    {"type": "METAPHOR", "query": "magnifying glass data"},
                ]),
            }
        if role == "vision":
            return {
                "ok": True,
                "provider": "gemini",
                "model": "gemini-3.5-flash-lite",
                "text": json.dumps({"relevance": 5, "quality": 4, "in_frame_motion": 4, "brand_fit": 4, "has_third_party_logo": False, "notes": "clean"}),
            }
        return {"ok": False, "reason": "local_only"}

    monkeypatch.setattr(broll_sourcing, "call_role", _fake_call_role)
    res = broll_sourcing.source_broll_for_beats(proj, manifest, segs, cfg, fetch_remote=False)
    assert res["beats_count"] == 2
    plan_txt = (proj / "05_research" / "beat_sourcing_plan.md").read_text(encoding="utf-8")
    assert "[LITERAL]" in plan_txt and "[METAPHOR]" in plan_txt
    shortlist_txt = (proj / "05_research" / "BROLL_SHORTLIST.md").read_text(encoding="utf-8")
    # Beat 1 picks stock_001; Beat 2 cannot reuse stock_001 so must emit NO B-ROLL
    assert "Recommended Pick:" in shortlist_txt
    assert "NO B-ROLL: stay on speaker" in shortlist_txt
