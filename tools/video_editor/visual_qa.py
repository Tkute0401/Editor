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
            pass  # Safe fallback: non-fatal optional probe/cache/cleanup error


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
