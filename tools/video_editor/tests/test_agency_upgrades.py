"""Tests for P0 + Creativepool-grade effects, IG style analyzer, viral trends research, and audio upgrades."""

from __future__ import annotations

import pytest

import json
import subprocess
from pathlib import Path

from tools.video_editor.config import load_config
from tools.video_editor.effects_engine import catalog_effect_names, render_catalog_effect
from tools.video_editor.generate_assets import ensure_default_assets
from tools.video_editor.ig_style import aggregate_style_profile, classify_post_intent, parse_ig_target
from tools.video_editor.planner import benchmark_references, scaffold_draft_blueprint
from tools.video_editor.schemas import MediaItem, ProjectManifest, TranscriptSegment
from tools.video_editor.trend_research import generate_viral_trends_report


def test_parse_ig_target_and_intent_variants() -> None:
    assert parse_ig_target("https://www.instagram.com/reel/DgkglznSK1M/") == ("reel", "DgkglznSK1M")
    assert parse_ig_target("https://www.instagram.com/tradewithedge/") == ("profile", "tradewithedge")
    assert parse_ig_target("@tradewithedge") == ("profile", "tradewithedge")
    assert classify_post_intent("Comment GROW to get it", "", "comment_keyword") == "lead_magnet_dm_cta"
    assert classify_post_intent("Stop doing this mistake", "", "none") == "contrarian_hook"
    assert classify_post_intent("Step by step tutorial guide", "", "none") == "educational_breakdown"


@pytest.mark.slow
def test_agency_upgrades_effects_and_assets(tmp_path: Path) -> None:
    cfg = load_config()
    assets = ensure_default_assets()
    for key in ("tape_stop", "glitch_zap", "tension_swell", "swoosh_deep", "tech_pulse_bed", "cinematic_tension_bed"):
        assert key in assets and assets[key].is_file()

    names = set(catalog_effect_names())
    for fx in ("speed_ramp", "camera_shake_impact", "film_burn_transition", "editorial_lower_third"):
        assert fx in names

    if not cfg.ffmpeg_bin:
        return

    src_mp4 = tmp_path / "src.mp4"
    subprocess.run(
        [
            str(cfg.ffmpeg_bin),
            "-y",
            "-f",
            "lavfi",
            "-i",
            "testsrc2=size=540x960:rate=30:duration=2.5",
            "-f",
            "lavfi",
            "-i",
            "sine=frequency=220:duration=2.5",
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
        check=True,
        capture_output=True,
    )

    for fx in ("speed_ramp", "camera_shake_impact", "film_burn_transition", "editorial_lower_third"):
        out_mp4 = tmp_path / f"{fx}.mp4"
        res = render_catalog_effect(fx, src_mp4, out_mp4, cfg, width=540, height=960, duration_sec=2.0)
        assert res["ok"] is True
        assert out_mp4.is_file() and out_mp4.stat().st_size > 1000


@pytest.mark.slow
def test_ig_style_profile_and_viral_trends(tmp_path: Path) -> None:
    cfg = load_config()
    if not cfg.ffmpeg_bin:
        return

    ref_root = tmp_path / "ig_refs"
    reel_dir = ref_root / "TestReel01"
    reel_dir.mkdir(parents=True, exist_ok=True)
    mp4 = reel_dir / "clip.mp4"
    subprocess.run(
        [
            str(cfg.ffmpeg_bin),
            "-y",
            "-f",
            "lavfi",
            "-i",
            "testsrc2=size=540x960:rate=30:duration=3.0",
            "-f",
            "lavfi",
            "-i",
            "sine=frequency=330:duration=3.0",
            "-c:v",
            "libx264",
            "-preset",
            "ultrafast",
            "-pix_fmt",
            "yuv420p",
            "-c:a",
            "aac",
            str(mp4),
        ],
        check=True,
        capture_output=True,
    )
    (reel_dir / "metrics.csv").write_text(
        "shortcode,views,likes,comments,caption\nTestReel01,45000,2100,84,Stop doing this mistake! Comment GROW\n",
        encoding="utf-8",
    )

    style_res = aggregate_style_profile(ref_root, cfg, label="@testcreator", local_only=True)
    assert Path(style_res["style_profile_md"]).is_file()
    assert Path(style_res["style_targets_json"]).is_file()
    targets = json.loads(Path(style_res["style_targets_json"]).read_text(encoding="utf-8"))
    assert targets["avg_shot_len_sec"] > 0

    trends_res = generate_viral_trends_report(ref_root, tmp_path / "research", cfg, niche="trading", local_only=True)
    assert trends_res["corpus_count"] == 1
    assert Path(trends_res["report_md"]).is_file()
    assert Path(trends_res["hook_bank_json"]).is_file()


def test_integrated_workflow_raw_ig_style_trends_and_phase_b_guard(tmp_path: Path) -> None:

    cfg = load_config()
    proj_dir = tmp_path / "proj"
    (proj_dir / "02_index").mkdir(parents=True, exist_ok=True)
    (proj_dir / "02_index" / "transcript.json").write_text(
        json.dumps([{"id": 0, "clip_id": "raw_001", "start": 0.0, "end": 3.0, "text": "Stop guessing market levels", "words": []}]),
        encoding="utf-8",
    )
    (proj_dir / "02_index" / "style_targets.json").write_text(
        json.dumps({"source": "ig_style:@test", "avg_shot_len_sec": 1.8, "max_visual_hold_sec": 2.7, "primary_intent": "contrarian_hook"}),
        encoding="utf-8",
    )
    mf = ProjectManifest(
        project_slug="proj",
        target_format="format_1_shorts",
        items=[MediaItem(clip_id="raw_001", category="raw", orig_filename="raw.mp4", relative_path="01_input/raw/raw.mp4")],
    )
    targets = benchmark_references(proj_dir, mf)
    assert targets["avg_shot_len_sec"] == 1.8
    assert targets["primary_intent"] == "contrarian_hook"

    tr = generate_viral_trends_report(tmp_path / "empty_refs", proj_dir / "05_research", cfg, niche="trading", local_only=True, project_dir=proj_dir)
    hb = json.loads(Path(tr["hook_bank_json"]).read_text(encoding="utf-8"))
    assert "Stop guessing market levels" in hb["raw_context"]["raw_opening_hook"]

    mf_pod = ProjectManifest(
        project_slug="pod",
        target_format="format_3_podcast",
        items=[MediaItem(clip_id="raw_001", category="raw", orig_filename="raw.mp4", relative_path="01_input/raw/raw.mp4", duration_sec=4.0)],
    )
    bp_pod, _, _ = scaffold_draft_blueprint(
        proj_dir,
        mf_pod,
        [TranscriptSegment(id=0, clip_id="raw_001", start=0.0, end=2.0, text="Welcome to the creator podcast", words=[])],
        cfg,
    )
    assert bp_pod.target_format == "format_3_podcast"
    assert (bp_pod.width, bp_pod.height) == (1920, 1080)
    assert bp_pod.caption_style == "selective_emphasis"
    bp_pod.validate_against_manifest(mf_pod)

    mf_faceless = ProjectManifest(
        project_slug="faceless",
        target_format="format_4_faceless",
        items=[MediaItem(clip_id="raw_001", category="raw", orig_filename="raw.mp4", relative_path="01_input/raw/raw.mp4", duration_sec=4.0)],
    )
    bp_fl, _, _ = scaffold_draft_blueprint(
        proj_dir,
        mf_faceless,
        [TranscriptSegment(id=0, clip_id="raw_001", start=0.0, end=2.0, text="How this system works step by step", words=[])],
        cfg,
    )
    assert bp_fl.target_format == "format_4_faceless"
    assert (bp_fl.width, bp_fl.height) == (1920, 1080)
    bp_fl.validate_against_manifest(mf_faceless)

    # Verify all 5 ig_style grades validate in EditBlueprint and style_targets drives music_track & unified_grade
    from tools.video_editor.schemas import EditBlueprint, EditCut

    for gr in ("clean_creator", "moody_contrast", "warm_film", "cool_editorial", "desaturated_film"):
        bp_g = EditBlueprint(
            project_slug="g",
            target_format="format_1_shorts",
            unified_grade=gr,  # type: ignore[arg-type]
            cuts=[EditCut(clip_id="raw_001", source_start=0.0, source_end=2.0, cam_grade=gr)],  # type: ignore[arg-type]
            mentor_council=["qa"],
            lead_editor="qa",
        )
        assert bp_g.unified_grade == gr

    (proj_dir / "02_index" / "style_targets.json").write_text(
        json.dumps({"recommended_grade": "cool_editorial", "median_bpm": 124.0, "primary_intent": "contrarian_hook"}),
        encoding="utf-8",
    )
    (proj_dir / "01_input" / "raw").mkdir(parents=True, exist_ok=True)
    bp_st, _, _ = scaffold_draft_blueprint(
        proj_dir,
        mf,
        [TranscriptSegment(id=0, clip_id="raw_001", start=0.0, end=2.5, text="Stop guessing levels", words=[])],
        cfg,
    )
    assert bp_st.unified_grade == "cool_editorial"
    assert bool(bp_st.music_track)


def test_filter_director_takes_separates_quiet_dictation(tmp_path: Path) -> None:
    import wave
    import struct
    import math
    from tools.video_editor.audio_boundaries import filter_director_takes

    cfg = load_config()
    wav_p = tmp_path / "takes.wav"
    sr = 16000
    # 0..2s: quiet off-camera director (-28 dB), 2..4s: loud lav-mic speaker (-6 dB)
    samples: list[float] = []
    for i in range(sr * 4):
        amp = 0.04 if i < sr * 2 else 0.50
        samples.append(amp * math.sin(2.0 * math.pi * 220.0 * (i / sr)))
    with wave.open(str(wav_p), "wb") as wf:
        wf.setnchannels(1)
        wf.setsampwidth(2)
        wf.setframerate(sr)
        wf.writeframes(b"".join(struct.pack("<h", int(max(-0.98, min(0.98, s)) * 32767)) for s in samples))

    segs = [
        TranscriptSegment(id=0, clip_id="raw_001", start=0.0, end=2.0, text="director prompt", words=[]),
        TranscriptSegment(id=1, clip_id="raw_001", start=2.0, end=4.0, text="speaker delivery", words=[]),
    ]
    res = filter_director_takes(segs, wav_p, cfg)
    assert len(res["director_segments"]) == 1
    assert res["director_segments"][0]["text"] == "director prompt"
    assert len(res["speaker_segments"]) == 1
    assert res["speaker_segments"][0].text == "speaker delivery"
