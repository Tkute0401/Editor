"""Creative Pass Phase 3 tests & 20s acceptance render: all FFmpeg transition presets, handle borrowing, A/V sync, validator."""

from __future__ import annotations

import pytest

import shutil
from pathlib import Path

from PIL import Image, ImageDraw

from tools.video_editor.config import load_config, run_subprocess
from tools.video_editor.ingest import ingest_local_path
from tools.video_editor.media_analyzer import probe_media_item
from tools.video_editor.planner import validate_transition_rules
from tools.video_editor.render_ffmpeg import TRANSITION_XFADE_MAP, get_transition_xfade_name, render_final_mp4
from tools.video_editor.schemas import EditBlueprint, EditCut, ProjectManifest, TranscriptSegment, WordTimestamp


def test_transition_validator_rules_and_xfade_mapping() -> None:
    # Verify mapping names
    assert get_transition_xfade_name("blur_through") == "hblur"
    assert get_transition_xfade_name("flash_white") == "fadewhite"
    assert get_transition_xfade_name("zoom_in") == "zoomin"
    assert get_transition_xfade_name("dissolve") == "dissolve"
    assert get_transition_xfade_name("wipe_clean", "left") == "wipeleft"
    assert get_transition_xfade_name("wipe_clean", "right") == "wiperight"
    assert get_transition_xfade_name("glow_burst") == "fade"
    assert get_transition_xfade_name("light_leak") == "fade"
    assert get_transition_xfade_name("glitch") == "pixelize"
    assert get_transition_xfade_name("whip") == "slideleft"

    # Reject >2 consecutive non-cut presets, non-topic glow_burst/light_leak, non-cut punchline, low variety
    bad_bp = EditBlueprint(
        project_slug="tr-bad",
        target_format="format_1_shorts",
        cuts=[
            EditCut(clip_id="raw_001", source_start=0.0, source_end=2.5, transition_preset="cut"),
            EditCut(clip_id="raw_001", source_start=2.5, source_end=5.0, transition_preset="whip"),
            EditCut(clip_id="raw_001", source_start=5.0, source_end=7.5, transition_preset="whip"),
            EditCut(clip_id="raw_001", source_start=7.5, source_end=10.0, transition_preset="whip"),
            EditCut(clip_id="raw_001", source_start=10.0, source_end=12.5, transition_preset="light_leak", is_topic_change=False),
            EditCut(clip_id="raw_001", source_start=12.5, source_end=15.0, transition_preset="zoom_in", is_punchline=True),
        ],
        mentor_council=["TestMentor"],
        lead_editor="TestLead",
    )
    errs = validate_transition_rules(bad_bp)
    assert any("CONSECUTIVE_TRANSITION_PRESET" in e for e in errs)
    assert any("TRANSITION_TOPIC_ONLY" in e for e in errs)
    assert any("PUNCHLINE_NOT_HARD_CUT" in e for e in errs)


@pytest.mark.slow
def test_phase3_20s_acceptance_all_presets_sync_and_contact_sheet(tmp_path: Path) -> None:
    cfg = load_config()
    if not cfg.ffmpeg_bin or not cfg.ffprobe_bin:
        return

    proj = cfg.projects_root / "creative-phase3-acc"
    if proj.exists():
        shutil.rmtree(proj)
    proj.mkdir(parents=True)

    # Generate 24s synthetic test video with visual timecode motion + synced 330Hz audio
    src_mp4 = tmp_path / "raw_24s.mp4"
    res = run_subprocess(
        [
            str(cfg.ffmpeg_bin),
            "-y",
            "-f",
            "lavfi",
            "-i",
            "testsrc2=size=1080x1920:rate=30:duration=24.0",
            "-f",
            "lavfi",
            "-i",
            "sine=frequency=330:sample_rate=48000:duration=24.0",
            "-c:v",
            "libx264",
            "-preset",
            "ultrafast",
            "-pix_fmt",
            "yuv420p",
            "-c:a",
            "aac",
            str(src_mp4),
        ],
        timeout_sec=60,
        cfg=cfg,
    )
    assert res.returncode == 0

    manifest = ProjectManifest(project_slug="creative-phase3-acc", target_format="format_1_shorts")
    items = ingest_local_path(src_mp4, proj, "raw", manifest)
    probe_media_item(items[0], proj, cfg)

    presets = [
        ("cut", False, False, "left"),
        ("blur_through", False, False, "left"),
        ("flash_white", False, False, "left"),
        ("zoom_in", False, False, "left"),
        ("dissolve", False, False, "left"),
        ("wipe_clean", False, False, "right"),
        ("glow_burst", True, False, "left"),
        ("light_leak", True, False, "left"),
        ("glitch", False, False, "left"),
        ("whip", False, False, "left"),
        ("cut", False, True, "left"),  # punchline hard cut
    ]
    cuts = []
    # 11 cuts totaling 20.0s (each ~1.8s, short boundaries exercising handle borrowing cleanly)
    t_cur = 1.0
    for idx, (pre, is_topic, is_punch, wdir) in enumerate(presets):
        dur_slice = 1.82 if idx < len(presets) - 1 else 1.80
        cuts.append(
            EditCut(
                clip_id=items[0].clip_id,
                source_start=round(t_cur, 2),
                source_end=round(t_cur + dur_slice, 2),
                transition_preset=pre,
                wipe_dir=wdir,
                is_topic_change=is_topic,
                is_punchline=is_punch,
                jump_zoom="none",
            )
        )
        t_cur += dur_slice

    segs = [
        TranscriptSegment(
            id=1,
            clip_id=items[0].clip_id,
            start=1.0,
            end=21.0,
            text="Order flow breakout signal tested cleanly",
            words=[WordTimestamp(word=w, start=2.0 + i * 2.5, end=3.2 + i * 2.5) for i, w in enumerate(["Order", "flow", "breakout", "signal", "tested", "cleanly"])],
        )
    ]
    bp = EditBlueprint(
        project_slug="creative-phase3-acc",
        target_format="format_1_shorts",
        width=1080,
        height=1920,
        fps=30,
        cuts=cuts,
        music_track=None,
        use_light_leak=True,
        mentor_council=["TestScript"],
        lead_editor="TestLead",
    )
    assert validate_transition_rules(bp) == []

    metrics = render_final_mp4(bp, manifest, segs, proj, cfg, remotion_available=False)
    assert metrics["verified"] is True
    assert abs(float(metrics.get("av_sync_delta_sec", 99.0))) <= 0.12
    assert float(metrics.get("duration_sec", 0.0)) >= 19.0
    assert set(TRANSITION_XFADE_MAP.keys()) - {"crossfade"} <= set(metrics.get("transition_xfade_map", {}).keys())

    # Save boundary contact sheet across all transition timestamps
    out_mp4 = proj / "04_output" / "final_ready.mp4"
    sheet_dir = proj / "05_research"
    sheet_dir.mkdir(parents=True, exist_ok=True)
    thumbs: list[tuple[str, Image.Image]] = []
    for idx in range(1, len(cuts)):
        t_bound = round(idx * 1.82 - 0.04, 2)
        p_jpg = proj / "temp" / f"tr_{idx:02d}.jpg"
        r = run_subprocess(
            [str(cfg.ffmpeg_bin), "-y", "-ss", f"{t_bound:.2f}", "-i", str(out_mp4), "-frames:v", "1", "-vf", "scale=270:-2", "-q:v", "4", str(p_jpg)],
            timeout_sec=20,
            cfg=cfg,
        )
        if r.returncode == 0 and p_jpg.is_file():
            with Image.open(p_jpg) as im:
                thumbs.append((f"{presets[idx][0]}@{t_bound:.1f}s", im.convert("RGB")))

    assert len(thumbs) >= 8
    cols = 5
    rows = (len(thumbs) + cols - 1) // cols
    tw, th = thumbs[0][1].size
    canvas = Image.new("RGB", (tw * cols, 40 + th * rows), (12, 16, 26))
    dr = ImageDraw.Draw(canvas)
    dr.text((10, 10), "PHASE 3 TRANSITION PRESETS CONTACT SHEET (20s RENDER)", fill=(132, 204, 22))
    for i, (lbl, im) in enumerate(thumbs):
        r_i, c_i = divmod(i, cols)
        x, y = c_i * tw, 40 + r_i * th
        canvas.paste(im, (x, y))
        dr.rectangle([x + 2, y + 2, x + 220, y + 22], fill=(0, 0, 0))
        dr.text((x + 6, y + 4), lbl, fill=(248, 250, 252))
    sheet_out = sheet_dir / "phase3_transitions_sheet.jpg"
    canvas.save(sheet_out, quality=90)
    assert sheet_out.is_file()
