"""Stage 0d regression tests: single fixed caption y, zero fragmentation, and face-box scaling."""

from __future__ import annotations

import re
from pathlib import Path

from tools.video_editor.captions import (
    _CAPTION_FUNCTION_WORDS,
    RemappedWord,
    _candidate_lanes_for_layout,
    _chunk_phrase_words,
    generate_ass_subtitles,
)
from tools.video_editor.face_detector import expand_protected_face_box
from tools.video_editor.review import audit_caption_fragmentation
from tools.video_editor.schemas import BrandKitConfig, BrollOverlay, EditBlueprint, EditCut


def test_fixed_caption_y_identical_for_speaker_and_broll(tmp_path: Path) -> None:
    for w, h in ((540, 960), (1080, 1920)):
        c_spk = _candidate_lanes_for_layout("full-frame", None, [], 60.0, w, h)
        c_bro = _candidate_lanes_for_layout("fullscreen", None, [], 60.0, w, h)
        assert c_spk[0][0] == "full_below_lower"
        assert c_bro[0][0] == "broll_below_panel"
        assert c_spk[0][1] == c_bro[0][1], f"y mismatch at {w}x{h}: {c_spk[0][1]} vs {c_bro[0][1]}"

    # Also verify via generate_ass_subtitles across a speaker cut + fullscreen B-roll
    words = [
        RemappedWord(word="You", out_start=0.1, out_end=0.4),
        RemappedWord(word="think", out_start=0.4, out_end=0.7),
        RemappedWord(word="that", out_start=0.7, out_end=1.0),
        RemappedWord(word="you", out_start=1.0, out_end=1.3),
        RemappedWord(word="know", out_start=1.3, out_end=1.7),
        RemappedWord(word="everything.", out_start=1.7, out_end=2.2),
        RemappedWord(word="New", out_start=2.3, out_end=2.6),
        RemappedWord(word="problems", out_start=2.6, out_end=3.0),
        RemappedWord(word="come", out_start=3.0, out_end=3.4),
        RemappedWord(word="up.", out_start=3.4, out_end=3.8),
    ]
    bp = EditBlueprint(
        project_slug="stage0d-test",
        target_format="format_1_shorts",
        mentor_council=["hayden-hillier-smith"],
        lead_editor="hayden-hillier-smith",
        width=540,
        height=960,
        cuts=[EditCut(clip_id="raw_001", source_start=0.0, source_end=4.0)],
        brolls=[BrollOverlay(clip_id="stock_001", query="coding", timeline_start=2.2, duration=1.8, placement="fullscreen")],
    )
    ass_p = tmp_path / "captions.ass"
    lanes_csv = tmp_path / "CAPTION_LANES.csv"
    generate_ass_subtitles(
        words,
        ass_p,
        width=540,
        height=960,
        style_name="clean_minimal",
        brand_kit=BrandKitConfig(),
        blueprint=bp,
        face_tracks_by_clip={"raw_001": {"width": 576, "height": 1024, "samples": [{"t": 0.5, "status": "ok", "box": [200, 320, 180, 240]}]}},
        caption_lanes_csv=lanes_csv,
    )
    txt = ass_p.read_text(encoding="utf-8")
    ys = set(re.findall(r"\\pos\(\d+,(\d+)\)", txt))
    assert len(ys) == 1, f"Expected exactly 1 fixed y across speaker & B-roll, got {ys}"


def test_fragmentation_zero_and_sentence_boundaries(tmp_path: Path) -> None:
    # Exact phrases from Stage 0d prompt
    raw_seq = [
        ("you", 0.0, 0.25),
        ("wonder", 0.25, 0.65),
        ("if", 0.65, 0.85),
        ("you", 0.85, 1.10),
        ("are", 1.10, 1.35),
        ("capable.", 1.35, 1.90),
        ("This", 2.00, 2.25),
        ("is", 2.25, 2.45),
        ("my", 2.45, 2.70),
        ("setup.", 2.70, 3.15),
        ("I", 3.25, 3.40),
        ("am", 3.40, 3.65),
        ("helping", 3.65, 4.00),
        ("me", 4.00, 4.20),
        ("grow.", 4.20, 4.65),
        ("I", 4.75, 4.90),
        ("am", 4.90, 5.10),
        ("looking", 5.10, 5.34),
        ("forward", 5.34, 5.75),
        ("for", 5.75, 5.95),
        ("growth.", 5.95, 6.55),
    ]
    words = [RemappedWord(word=w, out_start=s, out_end=e) for w, s, e in raw_seq]
    chunks = _chunk_phrase_words(words, min_words=2, max_words=5)
    phrases = [" ".join(w.word for w in ch) for ch in chunks]

    for ch, ph in zip(chunks, phrases, strict=True):
        # Never cross a sentence boundary
        for w in ch[:-1]:
            assert not w.word.strip().endswith((".", "!", "?")), f"Crossed sentence boundary in {ph!r}"
        # Never end on a function word
        last_raw = ch[-1].word.strip()
        if not last_raw.endswith((".", "!", "?")):
            last_tok = re.sub(r"[^\w]+", "", last_raw.lower())
            assert last_tok not in _CAPTION_FUNCTION_WORDS, f"Ended on function word in {ph!r}"
        # 2-5 words and >= 0.80s
        assert 2 <= len(ch) <= 5, f"Word count {len(ch)} out of 2..5 in {ph!r}"
        assert (ch[-1].out_end - ch[0].out_start) >= 0.79, f"Chunk too short ({ch[-1].out_end - ch[0].out_start:.2f}s): {ph!r}"

    ass_p = tmp_path / "frag.ass"
    generate_ass_subtitles(words, ass_p, width=540, height=960, style_name="clean_minimal")
    res = audit_caption_fragmentation(
        ass_p,
        EditBlueprint(
            project_slug="f",
            target_format="format_1_shorts",
            mentor_council=["hayden-hillier-smith"],
            lead_editor="hayden-hillier-smith",
            width=540,
            height=960,
            cuts=[EditCut(clip_id="raw_001", source_start=0.0, source_end=6.6)],
        ),
    )
    assert res["fragment_count"] == 0, f"Expected 0 fragments, got {res}"


def test_protected_face_box_resolution_invariant() -> None:
    # 540x960 vs 1080x1920 equivalent face box should yield identical normalized bounds
    b540 = expand_protected_face_box(200, 300, 220, 300, 540, 960, margin_px=36.0)
    b1080 = expand_protected_face_box(400, 600, 440, 600, 1080, 1920, margin_px=36.0)
    norm_540 = (round(b540[0] / 540, 3), round(b540[1] / 960, 3), round(b540[2] / 540, 3), round(b540[3] / 960, 3))
    norm_1080 = (round(b1080[0] / 1080, 3), round(b1080[1] / 1920, 3), round(b1080[2] / 1080, 3), round(b1080[3] / 1920, 3))
    assert norm_540 == norm_1080
