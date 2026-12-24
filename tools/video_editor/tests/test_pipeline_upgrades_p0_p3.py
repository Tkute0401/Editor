"""Black-box acceptance & regression tests for P0-P3 & R1-R3 upgrades across tools/video_editor."""

from __future__ import annotations

import inspect
import json
import re
import subprocess
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import cv2
import numpy as np
import pytest

from tools.video_editor import cli, drive_sync
from tools.video_editor.audio_analysis import analyze_project_audio_beats
from tools.video_editor.captions import RemappedWord, generate_ass_subtitles
from tools.video_editor.config import ALLOWED_DOWNLOAD_DOMAINS, TOOLS_DIR, EditorConfig, load_config
from tools.video_editor.effects_engine import (
    catalog_effect_names,
    load_effects_catalog,
    render_catalog_effect,
)
from tools.video_editor.generate_assets import _build_overlay_videos
from tools.video_editor.global_library import (
    audit_used_assets_for_risk,
    enforce_copyright_free,
    generate_license_registry,
    resolve_sfx_path,
)
from tools.video_editor.graphics_broll import (
    GENERAL_TEMPLATES,
    SUPPORTED_TEMPLATES,
    compute_safe_bounds,
    render_graphic_broll,
)
from tools.video_editor.ingest import ingest_drive_url
from tools.video_editor.media_analyzer import detect_non_silent_audio
from tools.video_editor.motion_analyzer import analyze_video_motion
from tools.video_editor.planner import scaffold_draft_blueprint
from tools.video_editor.ref_analysis import _match_catalog_effects
from tools.video_editor.render_ffmpeg import (
    _build_music_dropout_expr,
    _measure_loudnorm_pass1,
    render_final_mp4,
    render_remotion_cards,
)
from tools.video_editor.review import run_vision_reviewers, verify_caption_occlusion_5fps
from tools.video_editor.schemas import (
    BrollOverlay,
    CacheKey,
    EditBlueprint,
    EditCut,
    EffectChoice,
    MediaItem,
    MotionOverlay,
    MusicDropout,
    ProjectManifest,
    SfxTrigger,
    TranscriptSegment,
    WordTimestamp,
)
from tools.video_editor.stock_finder import (
    _search_wikimedia_gifs,
    _search_wikimedia_images,
    fetch_stock_broll,
    load_broll_sources,
)
from tools.video_editor.transcribe import _merge_chunked_segments, build_hinglish_prompt
from tools.video_editor.trend_research import generate_viral_trends_report
from tools.video_editor.universal_resources import build_effects_catalog_selection, resolve_catalog_effect
from tools.video_editor.visual_qa import build_dense_storyboard
from tools.video_editor.workflow_gates import select_catalog_effects_for_blueprint, validate_blueprint_effects


def _synth_av_clip(
    out_mp4: Path,
    cfg: EditorConfig,
    *,
    width: int = 320,
    height: int = 568,
    fps: int = 30,
    duration: float = 2.5,
    freq: int = 440,
    silent: bool = False,
) -> None:
    out_mp4.parent.mkdir(parents=True, exist_ok=True)
    cmd = [
        str(cfg.ffmpeg_bin),
        "-y",
        "-f",
        "lavfi",
        "-i",
        f"testsrc2=size={width}x{height}:rate={fps}:duration={duration}",
    ]
    if silent:
        cmd.extend(["-f", "lavfi", "-i", f"anullsrc=r=48000:cl=stereo:d={duration}"])
    else:
        cmd.extend(["-f", "lavfi", "-i", f"sine=frequency={freq}:duration={duration}"])
    cmd.extend(
        [
            "-c:v",
            "libx264",
            "-preset",
            "ultrafast",
            "-pix_fmt",
            "yuv420p",
            "-c:a",
            "aac",
            "-ar",
            "48000",
            "-ac",
            "2",
            "-shortest",
            str(out_mp4),
        ]
    )
    subprocess.run(cmd, check=True, capture_output=True)


def _probe_stream_info(mp4: Path, cfg: EditorConfig) -> dict:
    proc = subprocess.run(
        [str(cfg.ffprobe_bin), "-v", "quiet", "-print_format", "json", "-show_format", "-show_streams", str(mp4)],
        check=True,
        capture_output=True,
        text=True,
    )
    return json.loads(proc.stdout or "{}")


# ---------------------------------------------------------------------------
# P0.1 / P2.1: Format normalization, CLI support & Long-form/Podcast/Faceless
# ---------------------------------------------------------------------------


def test_p01_p21_format_normalization_cli_and_planner_support(tmp_path: Path) -> None:
    cfg = load_config()
    mf = ProjectManifest(
        project_slug="fmt-norm",
        target_format="format_2_longform",  # type: ignore[arg-type]
        items=[MediaItem(clip_id="raw_001", category="raw", orig_filename="a.mp4", relative_path="01_input/raw/a.mp4", duration_sec=6.0)],
    )
    assert mf.target_format == "format_2_youtube"

    ck = CacheKey.compute("hello", "format_2_longform", mf.items)  # type: ignore[arg-type]
    assert ck.target_format == "format_2_youtube"

    bp = EditBlueprint(
        project_slug="fmt-norm",
        target_format="format_2_longform",  # type: ignore[arg-type]
        cuts=[EditCut(clip_id="raw_001", source_start=0.0, source_end=2.0)],
        mentor_council=["qa"],
        lead_editor="qa",
    )
    assert bp.target_format == "format_2_youtube"

    assert cli._normalize_and_validate_format("format_2_longform") == "format_2_youtube"
    for fmt in ("format_1_shorts", "format_2_youtube", "format_3_podcast", "format_4_faceless"):
        assert cli._normalize_and_validate_format(fmt) == fmt

    with pytest.raises(ValueError, match="format_1_shorts, format_2_youtube, format_3_podcast, format_4_faceless"):
        cli._normalize_and_validate_format("format_99_invalid")

    parser = cli.build_parser()
    for fmt in ("format_1_shorts", "format_2_youtube", "format_3_podcast", "format_4_faceless"):
        ns = parser.parse_args(["plan", "--project", "demo", "--format", fmt])
        assert ns.format == fmt

    # Podcast dual-cam & Faceless scaffold cleanly at 1920x1080
    proj_dir = tmp_path / "pod_proj"
    (proj_dir / "01_input" / "raw").mkdir(parents=True, exist_ok=True)
    mf_pod = ProjectManifest(
        project_slug="pod_proj",
        target_format="format_3_podcast",
        items=[
            MediaItem(clip_id="raw_001", category="raw", orig_filename="cam1.mp4", relative_path="01_input/raw/cam1.mp4", duration_sec=10.0),
            MediaItem(clip_id="raw_002", category="raw", orig_filename="cam2.mp4", relative_path="01_input/raw/cam2.mp4", duration_sec=10.0),
        ],
    )
    words = [WordTimestamp(word=w, start=0.2 + i * 1.1, end=0.95 + i * 1.1) for i, w in enumerate(["Welcome", "back", "to", "our", "podcast", "system", "breakdown", "today"])]
    segs = [TranscriptSegment(id=0, clip_id="raw_001", start=0.1, end=6.5, text=" ".join(w.word for w in words), words=words)]
    bp_pod, _, _ = scaffold_draft_blueprint(proj_dir, mf_pod, segs, cfg)
    assert bp_pod.target_format == "format_3_podcast"
    assert (bp_pod.width, bp_pod.height) == (1920, 1080)
    assert bp_pod.caption_style == "selective_emphasis"
    assert any(b.placement == "podcast_dual_cam" for b in bp_pod.brolls)
    bp_pod.validate_against_manifest(mf_pod)


# ---------------------------------------------------------------------------
# P0.2: Catalog parity, Effect Prompts Library, Rendering, Speed Ramp, LUT & Timeline Wiring
# ---------------------------------------------------------------------------


def test_p02_catalog_schema_and_effect_prompts_library() -> None:
    cat = load_effects_catalog()
    effects = cat.get("effects", [])
    assert len(effects) == 45
    assert len(catalog_effect_names("A")) == 19
    assert len(catalog_effect_names("B")) == 17
    assert len(catalog_effect_names("C")) == 9

    req_keys = {"name", "tier", "status", "trigger_prompt", "implementation", "parameters", "anchor_type", "safe_zone", "cost_class", "tests"}
    add_keys = {"description", "prompt_template", "keywords", "duration_default_sec", "aspect_modes", "formats", "requires_facts"}
    names = set()
    for eff in effects:
        assert req_keys.issubset(eff.keys()), f"Missing required keys on {eff.get('name')}"
        assert add_keys.issubset(eff.keys()), f"Missing additive keys on {eff.get('name')}"
        assert isinstance(eff["keywords"], list) and len(eff["keywords"]) >= 2
        assert isinstance(eff["formats"], list) and len(eff["formats"]) >= 1
        assert isinstance(eff["aspect_modes"], list) and "portrait_9_16" in eff["aspect_modes"] and "landscape_16_9" in eff["aspect_modes"]
        names.add(eff["name"])

    assert {"crt_vhs_retro", "lut_cinema_grade", "recursive_zoom", "split_panel_quad", "three_options_abc"}.issubset(names)
    assert {"magazine_cover", "prompt_box", "liquid_glass_graph", "match_cut_editorial", "screen_push_digital", "over_the_shoulder_zoom", "editing_timeline_playhead", "grade_panel_hud", "glassmorphism_toast"}.issubset(names)
    assert {"cutout_checkerboard", "pov_carousel_spin", "depth_parallax_25d"}.issubset(names)

    req_facts_true = {e["name"] for e in effects if e.get("requires_facts") is True}
    assert req_facts_true == {"counter_card", "liquid_glass_graph", "over_the_shoulder_zoom"}

    # Check bundled LUTs + EFFECT_PROMPTS_LIBRARY.json/.md
    luts_dir = TOOLS_DIR / "assets_default" / "luts"
    assert (luts_dir / "cinema_warm.cube").is_file()
    assert (luts_dir / "cinema_cool.cube").is_file()

    cfg = load_config()
    ext_dir = cfg.global_library_root / "universal_resources" / "external_libraries"
    if not ext_dir.is_dir():
        return
    lib_json = ext_dir / "EFFECT_PROMPTS_LIBRARY.json"
    lib_md = ext_dir / "EFFECT_PROMPTS_LIBRARY.md"
    assert lib_json.is_file() and lib_md.is_file()
    payload = json.loads(lib_json.read_text(encoding="utf-8"))
    assert payload.get("total_effects") == 45
    lib_names = {str(e.get("name")) for e in payload.get("effects", [])}
    assert lib_names == names
    md_txt = lib_md.read_text(encoding="utf-8")
    for n in ("magazine_cover", "liquid_glass_graph", "lut_cinema_grade", "depth_parallax_25d"):
        assert n in md_txt


@pytest.mark.slow
def test_p02_effects_relative_timing_speed_ramp_16x9_audio_and_lut(tmp_path: Path) -> None:
    cfg = load_config()
    if not cfg.ffmpeg_bin or not cfg.ffprobe_bin:
        pytest.skip("FFmpeg/ffprobe unavailable")

    src_916 = tmp_path / "src_916.mp4"
    src_169 = tmp_path / "src_169.mp4"
    _synth_av_clip(src_916, cfg, width=270, height=480, fps=30, duration=2.5, freq=440)
    _synth_av_clip(src_169, cfg, width=640, height=360, fps=30, duration=2.5, freq=520)

    facts_p = tmp_path / "facts.json"
    facts_p.write_text(json.dumps([{"metric": "growth", "value": "+142%", "source": "Analytics Export"}]), encoding="utf-8")

    # 1. Short 0.45s subclip relative timing triggers without zero-effect skip
    short_bw = tmp_path / "bw_short.mp4"
    render_catalog_effect("bw_beat", src_916, short_bw, cfg, width=270, height=480, fps=30, duration_sec=0.45)
    assert short_bw.is_file()
    cap_in = cv2.VideoCapture(str(src_916))
    cap_out = cv2.VideoCapture(str(short_bw))
    cap_in.set(cv2.CAP_PROP_POS_FRAMES, 6)
    cap_out.set(cv2.CAP_PROP_POS_FRAMES, 6)
    _, f_in = cap_in.read()
    _, f_out = cap_out.read()
    cap_in.release()
    cap_out.release()
    assert f_in is not None and f_out is not None
    assert float(np.mean(np.abs(f_in.astype(np.float32) - f_out.astype(np.float32)))) > 2.0

    # Also test word_slam on 0.45s clip
    short_slam = tmp_path / "slam_short.mp4"
    render_catalog_effect("word_slam", src_916, short_slam, cfg, params={"word": "FAST"}, width=270, height=480, fps=30, duration_sec=0.45)
    assert short_slam.is_file()

    # 2. speed_ramp duration preservation + audio stream parity
    sr_out = tmp_path / "speed_ramp.mp4"
    render_catalog_effect("speed_ramp", src_916, sr_out, cfg, width=270, height=480, fps=30, duration_sec=1.5)
    info_sr = _probe_stream_info(sr_out, cfg)
    v_sr = [s for s in info_sr.get("streams", []) if s.get("codec_type") == "video"]
    a_sr = [s for s in info_sr.get("streams", []) if s.get("codec_type") == "audio"]
    assert len(v_sr) == 1 and len(a_sr) == 1
    assert abs(float(v_sr[0]["duration"]) - 1.5) <= 0.06

    # 3. 16:9 landscape coordinate scaling + audio preservation across Tier A & Tier B
    for ename in ("lut_cinema_grade", "three_options_abc", "magazine_cover", "liquid_glass_graph", "over_the_shoulder_zoom", "editing_timeline_playhead"):
        out_169 = tmp_path / f"{ename}_169.mp4"
        extra = {"label": "GROWTH", "value": "+142%"} if ename in {"liquid_glass_graph", "over_the_shoulder_zoom"} else {}
        render_catalog_effect(ename, src_169, out_169, cfg, params=extra, facts_json=facts_p, width=640, height=360, fps=30, duration_sec=1.2)
        info = _probe_stream_info(out_169, cfg)
        vs = [s for s in info.get("streams", []) if s.get("codec_type") == "video"]
        aus = [s for s in info.get("streams", []) if s.get("codec_type") == "audio"]
        assert vs and int(vs[0]["width"]) == 640 and int(vs[0]["height"]) == 360
        assert aus, f"Audio stream dropped on {ename}!"

    # 4. lut_cinema_grade graceful fallback when custom lut_path does not exist
    lut_fb = tmp_path / "lut_fallback.mp4"
    res_fb = render_catalog_effect(
        "lut_cinema_grade",
        src_169,
        lut_fb,
        cfg,
        params={"lut_path": str(tmp_path / "nonexistent.cube")},
        width=640,
        height=360,
        fps=30,
        duration_sec=1.0,
    )
    assert res_fb["ok"] is True and lut_fb.is_file()

    # 5. Tier C audio preservation
    tierc_out = tmp_path / "cutout_cb.mp4"
    render_catalog_effect("cutout_checkerboard", src_916, tierc_out, cfg, width=270, height=480, fps=10, duration_sec=0.8)
    info_c = _probe_stream_info(tierc_out, cfg)
    assert any(s.get("codec_type") == "audio" for s in info_c.get("streams", []))


@pytest.mark.slow
def test_p02_render_final_mp4_composites_blueprint_effects_before_captions(tmp_path: Path) -> None:
    cfg_real = load_config()
    if not cfg_real.ffmpeg_bin or not cfg_real.ffprobe_bin:
        pytest.skip("FFmpeg/ffprobe unavailable")

    def _run_proj(slug: str, effects: list[EffectChoice]) -> tuple[Path, dict]:
        cfg = replace(cfg_real, repo_root=tmp_path, storage_root=tmp_path / "storage", projects_root=tmp_path / "storage" / "projects")
        proj = cfg.projects_root / slug
        (proj / "01_input" / "raw").mkdir(parents=True, exist_ok=True)
        (proj / "01_input" / "brand_kit").mkdir(parents=True, exist_ok=True)
        (proj / "03_blueprint").mkdir(parents=True, exist_ok=True)
        raw_p = proj / "01_input" / "raw" / "raw_001.mp4"
        _synth_av_clip(raw_p, cfg, width=540, height=960, fps=30, duration=3.0, freq=330)
        mf = ProjectManifest(
            project_slug=slug,
            target_format="format_1_shorts",
            items=[
                MediaItem(
                    clip_id="raw_001",
                    category="raw",
                    orig_filename="raw_001.mp4",
                    relative_path="01_input/raw/raw_001.mp4",
                    width=540,
                    height=960,
                    fps=30.0,
                    duration_sec=3.0,
                    has_audio=True,
                    has_speech=True,
                )
            ],
        )
        words = [WordTimestamp(word=w, start=0.2 + i * 0.45, end=0.55 + i * 0.45) for i, w in enumerate(["Hello", "creator", "focus", "now", "watch"])]
        segs = [TranscriptSegment(id=0, clip_id="raw_001", start=0.1, end=2.6, text=" ".join(x.word for x in words), words=words)]
        bp = EditBlueprint(
            project_slug=slug,
            target_format="format_1_shorts",
            width=540,
            height=960,
            fps=30,
            cuts=[EditCut(clip_id="raw_001", source_start=0.0, source_end=2.8, zoom_punch="none", cam_grade="none")],
            effects=effects,
            music_track=None,
            unified_grade="none",
            film_grain_pct=0.0,
            mentor_council=["qa"],
            lead_editor="qa",
        )
        res = render_final_mp4(bp, mf, segs, proj, cfg, fast_preview=False)
        return proj, res

    proj_base, _ = _run_proj("no_fx", [])
    proj_fx, res_fx = _run_proj(
        "with_fx",
        [EffectChoice(effect_name="bw_beat", anchor_word="focus", timeline_at=1.0, duration=0.8)],
    )
    assert len(res_fx.get("effects_applied", [])) == 1
    assert res_fx["effects_applied"][0]["effect_name"] == "bw_beat"

    # Verify pixel delta in captionless_540_5fps.mp4 at effect.timeline_at (~1.4s -> frame ~7 at 5fps)
    capless_base = proj_base / "temp" / "captionless_540_5fps.mp4"
    capless_fx = proj_fx / "temp" / "captionless_540_5fps.mp4"
    assert capless_base.is_file() and capless_fx.is_file()

    c0 = cv2.VideoCapture(str(capless_base))
    c1 = cv2.VideoCapture(str(capless_fx))
    c0.set(cv2.CAP_PROP_POS_FRAMES, 7)
    c1.set(cv2.CAP_PROP_POS_FRAMES, 7)
    _, fr0 = c0.read()
    _, fr1 = c1.read()
    c0.release()
    c1.release()
    assert fr0 is not None and fr1 is not None
    # Monochrome bw_beat creates strong chroma/luminance delta vs colorful testsrc2
    delta = float(np.mean(np.abs(fr0.astype(np.float32) - fr1.astype(np.float32))))
    assert delta > 3.0


def test_p02_select_and_validate_catalog_effects_facts_and_longform_cap(tmp_path: Path) -> None:
    proj = tmp_path / "fx_sel"
    (proj / "03_blueprint").mkdir(parents=True, exist_ok=True)
    remapped = [
        RemappedWord(word=w, out_start=0.5 + i * 2.0, out_end=1.0 + i * 2.0)
        for i, w in enumerate(["revenue", "growth", "views", "percent", "subscribers", "users"])
    ]
    bp_short = EditBlueprint(
        project_slug="fx_sel",
        target_format="format_1_shorts",
        cuts=[EditCut(clip_id="raw_001", source_start=0.0, source_end=20.0)],
        mentor_council=["qa"],
        lead_editor="qa",
    )

    # Without facts.json -> requires_facts effects MUST be skipped
    chosen_no_facts, _ = select_catalog_effects_for_blueprint(bp_short, remapped, proj)
    assert not any(e.effect_name in {"counter_card", "liquid_glass_graph", "over_the_shoulder_zoom"} for e in chosen_no_facts)

    # With facts.json -> requires_facts effects become eligible
    (proj / "01_input").mkdir(parents=True, exist_ok=True)
    (proj / "01_input" / "facts.json").write_text(
        json.dumps([{"metric": "views", "value": "1.2M", "source": "Studio"}]),
        encoding="utf-8",
    )
    chosen_with_facts, _ = select_catalog_effects_for_blueprint(bp_short, remapped, proj)
    assert any(e.effect_name in {"counter_card", "liquid_glass_graph", "over_the_shoulder_zoom"} for e in chosen_with_facts)

    # Cap scaling: format_1_shorts max 8, 10-min format_2_youtube allows 20
    ten_effects = [
        EffectChoice(effect_name=nm, anchor_word="revenue", timeline_at=i * 2.0, duration=1.0)
        for i, nm in enumerate(["moody_grade", "cinema_bars_grain", "rgb_glitch", "bw_beat", "punch_zoom", "whip_pan_blur", "light_leak", "spotlight", "crt_vhs_retro", "lut_cinema_grade"])
    ]
    bp_short_10 = bp_short.model_copy(update={"effects": ten_effects})
    assert any("EFFECT_RESTRAINT_MAX_8" in e for e in validate_blueprint_effects(bp_short_10, remapped))

    bp_yt_10 = EditBlueprint(
        project_slug="fx_yt",
        target_format="format_2_youtube",
        cuts=[EditCut(clip_id="raw_001", source_start=0.0, source_end=600.0)],
        effects=ten_effects,
        mentor_council=["qa"],
        lead_editor="qa",
    )
    assert validate_blueprint_effects(bp_yt_10, remapped) == []


# ---------------------------------------------------------------------------
# P0.3: De-leaking & STT Chunk Boundary Alignment
# ---------------------------------------------------------------------------


def test_p03_deleak_and_stt_chunk_alignment(tmp_path: Path) -> None:
    for fname in ("ig_style.py", "planner.py", "ref_analysis.py", "transcribe.py"):
        src = (TOOLS_DIR / fname).read_text(encoding="utf-8").lower()
        assert "codehub-reel-v5" not in src
        assert "claudedid" not in src
        assert "112k" not in src
        assert "literally every" not in src

    neutral_prompt = build_hinglish_prompt(tmp_path)
    assert "order flow" not in neutral_prompt.lower()
    assert "liquidity" not in neutral_prompt.lower()

    trading_prompt = build_hinglish_prompt(tmp_path, domain="trading")
    assert "order flow" in trading_prompt.lower()

    # Dynamic OCR matching driven by catalog.json
    ocr_rows = [
        {"t_sec": 1.2, "rel_path": "f_01.jpg", "text": "Liquid Glass Graph Views Growth", "boxes": []},
        {"t_sec": 2.4, "rel_path": "f_02.jpg", "text": "Magazine Cover Editorial", "boxes": []},
    ]
    matched = _match_catalog_effects("", ocr_rows, frames_dir=None)
    matched_names = {m["name"] for m in matched}
    assert "liquid_glass_graph" in matched_names
    assert "magazine_cover" in matched_names

    # Chunked STT overlap alignment preserves boundary words without duplicating overlapping words
    c1_words = [
        WordTimestamp(word="Welcome", start=0.1, end=0.5),
        WordTimestamp(word="to", start=0.6, end=0.8),
        WordTimestamp(word="our", start=0.9, end=1.1),
        WordTimestamp(word="new", start=1.2, end=1.5),
        WordTimestamp(word="workflow", start=1.6, end=2.0),
    ]
    c2_words = [
        WordTimestamp(word="our", start=0.92, end=1.12),
        WordTimestamp(word="new", start=1.22, end=1.51),
        WordTimestamp(word="workflow", start=1.62, end=2.02),
        WordTimestamp(word="for", start=2.10, end=2.30),
        WordTimestamp(word="creators", start=2.35, end=2.80),
    ]
    seg1 = TranscriptSegment(id=1, clip_id="c1", start=0.1, end=2.0, text="Welcome to our new workflow", words=c1_words)
    seg2 = TranscriptSegment(id=1, clip_id="c1", start=0.92, end=2.80, text="our new workflow for creators", words=c2_words)
    merged = _merge_chunked_segments([(0.0, [seg1]), (0.85, [seg2])])
    all_words = [w.word.lower() for s in merged for w in s.words]
    assert all_words == ["welcome", "to", "our", "new", "workflow", "for", "creators"]


# ---------------------------------------------------------------------------
# P1.1 / R2: Domains, broll_sources, Format-Aware Licensing Gate, Drive Sync
# ---------------------------------------------------------------------------


def test_p11_domains_broll_sources_and_format_licensing_gate(tmp_path: Path) -> None:
    for dom in (
        "overlayshelf.com",
        "freecreativestuff.com",
        "freepd.com",
        "kenney.nl",
        "incompetech.com",
        "opengameart.org",
        "freestockfootagearchive.com",
        "ineedfx.com",
        "mixkit.co",
        "tenor.googleapis.com",
        "sound-effects.bbcrewind.co.uk",
        "myinstants.com",
        "cinepacks.store",
        "productioncrate.com",
        "raw.githubusercontent.com",
        "github.com",
        "dig.ccmixter.org",
        "freemusicarchive.org",
        "api.openverse.org",
        "images-api.nasa.gov",
        "archive.org",
        "commons.wikimedia.org",
    ):
        assert dom in ALLOWED_DOWNLOAD_DOMAINS, f"{dom} missing from ALLOWED_DOWNLOAD_DOMAINS"

    cfg_off = load_config()
    assert load_broll_sources(cfg_off)["clip_cafe"]["enabled"] is True
    cfg = replace(cfg_off, enforce_license_gate=True)
    reg = load_broll_sources(cfg)
    for sid in ("freesound", "tenor", "mixkit", "overlayshelf", "freepd", "kenney", "incompetech", "freecreativestuff", "bbc_sound_effects", "myinstants", "cinepacks", "productioncrate"):
        assert sid in reg, f"{sid} missing from broll_sources.json"
    assert reg["clip_cafe"]["mode"] == "reference_only" and reg["clip_cafe"]["enabled"] is False

    # Flag off: permits all sources; Flag ON: format-aware licensing policy
    assert enforce_copyright_free("format_2_youtube", "UNKNOWN", cfg=cfg_off)[0] is True
    assert enforce_copyright_free("format_1_shorts", "giphy", cfg=cfg)[0] is True
    assert enforce_copyright_free("format_1_shorts", "bbc_remarc", cfg=cfg)[0] is True
    assert enforce_copyright_free("format_1_shorts", "clip_cafe", cfg=cfg)[0] is False

    for lf in ("format_2_youtube", "format_3_podcast", "format_4_faceless"):
        assert enforce_copyright_free(lf, "giphy", cfg=cfg)[0] is False
        assert enforce_copyright_free(lf, "tenor", cfg=cfg)[0] is False
        assert enforce_copyright_free(lf, "imgflip", cfg=cfg)[0] is False
        assert enforce_copyright_free(lf, "myinstants", cfg=cfg)[0] is False
        assert enforce_copyright_free(lf, "bbc_remarc", cfg=cfg)[0] is False
        assert enforce_copyright_free(lf, "UNKNOWN", cfg=cfg)[0] is False
        assert enforce_copyright_free(lf, "CC-BY-NC", cfg=cfg)[0] is False
        assert enforce_copyright_free(lf, "CC0", cleared=True, cfg=cfg)[0] is True

    # global_library + universal_resources format gate (tested under cfg with enforce_license_gate=True)
    cfg_t = replace(cfg, repo_root=tmp_path, storage_root=tmp_path / "storage", projects_root=tmp_path / "storage" / "projects")
    proj = cfg_t.projects_root / "lic-gate"
    (proj / "01_input").mkdir(parents=True, exist_ok=True)
    lib_sfx = cfg_t.global_library_root / "sfx"
    lib_sfx.mkdir(parents=True, exist_ok=True)
    meme_wav = lib_sfx / "myinstants_boom.wav"
    meme_wav.write_bytes(b"RIFF0000WAVEfmt ")
    cc0_wav = lib_sfx / "kenney_click.wav"
    cc0_wav.write_bytes(b"RIFF0000WAVEfmt ")
    generate_license_registry(cfg_t)
    # Mark kenney_click cleared CC0
    from tools.video_editor.global_library import clear_global_library_asset

    clear_global_library_asset("sfx/kenney_click.wav", license_kind="cc0", source_url="https://kenney.nl/assets", proof_file="kenney_cc0.txt", cfg=cfg_t)

    assert resolve_sfx_path("myinstants_boom", proj, replace(cfg_t, enforce_license_gate=False), target_format="format_2_youtube") == meme_wav
    assert resolve_sfx_path("myinstants_boom", proj, cfg_t, target_format="format_1_shorts") == meme_wav
    assert resolve_sfx_path("myinstants_boom", proj, cfg_t, target_format="format_2_youtube") is None
    assert resolve_sfx_path("kenney_click", proj, cfg_t, target_format="format_3_podcast") == cc0_wav

    # universal_resources resolve_catalog_effect format gate
    ur_cat = cfg_t.global_library_root / "effects_catalog.json"
    ur_ov = cfg_t.global_library_root / "universal_resources" / "giphy_flash.mp4"
    ur_ov.parent.mkdir(parents=True, exist_ok=True)
    ur_ov.write_bytes(b"0" * 128)
    ur_cat.write_text(
        json.dumps(
            {
                "transition_overlays": [
                    {
                        "id": "giphy_flash",
                        "name": "giphy_flash.mp4",
                        "rel_path": "universal_resources/giphy_flash.mp4",
                        "abs_path": str(ur_ov),
                        "source": "giphy",
                        "license": "editorial_meme",
                        "cleared": True,
                    }
                ],
                "sfx": [],
                "music": [],
            }
        ),
        encoding="utf-8",
    )
    assert resolve_catalog_effect("giphy_flash", "transition_overlay", cfg_t, target_format="format_1_shorts") == ur_ov
    assert resolve_catalog_effect("giphy_flash", "transition_overlay", cfg_t, target_format="format_2_youtube") is None

    # audit_used_assets_for_risk blocks meme B-roll in longform
    mf_risk = ProjectManifest(
        project_slug="lic-gate",
        target_format="format_2_youtube",
        items=[
            MediaItem(
                clip_id="raw_001",
                category="raw",
                orig_filename="r.mp4",
                relative_path="01_input/raw/r.mp4",
                duration_sec=5.0,
            ),
            MediaItem(
                clip_id="broll_stock_001",
                category="broll_stock",
                orig_filename="meme.mp4",
                relative_path="01_input/broll_stock/meme.mp4",
                source="giphy",
                source_id="giphy",
                license="editorial_meme",
                license_tier="editorial_meme",
            ),
        ],
    )
    bp_risk = EditBlueprint(
        project_slug="lic-gate",
        target_format="format_2_youtube",
        cuts=[EditCut(clip_id="raw_001", source_start=0.0, source_end=4.0)],
        brolls=[{"clip_id": "broll_stock_001", "timeline_start": 1.0, "duration": 1.5}],  # type: ignore[list-item]
        music_track=None,
        mentor_council=["qa"],
        lead_editor="qa",
    )
    assert audit_used_assets_for_risk(bp_risk, mf_risk, proj, replace(cfg_t, enforce_license_gate=False), target_format="format_2_youtube")["blocked"] is False
    risk_out = audit_used_assets_for_risk(bp_risk, mf_risk, proj, cfg_t, target_format="format_2_youtube")
    assert risk_out["blocked"] is True

    # fetch_stock_broll rejects shortform-only providers when target_format=format_2_youtube
    cfg_keys = replace(cfg_t, giphy_api_key="g_key", tenor_api_key="t_key", pexels_api_key="")
    with patch("tools.video_editor.stock_finder._search_giphy_gifs", side_effect=AssertionError("GIPHY must not be called for YouTube")):
        with patch("tools.video_editor.stock_finder._search_tenor_gifs", side_effect=AssertionError("Tenor must not be called for YouTube")):
            _, f_notes = fetch_stock_broll(
                ["office"],
                "landscape",
                proj,
                mf_risk,
                cfg_keys,
                include_wikimedia=False,
                include_openverse=False,
                include_internet_archive=False,
                include_nasa=False,
                include_unsplash=False,
                media_kinds=("gif",),
                target_format="format_2_youtube",
            )
            assert f_notes

    # universal_resources build_effects_catalog_selection indexes both 9:16 and 16:9 overlays
    sel = build_effects_catalog_selection(
        [
            {
                "name": "vert.mp4",
                "rel_path": "a/vert.mp4",
                "abs_path": str(tmp_path / "vert.mp4"),
                "role": "transition_overlay",
                "excluded": False,
                "width": 1080,
                "height": 1920,
                "sha256": "aaa",
                "duration_sec": 2.0,
                "quality_score": 0.9,
            },
            {
                "name": "land.mp4",
                "rel_path": "b/land.mp4",
                "abs_path": str(tmp_path / "land.mp4"),
                "role": "transition_overlay",
                "excluded": False,
                "width": 1920,
                "height": 1080,
                "sha256": "bbb",
                "duration_sec": 2.0,
                "quality_score": 0.9,
            },
        ]
    )
    assert sel["aspect_counts"] == {"9:16": 1, "16:9": 1}
    assert {e["aspect"] for e in sel["transition_overlays"]} == {"9:16", "16:9"}


@pytest.mark.requires_local_state
def test_r2_drive_sources_complete_and_drive_sync_workflow(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    cfg = load_config()
    ds_path = cfg.global_library_root / "drive_sources.json"
    if not ds_path.is_file():
        pytest.skip("Requires local .video_editor_storage/global_library/drive_sources.json (not present on clean clone).")
    ds = json.loads(ds_path.read_text(encoding="utf-8"))
    assert ds.get("library_root") == ".video_editor_storage/global_library"

    # All 34 unique Drive IDs (1 primary folder + 33 user links) present
    expected_ids = {
        "1hRPVbFSnMZCZP-z-0xTSnV-TYITWkL16",
        "1x_qzX0QBz9DXPjWiGjPaV07Hm5gcHjR1",
        "1zc6DRqShY0wI7sfarY2z53vxi63nOh0X",
        "1gfd3E8m8gj-z8e8SCLdVtXfY2PYoKHQZ",
        "1l6L2ZPrLSCHZixhBa1UVl8cjZ0fDLFYB",
        "1Su04Ggz9z98bfMPzQAam_CDuHGDQni-p",
        "18k6NjxUcCZUEePKunxNmSeOQSuHFagsd",
        "1AgxFj7Jo1RFjO62l2lDnGF0JBHJ5TA50",
        "1QFWyXZrqAaY2THtEF77vlui-YrNBNDHM",
        "1PkMeeZm5DVpDli7vzbsdA5jkk5FciOPS",
        "1ReeQlRZvqjZCBDTiGfxcnOkPwCIEL2R6",
        "16wf1DxjnCDtG5K9SYUyQ6ps-_ETJU2wi",
        "11kJWuhCKFq9znusIWzX3vRW2p4YZekaq",
        "1A5MtudUPS1Ck6CtZ1vR5z1lT0Eg31Dis",
        "1Qzl2WbeAr-XcM0uZbVC3uDjaiDxIVg6I",
        "1sQ02RIvR2f2Cc9WRVEmoSFhgwWMY2hEI",
        "1lNQD4OCJ26ULOhoq5djdO63jdYjZfaKt",
        "17YkWyUqI65JL7GeHbSvG_aqt6hkei4uV",
        "1IvRD2xUmED0-x6YMhdj8_7AzjdaQZUdI",
        "1kCSRTdtC-50qfWWF0locSZOGYmdI7y2v",
        "1YJvgIzuj2dTld7a2tsj2njLnIq99sJCE",
        "14RwwJbyTloJLd1GxKW33uzrPKgVzCwq8",
        "1H2p9TxzxFqSIpCvMLc-4HEMv5C-ftkLS",
        "1kmn5LldOyEoTmAQ-vGqVapk-5yvNepA6",
        "1WzogVnT7rBiKPWTrA3gdSutQJWtvE-7F",
        "1ZOtGYGv-L2-r3HInIMBmxZTNFKezOca1",
        "1Cng7wYyEQyzWthNNEUc17ufD6tc_pXCW",
        "1zFlWZRq6VznsGCK-0P9Lvq0BgVrXiYp6",
        "12uXOBLV2T__JpH_n7wyD7yne0-fGMf1I",
        "1C9WmRg690EmvqUhEacV7pg45T4weSpnO",
        "10yYlRHc0Pvz6Hm3D_HKw9nevuhfWYgoF",
        "1gff66FvqxRR9aqQ6mVNxcj8bCeVIMPpI",
        "1Yum_Y4kUZ3yIlIhmrECJRO2-xvIUTyaQ",
        "1CdBSupa4DkhuK7t39qJ90U418mWSQAly",
    }
    found_ids = set()
    for f in ds.get("files", []):
        if f.get("drive_id"):
            found_ids.add(str(f["drive_id"]))
        elif f.get("url"):
            m_id = re.search(r"[?&]id=([A-Za-z0-9_-]+)|/d/([A-Za-z0-9_-]+)", str(f["url"]))
            if m_id:
                found_ids.add(m_id.group(1) or m_id.group(2))
    for fl in ds.get("folders", []):
        if fl.get("folder_id"):
            found_ids.add(str(fl["folder_id"]))
        elif fl.get("url"):
            m_fl = re.search(r"/folders/([A-Za-z0-9_-]+)", str(fl["url"]))
            if m_fl:
                found_ids.add(m_fl.group(1))
    assert expected_ids.issubset(found_ids)

    # Test drive_sync in isolated temp global_library
    lib_t = tmp_path / "global_library"
    ext_t = lib_t / "universal_resources" / "external_libraries"
    ext_t.mkdir(parents=True, exist_ok=True)
    (lib_t / "drive_sources.json").write_text(json.dumps({"files": [], "folders": []}), encoding="utf-8")
    (ext_t / "EFFECT_PROMPTS_LIBRARY.json").write_text(json.dumps({"total_effects": 45}), encoding="utf-8")
    (ext_t / "DISCOVERED_ASSET_LIBRARIES.json").write_text(json.dumps({"sources": 38}), encoding="utf-8")

    manifest = drive_sync.collect_universal_resources_upload_manifest(lib_t)
    assert len(manifest) == 3

    cfg_no_tok = replace(
        cfg,
        storage_root=tmp_path,
        google_drive_access_token="",
        google_drive_credentials_path="",
    )
    monkeypatch.delenv("GOOGLE_DRIVE_ACCESS_TOKEN", raising=False)
    monkeypatch.delenv("GOOGLE_DRIVE_CREDENTIALS_PATH", raising=False)
    res_unauth = drive_sync.sync_universal_resources(cfg_no_tok, dry_run=True)
    assert res_unauth["status"] == "BLOCKED_NEEDS_OAUTH"
    assert res_unauth["manifest_count"] == 3

    # Mocked Drive API: primary read-only -> automatic fallback + sha256 dedupe + upload + record_uploaded_artifacts + verify
    eff_sha = next(m["sha256"] for m in manifest if m["name"] == "EFFECT_PROMPTS_LIBRARY.json")

    class _MockResp:
        def __init__(self, status_code: int, payload: dict):
            self.status_code = status_code
            self._payload = payload
            self.text = json.dumps(payload)

        def json(self):
            return self._payload

        def raise_for_status(self):
            if self.status_code >= 400:
                raise RuntimeError(f"HTTP {self.status_code}")

    class _MockClient:
        def __init__(self, *args, **kwargs):
            pass

        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

        def get(self, url, params=None, headers=None):
            if url.endswith(drive_sync.DEFAULT_UPSTREAM_PACK_ID):
                return _MockResp(200, {"id": drive_sync.DEFAULT_UPSTREAM_PACK_ID, "capabilities": {"canAddChildren": False}})
            if url.endswith(drive_sync.DEFAULT_SYNC_FOLDER_ID):
                return _MockResp(200, {"id": drive_sync.DEFAULT_SYNC_FOLDER_ID, "capabilities": {"canAddChildren": True}})
            return _MockResp(
                200,
                {
                    "files": [
                        {
                            "id": "drv_dedup_1",
                            "name": "EFFECT_PROMPTS_LIBRARY.json",
                            "appProperties": {"sha256": eff_sha},
                        }
                    ]
                },
            )

        def post(self, url, params=None, headers=None, content=None):
            return _MockResp(200, {"id": "drv_new_upload"})

        def patch(self, url, params=None, headers=None, content=None):
            return _MockResp(200, {"id": "drv_patched"})

    cfg_tok = replace(cfg_no_tok, google_drive_access_token="fake-oauth-token")
    with patch("tools.video_editor.drive_sync.httpx.Client", _MockClient):
        dry_res = drive_sync.sync_universal_resources(cfg_tok, dry_run=True)
        assert dry_res["status"] == "DRY_RUN"
        assert dry_res["read_only_target"] is True
        assert dry_res["fallback_used"] is True
        assert "universal_resources/external_libraries/EFFECT_PROMPTS_LIBRARY.json" in dry_res["would_skip_dedup"]

        sync_res = drive_sync.sync_universal_resources(cfg_tok, dry_run=False)
        assert sync_res["ok"] is True
        assert sync_res["status"] == "SYNCED_WITH_FALLBACK"
        assert len(sync_res["skipped_dedup"]) == 1
        assert len(sync_res["uploaded"]) == 2

    ver = drive_sync.verify_drive_sync(lib_t / "drive_sources.json", global_lib_dir=lib_t)
    assert ver["ok"] is True and ver["status"] == "VERIFIED"

    # CLI drive-sync --verify & --dry-run
    with patch("tools.video_editor.cli.load_config", return_value=cfg_tok):
        rc_ver = cli.main(["drive-sync", "--verify"])
        assert rc_ver == 0
        with patch("tools.video_editor.drive_sync.httpx.Client", _MockClient):
            rc_dry = cli.main(["drive-sync", "--dry-run"])
        assert rc_dry == 0


# ---------------------------------------------------------------------------
# P1.2: Live & Cached Trend Research + HOOK_BANK schema
# ---------------------------------------------------------------------------


def test_p12_trend_research_offline_and_mocked_live_cache(tmp_path: Path) -> None:
    cfg = load_config()
    out_off = tmp_path / "res_off"
    tr_off = generate_viral_trends_report(
        tmp_path / "empty_refs",
        out_off,
        cfg,
        niche="saas editing",
        target_format="format_3_podcast",
        local_only=True,
    )
    assert tr_off["target_format"] == "format_3_podcast"
    assert tr_off["live_research_status"] == "skipped_local_only"
    hb = json.loads(Path(tr_off["hook_bank_json"]).read_text(encoding="utf-8"))
    for key in ("1s_hook", "tts_hook", "but_therefore_arcs", "music_dropout_cues", "format_guidance"):
        assert key in hb and hb[key]
    assert hb["format_guidance"]["licensing_policy"] == "strictly_copyright_free"
    assert hb["format_guidance"]["target_lufs"] == -16.0

    # Mocked live HTTP + cache hit on second run
    out_live = tmp_path / "res_live"
    calls = {"n": 0}

    class _FakeResp:
        def __init__(self, url: str):
            self.status_code = 200
            self._url = url

        def json(self):
            if "reddit.com" in self._url:
                return {"data": {"children": [{"data": {"title": "2-4s retention reset pacing", "permalink": "/r/VideoEditing/1"}}]}}
            return {"hits": [{"title": "Docuseries editing workflow", "url": "https://example.com/hn1"}]}

    class _FakeHttp:
        def __init__(self, *args, **kwargs):
            pass

        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

        def get(self, url, params=None):
            calls["n"] += 1
            return _FakeResp(url)

    with patch("tools.video_editor.trend_research.httpx.Client", _FakeHttp):
        with patch("tools.video_editor.trend_research.call_role", return_value={"ok": False}):
            tr_live1 = generate_viral_trends_report(tmp_path / "empty_refs", out_live, cfg, niche="creator", target_format="format_2_youtube", local_only=False)
            assert tr_live1["live_research_status"] == "live_http"
            assert tr_live1["live_trends_count"] >= 1
            calls_after_first = calls["n"]

            tr_live2 = generate_viral_trends_report(tmp_path / "empty_refs", out_live, cfg, niche="creator", target_format="format_2_youtube", local_only=False)
            assert tr_live2["live_research_status"] == "cached"
            assert calls["n"] == calls_after_first


# ---------------------------------------------------------------------------
# P1.3: Long-Form Duration Scaling (>90s) & Drive Limit 2000
# ---------------------------------------------------------------------------


def test_p13_longform_duration_scaling_beyond_150s(tmp_path: Path) -> None:
    cfg = load_config()
    if not cfg.ffmpeg_bin or not cfg.ffprobe_bin:
        pytest.skip("FFmpeg/ffprobe unavailable")

    sig_ing = inspect.signature(ingest_drive_url)
    assert sig_ing.parameters["max_entries"].default == 2000

    # Generate fast 155s synthetic video + WAV with silence in [0..115s] and pulsed 440Hz beats in [115..145s]
    import wave

    wav_155 = tmp_path / "long_155s.wav"
    sr_w = 16000
    n_samples = 155 * sr_w
    pcm = np.zeros(n_samples, dtype=np.float32)
    t_seg = np.arange(30 * sr_w, dtype=np.float32) / float(sr_w)
    env = np.where((t_seg % 0.5) < 0.15, 0.7, 0.05)
    pcm[115 * sr_w : 145 * sr_w] = (env * np.sin(2.0 * np.pi * 440.0 * t_seg)).astype(np.float32)
    pcm_i16 = np.clip(pcm * 32767.0, -32767, 32767).astype(np.int16)
    with wave.open(str(wav_155), "wb") as wf:
        wf.setnchannels(1)
        wf.setsampwidth(2)
        wf.setframerate(sr_w)
        wf.writeframes(pcm_i16.tobytes())

    long_mp4 = tmp_path / "long_155s.mp4"
    subprocess.run(
        [
            str(cfg.ffmpeg_bin),
            "-y",
            "-f",
            "lavfi",
            "-i",
            "testsrc2=size=160x90:rate=5:duration=155",
            "-i",
            str(wav_155),
            "-c:v",
            "libx264",
            "-preset",
            "ultrafast",
            "-pix_fmt",
            "yuv420p",
            "-c:a",
            "aac",
            "-ar",
            "16000",
            "-ac",
            "1",
            "-shortest",
            str(long_mp4),
        ],
        check=True,
        capture_output=True,
    )

    # 1. detect_non_silent_audio catches audio at 115..145s (past 45s cap)
    assert detect_non_silent_audio(long_mp4, cfg, duration_sec=155.0) is True

    # 2. audio_analysis samples full 155s duration (past 90s cap)
    proj = tmp_path / "lf_proj"
    (proj / "01_input" / "raw").mkdir(parents=True, exist_ok=True)
    mf = ProjectManifest(
        project_slug="lf_proj",
        target_format="format_2_youtube",
        items=[
            MediaItem(
                clip_id="raw_001",
                category="raw",
                orig_filename="long_155s.mp4",
                relative_path="01_input/raw/long_155s.mp4",
                width=160,
                height=90,
                fps=5.0,
                duration_sec=155.0,
                has_audio=True,
                has_speech=True,
            )
        ],
    )
    (proj / "01_input" / "raw" / "long_155s.mp4").write_bytes(long_mp4.read_bytes())
    beats_map = analyze_project_audio_beats(mf, proj, cfg)
    beats = beats_map["raw_001"]
    assert beats["duration_sec"] >= 145.0
    assert any(t > 120.0 for t in beats["beat_grid_sec"])
    assert any(t > 115.0 for t in beats["peak_energy_times"])

    # 3. motion_analyzer samples full 155s (shots extend past 120s)
    mot = analyze_video_motion(long_mp4, sample_fps=2.0, max_samples=60)
    assert mot["duration_sec"] >= 145.0
    assert mot["shots"] and mot["shots"][-1]["end"] > 120.0

    # 4. visual_qa.build_dense_storyboard spans past 120s
    sb_jpg = tmp_path / "dense_155s.jpg"
    assert build_dense_storyboard(long_mp4, sb_jpg, cfg, fps_sample=0.25, max_frames=12) is not None
    assert sb_jpg.is_file()

    # 5. review.verify_caption_occlusion_5fps strides across >120s without truncating at 80s
    ass_p = tmp_path / "long_cap.ass"
    remapped = [
        RemappedWord(word="Opening", out_start=1.0, out_end=2.0),
        RemappedWord(word="Late", out_start=135.0, out_end=137.0),
        RemappedWord(word="Payoff", out_start=137.1, out_end=139.0),
    ]
    generate_ass_subtitles(remapped, ass_p, width=640, height=360, style_name="clean_minimal")
    bp_lf = EditBlueprint(
        project_slug="lf_proj",
        target_format="format_2_youtube",
        width=640,
        height=360,
        cuts=[EditCut(clip_id="raw_001", source_start=0.0, source_end=155.0)],
        mentor_council=["qa"],
        lead_editor="qa",
    )
    occ_csv = tmp_path / "occ_155s.csv"
    occ = verify_caption_occlusion_5fps(None, long_mp4, ass_p, bp_lf, cfg, out_csv=occ_csv, max_samples=60)
    assert occ["checked_frames"] >= 1
    csv_txt = occ_csv.read_text(encoding="utf-8")
    assert any(float(row.split(",")[0]) > 120.0 for row in csv_txt.splitlines()[1:] if row.strip())


# ---------------------------------------------------------------------------
# P2.2: Auto-Hydration, General Graphics, Dual-Aspect Overlays & Selective Captions
# ---------------------------------------------------------------------------


@pytest.mark.slow
def test_p22_auto_hydration_general_graphics_overlays_and_selective_captions(tmp_path: Path) -> None:
    cfg = load_config()
    if not cfg.ffmpeg_bin:
        pytest.skip("FFmpeg unavailable")

    # 1. Auto-hydration converts Tier 2 beats -> motion_cards without nonexistent clip_ids
    proj = tmp_path / "auto_hyd"
    (proj / "01_input" / "raw").mkdir(parents=True, exist_ok=True)
    mf = ProjectManifest(
        project_slug="auto_hyd",
        target_format="format_2_youtube",
        items=[MediaItem(clip_id="raw_001", category="raw", orig_filename="r.mp4", relative_path="01_input/raw/r.mp4", duration_sec=20.0)],
    )
    words = [
        WordTimestamp(word=w, start=0.3 + i * 0.9, end=0.85 + i * 0.9)
        for i, w in enumerate(["Our", "saas", "retention", "metric", "grew", "after", "this", "docuseries", "chapter", "checklist", "workflow", "setup"])
    ]
    segs = [TranscriptSegment(id=0, clip_id="raw_001", start=0.2, end=12.0, text=" ".join(w.word for w in words), words=words)]
    bp, _, _ = scaffold_draft_blueprint(proj, mf, segs, cfg)
    assert len(bp.motion_cards) >= 1
    bp.validate_against_manifest(mf)

    # 2. General templates in visual_treatments.json & graphics_broll.py + 16:9 rendering
    vt = json.loads((TOOLS_DIR / "visual_treatments.json").read_text(encoding="utf-8"))
    vt_tpls = {t for c in vt["catalog"] for t in c.get("templates", [])}
    for gt in GENERAL_TEMPLATES:
        assert gt in vt_tpls and gt in SUPPORTED_TEMPLATES

    b16 = compute_safe_bounds(1920, 1080)
    b9 = compute_safe_bounds(1080, 1920)
    assert b16["x_max"] > b16["y_max"] and b9["y_max"] > b9["x_max"]

    proj_gfx = tmp_path / "gfx_proj"
    (proj_gfx / "01_input" / "broll_stock").mkdir(parents=True, exist_ok=True)
    mf_gfx = ProjectManifest(project_slug="gfx_proj", target_format="format_2_youtube", items=[])
    res_gfx = render_graphic_broll(
        "saas_metric_card",
        proj_gfx,
        cfg,
        seconds=1.5,
        width=640,
        height=360,
        headline="RETENTION +42%",
        supersample=1.5,
        manifest=mf_gfx,
    )
    assert res_gfx["ok"] is True
    assert res_gfx["width"] == 640 and res_gfx["height"] == 360

    # 3. Dual-aspect procedural overlays (1080x1920 & 1920x1080)
    ov_dir = tmp_path / "overlays_out"
    ov_map = _build_overlay_videos(ov_dir)
    for k, (ew, eh) in (
        ("light_leak_warm", (1080, 1920)),
        ("light_leak_warm_16x9", (1920, 1080)),
        ("film_grain_subtle", (1080, 1920)),
        ("film_grain_subtle_16x9", (1920, 1080)),
    ):
        assert k in ov_map and ov_map[k].is_file()
        cap = cv2.VideoCapture(str(ov_map[k]))
        assert (int(cap.get(cv2.CAP_PROP_FRAME_WIDTH)), int(cap.get(cv2.CAP_PROP_FRAME_HEIGHT))) == (ew, eh)
        cap.release()

    # 4. selective_emphasis captions emit fewer blocks than continuous phrase_box
    dense_words = [
        RemappedWord(word=w, out_start=i * 0.4, out_end=i * 0.4 + 0.35)
        for i, w in enumerate(
            [
                "hello", "everyone", "starting", "now",
                "today", "we", "walk", "through",
                "a", "secret", "rule", "42%",
                "and", "look", "closely", "at",
                "some", "more", "context", "here",
            ]
        )
    ]
    ass_cont = tmp_path / "cont.ass"
    ass_sel = tmp_path / "sel.ass"
    generate_ass_subtitles(dense_words, ass_cont, width=1920, height=1080, style_name="phrase_box")
    generate_ass_subtitles(dense_words, ass_sel, width=1920, height=1080, style_name="selective_emphasis")
    dlg_cont = [ln for ln in ass_cont.read_text(encoding="utf-8").splitlines() if ln.startswith("Dialogue:")]
    dlg_sel = [ln for ln in ass_sel.read_text(encoding="utf-8").splitlines() if ln.startswith("Dialogue:")]
    assert len(dlg_sel) < len(dlg_cont)
    assert any("secret" in ln and "42%" in ln for ln in dlg_sel)


# ---------------------------------------------------------------------------
# P3.1 / P3.2: 2-Pass Loudnorm + Silent Fallback, MusicDropout, Remotion Concurrency & Stratified Vision QA
# ---------------------------------------------------------------------------


def test_p31_p32_loudnorm_music_dropout_remotion_concurrency_and_stratified_vision_qa(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    cfg = load_config()
    if not cfg.ffmpeg_bin:
        pytest.skip("FFmpeg unavailable")

    # 1. 2-pass loudnorm on audible vs silent (-inf -> anull)
    proj = tmp_path / "ln_proj"
    (proj / "temp").mkdir(parents=True, exist_ok=True)
    aud_mp4 = proj / "audible.mp4"
    sil_mp4 = proj / "silent.mp4"
    _synth_av_clip(aud_mp4, cfg, width=160, height=90, fps=10, duration=1.5, silent=False)
    _synth_av_clip(sil_mp4, cfg, width=160, height=90, fps=10, duration=1.5, silent=True)

    ln_aud = _measure_loudnorm_pass1(
        ["-i", "audible.mp4"],
        [],
        ["[0:a]"],
        proj,
        cfg,
        target_i=-14.0,
        target_tp=-1.0,
        target_lra=7.0,
    )
    assert "measured_I=" in ln_aud and "linear=true" in ln_aud

    ln_sil = _measure_loudnorm_pass1(
        ["-i", "silent.mp4"],
        [],
        ["[0:a]"],
        proj,
        cfg,
        target_i=-14.0,
        target_tp=-1.0,
        target_lra=7.0,
    )
    assert ln_sil == "anull"

    # 2. MusicDropout volume expression
    expr = _build_music_dropout_expr([MusicDropout(timeline_at=2.0, duration=0.4, attenuation_db=-36.0, ramp_sec=0.03)])
    assert "between(t\\,2.0000\\,2.4000)" in expr

    # 3. remotion_concurrency config wiring + Remotion CLI invocation
    monkeypatch.setenv("VIDEO_EDITOR_REMOTION_CONCURRENCY", "4")
    cfg_conc = load_config()
    assert cfg_conc.remotion_concurrency == 4

    seen_cmds: list[list[str]] = []

    def _fake_sub(cmd, cwd=None, timeout_sec=180, cfg=None):
        seen_cmds.append(list(cmd))
        # Write dummy output file for render call
        for tok in cmd:
            if str(tok).endswith(".tmp.webm"):
                Path(tok).parent.mkdir(parents=True, exist_ok=True)
                Path(tok).write_bytes(b"WEBM")
        return SimpleNamespace(returncode=0, stdout="", stderr="")

    bp_mc = EditBlueprint(
        project_slug="ln_proj",
        target_format="format_1_shorts",
        cuts=[EditCut(clip_id="raw_001", source_start=0.0, source_end=2.0)],
        motion_cards=[MotionOverlay(template="title_card", timeline_start=0.2, duration=1.2, headline="TEST")],
        mentor_council=["qa"],
        lead_editor="qa",
    )
    orig_exists = Path.exists

    def _cond_exists(self: Path) -> bool:
        if "remotion" in self.name.lower():
            return True
        return orig_exists(self)

    with patch.object(Path, "exists", _cond_exists):
        with patch("tools.video_editor.render_ffmpeg._ensure_remotion_bundle", return_value="src/index.ts"):
            with patch("tools.video_editor.render_ffmpeg.run_subprocess", side_effect=_fake_sub):
                render_remotion_cards(bp_mc, proj, cfg_conc, remotion_available=True)
    assert any("--concurrency=4" in c for cmd in seen_cmds for c in cmd)

    # 4. Stratified Vision QA: default stratified_passes=False ([2,2,2]) vs stratified_passes=True (up to 8 frames in <=4 batches)
    frames = []
    for i in range(12):
        fp = tmp_path / f"fr_{i:02d}.jpg"
        fp.write_bytes(b"\xff\xd8\xff\xd9")
        frames.append({"path": str(fp), "timestamp_sec": float(i), "tag": f"f{i}"})

    inspected_lengths: list[int] = []

    def _fake_call_role(role, prompt="", system_prompt="", image_paths=None, model_override=None, max_tokens=400, cfg=None):
        inspected_lengths.append(len(image_paths or []))
        if "checks" in prompt:
            return {"ok": True, "text": json.dumps({"checks": [{"phrase_id": 1, "overlap": "no", "timestamp": "0.00s"}]})}
        return {"ok": True, "text": json.dumps({"q1": "no", "q2": "no", "timestamp": "1.00s"})}

    with patch("tools.video_editor.review.get_role_candidates", return_value=[{"provider": "mock", "model": "v1"}, {"provider": "mock", "model": "v2"}]):
        with patch("tools.video_editor.review.call_role", side_effect=_fake_call_role):
            res_def = run_vision_reviewers(frames, cfg, allow_remote_vision=True)
            assert [r["frames_inspected"] for r in res_def] == [2, 2, 2]

            inspected_lengths.clear()
            res_strat = run_vision_reviewers(frames, cfg, allow_remote_vision=True, stratified_passes=True)
            assert len(res_strat) == 4
            assert sum(r["frames_inspected"] for r in res_strat) == 8
            assert all(r["frames_inspected"] <= 2 and r["stratified_passes"] is True for r in res_strat)


# ---------------------------------------------------------------------------
# Targeted Regressions: Loudnorm Multi-Input Remap, Wikimedia License, 16:9 Legacy GFX
# ---------------------------------------------------------------------------


@pytest.mark.slow
def test_regression_loudnorm_multi_input_step_remap(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    cfg_real = load_config()
    if not cfg_real.ffmpeg_bin or not cfg_real.ffprobe_bin:
        pytest.skip("FFmpeg/ffprobe unavailable")

    monkeypatch.setenv("LOCAL_ONLY", "1")
    cfg = replace(
        cfg_real,
        repo_root=tmp_path,
        storage_root=tmp_path / "storage",
        projects_root=tmp_path / "storage" / "projects",
    )
    proj = cfg.projects_root / "ln_multi_remap"
    (proj / "01_input" / "raw").mkdir(parents=True, exist_ok=True)
    (proj / "01_input" / "broll_stock").mkdir(parents=True, exist_ok=True)
    (proj / "01_input" / "audio").mkdir(parents=True, exist_ok=True)
    (proj / "01_input" / "brand_kit").mkdir(parents=True, exist_ok=True)
    (proj / "03_blueprint").mkdir(parents=True, exist_ok=True)

    raw_p = proj / "01_input" / "raw" / "raw_001.mp4"
    broll_p = proj / "01_input" / "broll_stock" / "broll_001.mp4"
    _synth_av_clip(raw_p, cfg, width=320, height=568, fps=30, duration=2.5, freq=440, silent=False)
    _synth_av_clip(broll_p, cfg, width=320, height=568, fps=30, duration=1.5, freq=660, silent=True)

    # Synthetic WAV SFX and music track in 01_input/audio/
    import wave

    def _write_tone_wav(dest: Path, dur: float, freq: float, amp: float = 0.25) -> None:
        sr = 48000
        n = int(sr * dur)
        t = np.arange(n, dtype=np.float32) / float(sr)
        samples = np.clip(amp * np.sin(2.0 * np.pi * freq * t) * 32767.0, -32767, 32767).astype(np.int16)
        stereo = np.column_stack((samples, samples)).reshape(-1)
        with wave.open(str(dest), "wb") as wf:
            wf.setnchannels(2)
            wf.setsampwidth(2)
            wf.setframerate(sr)
            wf.writeframes(stereo.tobytes())

    _write_tone_wav(proj / "01_input" / "audio" / "test_sfx.wav", 0.4, 880.0, amp=0.35)
    _write_tone_wav(proj / "01_input" / "audio" / "test_music.wav", 2.5, 220.0, amp=0.15)

    mf = ProjectManifest(
        project_slug="ln_multi_remap",
        target_format="format_1_shorts",
        items=[
            MediaItem(
                clip_id="raw_001",
                category="raw",
                orig_filename="raw_001.mp4",
                relative_path="01_input/raw/raw_001.mp4",
                width=320,
                height=568,
                fps=30.0,
                duration_sec=2.5,
                has_audio=True,
                has_speech=True,
            ),
            MediaItem(
                clip_id="broll_001",
                category="broll_stock",
                orig_filename="broll_001.mp4",
                relative_path="01_input/broll_stock/broll_001.mp4",
                width=320,
                height=568,
                fps=30.0,
                duration_sec=1.5,
                has_audio=False,
                source="generated",
                source_id="generated",
                license="original_generated",
                license_kind="public_domain",
                license_tier="user_owned",
                watermark_free=True,
            ),
        ],
    )
    bp = EditBlueprint(
        project_slug="ln_multi_remap",
        target_format="format_1_shorts",
        width=320,
        height=568,
        fps=30,
        cuts=[EditCut(clip_id="raw_001", source_start=0.0, source_end=2.4, zoom_punch="none", cam_grade="none")],
        brolls=[BrollOverlay(clip_id="broll_001", timeline_start=0.4, duration=1.0, placement="fullscreen")],
        sfx=[SfxTrigger(sfx_name="test_sfx", timeline_at=0.5, volume_db=-10.0)],
        music_track="test_music",
        unified_grade="none",
        film_grain_pct=0.0,
        mentor_council=["qa"],
        lead_editor="qa",
    )
    res = render_final_mp4(bp, mf, [], proj, cfg, fast_preview=False)
    assert res["verified"] is True
    fcs_path = proj / "temp" / "render.fcs"
    assert fcs_path.is_file()
    fcs_txt = fcs_path.read_text(encoding="utf-8")
    assert "measured_I=" in fcs_txt and "linear=true" in fcs_txt


def test_regression_wikimedia_image_gif_classify_open_license() -> None:
    class _FakeResp:
        def __init__(self, payload: dict):
            self.status_code = 200
            self._payload = payload

        def raise_for_status(self) -> None:
            pass

        def json(self) -> dict:
            return self._payload

    img_payload = {
        "query": {
            "pages": {
                "101": {
                    "title": "File:Restricted_Chart.png",
                    "imageinfo": [
                        {
                            "mime": "image/png",
                            "url": "https://upload.wikimedia.org/wikipedia/commons/a/a1/Restricted_Chart.png",
                            "thumburl": "https://upload.wikimedia.org/wikipedia/commons/thumb/a/a1/Restricted_Chart.png/1280px-Restricted_Chart.png",
                            "width": 1280,
                            "height": 720,
                            "extmetadata": {
                                "LicenseShortName": {"value": "CC-BY-NC 4.0"},
                                "LicenseUrl": {"value": "https://creativecommons.org/licenses/by-nc/4.0/"},
                            },
                        }
                    ],
                },
                "102": {
                    "title": "File:Open_Diagram.png",
                    "imageinfo": [
                        {
                            "mime": "image/png",
                            "url": "https://upload.wikimedia.org/wikipedia/commons/b/b2/Open_Diagram.png",
                            "thumburl": "https://upload.wikimedia.org/wikipedia/commons/thumb/b/b2/Open_Diagram.png/1280px-Open_Diagram.png",
                            "width": 1280,
                            "height": 720,
                            "extmetadata": {
                                "LicenseShortName": {"value": "CC0"},
                                "LicenseUrl": {"value": "https://creativecommons.org/publicdomain/zero/1.0/"},
                            },
                        }
                    ],
                },
            }
        }
    }
    gif_payload = {
        "query": {
            "pages": {
                "201": {
                    "title": "File:Restricted_Anim.gif",
                    "imageinfo": [
                        {
                            "mime": "image/gif",
                            "url": "https://upload.wikimedia.org/wikipedia/commons/c/c1/Restricted_Anim.gif",
                            "width": 800,
                            "height": 600,
                            "extmetadata": {
                                "LicenseShortName": {"value": "All rights reserved"},
                            },
                        }
                    ],
                },
                "202": {
                    "title": "File:Open_Anim.gif",
                    "imageinfo": [
                        {
                            "mime": "image/gif",
                            "url": "https://upload.wikimedia.org/wikipedia/commons/d/d2/Open_Anim.gif",
                            "width": 800,
                            "height": 600,
                            "extmetadata": {
                                "LicenseShortName": {"value": "CC0"},
                                "LicenseUrl": {"value": "https://creativecommons.org/publicdomain/zero/1.0/"},
                            },
                        }
                    ],
                },
            }
        }
    }

    with patch("tools.video_editor.stock_finder.httpx.get", return_value=_FakeResp(img_payload)):
        imgs = _search_wikimedia_images("architecture diagram")
    assert len(imgs) == 1
    assert imgs[0]["id"] == "102"
    assert imgs[0]["license"] == "CC0"
    assert imgs[0]["source_id"] == "wikimedia"
    ok_img, reason_img = enforce_copyright_free(
        "format_2_youtube",
        imgs[0]["license"],
        source=imgs[0]["source_id"],
        license_text=str(imgs[0].get("license_kind") or ""),
        license_tier=str(imgs[0].get("license_tier") or ""),
    )
    assert ok_img is True, reason_img

    with patch("tools.video_editor.stock_finder.httpx.get", return_value=_FakeResp(gif_payload)):
        gifs = _search_wikimedia_gifs("pulse loop")
    assert len(gifs) == 1
    assert gifs[0]["id"] == "202"
    assert gifs[0]["license"] == "CC0"
    assert gifs[0]["source_id"] == "wikimedia"
    ok_gif, reason_gif = enforce_copyright_free(
        "format_2_youtube",
        gifs[0]["license"],
        source=gifs[0]["source_id"],
        license_text=str(gifs[0].get("license_kind") or ""),
        license_tier=str(gifs[0].get("license_tier") or ""),
    )
    assert ok_gif is True, reason_gif


def test_regression_16x9_legacy_graphics_broll_with_disclaimer(tmp_path: Path) -> None:
    cfg = load_config()
    if not cfg.ffmpeg_bin:
        pytest.skip("FFmpeg unavailable")

    proj_gfx = tmp_path / "gfx_legacy_169"
    (proj_gfx / "01_input" / "broll_stock").mkdir(parents=True, exist_ok=True)
    (proj_gfx / "01_input" / "brand_kit").mkdir(parents=True, exist_ok=True)
    (proj_gfx / "01_input" / "brand_kit" / "brand.json").write_text(
        json.dumps(
            {
                "accent": "#84CC16",
                "chart_disclaimer_text": "Illustrative flow only. Not financial advice.",
            }
        ),
        encoding="utf-8",
    )
    mf_gfx = ProjectManifest(project_slug="gfx_legacy_169", target_format="format_2_youtube", items=[])
    res_flow = render_graphic_broll(
        "flow_diagram",
        proj_gfx,
        cfg,
        seconds=1.2,
        out_name="flow_16x9",
        layout="fullscreen",
        headline="CAPITAL FLOW",
        width=640,
        height=360,
        supersample=1.5,
        manifest=mf_gfx,
    )
    assert res_flow["ok"] is True
    assert res_flow["width"] == 640 and res_flow["height"] == 360
    assert Path(res_flow["out_mp4"]).is_file()
