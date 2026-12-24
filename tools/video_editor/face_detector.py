"""MIT-licensed YuNet ONNX face detector via onnxruntime (replaces cv2.CascadeClassifier)."""

from __future__ import annotations

import os
import threading
import urllib.request
from pathlib import Path
from typing import Any

import cv2
import numpy as np

from .config import EditorConfig, load_config, replace_with_retry, urlopen_https

YUNET_ONNX_URL = (
    "https://github.com/opencv/opencv_zoo/raw/main/models/face_detection_yunet/face_detection_yunet_2023mar.onnx"
)
YUNET_FILENAME = "face_detection_yunet_2023mar.onnx"
YUNET_LICENSE = "MIT"

_SESSION_LOCK = threading.Lock()
_SESSION_CACHE: dict[str, Any] = {}


def yunet_model_path(cfg: EditorConfig | None = None) -> Path:
    cfg = cfg or load_config()
    return cfg.storage_root / "models" / "yunet" / YUNET_FILENAME


def ensure_yunet_model(cfg: EditorConfig | None = None, *, allow_download: bool = True) -> Path | None:
    """Return path to cached YuNet ONNX model, downloading it via verified HTTPS if permitted."""
    cfg = cfg or load_config()
    dst = yunet_model_path(cfg)
    if dst.is_file() and dst.stat().st_size > 10_000:
        return dst
    if not allow_download or os.environ.get("LOCAL_ONLY", "").strip().lower() in {"1", "true", "yes", "on"}:
        return None
    try:
        dst.parent.mkdir(parents=True, exist_ok=True)
        req = urllib.request.Request(YUNET_ONNX_URL, headers={"User-Agent": "DigitalSupremacyVideoEditor/1.0"})
        with urlopen_https(req, timeout=25.0) as resp:
            data = resp.read()
        if not data or len(data) < 10_000:
            return None
        tmp = dst.with_suffix(".onnx.tmp")
        tmp.write_bytes(data)
        replace_with_retry(tmp, dst)
        return dst
    except Exception:
        return None


def _get_session(model_path: Path) -> Any | None:
    key = str(model_path.resolve())
    with _SESSION_LOCK:
        if key in _SESSION_CACHE:
            return _SESSION_CACHE[key]
        try:
            import onnxruntime as ort  # type: ignore

            sess = ort.InferenceSession(key, providers=["CPUExecutionProvider"])
            _SESSION_CACHE[key] = sess
            return sess
        except Exception:
            return None


def _nms(boxes: list[list[float]], scores: list[float], iou_thresh: float = 0.35) -> list[int]:
    if not boxes:
        return []
    arr = np.array(boxes, dtype=np.float32)
    x1 = arr[:, 0]
    y1 = arr[:, 1]
    x2 = arr[:, 0] + arr[:, 2]
    y2 = arr[:, 1] + arr[:, 3]
    areas = np.maximum(0.0, arr[:, 2]) * np.maximum(0.0, arr[:, 3])
    order = np.argsort(np.array(scores, dtype=np.float32))[::-1]
    keep: list[int] = []
    while order.size > 0:
        i = int(order[0])
        keep.append(i)
        if order.size == 1:
            break
        xx1 = np.maximum(x1[i], x1[order[1:]])
        yy1 = np.maximum(y1[i], y1[order[1:]])
        xx2 = np.minimum(x2[i], x2[order[1:]])
        yy2 = np.minimum(y2[i], y2[order[1:]])
        inter = np.maximum(0.0, xx2 - xx1) * np.maximum(0.0, yy2 - yy1)
        union = areas[i] + areas[order[1:]] - inter
        iou = np.where(union > 0, inter / union, 0.0)
        order = order[1:][iou <= iou_thresh]
    return keep


def detect_faces_yunet(
    bgr: np.ndarray,
    cfg: EditorConfig | None = None,
    *,
    score_threshold: float = 0.60,
    allow_download: bool = True,
) -> tuple[str, list[tuple[int, int, int, int, float]]]:
    """
    Detect faces in a BGR image using MIT-licensed YuNet ONNX via onnxruntime.
    Returns (status, [(x, y, w, h, score), ...]) where status is 'ok' or 'unavailable'.
    """
    if bgr is None or bgr.size == 0:
        return "unavailable", []
    model_path = ensure_yunet_model(cfg, allow_download=allow_download)
    if model_path is None:
        return "unavailable", []
    sess = _get_session(model_path)
    if sess is None:
        return "unavailable", []

    h, w = bgr.shape[:2]
    if h <= 0 or w <= 0:
        return "unavailable", []

    target = 640
    scale = min(target / float(w), target / float(h))
    nw = max(1, int(round(w * scale)))
    nh = max(1, int(round(h * scale)))
    resized = cv2.resize(bgr, (nw, nh), interpolation=cv2.INTER_LINEAR)
    canvas = np.zeros((target, target, 3), dtype=np.uint8)
    canvas[:nh, :nw] = resized
    inp = canvas.transpose(2, 0, 1)[None, ...].astype(np.float32)

    try:
        outs = sess.run(None, {sess.get_inputs()[0].name: inp})
        out_map = dict(zip([o.name for o in sess.get_outputs()], outs, strict=False))
    except Exception:
        return "unavailable", []

    boxes: list[list[float]] = []
    scores: list[float] = []
    for stride in (8, 16, 32):
        cls_v = np.clip(out_map[f"cls_{stride}"][0, :, 0], 0.0, 1.0)
        obj_v = np.clip(out_map[f"obj_{stride}"][0, :, 0], 0.0, 1.0)
        sc = np.sqrt(cls_v * obj_v)
        mask = sc >= score_threshold
        if not np.any(mask):
            continue
        cols = target // stride
        gy, gx = np.mgrid[0:cols, 0:cols]
        gx_m = gx.ravel()[mask]
        gy_m = gy.ravel()[mask]
        bb = out_map[f"bbox_{stride}"][0][mask]
        cx = (gx_m + bb[:, 0]) * stride / scale
        cy = (gy_m + bb[:, 1]) * stride / scale
        bw = np.exp(bb[:, 2]) * stride / scale
        bh = np.exp(bb[:, 3]) * stride / scale
        sc_m = sc[mask]
        for idx in range(len(cx)):
            bx = max(0.0, float(cx[idx] - bw[idx] * 0.5))
            by = max(0.0, float(cy[idx] - bh[idx] * 0.5))
            boxes.append([bx, by, float(bw[idx]), float(bh[idx])])
            scores.append(float(sc_m[idx]))

    keep = _nms(boxes, scores)
    detections = [
        (int(round(boxes[i][0])), int(round(boxes[i][1])), int(round(boxes[i][2])), int(round(boxes[i][3])), round(scores[i], 4))
        for i in keep
    ]
    return "ok", detections


def expand_protected_face_box(
    fx: float,
    fy: float,
    fw: float,
    fh: float,
    frame_w: int,
    frame_h: int,
    *,
    margin_px: float = 36.0,
    down_frac: float = 0.25,
) -> tuple[float, float, float, float]:
    """
    Compute protected face bounding box:
    detected face box expanded 10% left/right, 8% up, `down_frac` down (default 25%),
    plus `margin_px` scaled to frame height (1920p reference).
    """
    scale = float(max(frame_w, frame_h)) / 1920.0 if max(frame_w, frame_h) > 0 else 1.0
    eff_margin = float(margin_px) * scale
    px1 = max(0.0, float(fx) - 0.10 * float(fw) - eff_margin)
    py1 = max(0.0, float(fy) - 0.08 * float(fh) - eff_margin)
    px2 = min(float(frame_w), float(fx) + float(fw) + 0.10 * float(fw) + eff_margin)
    py2 = min(float(frame_h), float(fy) + float(fh) + float(down_frac) * float(fh) + eff_margin)
    return (round(px1, 2), round(py1, 2), round(px2, 2), round(py2, 2))


def track_video_faces_yunet(
    video_path: Path,
    cfg: EditorConfig | None = None,
    *,
    sample_interval_sec: float = 0.2,
    carry_max_sec: float = 1.0,
    score_threshold: float = 0.55,
    allow_download: bool = True,
    cache_path: Path | None = None,
) -> dict[str, Any]:
    """
    Sample `video_path` every `sample_interval_sec` (default 0.2s) with YuNet ONNX, linearly
    interpolate across <=1.0s gaps between detections, carry forward for up to `carry_max_sec` (1.0s),
    and report raw detection coverage %. Never treats missing detections as clear.
    """
    import json
    from .config import atomic_write_text

    cfg = cfg or load_config()
    if not video_path.is_file():
        return {"available": False, "reason": "video_missing", "samples": [], "coverage_pct": 0.0}

    st = video_path.stat()
    sig = f"{video_path.name}:{st.st_size}:{int(st.st_mtime)}:{sample_interval_sec:.3f}:{score_threshold:.2f}"
    if cache_path and cache_path.is_file():
        try:
            cached = json.loads(cache_path.read_text(encoding="utf-8"))
            if cached.get("sig") == sig and cached.get("samples"):
                return cached
        except (OSError, json.JSONDecodeError, ValueError):
            pass  # Face-track cache invalid; recompute from video

    model_path = ensure_yunet_model(cfg, allow_download=allow_download)
    if model_path is None or _get_session(model_path) is None:
        return {"available": False, "reason": "yunet_unavailable", "samples": [], "coverage_pct": 0.0}

    cap = cv2.VideoCapture(str(video_path))
    if not cap.isOpened():
        return {"available": False, "reason": "video_open_failed", "samples": [], "coverage_pct": 0.0}

    fps = cap.get(cv2.CAP_PROP_FPS) or 30.0
    total_frames = int(cap.get(cv2.CAP_PROP_FRAME_COUNT) or 0)
    w = int(cap.get(cv2.CAP_PROP_FRAME_WIDTH) or 0)
    h = int(cap.get(cv2.CAP_PROP_FRAME_HEIGHT) or 0)
    dur = total_frames / fps if (total_frames > 0 and fps > 0) else 0.0
    if dur <= 0.0 or w <= 0 or h <= 0:
        cap.release()
        return {"available": False, "reason": "empty_video", "samples": [], "coverage_pct": 0.0}

    step = max(0.05, float(sample_interval_sec))
    times: list[float] = []
    cur_t = 0.0
    while cur_t <= dur + 1e-6:
        times.append(round(min(dur - 0.001, cur_t), 3))
        cur_t += step
    if not times:
        times = [0.0]

    raw_samples: list[dict[str, Any]] = []
    frame_idx = 0
    target_frames = [min(max(0, total_frames - 1), int(round(t * fps))) for t in times]
    pos_ptr = 0
    detected_cnt = 0

    while pos_ptr < len(target_frames):
        wanted = target_frames[pos_ptr]
        # Advance sequentially when close, seek directly when > 15 frames ahead
        if wanted - frame_idx > 15:
            cap.set(cv2.CAP_PROP_POS_FRAMES, wanted)
            frame_idx = wanted
        ok, frame = False, None
        while frame_idx <= wanted:
            ok, frame = cap.read()
            frame_idx += 1
            if not ok:
                break
        if not ok or frame is None:
            while pos_ptr < len(target_frames):
                raw_samples.append({"t": times[pos_ptr], "box": None, "score": 0.0, "status": "missing"})
                pos_ptr += 1
            break

        status_y, dets = detect_faces_yunet(frame, cfg, score_threshold=score_threshold, allow_download=False)
        best_box: list[float] | None = None
        best_score = 0.0
        if status_y == "ok" and dets:
            # Prefer largest area weighted with confidence
            chosen = max(dets, key=lambda d: (d[2] * d[3]) * max(0.2, d[4]))
            best_box = [float(chosen[0]), float(chosen[1]), float(chosen[2]), float(chosen[3])]
            best_score = float(chosen[4])
            detected_cnt += 1

        while pos_ptr < len(target_frames) and target_frames[pos_ptr] == wanted:
            raw_samples.append(
                {
                    "t": times[pos_ptr],
                    "box": best_box,
                    "score": round(best_score, 4),
                    "status": "detected" if best_box is not None else "missing",
                }
            )
            pos_ptr += 1
    cap.release()

    # Interpolate between detections separated by <= carry_max_sec; carry tail forward up to carry_max_sec
    det_indices = [i for i, s in enumerate(raw_samples) if s["box"] is not None]
    for k in range(len(det_indices) - 1):
        i0, i1 = det_indices[k], det_indices[k + 1]
        gap = raw_samples[i1]["t"] - raw_samples[i0]["t"]
        if i1 - i0 > 1 and gap <= carry_max_sec + 1e-6:
            b0 = raw_samples[i0]["box"]
            b1 = raw_samples[i1]["box"]
            for j in range(i0 + 1, i1):
                alpha = (raw_samples[j]["t"] - raw_samples[i0]["t"]) / max(1e-6, gap)
                raw_samples[j]["box"] = [round(b0[d] + alpha * (b1[d] - b0[d]), 2) for d in range(4)]
                raw_samples[j]["status"] = "interpolated"

    last_box: list[float] | None = None
    last_det_t = -999.0
    carried_cnt = 0
    missing_cnt = 0
    for s in raw_samples:
        if s["status"] == "detected":
            last_box = list(s["box"])
            last_det_t = float(s["t"])
        elif s["status"] == "interpolated":
            continue
        elif last_box is not None and (float(s["t"]) - last_det_t) <= carry_max_sec + 1e-6:
            s["box"] = list(last_box)
            s["status"] = "carried"
            carried_cnt += 1
        else:
            s["box"] = None
            s["status"] = "missing"
            missing_cnt += 1

    total_n = max(1, len(raw_samples))
    result: dict[str, Any] = {
        "sig": sig,
        "available": True,
        "width": w,
        "height": h,
        "duration_sec": round(dur, 3),
        "sample_interval_sec": round(step, 3),
        "carry_max_sec": float(carry_max_sec),
        "total_samples": len(raw_samples),
        "detected_samples": detected_cnt,
        "carried_samples": carried_cnt,
        "missing_samples": missing_cnt,
        "coverage_pct": round(100.0 * detected_cnt / float(total_n), 2),
        "usable_coverage_pct": round(100.0 * (total_n - missing_cnt) / float(total_n), 2),
        "samples": raw_samples,
    }
    if cache_path:
        try:
            atomic_write_text(cache_path, json.dumps(result, indent=2))
        except OSError:
            pass  # Face-track cache write is best-effort; next run rebuilds it
    return result


def sample_raw_face_at(track: dict[str, Any], t_src: float) -> dict[str, Any]:
    """Linearly interpolate tracked face box from `track` at source timestamp `t_src` (respects 1.0s missing limit)."""
    samples = track.get("samples") or []
    if not samples:
        return {"status": "missing", "box": None}
    if t_src <= float(samples[0]["t"]):
        return {"status": samples[0]["status"], "box": samples[0]["box"]}
    if t_src >= float(samples[-1]["t"]):
        return {"status": samples[-1]["status"], "box": samples[-1]["box"]}
    lo, hi = 0, len(samples) - 1
    while hi - lo > 1:
        mid = (lo + hi) // 2
        if float(samples[mid]["t"]) <= t_src:
            lo = mid
        else:
            hi = mid
    s0, s1 = samples[lo], samples[hi]
    if s0["box"] is None or s1["box"] is None:
        if s0["box"] is not None and (t_src - float(s0["t"])) <= 0.25:
            return {"status": s0["status"], "box": list(s0["box"])}
        return {"status": "missing", "box": None}
    dt = max(1e-6, float(s1["t"]) - float(s0["t"]))
    alpha = (t_src - float(s0["t"])) / dt
    b0, b1 = s0["box"], s1["box"]
    interp = [round(b0[d] + alpha * (b1[d] - b0[d]), 2) for d in range(4)]
    st = "detected" if (s0["status"] == "detected" and s1["status"] == "detected") else s0["status"]
    return {"status": st, "box": interp}
