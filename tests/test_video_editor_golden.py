"""Golden End-to-End FFmpeg render verification on synthetic VFR/audio inputs."""

from __future__ import annotations

from pathlib import Path

import pytest

from tools.video_editor.config import EditorConfig, run_subprocess
from tools.video_editor.generate_assets import ensure_default_assets
from tools.video_editor.ingest import ingest_local_path
from tools.video_editor.media_analyzer import probe_media_item
from tools.video_editor.preflight import load_config
from tools.video_editor.render_ffmpeg import render_final_mp4
from tools.video_editor.schemas import (
    BrollOverlay,
    EditBlueprint,
    EditCut,
    MotionOverlay,
    MusicKeyframe,
    ProjectManifest,
    SfxTrigger,
    TranscriptSegment,
    WordTimestamp,
)


@pytest.mark.slow
def test_golden_e2e_synthetic_render_verification(tmp_path: Path) -> None:
    cfg = load_config()
    if not cfg.ffmpeg_bin or not cfg.ffprobe_bin:
        pytest.fail("FFmpeg and FFprobe binaries must be provisioned before running Golden E2E verification.")

    ensure_default_assets()

    src_dir = tmp_path / "synthetic_inputs"
    src_dir.mkdir(parents=True)
    raw_src = src_dir / "Talking Head (Take 1).mp4"
    broll_src = src_dir / "Product Desk Shot #2.mp4"

    # Generate synthetic 6s raw clip with tone audio (BT.709, 1280x720 -> triggers 9:16 center_fill crop + zoom_punch)
    res_raw = run_subprocess(
        [
            str(cfg.ffmpeg_bin),
            "-y",
            "-f",
            "lavfi",
            "-i",
            "testsrc2=size=1280x720:rate=30:duration=6",
            "-f",
            "lavfi",
            "-i",
            "sine=frequency=440:sample_rate=48000:duration=6",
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
        timeout_sec=60,
        cfg=cfg,
    )
    assert res_raw.returncode == 0, res_raw.stderr

    # Generate synthetic 4s vertical B-roll (muted, no audio track)
    res_br = run_subprocess(
        [
            str(cfg.ffmpeg_bin),
            "-y",
            "-f",
            "lavfi",
            "-i",
            "smptehdbars=size=720x1280:rate=24:duration=4",
            "-an",
            "-c:v",
            "libx264",
            "-preset",
            "ultrafast",
            "-pix_fmt",
            "yuv420p",
            str(broll_src),
        ],
        timeout_sec=60,
        cfg=cfg,
    )
    assert res_br.returncode == 0, res_br.stderr

    project_dir = tmp_path / "golden_project"
    manifest = ProjectManifest(project_slug="golden-smoke", target_format="format_1_shorts")
    raw_items = ingest_local_path(raw_src, project_dir, "raw", manifest)
    broll_items = ingest_local_path(broll_src, project_dir, "broll_drive", manifest)
    for it in raw_items + broll_items:
        probe_media_item(it, project_dir, cfg)

    segments = [
        TranscriptSegment(
            id=1,
            clip_id="raw_001",
            start=0.4,
            end=5.0,
            text="This hook grabs attention fast",
            words=[
                WordTimestamp(word="This", start=0.5, end=0.9),
                WordTimestamp(word="hook", start=1.0, end=1.5),
                WordTimestamp(word="grabs", start=1.8, end=2.3),
                WordTimestamp(word="attention", start=2.8, end=3.6),
                WordTimestamp(word="fast", start=3.8, end=4.6),
            ],
        )
    ]

    blueprint = EditBlueprint(
        project_slug="golden-smoke",
        target_format="format_1_shorts",
        width=1080,
        height=1920,
        fps=30,
        cuts=[
            EditCut(clip_id="raw_001", source_start=0.2, source_end=2.7, speed=1.0, zoom_punch="punch_in"),
            EditCut(clip_id="raw_001", source_start=3.0, source_end=5.5, speed=1.0, zoom_punch="smooth_push"),
        ],
        brolls=[
            BrollOverlay(clip_id="broll_001", timeline_start=1.8, duration=1.5, source_start=0.0, placement="fullscreen"),
        ],
        motion_cards=[
            MotionOverlay(template="stat_card", timeline_start=0.5, duration=1.6, headline="3X RETENTION", subtext="Golden pipeline check"),
        ],
        sfx=[
            SfxTrigger(sfx_name="whoosh", timeline_at=1.8, volume_db=-8.0),
        ],
        music_track="ambient_bed",
        music_duck_db=-18.0,
        caption_style="hormozi_pop",
        mentor_council=["hayden-hillier-smith", "harry-dry"],
        lead_editor="hayden-hillier-smith",
    )

    isolated_cfg = EditorConfig(
        repo_root=cfg.repo_root,
        storage_root=tmp_path / "storage",
        projects_root=tmp_path / "projects",
        tools_cache_bin=cfg.tools_cache_bin,
        hf_home=tmp_path / "hf",
        temp_root=tmp_path / "tmp_work",
        remotion_cache=tmp_path / "remotion",
        pexels_api_key="",
        pixabay_api_key="",
        whisper_model_cpu="base",
        whisper_compute_cpu="int8",
        whisper_cpu_threads=4,
    )

    metrics = render_final_mp4(
        blueprint,
        manifest,
        segments,
        project_dir,
        isolated_cfg,
        remotion_available=False,
    )

    assert metrics["verified"] is True
    assert Path(metrics["output_mp4"]).exists()
    assert metrics["width"] == 1080
    assert metrics["height"] == 1920
    assert abs(metrics["fps"] - 30.0) <= 0.5
    assert metrics["is_vfr"] is False
    assert metrics["av_sync_delta_sec"] <= 0.08
    assert metrics["integrated_lufs"] is not None
    assert -20.0 <= metrics["integrated_lufs"] <= -10.0
    assert metrics["preview_sheet"] is not None
    assert Path(metrics["preview_sheet"]).exists()
    assert (project_dir / "04_output" / "captions.srt").exists()


@pytest.mark.slow
def test_golden_e2e_gif_quote_xfade_lightleak_render(tmp_path: Path) -> None:
    from PIL import Image
    from tools.video_editor.schemas import MusicKeyframe
    from tools.video_editor.stock_finder import render_quote_screenshot

    cfg = load_config()
    if not cfg.ffmpeg_bin or not cfg.ffprobe_bin:
        pytest.fail("FFmpeg and FFprobe binaries must be provisioned before running Golden E2E verification.")

    ensure_default_assets()
    src_dir = tmp_path / "inputs"
    src_dir.mkdir(parents=True)
    raw_src = src_dir / "Speaker Wide.mp4"
    res_raw = run_subprocess(
        [
            str(cfg.ffmpeg_bin),
            "-y",
            "-f",
            "lavfi",
            "-i",
            "testsrc2=size=1280x720:rate=30:duration=6",
            "-f",
            "lavfi",
            "-i",
            "sine=frequency=330:sample_rate=48000:duration=6",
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
        timeout_sec=60,
        cfg=cfg,
    )
    assert res_raw.returncode == 0, res_raw.stderr

    gif_src = src_dir / "reaction_loop.gif"
    gif_frames = [Image.new("RGB", (320, 320), (40 + i * 35, 110, 220)) for i in range(6)]
    gif_frames[0].save(str(gif_src), save_all=True, append_images=gif_frames[1:], duration=100, loop=0)

    project_dir = tmp_path / "milestone_golden"
    manifest = ProjectManifest(project_slug="milestone-golden", target_format="format_1_shorts")
    raw_items = ingest_local_path(raw_src, project_dir, "raw", manifest)
    gif_items = ingest_local_path(gif_src, project_dir, "broll_drive", manifest)
    for it in raw_items + gif_items:
        probe_media_item(it, project_dir, cfg)
    raw_items[0].face_center_x = 0.62
    raw_items[0].face_center_y = 0.38

    quote_item = render_quote_screenshot(
        "KEY PROOF",
        "Tilted cutout cards + animated GIFs + optical light leaks.",
        "@digital_supremacy",
        project_dir,
        manifest,
        cfg,
    )

    segments = [
        TranscriptSegment(
            id=1,
            clip_id="raw_001",
            start=0.2,
            end=4.8,
            text="Fast dynamic edits hold focus cleanly",
            words=[
                WordTimestamp(word="Fast", start=0.3, end=0.8),
                WordTimestamp(word="dynamic", start=0.9, end=1.5),
                WordTimestamp(word="edits", start=1.6, end=2.2),
                WordTimestamp(word="hold", start=2.8, end=3.3),
                WordTimestamp(word="focus", start=3.4, end=4.0),
                WordTimestamp(word="cleanly", start=4.1, end=4.7),
            ],
        )
    ]

    blueprint = EditBlueprint(
        project_slug="milestone-golden",
        target_format="format_1_shorts",
        width=1080,
        height=1920,
        fps=30,
        cuts=[
            EditCut(
                clip_id="raw_001",
                source_start=0.2,
                source_end=2.7,
                speed=1.0,
                crop_mode="face_focus",
                transition_in="cut",
                cam_grade="clean_creator",
            ),
            EditCut(
                clip_id="raw_001",
                source_start=2.8,
                source_end=5.3,
                speed=1.0,
                crop_mode="face_focus",
                transition_in="whip",
                cam_grade="moody_contrast",
            ),
        ],
        brolls=[
            BrollOverlay(
                clip_id=gif_items[0].clip_id,
                timeline_start=0.9,
                duration=1.2,
                placement="fullscreen",
            ),
            BrollOverlay(
                clip_id=quote_item.clip_id,
                timeline_start=2.6,
                duration=1.5,
                placement="pip_top",
                tilt_deg=-3.5,
            ),
        ],
        motion_cards=[
            MotionOverlay(
                template="glow_statement",
                timeline_start=0.3,
                duration=1.2,
                headline="FAST HOOK",
                subtext="XFADE + LIGHT LEAK",
                accent_color="#00E5FF",
            ),
        ],
        sfx=[
            SfxTrigger(sfx_name="paper_flip", timeline_at=2.6, volume_db=-8.0),
            SfxTrigger(sfx_name="shutter", timeline_at=0.9, volume_db=-10.0),
        ],
        music_track="ambient_bed",
        music_duck_db=-18.0,
        music_keyframes=[
            MusicKeyframe(timeline_at=0.0, volume_db=-19.0),
            MusicKeyframe(timeline_at=1.8, volume_db=-34.0),
            MusicKeyframe(timeline_at=3.0, volume_db=-15.0),
        ],
        cover_burned_captions=True,
        use_light_leak=True,
        use_grain_overlay=True,
        caption_style="hormozi_pop",
        mentor_council=["hayden-hillier-smith", "ben-marriott"],
        lead_editor="hayden-hillier-smith",
    )

    isolated_cfg = EditorConfig(
        repo_root=cfg.repo_root,
        storage_root=tmp_path / "storage",
        projects_root=tmp_path / "projects",
        tools_cache_bin=cfg.tools_cache_bin,
        hf_home=tmp_path / "hf",
        temp_root=tmp_path / "tmp_work",
        remotion_cache=tmp_path / "remotion",
        pexels_api_key="",
        pixabay_api_key="",
        whisper_model_cpu="base",
        whisper_compute_cpu="int8",
        whisper_cpu_threads=4,
    )

    metrics = render_final_mp4(
        blueprint,
        manifest,
        segments,
        project_dir,
        isolated_cfg,
        remotion_available=False,
    )
    assert metrics["verified"] is True
    assert Path(metrics["output_mp4"]).exists()
    assert metrics["width"] == 1080
    assert metrics["height"] == 1920
    assert metrics["is_vfr"] is False
    assert metrics["duration_sec"] >= 4.2
