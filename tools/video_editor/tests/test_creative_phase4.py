"""Creative Pass Phase 4 tests: blocking PRE_SPOKEN_VISUAL, auto-anchor, 40s cooldown, 1s hook, targets.json, disclaimer."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from tools.video_editor.captions import autofill_anchors_from_transcript, time_remap
from tools.video_editor.config import load_config, run_subprocess
from tools.video_editor.ingest import ingest_local_path
from tools.video_editor.media_analyzer import probe_media_item
from tools.video_editor.planner import validate_creative_gates, write_reference_targets
from tools.video_editor.render_ffmpeg import render_final_mp4
from tools.video_editor.schemas import (
    EditBlueprint,
    EditCut,
    KeywordPopOverlay,
    MotionOverlay,
    ProjectManifest,
    SfxTrigger,
    TranscriptSegment,
    WordTimestamp,
)


def _make_raw_project(tmp_path: Path, slug: str, dur: float = 12.0):
    cfg = load_config()
    if not cfg.ffmpeg_bin or not cfg.ffprobe_bin:
        pytest.skip("FFmpeg required")
    proj = tmp_path / slug
    proj.mkdir(parents=True)
    src = tmp_path / f"{slug}_raw.mp4"
    res = run_subprocess(
        [
            str(cfg.ffmpeg_bin),
            "-y",
            "-f",
            "lavfi",
            "-i",
            f"testsrc2=size=1080x1920:rate=30:duration={dur}",
            "-f",
            "lavfi",
            "-i",
            f"sine=frequency=260:sample_rate=48000:duration={dur}",
            "-c:v",
            "libx264",
            "-preset",
            "ultrafast",
            "-pix_fmt",
            "yuv420p",
            "-c:a",
            "aac",
            str(src),
        ],
        timeout_sec=45,
        cfg=cfg,
    )
    assert res.returncode == 0
    manifest = ProjectManifest(project_slug=slug, target_format="format_1_shorts")
    items = ingest_local_path(src, proj, "raw", manifest)
    probe_media_item(items[0], proj, cfg)
    return cfg, proj, manifest, items[0]


def test_phase4_validators_block_pre_spoken_static_hook_40s_cooldown_and_compare_targets(tmp_path: Path) -> None:
    proj = tmp_path / "p4-val"
    (proj / "03_blueprint").mkdir(parents=True)
    manifest = ProjectManifest(project_slug="p4-val", target_format="format_1_shorts")
    targets_path = write_reference_targets(proj, manifest)
    assert targets_path.is_file()

    words = [
        WordTimestamp(word="Watch", start=2.2, end=2.8),
        WordTimestamp(word="breakout", start=4.5, end=5.3),
        WordTimestamp(word="volume", start=6.5, end=7.2),
    ]
    segs = [TranscriptSegment(id=1, clip_id="raw_001", start=0.0, end=10.0, text="Watch breakout volume", words=words)]

    # Static hook (no motion/text in 1.0s), pre-spoken card ('breakout' spoken @4.5s, card @1.2s),
    # missing anchor, template reused within 40s, >5s hold
    bad_bp = EditBlueprint(
        project_slug="p4-val",
        target_format="format_1_shorts",
        cuts=[EditCut(clip_id="raw_001", source_start=0.0, source_end=10.0, zoom_punch="none")],
        motion_cards=[
            MotionOverlay(template="stat_card", timeline_start=1.2, duration=1.5, headline="BREAKOUT SETUP"),
            MotionOverlay(template="stat_card", timeline_start=5.5, duration=1.5, headline="VOLUME UP", anchor_phrase="volume"),
        ],
        sfx=[SfxTrigger(sfx_name="whoosh", timeline_at=1.2)],
        mentor_council=["TestMentor"],
        lead_editor="TestLead",
    )
    rm = time_remap(segs, bad_bp.cuts)
    res_bad = validate_creative_gates(bad_bp, manifest, proj, rm)
    assert res_bad["passed"] is False
    joined = "\n".join(res_bad["errors"])
    assert "PRE_SPOKEN_VISUAL" in joined
    assert "MISSING_ANCHOR_PHRASE" in joined
    assert "TEMPLATE_COOLDOWN_40S" in joined
    assert "HOOK_STATIC_1S" in joined
    assert "VISUAL_HOLD_TOO_LONG" in joined
    assert "avg_shot_len_sec" in res_bad["target_comparison"]
    assert "text_changes_per_min" in res_bad["target_comparison"]

    # Autofill anchors + valid motion/text opener passes anchor & hook check cleanly
    words_good = [
        WordTimestamp(word="Watch", start=0.3, end=0.9),
        WordTimestamp(word="breakout", start=4.5, end=5.3),
        WordTimestamp(word="volume", start=6.5, end=7.2),
    ]
    segs_good = [TranscriptSegment(id=1, clip_id="raw_001", start=0.0, end=10.0, text="Watch breakout volume", words=words_good)]
    rm_good = time_remap(segs_good, [
        EditCut(clip_id="raw_001", source_start=0.0, source_end=3.2, zoom_punch="punch_in", transition_preset="cut"),
        EditCut(clip_id="raw_001", source_start=3.2, source_end=6.4, zoom_punch="none", transition_preset="zoom_in"),
        EditCut(clip_id="raw_001", source_start=6.4, source_end=10.0, zoom_punch="smooth_push", transition_preset="blur_through"),
    ])
    af_bp, af_notes = autofill_anchors_from_transcript(
        bad_bp.model_copy(
            update={
                "cuts": [
                    EditCut(clip_id="raw_001", source_start=0.0, source_end=3.2, zoom_punch="punch_in", transition_preset="cut"),
                    EditCut(clip_id="raw_001", source_start=3.2, source_end=6.4, zoom_punch="none", transition_preset="zoom_in"),
                    EditCut(clip_id="raw_001", source_start=6.4, source_end=10.0, zoom_punch="smooth_push", transition_preset="blur_through", is_topic_change=True),
                ],
                "motion_cards": [
                    MotionOverlay(template="stat_card", timeline_start=0.4, duration=1.5, headline="WATCH NOW", anchor_phrase="Watch"),
                ],
                "keyword_pops": [
                    KeywordPopOverlay(small_line="TRADE", accent_line="VOLUME", anchor_phrase="volume", duration=1.4),
                ],
                "sfx": [SfxTrigger(sfx_name="whoosh", timeline_at=4.6)],
            }
        ),
        rm_good,
    )
    assert any("Auto-filled sfx" in n for n in af_notes)
    res_good = validate_creative_gates(af_bp, manifest, proj, rm_good)
    assert res_good["passed"] is True, res_good["errors"]


@pytest.mark.slow
def test_phase4_render_blocks_pre_spoken_and_empty_disclaimer_and_renders_valid_disclaimer(tmp_path: Path) -> None:
    cfg, proj, manifest, raw_it = _make_raw_project(tmp_path, "p4-render", dur=6.0)
    words = [
        WordTimestamp(word="First", start=0.2, end=0.8),
        WordTimestamp(word="breakout", start=4.2, end=5.0),
    ]
    segs = [TranscriptSegment(id=1, clip_id=raw_it.clip_id, start=0.0, end=5.5, text="First breakout", words=words)]

    # 1. disclaimer_enabled=true + empty disclaimer_text MUST fail render
    (proj / "01_input" / "brand_kit").mkdir(parents=True)
    (proj / "01_input" / "brand_kit" / "brand.json").write_text(
        json.dumps({"disclaimer_enabled": True, "disclaimer_text": ""}),
        encoding="utf-8",
    )
    bp_base = EditBlueprint(
        project_slug="p4-render",
        target_format="format_1_shorts",
        cuts=[EditCut(clip_id=raw_it.clip_id, source_start=0.0, source_end=5.5, zoom_punch="punch_in")],
        music_track=None,
        mentor_council=["TestMentor"],
        lead_editor="TestLead",
    )
    with pytest.raises(ValueError, match="DISCLAIMER_TEXT_EMPTY"):
        render_final_mp4(bp_base, manifest, segs, proj, cfg, remotion_available=False)

    # 2. PRE_SPOKEN_VISUAL MUST block render
    (proj / "01_input" / "brand_kit" / "brand.json").write_text(
        json.dumps({"disclaimer_enabled": True, "disclaimer_text": "Educational content only. Not financial advice."}),
        encoding="utf-8",
    )
    bp_prespoken = bp_base.model_copy(
        update={
            "motion_cards": [MotionOverlay(template="stat_card", timeline_start=1.0, duration=1.5, headline="BREAKOUT LIVE")]
        }
    )
    with pytest.raises(ValueError, match="PRE_SPOKEN_VISUAL"):
        render_final_mp4(bp_prespoken, manifest, segs, proj, cfg, remotion_available=False)

    # 3. Valid disclaimer_enabled=true renders persistent bottom banner cleanly
    bp_valid = bp_base.model_copy(
        update={
            "motion_cards": [MotionOverlay(template="stat_card", timeline_start=0.4, duration=1.2, headline="START", anchor_phrase="First")]
        }
    )
    metrics = render_final_mp4(bp_valid, manifest, segs, proj, cfg, remotion_available=False)
    assert metrics["verified"] is True
    assert (proj / "04_output" / "final_ready.mp4").is_file()
