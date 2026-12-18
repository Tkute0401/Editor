"""Local CPU ONNX vision helpers: CLIP ViT-B/32 B-roll scoring and Depth Anything V2 SMALL 2.5D parallax."""

from __future__ import annotations

import hashlib
import subprocess
import threading
import time
from pathlib import Path
from typing import Any

import cv2
import numpy as np
from PIL import Image

from .config import EditorConfig, load_config, replace_with_retry

_SESSION_LOCK = threading.Lock()
_CLIP_CACHE: dict[str, tuple[Any, Any, Any]] = {}
_DEPTH_CACHE: dict[str, Any] = {}

CLIP_MEAN = np.array([0.48145466, 0.4578275, 0.40821073], dtype=np.float32)
CLIP_STD = np.array([0.26862954, 0.26130258, 0.27577711], dtype=np.float32)
IMAGENET_MEAN = np.array([0.485, 0.456, 0.406], dtype=np.float32)
IMAGENET_STD = np.array([0.229, 0.224, 0.225], dtype=np.float32)


def _find_clip_paths(cfg: EditorConfig) -> tuple[Path, Path, Path] | None:
    clip_dir = cfg.storage_root / "models" / "clip"
    if not clip_dir.is_dir():
        return None
    vis = next(
        (clip_dir / n for n in ("vision_model_int8.onnx", "vision_model.onnx", "visual.onnx") if (clip_dir / n).is_file()),
        None,
    )
    txt = next(
        (clip_dir / n for n in ("text_model_int8.onnx", "text_model.onnx", "textual.onnx") if (clip_dir / n).is_file()),
        None,
    )
    tok = clip_dir / "tokenizer.json"
    if vis is None or txt is None or not tok.is_file():
        return None
    total_mb = (vis.stat().st_size + txt.stat().st_size + tok.stat().st_size) / (1024 * 1024)
    if total_mb > 600.0:
        return None
    return vis, txt, tok


def _find_depth_path(cfg: EditorConfig) -> Path | None:
    depth_dir = cfg.storage_root / "models" / "depth"
    if not depth_dir.is_dir():
        return None
    for name in ("depth_anything_v2_small.onnx", "model.onnx", "depth_small.onnx"):
        cand = depth_dir / name
        if cand.is_file() and cand.stat().st_size <= 600 * 1024 * 1024:
            return cand
    return None


def clip_models_ready(cfg: EditorConfig | None = None) -> bool:
    cfg = cfg or load_config()
    return _find_clip_paths(cfg) is not None


def depth_model_ready(cfg: EditorConfig | None = None) -> bool:
    cfg = cfg or load_config()
    return _find_depth_path(cfg) is not None


def _get_clip_bundle(cfg: EditorConfig) -> tuple[Any, Any, Any] | None:
    paths = _find_clip_paths(cfg)
    if paths is None:
        return None
    vis_p, txt_p, tok_p = paths
    key = f"{vis_p}|{txt_p}|{tok_p}"
    with _SESSION_LOCK:
        if key in _CLIP_CACHE:
            return _CLIP_CACHE[key]
        import onnxruntime as ort  # type: ignore
        from tokenizers import Tokenizer  # type: ignore

        opts = ort.SessionOptions()
        opts.intra_op_num_threads = max(1, min(4, cfg.whisper_cpu_threads))
        vis_sess = ort.InferenceSession(str(vis_p), sess_options=opts, providers=["CPUExecutionProvider"])
        txt_sess = ort.InferenceSession(str(txt_p), sess_options=opts, providers=["CPUExecutionProvider"])
        tokenizer = Tokenizer.from_file(str(tok_p))
        _CLIP_CACHE[key] = (vis_sess, txt_sess, tokenizer)
        return _CLIP_CACHE[key]


def _get_depth_session(cfg: EditorConfig) -> Any | None:
    d_path = _find_depth_path(cfg)
    if d_path is None:
        return None
    key = str(d_path)
    with _SESSION_LOCK:
        if key in _DEPTH_CACHE:
            return _DEPTH_CACHE[key]
        import onnxruntime as ort  # type: ignore

        opts = ort.SessionOptions()
        opts.intra_op_num_threads = max(1, min(4, cfg.whisper_cpu_threads))
        sess = ort.InferenceSession(str(d_path), sess_options=opts, providers=["CPUExecutionProvider"])
        _DEPTH_CACHE[key] = sess
        return sess


def _preprocess_clip_image(img_path: Path) -> np.ndarray:
    with Image.open(img_path) as im:
        rgb = im.convert("RGB")
        # Resize preserving short edge to 224 then center crop 224x224
        w, h = rgb.size
        scale = 224.0 / max(1, min(w, h))
        nw, nh = max(224, int(round(w * scale))), max(224, int(round(h * scale)))
        resized = rgb.resize((nw, nh), Image.Resampling.BICUBIC)
        left = (nw - 224) // 2
        top = (nh - 224) // 2
        cropped = resized.crop((left, top, left + 224, top + 224))
    arr = np.asarray(cropped, dtype=np.float32) / 255.0
    norm = (arr - CLIP_MEAN) / CLIP_STD
    return np.transpose(norm, (2, 0, 1))


def _cosine_to_five_scale(cos_sim: float) -> float:
    """Calibrate CLIP ViT-B/32 cosine similarity (~0.14 unrelated .. ~0.30 strong) to 1.0..5.0."""
    anchors = ((0.14, 1.0), (0.18, 2.0), (0.21, 3.0), (0.24, 4.0), (0.29, 5.0))
    if cos_sim <= anchors[0][0]:
        return 1.0
    if cos_sim >= anchors[-1][0]:
        return 5.0
    for idx in range(len(anchors) - 1):
        x0, y0 = anchors[idx]
        x1, y1 = anchors[idx + 1]
        if x0 <= cos_sim <= x1:
            t = (cos_sim - x0) / max(1e-6, x1 - x0)
            return round(y0 + t * (y1 - y0), 3)
    return 3.0


def score_frames_with_clip(
    queries_or_text: str | list[str],
    frame_paths: list[Path],
    cfg: EditorConfig | None = None,
) -> dict[str, Any] | None:
    """
    Score candidate frames locally with CLIP ViT-B/32 ONNX.
    Returns {score, max_cosine, sec_per_image, images_scored, query_scores} or None if unavailable.
    """
    cfg = cfg or load_config()
    bundle = _get_clip_bundle(cfg)
    if bundle is None:
        return None
    valid_frames = [p for p in frame_paths if p.is_file()]
    if not valid_frames:
        return None

    queries = [queries_or_text] if isinstance(queries_or_text, str) else [str(q).strip() for q in queries_or_text if str(q).strip()]
    queries = queries[:6]
    if not queries:
        return None

    vis_sess, txt_sess, tokenizer = bundle
    vis_in_name = vis_sess.get_inputs()[0].name
    txt_in_name = txt_sess.get_inputs()[0].name

    t0 = time.perf_counter()
    batch_imgs = np.stack([_preprocess_clip_image(p) for p in valid_frames[:3]], axis=0).astype(np.float32)
    img_embeds = vis_sess.run(None, {vis_in_name: batch_imgs})[0]
    img_norms = np.linalg.norm(img_embeds, axis=-1, keepdims=True)
    img_embeds = img_embeds / np.maximum(img_norms, 1e-8)

    img_dt = time.perf_counter() - t0
    n_imgs = len(batch_imgs)

    query_scores: dict[str, float] = {}
    for q in queries:
        ids = tokenizer.encode(q[:300]).ids[:77]
        if not ids:
            continue
        input_ids = np.array([ids], dtype=np.int64)
        txt_embed = txt_sess.run(None, {txt_in_name: input_ids})[0]
        txt_embed = txt_embed / np.maximum(np.linalg.norm(txt_embed, axis=-1, keepdims=True), 1e-8)
        sims = (img_embeds @ txt_embed.T).reshape(-1)
        query_scores[q] = round(float(np.mean(sims)), 4)

    if not query_scores:
        return None
    best_cos = max(query_scores.values())
    return {
        "score": _cosine_to_five_scale(best_cos),
        "max_cosine": round(best_cos, 4),
        "sec_per_image": round(img_dt / max(1, n_imgs), 4),
        "images_scored": n_imgs,
        "query_scores": query_scores,
    }


def estimate_depth_map(
    still_path: Path,
    cfg: EditorConfig | None = None,
    *,
    max_side: int = 518,
    use_cache: bool = True,
) -> dict[str, Any] | None:
    """
    Compute ONE normalized [0..1] depth map for `still_path` using Depth Anything V2 SMALL ONNX.
    Higher values (1.0) indicate nearer foreground; 0.0 indicates farthest background.
    """
    cfg = cfg or load_config()
    if not still_path.is_file():
        return None
    sess = _get_depth_session(cfg)
    if sess is None:
        return None

    file_bytes = still_path.read_bytes()
    f_hash = hashlib.sha256(file_bytes).hexdigest()[:16]
    cache_dir = cfg.temp_root / "depth_cache"
    cache_path = cache_dir / f"{f_hash}_{max_side}.npy"
    if use_cache and cache_path.is_file():
        try:
            cached = np.load(cache_path)
            if isinstance(cached, np.ndarray) and cached.ndim == 2:
                return {"depth": cached.astype(np.float32), "elapsed_sec": 0.0, "cached": True}
        except Exception:
            pass  # Safe fallback: non-fatal optional probe/cache/cleanup error

    with Image.open(still_path) as im:
        rgb = im.convert("RGB")
        orig_w, orig_h = rgb.size
        scale = min(1.0, float(max_side) / max(1, max(orig_w, orig_h)))
        # Depth Anything V2 requires dims divisible by 14
        inf_w = max(224, int(round((orig_w * scale) / 14.0)) * 14)
        inf_h = max(224, int(round((orig_h * scale) / 14.0)) * 14)
        resized = rgb.resize((inf_w, inf_h), Image.Resampling.BICUBIC)

    arr = np.asarray(resized, dtype=np.float32) / 255.0
    norm = (arr - IMAGENET_MEAN) / IMAGENET_STD
    inp = np.transpose(norm, (2, 0, 1))[None, ...].astype(np.float32)
    in_name = sess.get_inputs()[0].name

    t0 = time.perf_counter()
    pred = sess.run(None, {in_name: inp})[0]
    elapsed = time.perf_counter() - t0

    raw_depth = np.squeeze(pred).astype(np.float32)
    d_min = float(np.min(raw_depth))
    d_max = float(np.max(raw_depth))
    if d_max - d_min > 1e-6:
        norm_depth = (raw_depth - d_min) / (d_max - d_min)
    else:
        norm_depth = np.full_like(raw_depth, 0.5, dtype=np.float32)

    norm_depth = cv2.GaussianBlur(norm_depth, (9, 9), 0)
    if use_cache:
        cache_dir.mkdir(parents=True, exist_ok=True)
        tmp_npy = cache_dir / f"{f_hash}_{max_side}.tmp.npy"
        np.save(tmp_npy, norm_depth)
        replace_with_retry(tmp_npy, cache_path)

    return {"depth": norm_depth, "elapsed_sec": round(elapsed, 4), "cached": False}


def _cover_crop_resize_bgr_and_depth(
    img_bgr: np.ndarray,
    depth_norm: np.ndarray,
    target_w: int,
    target_h: int,
) -> tuple[np.ndarray, np.ndarray]:
    src_h, src_w = img_bgr.shape[:2]
    target_ar = target_w / float(target_h)
    src_ar = src_w / float(src_h)
    if src_ar >= target_ar:
        crop_h = src_h
        crop_w = max(2, int(round(src_h * target_ar)))
    else:
        crop_w = src_w
        crop_h = max(2, int(round(src_w / target_ar)))
    x0 = max(0, (src_w - crop_w) // 2)
    y0 = max(0, (src_h - crop_h) // 2)
    cropped = img_bgr[y0 : y0 + crop_h, x0 : x0 + crop_w]
    resized_bgr = cv2.resize(cropped, (target_w, target_h), interpolation=cv2.INTER_LANCZOS4)

    depth_full = cv2.resize(depth_norm, (src_w, src_h), interpolation=cv2.INTER_LINEAR)
    depth_crop = depth_full[y0 : y0 + crop_h, x0 : x0 + crop_w]
    depth_target = cv2.resize(depth_crop, (target_w, target_h), interpolation=cv2.INTER_LINEAR).astype(np.float32)
    return resized_bgr, depth_target


def warp_frame_with_depth_remap(
    img_bgr: np.ndarray,
    depth_norm: np.ndarray,
    progress: float,
    *,
    motion_scale: float = 1.12,
    pan_x_frac: float = 0.032,
    pan_y_frac: float = 0.012,
) -> np.ndarray:
    """
    Apply OpenCV cv2.remap warp for one timestamp using depth separation and camera move >= 10%.
    Foreground layers (depth ~ 1.0) zoom and track more than background (depth ~ 0.0).
    """
    h, w = img_bgr.shape[:2]
    scale_target = max(1.10, float(motion_scale))
    # Smooth ease-in-out cubic
    p = max(0.0, min(1.0, float(progress)))
    ease = 3 * p * p - 2 * p * p * p

    # Per-pixel effective zoom: background moves ~ (1 + 0.5*(scale_target-1)), foreground moves >= scale_target
    zoom_delta = scale_target - 1.0
    local_scale = 1.0 + ease * zoom_delta * (0.45 + 0.65 * depth_norm)

    yy, xx = np.mgrid[0:h, 0:w].astype(np.float32)
    cx = (w - 1) * 0.5
    cy = (h - 1) * 0.5

    dx_shift = ease * (w * pan_x_frac) * (depth_norm - 0.35)
    dy_shift = ease * (h * pan_y_frac) * (depth_norm - 0.50)

    map_x = cx + (xx - cx) / local_scale - dx_shift
    map_y = cy + (yy - cy) / local_scale - dy_shift
    return cv2.remap(img_bgr, map_x, map_y, interpolation=cv2.INTER_LINEAR, borderMode=cv2.BORDER_REFLECT_101)


def render_parallax_25d_opencv(
    still_path: Path,
    out_video_path: Path,
    *,
    duration_sec: float,
    width: int,
    height: int,
    fps: int = 30,
    cfg: EditorConfig | None = None,
    motion_scale: float = 1.12,
    depth_map_override: np.ndarray | None = None,
) -> dict[str, Any]:
    """
    Generate a full-motion 2.5D parallax video from a still using:
    - one Depth Anything V2 SMALL ONNX depth map per still
    - OpenCV remap warp per frame
    - camera move >= 10% (motion_scale >= 1.10)
    """
    cfg = cfg or load_config()
    if motion_scale < 1.10:
        raise ValueError(f"parallax_25d requires camera move >= 10% (motion_scale >= 1.10), got {motion_scale}")
    if not still_path.is_file():
        return {"ok": False, "reason": f"missing_still: {still_path}"}

    img_bgr = cv2.imread(str(still_path), cv2.IMREAD_COLOR)
    if img_bgr is None:
        return {"ok": False, "reason": f"unreadable_image: {still_path}"}

    t0 = time.perf_counter()
    depth_elapsed = 0.0
    if depth_map_override is not None:
        depth_norm = np.asarray(depth_map_override, dtype=np.float32)
    else:
        d_res = estimate_depth_map(still_path, cfg)
        if d_res is None:
            return {"ok": False, "reason": "depth_model_unavailable"}
        depth_norm = d_res["depth"]
        depth_elapsed = float(d_res.get("elapsed_sec") or 0.0)

    base_bgr, base_depth = _cover_crop_resize_bgr_and_depth(img_bgr, depth_norm, width, height)
    n_frames = max(6, int(round(max(0.5, duration_sec) * fps)))

    out_video_path.parent.mkdir(parents=True, exist_ok=True)
    tmp_out = out_video_path.with_name(f"{out_video_path.stem}.tmp{out_video_path.suffix}")
    ff = cfg.ffmpeg_bin
    if not ff:
        return {"ok": False, "reason": "ffmpeg_missing"}

    cmd = [
        str(ff),
        "-y",
        "-f",
        "rawvideo",
        "-vcodec",
        "rawvideo",
        "-pix_fmt",
        "bgr24",
        "-s",
        f"{width}x{height}",
        "-r",
        str(fps),
        "-i",
        "pipe:0",
        "-an",
        "-c:v",
        "libx264",
        "-preset",
        "veryfast",
        "-crf",
        "19",
        "-pix_fmt",
        "yuv420p",
        str(tmp_out),
    ]
    proc = subprocess.Popen(cmd, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
    assert proc.stdin is not None
    try:
        for i in range(n_frames):
            prog = i / float(max(1, n_frames - 1))
            warped = warp_frame_with_depth_remap(base_bgr, base_depth, prog, motion_scale=motion_scale)
            proc.stdin.write(warped.tobytes())
        proc.stdin.close()
        stderr = proc.stderr.read().decode("utf-8", errors="ignore") if proc.stderr else ""
        rc = proc.wait(timeout=120)
    except Exception as exc:
        proc.kill()
        return {"ok": False, "reason": f"ffmpeg_pipe_error: {exc}"}

    if rc != 0 or not tmp_out.exists():
        return {"ok": False, "reason": f"ffmpeg_failed(rc={rc}): {stderr[-300:]}"}
    replace_with_retry(tmp_out, out_video_path)
    total_elapsed = round(time.perf_counter() - t0, 4)
    return {
        "ok": True,
        "out_path": str(out_video_path),
        "width": width,
        "height": height,
        "fps": fps,
        "frames": n_frames,
        "motion_scale": motion_scale,
        "depth_sec": depth_elapsed,
        "total_sec": total_elapsed,
    }
