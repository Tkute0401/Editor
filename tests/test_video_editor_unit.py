"""Fast offline unit tests for video_editor schemas, sanitization, remapping, and guards."""

from __future__ import annotations

from pathlib import Path

import pytest

from tools.video_editor.audio_voxcpm import (
    MAX_CPU_CHUNK_CHARS,
    chunk_voiceover_script,
    generate_voxcpm_voiceover,
    needs_voiceover,
)
from tools.video_editor.captions import escape_ass_text, generate_ass_subtitles, time_remap
from tools.video_editor.config import EditorConfig, redact_secrets
from tools.video_editor.ingest import ingest_local_path, next_clip_id, validate_public_url
from tools.video_editor.preflight import check_skill_parity, sync_video_editor_skills
from tools.video_editor.schemas import (
    BrollOverlay,
    CacheKey,
    EditBlueprint,
    EditCut,
    MediaItem,
    MotionOverlay,
    ProjectManifest,
    TranscriptSegment,
    WordTimestamp,
    render_edit_summary,
)


def test_blueprint_rejects_reference_clip_in_cuts_and_brolls() -> None:
    manifest = ProjectManifest(
        project_slug="ref-guard",
        target_format="format_1_shorts",
        items=[
            MediaItem(clip_id="raw_001", orig_filename="a.mp4", relative_path="01_input/raw/raw_001.mp4", category="raw", duration_sec=12.0),
            MediaItem(clip_id="ref_001", orig_filename="inspo.mp4", relative_path="00_reference/ref_001.mp4", category="reference", duration_sec=8.0),
        ],
    )
    bad_cut = EditBlueprint(
        project_slug="ref-guard",
        target_format="format_1_shorts",
        cuts=[EditCut(clip_id="ref_001", source_start=0.0, source_end=3.0)],
        mentor_council=["hayden-hillier-smith"],
        lead_editor="hayden-hillier-smith",
    )
    with pytest.raises(ValueError, match="COPYRIGHT GUARD"):
        bad_cut.validate_against_manifest(manifest)

    bad_broll = EditBlueprint(
        project_slug="ref-guard",
        target_format="format_1_shorts",
        cuts=[EditCut(clip_id="raw_001", source_start=0.0, source_end=5.0)],
        brolls=[BrollOverlay(clip_id="ref_001", timeline_start=1.0, duration=2.0)],
        mentor_council=["hayden-hillier-smith"],
        lead_editor="hayden-hillier-smith",
    )
    with pytest.raises(ValueError, match="COPYRIGHT GUARD"):
        bad_broll.validate_against_manifest(manifest)


def test_time_remap_handles_cuts_reordering_and_speed() -> None:
    segments = [
        TranscriptSegment(
            id=1,
            clip_id="raw_001",
            start=1.0,
            end=5.0,
            text="skip this hook works fast",
            words=[
                WordTimestamp(word="skip", start=1.0, end=1.4),
                WordTimestamp(word="this", start=1.5, end=1.9),
                WordTimestamp(word="hook", start=3.0, end=3.5),
                WordTimestamp(word="works", start=3.6, end=4.1),
                WordTimestamp(word="fast", start=4.2, end=4.8),
            ],
        )
    ]
    cuts = [
        # Pull hook window first at 1.0x (3.0 -> 5.0 => timeline 0.0 -> 2.0)
        EditCut(clip_id="raw_001", source_start=3.0, source_end=5.0, speed=1.0),
        # Pull intro window second at 2.0x (1.0 -> 2.0 => timeline 2.0 -> 2.5)
        EditCut(clip_id="raw_001", source_start=1.0, source_end=2.0, speed=2.0),
    ]
    remapped = time_remap(segments, cuts)
    assert [w.word for w in remapped] == ["hook", "works", "fast", "skip", "this"]
    assert remapped[0].out_start == pytest.approx(0.0, abs=0.01)
    assert remapped[1].out_start == pytest.approx(0.6, abs=0.01)
    assert remapped[3].out_start == pytest.approx(2.0, abs=0.01)
    assert remapped[4].out_start == pytest.approx(2.25, abs=0.01)


def test_escape_ass_text_and_write_subtitles(tmp_path: Path) -> None:
    escaped = escape_ass_text("Hello {world}\\next\nline")
    assert r"\{" in escaped
    assert r"\}" in escaped
    assert r"\\" in escaped
    assert r"\N" in escaped

    ass_out = tmp_path / "captions.ass"
    remapped = time_remap(
        [
            TranscriptSegment(
                id=1,
                clip_id="raw_001",
                start=0.0,
                end=1.5,
                text="big {win}",
                words=[
                    WordTimestamp(word="big", start=0.1, end=0.5),
                    WordTimestamp(word="{win}", start=0.6, end=1.2),
                ],
            )
        ],
        [EditCut(clip_id="raw_001", source_start=0.0, source_end=2.0)],
    )
    generate_ass_subtitles(remapped, ass_out)
    text = ass_out.read_text(encoding="utf-8")
    assert r"\{WIN\}" in text
    assert "[Events]" in text


def test_validate_public_url_allowlist(monkeypatch: pytest.MonkeyPatch) -> None:
    import socket

    def _fake_getaddrinfo(host: str, *args: object, **kwargs: object):
        ip = "127.0.0.1" if host in {"localhost", "127.0.0.1"} else "142.250.185.14"
        return [(socket.AF_INET, socket.SOCK_STREAM, 6, "", (ip, 0))]

    monkeypatch.setattr(socket, "getaddrinfo", _fake_getaddrinfo)
    ok_url = validate_public_url("https://drive.google.com/drive/folders/abc123")
    assert ok_url.startswith("https://")
    assert validate_public_url("https://www.pexels.com/video/sample-123/")

    for bad in [
        "http://drive.google.com/file/d/123",
        "https://127.0.0.1/secret.mp4",
        "https://localhost/file.mp4",
        "https://evil.example.com/payload.mp4",
        "-rf /tmp",
        "",
    ]:
        with pytest.raises(ValueError):
            validate_public_url(bad)

    def _failing_getaddrinfo(host: str, *args: object, **kwargs: object):
        raise socket.gaierror("offline test")

    monkeypatch.setattr(socket, "getaddrinfo", _failing_getaddrinfo)
    with pytest.raises(ValueError, match="DNS resolution failed"):
        validate_public_url("https://drive.google.com/drive/folders/abc123")


def test_ingest_local_path_sanitizes_ids_and_preserves_display_label(tmp_path: Path) -> None:
    src = tmp_path / "src_raw"
    src.mkdir()
    tricky = src / "My Shot (Final) - 100% #1's! [Take].mp4"
    tricky.write_bytes(b"fake-mp4-bytes")

    proj = tmp_path / "project"
    manifest = ProjectManifest(project_slug="proj", target_format="format_1_shorts")
    added = ingest_local_path(src, proj, "raw", manifest)
    assert len(added) == 1
    item = added[0]
    assert item.clip_id == "raw_001"
    assert item.relative_path == "01_input/raw/raw_001.mp4"
    assert (proj / item.relative_path).exists()
    assert item.orig_filename == tricky.name
    assert tricky.name in item.display_label()
    assert next_clip_id(manifest.items, "raw") == "raw_002"


def test_cache_key_changes_when_brief_or_media_changes() -> None:
    items = [MediaItem(clip_id="raw_001", orig_filename="a.mp4", relative_path="01_input/raw/raw_001.mp4", category="raw", sha256="abc")]
    k1 = CacheKey.compute("Make it snappy", "format_1_shorts", items)
    k2 = CacheKey.compute("Make it slower", "format_1_shorts", items)
    items_mod = [MediaItem(clip_id="raw_001", orig_filename="a.mp4", relative_path="01_input/raw/raw_001.mp4", category="raw", sha256="def")]
    k3 = CacheKey.compute("Make it snappy", "format_1_shorts", items_mod)
    assert k1 != k2
    assert k1 != k3


def test_voxcpm_confirmation_gate_and_chunking(tmp_path: Path) -> None:
    m_silent = ProjectManifest(
        project_slug="silent",
        target_format="format_1_shorts",
        items=[MediaItem(clip_id="raw_001", orig_filename="broll.mp4", relative_path="01_input/raw/raw_001.mp4", category="raw", has_speech=False)],
    )
    assert needs_voiceover(m_silent) is True

    m_spoken = ProjectManifest(
        project_slug="spoken",
        target_format="format_1_shorts",
        items=[MediaItem(clip_id="raw_001", orig_filename="talk.mp4", relative_path="01_input/raw/raw_001.mp4", category="raw", has_speech=True)],
    )
    assert needs_voiceover(m_spoken) is False

    long_script = ". ".join(["This hook delivers fast clear value for creators"] * 30) + "."
    chunks = chunk_voiceover_script(long_script, max_chars=MAX_CPU_CHUNK_CHARS)
    assert len(chunks) >= 2
    assert all(len(c) <= MAX_CPU_CHUNK_CHARS for c in chunks)

    cfg = EditorConfig(
        repo_root=tmp_path,
        storage_root=tmp_path,
        projects_root=tmp_path / "projects",
        tools_cache_bin=tmp_path / "bin",
        hf_home=tmp_path / "hf",
        temp_root=tmp_path / "tmp",
        remotion_cache=tmp_path / "remotion",
        pexels_api_key="",
        pixabay_api_key="",
        whisper_model_cpu="base",
        whisper_compute_cpu="int8",
        whisper_cpu_threads=4,
    )
    with pytest.raises(PermissionError, match="VO_CONFIRM_REQUIRED"):
        generate_voxcpm_voiceover("Hello world.", tmp_path, m_silent, cfg, confirmed=False)


def test_render_edit_summary_and_secret_redaction() -> None:
    manifest = ProjectManifest(
        project_slug="demo",
        target_format="format_2_youtube",
        items=[
            MediaItem(clip_id="raw_001", orig_filename="A-Cam Interview.mov", relative_path="01_input/raw/raw_001.mov", category="raw", duration_sec=20.0),
            MediaItem(clip_id="broll_001", orig_filename="Office Walk.mp4", relative_path="01_input/broll_drive/broll_001.mp4", category="broll_drive", duration_sec=10.0),
        ],
    )
    bp = EditBlueprint(
        project_slug="demo",
        target_format="format_2_youtube",
        width=1920,
        height=1080,
        cuts=[EditCut(clip_id="raw_001", source_start=1.0, source_end=9.0)],
        brolls=[BrollOverlay(clip_id="broll_001", timeline_start=2.0, duration=3.0)],
        motion_cards=[MotionOverlay(template="stat_card", timeline_start=1.0, duration=2.0, headline="3X RETENTION", subtext="Hook test")],
        mentor_council=["martin-noronha", "hayden-hillier-smith"],
        lead_editor="martin-noronha",
    )
    summary = render_edit_summary(bp, manifest)
    assert "A-Cam Interview.mov" in summary
    assert "Office Walk.mp4" in summary
    assert "3X RETENTION" in summary

    cfg = EditorConfig(
        repo_root=Path("."),
        storage_root=Path("."),
        projects_root=Path("./projects"),
        tools_cache_bin=Path("./bin"),
        hf_home=Path("./hf"),
        temp_root=Path("./tmp"),
        remotion_cache=Path("./remotion"),
        pexels_api_key="super_secret_pexels",
        pixabay_api_key="super_secret_pix",
        whisper_model_cpu="base",
        whisper_compute_cpu="int8",
        whisper_cpu_threads=4,
    )
    scrubbed = redact_secrets("Error using key super_secret_pexels and super_secret_pix", cfg)
    assert "super_secret_pexels" not in scrubbed
    assert "super_secret_pix" not in scrubbed
    assert "***REDACTED***" in scrubbed


def test_skill_parity_sync_helper(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    fake_home = tmp_path / "home"
    fake_home.mkdir()
    monkeypatch.setattr(Path, "home", lambda: fake_home)
    monkeypatch.delenv("VIDEO_EDITOR_SKILLS_DIR", raising=False)

    repo = tmp_path / "repo"
    canonical = repo / "skills" / "video-editor" / "SKILL.md"
    canonical.parent.mkdir(parents=True)
    canonical.write_text("# canonical skill", encoding="utf-8")

    ok_before, msg_before = check_skill_parity(repo)
    assert ok_before is False
    assert "SKILL_MISSING" in msg_before

    assert sync_video_editor_skills(repo) is True
    ok_after, _ = check_skill_parity(repo)
    assert ok_after is True


def test_motion_analyzer_detects_cuts_and_rejects_slate(tmp_path: Path) -> None:
    import cv2
    import numpy as np

    from tools.video_editor.motion_analyzer import analyze_video_motion, audit_broll_video
    from tools.video_editor.preflight import load_config

    clip = tmp_path / "broll_mixed.mp4"
    w, h, fps = 240, 426, 15
    writer = cv2.VideoWriter(str(clip), cv2.VideoWriter_fourcc(*"mp4v"), fps, (w, h))

    # 0.0 - 2.0s: dark text slate (simulated credit card)
    slate = np.full((h, w, 3), 12, dtype=np.uint8)
    cv2.putText(slate, "NASA CREDIT", (24, 210), cv2.FONT_HERSHEY_SIMPLEX, 0.9, (240, 240, 240), 2)
    for _ in range(30):
        writer.write(slate)

    # 2.0 - 4.0s: clean dynamic panning square
    for idx in range(30):
        frame = np.full((h, w, 3), 90, dtype=np.uint8)
        cx = 20 + idx * 6
        cv2.rectangle(frame, (cx, 120), (cx + 60, 240), (240, 180, 60), -1)
        writer.write(frame)

    # 4.0 - 6.0s: completely frozen final frame
    frozen = np.full((h, w, 3), 110, dtype=np.uint8)
    cv2.circle(frozen, (120, 210), 40, (255, 255, 255), -1)
    for _ in range(30):
        writer.write(frozen)
    writer.release()

    proj = tmp_path / "proj"
    rel = "01_input/broll_stock/stock_001.mp4"
    dest = proj / rel
    dest.parent.mkdir(parents=True)
    dest.write_bytes(clip.read_bytes())

    telemetry = analyze_video_motion(dest, sample_fps=10.0, max_sec=10.0)
    assert telemetry["motion_score"] > 0.0
    assert len(telemetry["shots"]) >= 1
    assert telemetry["ai_edit_guidance"]

    item = MediaItem(
        clip_id="stock_001",
        orig_filename="broll_mixed.mp4",
        relative_path=rel,
        category="broll_stock",
        duration_sec=6.0,
    )
    audit = audit_broll_video(item, proj, load_config(), build_proxy=False)
    assert item.clean_windows
    best_s, best_e = item.clean_windows[0]
    # Clean window should overlap the 2.0-4.0s moving section, avoiding the dark slate
    assert best_s >= 1.5
    assert best_e <= 4.6
    assert audit["clean_windows"] == item.clean_windows


def test_track_burned_captions_and_gif_quote_ingest(tmp_path: Path) -> None:
    import cv2
    import numpy as np
    from PIL import Image

    from tools.video_editor.motion_analyzer import track_face_and_captions
    from tools.video_editor.preflight import load_config
    from tools.video_editor.stock_finder import render_quote_screenshot

    proj = tmp_path / "proj"
    raw_rel = "01_input/raw/raw_001.mp4"
    raw_path = proj / raw_rel
    raw_path.parent.mkdir(parents=True)

    w, h, fps = 320, 568, 12
    writer = cv2.VideoWriter(str(raw_path), cv2.VideoWriter_fourcc(*"mp4v"), fps, (w, h))
    for i in range(36):
        frame = np.full((h, w, 3), 55, dtype=np.uint8)
        # Simulated high-contrast burned caption strokes in lower-third (Y: 64%-76%)
        cv2.putText(frame, f"CAPTION WORD {i}", (32, int(h * 0.72)), cv2.FONT_HERSHEY_SIMPLEX, 0.85, (255, 255, 255), 3)
        writer.write(frame)
    writer.release()

    raw_item = MediaItem(clip_id="raw_001", orig_filename="talk.mp4", relative_path=raw_rel, category="raw", duration_sec=3.0)
    cx, cy, burned = track_face_and_captions(raw_item, proj)
    assert 0.2 <= cx <= 0.8
    assert 0.2 <= cy <= 0.75
    assert burned is True

    # Test animated GIF ingestion preserves media_kind='gif'
    gif_src = tmp_path / "meme_reaction.gif"
    frames = [Image.new("RGB", (200, 200), (c, 40, 200)) for c in (40, 120, 200, 240)]
    frames[0].save(str(gif_src), save_all=True, append_images=frames[1:], duration=80, loop=0)

    manifest = ProjectManifest(project_slug="meme-test", target_format="format_1_shorts", items=[raw_item])
    added = ingest_local_path(gif_src, proj, "broll_drive", manifest)
    assert len(added) == 1
    assert added[0].media_kind == "gif"

    # Test offline quote/article card cutout PNG generation
    cfg = load_config()
    q_item = render_quote_screenshot(
        "TRIBE v2 Study",
        "Video + audio + text multimodality predicts human engagement.",
        "@meta_fair",
        proj,
        manifest,
        cfg,
    )
    assert q_item.media_kind == "image"
    assert q_item.license_tier == "user_owned"
    assert (proj / q_item.relative_path).exists()


def test_audio_beat_detection_and_snap(tmp_path: Path) -> None:
    import math
    import struct
    import wave

    from tools.video_editor.audio_analysis import detect_audio_beats_and_onsets, snap_to_nearest_beat
    from tools.video_editor.preflight import load_config

    cfg = load_config()
    if not cfg.ffmpeg_bin:
        pytest.skip("FFmpeg required for beat PCM decoding")

    wav_path = tmp_path / "pulse_120bpm.wav"
    sr = 16000
    n_total = sr * 4
    samples = [0.0] * n_total
    for beat_t in (0.0, 0.5, 1.0, 1.5, 2.0, 2.5, 3.0, 3.5):
        start_i = int(beat_t * sr)
        for j in range(int(0.08 * sr)):
            if start_i + j < n_total:
                env = math.exp(-j / (0.015 * sr))
                samples[start_i + j] = math.sin(2 * math.pi * 220.0 * (j / sr)) * env * 0.85

    with wave.open(str(wav_path), "wb") as wf:
        wf.setnchannels(1)
        wf.setsampwidth(2)
        wf.setframerate(sr)
        raw = bytearray()
        for s in samples:
            raw.extend(struct.pack("<h", int(max(-0.98, min(0.98, s)) * 32767)))
        wf.writeframes(bytes(raw))

    res = detect_audio_beats_and_onsets(wav_path, cfg, max_sec=6.0)
    assert len(res["onset_times_sec"]) >= 4
    assert 95.0 <= res["estimated_bpm"] <= 145.0
    assert snap_to_nearest_beat(1.06, [0.5, 1.0, 1.5], max_shift=0.14) == 1.0
    assert snap_to_nearest_beat(1.26, [0.5, 1.0, 1.5], max_shift=0.14) == 1.26


def test_brand_intel_quarantine_and_profile_extraction(tmp_path: Path) -> None:
    import json
    import cv2
    import numpy as np

    from tools.video_editor.brand_intel import run_brand_and_competitor_audit
    from tools.video_editor.preflight import load_config
    from tools.video_editor.schemas import EditBlueprint, EditCut

    brand_dir = tmp_path / "client_ig"
    comp_dir = tmp_path / "competitor_ig"
    brand_dir.mkdir()
    comp_dir.mkdir()

    # Client IG Reel: warm cream palette with cyan accent bar
    b_vid = brand_dir / "client_reel_1.mp4"
    w, h, fps = 240, 426, 15
    bw = cv2.VideoWriter(str(b_vid), cv2.VideoWriter_fourcc(*"mp4v"), fps, (w, h))
    for i in range(45):
        frame = np.full((h, w, 3), (226, 236, 244), dtype=np.uint8)
        cv2.rectangle(frame, (30, 80 + i * 2), (190, 140 + i * 2), (240, 200, 10), -1)
        bw.write(frame)
    bw.release()

    # Competitor Reel: darker faster-cut teal palette with scene jump every ~0.8s
    c_vid = comp_dir / "comp_reel_1.mp4"
    cw = cv2.VideoWriter(str(c_vid), cv2.VideoWriter_fourcc(*"mp4v"), fps, (w, h))
    for i in range(45):
        base = (45, 30, 20) if (i // 12) % 2 == 0 else (180, 90, 220)
        frame = np.full((h, w, 3), base, dtype=np.uint8)
        cv2.circle(frame, (60 + (i * 5) % 120, 200), 34, (0, 255, 255), -1)
        cw.write(frame)
    cw.release()

    export_json = tmp_path / "posts_1.json"
    export_json.write_text(
        json.dumps(
            {
                "ig_reels_media": [
                    {
                        "title": "Why 1 bug teaches more than 10 tutorials #buildinpublic #coding Follow for daily builds",
                        "creation_timestamp": 1700000000,
                        "like_count": 420,
                    }
                ]
            }
        ),
        encoding="utf-8",
    )

    proj = tmp_path / "brand_proj"
    manifest = ProjectManifest(project_slug="brand-proj", target_format="format_1_shorts")
    cfg = load_config()

    audit_res = run_brand_and_competitor_audit(
        proj,
        manifest,
        cfg,
        client_handle="@founder_dev",
        brand_sources=[str(brand_dir)],
        brand_export_paths=[export_json],
        competitor_sources=[str(comp_dir)],
        transcribe=False,
    )

    brand_items = [it for it in manifest.items if it.category == "brand"]
    comp_items = [it for it in manifest.items if it.category == "competitor"]
    assert len(brand_items) == 1
    assert len(comp_items) == 1
    assert brand_items[0].relative_path.startswith("00_reference/brand/")
    assert comp_items[0].relative_path.startswith("00_reference/competitor/")

    # Quarantine guard rejects client/competitor historical clips in rendered blueprints
    bad_bp = EditBlueprint(
        project_slug="brand-proj",
        target_format="format_1_shorts",
        cuts=[EditCut(clip_id=brand_items[0].clip_id, source_start=0.0, source_end=1.5)],
        mentor_council=["hayden-hillier-smith"],
        lead_editor="hayden-hillier-smith",
    )
    with pytest.raises(ValueError, match="COPYRIGHT GUARD"):
        bad_bp.validate_against_manifest(manifest)

    profile = audit_res["brand_voice_profile"]
    comp_report = audit_res["competitor_gap_report"]
    assert (proj / "02_index" / "brand_voice_profile.json").exists()
    assert (proj / "02_index" / "competitor_gap_report.json").exists()
    assert (proj / "02_index" / "brand_audit_summary.md").exists()
    assert "#buildinpublic" in profile["copy_and_speech"]["top_hashtags"]
    assert "follow" in profile["copy_and_speech"]["cta_signals"]
    assert profile["recommended_blueprint_defaults"]["accent_color"].startswith("#")
    assert comp_report["competitor_benchmarks"]["avg_cut_interval_sec"] > 0.0
    assert comp_report["differentiation_rules"]


def test_schemas_v2_scenes_and_keyframes() -> None:
    bp = EditBlueprint(
        project_slug="v2-schema",
        target_format="format_1_shorts",
        cuts=[
            EditCut(
                clip_id="raw_001",
                source_start=0.0,
                source_end=3.0,
                crop_mode="face_focus",
                cam_grade="clean_creator",
                transition_in="light_leak",
            )
        ],
        motion_cards=[
            MotionOverlay(
                template="borderless_glow",
                timeline_start=0.0,
                duration=2.0,
                headline="FAST BUILD",
                y_anchor="chest_glow",
                word_timings=[WordTimestamp(word="FAST", start=0.1, end=0.5)],
            ),
            MotionOverlay(template="sunburst_collage", timeline_start=1.5, duration=1.5, headline="NEW BUG", y_anchor="fullscreen"),
            MotionOverlay(template="growth_bars_scene", timeline_start=2.0, duration=1.0, headline="GROWTH", y_anchor="fullscreen"),
        ],
        music_keyframes=[{"timeline_at": 0.0, "volume_db": -16.0}, {"timeline_at": 2.0, "volume_db": -34.0}],
        cover_burned_captions=True,
        mentor_council=["hayden-hillier-smith", "ben-marriott"],
        lead_editor="hayden-hillier-smith",
    )
    assert bp.cover_burned_captions is True
    assert len(bp.music_keyframes) == 2
    assert bp.cuts[0].cam_grade == "clean_creator"


def test_v2_schemas_and_image_uri_resolver(tmp_path: Path) -> None:
    from PIL import Image
    from tools.video_editor.render_ffmpeg import _resolve_image_data_uris
    from tools.video_editor.schemas import MusicKeyframe

    img_p = tmp_path / "01_input" / "demo.png"
    img_p.parent.mkdir(parents=True)
    Image.new("RGB", (64, 64), (10, 200, 250)).save(str(img_p))
    uris = _resolve_image_data_uris(["01_input/demo.png", "missing.png"], tmp_path)
    assert len(uris) == 1
    assert uris[0].startswith("data:image/png;base64,")

    bp = EditBlueprint(
        project_slug="v2-check",
        target_format="format_1_shorts",
        cuts=[EditCut(clip_id="raw_001", source_start=0.0, source_end=2.0, cam_grade="clean_creator")],
        motion_cards=[
            MotionOverlay(
                template="borderless_glow",
                timeline_start=0.0,
                duration=1.8,
                headline="REAL GROWTH DAILY",
                y_anchor="chest_glow",
                word_timings=[WordTimestamp(word="REAL", start=0.0, end=0.4)],
            ),
            MotionOverlay(
                template="sunburst_collage",
                timeline_start=2.0,
                duration=2.0,
                headline="BUGS HAPPEN",
                y_anchor="fullscreen",
            ),
        ],
        music_keyframes=[MusicKeyframe(timeline_at=0.0, volume_db=-18.0), MusicKeyframe(timeline_at=1.2, volume_db=-34.0)],
        cover_burned_captions=True,
        mentor_council=["hayden-hillier-smith"],
        lead_editor="hayden-hillier-smith",
    )
    assert len(bp.music_keyframes) == 2
    assert bp.cover_burned_captions is True


def test_global_library_resolvers_and_search(tmp_path: Path) -> None:
    from tools.video_editor.global_library import (
        resolve_ambient_path,
        resolve_music_path,
        resolve_overlay_path,
        resolve_sfx_path,
        search_global_library,
    )

    storage = tmp_path / "storage"
    proj = storage / "projects" / "demo"
    (proj / "01_input" / "audio").mkdir(parents=True)
    lib = storage / "global_library"
    (lib / "sfx" / "transitions").mkdir(parents=True)
    (lib / "sfx" / "ambient").mkdir(parents=True)
    (lib / "overlays").mkdir(parents=True)
    (lib / "music" / "Background Music" / "Educational").mkdir(parents=True)

    swish = lib / "sfx" / "transitions" / "Swish.wav"
    office = lib / "sfx" / "ambient" / "Office.wav"
    flicker = lib / "overlays" / "Vintage Flicker.mov"
    track = lib / "music" / "Background Music" / "Educational" / "drops of honey.mp3"
    for p in (swish, office, flicker, track):
        p.write_bytes(b"RIFFdemo")

    cfg = EditorConfig(
        repo_root=tmp_path,
        storage_root=storage,
        projects_root=storage / "projects",
        tools_cache_bin=storage / "tools_cache" / "bin",
        hf_home=storage / "hf_cache",
        temp_root=storage / "temp",
        remotion_cache=storage / "remotion_cache",
        pexels_api_key="",
        pixabay_api_key="",
        whisper_model_cpu="base",
        whisper_compute_cpu="int8",
        whisper_cpu_threads=2,
    )
    assert resolve_sfx_path("swish", proj, cfg) == swish
    assert resolve_sfx_path("Swish.wav", proj, cfg) == swish
    assert resolve_ambient_path("Office.wav", proj, cfg) == office
    assert resolve_overlay_path("Vintage Flicker.mov", proj, cfg) == flicker
    assert resolve_music_path("drops of honey", proj, cfg) == track
    hits = search_global_library("swish", cfg)
    assert len(hits["local"]) == 1


def test_anchor_phrase_resolution_and_pre_spoken_warning() -> None:
    from tools.video_editor.captions import check_blueprint_sync_warnings, resolve_blueprint_anchors
    from tools.video_editor.schemas import SfxTrigger

    manifest = ProjectManifest(
        project_slug="anchor-test",
        target_format="format_1_shorts",
        items=[
            MediaItem(clip_id="raw_001", orig_filename="a.mp4", relative_path="01_input/raw/raw_001.mp4", category="raw", duration_sec=30.0),
            MediaItem(clip_id="broll_001", orig_filename="sfp.png", relative_path="01_input/broll_drive/broll_001.png", category="broll_drive", media_kind="image"),
        ],
    )
    segments = [
        TranscriptSegment(
            id=1,
            clip_id="raw_001",
            start=0.0,
            end=26.0,
            text="I am working on square foot properties right now.",
            words=[
                WordTimestamp(word="I", start=0.2, end=0.4),
                WordTimestamp(word="am", start=0.4, end=0.6),
                WordTimestamp(word="working", start=20.0, end=20.5),
                WordTimestamp(word="on", start=20.5, end=20.8),
                WordTimestamp(word="square", start=24.3, end=24.8),
                WordTimestamp(word="foot", start=24.8, end=25.2),
                WordTimestamp(word="properties", start=25.2, end=25.9),
            ],
        )
    ]
    bp = EditBlueprint(
        project_slug="anchor-test",
        target_format="format_1_shorts",
        cuts=[
            EditCut(clip_id="raw_001", source_start=0.0, source_end=1.0),
            EditCut(clip_id="raw_001", source_start=19.8, source_end=26.5),
        ],
        brolls=[
            BrollOverlay(
                clip_id="broll_001",
                timeline_start=0.0,
                duration=2.0,
                anchor_phrase="square foot",
                anchor_offset_sec=0.0,
            )
        ],
        motion_cards=[
            MotionOverlay(
                template="hook_collage_opener",
                timeline_start=0.0,
                duration=2.5,
                headline="SQUARE PROPERTIES",
            ),
            MotionOverlay(
                template="carousel_cards",
                timeline_start=1.0,
                duration=2.5,
                headline="Square Foot Build Log",
                subtext="Square Foot Properties",
                y_anchor="fullscreen",
            ),
        ],
        sfx=[SfxTrigger(sfx_name="Swish.wav", timeline_at=0.0, anchor_phrase="square foot", anchor_offset_sec=-0.1)],
        ambient_track="Office.wav",
        texture_overlay="Vintage Flicker.mov",
        mentor_council=["hayden-hillier-smith"],
        lead_editor="hayden-hillier-smith",
    )
    resolved_bp, remapped, notes = resolve_blueprint_anchors(bp, segments)
    # 1.0s from cut 1 + (24.3 - 19.8) = 5.5s on timeline!
    assert resolved_bp.brolls[0].timeline_start == pytest.approx(5.5, abs=0.02)
    assert resolved_bp.sfx[0].timeline_at == pytest.approx(5.4, abs=0.02)
    warnings = check_blueprint_sync_warnings(resolved_bp, remapped, manifest)
    assert any("PRE_SPOKEN_VISUAL" in w for w in warnings)
    assert any("Anchored broll" in n for n in notes)


def test_planner_scaffolds_draft_and_timeline_words(tmp_path: Path) -> None:
    from tools.video_editor.planner import scaffold_draft_blueprint

    proj = tmp_path / "projects" / "demo"
    proj.mkdir(parents=True)
    cfg = EditorConfig(
        repo_root=tmp_path,
        storage_root=tmp_path,
        projects_root=tmp_path / "projects",
        tools_cache_bin=tmp_path / "bin",
        hf_home=tmp_path / "hf",
        temp_root=tmp_path / "temp",
        remotion_cache=tmp_path / "remotion",
        pexels_api_key="",
        pixabay_api_key="",
        whisper_model_cpu="base",
        whisper_compute_cpu="int8",
        whisper_cpu_threads=2,
    )
    manifest = ProjectManifest(
        project_slug="demo",
        target_format="format_1_shorts",
        items=[
            MediaItem(clip_id="raw_001", orig_filename="raw.mp4", relative_path="01_input/raw/raw_001.mp4", category="raw", duration_sec=10.0, has_burned_captions=True)
        ],
    )
    segments = [
        TranscriptSegment(
            id=1,
            clip_id="raw_001",
            start=0.2,
            end=3.0,
            text="First part here.",
            words=[WordTimestamp(word="First", start=0.2, end=0.8), WordTimestamp(word="part", start=0.9, end=1.5)],
        ),
        TranscriptSegment(
            id=2,
            clip_id="raw_001",
            start=4.8,
            end=9.2,
            text="Second part after gap.",
            words=[WordTimestamp(word="Second", start=4.8, end=5.3), WordTimestamp(word="part", start=5.4, end=6.0)],
        ),
    ]
    bp, draft_path, words_path = scaffold_draft_blueprint(proj, manifest, segments, cfg)
    assert draft_path.exists()
    assert words_path.exists()
    assert len(bp.cuts) == 2
    assert bp.captions_on_broll_only is True
    assert "First@" in words_path.read_text(encoding="utf-8")


def test_planner_surgical_word_trimming_cold_open_and_organic_sfx(tmp_path: Path) -> None:
    from tools.video_editor.generate_assets import _synth_pop, _synth_riser, _synth_whoosh
    from tools.video_editor.planner import scaffold_draft_blueprint

    # Organic SFX checks (non-empty bounded air/thump waveforms)
    for fn in (_synth_whoosh, _synth_riser, _synth_pop):
        samples = fn()
        assert len(samples) > 1000
        assert max(abs(x) for x in samples) <= 0.95

    proj = tmp_path / "projects" / "surgical"
    proj.mkdir(parents=True)
    cfg = EditorConfig(
        repo_root=tmp_path,
        storage_root=tmp_path,
        projects_root=tmp_path / "projects",
        tools_cache_bin=tmp_path / "bin",
        hf_home=tmp_path / "hf",
        temp_root=tmp_path / "temp",
        remotion_cache=tmp_path / "remotion",
        pexels_api_key="",
        pixabay_api_key="",
        whisper_model_cpu="base",
        whisper_compute_cpu="int8",
        whisper_cpu_threads=2,
    )
    manifest = ProjectManifest(
        project_slug="surgical",
        target_format="format_1_shorts",
        items=[
            MediaItem(clip_id="raw_001", orig_filename="raw.mp4", relative_path="01_input/raw/raw_001.mp4", category="raw", duration_sec=20.0)
        ],
    )
    segments = [
        TranscriptSegment(
            id=1,
            clip_id="raw_001",
            start=0.0,
            end=15.0,
            text="So, I was working on a few projects, I am working on square foot properties. Do you know the secret?",
            words=[
                WordTimestamp(word="So,", start=0.0, end=0.5),
                WordTimestamp(word="I", start=0.55, end=0.7),
                WordTimestamp(word="was", start=0.72, end=0.9),
                WordTimestamp(word="working", start=0.95, end=1.3),
                WordTimestamp(word="on", start=1.32, end=1.5),
                WordTimestamp(word="few", start=1.55, end=1.75),
                WordTimestamp(word="projects,", start=1.78, end=2.2),
                # Mid-sentence gap > 0.35s before crisp real clause
                WordTimestamp(word="I", start=3.1, end=3.25),
                WordTimestamp(word="am", start=3.26, end=3.45),
                WordTimestamp(word="working", start=3.48, end=3.85),
                WordTimestamp(word="on", start=3.86, end=4.05),
                WordTimestamp(word="square", start=4.1, end=4.55),
                WordTimestamp(word="foot", start=4.56, end=4.9),
                WordTimestamp(word="properties.", start=4.92, end=5.4),
                WordTimestamp(word="Do", start=6.5, end=6.75),
                WordTimestamp(word="you", start=6.76, end=6.95),
                WordTimestamp(word="know", start=6.96, end=7.25),
                WordTimestamp(word="the", start=7.26, end=7.45),
                WordTimestamp(word="secret?", start=7.46, end=8.1),
            ],
        )
    ]
    bp, _, _ = scaffold_draft_blueprint(proj, manifest, segments, cfg, min_pause_trim_sec=0.35, cold_open_hook=True)
    # Redundant "working on few projects," dropped cleanly; curiosity question promoted to cut 0!
    assert len(bp.cuts) == 2
    assert bp.cuts[0].source_start > 6.0
    assert bp.cuts[1].source_start == pytest.approx(3.06, abs=0.06)
    assert len(bp.mentor_council) == 8


def test_v4_visual_qa_overlay_safety_and_compact_toasts(tmp_path: Path) -> None:
    import cv2
    import numpy as np
    from PIL import Image
    from tools.video_editor.global_library import audit_overlay_safety
    from tools.video_editor.schemas import TransitionOverlay
    from tools.video_editor.stock_finder import render_quote_screenshot
    from tools.video_editor.visual_qa import audit_rendered_video_frames

    # 1. Overlay safety classifies bright short film strips as transition_burst (not loop_grain)
    bright_mov = tmp_path / "bright_splice.mp4"
    w, h = 160, 90
    wr = cv2.VideoWriter(str(bright_mov), cv2.VideoWriter_fourcc(*"mp4v"), 25.0, (w, h))
    magenta = np.full((h, w, 3), (180, 90, 235), dtype=np.uint8)
    for _ in range(30):
        wr.write(magenta)
    wr.release()
    ov_res = audit_overlay_safety(bright_mov)
    assert ov_res["is_loop_safe"] is False
    assert ov_res["role"] == "transition_burst"

    # 2. Visual QA detects pink/color wash against neutral raw baseline
    raw_vid = tmp_path / "raw_cam.mp4"
    washed_vid = tmp_path / "washed_cam.mp4"
    wr_raw = cv2.VideoWriter(str(raw_vid), cv2.VideoWriter_fourcc(*"mp4v"), 15.0, (180, 320))
    wr_wash = cv2.VideoWriter(str(washed_vid), cv2.VideoWriter_fourcc(*"mp4v"), 15.0, (180, 320))
    rng = np.random.default_rng(7)
    base_frame = rng.integers(75, 130, size=(320, 180, 3), dtype=np.uint8)
    pink_frame = base_frame.copy()
    pink_frame[..., 2] = np.clip(pink_frame[..., 2].astype(int) + 95, 0, 255).astype(np.uint8)
    pink_frame[..., 0] = np.clip(pink_frame[..., 0].astype(int) + 75, 0, 255).astype(np.uint8)
    pink_frame[..., 1] = np.clip(pink_frame[..., 1].astype(int) - 35, 0, 255).astype(np.uint8)
    for _ in range(20):
        wr_raw.write(base_frame)
        wr_wash.write(pink_frame)
    wr_raw.release()
    wr_wash.release()
    vqa = audit_rendered_video_frames(washed_vid, raw_ref_path=raw_vid, sample_fps=5.0)
    assert vqa["visual_qa_passed"] is False
    assert any("PINK_OR_COLOR_WASH_DETECTED" in x for x in vqa["visual_warnings"])

    # 3. Compact glassmorphic render_quote_screenshot produces auto-fit rounded RGBA pill (no 980x520 bloat)
    cfg = EditorConfig(
        repo_root=tmp_path,
        storage_root=tmp_path,
        projects_root=tmp_path / "projects",
        tools_cache_bin=tmp_path / "bin",
        hf_home=tmp_path / "hf",
        temp_root=tmp_path / "temp",
        remotion_cache=tmp_path / "remotion",
        pexels_api_key="",
        pixabay_api_key="",
        whisper_model_cpu="base",
        whisper_compute_cpu="int8",
        whisper_cpu_threads=2,
    )
    proj = tmp_path / "projects" / "v4-qa"
    proj.mkdir(parents=True)
    manifest = ProjectManifest(project_slug="v4-qa", target_format="format_1_shorts", items=[])
    item = render_quote_screenshot("Short Hook", "Tight concise toast body.", "@code.hub.india", proj, manifest, cfg)
    im = Image.open(proj / item.relative_path)
    assert im.mode == "RGBA"
    assert im.size[0] == 740
    assert im.size[1] < 260
    im.close()

    # 4. New V4 Remotion scenes & TransitionOverlay schema validation
    bp = EditBlueprint(
        project_slug="v4-qa",
        target_format="format_1_shorts",
        cuts=[EditCut(clip_id="raw_001", source_start=0.0, source_end=3.0)],
        brolls=[BrollOverlay(clip_id="broll_001", timeline_start=0.5, duration=1.5, placement="pip_top_right")],
        motion_cards=[
            MotionOverlay(template="glass_toast", timeline_start=0.0, duration=1.5, headline="TOAST", y_anchor="top"),
            MotionOverlay(template="terminal_toast", timeline_start=0.5, duration=1.5, headline="git status"),
            MotionOverlay(template="kinetic_callout_svg", timeline_start=1.0, duration=1.5, headline="WATCH THIS"),
            MotionOverlay(template="code_diff_scene", timeline_start=1.5, duration=1.5, headline="RUNTIME FIX", y_anchor="fullscreen"),
        ],
        transition_overlays=[TransitionOverlay(overlay_ref="Retro Melt.mov", timeline_at=1.2, duration=0.5)],
        mentor_council=[
            "hayden-hillier-smith", "jenny-hoyos", "ben-marriott", "rachel-karten",
            "peter-mckinnon", "gary-simon", "saptarshi-prakash", "harry-dry",
        ],
        lead_editor="hayden-hillier-smith",
    )
    assert len(bp.mentor_council) == 8
    assert bp.transition_overlays[0].duration == pytest.approx(0.5)


def test_creative_gates_beat_sheet_srt_and_watermark_zones(tmp_path: Path) -> None:
    import json

    from tools.video_editor.planner import (
        audit_beat_sheet_coverage,
        benchmark_references,
        review_blueprint_pacing,
        scaffold_beat_sheet,
    )
    from tools.video_editor.transcribe import import_srt_to_transcript
    from tools.video_editor.visual_qa import extract_spot_frames

    proj = tmp_path / "proj"
    proj.mkdir(parents=True)
    manifest = ProjectManifest(
        project_slug="gate-test",
        target_format="format_2_youtube",
        items=[
            MediaItem(clip_id="ref_001", orig_filename="ref.mp4", relative_path="00_reference/ref_001.mp4", category="reference", duration_sec=20.0),
        ],
    )
    (proj / "02_index").mkdir(parents=True)
    (proj / "02_index" / "motion_profile.json").write_text(json.dumps({"ref_001": {"avg_cut_interval_sec": 4.2}}), encoding="utf-8")
    targets = benchmark_references(proj, manifest)
    assert targets["avg_shot_len_sec"] == 4.2
    assert targets["max_visual_hold_sec"] == pytest.approx(6.72)

    srt_file = tmp_path / "marathi.srt"
    srt_file.write_text("1\n00:00:01,000 --> 00:00:04,500\n1971 madhe population 55 crore hoti\n", encoding="utf-8")
    segs = import_srt_to_transcript(srt_file, proj)
    assert len(segs) == 1
    assert segs[0].start == pytest.approx(1.0)
    assert (proj / "02_index" / "transcript.json").exists()

    bs_path = scaffold_beat_sheet(proj, manifest, segs, targets)
    assert bs_path.exists()
    assert "Reference Pacing Targets" in bs_path.read_text(encoding="utf-8")

    bad_bp = EditBlueprint(
        project_slug="gate-test",
        target_format="format_2_youtube",
        width=1920,
        height=1080,
        watermark_zones=["top_right"],
        cuts=[
            EditCut(clip_id="raw_001", source_start=0.0, source_end=15.0, transition_in="cut"),
            EditCut(clip_id="raw_001", source_start=15.0, source_end=30.0, transition_in="whip"),
            EditCut(clip_id="raw_001", source_start=30.0, source_end=45.0, transition_in="crossfade"),
        ],
        motion_cards=[
            MotionOverlay(template="stat_card", timeline_start=1.0, duration=3.0, headline="55 CR"),
            MotionOverlay(template="title_card", timeline_start=2.5, duration=3.0, headline="OVERLAP"),
        ],
        mentor_council=["hayden-hillier-smith"],
        lead_editor="hayden-hillier-smith",
    )
    rev = review_blueprint_pacing(bad_bp, targets)
    assert rev["passed"] is False
    assert any("OVERLAPPING_CARDS" in w for w in rev["warnings"])
    assert any("LONG_VISUAL_HOLD" in w for w in rev["warnings"])
    assert any("EXCESS_TRANSITIONS" in w for w in rev["warnings"])
    assert audit_beat_sheet_coverage(proj, bad_bp) == []
    bs_path.write_text(bs_path.read_text(encoding="utf-8") + "\n- Visual Treatment: TODO\n", encoding="utf-8")
    assert any("UNFILLED_BEAT_SHEET" in w for w in audit_beat_sheet_coverage(proj, bad_bp))

    cfg = EditorConfig(
        repo_root=tmp_path,
        storage_root=tmp_path,
        projects_root=tmp_path / "projects",
        tools_cache_bin=tmp_path / "bin",
        hf_home=tmp_path / "hf",
        temp_root=tmp_path / "temp",
        remotion_cache=tmp_path / "remotion",
        pexels_api_key="",
        pixabay_api_key="",
        whisper_model_cpu="base",
        whisper_compute_cpu="int8",
        whisper_cpu_threads=2,
    )
    assert extract_spot_frames(tmp_path / "nonexistent.mp4", bad_bp, proj / "spots", cfg) == []

    from tools.video_editor.planner import load_design_system, load_taste_memory, score_broll_candidates
    from tools.video_editor.transcribe import normalize_hinglish_transcript
    from tools.video_editor.visual_qa import check_first_3s_hook, measure_jitter_score

    ds = load_design_system()
    assert ds["typography"]["max_fonts"] == 2
    assert ds["motion"]["max_animated_elements_per_card"] == 2

    (tmp_path / "global_library").mkdir(parents=True)
    (tmp_path / "global_library" / "lessons.md").write_text("# Lessons\n- Hold stats 1.5s\n", encoding="utf-8")
    tm = load_taste_memory(cfg)
    assert "Hold stats" in tm["lessons"]

    cand_items = [
        MediaItem(clip_id="broll_001", orig_filename="parliament_seats.mp4", relative_path="01_input/broll_drive/broll_001.mp4", category="broll_drive", width=1920, motion_score=0.8),
        MediaItem(clip_id="stock_001", orig_filename="random_cat.gif", relative_path="01_input/broll_stock/stock_001.gif", category="broll_stock", width=360, motion_score=0.2),
    ]
    match = score_broll_candidates("Lok Sabha parliament seats increased", cand_items)
    assert match["decision"] == "broll_001"
    no_match = score_broll_candidates("unrelated quantum physics", cand_items, min_score=0.60)
    assert no_match["decision"] == "NO_BROLL_STAY_ON_SPEAKER"

    norm_segs = normalize_hinglish_transcript([TranscriptSegment(id=0, clip_id="raw_001", start=0.0, end=1.0, text="Hello   dosto , kaise ho ?")])
    assert norm_segs[0].text == "Hello dosto, kaise ho?"
    assert measure_jitter_score(tmp_path / "missing.mp4") == 0.0
    assert check_first_3s_hook(tmp_path / "missing.mp4")["passed"] is False

    from tools.video_editor.planner import generate_hook_variants, log_qa_failure
    from tools.video_editor.visual_qa import check_headroom_and_eyeline, compare_against_golden_frames

    flog = log_qa_failure(cfg, "gate-test", "typography", "Subtext pill <3% height")
    assert flog.exists()
    assert "typography" in flog.read_text(encoding="utf-8")

    hooks = generate_hook_variants([
        TranscriptSegment(id=0, clip_id="raw_001", start=0.0, end=3.0, text="Welcome back everyone"),
        TranscriptSegment(id=1, clip_id="raw_001", start=3.5, end=7.5, text="Why did 543 seats stay frozen since 1971?"),
    ])
    assert hooks and "1971" in hooks[0]["text"]
    assert check_headroom_and_eyeline(tmp_path / "missing.mp4")["passed"] is True
    assert compare_against_golden_frames([], tmp_path / "golden")["passed"] is True
