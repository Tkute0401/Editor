"""Stage 0e regression tests: non-overlapping ASS events, render-level OCR check, strict fragments=0, and B-roll vision hook."""

from __future__ import annotations

import subprocess
from pathlib import Path
from unittest.mock import patch

import cv2
import numpy as np

from tools.video_editor.captions import RemappedWord, generate_ass_subtitles
from tools.video_editor.config import load_config
from tools.video_editor.review import _parse_ass_caption_events, audit_caption_fragmentation
from tools.video_editor.schemas import EditBlueprint, EditCut
from tools.video_editor.visual_qa import check_broll_visual_quality


def test_ass_events_never_overlap_and_render_ocr_clean(tmp_path: Path) -> None:
    cfg = load_config()
    if not cfg.ffmpeg_bin:
        return
    # Simulate two consecutive chunks whose word timings overlap (like a cut overlap at 39s)
    words = [
        RemappedWord(word="keeps", out_start=0.10, out_end=0.60),
        RemappedWord(word="helping", out_start=0.60, out_end=1.10),
        RemappedWord(word="me", out_start=1.10, out_end=1.40),
        RemappedWord(word="grow.", out_start=1.40, out_end=2.10),
        RemappedWord(word="I", out_start=1.30, out_end=1.80),
        RemappedWord(word="am", out_start=1.80, out_end=2.30),
        RemappedWord(word="looking", out_start=2.30, out_end=2.70),
        RemappedWord(word="forward.", out_start=2.70, out_end=3.20),
    ]
    ass_p = tmp_path / "no_overlap.ass"
    generate_ass_subtitles(words, ass_p, width=540, height=960, style_name="clean_minimal")

    spans = _parse_ass_caption_events(ass_p, 540, 960)
    assert len(spans) >= 2
    for i in range(1, len(spans)):
        assert spans[i]["start"] >= spans[i - 1]["end"] - 1e-6, (
            f"Overlapping ASS events: {spans[i - 1]} vs {spans[i]}"
        )

    # Render a 2.4s dark MP4 with the ASS burned in and verify OCR at t=1.7s reads one clean phrase
    vid_p = tmp_path / "test_cap.mp4"
    ass_esc = str(ass_p).replace("\\", "/").replace(":", "\\:")
    subprocess.run(
        [
            str(cfg.ffmpeg_bin),
            "-y",
            "-f",
            "lavfi",
            "-i",
            "color=c=black:s=540x960:r=30:d=2.4",
            "-vf",
            f"ass='{ass_esc}'",
            "-c:v",
            "libx264",
            "-preset",
            "ultrafast",
            str(vid_p),
        ],
        check=True,
        capture_output=True,
    )
    cap = cv2.VideoCapture(str(vid_p))
    cap.set(cv2.CAP_PROP_POS_FRAMES, int(round(1.7 * 30)))
    ok, fr = cap.read()
    cap.release()
    assert ok and fr is not None
    try:
        from rapidocr_onnxruntime import RapidOCR

        ocr = RapidOCR()
        res, _ = ocr(fr[int(960 * 0.68) :, :])
        txt = " ".join(r[1] for r in (res or []) if r and len(r) >= 2).lower()
        assert "grow" in txt or "helping" in txt, f"Expected clean first phrase at 1.7s, got {txt!r}"
        assert "forward" not in txt, f"Unexpected overlapping second phrase at 1.7s: {txt!r}"
    except ImportError:
        pass


def test_audit_caption_fragmentation_strict_default(tmp_path: Path) -> None:
    ass_p = tmp_path / "empty.ass"
    ass_p.write_text(
        "[Script Info]\nPlayResX: 540\nPlayResY: 960\n\n[Events]\n"
        "Format: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text\n"
        "Dialogue: 0,0:00:00.10,0:00:00.30,Default,,0,0,0,,hi\n"
        "Dialogue: 0,0:00:00.30,0:00:01.30,Default,,0,0,0,,hello world\n",
        encoding="utf-8",
    )
    bp = EditBlueprint(
        project_slug="strict",
        target_format="format_1_shorts",
        mentor_council=["hayden-hillier-smith"],
        lead_editor="hayden-hillier-smith",
        cuts=[EditCut(clip_id="raw_001", source_start=0.0, source_end=2.0)],
    )
    res = audit_caption_fragmentation(ass_p, bp)
    assert res["fragment_count"] == 1
    assert res["passed"] is False


def test_broll_video_quality_calls_vision_on_borderline(tmp_path: Path) -> None:
    cfg = load_config()
    if not cfg.ffmpeg_bin:
        return
    vid_p = tmp_path / "dark_code.mp4"
    # Dark blue frame (mean_luma ~ 14, p90 ~ 22 -> borderline/low)
    subprocess.run(
        [
            str(cfg.ffmpeg_bin),
            "-y",
            "-f",
            "lavfi",
            "-i",
            "color=c=0x0A1024:s=320x568:r=10:d=1.0",
            "-c:v",
            "libx264",
            "-preset",
            "ultrafast",
            str(vid_p),
        ],
        check=True,
        capture_output=True,
    )
    with patch("tools.video_editor.llm_router.call_role", return_value={"ok": True, "text": "YES", "provider": "mock"}) as m_call:
        # Ensure at least one frame triggers borderline/pass by patching check_broll_frame_quality
        with patch(
            "tools.video_editor.visual_qa.check_broll_frame_quality",
            return_value={"passed": True, "borderline": True, "reasons": [], "metrics": {"mean_luma": 14.0, "contrast_std": 13.0}},
        ):
            res = check_broll_visual_quality(vid_p, cfg, use_vision=True)
            assert res["passed"] is True
            assert res["vision"]["verdict"] == "YES"
            assert m_call.called
    # Verify numpy is used cleanly
    assert np.isfinite(res["metrics"]["mean_luma"])


def test_cover_band_renders_burned_text_unreadable(tmp_path: Path) -> None:
    cfg = load_config()
    if not cfg.ffmpeg_bin:
        return
    try:
        from rapidocr_onnxruntime import RapidOCR
    except ImportError:
        return

    from PIL import Image, ImageDraw, ImageFont
    import math as _math

    w, h = 540, 960
    # 1. Create synthetic raw frame with crisp burned-in text inside the lower band (y=75%..83%)
    raw_png = tmp_path / "raw_burned.png"
    img = Image.new("RGB", (w, h), (72, 66, 60))
    dr = ImageDraw.Draw(img)
    dr.text((70, int(h * 0.76)), "So I was working on a", fill=(255, 255, 255), font=ImageFont.load_default(size=32))
    img.save(raw_png)

    band_y = (int(round(h * 0.73)) // 2) * 2
    band_h = max(48, (int(round(h * 0.15)) // 2) * 2)
    fade_px = max(18, min(band_h // 3, int(round(50.0 * h / 1920.0))))
    ocr = RapidOCR()

    def _run_cover(blur_f: str, eq_f: str, max_a: float, out_name: str) -> list[str]:
        mask_png = tmp_path / f"mask_{out_name}.png"
        grad = Image.new("L", (4, band_h))
        gpx = grad.load()
        for gy in range(band_h):
            if gy < fade_px:
                a = int(round(max_a * (0.5 - 0.5 * _math.cos(_math.pi * (gy / float(fade_px))))))
            elif gy > (band_h - 1 - fade_px):
                dist_bot = (band_h - 1) - gy
                a = int(round(max_a * (0.5 - 0.5 * _math.cos(_math.pi * (dist_bot / float(fade_px))))))
            else:
                a = int(round(max_a))
            for gx in range(4):
                gpx[gx, gy] = max(0, min(255, a))
        grad.save(mask_png)
        out_png = tmp_path / out_name
        subprocess.run(
            [
                str(cfg.ffmpeg_bin),
                "-y",
                "-i",
                str(raw_png),
                "-i",
                str(mask_png),
                "-filter_complex",
                (
                    f"[0:v]split=2[m][r];"
                    f"[1:v]scale={w}:{band_h},format=gray[a];"
                    f"[r]crop={w}:{band_h}:0:{band_y},{blur_f},{eq_f},format=yuva420p[d];"
                    f"[d][a]alphamerge[g];"
                    f"[m][g]overlay=0:{band_y}"
                ),
                "-frames:v",
                "1",
                str(out_png),
            ],
            check=True,
            capture_output=True,
        )
        fr = cv2.imread(str(out_png))
        assert fr is not None
        band_crop = fr[band_y : band_y + band_h, :]
        band_up = cv2.resize(band_crop, (band_crop.shape[1] * 2, band_crop.shape[0] * 2), interpolation=cv2.INTER_CUBIC)
        res, _ = ocr(band_up)
        return [str(r[1]).strip() for r in (res or []) if r and len(r) >= 2 and str(r[1]).strip()]

    # Verify Stage 0e weak cover fails (text remains readable)
    found_0e = _run_cover("boxblur=26:4:cr=13:cp=4", "eq=brightness=-0.16:contrast=0.80", 195.0, "covered_0e.png")
    assert found_0e, "Expected Stage 0e cover settings to still leak readable burned-in text"

    # Verify Stage 0g cover (heavy blur + moderate darken + 50px feathered edges) leaves 0 readable words
    found_0g = _run_cover("boxblur=36:5:cr=18:cp=4", "eq=brightness=-0.22:contrast=0.45", 255.0, "covered_0g.png")
    assert not found_0g, f"Burned-in text still readable under Stage 0g cover band: {found_0g}"
