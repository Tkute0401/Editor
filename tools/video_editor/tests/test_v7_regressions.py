"""Unit tests for v7 Phase 1 regression fixes and Phase 3 storyboard restraint."""

from __future__ import annotations

import subprocess
from pathlib import Path

import cv2
import numpy as np

from tools.video_editor.captions import _candidate_lanes_for_layout, compute_split_bot_y, generate_ass_subtitles
from tools.video_editor.config import load_config
from tools.video_editor.motion_graphics import render_pillow_motion_cards
from tools.video_editor.review import check_glow_burst_halo, check_layout_switch_face_framing
from tools.video_editor.schemas import (
    BrandKitConfig,
    EditBlueprint,
    EditCut,
    EffectChoice,
    MediaItem,
    MotionOverlay,
    ProjectManifest,
    TranscriptSegment,
    WordTimestamp,
)
from tools.video_editor.workflow_gates import validate_blueprint_effects, validate_card_phrase_mappings


def test_phase1a_glow_burst_hue_gate_flags_magenta_and_passes_accent_rgb24(tmp_path: Path) -> None:
    cfg = load_config()
    if not cfg.ffmpeg_bin:
        return

    # 1. Fixture matching v6 23.12s purple/magenta wash bug -> MUST FAIL check_glow_burst_halo
    magenta_mp4 = tmp_path / "magenta_23_12s.mp4"
    # Base frames 0.0..0.4s and 0.6..1.0s neutral slate; frames at t=0.45..0.55 purple/magenta tint!
    subprocess.run(
        [
            str(cfg.ffmpeg_bin),
            "-y",
            "-f",
            "lavfi",
            "-i",
            "color=c=0x1E293B:s=360x640:r=30:d=1.2",
            "-vf",
            "drawbox=x=0:y=0:w=360:h=640:color=0xA855F7@0.85:t=fill:enable='between(t,0.40,0.60)'",
            "-c:v",
            "libx264",
            "-preset",
            "ultrafast",
            "-pix_fmt",
            "yuv420p",
            str(magenta_mp4),
        ],
        check=True,
        capture_output=True,
    )
    bp = EditBlueprint(
        project_slug="gb-test",
        target_format="format_1_shorts",
        width=360,
        height=640,
        fps=30,
        cuts=[
            EditCut(clip_id="raw_001", source_start=0.0, source_end=0.5),
            EditCut(clip_id="raw_001", source_start=0.5, source_end=1.2, transition_in="glow_burst", transition_preset="glow_burst", is_topic_change=True),
        ],
        mentor_council=["hayden-hillier-smith"],
        lead_editor="hayden-hillier-smith",
    )
    bad_res = check_glow_burst_halo(magenta_mp4, bp, accent_hex="#84CC16")
    assert bad_res["checked_count"] == 1
    assert not bad_res["passed"]
    assert bad_res["samples"][0]["hue_shift_outside_accent_deg"] >= 25.0

    # 2. Warm-white + brand accent rgb24 screen bloom -> MUST PASS check_glow_burst_halo
    accent_mp4 = tmp_path / "accent_rgb24.mp4"
    subprocess.run(
        [
            str(cfg.ffmpeg_bin),
            "-y",
            "-f",
            "lavfi",
            "-i",
            "color=c=0x1E293B:s=360x640:r=30:d=1.2",
            "-filter_complex",
            (
                "[0:v]split=2[b][g];"
                "[b]format=rgb24[brgb];"
                "[g]format=rgb24,gblur=sigma=12,colorchannelmixer=rr=0.831:gg=0.904:bb=0.578,"
                "fade=t=in:st=0.40:d=0.10:color=black,fade=t=out:st=0.50:d=0.10:color=black[gp];"
                "[brgb][gp]blend=all_mode=screen:all_opacity=0.38:enable='between(t,0.40,0.60)',format=yuv420p[out]"
            ),
            "-map",
            "[out]",
            "-c:v",
            "libx264",
            "-preset",
            "ultrafast",
            "-pix_fmt",
            "yuv420p",
            str(accent_mp4),
        ],
        check=True,
        capture_output=True,
    )
    ok_res = check_glow_burst_halo(accent_mp4, bp, accent_hex="#84CC16")
    assert ok_res["checked_count"] == 1
    assert ok_res["passed"]
    assert ok_res["samples"][0]["hue_shift_outside_accent_deg"] < 25.0


def test_phase1b_cta_phrase_mapping_timing_and_card_index_isolation(tmp_path: Path) -> None:
    cfg = load_config()
    if not cfg.ffmpeg_bin:
        return

    words = [
        WordTimestamp(word="hamari", start=23.54, end=23.88),
        WordTimestamp(word="free", start=23.89, end=24.22),
        WordTimestamp(word="educational", start=24.23, end=24.56),
        WordTimestamp(word="masterclass", start=24.57, end=24.91),
        WordTimestamp(word="pe", start=33.84, end=34.11),
        WordTimestamp(word="click", start=34.12, end=34.40),
        WordTimestamp(word="kijiye", start=34.40, end=34.84),
        WordTimestamp(word="join", start=37.26, end=37.60),
        WordTimestamp(word="kijiye", start=37.60, end=37.95),
    ]
    from tools.video_editor.captions import RemappedWord

    rw = [RemappedWord(word=w.word, out_start=w.start, out_end=w.end) for w in words]
    bk = BrandKitConfig(accent="#84CC16", cta_style="click_below")

    # v6 broken CTA timing & wrong text -> MUST fail multiple rules
    bp_bad = EditBlueprint(
        project_slug="cta-bad",
        target_format="format_1_shorts",
        cuts=[EditCut(clip_id="raw_001", source_start=0.0, source_end=38.0)],
        motion_cards=[
            MotionOverlay(template="glow_statement", timeline_start=23.89, duration=2.3, headline="JOIN NOW", anchor_phrase="free"),
            MotionOverlay(template="glass_toast", timeline_start=37.26, duration=0.70, headline="JOIN NOW", anchor_phrase="join"),
        ],
        mentor_council=["hayden-hillier-smith"],
        lead_editor="hayden-hillier-smith",
    )
    errs_bad = validate_card_phrase_mappings(bp_bad, bk, rw, total_dur=38.0)
    assert any("CARD_PHRASE_MISMATCH" in e for e in errs_bad)
    assert any("CTA_ANCHOR_MISSING" in e for e in errs_bad)

    # Fixed v7 cards -> cleanly anchored to spoken phrases & ends >=0.30s before end
    bp_ok = EditBlueprint(
        project_slug="cta-ok",
        target_format="format_1_shorts",
        cuts=[EditCut(clip_id="raw_001", source_start=0.0, source_end=38.0)],
        motion_cards=[
            MotionOverlay(template="glow_statement", timeline_start=23.89, duration=2.15, headline="FREE MASTERCLASS", anchor_phrase="free"),
            MotionOverlay(template="glass_toast", timeline_start=34.12, duration=3.35, headline="CLICK BELOW TO JOIN", anchor_phrase="click"),
        ],
        mentor_council=["hayden-hillier-smith"],
        lead_editor="hayden-hillier-smith",
    )
    assert validate_card_phrase_mappings(bp_ok, bk, rw, total_dur=38.0) == []

    # Verify card_indices=[1] never overwrites card_000.webm in render_pillow_motion_cards
    single0 = bp_ok.model_copy(update={"width": 270, "height": 480, "fps": 15, "motion_cards": [bp_ok.motion_cards[0].model_copy(update={"duration": 0.6})]})
    single1 = bp_ok.model_copy(update={"width": 270, "height": 480, "fps": 15, "motion_cards": [bp_ok.motion_cards[1].model_copy(update={"duration": 0.8})]})
    m0 = render_pillow_motion_cards(single0, tmp_path, cfg, card_indices=[0])
    m1 = render_pillow_motion_cards(single1, tmp_path, cfg, card_indices=[1])
    assert 0 in m0 and m0[0].name == "card_000.webm"
    assert 1 in m1 and m1[1].name == "card_001.webm"
    assert m0[0].exists() and m1[1].exists() and m0[0] != m1[1]


def test_phase1c_split_captions_prefer_below_divider_and_forbid_face_to_mic_and_reels_ui(tmp_path: Path) -> None:
    # 1. split_top_graphic candidates never contain face-to-mic lane and never exceed IG Reels ceiling y=1560
    cands_split = _candidate_lanes_for_layout(
        "split_top_graphic",
        prot_box=(280.0, 960.0, 760.0, 1450.0),
        content_rects=[(40.0, 60.0, 1040.0, 860.0)],
        box_h=72.0,
        out_w=1080,
        out_h=1920,
        mic_prot_box=(520.0, 1540.0, 580.0, 1600.0),
    )
    lane_names = [c[0] for c in cands_split]
    assert not any("between_face_mic" in ln for ln in lane_names)
    assert all((y + 72.0) <= 1560.5 for _ln, y in cands_split)
    assert lane_names[0] == "split_below_divider"

    # 2. Even if face top sits 28px below divider (<36px, >=24px), generate_ass_subtitles must pick split_below_divider, NEVER y=1581-1663
    fake_track = {
        "available": True,
        "width": 1080,
        "height": 1920,
        "coverage_pct": 100.0,
        "samples": [{"t": t * 0.2, "box": [380.0, 460.0, 260.0, 290.0], "status": "detected"} for t in range(30)],
        "mic_box": [540.0, 1180.0, 580.0, 1220.0],
        "mic_track": {"coverage_pct": 100.0, "samples": [{"t": t * 0.2, "box": [540.0, 1180.0, 580.0, 1220.0], "status": "detected"} for t in range(30)]},
    }
    manifest = ProjectManifest(
        project_slug="split-lane-fix",
        target_format="format_1_shorts",
        items=[
            MediaItem(clip_id="raw_001", orig_filename="raw.mp4", relative_path="raw.mp4", sha256="a" * 64, media_kind="video", category="raw", duration_sec=6.0, face_center_y=0.35),
            MediaItem(clip_id="gfx_001", orig_filename="gfx.mp4", relative_path="gfx.mp4", sha256="b" * 64, media_kind="video", category="broll_stock", duration_sec=3.0, source="generated"),
        ],
    )
    bp = EditBlueprint(
        project_slug="split-lane-fix",
        target_format="format_1_shorts",
        cuts=[EditCut(clip_id="raw_001", source_start=0.0, source_end=4.0)],
        brolls=[],
        mentor_council=["hayden-hillier-smith"],
        lead_editor="hayden-hillier-smith",
    )
    from tools.video_editor.schemas import BrollOverlay

    bp = bp.model_copy(
        update={
            "brolls": [BrollOverlay(clip_id="gfx_001", timeline_start=0.5, duration=2.5, placement="split_top_graphic", usage_mode="split_top_graphic")]
        }
    )
    from tools.video_editor.captions import RemappedWord

    rw = [
        RemappedWord(word="nahi", out_start=0.80, out_end=1.10),
        RemappedWord(word="paaye", out_start=1.10, out_end=1.45),
        RemappedWord(word="ho", out_start=1.45, out_end=1.80),
        RemappedWord(word="toh", out_start=1.80, out_end=2.15),
    ]
    csv_out = tmp_path / "CAPTION_LANES.csv"
    ass_p = generate_ass_subtitles(
        rw,
        tmp_path / "captions.ass",
        width=1080,
        height=1920,
        style_name="phrase_box",
        blueprint=bp,
        manifest=manifest,
        face_tracks_by_clip={"raw_001": fake_track},
        caption_lanes_csv=csv_out,
    )
    rows = csv_out.read_text(encoding="utf-8").splitlines()
    assert len(rows) >= 2
    assert "split_below_divider" in rows[1]
    assert "159" not in ass_p.read_text(encoding="utf-8") and "1600" not in ass_p.read_text(encoding="utf-8")


def test_phase1d_split_bot_y_headroom_and_layout_switch_framing_gate(tmp_path: Path) -> None:
    cfg = load_config()
    if not cfg.ffmpeg_bin:
        return
    # Verify dynamic split_bot_y keeps forehead + hair below divider (bot_y <= min_face_y - 42px)
    high_face_track = {
        "width": 1080,
        "height": 1920,
        "samples": [{"t": 0.0, "box": [390.0, 420.0, 260.0, 300.0], "status": "detected"}],
    }
    bp = EditBlueprint(
        project_slug="head-clip",
        target_format="format_1_shorts",
        cuts=[EditCut(clip_id="raw_001", source_start=0.0, source_end=2.0)],
        mentor_council=["hayden-hillier-smith"],
        lead_editor="hayden-hillier-smith",
    )
    bot_y = compute_split_bot_y(0.0, 1.5, bp, None, {"raw_001": high_face_track}, 1080, 1920, fallback_face_cy=0.45)
    # Must not exceed 420 - 0.28*300 = 336 so head top stays completely inside bottom speaker panel
    assert bot_y <= 336

    # Also test check_layout_switch_face_framing flags clipped/duplicate face and passes clean panel face
    from unittest.mock import patch as _patch
    clean_mp4 = tmp_path / "clean_switch.mp4"
    subprocess.run(
        [str(cfg.ffmpeg_bin), "-y", "-f", "lavfi", "-i", "color=c=0x111827:s=360x640:r=30:d=2.0", "-pix_fmt", "yuv420p", str(clean_mp4)],
        check=True,
        capture_output=True,
    )
    from tools.video_editor.schemas import BrollOverlay

    bp_sw = bp.model_copy(update={"brolls": [BrollOverlay(clip_id="gfx_001", timeline_start=0.5, duration=1.0, placement="split_top_graphic", usage_mode="split_top_graphic")]})
    with _patch("tools.video_editor.review.detect_faces_yunet", return_value=("ok", [(100.0, 400.0, 120.0, 140.0, 0.95)])):
        res_ok = check_layout_switch_face_framing(clean_mp4, bp_sw, cfg)
    assert res_ok["passed"]
    with _patch("tools.video_editor.review.detect_faces_yunet", return_value=("ok", [(100.0, 260.0, 120.0, 140.0, 0.95)])):
        res_bad = check_layout_switch_face_framing(clean_mp4, bp_sw, cfg)
    assert not res_bad["passed"]


def test_phase2_auto_detect_stt_no_devanagari_and_local_rapidocr(tmp_path: Path) -> None:
    """Verify STT auto-detect omits forced 'hi' for non-Hindi audio and RapidOCR reads frame text with zero quota."""
    from dataclasses import replace
    from unittest.mock import patch
    from tools.video_editor.captions import contains_devanagari
    from tools.video_editor.ref_analysis import analyze_reference_reel

    cfg_real = load_config()
    if not cfg_real.ffmpeg_bin:
        return
    cfg = replace(cfg_real, repo_root=tmp_path, storage_root=tmp_path / "st", projects_root=tmp_path / "st" / "projects")
    ref_dir = tmp_path / "01_input" / "reference" / "ig" / "EN_TEST"
    ref_dir.mkdir(parents=True, exist_ok=True)
    # Build 2s clip with bold text overlay + sine audio
    from tools.video_editor.config import ASSETS_DEFAULT_DIR
    font_p = str((ASSETS_DEFAULT_DIR / "fonts" / "default_bold.ttf").resolve()).replace("\\", "/").replace(":", "\\:")
    subprocess.run(
        [
            str(cfg_real.ffmpeg_bin),
            "-y",
            "-f",
            "lavfi",
            "-i",
            "color=c=0x0F172A:s=360x640:r=15:d=2.0",
            "-f",
            "lavfi",
            "-i",
            "sine=frequency=440:duration=2.0",
            "-vf",
            f"drawtext=fontfile='{font_p}':text='ORDER FLOW':fontcolor=white:fontsize=44:x=(w-text_w)/2:y=240",
            "-c:v",
            "libx264",
            "-preset",
            "ultrafast",
            "-pix_fmt",
            "yuv420p",
            "-c:a",
            "aac",
            str(ref_dir / "clip.mp4"),
        ],
        check=True,
        capture_output=True,
    )
    (ref_dir / "metrics.csv").write_text("shortcode,date,type,likes,comments,video_view_count,caption,hashtags,url\nT1,2026-12-09,reel,10,1,100,Comment GROW,,https://instagram.com/reel/T1/\n", encoding="utf-8")

    seen_langs: list[object] = []

    def _fake_call_role(role: str, **kwargs):
        if role == "stt":
            seen_langs.append(kwargs.get("language"))
            return {
                "ok": True,
                "text": "Order flow shows real institutional buying.",
                "data": {"language": "english"},
                "words": [{"word": "Order", "start": 0.1, "end": 0.4}, {"word": "flow", "start": 0.4, "end": 0.8}],
            }
        raise AssertionError(f"Zero vision API calls expected with RapidOCR, got role={role}")

    with patch("tools.video_editor.ref_analysis.call_role", side_effect=_fake_call_role):
        res = analyze_reference_reel(ref_dir, cfg, local_only=False)
    assert res["ok"]
    assert res["vision_calls_used"] == 0
    assert seen_langs == [None]
    assert res["detected_language"] == "english"
    assert res["has_devanagari"] is False
    assert res["ocr_meta"]["available"] is True
    md = (ref_dir / "REFERENCE_ANALYSIS.md").read_text(encoding="utf-8")
    assert not contains_devanagari(md.split("## 4. Audio Transcript")[1].split("## 5.")[0])
    assert "ORDER FLOW" in md.upper()


def test_phase3_effect_restraint_limits_and_no_grade_conflict() -> None:
    ok_fx = [
        EffectChoice(effect_name="word_slam", anchor_word="footprints", timeline_at=0.2, duration=1.5),
        EffectChoice(effect_name="moody_grade", anchor_word="", timeline_at=0.0, duration=30.0),
        EffectChoice(effect_name="punch_zoom", anchor_word="real", timeline_at=7.1, duration=0.45),
        EffectChoice(effect_name="punch_zoom", anchor_word="simple", timeline_at=27.6, duration=0.45),
        EffectChoice(effect_name="dm_cta", anchor_word="click", timeline_at=34.1, duration=3.2),
    ]
    bp_ok = EditBlueprint(
        project_slug="restraint-ok",
        target_format="format_1_shorts",
        cuts=[EditCut(clip_id="raw_001", source_start=0.0, source_end=38.0)],
        effects=ok_fx,
        mentor_council=["hayden-hillier-smith"],
        lead_editor="hayden-hillier-smith",
    )
    assert validate_blueprint_effects(bp_ok) == []

    # Conflicting grades (moody_grade + golden_hour_slider) -> MUST FAIL
    bp_conflict = bp_ok.model_copy(
        update={"effects": ok_fx + [EffectChoice(effect_name="golden_hour_slider", anchor_word="", timeline_at=10.0, duration=2.0)]}
    )
    assert any("EFFECT_GRADE_CONFLICT" in e for e in validate_blueprint_effects(bp_conflict))

    # Duplicate non-punch_zoom effect -> MUST FAIL
    bp_dup = bp_ok.model_copy(
        update={"effects": ok_fx + [EffectChoice(effect_name="word_slam", anchor_word="edge", timeline_at=15.0, duration=1.5)]}
    )
    assert any("EFFECT_RESTRAINT_REPEAT" in e for e in validate_blueprint_effects(bp_dup))


def test_phase1cd_split_end_boundary_does_not_bleed_into_next_fullframe_phrase() -> None:
    """When split_top_graphic ends right where the next full-frame phrase begins, half-open + interior sampling keeps it full-frame."""
    from tools.video_editor.captions import _union_face_boxes_over_span, resolve_timeline_layout_at
    from tools.video_editor.schemas import BrollOverlay

    bp = EditBlueprint(
        project_slug="boundary-bleed",
        target_format="format_1_shorts",
        cuts=[EditCut(clip_id="raw_001", source_start=0.0, source_end=26.0)],
        brolls=[BrollOverlay(clip_id="gfx_001", timeline_start=21.472, duration=2.072, placement="split_top_graphic", usage_mode="split_top_graphic")],
        mentor_council=["hayden-hillier-smith"],
        lead_editor="hayden-hillier-smith",
    )
    # 21.472 + 2.072 = 23.544 exact boundary must evaluate to full-frame, not split_top_graphic
    assert resolve_timeline_layout_at(23.544, bp) == "full-frame"

    face_tracks = {
        "raw_001": {
            "width": 1080,
            "height": 1920,
            "samples": [
                {"t": 21.5, "box": [390.0, 520.0, 260.0, 320.0], "status": "detected"},
                {"t": 23.5, "box": [390.0, 520.0, 260.0, 320.0], "status": "detected"},
                {"t": 24.3, "box": [390.0, 520.0, 260.0, 320.0], "status": "detected"},
            ],
        }
    }
    dom, boxes, missing = _union_face_boxes_over_span(23.544, 24.231, bp, None, face_tracks, 1080, 1920)
    assert dom == "full-frame"
    assert missing is False
    assert boxes

