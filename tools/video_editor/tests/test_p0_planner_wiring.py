"""Tests for P0 planner wiring upgrades (Phases 1-3)."""

from __future__ import annotations

from dataclasses import replace
from pathlib import Path

from tools.video_editor.config import load_config
from tools.video_editor.planner import build_beat_treatment_plan, score_broll_candidates
from tools.video_editor.schemas import MediaItem, ProjectManifest, TranscriptSegment, WordTimestamp


def _make_manifest(tmp_path: Path, stock_items: list[MediaItem]) -> ProjectManifest:
    raw = MediaItem(
        clip_id="raw_001",
        category="raw",
        media_kind="video",
        orig_filename="speaker.mp4",
        relative_path="01_input/raw/speaker.mp4",
        width=1080,
        height=1920,
        duration_sec=12.0,
    )
    return ProjectManifest(
        project_slug="p0-test",
        target_format="format_1_shorts",
        items=[raw, *stock_items],
    )


def test_phase1_broll_relevance_picks_matching_clip_and_disable_restores_linear(tmp_path: Path) -> None:
    stock_items = [
        MediaItem(
            clip_id="stock_001",
            category="broll_stock",
            media_kind="video",
            orig_filename="ocean_sunset_waves.mp4",
            relative_path="01_input/broll_stock/ocean_sunset_waves.mp4",
            width=1920,
            height=1080,
            duration_sec=3.0,
            tags=["ocean", "waves", "beach"],
            motion_score=0.7,
            source="pexels",
            license="Pexels License",
            license_tier="royalty_free",
            cleared=True,
        ),
        MediaItem(
            clip_id="stock_002",
            category="broll_stock",
            media_kind="video",
            orig_filename="institutional_order_flow.mp4",
            relative_path="01_input/broll_stock/institutional_order_flow.mp4",
            width=1920,
            height=1080,
            duration_sec=3.0,
            tags=["institutional", "order", "flow", "liquidity"],
            motion_score=0.6,
            source="pexels",
            license="Pexels License",
            license_tier="royalty_free",
            cleared=True,
        ),
        MediaItem(
            clip_id="stock_003",
            category="broll_stock",
            media_kind="video",
            orig_filename="candlestick_breakout_chart.mp4",
            relative_path="01_input/broll_stock/candlestick_breakout_chart.mp4",
            width=1920,
            height=1080,
            duration_sec=3.0,
            tags=["candlestick", "breakout", "chart", "volume"],
            motion_score=0.6,
            source="pexels",
            license="Pexels License",
            license_tier="royalty_free",
            cleared=True,
        ),
    ]
    manifest = _make_manifest(tmp_path, stock_items)
    segments = [
        TranscriptSegment(
            id=0,
            clip_id="raw_001",
            start=0.0,
            end=3.0,
            text="Institutional order flow reveals hidden liquidity.",
            words=[
                WordTimestamp(word="Institutional", start=0.1, end=0.7),
                WordTimestamp(word="order", start=0.75, end=1.0),
                WordTimestamp(word="flow", start=1.05, end=1.4),
                WordTimestamp(word="reveals", start=1.45, end=1.9),
                WordTimestamp(word="hidden", start=1.95, end=2.3),
                WordTimestamp(word="liquidity.", start=2.35, end=2.9),
            ],
        ),
        TranscriptSegment(
            id=0,
            clip_id="raw_001",
            start=3.2,
            end=6.2,
            text="Watch the candlestick breakout chart volume spike.",
            words=[
                WordTimestamp(word="Watch", start=3.3, end=3.6),
                WordTimestamp(word="the", start=3.65, end=3.8),
                WordTimestamp(word="candlestick", start=3.85, end=4.4),
                WordTimestamp(word="breakout", start=4.45, end=5.0),
                WordTimestamp(word="chart", start=5.05, end=5.4),
                WordTimestamp(word="volume", start=5.45, end=5.8),
                WordTimestamp(word="spike.", start=5.85, end=6.1),
            ],
        ),
        TranscriptSegment(
            id=0,
            clip_id="raw_001",
            start=6.4,
            end=9.4,
            text="Stay patient and keep your discipline strong.",
            words=[
                WordTimestamp(word="Stay", start=6.5, end=6.8),
                WordTimestamp(word="patient", start=6.85, end=7.3),
                WordTimestamp(word="and", start=7.35, end=7.5),
                WordTimestamp(word="keep", start=7.55, end=7.9),
                WordTimestamp(word="discipline", start=8.0, end=8.6),
                WordTimestamp(word="strong.", start=8.65, end=9.2),
            ],
        ),
    ]

    cfg_on = replace(load_config(), p0_broll_relevance=True)
    res_on = build_beat_treatment_plan(tmp_path, manifest, segments, cfg_on, write_shortlist=False)
    beat_clips_on = [p.get("clip_id") for p in res_on["plans"]]
    assert beat_clips_on[0] == "stock_002"
    assert "stock_001" not in beat_clips_on  # irrelevant ocean clip never forced

    cfg_off = replace(load_config(), p0_broll_relevance=False)
    res_off = build_beat_treatment_plan(tmp_path, manifest, segments, cfg_off, write_shortlist=False)
    beat_clips_off = [p.get("clip_id") for p in res_off["plans"]]
    assert beat_clips_off[0] == "stock_001"  # legacy linear logic picks first clip


def test_phase1_below_threshold_pool_yields_no_forced_broll(tmp_path: Path) -> None:
    stock_items = [
        MediaItem(
            clip_id="stock_001",
            category="broll_stock",
            media_kind="video",
            orig_filename="cooking_pasta_kitchen.mp4",
            relative_path="01_input/broll_stock/cooking_pasta_kitchen.mp4",
            width=1920,
            height=1080,
            duration_sec=3.0,
            tags=["pasta", "kitchen", "cooking"],
            motion_score=0.7,
            source="pexels",
            license="Pexels License",
            license_tier="royalty_free",
            cleared=True,
        ),
        MediaItem(
            clip_id="stock_002",
            category="broll_stock",
            media_kind="video",
            orig_filename="puppy_park_grass.mp4",
            relative_path="01_input/broll_stock/puppy_park_grass.mp4",
            width=1920,
            height=1080,
            duration_sec=3.0,
            tags=["puppy", "dog", "park"],
            motion_score=0.7,
            source="pexels",
            license="Pexels License",
            license_tier="royalty_free",
            cleared=True,
        ),
    ]
    manifest = _make_manifest(tmp_path, stock_items)
    segments = [
        TranscriptSegment(
            id=0,
            clip_id="raw_001",
            start=0.0,
            end=3.2,
            text="Institutional liquidity sweeps stop losses before trend expansion.",
            words=[
                WordTimestamp(word="Institutional", start=0.1, end=0.8),
                WordTimestamp(word="liquidity", start=0.85, end=1.4),
                WordTimestamp(word="sweeps", start=1.45, end=1.9),
                WordTimestamp(word="stop", start=1.95, end=2.3),
                WordTimestamp(word="losses.", start=2.35, end=3.0),
            ],
        )
    ]
    cfg = replace(load_config(), p0_broll_relevance=True)
    res = build_beat_treatment_plan(tmp_path, manifest, segments, cfg, write_shortlist=False)
    assert all(p.get("treatment_type") != "licensed_stock" for p in res["plans"])


def test_phase1_literal_broll_outranks_abstract_and_no_consecutive_concept_repeat(tmp_path: Path) -> None:
    abstract_it = MediaItem(
        clip_id="stock_abs",
        category="broll_stock",
        media_kind="video",
        orig_filename="neon_abstract_particles.mp4",
        relative_path="01_input/broll_stock/neon_abstract_particles.mp4",
        width=1920,
        height=1080,
        duration_sec=3.0,
        tags=["neon", "particles", "glow"],
        clip_score=0.95,
        motion_score=0.9,
    )
    literal_it = MediaItem(
        clip_id="stock_lit",
        category="broll_stock",
        media_kind="video",
        orig_filename="candlestick_chart_screen.mp4",
        relative_path="01_input/broll_stock/candlestick_chart_screen.mp4",
        width=1080,
        height=1920,
        duration_sec=3.0,
        tags=["candlestick", "chart", "trading"],
        clip_score=0.45,
        motion_score=0.5,
    )
    scored = score_broll_candidates("Look at the candlestick chart pattern", [abstract_it, literal_it], min_score=0.25)
    assert scored["decision"] == "stock_lit"

    manifest = _make_manifest(tmp_path, [])
    segments = [
        TranscriptSegment(id=0, clip_id="raw_001", start=0.0, end=2.5, text="First compare candlestick price action and volume."),
        TranscriptSegment(id=1, clip_id="raw_001", start=2.7, end=5.2, text="Second compare candlestick price action and volume."),
        TranscriptSegment(id=2, clip_id="raw_001", start=5.4, end=8.0, text="Third compare candlestick price action and volume."),
    ]
    cfg = replace(load_config(), p0_broll_relevance=True)
    res = build_beat_treatment_plan(tmp_path, manifest, segments, cfg, write_shortlist=False)
    tier2_plans = [p for p in res["plans"] if p.get("tier") == 2]
    for a, b in zip(tier2_plans, tier2_plans[1:]):
        if a.get("concept_class") and b.get("concept_class"):
            assert a["concept_class"] != b["concept_class"]
        if a.get("template") and b.get("template"):
            assert a["template"] != b["template"]
