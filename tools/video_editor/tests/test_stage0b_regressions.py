from __future__ import annotations

import subprocess
from pathlib import Path

import cv2
import numpy as np

from tools.video_editor import visual_qa, workflow_gates
from tools.video_editor.config import load_config
from tools.video_editor.schemas import (
    BrollOverlay,
    EditBlueprint,
    EditCut,
    EffectChoice,
    KeywordPopOverlay,
)


def test_cover_burned_captions_defaults_to_auto() -> None:
    bp = EditBlueprint(
        project_slug="s0b",
        target_format="format_1_shorts",
        mentor_council=["hayden-hillier-smith"],
        lead_editor="hayden-hillier-smith",
        cuts=[EditCut(clip_id="raw_001", source_start=0.0, source_end=4.0)],
    )
    assert bp.cover_burned_captions == "auto"
    assert bp.captions_on_broll_only is False


def test_broll_quality_gate_rejects_dark_magenta_and_passes_coding_clips(tmp_path: Path) -> None:
    # Synthetic dark-magenta defect matching stock_002 profile (dark bg + >60% magenta cast)
    mag = np.full((180, 120, 3), (45, 5, 42), dtype=np.uint8)
    mag[20:140, 50:115] = (180, 20, 175)  # BGR magenta -> rg_vs_b >> 48, sat_hi > 55%
    mag_p = tmp_path / "dark_magenta.jpg"
    cv2.imwrite(str(mag_p), mag)
    r_bad = visual_qa.check_broll_frame_quality(mag_p)
    assert not r_bad["passed"]
    assert any("severe_color_cast" in r for r in r_bad["reasons"])

    # Synthetic dark-room clear laptop screen (matches stock_004 / stock_007)
    lap = np.full((180, 120, 3), 12, dtype=np.uint8)
    lap[40:120, 20:100] = (95, 85, 70)
    lap_p = tmp_path / "dark_room_laptop.jpg"
    cv2.imwrite(str(lap_p), lap)
    r_ok = visual_qa.check_broll_frame_quality(lap_p)
    assert r_ok["passed"]


def test_schedule_effects_keeps_non_overlapping_glass_widgets_and_rgb_glitch() -> None:
    bp = EditBlueprint(
        project_slug="s0b-fx",
        target_format="format_1_shorts",
        mentor_council=["hayden-hillier-smith"],
        lead_editor="hayden-hillier-smith",
        cuts=[EditCut(clip_id="raw_001", source_start=0.0, source_end=35.0)],
        brolls=[BrollOverlay(clip_id="stock_007", timeline_start=3.64, duration=3.36)],
        keyword_pops=[
            KeywordPopOverlay(small_line="THINK", accent_line="EVERYTHING?", timeline_start=1.10, duration=1.30),
            KeywordPopOverlay(small_line="RIGHT NOW", accent_line="LIVE SETUP", timeline_start=28.55, duration=1.40),
        ],
        effects=[
            EffectChoice(effect_name="rgb_glitch", anchor_word="suddenly", timeline_at=2.45, duration=0.70),
            EffectChoice(effect_name="glass_widgets", anchor_word="setup", timeline_at=27.20, duration=1.20),
        ],
    )
    _, accent_w = workflow_gates.schedule_effects_by_track(bp.effects, bp, 35.0, use_tracks=True)
    names = [e.effect_name for _, _, e in accent_w]
    assert "rgb_glitch" in names
    assert "glass_widgets" in names


def test_effect_visibility_frame_diff_fails_on_static_and_passes_on_visible_change(tmp_path: Path) -> None:
    cfg = load_config()
    if not cfg.ffmpeg_bin:
        return
    static_mp4 = tmp_path / "static.mp4"
    subprocess.run(
        [str(cfg.ffmpeg_bin), "-y", "-f", "lavfi", "-i", "color=c=gray:s=180x320:r=30:d=2.0", "-c:v", "libx264", "-preset", "ultrafast", str(static_mp4)],
        check=True,
        capture_output=True,
    )
    fx = [EffectChoice(effect_name="glass_widgets", anchor_word="setup", timeline_at=0.6, duration=0.8)]
    res_fail = visual_qa.check_effect_visibility_frame_diff(static_mp4, fx)
    assert not res_fail["passed"]
    assert len(res_fail["invisible"]) == 1

    vis_mp4 = tmp_path / "vis.mp4"
    subprocess.run(
        [
            str(cfg.ffmpeg_bin),
            "-y",
            "-f",
            "lavfi",
            "-i",
            "color=c=gray:s=180x320:r=30:d=2.0",
            "-vf",
            "drawbox=x=20:y=40:w=140:h=80:color=blue@0.9:t=fill:enable='between(t,0.6,1.4)'",
            "-c:v",
            "libx264",
            "-preset",
            "ultrafast",
            str(vis_mp4),
        ],
        check=True,
        capture_output=True,
    )
    res_ok = visual_qa.check_effect_visibility_frame_diff(vis_mp4, fx)
    assert res_ok["passed"]
