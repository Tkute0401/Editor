"""Tests for the 25-video mastery upgrades: style_bible, design.md, eased zooms, and 3-variation SFX rotation."""

from __future__ import annotations

import json
from pathlib import Path

from tools.video_editor.config import load_config
from tools.video_editor.planner import write_reference_targets
from tools.video_editor.schemas import ProjectManifest
from tools.video_editor.style_bible import build_brand_design_doc, build_style_bible


def test_brand_design_doc_and_style_bible_generation(tmp_path: Path) -> None:
    proj = tmp_path / "demo_proj"
    (proj / "03_blueprint").mkdir(parents=True, exist_ok=True)
    (proj / "01_input" / "brand_kit").mkdir(parents=True, exist_ok=True)
    (proj / "01_input" / "brand_kit" / "brand.json").write_text(
        json.dumps({"accent_primary": "#FF5500", "headline_font": "Montserrat, sans-serif"}),
        encoding="utf-8",
    )

    design_path, design_md = build_brand_design_doc(proj)
    assert design_path.is_file()
    assert "#FF5500" in design_md
    assert "Montserrat, sans-serif" in design_md
    assert "60-30-10 Color Palette" in design_md

    manifest = ProjectManifest(project_slug="demo_proj", target_format="format_1_shorts")
    targets = {
        "source": "analyzed:00_reference (3 clips)",
        "avg_shot_len_sec": 2.1,
        "max_visual_hold_sec": 3.5,
        "min_speaker_ratio": 0.40,
        "broll_pct_target": 0.45,
        "transition_mix": {"cut": 0.70, "punch_in": 0.30},
    }
    sb_json, sb_md, bible = build_style_bible(proj, manifest, targets)
    assert sb_json.is_file()
    assert sb_md.is_file()
    assert bible["vpm_mode"] == "snappy"
    assert bible["word_budget"]["words_per_scene"] == 15
    assert bible["silence_drop_rule"]["enabled"] is True
    assert len(bible["negative_rules"]) >= 3


def test_write_reference_targets_emits_design_and_style_bible(tmp_path: Path) -> None:
    cfg = load_config()
    proj = tmp_path / "yt_proj"
    (proj / "03_blueprint").mkdir(parents=True, exist_ok=True)
    manifest = ProjectManifest(project_slug="yt_proj", target_format="format_2_youtube")

    targets_path = write_reference_targets(proj, manifest, cfg=cfg)
    assert targets_path.is_file()
    assert (proj / "03_blueprint" / "design.md").is_file()
    assert (proj / "03_blueprint" / "style_bible.json").is_file()
    assert (proj / "03_blueprint" / "style_bible.md").is_file()

    sb = json.loads((proj / "03_blueprint" / "style_bible.json").read_text(encoding="utf-8"))
    assert sb["vpm_mode"] == "unhurried"
    assert sb["target_format"] == "format_2_youtube"


def test_render_ffmpeg_has_eased_zooms_and_sfx_variant_rotation() -> None:
    rf = Path(__file__).resolve().parent.parent / "render_ffmpeg.py"
    src = rf.read_text(encoding="utf-8")
    assert "pow(1-min(1,t/0.22),3)" in src
    assert "sfx_use_counts" in src
    assert "siblings[occ % len(siblings)]" in src


def test_extract_in_camera_editor_cues_and_cli_draft_720p() -> None:
    from tools.video_editor.cli import build_parser
    from tools.video_editor.planner import extract_in_camera_editor_cues
    from tools.video_editor.schemas import TranscriptSegment

    segs = [
        TranscriptSegment(id=0, clip_id="raw_001", start=1.0, end=3.0, text="Welcome back everyone."),
        TranscriptSegment(id=1, clip_id="raw_001", start=3.5, end=5.5, text="Editor, zoom in on me right here."),
        TranscriptSegment(id=2, clip_id="raw_001", start=6.0, end=8.0, text="Editor, freeze the frame and show stats."),
        TranscriptSegment(id=3, clip_id="raw_001", start=8.5, end=10.0, text="Editor, cut that retake."),
    ]
    cues = extract_in_camera_editor_cues(segs)
    assert len(cues) == 3
    assert [c["action"] for c in cues] == ["punch_in", "freeze_frame", "cut_retake"]

    parser = build_parser()
    ns = parser.parse_args(["render", "--project", "demo", "--draft-720p"])
    assert ns.draft_720p is True


def test_fcp7_xml_export_multicam_sync_screen_zoom_and_static_guard(tmp_path: Path) -> None:
    import xml.etree.ElementTree as ET

    import numpy as np
    from PIL import Image

    from tools.video_editor.fcp7_export import export_fcp7_xml
    from tools.video_editor.multicam_sync import compute_audio_offset_sec
    from tools.video_editor.schemas import EditBlueprint, EditCut, MediaItem, ProjectManifest
    from tools.video_editor.screen_zoom import build_screen_zoom_expr, generate_coordinate_grid
    from tools.video_editor.visual_qa import detect_static_motion_windows

    # 1. FCP7 XML export
    proj = tmp_path / "xml_proj"
    (proj / "04_output").mkdir(parents=True, exist_ok=True)
    manifest = ProjectManifest(
        project_slug="xml_proj",
        target_format="format_2_youtube",
        items=[
            MediaItem(
                clip_id="raw_001",
                category="raw",
                media_kind="video",
                orig_filename="cam1.mp4",
                relative_path="01_input/raw/raw_001.mp4",
                duration_sec=10.0,
            )
        ],
    )
    bp = EditBlueprint(
        project_slug="xml_proj",
        target_format="format_2_youtube",
        width=1920,
        height=1080,
        fps=30,
        mentor_council=["hayden-hillier-smith"],
        lead_editor="hayden-hillier-smith",
        cuts=[EditCut(clip_id="raw_001", source_start=0.0, source_end=4.5, is_topic_change=True)],
    )
    xml_path = export_fcp7_xml(bp, manifest, proj)
    assert xml_path.is_file()
    tree = ET.parse(xml_path)
    assert tree.getroot().tag == "xmeml"
    assert tree.find(".//marker/name").text == "Topic Shift #0"

    # 2. Acoustic multicam sync offset
    sr = 8000
    t = np.linspace(0, 4.0, sr * 4, endpoint=False)
    ref = np.zeros_like(t, dtype=np.float32)
    ref[sr : sr + 800] = np.sin(2 * np.pi * 440 * t[:800])  # burst at 1.0s
    tgt = np.zeros_like(t, dtype=np.float32)
    tgt[int(1.5 * sr) : int(1.5 * sr) + 800] = np.sin(2 * np.pi * 440 * t[:800])  # burst at 1.5s
    sync_res = compute_audio_offset_sec(ref, tgt, sample_rate=sr)
    assert sync_res["confidence_z"] > 2.0
    assert abs(abs(sync_res["offset_sec"]) - 0.5) <= 0.05

    # 3. 100px Coordinate grid & Screen Studio optical zoom
    img_in = tmp_path / "frame.png"
    img_out = tmp_path / "grid.png"
    Image.new("RGB", (640, 360), (20, 30, 40)).save(img_in)
    generate_coordinate_grid(img_in, img_out, step=100)
    assert img_out.is_file()
    z_expr = build_screen_zoom_expr(320, 180, zoom=1.8, width=1920, height=1080)
    assert "pow(1-min(1,t/0.350),3)" in z_expr
    assert "crop=1920:1080" in z_expr

    # 4. Static motion guard (>2.0s at 2fps = >=4 frames)
    diffs = [0.05, 0.04, 0.001, 0.001, 0.002, 0.001, 0.001, 0.05]
    static_win = detect_static_motion_windows(diffs, fps=2.0, threshold_sec=2.0)
    assert len(static_win) == 1
    assert static_win[0]["duration_sec"] == 2.5


def test_hybrid_broll_search_av_sync_drift_and_cli_flags() -> None:
    from types import SimpleNamespace

    from tools.video_editor.cli import build_parser
    from tools.video_editor.hybrid_search import bm25_rank, hybrid_rank_candidates, reciprocal_rank_fusion
    from tools.video_editor.planner import score_broll_candidates
    from tools.video_editor.schemas import EditCut, TranscriptSegment, WordTimestamp
    from tools.video_editor.visual_qa import audit_av_sync_drift

    # 1. BM25 + RRF unit check
    docs = [
        {"id": "clip_a", "text": "city skyline sunset aerial drone shot", "dense_score": 0.4},
        {"id": "clip_b", "text": "server rack database datacenter blinking lights", "dense_score": 0.92},
        {"id": "clip_c", "text": "coffee cup desk morning", "dense_score": 0.2},
    ]
    bm = bm25_rank("scaling database server", docs)
    assert bm[0][0] == "clip_b"

    rrf = reciprocal_rank_fusion([["clip_b", "clip_a"], ["clip_b", "clip_c"]], k=60)
    assert rrf[0][0] == "clip_b"

    hyb = hybrid_rank_candidates("scaling database server", docs)
    assert hyb[0]["id"] == "clip_b"

    # 2. score_broll_candidates with Hybrid RRF
    items = [
        SimpleNamespace(clip_id="broll_1", category="broll_stock", orig_filename="sunset_city.mp4", tags=["skyline"], width=1920, motion_score=0.7, clip_score=0.3),
        SimpleNamespace(clip_id="broll_2", category="broll_stock", orig_filename="datacenter_rack.mp4", tags=["server", "database"], width=1920, motion_score=0.8, clip_score=0.9),
    ]
    res = score_broll_candidates("How we scale our database servers fast", items)
    assert res["decision"] == "broll_2"
    assert res["top_score"] >= 0.5

    # 3. A/V sync drift audit
    segs = [
        TranscriptSegment(
            id=0,
            clip_id="raw_001",
            start=0.0,
            end=2.0,
            text="Hello world",
            words=[
                WordTimestamp(word="Hello", start=0.10, end=0.50),
                WordTimestamp(word="world", start=0.60, end=1.20),
            ],
        )
    ]
    clean_cuts = [EditCut(clip_id="raw_001", source_start=0.05, source_end=1.25)]
    assert audit_av_sync_drift(clean_cuts, segs, tolerance_ms=80.0)["passed"] is True

    bad_cuts = [EditCut(clip_id="raw_001", source_start=0.30, source_end=1.25)]
    drift_res = audit_av_sync_drift(bad_cuts, segs, tolerance_ms=80.0)
    assert drift_res["passed"] is False
    assert drift_res["drifts"][0]["word"] == "Hello"

    # 4. CLI flags
    parser = build_parser()
    ns_ren = parser.parse_args(["render", "--project", "demo", "--master-quality"])
    assert ns_ren.master_quality is True
    ns_pln = parser.parse_args(["plan", "--project", "demo", "--hook-variants", "3"])
    assert ns_pln.hook_variants == 3


def test_cli_grid_and_review_wires_sync_and_static_guards(tmp_path: Path) -> None:
    from PIL import Image

    from tools.video_editor.cli import build_parser, cmd_grid
    from tools.video_editor.review import run_scripted_qa

    # 1. CLI grid command end-to-end
    img_in = tmp_path / "screen.png"
    img_out = tmp_path / "screen_grid.jpg"
    Image.new("RGB", (400, 300), (15, 25, 35)).save(img_in)
    parser = build_parser()
    ns = parser.parse_args(["grid", "--image", str(img_in), "--out", str(img_out), "--step", "100"])
    assert cmd_grid(ns) == 0
    assert img_out.is_file()

    # 2. Verify review.py wires av_sync_drift and static_motion_guard
    rev_src = (Path(__file__).resolve().parent.parent / "review.py").read_text(encoding="utf-8")
    assert 'checks["av_sync_drift"]' in rev_src
    assert 'checks["static_motion_guard"]' in rev_src
    assert callable(run_scripted_qa)


def test_brand_from_url_and_caption_presets(tmp_path: Path) -> None:
    from tools.video_editor.brand_from_url import extract_brand_from_html
    from tools.video_editor.cli import build_parser

    html = """
    <html><head>
      <title>Acme Motion - AI Reels Studio</title>
      <meta name="description" content="Turn your website into high-retention reels." />
      <meta name="theme-color" content="#FF3366" />
      <style>body { font-family: 'Space Grotesk', sans-serif; color: #1E293B; background: #0F172A; }</style>
    </head><body><h1>Ship Reels in Minutes</h1></body></html>
    """
    brand = extract_brand_from_html(html, url="https://example.com")
    assert brand["brand_name"] == "Acme Motion"
    assert brand["accent_primary"] == "#FF3366"
    assert "Space Grotesk" in brand["headline_font"]
    assert "Ship Reels in Minutes" in brand["headings"]

    presets_path = Path(__file__).resolve().parent.parent / "caption_presets.json"
    presets = json.loads(presets_path.read_text(encoding="utf-8"))
    assert len(presets["caption_presets"]) == 13
    assert "glass_pill" in presets["caption_presets"]
    assert "yellow_didone" in presets["caption_presets"]

    parser = build_parser()
    ns = parser.parse_args(["brand-from-url", "--project", "demo", "--url", "https://example.com"])
    assert ns.url == "https://example.com"


def test_screen_zoom_wired_in_schema_and_render_and_caption_presets_loader() -> None:
    from tools.video_editor.captions import load_caption_presets
    from tools.video_editor.schemas import EditCut

    cut = EditCut(clip_id="raw_001", source_start=0.0, source_end=2.0, zoom_punch="screen_zoom", zoom_cx=400, zoom_cy=300)
    assert cut.zoom_punch == "screen_zoom"
    assert cut.zoom_cx == 400

    rf = (Path(__file__).resolve().parent.parent / "render_ffmpeg.py").read_text(encoding="utf-8")
    assert 'cut.zoom_punch == "screen_zoom"' in rf

    loaded = load_caption_presets()
    assert len(loaded.get("caption_presets", {})) == 13
    assert len(loaded.get("motion_templates", [])) == 12
