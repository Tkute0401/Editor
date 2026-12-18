"""Supply Pass Phase 4 & 4b tests: generated graphics compliance/safe-zone/render gates & treatment ladder."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from tools.video_editor.config import EditorConfig, load_config
from tools.video_editor.graphics_broll import render_graphic_broll
from tools.video_editor.broll_sourcing import validate_broll_render_gates
from tools.video_editor.planner import build_beat_treatment_plan
from tools.video_editor.schemas import BrollOverlay, EditBlueprint, EditCut, MediaItem, ProjectManifest, TranscriptSegment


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


@pytest.mark.slow
def test_ticker_counter_blocks_without_facts_json_and_passes_with_sourced_fact(tmp_path: Path) -> None:
    cfg = _isolated_cfg(tmp_path)
    proj = cfg.projects_root / "gfx-compliance"
    (proj / "01_input").mkdir(parents=True)

    # Blocked without facts.json
    with pytest.raises(ValueError, match="COMPLIANCE_BLOCKED"):
        render_graphic_broll("ticker_counter", proj, cfg, seconds=2.0)

    # Unsourced fact is also blocked
    (proj / "01_input" / "facts.json").write_text(
        json.dumps([{"id": "f1", "value": 42, "label": "SESSIONS", "source": ""}]),
        encoding="utf-8",
    )
    with pytest.raises(ValueError, match="COMPLIANCE_BLOCKED"):
        render_graphic_broll("ticker_counter", proj, cfg, seconds=2.0)

    # Valid sourced fact succeeds and passes validate_broll_render_gates
    (proj / "01_input" / "facts.json").write_text(
        json.dumps([{"id": "f1", "value": 120, "suffix": "+", "label": "PRACTICAL CHARTS", "source": "Course Curriculum"}]),
        encoding="utf-8",
    )
    res = render_graphic_broll("ticker_counter", proj, cfg, seconds=2.0, out_name="fact_counter")
    assert res["ok"] is True
    assert res["width"] == 1080 and res["height"] == 1920
    assert res["motion_score"] > 0.01
    assert len(res["frames"]) == 3

    manifest = ProjectManifest.model_validate(json.loads((proj / "02_index" / "manifest.json").read_text(encoding="utf-8")))
    manifest.items.insert(0, MediaItem(clip_id="raw_001", orig_filename="r.mp4", relative_path="01_input/raw/r.mp4", category="raw", duration_sec=6.0))
    it = next(x for x in manifest.items if x.clip_id == res["clip_id"])
    assert it.source == "generated"
    assert it.license == "original_generated"
    assert it.illustrative is True

    bp = EditBlueprint(
        project_slug="gfx-compliance",
        target_format="format_1_shorts",
        cuts=[EditCut(clip_id="raw_001", source_start=0.0, source_end=4.0)],
        brolls=[BrollOverlay(clip_id=it.clip_id, timeline_start=0.5, duration=2.0, placement="fullscreen")],
        mentor_council=["hayden-hillier-smith"],
        lead_editor="hayden-hillier-smith",
    )
    assert validate_broll_render_gates(bp, manifest) == []


@pytest.mark.slow
def test_graphic_brand_disclaimer_and_procedural_render(tmp_path: Path) -> None:
    cfg = _isolated_cfg(tmp_path)
    proj = cfg.projects_root / "gfx-brand"
    (proj / "01_input" / "brand_kit").mkdir(parents=True)
    (proj / "01_input" / "brand_kit" / "brand.json").write_text(
        json.dumps({"brand_name": "TradeWithEdge", "accent_color": "#84CC16", "chart_disclaimer_text": "Educational example only."}),
        encoding="utf-8",
    )
    res = render_graphic_broll("candles_draw", proj, cfg, seconds=1.6, out_name="candles_check", supersample=1.5)
    assert res["ok"] is True
    assert res["duration_sec"] >= 1.5
    assert res["motion_score"] > 0.05
    for f in res["frames"]:
        assert Path(f).is_file()


def test_treatment_ladder_zero_manual_drops_no_flat_holds_and_variety(tmp_path: Path) -> None:
    cfg = _isolated_cfg(tmp_path)
    proj = cfg.projects_root / "ladder-test"
    (proj / "05_research").mkdir(parents=True)

    manifest = ProjectManifest(project_slug="ladder-test", target_format="format_1_shorts")
    segs = [
        TranscriptSegment(id=1, clip_id="raw_001", start=0.0, end=5.5, text="Institutional footprints ke through market mein institutional participation study karna."),
        TranscriptSegment(id=2, clip_id="raw_001", start=6.0, end=11.0, text="Order flow ke through buying selling activity ko analyze karna."),
        TranscriptSegment(id=3, clip_id="raw_001", start=11.5, end=16.5, text="Kin price levels aur liquidity zones par focus karna chahiye?"),
        TranscriptSegment(id=4, clip_id="raw_001", start=17.0, end=22.0, text="Hum practical chart example ke through steps explore karenge."),
        TranscriptSegment(id=5, clip_id="raw_001", start=22.5, end=24.0, text="Samjhe?"),
        TranscriptSegment(id=6, clip_id="raw_001", start=24.5, end=29.5, text="To abhi niche diye gaye button par click kijiye aur join kijiye."),
    ]
    res = build_beat_treatment_plan(proj, manifest, segs, cfg)
    assert res["beats_count"] >= 5
    assert res["flat_holds_over_3s"] == 0
    assert len(res["distinct_treatment_types"]) >= 3
    # No generated template used twice
    tpls = [p["template"] for p in res["plans"] if p.get("template")]
    assert len(tpls) == len(set(tpls))
    assert Path(res["shortlist_path"]).is_file()
