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


def test_task2_tristate_qa_missing_unreadable_and_skipped(tmp_path: Path) -> None:
    import subprocess
    from tools.video_editor.review import (
        check_flash_white_recovery,
        check_glow_burst_halo,
        check_layout_switch_face_framing,
        check_transition_ghosting,
        run_scripted_qa,
    )
    from tools.video_editor.schemas import ProjectManifest

    cfg = load_config()
    bp = EditBlueprint(
        project_slug="t2",
        target_format="format_1_shorts",
        mentor_council=["hayden-hillier-smith"],
        lead_editor="hayden-hillier-smith",
        cuts=[EditCut(clip_id="raw_001", source_start=0.0, source_end=1.5)],
    )
    missing = tmp_path / "missing.mp4"
    for fn in (check_flash_white_recovery, check_glow_burst_halo, check_layout_switch_face_framing, check_transition_ghosting):
        r = fn(missing, bp, cfg) if fn in (check_layout_switch_face_framing, check_transition_ghosting) else fn(missing, bp)
        assert r["status"] == "failed"
        assert r["passed"] is False
        assert r["reason"] == "missing_mp4"

    bad_mp4 = tmp_path / "corrupt.mp4"
    bad_mp4.write_bytes(b"not a valid mp4 file")
    for fn in (check_flash_white_recovery, check_glow_burst_halo, check_transition_ghosting):
        r = fn(bad_mp4, bp) if fn is not check_transition_ghosting else fn(bad_mp4, bp, cfg)
        assert r["status"] == "failed"
        assert r["passed"] is False
        assert r["reason"] == "unreadable_mp4"

    if cfg.ffmpeg_bin:
        short_mp4 = tmp_path / "short.mp4"
        subprocess.run(
            [str(cfg.ffmpeg_bin), "-y", "-f", "lavfi", "-i", "color=c=black:s=180x320:r=30:d=0.4", str(short_mp4)],
            check=True,
            capture_output=True,
        )
        r_fl = check_flash_white_recovery(short_mp4, bp)
        assert r_fl["status"] == "skipped"
        assert r_fl["passed"] is True
        r_gh = check_transition_ghosting(short_mp4, bp, cfg)
        assert r_gh["status"] == "skipped"
        assert r_gh["reason"] == "too_short"
        qa = run_scripted_qa(short_mp4, bp, ProjectManifest(project_slug="t2", target_format="format_1_shorts"), tmp_path, cfg)
        assert "ghost_all_transitions" in qa["skipped_checks"]


def test_task3_captions_mic_track_cache_and_motion_graphics_closures(tmp_path: Path) -> None:
    import json
    import subprocess
    from tools.video_editor.captions import ensure_clip_mic_boxes
    from tools.video_editor.schemas import MediaItem, ProjectManifest

    cfg = load_config()
    if not cfg.ffmpeg_bin:
        return
    proj = tmp_path / "t3_mic"
    (proj / "01_input" / "raw").mkdir(parents=True, exist_ok=True)
    (proj / "02_index").mkdir(parents=True, exist_ok=True)
    raw_mp4 = proj / "01_input" / "raw" / "raw_001.mp4"
    subprocess.run(
        [str(cfg.ffmpeg_bin), "-y", "-f", "lavfi", "-i", "color=c=gray:s=270x480:r=15:d=0.6", str(raw_mp4)],
        check=True,
        capture_output=True,
    )
    ft_path = proj / "02_index" / "face_track_raw_001.json"
    ft_path.write_text(json.dumps({"samples": [{"t": 0.0, "status": "detected", "box": [80, 100, 160, 200]}]}), encoding="utf-8")
    tracks = {"raw_001": json.loads(ft_path.read_text(encoding="utf-8"))}
    mf = ProjectManifest(
        project_slug="t3-mic",
        target_format="format_1_shorts",
        items=[MediaItem(clip_id="raw_001", category="raw", orig_filename="raw_001.mp4", relative_path="01_input/raw/raw_001.mp4", width=270, height=480, duration_sec=0.6)],
    )
    ensure_clip_mic_boxes(mf, tracks, proj)
    persisted = json.loads(ft_path.read_text(encoding="utf-8"))
    assert "mic_track" in persisted

    # Verify ruff F,B passes with 0 findings
    import sys
    r = subprocess.run([sys.executable, "-m", "ruff", "check", "tools", "tests", "--select", "F,B"], capture_output=True, text=True)
    assert r.returncode == 0, r.stdout + r.stderr


def test_task4_ssrf_guard_blocks_private_ipv6_dns_failure_and_redirects() -> None:
    import socket
    from unittest.mock import MagicMock
    from tools.video_editor.net_safety import safe_http_get, validate_public_url

    for bad_url in (
        "http://169.254.169.254/latest/meta-data/",
        "https://10.0.0.1/admin",
        "https://127.0.0.1/secret",
        "https://[::1]/secret",
        "https://[::ffff:127.0.0.1]/secret",
    ):
        with pytest.raises(ValueError):
            validate_public_url(bad_url, allow_http=True)

    # DNS failure must reject (no fail-open)
    with patch("tools.video_editor.net_safety.socket.getaddrinfo", side_effect=socket.gaierror("nxdomain")):
        with pytest.raises(ValueError, match="DNS resolution failed"):
            validate_public_url("https://nonexistent.invalid/page", allow_http=True)

    # Public URL redirecting to a private IP must be rejected on the redirect hop
    def _fake_getaddrinfo(host, *_args, **_kwargs):
        if host == "public.example.com":
            return [(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("93.184.216.34", 0))]
        if host == "internal.example.com":
            return [(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("10.10.0.5", 0))]
        raise socket.gaierror("unknown")

    redir_resp = MagicMock(status_code=302, headers={"Location": "https://internal.example.com/pwn"})
    client_inst = MagicMock()
    client_inst.get.return_value = redir_resp
    client_cm = MagicMock()
    client_cm.__enter__.return_value = client_inst

    with (
        patch("tools.video_editor.net_safety.socket.getaddrinfo", side_effect=_fake_getaddrinfo),
        patch("tools.video_editor.net_safety.httpx.Client", return_value=client_cm),
    ):
        with pytest.raises(ValueError, match="Non-public IP blocked"):
            safe_http_get("https://public.example.com/start", allow_http=True)
