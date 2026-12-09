"""Phase 5 tests: pacing B-roll placements, YuNet ONNX, WinError 5 retry, HTTPS SSL, docs & SKILL_DRIFT."""

from __future__ import annotations

import os
import ssl
import urllib.request
from pathlib import Path

import numpy as np
import pytest

from tools.video_editor import config, face_detector, motion_analyzer, visual_qa
from tools.video_editor.config import EditorConfig, load_config
from tools.video_editor.planner import review_blueprint_pacing
from tools.video_editor.preflight import check_skill_parity, sync_video_editor_skills
from tools.video_editor.schemas import BrollOverlay, EditBlueprint, EditCut, render_edit_summary
from tools.video_editor.schemas import MediaItem, ProjectManifest


def _isolated_cfg(tmp_path: Path) -> EditorConfig:
    base = load_config()
    return EditorConfig(
        repo_root=base.repo_root,
        storage_root=tmp_path / "storage",
        projects_root=tmp_path / "projects",
        tools_cache_bin=base.tools_cache_bin,
        hf_home=tmp_path / "hf",
        temp_root=tmp_path / "tmp",
        remotion_cache=tmp_path / "remotion",
        pexels_api_key="",
        pixabay_api_key="",
        whisper_model_cpu="base",
        whisper_compute_cpu="int8",
        whisper_cpu_threads=4,
    )


def test_review_blueprint_pacing_counts_parallax_screen_zoom_split_screen() -> None:
    bp = EditBlueprint(
        project_slug="pacing-broll-test",
        target_format="format_1_shorts",
        cuts=[EditCut(clip_id="raw_001", source_start=0.0, source_end=10.0)],
        brolls=[
            BrollOverlay(clip_id="broll_001", timeline_start=0.5, duration=3.0, placement="parallax_25d"),
            BrollOverlay(clip_id="broll_002", timeline_start=3.8, duration=3.0, placement="screen_zoom"),
            BrollOverlay(clip_id="broll_003", timeline_start=7.0, duration=2.0, placement="split_screen"),
        ],
        mentor_council=["hayden-hillier-smith"],
        lead_editor="hayden-hillier-smith",
    )
    res = review_blueprint_pacing(bp)
    assert res["broll_ratio"] == 0.8
    assert res["speaker_ratio"] == 0.2
    assert any("LOW_SPEAKER_PRESENCE" in w for w in res["warnings"])


def test_yunet_onnx_replaces_cascade_and_reports_unavailable_offline(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    # Ensure CascadeClassifier is completely gone from visual_qa and motion_analyzer
    assert "CascadeClassifier" not in Path(visual_qa.__file__).read_text(encoding="utf-8")
    assert "CascadeClassifier" not in Path(motion_analyzer.__file__).read_text(encoding="utf-8")

    cfg = _isolated_cfg(tmp_path)
    blank = np.zeros((240, 240, 3), dtype=np.uint8)
    status, faces = face_detector.detect_faces_yunet(blank, cfg, allow_download=False)
    assert status == "unavailable"
    assert faces == []

    # Create dummy video and verify check_headroom_and_eyeline returns unavailable cleanly when model absent
    import cv2

    vid = tmp_path / "blank.mp4"
    writer = cv2.VideoWriter(str(vid), cv2.VideoWriter_fourcc(*"mp4v"), 10.0, (160, 160))
    for _ in range(12):
        writer.write(np.zeros((160, 160, 3), dtype=np.uint8))
    writer.release()

    res = visual_qa.check_headroom_and_eyeline(vid, start_t=0.1, cfg=cfg, allow_download=False)
    assert res["status"] == "unavailable"
    assert res["note"] == "unavailable"


def test_replace_with_retry_retries_winerror_5(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    src = tmp_path / "src.tmp.mp4"
    dst = tmp_path / "final.mp4"
    src.write_bytes(b"video")

    attempts = {"n": 0}
    sleeps: list[float] = []

    def _flaky_replace(s, d):
        attempts["n"] += 1
        if attempts["n"] < 3:
            err = PermissionError(13, "Access is denied")
            err.winerror = 5  # type: ignore[attr-defined]
            raise err
        dst.write_bytes(Path(s).read_bytes())
        Path(s).unlink(missing_ok=True)

    monkeypatch.setattr(os, "replace", _flaky_replace)
    monkeypatch.setattr(config.time, "sleep", lambda sec: sleeps.append(sec))

    out = config.replace_with_retry(src, dst, retries=3, delay_sec=1.0)
    assert out == dst
    assert attempts["n"] == 3
    assert sleeps == [1.0, 1.0]
    assert dst.read_bytes() == b"video"


def test_https_urllib_context_uses_truststore_or_certifi() -> None:
    ctx = config.build_https_ssl_context()
    assert isinstance(ctx, ssl.SSLContext)
    config.install_urllib_https_opener()
    opener = urllib.request._opener
    assert opener is not None
    https_handlers = [h for h in opener.handlers if isinstance(h, urllib.request.HTTPSHandler)]
    assert len(https_handlers) >= 1


def test_workflow_and_both_skill_md_match_code() -> None:
    cfg = load_config()
    wf = (cfg.repo_root / "tools" / "video_editor" / "WORKFLOW.md").read_text(encoding="utf-8")
    sk_canon = (cfg.repo_root / "skills" / "video-editor" / "SKILL.md").read_text(encoding="utf-8")
    sk_agent = (cfg.repo_root / "agents" / "video-editor" / "SKILL.md").read_text(encoding="utf-8")

    assert "Mentor Council (<=4)" not in sk_canon
    assert "Mentor Council (<=4)" not in sk_agent
    assert "Mentor Council (`<=4`)" not in sk_canon
    assert "Mentor Council (`<=4`)" not in sk_agent
    assert "Mentor Council (<=4)" not in wf
    assert "Mentor Council (`<=4`)" not in wf
    assert "format_1_reel" not in wf
    assert "no 2x supersampling" in wf
    assert "no 2x supersampling" in sk_canon
    assert sk_canon == sk_agent

    manifest = ProjectManifest(
        project_slug="doc-check",
        target_format="format_1_shorts",
        items=[MediaItem(clip_id="raw_001", orig_filename="a.mp4", relative_path="01_input/raw/a.mp4", category="raw")],
    )
    bp = EditBlueprint(
        project_slug="doc-check",
        target_format="format_1_shorts",
        cuts=[EditCut(clip_id="raw_001", source_start=0.0, source_end=4.0)],
        mentor_council=["hayden-hillier-smith", "harry-dry"],
        lead_editor="hayden-hillier-smith",
    )
    summary = render_edit_summary(bp, manifest)
    assert "<=4" not in summary
    assert "Mentor Council (`<=12`, default 8 specialists)" in summary


def test_skill_drift_normalizes_crlf_lf_and_trailing_whitespace(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    fake_home = tmp_path / "home"
    fake_home.mkdir()
    monkeypatch.setattr(Path, "home", lambda: fake_home)

    repo = tmp_path / "repo"
    canon = repo / "skills" / "video-editor" / "SKILL.md"
    agent = repo / "agents" / "video-editor" / "SKILL.md"
    glob_cp = fake_home / ".gemini" / "config" / "skills" / "video-editor" / "SKILL.md"
    for p in (canon, agent, glob_cp):
        p.parent.mkdir(parents=True, exist_ok=True)

    canon.write_text("# Title\nLine two\n", encoding="utf-8", newline="\n")
    agent.write_bytes(b"# Title   \r\nLine two\t\r\n\r\n")
    glob_cp.write_text("# Title\nLine two  \n", encoding="utf-8", newline="\n")

    ok_norm, msg_norm = check_skill_parity(repo)
    assert ok_norm is True, msg_norm

    # Actual content drift must still trigger SKILL_DRIFT
    agent.write_text("# Title\nChanged line\n", encoding="utf-8")
    ok_drift, msg_drift = check_skill_parity(repo)
    assert ok_drift is False
    assert "SKILL_DRIFT" in msg_drift

    assert sync_video_editor_skills(repo) is True
    ok_synced, _ = check_skill_parity(repo)
    assert ok_synced is True
    assert canon.read_bytes() == agent.read_bytes() == glob_cp.read_bytes()
