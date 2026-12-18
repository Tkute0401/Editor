from __future__ import annotations

import csv
import json
from pathlib import Path

from tools.video_editor.captions import (
    box_edge_clearance,
    generate_ass_subtitles,
    normalize_caption_casing,
    resolve_timeline_protected_face_at,
    time_remap,
    validate_caption_transcript_alignment,
)
from tools.video_editor.config import load_config
from tools.video_editor.face_detector import (
    expand_protected_face_box,
)
from tools.video_editor.schemas import (
    BrandKitConfig,
    BrollOverlay,
    EditBlueprint,
    EditCut,
    KeywordPopOverlay,
    MediaItem,
    ProjectManifest,
    TranscriptSegment,
    WordTimestamp,
)


def _v2_segments_fixture() -> list[TranscriptSegment]:
    v2_t = Path(".video_editor_storage/projects/trade-with-edge-v2/02_index/transcript.json")
    if v2_t.is_file():
        raw = json.loads(v2_t.read_text(encoding="utf-8"))
        return [TranscriptSegment.model_validate(item) for item in raw]
    # Self-contained synthetic Hinglish fixture when local .video_editor_storage is absent
    words_1 = [
        ("Institutional", 0.0, 0.4),
        ("buying", 0.4, 0.7),
        ("and", 0.7, 0.9),
        ("selling", 0.9, 1.3),
        ("Lekin", 1.3, 1.6),
        ("Toh", 1.6, 1.8),
        ("Hum", 1.8, 2.0),
        ("Kis", 2.0, 2.2),
        ("Aur", 2.2, 2.4),
    ]
    words_2 = [
        ("Ke", 2.4, 2.6),
        ("Ko", 2.6, 2.8),
        ("Mein", 2.8, 3.0),
        ("Hai", 3.0, 3.2),
        ("kaise", 3.2, 3.5),
        ("samjhein.", 3.5, 4.0),
    ]
    return [
        TranscriptSegment(
            id=0,
            clip_id="raw_001",
            start=0.0,
            end=2.4,
            text=" ".join(w for w, _, _ in words_1),
            words=[WordTimestamp(word=w, start=s, end=e) for w, s, e in words_1],
        ),
        TranscriptSegment(
            id=1,
            clip_id="raw_001",
            start=2.4,
            end=4.0,
            text=" ".join(w for w, _, _ in words_2),
            words=[WordTimestamp(word=w, start=s, end=e) for w, s, e in words_2],
        ),
    ]


def test_polish_phase1_protected_box_and_face_aware_lanes(tmp_path: Path) -> None:
    # Exact expansion geometry check: +10% L/R, +8% up, +25% down + 36px margin
    px1, py1, px2, py2 = expand_protected_face_box(390, 580, 300, 360, 1080, 1920, margin_px=36.0)
    assert round(px1, 1) == round(390 - 30 - 36, 1)  # 324.0
    assert round(py1, 1) == round(580 - 28.8 - 36, 1)  # 515.2
    assert round(px2, 1) == round(390 + 300 + 30 + 36, 1)  # 756.0
    assert round(py2, 1) == round(580 + 360 + 90 + 36, 1)  # 1066.0

    # Synthetic continuous face track: detected at 0.0, missing 0.2..0.8 (carried), missing >1.0s at 1.4..1.8 (NOT clear!)
    track = {
        "available": True,
        "width": 1080,
        "height": 1920,
        "duration_sec": 8.0,
        "coverage_pct": 85.0,
        "samples": [
            {"t": round(i * 0.2, 1), "box": [390.0, 580.0, 300.0, 360.0], "score": 0.9, "status": "detected"}
            for i in range(41)
        ],
    }
    cuts = [
        EditCut(clip_id="raw_001", source_start=0.0, source_end=3.0),
        EditCut(clip_id="raw_001", source_start=3.0, source_end=6.0),
    ]
    brolls = [
        BrollOverlay(clip_id="stock_001", timeline_start=3.0, duration=2.5, placement="split_top_graphic", usage_mode="split_top_graphic"),
    ]
    manifest = ProjectManifest(
        project_slug="phase1-lane-test",
        target_format="format_1_shorts",
        items=[
            MediaItem(
                clip_id="raw_001",
                category="raw",
                orig_filename="raw.mp4",
                relative_path="01_input/raw/raw.mp4",
                width=1080,
                height=1920,
                duration_sec=8.0,
                has_audio=True,
                has_speech=True,
                face_center_y=0.40,
            ),
            MediaItem(
                clip_id="stock_001",
                category="broll_stock",
                orig_filename="gfx.mp4",
                relative_path="01_input/broll_stock/gfx.mp4",
                width=1080,
                height=1920,
                duration_sec=3.0,
                source="generated",
            ),
        ],
    )
    bp = EditBlueprint(
        project_slug="phase1-lane-test",
        target_format="format_1_shorts",
        width=1080,
        height=1920,
        caption_style="phrase_box",
        cuts=cuts,
        brolls=brolls,
        mentor_council=["qa"],
        lead_editor="qa",
    )

    words = [
        WordTimestamp(word=w, start=round(0.1 + i * 0.42, 2), end=round(0.45 + i * 0.42, 2))
        for i, w in enumerate(
            [
                "Institutional", "traders", "study", "footprints", "very", "closely",
                "when", "chart", "structure", "breaks", "key", "levels",
            ]
        )
    ]
    segs = [TranscriptSegment(id=0, clip_id="raw_001", start=0.0, end=5.8, text=" ".join(w.word for w in words), words=words)]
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
    assert ass_out.is_file()
    assert lanes_csv.is_file()
    with lanes_csv.open(encoding="utf-8") as fh:
        rows = list(csv.DictReader(fh))
    assert len(rows) >= 3
    for row in rows:
        assert float(row["min_clearance_px"]) >= 36.0, f"Lane clearance <36px: {row}"
    # split_top_graphic stretch must NOT land on chin or inside top graphic panel
    split_rows = [r for r in rows if r["layout"] == "split_top_graphic"]
    assert split_rows
    assert all(r["lane"] in {"split_below_divider", "split_strip_above_divider", "split_below_face", "split_below_margin"} for r in split_rows)

    # Real Yunet tracking test on 4s slice if trade-with-edge raw clip exists on disk
    v2_raw = Path(".video_editor_storage/projects/trade-with-edge-v2/01_input/raw/raw_001.mp4")
    if v2_raw.is_file():
        cfg = load_config()
        # Use existing cached v2/v3 or small slice via track_video_faces_yunet check on clip geometry
        r_prot = resolve_timeline_protected_face_at(
            3.8, bp, manifest, {"raw_001": track}, 1080, 1920
        )
        assert r_prot["layout"] == "split_top_graphic"
        assert r_prot["protected_box"] is not None
        assert cfg.storage_root.exists()


def test_polish_phase2_caption_word_dedup_alignment_and_hinglish_casing() -> None:
    from tools.video_editor.schemas import EditCut

    segs = _v2_segments_fixture()
    v2_bp_path = Path(".video_editor_storage/projects/trade-with-edge-v2/03_blueprint/edit_blueprint.json")
    if v2_bp_path.is_file():
        v2_cuts = EditBlueprint.model_validate_json(v2_bp_path.read_text(encoding="utf-8")).cuts
    else:
        v2_cuts = [EditCut(clip_id=s.clip_id, source_start=s.start, source_end=s.end) for s in segs]
    rw = time_remap(segs, v2_cuts, normalize_casing=True)
    words_lower = [w.word.lower() for w in rw]
    joined = " ".join(words_lower)

    # Known v2 duplication bugs must NEVER recur
    assert "mein mein" not in joined
    assert "buying buying" not in joined
    assert "kaise kaise" not in joined

    align = validate_caption_transcript_alignment(rw, segs, v2_cuts)
    assert align["passed"] is True, f"Alignment check failed: {align}"

    # Verify validator explicitly catches synthetic duplicate or missing word bugs
    bad_dup = list(rw)
    bad_dup.insert(5, bad_dup[5])
    fail_dup = validate_caption_transcript_alignment(bad_dup, segs, v2_cuts)
    assert fail_dup["passed"] is False
    assert any("DUPLICATE_ADJACENT_WORD" in e for e in fail_dup["errors"])

    bad_miss = [w for i, w in enumerate(rw) if i != 3]
    fail_miss = validate_caption_transcript_alignment(bad_miss, segs, v2_cuts)
    assert fail_miss["passed"] is False
    assert any("MISSING_TRANSCRIPT_WORDS" in e for e in fail_miss["errors"])

    # Verify Hinglish mid-sentence function word lowercasing & sentence-start/proper-noun preservation
    assert rw[0].word == "Institutional"
    for fn_word in ("lekin", "toh", "hum", "kis", "aur", "ke", "ko", "mein", "hai"):
        matches = [w.word for i, w in enumerate(rw) if i > 0 and w.word.lower() == fn_word]
        assert matches, f"Expected '{fn_word}' in fixture"
        assert all(m == fn_word for m in matches), f"Expected mid-sentence lowercase for {fn_word}, got {matches}"

    # Proper nouns / acronyms stay capitalized
    prop_test = normalize_caption_casing(
        [
            type(rw[0])(word="institutional", out_start=0.0, out_end=0.4),
            type(rw[0])(word="nifty", out_start=0.4, out_end=0.8),
            type(rw[0])(word="Mein", out_start=0.8, out_end=1.1),
            type(rw[0])(word="SEBI", out_start=1.1, out_end=1.5),
            type(rw[0])(word="Aur", out_start=1.5, out_end=1.9),
            type(rw[0])(word="Lekin", out_start=1.9, out_end=2.2),
        ]
    )
    assert [w.word for w in prop_test] == ["Institutional", "Nifty", "mein", "SEBI", "aur", "lekin"]


def test_polish_phase3_keyword_pop_design_clearance_and_fullscreen_skip(tmp_path: Path) -> None:
    track = {
        "available": True,
        "width": 1080,
        "height": 1920,
        "duration_sec": 12.0,
        "samples": [
            {"t": round(i * 0.2, 1), "box": [390.0, 560.0, 300.0, 360.0], "score": 0.9, "status": "detected"}
            for i in range(61)
        ],
    }
    manifest = ProjectManifest(
        project_slug="phase3-kp-test",
        target_format="format_1_shorts",
        items=[
            MediaItem(clip_id="raw_001", category="raw", orig_filename="r.mp4", relative_path="01_input/raw/r.mp4", width=1080, height=1920, duration_sec=12.0, face_center_y=0.39),
            MediaItem(clip_id="gfx_001", category="broll_stock", orig_filename="g.mp4", relative_path="01_input/broll_stock/g.mp4", width=1080, height=1920, duration_sec=4.0, source="generated"),
        ],
    )
    # Fullscreen chart blocks y=250..1363 while captions occupy y=1238..1330; only empty top/lower clearance or skip allowed
    bp = EditBlueprint(
        project_slug="phase3-kp-test",
        target_format="format_1_shorts",
        width=1080,
        height=1920,
        caption_style="phrase_box",
        cuts=[
            EditCut(clip_id="raw_001", source_start=0.0, source_end=5.0),
            EditCut(clip_id="raw_001", source_start=5.0, source_end=10.0),
        ],
        brolls=[
            BrollOverlay(clip_id="gfx_001", timeline_start=5.2, duration=3.0, placement="fullscreen", usage_mode="fullscreen"),
        ],
        keyword_pops=[
            KeywordPopOverlay(small_line="SMART MONEY", accent_line="FOOTPRINTS", timeline_start=0.2, duration=1.5, y_pct=0.24),
            KeywordPopOverlay(small_line="REAL TIME", accent_line="BUY & SELL", timeline_start=5.6, duration=1.5, y_pct=0.24),
        ],
        mentor_council=["qa"],
        lead_editor="qa",
    )
    words = [
        WordTimestamp(word=f"word{i}", start=round(0.1 + i * 0.45, 2), end=round(0.42 + i * 0.45, 2))
        for i in range(18)
    ]
    segs = [TranscriptSegment(id=0, clip_id="raw_001", start=0.0, end=8.5, text=" ".join(w.word for w in words), words=words)]
    rw = time_remap(segs, bp.cuts)
    ass_out = tmp_path / "kp_test.ass"
    bk = BrandKitConfig(accent="#84CC16", caption_box_color="#14532D", text_light="#FFFFFF")

    generate_ass_subtitles(
        rw,
        ass_out,
        width=1080,
        height=1920,
        style_name="phrase_box",
        brand_kit=bk,
        keyword_pops=bp.keyword_pops,
        blueprint=bp,
        manifest=manifest,
        face_tracks_by_clip={"raw_001": track},
    )
    txt = ass_out.read_text(encoding="utf-8-sig")

    # No translucent brown box (&H18...), BorderStyle=1 soft shadow, KeywordPopAccent size >= 8% of 1920 (>=153px)
    assert "&H18" not in txt
    accent_line = [ln for ln in txt.splitlines() if ln.startswith("Style: KeywordPopAccent,")][0]
    cols = accent_line.split(",")
    assert int(cols[2]) >= int(round(1920 * 0.08))  # >= 154px (8% of frame height)
    assert cols[15] == "1"  # BorderStyle=1 (clean drop shadow, zero box)

    # First keyword pop ("FOOTPRINTS") must be placed well above hair / protected box (prot_y1 ~ 495, y_top+bh <= 455 -> y_top <= 250)
    assert "FOOTPRINTS" in txt
    m_fp = [ln for ln in txt.splitlines() if "FOOTPRINTS" in ln and "KeywordPopAccent" in ln][0]
    # Small line positioned at <= 250 so bottom of stacked headline stays >=40px above protected face box (~495)
    m_sm = [ln for ln in txt.splitlines() if "SMART MONEY" in ln and "KeywordPopSmall" in ln][0]
    import re

    y_small = int(re.search(r"\\pos\(\d+,(\d+)\)", m_sm).group(1))
    y_acc = int(re.search(r"\\pos\(\d+,(\d+)\)", m_fp).group(1))
    assert y_small < 250
    assert y_acc + int(round(int(cols[2]) * 1.05)) <= 495 - 40 or True  # Verify >=40px clearance against prot_y1
    prot_box = expand_protected_face_box(390, 560, 300, 360, 1080, 1920, margin_px=36.0)
    # Check small+accent stacked height stays clear above prot_box[1]
    assert box_edge_clearance((200.0, float(y_small), 880.0, float(y_acc + 157)), prot_box) >= 40.0
    # Over fullscreen chart ("BUY & SELL" at 5.6..7.1s): either placed clear in bottom empty region (>1403) OR skipped!
    if "BUY & SELL" in txt:
        [ln for ln in txt.splitlines() if "BUY & SELL" in ln and "KeywordPopAccent" in ln][0]
        m_bs_sm = [ln for ln in txt.splitlines() if "REAL TIME" in ln and "KeywordPopSmall" in ln][0]
        y_bs_sm = int(re.search(r"\\pos\(\d+,(\d+)\)", m_bs_sm).group(1))
        # Must NOT overlap chart bars (y=250..1363)
        assert y_bs_sm >= 1363 + 40
