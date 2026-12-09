"""Polish Pass Phase 7 tests: Batched 4-frame Face & Framing JSON review, retry-once, NOT REVIEWED fallback & Skill sync."""

from __future__ import annotations

from pathlib import Path
from unittest.mock import patch

from tools.video_editor.config import load_config
from tools.video_editor.review import run_vision_reviewers


def _fake_frames(tmp_path: Path, n: int = 12) -> list[dict]:
    out = []
    for i in range(n):
        p = tmp_path / f"frame_{i:02d}.jpg"
        p.write_bytes(b"fake-jpg")
        out.append({"path": str(p), "timestamp_sec": round(0.5 + i * 0.8, 2), "tag": f"cut_{i:02d}"})
    return out


def test_face_framing_batch_max4_retry_once_and_json_pass(tmp_path: Path) -> None:
    cfg = load_config()
    frames = _fake_frames(tmp_path, 12)
    cands = [
        {"provider": "gemini", "model": "gemini-2.5-flash"},
        {"provider": "gemini", "model": "gemini-2.5-flash-lite"},
        {"provider": "openrouter", "model": "qwen/qwen2.5-vl-32b-instruct:free"},
    ]
    calls: list[dict] = []

    def _fake_call(role: str, **kwargs):
        calls.append(kwargs)
        # First call for Face & Framing returns invalid non-JSON prose -> triggers 1 retry
        if len(calls) == 1:
            return {"ok": True, "provider": "gemini", "model": "gemini-2.5-flash", "text": "Here is some invalid prose without JSON."}
        # Retry returns valid strict JSON
        return {
            "ok": True,
            "provider": "gemini",
            "model": "gemini-2.5-flash",
            "text": '{"checks": [{"phrase_id": 1, "overlap": "no", "timestamp": "0.50s"}]}',
        }

    with patch("tools.video_editor.review.get_role_candidates", return_value=cands), patch(
        "tools.video_editor.review.call_role", side_effect=_fake_call
    ):
        res = run_vision_reviewers(frames, cfg, max_reviewers=1, allow_remote_vision=True)

    assert len(res) == 1
    assert len(calls) == 2  # initial try + 1 retry
    assert len(calls[0]["image_paths"]) <= 4
    assert len(calls[1]["image_paths"]) <= 4
    assert calls[0]["max_tokens"] <= 400
    assert res[0]["status"] == "PASS"
    assert res[0]["frames_inspected"] <= 4
    assert res[0]["checks"][0]["overlap"] == "no"


def test_face_framing_marks_not_reviewed_if_retry_fails(tmp_path: Path) -> None:
    cfg = load_config()
    frames = _fake_frames(tmp_path, 8)
    cands = [{"provider": "gemini", "model": "gemini-2.5-flash"}]
    calls: list[dict] = []

    def _always_bad(role: str, **kwargs):
        calls.append(kwargs)
        return {"ok": True, "provider": "gemini", "model": "gemini-2.5-flash", "text": "sorry cannot format json"}

    with patch("tools.video_editor.review.get_role_candidates", return_value=cands), patch(
        "tools.video_editor.review.call_role", side_effect=_always_bad
    ):
        res = run_vision_reviewers(frames, cfg, max_reviewers=1, allow_remote_vision=True)

    assert len(calls) == 2  # retried exactly once
    assert res[0]["status"] == "NOT REVIEWED"
    assert res[0]["frames_inspected"] <= 4


def test_skill_and_workflow_preserve_no_2x_supersampling() -> None:
    skill_txt = Path("skills/video-editor/SKILL.md").read_text(encoding="utf-8")
    wf_txt = Path("tools/video_editor/WORKFLOW.md").read_text(encoding="utf-8")
    assert "no 2x supersampling" in skill_txt
    assert "no 2x supersampling" in wf_txt
