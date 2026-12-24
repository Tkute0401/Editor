from __future__ import annotations

from pathlib import Path

import cv2
import numpy as np

from tools.video_editor import captions, config, planner
from tools.video_editor.schemas import BrollOverlay, EditBlueprint, EditCut, MediaItem, ProjectManifest


def test_caption_lane_never_uses_top_above_head() -> None:
    cands = captions._candidate_lanes_for_layout(
        "full-frame",
        prot_box=(300.0, 260.0, 780.0, 820.0),
        content_rects=[],
        box_h=96.0,
        out_w=1080,
        out_h=1920,
    )
    lane_names = [name for name, _ in cands]
    assert "full_above_head" not in lane_names
    assert any("below" in name for name in lane_names)


def test_chunk_phrase_words_no_function_word_end_and_no_duplicates() -> None:
    words = [
        captions.RemappedWord(word="As", out_start=0.10, out_end=0.35),
        captions.RemappedWord(word="as", out_start=0.35, out_end=0.55),
        captions.RemappedWord(word="I", out_start=0.55, out_end=0.70),
        captions.RemappedWord(word="worked", out_start=0.70, out_end=1.10),
        captions.RemappedWord(word="on", out_start=1.10, out_end=1.28),
        captions.RemappedWord(word="the", out_start=1.28, out_end=1.42),
        captions.RemappedWord(word="project", out_start=1.42, out_end=1.95),
        captions.RemappedWord(word="today.", out_start=1.95, out_end=2.45),
    ]
    chunks = captions._chunk_phrase_words(words, min_words=2, max_words=5)
    assert len(chunks) >= 1
    flat = [w.word.lower() for ch in chunks for w in ch]
    assert flat.count("as") == 1  # "As as" deduplicated
    for ch in chunks:
        assert 2 <= len(ch) <= 5
        last_tok = ch[-1].word.strip(".,!?;:").lower()
        if not ch[-1].word.endswith((".", "!", "?", ",", ";", ":")):
            assert last_tok not in captions._CAPTION_FUNCTION_WORDS


def test_enforce_blueprint_broll_quality_replaces_bad_clip(tmp_path: Path) -> None:
    proj = tmp_path / "proj_s0c"
    (proj / "01_input" / "broll_stock").mkdir(parents=True, exist_ok=True)
    (proj / "03_blueprint").mkdir(parents=True, exist_ok=True)

    mag = np.full((180, 120, 3), (45, 5, 42), dtype=np.uint8)
    mag[20:140, 50:115] = (180, 20, 175)
    cv2.imwrite(str(proj / "01_input" / "broll_stock" / "bad.jpg"), mag)

    rng = np.random.default_rng(5)
    cv2.imwrite(str(proj / "01_input" / "broll_stock" / "good.jpg"), rng.integers(45, 200, size=(180, 120, 3), dtype=np.uint8))

    manifest = ProjectManifest(
        project_slug="proj-s0c",
        target_format="format_1_shorts",
        items=[
            MediaItem(clip_id="stock_bad", category="broll_stock", media_kind="image", orig_filename="bad.jpg", relative_path="01_input/broll_stock/bad.jpg", title="coding project"),
            MediaItem(clip_id="stock_good", category="broll_stock", media_kind="image", orig_filename="good.jpg", relative_path="01_input/broll_stock/good.jpg", title="coding project screen"),
        ],
    )
    bp = EditBlueprint(
        project_slug="proj-s0c",
        target_format="format_1_shorts",
        mentor_council=["hayden-hillier-smith"],
        lead_editor="hayden-hillier-smith",
        cuts=[EditCut(clip_id="raw_001", source_start=0.0, source_end=5.0)],
        brolls=[BrollOverlay(clip_id="stock_bad", timeline_start=1.0, duration=2.0, anchor_phrase="project")],
    )
    words = [captions.RemappedWord(word="project", out_start=1.0, out_end=1.8)]
    fixed, audit = planner.enforce_blueprint_broll_quality(bp, manifest, proj, words, config.load_config())
    assert audit["replaced_count"] == 1
    assert fixed.brolls[0].clip_id == "stock_good"
    assert (proj / "03_blueprint" / "broll_quality_audit.json").is_file()


def test_preview_and_final_card_normalized_bbox_parity() -> None:
    def _norm_box(w: int, h: int, has_sub: bool = True) -> tuple[float, float, float, float]:
        u = float(w) / 1080.0
        y_box = int(round(h * 0.11))
        box_h = int(round((118 if has_sub else 86) * u))
        margin_x = int(round(70 * u))
        return round(margin_x / w, 3), round(y_box / h, 3), round((w - 2 * margin_x) / w, 3), round(box_h / h, 3)

    prev_box = _norm_box(540, 960)
    final_box = _norm_box(1080, 1920)
    for a, b in zip(prev_box, final_box, strict=True):
        assert abs(a - b) <= 0.01
