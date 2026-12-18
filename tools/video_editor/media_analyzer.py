"""Inspect raw/B-roll/reference media with ffprobe and build lightweight JPEG contact sheets."""

from __future__ import annotations

import json
import math
import re
from pathlib import Path

from PIL import Image, ImageDraw

from .config import EditorConfig, run_subprocess
from .schemas import MediaItem, ProjectManifest


def _parse_fps(rate_str: str) -> float:
    if not rate_str or rate_str == "0/0":
        return 30.0
    if "/" in rate_str:
        num, den = rate_str.split("/", 1)
        try:
            d = float(den)
            return round(float(num) / d, 3) if d > 0 else 30.0
        except ValueError:
            return 30.0
    try:
        return float(rate_str)
    except ValueError:
        return 30.0


def probe_media_item(item: MediaItem, project_dir: Path, cfg: EditorConfig) -> MediaItem:
    """Populate stream dimensions, FPS, VFR, HDR, duration, and audio presence via ffprobe."""
    fp = cfg.ffprobe_bin
    if not fp:
        return item
    abs_path = project_dir / item.relative_path
    if not abs_path.exists():
        return item

    cmd = [
        str(fp),
        "-v",
        "quiet",
        "-print_format",
        "json",
        "-show_format",
        "-show_streams",
        str(abs_path),
    ]
    res = run_subprocess(cmd, timeout_sec=30, cfg=cfg)
    if res.returncode != 0 or not res.stdout.strip():
        return item

    data = json.loads(res.stdout)
    streams = data.get("streams", [])
    fmt = data.get("format", {})
    item.duration_sec = round(float(fmt.get("duration") or 0.0), 3)

    v_streams = [s for s in streams if s.get("codec_type") == "video"]
    a_streams = [s for s in streams if s.get("codec_type") == "audio"]

    if v_streams:
        vs = v_streams[0]
        item.width = int(vs.get("width") or 0)
        item.height = int(vs.get("height") or 0)
        r_fps = _parse_fps(vs.get("r_frame_rate", "30/1"))
        avg_fps = _parse_fps(vs.get("avg_frame_rate", "30/1"))
        item.fps = avg_fps if avg_fps > 0 else r_fps
        item.is_vfr = abs(r_fps - avg_fps) > 1.5
        color_trc = (vs.get("color_transfer") or "").lower()
        item.is_hdr = color_trc in {"smpte2084", "arib-std-b67"}
        if item.duration_sec == 0.0 and vs.get("duration"):
            item.duration_sec = round(float(vs["duration"]), 3)

    ext = abs_path.suffix.lower()
    if ext == ".gif":
        item.media_kind = "gif"
    elif ext in {".png", ".jpg", ".jpeg", ".webp"}:
        item.media_kind = "image"
    elif v_streams:
        item.media_kind = "video"
    elif a_streams:
        item.media_kind = "audio"

    item.has_audio = len(a_streams) > 0
    if item.has_audio and item.category in {"raw", "audio"}:
        item.has_speech = detect_non_silent_audio(abs_path, cfg, duration_sec=item.duration_sec or None)
    if (v_streams and item.width > 0 and item.height > 0) or a_streams:
        item.analyzed = True
    return item


def _probe_duration_sec(media_path: Path, cfg: EditorConfig) -> float:
    fp = cfg.ffprobe_bin
    if not fp or not media_path.exists():
        return 0.0
    res = run_subprocess(
        [str(fp), "-v", "quiet", "-print_format", "json", "-show_format", str(media_path)],
        timeout_sec=20,
        cfg=cfg,
    )
    if res.returncode != 0 or not res.stdout.strip():
        return 0.0
    try:
        return float((json.loads(res.stdout).get("format") or {}).get("duration") or 0.0)
    except Exception:
        return 0.0


def detect_non_silent_audio(
    media_path: Path,
    cfg: EditorConfig,
    *,
    duration_sec: float | None = None,
) -> bool:
    """Adaptive volumedetect probe distinguishing real recorded audio from silent/muted footage across full duration."""
    ff = cfg.ffmpeg_bin
    if not ff:
        return False

    dur = float(duration_sec) if (duration_sec is not None and duration_sec > 0) else _probe_duration_sec(media_path, cfg)

    # For clips up to 300s (or unknown duration), run a single fast audio-only full-duration pass.
    if dur <= 300.0:
        timeout_s = max(60, min(300, int((dur if dur > 0 else 120.0) * 0.5) + 30))
        cmd = [
            str(ff),
            "-hide_banner",
            "-protocol_whitelist",
            "file,pipe",
            "-i",
            str(media_path),
            "-vn",
            "-af",
            "volumedetect",
            "-f",
            "null",
            "-",
        ]
        res = run_subprocess(cmd, timeout_sec=timeout_s, cfg=cfg)
        match = re.search(r"mean_volume:\s*([-\d.]+)\s*dB", res.stderr)
        if not match:
            return False
        return float(match.group(1)) > -48.0

    # For very long clips (>300s), probe 8 evenly strided 30s windows across [0, dur] so speech anywhere is caught fast.
    n_windows = 8
    win_sec = 30.0
    max_start = max(0.0, dur - win_sec)
    for i in range(n_windows):
        t0 = round(max_start * (i / float(n_windows - 1)), 2) if n_windows > 1 else 0.0
        cmd = [
            str(ff),
            "-hide_banner",
            "-protocol_whitelist",
            "file,pipe",
            "-ss",
            f"{t0:.2f}",
            "-t",
            f"{win_sec:.1f}",
            "-i",
            str(media_path),
            "-vn",
            "-af",
            "volumedetect",
            "-f",
            "null",
            "-",
        ]
        res = run_subprocess(cmd, timeout_sec=45, cfg=cfg)
        match = re.search(r"mean_volume:\s*([-\d.]+)\s*dB", res.stderr)
        if match and float(match.group(1)) > -48.0:
            return True
    return False


def build_contact_sheet(
    item: MediaItem,
    project_dir: Path,
    cfg: EditorConfig,
    cols: int = 3,
    rows: int = 2,
) -> Path | None:
    """Generate a compact <=1280px annotated JPEG contact sheet without transcoding source video."""
    ff = cfg.ffmpeg_bin
    if not ff or item.width == 0 or item.duration_sec <= 0:
        return None
    src = project_dir / item.relative_path
    out_dir = project_dir / "02_index" / "sheets"
    out_dir.mkdir(parents=True, exist_ok=True)
    sheet_rel = f"02_index/sheets/{item.clip_id}_sheet.jpg"
    sheet_path = project_dir / sheet_rel

    count = cols * rows
    tmp_dir = cfg.temp_root / f"sheet_{item.clip_id}"
    tmp_dir.mkdir(parents=True, exist_ok=True)
    frame_paths: list[tuple[float, Path]] = []

    try:
        for i in range(count):
            ts = round(max(0.05, (item.duration_sec * (i + 0.5)) / count), 2)
            out_img = tmp_dir / f"f_{i:02d}.jpg"
            cmd = [
                str(ff),
                "-y",
                "-protocol_whitelist",
                "file,pipe",
                "-ss",
                f"{ts:.2f}",
                "-i",
                str(src),
                "-frames:v",
                "1",
                "-vf",
                "scale=420:-2",
                "-q:v",
                "4",
                str(out_img),
            ]
            res = run_subprocess(cmd, timeout_sec=20, cfg=cfg)
            if res.returncode == 0 and out_img.exists():
                frame_paths.append((ts, out_img))

        if not frame_paths:
            return None

        sample_imgs = [(ts, Image.open(p).convert("RGB")) for ts, p in frame_paths]
        tw, th = sample_imgs[0][1].size
        header_h = 34
        grid_rows = math.ceil(len(sample_imgs) / cols)
        canvas = Image.new("RGB", (tw * cols, header_h + th * grid_rows), (18, 18, 22))
        draw = ImageDraw.Draw(canvas)
        hdr = f"{item.display_label()} | {item.width}x{item.height} @ {item.fps:.1f}fps | {item.duration_sec:.1f}s"
        draw.text((10, 9), hdr[:115], fill=(240, 240, 245))

        for idx, (ts, im) in enumerate(sample_imgs):
            r, c = divmod(idx, cols)
            x, y = c * tw, header_h + r * th
            canvas.paste(im, (x, y))
            draw.rectangle([x + 6, y + 6, x + 78, y + 26], fill=(0, 0, 0))
            draw.text((x + 12, y + 9), f"{ts:.1f}s", fill=(255, 220, 60))
            im.close()

        tmp_sheet = sheet_path.with_suffix(".jpg.tmp")
        canvas.save(tmp_sheet, "JPEG", quality=82)
        tmp_sheet.replace(sheet_path)
        item.contact_sheet_rel = sheet_rel
        return sheet_path
    finally:
        for _, p in frame_paths:
            p.unlink(missing_ok=True)
        try:
            tmp_dir.rmdir()
        except OSError:
            pass  # Safe fallback: non-fatal optional probe/cache/cleanup error


def analyze_reference_pacing(item: MediaItem, project_dir: Path, cfg: EditorConfig) -> dict:
    """Measure scene-change cadence on quarantined 00_reference/ clips without pixel reuse."""
    ff = cfg.ffmpeg_bin
    if not ff or item.duration_sec <= 0:
        return {"clip_id": item.clip_id, "cuts_per_min": 0.0, "duration_sec": item.duration_sec}

    src = project_dir / item.relative_path
    sample_sec = min(float(item.duration_sec), 600.0)
    cmd = [
        str(ff),
        "-hide_banner",
        "-protocol_whitelist",
        "file,pipe",
        "-t",
        f"{sample_sec:.2f}",
        "-i",
        str(src),
        "-vf",
        "select='gt(scene,0.35)',showinfo",
        "-f",
        "null",
        "-",
    ]
    timeout_s = max(60, min(300, int(sample_sec * 0.5) + 30))
    res = run_subprocess(cmd, timeout_sec=timeout_s, cfg=cfg)
    pts_matches = re.findall(r"pts_time:([\d.]+)", res.stderr)
    cut_times = [round(float(x), 2) for x in pts_matches]
    cuts_per_min = round((len(cut_times) / max(sample_sec, 1.0)) * 60.0, 1)
    return {
        "clip_id": item.clip_id,
        "orig_filename": item.orig_filename,
        "duration_sec": item.duration_sec,
        "detected_cuts": len(cut_times),
        "cuts_per_min": cuts_per_min,
        "sample_cut_timestamps": cut_times[:25],
    }


def analyze_manifest(manifest: ProjectManifest, project_dir: Path, cfg: EditorConfig) -> dict:
    """Probe all manifest assets and build compact contact sheets, watch proxies, motion telemetry, and B-roll audits."""
    from .config import atomic_write_text
    from .motion_analyzer import (
        analyze_video_motion,
        audit_broll_video,
        build_watch_proxy,
        track_face_and_captions,
    )

    ref_profiles: list[dict] = []
    raw_motion: dict[str, dict] = {}
    ref_motion: dict[str, dict] = {}
    broll_audits: dict[str, dict] = {}

    for item in manifest.items:
        probe_media_item(item, project_dir, cfg)
        if item.width > 0 and item.category in {"raw", "broll_drive", "broll_stock", "reference"}:
            build_contact_sheet(item, project_dir, cfg)

        abs_path = project_dir / item.relative_path
        if item.category == "raw" and abs_path.exists() and item.media_kind == "video":
            track_face_and_captions(item, project_dir)
            build_watch_proxy(item, project_dir, cfg, max_sec=35.0)
            m_data = analyze_video_motion(abs_path, sample_fps=8.0, max_sec=None)
            item.motion_score = float(m_data.get("motion_score", 0.0))
            raw_motion[item.clip_id] = m_data
        elif item.category in {"broll_drive", "broll_stock"} and abs_path.exists():
            broll_audits[item.clip_id] = audit_broll_video(item, project_dir, cfg, build_proxy=True)
        elif item.category == "reference" and abs_path.exists():
            ref_profiles.append(analyze_reference_pacing(item, project_dir, cfg))
            build_watch_proxy(item, project_dir, cfg, max_sec=25.0)
            ref_motion[item.clip_id] = analyze_video_motion(abs_path, sample_fps=10.0, max_sec=None)

    motion_profile = {
        "raw_motion": raw_motion,
        "reference_motion": ref_motion,
        "broll_audits": broll_audits,
    }
    motion_path = project_dir / "02_index" / "motion_profile.json"
    motion_path.parent.mkdir(parents=True, exist_ok=True)
    atomic_write_text(motion_path, json.dumps(motion_profile, indent=2))

    from .audio_analysis import analyze_project_audio_beats

    audio_beats = analyze_project_audio_beats(manifest, project_dir, cfg)

    return {
        "reference_pacing": ref_profiles,
        "motion_profile_path": "02_index/motion_profile.json",
        "audio_beats_path": "02_index/audio_beats.json",
        "audio_beats_summary": {
            cid: {"bpm": data.get("estimated_bpm"), "onsets": len(data.get("onset_times_sec", []))}
            for cid, data in audio_beats.items()
        },
        "motion_summary": {
            "raw_clips": len(raw_motion),
            "broll_audited": len(broll_audits),
            "reference_analyzed": len(ref_motion),
        },
    }
