from __future__ import annotations

import json
import time
from dataclasses import replace
from pathlib import Path
from unittest.mock import patch

from tools.video_editor import broll_sourcing, council, llm_router, workflow_gates
from tools.video_editor.config import EditorConfig, load_config
from tools.video_editor.schemas import (
    BrollOverlay,
    EditBlueprint,
    EditCut,
    KeywordPopOverlay,
    MediaItem,
    MotionOverlay,
    ProjectManifest,
)
from tools.video_editor.storyboard_visual import render_storyboard_html


def _iso_cfg(tmp_path: Path) -> EditorConfig:
    base = load_config()
    return replace(
        base,
        storage_root=tmp_path / "storage",
        projects_root=tmp_path / "storage" / "projects",
        enforce_license_gate=False,
    )


def _manifest(slug: str) -> ProjectManifest:
    return ProjectManifest(
        project_slug=slug,
        target_format="format_1_shorts",
        items=[
            MediaItem(
                clip_id="raw_001",
                category="raw",
                media_kind="video",
                orig_filename="raw.mp4",
                relative_path="01_input/raw/raw.mp4",
                width=576,
                height=1024,
                duration_sec=20.0,
            ),
            MediaItem(
                clip_id="stock_006",
                category="broll_stock",
                media_kind="video",
                orig_filename="unrelated_beach_sunset.mp4",
                relative_path="01_input/broll_stock/unrelated_beach_sunset.mp4",
                width=1080,
                height=1920,
                duration_sec=4.0,
            ),
        ],
    )


def test_fallback_judges_never_delete_or_mutate_blueprint(tmp_path: Path) -> None:
    cfg = _iso_cfg(tmp_path)
    proj = cfg.projects_root / "fb-safe"
    (proj / "02_index").mkdir(parents=True, exist_ok=True)
    (proj / "03_blueprint").mkdir(parents=True, exist_ok=True)
    manifest = _manifest("fb-safe")
    bp = EditBlueprint(
        project_slug="fb-safe",
        target_format="format_1_shorts",
        mentor_council=["hayden-hillier-smith"],
        lead_editor="hayden-hillier-smith",
        cuts=[EditCut(clip_id="raw_001", source_start=0.0, source_end=10.0)],
        brolls=[BrollOverlay(clip_id="stock_006", timeline_start=2.0, duration=3.3, anchor_phrase="growth")],
        motion_cards=[
            MotionOverlay(
                template="title_card",
                timeline_start=5.5,
                duration=2.0,
                headline="LOW OVERLAP",
                subtext="Unrelated fallback test",
                anchor_phrase="growth",
            )
        ],
        keyword_pops=[
            KeywordPopOverlay(
                small_line="QUICK",
                accent_line="CHECK",
                timeline_start=8.0,
                duration=1.3,
                anchor_phrase="growth",
            )
        ],
    )
    rows = workflow_gates.build_canonical_storyboard_rows(proj, bp, manifest, [])

    # Even with low fallback metadata score, stock_006 is kept & flagged as unverified
    bp_b, br_report = broll_sourcing.audit_and_score_blueprint_brolls(bp, manifest, rows, proj, cfg, local_only=True)
    assert len(bp_b.brolls) == 1
    assert bp_b.brolls[0].clip_id == "stock_006"
    assert br_report["unverified_count"] == 1
    assert br_report["rejected_count"] == 0

    # Even with low offline_rubric score, cards/pops are never removed or regenerated
    bp_c, cf_report = workflow_gates.judge_and_refine_card_copy(bp_b, rows, proj, cfg, local_only=True, threshold=0.95)
    assert len(bp_c.motion_cards) == 1
    assert bp_c.motion_cards[0].headline == "LOW OVERLAP"
    assert len(bp_c.keyword_pops) == 1
    assert len(cf_report["removed_low_fit"]) == 0
    assert cf_report["unverified_count"] == 2


def test_verified_judge_cache_reuse_and_no_unverified_overwrite(tmp_path: Path) -> None:
    cfg = _iso_cfg(tmp_path)
    proj = cfg.projects_root / "cache-proj"
    (proj / "02_index").mkdir(parents=True, exist_ok=True)
    (proj / "03_blueprint").mkdir(parents=True, exist_ok=True)
    manifest = _manifest("cache-proj")
    bp = EditBlueprint(
        project_slug="cache-proj",
        target_format="format_1_shorts",
        mentor_council=["hayden-hillier-smith"],
        lead_editor="hayden-hillier-smith",
        cuts=[EditCut(clip_id="raw_001", source_start=0.0, source_end=10.0)],
        brolls=[BrollOverlay(clip_id="stock_006", timeline_start=2.0, duration=3.3, anchor_phrase="growth")],
        motion_cards=[
            MotionOverlay(
                template="title_card",
                timeline_start=5.5,
                duration=2.0,
                headline="GROWTH DAILY",
                subtext="Problems help you grow",
                anchor_phrase="growth",
            )
        ],
    )
    rows = [{"cut_idx": 1, "start": 0.0, "end": 10.0, "purpose": "CLAIM", "spoken": "Problems help you grow every day"}]

    # Seed verified cache entries via mocked LLM
    fake_frame = proj / "temp" / "broll_relevance_frames" / "broll_00_stock_006_f1.jpg"
    fake_frame.parent.mkdir(parents=True, exist_ok=True)
    fake_frame.write_bytes(b"fake-frame-bytes")

    def _mock_llm(role: str, *, prompt: str = "", **kwargs):
        if role == "vision":
            return {"ok": True, "text": json.dumps({"score": 0.89, "relevant": True, "reason": "Verified vision match"}), "provider": "gemini", "model": "gemini-3.5-flash"}
        return {"ok": True, "text": json.dumps({"score": 0.91, "fit_meaning": 0.9, "fit_purpose": 0.9, "punchy": True, "reason": "Verified card fit"}), "provider": "gemini", "model": "gemini-3.5-flash-lite"}

    with (
        patch("tools.video_editor.broll_sourcing._extract_broll_sample_frames", return_value=[fake_frame]),
        patch("tools.video_editor.llm_router.get_role_candidates", return_value=[{"provider": "gemini", "model": "gemini-3.5-flash"}]),
        patch("tools.video_editor.llm_router.call_role", side_effect=_mock_llm),
    ):
        _, br1 = broll_sourcing.audit_and_score_blueprint_brolls(bp, manifest, rows, proj, cfg, local_only=False)
        _, cf1 = workflow_gates.judge_and_refine_card_copy(bp, rows, proj, cfg, local_only=False)
    assert br1["verified_count"] == 1
    assert cf1["verified_count"] == 1

    # Now run with local_only=True (fallback mode): must reuse cached verified results and NEVER overwrite them
    with patch("tools.video_editor.broll_sourcing._extract_broll_sample_frames", return_value=[fake_frame]):
        _, br2 = broll_sourcing.audit_and_score_blueprint_brolls(bp, manifest, rows, proj, cfg, local_only=True)
        _, cf2 = workflow_gates.judge_and_refine_card_copy(bp, rows, proj, cfg, local_only=True)
    assert br2["verified_count"] == 1
    assert br2["unverified_count"] == 0
    assert cf2["verified_count"] == 1
    assert cf2["unverified_count"] == 0


def test_council_not_run_llm_unavailable_status_and_header(tmp_path: Path) -> None:
    cfg = _iso_cfg(tmp_path)
    proj = cfg.projects_root / "llm-down"
    (proj / "02_index").mkdir(parents=True, exist_ok=True)
    (proj / "03_blueprint").mkdir(parents=True, exist_ok=True)
    manifest = _manifest("llm-down")
    bp = EditBlueprint(
        project_slug="llm-down",
        target_format="format_1_shorts",
        mentor_council=["hayden-hillier-smith"],
        lead_editor="hayden-hillier-smith",
        cuts=[EditCut(clip_id="raw_001", source_start=0.0, source_end=5.0)],
    )

    def _fail_llm(role: str, **kwargs):
        return {"ok": False, "reason": "circuit_open"}

    res = council.run_two_round_council(proj, bp, manifest, [], cfg=cfg, local_only=False, llm_call_fn=_fail_llm, max_iterations=1)
    assert res["status"] == "not_run: llm_unavailable"
    assert res["applied_count"] == 0
    assert res["score_delta"] == 0.0
    assert res["summary_note"] == "Council did not run (LLM unavailable)"

    render_storyboard_html(proj, blueprint=bp, manifest=manifest, remapped_words=[], cfg=cfg)
    html_txt = (proj / "03_blueprint" / "storyboard.html").read_text(encoding="utf-8")
    summary_block = html_txt.split('<div class="lbl">Council Summary</div>', 1)[1].split("</div>", 1)[0]
    assert "Council did not run (LLM unavailable)" in summary_block
    assert summary_block.count("Council did not run (LLM unavailable)") == 1


def test_per_provider_circuit_breaker_and_half_open_retry(tmp_path: Path) -> None:
    cfg = _iso_cfg(tmp_path)
    llm_router.reset_circuit_breakers()
    try:
        # Trip gemini breaker (2 consecutive 429s) -> groq & openrouter remain closed!
        llm_router._record_circuit_event("gemini", 429, False)
        llm_router._record_circuit_event("gemini", 429, False)
        st = llm_router.get_circuit_status()
        assert st["gemini"]["state"] == "open"
        assert st["gemini"]["time_to_reset_sec"] > 0.0
        assert st["groq"]["state"] == "closed"
        assert st["openrouter"]["state"] == "closed"

        # Simulate cooldown expiry -> transitions to half_open and allows probe
        with llm_router._STATE_LOCK:
            llm_router._CIRCUIT_UNTIL["gemini"] = time.monotonic() - 1.0
        assert llm_router._is_circuit_open("gemini") is False
        assert llm_router.get_circuit_status("gemini")["gemini"]["state"] == "half_open"

        # Failed half-open probe immediately re-opens breaker
        llm_router._record_circuit_event("gemini", 429, False)
        assert llm_router.get_circuit_status("gemini")["gemini"]["state"] == "open"

        # Cooldown expiry + successful probe closes breaker
        with llm_router._STATE_LOCK:
            llm_router._CIRCUIT_UNTIL["gemini"] = time.monotonic() - 1.0
        assert llm_router._is_circuit_open("gemini") is False
        llm_router._record_circuit_event("gemini", 200, True)
        assert llm_router.get_circuit_status("gemini")["gemini"]["state"] == "closed"

        # Preflight reports configured vs open breakers
        with patch.dict("os.environ", {"GROQ_API_KEY": "gsk_test", "GEMINI_API_KEY": "", "OPENROUTER_API_KEY": "", "CLOUDFLARE_API_TOKEN": ""}, clear=False):
            pf = llm_router.preflight_llm_check(cfg)
            assert pf["ok"] is True
            assert "groq" in pf["available_providers"]
    finally:
        llm_router.reset_circuit_breakers()
