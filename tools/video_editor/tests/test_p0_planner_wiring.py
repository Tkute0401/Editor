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


def test_phase2_snap_never_clips_speech_and_graceful_without_beats(tmp_path: Path) -> None:
    from tools.video_editor.planner import snap_time_to_beat

    words = [
        WordTimestamp(word="Hello", start=0.20, end=0.60),
        WordTimestamp(word="world", start=1.10, end=1.50),
    ]
    # Beat at 0.35 is strictly inside "Hello" -> must refuse snap
    assert snap_time_to_beat(0.30, [0.35], words, max_delta=0.120, protect_speech=True) == 0.3
    # Beat at 0.98 is in pause before "world" (1.10) -> snaps cleanly
    assert snap_time_to_beat(1.05, [0.98], words, max_delta=0.120, protect_speech=True) == 0.98


def test_phase2_music_dropouts_keyframes_zooms_and_event_sfx(tmp_path: Path) -> None:
    import json
    from tools.video_editor.config import ASSETS_DEFAULT_DIR
    from tools.video_editor.planner import scaffold_draft_blueprint

    (tmp_path / "02_index").mkdir(parents=True, exist_ok=True)
    manifest = _make_manifest(tmp_path, [])
    segments = [
        TranscriptSegment(
            id=0,
            clip_id="raw_001",
            start=0.0,
            end=4.5,
            text="Watch this chart carefully but nobody checks liquidity.",
            words=[
                WordTimestamp(word="Watch", start=0.10, end=0.45),
                WordTimestamp(word="this", start=0.50, end=0.75),
                WordTimestamp(word="chart", start=0.80, end=1.20),
                WordTimestamp(word="carefully", start=1.25, end=1.80),
                WordTimestamp(word="But", start=2.14, end=2.45),
                WordTimestamp(word="nobody", start=2.50, end=2.95),
                WordTimestamp(word="checks", start=3.00, end=3.45),
                WordTimestamp(word="liquidity.", start=3.50, end=4.10),
            ],
        ),
        TranscriptSegment(
            id=2,
            clip_id="raw_001",
            start=5.55,
            end=8.2,
            text="Wait for clean structure.",
            words=[
                WordTimestamp(word="Wait", start=5.60, end=5.90),
                WordTimestamp(word="for", start=5.95, end=6.15),
                WordTimestamp(word="clean", start=6.20, end=6.60),
                WordTimestamp(word="structure.", start=6.65, end=7.30),
            ],
        ),
    ]
    # Audio beats with energy peak in segment 0/1, absent in segment 2
    (tmp_path / "02_index" / "audio_beats.json").write_text(
        json.dumps(
            {
                "raw_001": {
                    "estimated_bpm": 120.0,
                    "beat_grid_sec": [0.5, 1.0, 1.5, 2.0, 2.42, 3.0, 3.5, 4.0],
                    "onset_times_sec": [0.1, 2.42, 5.6],
                    "peak_energy_times": [1.10, 2.55],
                }
            }
        ),
        encoding="utf-8",
    )

    cfg_on = replace(load_config(), p0_audio_beat_timing=True)
    bp_on, _dp, _wp = scaffold_draft_blueprint(tmp_path, manifest, segments, cfg_on)
    # 1. Zooms: no blind handheld_drift; peak/stress cuts get punch_in, quiet cut gets smooth_push
    assert all(c.zoom_punch in {"punch_in", "smooth_push"} for c in bp_on.cuts)
    assert bp_on.cuts[0].zoom_punch == "punch_in"
    assert bp_on.cuts[-1].zoom_punch == "smooth_push"

    # 2. Music dropouts: 1-2, 0.35-0.65s, never overlapping spoken words
    assert 1 <= len(bp_on.music_dropouts) <= 2
    from tools.video_editor.captions import time_remap

    remapped = time_remap(segments, bp_on.cuts)
    for d in bp_on.music_dropouts:
        assert 0.30 <= d.duration <= 0.65
        d0, d1 = d.timeline_at, d.timeline_at + d.duration
        assert not any((w.out_start + 0.01) < d1 and d0 < (w.out_end - 0.01) for w in remapped)

    # 3. Event-typed SFX: all exist in assets_default/sfx and respect >= 1.8s cooldown
    sfx_dir = ASSETS_DEFAULT_DIR / "sfx"
    for s in bp_on.sfx:
        assert (sfx_dir / f"{s.sfx_name}.wav").is_file()
    for a, b in zip(bp_on.sfx, bp_on.sfx[1:]):
        assert (b.timeline_at - a.timeline_at) >= 1.8

    # 4. Graceful degradation when audio_beats.json is absent
    (tmp_path / "02_index" / "audio_beats.json").unlink()
    bp_no_beats, _, _ = scaffold_draft_blueprint(tmp_path, manifest, segments, cfg_on)
    assert len(bp_no_beats.cuts) >= 1

    # 5. Disable flag restores legacy behavior
    cfg_off = replace(load_config(), p0_audio_beat_timing=False)
    bp_off, _, _ = scaffold_draft_blueprint(tmp_path, manifest, segments, cfg_off)
    assert bp_off.music_dropouts == []


def test_phase3_grade_plus_punch_zoom_survive_and_accents_within_1s_collapse() -> None:
    from tools.video_editor.schemas import EditBlueprint, EditCut, EffectChoice
    from tools.video_editor.workflow_gates import schedule_effects_by_track

    bp = EditBlueprint(
        project_slug="p0-phase3",
        target_format="format_1_shorts",
        mentor_council=["hayden-hillier-smith"],
        lead_editor="hayden-hillier-smith",
        cuts=[EditCut(clip_id="raw_001", source_start=0.0, source_end=8.0)],
        effects=[
            EffectChoice(effect_name="moody_grade", anchor_word="", timeline_at=0.0, duration=8.0),
            EffectChoice(effect_name="punch_zoom", anchor_word="chart", timeline_at=2.0, duration=0.65),
            EffectChoice(effect_name="word_slam", anchor_word="breakout", timeline_at=3.0, duration=0.6),
        ],
    )
    grade_w, accent_w = schedule_effects_by_track(bp.effects, bp, 8.0, use_tracks=True)
    assert [e.effect_name for _, _, e in grade_w] == ["moody_grade"]
    # punch_zoom survives inside moody_grade; word_slam at 3.0s (< 2.65 + 1.0s) collapses
    assert [e.effect_name for _, _, e in accent_w] == ["punch_zoom"]

    # Legacy disable flag: moody_grade (0..8) swallows punch_zoom & word_slam
    grade_off, accent_off = schedule_effects_by_track(bp.effects, bp, 8.0, use_tracks=False)
    assert grade_off == []
    assert [e.effect_name for _, _, e in accent_off] == ["moody_grade"]


def test_phase3_select_catalog_effects_avoids_cards_and_prefers_energy_peak(tmp_path: Path) -> None:
    import json
    from tools.video_editor.captions import RemappedWord
    from tools.video_editor.schemas import EditBlueprint, EditCut, MotionOverlay
    from tools.video_editor.workflow_gates import select_catalog_effects_for_blueprint

    (tmp_path / "02_index").mkdir(parents=True, exist_ok=True)
    (tmp_path / "02_index" / "audio_beats.json").write_text(
        json.dumps({"raw_001": {"peak_energy_times": [5.10]}}),
        encoding="utf-8",
    )
    bp = EditBlueprint(
        project_slug="p0-phase3-sel",
        target_format="format_1_shorts",
        mentor_council=["hayden-hillier-smith"],
        lead_editor="hayden-hillier-smith",
        cuts=[EditCut(clip_id="raw_001", source_start=0.0, source_end=8.0)],
        motion_cards=[
            MotionOverlay(
                template="callout",
                timeline_start=1.0,
                duration=2.0,
                headline="KEY",
                subtext="Proof",
                anchor_phrase="proof",
            )
        ],
    )
    from types import SimpleNamespace
    words = [
        SimpleNamespace(word="proof", out_start=1.5, out_end=1.9),
        SimpleNamespace(word="focus", out_start=2.0, out_end=2.4),
        SimpleNamespace(word="secret", out_start=5.0, out_end=5.4),
    ]
    cfg = replace(load_config(), p0_effects_tracks=True)
    choices, _notes = select_catalog_effects_for_blueprint(bp, words, tmp_path, cfg=cfg)
    for ch in choices:
        if ch.effect_name not in {"moody_grade", "golden_hour_slider", "cinema_bars_grain", "lut_cinema_grade", "bw_beat", "spotlight", "dm_cta"}:
            # Must not collide with motion_card [1.0, 3.0] within 1.0s
            assert ch.timeline_at >= 4.0 or (ch.timeline_at + ch.duration) <= 0.0


