"""Continuous motion, optical-flow camera tracking, B-roll slate/freeze auditing, and layer analysis."""

from __future__ import annotations

import os
from pathlib import Path
from typing import Any

import cv2
import numpy as np

from .config import EditorConfig, run_subprocess
from .schemas import MediaItem


def _resize_sample(frame: np.ndarray, target_width: int) -> np.ndarray:
    h, w = frame.shape[:2]
    if w > 0 and target_width > 0:
        scale = target_width / float(w)
        nw = target_width
        nh = max(2, int(round(h * scale)))
        return cv2.resize(frame, (nw, nh), interpolation=cv2.INTER_AREA)
    return frame


def _sample_video_frames(
    video_path: Path,
    sample_fps: float = 10.0,
    max_sec: float | None = None,
    target_width: int = 240,
    max_samples: int = 450,
) -> tuple[list[tuple[float, np.ndarray]], float]:
    """Read downscaled frames strided evenly across [0, dur] (or [0, max_sec]) without truncating long clips early."""
    cap = cv2.VideoCapture(str(video_path))
    if not cap.isOpened():
        return [], 0.0
    src_fps = cap.get(cv2.CAP_PROP_FPS) or 30.0
    total_frames = int(cap.get(cv2.CAP_PROP_FRAME_COUNT) or 0)
    duration = total_frames / src_fps if total_frames > 0 else 0.0

    frames: list[tuple[float, np.ndarray]] = []
    if total_frames > 0:
        eff_end = total_frames if max_sec is None else min(total_frames, max(1, int(round(max_sec * src_fps))))
        step = max(1, int(round(src_fps / max(0.25, sample_fps))))
        expected = max(1, (eff_end + step - 1) // step)

        if max_samples > 0 and expected > max_samples and eff_end > 1:
            # Stride evenly across [0, eff_end - 1] so start, middle, and end are all covered.
            raw_indices = np.linspace(0, eff_end - 1, num=max_samples, dtype=int)
            target_indices = sorted({int(i) for i in raw_indices})
            avg_stride = eff_end / float(len(target_indices))
            if avg_stride >= 12.0:
                for fidx in target_indices:
                    cap.set(cv2.CAP_PROP_POS_FRAMES, fidx)
                    ok, frame = cap.read()
                    if not ok or frame is None:
                        continue
                    frames.append((round(fidx / src_fps, 3), _resize_sample(frame, target_width)))
            else:
                target_set = set(target_indices)
                idx = 0
                while idx < eff_end:
                    if idx not in target_set:
                        if not cap.grab():
                            break
                        idx += 1
                        continue
                    ok, frame = cap.retrieve() if cap.grab() else (False, None)
                    if not ok or frame is None:
                        break
                    frames.append((round(idx / src_fps, 3), _resize_sample(frame, target_width)))
                    idx += 1
        else:
            idx = 0
            while idx < eff_end:
                if idx % step != 0:
                    if not cap.grab():
                        break
                    idx += 1
                    continue
                ok, frame = cap.retrieve() if cap.grab() else (False, None)
                if not ok or frame is None:
                    break
                frames.append((round(idx / src_fps, 3), _resize_sample(frame, target_width)))
                idx += 1
    else:
        # Container without frame-count header: stream sequentially and downsample if needed.
        step = max(1, int(round(src_fps / max(0.25, sample_fps))))
        max_frame = int(max_sec * src_fps) if max_sec is not None else 10_000_000
        idx = 0
        while idx < max_frame:
            if idx % step != 0:
                if not cap.grab():
                    break
                idx += 1
                continue
            ok, frame = cap.retrieve() if cap.grab() else (False, None)
            if not ok or frame is None:
                break
            frames.append((round(idx / src_fps, 3), _resize_sample(frame, target_width)))
            idx += 1
        if max_samples > 0 and len(frames) > max_samples:
            keep = np.linspace(0, len(frames) - 1, num=max_samples, dtype=int)
            frames = [frames[int(i)] for i in sorted({int(k) for k in keep})]

    cap.release()
    if duration <= 0 and frames:
        duration = frames[-1][0]
    return frames, round(duration, 3)


def _radial_divergence(flow: np.ndarray) -> float:
    """Estimate normalized zoom divergence (>0 push-in, <0 pull-out) from dense Farneback optical flow."""
    h, w = flow.shape[:2]
    yy, xx = np.mgrid[0:h, 0:w]
    cx, cy = w * 0.5, h * 0.5
    rx = (xx - cx) / max(cx, 1.0)
    ry = (yy - cy) / max(cy, 1.0)
    radial = flow[..., 0] * rx + flow[..., 1] * ry
    return float(np.mean(radial))


def analyze_video_motion(
    video_path: Path,
    *,
    sample_fps: float = 10.0,
    max_sec: float | None = None,
    max_samples: int = 450,
) -> dict[str, Any]:
    """
    Analyze video in motion using dense Farneback optical flow, cut-transition classification,
    and spatial graphic/text overlay band activity. Produces structured telemetry for AI planning.
    """
    samples, dur = _sample_video_frames(
        video_path,
        sample_fps=sample_fps,
        max_sec=max_sec,
        target_width=240,
        max_samples=max_samples,
    )
    if len(samples) < 2:
        return {
            "duration_sec": dur,
            "motion_score": 0.0,
            "avg_cut_interval_sec": dur,
            "shots": [],
            "layer_events": [],
            "ai_edit_guidance": ["Insufficient frames for continuous motion analysis."],
        }

    shots: list[dict[str, Any]] = []
    layer_events: list[dict[str, Any]] = []
    energy_vals: list[float] = []

    prev_t, prev_bgr = samples[0]
    prev_gray = cv2.cvtColor(prev_bgr, cv2.COLOR_BGR2GRAY)
    prev_luma = float(np.mean(prev_gray))

    shot_start = 0.0
    shot_flows: list[tuple[float, float, float, float]] = []  # (mag, dx, dy, div)
    next_transition_in = "cut"

    # Track per-band edge bursts to pinpoint graphic/text card entrances
    h_img, w_img = prev_gray.shape
    prev_band_edges = [0.0, 0.0, 0.0]

    for t, bgr in samples[1:]:
        gray = cv2.cvtColor(bgr, cv2.COLOR_BGR2GRAY)
        luma = float(np.mean(gray))
        frame_diff = float(np.mean(cv2.absdiff(gray, prev_gray)))
        luma_jump = abs(luma - prev_luma)

        flow = cv2.calcOpticalFlowFarneback(
            prev_gray, gray, None, pyr_scale=0.5, levels=2, winsize=11, iterations=2, poly_n=5, poly_sigma=1.1, flags=0
        )
        mag = float(np.mean(np.hypot(flow[..., 0], flow[..., 1])))
        dx = float(np.median(flow[..., 0]))
        dy = float(np.median(flow[..., 1]))
        div = _radial_divergence(flow)

        energy_vals.append(mag)
        shot_flows.append((mag, dx, dy, div))

        # Overlay spatial activity (top 0-28%, middle 28-64%, bottom 64-100%)
        edges = cv2.Canny(gray, 90, 190)
        zones = [
            ("top", edges[: int(h_img * 0.28), :]),
            ("middle", edges[int(h_img * 0.28) : int(h_img * 0.64), :]),
            ("bottom", edges[int(h_img * 0.64) :, :]),
        ]
        for z_idx, (z_name, z_patch) in enumerate(zones):
            density = float(np.mean(z_patch > 0))
            if density - prev_band_edges[z_idx] > 0.055 and frame_diff < 32.0:
                layer_events.append({"time_sec": t, "zone": z_name, "event": "overlay_appear", "edge_delta": round(density - prev_band_edges[z_idx], 3)})
            prev_band_edges[z_idx] = density

        # Cut & transition classifier
        is_cut = frame_diff > 28.0 and (t - shot_start) >= 0.25
        if is_cut:
            avg_mag = float(np.mean([f[0] for f in shot_flows]))
            avg_dx = float(np.mean([f[1] for f in shot_flows]))
            avg_div = float(np.mean([f[3] for f in shot_flows]))
            if abs(avg_dx) > 1.8:
                cam_motion = "pan_right" if avg_dx > 0 else "pan_left"
            elif avg_div > 0.35:
                cam_motion = "push_in"
            elif avg_div < -0.35:
                cam_motion = "pull_back"
            elif avg_mag > 0.85:
                cam_motion = "handheld_dynamic"
            else:
                cam_motion = "static"

            shots.append(
                {
                    "start": round(shot_start, 2),
                    "end": round(t, 2),
                    "duration": round(t - shot_start, 2),
                    "camera_motion": cam_motion,
                    "motion_energy": round(avg_mag, 3),
                    "transition_in": next_transition_in,
                }
            )
            # Classify the boundary transition entering the NEXT shot
            if luma_jump > 26.0:
                next_transition_in = "flash_glitch"
            elif abs(dx) > 2.2 or mag > 4.2:
                next_transition_in = "whip"
            elif frame_diff < 38.0:
                next_transition_in = "crossfade"
            else:
                next_transition_in = "hard_cut"

            shot_start = t
            shot_flows = []

        prev_gray = gray
        prev_luma = luma

    # Final trailing shot
    if shot_flows:
        avg_mag = float(np.mean([f[0] for f in shot_flows]))
        avg_dx = float(np.mean([f[1] for f in shot_flows]))
        avg_div = float(np.mean([f[3] for f in shot_flows]))
        cam_motion = (
            "pan" if abs(avg_dx) > 1.8 else ("push_in" if avg_div > 0.35 else ("pull_back" if avg_div < -0.35 else ("handheld_dynamic" if avg_mag > 0.85 else "static")))
        )
        shots.append(
            {
                "start": round(shot_start, 2),
                "end": round(samples[-1][0], 2),
                "duration": round(samples[-1][0] - shot_start, 2),
                "camera_motion": cam_motion,
                "motion_energy": round(avg_mag, 3),
                "transition_in": next_transition_in,
            }
        )

    avg_cut = round(float(np.mean([s["duration"] for s in shots])), 2) if shots else dur
    overall_energy = round(float(np.mean(energy_vals)) if energy_vals else 0.0, 3)

    guidance: list[str] = []
    whips = sum(1 for s in shots if s["transition_in"] == "whip")
    flashes = sum(1 for s in shots if s["transition_in"] == "flash_glitch")
    if avg_cut <= 1.6:
        guidance.append(f"Fast-cut rhythm ({avg_cut:.2f}s avg shot) — avoid static talking stretches >3.0s.")
    else:
        guidance.append(f"Medium-paced cut rhythm ({avg_cut:.2f}s avg shot) — alternate camera framing on every beat.")
    if whips or flashes:
        guidance.append(f"Observed {whips} whip pans and {flashes} luminance/flash transitions — apply transition_in='whip'/'glitch' + light_leak.")
    if layer_events:
        top_cnt = sum(1 for e in layer_events if e["zone"] == "top")
        mid_cnt = sum(1 for e in layer_events if e["zone"] == "middle")
        guidance.append(f"Detected {len(layer_events)} graphic/text entrance events (top={top_cnt}, mid={mid_cnt}) — layer animated cards & kinetic slates across top/mid zones.")

    return {
        "duration_sec": dur,
        "motion_score": overall_energy,
        "avg_cut_interval_sec": avg_cut,
        "shots": shots,
        "layer_events": layer_events[:30],
        "ai_edit_guidance": guidance,
    }


def _slate_or_text_score(gray: np.ndarray) -> float:
    """Detect title-card/credit slates (dark solid backdrop with crisp high-contrast horizontal text bands)."""
    h, w = gray.shape
    luma_std = float(np.std(gray))
    center = gray[int(h * 0.25) : int(h * 0.78), int(w * 0.12) : int(w * 0.88)]
    # Dark-slate heuristic (like NASA text slates) or washed solid whiteboard
    bg_dark_ratio = float(np.mean(gray < 28))
    edges = cv2.Canny(center, 110, 220)
    center_edge_density = float(np.mean(edges > 0))
    if bg_dark_ratio > 0.72 and center_edge_density > 0.015:
        return 1.0
    if luma_std < 12.0:
        return 0.9
    return 0.0


def build_watch_proxy(
    item: MediaItem,
    project_dir: Path,
    cfg: EditorConfig,
    *,
    max_sec: float | None = 20.0,
) -> Path | None:
    """Create a lightweight <=480p .mp4 watch proxy in 02_index/proxies/ so AI can inspect moving video via read_file."""
    ff = cfg.ffmpeg_bin
    if not ff:
        return None
    src = project_dir / item.relative_path
    if not src.exists():
        return None
    proxy_dir = project_dir / "02_index" / "proxies"
    proxy_dir.mkdir(parents=True, exist_ok=True)
    rel = f"02_index/proxies/{item.clip_id}_watch.mp4"
    dst = project_dir / rel
    tmp = dst.with_name(f"{dst.stem}.tmp.mp4")

    cmd = [
        str(ff),
        "-y",
        "-protocol_whitelist",
        "file,pipe",
    ]
    if item.media_kind == "gif":
        cmd.extend(["-ignore_loop", "0"])
    cmd.extend(["-i", str(src)])
    if max_sec is not None:
        cmd.extend(["-t", f"{max_sec:.1f}"])
    cmd.extend(
        [
            "-vf",
            "scale=480:-2:flags=fast_bilinear,fps=15",
            "-an",
            "-c:v",
            "libx264",
            "-preset",
            "ultrafast",
            "-crf",
            "26",
            "-pix_fmt",
            "yuv420p",
            str(tmp),
        ]
    )
    res = run_subprocess(cmd, timeout_sec=60, cfg=cfg)
    if res.returncode == 0 and tmp.exists():
        os.replace(tmp, dst)
        item.watch_proxy_rel = rel
        return dst
    tmp.unlink(missing_ok=True)
    return None


def audit_broll_video(
    item: MediaItem,
    project_dir: Path,
    cfg: EditorConfig,
    *,
    build_proxy: bool = True,
) -> dict[str, Any]:
    """
    Frame-by-frame B-roll visual audit: rejects frozen slates, extreme dark/white blanks,
    internal scene splits, and text/credit slates; extracts clean usable [start, end] windows.
    """
    src = project_dir / item.relative_path
    if not src.exists():
        return {"clip_id": item.clip_id, "clean_windows": []}

    if item.media_kind == "image":
        item.motion_score = 0.0
        item.clean_windows = [[0.0, 5.0]]
        return {"clip_id": item.clip_id, "motion_score": 0.0, "clean_windows": item.clean_windows}

    samples, dur = _sample_video_frames(src, sample_fps=6.0, max_sec=None, target_width=240, max_samples=360)
    if len(samples) < 2:
        item.clean_windows = [[0.0, max(1.0, item.duration_sec)]]
        return {"clip_id": item.clip_id, "clean_windows": item.clean_windows}

    prev_gray = cv2.cvtColor(samples[0][1], cv2.COLOR_BGR2GRAY)
    good_flags: list[tuple[float, bool, float]] = []  # (t, is_clean, flow_mag)

    for t, bgr in samples[1:]:
        gray = cv2.cvtColor(bgr, cv2.COLOR_BGR2GRAY)
        diff = float(np.mean(cv2.absdiff(gray, prev_gray)))
        mean_luma = float(np.mean(gray))
        slate_pen = _slate_or_text_score(gray)

        # Bad frame checks: pitch black/white blank, frozen duplicate card, slate text (non-generated), or hard internal jump
        is_blank = mean_luma < 10.0 or mean_luma > 246.0
        is_frozen = diff < 0.7
        is_split = diff > 36.0
        is_slate = False if (item.source or "") == "generated" else (slate_pen > 0.5)
        is_clean = not (is_blank or is_frozen or is_slate or is_split)
        good_flags.append((t, is_clean, diff))
        prev_gray = gray

    windows: list[list[float]] = []
    cur_start: float | None = None
    last_good_t = 0.0
    for t, ok, _ in good_flags:
        if ok:
            if cur_start is None:
                cur_start = max(0.0, t - 0.16)
            last_good_t = t
        else:
            if cur_start is not None and (last_good_t - cur_start) >= 1.1:
                windows.append([round(cur_start, 2), round(last_good_t, 2)])
            cur_start = None
    if cur_start is not None and (last_good_t - cur_start) >= 1.1:
        windows.append([round(cur_start, 2), round(last_good_t, 2)])

    # Sort clean windows longest first
    windows.sort(key=lambda w: w[1] - w[0], reverse=True)
    clean_energies = [d for _, ok, d in good_flags if ok]
    item.motion_score = round(float(np.mean(clean_energies)) if clean_energies else 0.0, 2)
    item.clean_windows = windows[:5] if windows else [[0.0, round(max(1.0, dur), 2)]]

    if build_proxy:
        build_watch_proxy(item, project_dir, cfg)

    return {
        "clip_id": item.clip_id,
        "duration_sec": dur,
        "motion_score": item.motion_score,
        "clean_windows": item.clean_windows,
        "watch_proxy": item.watch_proxy_rel,
    }


def track_face_and_captions(
    item: MediaItem,
    project_dir: Path,
    *,
    cfg: EditorConfig | None = None,
    allow_download: bool = True,
) -> tuple[float, float, bool]:
    """Track smoothed face centroid via YuNet ONNX and detect pre-burned lower-third captions."""
    from .face_detector import detect_faces_yunet

    src = project_dir / item.relative_path
    if not src.exists() or item.media_kind in {"audio", "gif"}:
        return 0.5, 0.4, False

    samples, _ = _sample_video_frames(src, sample_fps=1.5, max_sec=None, target_width=320, max_samples=120)
    if not samples:
        return 0.5, 0.4, False

    fx_vals: list[float] = []
    fy_vals: list[float] = []
    lower_text_hits = 0

    for _, bgr in samples:
        gray = cv2.cvtColor(bgr, cv2.COLOR_BGR2GRAY)
        h, w = gray.shape
        status, faces = detect_faces_yunet(bgr, cfg, allow_download=allow_download)
        if status == "ok" and faces:
            x, y, fw, fh, _ = max(faces, key=lambda b: b[2] * b[3])
            fx_vals.append((x + fw * 0.5) / float(w))
            fy_vals.append((y + fh * 0.45) / float(h))

        # Check lower-third region (Y: 56% -> 86%) for bright contrasted subtitle-like edge strokes
        lt = gray[int(h * 0.56) : int(h * 0.86), int(w * 0.10) : int(w * 0.90)]
        if lt.size > 0:
            bright_mask = (lt > 205).astype(np.uint8) * 255
            bright_dil = cv2.dilate(bright_mask, np.ones((3, 3), dtype=np.uint8))
            edges = cv2.Canny(lt, 110, 220)
            stroke_overlap = float(np.mean((bright_dil > 0) & (edges > 0)))
            if stroke_overlap > 0.004:
                lower_text_hits += 1

    cx = round(float(np.median(fx_vals)), 3) if fx_vals else 0.5
    cy = round(float(np.median(fy_vals)), 3) if fy_vals else 0.4
    burned = lower_text_hits >= max(3, int(len(samples) * 0.45))

    item.face_center_x = max(0.2, min(0.8, cx))
    item.face_center_y = max(0.2, min(0.75, cy))
    item.has_burned_captions = burned
    return item.face_center_x, item.face_center_y, burned
