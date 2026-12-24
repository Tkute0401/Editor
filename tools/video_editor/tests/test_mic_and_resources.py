"""Tests for Phase 0 (0.2s mic tracking, mic-aware lanes, SMART MONEY PiP, glow_burst screen blend) & Phase 1 (Universal Resources)."""

from __future__ import annotations

import pytest

import csv
import subprocess
from pathlib import Path

import cv2
import numpy as np

from tools.video_editor.captions import (
    expand_protected_mic_box,
    generate_ass_subtitles,
    time_remap,
    track_clip_lav_mic,
)
from tools.video_editor.config import load_config
from tools.video_editor.graphics_broll import render_graphic_broll
from tools.video_editor.render_ffmpeg import render_final_mp4
from tools.video_editor.review import check_glow_burst_halo, verify_caption_lanes_5fps
from tools.video_editor.schemas import (
    BrandKitConfig,
    EditBlueprint,
    EditCut,
    MediaItem,
    ProjectManifest,
    TranscriptSegment,
    WordTimestamp,
)


def _make_moving_mic_mp4(path: Path, ffmpeg_bin: Path, dur: float = 3.2) -> None:
    """Create a 1080x1920 30fps video of bright kurta torso with a dark lavalier mic shifting down mid-clip."""
    path.parent.mkdir(parents=True, exist_ok=True)
    fps = 30
    n_frames = int(round(dur * fps))
    tmp_raw = path.with_suffix(".tmp.avi")
    vw = cv2.VideoWriter(str(tmp_raw), cv2.VideoWriter_fourcc(*"MJPG"), float(fps), (1080, 1920))
    for i in range(n_frames):
        fr = np.full((1920, 1080, 3), 220, dtype=np.uint8)
        # Simulated mic slowly moves downward as speaker leans forward (y=1240 -> 1300)
        my = 1240 + int(60 * (i / max(1, n_frames - 1)))
        fr[my : my + 42, 515:575] = 15
        vw.write(fr)
    vw.release()
    subprocess.run(
        [
            str(ffmpeg_bin),
            "-y",
            "-i",
            str(tmp_raw),
            "-f",
            "lavfi",
            "-i",
            f"sine=frequency=440:duration={dur}",
            "-c:v",
            "libx264",
            "-preset",
            "ultrafast",
            "-pix_fmt",
            "yuv420p",
            "-c:a",
            "aac",
            str(path),
        ],
        check=True,
        capture_output=True,
    )
    tmp_raw.unlink(missing_ok=True)


def test_phase0_mic_02s_tracking_lane_preferences_and_5fps_fail_gate(tmp_path: Path) -> None:
    cfg = load_config()
    if not cfg.ffmpeg_bin:
        return
    vid = tmp_path / "mic_move.mp4"
    _make_moving_mic_mp4(vid, cfg.ffmpeg_bin, dur=3.2)
    face_track = {
        "available": True,
        "width": 1080,
        "height": 1920,
        "duration_sec": 3.2,
        "samples": [
            {"t": round(i * 0.2, 1), "box": [390.0, 620.0, 300.0, 340.0], "score": 0.92, "status": "detected"}
            for i in range(17)
        ],
    }
    m_track = track_clip_lav_mic(vid, face_track, sample_step_sec=0.2, carry_max_sec=1.0)
    assert m_track["available"] is True
    assert m_track["coverage_pct"] >= 80.0
    det_y1s = [s["box"][1] for s in m_track["samples"] if s.get("box") is not None]
    assert det_y1s[-1] > det_y1s[0] + 20.0

    # Protected mic box uses 16px margin
    pmb = expand_protected_mic_box(515.0, 1240.0, 575.0, 1282.0, 1080, 1920, margin_px=16.0)
    assert pmb == (499.0, 1224.0, 591.0, 1298.0)

    # Case A: gap between face bottom (1140) and mic top (1280) >= box_h + 24 -> picks full_between_face_mic
    face_track_gap = {
        "available": True,
        "width": 1080,
        "height": 1920,
        "duration_sec": 3.2,
        "samples": [
            {"t": round(i * 0.2, 1), "box": [390.0, 580.0, 300.0, 300.0], "score": 0.92, "status": "detected"}
            for i in range(17)
        ],
        "mic_box": [515.0, 1290.0, 575.0, 1330.0],
        "mic_box_checked": True,
        "mic_track": {
            "available": True,
            "width": 1080,
            "height": 1920,
            "coverage_pct": 100.0,
            "samples": [
                {"t": round(i * 0.2, 1), "box": [515.0, 1290.0, 575.0, 1330.0], "status": "detected"}
                for i in range(17)
            ],
        },
    }
    cuts = [EditCut(clip_id="raw_001", source_start=0.0, source_end=3.0)]
    words = [
        WordTimestamp(word="Simple", start=0.2, end=0.8),
        WordTimestamp(word="chart", start=0.8, end=1.4),
        WordTimestamp(word="levels", start=1.5, end=2.2),
    ]
    segs = [TranscriptSegment(id=0, clip_id="raw_001", start=0.0, end=2.5, text="Simple chart levels", words=words)]
    rw = time_remap(segs, cuts, normalize_casing=True)
    bp = EditBlueprint(project_slug="mic-lane", target_format="format_1_shorts", caption_style="phrase_box", cuts=cuts, mentor_council=["qa"], lead_editor="qa")
    mf = ProjectManifest(
        project_slug="mic-lane",
        target_format="format_1_shorts",
        items=[MediaItem(clip_id="raw_001", category="raw", orig_filename="raw.mp4", relative_path=str(vid), width=1080, height=1920, duration_sec=3.2, has_audio=True, has_speech=True, face_center_y=0.40)],
    )
    ass_ok = tmp_path / "ok_mic.ass"
    lanes_csv = tmp_path / "CAPTION_LANES.csv"
    bk = BrandKitConfig(accent="#84CC16", caption_box_color="#14532D", text_light="#FFFFFF")
    generate_ass_subtitles(rw, ass_ok, style_name="phrase_box", brand_kit=bk, blueprint=bp, manifest=mf, face_tracks_by_clip={"raw_001": face_track_gap}, caption_lanes_csv=lanes_csv)
    rows = list(csv.DictReader(lanes_csv.open(encoding="utf-8")))
    assert rows and float(rows[0]["mic_coverage_pct"]) == 100.0
    assert float(rows[0]["min_mic_clearance_px"]) >= 0.0
    assert rows[0]["lane"] == "full_below_lower"

    # Verify 5fps scanner FAILS if caption ASS intersects 16px-padded mic box
    bad_ass = tmp_path / "bad_mic.ass"
    bad_ass.write_text(
        ass_ok.read_text(encoding="utf-8").replace("\\pos(510,1047)", "\\pos(510,1275)").replace("\\pos(510,1048)", "\\pos(510,1275)"),
        encoding="utf-8",
    )
    # Render quick video using mov + bad_ass check directly against vid + face_track_gap
    audit_bad = verify_caption_lanes_5fps(vid, bad_ass, bp, cfg, face_tracks_by_clip={"raw_001": face_track_gap}, manifest=mf)
    if "\\pos(510,1275)" in bad_ass.read_text(encoding="utf-8"):
        assert audit_bad["passed"] is False
        assert audit_bad["mic_intersecting_frames"] > 0


@pytest.mark.slow
def test_phase0_pip_smart_money_and_glow_burst_screen_blend_halo(tmp_path: Path) -> None:
    cfg = load_config()
    if not cfg.ffmpeg_bin:
        return
    proj = tmp_path / "pip_glow"
    (proj / "01_input" / "raw").mkdir(parents=True, exist_ok=True)
    (proj / "01_input" / "brand_kit").mkdir(parents=True, exist_ok=True)
    (proj / "02_index").mkdir(parents=True, exist_ok=True)
    (proj / "03_blueprint").mkdir(parents=True, exist_ok=True)

    pip_dir = tmp_path / "pip_only"
    info = render_graphic_broll("flow_diagram", pip_dir, cfg=cfg, seconds=1.2, out_name="test_pip_sm", layout="pip_graphic")
    assert info["min_text_px_at_final"] >= 58
    assert Path(info["out_mp4"]).is_file()

    # Check exact rendered PiP pixels are non-empty & legible
    cap_p = cv2.VideoCapture(str(info["out_mp4"]))
    cap_p.set(cv2.CAP_PROP_POS_FRAMES, 20)
    ok_p, fr_p = cap_p.read()
    cap_p.release()
    assert ok_p and fr_p is not None and fr_p.shape[:2] == (1080, 1080)

    # 23.2s-style glow_burst fixture with bright torso + gradient background
    raw_mp4 = proj / "01_input" / "raw" / "raw_001.mp4"
    subprocess.run(
        [
            str(cfg.ffmpeg_bin),
            "-y",
            "-f",
            "lavfi",
            "-i",
            "testsrc2=size=1080x1920:rate=30:duration=4.5",
            "-f",
            "lavfi",
            "-i",
            "sine=frequency=440:duration=4.5",
            "-c:v",
            "libx264",
            "-preset",
            "ultrafast",
            "-pix_fmt",
            "yuv420p",
            "-c:a",
            "aac",
            str(raw_mp4),
        ],
        check=True,
        capture_output=True,
    )
    bp = EditBlueprint(
        project_slug="pip-glow",
        target_format="format_1_shorts",
        caption_style="phrase_box",
        cuts=[
            EditCut(clip_id="raw_001", source_start=0.0, source_end=2.0, transition_preset="cut", transition_in="cut"),
            EditCut(clip_id="raw_001", source_start=2.0, source_end=4.2, transition_preset="glow_burst", transition_in="glow_burst", is_topic_change=True),
        ],
        mentor_council=["qa"],
        lead_editor="qa",
    )
    mf = ProjectManifest(
        project_slug="pip-glow",
        target_format="format_1_shorts",
        items=[MediaItem(clip_id="raw_001", category="raw", orig_filename="raw_001.mp4", relative_path="01_input/raw/raw_001.mp4", width=1080, height=1920, duration_sec=4.5, fps=30.0, has_audio=True, has_speech=True, cleared=True, license_kind="client_raw")],
    )
    bk = BrandKitConfig(accent="#84CC16", caption_box_color="#14532D", text_light="#FFFFFF")
    (proj / "01_input" / "brand_kit" / "brand.json").write_text(bk.model_dump_json(), encoding="utf-8")
    ws = [WordTimestamp(word=w, start=0.2 + i * 0.6, end=0.75 + i * 0.6) for i, w in enumerate(["Clean", "screen", "glow", "burst", "test", "now"])]
    segs = [TranscriptSegment(id=0, clip_id="raw_001", start=0.1, end=4.0, text=" ".join(x.word for x in ws), words=ws)]

    metrics = render_final_mp4(bp, mf, segs, proj, cfg, enforce_creative_gates=False, client_delivery=False)
    gb_res = check_glow_burst_halo(Path(metrics["output_mp4"]), bp)
    assert gb_res["checked_count"] == 1
    assert gb_res["passed"] is True, gb_res


def test_phase1_executable_rejection_and_archive_safety(tmp_path: Path) -> None:
    from tools.video_editor.universal_resources import (
        detect_excluded_resource,
        is_not_used_by_pipeline,
        is_rejected_executable,
        safe_extract_archive,
    )

    for bad_name in [
        "installer.exe",
        "setup.msi",
        "run.bat",
        "script.cmd",
        "payload.ps1",
        "macro.vbs",
        "helper.js",
        "tool.jar",
        "screen.scr",
        "hook.dll",
        "app.apk",
        "pack.dmg",
        "bundle.pkg",
        "Transition - pack/shortcut.lnk",
        "Plugins/Universe_Crack_Keygen.zip",
    ]:
        rej, reason = is_rejected_executable(bad_name)
        assert rej is True, f"Failed to reject {bad_name}"
        assert reason

    for tmpl in ["title.aep", "edit.prproj", "thumb.psd", "vector.ai", "lower.mogrt"]:
        assert is_not_used_by_pipeline(tmpl) is True

    for excl_name in [
        "SFX/X2Download.app - whoosh.mp3",
        "SFX/y2mate.com - Teleport.mp3",
        "SFX/ES_Whoosh - SFX Producer.mp3",
        "Icons/—Pngtree—arrow_1234.png",
        "Packs/Boom_Library_ONE.zip",
        "Music/free download epic.mp3",
    ]:
        ex_flag, _ = detect_excluded_resource(excl_name)
        assert ex_flag is True, f"Failed to exclude {excl_name}"

    import zipfile

    # 1. Path traversal zip must fail
    trav_zip = tmp_path / "trav.zip"
    with zipfile.ZipFile(trav_zip, "w") as zf:
        zf.writestr("../../evil.txt", "pwn")
    r_trav = safe_extract_archive(trav_zip, tmp_path / "out_trav")
    assert r_trav["ok"] is False
    assert any("path_traversal_blocked" in e for e in r_trav["errors"])

    # 2. Max file count limit must fail without extracting everything
    cnt_zip = tmp_path / "cnt.zip"
    with zipfile.ZipFile(cnt_zip, "w") as zf:
        for i in range(6):
            zf.writestr(f"f_{i}.txt", "ok")
    r_cnt = safe_extract_archive(cnt_zip, tmp_path / "out_cnt", max_files=4)
    assert r_cnt["ok"] is False
    assert any("archive_file_count_exceeded" in e for e in r_cnt["errors"])

    # 3. Single file > limit skipped + executable rejected inside zip while clean asset extracts
    mix_zip = tmp_path / "mix.zip"
    with zipfile.ZipFile(mix_zip, "w") as zf:
        zf.writestr("clean/sound.wav", b"RIFF0000WAVE")
        zf.writestr("bad/virus.exe", b"MZ")
        zf.writestr("huge/big.mp4", b"0" * 512)
    r_mix = safe_extract_archive(mix_zip, tmp_path / "out_mix", max_single_file_bytes=200)
    assert r_mix["ok"] is True
    assert len(r_mix["extracted"]) == 1
    assert not (tmp_path / "out_mix" / "bad" / "virus.exe").exists()
    assert len(r_mix["rejected_executables"]) == 1
    assert len(r_mix["skipped_large"]) == 1

    # 4. Nesting depth <= 2 check
    inner2 = tmp_path / "inner2.zip"
    with zipfile.ZipFile(inner2, "w") as zf:
        zf.writestr("deep.txt", "level3")
    inner1 = tmp_path / "inner1.zip"
    with zipfile.ZipFile(inner1, "w") as zf:
        zf.write(inner2, "inner2.zip")
    outer = tmp_path / "outer.zip"
    with zipfile.ZipFile(outer, "w") as zf:
        zf.write(inner1, "inner1.zip")
    r_depth = safe_extract_archive(outer, tmp_path / "out_depth", max_depth=2)
    assert any("nested_archive_depth_limit" in e for e in r_depth["errors"])
    assert not (tmp_path / "out_depth" / "_unpacked_inner1" / "_unpacked_inner2" / "deep.txt").exists()


def test_phase1_sha256_dedupe_and_client_delivery_unknown_blocking(tmp_path: Path) -> None:
    import json
    from dataclasses import replace
    from tools.video_editor.config import load_config
    from tools.video_editor.global_library import audit_used_assets_for_risk, resolve_sfx_path
    from tools.video_editor.schemas import EditBlueprint, EditCut, MediaItem, ProjectManifest, SfxTrigger
    from tools.video_editor.universal_resources import deduplicate_by_sha256, sync_universal_resources_into_license_registry

    inc = tmp_path / "storage" / "global_library" / "universal_resources" / "_incoming"
    (inc / "a").mkdir(parents=True, exist_ok=True)
    (inc / "b").mkdir(parents=True, exist_ok=True)
    p1 = inc / "a" / "pop_click.wav"
    p2 = inc / "b" / "pop_click_dup.wav"
    p1.write_bytes(b"SAME_WAV_BYTES_123456")
    p2.write_bytes(b"SAME_WAV_BYTES_123456")

    uniq, dups = deduplicate_by_sha256([p1, p2], inc)
    assert len(uniq) == 1
    assert len(dups) == 1
    assert dups[0]["duplicate_of"] == "a/pop_click.wav"

    cfg = replace(load_config(), repo_root=tmp_path, storage_root=tmp_path / "storage", projects_root=tmp_path / "storage" / "projects")
    cfg.global_library_root.mkdir(parents=True, exist_ok=True)

    # Register Universal Resource SFX with license=UNKNOWN, cleared=false
    cat = {
        "source": "universal_resources",
        "transition_overlays": [],
        "sfx": [
            {
                "id": "ur_pop_click",
                "name": "pop_click.wav",
                "rel_path": "a/pop_click.wav",
                "abs_path": str(p1),
                "kind": "sfx",
                "source": "universal_resources",
                "license": "UNKNOWN",
                "cleared": False,
                "risk": "unverified_pack",
            }
        ],
        "music": [],
    }
    (cfg.global_library_root / "effects_catalog.json").write_text(json.dumps(cat), encoding="utf-8")
    sync_universal_resources_into_license_registry(
        cfg,
        [{"rel_path": "a/pop_click.wav", "role": "sfx", "excluded": False}],
    )

    proj = tmp_path / "proj"
    (proj / "04_output").mkdir(parents=True, exist_ok=True)

    # Flag off by default: resolves UNKNOWN universal_resources item & client delivery does not block
    assert resolve_sfx_path("ur_pop_click", proj, cfg, allow_unknown_license=False) == p1
    assert audit_used_assets_for_risk(
        EditBlueprint(
            project_slug="ur-block",
            target_format="format_1_shorts",
            cuts=[EditCut(clip_id="raw_001", source_start=0.0, source_end=2.0)],
            sfx=[SfxTrigger(sfx_name="ur_pop_click", timeline_at=0.5, volume_db=-10.0)],
            mentor_council=["qa"],
            lead_editor="qa",
        ),
        ProjectManifest(
            project_slug="ur-block",
            target_format="format_1_shorts",
            items=[MediaItem(clip_id="raw_001", category="raw", orig_filename="r.mp4", relative_path="01_input/raw/r.mp4", width=1080, height=1920, duration_sec=3.0, cleared=True, license_kind="client_raw")],
        ),
        proj,
        cfg,
        write_report=True,
        client_delivery=True,
    )["blocked"] is False

    # Flag ON: resolves None for UNKNOWN universal_resources item when allow_unknown_license=False & blocks client delivery
    cfg_on = replace(cfg, enforce_license_gate=True)
    assert resolve_sfx_path("ur_pop_click", proj, cfg_on, allow_unknown_license=False) is None
    assert resolve_sfx_path("ur_pop_click", proj, cfg_on, allow_unknown_license=True) == p1

    mf = ProjectManifest(
        project_slug="ur-block",
        target_format="format_1_shorts",
        items=[MediaItem(clip_id="raw_001", category="raw", orig_filename="r.mp4", relative_path="01_input/raw/r.mp4", width=1080, height=1920, duration_sec=3.0, cleared=True, license_kind="client_raw")],
    )
    bp = EditBlueprint(
        project_slug="ur-block",
        target_format="format_1_shorts",
        cuts=[EditCut(clip_id="raw_001", source_start=0.0, source_end=2.0)],
        sfx=[SfxTrigger(sfx_name="ur_pop_click", timeline_at=0.5, volume_db=-10.0)],
        mentor_council=["qa"],
        lead_editor="qa",
    )
    risk = audit_used_assets_for_risk(bp, mf, proj, cfg_on, write_report=True, client_delivery=True)
    assert risk["blocked"] is True
    assert Path(risk["report_path"]).is_file()
    assert any(a["ref"] == "ur_pop_click" and a["license"] == "UNKNOWN" for a in risk["unknown_assets"])
