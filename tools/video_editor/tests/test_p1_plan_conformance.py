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
