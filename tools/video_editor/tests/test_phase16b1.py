from __future__ import annotations

import json
from dataclasses import replace
from pathlib import Path

from tools.video_editor import council, workflow_gates
from tools.video_editor.config import EditorConfig, load_config
from tools.video_editor.schemas import (
    BrollOverlay,
    EditBlueprint,
    EditCut,
    KeywordPopOverlay,
    MediaItem,
    MotionOverlay,
    ProjectManifest,
    SfxTrigger,
)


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
                clip_id="stock_001",
                category="broll_stock",
                media_kind="video",
                orig_filename="code.mp4",
                relative_path="01_input/broll_stock/code.mp4",
                width=1080,
                height=1920,
                duration_sec=5.0,
            ),
        ],
    )


def test_locks_block_without_operator_note_and_log_requests(tmp_path: Path) -> None:
    cfg = _iso_cfg(tmp_path)
    proj = cfg.projects_root / "locks-proj"
    (proj / "02_index").mkdir(parents=True, exist_ok=True)
    (proj / "03_blueprint").mkdir(parents=True, exist_ok=True)
    manifest = _manifest("locks-proj")
    bp = EditBlueprint(
        project_slug="locks-proj",
        target_format="format_1_shorts",
        caption_style="clean_minimal",
        unified_grade="warm_film",
        mentor_council=["hayden-hillier-smith", "ben-marriott"],
        lead_editor="hayden-hillier-smith",
        cuts=[
            EditCut(clip_id="raw_001", source_start=0.0, source_end=5.0, crop_mode="face_focus"),
            EditCut(clip_id="raw_001", source_start=5.1, source_end=10.1, crop_mode="center_fill", zoom_punch="none"),
        ],
        keyword_pops=[
            KeywordPopOverlay(
                small_line="THINK YOU KNOW",
                accent_line="EVERYTHING?",
                timeline_start=1.1,
                duration=1.3,
                anchor_phrase="everything",
                y_pct=0.18,
            )
        ],
    )
    (proj / "03_blueprint" / "targets.json").write_text(
        json.dumps({"source": "ig_style:00_reference", "avg_shot_len_sec": 5.0, "recommended_grade": "warm_film"}),
        encoding="utf-8",
    )

    def _mock_llm(role: str, *, prompt: str = "", **kwargs):
        if "Round 2 Merge" in prompt:
            return {"ok": True, "text": json.dumps({"lead_decision": "Merge", "decisions": []})}
        return {
            "ok": True,
            "text": json.dumps(
                {
                    "summary": "Propose locked change as request",
                    "criteria_scores": {"Clarity": 4},
                    "ops": [
                        {"beat_id": 1, "op": "reorder_hook", "value": 2, "op_mode": "request", "why": "Request hook swap"},
                        {"beat_id": 2, "op": "set_zoom", "value": "punch_in", "why": "Zoom screen beat"},
                    ],
                }
            ),
        }

    res = council.run_two_round_council(proj, bp, manifest, [], cfg=cfg, llm_call_fn=_mock_llm, max_iterations=1)
    assert (proj / "03_blueprint" / "locks.json").is_file()
    assert len(res["lock_requests"]) >= 1
    updated = EditBlueprint.model_validate_json((proj / "03_blueprint" / "edit_blueprint.json").read_text(encoding="utf-8"))
    assert updated.cuts[1].zoom_punch == "none"
    assert updated.cuts[0].source_start == 0.0


def test_scope_global_blocked_for_beat_seats_and_flip_flop_deduped(tmp_path: Path) -> None:
    cfg = _iso_cfg(tmp_path)
    proj = cfg.projects_root / "scope-proj"
    (proj / "02_index").mkdir(parents=True, exist_ok=True)
    (proj / "03_blueprint").mkdir(parents=True, exist_ok=True)
    manifest = _manifest("scope-proj")
    bp = EditBlueprint(
        project_slug="scope-proj",
        target_format="format_1_shorts",
        mentor_council=["hayden-hillier-smith", "ben-marriott"],
        lead_editor="hayden-hillier-smith",
        cuts=[EditCut(clip_id="raw_001", source_start=0.0, source_end=5.0)],
    )
    rows = workflow_gates.build_canonical_storyboard_rows(proj, bp, manifest, [])

    # Beat-scoped seat cannot change global caption_style
    _, _, err = council._apply_single_council_op(
        bp,
        {"beat_id": 1, "op": "set_caption_style", "value": "hormozi_pop", "why": "Change style", "seat": "ben-marriott"},
        rows,
        project_dir=proj,
        manifest=manifest,
        lead_slug="hayden-hillier-smith",
    )
    assert err is not None and "Scope violation" in err

    # Flip-flop dedupe keeps only lead's decision
    ops = [
        {"op_id": "ben_1_0", "seat": "ben-marriott", "beat_id": 1, "op": "set_zoom", "value": "punch_in", "confidence": 0.9},
        {"op_id": "hayden_1_0", "seat": "hayden-hillier-smith", "beat_id": 1, "op": "set_zoom", "value": "smooth_push", "confidence": 0.8},
    ]
    kept, flips = council.dedupe_scope_flip_flops(ops, "hayden-hillier-smith")
    assert len(kept) == 1
    assert kept[0]["value"] == "smooth_push"
    assert len(flips) == 1


def test_persona_slogan_dangling_word_and_language_gate_rejected() -> None:
    ok_slogan, errs_slogan = workflow_gates.validate_card_pop_copy(
        "NO VIRAL TRICKS",
        "Just build daily projects",
        beat_spoken="When new problems come up you build projects",
        spoken_language="English",
    )
    assert not ok_slogan
    assert any("persona ethos" in e.lower() for e in errs_slogan)

    ok_dangle, errs_dangle = workflow_gates.validate_card_pop_copy(
        "PROBLEMS JUST",
        "Solve coding bugs daily",
        beat_spoken="When new problems come up",
        spoken_language="English",
    )
    assert not ok_dangle
    assert any("dangling word" in e.lower() for e in errs_dangle)

    ok_lang, errs_lang = workflow_gates.validate_card_pop_copy(
        "YEH DEKHO",
        "Problems help you grow",
        beat_spoken="Problems help you grow",
        spoken_language="English",
    )
    assert not ok_lang
    assert any("hindi/hinglish" in e.lower() for e in errs_lang)


def test_signals_hinglish_only_from_transcript_and_harry_dry_kept(tmp_path: Path) -> None:
    cfg = _iso_cfg(tmp_path)
    proj = cfg.projects_root / "sig-en"
    (proj / "02_index").mkdir(parents=True, exist_ok=True)
    (proj / "02_index" / "VIDEO_BRIEF.md").write_text(
        "- **Niche**: `software`\n- **Language**: `English`\n- **Client IG Handle**: `@code.hub.india`\n",
        encoding="utf-8",
    )
    (proj / "02_index" / "transcript.json").write_text(
        json.dumps([{"start": 0.0, "end": 4.0, "text": "When new problems come up you build better software."}]),
        encoding="utf-8",
    )
    data_en = council.select_council(proj, repo_root=cfg.repo_root)
    assert data_en["signals"]["is_india_or_hinglish"] is False
    assert any(s["slug"] == "harry-dry" for s in data_en["seats"])

    # Now switch transcript to spoken Hinglish -> triggers Hinglish seats while STILL keeping harry-dry
    (proj / "02_index" / "transcript.json").write_text(
        json.dumps([{"start": 0.0, "end": 4.0, "text": "Aaj hum dekhenge ki yeh problem kaise solve karna hai bhai."}]),
        encoding="utf-8",
    )
    data_hi = council.select_council(proj, repo_root=cfg.repo_root)
    assert data_hi["signals"]["is_india_or_hinglish"] is True
    assert any(s["slug"] == "harry-dry" for s in data_hi["seats"])
    assert any(s["slug"] == "martin-noronha" for s in data_hi["seats"])


def test_placement_under_broll_and_time_drift_rejected(tmp_path: Path) -> None:
    cfg = _iso_cfg(tmp_path)
    proj = cfg.projects_root / "place-proj"
    (proj / "02_index").mkdir(parents=True, exist_ok=True)
    (proj / "03_blueprint").mkdir(parents=True, exist_ok=True)
    manifest = _manifest("place-proj")
    bp = EditBlueprint(
        project_slug="place-proj",
        target_format="format_1_shorts",
        mentor_council=["hayden-hillier-smith"],
        lead_editor="hayden-hillier-smith",
        cuts=[EditCut(clip_id="raw_001", source_start=0.0, source_end=5.0, crop_mode="face_focus")],
        brolls=[BrollOverlay(clip_id="stock_001", timeline_start=0.0, duration=4.5, placement="fullscreen")],
    )
    rows = workflow_gates.build_canonical_storyboard_rows(proj, bp, manifest, [])

    _, _, err_br = council._apply_single_council_op(
        bp,
        {"beat_id": 1, "op": "add_effect", "value": "spotlight", "why": "Highlight speaker", "seat": "hayden-hillier-smith"},
        rows,
        project_dir=proj,
        manifest=manifest,
        cuts_visual={1: {"has_face": True}},
    )
    assert err_br is not None and "fullscreen B-roll" in err_br

    _, _, err_drift = council._apply_single_council_op(
        bp,
        {"beat_id": 1, "op": "add_effect", "value": "rgb_glitch", "timeline_at": 9.5, "why": "Out of beat", "seat": "hayden-hillier-smith"},
        rows,
        project_dir=proj,
        manifest=manifest,
        cuts_visual={1: {"has_face": True}},
    )
    assert err_drift is not None and ">0.3s" in err_drift


def test_overlay_budget_consistency_and_whip_sfx_limits(tmp_path: Path) -> None:
    proj = tmp_path / "ov-proj"
    (proj / "02_index").mkdir(parents=True, exist_ok=True)
    (proj / "03_blueprint").mkdir(parents=True, exist_ok=True)
    manifest = _manifest("ov-proj")
    bp = EditBlueprint(
        project_slug="ov-proj",
        target_format="format_1_shorts",
        mentor_council=["hayden-hillier-smith"],
        lead_editor="hayden-hillier-smith",
        cuts=[
            EditCut(clip_id="raw_001", source_start=0.0, source_end=2.5, transition_in="whip", transition_preset="whip"),
            EditCut(clip_id="raw_001", source_start=2.6, source_end=5.1, transition_in="whip", transition_preset="whip"),
        ],
        keyword_pops=[
            KeywordPopOverlay(small_line="DAILY", accent_line="PROBLEMS", timeline_start=0.5, duration=1.3, anchor_phrase="problems", y_pct=0.18, accent_color="#38BDF8"),
            KeywordPopOverlay(small_line="DAILY", accent_line="BUGS", timeline_start=1.9, duration=1.3, anchor_phrase="bugs", y_pct=0.24, accent_color="#FACC15"),
        ],
        sfx=[
            SfxTrigger(sfx_name="whoosh", timeline_at=0.5, anchor_phrase="problems"),
            SfxTrigger(sfx_name="whoosh", timeline_at=0.9, anchor_phrase="bugs"),
        ],
    )
    rows = workflow_gates.build_canonical_storyboard_rows(proj, bp, manifest, [])
    errs = workflow_gates.validate_overlay_budget_and_consistency(bp, rows, proj)
    assert any("KeywordPops" in e for e in errs)
    assert any("Inconsistent KeywordPop styles" in e for e in errs)
    assert any("whip transitions" in e for e in errs)
    assert any("Duplicate SFX" in e for e in errs)


def test_fit_enforcement_removes_low_fit_and_prunes_ghost_reviews(tmp_path: Path) -> None:
    cfg = _iso_cfg(tmp_path)
    proj = cfg.projects_root / "fit-rem"
    (proj / "02_index").mkdir(parents=True, exist_ok=True)
    (proj / "03_blueprint").mkdir(parents=True, exist_ok=True)
    bp = EditBlueprint(
        project_slug="fit-rem",
        target_format="format_1_shorts",
        mentor_council=["hayden-hillier-smith"],
        lead_editor="hayden-hillier-smith",
        cuts=[EditCut(clip_id="raw_001", source_start=0.0, source_end=10.0)],
        motion_cards=[
            MotionOverlay(template="title_card", timeline_start=1.0, duration=2.0, headline="PROBLEMS HELP GROW", subtext="Every bug teaches you", anchor_phrase="problems"),
            MotionOverlay(template="title_card", timeline_start=6.0, duration=2.0, headline="WEAK CARD", subtext="Unrelated filler text", anchor_phrase="bugs"),
        ],
    )
    canon = [{"cut_idx": 1, "start": 0.0, "end": 10.0, "purpose": "CLAIM", "spoken": "Problems help you grow when bugs happen"}]

    def _mock_fit(role: str, *, prompt: str = "", **kwargs):
        if "WEAK CARD" in prompt or "Unrelated" in prompt:
            return {"ok": True, "text": json.dumps({"score": 0.35, "fit_meaning": 0.3, "fit_purpose": 0.4, "punchy": True, "reason": "Weak fit"})}
        return {"ok": True, "text": json.dumps({"score": 0.88, "fit_meaning": 0.9, "fit_purpose": 0.85, "punchy": True, "reason": "Strong fit"})}

    from unittest.mock import patch

    with (
        patch("tools.video_editor.llm_router.get_role_candidates", return_value=[{"provider": "mock", "model": "mock-text"}]),
        patch("tools.video_editor.llm_router.call_role", side_effect=_mock_fit),
    ):
        updated, res = workflow_gates.judge_and_refine_card_copy(bp, canon, proj, cfg, local_only=False)

    assert len(updated.motion_cards) == 1
    assert updated.motion_cards[0].headline == "PROBLEMS HELP GROW"
    assert len(res["reviews"]) == 1
    assert len(res["removed_low_fit"]) == 1
    status = workflow_gates.summarize_judges_status(proj)
    assert status["card_fit_verified"] == 1


def test_net_change_gate_reverts_regression_and_cosmetic_diff() -> None:
    ok_empty, msg_empty = council.evaluate_net_change_gate([], {"collisions": 0}, {"collisions": 0})
    assert not ok_empty and "council: no beneficial changes" in msg_empty

    ok_reg, msg_reg = council.evaluate_net_change_gate(
        [{"scope": "beat", "field": "motion_cards", "before": 1, "after": 2}],
        {"collisions": 0, "validator_pass_count": 5, "anchor_accuracy": 1.0, "copy_fit_avg": 0.85},
        {"collisions": 1, "validator_pass_count": 5, "anchor_accuracy": 1.0, "copy_fit_avg": 0.85},
    )
    assert not ok_reg and "collisions increased" in msg_reg


def test_lead_merge_integrity_and_targets_mismatch_fails(tmp_path: Path) -> None:
    ok_lead, errs_lead = council.validate_lead_merge_decisions(
        [{"op_id": "seat_1_0", "action": "reject", "reason": "Rejected due to conflict"}],
        [{"op_id": "seat_1_0", "seat": "ben-marriott", "beat_id": 1, "op": "set_zoom", "value": "punch_in"}],
        [],
    )
    assert not ok_lead and any("no competing op" in e for e in errs_lead)

    proj = tmp_path / "tgt-proj"
    (proj / "03_blueprint").mkdir(parents=True, exist_ok=True)
    (proj / "03_blueprint" / "targets.json").write_text(
        json.dumps({"source": "ig_style:00_reference", "avg_shot_len_sec": 13.24}),
        encoding="utf-8",
    )
    (proj / "03_blueprint" / "beat_sheet.md").write_text(
        "- **Source:** `pipeline`\n- **Target Avg Shot Length:** `3.50s` (max hold `5.0s`)\n",
        encoding="utf-8",
    )
    errs = workflow_gates.validate_targets_consistency(proj)
    assert len(errs) == 2
