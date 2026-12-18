"""Tests for fix/plan-conformance (Phases 1-7) using raw-001-edit regression fixture."""

from __future__ import annotations

import json
import shutil
from pathlib import Path

from tools.video_editor.config import load_config
from tools.video_editor.planner import scaffold_draft_blueprint, validate_no_source_overlap
from tools.video_editor.review import audit_duplicated_adjacent_words
from tools.video_editor.schemas import EditBlueprint, MediaItem, ProjectManifest, TranscriptSegment

FIXTURE_DIR = Path(__file__).resolve().parent / "fixtures" / "raw_001_edit_baseline"


def _load_fixture_project(tmp_path: Path) -> tuple[ProjectManifest, list[TranscriptSegment]]:
    (tmp_path / "02_index").mkdir(parents=True, exist_ok=True)
    (tmp_path / "03_blueprint").mkdir(parents=True, exist_ok=True)
    shutil.copy2(FIXTURE_DIR / "targets.json", tmp_path / "03_blueprint" / "targets.json")
    segs = [
        TranscriptSegment(**s)
        for s in json.loads((FIXTURE_DIR / "transcript.json").read_text(encoding="utf-8"))
    ]
    raw = MediaItem(
        clip_id="raw_001",
        category="raw",
        media_kind="video",
        orig_filename="raw_001.mp4",
        relative_path="01_input/raw/raw_001.mp4",
        width=576,
        height=1024,
        duration_sec=54.7,
        has_burned_captions=True,
    )
    manifest = ProjectManifest(
        project_slug="raw-001-edit",
        target_format="format_1_shorts",
        items=[raw],
    )
    return manifest, segs


def test_phase1_fixture_overlap_and_duplicate_words_fixed(tmp_path: Path) -> None:
    old_bp = EditBlueprint.model_validate_json((FIXTURE_DIR / "edit_blueprint.json").read_text(encoding="utf-8"))
    segs = [
        TranscriptSegment(**s)
        for s in json.loads((FIXTURE_DIR / "transcript.json").read_text(encoding="utf-8"))
    ]

    # Old fixture must fail both validators
    old_overlaps = validate_no_source_overlap(old_bp.cuts, max_overlap_sec=0.10)
    assert any("0.820s" in e for e in old_overlaps)
    assert any("0.140s" in e for e in old_overlaps)
    old_dups = audit_duplicated_adjacent_words(old_bp, segs)
    assert not old_dups["passed"]
    assert len(old_dups["duplicates"]) >= 1

    # Re-planned blueprint must pass both validators with zero overlaps and zero duplicates
    manifest, segs = _load_fixture_project(tmp_path)
    cfg = load_config()
    new_bp, _dp, _wp = scaffold_draft_blueprint(tmp_path, manifest, segs, cfg)
    assert validate_no_source_overlap(new_bp.cuts, max_overlap_sec=0.10) == []
    assert validate_no_source_overlap(new_bp.cuts, max_overlap_sec=0.0) == []
    new_dups = audit_duplicated_adjacent_words(new_bp, segs)
    assert new_dups["passed"], f"Unexpected adjacent duplicates: {new_dups['duplicates']}"


def test_phase2_targets_binding_and_storyboard_gate(tmp_path: Path) -> None:
    import pytest
    from tools.video_editor.planner import enforce_target_conformance
    from tools.video_editor.workflow_gates import check_storyboard_gate

    old_bp = EditBlueprint.model_validate_json((FIXTURE_DIR / "edit_blueprint.json").read_text(encoding="utf-8"))
    manifest, segs = _load_fixture_project(tmp_path)
    cfg = load_config()

    # Old 7-card fixture violates global 40.0s card_cadence_sec
    old_conf = enforce_target_conformance(old_bp.model_copy(deep=True), tmp_path, manifest, auto_trim=False)
    assert not old_conf["passed"]
    assert any("CARD_CADENCE_VIOLATION" in v for v in old_conf["violations"])

    # New planner enforces global card_cadence_sec (40.0s -> at most 2 cards in ~50s)
    new_bp, _dp, _wp = scaffold_draft_blueprint(tmp_path, manifest, segs, cfg)
    assert len(new_bp.motion_cards) <= 2
    for a, b in zip(new_bp.motion_cards, new_bp.motion_cards[1:], strict=False):
        assert (b.timeline_start - a.timeline_start) >= 40.0

    sb_txt = (tmp_path / "03_blueprint" / "storyboard.md").read_text(encoding="utf-8")
    assert "**Conformance**: PASS" in sb_txt

    # Storyboard gate blocks if conformance.json has unresolved violations even when storyboard.approved exists
    from tools.video_editor.workflow_gates import approve_storyboard

    approve_storyboard(tmp_path)
    check_storyboard_gate(tmp_path)
    (tmp_path / "03_blueprint" / "conformance.json").write_text(
        json.dumps({"passed": False, "violations": ["CARD_CADENCE_VIOLATION: test"]}),
        encoding="utf-8",
    )
    with pytest.raises(ValueError, match="STORYBOARD_GATE_BLOCKED"):
        check_storyboard_gate(tmp_path)


def test_phase3_speech_grounded_cards_no_trading_and_typography_floor(tmp_path: Path) -> None:
    from tools.video_editor.planner import extract_speech_card_copy, is_trading_niche
    from tools.video_editor.schemas import BrandKitConfig
    from tools.video_editor.workflow_gates import validate_card_typography_floor

    manifest, segs = _load_fixture_project(tmp_path)
    cfg = load_config()
    assert not is_trading_niche(tmp_path, BrandKitConfig(), segs)

    # Filler/stop words and <4 char words must be rejected when no valid noun exists
    assert extract_speech_card_copy("LITERALLY", "literally so on new", tmp_path) is None
    assert extract_speech_card_copy("HELPS", "helps you", tmp_path) is None
    assert extract_speech_card_copy("ON", "on it", tmp_path) is None

    new_bp, _dp, _wp = scaffold_draft_blueprint(tmp_path, manifest, segs, cfg)
    bad_headlines = {"LITERALLY", "HELPS", "ON", "NEW", "SO"}
    bad_subtexts = {"Saas Metrics", "Study Charts", "List Items", "Cta Action", "Key Concept", "Creator Framework"}
    for mc in new_bp.motion_cards:
        assert mc.headline.upper() not in bad_headlines
        assert len(mc.headline.strip()) >= 4
        assert mc.subtext not in bad_subtexts

    assert validate_card_typography_floor(new_bp) == []


def test_phase4_reasoned_effects_no_stopword_anchors_or_hardcoded_toggles(tmp_path: Path) -> None:
    from types import SimpleNamespace
    import pytest
    from tools.video_editor.effects_engine import render_catalog_effect
    from tools.video_editor.workflow_gates import _EFFECT_STOPWORDS, select_catalog_effects_for_blueprint

    manifest, segs = _load_fixture_project(tmp_path)
    cfg = load_config()
    new_bp, _dp, _wp = scaffold_draft_blueprint(tmp_path, manifest, segs, cfg)

    for ef in new_bp.effects:
        tok = (ef.anchor_word or "").strip().lower().strip(".,!?")
        assert tok not in _EFFECT_STOPWORDS
        assert ef.effect_name != "apple_toggles"

    # Explicit Recommended Effects: none with no pivot/reveal words -> 0 effects
    (tmp_path / "03_blueprint" / "beat_sheet.md").write_text("Recommended Effects: none\n", encoding="utf-8")
    plain_words = [
        SimpleNamespace(word="every", out_start=1.0, out_end=1.3),
        SimpleNamespace(word="day", out_start=1.4, out_end=1.7),
        SimpleNamespace(word="on", out_start=2.0, out_end=2.2),
        SimpleNamespace(word="new", out_start=2.4, out_end=2.7),
        SimpleNamespace(word="next", out_start=3.0, out_end=3.3),
    ]
    ch_none, _ = select_catalog_effects_for_blueprint(new_bp, plain_words, tmp_path)
    assert ch_none == []

    # apple_toggles without content-derived labels must fail cleanly instead of rendering hardcoded defaults
    with pytest.raises(ValueError, match="apple_toggles requires content-derived"):
        render_catalog_effect("apple_toggles", tmp_path / "in.mp4", tmp_path / "out.mp4", cfg, params={})


def test_phase5_needs_footage_slots_and_varied_transitions(tmp_path: Path) -> None:
    manifest, segs = _load_fixture_project(tmp_path)
    cfg = load_config()
    new_bp, _dp, _wp = scaffold_draft_blueprint(tmp_path, manifest, segs, cfg)

    nf_path = tmp_path / "03_blueprint" / "needs_footage.json"
    assert nf_path.is_file()
    nf_slots = json.loads(nf_path.read_text(encoding="utf-8"))
    assert len(nf_slots) >= 1
    assert any(
        "properties" in str(s.get("anchor_phrase", "")).lower() or "setup" in str(s.get("anchor_phrase", "")).lower()
        for s in nf_slots
    )
    sb_txt = (tmp_path / "03_blueprint" / "storyboard.md").read_text(encoding="utf-8")
    assert "NEEDS FOOTAGE:" in sb_txt

    # Transitions: varied at topic shifts, not all 'cut', and not on every cut
    trans_types = [c.transition_in for c in new_bp.cuts]
    assert "cut" in trans_types
    assert any(t != "cut" for t in trans_types)
    assert trans_types.count("cut") >= len(trans_types) // 2


def test_phase6_beat_sheet_no_todos_and_accurate_niche(tmp_path: Path) -> None:
    from tools.video_editor.planner import audit_beat_sheet_coverage
    from tools.video_editor.trend_research import generate_viral_trends_report, infer_niche_from_project

    manifest, segs = _load_fixture_project(tmp_path)
    (tmp_path / "02_index" / "transcript.json").write_text(
        (FIXTURE_DIR / "transcript.json").read_text(encoding="utf-8"),
        encoding="utf-8",
    )
    cfg = load_config()
    new_bp, _dp, _wp = scaffold_draft_blueprint(tmp_path, manifest, segs, cfg)

    bs_txt = (tmp_path / "03_blueprint" / "beat_sheet.md").read_text(encoding="utf-8")
    assert "TODO" not in bs_txt.upper()
    assert audit_beat_sheet_coverage(tmp_path, new_bp) == []

    # Niche must reflect property/real estate speech, not "creator & business growth"
    niche = infer_niche_from_project(tmp_path)
    assert "property" in niche.lower() or "real estate" in niche.lower()
    generate_viral_trends_report(
        tmp_path / "00_reference",
        tmp_path / "05_research",
        cfg,
        local_only=True,
        project_dir=tmp_path,
    )
    hb_txt = (tmp_path / "05_research" / "HOOK_BANK.json").read_text(encoding="utf-8")
    assert "NOT AVAILABLE" not in hb_txt
    assert "[KEYWORD]" not in hb_txt
    assert "creator & business growth" not in hb_txt.lower()
    assert json.loads(hb_txt)["niche"] == niche


def test_phase7_delivery_bitrate_and_not_client_deliverable_naming(tmp_path: Path) -> None:
    import subprocess
    from tools.video_editor.render_ffmpeg import render_final_mp4
    from tools.video_editor.schemas import EditCut, SfxTrigger

    cfg = load_config()
    if not cfg.ffmpeg_bin:
        return
    proj = tmp_path / "p7_deliv"
    (proj / "01_input" / "raw").mkdir(parents=True, exist_ok=True)
    (proj / "02_index").mkdir(parents=True, exist_ok=True)
    (proj / "03_blueprint").mkdir(parents=True, exist_ok=True)
    raw_mp4 = proj / "01_input" / "raw" / "raw_001.mp4"
    subprocess.run(
        [
            str(cfg.ffmpeg_bin),
            "-y",
            "-f",
            "lavfi",
            "-i",
            "color=c=black:s=576x1024:r=30:d=2.0",
            "-f",
            "lavfi",
            "-i",
            "anullsrc=r=48000:cl=mono:d=2.0",
            "-c:v",
            "libx264",
            "-preset",
            "ultrafast",
            "-c:a",
            "aac",
            str(raw_mp4),
        ],
        check=True,
        capture_output=True,
    )
    manifest = ProjectManifest(
        project_slug="p7-deliv",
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
                duration_sec=2.0,
            )
        ],
    )
    bp = EditBlueprint(
        project_slug="p7-deliv",
        target_format="format_1_shorts",
        mentor_council=["hayden-hillier-smith"],
        lead_editor="hayden-hillier-smith",
        cuts=[EditCut(clip_id="raw_001", source_start=0.0, source_end=2.0)],
        sfx=[SfxTrigger(sfx_name="whoosh", timeline_at=0.2)],
    )
    (proj / "03_blueprint" / "storyboard.md").write_text("# ok\n", encoding="utf-8")
    (proj / "03_blueprint" / "storyboard.approved").write_text("ok", encoding="utf-8")
    metrics = render_final_mp4(bp, manifest, [], proj, cfg)
    out_p = Path(metrics["output_mp4"])
    assert out_p.is_file()
    if metrics.get("asset_risk_warnings"):
        assert out_p.name == "draft_not_client_deliverable.mp4"
        assert metrics["delivery_status"] == "not_client_deliverable"
    else:
        assert out_p.name == "final_ready.mp4"

    pr = subprocess.run(
        [str(cfg.ffprobe_bin), "-v", "quiet", "-print_format", "json", "-show_streams", "-show_format", str(out_p)],
        capture_output=True,
        text=True,
        check=True,
    )
    info = json.loads(pr.stdout)
    a_strms = [s for s in info.get("streams", []) if s.get("codec_type") == "audio"]
    assert a_strms and int(a_strms[0]["sample_rate"]) == 48000
    bit_rate = int((info.get("format") or {}).get("bit_rate") or 0)
    assert bit_rate <= 13_000_000

