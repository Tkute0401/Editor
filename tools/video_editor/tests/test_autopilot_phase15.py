"""Phase 1.5 TDD tests: license-gate flag, audio modes, council edits, crop, raw inspection, spoken lines, targets, brief, hooks, headers."""

from __future__ import annotations

import json
import re
import subprocess
from dataclasses import replace
from pathlib import Path
from unittest.mock import patch

import numpy as np
import pytest
from PIL import Image

from tools.video_editor import broll_sourcing, cli, llm_router, stock_finder
from tools.video_editor.brief import generate_brief_and_auto_prompt
from tools.video_editor.config import load_config
from tools.video_editor.global_library import (
    audit_used_assets_for_risk,
    enforce_copyright_free,
    generate_license_registry,
    resolve_sfx_path,
)
from tools.video_editor.planner import build_beat_treatment_plan, scaffold_draft_blueprint
from tools.video_editor.schemas import (
    BrollOverlay,
    EditBlueprint,
    EditCut,
    MediaItem,
    MotionOverlay,
    ProjectManifest,
    SfxTrigger,
    TranscriptSegment,
    WordTimestamp,
)
from tools.video_editor.storyboard_visual import render_storyboard_html
from tools.video_editor.workflow_gates import approve_storyboard, write_storyboard_md


@pytest.fixture(autouse=True)
def _reset_llm_circuits_after_test():
    llm_router.reset_circuit_breakers()
    yield
    llm_router.reset_circuit_breakers()


def _iso_cfg(tmp_path: Path, **overrides):
    storage = tmp_path / "storage"
    (storage / "projects").mkdir(parents=True, exist_ok=True)
    return replace(
        load_config(),
        repo_root=tmp_path,
        storage_root=storage,
        projects_root=storage / "projects",
        temp_root=storage / "temp",
        **overrides,
    )


def _codehub_transcript_segments() -> list[TranscriptSegment]:
    """Transcript segments matching codehub-autopilot-p1 Whisper timings around all 8 cut boundaries."""
    return [
        TranscriptSegment(
            id=1,
            clip_id="raw_001",
            start=0.0,
            end=5.04,
            text="I get fascinated by the things life throws at me every day, literally every day.",
            words=[
                WordTimestamp(word="I", start=0.0, end=0.3),
                WordTimestamp(word="get", start=0.3, end=0.48),
                WordTimestamp(word="fascinated", start=0.48, end=1.02),
                WordTimestamp(word="every", start=4.36, end=4.72),
                WordTimestamp(word="day.", start=4.72, end=5.0),
            ],
        ),
        TranscriptSegment(
            id=2,
            clip_id="raw_001",
            start=5.7,
            end=10.84,
            text="So every day new project comes up, you work on a project, new problems come up.",
            words=[
                WordTimestamp(word="So", start=5.68, end=6.0),
                WordTimestamp(word="new", start=9.78, end=9.88),
                WordTimestamp(word="problems", start=9.88, end=10.36),
                WordTimestamp(word="come", start=10.36, end=10.62),
            ],
        ),
        TranscriptSegment(
            id=3,
            clip_id="raw_001",
            start=11.3,
            end=17.76,
            text="You think that you know everything and then suddenly the problems make you wonder if you are capable.",
            words=[
                WordTimestamp(word="You", start=11.3, end=11.46),
                WordTimestamp(word="capable.", start=17.38, end=18.24),
            ],
        ),
        TranscriptSegment(
            id=4,
            clip_id="raw_001",
            start=18.16,
            end=19.78,
            text="But also it helps you grow.",
            words=[
                WordTimestamp(word="But", start=18.18, end=18.34),
                WordTimestamp(word="helps", start=19.14, end=19.38),
                WordTimestamp(word="you", start=19.38, end=19.52),
            ],
        ),
        TranscriptSegment(
            id=5,
            clip_id="raw_001",
            start=20.42,
            end=23.12,
            text="So I was working on a few projects.",
            words=[
                WordTimestamp(word="So", start=20.42, end=20.74),
                WordTimestamp(word="projects.", start=22.68, end=23.06),
            ],
        ),
        TranscriptSegment(
            id=6,
            clip_id="raw_001",
            start=23.36,
            end=26.86,
            text="I am working on square foot properties right now.",
            words=[
                WordTimestamp(word="I", start=23.34, end=23.52),
                WordTimestamp(word="square", start=24.48, end=25.32),
                WordTimestamp(word="foot", start=25.32, end=25.64),
                WordTimestamp(word="properties", start=25.64, end=26.34),
            ],
        ),
        TranscriptSegment(
            id=7,
            clip_id="raw_001",
            start=26.86,
            end=29.26,
            text="So as you can see, this is my setup.",
            words=[
                WordTimestamp(word="So", start=27.28, end=27.38),
                WordTimestamp(word="see,", start=27.98, end=28.24),
                WordTimestamp(word="this", start=28.24, end=28.6),
                WordTimestamp(word="is", start=28.6, end=28.74),
                WordTimestamp(word="my", start=28.74, end=28.9),
            ],
        ),
        TranscriptSegment(
            id=8,
            clip_id="raw_001",
            start=29.26,
            end=31.26,
            text="I am working on it right now.",
            words=[
                WordTimestamp(word="setup.", start=28.9, end=29.74),
                WordTimestamp(word="right", start=30.42, end=30.6),
                WordTimestamp(word="now.", start=30.6, end=31.74),
            ],
        ),
        TranscriptSegment(
            id=9,
            clip_id="raw_001",
            start=33.26,
            end=37.26,
            text="As I said, I ran into few problems and also found the solutions.",
            words=[
                WordTimestamp(word="I", start=33.18, end=33.68),
                WordTimestamp(word="said,", start=33.68, end=34.18),
                WordTimestamp(word="found", start=36.12, end=36.58),
                WordTimestamp(word="the", start=36.58, end=36.74),
                WordTimestamp(word="solutions.", start=36.74, end=37.74),
            ],
        ),
        TranscriptSegment(
            id=10,
            clip_id="raw_001",
            start=39.26,
            end=43.26,
            text="I really hope that it keeps helping me grow.",
            words=[
                WordTimestamp(word="really", start=39.42, end=39.86),
                WordTimestamp(word="helping", start=42.12, end=42.62),
                WordTimestamp(word="me", start=42.62, end=42.9),
                WordTimestamp(word="grow.", start=42.9, end=43.64),
            ],
        ),
        TranscriptSegment(
            id=11,
            clip_id="raw_001",
            start=43.26,
            end=49.26,
            text="I am looking forward for new problems tomorrow and new growth opportunities tomorrow.",
            words=[
                WordTimestamp(word="grow.", start=42.9, end=43.64),
                WordTimestamp(word="I", start=42.78, end=44.08),
                WordTimestamp(word="growth", start=47.46, end=47.86),
                WordTimestamp(word="tomorrow.", start=48.42, end=48.9),
            ],
        ),
        TranscriptSegment(
            id=12,
            clip_id="raw_001",
            start=49.26,
            end=51.26,
            text="I wish the same for all of you.",
            words=[
                WordTimestamp(word="wish", start=49.58, end=50.08),
                WordTimestamp(word="all", start=50.88, end=51.1),
                WordTimestamp(word="of", start=51.1, end=51.26),
            ],
        ),
        TranscriptSegment(
            id=13,
            clip_id="raw_001",
            start=51.26,
            end=54.26,
            text="See you guys in the next reel.",
            words=[
                WordTimestamp(word="you.", start=51.26, end=51.74),
                WordTimestamp(word="See", start=52.1, end=52.76),
                WordTimestamp(word="you", start=52.76, end=52.94),
                WordTimestamp(word="guys", start=52.94, end=53.16),
                WordTimestamp(word="in", start=53.16, end=53.48),
                WordTimestamp(word="the", start=53.48, end=53.76),
                WordTimestamp(word="next", start=53.76, end=53.96),
                WordTimestamp(word="reel.", start=53.96, end=54.28),
            ],
        ),
    ]


def _codehub_cuts() -> list[EditCut]:
    return [
        EditCut(clip_id="raw_001", source_start=0.0, source_end=5.04, zoom_punch="punch_in"),
        EditCut(clip_id="raw_001", source_start=5.64, source_end=10.66, zoom_punch="smooth_push"),
        EditCut(clip_id="raw_001", source_start=11.283, source_end=19.56, zoom_punch="punch_in"),
        EditCut(clip_id="raw_001", source_start=20.38, source_end=23.1, zoom_punch="none"),
        EditCut(clip_id="raw_001", source_start=23.246, source_end=31.78, zoom_punch="punch_in"),
        EditCut(clip_id="raw_001", source_start=33.14, source_end=37.78, zoom_punch="smooth_push"),
        EditCut(clip_id="raw_001", source_start=39.35, source_end=51.78, zoom_punch="punch_in"),
        EditCut(clip_id="raw_001", source_start=52.06, source_end=54.32, zoom_punch="smooth_push"),
    ]


def test_0a_enforce_license_gate_default_false_unblocks_all_and_flag_true_blocks(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.delenv("VIDEO_EDITOR_ENFORCE_LICENSE_GATE", raising=False)
    cfg = _iso_cfg(tmp_path)
    assert cfg.enforce_license_gate is False

    # Flag off: license checks, unknown SFX, clip_cafe/editorial/watermarked do NOT block
    assert enforce_copyright_free("format_2_youtube", "UNKNOWN", cfg=cfg)[0] is True
    assert enforce_copyright_free("format_1_shorts", "clip_cafe", cfg=cfg)[0] is True

    sfx_dir = cfg.global_library_root / "sfx"
    sfx_dir.mkdir(parents=True, exist_ok=True)
    unk_wav = sfx_dir / "mystery_hit.wav"
    unk_wav.write_bytes(b"RIFF0000WAVEfmt ")
    generate_license_registry(cfg)

    proj = cfg.projects_root / "lic-off"
    (proj / "04_output").mkdir(parents=True, exist_ok=True)
    (proj / "01_input" / "raw").mkdir(parents=True, exist_ok=True)
    (proj / "01_input" / "broll_stock").mkdir(parents=True, exist_ok=True)
    (proj / "01_input" / "raw" / "raw_001.mp4").write_bytes(b"raw")
    (proj / "01_input" / "broll_stock" / "cafe.mp4").write_bytes(b"cafe")

    assert resolve_sfx_path("mystery_hit.wav", proj, cfg, allow_unknown_license=False) == unk_wav

    raw_it = MediaItem(
        clip_id="raw_001",
        orig_filename="raw.mp4",
        relative_path="01_input/raw/raw_001.mp4",
        category="raw",
        duration_sec=5.0,
    )
    cafe_it = MediaItem(
        clip_id="broll_stock_001",
        orig_filename="cafe.mp4",
        relative_path="01_input/broll_stock/cafe.mp4",
        category="broll_stock",
        source="clip_cafe",
        source_id="clip_cafe",
        source_url="https://clip.cafe/x",
        license="UNKNOWN",
        watermark_free=False,
        width=1080,
        height=1920,
        duration_sec=3.0,
        motion_score=0.5,
        analyzed=True,
    )
    manifest = ProjectManifest(project_slug="lic-off", target_format="format_2_youtube", items=[raw_it, cafe_it])
    bp = EditBlueprint(
        project_slug="lic-off",
        target_format="format_2_youtube",
        mentor_council=["hayden-hillier-smith"],
        lead_editor="hayden-hillier-smith",
        cuts=[EditCut(clip_id="raw_001", source_start=0.0, source_end=4.0)],
        brolls=[BrollOverlay(clip_id="broll_stock_001", timeline_start=0.5, duration=2.0, placement="fullscreen")],
        sfx=[SfxTrigger(sfx_name="mystery_hit.wav", timeline_at=1.0)],
        music_track="unknown_trending_track.mp3",
    )

    risk_off = audit_used_assets_for_risk(bp, manifest, proj, cfg, write_report=True, client_delivery=True)
    assert risk_off["blocked"] is False
    assert risk_off["warnings"] == []
    assert broll_sourcing.evaluate_hard_rejects(cafe_it, 1080, 1920, set(), cfg=cfg) == []
    assert broll_sourcing.validate_broll_render_gates(bp, manifest, cfg=cfg) == []
    ledger_p, blockers_off = stock_finder.write_license_ledger(bp, manifest, proj, cfg)
    assert ledger_p.is_file()
    assert blockers_off == []
    assert stock_finder.verify_project_sources(proj, manifest, cfg)["ok"] is True

    # Flag ON: strict license blocking still engages
    monkeypatch.setenv("VIDEO_EDITOR_ENFORCE_LICENSE_GATE", "true")
    cfg_on = replace(load_config(), repo_root=tmp_path, storage_root=cfg.storage_root, projects_root=cfg.projects_root)
    assert cfg_on.enforce_license_gate is True
    assert audit_used_assets_for_risk(bp, manifest, proj, cfg_on, write_report=True, client_delivery=True)["blocked"] is True
    assert broll_sourcing.validate_broll_render_gates(bp, manifest, cfg=cfg_on)


def test_0b_stock_finder_flag_off_enables_all_sources_and_soft_clean_preference(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    cfg = _iso_cfg(tmp_path, coverr_api_key="cov_dummy")
    reg = stock_finder.load_broll_sources(cfg)
    assert reg["coverr"]["enabled"] is True
    assert reg["clip_cafe"]["enabled"] is True
    assert reg["storyblocks"]["enabled"] is True

    class FakeResp:
        status_code = 200

        def raise_for_status(self):
            return None

        def json(self):
            return {
                "hits": [
                    {
                        "id": "v1",
                        "title": "Workspace",
                        "tags": ["desk"],
                        "urls": {"mp4": "https://cdn.coverr.co/videos/v1.mp4"},
                        "width": 1080,
                        "height": 1920,
                        "duration": 4.0,
                    }
                ]
            }

    class FakeClient:
        def __init__(self, *a, **kw):
            pass

        def __enter__(self):
            return self

        def __exit__(self, *a):
            return False

        def get(self, *a, **kw):
            return FakeResp()

    monkeypatch.setattr(stock_finder.httpx, "Client", FakeClient)
    hits = stock_finder._search_coverr("desk", "portrait", cfg.coverr_api_key, cfg=cfg)
    assert len(hits) == 1

    # Soft ranking preference: non-watermarked scores higher than watermarked when otherwise equal
    clean = MediaItem(
        clip_id="broll_stock_clean",
        orig_filename="clean.mp4",
        relative_path="01_input/broll_stock/clean.mp4",
        category="broll_stock",
        watermark_free=True,
        width=1080,
        height=1920,
        duration_sec=3.0,
        motion_score=0.5,
        analyzed=True,
    )
    wm = clean.model_copy(update={"clip_id": "broll_stock_wm", "orig_filename": "wm.mp4", "watermark_free": False})
    score_clean = broll_sourcing.score_candidate_metadata(clean) if hasattr(broll_sourcing, "score_candidate_metadata") else None
    assert score_clean is not None
    assert score_clean > broll_sourcing.score_candidate_metadata(wm)


def test_0c_no_cleared_wording_in_auto_prompt_or_storyboard(tmp_path: Path) -> None:
    cfg = _iso_cfg(tmp_path)
    proj = cfg.projects_root / "no-clear"
    (proj / "01_input" / "raw").mkdir(parents=True, exist_ok=True)
    (proj / "02_index").mkdir(parents=True, exist_ok=True)
    (proj / "03_blueprint").mkdir(parents=True, exist_ok=True)
    (proj / "01_input" / "raw" / "raw_001.mp4").write_bytes(b"raw")

    manifest = ProjectManifest(
        project_slug="no-clear",
        target_format="format_1_shorts",
        items=[
            MediaItem(
                clip_id="raw_001",
                category="raw",
                orig_filename="talk.mp4",
                relative_path="01_input/raw/raw_001.mp4",
                width=1080,
                height=1920,
                duration_sec=6.0,
                has_audio=True,
                has_speech=True,
            )
        ],
    )
    (proj / "02_index" / "manifest.json").write_text(manifest.model_dump_json(indent=2), encoding="utf-8")
    res_b = generate_brief_and_auto_prompt(proj, manifest, cfg, segments=_codehub_transcript_segments()[:2], local_only=True)
    ap_txt = Path(res_b["auto_prompt_md"]).read_text(encoding="utf-8")
    assert "watermarked stock" not in ap_txt.lower()
    assert "clip.cafe" not in ap_txt.lower()
    assert "uncleared third-party audio" not in ap_txt.lower()
    assert "never bake trending" not in ap_txt.lower()
    assert "cleared global_library" not in ap_txt.lower()
    assert "AGENTS.md" in ap_txt or "colliding" in ap_txt.lower()

    bp = EditBlueprint(
        project_slug="no-clear",
        target_format="format_1_shorts",
        mentor_council=["hayden-hillier-smith"],
        lead_editor="hayden-hillier-smith",
        cuts=[EditCut(clip_id="raw_001", source_start=0.0, source_end=5.0)],
    )
    sb_res = render_storyboard_html(proj, blueprint=bp, manifest=manifest, cfg=cfg)
    html_txt = Path(sb_res["html_path"]).read_text(encoding="utf-8")
    md_txt = Path(sb_res["md_path"]).read_text(encoding="utf-8")
    assert "cleared" not in html_txt.lower()
    assert "unverified" not in html_txt.lower()
    assert "cleared" not in md_txt.lower()


def test_0d_audio_mode_cli_and_render_in_app_bake_both(tmp_path: Path) -> None:
    parser = cli.build_parser()
    ns = parser.parse_args(
        ["autopilot", "--project", "p", "--raw", "r.mp4", "--music", "song.mp3", "--audio-mode", "both"]
    )
    assert ns.music == "song.mp3"
    assert ns.audio_mode == "both"
    ns_def = parser.parse_args(["autopilot", "--project", "p", "--raw", "r.mp4"])
    assert ns_def.audio_mode == "bake"

    cfg = _iso_cfg(tmp_path)
    if not cfg.ffmpeg_bin:
        pytest.skip("FFmpeg unavailable")
    from tools.video_editor.render_ffmpeg import render_final_mp4

    proj = cfg.projects_root / "aud-mode"
    (proj / "01_input" / "raw").mkdir(parents=True, exist_ok=True)
    (proj / "01_input" / "audio").mkdir(parents=True, exist_ok=True)
    (proj / "02_index").mkdir(parents=True, exist_ok=True)
    (proj / "03_blueprint").mkdir(parents=True, exist_ok=True)

    raw_mp4 = proj / "01_input" / "raw" / "raw_001.mp4"
    music_wav = proj / "01_input" / "audio" / "trending_beat.wav"
    subprocess.run(
        [
            str(cfg.ffmpeg_bin),
            "-y",
            "-f",
            "lavfi",
            "-i",
            "color=c=black:s=360x640:r=30:d=1.5",
            "-f",
            "lavfi",
            "-i",
            "anullsrc=r=48000:cl=mono:d=1.5",
            "-c:v",
            "libx264",
            "-preset",
            "ultrafast",
            "-c:a",
            "aac",
            str(raw_mp4),
        ],
        check=True,
        capture_output=True,
    )
    subprocess.run(
        [
            str(cfg.ffmpeg_bin),
            "-y",
            "-f",
            "lavfi",
            "-i",
            "sine=frequency=440:sample_rate=48000:duration=2.0",
            str(music_wav),
        ],
        check=True,
        capture_output=True,
    )
    manifest = ProjectManifest(
        project_slug="aud-mode",
        target_format="format_1_shorts",
        items=[
            MediaItem(
                clip_id="raw_001",
                category="raw",
                media_kind="video",
                orig_filename="raw_001.mp4",
                relative_path="01_input/raw/raw_001.mp4",
                width=360,
                height=640,
                duration_sec=1.5,
            )
        ],
    )
    bp = EditBlueprint(
        project_slug="aud-mode",
        target_format="format_1_shorts",
        mentor_council=["hayden-hillier-smith"],
        lead_editor="hayden-hillier-smith",
        cuts=[EditCut(clip_id="raw_001", source_start=0.0, source_end=1.5)],
        music_track=str(music_wav),
        sfx=[],
        audio_mode="both",
    )
    (proj / "03_blueprint" / "storyboard.md").write_text("# ok\n", encoding="utf-8")
    approve_storyboard(proj)

    metrics = render_final_mp4(bp, manifest, [], proj, cfg, fast_preview=True)
    outputs = metrics.get("output_mp4s") or {}
    assert "in_app" in outputs and Path(outputs["in_app"]).is_file()
    assert "bake" in outputs and Path(outputs["bake"]).is_file()


def test_1_persona_rationale_uses_real_applied_decisions_no_tier2_leak(tmp_path: Path) -> None:
    cfg = _iso_cfg(tmp_path)
    proj = cfg.projects_root / "rat-test"
    (proj / "02_index").mkdir(parents=True, exist_ok=True)
    (proj / "03_blueprint").mkdir(parents=True, exist_ok=True)
    (proj / "05_research").mkdir(parents=True, exist_ok=True)

    # Plant an unapplied Tier 2 catalog line in beat_sheet.md
    (proj / "05_research" / "beat_sheet.md").write_text(
        "# Beat Treatment Plan\n\n| beat | time | text | type | treatment | why |\n|---|---|---|---|---|---|\n"
        "| beat_01 | 0.00s-4.00s | Hello world | hook | motion_card | Tier 2 catalog 'study_charts' -> 'scanner_line' |\n",
        encoding="utf-8",
    )
    manifest = ProjectManifest(
        project_slug="rat-test",
        target_format="format_1_shorts",
        items=[
            MediaItem(
                clip_id="raw_001",
                category="raw",
                orig_filename="raw.mp4",
                relative_path="01_input/raw/raw.mp4",
                width=1080,
                height=1920,
                duration_sec=8.0,
            )
        ],
    )
    bp = EditBlueprint(
        project_slug="rat-test",
        target_format="format_1_shorts",
        mentor_council=["hayden-hillier-smith"],
        lead_editor="hayden-hillier-smith",
        cuts=[
            EditCut(clip_id="raw_001", source_start=0.0, source_end=4.0, zoom_punch="punch_in"),
            EditCut(clip_id="raw_001", source_start=4.1, source_end=8.0, zoom_punch="none"),
        ],
        motion_cards=[
            MotionOverlay(template="terminal_toast", timeline_start=0.5, duration=2.0, headline="HELLO", subtext="world")
        ],
    )
    res = render_storyboard_html(proj, blueprint=bp, manifest=manifest, cfg=cfg)
    html_txt = Path(res["html_path"]).read_text(encoding="utf-8")
    assert "Tier 2 catalog" not in html_txt
    assert "scanner_line" not in html_txt
    assert "No change from baseline plan" in html_txt

    # 1-based cut_index diff & rationale for Beat #1 must NEVER bleed onto Beat #2 via idx=0 fallback
    (proj / "03_blueprint" / "council_storyboard.json").write_text(
        json.dumps(
            {
                "mode": "llm_sequential_merged",
                "seat_count": 1,
                "beat_rationales": {"1": "Cut #1 only note"},
                "beat_diffs": [{"cut_index": 1, "seat": "hayden-hillier-smith", "before": "zoom_punch=none", "after": "zoom_punch=punch_in"}],
            }
        ),
        encoding="utf-8",
    )
    res_strict = render_storyboard_html(proj, blueprint=bp, manifest=manifest, cfg=cfg)
    html_strict = Path(res_strict["html_path"]).read_text(encoding="utf-8")
    panels = html_strict.split('<article class="storyboard-panel"')
    assert len(panels) >= 3
    assert "Cut #1 only note" in panels[1] and "Council Edit Diff:" in panels[1]
    assert "Cut #1 only note" not in panels[2] and "Council Edit Diff:" not in panels[2]


def test_2_council_acts_edits_blueprint_keeps_draft_writes_diff_rejects_conflicts(tmp_path: Path) -> None:
    cfg = _iso_cfg(tmp_path)
    proj = cfg.projects_root / "council-act"
    (proj / "02_index").mkdir(parents=True, exist_ok=True)
    (proj / "03_blueprint").mkdir(parents=True, exist_ok=True)
    (proj / "01_input" / "raw").mkdir(parents=True, exist_ok=True)
    (proj / "01_input" / "raw" / "raw_001.mp4").write_bytes(b"raw")
    segs = _codehub_transcript_segments()[:4]
    (proj / "02_index" / "transcript.json").write_text(json.dumps([s.model_dump() for s in segs]), encoding="utf-8")
    (proj / "00_brief").mkdir(parents=True, exist_ok=True)
    (proj / "00_brief" / "AUTO_PROMPT.md").write_text("- **Niche & Intent**: `software & coding` / `behind_the_scenes`\n", encoding="utf-8")

    manifest = ProjectManifest(
        project_slug="council-act",
        target_format="format_1_shorts",
        items=[
            MediaItem(
                clip_id="raw_001",
                category="raw",
                orig_filename="code.mp4",
                relative_path="01_input/raw/raw_001.mp4",
                width=1080,
                height=1920,
                duration_sec=20.0,
                has_audio=True,
                has_speech=True,
            )
        ],
    )
    (proj / "02_index" / "manifest.json").write_text(manifest.model_dump_json(indent=2), encoding="utf-8")

    # Initial blueprint has 4 identical punch_in zooms and no card on beat 2
    bp = EditBlueprint(
        project_slug="council-act",
        target_format="format_1_shorts",
        mentor_council=["hayden-hillier-smith", "jenny-hoyos", "ben-marriott"],
        lead_editor="hayden-hillier-smith",
        cuts=[
            EditCut(clip_id="raw_001", source_start=0.0, source_end=5.0, zoom_punch="punch_in"),
            EditCut(clip_id="raw_001", source_start=5.1, source_end=10.0, zoom_punch="punch_in"),
            EditCut(clip_id="raw_001", source_start=10.1, source_end=15.0, zoom_punch="punch_in"),
            EditCut(clip_id="raw_001", source_start=15.1, source_end=19.5, zoom_punch="punch_in"),
        ],
    )
    (proj / "03_blueprint" / "edit_blueprint.json").write_text(bp.model_dump_json(indent=2), encoding="utf-8")

    # Mock LLM personas proposing both valid edits AND off-niche trading chart / collision notes
    def _fake_call_role(role: str, **kwargs):
        p = str(kwargs.get("prompt") or "")
        if "ben-marriott" in p.lower() or "motion" in p.lower():
            return {
                "ok": True,
                "text": json.dumps(
                    {
                        "notes": [
                            "Add a candlestick trading chart effect on beat 1",
                            "Vary cut 2 zoom_punch to smooth_push and add transition flash_white on cut 3",
                        ],
                        "edits": [
                            {"cut_index": 2, "field": "zoom_punch", "value": "smooth_push", "reason": "Break repetitive punch_in streak"},
                            {"cut_index": 3, "field": "transition_in", "value": "flash_white", "reason": "Mark topic shift"},
                            {"cut_index": 1, "field": "effect", "value": "liquidity_heatmap", "reason": "Add candlestick chart"},
                        ],
                    }
                ),
            }
        return {
            "ok": True,
            "text": json.dumps(
                {
                    "notes": ["Place bottom lower-third card right over caption lane at bottom"],
                    "edits": [
                        {"cut_index": 4, "field": "card_y_anchor", "value": "bottom", "reason": "Cover caption zone"},
                    ],
                }
            ),
        }

    from tools.video_editor.autopilot import _run_council_storyboard_stage

    with patch("tools.video_editor.autopilot.call_role", side_effect=_fake_call_role):
        council_res = _run_council_storyboard_stage(
            proj, bp, manifest, segs, niche="software & coding", cfg=cfg, local_only=False
        )

    draft_p = proj / "03_blueprint" / "edit_blueprint_draft.json"
    assert draft_p.is_file() or (proj / "03_blueprint" / "edit_blueprint.draft.json").is_file()
    updated_bp = EditBlueprint.model_validate_json((proj / "03_blueprint" / "edit_blueprint.json").read_text(encoding="utf-8"))
    assert updated_bp.cuts[1].zoom_punch == "smooth_push"
    assert updated_bp.cuts[2].transition_in == "flash_white"
    assert len(council_res.get("rejected_notes") or []) >= 1
    assert len(council_res.get("beat_diffs") or []) >= 1

    sb = render_storyboard_html(proj, blueprint=updated_bp, manifest=manifest, cfg=cfg)
    html_txt = Path(sb["html_path"]).read_text(encoding="utf-8")
    assert "<details" in html_txt.lower()
    assert "rejected" in html_txt.lower()


def test_3_content_aware_crop_no_face_box_and_max_3_consecutive_zoom(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    cfg = _iso_cfg(tmp_path)
    proj = cfg.projects_root / "crop-aware"
    (proj / "01_input" / "raw").mkdir(parents=True, exist_ok=True)
    (proj / "02_index").mkdir(parents=True, exist_ok=True)
    (proj / "03_blueprint").mkdir(parents=True, exist_ok=True)
    raw_mp4 = proj / "01_input" / "raw" / "raw_001.mp4"
    raw_mp4.write_bytes(b"raw")

    manifest = ProjectManifest(
        project_slug="crop-aware",
        target_format="format_1_shorts",
        items=[
            MediaItem(
                clip_id="raw_001",
                category="raw",
                orig_filename="raw.mp4",
                relative_path="01_input/raw/raw_001.mp4",
                width=576,
                height=1024,
                duration_sec=35.0,
                has_audio=True,
                has_speech=True,
            )
        ],
    )
    segs = _codehub_transcript_segments()[:7]

    # Cut 5 (23.2..31.8, ~27s mid) has NO face (screen shot); others have a face
    def _fake_face_at(video_path: Path, t_sec: float, cfg_in, **kw):
        if 23.0 <= float(t_sec) <= 32.0:
            return []
        return [(200, 300, 140, 180, 0.92)]

    bp, _, _ = scaffold_draft_blueprint(
        proj,
        manifest,
        segs,
        cfg,
        face_at_fn=_fake_face_at,
    )
    # Screen-demo cut should use center_fill & zoom none; other face cuts must not exceed 3 consecutive identical zooms
    screen_cuts = [c for c in bp.cuts if c.source_start >= 23.0 and c.source_end <= 32.5]
    assert screen_cuts and all(c.crop_mode == "center_fill" and c.zoom_punch == "none" for c in screen_cuts)

    run_len = 1
    for i in range(1, len(bp.cuts)):
        if bp.cuts[i].zoom_punch == bp.cuts[i - 1].zoom_punch:
            run_len += 1
            assert run_len <= 3, f"Too many consecutive {bp.cuts[i].zoom_punch} cuts"
        else:
            run_len = 1

    # Mockup for faceless center_fill cut must not draw a face box
    res = render_storyboard_html(proj, blueprint=bp, manifest=manifest, cfg=cfg)
    html_txt = Path(res["html_path"]).read_text(encoding="utf-8")
    # Faceless beat should explicitly indicate NO FACE / center_fill in mockup metadata
    assert "no face detected" in html_txt.lower()


def test_4_needs_footage_checks_raw_frames_and_shared_md_html_source(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("LOCAL_ONLY", "1")
    cfg = _iso_cfg(tmp_path)
    proj = cfg.projects_root / "raw-screen"
    (proj / "01_input" / "raw").mkdir(parents=True, exist_ok=True)
    (proj / "02_index").mkdir(parents=True, exist_ok=True)
    (proj / "03_blueprint").mkdir(parents=True, exist_ok=True)
    (proj / "05_research").mkdir(parents=True, exist_ok=True)

    # Create a real synthetic frame with a clear monitor/code rectangle
    if cfg.ffmpeg_bin:
        img = np.zeros((640, 360, 3), dtype=np.uint8)
        img[80:360, 40:320] = (240, 240, 240)
        img[95:345, 55:305] = (30, 35, 45)
        frame_png = proj / "05_research" / "screen.png"
        Image.fromarray(img).save(frame_png)
        raw_mp4 = proj / "01_input" / "raw" / "raw_001.mp4"
        subprocess.run(
            [
                str(cfg.ffmpeg_bin),
                "-y",
                "-loop",
                "1",
                "-i",
                str(frame_png),
                "-t",
                "10.0",
                "-c:v",
                "libx264",
                "-preset",
                "ultrafast",
                str(raw_mp4),
            ],
            check=True,
            capture_output=True,
        )
    else:
        (proj / "01_input" / "raw" / "raw_001.mp4").write_bytes(b"raw")

    manifest = ProjectManifest(
        project_slug="raw-screen",
        target_format="format_1_shorts",
        items=[
            MediaItem(
                clip_id="raw_001",
                category="raw",
                orig_filename="raw_001.mp4",
                relative_path="01_input/raw/raw_001.mp4",
                width=360,
                height=640,
                duration_sec=5.0,
            )
        ],
    )
    segs = [
        TranscriptSegment(
            id=1,
            clip_id="raw_001",
            start=0.0,
            end=5.0,
            text="So as you can see, this is my setup right now on screen.",
            words=[
                WordTimestamp(word="this", start=1.0, end=1.2),
                WordTimestamp(word="is", start=1.2, end=1.4),
                WordTimestamp(word="my", start=1.4, end=1.6),
                WordTimestamp(word="setup", start=1.6, end=2.0),
            ],
        )
    ]
    plan = build_beat_treatment_plan(proj, manifest, segs, cfg=cfg, raw_duration=5.0, local_only=True)
    assert plan["needs_footage"] == []
    assert any("shown in raw footage @" in str(b.get("visual_note") or "") for b in plan["plans"])

    bp = EditBlueprint(
        project_slug="raw-screen",
        target_format="format_1_shorts",
        mentor_council=["hayden-hillier-smith"],
        lead_editor="hayden-hillier-smith",
        cuts=[EditCut(clip_id="raw_001", source_start=0.0, source_end=5.0)],
    )
    md_p = write_storyboard_md(proj, bp, manifest, segs, cfg=cfg)
    sb_res = render_storyboard_html(proj, blueprint=bp, manifest=manifest, cfg=cfg)
    assert "shown in raw footage @" in md_p.read_text(encoding="utf-8")
    assert "shown in raw footage @" in Path(sb_res["html_path"]).read_text(encoding="utf-8")


def test_5_spoken_line_exact_cut_ownership_codehub_boundaries(tmp_path: Path) -> None:
    cfg = _iso_cfg(tmp_path)
    proj = cfg.projects_root / "codehub-lines"
    (proj / "02_index").mkdir(parents=True, exist_ok=True)
    (proj / "03_blueprint").mkdir(parents=True, exist_ok=True)
    segs = _codehub_transcript_segments()
    cuts = _codehub_cuts()
    (proj / "02_index" / "transcript.json").write_text(json.dumps([s.model_dump() for s in segs]), encoding="utf-8")

    manifest = ProjectManifest(
        project_slug="codehub-lines",
        target_format="format_1_shorts",
        items=[
            MediaItem(
                clip_id="raw_001",
                category="raw",
                orig_filename="codehub.mp4",
                relative_path="01_input/raw/raw_001.mp4",
                width=576,
                height=1024,
                duration_sec=54.7,
            )
        ],
    )
    bp = EditBlueprint(
        project_slug="codehub-lines",
        target_format="format_1_shorts",
        mentor_council=["hayden-hillier-smith"],
        lead_editor="hayden-hillier-smith",
        cuts=cuts,
    )
    md_p = write_storyboard_md(proj, bp, manifest, segs, cfg=cfg)
    sb_res = render_storyboard_html(proj, blueprint=bp, manifest=manifest, cfg=cfg)

    md_lines = [ln for ln in md_p.read_text(encoding="utf-8").splitlines() if ln.startswith("| ") and ln[2].isdigit()]
    assert len(md_lines) == 8
    spoken_per_beat = [ln.split("|")[3].strip() for ln in md_lines]

    assert spoken_per_beat[0].endswith("day.")
    assert not spoken_per_beat[0].endswith("So")
    assert spoken_per_beat[1].startswith("So")
    assert not spoken_per_beat[1].endswith("You")
    assert spoken_per_beat[2].startswith("You")
    assert spoken_per_beat[5].endswith("solutions.")
    assert not spoken_per_beat[5].endswith("really")
    assert spoken_per_beat[6].startswith("really")
    assert "grow. grow." not in spoken_per_beat[6]
    assert spoken_per_beat[6].endswith("you.")
    assert not spoken_per_beat[6].endswith("See")
    assert spoken_per_beat[7].startswith("See you guys")

    html_txt = Path(sb_res["html_path"]).read_text(encoding="utf-8")
    assert "literally every day. So<" not in html_txt
    assert "grow. grow." not in html_txt


def test_6_single_source_of_truth_targets_and_warn_box_with_strict_flag(tmp_path: Path) -> None:
    cfg = _iso_cfg(tmp_path)
    proj = cfg.projects_root / "targets-sync"
    (proj / "01_input" / "raw").mkdir(parents=True, exist_ok=True)
    (proj / "02_index").mkdir(parents=True, exist_ok=True)
    (proj / "03_blueprint").mkdir(parents=True, exist_ok=True)
    (proj / "00_reference").mkdir(parents=True, exist_ok=True)
    (proj / "01_input" / "raw" / "raw_001.mp4").write_bytes(b"raw")

    # Canonical targets differ from hard defaults to prove unified reading
    (proj / "02_index" / "style_targets.json").write_text(
        json.dumps(
            {
                "source": "ig_style:00_reference",
                "avg_shot_len_sec": 13.24,
                "max_visual_hold_sec": 4.5,
                "card_cadence_sec": 10.0,
                "min_speaker_ratio": 0.4,
            }
        ),
        encoding="utf-8",
    )
    manifest = ProjectManifest(
        project_slug="targets-sync",
        target_format="format_1_shorts",
        items=[
            MediaItem(
                clip_id="raw_001",
                category="raw",
                orig_filename="raw.mp4",
                relative_path="01_input/raw/raw_001.mp4",
                width=1080,
                height=1920,
                duration_sec=20.0,
                has_audio=True,
                has_speech=True,
            )
        ],
    )
    segs = _codehub_transcript_segments()[:4]
    generate_brief_and_auto_prompt(proj, manifest, cfg, segments=segs, local_only=True)
    ap_txt = (proj / "00_brief" / "AUTO_PROMPT.md").read_text(encoding="utf-8")

    # Blueprint has short 2s cuts (misses ASL=13.24s!) and 2 cards in 6s (misses card_cadence=10.0s!)
    bp = EditBlueprint(
        project_slug="targets-sync",
        target_format="format_1_shorts",
        mentor_council=["hayden-hillier-smith"],
        lead_editor="hayden-hillier-smith",
        cuts=[
            EditCut(clip_id="raw_001", source_start=0.0, source_end=2.0),
            EditCut(clip_id="raw_001", source_start=2.1, source_end=4.1),
            EditCut(clip_id="raw_001", source_start=4.2, source_end=6.2),
        ],
        motion_cards=[
            MotionOverlay(template="stat_card", timeline_start=0.3, duration=1.5, headline="ONE", subtext="sub"),
            MotionOverlay(template="stat_card", timeline_start=2.4, duration=1.5, headline="TWO", subtext="sub"),
        ],
    )
    sb_res = render_storyboard_html(proj, blueprint=bp, manifest=manifest, cfg=cfg)
    html_txt = Path(sb_res["html_path"]).read_text(encoding="utf-8")
    assert "13.24s" in ap_txt and "13.24s" in html_txt
    assert "warn-box" in html_txt
    assert "non-blocking" in html_txt.lower()
    # Warn box must not be empty when targets are missed
    m_warn = re.search(r'class="warn-box">(.*?)</div>', html_txt, re.S)
    assert m_warn and len(m_warn.group(1).strip()) > 10

    # With strict_targets=False target misses warn only; with strict_targets=True they block
    from tools.video_editor.planner import evaluate_target_compliance, load_reference_targets

    canon = load_reference_targets(proj, manifest)
    assert evaluate_target_compliance(bp, canon, strict_targets=False)["passed"] is True
    strict_eval = evaluate_target_compliance(bp, canon, strict_targets=True)
    assert strict_eval["passed"] is False and strict_eval["warnings"]
    sb_strict = render_storyboard_html(proj, blueprint=bp, manifest=manifest, cfg=cfg, extra_context={"strict_targets": True})
    assert "strict" in Path(sb_strict["html_path"]).read_text(encoding="utf-8").lower()


def test_7_brief_quality_llm_key_topic_stop_entities_refs_intent(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    cfg = _iso_cfg(tmp_path)
    proj = cfg.projects_root / "brief-qual"
    (proj / "01_input" / "raw").mkdir(parents=True, exist_ok=True)
    (proj / "02_index").mkdir(parents=True, exist_ok=True)
    (proj / "01_input" / "raw" / "raw_001.mp4").write_bytes(b"raw")

    manifest = ProjectManifest(
        project_slug="brief-qual",
        target_format="format_1_shorts",
        items=[
            MediaItem(
                clip_id="raw_001",
                category="raw",
                orig_filename="codehub.mp4",
                relative_path="01_input/raw/raw_001.mp4",
                width=576,
                height=1024,
                duration_sec=54.7,
                has_audio=True,
                has_speech=True,
            ),
            MediaItem(
                clip_id="ref_001",
                category="reference",
                orig_filename="ref_reel.mp4",
                relative_path="00_reference/ref_001.mp4",
                source="instagram",
                source_url="https://www.instagram.com/reel/XYZ/",
                duration_sec=20.0,
            ),
        ],
    )
    segs = _codehub_transcript_segments()

    # 1. Deterministic quality fixes: concise 1-sentence Topic (not raw first line), no "See" entity, separated Refs, rich intent
    res_det = generate_brief_and_auto_prompt(
        proj, manifest, cfg, segments=segs, client_ig="@code.hub.india", local_only=True
    )
    vb_txt = Path(res_det["video_brief_md"]).read_text(encoding="utf-8")
    m_topic = re.search(r"\*\*Topic\*\*:\s*(.+)", vb_txt)
    assert m_topic is not None
    topic_val = m_topic.group(1).strip()
    assert not topic_val.startswith("So every day new project")
    assert "`See`" not in vb_txt
    # Manifest section inside UNTRUSTED_MEDIA_DATA should contain raw_001 ONLY, while ref_001 sits in ## References
    m_untrusted = re.search(r"<UNTRUSTED_MEDIA_DATA>(.*?)</UNTRUSTED_MEDIA_DATA>", vb_txt, re.S)
    assert m_untrusted and "raw_001" in m_untrusted.group(1) and "ref_001" not in m_untrusted.group(1)
    assert "## References" in vb_txt and "ref_001" in vb_txt.split("## References", 1)[1]
    assert "`general_creator`" not in vb_txt

    # 2. When a router key env exists & local_only=False, LLM path runs automatically
    monkeypatch.setenv("GROQ_API_KEY", "gsk_test_dummy_123")
    with patch(
        "tools.video_editor.brief.call_role",
        return_value={
            "ok": True,
            "provider": "groq",
            "model": "openai/gpt-oss-120b",
            "text": json.dumps(
                {
                    "topic": "Developer daily problem-solving and growth behind the scenes.",
                    "goal": "Inspire builders",
                    "audience": "Software developers",
                    "tone": "Authentic",
                    "must_keep_lines": ["this is my setup"],
                    "cta": "See you guys in the next reel.",
                    "banned_visuals": ["Generic charts"],
                }
            ),
        },
    ) as mock_role:
        res_llm = generate_brief_and_auto_prompt(
            proj, manifest, cfg, segments=segs, client_ig="@code.hub.india", niche="coding", local_only=False
        )
    assert mock_role.called
    assert "llm_router" in res_llm["mode"]


def test_8_beat_purpose_labels_from_content(tmp_path: Path) -> None:
    cfg = _iso_cfg(tmp_path)
    proj = cfg.projects_root / "purpose-lbl"
    (proj / "02_index").mkdir(parents=True, exist_ok=True)
    (proj / "03_blueprint").mkdir(parents=True, exist_ok=True)
    segs = _codehub_transcript_segments()
    manifest = ProjectManifest(
        project_slug="purpose-lbl",
        target_format="format_1_shorts",
        items=[
            MediaItem(
                clip_id="raw_001",
                category="raw",
                orig_filename="codehub.mp4",
                relative_path="01_input/raw/raw_001.mp4",
                width=576,
                height=1024,
                duration_sec=54.7,
            )
        ],
    )
    bp = EditBlueprint(
        project_slug="purpose-lbl",
        target_format="format_1_shorts",
        mentor_council=["hayden-hillier-smith"],
        lead_editor="hayden-hillier-smith",
        cuts=_codehub_cuts(),
    )
    (proj / "02_index" / "transcript.json").write_text(json.dumps([s.model_dump() for s in segs]), encoding="utf-8")
    res = render_storyboard_html(proj, blueprint=bp, manifest=manifest, cfg=cfg)
    html_txt = Path(res["html_path"]).read_text(encoding="utf-8")
    # Cut 5 ("this is my setup") -> PROOF; Cut 8 ("See you guys in the next reel.") -> CTA
    p5 = html_txt.split('data-cut-index="5"')[1].split("</article>")[0]
    p8 = html_txt.split('data-cut-index="8"')[1].split("</article>")[0]
    assert ">PROOF<" in p5
    assert ">CTA<" in p8


def test_9_hook_check_alternative_opening_in_header_without_silent_reorder(tmp_path: Path) -> None:
    cfg = _iso_cfg(tmp_path)
    proj = cfg.projects_root / "hook-chk"
    (proj / "02_index").mkdir(parents=True, exist_ok=True)
    (proj / "03_blueprint").mkdir(parents=True, exist_ok=True)
    segs = _codehub_transcript_segments()[:3]
    (proj / "02_index" / "transcript.json").write_text(json.dumps([s.model_dump() for s in segs]), encoding="utf-8")
    (proj / "02_index" / "VIDEO_BRIEF.md").write_text(
        "# Video Brief\n\n## Hook Candidates (First 10s)\n\n"
        "1. `5.64s–10.66s` (score=4.2, contrarian): So every day new project comes up, you work on a project, new problems come up.\n"
        "2. `0.00s–5.04s` (score=2.0, opening): I get fascinated by the things life throws at me every day.\n",
        encoding="utf-8",
    )
    manifest = ProjectManifest(
        project_slug="hook-chk",
        target_format="format_1_shorts",
        items=[
            MediaItem(
                clip_id="raw_001",
                category="raw",
                orig_filename="codehub.mp4",
                relative_path="01_input/raw/raw_001.mp4",
                width=576,
                height=1024,
                duration_sec=20.0,
            )
        ],
    )
    bp = EditBlueprint(
        project_slug="hook-chk",
        target_format="format_1_shorts",
        mentor_council=["hayden-hillier-smith"],
        lead_editor="hayden-hillier-smith",
        cuts=[
            EditCut(clip_id="raw_001", source_start=0.0, source_end=5.04),
            EditCut(clip_id="raw_001", source_start=5.64, source_end=10.66),
        ],
    )
    res = render_storyboard_html(proj, blueprint=bp, manifest=manifest, cfg=cfg)
    html_txt = Path(res["html_path"]).read_text(encoding="utf-8")
    assert "Alternative Opening" in html_txt
    assert "5.64s" in html_txt
    assert bp.cuts[0].source_start == 0.0  # Never silently reordered


def test_10_header_resolution_upscale_warning_and_burned_captions_note(tmp_path: Path) -> None:
    cfg = _iso_cfg(tmp_path)
    proj = cfg.projects_root / "hdr-notes"
    (proj / "02_index").mkdir(parents=True, exist_ok=True)
    (proj / "03_blueprint").mkdir(parents=True, exist_ok=True)
    manifest = ProjectManifest(
        project_slug="hdr-notes",
        target_format="format_1_shorts",
        items=[
            MediaItem(
                clip_id="raw_001",
                category="raw",
                orig_filename="codehub.mp4",
                relative_path="01_input/raw/raw_001.mp4",
                width=576,
                height=1024,
                duration_sec=10.0,
                has_burned_captions=True,
            )
        ],
    )
    bp = EditBlueprint(
        project_slug="hdr-notes",
        target_format="format_1_shorts",
        width=1080,
        height=1920,
        cover_burned_captions=False,
        mentor_council=["hayden-hillier-smith"],
        lead_editor="hayden-hillier-smith",
        cuts=[EditCut(clip_id="raw_001", source_start=0.0, source_end=5.0)],
    )
    res = render_storyboard_html(proj, blueprint=bp, manifest=manifest, cfg=cfg)
    html_txt = Path(res["html_path"]).read_text(encoding="utf-8")
    assert "576x1024" in html_txt
    assert "1080x1920" in html_txt
    assert "1.88x" in html_txt
    assert "burned-in captions" in html_txt.lower()
    assert "cover_burned_captions=false" in html_txt.lower()
