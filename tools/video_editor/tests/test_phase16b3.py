from __future__ import annotations

import json
from dataclasses import replace
from pathlib import Path

from tools.video_editor import council, llm_router, workflow_gates
from tools.video_editor.captions import RemappedWord
from tools.video_editor.config import EditorConfig, load_config
from tools.video_editor.planner import validate_creative_gates
from tools.video_editor.schemas import (
    BrollOverlay,
    EditBlueprint,
    EditCut,
    EffectChoice,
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
                duration_sec=55.0,
            ),
            MediaItem(
                clip_id="stock_005",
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


def _words_fixture() -> list[RemappedWord]:
    # Beat 8 (35.41..47.99) + Beat 9 (47.99..50.25)
    tokens = [
        ("I", 35.41, 35.55),
        ("really", 35.55, 35.85),
        ("hope", 35.85, 36.15),
        ("that", 36.15, 36.35),
        ("it", 36.35, 36.50),
        ("keeps", 36.50, 36.90),
        ("helping", 36.90, 37.35),
        ("me", 37.35, 37.60),
        ("grow.", 38.15, 38.60),
        ("looking", 39.80, 40.20),
        ("forward", 40.20, 40.60),
        ("See", 48.00, 48.25),
        ("you", 48.25, 48.45),
        ("guys", 48.45, 48.75),
        ("in", 48.75, 48.95),
        ("the", 48.95, 49.15),
        ("next", 49.65, 49.90),
        ("reel.", 49.90, 50.20),
    ]
    return [RemappedWord(word=w, out_start=s, out_end=e) for w, s, e in tokens]


def test_anchor_snap_reanchors_on_collision_and_no_overrun(tmp_path: Path) -> None:
    cfg = _iso_cfg(tmp_path)
    proj = cfg.projects_root / "snap-proj"
    (proj / "02_index").mkdir(parents=True, exist_ok=True)
    (proj / "03_blueprint").mkdir(parents=True, exist_ok=True)
    manifest = _manifest("snap-proj")
    words = _words_fixture()

    bp = EditBlueprint(
        project_slug="snap-proj",
        target_format="format_1_shorts",
        mentor_council=["hayden-hillier-smith"],
        lead_editor="hayden-hillier-smith",
        cuts=[EditCut(clip_id="raw_001", source_start=0.0, source_end=50.25)],
        brolls=[BrollOverlay(clip_id="stock_005", timeline_start=39.9, duration=3.0, anchor_phrase="looking")],
        effects=[EffectChoice(effect_name="text_behind_head", anchor_word="grow.", timeline_at=38.15, duration=1.4)],
        motion_cards=[
            MotionOverlay(
                template="title_card",
                timeline_start=35.60,
                duration=2.4,
                headline="PROBLEMS HELP YOU GROW",
                subtext="Every bug teaches you",
                anchor_phrase="grow.",
            )
        ],
        keyword_pops=[
            KeywordPopOverlay(
                small_line="KEEP BUILDING",
                accent_line="NEXT REEL",
                timeline_start=48.20,
                duration=1.45,
                anchor_phrase="next",
            )
        ],
        sfx=[SfxTrigger(sfx_name="whoosh", timeline_at=48.68, anchor_phrase="next")],
    )

    snapped, audit = workflow_gates.snap_blueprint_anchors(bp, proj, words)
    assert (proj / "03_blueprint" / "anchor_audit.json").is_file()
    # Growth card cannot move to 38.15 (collides with text_behind_head), so re-anchored at 35.60
    assert snapped.motion_cards[0].timeline_start == 35.60
    assert snapped.motion_cards[0].anchor_phrase != "grow."
    # NEXT REEL pop cannot move to 49.65 (would overrun 50.25), so re-anchored to "see"/"you" near 48.20
    assert snapped.keyword_pops[0].timeline_start == 48.20
    assert snapped.keyword_pops[0].timeline_start + snapped.keyword_pops[0].duration <= 50.25
    # SFX followed visual event (48.20)
    assert abs(snapped.sfx[0].timeline_at - 48.20) <= 0.30
    assert audit["out_of_sync_count"] == 0

    gate = validate_creative_gates(snapped, manifest, proj, words, strict_anchors=True)
    assert not any("PRE_SPOKEN_VISUAL" in e or "CARD_ANCHOR_OFFSET" in e for e in gate["errors"])


def test_anchor_accuracy_metric_reflects_real_offsets(tmp_path: Path) -> None:
    cfg = _iso_cfg(tmp_path)
    proj = cfg.projects_root / "acc-proj"
    (proj / "02_index").mkdir(parents=True, exist_ok=True)
    (proj / "03_blueprint").mkdir(parents=True, exist_ok=True)
    words = _words_fixture()

    bp = EditBlueprint(
        project_slug="acc-proj",
        target_format="format_1_shorts",
        mentor_council=["hayden-hillier-smith"],
        lead_editor="hayden-hillier-smith",
        cuts=[EditCut(clip_id="raw_001", source_start=0.0, source_end=50.25)],
        motion_cards=[
            MotionOverlay(
                template="title_card",
                timeline_start=35.60,
                duration=2.0,
                headline="PROBLEMS HELP YOU GROW",
                subtext="Every bug teaches you",
                anchor_phrase="grow.",  # @38.15 -> >2.5s off!
            )
        ],
    )
    tel = workflow_gates.compute_anchor_offsets(bp, words)
    assert tel["anchor_accuracy"] == 0.0
    assert len(tel["out_of_sync"]) == 1


def test_llm_usage_accounting_invariant_and_auto_disable(tmp_path: Path) -> None:
    cfg = _iso_cfg(tmp_path)
    llm_router.reset_circuit_breakers()
    try:
        # Retry reserves must NOT inflate counts beyond success + failed
        llm_router._reserve_quota("groq", cfg)
        llm_router._reserve_quota("groq", cfg)
        llm_router._record_outcome("groq", True, cfg)
        llm_router._record_outcome("groq", False, cfg)
        llm_router._record_outcome("groq", False, cfg, cache_hit=True)

        usage = llm_router.load_usage(cfg)
        assert usage["success"]["groq"] == 1
        assert usage["failed"]["groq"] == 1
        assert usage["counts"]["groq"] == usage["success"]["groq"] + usage["failed"]["groq"] == 2
        assert usage["cache_hits"] == 1

        # Auto-disable after N consecutive failures
        for _ in range(llm_router.PROVIDER_AUTO_DISABLE_FAILS):
            llm_router._record_circuit_event("openrouter", 503, False, reason="http_503")
        st = llm_router.get_circuit_status("openrouter")
        assert st["openrouter"]["state"] == "disabled"
        assert llm_router._is_circuit_open("openrouter") is True
    finally:
        llm_router.reset_circuit_breakers()


def test_call_budget_preflight_and_lite_council(tmp_path: Path) -> None:
    cfg = _iso_cfg(tmp_path)
    llm_router.reset_circuit_breakers()
    try:
        full_need = llm_router.estimate_calls_needed(seats_count=10, broll_count=6, cards_count=7, lite=False)
        lite_need = llm_router.estimate_calls_needed(seats_count=10, broll_count=6, cards_count=7, lite=True)
        assert lite_need["total"] < full_need["total"]
        assert lite_need["vision"] == 1

        # With exhausted groq/gemini caps, preflight budget check fails and suggests --lite
        usage_p = cfg.storage_root / "llm_usage.json"
        usage_p.parent.mkdir(parents=True, exist_ok=True)
        usage_p.write_text(
            json.dumps(
                {
                    "date": llm_router._today_utc(),
                    "caps": {"groq": 5, "gemini": 5, "openrouter": 5, "cloudflare": 5},
                    "counts": {"groq": 5, "gemini": 5, "openrouter": 5, "cloudflare": 5},
                    "success": {"groq": 5, "gemini": 5, "openrouter": 5, "cloudflare": 5},
                    "failed": {"groq": 0, "gemini": 0, "openrouter": 0, "cloudflare": 0},
                    "cache_hits": 0,
                }
            ),
            encoding="utf-8",
        )
        bud = llm_router.check_call_budget(cfg, lite=False)
        assert bud["ok"] is False
        assert bud["suggest_lite"] is True
        assert "--lite" in bud["message"]

        # Lite council batches seats into 1 proposal call per iteration
        proj = cfg.projects_root / "lite-ccl"
        (proj / "02_index").mkdir(parents=True, exist_ok=True)
        (proj / "03_blueprint").mkdir(parents=True, exist_ok=True)
        manifest = _manifest("lite-ccl")
        bp = EditBlueprint(
            project_slug="lite-ccl",
            target_format="format_1_shorts",
            mentor_council=["hayden-hillier-smith", "ben-marriott", "gary-simon", "peter-mckinnon"],
            lead_editor="hayden-hillier-smith",
            cuts=[EditCut(clip_id="raw_001", source_start=0.0, source_end=5.0)],
        )
        calls: list[str] = []

        def _mock_lite(role: str, *, prompt: str = "", **kwargs):
            calls.append(prompt[:40])
            if "Round 2 Merge" in prompt:
                return {"ok": True, "text": json.dumps({"lead_decision": "Accepted", "decisions": [{"op_id": "ben-marriott_1_0", "action": "accept", "reason": "Good hook punch"}]})}
            return {"ok": True, "text": json.dumps({"seat_summaries": {"ben-marriott": "Whip in"}, "ops": [{"seat": "ben-marriott", "beat_id": 1, "op": "set_transition", "value": "whip", "why": "Hook focus"}]})}

        res = council.run_two_round_council(proj, bp, manifest, [], cfg=cfg, llm_call_fn=_mock_lite, max_iterations=2, lite=True)
        assert res["status"] == "ok"
        assert res["applied_count"] == 1
        # Only 2 calls per iteration (1 batched Round 1 + 1 Round 2 merge), NOT 4+1=5
        assert len(calls) <= 4
    finally:
        llm_router.reset_circuit_breakers()
