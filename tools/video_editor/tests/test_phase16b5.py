from __future__ import annotations

from pathlib import Path

from tools.video_editor.captions import RemappedWord
from tools.video_editor.planner import validate_creative_gates
from tools.video_editor.schemas import (
    EditBlueprint,
    EditCut,
    EffectChoice,
    MediaItem,
    MotionOverlay,
    ProjectManifest,
    SfxTrigger,
)
from tools.video_editor.workflow_gates import (
    FORBIDDEN_REANCHOR_WORDS,
    build_canonical_storyboard_rows,
    snap_blueprint_anchors,
    validate_overlay_budget_and_consistency,
    write_storyboard_md,
)


def _make_manifest() -> ProjectManifest:
    return ProjectManifest(
        project_slug="p16b5-test",
        target_format="format_1_shorts",
        items=[
            MediaItem(
                clip_id="raw_001",
                category="raw",
                media_kind="video",
                orig_filename="raw_001.mp4",
                relative_path="01_input/raw/raw_001.mp4",
                width=1080,
                height=1920,
                duration_sec=10.0,
            )
        ],
    )


def _make_words() -> list[RemappedWord]:
    return [
        RemappedWord(word="You", out_start=0.20, out_end=0.45),
        RemappedWord(word="see", out_start=0.50, out_end=0.75),
        RemappedWord(word="this", out_start=0.80, out_end=1.05),
        RemappedWord(word="setup.", out_start=1.10, out_end=1.80),
        RemappedWord(word="Helps", out_start=3.00, out_end=3.40),
        RemappedWord(word="you", out_start=3.45, out_end=3.70),
        RemappedWord(word="grow.", out_start=3.80, out_end=4.40),
    ]


def test_filler_word_see_rejected_and_key_phrase_displayed(tmp_path: Path) -> None:
    assert "see" in FORBIDDEN_REANCHOR_WORDS
    proj = tmp_path / "p16b5_fx"
    (proj / "03_blueprint").mkdir(parents=True, exist_ok=True)
    manifest = _make_manifest()
    words = _make_words()
    bp = EditBlueprint(
        project_slug="p16b5-test",
        target_format="format_1_shorts",
        mentor_council=["hayden-hillier-smith"],
        lead_editor="hayden-hillier-smith",
        cuts=[EditCut(clip_id="raw_001", source_start=0.0, source_end=6.0)],
        effects=[
            EffectChoice(
                effect_name="glass_widgets",
                timeline_at=0.55,
                duration=1.30,
                anchor_word="see",
                key_phrase="setup",
            )
        ],
    )
    rows = build_canonical_storyboard_rows(proj, bp, manifest, words)
    assert rows[0]["anchor_word"] == "setup"
    md_path = write_storyboard_md(proj, bp, manifest, words)
    assert "anchor=setup" in md_path.read_text(encoding="utf-8")


def test_snap_logs_reanchored_and_consistency_with_out_of_sync(tmp_path: Path) -> None:
    proj = tmp_path / "p16b5_snap"
    (proj / "03_blueprint").mkdir(parents=True, exist_ok=True)
    words = _make_words()
    bp = EditBlueprint(
        project_slug="p16b5-test",
        target_format="format_1_shorts",
        mentor_council=["hayden-hillier-smith"],
        lead_editor="hayden-hillier-smith",
        cuts=[EditCut(clip_id="raw_001", source_start=0.0, source_end=6.0)],
        effects=[
            EffectChoice(
                effect_name="glass_widgets",
                timeline_at=0.55,
                duration=1.30,
                anchor_word="see",
                key_phrase="setup",
            )
        ],
    )
    snapped, audit = snap_blueprint_anchors(bp, proj, words)
    fx_dec = [d for d in audit["decisions"] if d.get("kind") == "effect"][0]
    assert fx_dec["action"] == "reanchored"
    assert fx_dec["old_anchor"] == "see"
    assert fx_dec["new_anchor"] == "setup"
    assert snapped.effects[0].anchor_word == "setup"
    assert audit["out_of_sync_count"] == len(audit["out_of_sync"])
    expected_acc = round(max(0, 1 - audit["out_of_sync_count"]) / 1, 3)
    assert audit["anchor_accuracy"] == expected_acc


def test_strict_anchors_fails_on_offset_over_030s(tmp_path: Path) -> None:
    proj = tmp_path / "p16b5_strict"
    (proj / "03_blueprint").mkdir(parents=True, exist_ok=True)
    words = _make_words()
    manifest = _make_manifest()
    bp = EditBlueprint(
        project_slug="p16b5-test",
        target_format="format_1_shorts",
        mentor_council=["hayden-hillier-smith"],
        lead_editor="hayden-hillier-smith",
        cuts=[EditCut(clip_id="raw_001", source_start=0.0, source_end=6.0)],
        motion_cards=[
            MotionOverlay(
                headline="HELPING YOU GROW",
                subtext="Problems build skill",
                template="growth_bars_scene",
                timeline_start=3.35,
                duration=1.50,
                anchor_phrase="grow.",
                key_phrase="grow",
            )
        ],
    )
    res = validate_creative_gates(bp, manifest, proj, remapped_words=words, strict_anchors=True)
    assert not res["passed"]
    assert any("ANCHOR_OUT_OF_SYNC" in e for e in res["errors"])


def test_sfx_within_050s_rejected_and_deduped(tmp_path: Path) -> None:
    proj = tmp_path / "p16b5_sfx"
    (proj / "03_blueprint").mkdir(parents=True, exist_ok=True)
    words = _make_words()
    bp = EditBlueprint(
        project_slug="p16b5-test",
        target_format="format_1_shorts",
        mentor_council=["hayden-hillier-smith"],
        lead_editor="hayden-hillier-smith",
        cuts=[EditCut(clip_id="raw_001", source_start=0.0, source_end=6.0)],
        motion_cards=[
            MotionOverlay(
                headline="HELPING YOU GROW",
                subtext="Problems build skill",
                template="growth_bars_scene",
                timeline_start=3.65,
                duration=1.50,
                anchor_phrase="grow.",
                key_phrase="grow",
            )
        ],
        sfx=[
            SfxTrigger(sfx_name="whoosh", timeline_at=3.65, anchor_phrase="grow."),
            SfxTrigger(sfx_name="pop", timeline_at=3.65, anchor_phrase="grow."),
        ],
    )
    errs = validate_overlay_budget_and_consistency(bp, [], proj)
    assert any("Two SFX" in e for e in errs)

    snapped, audit = snap_blueprint_anchors(bp, proj, words)
    assert len(snapped.sfx) == 1
    assert snapped.sfx[0].sfx_name == "whoosh"
    assert any(d.get("action") == "removed_duplicate" for d in audit["sfx_decisions"])
    assert validate_overlay_budget_and_consistency(snapped, [], proj) == []
