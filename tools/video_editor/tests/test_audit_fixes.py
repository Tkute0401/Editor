"""Regression tests for fix/audit-findings (Tasks 1-9)."""

from __future__ import annotations

import argparse
from pathlib import Path
from unittest.mock import patch

import pytest

from tools.video_editor.cli import cmd_render
from tools.video_editor.config import load_config
from tools.video_editor.schemas import EditBlueprint, EditCut
from tools.video_editor.workflow_gates import approve_storyboard, check_storyboard_gate


def test_task1_storyboard_gate_hash_root_isolation_and_skip_client_delivery(tmp_path: Path) -> None:
    proj = tmp_path / "proj"
    (proj / "03_blueprint").mkdir(parents=True, exist_ok=True)
    sb_md = proj / "03_blueprint" / "storyboard.md"
    sb_md.write_text("# Storyboard\n| 1 | 0-1s | hello |\n", encoding="utf-8")

    # Root-level storyboard.approved must have zero effect
    fake_root = tmp_path / "repo_root"
    (fake_root / "03_blueprint").mkdir(parents=True, exist_ok=True)
    (fake_root / "03_blueprint" / "storyboard.md").write_text("# Root\n", encoding="utf-8")
    (fake_root / "03_blueprint" / "storyboard.approved").write_text("ok\n", encoding="utf-8")

    # 1. Unapproved fails
    with pytest.raises(ValueError, match="STORYBOARD_GATE_BLOCKED"):
        check_storyboard_gate(proj, repo_root=fake_root)

    # 2. Approved via SHA-256 passes
    approve_storyboard(proj)
    check_storyboard_gate(proj, repo_root=fake_root)

    # 3. Editing storyboard after approval invalidates approval
    sb_md.write_text("# Storyboard\n| 1 | 0-1s | edited |\n", encoding="utf-8")
    with pytest.raises(ValueError, match="stale"):
        check_storyboard_gate(proj)

    # 4. Re-approving passes again
    approve_storyboard(proj)
    check_storyboard_gate(proj)

    # 5. --skip-storyboard-gate rejected when --client-delivery is set
    bp = EditBlueprint(
        project_slug="proj",
        target_format="format_1_shorts",
        mentor_council=["hayden-hillier-smith"],
        lead_editor="hayden-hillier-smith",
        cuts=[EditCut(clip_id="raw_001", source_start=0.0, source_end=2.0)],
    )
    (proj / "03_blueprint" / "edit_blueprint.json").write_text(bp.model_dump_json(indent=2), encoding="utf-8")
    cfg = load_config()
    cfg_patched = type(cfg)(**{**cfg.__dict__, "projects_root": tmp_path})
    args = argparse.Namespace(
        project="proj",
        blueprint=None,
        rerender=False,
        yes_ffmpeg_cards=False,
        fast_preview=False,
        draft_720p=False,
        master_quality=False,
        hook_only=False,
        strict=False,
        client_delivery=True,
        allow_unknown_license=False,
        skip_storyboard_gate=True,
    )
    with patch("tools.video_editor.cli.load_config", return_value=cfg_patched):
        rc = cmd_render(args)
    assert rc == 1
