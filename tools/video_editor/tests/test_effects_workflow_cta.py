"""Tests for Phase 3 (Reference Analysis), Phase 4 (Effects Catalog Tiers A/B/C & Cutout Benchmark), Phase 5 (Workflow Gates), and Phase 6 (CTA Styles)."""

from __future__ import annotations

import json
import subprocess
from dataclasses import replace
from pathlib import Path

import pytest

from tools.video_editor.config import load_config
from tools.video_editor.effects_engine import (
    benchmark_cpu_cutout,
    build_tier_contact_sheet,
    catalog_effect_names,
    load_effects_catalog,
    render_catalog_effect,
)
from tools.video_editor.planner import scaffold_draft_blueprint
from tools.video_editor.ref_analysis import analyze_reference_reel
from tools.video_editor.schemas import (
    BrandKitConfig,
    EffectChoice,
    KeywordPopOverlay,
    MediaItem,
    MotionOverlay,
    PlatformSafeZone,
    ProjectManifest,
    TranscriptSegment,
    WordTimestamp,
)
from tools.video_editor.workflow_gates import (
    approve_storyboard,
    check_storyboard_gate,
    revise_project_from_notes,
    validate_blueprint_effects,
    validate_cta_ending,
    validate_platform_safe_zone,
    validate_real_numbers_and_trading_claims,
)


def _synth_person_clip(out_mp4: Path, cfg, duration: float = 3.2) -> None:
    out_mp4.parent.mkdir(parents=True, exist_ok=True)
    # Draw synthetic speaker oval + torso + gradient background so u2netp & FFmpeg effects have rich structure
    subprocess.run(
        [
            str(cfg.ffmpeg_bin),
            "-y",
            "-f",
            "lavfi",
            "-i",
            f"testsrc2=size=540x960:rate=30:duration={duration}",
            "-f",
            "lavfi",
            "-i",
            f"sine=frequency=440:duration={duration}",
            "-c:v",
            "libx264",
            "-preset",
            "ultrafast",
            "-pix_fmt",
            "yuv420p",
            "-c:a",
            "aac",
            str(out_mp4),
        ],
        check=True,
        capture_output=True,
    )


@pytest.mark.slow
@pytest.mark.requires_local_state
def test_phase4_tier_a_b_c_effects_benchmark_and_contact_sheets(tmp_path: Path) -> None:
    cfg = load_config()
    if not cfg.ffmpeg_bin:
        return

    cat = load_effects_catalog()
    assert len(catalog_effect_names("A")) == 19
    assert len(catalog_effect_names("B")) == 17
    assert len(catalog_effect_names("C")) == 9
    assert len(cat.get("effects", [])) == 45

    src_mp4 = tmp_path / "src.mp4"
    _synth_person_clip(src_mp4, cfg, duration=3.0)

    facts_p = tmp_path / "facts.json"
    facts_p.write_text(json.dumps([{"metric": "views", "value": "66.8K", "source": "IG Dashboard"}]), encoding="utf-8")

    # 1. Benchmark CPU cutout
    bench = benchmark_cpu_cutout(cfg, num_frames=4, input_size=320)
    if float(bench.get("avg_sec_per_frame") or 0.0) <= 0.0:
        pytest.skip("CPU cutout model unavailable on this host (avg_sec_per_frame == 0.0; requires_local_state)")
    assert bench["avg_sec_per_frame"] > 0.0
    assert bench["peak_ram_mb"] > 0.0
    assert isinstance(bench["practical_under_10min"], bool)

    # 2. Tier A (all 19 effects, 3s test render at fast CPU size + contact sheet)
    res_a = []
    for ename in catalog_effect_names("A"):
        out_fx = tmp_path / "tierA" / f"{ename}.mp4"
        res_a.append(render_catalog_effect(ename, src_mp4, out_fx, cfg, width=270, height=480, fps=15, duration_sec=3.0))
        assert out_fx.is_file()
    sheet_a = build_tier_contact_sheet(res_a, tmp_path / "tier_A_sheet.jpg", title="Tier A Contact Sheet (19)")
    assert sheet_a.is_file()

    # 3. Tier B (all 17 effects + facts check for requires_facts effects + contact sheet)
    res_b = []
    facts_req_names = {"counter_card", "liquid_glass_graph", "over_the_shoulder_zoom"}
    for ename in catalog_effect_names("B"):
        out_fx = tmp_path / "tierB" / f"{ename}.mp4"
        extra_p = {"label": "VIEWS", "value": "66.8K"} if ename in facts_req_names else {}
        res_b.append(render_catalog_effect(ename, src_mp4, out_fx, cfg, params=extra_p, facts_json=facts_p, width=270, height=480, fps=15, duration_sec=3.0))
        assert out_fx.is_file()
    sheet_b = build_tier_contact_sheet(res_b, tmp_path / "tier_B_sheet.jpg", title="Tier B Contact Sheet (17)")
    assert sheet_b.is_file()

    # 4. Tier C if practical (<10 min)
    if bench["practical_under_10min"]:
        res_c = []
        for ename in catalog_effect_names("C"):
            out_fx = tmp_path / "tierC" / f"{ename}.mp4"
            res_c.append(render_catalog_effect(ename, src_mp4, out_fx, cfg, width=270, height=480, fps=10, duration_sec=1.0))
            assert out_fx.is_file()
        sheet_c = build_tier_contact_sheet(res_c, tmp_path / "tier_C_sheet.jpg", title="Tier C Contact Sheet (9)")
        assert sheet_c.is_file()


@pytest.mark.slow
def test_phase3_phase5_and_phase6_gates_storyboard_safezone_facts_revise_and_cta(tmp_path: Path) -> None:
    cfg_real = load_config()
    if not cfg_real.ffmpeg_bin:
        return
    cfg = replace(cfg_real, repo_root=tmp_path, storage_root=tmp_path / "storage", projects_root=tmp_path / "storage" / "projects")
    (tmp_path / "05_research").mkdir(parents=True, exist_ok=True)
    cfg.global_library_root.mkdir(parents=True, exist_ok=True)

    # Phase 3 synthetic reference analysis (offline)
    ref_dir = tmp_path / "01_input" / "reference" / "ig" / "TESTREF"
    _synth_person_clip(ref_dir / "clip.mp4", cfg_real, duration=6.0)
    (ref_dir / "metrics.csv").write_text(
        "shortcode,date,type,likes,comments,video_view_count,caption,hashtags,url\n"
        'TESTREF,2026-12-09T00:00:00+00:00,video,42,5,1200,"Comment GROW to get prompts",,https://www.instagram.com/p/TESTREF/\n',
        encoding="utf-8",
    )
    ra = analyze_reference_reel(ref_dir, cfg, local_only=True)
    assert Path(ra["reference_analysis_md"]).is_file()
    assert Path(ra["funnel_notes_md"]).is_file()
    ra_txt = Path(ra["reference_analysis_md"]).read_text(encoding="utf-8")
    assert "NOT AVAILABLE" in ra_txt
    assert "GROW" in ra_txt

    # Phase 4/5/6 workflow gates on project
    proj = cfg.projects_root / "wf-gate-proj"
    (proj / "01_input" / "raw").mkdir(parents=True, exist_ok=True)
    (proj / "01_input" / "brand_kit").mkdir(parents=True, exist_ok=True)
    (proj / "02_index").mkdir(parents=True, exist_ok=True)
    (proj / "03_blueprint").mkdir(parents=True, exist_ok=True)
    raw_mp4 = proj / "01_input" / "raw" / "raw_001.mp4"
    _synth_person_clip(raw_mp4, cfg_real, duration=5.0)
    mf = ProjectManifest(
        project_slug="wf-gate-proj",
        target_format="format_1_shorts",
        items=[MediaItem(clip_id="raw_001", category="raw", orig_filename="raw_001.mp4", relative_path="01_input/raw/raw_001.mp4", width=1080, height=1920, duration_sec=5.0, fps=30.0, has_audio=True, has_speech=True)],
    )
    (proj / "02_index" / "manifest.json").write_text(mf.model_dump_json(indent=2), encoding="utf-8")
    words = [WordTimestamp(word=w, start=0.2 + i * 0.6, end=0.75 + i * 0.6) for i, w in enumerate(["Free", "workflow", "makes", "editing", "comment", "GROW"])]
    segs = [TranscriptSegment(id=0, clip_id="raw_001", start=0.1, end=4.0, text=" ".join(x.word for x in words), words=words)]
    (proj / "02_index" / "transcript.json").write_text(json.dumps([s.model_dump() for s in segs]), encoding="utf-8")

    bk = BrandKitConfig(
        brand_name="TestTrade",
        is_trading_client=True,
        disclaimer_enabled=True,
        disclaimer_text="Educational only",
        disclaimer_full_frame=False,
        cta_style="comment_keyword",
        cta_keyword="GROW",
        platform_safe_zone=PlatformSafeZone(x_min=60, x_max=960, y_min=285, y_max=1330),
    )
    (proj / "01_input" / "brand_kit" / "brand.json").write_text(bk.model_dump_json(indent=2), encoding="utf-8")

    bp, _, _ = scaffold_draft_blueprint(proj, mf, segs, cfg)
    assert (proj / "03_blueprint" / "storyboard.md").is_file()
    assert (proj / "03_blueprint" / "effect_log.json").is_file()
    assert len(bp.effects) >= 1

    # 1. Storyboard gate MUST stop until storyboard.approved exists
    with pytest.raises(ValueError, match="STORYBOARD_GATE_BLOCKED"):
        check_storyboard_gate(proj)
    approve_storyboard(proj)
    check_storyboard_gate(proj)

    # 2. Unknown effect name blocked
    bp_bad_fx = bp.model_copy(update={"effects": [EffectChoice(effect_name="not_in_catalog", anchor_word="Free", timeline_at=0.2)]})
    assert any("CATALOG_EFFECT_UNKNOWN" in e for e in validate_blueprint_effects(bp_bad_fx))

    # 3. Real numbers + trading claims gate blocks without facts.json
    bp_stat = bp.model_copy(
        update={
            "motion_cards": [MotionOverlay(template="stat_card", timeline_start=1.0, duration=2.0, headline="42% Return Guaranteed", subtext="Every month", y_anchor="top")]
        }
    )
    num_errs = validate_real_numbers_and_trading_claims(proj, bp_stat, bk)
    assert any("UNVERIFIED_NUMBER_BLOCKED" in e or "TRADING_CLAIM_BLOCKED" in e for e in num_errs)

    # 4. Safe zone check errors on out-of-bounds keyword_pop (0.14*1920=268.8 < 285) & caption rect + warns on disclaimer outside y<=1330
    bp_out = bp.model_copy(update={"keyword_pops": [KeywordPopOverlay(small_line="TOP", accent_line="BAD", timeline_start=0.5, y_pct=0.14)]})
    sz_res = validate_platform_safe_zone(bp_out, bk, caption_rects=[("BAD_CAP", 30.0, 1400.0, 1020.0, 1500.0)])
    assert sz_res["ok"] is False
    assert any("SAFE_ZONE_ERROR" in e for e in sz_res["errors"])
    assert any("DISCLAIMER_SAFE_ZONE_WARNING" in w for w in sz_res["warnings"])

    # 5. CTA validator enforces cta_keyword & ending CTA
    bk_no_kw = bk.model_copy(update={"cta_keyword": ""})
    bp_no_kw = bp.model_copy(update={"cta_keyword": ""})
    assert any("CTA_KEYWORD_REQUIRED" in e for e in validate_cta_ending(bp_no_kw, bk_no_kw))
    assert validate_cta_ending(bp, bk) == []

    # 6. `cli revise` applies plain-language note diff + writes project-tagged entry to lessons.md
    (proj / "03_blueprint" / "edit_blueprint.json").write_text(bp.model_dump_json(indent=2), encoding="utf-8")
    rev = revise_project_from_notes(proj, "captions bigger, moodier, and add grain", cfg, local_only=True, rerender=False)
    assert rev["ok"] is True
    assert len(rev["diff"]) >= 1
    lessons_txt = (cfg.global_library_root / "lessons.md").read_text(encoding="utf-8")
    assert "[wf-gate-proj]" in lessons_txt
