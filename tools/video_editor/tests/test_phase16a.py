"""Phase 1.6a TDD tests: clipped words & dedup, audio bake default, relevance-only B-roll,
card/pop judge, overlay collisions, visual mockup stills, and revise --apply housekeeping.
"""

from __future__ import annotations

import base64
import io
import json
import re
import struct
import subprocess
import wave
from dataclasses import replace
from pathlib import Path
from unittest.mock import patch

import pytest
from PIL import Image

from tools.video_editor import autopilot, broll_sourcing, captions, cli, llm_router, review, workflow_gates
from tools.video_editor.config import load_config
from tools.video_editor.planner import validate_creative_gates
from tools.video_editor.schemas import (
    BrollOverlay,
    EditBlueprint,
    EditCut,
    EffectChoice,
    KeywordPopOverlay,
    MediaItem,
    MotionOverlay,
    ProjectManifest,
    TranscriptSegment,
    WordTimestamp,
)
from tools.video_editor.storyboard_visual import render_storyboard_html


@pytest.fixture(autouse=True)
def _reset_llm_circuits_after_test():
    llm_router.reset_circuit_breakers()
    yield
    llm_router.reset_circuit_breakers()


def _iso_cfg(tmp_path: Path):
    storage = tmp_path / "storage"
    (storage / "projects").mkdir(parents=True, exist_ok=True)
    return replace(
        load_config(),
        repo_root=tmp_path,
        storage_root=storage,
        projects_root=storage / "projects",
    )


def _write_test_wav(path: Path, *, duration_sec: float = 3.0, sr: int = 16000, freq_hz: float = 120.0) -> None:
    """Write a pulsed 120 BPM sine WAV synchronously with stdlib wave (fast, no FFmpeg needed)."""
    path.parent.mkdir(parents=True, exist_ok=True)
    n_samples = int(duration_sec * sr)
    frames = bytearray()
    import math

    for i in range(n_samples):
        t = i / sr
        beat_env = 0.8 if (t % 0.5) < 0.08 else 0.12
        val = int(beat_env * 16000 * math.sin(2.0 * math.pi * freq_hz * t))
        frames.extend(struct.pack("<h", max(-32767, min(32767, val))))
    with wave.open(str(path), "wb") as wf:
        wf.setnchannels(1)
        wf.setsampwidth(2)
        wf.setframerate(sr)
        wf.writeframes(bytes(frames))


def _make_solid_mp4(ffmpeg_bin: Path, out_path: Path, *, color: str = "red", size: str = "360x640", dur: float = 4.0) -> None:
    out_path.parent.mkdir(parents=True, exist_ok=True)
    subprocess.run(
        [
            str(ffmpeg_bin),
            "-y",
            "-f",
            "lavfi",
            "-i",
            f"color=c={color}:s={size}:r=30:d={dur}",
            "-f",
            "lavfi",
            "-i",
            f"anullsrc=r=48000:cl=mono:d={dur}",
            "-c:v",
            "libx264",
            "-preset",
            "ultrafast",
            "-c:a",
            "aac",
            str(out_path),
        ],
        check=True,
        capture_output=True,
    )


def test_a1_word_boundary_reconciliation_and_same_cut_dedup() -> None:
    """Recover clipped sentence start/end words ('up.', 'grow.', 'As', 'I') and dedup overlapping seg words."""
    segments = [
        TranscriptSegment(
            id=2,
            clip_id="raw_001",
            start=8.46,
            end=10.84,
            text="new problems come up.",
            words=[
                WordTimestamp(word="new", start=8.50, end=8.70),
                WordTimestamp(word="problems", start=8.72, end=9.12),
                WordTimestamp(word="come", start=10.36, end=10.62),
            ],
        ),
        TranscriptSegment(
            id=4,
            clip_id="raw_001",
            start=17.44,
            end=19.78,
            text="But also it helps you grow.",
            words=[
                WordTimestamp(word="But", start=17.46, end=17.64),
                WordTimestamp(word="also", start=17.66, end=17.90),
                WordTimestamp(word="it", start=17.92, end=18.08),
                WordTimestamp(word="helps", start=18.10, end=18.50),
                WordTimestamp(word="you", start=19.38, end=19.52),
            ],
        ),
        TranscriptSegment(
            id=9,
            clip_id="raw_001",
            start=32.90,
            end=34.50,
            text="As I said earlier.",
            words=[
                WordTimestamp(word="I", start=33.18, end=33.28),
                WordTimestamp(word="said", start=33.30, end=33.60),
                WordTimestamp(word="earlier.", start=33.62, end=34.45),
            ],
        ),
        TranscriptSegment(
            id=10,
            clip_id="raw_001",
            start=39.24,
            end=43.26,
            text="I really hope you learn and grow.",
            words=[
                WordTimestamp(word="really", start=39.42, end=39.70),
                WordTimestamp(word="hope", start=39.72, end=40.00),
                WordTimestamp(word="you", start=40.02, end=40.20),
                WordTimestamp(word="learn", start=40.22, end=40.60),
                WordTimestamp(word="and", start=42.78, end=42.88),
                WordTimestamp(word="grow.", start=42.90, end=43.64),
            ],
        ),
        # Overlapping Whisper tail repeat inside next segment (mimics raw S10/S11 grow.@38.10 duplicate)
        TranscriptSegment(
            id=11,
            clip_id="raw_001",
            start=43.26,
            end=44.50,
            text="grow. Thank you",
            words=[
                WordTimestamp(word="grow.", start=42.90, end=43.64),
                WordTimestamp(word="Thank", start=43.70, end=44.00),
                WordTimestamp(word="you", start=44.02, end=44.40),
            ],
        ),
    ]

    reconciled = captions.reconcile_transcript_boundary_words(segments)
    s2_words = [w.word for w in reconciled[0].words]
    s4_words = [w.word for w in reconciled[1].words]
    s9_words = [w.word for w in reconciled[2].words]
    s10_words = [w.word for w in reconciled[3].words]
    assert s2_words[-1] == "up."
    assert s4_words[-1] == "grow."
    assert s9_words[0] == "As"
    assert s10_words[0] == "I"

    # Clipped cuts must trigger missing_boundary_words findings
    clipped_bp = EditBlueprint(
        project_slug="a1-clip",
        target_format="format_1_shorts",
        mentor_council=["hayden-hillier-smith"],
        lead_editor="hayden-hillier-smith",
        cuts=[
            EditCut(clip_id="raw_001", source_start=8.46, source_end=10.66),
            EditCut(clip_id="raw_001", source_start=17.44, source_end=19.56),
            EditCut(clip_id="raw_001", source_start=33.14, source_end=34.50),
            EditCut(clip_id="raw_001", source_start=39.35, source_end=44.50),
        ],
    )
    audit_bad = workflow_gates.audit_sentence_boundary_words(clipped_bp, reconciled)
    missing_tokens = {row["word"].lower().rstrip(".!?") for row in audit_bad["missing_boundary_words"]}
    assert {"up", "grow", "as", "i"}.issubset(missing_tokens)

    # Padded word-boundary cuts must pass cleanly with zero duplicates
    clean_bp = EditBlueprint(
        project_slug="a1-clean",
        target_format="format_1_shorts",
        mentor_council=["hayden-hillier-smith"],
        lead_editor="hayden-hillier-smith",
        cuts=[
            EditCut(clip_id="raw_001", source_start=8.46, source_end=10.92),
            EditCut(clip_id="raw_001", source_start=17.44, source_end=20.05),
            EditCut(clip_id="raw_001", source_start=32.88, source_end=34.50),
            EditCut(clip_id="raw_001", source_start=39.20, source_end=44.50),
        ],
    )
    audit_ok = workflow_gates.audit_sentence_boundary_words(clean_bp, reconciled)
    assert audit_ok["missing_boundary_words"] == []

    remapped = captions.time_remap(reconciled, clean_bp.cuts)
    s10_s11_grow_hits = [w for w in remapped if w.out_start > 9.0 and w.word.lower().startswith("grow")]
    assert len(s10_s11_grow_hits) == 1, f"Expected single S10/S11 grow. hit, got {s10_s11_grow_hits}"

    dup_audit = review.audit_duplicated_adjacent_words(clean_bp, reconciled)
    assert dup_audit["passed"] is True
    assert dup_audit["duplicates"] == []

    # Whisper cross-segment tail leaks ("I" on S11 ending at S12 wish.start, "you." on S13 before "See")
    leak_segs = [
        TranscriptSegment(
            id=11,
            clip_id="raw_001",
            start=43.26,
            end=49.26,
            text="future growth.",
            words=[
                WordTimestamp(word="future", start=44.00, end=48.30),
                WordTimestamp(word="growth.", start=48.30, end=48.76),
                WordTimestamp(word="I", start=48.76, end=49.58),
            ],
        ),
        TranscriptSegment(
            id=12,
            clip_id="raw_001",
            start=49.26,
            end=51.26,
            text="I wish the same for all of you.",
            words=[
                WordTimestamp(word="wish", start=49.58, end=50.08),
                WordTimestamp(word="all", start=50.88, end=51.10),
                WordTimestamp(word="of", start=51.10, end=51.26),
            ],
        ),
        TranscriptSegment(
            id=13,
            clip_id="raw_001",
            start=51.26,
            end=54.26,
            text="See you next.",
            words=[
                WordTimestamp(word="you.", start=51.26, end=51.74),
                WordTimestamp(word="See", start=52.10, end=52.50),
                WordTimestamp(word="you", start=52.52, end=52.80),
                WordTimestamp(word="next.", start=52.82, end=53.50),
            ],
        ),
    ]
    rec_leak = captions.reconcile_transcript_boundary_words(leak_segs)
    leak_bp = EditBlueprint(
        project_slug="a1-leak",
        target_format="format_1_shorts",
        mentor_council=["hayden-hillier-smith"],
        lead_editor="hayden-hillier-smith",
        cuts=[
            EditCut(clip_id="raw_001", source_start=43.26, source_end=51.78),
            EditCut(clip_id="raw_001", source_start=52.06, source_end=54.00),
        ],
    )
    leak_remapped = [w.word.lower() for w in captions.time_remap(rec_leak, leak_bp.cuts)]
    assert [a for a, b in zip(leak_remapped, leak_remapped[1:], strict=False) if a == b] == []


def test_a2_default_audio_mode_bake_and_header_bpm_ducking_loudnorm(tmp_path: Path) -> None:
    """Autopilot & CLI default audio_mode to 'bake'; storyboard header shows track, BPM, ducking & loudness."""
    import inspect

    parser = cli.build_parser()
    ns_def = parser.parse_args(["autopilot", "--project", "p", "--raw", "r.mp4"])
    assert ns_def.audio_mode == "bake"
    ns_in_app = parser.parse_args(["autopilot", "--project", "p", "--raw", "r.mp4", "--audio-mode", "in_app"])
    assert ns_in_app.audio_mode == "in_app"
    ns_both = parser.parse_args(["autopilot", "--project", "p", "--raw", "r.mp4", "--audio-mode", "both"])
    assert ns_both.audio_mode == "both"

    sig = inspect.signature(autopilot.run_autopilot)
    assert sig.parameters["audio_mode"].default == "bake"

    cfg = _iso_cfg(tmp_path)
    proj = cfg.projects_root / "a2-hdr"
    (proj / "01_input" / "raw").mkdir(parents=True, exist_ok=True)
    (proj / "01_input" / "audio").mkdir(parents=True, exist_ok=True)
    (proj / "02_index").mkdir(parents=True, exist_ok=True)
    (proj / "03_blueprint").mkdir(parents=True, exist_ok=True)

    music_wav = proj / "01_input" / "audio" / "focus_beat.wav"
    _write_test_wav(music_wav, duration_sec=3.0)

    manifest = ProjectManifest(
        project_slug="a2-hdr",
        target_format="format_1_shorts",
        items=[
            MediaItem(
                clip_id="raw_001",
                category="raw",
                media_kind="video",
                orig_filename="raw_001.mp4",
                relative_path="01_input/raw/raw_001.mp4",
                width=576,
                height=1024,
                duration_sec=4.0,
            ),
            MediaItem(
                clip_id="aud_001",
                category="audio",
                media_kind="audio",
                orig_filename="focus_beat.wav",
                relative_path="01_input/audio/focus_beat.wav",
                duration_sec=3.0,
            ),
        ],
    )
    bp = EditBlueprint(
        project_slug="a2-hdr",
        target_format="format_1_shorts",
        mentor_council=["hayden-hillier-smith"],
        lead_editor="hayden-hillier-smith",
        cuts=[EditCut(clip_id="raw_001", source_start=0.0, source_end=4.0)],
        music_track=str(music_wav),
        audio_mode="bake",
        music_duck_db=-19.0,
    )
    sb = render_storyboard_html(proj, blueprint=bp, manifest=manifest, cfg=cfg)
    html_txt = Path(sb["html_path"]).read_text(encoding="utf-8")
    md_txt = Path(sb["md_path"]).read_text(encoding="utf-8")

    assert "focus_beat.wav" in html_txt
    assert "bake" in html_txt.lower()
    assert "bpm" in html_txt.lower()
    assert "-19.0" in html_txt or "-19" in html_txt
    assert "-14.0 lufs" in html_txt.lower()
    assert "-14.0 lufs" in md_txt.lower()
    assert "cleared" not in html_txt.lower()


def test_a3_broll_unlimited_duration_3frame_relevance_and_info_notes(tmp_path: Path) -> None:
    """Allow B-roll > 20s and chained clips, 3-frame scoring with metadata fallback, and hold checks as info_notes."""
    cfg = _iso_cfg(tmp_path)
    proj = cfg.projects_root / "a3-broll"
    (proj / "01_input" / "raw").mkdir(parents=True, exist_ok=True)
    (proj / "01_input" / "stock_broll").mkdir(parents=True, exist_ok=True)
    (proj / "02_index").mkdir(parents=True, exist_ok=True)
    (proj / "03_blueprint").mkdir(parents=True, exist_ok=True)

    # Long B-roll > 20s must validate cleanly in schema
    long_broll = BrollOverlay(clip_id="stock_001", timeline_start=0.0, duration=28.0, placement="fullscreen")
    assert long_broll.duration == 28.0

    # Create sample frame PNGs to score without needing live FFmpeg for scoring unit test
    frames: list[Path] = []
    for i in range(3):
        fp = proj / "temp" / f"f_{i}.png"
        fp.parent.mkdir(parents=True, exist_ok=True)
        Image.new("RGB", (128, 128), (15, 25, 45)).save(fp)
        frames.append(fp)

    good_item = MediaItem(
        clip_id="stock_001",
        category="broll_stock",
        media_kind="video",
        orig_filename="software_engineer_coding_terminal.mp4",
        relative_path="01_input/stock_broll/stock_001.mp4",
        duration_sec=16.0,
        scope_notes="developer writing python software code in terminal ide",
    )
    bad_item = MediaItem(
        clip_id="stock_002",
        category="broll_stock",
        media_kind="video",
        orig_filename="cooking_pasta_kitchen.mp4",
        relative_path="01_input/stock_broll/stock_002.mp4",
        duration_sec=16.0,
        scope_notes="boiling spaghetti in a kitchen pot",
    )

    manifest = ProjectManifest(
        project_slug="a3-broll",
        target_format="format_1_shorts",
        items=[
            MediaItem(
                clip_id="raw_001",
                category="raw",
                media_kind="video",
                orig_filename="raw_001.mp4",
                relative_path="01_input/raw/raw_001.mp4",
                width=576,
                height=1024,
                duration_sec=32.0,
            ),
            good_item,
            bad_item,
        ],
    )

    # 1) Vision LLM mocked 3-frame scoring path
    mock_calls: list[list[str]] = []

    def _fake_vision(role: str, *, prompt: str = "", image_paths=None, **kwargs):
        if role == "vision":
            mock_calls.append([str(p) for p in (image_paths or [])])
            if "Score EVERY B-roll clip" in prompt:
                return {
                    "ok": True,
                    "text": json.dumps(
                        {
                            "results": [
                                {"index": 0, "score": 0.91, "relevant": True, "reason": "Shows software engineer coding and debugging"},
                                {"index": 2, "score": 0.18, "relevant": False, "reason": "Cooking pot unrelated to software debugging"},
                            ]
                        }
                    ),
                    "provider": "mock",
                    "model": "mock-v",
                }
            if "boiling spaghetti" in prompt or "stock_002" in prompt:
                return {"ok": True, "text": json.dumps({"score": 0.18, "relevant": False, "reason": "Cooking pot unrelated to software debugging"}), "provider": "mock", "model": "mock-v"}
            return {"ok": True, "text": json.dumps({"score": 0.91, "relevant": True, "reason": "Shows software engineer coding and debugging"}), "provider": "mock", "model": "mock-v"}
        return {"ok": False, "text": "{}"}

    bp = EditBlueprint(
        project_slug="a3-broll",
        target_format="format_1_shorts",
        mentor_council=["hayden-hillier-smith"],
        lead_editor="hayden-hillier-smith",
        cuts=[EditCut(clip_id="raw_001", source_start=0.0, source_end=30.0)],
        brolls=[
            BrollOverlay(clip_id="stock_001", timeline_start=0.0, duration=15.0, placement="fullscreen"),
            BrollOverlay(clip_id="stock_001", timeline_start=15.0, duration=13.0, source_start=1.0, placement="fullscreen"),
            BrollOverlay(clip_id="stock_002", timeline_start=28.0, duration=2.0, placement="fullscreen"),
        ],
    )
    canon_rows = [{"cut_idx": 1, "start": 0.0, "end": 30.0, "spoken": "When software bugs come up you debug in your terminal."}]

    with (
        patch("tools.video_editor.broll_sourcing._extract_broll_sample_frames", return_value=frames),
        patch("tools.video_editor.llm_router.get_role_candidates", return_value=[{"provider": "mock", "model": "mock-v"}]),
        patch("tools.video_editor.llm_router.call_role", side_effect=_fake_vision),
    ):
        scored_bp, rel_report = broll_sourcing.audit_and_score_blueprint_brolls(
            bp, manifest, canon_rows, proj, cfg, local_only=False
        )

    assert len(mock_calls) == 1  # Batched 1 vision call for uncached clips (cached on 2nd stock_001)
    assert len(scored_bp.brolls) == 2  # Two chained stock_001 clips kept; irrelevant stock_002 rejected!
    assert len(rel_report["rejected"]) == 1
    assert rel_report["rejected"][0]["clip_id"] == "stock_002"
    assert (proj / "03_blueprint" / "broll_relevance.json").is_file()

    # 2) Offline keyword metadata fallback when local_only=True (without cache) -> explicitly UNVERIFIED & never deletes (Phase 1.6b.2 #1)
    (proj / "03_blueprint" / "judge_cache.json").unlink(missing_ok=True)
    with patch("tools.video_editor.broll_sourcing._extract_broll_sample_frames", return_value=frames):
        scored_off, off_rep = broll_sourcing.audit_and_score_blueprint_brolls(
            bp, manifest, canon_rows, proj, cfg, local_only=True
        )
    assert len(scored_off.brolls) == 3
    assert off_rep["rejected"] == []
    assert off_rep["unverified_count"] == 3
    assert all(k["status"] == "unverified" and k["relevant"] is False for k in off_rep["kept"])

    # 3) validate_creative_gates turns VISUAL_HOLD_TOO_LONG & LOW_SPEAKER_VISIBILITY into info_notes when visuals are relevant
    gates = validate_creative_gates(scored_bp, manifest, proj, [])
    codes_warn_block = {
        str(x).split(":", 1)[0]
        for x in (gates.get("errors", []) + gates.get("warnings", []))
    }
    codes_info = {str(x).split(":", 1)[0] for x in gates.get("info_notes", [])}
    assert "VISUAL_HOLD_TOO_LONG" not in codes_warn_block
    assert "LOW_SPEAKER_VISIBILITY" not in codes_warn_block
    assert "VISUAL_HOLD_TOO_LONG" in codes_info or "LOW_SPEAKER_VISIBILITY" in codes_info


def test_a4_card_pop_llm_judge_regen_and_ungrounded_stat_guard(tmp_path: Path) -> None:
    """Low-score or verbose card copy regenerates once; ungrounded stats/entities add non-blocking warning."""
    cfg = _iso_cfg(tmp_path)
    proj = cfg.projects_root / "a4-cards"
    (proj / "02_index").mkdir(parents=True, exist_ok=True)
    (proj / "03_blueprint").mkdir(parents=True, exist_ok=True)
    (proj / "02_index" / "VIDEO_BRIEF.md").write_text(
        "# Video Brief\n\nTopic: Debugging real engineering issues on live projects.\n",
        encoding="utf-8",
    )

    bp = EditBlueprint(
        project_slug="a4-cards",
        target_format="format_1_shorts",
        mentor_council=["hayden-hillier-smith"],
        lead_editor="hayden-hillier-smith",
        cuts=[EditCut(clip_id="raw_001", source_start=0.0, source_end=15.0)],
        motion_cards=[
            MotionOverlay(
                template="title_card",
                timeline_start=2.0,
                duration=2.5,
                headline="THIS CARD HAS FAR TOO MANY VERBOSE WORDS FOR HOOK",
                subtext="And it says 97% of engineers at OpenAI fail this step every week",
            )
        ],
        keyword_pops=[
            KeywordPopOverlay(
                small_line="LIVE DEMO",
                accent_line="BUILD NOW",
                timeline_start=8.0,
                duration=1.6,
            )
        ],
    )
    canon_rows = [
        {"cut_idx": 1, "start": 0.0, "end": 15.0, "purpose": "HOOK", "spoken": "When real bugs come up you solve them and grow."},
    ]

    llm_calls: list[str] = []

    def _fake_card_llm(role: str, *, prompt: str = "", **kwargs):
        llm_calls.append(prompt)
        if "regenerate" in prompt.lower() or "rewrite" in prompt.lower():
            return {
                "ok": True,
                "text": json.dumps({
                    "headline": "REAL BUGS TEST YOU",
                    "subtext": "Build through live failures",
                }),
                "provider": "mock",
                "model": "mock-text",
            }
        if "THIS CARD HAS FAR TOO MANY" in prompt:
            return {
                "ok": True,
                "text": json.dumps({
                    "score": 0.42,
                    "fit_meaning": 0.6,
                    "fit_purpose": 0.5,
                    "punchy": False,
                    "reason": "Headline exceeds 4 words and subtext invents 97% / OpenAI",
                }),
                "provider": "mock",
                "model": "mock-text",
            }
        return {
            "ok": True,
            "text": json.dumps({
                "score": 0.90,
                "fit_meaning": 0.9,
                "fit_purpose": 0.9,
                "punchy": True,
                "reason": "Tight, aligned with hook & beat purpose",
            }),
            "provider": "mock",
            "model": "mock-text",
        }

    with (
        patch("tools.video_editor.llm_router.get_role_candidates", return_value=[{"provider": "mock", "model": "mock-text"}]),
        patch("tools.video_editor.llm_router.call_role", side_effect=_fake_card_llm),
    ):
        updated_bp, reviews = workflow_gates.judge_and_refine_card_copy(
            bp, canon_rows, proj, cfg, local_only=False
        )

    assert len(updated_bp.motion_cards[0].headline.split()) <= 4
    assert len(updated_bp.motion_cards[0].subtext.split()) <= 7
    assert any(r.get("regenerated") for r in reviews.get("reviews", []))
    assert (proj / "03_blueprint" / "card_fit_reviews.json").is_file()

    # Ungrounded token test: if an ungrounded stat/entity survives in a card, warn without blocking
    stat_bp = EditBlueprint(
        project_slug="a4-stat",
        target_format="format_1_shorts",
        mentor_council=["hayden-hillier-smith"],
        lead_editor="hayden-hillier-smith",
        cuts=[EditCut(clip_id="raw_001", source_start=0.0, source_end=15.0)],
        motion_cards=[
            MotionOverlay(
                template="stat_card",
                timeline_start=2.0,
                duration=2.5,
                headline="99% FASTER BUGS",
                subtext="Trusted by Microsoft engineers",
            )
        ],
    )
    _, stat_reviews = workflow_gates.judge_and_refine_card_copy(stat_bp, canon_rows, proj, cfg, local_only=True)
    assert stat_reviews.get("ungrounded_warnings"), "Expected non-blocking ungrounded stat/brand note"

    manifest = ProjectManifest(
        project_slug="a4-stat",
        target_format="format_1_shorts",
        items=[
            MediaItem(
                clip_id="raw_001",
                category="raw",
                media_kind="video",
                orig_filename="raw_001.mp4",
                relative_path="01_input/raw/raw_001.mp4",
                duration_sec=15.0,
            )
        ],
    )
    sb = render_storyboard_html(proj, blueprint=stat_bp, manifest=manifest, cfg=cfg)
    html_txt = Path(sb["html_path"]).read_text(encoding="utf-8")
    assert "warn-box" in html_txt
    assert "99%" in html_txt or "ungrounded" in html_txt.lower()


def test_a5_overlay_collision_proof_priority_pop_duration_and_card_spacing() -> None:
    """PROOF beats keep subject-highlighting effect; pops enforce >=1.2s; cards target >=10s gap or log reason."""
    bp = EditBlueprint(
        project_slug="a5-col",
        target_format="format_1_shorts",
        mentor_council=["hayden-hillier-smith"],
        lead_editor="hayden-hillier-smith",
        cuts=[
            EditCut(clip_id="raw_001", source_start=0.0, source_end=10.0),
            EditCut(clip_id="raw_001", source_start=10.0, source_end=22.0),
        ],
        motion_cards=[
            MotionOverlay(template="title_card", timeline_start=5.0, duration=2.0, headline="CARD ONE"),
            MotionOverlay(template="callout", timeline_start=11.0, duration=2.0, headline="CONFLICT CARD"),
        ],
        keyword_pops=[
            KeywordPopOverlay(small_line="LIVE", accent_line="SETUP", timeline_start=11.5, duration=0.65),
            KeywordPopOverlay(small_line="END", accent_line="NOW", timeline_start=19.0, duration=0.75),
        ],
        effects=[
            EffectChoice(effect_name="glass_widgets", anchor_word="setup", timeline_at=10.5, duration=4.5, rationale="Highlight screen proof"),
        ],
    )
    canon_rows = [
        {"cut_idx": 1, "start": 0.0, "end": 10.0, "purpose": "HOOK", "spoken": "Start hook line here"},
        {"cut_idx": 2, "start": 10.0, "end": 22.0, "purpose": "PROOF", "spoken": "Look at our live client setup right here"},
    ]

    clean_bp, audit = workflow_gates.resolve_overlay_collisions(bp, canon_rows)

    # PROOF beat must preserve glass_widgets effect
    assert any(e.effect_name == "glass_widgets" for e in clean_bp.effects)

    # Any surviving overlay in the same screen area must NOT overlap glass_widgets [10.5, 15.0]
    gw = next(e for e in clean_bp.effects if e.effect_name == "glass_widgets")
    gw_lo, gw_hi = gw.timeline_at, gw.timeline_at + gw.duration
    for kp in clean_bp.keyword_pops:
        assert kp.duration >= 1.2
        k_lo, k_hi = kp.timeline_start, kp.timeline_start + kp.duration
        assert min(k_hi, gw_hi) <= max(k_lo, gw_lo) + 1e-3, f"KeywordPop still overlaps PROOF effect: {kp}"

    for mc in clean_bp.motion_cards:
        m_lo, m_hi = mc.timeline_start, mc.timeline_start + mc.duration
        assert min(m_hi, gw_hi) <= max(m_lo, gw_lo) + 1e-3, f"MotionCard still overlaps PROOF effect: {mc}"

    # Verify audit log captures actions & card spacing notes
    assert audit["actions"]
    if len(clean_bp.motion_cards) >= 2:
        gap = clean_bp.motion_cards[1].timeline_start - clean_bp.motion_cards[0].timeline_start
        assert gap >= 10.0 or audit["spacing_notes"]


def test_a6_mockup_composites_broll_first_frame_card_still_and_hides_burned_badge(tmp_path: Path) -> None:
    """Fullscreen B-roll mockup shows stock first frame, hides [RAW BURNED CAPTIONS KEPT], and composites card still."""
    cfg = _iso_cfg(tmp_path)
    if not cfg.ffmpeg_bin:
        pytest.skip("FFmpeg unavailable")

    proj = cfg.projects_root / "a6-mock"
    (proj / "01_input" / "raw").mkdir(parents=True, exist_ok=True)
    (proj / "01_input" / "stock_broll").mkdir(parents=True, exist_ok=True)
    (proj / "02_index").mkdir(parents=True, exist_ok=True)
    (proj / "03_blueprint").mkdir(parents=True, exist_ok=True)

    raw_mp4 = proj / "01_input" / "raw" / "raw_001.mp4"
    stock_mp4 = proj / "01_input" / "stock_broll" / "stock_001.mp4"
    _make_solid_mp4(cfg.ffmpeg_bin, raw_mp4, color="red", size="360x640", dur=5.0)
    _make_solid_mp4(cfg.ffmpeg_bin, stock_mp4, color="lime", size="360x640", dur=4.0)

    manifest = ProjectManifest(
        project_slug="a6-mock",
        target_format="format_1_shorts",
        items=[
            MediaItem(
                clip_id="raw_001",
                category="raw",
                media_kind="video",
                orig_filename="raw_001.mp4",
                relative_path="01_input/raw/raw_001.mp4",
                width=360,
                height=640,
                duration_sec=5.0,
            ),
            MediaItem(
                clip_id="stock_001",
                category="broll_stock",
                media_kind="video",
                orig_filename="stock_001.mp4",
                relative_path="01_input/stock_broll/stock_001.mp4",
                width=360,
                height=640,
                duration_sec=4.0,
            ),
        ],
    )
    bp = EditBlueprint(
        project_slug="a6-mock",
        target_format="format_1_shorts",
        mentor_council=["hayden-hillier-smith"],
        lead_editor="hayden-hillier-smith",
        cover_burned_captions=False,
        cuts=[EditCut(clip_id="raw_001", source_start=0.0, source_end=4.0)],
        brolls=[BrollOverlay(clip_id="stock_001", timeline_start=0.0, duration=4.0, placement="fullscreen")],
        motion_cards=[MotionOverlay(template="title_card", timeline_start=0.5, duration=3.0, headline="ACTUAL STILL")],
    )
    sb = render_storyboard_html(proj, blueprint=bp, manifest=manifest, cfg=cfg)
    html_txt = Path(sb["html_path"]).read_text(encoding="utf-8")

    # No burned caption badge below opaque fullscreen B-roll
    assert "RAW BURNED CAPTIONS KEPT" not in html_txt.split("</header>")[-1]

    # Decode embedded composition mockup (2nd image in panel; 1st is raw frame) and inspect green stock channel
    imgs = re.findall(r"data:image/(?:jpeg|png);base64,([A-Za-z0-9+/=]+)", html_txt)
    assert len(imgs) >= 2
    im = Image.open(io.BytesIO(base64.b64decode(imgs[1]))).convert("RGB")
    edge_px = im.getpixel((10, im.height // 2))
    assert edge_px[1] > edge_px[0] + 60, f"Expected green stock frame pixel, got {edge_px}"
    # Actual card still PNG should be saved under 03_blueprint/card_previews/
    previews = list((proj / "03_blueprint" / "card_previews").glob("*.png"))
    assert previews, "Expected rendered card preview still PNG in 03_blueprint/card_previews/"


def test_a7_revise_apply_cli_single_draft_and_backup_housekeeping(tmp_path: Path) -> None:
    """cli revise --apply mutates blueprint cleanly, removes stray draft/backup files, regenerates unapproved storyboard."""
    cfg = _iso_cfg(tmp_path)
    proj = cfg.projects_root / "a7-rev"
    (proj / "01_input" / "raw").mkdir(parents=True, exist_ok=True)
    (proj / "02_index").mkdir(parents=True, exist_ok=True)
    (proj / "03_blueprint").mkdir(parents=True, exist_ok=True)

    manifest = ProjectManifest(
        project_slug="a7-rev",
        target_format="format_1_shorts",
        items=[
            MediaItem(
                clip_id="raw_001",
                category="raw",
                media_kind="video",
                orig_filename="raw_001.mp4",
                relative_path="01_input/raw/raw_001.mp4",
                width=576,
                height=1024,
                duration_sec=12.0,
            )
        ],
    )
    (proj / "02_index" / "manifest.json").write_text(manifest.model_dump_json(indent=2), encoding="utf-8")

    init_bp = EditBlueprint(
        project_slug="a7-rev",
        target_format="format_1_shorts",
        mentor_council=["hayden-hillier-smith"],
        lead_editor="hayden-hillier-smith",
        audio_mode="in_app",
        cuts=[EditCut(clip_id="raw_001", source_start=0.5, source_end=5.0)],
    )
    (proj / "03_blueprint" / "edit_blueprint.json").write_text(init_bp.model_dump_json(indent=2), encoding="utf-8")
    # Stray draft & backup files that Phase 1.6a A7 must clean up
    (proj / "03_blueprint" / "edit_blueprint_draft.json").write_text(init_bp.model_dump_json(indent=2), encoding="utf-8")
    (proj / "03_blueprint" / "edit_blueprint_draft_745ff4.json").write_text("{}", encoding="utf-8")
    (proj / "03_blueprint" / "edit_blueprint.draft_1.json").write_text("{}", encoding="utf-8")
    (proj / "03_blueprint" / "edit_blueprint.draft.json").write_text("{}", encoding="utf-8")
    (proj / "03_blueprint" / "edit_blueprint_pre_hook_rev.json").write_text("{}", encoding="utf-8")
    (proj / "03_blueprint" / "storyboard.approved").write_text("stale", encoding="utf-8")

    ops_path = tmp_path / "ops.json"
    ops_path.write_text(
        json.dumps(
            {
                "set_audio_mode": "bake",
                "set_cut_bounds": [{"cut_index": 0, "source_start": 0.2, "source_end": 5.4}],
                "add_motion_cards": [
                    {
                        "template": "title_card",
                        "timeline_start": 0.4,
                        "duration": 2.2,
                        "headline": "CLEAN HOOK",
                        "subtext": "Built via revise apply",
                    }
                ],
            },
            indent=2,
        ),
        encoding="utf-8",
    )

    with patch("tools.video_editor.cli.load_config", return_value=cfg):
        rc = cli.main(["revise", "--project", "a7-rev", "--apply", str(ops_path), "--no-render"])
    assert rc == 0

    bp_dir = proj / "03_blueprint"
    updated = EditBlueprint.model_validate_json((bp_dir / "edit_blueprint.json").read_text(encoding="utf-8"))
    assert updated.audio_mode == "bake"
    assert updated.cuts[0].source_start == pytest.approx(0.2)
    assert updated.cuts[0].source_end == pytest.approx(5.4)
    assert len(updated.motion_cards) == 1

    # Housekeeping assertions
    assert not (bp_dir / "edit_blueprint_draft_745ff4.json").exists()
    assert not (bp_dir / "edit_blueprint.draft_1.json").exists()
    assert not (bp_dir / "edit_blueprint.draft.json").exists()
    assert not (bp_dir / "edit_blueprint_pre_hook_rev.json").exists()
    assert (bp_dir / "edit_blueprint_draft.json").is_file()
    assert (bp_dir / "edit_blueprint_pre_revision.json").is_file()
    assert not (bp_dir / "storyboard.approved").exists()
    assert (bp_dir / "storyboard.md").is_file()
    assert (bp_dir / "storyboard.html").is_file()
