"""10-second synthetic end-to-end smoke project and render verification."""

from __future__ import annotations

import json
import platform
import shutil
import time
from pathlib import Path
from typing import Any

from .config import EditorConfig, atomic_write_text, find_binary, load_config, run_subprocess
from .generate_assets import ensure_default_assets
from .ingest import ingest_local_path
from .media_analyzer import analyze_manifest
from .render_ffmpeg import render_final_mp4
from .schemas import (
    EditBlueprint,
    EditCut,
    BrollOverlay,
    MotionOverlay,
    ProjectManifest,
    SfxTrigger,
    TranscriptSegment,
    WordTimestamp,
)


def collect_runtime_versions(cfg: EditorConfig) -> dict[str, str]:
    """Return observed Python, Node, and FFmpeg version strings."""
    versions: dict[str, str] = {"python": platform.python_version()}

    node_bin = find_binary("node")
    if node_bin:
        res_node = run_subprocess([str(node_bin), "--version"], timeout_sec=10, cfg=cfg)
        versions["node"] = (res_node.stdout or "").strip() or "unknown"
    else:
        versions["node"] = "NOT AVAILABLE"

    ff_bin = cfg.ffmpeg_bin
    if ff_bin:
        res_ff = run_subprocess([str(ff_bin), "-version"], timeout_sec=10, cfg=cfg)
        first_line = (res_ff.stdout or "").splitlines()[0].strip() if (res_ff.stdout or "").strip() else "unknown"
        versions["ffmpeg"] = first_line
    else:
        versions["ffmpeg"] = "NOT AVAILABLE"
    return versions


def run_smoke_project(
    cfg: EditorConfig | None = None,
    *,
    project_slug: str = "smoke-baseline",
    clean: bool = True,
) -> dict[str, Any]:
    """Create a 10-second synthetic project, render it end to end, and verify output."""
    t_total_start = time.perf_counter()
    cfg = cfg or load_config()
    if not cfg.ffmpeg_bin or not cfg.ffprobe_bin:
        raise RuntimeError("FFmpeg and FFprobe binaries are required for smoke render.")

    ensure_default_assets()
    project_dir = cfg.projects_root / project_slug
    if clean and project_dir.exists():
        shutil.rmtree(project_dir, ignore_errors=True)
    project_dir.mkdir(parents=True, exist_ok=True)

    synth_dir = project_dir / "temp" / "synthetic_src"
    synth_dir.mkdir(parents=True, exist_ok=True)
    raw_src = synth_dir / "smoke_talking_head_10s.mp4"
    broll_src = synth_dir / "smoke_broll_motion_3s.mp4"

    t_gen_start = time.perf_counter()
    res_raw = run_subprocess(
        [
            str(cfg.ffmpeg_bin),
            "-y",
            "-f",
            "lavfi",
            "-i",
            "testsrc2=size=1280x720:rate=30:duration=10",
            "-f",
            "lavfi",
            "-i",
            "sine=frequency=440:sample_rate=48000:duration=10",
            "-c:v",
            "libx264",
            "-preset",
            "ultrafast",
            "-pix_fmt",
            "yuv420p",
            "-c:a",
            "aac",
            "-ac",
            "2",
            str(raw_src),
        ],
        timeout_sec=90,
        cfg=cfg,
    )
    if res_raw.returncode != 0:
        raise RuntimeError(f"Synthetic raw generation failed: {res_raw.stderr[-300:]}")

    res_broll = run_subprocess(
        [
            str(cfg.ffmpeg_bin),
            "-y",
            "-f",
            "lavfi",
            "-i",
            "testsrc2=size=1080x1920:rate=30:duration=3",
            "-an",
            "-c:v",
            "libx264",
            "-preset",
            "ultrafast",
            "-pix_fmt",
            "yuv420p",
            str(broll_src),
        ],
        timeout_sec=90,
        cfg=cfg,
    )
    if res_broll.returncode != 0:
        raise RuntimeError(f"Synthetic broll generation failed: {res_broll.stderr[-300:]}")
    t_gen_sec = round(time.perf_counter() - t_gen_start, 3)

    manifest = ProjectManifest(project_slug=project_slug, target_format="format_1_shorts")
    raw_items = ingest_local_path(raw_src, project_dir, "raw", manifest)
    broll_items = ingest_local_path(broll_src, project_dir, "broll_drive", manifest)
    for item in raw_items + broll_items:
        item.license_tier = "pd_cc0"
        item.license = "CC0-1.0"
        item.source = "synthetic_smoke"

    t_ana_start = time.perf_counter()
    analysis = analyze_manifest(manifest, project_dir, cfg)
    atomic_write_text(project_dir / "02_index" / "manifest.json", manifest.model_dump_json(indent=2))
    atomic_write_text(project_dir / "02_index" / "analysis.json", json.dumps(analysis, indent=2))
    t_ana_sec = round(time.perf_counter() - t_ana_start, 3)

    segments = [
        TranscriptSegment(
            id=1,
            clip_id="raw_001",
            start=0.2,
            end=4.8,
            text="Smoke baseline check one two three",
            words=[
                WordTimestamp(word="Smoke", start=0.3, end=0.9),
                WordTimestamp(word="baseline", start=1.0, end=1.8),
                WordTimestamp(word="check", start=1.9, end=2.6),
                WordTimestamp(word="one", start=2.8, end=3.4),
                WordTimestamp(word="two", start=3.5, end=4.1),
                WordTimestamp(word="three", start=4.2, end=4.7),
            ],
        ),
        TranscriptSegment(
            id=2,
            clip_id="raw_001",
            start=5.1,
            end=9.7,
            text="Ten second pipeline render verified",
            words=[
                WordTimestamp(word="Ten", start=5.2, end=5.8),
                WordTimestamp(word="second", start=5.9, end=6.6),
                WordTimestamp(word="pipeline", start=6.7, end=7.6),
                WordTimestamp(word="render", start=7.7, end=8.5),
                WordTimestamp(word="verified", start=8.6, end=9.6),
            ],
        ),
    ]
    atomic_write_text(
        project_dir / "02_index" / "transcript.json",
        json.dumps([s.model_dump() for s in segments], indent=2),
    )

    blueprint = EditBlueprint(
        project_slug=project_slug,
        target_format="format_1_shorts",
        width=1080,
        height=1920,
        fps=30,
        cuts=[
            EditCut(clip_id="raw_001", source_start=0.0, source_end=5.0, speed=1.0, zoom_punch="punch_in"),
            EditCut(clip_id="raw_001", source_start=5.0, source_end=10.0, speed=1.0, zoom_punch="smooth_push"),
        ],
        brolls=[
            BrollOverlay(clip_id="broll_001", timeline_start=3.0, duration=2.0, source_start=0.0, placement="fullscreen"),
        ],
        motion_cards=[
            MotionOverlay(template="stat_card", timeline_start=0.6, duration=1.8, headline="10S SMOKE", subtext="Baseline check", anchor_phrase="Smoke"),
        ],
        sfx=[
            SfxTrigger(sfx_name="whoosh", timeline_at=3.0, volume_db=-9.0),
        ],
        music_track="ambient_bed",
        music_duck_db=-18.0,
        caption_style="hormozi_pop",
        mentor_council=["hayden-hillier-smith", "harry-dry"],
        lead_editor="hayden-hillier-smith",
        creative_rationale="Synthetic 10-second baseline smoke render.",
    )
    atomic_write_text(project_dir / "03_blueprint" / "edit_blueprint.json", blueprint.model_dump_json(indent=2))

    t_ren_start = time.perf_counter()
    metrics = render_final_mp4(
        blueprint,
        manifest,
        segments,
        project_dir,
        cfg,
        remotion_available=False,
        enforce_broll_gates=True,
    )
    t_ren_sec = round(time.perf_counter() - t_ren_start, 3)
    t_total_sec = round(time.perf_counter() - t_total_start, 3)

    return {
        "project_slug": project_slug,
        "project_dir": str(project_dir),
        "versions": collect_runtime_versions(cfg),
        "timings_sec": {
            "synthetic_gen": t_gen_sec,
            "analyze": t_ana_sec,
            "render_and_verify": t_ren_sec,
            "total": t_total_sec,
        },
        "metrics": metrics,
    }
