"""Creative Pass Phase 2 tests & 10s acceptance render: phrase_box, keyword_pop, Devanagari font, contrast & safe zones."""

from __future__ import annotations

import json
import shutil
from pathlib import Path

from PIL import Image

from tools.video_editor.captions import (
    contains_devanagari,
    ensure_contrasting_box_color,
    generate_ass_subtitles,
    resolve_blueprint_anchors,
    time_remap,
)
from tools.video_editor.config import load_config, run_subprocess
from tools.video_editor.ingest import ingest_local_path
from tools.video_editor.media_analyzer import probe_media_item
from tools.video_editor.render_ffmpeg import render_final_mp4
from tools.video_editor.schemas import (
    EditBlueprint,
    EditCut,
    KeywordPopOverlay,
    ProjectManifest,
    TranscriptSegment,
    WordTimestamp,
    load_brand_kit,
    wcag_contrast_ratio,
)


def test_ass_phrase_box_keyword_pop_devanagari_and_legacy_styles(tmp_path: Path) -> None:
    segs = [
        TranscriptSegment(
            id=1,
            clip_id="raw_001",
            start=0.0,
            end=6.0,
            text="Institutional order flow बाजार setup cleanly",
            words=[
                WordTimestamp(word="Institutional", start=0.2, end=1.0),
                WordTimestamp(word="order", start=1.0, end=1.6),
                WordTimestamp(word="flow", start=1.6, end=2.2),
                WordTimestamp(word="बाजार", start=2.3, end=3.1),
                WordTimestamp(word="setup", start=3.2, end=3.9),
                WordTimestamp(word="cleanly", start=4.0, end=4.8),
            ],
        )
    ]
    cuts = [EditCut(clip_id="raw_001", source_start=0.0, source_end=6.0)]
    rm = time_remap(segs, cuts)

    bk_dir = tmp_path / "bk"
    (bk_dir / "01_input" / "brand_kit").mkdir(parents=True)
    (bk_dir / "01_input" / "brand_kit" / "brand.json").write_text(
        json.dumps({"accent": "#84CC16", "caption_box_color": "#84CC16", "text_light": "#FFFFFF", "caption_style": "phrase_box"}),
        encoding="utf-8",
    )
    bk = load_brand_kit(bk_dir)
    # Even when lime #84CC16 is passed as box, ensure_contrasting_box_color guarantees >= 4.5 contrast for white text
    safe_hex, ratio = ensure_contrasting_box_color(bk.text_light, bk.caption_box_color)
    assert ratio >= 4.5
    assert safe_hex != "#84CC16"

    # Overlapping keyword_pops -> max 1 on screen at a time
    kps = [
        KeywordPopOverlay(small_line="SMART MONEY", accent_line="ORDER FLOW", timeline_start=1.0, duration=2.0),
        KeywordPopOverlay(small_line="SECOND", accent_line="OVERLAP", timeline_start=1.5, duration=2.0),
        KeywordPopOverlay(small_line="बाजार TEST", accent_line="NEXT MOVE", timeline_start=3.6, duration=1.5),
    ]
    ass_pb = tmp_path / "phrase_box.ass"
    generate_ass_subtitles(rm, ass_pb, width=1080, height=1920, style_name="phrase_box", brand_kit=bk, keyword_pops=kps, face_center_y=0.45)
    txt = ass_pb.read_text(encoding="utf-8-sig")
    assert "phrase_box_wcag_contrast=" in txt
    assert ",3,14,0,2," in txt  # BorderStyle=3 solid box, Alignment=2
    assert r"\fad(80,40)" in txt
    assert r"\fnNoto Sans Devanagari" in txt
    assert "ORDER FLOW" in txt
    assert "OVERLAP" not in txt  # Overlapping keyword_pop blocked so max 1 on screen
    assert "NEXT MOVE" in txt

    # Ensure legacy styles still generate cleanly
    for legacy in ("hormozi_pop", "editorial_box", "clean_minimal"):
        p_leg = tmp_path / f"{legacy}.ass"
        generate_ass_subtitles(rm, p_leg, style_name=legacy)
        assert p_leg.is_file() and "Dialogue:" in p_leg.read_text(encoding="utf-8-sig")


def test_phase2_10s_acceptance_render_5_frames_safe_zone_and_contrast(tmp_path: Path) -> None:
    cfg = load_config()
    if not cfg.ffmpeg_bin or not cfg.ffprobe_bin:
        return

    proj = cfg.projects_root / "creative-phase2-acc"
    if proj.exists():
        shutil.rmtree(proj)
    (proj / "01_input" / "brand_kit").mkdir(parents=True)
    (proj / "01_input" / "brand_kit" / "brand.json").write_text(
        json.dumps(
            {
                "brand_name": "TradeWithEdge",
                "accent": "#84CC16",
                "caption_box_color": "#14532D",
                "text_light": "#FFFFFF",
                "text_dark": "#0F172A",
                "fonts": {"headline": "Montserrat", "devanagari": "Noto Sans Devanagari", "accent": "Anton"},
                "caption_style": "phrase_box",
            }
        ),
        encoding="utf-8",
    )

    src_mp4 = tmp_path / "raw_10s.mp4"
    res = run_subprocess(
        [
            str(cfg.ffmpeg_bin),
            "-y",
            "-f",
            "lavfi",
            "-i",
            "color=c=#1E293B:s=1080x1920:r=30:d=10.5",
            "-f",
            "lavfi",
            "-i",
            "sine=frequency=240:sample_rate=48000:duration=10.5",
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

    manifest = ProjectManifest(project_slug="creative-phase2-acc", target_format="format_1_shorts")
    items = ingest_local_path(src_mp4, proj, "raw", manifest)
    probe_media_item(items[0], proj, cfg)
    items[0].face_center_y = 0.45

    words = [
        WordTimestamp(word="Smart", start=0.3, end=0.9),
        WordTimestamp(word="money", start=0.9, end=1.5),
        WordTimestamp(word="order", start=1.6, end=2.3),
        WordTimestamp(word="flow", start=2.3, end=3.1),
        WordTimestamp(word="बाजार", start=3.4, end=4.4),
        WordTimestamp(word="structure", start=4.5, end=5.4),
        WordTimestamp(word="volume", start=5.6, end=6.5),
        WordTimestamp(word="breakout", start=6.6, end=7.6),
        WordTimestamp(word="signals", start=7.8, end=8.8),
        WordTimestamp(word="clearly", start=8.9, end=9.8),
    ]
    segs = [TranscriptSegment(id=1, clip_id=items[0].clip_id, start=0.0, end=10.0, text=" ".join(w.word for w in words), words=words)]

    bp = EditBlueprint(
        project_slug="creative-phase2-acc",
        target_format="format_1_shorts",
        width=1080,
        height=1920,
        fps=30,
        cuts=[EditCut(clip_id=items[0].clip_id, source_start=0.0, source_end=10.0, zoom_punch="smooth_push")],
        keyword_pops=[
            KeywordPopOverlay(small_line="INSTITUTIONAL", accent_line="ORDER FLOW", anchor_phrase="order flow", duration=2.2),
            KeywordPopOverlay(small_line="REAL VOLUME", accent_line="BREAKOUT", anchor_phrase="breakout", duration=2.2),
        ],
        caption_style="phrase_box",
        music_track=None,
        mentor_council=["TestScript"],
        lead_editor="TestLead",
    )

    metrics = render_final_mp4(bp, manifest, segs, proj, cfg, remotion_available=False)
    assert metrics["verified"] is True
    assert 9.5 <= metrics["duration_sec"] <= 10.5

    # Save frames at 5 timestamps and confirm safe zone bounds & computed WCAG contrast >= 4.5
    bk = load_brand_kit(proj)
    assert wcag_contrast_ratio(bk.text_light, bk.caption_box_color) >= 4.5
    assert wcag_contrast_ratio(bk.accent, "#0F172A") >= 4.5

    out_mp4 = proj / "04_output" / "final_ready.mp4"
    frames_dir = proj / "05_research" / "phase2_frames"
    frames_dir.mkdir(parents=True, exist_ok=True)
    for idx, ts in enumerate((1.0, 2.2, 4.0, 6.8, 9.1), start=1):
        fp = frames_dir / f"frame_{idx}_{ts:.1f}s.jpg"
        r = run_subprocess(
            [str(cfg.ffmpeg_bin), "-y", "-ss", f"{ts:.2f}", "-i", str(out_mp4), "-frames:v", "1", "-q:v", "2", str(fp)],
            timeout_sec=30,
            cfg=cfg,
        )
        assert r.returncode == 0 and fp.is_file()
        with Image.open(fp) as im:
            assert im.size == (1080, 1920)
            # Confirm top/bottom safe zones remain unobstructed around text overlays
            arr = __import__("numpy").asarray(im.convert("RGB"))
            # Top 10% (y < 192) should stay solid background color (safe zone respected)
            top_std = float(arr[:192, :, :].std())
            assert top_std < 22.0, f"Text intruded into top safe zone at {ts}s (std={top_std})"
            # Mid/lower area at anchor timestamps should contain visible bright caption/keyword pixels
            mid_low_max = int(arr[260:1600, 60:960, :].max())
            assert mid_low_max > 150
