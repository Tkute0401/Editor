"""Polish Pass Phase 4 (AI Asset Gate) & Phase 5 (Transition Ghosting & Same-Angle Rule) tests."""

from __future__ import annotations

import csv
from pathlib import Path

import cv2
import numpy as np

from tools.video_editor.broll_sourcing import (
    build_flux_beat_prompt,
    check_ai_relevance_gate,
    check_and_autograde_palette,
    validate_broll_render_gates,
    validate_flux_prompt,
)
from tools.video_editor.config import load_config
from tools.video_editor.ingest import next_ai_clip_id
from tools.video_editor.planner import validate_no_same_angle_crossfade
from tools.video_editor.review import check_transition_ghosting
from tools.video_editor.schemas import BrollOverlay, EditBlueprint, EditCut, MediaItem, ProjectManifest
from tools.video_editor.stock_finder import write_license_ledger


def _make_scene_a(w: int = 320, h: int = 240) -> np.ndarray:
    img = np.zeros((h, w, 3), dtype=np.uint8)
    img[:] = (22, 26, 36)
    for x in range(30, w - 30, 50):
        cv2.rectangle(img, (x, 30), (x + 24, h - 30), (220, 230, 240), 2)
    cv2.putText(img, "SCENE A", (40, 120), cv2.FONT_HERSHEY_SIMPLEX, 1.0, (255, 255, 255), 2)
    return img


def _make_scene_b(w: int = 320, h: int = 240) -> np.ndarray:
    img = np.zeros((h, w, 3), dtype=np.uint8)
    img[:] = (35, 20, 18)
    for y in range(25, h - 25, 45):
        cv2.line(img, (20, y), (w - 20, y + 25), (120, 220, 160), 3)
    cv2.circle(img, (w // 2, h // 2), 65, (80, 200, 240), 3)
    return img


def _write_test_video(path: Path, frames: list[np.ndarray], fps: float = 30.0) -> None:
    h, w = frames[0].shape[:2]
    fourcc = cv2.VideoWriter_fourcc(*"mp4v")
    writer = cv2.VideoWriter(str(path), fourcc, fps, (w, h))
    assert writer.isOpened()
    for fr in frames:
        writer.write(fr)
    writer.release()


def test_ai_clip_id_naming_and_ledger_columns(tmp_path: Path) -> None:
    items = [
        MediaItem(clip_id="stock_001", orig_filename="stock_001.mp4", relative_path="01_input/broll_stock/stock_001.mp4", category="broll_stock", media_kind="video", license_tier="pd_cc0", source="wikimedia", source_url="https://example.com/w", license="CC0", sha256="a" * 64),
        MediaItem(clip_id="ai_001", orig_filename="ai_001_flux_25d.mp4", relative_path="01_input/broll_stock/ai_001.mp4", category="broll_stock", media_kind="video", license_tier="pd_cc0", source="cloudflare_flux", source_url="https://developers.cloudflare.com/workers-ai/models/flux-1-schnell/", license="Apache-2.0", ai_generated=True, watermark_free=True, sha256="b" * 64),
    ]
    assert next_ai_clip_id(items) == "ai_002"
    assert not next_ai_clip_id(items).startswith("stock_")

    manifest = ProjectManifest(project_slug="t_ai", target_format="format_1_shorts", items=items)
    bp = EditBlueprint(
        project_slug="t_ai",
        target_format="format_1_shorts",
        mentor_council=["qa"],
        lead_editor="qa",
        cuts=[EditCut(clip_id="stock_001", source_start=0.0, source_end=2.0)],
        brolls=[BrollOverlay(clip_id="ai_001", timeline_start=0.5, duration=1.5, placement="pip_top_right", usage_mode="pip")],
    )
    ledger_csv, _ = write_license_ledger(bp, manifest, tmp_path)
    rows = list(csv.DictReader(ledger_csv.open(encoding="utf-8")))
    assert "source" in rows[0] and "ai_generated" in rows[0]
    by_cid = {r["clip_id_or_ref"]: r for r in rows}
    assert by_cid["ai_001"]["ai_generated"] == "true"
    assert by_cid["ai_001"]["source"] == "cloudflare_flux"
    assert by_cid["stock_001"]["ai_generated"] == "false"


def test_flux_prompt_and_palette_autograde_and_relevance(tmp_path: Path, monkeypatch) -> None:
    bad = validate_flux_prompt("abstract dark purple digital energy flow waves", "institutional candle liquidity", "#84CC16")
    assert not bad["passed"]
    assert any("FLUX_PROMPT_NO_CONCEPT" in e for e in bad["errors"])
    assert any("FLUX_PROMPT_MISSING_BRAND_COLOR" in e for e in bad["errors"])
    assert bad["prefer_generated_chart"] is True

    good_prompt = build_flux_beat_prompt("smart trading execution desk", "#84CC16")
    good = validate_flux_prompt(good_prompt, "smart trading execution desk", "#84CC16")
    assert good["passed"]

    # Create magenta/blue off-brand image (>20 deg hue from #84CC16) and verify autograde brings it into range
    img = np.zeros((160, 120, 3), dtype=np.uint8)
    img[:, :, :] = (210, 40, 200)  # BGR magenta
    img_path = tmp_path / "offbrand.jpg"
    cv2.imwrite(str(img_path), img)
    res = check_and_autograde_palette(img_path, "#84CC16", max_diff_deg=20.0)
    assert res["autograded"] is True
    assert res["diff_before_deg"] > 20.0
    assert res["diff_after_deg"] <= 20.0

    # Relevance gate rejects low CLIP score (abstract/off-beat) & prefers generated chart for chart beats
    monkeypatch.setattr(
        "tools.video_editor.broll_sourcing._try_local_clip_onnx_score",
        lambda beat, frames, cfg: {"score": 1.8, "max_cosine": 0.14},
    )
    rel = check_ai_relevance_gate("candlestick breakout volume", [img_path], load_config())
    assert rel["passed"] is False
    assert rel["prefer_generated_chart"] is True


def test_ai_asset_blocked_in_fullscreen_allowed_in_pip(tmp_path: Path) -> None:
    ai_item = MediaItem(
        clip_id="ai_001",
        orig_filename="ai_001_flux_25d.mp4",
        relative_path="01_input/broll_stock/ai_001.mp4",
        category="broll_stock",
        media_kind="video",
        license_tier="pd_cc0",
        source="cloudflare_flux",
        source_id="cloudflare_flux",
        source_url="https://developers.cloudflare.com/workers-ai/models/flux-1-schnell/",
        license="Apache-2.0",
        ai_generated=True,
        watermark_free=True,
        analyzed=True,
        width=768,
        height=1024,
        duration_sec=3.5,
        motion_score=0.6,
        still_motion_scale=1.12,
        sha256="c" * 64,
    )
    manifest = ProjectManifest(project_slug="t_gate", target_format="format_1_shorts", items=[ai_item])

    bp_full = EditBlueprint(
        project_slug="t_gate",
        target_format="format_1_shorts",
        mentor_council=["qa"],
        lead_editor="qa",
        cuts=[EditCut(clip_id="clip_001", source_start=0.0, source_end=5.0)],
        brolls=[BrollOverlay(clip_id="ai_001", timeline_start=1.0, duration=2.5, placement="fullscreen", usage_mode="fullscreen")],
    )
    errs_full = validate_broll_render_gates(bp_full, manifest)
    assert any("AI_FULLSCREEN_PRIMARY_BLOCKED" in e for e in errs_full)

    bp_pip = EditBlueprint(
        project_slug="t_gate",
        target_format="format_1_shorts",
        mentor_council=["qa"],
        lead_editor="qa",
        cuts=[EditCut(clip_id="clip_001", source_start=0.0, source_end=5.0)],
        brolls=[BrollOverlay(clip_id="ai_001", timeline_start=1.0, duration=2.5, placement="pip_top_right", usage_mode="pip")],
    )
    errs_pip = validate_broll_render_gates(bp_pip, manifest)
    assert not any("AI_FULLSCREEN_PRIMARY_BLOCKED" in e for e in errs_pip)


def test_same_angle_crossfade_and_transition_ghosting_detector(tmp_path: Path) -> None:
    bp_bad = EditBlueprint(
        project_slug="t_ghost",
        target_format="format_1_shorts",
        mentor_council=["qa"],
        lead_editor="qa",
        cuts=[
            EditCut(clip_id="clip_001", source_start=0.0, source_end=1.0, transition_in="cut", transition_preset="cut"),
            EditCut(clip_id="clip_001", source_start=2.0, source_end=3.0, transition_in="dissolve", transition_preset="dissolve"),
        ],
    )
    sa_errs = validate_no_same_angle_crossfade(bp_bad)
    assert len(sa_errs) == 1 and "SAME_ANGLE_CROSSFADE" in sa_errs[0]

    # Topic change or hard cut passes same-angle check
    bp_ok = EditBlueprint(
        project_slug="t_ghost",
        target_format="format_1_shorts",
        mentor_council=["qa"],
        lead_editor="qa",
        cuts=[
            EditCut(clip_id="clip_001", source_start=0.0, source_end=1.0, transition_in="cut", transition_preset="cut"),
            EditCut(clip_id="clip_001", source_start=2.0, source_end=3.0, transition_in="cut", transition_preset="cut", jump_zoom="alt_112"),
        ],
    )
    assert validate_no_same_angle_crossfade(bp_ok) == []

    # Synthetic 2.0s video: A (frames 0..26), crossfade blend around t=1.0s (frames 27..33), B (frames 34..59)
    a = _make_scene_a()
    b = _make_scene_b()
    blend = cv2.addWeighted(a, 0.5, b, 0.5, 0)
    ghost_frames = [a] * 27 + [blend] * 7 + [b] * 26
    ghost_mp4 = tmp_path / "ghosted.mp4"
    _write_test_video(ghost_mp4, ghost_frames, fps=30.0)

    res_ghost = check_transition_ghosting(ghost_mp4, bp_bad, extra_timestamps=[1.0])
    assert res_ghost["passed"] is False
    assert res_ghost["flagged_count"] >= 1

    # Hard cut clip: pure A (frames 0..29) then pure B (frames 30..59)
    clean_frames = [a] * 30 + [b] * 30
    clean_mp4 = tmp_path / "hardcut.mp4"
    _write_test_video(clean_mp4, clean_frames, fps=30.0)

    res_clean = check_transition_ghosting(clean_mp4, bp_ok)
    assert res_clean["passed"] is True
    assert res_clean["flagged_count"] == 0
