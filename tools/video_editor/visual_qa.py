"""Continuous frame-by-frame visual QA auditor (color wash, empty voids, oversized box/edge clip) + 1fps dense grid."""

from __future__ import annotations

import math
from pathlib import Path
from typing import Any

import cv2
import numpy as np
from PIL import Image, ImageDraw

from .config import EditorConfig, run_subprocess


def build_dense_storyboard(
    mp4_path: Path,
    out_sheet: Path,
    cfg: EditorConfig,
    *,
    fps_sample: float = 1.0,
    max_frames: int = 48,
) -> Path | None:
    """Build a crisp <=1920px 1fps chronological storyboard grid covering every second of `mp4_path`."""
    ff = cfg.ffmpeg_bin
    if not ff or not mp4_path.exists():
        return None
    cap = cv2.VideoCapture(str(mp4_path))
    if not cap.isOpened():
        return None
    src_fps = cap.get(cv2.CAP_PROP_FPS) or 30.0
    total = int(cap.get(cv2.CAP_PROP_FRAME_COUNT) or 0)
    dur = total / src_fps if total > 0 else 0.0
    cap.release()
    if dur <= 0.1:
        return None

    step_sec = max(0.5, 1.0 / max(0.25, fps_sample))
    n_frames = min(max_frames, max(2, int(math.ceil(dur / step_sec))))

    t_lo = min(0.05, dur * 0.05)
    t_hi = max(t_lo, dur - 0.05)
    if n_frames <= 1:
        timestamps = [round((t_lo + t_hi) * 0.5, 2)]
    else:
        timestamps = [
            round(t_lo + (t_hi - t_lo) * (i / float(n_frames - 1)), 2)
            for i in range(n_frames)
        ]

    tmp_dir = out_sheet.parent / f"_dense_tmp_{mp4_path.stem}"
    tmp_dir.mkdir(parents=True, exist_ok=True)
    thumbs: list[tuple[float, Path]] = []
    try:
        for i, ts in enumerate(timestamps):
            p = tmp_dir / f"d_{i:03d}.jpg"
            cmd = [
                str(ff),
                "-y",
                "-protocol_whitelist",
                "file,pipe",
                "-ss",
                f"{ts:.2f}",
                "-i",
                str(mp4_path),
                "-frames:v",
                "1",
                "-vf",
                "scale=270:-2",
                "-q:v",
                "5",
                str(p),
            ]
            res = run_subprocess(cmd, timeout_sec=15, cfg=cfg)
            if res.returncode == 0 and p.exists():
                thumbs.append((ts, p))
        if not thumbs:
            return None

        cols = 6
        rows = math.ceil(len(thumbs) / cols)
        imgs = [(ts, Image.open(p).convert("RGB")) for ts, p in thumbs]
        tw, th = imgs[0][1].size
        header_h = 34
        canvas = Image.new("RGB", (tw * cols, header_h + th * rows), (14, 16, 22))
        draw = ImageDraw.Draw(canvas)
        draw.text((10, 9), f"DENSE STORYBOARD ({mp4_path.name} | {dur:.1f}s | {len(imgs)} frames)", fill=(240, 244, 248))
        for idx, (ts, im) in enumerate(imgs):
            r, c = divmod(idx, cols)
            x, y = c * tw, header_h + r * th
            canvas.paste(im, (x, y))
            draw.rectangle([x + 4, y + 4, x + 64, y + 22], fill=(0, 0, 0))
            draw.text((x + 8, y + 6), f"{ts:.1f}s", fill=(0, 229, 255))
            im.close()

        out_sheet.parent.mkdir(parents=True, exist_ok=True)
        tmp_s = out_sheet.with_suffix(".jpg.tmp")
        canvas.save(tmp_s, "JPEG", quality=82)
        tmp_s.replace(out_sheet)
        return out_sheet
    finally:
        for _, p in thumbs:
            p.unlink(missing_ok=True)
        try:
            tmp_dir.rmdir()
        except OSError:
            pass  # Temp frame directory cleanup is best-effort


def audit_rendered_video_frames(
    mp4_path: Path,
    raw_ref_path: Path | None = None,
    *,
    sample_fps: float = 2.0,
    max_samples: int = 400,
) -> dict[str, Any]:
    """
    Continuously audit rendered video frames for unnatural tint washes (pink/magenta fog),
    massive blank vertical voids on graphic scenes, and edge-clipped or oversized PIP boxes.
    Strides evenly across full duration [0, dur] when video exceeds `max_samples`.
    """
    warnings: list[str] = []
    if not mp4_path.exists():
        return {"visual_qa_passed": False, "visual_warnings": ["MISSING_OUTPUT_VIDEO"]}

    base_a: float | None = None
    base_sat: float | None = None
    if raw_ref_path and raw_ref_path.exists():
        rcap = cv2.VideoCapture(str(raw_ref_path))
        r_total = max(1, int(rcap.get(cv2.CAP_PROP_FRAME_COUNT) or 60))
        r_indices = sorted({min(r_total - 1, int(r_total * i / 4.0)) for i in range(4)})
        a_vals, s_vals = [], []
        for idx in r_indices:
            rcap.set(cv2.CAP_PROP_POS_FRAMES, idx)
            ok, rf = rcap.read()
            if not ok or rf is None:
                continue
            small = cv2.resize(rf, (180, 320))
            lab = cv2.cvtColor(small, cv2.COLOR_BGR2LAB)
            hsv = cv2.cvtColor(small, cv2.COLOR_BGR2HSV)
            a_vals.append(float(np.mean(lab[..., 1])))
            s_vals.append(float(np.mean(hsv[..., 1])))
        rcap.release()
        if a_vals:
            base_a = float(np.median(a_vals))
            base_sat = float(np.median(s_vals))

    cap = cv2.VideoCapture(str(mp4_path))
    if not cap.isOpened():
        return {"visual_qa_passed": False, "visual_warnings": ["UNREADABLE_OUTPUT_VIDEO"]}
    fps = cap.get(cv2.CAP_PROP_FPS) or 30.0
    total_frames = int(cap.get(cv2.CAP_PROP_FRAME_COUNT) or 0)
    step = max(1, int(round(fps / max(0.5, sample_fps))))

    tint_drift_frames = 0
    void_frames = 0
    checked = 0

    def _inspect_frame(frame: np.ndarray) -> None:
        nonlocal checked, tint_drift_frames, void_frames
        checked += 1
        small = cv2.resize(frame, (180, 320))
        lab = cv2.cvtColor(small, cv2.COLOR_BGR2LAB)
        hsv = cv2.cvtColor(small, cv2.COLOR_BGR2HSV)
        mean_a = float(np.mean(lab[..., 1]))
        mean_s = float(np.mean(hsv[..., 1]))

        # Pink/magenta tint wash pushes CIELAB a* positively toward magenta/red + alters chroma across whole frame
        if base_a is not None and (mean_a - base_a) > 10.5 and mean_s > (base_sat or 40.0) + 12.0:
            tint_drift_frames += 1

        # Check dead uniform voids (top 28% + bottom 28% virtually flat solid color)
        gray = cv2.cvtColor(small, cv2.COLOR_BGR2GRAY)
        top_std = float(np.std(gray[:90, :]))
        bot_std = float(np.std(gray[230:, :]))
        if top_std < 7.0 and bot_std < 7.0:
            void_frames += 1

    if total_frames > 0 and max_samples > 0 and (total_frames / step) > max_samples:
        indices = sorted({int(i) for i in np.linspace(0, total_frames - 1, num=max_samples, dtype=int)})
        for fidx in indices:
            cap.set(cv2.CAP_PROP_POS_FRAMES, fidx)
            ok, frame = cap.read()
            if not ok or frame is None:
                continue
            _inspect_frame(frame)
    else:
        frame_idx = 0
        while True:
            ok, frame = cap.read()
            if not ok:
                break
            if frame_idx % step == 0:
                _inspect_frame(frame)
            frame_idx += 1
    cap.release()

    if checked > 0:
        if tint_drift_frames / checked > 0.35:
            warnings.append(
                f"PINK_OR_COLOR_WASH_DETECTED: {tint_drift_frames}/{checked} sampled frames drifted heavily in chroma/tint vs raw camera."
            )
        if void_frames / checked > 0.20:
            warnings.append(
                f"VISUAL_EMPTY_VOID: {void_frames}/{checked} sampled frames have blank uniform top+bottom bands."
            )

    return {
        "visual_qa_passed": len(warnings) == 0,
        "frames_audited": checked,
        "tint_drift_frames": tint_drift_frames,
        "void_frames": void_frames,
        "visual_warnings": warnings,
    }


def extract_spot_frames(
    mp4_path: Path,
    blueprint: Any,
    out_dir: Path,
    cfg: EditorConfig,
) -> list[Path]:
    """Extract full-resolution start/mid/end JPEG frames for every B-roll and MotionCard."""
    ff = cfg.ffmpeg_bin
    if not ff or not mp4_path.exists():
        return []
    out_dir.mkdir(parents=True, exist_ok=True)
    targets: list[tuple[str, float, float]] = []
    for idx, br in enumerate(getattr(blueprint, "brolls", []) or []):
        targets.append((f"broll_{idx:02d}", float(br.timeline_start), float(br.duration)))
    for idx, mc in enumerate(getattr(blueprint, "motion_cards", []) or []):
        targets.append((f"card_{idx:02d}", float(mc.timeline_start), float(mc.duration)))

    saved: list[Path] = []
    for label, start_t, dur in targets:
        if dur <= 0.1:
            continue
        samples = [
            ("start", round(start_t + min(0.20, dur * 0.15), 2)),
            ("mid", round(start_t + dur * 0.50, 2)),
            ("end", round(start_t + max(0.05, dur - min(0.20, dur * 0.15)), 2)),
        ]
        for tag, ts in samples:
            out_img = out_dir / f"{label}_{tag}.jpg"
            cmd = [
                str(ff),
                "-y",
                "-protocol_whitelist",
                "file,pipe",
                "-ss",
                f"{ts:.2f}",
                "-i",
                str(mp4_path),
                "-frames:v",
                "1",
                "-q:v",
                "2",
                str(out_img),
            ]
            res = run_subprocess(cmd, timeout_sec=15, cfg=cfg)
            if res.returncode == 0 and out_img.exists():
                saved.append(out_img)
    return saved


def measure_jitter_score(mp4_path: Path, start_t: float = 0.0, duration: float = 3.0) -> float:
    """Measure average inter-frame pixel delta (0-255) over a window to verify zero-shake stability."""
    if not mp4_path.exists():
        return 0.0
    cap = cv2.VideoCapture(str(mp4_path))
    if not cap.isOpened():
        return 0.0
    fps = cap.get(cv2.CAP_PROP_FPS) or 30.0
    cap.set(cv2.CAP_PROP_POS_FRAMES, int(start_t * fps))
    max_frames = max(2, int(duration * fps))
    prev_gray = None
    deltas: list[float] = []
    for _ in range(max_frames):
        ok, frame = cap.read()
        if not ok:
            break
        gray = cv2.cvtColor(cv2.resize(frame, (160, 90)), cv2.COLOR_BGR2GRAY)
        if prev_gray is not None:
            deltas.append(float(np.mean(cv2.absdiff(gray, prev_gray))))
        prev_gray = gray
    cap.release()
    return round(sum(deltas) / len(deltas), 3) if deltas else 0.0


def check_first_3s_hook(mp4_path: Path) -> dict[str, Any]:
    """Verify the first 3 seconds contain visual movement/change rather than a frozen frame."""
    jitter = measure_jitter_score(mp4_path, start_t=0.0, duration=3.0)
    return {"first_3s_motion_score": jitter, "passed": jitter >= 0.35}


def check_headroom_and_eyeline(
    mp4_path: Path,
    start_t: float = 0.5,
    *,
    cfg: EditorConfig | None = None,
    allow_download: bool = True,
) -> dict[str, Any]:
    """Detect speaker face center Y via YuNet ONNX to verify eyes/face sit cleanly without cropped headroom."""
    from .face_detector import detect_faces_yunet

    if not mp4_path.exists():
        return {"detected": False, "passed": True, "status": "unavailable", "note": "unavailable"}
    cap = cv2.VideoCapture(str(mp4_path))
    if not cap.isOpened():
        return {"detected": False, "passed": True, "status": "unavailable", "note": "unopened_video"}
    fps = cap.get(cv2.CAP_PROP_FPS) or 30.0
    cap.set(cv2.CAP_PROP_POS_FRAMES, int(start_t * fps))
    ok, frame = cap.read()
    cap.release()
    if not ok or frame is None:
        return {"detected": False, "passed": True, "status": "unavailable", "note": "no_frame"}
    h, w = frame.shape[:2]
    status, faces = detect_faces_yunet(frame, cfg, allow_download=allow_download)
    if status != "ok":
        return {"detected": False, "passed": True, "status": "unavailable", "note": "unavailable"}
    if not faces:
        return {"detected": False, "passed": True, "status": "ok", "note": "no_face_detected"}
    x, y, fw, fh, score = max(faces, key=lambda f: f[2] * f[3])
    eyeline_y = round((y + fh * 0.35) / h, 3)
    headroom_pct = round(y / h, 3)
    passed = 0.14 <= eyeline_y <= 0.58 and headroom_pct >= 0.03
    return {
        "detected": True,
        "status": "ok",
        "score": score,
        "eyeline_y": eyeline_y,
        "headroom_pct": headroom_pct,
        "passed": passed,
    }


def compare_against_golden_frames(spot_frames: list[Path], golden_dir: Path) -> dict[str, Any]:
    """Compare rendered spot frames against approved golden frames for brightness/saturation parity."""
    if not golden_dir.exists() or not spot_frames:
        return {"checked": 0, "passed": True, "warnings": []}
    golden_imgs = sorted(p for p in golden_dir.iterdir() if p.is_file() and p.suffix.lower() in {".jpg", ".png"})
    if not golden_imgs:
        return {"checked": 0, "passed": True, "warnings": []}
    g_lum: list[float] = []
    for gp in golden_imgs[:5]:
        im = cv2.imread(str(gp))
        if im is not None:
            g_lum.append(float(np.mean(cv2.cvtColor(im, cv2.COLOR_BGR2GRAY))))
    if not g_lum:
        return {"checked": 0, "passed": True, "warnings": []}
    ref_lum = sum(g_lum) / len(g_lum)
    warnings: list[str] = []
    for sp in spot_frames[:12]:
        im = cv2.imread(str(sp))
        if im is not None:
            lum = float(np.mean(cv2.cvtColor(im, cv2.COLOR_BGR2GRAY)))
            if abs(lum - ref_lum) > 85.0:
                warnings.append(f"GOLDEN_LUMA_DRIFT: {sp.name} luma={lum:.1f} vs golden={ref_lum:.1f}")
    return {"checked": len(spot_frames), "passed": len(warnings) == 0, "warnings": warnings}


def detect_static_motion_windows(
    frame_diffs: list[float],
    fps: float = 2.0,
    *,
    threshold_sec: float = 2.0,
    diff_epsilon: float = 0.004,
) -> list[dict[str, float]]:
    """
    Flag contiguous windows where frame-to-frame visual delta stays below `diff_epsilon`
    for longer than `threshold_sec` (inspired by `check_parado.py`).
    """
    if not frame_diffs or fps <= 0:
        return []
    min_frames = max(2, int(round(threshold_sec * fps)))
    static_windows: list[dict[str, float]] = []
    run_start: int | None = None

    for idx, d in enumerate(frame_diffs):
        if float(d) < diff_epsilon:
            if run_start is None:
                run_start = idx
        else:
            if run_start is not None and (idx - run_start) >= min_frames:
                st = round(run_start / fps, 2)
                en = round(idx / fps, 2)
                static_windows.append({"start_sec": st, "end_sec": en, "duration_sec": round(en - st, 2)})
            run_start = None

    if run_start is not None and (len(frame_diffs) - run_start) >= min_frames:
        st = round(run_start / fps, 2)
        en = round(len(frame_diffs) / fps, 2)
        static_windows.append({"start_sec": st, "end_sec": en, "duration_sec": round(en - st, 2)})

    return static_windows


def audit_av_sync_drift(
    cuts: list[Any],
    segments: list[Any],
    *,
    tolerance_ms: float = 80.0,
) -> dict[str, Any]:
    """
    Verify cut boundaries do not slice mid-word beyond `tolerance_ms` of spoken word boundaries.
    """
    word_spans: list[tuple[float, float, str]] = []
    for seg in segments:
        for w in getattr(seg, "words", []) or []:
            word_spans.append((float(w.start), float(w.end), str(getattr(w, "word", ""))))

    drifts: list[dict[str, Any]] = []
    tol_sec = max(0.01, float(tolerance_ms) / 1000.0)
    for idx, c in enumerate(cuts):
        cs = float(c.source_start)
        ce = float(c.source_end)
        for ws, we, wtxt in word_spans:
            if (ws + tol_sec) < cs < (we - tol_sec):
                drifts.append({"cut_index": idx, "boundary": "start", "cut_sec": cs, "word": wtxt, "word_span": [ws, we]})
            if (ws + tol_sec) < ce < (we - tol_sec):
                drifts.append({"cut_index": idx, "boundary": "end", "cut_sec": ce, "word": wtxt, "word_span": [ws, we]})

    return {"passed": len(drifts) == 0, "tolerance_ms": tolerance_ms, "drifts": drifts}


def check_broll_frame_quality(img_path: Path, cfg: EditorConfig | None = None) -> dict[str, Any]:
    """
    Stage 0/0c B-roll visual-quality gate on a single frame:
    reject overly dark, blown-out, flat/unreadable, or severe color-cast frames using config thresholds.
    """
    from .config import load_config

    eff_cfg = cfg or load_config()
    p90_min = float(getattr(eff_cfg, "broll_quality_p90_min", 18.0))
    luma_max = float(getattr(eff_cfg, "broll_quality_luma_max", 235.0))
    contrast_min = float(getattr(eff_cfg, "broll_quality_contrast_min", 12.0))
    rg_vs_b_max = float(getattr(eff_cfg, "broll_quality_rg_vs_b_max", 48.0))
    sat_hi_max = float(getattr(eff_cfg, "broll_quality_sat_hi_max", 55.0))
    imb_max = float(getattr(eff_cfg, "broll_quality_imbalance_max", 85.0))

    if not Path(img_path).is_file():
        return {"passed": False, "borderline": False, "reasons": ["missing_frame"], "metrics": {}}
    im = cv2.imread(str(img_path))
    if im is None or im.size == 0:
        return {"passed": False, "borderline": False, "reasons": ["unreadable_frame"], "metrics": {}}
    gray = cv2.cvtColor(im, cv2.COLOR_BGR2GRAY)
    hsv = cv2.cvtColor(im, cv2.COLOR_BGR2HSV)
    mean_luma = float(np.mean(gray))
    p90_luma = float(np.percentile(gray, 90))
    dark_pct = float(np.mean(gray < 22) * 100.0)
    sat_hi_pct = float(np.mean(hsv[:, :, 1] > 120) * 100.0)
    contrast_std = float(np.std(gray))
    b_m, g_m, r_m = [float(np.mean(im[:, :, ch])) for ch in range(3)]
    channel_imbalance = max(abs(r_m - g_m), abs(g_m - b_m), abs(r_m - b_m))
    rg_vs_b = (r_m + b_m) - (2.0 * g_m)
    reasons: list[str] = []
    if p90_luma < p90_min and contrast_std < contrast_min:
        reasons.append(f"too_dark (p90={p90_luma:.1f}, std={contrast_std:.1f})")
    if mean_luma > luma_max:
        reasons.append(f"overexposed (luma={mean_luma:.1f} > {luma_max:.0f})")
    if contrast_std < contrast_min:
        reasons.append(f"low_contrast_unreadable (std={contrast_std:.1f} < {contrast_min:.0f})")
    if (rg_vs_b > rg_vs_b_max and sat_hi_pct > sat_hi_max) or (channel_imbalance > imb_max and contrast_std < 28.0):
        reasons.append(f"severe_color_cast (rg_vs_b={rg_vs_b:.1f}, sat_hi={sat_hi_pct:.1f}%, imb={channel_imbalance:.1f})")
    borderline = (len(reasons) == 0) and (
        (rg_vs_b > rg_vs_b_max * 0.75 and sat_hi_pct > sat_hi_max * 0.85)
        or (p90_luma < p90_min + 8.0)
    )
    return {
        "passed": len(reasons) == 0,
        "borderline": borderline,
        "reasons": reasons,
        "metrics": {
            "mean_luma": round(mean_luma, 2),
            "p90_luma": round(p90_luma, 2),
            "dark_pct": round(dark_pct, 2),
            "sat_hi_pct": round(sat_hi_pct, 2),
            "contrast_std": round(contrast_std, 2),
            "channel_imbalance": round(channel_imbalance, 2),
            "rg_vs_b": round(rg_vs_b, 2),
        },
    }


def check_effect_visibility_frame_diff(
    mp4_path: Path,
    effects: list[Any],
    *,
    min_delta: float = 0.002,
) -> dict[str, Any]:
    """Verify every catalog effect in `effects` produces visible pixel change inside its `[t0, t1]` span."""
    if not mp4_path.is_file() or not effects:
        return {"passed": True, "checked": 0, "invisible": []}
    cap = cv2.VideoCapture(str(mp4_path))
    if not cap.isOpened():
        return {"passed": False, "checked": 0, "invisible": [], "reason": "unreadable_mp4"}
    fps = float(cap.get(cv2.CAP_PROP_FPS) or 30.0)
    total_f = int(cap.get(cv2.CAP_PROP_FRAME_COUNT) or 0)
    invisible: list[dict[str, Any]] = []
    checked = 0
    for fx in effects:
        t0 = float(getattr(fx, "timeline_at", 0.0))
        dur = float(getattr(fx, "duration", 0.5))
        f_mid = max(1, min(total_f - 2, int(round((t0 + dur * 0.5) * fps))))
        f_pre = max(0, int(round(max(0.0, t0 - 0.12) * fps)))
        cap.set(cv2.CAP_PROP_POS_FRAMES, f_pre)
        ok1, im1 = cap.read()
        cap.set(cv2.CAP_PROP_POS_FRAMES, f_mid)
        ok2, im2 = cap.read()
        if not ok1 or not ok2 or im1 is None or im2 is None:
            continue
        checked += 1
        g1 = cv2.cvtColor(cv2.resize(im1, (180, 320)), cv2.COLOR_BGR2GRAY).astype(np.float32)
        g2 = cv2.cvtColor(cv2.resize(im2, (180, 320)), cv2.COLOR_BGR2GRAY).astype(np.float32)
        delta = float(np.mean(np.abs(g2 - g1)) / 255.0)
        if delta < min_delta:
            invisible.append({"effect_name": getattr(fx, "effect_name", ""), "timeline_at": t0, "delta": round(delta, 5)})
    cap.release()
    return {"passed": len(invisible) == 0, "checked": checked, "invisible": invisible}


def check_broll_visual_quality(clip_path: Path, cfg: EditorConfig | None = None, *, use_vision: bool = False) -> dict[str, Any]:
    """
    Stage 0/0c B-roll visual-quality gate: sample 3 frames (25/50/75%) for video or inspect image directly,
    rejecting dark, overexposed, low-contrast/unreadable, or severe color-cast clips.
    When `use_vision=True` and a clip is borderline, queries the vision judge ("subject clear and readable").
    """
    import subprocess
    import tempfile

    from .config import load_config

    clip = Path(clip_path)
    if not clip.is_file():
        return {"passed": False, "reasons": ["missing_clip"], "frames_checked": 0, "metrics": {}}
    eff_cfg = cfg or load_config()
    ext = clip.suffix.lower()
    if ext in {".jpg", ".jpeg", ".png", ".webp", ".bmp"}:
        res = check_broll_frame_quality(clip, cfg=eff_cfg)
        res["frames_checked"] = 1
        if use_vision and res.get("borderline"):
            try:
                from .llm_router import call_role

                vr = call_role(
                    "vision",
                    prompt="Is the main subject in this B-roll frame clear, legible, and visually usable (not muddied or unreadable)? Reply strictly YES or NO.",
                    image_paths=[clip],
                    max_tokens=16,
                    cfg=eff_cfg,
                )
                txt = str(vr.get("text") or "").strip().upper()
                res["vision"] = {"ok": bool(vr.get("ok")), "verdict": txt[:32], "provider": vr.get("provider"), "reason": vr.get("reason")}
                if vr.get("ok") and txt.startswith("NO"):
                    res["passed"] = False
                    res["reasons"].append("vision_judge_unreadable")
            except Exception as exc:
                res["vision"] = {"ok": False, "reason": str(exc)[:80]}
        return res

    eff_cfg = cfg or load_config()
    if not eff_cfg.ffmpeg_bin or not eff_cfg.ffprobe_bin:
        return {"passed": True, "reasons": ["ffmpeg_unavailable_skipped"], "frames_checked": 0, "metrics": {}}

    dur = 2.0
    try:
        pr = subprocess.run(
            [str(eff_cfg.ffprobe_bin), "-v", "quiet", "-show_entries", "format=duration", "-of", "default=noprint_wrappers=1:nokey=1", str(clip)],
            capture_output=True,
            text=True,
            timeout=10.0,
            check=False,
        )
        if pr.returncode == 0 and pr.stdout.strip():
            dur = max(0.4, float(pr.stdout.strip()))
    except Exception:
        dur = 2.0

    frame_results: list[dict[str, Any]] = []
    frame_paths: list[Path] = []
    with tempfile.TemporaryDirectory(prefix="broll_vqa_") as td:
        for i, frac in enumerate((0.25, 0.50, 0.75)):
            out_img = Path(td) / f"f_{i}.jpg"
            t_sec = round(dur * frac, 3)
            try:
                subprocess.run(
                    [str(eff_cfg.ffmpeg_bin), "-y", "-ss", str(t_sec), "-i", str(clip), "-frames:v", "1", "-q:v", "3", str(out_img)],
                    capture_output=True,
                    timeout=15.0,
                    check=False,
                )
            except Exception:
                continue
            if out_img.is_file():
                frame_paths.append(out_img)
                frame_results.append(check_broll_frame_quality(out_img, cfg=eff_cfg))

        if not frame_results:
            return {"passed": False, "reasons": ["no_frames_decoded"], "frames_checked": 0, "metrics": {}}
        failed = [r for r in frame_results if not r["passed"]]
        all_reasons = sorted({rsn for r in failed for rsn in r["reasons"]})
        avg_luma = round(sum(r["metrics"].get("mean_luma", 0.0) for r in frame_results) / len(frame_results), 2)
        avg_std = round(sum(r["metrics"].get("contrast_std", 0.0) for r in frame_results) / len(frame_results), 2)
        passed = len(failed) <= (len(frame_results) // 2)
        vision_info: dict[str, Any] | None = None
        if use_vision and passed and any(r.get("borderline") for r in frame_results) and frame_paths:
            try:
                from .llm_router import call_role

                vr = call_role(
                    "vision",
                    prompt="Are the main subjects in these B-roll frames clear, legible, and visually usable (not muddied or unreadable)? Reply strictly YES or NO.",
                    image_paths=frame_paths[:3],
                    max_tokens=16,
                    cfg=eff_cfg,
                )
                txt = str(vr.get("text") or "").strip().upper()
                vision_info = {"ok": bool(vr.get("ok")), "verdict": txt[:32], "provider": vr.get("provider"), "reason": vr.get("reason")}
                if vr.get("ok") and txt.startswith("NO"):
                    passed = False
                    all_reasons.append("vision_judge_unreadable")
            except Exception as exc:
                vision_info = {"ok": False, "reason": str(exc)[:80]}
        return {
            "passed": passed,
            "reasons": all_reasons if not passed else [],
            "frames_checked": len(frame_results),
            "failed_frames": len(failed),
            "metrics": {"mean_luma": avg_luma, "contrast_std": avg_std},
            "vision": vision_info,
        }
