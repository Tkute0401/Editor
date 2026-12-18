from __future__ import annotations

import pytest

import dataclasses
import json
import subprocess
from pathlib import Path
from unittest.mock import patch

from tools.video_editor.cli import main as cli_main
from tools.video_editor.config import load_config
from tools.video_editor.render_ffmpeg import render_final_mp4
from tools.video_editor.review import (
    extract_decision_point_frames,
    run_creative_review,
    run_scripted_qa,
    run_vision_reviewers,
)
from tools.video_editor.schemas import (
    BrandKitConfig,
    EditBlueprint,
    EditCut,
    KeywordPopOverlay,
    MediaItem,
    MotionOverlay,
    ProjectManifest,
    TranscriptSegment,
    WordTimestamp,
)


def _make_synthetic_mp4(path: Path, ffmpeg_bin: Path, dur: float = 12.0, moving: bool = True) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    if moving:
        vsrc = f"testsrc2=size=1080x1920:rate=30:duration={dur}"
    else:
        vsrc = f"color=c=#111827:s=1080x1920:r=30:d={dur}"
    cmd = [
        str(ffmpeg_bin),
        "-y",
        "-f",
        "lavfi",
        "-i",
        vsrc,
        "-f",
        "lavfi",
        "-i",
        f"sine=frequency=440:sample_rate=44100:duration={dur}",
        "-af",
        "volume=+4dB",
        "-c:v",
        "libx264",
        "-preset",
        "ultrafast",
        "-pix_fmt",
        "yuv420p",
        "-c:a",
        "aac",
        str(path),
    ]
    subprocess.run(cmd, check=True, capture_output=True)


def _sample_project(tmp_path: Path, ffmpeg_bin: Path) -> tuple[Path, EditBlueprint, ProjectManifest, list[TranscriptSegment]]:
    pdir = tmp_path / "phase5-proj"
    for d in ("01_input/raw", "01_input/brand_kit", "02_index", "03_blueprint", "04_output", "05_research"):
        (pdir / d).mkdir(parents=True, exist_ok=True)

    raw_mp4 = pdir / "01_input" / "raw" / "raw_001.mp4"
    _make_synthetic_mp4(raw_mp4, ffmpeg_bin, dur=12.0, moving=True)

    bk = BrandKitConfig(
        client_slug="phase5-proj",
        accent="#84CC16",
        caption_box_color="#14532D",
        disclaimer_text="",
        disclaimer_enabled=False,
    )
    (pdir / "01_input" / "brand_kit" / "brand.json").write_text(bk.model_dump_json(indent=2), encoding="utf-8")

    manifest = ProjectManifest(
        project_slug="phase5-proj",
        target_format="format_1_shorts",
        items=[
            MediaItem(
                clip_id="raw_001",
                category="raw",
                orig_filename="raw_001.mp4",
                relative_path="01_input/raw/raw_001.mp4",
                normalized_path=str(raw_mp4),
                duration_sec=12.0,
                width=1080,
                height=1920,
                fps=30.0,
                has_audio=True,
                license_kind="client_raw",
                cleared=True,
            )
        ],
    )
    (pdir / "02_index" / "manifest.json").write_text(manifest.model_dump_json(indent=2), encoding="utf-8")

    words = [
        WordTimestamp(word=w, start=round(0.2 + i * 0.42, 2), end=round(0.55 + i * 0.42, 2))
        for i, w in enumerate(
            [
                "Institutional", "traders", "watch", "order", "flow", "every", "single", "morning",
                "before", "breakout", "volume", "confirms", "the", "real", "liquidity", "zone",
                "around", "key", "levels", "on", "the", "five", "minute", "chart",
            ]
        )
    ]
    segs = [TranscriptSegment(id=0, clip_id="raw_001", start=0.2, end=10.5, text=" ".join(w.word for w in words), words=words)]
    (pdir / "02_index" / "transcript.json").write_text(
        json.dumps([s.model_dump() for s in segs], indent=2), encoding="utf-8"
    )

    cuts = [
        EditCut(clip_id="raw_001", source_start=0.0, source_end=2.8, transition_preset="cut", transition_in="cut", zoom_punch="punch_in"),
        EditCut(clip_id="raw_001", source_start=2.8, source_end=5.6, transition_preset="blur_through", is_topic_change=True, transition_in="cut", zoom_punch="none"),
        EditCut(clip_id="raw_001", source_start=5.6, source_end=8.4, transition_preset="flash_white", transition_in="cut", zoom_punch="smooth_push"),
        EditCut(clip_id="raw_001", source_start=8.4, source_end=11.2, transition_preset="zoom_in", transition_in="cut", zoom_punch="none"),
    ]
    bp = EditBlueprint(
        project_slug="phase5-proj",
        target_format="format_1_shorts",
        width=1080,
        height=1920,
        mentor_council=["phase5-qa"],
        lead_editor="phase5-qa",
        caption_style="phrase_box",
        cuts=cuts,
        keyword_pops=[
            KeywordPopOverlay(small_line="SMART", accent_line="INSTITUTIONAL", timeline_start=0.35, duration=1.5, anchor_phrase="Institutional"),
            KeywordPopOverlay(small_line="WATCH", accent_line="LIQUIDITY", timeline_start=6.4, duration=1.5, anchor_phrase="liquidity"),
        ],
        motion_cards=[
            MotionOverlay(template="glow_statement", headline="WATCH FLOW", timeline_start=4.2, duration=2.0, anchor_phrase="breakout"),
        ],
    )
    (pdir / "03_blueprint" / "edit_blueprint.json").write_text(bp.model_dump_json(indent=2), encoding="utf-8")
    return pdir, bp, manifest, segs


@pytest.mark.slow
def test_phase5_scripted_qa_8_checks_and_frame_extraction(tmp_path: Path) -> None:
    cfg = load_config()
    assert cfg.ffmpeg_bin is not None
    pdir, bp, manifest, segs = _sample_project(tmp_path, cfg.ffmpeg_bin)

    metrics = render_final_mp4(
        bp,
        manifest,
        segs,
        pdir,
        cfg,
        enforce_creative_gates=False,
        client_delivery=False,
    )
    mp4_path = pdir / "04_output" / "final_ready.mp4"
    assert mp4_path.is_file()

    frames = extract_decision_point_frames(mp4_path, bp, pdir / "05_research" / "review_frames", cfg)
    assert 10 <= len(frames) <= 16
    assert all(Path(f["path"]).is_file() for f in frames)

    qa = run_scripted_qa(
        mp4_path,
        bp,
        manifest,
        pdir,
        cfg,
        segments=segs,
        metrics=metrics,
        frame_records=frames,
    )
    expected_keys = {
        "safe_zones",
        "contrast",
        "text_face_overlap",
        "motion",
        "transition_variety",
        "card_spacing",
        "caption_density",
        "loudness",
        "caption_occlusion",
        "ghost_all_transitions",
        "caption_fragmentation",
        "graphic_title_overlap",
        "flash_white_recovery",
    }
    assert expected_keys <= set(qa["checks"].keys())
    for k, v in qa["checks"].items():
        assert v["passed"] is True, f"Check {k} failed unexpectedly: {v}"
    assert qa["all_passed"] is True


@pytest.mark.slow
def test_phase5_vision_reviewers_sequential_and_not_reviewed_policy(tmp_path: Path) -> None:
    cfg = load_config()
    assert cfg.ffmpeg_bin is not None
    pdir, bp, manifest, segs = _sample_project(tmp_path, cfg.ffmpeg_bin)
    mp4_path = pdir / "04_output" / "final_ready.mp4"
    _make_synthetic_mp4(mp4_path, cfg.ffmpeg_bin, dur=10.5, moving=True)

    # Generate valid ASS file cleanly via real call or minimal fixture for scripted QA
    from tools.video_editor.captions import generate_ass_subtitles, time_remap

    remapped = time_remap(segs, bp.cuts)
    bk = BrandKitConfig(client_slug="phase5-proj", accent="#84CC16", caption_box_color="#14532D")
    generate_ass_subtitles(remapped, pdir / "03_blueprint" / "captions.ass", style_name=bp.caption_style, brand_kit=bk, keyword_pops=bp.keyword_pops)

    cands = [
        {"provider": "gemini", "model": "gemini-2.5-flash"},
        {"provider": "gemini", "model": "gemini-2.5-flash-lite"},
        {"provider": "openrouter", "model": "qwen/qwen2.5-vl-32b-instruct:free"},
    ]

    # Case A: Local-only / quota exhausted -> Scripted PASS + Vision NOT REVIEWED (never bare NOT REVIEWED)
    res_nr = run_creative_review(
        pdir,
        bp,
        manifest,
        cfg,
        segments=segs,
        metrics={"integrated_lufs": -14.2, "true_peak_db": -1.5},
        mp4_path=mp4_path,
        allow_remote_vision=False,
    )
    assert res_nr["verdict"] == "SCRIPTED PASS"
    assert res_nr["vision_verdict"] == "NOT REVIEWED"
    review_md = Path(res_nr["review_path"]).read_text(encoding="utf-8")
    assert "Overall Verdict:** `SCRIPTED PASS`" in review_md
    assert "Vision Review:** `NOT REVIEWED`" in review_md

    # Case B: 3 different sequential router models answer narrow NO -> SCRIPTED PASS + Vision PASS
    seen_models: list[tuple[str, str]] = []

    def _fake_call_role(role: str, **kwargs):
        mo = kwargs.get("model_override")
        seen_models.append(mo)
        return {
            "ok": True,
            "provider": mo[0],
            "model": mo[1],
            "text": "- t=0.45s..9.80s: Q1: NO\n- t=0.45s..9.80s: Q2: NO",
        }

    with patch("tools.video_editor.review.get_role_candidates", return_value=cands), patch(
        "tools.video_editor.review.call_role", side_effect=_fake_call_role
    ):
        res_pass = run_creative_review(
            pdir,
            bp,
            manifest,
            cfg,
            segments=segs,
            metrics={"integrated_lufs": -14.2, "true_peak_db": -1.5},
            mp4_path=mp4_path,
            allow_remote_vision=True,
        )
    assert len(seen_models) == 3
    assert len(set(seen_models)) == 3
    assert res_pass["verdict"] == "SCRIPTED PASS"
    assert res_pass["vision_verdict"] == "PASS"

    # Case C: One reviewer answers YES overlap issue -> verdict FAIL
    def _fake_fail_role(role: str, **kwargs):
        return {
            "ok": True,
            "provider": "gemini",
            "model": "gemini-2.5-flash",
            "text": "- t=2.20s: Q1: YES, text box overlaps speaker mouth",
        }

    with patch("tools.video_editor.review.get_role_candidates", return_value=cands), patch(
        "tools.video_editor.review.call_role", side_effect=_fake_fail_role
    ):
        frames = extract_decision_point_frames(mp4_path, bp, pdir / "05_research" / "review_frames", cfg)
        v_fail = run_vision_reviewers(frames, cfg, max_reviewers=3, allow_remote_vision=True)
    assert any(v["status"] == "FAIL" for v in v_fail)


@pytest.mark.slow
def test_phase5_cli_review_local_only(tmp_path: Path, monkeypatch) -> None:
    cfg = load_config()
    assert cfg.ffmpeg_bin is not None
    pdir, bp, manifest, segs = _sample_project(tmp_path, cfg.ffmpeg_bin)
    _make_synthetic_mp4(pdir / "04_output" / "final_ready.mp4", cfg.ffmpeg_bin, dur=10.5, moving=True)

    from tools.video_editor.captions import generate_ass_subtitles, time_remap

    generate_ass_subtitles(
        time_remap(segs, bp.cuts),
        pdir / "03_blueprint" / "captions.ass",
        style_name=bp.caption_style,
        brand_kit=BrandKitConfig(client_slug="phase5-proj", accent="#84CC16", caption_box_color="#14532D"),
        keyword_pops=bp.keyword_pops,
    )

    monkeypatch.setattr(
        "tools.video_editor.cli.load_config",
        lambda: dataclasses.replace(cfg, projects_root=tmp_path),
    )
    rc = cli_main(["review", "--project", "phase5-proj", "--local-only"])
    assert rc == 0
    assert (pdir / "04_output" / "REVIEW.md").is_file()
