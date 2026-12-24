"""Unit tests for Phase 1.6a gaps (1..7) and Phase 1.6b rebuilt Council (B1..B7)."""

from __future__ import annotations

from dataclasses import replace
import json
from pathlib import Path
from unittest.mock import patch

import pytest
from PIL import Image

from tools.video_editor import broll_sourcing, council, storyboard_visual, workflow_gates
from tools.video_editor.config import EditorConfig, load_config
from tools.video_editor.planner import validate_creative_gates
from tools.video_editor.schemas import (
    BrollOverlay,
    EditBlueprint,
    EditCut,
    MediaItem,
    MotionOverlay,
    MusicKeyframe,
    ProjectManifest,
    SfxTrigger,
    TranscriptSegment,
    WordTimestamp,
)


def _iso_cfg(tmp_path: Path) -> EditorConfig:
    storage = tmp_path / "storage"
    (storage / "projects").mkdir(parents=True, exist_ok=True)
    return replace(
        load_config(),
        repo_root=Path(__file__).resolve().parents[3],
        storage_root=storage,
        projects_root=storage / "projects",
    )


def _base_manifest(slug: str, *, with_stock: bool = False) -> ProjectManifest:
    items = [
        MediaItem(
            clip_id="raw_001",
            category="raw",
            media_kind="video",
            orig_filename="raw_001.mp4",
            relative_path="01_input/raw/raw_001.mp4",
            width=576,
            height=1024,
            duration_sec=40.0,
            has_audio=True,
            has_speech=True,
        )
    ]
    if with_stock:
        items.append(
            MediaItem(
                clip_id="stock_001",
                category="broll_stock",
                media_kind="video",
                orig_filename="developer_terminal_code.mp4",
                relative_path="01_input/stock_broll/stock_001.mp4",
                width=1080,
                height=1920,
                duration_sec=8.0,
                scope_notes="software engineer typing python code in terminal",
            )
        )
    return ProjectManifest(project_slug=slug, target_format="format_1_shorts", items=items)


def _make_sample_frames(proj: Path) -> list[Path]:
    frames: list[Path] = []
    for i in range(3):
        fp = proj / "temp" / f"frame_{i}.png"
        fp.parent.mkdir(parents=True, exist_ok=True)
        Image.new("RGB", (64, 64), (20 + i * 10, 40, 80)).save(fp)
        frames.append(fp)
    return frames


# ---------------------------------------------------------------------------
# Phase 1.6a Gap 1..7 verification
# ---------------------------------------------------------------------------


def test_gap1_broll_judge_retries_vision_once_logs_failure_and_marks_fallback_unverified(tmp_path: Path) -> None:
    cfg = _iso_cfg(tmp_path)
    proj = cfg.projects_root / "gap1-broll"
    frames = _make_sample_frames(proj)
    m_item = MediaItem(
        clip_id="stock_001",
        category="broll_stock",
        media_kind="video",
        orig_filename="software_terminal.mp4",
        relative_path="01_input/stock_broll/stock_001.mp4",
        scope_notes="software engineer typing terminal code",
    )

    # 1) First vision call hits rate_limit, second retry succeeds -> verified!
    attempts: list[int] = []

    def _retry_ok(role: str, **kwargs):
        attempts.append(1)
        if len(attempts) == 1:
            return {"ok": False, "reason": "quota: 429 rate limit"}
        return {
            "ok": True,
            "text": json.dumps({"score": 0.88, "relevant": True, "reason": "Matches software coding terminal"}),
            "provider": "gemini",
            "model": "gemini-3.5-flash",
        }

    with (
        patch("tools.video_editor.broll_sourcing._extract_broll_sample_frames", return_value=frames),
        patch("tools.video_editor.llm_router.get_role_candidates", return_value=[{"provider": "gemini", "model": "gemini-3.5-flash"}]),
        patch("tools.video_editor.llm_router.call_role", side_effect=_retry_ok),
    ):
        res_ok = broll_sourcing.score_broll_span_relevance(
            m_item,
            BrollOverlay(clip_id="stock_001", timeline_start=0.0, duration=4.0),
            "when you debug software problems in your terminal",
            frames,
            cfg,
            threshold=0.55,
            local_only=False,
        )
    assert len(attempts) == 2
    assert res_ok["verified"] is True
    assert res_ok["status"] == "verified"
    assert not res_ok["failure_reason"]

    # 2) Both vision calls fail -> fallback is NON-flat and explicitly marked unverified & relevant=False
    manifest = _base_manifest("gap1-broll", with_stock=True)
    bp = EditBlueprint(
        project_slug="gap1-broll",
        target_format="format_1_shorts",
        mentor_council=["hayden-hillier-smith"],
        lead_editor="hayden-hillier-smith",
        cuts=[EditCut(clip_id="raw_001", source_start=0.0, source_end=10.0)],
        brolls=[BrollOverlay(clip_id="stock_001", timeline_start=0.0, duration=4.0)],
    )
    canon = [{"cut_idx": 1, "start": 0.0, "end": 10.0, "spoken": "software developer typing terminal python code"}]
    with (
        patch("tools.video_editor.broll_sourcing._extract_broll_sample_frames", return_value=frames),
        patch("tools.video_editor.llm_router.get_role_candidates", return_value=[{"provider": "gemini", "model": "gemini-3.5-flash"}]),
        patch("tools.video_editor.llm_router.call_role", return_value={"ok": False, "reason": "quota: rate limit"}),
    ):
        _, rep = broll_sourcing.audit_and_score_blueprint_brolls(bp, manifest, canon, proj, cfg, local_only=False)

    assert rep["unverified_count"] == 1
    assert rep["verified_count"] == 0
    assert rep["kept"][0]["status"] == "unverified"
    assert rep["kept"][0]["relevant"] is False
    assert "rate_limit" in str(rep["kept"][0]["failure_reason"])
    assert rep["kept"][0]["score"] != 0.65  # Never flat 0.65


def test_gap2_gap7_card_fit_llm_scorer_non_identical_and_header_judges_line(tmp_path: Path) -> None:
    cfg = _iso_cfg(tmp_path)
    proj = cfg.projects_root / "gap2-cards"
    (proj / "02_index").mkdir(parents=True, exist_ok=True)
    (proj / "03_blueprint").mkdir(parents=True, exist_ok=True)
    manifest = _base_manifest("gap2-cards")

    bp = EditBlueprint(
        project_slug="gap2-cards",
        target_format="format_1_shorts",
        mentor_council=["hayden-hillier-smith"],
        lead_editor="hayden-hillier-smith",
        cuts=[EditCut(clip_id="raw_001", source_start=0.0, source_end=15.0)],
        motion_cards=[
            MotionOverlay(template="title_card", timeline_start=1.0, duration=2.0, headline="DEBUG PYTHON", subtext="Terminal trace"),
            MotionOverlay(template="stat_card", timeline_start=11.5, duration=2.0, headline="BUILD NOW", subtext="Deploy clean code"),
        ],
    )
    canon = [{"cut_idx": 1, "start": 0.0, "end": 15.0, "purpose": "HOOK", "spoken": "Debug python and build clean code now"}]

    # Offline -> varied scores, explicitly marked unverified
    _, off_fit = workflow_gates.judge_and_refine_card_copy(bp, canon, proj, cfg, local_only=True)
    assert off_fit["verified_count"] == 0
    assert off_fit["unverified_count"] == 2
    assert all(r["status"] == "unverified" for r in off_fit["reviews"])

    # Mock live LLM router -> individualized scores & verified status surfaced in header Judges line
    call_scores = iter([0.84, 0.92])

    def _fake_llm(role: str, **kwargs):
        sc = next(call_scores, 0.87)
        return {
            "ok": True,
            "provider": "groq",
            "model": "openai/gpt-oss-120b",
            "text": json.dumps({"score": sc, "fit_reason": f"Matched headline cleanly ({sc})", "regenerated": False}),
        }

    with (
        patch("tools.video_editor.llm_router.get_role_candidates", return_value=[{"provider": "groq", "model": "openai/gpt-oss-120b"}]),
        patch("tools.video_editor.llm_router.call_role", side_effect=_fake_llm),
    ):
        _, live_fit = workflow_gates.judge_and_refine_card_copy(bp, canon, proj, cfg, local_only=False)

    assert live_fit["verified_count"] == 2
    assert live_fit["unverified_count"] == 0
    assert len({r["score"] for r in live_fit["reviews"]}) == 2
    assert "groq:openai/gpt-oss-120b" in live_fit["scorers"]

    sb = storyboard_visual.render_storyboard_html(proj, blueprint=bp, manifest=manifest, cfg=cfg)
    html_txt = Path(sb["html_path"]).read_text(encoding="utf-8")
    md_txt = Path(sb["md_path"]).read_text(encoding="utf-8")
    assert "Judges (Relevance &amp; Card Fit)" in html_txt
    assert "groq:openai/gpt-oss-120b" in html_txt
    assert "2 verified" in html_txt
    assert "**Judges**:" in md_txt


def test_gap3_gap4_gap5_stale_rationale_guard_exact_beat_card_map_and_prune(tmp_path: Path) -> None:
    cfg = _iso_cfg(tmp_path)
    proj = cfg.projects_root / "gap345"
    (proj / "02_index").mkdir(parents=True, exist_ok=True)
    (proj / "03_blueprint").mkdir(parents=True, exist_ok=True)
    manifest = _base_manifest("gap345", with_stock=True)

    # Beat 5 [24.0, 28.48), Beat 6 [28.48, 33.48): card SQUARE FOOT BUILD at 28.50s must belong ONLY to Beat 6!
    bp = EditBlueprint(
        project_slug="gap345",
        target_format="format_1_shorts",
        mentor_council=["hayden-hillier-smith"],
        lead_editor="hayden-hillier-smith",
        cuts=[
            EditCut(clip_id="raw_001", source_start=0.0, source_end=28.48),
            EditCut(clip_id="raw_001", source_start=28.50, source_end=33.50),
        ],
        motion_cards=[
            MotionOverlay(template="title_card", timeline_start=28.50, duration=2.2, headline="SQUARE FOOT BUILD", subtext="Codehub growth")
        ],
    )
    rows = workflow_gates.build_canonical_storyboard_rows(proj, bp, manifest, [])
    assert [c.headline for c in rows[0]["active_cards"]] == []
    assert [c.headline for c in rows[1]["active_cards"]] == ["SQUARE FOOT BUILD"]

    # Stale council_storyboard naming absent assets/cards/effects MUST trigger validate_blueprint_rationales_and_sync errors
    csb_payload = {
        "beat_rationales": {
            "1": "Place stock_002 on beat 5 and study_charts macro with code_diff_scene",
        },
        "beat_diffs": [
            {"cut_index": 1, "seat": "ben", "field": "brolls", "before": "none", "after": "stock_003 (2.45s)", "reason": "stale stock_002"}
        ],
        "rejected_notes": [{"seat": "s", "note": "study_charts", "reason": "stale"}],
    }
    (proj / "03_blueprint" / "council_storyboard.json").write_text(json.dumps(csb_payload), encoding="utf-8")
    sync_errs = workflow_gates.validate_blueprint_rationales_and_sync(bp, csb_payload, rows)
    assert any("stock_002" in e or "code_diff_scene" in e or "study_charts" in e or "stock_003" in e for e in sync_errs)

    pruned = workflow_gates.prune_stale_council_artifacts(proj, bp, rows)
    assert isinstance(pruned, dict)
    assert workflow_gates.validate_blueprint_rationales_and_sync(bp, pruned, rows) == []

    # Cut transition named like a catalog effect (e.g. light_leak) must NOT falsely fail rationale sync
    tr_bp = EditBlueprint(
        project_slug="gap345-tr",
        target_format="format_1_shorts",
        mentor_council=["hayden-hillier-smith"],
        lead_editor="hayden-hillier-smith",
        cuts=[
            EditCut(clip_id="raw_001", source_start=0.0, source_end=4.0),
            EditCut(clip_id="raw_001", source_start=4.1, source_end=8.0, transition_in="light_leak", is_topic_change=True),
        ],
    )
    tr_rows = workflow_gates.build_canonical_storyboard_rows(proj, tr_bp, manifest, [])
    assert workflow_gates.validate_blueprint_rationales_and_sync(tr_bp, {}, tr_rows) == []

    # beat_sheet.md regenerated from current blueprint contains current timing & no stale tokens
    bs_p = workflow_gates.regenerate_beat_sheet_from_blueprint(proj, bp, rows)
    bs_txt = bs_p.read_text(encoding="utf-8")
    assert "SQUARE FOOT BUILD" in bs_txt
    assert "study_charts" not in bs_txt


def test_gap6_sfx_and_music_reconcile_and_validate_cta_lift(tmp_path: Path) -> None:
    cfg = _iso_cfg(tmp_path)
    proj = cfg.projects_root / "gap6-sfx"
    manifest = _base_manifest("gap6-sfx")
    bp = EditBlueprint(
        project_slug="gap6-sfx",
        target_format="format_1_shorts",
        mentor_council=["hayden-hillier-smith"],
        lead_editor="hayden-hillier-smith",
        cuts=[
            EditCut(clip_id="raw_001", source_start=0.0, source_end=5.0),
            EditCut(clip_id="raw_001", source_start=5.1, source_end=10.1),
        ],
        sfx=[
            SfxTrigger(sfx_name="whoosh", timeline_at=1.2, anchor_phrase="next"),  # drifted >0.3s from "next." at 7.4s
            SfxTrigger(sfx_name="pop", timeline_at=3.0, anchor_phrase="card:REMOVED"),  # orphaned
        ],
        music_keyframes=[MusicKeyframe(timeline_at=4.6, volume_db=-14.0)],  # wrong: placed in Beat 1 instead of CTA Beat 2 (5.0s)
    )
    segs = [
        TranscriptSegment(id=1, clip_id="raw_001", start=0.0, end=5.0, text="Think", words=[WordTimestamp(word="Think", start=0.2, end=0.8)]),
        TranscriptSegment(id=2, clip_id="raw_001", start=5.1, end=10.1, text="See you next.", words=[WordTimestamp(word="See", start=5.2, end=5.6), WordTimestamp(word="you", start=5.7, end=6.0), WordTimestamp(word="next.", start=7.5, end=8.1)]),
    ]
    from tools.video_editor.captions import time_remap

    remapped = time_remap(segs, bp.cuts)
    canon = workflow_gates.build_canonical_storyboard_rows(proj, bp, manifest, remapped, transcript_segments=segs)

    pre_issues = workflow_gates.validate_sfx_and_music_cues(bp, canon, remapped)
    assert any("SFX_UNALIGNED" in x for x in pre_issues)
    assert any("SFX_ORPHANED" in x for x in pre_issues)
    assert any("MUSIC_LIFT_NOT_AT_CTA" in x for x in pre_issues)

    # Creative gates block orphaned / misplaced music lift too
    cg_bad = validate_creative_gates(bp, manifest, proj, remapped, strict_anchors=True)
    assert any("MUSIC_LIFT_NOT_AT_CTA" in e or "SFX_ORPHANED" in e or "SFX_UNALIGNED" in e for e in cg_bad["errors"])

    fixed_bp, actions = workflow_gates.reconcile_sfx_and_music_cues(bp, canon, remapped)
    assert actions
    assert workflow_gates.validate_sfx_and_music_cues(fixed_bp, canon, remapped) == []
    assert fixed_bp.music_keyframes[-1].timeline_at == pytest.approx(5.0)
    # Coincident CTA music keyframes within 0.15s deduplicate cleanly
    bp_dup_kf = fixed_bp.model_copy(deep=True)
    bp_dup_kf.music_keyframes.append(MusicKeyframe(timeline_at=5.0, volume_db=-14.5))
    deduped_bp, _ = workflow_gates.reconcile_sfx_and_music_cues(bp_dup_kf, canon, remapped)
    assert len(deduped_bp.music_keyframes) == 1
    assert deduped_bp.music_keyframes[0].volume_db == pytest.approx(-14.5)


# ---------------------------------------------------------------------------
# Phase 1.6b Council Rebuild Tests (B1..B7)
# ---------------------------------------------------------------------------


def test_b1_select_council_signals_from_video_brief_and_auto_prompt(tmp_path: Path) -> None:
    cfg = _iso_cfg(tmp_path)
    proj = cfg.projects_root / "b1-sig"
    (proj / "02_index").mkdir(parents=True, exist_ok=True)
    (proj / "00_brief").mkdir(parents=True, exist_ok=True)
    (proj / "02_index" / "VIDEO_BRIEF.md").write_text(
        "# Video Brief\n\n- **Niche**: `software & coding`\n- **Language**: `English`\n- **Post Intent**: `behind_the_scenes`\n- **Client IG Handle**: `@code.hub.india`\n",
        encoding="utf-8",
    )
    (proj / "00_brief" / "AUTO_PROMPT.md").write_text(
        "- **Niche & Intent**: `software & coding` / `behind_the_scenes`\n",
        encoding="utf-8",
    )
    data = council.select_council(proj, target_format="format_1_shorts", repo_root=cfg.repo_root)
    assert data["signals"]["niche"] == "software & coding"
    assert data["signals"]["language"] == "English"
    assert data["signals"]["intent"] == "behind_the_scenes"
    # Rule 5: Indian handle/location does NOT trigger India/Hinglish seats when spoken language is English
    assert data["signals"]["is_india_or_hinglish"] is False
    assert any(s["slug"] == "harry-dry" for s in data["seats"])
    assert 8 <= len(data["seats"]) <= 12


def test_b2_schema_retry_and_explicit_snapping(tmp_path: Path) -> None:
    cfg = _iso_cfg(tmp_path)
    proj = cfg.projects_root / "b2-snap"
    (proj / "02_index").mkdir(parents=True, exist_ok=True)
    (proj / "03_blueprint").mkdir(parents=True, exist_ok=True)
    manifest = _base_manifest("b2-snap")
    bp = EditBlueprint(
        project_slug="b2-snap",
        target_format="format_1_shorts",
        mentor_council=["hayden-hillier-smith", "ben-marriott"],
        lead_editor="hayden-hillier-smith",
        cuts=[
            EditCut(clip_id="raw_001", source_start=0.0, source_end=4.0, zoom_punch="punch_in"),
            EditCut(clip_id="raw_001", source_start=4.1, source_end=8.0, zoom_punch="punch_in"),
            EditCut(clip_id="raw_001", source_start=8.1, source_end=12.0, zoom_punch="punch_in"),
        ],
    )
    retry_prompts: list[str] = []

    def _fake_llm(role: str, **kwargs):
        p = str(kwargs.get("prompt") or "")
        if "Round 2 Merge" in p:
            return {"ok": False, "reason": "skip_to_deterministic"}
        if "PREVIOUS VALIDATOR ERRORS" in p:
            retry_prompts.append(p)
        # Keep non-enum values even after retry so explicit snapping triggers & logs!
        if "ben-marriott" in p.lower() or "Motion" in p:
            return {
                "ok": True,
                "text": json.dumps(
                    {
                        "summary": "Snap test ops",
                        "ops": [
                            {"beat_id": 1, "op": "set_transition", "value": "J-cut", "why": "Lead audio pre-lap", "criterion": "Pacing", "expected_effect": "Smooth hook lead", "confidence": 0.9},
                            {"beat_id": 2, "op": "set_zoom", "value": "0.95", "why": "Subtle push", "criterion": "Zoom", "expected_effect": "Break streak", "confidence": 0.85},
                            {"beat_id": 3, "op": "set_crop", "value": "center", "why": "Full frame", "criterion": "Framing", "expected_effect": "Clear subject", "confidence": 0.8},
                        ],
                    }
                ),
            }
        return {
            "ok": True,
            "text": json.dumps(
                {
                    "summary": "High zoom punch",
                    "ops": [
                        {"beat_id": 1, "op": "set_zoom", "value": "high", "why": "Hook emphasis", "criterion": "Hook", "expected_effect": "Impact", "confidence": 0.9},
                    ],
                }
            ),
        }

    res = council.run_two_round_council(proj, bp, manifest, [], niche="software & coding", cfg=cfg, local_only=False, llm_call_fn=_fake_llm, max_iterations=1)
    assert len(retry_prompts) >= 1  # Validation retry occurred
    assert res["invalid_proposals_after_schema"] == 0
    snap_pairs = {(s["raw_value"], s["snapped_op"], s["snapped_value"]) for s in res["snap_log"]}
    assert ("J-cut", "set_audio_lead", -0.25) in snap_pairs
    assert ("0.95", "set_zoom", "smooth_push") in snap_pairs
    assert ("center", "set_crop", "center_fill") in snap_pairs
    assert ("high", "set_zoom", "punch_in") in snap_pairs

    upd = EditBlueprint.model_validate_json((proj / "03_blueprint" / "edit_blueprint.json").read_text(encoding="utf-8"))
    assert upd.cuts[0].audio_lead_sec == pytest.approx(-0.25)
    assert upd.cuts[0].zoom_punch == "punch_in"
    assert upd.cuts[1].zoom_punch == "smooth_push"
    assert upd.cuts[2].crop_mode == "center_fill"


def test_b3_b4_lead_omission_revert_critique_iteration_and_noop_report(tmp_path: Path) -> None:
    cfg = _iso_cfg(tmp_path)
    proj = cfg.projects_root / "b34-critique"
    (proj / "02_index").mkdir(parents=True, exist_ok=True)
    (proj / "03_blueprint").mkdir(parents=True, exist_ok=True)
    manifest = _base_manifest("b34-critique")
    bp = EditBlueprint(
        project_slug="b34-critique",
        target_format="format_1_shorts",
        mentor_council=["hayden-hillier-smith", "jenny-hoyos", "ben-marriott"],
        lead_editor="hayden-hillier-smith",
        cuts=[
            EditCut(clip_id="raw_001", source_start=0.0, source_end=4.0, zoom_punch="punch_in"),
            EditCut(clip_id="raw_001", source_start=4.1, source_end=8.0, zoom_punch="punch_in"),
        ],
    )
    # Mark cut 2 as faceless screen shot
    (proj / "03_blueprint" / "raw_visual_matches.json").write_text(
        json.dumps({"cuts": [{"cut_idx": 1, "has_face": True, "is_screen": False}, {"cut_idx": 2, "has_face": False, "is_screen": True}]}),
        encoding="utf-8",
    )

    iter_calls = 0

    def _critique_llm(role: str, **kwargs):
        nonlocal iter_calls
        p = str(kwargs.get("prompt") or "")
        if "Round 2 Merge" in p:
            return {"ok": True, "text": "{}"}  # Omits lead_decision -> must trigger deterministic merge!
        if "Critique Feedback from Prior Iteration" in p:
            iter_calls += 1
            return {
                "ok": True,
                "text": json.dumps(
                    {
                        "summary": "Iter 2 follow-up ops",
                        "ops": [
                            {"beat_id": 2, "op": "set_transition", "value": "whip", "why": "Topic transition", "criterion": "Transitions", "expected_effect": "Flow", "confidence": 0.9},
                            {"beat_id": 2, "op": "set_zoom", "value": "screen_zoom", "why": "Zoom code", "criterion": "Framing", "expected_effect": "Readable UI", "confidence": 0.9},
                        ],
                    }
                ),
            }
        # Iteration 1: 1 valid op + 1 validator-breaking op (overlap trim_cut) + 1 face-required on faceless beat
        if "ben-marriott" in p.lower() or "Motion" in p:
            return {
                "ok": True,
                "text": json.dumps(
                    {
                        "summary": "Motion proposal",
                        "ops": [
                            {"beat_id": 1, "op": "set_zoom", "value": "smooth_push", "why": "Break streak", "criterion": "Zoom", "expected_effect": "Calm push", "confidence": 0.9},
                            {"beat_id": 2, "op": "trim_cut", "value": {"source_start": 3.5, "source_end": 8.0}, "why": "Overlap break", "criterion": "Trim", "expected_effect": "Bad overlap", "confidence": 0.8},
                            {"beat_id": 2, "op": "add_effect", "value": "text_behind_head", "why": "Face effect on screen", "criterion": "Effect", "expected_effect": "Blocked on faceless", "confidence": 0.7},
                        ],
                    }
                ),
            }
        return {"ok": True, "text": json.dumps({"summary": "No change yet", "ops": []})}

    res = council.run_two_round_council(proj, bp, manifest, [], niche="software & coding", cfg=cfg, local_only=False, llm_call_fn=_critique_llm, max_iterations=3)
    assert "lead_decision: deterministic" in res["lead_decision"]
    assert res["iterations"] >= 2
    assert iter_calls >= 1
    assert any("overlap" in str(r["reason"]).lower() for r in res["reverted_ops"])
    assert any("face" in str(r["reason"]).lower() for r in res["rejected_notes"])
    assert res["applied_count"] >= 2

    # Persistent zero-op -> status == "council no-op" surfaced visibly in HTML header
    proj_noop = cfg.projects_root / "b4-noop"
    (proj_noop / "02_index").mkdir(parents=True, exist_ok=True)
    (proj_noop / "03_blueprint").mkdir(parents=True, exist_ok=True)
    res_noop = council.run_two_round_council(proj_noop, bp, manifest, [], niche="software & coding", cfg=cfg, local_only=True)
    assert res_noop["status"] == "council no-op"
    assert res_noop["applied_count"] == 0
    sb_noop = storyboard_visual.render_storyboard_html(proj_noop, blueprint=bp, manifest=manifest, cfg=cfg)
    assert "council no-op" in Path(sb_noop["html_path"]).read_text(encoding="utf-8").lower()


def test_b5_all_17_ops_execute_cleanly_and_storyboard_ui_surfaces_per_seat_stats(tmp_path: Path) -> None:
    cfg = _iso_cfg(tmp_path)
    proj = cfg.projects_root / "b5-all17"
    (proj / "02_index").mkdir(parents=True, exist_ok=True)
    (proj / "03_blueprint").mkdir(parents=True, exist_ok=True)
    manifest = _base_manifest("b5-all17", with_stock=True)
    bp = EditBlueprint(
        project_slug="b5-all17",
        target_format="format_1_shorts",
        mentor_council=["hayden-hillier-smith", "ben-marriott"],
        lead_editor="hayden-hillier-smith",
        cuts=[
            EditCut(clip_id="raw_001", source_start=0.0, source_end=4.0),
            EditCut(clip_id="raw_001", source_start=4.1, source_end=8.1),
            EditCut(clip_id="raw_001", source_start=8.2, source_end=12.2),
        ],
    )
    rows = workflow_gates.build_canonical_storyboard_rows(proj, bp, manifest, [])

    all_ops = [
        {"beat_id": 2, "op": "set_transition", "value": "whip", "why": "Topic cut", "seat": "ben-marriott"},
        {"beat_id": 2, "op": "set_zoom", "value": "smooth_push", "why": "Gentle push", "seat": "ben-marriott"},
        {"beat_id": 1, "op": "set_crop", "value": "face_focus", "why": "Hook focus", "seat": "hayden"},
        {"beat_id": 1, "op": "add_effect", "value": "punch_zoom", "why": "Hook pop", "seat": "ben-marriott"},
        {"beat_id": 1, "op": "add_card", "value": {"template": "title_card", "headline": "LIVE DEMO", "subtext": "Debug fast", "y_anchor": "top", "anchor_phrase": "live demo"}, "why": "Title", "seat": "gary"},
        {"beat_id": 1, "op": "edit_card_copy", "value": {"headline": "REAL DEBUG", "subtext": "Step by step"}, "why": "Tighten", "seat": "gary"},
        {"beat_id": 2, "op": "add_keyword_pop", "value": {"small_line": "STEP ONE", "accent_line": "PROFILE", "anchor_phrase": "profile"}, "why": "Callout", "seat": "gary"},
        {"beat_id": 2, "op": "add_broll_query", "value": "stock_001", "why": "Terminal clip", "seat": "ben-marriott"},
        {"beat_id": 2, "op": "remove_broll", "value": "stock_001", "why": "Show speaker", "seat": "hayden"},
        {"beat_id": 1, "op": "remove_effect", "value": "punch_zoom", "why": "Minimal hook", "seat": "peter"},
        {"beat_id": 3, "op": "trim_cut", "value": {"start_delta": 0.1, "end_delta": -0.1}, "why": "Tighten pause", "seat": "hayden"},
        {"beat_id": 2, "op": "set_audio_lead", "value": -0.2, "why": "J-cut flow", "seat": "peter"},
        {"beat_id": 2, "op": "set_sfx", "value": "whoosh", "why": "Transition hit", "seat": "peter"},
        {"beat_id": 3, "op": "set_music_cue", "value": "lift", "why": "CTA energy", "seat": "hayden-hillier-smith"},
        {"beat_id": 1, "op": "set_grade", "value": "moody_contrast", "why": "Contrast look", "seat": "hayden-hillier-smith"},
        {"beat_id": 1, "op": "set_caption_style", "value": "clean_minimal", "why": "Readable style", "seat": "hayden-hillier-smith"},
        {"beat_id": 2, "op": "reorder_hook", "value": 2, "why": "Strongest opener first", "seat": "jenny"},
    ]
    assert {o["op"] for o in all_ops} == set(council.VALID_COUNCIL_OPS)

    cur = bp
    diffs = 0
    for op_item in all_ops:
        cur, d, err = council._apply_single_council_op(cur, op_item, rows, project_dir=proj, manifest=manifest, segments=[])
        assert err is None, f"Op {op_item['op']} failed unexpectedly: {err}"
        if d is not None:
            diffs += 1
        if op_item["op"] in {"trim_cut", "reorder_hook"}:
            rows = workflow_gates.build_canonical_storyboard_rows(proj, cur, manifest, [])

    assert diffs == len(all_ops)
    assert cur.caption_style == "clean_minimal"
    assert cur.unified_grade == "moody_contrast"
    assert len(cur.music_keyframes) == 1
    assert len(cur.sfx) == 1

    # Verify bare template add_card without copy is rejected and over-long copy is rejected without word slicing
    _, _, bad_card_err = council._apply_single_council_op(
        bp, {"beat_id": 2, "op": "add_card", "value": "callout", "why": "bare template", "seat": "gary"}, rows, project_dir=proj, manifest=manifest, segments=[]
    )
    assert bad_card_err is not None
    _, _, overlong_err = council._apply_single_council_op(
        bp,
        {"beat_id": 2, "op": "add_card", "value": {"template": "callout", "copy": "Follow code hub for daily dev tips", "anchor_phrase": "code hub"}, "why": "too long", "seat": "gary"},
        rows,
        project_dir=proj,
        manifest=manifest,
        segments=[],
    )
    assert overlong_err is not None

    # Also verify UI rendering surfaces per_seat stats, snap_log, and 'ops applied, score X -> Y'
    csb_demo = {
        "mode": "two_round_schema_merged",
        "status": "ok",
        "lead_editor": "hayden-hillier-smith",
        "lead_decision": "lead_decision: deterministic: Merged 17 ops",
        "applied_count": 17,
        "score_before": 3.45,
        "score_after": 4.35,
        "iterations": 1,
        "seat_opinions": [{"seat": "hayden-hillier-smith", "status": "accepted", "summary": "Applied pacing refinements"}],
        "per_seat": {"hayden-hillier-smith": {"proposed": 4, "accepted": 4, "modified": 0, "rejected": 0, "score_before": 3.45, "score_after": 4.35}},
        "snap_log": [{"seat": "ben-marriott", "beat_id": 2, "raw_op": "set_transition", "raw_value": "J-cut", "snapped_op": "set_audio_lead", "snapped_value": -0.25, "reason": "Snapped J-cut"}],
    }
    (proj / "03_blueprint" / "council_storyboard.json").write_text(json.dumps(csb_demo), encoding="utf-8")
    sb_res = storyboard_visual.render_storyboard_html(proj, blueprint=cur, manifest=manifest, cfg=cfg)
    html_ui = Path(sb_res["html_path"]).read_text(encoding="utf-8")
    assert "17 ops applied, score 3.45 -&gt; 4.35" in html_ui or "17 ops applied, score 3.45 -> 4.35" in html_ui
    assert "proposed=4, accepted=4" in html_ui
    assert "SNAP [ben-marriott Beat #2]" in html_ui
    assert "<details" in html_ui.lower()
