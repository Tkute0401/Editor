"""Effects Catalog loader, CPU cutout benchmark/inference (u2netp ONNX), and Tier A/B/C deterministic effect renderers."""

from __future__ import annotations

import ctypes
import json
import math
import os
import shutil
import subprocess
import time
from ctypes import wintypes
from pathlib import Path
from typing import Any

from .config import TOOLS_DIR, EditorConfig, atomic_write_text

CATALOG_PATH = TOOLS_DIR / "effects" / "catalog.json"
DEFAULT_LUTS_DIR = TOOLS_DIR / "assets_default" / "luts"
_CUTOUT_SESSIONS: dict[str, Any] = {}


def load_effects_catalog(catalog_path: Path | None = None) -> dict[str, Any]:
    path = catalog_path or CATALOG_PATH
    if not path.is_file():
        raise FileNotFoundError(f"Missing effects catalog: {path}")
    return json.loads(path.read_text(encoding="utf-8"))


def catalog_effect_names(tier: str | None = None) -> list[str]:
    cat = load_effects_catalog()
    out: list[str] = []
    for eff in cat.get("effects", []):
        if tier is None or str(eff.get("tier")).upper() == tier.upper():
            out.append(str(eff["name"]))
    return out


def get_catalog_effect(name: str) -> dict[str, Any] | None:
    cat = load_effects_catalog()
    key = name.strip().lower()
    for eff in cat.get("effects", []):
        if str(eff.get("name", "")).lower() == key:
            return eff
    return None


def _process_memory_mb() -> tuple[float, float]:
    """Return `(current_rss_mb, peak_rss_mb)` on Windows using kernel32 + psapi."""
    if os.name == "nt":
        class PROCESS_MEMORY_COUNTERS(ctypes.Structure):
            _fields_ = [
                ("cb", wintypes.DWORD),
                ("PageFaultCount", wintypes.DWORD),
                ("PeakWorkingSetSize", ctypes.c_size_t),
                ("WorkingSetSize", ctypes.c_size_t),
                ("QuotaPeakPagedPoolUsage", ctypes.c_size_t),
                ("QuotaPagedPoolUsage", ctypes.c_size_t),
                ("QuotaPeakNonPagedPoolUsage", ctypes.c_size_t),
                ("QuotaNonPagedPoolUsage", ctypes.c_size_t),
                ("PagefileUsage", ctypes.c_size_t),
                ("PeakPagefileUsage", ctypes.c_size_t),
            ]

        kernel32 = ctypes.windll.kernel32
        psapi = ctypes.windll.psapi
        kernel32.GetCurrentProcess.restype = ctypes.c_void_p
        psapi.GetProcessMemoryInfo.argtypes = [ctypes.c_void_p, ctypes.POINTER(PROCESS_MEMORY_COUNTERS), wintypes.DWORD]
        psapi.GetProcessMemoryInfo.restype = wintypes.BOOL
        pmc = PROCESS_MEMORY_COUNTERS()
        pmc.cb = ctypes.sizeof(pmc)
        hproc = kernel32.GetCurrentProcess()
        if psapi.GetProcessMemoryInfo(hproc, ctypes.byref(pmc), pmc.cb):
            return round(pmc.WorkingSetSize / (1024 * 1024), 2), round(pmc.PeakWorkingSetSize / (1024 * 1024), 2)
    return 0.0, 0.0


def _get_cutout_session(cfg: EditorConfig):
    import onnxruntime as ort

    model_p = cfg.storage_root / "models" / "cutout" / "u2netp.onnx"
    if not model_p.is_file():
        return None, ""
    key = str(model_p)
    if key not in _CUTOUT_SESSIONS:
        so = ort.SessionOptions()
        so.intra_op_num_threads = 4
        sess = ort.InferenceSession(key, sess_options=so, providers=["CPUExecutionProvider"])
        _CUTOUT_SESSIONS[key] = (sess, sess.get_inputs()[0].name)
    return _CUTOUT_SESSIONS[key]


def extract_person_mask(frame_bgr: Any, cfg: EditorConfig, *, input_size: int = 320) -> Any:
    """Compute `[0..1]` float person cutout mask at `input_size x input_size` and upscale smoothly."""
    import cv2
    import numpy as np

    h, w = frame_bgr.shape[:2]
    sess_pair = _get_cutout_session(cfg)
    if sess_pair[0] is None:
        # Clean elliptical center-torso fallback mask if model file absent
        mask = np.zeros((h, w), dtype=np.float32)
        cv2.ellipse(mask, (w // 2, int(h * 0.56)), (int(w * 0.26), int(h * 0.34)), 0, 0, 360, 1.0, -1)
        return cv2.GaussianBlur(mask, (31, 31), 0)

    sess, in_name = sess_pair
    exp_shape = sess.get_inputs()[0].shape
    mh = int(exp_shape[2]) if len(exp_shape) >= 4 and isinstance(exp_shape[2], int) else input_size
    mw = int(exp_shape[3]) if len(exp_shape) >= 4 and isinstance(exp_shape[3], int) else input_size
    rgb_small = cv2.cvtColor(cv2.resize(frame_bgr, (mw, mh)), cv2.COLOR_BGR2RGB).astype(np.float32) / 255.0
    mean = np.array([0.485, 0.456, 0.406], dtype=np.float32)
    std = np.array([0.229, 0.224, 0.225], dtype=np.float32)
    norm = (rgb_small - mean) / std
    inp = np.transpose(norm, (2, 0, 1))[None, ...]
    pred = sess.run(None, {in_name: inp})[0][0, 0]
    p_min, p_max = float(pred.min()), float(pred.max())
    if p_max > p_min + 1e-6:
        pred = (pred - p_min) / (p_max - p_min)
    else:
        pred = np.clip(pred, 0.0, 1.0)
    mask_full = cv2.resize(pred.astype(np.float32), (w, h), interpolation=cv2.INTER_LINEAR)
    return cv2.GaussianBlur(mask_full, (9, 9), 0)


def benchmark_cpu_cutout(cfg: EditorConfig, *, num_frames: int = 12, input_size: int = 320) -> dict[str, Any]:
    """
    Benchmark real ONNX person cutout speed & peak RSS RAM on CPU (`input_size` upscaled to 1080x1920).
    Threshold: 10s @ 30fps (300 frames) < 600s -> practical_under_10min=True.
    """
    import numpy as np

    cur0, peak0 = _process_memory_mb()
    frame = np.random.randint(0, 255, (1920, 1080, 3), dtype=np.uint8)
    _ = extract_person_mask(frame, cfg, input_size=input_size)  # warmup
    times: list[float] = []
    for _ in range(num_frames):
        t0 = time.perf_counter()
        mask = extract_person_mask(frame, cfg, input_size=input_size)
        _ = (frame * mask[..., None]).astype(np.uint8)
        times.append(time.perf_counter() - t0)
    cur1, peak1 = _process_memory_mb()
    avg_s = sum(times) / max(1, len(times))
    est_10s = avg_s * 300.0
    model_ok = (cfg.storage_root / "models" / "cutout" / "u2netp.onnx").is_file()
    return {
        "model": "u2netp.onnx (onnxruntime CPU)" if model_ok else "synthetic_fallback",
        "model_exists": model_ok,
        "input_size": input_size,
        "target_resolution": "1080x1920",
        "avg_sec_per_frame": round(avg_s, 4),
        "est_10s_300frames_sec": round(est_10s, 2),
        "practical_under_10min": est_10s < 600.0,
        "rss_before_mb": cur0,
        "rss_after_mb": cur1,
        "peak_ram_mb": peak1,
        "peak_delta_mb": round(max(0.0, peak1 - peak0), 2),
    }


def _load_pil_font(size: int):
    from PIL import ImageFont

    candidates = [
        TOOLS_DIR / "assets_default" / "fonts" / "default_bold.ttf",
        Path("C:/Windows/Fonts/arialbd.ttf"),
        Path("C:/Windows/Fonts/segoeui.ttf"),
    ]
    for fp in candidates:
        if fp.is_file():
            try:
                return ImageFont.truetype(str(fp), size=max(10, int(size)))
            except OSError:
                pass  # Font file unreadable; try next candidate font
    return ImageFont.load_default()


def validate_counter_facts(values: list[str] | dict[str, Any], facts_json: Path | None) -> None:
    """Enforce Phase 5 real-numbers gate cleanly for counter_card, liquid_glass_graph, over_the_shoulder_zoom, and stats."""
    if facts_json is None or not facts_json.is_file():
        raise ValueError("FACTS_GATE_BLOCKED: Missing 01_input/facts.json; cannot display unverified numbers.")
    raw = json.loads(facts_json.read_text(encoding="utf-8"))
    entries = raw if isinstance(raw, list) else raw.get("facts", [])
    if not isinstance(entries, list) or not entries:
        raise ValueError("FACTS_GATE_BLOCKED: 01_input/facts.json contains no verified facts entries.")
    sourced_blob = " ".join(
        f"{e.get('metric', '')} {e.get('value', '')} {e.get('label', '')}"
        for e in entries
        if isinstance(e, dict) and str(e.get("source") or "").strip()
    )
    if not sourced_blob.strip():
        raise ValueError("FACTS_GATE_BLOCKED: All entries in facts.json must carry a non-empty 'source'.")
    needed = [str(v).strip() for v in (values.values() if isinstance(values, dict) else values) if str(v).strip()]
    for val in needed:
        if val not in sourced_blob:
            raise ValueError(f"FACTS_GATE_BLOCKED: Number/stat '{val}' missing from sourced entries in {facts_json}.")


def _resolve_verified_fact_fields(facts_json: Path | None, merged_params: dict[str, Any]) -> tuple[str, str]:
    """Return `(label, value)` from params (already verified) or first sourced entry in `facts_json`."""
    lbl = str(merged_params.get("label") or merged_params.get("metric") or "").strip()
    val = str(merged_params.get("value") or merged_params.get("stat") or "").strip()
    if facts_json and facts_json.is_file() and (not lbl or not val):
        raw = json.loads(facts_json.read_text(encoding="utf-8"))
        entries = raw if isinstance(raw, list) else raw.get("facts", [])
        for e in entries:
            if isinstance(e, dict) and str(e.get("source") or "").strip():
                if not lbl:
                    lbl = str(e.get("label") or e.get("metric") or "VERIFIED METRIC").strip()
                if not val:
                    val = str(e.get("value") or "").strip()
                if lbl and val:
                    break
    return (lbl or "VERIFIED METRIC"), (val or "0")


def _rel_window(
    duration_sec: float,
    start_frac: float = 0.16,
    span_frac: float = 0.56,
    max_span_sec: float | None = None,
) -> tuple[float, float]:
    """Compute a proportional `[t_start, t_end]` strictly inside `[0, duration_sec]` so even 0.25s-0.75s clips trigger."""
    dur = max(0.08, float(duration_sec))
    t_s = max(0.01, min(dur * start_frac, max(0.01, dur - 0.06)))
    raw_span = dur * span_frac
    if max_span_sec is not None:
        raw_span = min(raw_span, float(max_span_sec))
    span = max(min(0.08, dur * 0.45), raw_span)
    t_e = min(dur - 0.01, t_s + span)
    if t_e <= t_s:
        t_s = max(0.005, dur * 0.10)
        t_e = max(t_s + 0.02, dur * 0.90)
    return round(t_s, 4), round(t_e, 4)


def _fmt_ass_time(sec: float) -> str:
    s = max(0.0, float(sec))
    hrs = int(s // 3600)
    mins = int((s % 3600) // 60)
    rem = s % 60.0
    cs = int(round((rem - int(rem)) * 100))
    whole = int(rem)
    if cs >= 100:
        cs -= 100
        whole += 1
    return f"{hrs}:{mins:02d}:{whole:02d}.{cs:02d}"


def _aspect_canvas_and_safe_zone(width: int, height: int) -> tuple[int, int, int, int, int, int, float]:
    """
    Compute aspect-preserving high-DPI canvas `(cw, ch)` and proportional safe zone `(sx0, sx1, sy0, sy1)` + unit scale `u`.
    Supports 9:16 portrait (`1080x1920`), 16:9 landscape (`1920x1080`), and arbitrary `width x height`.
    """
    w = max(64, int(width))
    h = max(64, int(height))
    min_dim = min(w, h)
    scale_up = 1.0 if min_dim >= 1080 else (1080.0 / float(min_dim))
    cw = max(w, int(round(w * scale_up)))
    ch = max(h, int(round(h * scale_up)))
    u = min(cw, ch) / 1080.0

    if ch > cw:
        # Portrait (e.g. 9:16): preserve IG 4:5 + right-rail safe zone (x: 60..960, y: 285..1330 at 1080x1920)
        sx0 = int(round(cw * (60.0 / 1080.0)))
        sx1 = int(round(cw * (960.0 / 1080.0)))
        sy0 = int(round(ch * (285.0 / 1920.0)))
        sy1 = int(round(ch * (1330.0 / 1920.0)))
    else:
        # Landscape / square (e.g. 16:9): generous broadcast title-safe margins
        sx0 = int(round(cw * 0.055))
        sx1 = int(round(cw * 0.945))
        sy0 = int(round(ch * 0.065))
        sy1 = int(round(ch * 0.920))
    return cw, ch, sx0, sx1, sy0, sy1, u


def _render_three_options_overlay_frames(
    width: int,
    height: int,
    fps: int,
    dur: float,
    params: dict[str, Any],
    frames_dir: Path,
) -> Path:
    """Render clean RGBA badge/selector overlay for Tier A `three_options_abc` across any aspect ratio."""
    from PIL import Image, ImageDraw

    frames_dir.mkdir(parents=True, exist_ok=True)
    n_frames = max(2, int(round(dur * fps)))
    cw, ch, sx0, sx1, sy0, sy1, u = _aspect_canvas_and_safe_zone(width, height)
    labels = list(params.get("labels") or ["A", "B", "C"])[:3]
    titles = list(params.get("titles") or ["COOL", "WARM", "PUNCH"])[:3]
    while len(labels) < 3:
        labels.append(chr(ord("A") + len(labels)))
    while len(titles) < 3:
        titles.append(f"LOOK {labels[len(titles)]}")

    f_lg = _load_pil_font(int(44 * u))
    f_sm = _load_pil_font(int(24 * u))
    col_w = cw // 3
    badge_y = sy0 + int(24 * u)

    for fi in range(n_frames):
        prog = min(1.0, fi / max(1, n_frames - 1))
        active_idx = min(2, int(prog * 3.0))
        img = Image.new("RGBA", (cw, ch), (0, 0, 0, 0))
        d = ImageDraw.Draw(img)

        # Crisp column separators
        for ci in (1, 2):
            lx = ci * col_w
            d.line([(lx, 0), (lx, ch)], fill=(248, 250, 252, 200), width=max(2, int(4 * u)))

        for ci in range(3):
            x0 = ci * col_w
            x1 = cw if ci == 2 else (ci + 1) * col_w
            cx = (x0 + x1) // 2
            is_sel = ci == active_idx
            # Pill badge inside safe top band
            pw = min(col_w - int(24 * u), int(210 * u))
            ph = int(84 * u)
            px0 = cx - pw // 2
            fill_c = (245, 158, 11, 240) if is_sel else (15, 23, 42, 218)
            txt_c = (15, 23, 42, 255) if is_sel else (248, 250, 252, 255)
            out_c = (255, 255, 255, 255) if is_sel else (148, 163, 184, 190)
            d.rounded_rectangle([px0, badge_y, px0 + pw, badge_y + ph], radius=int(18 * u), fill=fill_c, outline=out_c, width=max(2, int(3 * u)))
            d.text((px0 + int(18 * u), badge_y + int(10 * u)), str(labels[ci]), font=f_lg, fill=txt_c)
            d.text((px0 + int(70 * u), badge_y + int(24 * u)), str(titles[ci])[:8], font=f_sm, fill=txt_c)
            if is_sel:
                pad = max(3, int(6 * u))
                d.rectangle([x0 + pad, sy0, x1 - pad, sy1], outline=(245, 158, 11, 230), width=max(3, int(6 * u)))

        if (width, height) != (cw, ch):
            img = img.resize((width, height), Image.Resampling.LANCZOS)
        img.save(frames_dir / f"f_{fi:04d}.png", "PNG")
    return frames_dir


def _render_tier_b_overlay_frames(
    effect_name: str,
    width: int,
    height: int,
    fps: int,
    dur: float,
    params: dict[str, Any],
    frames_dir: Path,
) -> Path:
    """Render crisp RGBA overlay animation inside aspect-aware safe zones for both 9:16 portrait and 16:9 landscape."""
    from PIL import Image, ImageDraw

    frames_dir.mkdir(parents=True, exist_ok=True)
    n_frames = max(2, int(round(dur * fps)))
    cw, ch, sx0, sx1, sy0, sy1, u = _aspect_canvas_and_safe_zone(width, height)
    is_landscape = cw >= ch

    safe_w = sx1 - sx0
    if is_landscape:
        card_w = min(int(safe_w * 0.56), int(960 * u))
        card_x = (cw - card_w) // 2
    else:
        card_x = sx0 + int(20 * u)
        card_w = safe_w - int(40 * u)

    f_xl = _load_pil_font(int(64 * u))
    f_lg = _load_pil_font(int(44 * u))
    f_md = _load_pil_font(int(32 * u))
    f_sm = _load_pil_font(int(24 * u))
    f_xs = _load_pil_font(int(19 * u))

    for fi in range(n_frames):
        prog = min(1.0, fi / max(1, n_frames - 1))
        img = Image.new("RGBA", (cw, ch), (0, 0, 0, 0))
        d = ImageDraw.Draw(img)

        if effect_name == "prompt_bar":
            y0 = sy0 + int(24 * u)
            h_box = int(132 * u)
            y1 = y0 + h_box
            d.rounded_rectangle([card_x, y0, card_x + card_w, y1], radius=int(26 * u), fill=(28, 28, 30, 232), outline=(90, 95, 110, 200), width=max(2, int(3 * u)))
            full_txt = str(params.get("text") or "make this edit pop on the beat")
            n_chars = max(1, int(len(full_txt) * min(1.0, prog * 1.4)))
            cursor_ch = "|" if (fi // max(1, fps // 5)) % 2 == 0 else ""
            d.text((card_x + int(30 * u), y0 + int(44 * u)), (full_txt[:n_chars] + cursor_ch)[:42], font=f_md, fill=(248, 250, 252, 255))
            r_btn = int(30 * u)
            bx = card_x + card_w - int(42 * u) - r_btn
            by = (y0 + y1) // 2
            d.ellipse([bx - r_btn, by - r_btn, bx + r_btn, by + r_btn], fill=(217, 119, 87, 255))
            d.text((bx - int(9 * u), by - int(18 * u)), "^", font=f_md, fill=(255, 255, 255, 255))

        elif effect_name == "apple_toggles":
            raw_labels = params.get("labels")
            if not raw_labels or not isinstance(raw_labels, (list, tuple)):
                raise ValueError("apple_toggles requires content-derived 'labels' parameter; skipping hardcoded defaults.")
            labels = [str(x).strip() for x in raw_labels if str(x).strip()][:3]
            if not labels:
                raise ValueError("apple_toggles received empty 'labels' parameter.")
            y0, row_h = sy0 + int(28 * u), int(94 * u)
            tot_h = row_h * len(labels) + int(30 * u)
            d.rounded_rectangle([card_x, y0, card_x + card_w, y0 + tot_h], radius=int(28 * u), fill=(248, 250, 252, 242))
            for ri, lbl in enumerate(labels):
                ry = y0 + int(16 * u) + ri * row_h
                active = prog >= (0.18 + ri * 0.24)
                d.text((card_x + int(30 * u), ry + int(24 * u)), str(lbl)[:26], font=f_md, fill=(15, 23, 42, 255))
                sw_w, sw_h = int(96 * u), int(50 * u)
                sx, sy = card_x + card_w - sw_w - int(30 * u), ry + int(18 * u)
                bg_c = (34, 197, 94, 255) if active else (203, 213, 225, 255)
                d.rounded_rectangle([sx, sy, sx + sw_w, sy + sw_h], radius=sw_h // 2, fill=bg_c)
                knob_d = sw_h - int(8 * u)
                kx = (sx + sw_w - knob_d - int(4 * u)) if active else (sx + int(4 * u))
                d.ellipse([kx, sy + int(4 * u), kx + knob_d, sy + int(4 * u) + knob_d], fill=(255, 255, 255, 255))

        elif effect_name == "checklist":
            items = list(params.get("items") or ["Audit audio", "Sync B-roll", "Check safe zone"])[:4]
            y0, row_h = sy0 + int(28 * u), int(82 * u)
            tot_h = row_h * len(items) + int(40 * u)
            d.rounded_rectangle([card_x, y0, card_x + card_w, y0 + tot_h], radius=int(26 * u), fill=(15, 23, 42, 238), outline=(34, 197, 94, 200), width=max(2, int(3 * u)))
            for ri, item in enumerate(items):
                ry = y0 + int(20 * u) + ri * row_h
                done = prog >= (0.14 + ri * 0.21)
                box_c = (34, 197, 94, 255) if done else (71, 85, 105, 255)
                d.rounded_rectangle([card_x + int(26 * u), ry + int(12 * u), card_x + int(72 * u), ry + int(58 * u)], radius=int(12 * u), fill=box_c)
                if done:
                    d.text((card_x + int(34 * u), ry + int(20 * u)), "OK", font=f_sm, fill=(15, 23, 42, 255))
                d.text((card_x + int(94 * u), ry + int(16 * u)), str(item)[:28], font=f_md, fill=(248, 250, 252, 255))

        elif effect_name == "glass_widgets":
            widgets = list(params.get("widgets") or ["1080p", "30 FPS", "-14 LUFS"])[:3]
            y0, h_each = sy0 + int(22 * u), int(134 * u)
            gap = int(16 * u)
            w_each = (card_w - gap * 2) // 3
            for wi, wtxt in enumerate(widgets):
                wx = card_x + wi * (w_each + gap)
                bob = int(math.sin(prog * 2 * math.pi + wi * 1.4) * 8 * u)
                d.rounded_rectangle([wx, y0 + bob, wx + w_each, y0 + bob + h_each], radius=int(22 * u), fill=(24, 30, 44, 222), outline=(148, 163, 184, 200), width=max(2, int(3 * u)))
                d.text((wx + int(20 * u), y0 + bob + int(46 * u)), str(wtxt)[:12], font=f_md, fill=(248, 250, 252, 255))

        elif effect_name == "counter_card":
            y0 = sy0 + int(28 * u)
            y1 = y0 + int(196 * u)
            d.rounded_rectangle([card_x, y0, card_x + card_w, y1], radius=int(26 * u), fill=(15, 23, 42, 238), outline=(132, 204, 22, 225), width=max(2, int(3 * u)))
            label = str(params.get("label") or "VERIFIED METRIC")
            num_val = str(params.get("value") or "0")
            d.text((card_x + int(32 * u), y0 + int(28 * u)), label[:32], font=f_sm, fill=(148, 163, 184, 255))
            d.text((card_x + int(32 * u), y0 + int(84 * u)), num_val[:22], font=f_lg, fill=(132, 204, 22, 255))

        elif effect_name == "tools_card":
            title = str(params.get("title") or "ACTIVE STACK")
            items = list(params.get("items") or ["Instaloader", "Whisper", "FFmpeg"])[:3]
            y0, row_h = sy0 + int(28 * u), int(86 * u)
            tot_h = int(82 * u) + row_h * len(items)
            d.rounded_rectangle([card_x, y0, card_x + card_w, y0 + tot_h], radius=int(26 * u), fill=(17, 24, 39, 240), outline=(217, 119, 87, 215), width=max(2, int(3 * u)))
            d.text((card_x + int(30 * u), y0 + int(22 * u)), title[:30], font=f_sm, fill=(217, 119, 87, 255))
            for ri, it in enumerate(items):
                ry = y0 + int(72 * u) + ri * row_h
                active = prog >= (ri * 0.25)
                fill_r = (38, 48, 66, 255) if active else (24, 30, 42, 230)
                d.rounded_rectangle([card_x + int(24 * u), ry, card_x + card_w - int(24 * u), ry + row_h - int(14 * u)], radius=int(16 * u), fill=fill_r)
                d.text((card_x + int(42 * u), ry + int(16 * u)), f"> {str(it)[:24]}", font=f_md, fill=(248, 250, 252, 255))

        elif effect_name == "dm_cta":
            kw = str(params.get("keyword") or "GROW").strip().upper()
            y0 = sy0 + int(40 * u)
            y1 = y0 + int(136 * u)
            d.rounded_rectangle([card_x, y0, card_x + card_w, y1], radius=int(26 * u), fill=(15, 23, 42, 244), outline=(132, 204, 22, 230), width=max(2, int(3 * u)))
            d.text((card_x + int(34 * u), y0 + int(40 * u)), f"Comment {kw}"[:26], font=f_lg, fill=(248, 250, 252, 255))
            chips = [f"@user1: {kw}", f"@user2: {kw}!", f"@user3: {kw}"]
            for ci, ctext in enumerate(chips):
                if prog >= 0.14 + ci * 0.14:
                    cx0 = card_x + ci * int(card_w * 0.335)
                    cy0 = y1 + int(22 * u)
                    d.rounded_rectangle([cx0, cy0, cx0 + int(card_w * 0.31), cy0 + int(62 * u)], radius=int(30 * u), fill=(30, 41, 59, 238), outline=(148, 163, 184, 200), width=max(1, int(2 * u)))
                    d.text((cx0 + int(16 * u), cy0 + int(16 * u)), ctext[:15], font=f_sm, fill=(132, 204, 22, 255))
            if prog >= 0.42:
                slide_t = min(1.0, (prog - 0.42) / 0.35)
                dm_y = int(y1 + int(106 * u) + (1.0 - slide_t) * int(-34 * u))
                d.rounded_rectangle([card_x, dm_y, card_x + card_w, dm_y + int(110 * u)], radius=int(24 * u), fill=(248, 250, 252, 246))
                d.text((card_x + int(28 * u), dm_y + int(18 * u)), f"DM SENT: Reply with {kw} -> Guide unlocked"[:42], font=f_sm, fill=(15, 23, 42, 255))
                d.text((card_x + int(28 * u), dm_y + int(56 * u)), "Check your requests inbox", font=f_sm, fill=(71, 85, 105, 255))

        elif effect_name == "editorial_lower_third":
            kicker = str(params.get("kicker") or "EDITORIAL").upper()
            title = str(params.get("title") or "CREATIVE CRAFT")
            ease = min(1.0, prog / 0.25) if prog < 0.25 else (min(1.0, (1.0 - prog) / 0.20) if prog > 0.80 else 1.0)
            h0 = int(148 * u)
            y0 = sy1 - h0 - int(28 * u)
            lt_x = sx0 + int(24 * u) if is_landscape else card_x
            lt_w = min(int(safe_w * 0.52), int(840 * u)) if is_landscape else card_w
            bar_h = int(h0 * ease)
            d.rounded_rectangle([lt_x, y0, lt_x + lt_w, y0 + h0], radius=int(18 * u), fill=(10, 14, 23, int(232 * ease)))
            d.rounded_rectangle([lt_x, y0, lt_x + int(12 * u), y0 + max(int(12 * u), bar_h)], radius=int(6 * u), fill=(245, 158, 11, int(255 * ease)))
            if ease > 0.22:
                d.text((lt_x + int(32 * u), y0 + int(20 * u)), kicker[:32], font=f_sm, fill=(245, 158, 11, int(255 * ease)))
                d.text((lt_x + int(32 * u), y0 + int(64 * u)), title[:28], font=f_lg, fill=(248, 250, 252, int(255 * ease)))

        elif effect_name == "magazine_cover":
            masthead = str(params.get("masthead") or "SUPREME").upper()
            issue = str(params.get("issue") or "VOL. 04 // EDITION").upper()
            headline = str(params.get("headline") or params.get("word") or "CREATOR EDGE").upper()
            badge = str(params.get("badge") or "FEATURED").upper()
            ease = min(1.0, prog / 0.20)
            pad = int(10 * u)
            # Crisp editorial perimeter frame inside safe bounds
            d.rectangle([sx0 + pad, sy0 + pad, sx1 - pad, sy1 - pad], outline=(248, 250, 252, int(235 * ease)), width=max(3, int(5 * u)))
            # Top masthead banner
            d.rectangle([sx0 + pad, sy0 + pad, sx1 - pad, sy0 + int(104 * u)], fill=(15, 23, 42, int(218 * ease)))
            d.text((sx0 + int(30 * u), sy0 + int(22 * u)), masthead[:18], font=f_xl, fill=(248, 250, 252, 255))
            d.text((sx1 - int(250 * u), sy0 + int(42 * u)), issue[:18], font=f_xs, fill=(245, 158, 11, 255))
            # Left & right side cover lines
            mid_y = (sy0 + sy1) // 2
            d.rounded_rectangle([sx0 + int(24 * u), mid_y - int(70 * u), sx0 + int(310 * u), mid_y + int(34 * u)], radius=int(12 * u), fill=(15, 23, 42, 205))
            d.text((sx0 + int(38 * u), mid_y - int(56 * u)), headline[:16], font=f_md, fill=(245, 158, 11, 255))
            d.text((sx0 + int(38 * u), mid_y - int(10 * u)), "INSIDE THE SYSTEM", font=f_xs, fill=(248, 250, 252, 255))
            # Feature pill badge top-right
            bx0 = sx1 - int(210 * u)
            by0 = sy0 + int(120 * u)
            d.rounded_rectangle([bx0, by0, sx1 - int(24 * u), by0 + int(48 * u)], radius=int(24 * u), fill=(245, 158, 11, 242))
            d.text((bx0 + int(24 * u), by0 + int(11 * u)), badge[:12], font=f_sm, fill=(15, 23, 42, 255))
            # Procedural barcode bottom-right of safe zone
            bc_w, bc_h = int(156 * u), int(64 * u)
            bc_x = sx1 - bc_w - int(26 * u)
            bc_y = sy1 - bc_h - int(24 * u)
            d.rectangle([bc_x, bc_y, bc_x + bc_w, bc_y + bc_h], fill=(248, 250, 252, 240))
            for bi in range(18):
                bw = int((2 + (bi * 3) % 4) * u)
                bx = bc_x + int(10 * u) + bi * int(7.5 * u)
                if bx + bw < bc_x + bc_w - int(8 * u):
                    d.rectangle([bx, bc_y + int(8 * u), bx + bw, bc_y + bc_h - int(10 * u)], fill=(15, 23, 42, 255))

        elif effect_name == "prompt_box":
            kw = str(params.get("word") or params.get("keyword") or "SYSTEM").upper()
            prompt_txt = str(params.get("prompt") or "Build a repeatable retention workflow")
            y0 = sy0 + int(24 * u)
            # Spoken keyword pill above prompt box
            pill_w = min(card_w, int((len(kw) * 26 + 88) * u))
            d.rounded_rectangle([card_x, y0, card_x + pill_w, y0 + int(52 * u)], radius=int(26 * u), fill=(245, 158, 11, 245))
            d.text((card_x + int(24 * u), y0 + int(12 * u)), f"KEY: {kw}"[:22], font=f_sm, fill=(15, 23, 42, 255))
            box_y0 = y0 + int(68 * u)
            box_h = int(146 * u)
            d.rounded_rectangle([card_x, box_y0, card_x + card_w, box_y0 + box_h], radius=int(24 * u), fill=(18, 24, 38, 236), outline=(148, 163, 184, 210), width=max(2, int(3 * u)))
            d.text((card_x + int(28 * u), box_y0 + int(20 * u)), "PROMPT", font=f_xs, fill=(56, 189, 248, 255))
            n_ch = max(1, int(len(prompt_txt) * min(1.0, prog * 1.35)))
            d.text((card_x + int(28 * u), box_y0 + int(56 * u)), prompt_txt[:n_ch][:38], font=f_md, fill=(248, 250, 252, 255))
            btn_x = card_x + card_w - int(116 * u)
            btn_y = box_y0 + box_h - int(48 * u)
            d.rounded_rectangle([btn_x, btn_y, card_x + card_w - int(20 * u), btn_y + int(34 * u)], radius=int(16 * u), fill=(34, 197, 94, 245))
            d.text((btn_x + int(18 * u), btn_y + int(5 * u)), "RUN", font=f_xs, fill=(15, 23, 42, 255))

        elif effect_name == "liquid_glass_graph":
            y0 = sy0 + int(24 * u)
            box_h = int(280 * u)
            # Frosted glass container with specular top edge
            d.rounded_rectangle([card_x, y0, card_x + card_w, y0 + box_h], radius=int(28 * u), fill=(15, 23, 42, 214), outline=(226, 232, 240, 180), width=max(2, int(3 * u)))
            d.line([(card_x + int(28 * u), y0 + int(3 * u)), (card_x + card_w - int(28 * u), y0 + int(3 * u))], fill=(255, 255, 255, 220), width=max(2, int(3 * u)))
            lbl = str(params.get("label") or "VERIFIED METRIC")
            val = str(params.get("value") or "0")
            d.text((card_x + int(30 * u), y0 + int(22 * u)), lbl[:30], font=f_sm, fill=(148, 163, 184, 255))
            d.text((card_x + int(30 * u), y0 + int(56 * u)), val[:20], font=f_lg, fill=(34, 197, 94, 255))
            # Animated green upward trend chart
            gx0, gx1 = card_x + int(36 * u), card_x + card_w - int(36 * u)
            gy0, gy1 = y0 + int(124 * u), y0 + box_h - int(28 * u)
            for gl in range(3):
                ly = gy0 + gl * ((gy1 - gy0) // 2)
                d.line([(gx0, ly), (gx1, ly)], fill=(148, 163, 184, 70), width=max(1, int(2 * u)))
            raw_pts = [0.85, 0.72, 0.78, 0.56, 0.44, 0.30, 0.14]
            draw_n = max(2, int(round(2 + (len(raw_pts) - 2) * min(1.0, prog * 1.25))))
            pts = [
                (
                    int(gx0 + (gx1 - gx0) * (idx / (len(raw_pts) - 1))),
                    int(gy0 + (gy1 - gy0) * raw_pts[idx]),
                )
                for idx in range(draw_n)
            ]
            if len(pts) >= 2:
                poly = pts + [(pts[-1][0], gy1), (pts[0][0], gy1)]
                d.polygon(poly, fill=(34, 197, 94, 52))
                d.line(pts, fill=(34, 197, 94, 255), width=max(3, int(6 * u)))
                lx, ly = pts[-1]
                r_dot = int(9 * u)
                d.ellipse([lx - r_dot, ly - r_dot, lx + r_dot, ly + r_dot], fill=(134, 239, 172, 255), outline=(255, 255, 255, 255), width=max(1, int(2 * u)))

        elif effect_name == "match_cut_editorial":
            kw = str(params.get("word") or "FOCUS").upper()
            cy = (sy0 + sy1) // 2
            cx = cw // 2
            # Rapid editorial background line strips flashing early, settling into locked highlight box
            for li, dy in enumerate((-int(145 * u), -int(78 * u), int(78 * u), int(145 * u))):
                strip_w = int((0.68 - 0.08 * (li % 2)) * card_w)
                sx_l = cx - strip_w // 2 + int(math.sin(prog * 14 + li) * (1.0 - prog) * 30 * u)
                alpha = int(175 if prog < 0.45 else 115)
                d.rounded_rectangle([sx_l, cy + dy - int(22 * u), sx_l + strip_w, cy + dy + int(22 * u)], radius=int(8 * u), fill=(241, 245, 249, alpha))
            # Center anchor highlight box
            box_w = min(card_w, max(int(280 * u), int((len(kw) * 44 + 84) * u)))
            box_h = int(104 * u)
            d.rounded_rectangle([cx - box_w // 2, cy - box_h // 2, cx + box_w // 2, cy + box_h // 2], radius=int(14 * u), fill=(245, 158, 11, 248), outline=(15, 23, 42, 255), width=max(2, int(4 * u)))
            d.text((cx - box_w // 2 + int(34 * u), cy - int(32 * u)), kw[:16], font=f_xl, fill=(15, 23, 42, 255))

        elif effect_name == "screen_push_digital":
            headline = str(params.get("word") or params.get("headline") or "DIGITAL SUPREMACY").upper()
            words = headline.split()[:4] or ["DIGITAL"]
            rgb_off = int(params.get("rgb_offset_px", 4) * u)
            base_y = sy0 + int(90 * u)
            cx = cw // 2
            for wi, wtxt in enumerate(words):
                t_appear = wi * 0.18
                if prog < t_appear:
                    continue
                slide = max(0.0, 1.0 - min(1.0, (prog - t_appear) / 0.22))
                x_shift = int(slide * cw * 0.45)
                ty = base_y + wi * int(74 * u)
                tx = cx - int(len(wtxt) * 18 * u) + x_shift
                tx = max(sx0 + int(16 * u), min(sx1 - int(180 * u), tx))
                # Subtle LED backdrop strip + RGB chromatic fringe
                d.rounded_rectangle([tx - int(18 * u), ty - int(8 * u), tx + int((len(wtxt) * 34 + 34) * u), ty + int(62 * u)], radius=int(10 * u), fill=(10, 14, 24, 200))
                d.text((tx - rgb_off, ty), wtxt[:16], font=f_lg, fill=(239, 68, 68, 185))
                d.text((tx + rgb_off, ty), wtxt[:16], font=f_lg, fill=(56, 189, 248, 185))
                d.text((tx, ty), wtxt[:16], font=f_lg, fill=(248, 250, 252, 255))

        elif effect_name == "over_the_shoulder_zoom":
            lbl = str(params.get("label") or "VERIFIED")
            val = str(params.get("value") or "0")
            # Ease from lower-right shoulder region toward upper center safe zone
            ease = 1.0 - pow(1.0 - min(1.0, prog * 1.25), 3)
            start_cx = sx1 - int(180 * u)
            start_cy = sy1 - int(140 * u)
            end_cx = cw // 2
            end_cy = sy0 + int(140 * u)
            cur_cx = int(start_cx + (end_cx - start_cx) * ease)
            cur_cy = int(start_cy + (end_cy - start_cy) * ease)
            scale_f = 0.62 + 0.38 * ease
            bw = int(min(card_w, int(520 * u)) * scale_f)
            bh = int(156 * u * scale_f)
            bx0, by0 = cur_cx - bw // 2, cur_cy - bh // 2
            d.rounded_rectangle([bx0, by0, bx0 + bw, by0 + bh], radius=int(24 * u), fill=(15, 23, 42, 236), outline=(56, 189, 248, 230), width=max(2, int(3 * u)))
            f_dyn_sm = _load_pil_font(int(24 * u * scale_f))
            f_dyn_lg = _load_pil_font(int(48 * u * scale_f))
            d.text((bx0 + int(26 * u * scale_f), by0 + int(22 * u * scale_f)), lbl[:22], font=f_dyn_sm, fill=(148, 163, 184, 255))
            d.text((bx0 + int(26 * u * scale_f), by0 + int(64 * u * scale_f)), val[:18], font=f_dyn_lg, fill=(56, 189, 248, 255))

        elif effect_name == "editing_timeline_playhead":
            bar_h = int(148 * u)
            y0 = sy1 - bar_h - int(22 * u)
            tx0, tx1 = sx0 + int(20 * u), sx1 - int(20 * u)
            d.rounded_rectangle([tx0, y0, tx1, y0 + bar_h], radius=int(20 * u), fill=(12, 16, 26, 232), outline=(71, 85, 105, 210), width=max(2, int(2 * u)))
            # V1 and A1 track lanes
            lane_x0 = tx0 + int(66 * u)
            lane_x1 = tx1 - int(24 * u)
            d.text((tx0 + int(18 * u), y0 + int(32 * u)), "V1", font=f_xs, fill=(148, 163, 184, 255))
            d.text((tx0 + int(18 * u), y0 + int(86 * u)), "A1", font=f_xs, fill=(148, 163, 184, 255))
            # Track clips
            span = lane_x1 - lane_x0
            segs = [(0.0, 0.34), (0.35, 0.68), (0.69, 1.0)]
            for s0, s1 in segs:
                d.rounded_rectangle([lane_x0 + int(span * s0), y0 + int(22 * u), lane_x0 + int(span * s1) - int(6 * u), y0 + int(64 * u)], radius=int(8 * u), fill=(59, 130, 246, 210))
                d.rounded_rectangle([lane_x0 + int(span * s0), y0 + int(78 * u), lane_x0 + int(span * s1) - int(6 * u), y0 + int(118 * u)], radius=int(8 * u), fill=(34, 197, 94, 200))
            # Glowing scrubbing playhead
            ph_x = int(lane_x0 + span * prog)
            d.line([(ph_x, y0 + int(10 * u)), (ph_x, y0 + bar_h - int(10 * u))], fill=(56, 189, 248, 255), width=max(3, int(4 * u)))
            d.polygon([(ph_x - int(10 * u), y0 + int(8 * u)), (ph_x + int(10 * u), y0 + int(8 * u)), (ph_x, y0 + int(22 * u))], fill=(56, 189, 248, 255))

        elif effect_name == "grade_panel_hud":
            hud_w = min(card_w, int(460 * u))
            hud_h = int(280 * u)
            hx0 = sx1 - hud_w - int(20 * u)
            hy0 = sy0 + int(24 * u)
            d.rounded_rectangle([hx0, hy0, hx0 + hud_w, hy0 + hud_h], radius=int(22 * u), fill=(15, 20, 30, 232), outline=(245, 158, 11, 200), width=max(2, int(2 * u)))
            d.text((hx0 + int(22 * u), hy0 + int(18 * u)), str(params.get("title") or "COLOR GRADE HUD")[:22], font=f_xs, fill=(245, 158, 11, 255))
            # Tone curve box
            cx0, cy0 = hx0 + int(22 * u), hy0 + int(54 * u)
            cw_b, ch_b = int(170 * u), int(170 * u)
            d.rectangle([cx0, cy0, cx0 + cw_b, cy0 + ch_b], fill=(24, 30, 44, 240), outline=(71, 85, 105, 180), width=1)
            d.line([(cx0, cy0 + ch_b), (cx0 + cw_b, cy0)], fill=(100, 116, 139, 140), width=1)
            curve_pts = []
            for ci in range(9):
                t = ci / 8.0
                s_val = max(0.0, min(1.0, t - 0.16 * math.sin(2 * math.pi * t) * (0.4 + 0.6 * prog)))
                curve_pts.append((int(cx0 + cw_b * t), int(cy0 + ch_b * (1.0 - s_val))))
            d.line(curve_pts, fill=(245, 158, 11, 255), width=max(2, int(4 * u)))
            # Live parameter sliders
            sl_x = cx0 + cw_b + int(24 * u)
            sl_w = hx0 + hud_w - sl_x - int(22 * u)
            for si, (sname, base_v) in enumerate([("EXP", 0.62), ("TEMP", 0.74), ("SAT", 0.58), ("CON", 0.68)]):
                sy_s = cy0 + si * int(44 * u)
                val_t = max(0.15, min(0.95, base_v + 0.12 * math.sin(prog * 2 * math.pi + si)))
                d.text((sl_x, sy_s), f"{sname} {int((val_t - 0.5) * 100):+d}", font=f_xs, fill=(226, 232, 240, 255))
                d.rounded_rectangle([sl_x, sy_s + int(24 * u), sl_x + sl_w, sy_s + int(32 * u)], radius=int(4 * u), fill=(51, 65, 85, 255))
                d.rounded_rectangle([sl_x, sy_s + int(24 * u), sl_x + int(sl_w * val_t), sy_s + int(32 * u)], radius=int(4 * u), fill=(245, 158, 11, 255))

        elif effect_name == "glassmorphism_toast":
            title = str(params.get("title") or "KEY INSIGHT")
            subtext = str(params.get("subtext") or "Save this framework for later")
            slide = min(1.0, prog / 0.22) if prog < 0.22 else (min(1.0, (1.0 - prog) / 0.18) if prog > 0.82 else 1.0)
            y0 = int(sy0 + int(24 * u) - (1.0 - slide) * int(48 * u))
            h_box = int(124 * u)
            alpha_bg = int(218 * slide)
            d.rounded_rectangle([card_x, y0, card_x + card_w, y0 + h_box], radius=int(28 * u), fill=(24, 32, 48, alpha_bg), outline=(226, 232, 240, int(190 * slide)), width=max(2, int(3 * u)))
            ic_r = int(28 * u)
            ic_x, ic_y = card_x + int(52 * u), y0 + h_box // 2
            d.ellipse([ic_x - ic_r, ic_y - ic_r, ic_x + ic_r, ic_y + ic_r], fill=(56, 189, 248, int(245 * slide)))
            d.text((ic_x - int(7 * u), ic_y - int(16 * u)), "!", font=f_md, fill=(15, 23, 42, int(255 * slide)))
            d.text((card_x + int(98 * u), y0 + int(24 * u)), title[:28], font=f_md, fill=(248, 250, 252, int(255 * slide)))
            d.text((card_x + int(98 * u), y0 + int(68 * u)), subtext[:38], font=f_sm, fill=(203, 213, 225, int(255 * slide)))

        if (width, height) != (cw, ch):
            img = img.resize((width, height), Image.Resampling.LANCZOS)
        img.save(frames_dir / f"f_{fi:04d}.png", "PNG")
    return frames_dir


def _escape_ffmpeg_filter_path(path: Path) -> str:
    return str(path.resolve()).replace("\\", "/").replace(":", "\\:")


def render_catalog_effect(
    effect_name: str,
    input_mp4: Path,
    output_mp4: Path,
    cfg: EditorConfig,
    *,
    params: dict[str, Any] | None = None,
    facts_json: Path | None = None,
    width: int = 540,
    height: int = 960,
    fps: int = 30,
    duration_sec: float = 3.0,
) -> dict[str, Any]:
    """Deterministically render any Tier A/B/C catalog effect to `output_mp4` + extract a verification frame."""
    import cv2
    import numpy as np

    spec = get_catalog_effect(effect_name)
    if spec is None:
        raise ValueError(f"Effect '{effect_name}' is not registered in tools/video_editor/effects/catalog.json.")
    if spec.get("status") == "not_practical":
        raise ValueError(f"Effect '{effect_name}' is marked NOT PRACTICAL ON THIS MACHINE.")
    if not cfg.ffmpeg_bin:
        raise RuntimeError("FFmpeg missing.")

    merged_params = dict(spec.get("parameters") or {})
    if params:
        merged_params.update(params)
    if effect_name == "apple_toggles":
        raw_lbls = merged_params.get("labels")
        clean_lbls = [str(x).strip() for x in raw_lbls if str(x).strip()] if isinstance(raw_lbls, (list, tuple)) else []
        if not clean_lbls and facts_json is not None and facts_json.is_file():
            try:
                f_raw = json.loads(facts_json.read_text(encoding="utf-8"))
                entries = f_raw.get("facts", []) if isinstance(f_raw, dict) else (f_raw if isinstance(f_raw, list) else [])
                clean_lbls = [
                    str(e.get("label") or e.get("claim") or e.get("value") or "").strip()[:28]
                    for e in entries
                    if isinstance(e, dict) and str(e.get("source") or "").strip()
                ]
                clean_lbls = [x for x in clean_lbls if x][:3]
            except Exception:
                clean_lbls = []
        if not clean_lbls:
            raise ValueError("apple_toggles requires content-derived 'labels' parameter; skipping hardcoded defaults.")
        merged_params["labels"] = clean_lbls

    requires_facts = (
        bool(spec.get("requires_facts"))
        or bool(merged_params.get("requires_facts_json"))
        or effect_name in {"counter_card", "liquid_glass_graph", "over_the_shoulder_zoom"}
    )
    if requires_facts:
        check_vals = [
            str(merged_params.get("value") or ""),
            str(merged_params.get("stat") or ""),
        ]
        validate_counter_facts(check_vals, facts_json)
        resolved_lbl, resolved_val = _resolve_verified_fact_fields(facts_json, merged_params)
        merged_params.setdefault("label", resolved_lbl)
        merged_params.setdefault("value", resolved_val)

    tier = str(spec["tier"]).upper()
    dur = max(0.15, float(duration_sec))
    output_mp4.parent.mkdir(parents=True, exist_ok=True)
    tmp_dir = output_mp4.parent / f"_fx_{effect_name}"
    if tmp_dir.exists():
        shutil.rmtree(tmp_dir, ignore_errors=True)
    tmp_dir.mkdir(parents=True, exist_ok=True)

    t0 = time.perf_counter()
    norm_vf = f"scale={width}:{height}:force_original_aspect_ratio=increase,crop={width}:{height},fps={fps},setsar=1,format=yuv420p"
    aud_args = ["-map", "0:a?", "-c:a", "aac", "-ar", "48000", "-ac", "2"]

    if tier == "A":
        cmd: list[str] | None = None
        if effect_name == "word_slam":
            ass_p = tmp_dir / "slam.ass"
            word = str(merged_params.get("word") or "BOOM!")
            if height >= width:
                sy = int(height * float(merged_params.get("y_pos", 460)) / 1920.0)
            else:
                sy = int(height * 0.24)
            sx = width // 2
            fsz = max(24, int(min(width, height) * float(merged_params.get("font_size", 86)) / 1080.0))
            t_s, t_e = _rel_window(dur, start_frac=0.14, span_frac=0.68)
            slam_ms = int(min(110, max(40, dur * 180.0)))
            ass_body = (
                "[Script Info]\nScriptType: v4.00+\n"
                f"PlayResX: {width}\nPlayResY: {height}\n\n"
                "[V4+ Styles]\n"
                "Format: Name, Fontname, Fontsize, PrimaryColour, SecondaryColour, OutlineColour, BackColour, Bold, Italic, Underline, StrikeOut, ScaleX, ScaleY, Spacing, Angle, BorderStyle, Outline, Shadow, Alignment, MarginL, MarginR, MarginV, Encoding\n"
                f"Style: Default,Arial Black,{fsz},&H0000D6FF,&H0000D6FF,&H00120D08,&H00000000,1,0,0,0,100,100,0,0,1,4,2,5,40,40,40,1\n\n"
                "[Events]\nFormat: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text\n"
                f"Dialogue: 0,{_fmt_ass_time(t_s)},{_fmt_ass_time(t_e)},Default,,0,0,0,,{{\\pos({sx},{sy})\\fscx135\\fscy135\\t(0,{slam_ms},\\fscx100\\fscy100)}}{word}\n"
            )
            atomic_write_text(ass_p, ass_body, encoding="utf-8")
            vf = f"{norm_vf},ass=slam.ass,fps={fps},setsar=1,format=yuv420p"
            cmd = [str(cfg.ffmpeg_bin), "-y", "-t", f"{dur:.4f}", "-i", str(input_mp4.resolve()), "-vf", vf, "-map", "0:v", *aud_args, "-c:v", "libx264", "-preset", "ultrafast", "-pix_fmt", "yuv420p", str(output_mp4.resolve())]
            subprocess.run(cmd, check=True, capture_output=True, cwd=str(tmp_dir))
            cmd = None
        elif effect_name == "golden_hour_slider":
            t_s, t_e = _rel_window(dur, start_frac=0.18, span_frac=0.45, max_span_sec=0.8)
            span = max(0.05, t_e - t_s)
            bar_w = max(3, int(min(width, height) * 0.006))
            fc = (
                f"[0:v]{norm_vf},split=2[raw][w0];"
                "[w0]colortemperature=temperature=3600:mix=0.9,colorbalance=rm=0.06:bm=-0.04,eq=saturation=1.15[warm];"
                f"color=white@0.95:s={bar_w}x{height}:r={fps}:d={dur:.4f}[bar];"
                f"[raw][warm]overlay=x='if(lt(t,{t_s:.4f}),-W,if(lt(t,{t_e:.4f}),-W+(t-{t_s:.4f})/{span:.4f}*W,0))':y=0[ov];"
                f"[ov][bar]overlay=x='if(lt(t,{t_s:.4f}),-{bar_w * 2},if(lt(t,{t_e:.4f}),(t-{t_s:.4f})/{span:.4f}*W,W))':y=0,fps={fps},setsar=1,format=yuv420p[vout]"
            )
            cmd = [str(cfg.ffmpeg_bin), "-y", "-t", f"{dur:.4f}", "-i", str(input_mp4), "-filter_complex", fc, "-map", "[vout]", *aud_args, "-c:v", "libx264", "-preset", "ultrafast", str(output_mp4)]
        elif effect_name == "moody_grade":
            vf = f"{norm_vf},curves=all='0/0.047 0.5/0.48 1/0.863',eq=saturation=0.85,vignette=angle=PI/5,fps={fps},setsar=1,format=yuv420p"
            cmd = [str(cfg.ffmpeg_bin), "-y", "-t", f"{dur:.4f}", "-i", str(input_mp4), "-vf", vf, "-map", "0:v", *aud_args, "-c:v", "libx264", "-preset", "ultrafast", str(output_mp4)]
        elif effect_name == "cinema_bars_grain":
            bh = max(16, int(height * float(merged_params.get("bar_ratio", 0.11))))
            grain = int(merged_params.get("grain_strength", 6))
            vf = f"{norm_vf},drawbox=x=0:y=0:w=iw:h={bh}:color=0x05070B:t=fill,drawbox=x=0:y=ih-{bh}:w=iw:h={bh}:color=0x05070B:t=fill,noise=alls={grain}:allf=t,fps={fps},setsar=1,format=yuv420p"
            cmd = [str(cfg.ffmpeg_bin), "-y", "-t", f"{dur:.4f}", "-i", str(input_mp4), "-vf", vf, "-map", "0:v", *aud_args, "-c:v", "libx264", "-preset", "ultrafast", str(output_mp4)]
        elif effect_name == "rgb_glitch":
            shift = max(2, int(round(min(width, height) * float(merged_params.get("shift_px", 8)) / 540.0)))
            t_s, t_e = _rel_window(dur, start_frac=0.22, span_frac=0.35, max_span_sec=0.35)
            vf = f"{norm_vf},rgbashift=rh=-{shift}:bh={shift}:enable='between(t,{t_s:.4f},{t_e:.4f})',fps={fps},setsar=1,format=yuv420p"
            cmd = [str(cfg.ffmpeg_bin), "-y", "-t", f"{dur:.4f}", "-i", str(input_mp4), "-vf", vf, "-map", "0:v", *aud_args, "-c:v", "libx264", "-preset", "ultrafast", str(output_mp4)]
        elif effect_name == "bw_beat":
            t_s, t_e = _rel_window(dur, start_frac=0.22, span_frac=0.42, max_span_sec=0.65)
            con = float(merged_params.get("contrast", 1.15))
            vf = f"{norm_vf},hue=s=0:enable='between(t,{t_s:.4f},{t_e:.4f})',eq=contrast={con:.2f}:enable='between(t,{t_s:.4f},{t_e:.4f})',fps={fps},setsar=1,format=yuv420p"
            cmd = [str(cfg.ffmpeg_bin), "-y", "-t", f"{dur:.4f}", "-i", str(input_mp4), "-vf", vf, "-map", "0:v", *aud_args, "-c:v", "libx264", "-preset", "ultrafast", str(output_mp4)]
        elif effect_name == "punch_zoom":
            scale_f = max(1.05, float(merged_params.get("scale", 1.15)))
            t_s, t_e = _rel_window(dur, start_frac=0.18, span_frac=0.52, max_span_sec=0.75)
            fc = (
                f"[0:v]{norm_vf},split=2[pz_base][pz_in];"
                f"[pz_in]crop=iw/{scale_f:.3f}:ih/{scale_f:.3f}:(iw-iw/{scale_f:.3f})/2:(ih-ih/{scale_f:.3f})/2,scale={width}:{height},setsar=1[pz_z];"
                f"[pz_base][pz_z]overlay=0:0:enable='between(t,{t_s:.4f},{t_e:.4f})',fps={fps},setsar=1,format=yuv420p[vout]"
            )
            cmd = [str(cfg.ffmpeg_bin), "-y", "-t", f"{dur:.4f}", "-i", str(input_mp4), "-filter_complex", fc, "-map", "[vout]", *aud_args, "-c:v", "libx264", "-preset", "ultrafast", str(output_mp4)]
        elif effect_name == "whip_pan_blur":
            t_s, t_e = _rel_window(dur, start_frac=0.26, span_frac=0.38, max_span_sec=0.35)
            blur_x = max(6, int(round(width * 20.0 / 540.0)))
            vf = f"{norm_vf},avgblur=sizeX={blur_x}:sizeY=1:enable='between(t,{t_s:.4f},{t_e:.4f})',fps={fps},setsar=1,format=yuv420p"
            cmd = [str(cfg.ffmpeg_bin), "-y", "-t", f"{dur:.4f}", "-i", str(input_mp4), "-vf", vf, "-map", "0:v", *aud_args, "-c:v", "libx264", "-preset", "ultrafast", str(output_mp4)]
        elif effect_name == "light_leak":
            t_s, t_e = _rel_window(dur, start_frac=0.25, span_frac=0.40, max_span_sec=0.40)
            op = float(merged_params.get("opacity", 0.40))
            fc = (
                f"[0:v]{norm_vf},split=2[b][g0];"
                "[g0]gblur=sigma=24,colorchannelmixer=rr=0.90:gg=0.78:bb=0.45[gl];"
                f"[b][gl]blend=all_mode=screen:all_opacity={op:.2f}:enable='between(t,{t_s:.4f},{t_e:.4f})',fps={fps},setsar=1,format=yuv420p[vout]"
            )
            cmd = [str(cfg.ffmpeg_bin), "-y", "-t", f"{dur:.4f}", "-i", str(input_mp4), "-filter_complex", fc, "-map", "[vout]", *aud_args, "-c:v", "libx264", "-preset", "ultrafast", str(output_mp4)]
        elif effect_name == "spotlight":
            ang = str(merged_params.get("vignette_angle") or "PI/3.2")
            vf = f"{norm_vf},vignette=angle={ang},fps={fps},setsar=1,format=yuv420p"
            cmd = [str(cfg.ffmpeg_bin), "-y", "-t", f"{dur:.4f}", "-i", str(input_mp4), "-vf", vf, "-map", "0:v", *aud_args, "-c:v", "libx264", "-preset", "ultrafast", str(output_mp4)]
        elif effect_name == "speed_ramp":
            # Exact duration-preserving velocity ramp: outer 50% slows, middle 50% accelerates -> O(dur) == dur
            v_mid = max(1.15, min(3.0, float(merged_params.get("peak_speed", 1.8))))
            v_out = 0.5 / (1.0 - 0.5 / v_mid)
            t1 = dur * 0.25
            t2 = dur * 0.75
            o1 = t1 / v_out
            o2 = o1 + (t2 - t1) / v_mid
            setpts_expr = (
                f"(if(lt(T,{t1:.6f}),T/{v_out:.6f},"
                f"if(lt(T,{t2:.6f}),{o1:.6f}+(T-{t1:.6f})/{v_mid:.6f},"
                f"{o2:.6f}+(T-{t2:.6f})/{v_out:.6f})))/TB"
            )
            vf = (
                f"{norm_vf},setpts='{setpts_expr}',"
                f"fps={fps},tpad=stop_mode=clone:stop_duration=0.06,trim=duration={dur:.4f},setpts=PTS-STARTPTS,setsar=1,format=yuv420p"
            )
            cmd = [str(cfg.ffmpeg_bin), "-y", "-t", f"{dur:.4f}", "-i", str(input_mp4), "-vf", vf, "-map", "0:v", *aud_args, "-t", f"{dur:.4f}", "-c:v", "libx264", "-preset", "ultrafast", str(output_mp4)]
        elif effect_name == "camera_shake_impact":
            amp = max(4, int(round(min(width, height) * float(merged_params.get("amplitude_px", 14)) / 540.0)))
            t_s, t_e = _rel_window(dur, start_frac=0.22, span_frac=0.40, max_span_sec=float(merged_params.get("duration_sec", 0.30)))
            cw_c = max(64, int(width * 0.92) // 2 * 2)
            ch_c = max(64, int(height * 0.92) // 2 * 2)
            x_e = f"(iw-{cw_c})/2+if(between(t,{t_s:.4f},{t_e:.4f}),{amp}*exp(-6*(t-{t_s:.4f}))*sin(55*(t-{t_s:.4f})),0)"
            y_e = f"(ih-{ch_c})/2+if(between(t,{t_s:.4f},{t_e:.4f}),{int(amp * 0.7)}*exp(-6*(t-{t_s:.4f}))*cos(48*(t-{t_s:.4f})),0)"
            vf = f"{norm_vf},crop={cw_c}:{ch_c}:'{x_e}':'{y_e}',scale={width}:{height},fps={fps},setsar=1,format=yuv420p"
            cmd = [str(cfg.ffmpeg_bin), "-y", "-t", f"{dur:.4f}", "-i", str(input_mp4), "-vf", vf, "-map", "0:v", *aud_args, "-c:v", "libx264", "-preset", "ultrafast", str(output_mp4)]
        elif effect_name == "film_burn_transition":
            op = float(merged_params.get("opacity", 0.45))
            t_s, t_e = _rel_window(dur, start_frac=0.22, span_frac=0.45, max_span_sec=float(merged_params.get("duration_sec", 0.35)))
            d_span = max(0.06, t_e - t_s)
            t_m = t_s + d_span * 0.5
            fc = (
                f"[0:v]{norm_vf},format=gbrp,split=2[fb_base][fb_g];"
                f"[fb_g]gblur=sigma=32,colorchannelmixer=rr=1.0:gg=0.58:bb=0.22,"
                f"fade=t=in:st={t_s:.4f}:d={d_span * 0.5:.4f}:color=black,"
                f"fade=t=out:st={t_m:.4f}:d={d_span * 0.5:.4f}:color=black[fb_burn];"
                f"[fb_base][fb_burn]blend=all_mode=screen:all_opacity={op:.2f}:enable='between(t,{t_s:.4f},{t_e:.4f})',fps={fps},setsar=1,format=yuv420p[vout]"
            )
            cmd = [str(cfg.ffmpeg_bin), "-y", "-t", f"{dur:.4f}", "-i", str(input_mp4), "-filter_complex", fc, "-map", "[vout]", *aud_args, "-c:v", "libx264", "-preset", "ultrafast", str(output_mp4)]
        elif effect_name == "crt_vhs_retro":
            spacing = max(2, int(merged_params.get("scanline_spacing", 4)))
            shift = max(1, int(round(min(width, height) * float(merged_params.get("chroma_shift_px", 3)) / 540.0)))
            noise_s = max(2, int(merged_params.get("noise_strength", 8)))
            vf = (
                f"{norm_vf},rgbashift=rh={shift}:bh=-{shift},"
                f"drawgrid=w=0:h={spacing}:t=1:c=black@0.28,"
                f"noise=alls={noise_s}:allf=t,vignette=angle=PI/4,fps={fps},setsar=1,format=yuv420p"
            )
            cmd = [str(cfg.ffmpeg_bin), "-y", "-t", f"{dur:.4f}", "-i", str(input_mp4), "-vf", vf, "-map", "0:v", *aud_args, "-c:v", "libx264", "-preset", "ultrafast", str(output_mp4)]
        elif effect_name == "lut_cinema_grade":
            custom_lut = merged_params.get("lut_path")
            lut_name = str(merged_params.get("lut_name") or "cinema_warm.cube")
            if custom_lut:
                lut_p = Path(str(custom_lut))
                grade_f = f"lut3d=file='{_escape_ffmpeg_filter_path(lut_p)}'" if lut_p.is_file() else "curves=r='0/0.025 0.5/0.53 1/0.98':g='0/0.022 0.5/0.50 1/0.95':b='0/0.035 0.5/0.46 1/0.88',eq=contrast=1.08:saturation=1.10"
            else:
                lut_p = DEFAULT_LUTS_DIR / lut_name
                grade_f = f"lut3d=file='{_escape_ffmpeg_filter_path(lut_p)}'" if lut_p.is_file() else "curves=r='0/0.025 0.5/0.53 1/0.98':g='0/0.022 0.5/0.50 1/0.95':b='0/0.035 0.5/0.46 1/0.88',eq=contrast=1.08:saturation=1.10"
            vf = f"{norm_vf},{grade_f},fps={fps},setsar=1,format=yuv420p"
            cmd = [str(cfg.ffmpeg_bin), "-y", "-t", f"{dur:.4f}", "-i", str(input_mp4), "-vf", vf, "-map", "0:v", *aud_args, "-c:v", "libx264", "-preset", "ultrafast", str(output_mp4)]
        elif effect_name == "recursive_zoom":
            w1 = max(32, int(width * 0.64) // 2 * 2)
            h1 = max(32, int(height * 0.64) // 2 * 2)
            w2 = max(32, int(width * 0.36) // 2 * 2)
            h2 = max(32, int(height * 0.36) // 2 * 2)
            b1 = max(2, int(min(width, height) * 0.006))
            fc = (
                f"[0:v]{norm_vf},split=3[rz0][rz1][rz2];"
                f"[rz1]scale={w1}:{h1},drawbox=x=0:y=0:w=iw:h=ih:color=0xF8FAFC@0.85:t={b1}[p1];"
                f"[rz2]scale={w2}:{h2},drawbox=x=0:y=0:w=iw:h=ih:color=0xF59E0B@0.95:t={b1}[p2];"
                f"[rz0][p1]overlay=x=(W-w)/2:y=(H-h)/2[o1];"
                f"[o1][p2]overlay=x=(W-w)/2:y=(H-h)/2,fps={fps},setsar=1,format=yuv420p[vout]"
            )
            cmd = [str(cfg.ffmpeg_bin), "-y", "-t", f"{dur:.4f}", "-i", str(input_mp4), "-filter_complex", fc, "-map", "[vout]", *aud_args, "-c:v", "libx264", "-preset", "ultrafast", str(output_mp4)]
        elif effect_name == "split_panel_quad":
            qw = max(32, (width // 2) // 2 * 2)
            qh = max(32, (height // 2) // 2 * 2)
            bpx = max(2, int(merged_params.get("border_px", 4)))
            fc = (
                f"[0:v]{norm_vf},split=4[q0][q1][q2][q3];"
                f"[q0]scale={qw}:{qh}[p0];"
                f"[q1]crop=iw*0.82:ih*0.82:iw*0.09:ih*0.09,scale={qw}:{qh},eq=saturation=1.18:contrast=1.08[p1];"
                f"[q2]scale={qw}:{qh},colortemperature=temperature=4000:mix=0.65[p2];"
                f"[q3]scale={qw}:{qh},hue=s=0.15,eq=contrast=1.15[p3];"
                f"[p0][p1][p2][p3]xstack=inputs=4:layout=0_0|w0_0|0_h0|w0_h0,scale={width}:{height},"
                f"drawbox=x=iw/2-{bpx//2}:y=0:w={bpx}:h=ih:color=0xF8FAFC@0.9:t=fill,"
                f"drawbox=x=0:y=ih/2-{bpx//2}:w=iw:h={bpx}:color=0xF8FAFC@0.9:t=fill,"
                f"fps={fps},setsar=1,format=yuv420p[vout]"
            )
            cmd = [str(cfg.ffmpeg_bin), "-y", "-t", f"{dur:.4f}", "-i", str(input_mp4), "-filter_complex", fc, "-map", "[vout]", *aud_args, "-c:v", "libx264", "-preset", "ultrafast", str(output_mp4)]
        elif effect_name == "three_options_abc":
            cw_col = max(32, (width // 3) // 2 * 2)
            ov_dir = _render_three_options_overlay_frames(width, height, fps, dur, merged_params, tmp_dir / "abc_ov")
            fc = (
                f"[0:v]{norm_vf},split=3[s0][s1][s2];"
                f"[s0]crop=iw/3:ih:0:0,scale={cw_col}:{height},colortemperature=temperature=7600:mix=0.55[c0];"
                f"[s1]crop=iw/3:ih:iw/3:0,scale={cw_col}:{height},colortemperature=temperature=4200:mix=0.70,eq=saturation=1.14[c1];"
                f"[s2]crop=iw/3:ih:2*iw/3:0,scale={cw_col}:{height},eq=contrast=1.22:saturation=0.75[c2];"
                f"[c0][c1][c2]hstack=inputs=3,scale={width}:{height}[bg];"
                f"[1:v]fps={fps},format=rgba[ov];"
                f"[bg][ov]overlay=0:0:shortest=1,fps={fps},setsar=1,format=yuv420p[vout]"
            )
            cmd = [
                str(cfg.ffmpeg_bin), "-y", "-t", f"{dur:.4f}", "-i", str(input_mp4),
                "-framerate", str(fps), "-i", str(ov_dir / "f_%04d.png"),
                "-filter_complex", fc, "-map", "[vout]", *aud_args, "-t", f"{dur:.4f}", "-c:v", "libx264", "-preset", "ultrafast", str(output_mp4),
            ]
        else:  # before_after_slider
            t_s, t_e = _rel_window(dur, start_frac=0.14, span_frac=0.55, max_span_sec=0.85)
            span = max(0.05, t_e - t_s)
            fc = (
                f"[0:v]{norm_vf},split=2[raw][enh0];"
                "[enh0]eq=contrast=1.12:saturation=1.18[enh];"
                f"[raw][enh]overlay=x='if(lt(t,{t_s:.4f}),-W/2,if(lt(t,{t_e:.4f}),-W+(t-{t_s:.4f})/{span:.4f}*W,0))':y=0,fps={fps},setsar=1,format=yuv420p[vout]"
            )
            cmd = [str(cfg.ffmpeg_bin), "-y", "-t", f"{dur:.4f}", "-i", str(input_mp4), "-filter_complex", fc, "-map", "[vout]", *aud_args, "-c:v", "libx264", "-preset", "ultrafast", str(output_mp4)]
        if cmd is not None:
            subprocess.run(cmd, check=True, capture_output=True)

    elif tier == "B":
        ov_dir = _render_tier_b_overlay_frames(effect_name, width, height, fps, dur, merged_params, tmp_dir / "ov")
        fc = f"[0:v]{norm_vf}[base];[1:v]fps={fps},format=rgba[ov];[base][ov]overlay=0:0:shortest=1,fps={fps},setsar=1,format=yuv420p[vout]"
        cmd = [
            str(cfg.ffmpeg_bin),
            "-y",
            "-t",
            f"{dur:.4f}",
            "-i",
            str(input_mp4),
            "-framerate",
            str(fps),
            "-i",
            str(ov_dir / "f_%04d.png"),
            "-filter_complex",
            fc,
            "-map",
            "[vout]",
            *aud_args,
            "-t",
            f"{dur:.4f}",
            "-c:v",
            "libx264",
            "-preset",
            "ultrafast",
            str(output_mp4),
        ]
        subprocess.run(cmd, check=True, capture_output=True)

    else:  # Tier C: u2netp ONNX person cutout compositing
        cap = cv2.VideoCapture(str(input_mp4))
        out_frames_dir = tmp_dir / "cut_frames"
        out_frames_dir.mkdir(parents=True, exist_ok=True)
        n_frames = max(2, int(round(dur * fps)))
        min_dim = min(width, height)
        for fi in range(n_frames):
            ok, fr = cap.read()
            if not ok or fr is None:
                cap.set(cv2.CAP_PROP_POS_FRAMES, 0)
                ok, fr = cap.read()
                if not ok or fr is None:
                    fr = np.zeros((height, width, 3), dtype=np.uint8)
            fr_rsz = cv2.resize(fr, (width, height))
            mask = extract_person_mask(fr_rsz, cfg, input_size=int(merged_params.get("input_cutout_size", 256)))
            m3 = mask[..., None]
            prog = fi / max(1, n_frames - 1)
            bg = cv2.GaussianBlur(fr_rsz, (25, 25), 0)
            bg = (bg.astype(np.float32) * 0.45).astype(np.uint8)

            if effect_name == "text_behind_head":
                txt = str(merged_params.get("word") or "EDGE").upper()[:12]
                font_sc = max(1.4, min_dim / 260.0)
                txt_x = int(width * (0.28 if width > height else 0.14))
                txt_y = int(height * (0.38 if width > height else 0.44))
                cv2.putText(bg, txt, (txt_x, txt_y), cv2.FONT_HERSHEY_DUPLEX, font_sc, (235, 240, 248), max(4, min_dim // 90), cv2.LINE_AA)
                comp = (fr_rsz * m3 + bg * (1.0 - m3)).astype(np.uint8)
            elif effect_name == "face_bubble":
                comp = (fr_rsz * m3 + bg * (1.0 - m3)).astype(np.uint8)
                rad = int(min_dim * 0.34)
                cv2.circle(comp, (width // 2, int(height * 0.48)), rad, (132, 204, 22), max(3, min_dim // 135), cv2.LINE_AA)
            elif effect_name == "clones":
                fg_only = (fr_rsz * m3).astype(np.float32)
                comp_f = bg.astype(np.float32).copy()
                shift = int(width * (0.18 if width > height else 0.24))
                for dx in (-shift, shift):
                    M = np.float32([[1, 0, dx], [0, 1, 0]])
                    sh_fg = cv2.warpAffine(fg_only, M, (width, height))
                    sh_m = cv2.warpAffine(mask, M, (width, height))[..., None] * 0.75
                    comp_f = sh_fg * 0.75 + comp_f * (1.0 - sh_m)
                comp = np.clip(fr_rsz * m3 + comp_f * (1.0 - m3), 0, 255).astype(np.uint8)
            elif effect_name == "sticker_freeze":
                k_sz = max(9, int(round(17 * min_dim / 540.0)) | 1)
                k = cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (k_sz, k_sz))
                dil = cv2.dilate((mask > 0.45).astype(np.uint8), k).astype(np.float32)[..., None]
                sticker_bg = np.full_like(fr_rsz, (242, 238, 228))
                with_border = (sticker_bg * dil + bg * (1.0 - dil)).astype(np.uint8)
                comp = (fr_rsz * m3 + with_border * (1.0 - m3)).astype(np.uint8)
            elif effect_name == "3x3_wall":
                tile_w, tile_h = max(16, width // 3), max(16, height // 3)
                tile = cv2.resize(fr_rsz, (tile_w, tile_h))
                wall = np.tile(tile, (3, 3, 1))
                wall = cv2.resize(wall, (width, height))
                comp = (fr_rsz * m3 + wall * (1.0 - m3)).astype(np.uint8)
            elif effect_name == "cutout_checkerboard":
                tile_px = max(12, int(round(min_dim * float(merged_params.get("tile_px", 28)) / 540.0)))
                yy, xx = np.indices((height, width))
                cb_mask = (((xx // tile_px) + (yy // tile_px)) % 2) == 0
                cb_img = np.empty_like(fr_rsz)
                cb_img[cb_mask] = (232, 236, 242)
                cb_img[~cb_mask] = (176, 184, 196)
                # Momentarily swap background inside [0.15, 0.85] then restore
                if prog < 0.15:
                    mix = prog / 0.15
                elif prog > 0.85:
                    mix = (1.0 - prog) / 0.15
                else:
                    mix = 1.0
                bg_layer = (cb_img.astype(np.float32) * mix + fr_rsz.astype(np.float32) * (1.0 - mix))
                comp = np.clip(fr_rsz * m3 + bg_layer * (1.0 - m3), 0, 255).astype(np.uint8)
            elif effect_name == "pov_carousel_spin":
                n_cards = max(3, int(merged_params.get("cards", 5)))
                comp_f = bg.astype(np.float32).copy()
                # Draw cards back-to-front by depth sin(ang)
                card_states = []
                for ci in range(n_cards):
                    ang = prog * 2 * math.pi + ci * (2 * math.pi / float(n_cards))
                    depth = math.sin(ang)
                    card_states.append((depth, ang))
                for depth, ang in sorted(card_states, key=lambda x: x[0]):
                    scale_c = 0.72 + 0.28 * ((depth + 1.0) * 0.5)
                    ox = int(width * 0.5 + math.cos(ang) * width * 0.36)
                    oy = int(height * 0.52 + depth * height * 0.10)
                    cw_c = max(36, int(min_dim * 0.22 * scale_c))
                    ch_c = max(48, int(min_dim * 0.30 * scale_c))
                    card = cv2.resize(fr_rsz, (cw_c, ch_c))
                    cv2.rectangle(card, (0, 0), (cw_c - 1, ch_c - 1), (56, 189, 248), max(2, min_dim // 180))
                    x0 = max(0, min(width - cw_c, ox - cw_c // 2))
                    y0 = max(0, min(height - ch_c, oy - ch_c // 2))
                    comp_f[y0 : y0 + ch_c, x0 : x0 + cw_c] = card
                comp = np.clip(fr_rsz * m3 + comp_f * (1.0 - m3), 0, 255).astype(np.uint8)
            elif effect_name == "depth_parallax_25d":
                bg_z = 1.0 + (float(merged_params.get("bg_zoom", 1.12)) - 1.0) * prog
                fg_z = 1.0 + (float(merged_params.get("fg_zoom", 1.04)) - 1.0) * prog
                # Background defocused + zoom + gentle horizontal drift
                bw_c, bh_c = max(32, int(width / bg_z)), max(32, int(height / bg_z))
                bx0 = max(0, min(width - bw_c, (width - bw_c) // 2 + int((prog - 0.5) * width * 0.03)))
                by0 = max(0, min(height - bh_c, (height - bh_c) // 2))
                bg_crop = cv2.resize(fr_rsz[by0 : by0 + bh_c, bx0 : bx0 + bw_c], (width, height))
                k_blur = max(11, int(round(int(merged_params.get("bg_blur", 21)) * min_dim / 540.0)) | 1)
                bg_blur = (cv2.GaussianBlur(bg_crop, (k_blur, k_blur), 0).astype(np.float32) * 0.72)
                # Foreground cutout subtle push-in
                fw_c, fh_c = max(32, int(width / fg_z)), max(32, int(height / fg_z))
                fx0, fy0 = (width - fw_c) // 2, (height - fh_c) // 2
                fg_zoomed = cv2.resize(fr_rsz[fy0 : fy0 + fh_c, fx0 : fx0 + fw_c], (width, height))
                m_zoomed = cv2.resize(mask[fy0 : fy0 + fh_c, fx0 : fx0 + fw_c], (width, height))[..., None]
                comp = np.clip(fg_zoomed * m_zoomed + bg_blur * (1.0 - m_zoomed), 0, 255).astype(np.uint8)
            else:  # orbit_ring
                comp_f = bg.astype(np.float32).copy()
                n_cards = max(4, int(merged_params.get("cards", 6)))
                for ci in range(n_cards):
                    ang = prog * 2 * math.pi + ci * (2 * math.pi / float(n_cards))
                    ox = int(width * 0.5 + math.cos(ang) * width * 0.34)
                    oy = int(height * 0.46 + math.sin(ang) * height * 0.12)
                    cw_c, ch_c = max(40, int(min_dim * 0.17)), max(56, int(min_dim * 0.24))
                    card = cv2.resize(fr_rsz, (cw_c, ch_c))
                    x0 = max(0, min(width - cw_c, ox - cw_c // 2))
                    y0 = max(0, min(height - ch_c, oy - ch_c // 2))
                    cv2.rectangle(card, (0, 0), (cw_c - 1, ch_c - 1), (212, 175, 55), max(2, min_dim // 180))
                    comp_f[y0 : y0 + ch_c, x0 : x0 + cw_c] = card
                comp = np.clip(fr_rsz * m3 + comp_f * (1.0 - m3), 0, 255).astype(np.uint8)

            cv2.imwrite(str(out_frames_dir / f"c_{fi:04d}.jpg"), comp)
        cap.release()
        cmd = [
            str(cfg.ffmpeg_bin),
            "-y",
            "-framerate",
            str(fps),
            "-i",
            str(out_frames_dir / "c_%04d.jpg"),
            "-t",
            f"{dur:.4f}",
            "-i",
            str(input_mp4),
            "-map",
            "0:v",
            "-map",
            "1:a?",
            "-vf",
            f"scale=in_range=full:out_range=tv,fps={fps},setsar=1,format=yuv420p",
            "-c:v",
            "libx264",
            "-preset",
            "ultrafast",
            "-pix_fmt",
            "yuv420p",
            "-c:a",
            "aac",
            "-ar",
            "48000",
            "-ac",
            "2",
            "-t",
            f"{dur:.4f}",
            str(output_mp4),
        ]
        subprocess.run(cmd, check=True, capture_output=True)

    render_sec = round(time.perf_counter() - t0, 3)

    # Save representative mid-frame JPG
    cap_o = cv2.VideoCapture(str(output_mp4))
    tot = max(1, int(cap_o.get(cv2.CAP_PROP_FRAME_COUNT) or 1))
    cap_o.set(cv2.CAP_PROP_POS_FRAMES, min(tot - 1, int(tot * 0.45)))
    ok_o, fr_o = cap_o.read()
    cap_o.release()
    frame_jpg = output_mp4.with_suffix(".jpg")
    if ok_o and fr_o is not None:
        cv2.imwrite(str(frame_jpg), fr_o)

    shutil.rmtree(tmp_dir, ignore_errors=True)
    return {
        "ok": output_mp4.is_file(),
        "effect": effect_name,
        "tier": tier,
        "implementation": spec["implementation"],
        "cost_class": spec["cost_class"],
        "render_sec": render_sec,
        "out_mp4": str(output_mp4),
        "frame_jpg": str(frame_jpg),
    }


def build_tier_contact_sheet(results: list[dict[str, Any]], out_jpg: Path, *, title: str) -> Path:
    """Assemble labeled verification frames for a tier into a compact contact sheet."""
    import cv2
    import numpy as np

    valid = [r for r in results if r.get("frame_jpg") and Path(str(r["frame_jpg"])).is_file()]
    if not valid:
        raise ValueError(f"No frames available to build contact sheet {out_jpg}")
    cols = min(4, len(valid))
    rows = (len(valid) + cols - 1) // cols
    tw, th = 270, 480
    hdr_h = 36
    canvas = np.zeros((hdr_h + rows * th, cols * tw, 3), dtype=np.uint8)
    canvas[:, :] = (14, 16, 22)
    cv2.putText(canvas, title[:70], (10, 24), cv2.FONT_HERSHEY_SIMPLEX, 0.6, (240, 244, 248), 2, cv2.LINE_AA)
    for idx, rec in enumerate(valid):
        r, c = divmod(idx, cols)
        im = cv2.imread(str(rec["frame_jpg"]))
        if im is None:
            continue
        rsz = cv2.resize(im, (tw, th))
        y0, x0 = hdr_h + r * th, c * tw
        canvas[y0 : y0 + th, x0 : x0 + tw] = rsz
        lbl = f"{rec['effect']} ({rec['render_sec']:.2f}s)"
        cv2.rectangle(canvas, (x0, y0), (x0 + tw, y0 + 24), (0, 0, 0), -1)
        cv2.putText(canvas, lbl[:34], (x0 + 6, y0 + 17), cv2.FONT_HERSHEY_SIMPLEX, 0.44, (132, 204, 22), 1, cv2.LINE_AA)
    out_jpg.parent.mkdir(parents=True, exist_ok=True)
    cv2.imwrite(str(out_jpg), canvas, [int(cv2.IMWRITE_JPEG_QUALITY), 88])
    return out_jpg
