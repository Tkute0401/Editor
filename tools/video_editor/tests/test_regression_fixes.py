"""Regression Fix Pass tests covering Phases 1-5: occlusion, 9.8s ghosting, pip legibility, fullscreen <20% black & QA."""

from __future__ import annotations

import csv
import subprocess
from pathlib import Path
from unittest.mock import patch

import cv2
import numpy as np
import pytest

from tools.video_editor.broll_sourcing import validate_broll_render_gates
from tools.video_editor.captions import generate_ass_subtitles, time_remap
from tools.video_editor.config import load_config
from tools.video_editor.graphics_broll import (
    ALL_TEMPLATES,
    PIP_MIN_FINAL_TEXT_PX,
    TEMPLATE_METADATA,
    measure_black_area_pct,
    render_graphic_broll,
)
from tools.video_editor.planner import validate_creative_gates
from tools.video_editor.render_ffmpeg import NO_CROSSFADE_OVERLAY_PRESETS, _compute_cut_handles_and_overlaps, render_final_mp4
from tools.video_editor.review import (
    check_transition_ghosting,
    run_vision_reviewers,
    verify_caption_occlusion_5fps,
)
from tools.video_editor.schemas import (
    BrandKitConfig,
    BrollOverlay,
    EditBlueprint,
    EditCut,
    MediaItem,
    MotionOverlay,
    ProjectManifest,
    TranscriptSegment,
    WordTimestamp,
)


def _synth_face_track(dur: float = 10.0) -> dict:
    return {
        "available": True,
        "width": 1080,
        "height": 1920,
        "duration_sec": dur,
        "coverage_pct": 100.0,
        "samples": [
            {"t": round(i * 0.2, 1), "box": [390.0, 620.0, 280.0, 340.0], "score": 0.92, "status": "detected"}
            for i in range(int(dur / 0.2) + 1)
        ],
    }


def test_phase1_fixtures_a_split_panel_and_b_card_boundary_split(tmp_path: Path) -> None:
    # Reproduces (a) split_top_graphic caption clearance AND (b) phrase straddling FREE MASTERCLASS card start
    track = _synth_face_track(10.0)
    cuts = [
        EditCut(clip_id="raw_001", source_start=0.0, source_end=5.5),
        EditCut(clip_id="raw_001", source_start=5.5, source_end=9.0),
    ]
    brolls = [
        BrollOverlay(
            clip_id="stock_001",
            timeline_start=2.0,
            duration=2.4,
            placement="split_top_graphic",
            usage_mode="split_top_graphic",
            anchor_phrase="study",
        ),
    ]
    cards = [
        MotionOverlay(
            template="glow_statement",
            timeline_start=4.8,
            duration=2.0,
            headline="FREE MASTERCLASS",
            subtext="Live Chart Framework",
            accent_color="#84CC16",
            y_anchor="top",
            anchor_phrase="free",
        )
    ]
    manifest = ProjectManifest(
        project_slug="reg-p1",
        target_format="format_1_shorts",
        items=[
            MediaItem(clip_id="raw_001", category="raw", orig_filename="raw.mp4", relative_path="01_input/raw/raw.mp4", width=1080, height=1920, duration_sec=10.0, has_audio=True, has_speech=True, face_center_y=0.40),
            MediaItem(clip_id="stock_001", category="broll_stock", orig_filename="gfx_candles.mp4", relative_path="01_input/broll_stock/gfx_candles.mp4", width=1080, height=1920, duration_sec=3.0, source="generated"),
        ],
    )
    bp = EditBlueprint(
        project_slug="reg-p1",
        target_format="format_1_shorts",
        width=1080,
        height=1920,
        caption_style="phrase_box",
        cuts=cuts,
        brolls=brolls,
        motion_cards=cards,
        mentor_council=["qa"],
        lead_editor="qa",
    )

    words = [
        WordTimestamp(word="We", start=1.4, end=1.8),
        WordTimestamp(word="study", start=2.1, end=2.6),
        WordTimestamp(word="price", start=2.65, end=3.1),
        WordTimestamp(word="action", start=3.15, end=3.6),
        # Phrase straddles split end (4.4s) AND FREE MASTERCLASS card start (4.8s)!
        WordTimestamp(word="hamari", start=4.1, end=4.45),
        WordTimestamp(word="free", start=4.85, end=5.3),
        WordTimestamp(word="educational", start=5.35, end=5.9),
        WordTimestamp(word="masterclass", start=5.95, end=6.5),
    ]
    segs = [TranscriptSegment(id=0, clip_id="raw_001", start=1.3, end=6.6, text=" ".join(w.word for w in words), words=words)]
    rw = time_remap(segs, cuts, normalize_casing=True)

    ass_out = tmp_path / "captions.ass"
    lanes_csv = tmp_path / "CAPTION_LANES.csv"
    bk = BrandKitConfig(accent="#84CC16", caption_box_color="#14532D", text_light="#FFFFFF")
    generate_ass_subtitles(
        rw,
        ass_out,
        width=1080,
        height=1920,
        style_name="phrase_box",
        brand_kit=bk,
        blueprint=bp,
        manifest=manifest,
        face_tracks_by_clip={"raw_001": track},
        caption_lanes_csv=lanes_csv,
    )
    rows = list(csv.DictReader(lanes_csv.open(encoding="utf-8")))
    assert len(rows) >= 2
    for r in rows:
        # NEVER inside graphic panel (split_top_safe removed) and >=24px clear of BOTH face & graphic/card rects
        assert r["lane"] != "split_top_safe"
        assert float(r["min_clearance_px"]) >= 24.0, r
        assert float(r["min_content_clearance_px"]) >= 24.0, r
    split_rows = [r for r in rows if r["layout"] == "split_top_graphic"]
    assert split_rows
    assert all(r["lane"] in {"split_below_divider", "split_strip_above_divider", "split_below_face", "split_below_margin"} for r in split_rows)


def test_phase1_pixel_occlusion_5fps_detects_chart_overlap_and_passes_clean(tmp_path: Path) -> None:
    cfg = load_config()
    if not cfg.ffmpeg_bin:
        pytest.skip("FFmpeg unavailable")
    # Build synthetic 540x960 @ 5fps captionless video: dense grid/chart in top y=[0..440], smooth solid bottom y=[450..960]
    capless = tmp_path / "capless.mp4"
    withcap = tmp_path / "withcap.mp4"
    fourcc = cv2.VideoWriter_fourcc(*"mp4v")
    w_cl = cv2.VideoWriter(str(capless), fourcc, 5.0, (540, 960))
    w_wc = cv2.VideoWriter(str(withcap), fourcc, 5.0, (540, 960))
    base = np.full((960, 540, 3), (38, 46, 62), dtype=np.uint8)
    for gy in range(120, 360, 24):
        cv2.line(base, (40, gy), (500, gy), (65, 82, 108), 1)
    for x in range(40, 500, 22):
        cv2.rectangle(base, (x, 120), (x + 12, 360), (132, 204, 22), -1)
    cv2.putText(base, "PRICE STRUCTURE", (90, 160), cv2.FONT_HERSHEY_SIMPLEX, 0.9, (240, 244, 248), 2)
    for _ in range(12):  # 2.4s
        w_cl.write(base)
        w_wc.write(base)
    w_cl.release()
    w_wc.release()

    bp = EditBlueprint(
        project_slug="occ-test",
        target_format="format_1_shorts",
        cuts=[EditCut(clip_id="raw_001", source_start=0.0, source_end=2.4)],
        brolls=[BrollOverlay(clip_id="stock_001", timeline_start=0.0, duration=2.4, placement="split_top_graphic", usage_mode="split_top_graphic")],
        mentor_council=["qa"],
        lead_editor="qa",
    )

    # Case 1: Bad ASS placed at y=220 (over green chart bars) -> MUST FAIL (> 5% edges)
    ass_bad = tmp_path / "bad.ass"
    ass_bad.write_text(
        "[Script Info]\nPlayResX: 1080\nPlayResY: 1920\n\n[V4+ Styles]\n"
        "Format: Name, Fontname, Fontsize, PrimaryColour, SecondaryColour, OutlineColour, BackColour, Bold, Italic, Underline, StrikeOut, ScaleX, ScaleY, Spacing, Angle, BorderStyle, Outline, Shadow, Alignment, MarginL, MarginR, MarginV, Encoding\n"
        "Style: Default,Arial,54,&H00FFFFFF,&H00FFFFFF,&H002D5314,&H002D5314,-1,0,0,0,100,100,0,0,3,14,0,2,60,120,400,1\n\n"
        "[Events]\nFormat: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text\n"
        "Dialogue: 0,0:00:00.20,0:00:02.00,Default,,0,0,0,,{\\an8\\pos(510,250)}study chart bars\n",
        encoding="utf-8-sig",
    )
    bad_occ = verify_caption_occlusion_5fps(capless, withcap, ass_bad, bp, cfg, out_csv=tmp_path / "bad_occ.csv")
    assert bad_occ["passed"] is False
    assert bad_occ["failing_frames"] >= 5
    assert bad_occ["max_content_frac"] > 0.05

    # Case 2: Clean ASS placed cleanly below divider at y=910 over smooth slate -> MUST PASS
    ass_ok = tmp_path / "ok.ass"
    ass_ok.write_text(
        "[Script Info]\nPlayResX: 1080\nPlayResY: 1920\n\n[V4+ Styles]\n"
        "Format: Name, Fontname, Fontsize, PrimaryColour, SecondaryColour, OutlineColour, BackColour, Bold, Italic, Underline, StrikeOut, ScaleX, ScaleY, Spacing, Angle, BorderStyle, Outline, Shadow, Alignment, MarginL, MarginR, MarginV, Encoding\n"
        "Style: Default,Arial,54,&H00FFFFFF,&H00FFFFFF,&H002D5314,&H002D5314,-1,0,0,0,100,100,0,0,3,14,0,2,60,120,400,1\n\n"
        "[Events]\nFormat: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text\n"
        "Dialogue: 0,0:00:00.20,0:00:02.00,Default,,0,0,0,,{\\an8\\pos(510,910)}study chart bars\n",
        encoding="utf-8-sig",
    )
    ok_occ = verify_caption_occlusion_5fps(
        capless,
        withcap,
        ass_ok,
        bp,
        cfg,
        out_csv=tmp_path / "ok_occ.csv",
        contact_sheet_out=tmp_path / "sheet.jpg",
    )
    assert ok_occ["passed"] is True
    assert ok_occ["failing_frames"] == 0
    assert (tmp_path / "sheet.jpg").is_file()


def test_phase2_overlay_presets_have_zero_video_overlap_and_v3_98s_is_flagged() -> None:
    assert {"light_leak", "glow_burst", "flash_white"} <= NO_CROSSFADE_OVERLAY_PRESETS
    manifest = ProjectManifest(
        project_slug="p2-tr",
        target_format="format_1_shorts",
        items=[MediaItem(clip_id="raw_001", category="raw", orig_filename="raw.mp4", relative_path="01_input/raw/raw.mp4", duration_sec=20.0)],
    )
    bp = EditBlueprint(
        project_slug="p2-tr",
        target_format="format_1_shorts",
        cuts=[
            EditCut(clip_id="raw_001", source_start=0.0, source_end=2.5, transition_preset="cut"),
            EditCut(clip_id="raw_001", source_start=3.0, source_end=5.5, transition_preset="light_leak", is_topic_change=True),
            EditCut(clip_id="raw_001", source_start=6.0, source_end=8.5, transition_preset="flash_white", is_topic_change=True),
            EditCut(clip_id="raw_001", source_start=9.0, source_end=11.5, transition_preset="glow_burst", is_topic_change=True),
        ],
        mentor_council=["qa"],
        lead_editor="qa",
    )
    _, _, xf_overlaps, _ = _compute_cut_handles_and_overlaps(bp, manifest)
    assert all(ov == 0.0 for ov in xf_overlaps), f"Expected zero crossfade overlap under overlay presets, got {xf_overlaps}"

    # Verify upgraded ghost detector flags real 9.8s ghosting in v3 if v3 output is present on disk
    v3_mp4 = Path(".video_editor_storage/projects/trade-with-edge-v3/04_output/final_ready.mp4")
    v3_bp_p = Path(".video_editor_storage/projects/trade-with-edge-v3/03_blueprint/edit_blueprint.json")
    if v3_mp4.is_file() and v3_bp_p.is_file():
        v3_bp = EditBlueprint.model_validate_json(v3_bp_p.read_text(encoding="utf-8"))
        gres = check_transition_ghosting(v3_mp4, v3_bp, load_config())
        assert gres["flagged_count"] >= 1
        assert any(9.7 <= f["timestamp"] <= 9.9 for f in gres["flagged"])


def test_phase3_and_phase4_pip_legibility_and_fullscreen_fill(tmp_path: Path) -> None:
    # Every template declares min_text_px & pip_ok
    for tpl in ALL_TEMPLATES:
        assert tpl in TEMPLATE_METADATA
        assert "min_text_px" in TEMPLATE_METADATA[tpl]
        assert isinstance(TEMPLATE_METADATA[tpl]["pip_ok"], bool)

    cfg = load_config()
    if not cfg.ffmpeg_bin:
        pytest.skip("FFmpeg unavailable")
    pdir = tmp_path / "gfx-p34"
    (pdir / "01_input" / "broll_stock").mkdir(parents=True)
    (pdir / "02_index").mkdir(parents=True)
    manifest = ProjectManifest(project_slug="gfx-p34", target_format="format_1_shorts")

    # Non-pip_ok template rejected from pip_graphic
    with pytest.raises(ValueError, match="PIP_TEMPLATE_NOT_ALLOWED"):
        render_graphic_broll("candles_draw", pdir, cfg, layout="pip_graphic", seconds=2.0, manifest=manifest)

    # Simplified square pip_graphic flow_diagram renders cleanly with >= 58px text at final scale
    pip_res = render_graphic_broll("flow_diagram", pdir, cfg, layout="pip_graphic", seconds=2.0, manifest=manifest)
    assert pip_res["pip_ok"] is True
    assert pip_res["width"] == 1080 and pip_res["height"] == 1080
    assert pip_res["min_text_px_at_final"] >= PIP_MIN_FINAL_TEXT_PX

    # Fullscreen > 2.8s rejected
    with pytest.raises(ValueError, match="FULLSCREEN_GRAPHIC_TOO_LONG"):
        render_graphic_broll("order_flow_ladder", pdir, cfg, layout="fullscreen", seconds=3.1, manifest=manifest)

    # Fullscreen <= 2.8s fills safe panel with < 20% near-black (< 24 luma) area
    full_res = render_graphic_broll("order_flow_ladder", pdir, cfg, layout="fullscreen", seconds=2.5, manifest=manifest)
    assert full_res["black_area_pct"] < 20.0
    assert measure_black_area_pct(Path(full_res["out_mp4"]), dark_thresh=24) < 20.0

    # Gate blocks non-pip template placed in pip AND fullscreen duration > 2.8s
    bp_bad = EditBlueprint(
        project_slug="gfx-p34",
        target_format="format_1_shorts",
        cuts=[EditCut(clip_id="raw_001", source_start=0.0, source_end=5.0)],
        brolls=[BrollOverlay(clip_id=full_res["clip_id"], timeline_start=0.5, duration=3.2, placement="fullscreen", usage_mode="fullscreen")],
        mentor_council=["qa"],
        lead_editor="qa",
    )
    errs_br = validate_broll_render_gates(bp_bad, manifest)
    assert any("FULLSCREEN_GRAPHIC_TOO_LONG" in e for e in errs_br)
    errs_cg = validate_creative_gates(bp_bad, manifest, pdir)
    assert any("FULLSCREEN_GRAPHIC_OVER_2_8S" in e for e in errs_cg["errors"])


def test_phase5_all_vision_reviewers_max4_json_only_and_not_reviewed_fallback(tmp_path: Path) -> None:
    cfg = load_config()
    frames = []
    for i in range(10):
        fp = tmp_path / f"f_{i:02d}.jpg"
        fp.write_bytes(b"jpg")
        frames.append({"path": str(fp), "timestamp_sec": round(0.5 + i * 0.5, 2), "tag": f"cut_{i}"})
    cands = [
        {"provider": "gemini", "model": "gemini-2.5-flash"},
        {"provider": "gemini", "model": "gemini-2.5-flash-lite"},
        {"provider": "openrouter", "model": "qwen/qwen2.5-vl-32b-instruct:free"},
    ]
    seen_calls: list[dict] = []

    def _fake_json(role: str, **kwargs):
        seen_calls.append(kwargs)
        # Reviewer 1 gets JSON checks, Reviewer 2 gets bad prose twice -> NOT REVIEWED, Reviewer 3 gets clean q1/q2 JSON
        mo = kwargs.get("model_override")
        if mo[1] == "gemini-2.5-flash":
            return {"ok": True, "text": '{"checks":[{"phrase_id":1,"overlap":"no","timestamp":"0.50s"}]}'}
        if mo[1] == "gemini-2.5-flash-lite":
            return {"ok": True, "text": "Here is prose without valid json."}
        return {"ok": True, "text": '{"q1":"no","q2":"no","timestamp":"0.50s"}'}

    with patch("tools.video_editor.review.get_role_candidates", return_value=cands), patch(
        "tools.video_editor.review.call_role", side_effect=_fake_json
    ):
        res = run_vision_reviewers(frames, cfg, max_reviewers=3, allow_remote_vision=True)

    assert len(res) == 3
    assert all(len(c["image_paths"]) <= 4 for c in seen_calls)
    assert res[0]["status"] == "PASS"
    assert res[1]["status"] == "NOT REVIEWED"
    assert res[2]["status"] == "PASS"
