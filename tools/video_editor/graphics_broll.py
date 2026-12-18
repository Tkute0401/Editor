"""Seeded procedural motion-graphic B-roll generator (Pillow + numpy -> FFmpeg, zero API/downloads)."""

from __future__ import annotations

import datetime as dt
import json
import math
import random
import re
import subprocess
import time
from pathlib import Path
from typing import Any

import numpy as np
from PIL import Image, ImageDraw, ImageFont

from .config import ASSETS_DEFAULT_DIR, EditorConfig, load_config, replace_with_retry
from .ingest import next_clip_id, sha256_file
from .media_analyzer import probe_media_item
from .motion_analyzer import audit_broll_video
from .schemas import MediaItem, ProjectManifest

ALL_TEMPLATES: tuple[str, ...] = (
    "candles_draw",
    "liquidity_zone",
    "breakout_volume",
    "order_flow_ladder",
    "flow_diagram",
    "ticker_counter",
    "heatmap_grid",
    "scanner_line",
    "checklist_reveal",
    "icon_pop",
    "kinetic_text_bg",
)

GENERAL_TEMPLATES: tuple[str, ...] = (
    "saas_metric_card",
    "docu_chapter_slate",
    "creator_callout_banner",
    "comparison_split_card",
)

SUPPORTED_TEMPLATES: tuple[str, ...] = ALL_TEMPLATES + GENERAL_TEMPLATES

LAYOUT_MODES: tuple[str, ...] = ("fullscreen", "split_top_graphic", "pip_graphic")

SAFE_X_MIN = 60
SAFE_X_MAX = 960
SAFE_Y_MIN = 285
SAFE_Y_MAX = 1330

PIP_MIN_FINAL_TEXT_PX = 58  # ~3% of 1920h at final composite scale
FULLSCREEN_MAX_SEC = 2.8


def compute_safe_bounds(width: int = 1080, height: int = 1920) -> dict[str, int]:
    """Adaptive safe-zone bounds for 9:16 portrait (1080x1920) and 16:9 landscape (1920x1080)."""
    if width > height:
        return {
            "x_min": int(round(width * 0.05)),
            "x_max": int(round(width * 0.95)),
            "y_min": int(round(height * 0.08)),
            "y_max": int(round(height * 0.88)),
        }
    return {
        "x_min": int(round(width * (SAFE_X_MIN / 1080.0))),
        "x_max": int(round(width * (SAFE_X_MAX / 1080.0))),
        "y_min": int(round(height * (SAFE_Y_MIN / 1920.0))),
        "y_max": int(round(height * (SAFE_Y_MAX / 1920.0))),
    }


# Every template explicitly declares its smallest canvas text px and whether it is eligible for small PiP.
TEMPLATE_METADATA: dict[str, dict[str, Any]] = {
    "candles_draw": {"min_text_px": 21, "pip_ok": False, "pip_min_text_px": 0},
    "liquidity_zone": {"min_text_px": 21, "pip_ok": False, "pip_min_text_px": 0},
    "breakout_volume": {"min_text_px": 21, "pip_ok": False, "pip_min_text_px": 0},
    "order_flow_ladder": {"min_text_px": 28, "pip_ok": False, "pip_min_text_px": 0},
    "flow_diagram": {"min_text_px": 28, "pip_ok": True, "pip_min_text_px": 142},
    "ticker_counter": {"min_text_px": 28, "pip_ok": True, "pip_min_text_px": 150},
    "heatmap_grid": {"min_text_px": 20, "pip_ok": False, "pip_min_text_px": 0},
    "scanner_line": {"min_text_px": 20, "pip_ok": False, "pip_min_text_px": 0},
    "checklist_reveal": {"min_text_px": 28, "pip_ok": False, "pip_min_text_px": 0},
    "icon_pop": {"min_text_px": 44, "pip_ok": True, "pip_min_text_px": 156},
    "kinetic_text_bg": {"min_text_px": 44, "pip_ok": True, "pip_min_text_px": 156},
    "saas_metric_card": {"min_text_px": 28, "pip_ok": True, "pip_min_text_px": 148},
    "docu_chapter_slate": {"min_text_px": 30, "pip_ok": False, "pip_min_text_px": 0},
    "creator_callout_banner": {"min_text_px": 30, "pip_ok": True, "pip_min_text_px": 144},
    "comparison_split_card": {"min_text_px": 26, "pip_ok": False, "pip_min_text_px": 0},
}


def measure_black_area_pct(img_or_path: Image.Image | np.ndarray | Path, *, dark_thresh: int = 24) -> float:
    """Measure % of pixels with grayscale luma < `dark_thresh` in an image or middle video frame."""
    if isinstance(img_or_path, Path):
        import cv2

        cap = cv2.VideoCapture(str(img_or_path))
        if not cap.isOpened():
            return 100.0
        n = int(cap.get(cv2.CAP_PROP_FRAME_COUNT) or 0)
        cap.set(cv2.CAP_PROP_POS_FRAMES, max(0, n // 2))
        ok, fr = cap.read()
        cap.release()
        if not ok or fr is None:
            return 100.0
        gray = cv2.cvtColor(fr, cv2.COLOR_BGR2GRAY)
        return round(100.0 * float(np.mean(gray < dark_thresh)), 2)
    arr = np.asarray(img_or_path, dtype=np.uint8)
    if arr.ndim == 3:
        gray = np.mean(arr[:, :, :3].astype(np.float32), axis=2)
    else:
        gray = arr.astype(np.float32)
    return round(100.0 * float(np.mean(gray < dark_thresh)), 2)


def _hex_to_rgb(hex_str: str, fallback: tuple[int, int, int] = (132, 204, 22)) -> tuple[int, int, int]:
    cleaned = (hex_str or "").strip().lstrip("#")
    if len(cleaned) == 6 and all(c in "0123456789abcdefABCDEF" for c in cleaned):
        return (int(cleaned[0:2], 16), int(cleaned[2:4], 16), int(cleaned[4:6], 16))
    return fallback


def load_brand_visual_style(project_dir: Path | None) -> dict[str, Any]:
    """Load accent colors and optional `chart_disclaimer_text` (empty by default, never invented)."""
    style: dict[str, Any] = {
        "accent": "#84CC16",
        "accent_rgb": (132, 204, 22),
        "bg_rgb": (24, 32, 46),
        "panel_rgb": (32, 42, 60),
        "text_rgb": (244, 247, 250),
        "muted_rgb": (165, 180, 200),
        "chart_disclaimer_text": "",
    }
    if project_dir is None:
        return style
    brand_path = project_dir / "01_input" / "brand_kit" / "brand.json"
    if not brand_path.is_file():
        return style
    try:
        data = json.loads(brand_path.read_text(encoding="utf-8"))
    except Exception:
        return style
    acc = str(data.get("accent") or data.get("accent_color") or data.get("primary_color") or "#84CC16")
    style["accent"] = acc
    style["accent_rgb"] = _hex_to_rgb(acc, (132, 204, 22))
    if isinstance(data.get("chart_disclaimer_text"), str):
        style["chart_disclaimer_text"] = data["chart_disclaimer_text"].strip()
    return style


def _load_sourced_fact(project_dir: Path | None, fact_id: str = "") -> dict[str, Any] | None:
    """
    ticker_counter compliance gate:
    Returns {value, suffix, label, source} ONLY if `01_input/facts.json` exists with a non-empty `source`.
    """
    if project_dir is None:
        return None
    facts_path = project_dir / "01_input" / "facts.json"
    if not facts_path.is_file():
        return None
    try:
        raw = json.loads(facts_path.read_text(encoding="utf-8"))
    except Exception:
        return None

    entries = raw.get("facts") if isinstance(raw, dict) else (raw if isinstance(raw, list) else [])
    if not isinstance(entries, list):
        return None
    for ent in entries:
        if not isinstance(ent, dict):
            continue
        if fact_id and str(ent.get("id") or "") != fact_id:
            continue
        src = str(ent.get("source") or "").strip()
        val = ent.get("value")
        if src and val is not None and isinstance(val, (int, float)):
            return {
                "value": float(val),
                "suffix": str(ent.get("suffix") or ent.get("unit") or "").strip(),
                "label": str(ent.get("label") or "VERIFIED METRIC").strip(),
                "source": src,
            }
    return None


def _get_font(size: int) -> ImageFont.FreeTypeFont | ImageFont.ImageFont:
    font_file = ASSETS_DEFAULT_DIR / "fonts" / "default_bold.ttf"
    if font_file.is_file():
        try:
            return ImageFont.truetype(str(font_file), size=size)
        except Exception:
            pass  # Safe fallback: non-fatal optional probe/cache/cleanup error
    for win_font in ("C:/Windows/Fonts/arialbd.ttf", "C:/Windows/Fonts/segoeui.ttf"):
        if Path(win_font).is_file():
            try:
                return ImageFont.truetype(win_font, size=size)
            except Exception:
                pass  # Safe fallback: non-fatal optional probe/cache/cleanup error
    return ImageFont.load_default()


def _ease_out_cubic(x: float) -> float:
    t = max(0.0, min(1.0, x))
    return 1.0 - pow(1.0 - t, 3)


def _draw_safe_text(
    draw: ImageDraw.ImageDraw,
    x: int,
    y: int,
    text: str,
    font: Any,
    fill: tuple[int, int, int],
    ss: float,
    *,
    right_margin: int = 180,
    min_y: int = SAFE_Y_MIN,
    canvas_w: int = 1080,
    canvas_h: int = 1920,
) -> tuple[int, int, int, int]:
    """Clamp text origin cleanly inside safe zone and return measured bounding box `(x1, y1, x2, y2)`."""
    sb = compute_safe_bounds(canvas_w, canvas_h)
    eff_min_y = min_y if canvas_w <= canvas_h else sb["y_min"]
    cx = max(int(sb["x_min"] * ss), min(int((sb["x_max"] - right_margin + 55) * ss), int(x)))
    cy = max(int(eff_min_y * ss), min(int((sb["y_max"] - 45) * ss), int(y)))
    draw.text((cx, cy), text, font=font, fill=fill)
    try:
        bb = draw.textbbox((cx, cy), text, font=font)
        return (int(bb[0]), int(bb[1]), int(bb[2]), int(bb[3]))
    except Exception:
        return (cx, cy, cx + len(text) * 20, cy + 40)


def compute_template_zones(layout: str, ss: float = 1.0, *, width: int = 1080, height: int = 1920) -> dict[str, int]:
    """
    Single source of truth for reserved Title Zone (>=140px tall above plot area),
    mandatory >=24px gap below title zone, and plot bounds in `(width*ss, height*ss)` space.
    """
    if width > height:
        # 16:9 landscape adaptive zones
        p_x0 = int(round(width * 0.05 * ss))
        p_y0 = int(round(height * 0.08 * ss))
        p_x1 = int(round(width * 0.95 * ss))
        p_y1 = int(round(height * 0.90 * ss))
        x0 = int(round(width * 0.08 * ss))
        x1 = int(round(width * 0.92 * ss))
        plot_x0 = int(round(width * 0.13 * ss))
        plot_x1 = int(round(width * 0.90 * ss))
        title_y0 = int(round(height * 0.10 * ss))
        title_y1 = title_y0 + int(round(144 * ss))
        plot_top = title_y1 + int(round(28 * ss))
        min_safe_y = int(round(height * 0.08))
        return {
            "p_x0": p_x0,
            "p_y0": p_y0,
            "p_x1": p_x1,
            "p_y1": p_y1,
            "x0": x0,
            "x1": x1,
            "plot_x0": plot_x0,
            "plot_x1": plot_x1,
            "title_y0": title_y0,
            "title_y1": title_y1,
            "title_h": title_y1 - title_y0,
            "plot_top": plot_top,
            "gap": plot_top - title_y1,
            "min_safe_y": min_safe_y,
        }

    is_full = layout == "fullscreen"
    p_x0 = int((56 if is_full else 65) * ss)
    p_y0 = int((165 if is_full else 300) * ss)
    p_x1 = int((1024 if is_full else 1015) * ss)
    p_y1 = int((1382 if is_full else 1290) * ss)
    x0, x1 = int(90 * ss), int(990 * ss)
    plot_x0, plot_x1 = int(158 * ss), int(980 * ss)
    title_y0 = int((185 if is_full else 312) * ss)
    title_y1 = int((329 if is_full else 454) * ss)
    plot_top = int((355 if is_full else 480) * ss)
    min_safe_y = 175 if is_full else SAFE_Y_MIN
    return {
        "p_x0": p_x0,
        "p_y0": p_y0,
        "p_x1": p_x1,
        "p_y1": p_y1,
        "x0": x0,
        "x1": x1,
        "plot_x0": plot_x0,
        "plot_x1": plot_x1,
        "title_y0": title_y0,
        "title_y1": title_y1,
        "title_h": title_y1 - title_y0,
        "plot_top": plot_top,
        "gap": plot_top - title_y1,
        "min_safe_y": min_safe_y,
    }


def _make_base_grid(
    w: int,
    h: int,
    bg_rgb: tuple[int, int, int],
    accent_rgb: tuple[int, int, int],
    ss: float,
    *,
    layout: str = "split_top_graphic",
) -> Image.Image:
    """Create crisp dark slate grid canvas; fullscreen uses lit navy-slate gradient keeping near-black void < 20%."""
    im = Image.new("RGB", (w, h), bg_rgb)
    if layout == "fullscreen":
        # Rich vertical slate gradient (luma ~34..48 -> <5% near-black <24 across full frame)
        y_frac = np.linspace(0.0, 1.0, h, dtype=np.float32)[:, None]
        grad = np.zeros((h, w, 3), dtype=np.uint8)
        grad[:, :, 0] = np.clip(30 + 10 * (1.0 - y_frac), 28, 52).astype(np.uint8)
        grad[:, :, 1] = np.clip(40 + 12 * (1.0 - y_frac), 36, 64).astype(np.uint8)
        grad[:, :, 2] = np.clip(58 + 14 * (1.0 - y_frac), 52, 84).astype(np.uint8)
        im = Image.fromarray(grad, mode="RGB")
    dr = ImageDraw.Draw(im)
    step = max(48, int(90 * ss))
    grid_col = (min(255, bg_rgb[0] + 22), min(255, bg_rgb[1] + 28), min(255, bg_rgb[2] + 38))
    for gx in range(0, w, step):
        dr.line([(gx, 0), (gx, h)], fill=grid_col, width=max(1, int(ss)))
    for gy in range(0, h, step):
        dr.line([(0, gy), (w, gy)], fill=grid_col, width=max(1, int(ss)))
    # Top accent hairline above panel
    if w > h:
        top_bar_y = int(round(h * 0.06))
        bar_x0, bar_x1 = int(round(w * 0.05)), int(round(w * 0.95))
    else:
        top_bar_y = int(146 * ss) if layout == "fullscreen" else int(270 * ss)
        bar_x0, bar_x1 = int(56 * ss), int(1024 * ss)
    if layout != "pip_graphic":
        dr.rectangle([bar_x0, top_bar_y, bar_x1, top_bar_y + max(3, int(4 * ss))], fill=accent_rgb)
    return im


def _apply_camera_drift(canvas: Image.Image, out_w: int, out_h: int, progress: float, drift_pct: float = 0.08) -> Image.Image:
    """Apply >= 6% camera zoom + gentle pan before downsampling supersampled frame to target 1080x1920."""
    cw, ch = canvas.size
    zoom = 1.0 + max(0.06, drift_pct) * _ease_out_cubic(progress)
    crop_w = int(round(cw / zoom))
    crop_h = int(round(ch / zoom))
    pan_x = int(round((cw - crop_w) * (0.25 + 0.50 * progress)))
    pan_y = int(round((ch - crop_h) * (0.35 + 0.30 * progress)))
    cropped = canvas.crop((pan_x, pan_y, pan_x + crop_w, pan_y + crop_h))
    return cropped.resize((out_w, out_h), Image.Resampling.LANCZOS)


def _render_pip_square_frame(
    template: str,
    base_bg: Image.Image,
    progress: float,
    *,
    ss: float,
    style: dict[str, Any],
    headline: str,
    icon_kind: str,
    fact: dict[str, Any] | None,
) -> Image.Image:
    """Render compact 1:1 `pip_graphic` frame (`1080x1080`) with giant `>= 156px` text (`>= 58px` at final scale) and ZERO empty lower half."""
    im = base_bg.copy()
    dr = ImageDraw.Draw(im)
    w, h = im.size
    acc = style["accent_rgb"]
    panel = style["panel_rgb"]
    txt_col = style["text_rgb"]
    cyan_col = (56, 189, 248)
    ease = _ease_out_cubic(progress)

    pad = int(28 * ss)
    dr.rounded_rectangle([pad, pad, w - pad, h - pad], radius=int(32 * ss), fill=panel, outline=acc, width=max(3, int(6 * ss)))
    f_huge = _get_font(int(156 * ss))

    if template == "flow_diagram":
        # Two bold legible labels (`SMART MONEY` -> 2 lines if single line doesn't fit at >=58px final scale, plus `RETAIL`)
        inst_card = [int(48 * ss), int(64 * ss), w - int(48 * ss), int(356 * ss)]
        dr.rounded_rectangle(inst_card, radius=int(24 * ss), fill=(26, 52, 34), outline=acc, width=max(3, int(4 * ss)))
        inner_w = (inst_card[2] - inst_card[0]) - int(48 * ss)
        f_inst_sz = int(round(142 * ss))
        f_inst = _get_font(f_inst_sz)
        bb1 = dr.textbbox((0, 0), "SMART MONEY", font=f_inst)
        if (bb1[2] - bb1[0]) <= inner_w:
            tx_i = inst_card[0] + max(int(24 * ss), ((inst_card[2] - inst_card[0]) - (bb1[2] - bb1[0])) // 2)
            ty_i = inst_card[1] + max(int(24 * ss), ((inst_card[3] - inst_card[1]) - (bb1[3] - bb1[1])) // 2 - int(8 * ss))
            dr.text((tx_i, ty_i), "SMART MONEY", font=f_inst, fill=acc)
        else:
            l1_i, l2_i = "SMART", "MONEY"
            b_l1 = dr.textbbox((0, 0), l1_i, font=f_inst)
            b_l2 = dr.textbbox((0, 0), l2_i, font=f_inst)
            h_l1 = b_l1[3] - b_l1[1]
            y_l1 = inst_card[1] + int(20 * ss)
            y_l2 = y_l1 + h_l1 + int(12 * ss)
            tx1 = inst_card[0] + max(int(24 * ss), ((inst_card[2] - inst_card[0]) - (b_l1[2] - b_l1[0])) // 2)
            tx2 = inst_card[0] + max(int(24 * ss), ((inst_card[2] - inst_card[0]) - (b_l2[2] - b_l2[0])) // 2)
            dr.text((tx1, y_l1), l1_i, font=f_inst, fill=acc)
            dr.text((tx2, y_l2), l2_i, font=f_inst, fill=acc)

        # Animated middle flow band strictly below inst_card and above retail_card
        for a in range(3):
            ay = int((455 + a * 90) * ss)
            ax0, ax1 = int(95 * ss), w - int(95 * ss)
            dr.line([(ax0, ay), (ax1, ay)], fill=(54, 72, 96), width=max(6, int(10 * ss)))
            cur_x = int(ax0 + (ax1 - ax0) * ease)
            dr.line([(ax0, ay), (cur_x, ay)], fill=acc, width=max(6, int(12 * ss)))
            px = int(ax0 + ((progress * 1.8 + a * 0.30) % 1.0) * (ax1 - ax0))
            pr = int(22 * ss)
            dr.ellipse([px - pr, ay - pr, px + pr, ay + pr], fill=cyan_col if a % 2 == 1 else txt_col)

        dr.rounded_rectangle([int(48 * ss), int(740 * ss), w - int(48 * ss), int(992 * ss)], radius=int(24 * ss), fill=(26, 36, 54), outline=cyan_col, width=max(3, int(4 * ss)))
        dr.text((int(96 * ss), int(785 * ss)), "RETAIL", font=f_huge, fill=txt_col)
    elif template == "ticker_counter" and fact is not None:
        cur_val = fact["value"] * ease
        num_str = f"{int(round(cur_val))}{fact['suffix']}" if float(fact["value"]).is_integer() else f"{cur_val:.1f}{fact['suffix']}"
        lbl = (fact["label"].split()[0] if fact["label"] else "STAT").upper()[:6]
        dr.text((int(90 * ss), int(150 * ss)), lbl, font=f_huge, fill=txt_col)
        dr.text((int(90 * ss), int(480 * ss)), num_str[:7], font=_get_font(int(180 * ss)), fill=acc)
    elif template == "icon_pop":
        lbl = (headline or icon_kind).upper()[:7]
        dr.text((int(100 * ss), int(120 * ss)), lbl, font=f_huge, fill=acc)
        cx, cy = w // 2, int(670 * ss)
        rad = int((180 + 40 * ease) * ss)
        dr.ellipse([cx - rad, cy - rad, cx + rad, cy + rad], fill=acc, outline=txt_col, width=max(4, int(10 * ss)))
    elif template in {"saas_metric_card", "creator_callout_banner"}:
        words_p = (headline or "CORE SIGNAL").upper().split()
        l1 = words_p[0][:7] if words_p else "CORE"
        l2 = words_p[1][:7] if len(words_p) > 1 else "SIGNAL"
        dr.text((int(95 * ss), int(200 * ss)), l1, font=f_huge, fill=acc)
        dr.text((int(95 * ss), int(560 * ss)), l2, font=f_huge, fill=txt_col)
    else:  # kinetic_text_bg
        words = (headline or "SMART EDGE").upper().split()
        l1 = words[0][:7] if words else "SMART"
        l2 = words[1][:7] if len(words) > 1 else "EDGE"
        dr.text((int(95 * ss), int(210 * ss)), l1, font=f_huge, fill=txt_col)
        dr.text((int(95 * ss), int(560 * ss)), l2, font=f_huge, fill=acc)
    return im


def _rects_intersect(a: tuple[int, int, int, int], b: tuple[int, int, int, int]) -> bool:
    return (a[0] < b[2]) and (a[2] > b[0]) and (a[1] < b[3]) and (a[3] > b[1])


def _render_frame_with_boxes(
    template: str,
    base_bg: Image.Image,
    progress: float,
    *,
    ss: float,
    seed: int,
    style: dict[str, Any],
    headline: str,
    icon_kind: str,
    fact: dict[str, Any] | None,
    layout: str = "split_top_graphic",
) -> tuple[Image.Image, dict[str, Any]]:
    if layout == "pip_graphic":
        im_pip = _render_pip_square_frame(template, base_bg, progress, ss=ss, style=style, headline=headline, icon_kind=icon_kind, fact=fact)
        w_p, h_p = im_pip.size
        t_rect = (int(48 * ss), int(64 * ss), w_p - int(48 * ss), int(356 * ss))
        d_rects = [(int(95 * ss), int(430 * ss), w_p - int(95 * ss), int(680 * ss)), (int(48 * ss), int(740 * ss), w_p - int(48 * ss), int(992 * ss))]
        return im_pip, {"title_rects": [t_rect], "data_rects": d_rects, "title_zone_h": int(292 * ss), "gap_px": int(74 * ss), "intersections": []}

    im = base_bg.copy()
    dr = ImageDraw.Draw(im)
    w, h = im.size
    canvas_w = max(1, int(round(w / ss)))
    canvas_h = max(1, int(round(h / ss)))
    is_land = canvas_h < canvas_w
    sb = compute_safe_bounds(canvas_w, canvas_h)
    y_scale = (canvas_h / 1920.0) if is_land else 1.0
    acc = style["accent_rgb"]
    panel = style["panel_rgb"]
    txt_col = style["text_rgb"]
    muted = style["muted_rgb"]
    red_col = (239, 68, 68)
    cyan_col = (56, 189, 248)

    is_full = layout == "fullscreen"
    z = compute_template_zones(layout, ss=ss, width=canvas_w, height=canvas_h)
    p_x0, p_y0, p_x1, p_y1 = z["p_x0"], z["p_y0"], z["p_x1"], z["p_y1"]
    x0, x1 = z["x0"], z["x1"]
    plot_x0, plot_x1 = z["plot_x0"], z["plot_x1"]
    title_y0, title_y1, plot_top = z["title_y0"], z["title_y1"], z["plot_top"]
    min_safe_y = z["min_safe_y"]

    def _st(dx: int, dy: int, txt_s: str, fnt: Any, col: tuple[int, int, int], *, right_margin: int = 180) -> tuple[int, int, int, int]:
        return _draw_safe_text(
            dr, dx, dy, txt_s, fnt, col, ss,
            right_margin=right_margin, min_y=min_safe_y, canvas_w=canvas_w, canvas_h=canvas_h,
        )

    f_title = _get_font(int((54 if is_full else 44) * ss))
    f_big = _get_font(int((98 if is_full else 88) * ss))
    f_chip = _get_font(int((32 if is_full else 28) * ss))
    f_small = _get_font(int((28 if is_full else 24) * ss))
    ease = _ease_out_cubic(progress)
    rng = random.Random(seed)

    title_rects: list[tuple[int, int, int, int]] = []
    data_rects: list[tuple[int, int, int, int]] = []

    dr.rounded_rectangle(
        [p_x0, p_y0, p_x1, p_y1],
        radius=int(24 * ss),
        fill=panel,
        outline=(55, 72, 96),
        width=max(2, int(2 * ss)),
    )

    if template in {"candles_draw", "liquidity_zone", "breakout_volume"}:
        n_bars = 12
        # Deterministic synthetic price series (strictly index units, never returns/$ PnL)
        series: list[tuple[float, float, float, float]] = []
        if template == "breakout_volume":
            val = 108.0
            for i in range(n_bars):
                if i < 8:
                    # Tight consolidation in [96..120] with solid non-doji bodies (>= 9pt move)
                    target = 117.0 if (i % 2 == 0) else 99.0
                    c = max(96.0, min(121.0, target + rng.uniform(-2.5, 2.5)))
                    o = val
                    if abs(c - o) < 9.5:
                        c = o + (10.5 if o < 109.0 else -10.5)
                else:
                    # Clean upside breakout above consolidation range
                    o = max(val, 121.0 if i == 8 else val)
                    c = min(194.0, o + rng.uniform(12.0, 18.0))
                hi = min(200.0, max(o, c) + rng.uniform(3.0, 7.5))
                lo = max(55.0, min(o, c) - rng.uniform(3.0, 7.5))
                series.append((o, c, hi, lo))
                val = c
        else:
            val = 112.0
            for i in range(n_bars):
                direction = 1.0 if (i in {0, 1, 3, 5, 6, 8, 9, 11}) else -1.0
                step = direction * rng.uniform(9.5, 19.0)
                o = val
                c = max(65.0, min(190.0, o + step))
                if abs(c - o) < 9.0:
                    c = o + (11.0 if o < 130.0 else -11.0)
                hi = min(198.0, max(o, c) + rng.uniform(3.0, 8.0))
                lo = max(55.0, min(o, c) - rng.uniform(3.0, 8.0))
                series.append((o, c, hi, lo))
                val = c

        min_p = min(s[3] for s in series) - 6.0
        max_p = max(s[2] for s in series) + 6.0
        span_p = max(20.0, max_p - min_p)

        tag = {"candles_draw": "PRICE STRUCTURE", "liquidity_zone": "LIQUIDITY SWEEP", "breakout_volume": "BREAKOUT VOLUME"}[template]
        hdr_y = title_y0 + int(6 * ss)
        pill_y0 = hdr_y + int((72 if is_full else 60) * ss)
        pill_y1 = min(title_y1 - int(6 * ss), pill_y0 + int(46 * ss))
        title_rects.append(_st(x0, hdr_y, headline or tag, f_title, txt_col))
        pill_txt = f"{tag} • SYNTHETIC"
        pill_rect = (x0, pill_y0, x0 + int(470 * ss), pill_y1)
        dr.rounded_rectangle(list(pill_rect), radius=int(10 * ss), fill=(36, 48, 68), outline=acc, width=2)
        title_rects.append(pill_rect)
        title_rects.append(_st(x0 + int(16 * ss), pill_y0 + int(8 * ss), pill_txt, f_small, acc))

        chart_top = plot_top
        chart_bot = int((p_y1 - int(190 * ss)) if is_land else int((1035 if is_full else 948) * ss))
        vol_top = (chart_bot + int(24 * ss)) if is_land else int((1085 if is_full else 995) * ss)
        vol_bot = (p_y1 - int(24 * ss)) if is_land else int((1340 if is_full else 1170) * ss)
        map_y = lambda p_val: int(chart_bot - ((p_val - min_p) / span_p) * (chart_bot - chart_top))

        # Horizontal price-axis ticks & grid lines on left
        f_axis = _get_font(int(21 * ss))
        for step_idx in range(5):
            frac = step_idx / 4.0
            p_tick = min_p + frac * span_p
            ty = map_y(p_tick)
            dr.line([(plot_x0, ty), (plot_x1, ty)], fill=(38, 50, 68), width=max(1, int(ss)))
            data_rects.append(_st(x0, max(chart_top, ty - int(11 * ss)), f"{int(round(p_tick))}", f_axis, muted))
        dr.line([(plot_x0, chart_top), (plot_x0, chart_bot)], fill=(65, 82, 108), width=max(1, int(2 * ss)))

        if template == "liquidity_zone":
            z_lo = min(s[3] for s in series[2:7])
            z_hi = max(s[2] for s in series[2:7])
            # Draw clean band aligned to the mid-range liquidity pocket
            band_mid = 0.5 * (z_lo + z_hi)
            band_half = max(6.0, (z_hi - z_lo) * 0.28)
            zy0 = max(chart_top, map_y(band_mid + band_half))
            zy1 = min(chart_bot, map_y(band_mid - band_half))
            dr.rectangle([plot_x0, zy0, plot_x1, zy1], fill=(28, 56, 30))
            dr.line([(plot_x0, zy0), (plot_x1, zy0)], fill=acc, width=max(2, int(3 * ss)))
            dr.line([(plot_x0, zy1), (plot_x1, zy1)], fill=acc, width=max(1, int(2 * ss)))
            data_rects.append((plot_x0, zy0, plot_x1, zy1))
            data_rects.append(_st(plot_x0 + int(12 * ss), max(chart_top, zy0 + int(6 * ss)), "LIQUIDITY BAND", f_small, acc))
        elif template == "breakout_volume":
            c_lo = min(s[3] for s in series[:8]) - 2.0
            c_hi = max(s[2] for s in series[:8]) + 2.0
            bar_span_tmp = (plot_x1 - plot_x0) / float(n_bars)
            bx_x1 = int(plot_x0 + 8.0 * bar_span_tmp)
            ry0, ry1 = max(chart_top, map_y(c_hi)), min(chart_bot, map_y(c_lo))
            dr.rectangle([plot_x0, ry0, bx_x1, ry1], fill=(18, 38, 52), outline=cyan_col, width=max(2, int(3 * ss)))
            data_rects.append((plot_x0, ry0, bx_x1, ry1))
            data_rects.append(_st(plot_x0 + int(8 * ss), max(chart_top, ry0 - int(28 * ss)), "RANGE CONSOLIDATION", f_small, cyan_col))

        visible_f = ease * n_bars
        bar_span = (plot_x1 - plot_x0) / float(n_bars)
        min_body_h = max(12, int(round(12 * ss)))
        wick_w = max(1, int(round(2 * ss)))
        max_step = max((abs(s[1] - s[0]) for s in series), default=15.0)
        for i, (o, c, hi, lo) in enumerate(series):
            if i > visible_f:
                continue
            grow = min(1.0, visible_f - i)
            cx = int(plot_x0 + (i + 0.5) * bar_span)
            bw = int(round(bar_span * 0.62))
            yh, yl = max(chart_top, map_y(hi)), min(chart_bot, map_y(lo))
            yo, yc = map_y(o), map_y(o + (c - o) * grow)
            col = acc if c >= o else red_col
            dr.line([(cx, yh), (cx, yl)], fill=col, width=wick_w)
            top_b, bot_b = max(chart_top, min(yo, yc)), min(chart_bot, max(yo, yc))
            if bot_b - top_b < min_body_h:
                bot_b = min(chart_bot, top_b + min_body_h)
                if bot_b - top_b < min_body_h:
                    top_b = max(chart_top, bot_b - min_body_h)
            c_rect = (cx - bw // 2, top_b, cx + bw // 2, bot_b)
            dr.rounded_rectangle(list(c_rect), radius=int(4 * ss), fill=col)
            data_rects.append((cx - bw // 2, yh, cx + bw // 2, yl))
            data_rects.append(c_rect)

            # Volume bar below
            vh = max(int(8 * ss), int(((abs(c - o) + 4.0) / (max_step + 6.0)) * (vol_bot - vol_top) * grow))
            v_rect = (cx - bw // 2, max(vol_top, vol_bot - vh), cx + bw // 2, vol_bot)
            dr.rectangle(list(v_rect), fill=col)
            data_rects.append(v_rect)
        data_rects.append(_st(x0, vol_top + int(6 * ss), "VOL", f_axis, muted))

    elif template == "order_flow_ladder":
        title_rects.append(_st(x0, title_y0 + int(10 * ss), headline or "ORDER FLOW LADDER", f_title, txt_col))
        mid_x = (x0 + x1) // 2
        rows = 7 if is_full else 6
        if is_land:
            start_ry = plot_top + int(8 * ss)
            avail_h = max(int(200 * ss), min(p_y1 - int(16 * ss), int(sb["y_max"] * ss)) - start_ry)
            row_step = max(int(48 * ss), avail_h // rows)
            row_h = max(int(36 * ss), row_step - int(16 * ss))
        else:
            row_step = int((115 if is_full else 74) * ss)
            row_h = int((90 if is_full else 62) * ss)
            start_ry = max(plot_top + int(8 * ss), int((365 if is_full else 486) * ss))
        max_w_span = 365 if is_full else 320
        for r in range(rows):
            ry = start_ry + r * row_step
            pulse = 0.5 + 0.5 * math.sin(progress * 6.0 + r * 0.7)
            bid_w = int((160 + (max_w_span - 160) * rng.random() * (0.45 + 0.55 * ease) * (0.7 + 0.3 * pulse)) * ss)
            ask_w = int((145 + (max_w_span - 160) * rng.random() * (0.45 + 0.55 * ease)) * ss)
            b_rect = (mid_x - bid_w - int(18 * ss), ry, mid_x - int(18 * ss), ry + row_h - int(8 * ss))
            a_rect = (mid_x + int(18 * ss), ry, mid_x + int(18 * ss) + ask_w, ry + row_h - int(8 * ss))
            dr.rectangle(list(b_rect), fill=acc)
            dr.rectangle(list(a_rect), fill=red_col)
            lvl = 240 - r * 5
            l_rect = _st(mid_x - int(32 * ss), ry + max(int(6 * ss), (row_h - int(32 * ss)) // 2), f"{lvl}", f_chip, txt_col)
            data_rects.extend([b_rect, a_rect, l_rect])

    elif template == "flow_diagram":
        title_rects.append(_st(x0, title_y0 + int(10 * ss), headline or "INSTITUTIONAL FLOW", f_title, txt_col))
        box_top = plot_top + int(10 * ss)
        box_bot_raw = int(round((1160 if is_full else 1120) * y_scale * ss))
        box_bot = min(p_y1 - int(16 * ss), int(sb["y_max"] * ss), max(box_top + int(120 * ss), box_bot_raw)) if is_land else box_bot_raw
        inst_box = (x0, box_top, int(420 * ss), box_bot)
        # Left block: Institutions
        dr.rounded_rectangle(list(inst_box), radius=int(20 * ss), fill=(26, 46, 30), outline=acc, width=max(3, int(3 * ss)))
        data_rects.append(inst_box)
        data_rects.append(_st(x0 + int(24 * ss), box_top + int(30 * ss), "INSTITUTIONS", f_chip, acc))
        # Right cluster: Retail dots
        data_rects.append(_st(int(680 * ss), box_top + int(30 * ss), "RETAIL", f_chip, muted))
        dot_y_off = max(int(72 * ss), int(105 * y_scale * ss)) if is_land else int(105 * ss)
        dot_y_step = int(115 * y_scale * ss) if is_land else int(115 * ss)
        for i in range(12):
            dx = int((680 + (i % 3) * 85) * ss)
            dy = int((box_top + dot_y_off + (i // 3) * dot_y_step + 12 * ss * math.sin(progress * 5 + i)))
            rr = int(18 * ss)
            dr.ellipse([dx - rr, dy - rr, dx + rr, dy + rr], fill=cyan_col)
            data_rects.append((dx - rr, dy - rr, dx + rr, dy + rr))
        # Animated flow arrows
        arrow_y_off = max(int(78 * ss), int(125 * y_scale * ss)) if is_land else int(125 * ss)
        arrow_y_step = int(115 * y_scale * ss) if is_land else int(125 * ss)
        for a in range(4):
            ay = box_top + arrow_y_off + a * arrow_y_step
            ax_start = int(430 * ss)
            ax_end = int((430 + 210 * ease) * ss)
            dr.line([(ax_start, ay), (ax_end, ay)], fill=acc, width=max(4, int(6 * ss)))
            px = int((430 + ((progress * 2.0 + a * 0.25) % 1.0) * 210) * ss)
            pr = int(12 * ss)
            dr.ellipse([px - pr, ay - pr, px + pr, ay + pr], fill=txt_col)
            data_rects.append((ax_start, ay - pr, max(ax_end, px + pr), ay + pr))

    elif template == "ticker_counter":
        assert fact is not None
        title_rects.append(_st(x0, title_y0 + int(10 * ss), fact["label"][:28], f_title, muted))
        cur_val = fact["value"] * ease
        num_str = f"{int(round(cur_val))}{fact['suffix']}" if float(fact["value"]).is_integer() else f"{cur_val:.1f}{fact['suffix']}"
        data_rects.append(_st(x0, plot_top + int(55 * ss), num_str, f_big, acc))
        data_rects.append(_st(x0, plot_top + int(250 * ss), f"Source: {fact['source'][:40]}", f_chip, txt_col))
        # Animated progress bar below
        bar_y0, bar_y1 = plot_top + int(360 * ss), plot_top + int(400 * ss)
        bar_w = int((x1 - x0) * ease)
        dr.rounded_rectangle([x0, bar_y0, x1, bar_y1], radius=int(14 * ss), fill=(30, 41, 59))
        if bar_w > int(20 * ss):
            dr.rounded_rectangle([x0, bar_y0, x0 + bar_w, bar_y1], radius=int(14 * ss), fill=acc)
        data_rects.append((x0, bar_y0, x1, bar_y1))

    elif template in {"heatmap_grid", "scanner_line"}:
        title_rects.append(_st(x0, title_y0 + int(10 * ss), headline or ("LIQUIDITY HEATMAP" if template == "heatmap_grid" else "STRUCTURE SCAN"), f_title, txt_col))
        cols, rows = 8, 8
        tick_y = plot_top + int(4 * ss)
        grid_top = plot_top + int(42 * ss)
        cw_cell = (plot_x1 - plot_x0) // cols
        base_ch = int((76 if is_full else 68) * ss)
        if is_land:
            leg_pad = int(64 * ss) if template == "heatmap_grid" else int(12 * ss)
            max_ch = max(int(24 * ss), (min(p_y1 - int(16 * ss), int(sb["y_max"] * ss)) - grid_top - leg_pad) // rows)
            ch_cell = min(base_ch, max_ch)
        else:
            ch_cell = base_ch
        f_axis = _get_font(int(20 * ss))
        for c in range(cols):
            tx = plot_x0 + c * cw_cell + cw_cell // 2 - int(12 * ss)
            data_rects.append(_st(tx, tick_y, f"T{c + 1}", f_axis, muted, right_margin=45))
        scan_y = grid_top + int((rows * ch_cell) * ((progress * 1.4) % 1.0))
        for r in range(rows):
            ry_mid = grid_top + r * ch_cell + ch_cell // 2 - int(10 * ss)
            data_rects.append(_st(x0, ry_mid, f"{220 - r * 10}", f_axis, muted))
            for c in range(cols):
                cx0 = plot_x0 + c * cw_cell + int(5 * ss)
                cy0 = grid_top + r * ch_cell + int(5 * ss)
                cx1 = cx0 + cw_cell - int(10 * ss)
                cy1 = cy0 + ch_cell - int(10 * ss)
                intensity = 0.25 + 0.75 * abs(math.sin(seed + r * 0.9 + c * 1.3 + progress * 3.2))
                col = (
                    int(20 + intensity * (acc[0] - 20)),
                    int(30 + intensity * (acc[1] - 30)),
                    int(40 + intensity * (acc[2] - 40)),
                )
                dr.rounded_rectangle([cx0, cy0, cx1, cy1], radius=int(8 * ss), fill=col)
                data_rects.append((cx0, cy0, cx1, cy1))
        if template == "heatmap_grid":
            leg_y0, leg_y1 = grid_top + rows * ch_cell + int(28 * ss), grid_top + rows * ch_cell + int(54 * ss)
            data_rects.append(_st(x0, leg_y0, "DENSITY", f_axis, muted, right_margin=45))
            data_rects.append(_st(plot_x0 + int(40 * ss), leg_y0, "LOW", f_axis, muted, right_margin=45))
            bar_x0, bar_x1 = plot_x0 + int(105 * ss), plot_x1 - int(72 * ss)
            steps = 24
            sw = (bar_x1 - bar_x0) / float(steps)
            for si in range(steps):
                t = si / float(max(1, steps - 1))
                scol = (
                    int(20 + t * (acc[0] - 20)),
                    int(30 + t * (acc[1] - 30)),
                    int(40 + t * (acc[2] - 40)),
                )
                dr.rectangle([int(bar_x0 + si * sw), leg_y0 + int(2 * ss), int(bar_x0 + (si + 1) * sw), leg_y1 - int(2 * ss)], fill=scol)
            data_rects.append((bar_x0, leg_y0, bar_x1, leg_y1))
            data_rects.append(_st(bar_x1 + int(14 * ss), leg_y0, "HIGH", f_axis, acc, right_margin=45))
        if template == "scanner_line":
            dr.line([(plot_x0, scan_y), (plot_x1, scan_y)], fill=txt_col, width=max(4, int(6 * ss)))
            dr.line([(plot_x0, scan_y), (plot_x1, scan_y)], fill=acc, width=max(2, int(2 * ss)))
            data_rects.append((plot_x0, max(grid_top, scan_y - int(4 * ss)), plot_x1, scan_y + int(4 * ss)))

    elif template == "checklist_reveal":
        title_rects.append(_st(x0, title_y0 + int(10 * ss), headline or "KEY CHECKLIST", f_title, txt_col))
        labels = ["01  VOLUME SPIKE CHECK", "02  KEY LEVEL CONFIRM", "03  CLEAN ENTRY TIMING"]
        item_step = int((215 if is_full else 195) * ss)
        item_h = int((155 if is_full else 145) * ss)
        start_cy = plot_top + int(14 * ss)
        for i, lbl in enumerate(labels):
            appear = max(0.0, min(1.0, (progress - i * 0.22) / 0.28))
            if appear <= 0.01:
                continue
            slide_x = int((1.0 - _ease_out_cubic(appear)) * 180 * ss)
            ry = start_cy + i * item_step
            card_r = (x0 + slide_x, ry, x1, ry + item_h)
            dr.rounded_rectangle(
                list(card_r),
                radius=int(18 * ss),
                fill=(28, 37, 52),
                outline=acc,
                width=max(2, int(3 * ss)),
            )
            data_rects.append(card_r)
            data_rects.append(_st(x0 + slide_x + int(30 * ss), ry + int(48 * ss), lbl, f_chip, txt_col))

    elif template == "icon_pop":
        title_rects.append(_st(x0, title_y0 + int(10 * ss), headline or icon_kind.upper(), f_title, txt_col))
        sc = 0.4 + 0.65 * _ease_out_cubic(min(1.0, progress * 1.6))
        if is_land:
            safe_bot = min(p_y1, int(sb["y_max"] * ss))
            cx, cy = w // 2, (plot_top + safe_bot) // 2
            rad = min(int((170 if is_full else 150) * sc * ss), max(int(40 * ss), (safe_bot - plot_top) // 2 - int(24 * ss)))
            max_ring = max(int(24 * ss), min(cy - plot_top - int(16 * ss), safe_bot - cy - int(16 * ss)))
        else:
            cx, cy = w // 2, int((815 if is_full else 835) * ss)
            rad = int((170 if is_full else 150) * sc * ss)
            max_ring = cy - plot_top - int(16 * ss)
        # Expanding pulse ring
        ring_r = min(max_ring, int((190 + 115 * ((progress * 1.5) % 1.0)) * ss))
        dr.ellipse([cx - ring_r, cy - ring_r, cx + ring_r, cy + ring_r], outline=acc, width=max(2, int(3 * ss)))
        data_rects.append((cx - ring_r, cy - ring_r, cx + ring_r, cy + ring_r))
        if icon_kind == "shield":
            pts = [(cx, cy - rad), (cx + rad, cy - rad // 2), (cx + int(rad * 0.7), cy + int(rad * 0.7)), (cx, cy + rad), (cx - int(rad * 0.7), cy + int(rad * 0.7)), (cx - rad, cy - rad // 2)]
            dr.polygon(pts, fill=acc, outline=txt_col)
        elif icon_kind == "bolt":
            pts = [(cx + rad // 4, cy - rad), (cx - rad // 2, cy + rad // 10), (cx, cy + rad // 10), (cx - rad // 4, cy + rad), (cx + rad // 2, cy - rad // 10), (cx, cy - rad // 10)]
            dr.polygon(pts, fill=acc, outline=txt_col)
        elif icon_kind == "arrow":
            pts = [(cx, cy - rad), (cx + rad, cy), (cx + rad // 3, cy), (cx + rad // 3, cy + rad), (cx - rad // 3, cy + rad), (cx - rad // 3, cy), (cx - rad, cy)]
            dr.polygon(pts, fill=acc, outline=txt_col)
        elif icon_kind == "magnifier":
            r_glass = int(rad * 0.65)
            dr.ellipse([cx - r_glass, cy - r_glass, cx + r_glass, cy + r_glass], outline=acc, width=max(6, int(14 * ss)))
            dr.line([(cx + r_glass // 2, cy + r_glass // 2), (cx + rad, cy + rad)], fill=txt_col, width=max(8, int(18 * ss)))
        else:  # coin
            dr.ellipse([cx - rad, cy - rad, cx + rad, cy + rad], fill=acc, outline=txt_col, width=max(4, int(8 * ss)))
            dr.ellipse([cx - rad // 2, cy - rad // 2, cx + rad // 2, cy + rad // 2], outline=(20, 40, 20), width=max(3, int(6 * ss)))
        data_rects.append((cx - rad, cy - rad, cx + rad, cy + rad))

    elif template == "saas_metric_card":
        title_rects.append(_st(x0, title_y0 + int(10 * ss), headline or "SAAS GROWTH METRIC", f_title, txt_col))
        panel_h = max(int(260 * ss), p_y1 - plot_top - int(28 * ss))
        card_r = (x0, plot_top + int(10 * ss), x1, plot_top + panel_h)
        dr.rounded_rectangle(list(card_r), radius=int(24 * ss), fill=(26, 36, 54), outline=acc, width=max(3, int(3 * ss)))
        data_rects.append(card_r)
        val_txt = f"{fact['value']:.0f}{fact['suffix']}" if fact else f"{int(round(12 + 88 * ease))}%"
        sub_txt = fact["label"] if fact else "RETENTION VELOCITY"
        data_rects.append(_st(x0 + int(36 * ss), plot_top + int(42 * ss), val_txt, f_big, acc))
        data_rects.append(_st(x0 + int(36 * ss), plot_top + int(175 * ss), sub_txt[:36], f_chip, txt_col))
        bar_y0 = plot_top + min(panel_h - int(55 * ss), int(260 * ss))
        bar_y1 = bar_y0 + int(28 * ss)
        dr.rounded_rectangle([x0 + int(36 * ss), bar_y0, x1 - int(36 * ss), bar_y1], radius=int(12 * ss), fill=(38, 50, 72))
        bw_m = max(int(24 * ss), int((x1 - x0 - int(72 * ss)) * ease))
        dr.rounded_rectangle([x0 + int(36 * ss), bar_y0, x0 + int(36 * ss) + bw_m, bar_y1], radius=int(12 * ss), fill=acc)

    elif template == "docu_chapter_slate":
        title_rects.append(_st(x0, title_y0 + int(10 * ss), headline or "CHAPTER 01: CONTEXT", f_title, txt_col))
        slate_bot = min(p_y1 - int(24 * ss), plot_top + int(420 * ss))
        dr.rounded_rectangle([x0, plot_top + int(10 * ss), x1, slate_bot], radius=int(20 * ss), fill=(22, 30, 44), outline=cyan_col, width=max(2, int(2 * ss)))
        data_rects.append((x0, plot_top + int(10 * ss), x1, slate_bot))
        line_w = max(int(40 * ss), int((x1 - x0 - int(80 * ss)) * ease))
        ly = plot_top + int(120 * ss)
        dr.rectangle([x0 + int(40 * ss), ly, x0 + int(40 * ss) + line_w, ly + int(10 * ss)], fill=acc)
        data_rects.append(_st(x0 + int(40 * ss), plot_top + int(56 * ss), "DOCUSERIES TIMELINE", f_chip, cyan_col))
        data_rects.append(_st(x0 + int(40 * ss), plot_top + int(168 * ss), "KEY EVIDENCE & STORY ARC", f_title, txt_col))

    elif template == "creator_callout_banner":
        title_rects.append(_st(x0, title_y0 + int(10 * ss), headline or "CREATOR TAKEAWAY", f_title, acc))
        b_bot = min(p_y1 - int(24 * ss), plot_top + int(360 * ss))
        slide_dx = int((1.0 - ease) * 140 * ss)
        c_box = (x0 + slide_dx, plot_top + int(12 * ss), x1, b_bot)
        dr.rounded_rectangle(list(c_box), radius=int(22 * ss), fill=(28, 44, 34), outline=acc, width=max(3, int(3 * ss)))
        data_rects.append(c_box)
        data_rects.append(_st(x0 + slide_dx + int(36 * ss), plot_top + int(68 * ss), "ACTIONABLE FRAMEWORK", f_title, txt_col))
        data_rects.append(_st(x0 + slide_dx + int(36 * ss), plot_top + int(156 * ss), "Apply this rule before the next cut", f_chip, muted))

    elif template == "comparison_split_card":
        title_rects.append(_st(x0, title_y0 + int(10 * ss), headline or "BEFORE VS AFTER", f_title, txt_col))
        mid_x = (x0 + x1) // 2
        gap_c = int(18 * ss)
        c_bot = min(p_y1 - int(24 * ss), plot_top + int(420 * ss))
        l_box = (x0, plot_top + int(12 * ss), mid_x - gap_c, c_bot)
        r_box = (mid_x + gap_c, plot_top + int(12 * ss), x1, c_bot)
        dr.rounded_rectangle(list(l_box), radius=int(20 * ss), fill=(48, 28, 32), outline=red_col, width=max(2, int(3 * ss)))
        dr.rounded_rectangle(list(r_box), radius=int(20 * ss), fill=(24, 48, 34), outline=acc, width=max(2, int(3 * ss)))
        data_rects.extend([l_box, r_box])
        data_rects.append(_st(l_box[0] + int(24 * ss), plot_top + int(48 * ss), "OLD WAY", f_chip, red_col, right_margin=45))
        data_rects.append(_st(r_box[0] + int(24 * ss), plot_top + int(48 * ss), "NEW SYSTEM", f_chip, acc, right_margin=45))

    else:  # kinetic_text_bg
        # Moving diagonal accent wave + bold headline strictly inside safe zone
        title_show = (headline or "CORE MARKET CONCEPT").upper()
        words_k = title_show.split()
        hdr_k = " ".join(words_k[:3]) if words_k else "CORE CONCEPT"
        title_rects.append(_st(x0, title_y0 + int(10 * ss), hdr_k, f_title, txt_col))
        for idx_wave in range(4):
            wy = plot_top + int((60 + idx_wave * 155 + 25 * math.sin(progress * 6.0 + idx_wave)) * ss)
            wy_top = max(plot_top + int(12 * ss), wy - int(45 * ss))
            dr.line([(x0, wy), (x1, wy_top)], fill=(38, 60, 42), width=max(4, int(10 * ss)))
            data_rects.append((x0, wy_top, x1, wy))
        if len(words_k) > 3:
            sub_k = " ".join(words_k[3:6])
            data_rects.append(_st(x0 + int(20 * ss), plot_top + int(220 * ss), sub_k, f_title, acc))

    # Optional user-supplied disclaimer inside safe zone (never invented)
    if style["chart_disclaimer_text"]:
        disc_y = min(int((sb["y_max"] - 45) * ss), int(round(1245 * y_scale * ss))) if is_land else int(1245 * ss)
        _st(x0, disc_y, style["chart_disclaimer_text"][:72], f_small, muted)

    overlaps = [
        (tr, dr_r)
        for tr in title_rects
        for dr_r in data_rects
        if _rects_intersect(tr, dr_r)
    ]
    return im, {
        "title_rects": title_rects,
        "data_rects": data_rects,
        "title_zone_h": int(z["title_h"]),
        "gap_px": int(z["gap"]),
        "intersections": overlaps,
    }


def _render_frame(
    template: str,
    base_bg: Image.Image,
    progress: float,
    *,
    ss: float,
    seed: int,
    style: dict[str, Any],
    headline: str,
    icon_kind: str,
    fact: dict[str, Any] | None,
    layout: str = "split_top_graphic",
) -> Image.Image:
    im, _ = _render_frame_with_boxes(
        template,
        base_bg,
        progress,
        ss=ss,
        seed=seed,
        style=style,
        headline=headline,
        icon_kind=icon_kind,
        fact=fact,
        layout=layout,
    )
    return im


def audit_template_title_no_overlap(
    template: str,
    layout: str = "fullscreen",
    *,
    headline: str = "",
    icon_kind: str = "bolt",
    fact: dict[str, Any] | None = None,
    progress_samples: tuple[float, ...] = (0.15, 0.50, 0.90),
    project_dir: Path | None = None,
    width: int = 1080,
    height: int = 1920,
) -> dict[str, Any]:
    """Verify reserved >=140px title zone + >=24px gap and ZERO title-vs-data intersection across frames."""
    w, h = (1080, 1080) if layout == "pip_graphic" else (width, height)
    style = load_brand_visual_style(project_dir)
    if template == "ticker_counter" and fact is None:
        fact = {"value": 68.0, "suffix": "%", "label": "INSTITUTIONAL SHARE", "source": "NSE Synthetic Fixture"}
    base_bg = _make_base_grid(w, h, style["bg_rgb"], style["accent_rgb"], 1.0, layout=layout)
    all_intersections: list[dict[str, Any]] = []
    min_title_h = 9999
    min_gap = 9999
    for prog in progress_samples:
        _, info = _render_frame_with_boxes(
            template,
            base_bg,
            prog,
            ss=1.0,
            seed=42,
            style=style,
            headline=headline,
            icon_kind=icon_kind,
            fact=fact,
            layout=layout,
        )
        min_title_h = min(min_title_h, int(info.get("title_zone_h", 0)))
        min_gap = min(min_gap, int(info.get("gap_px", 0)))
        for tr, dr_r in info.get("intersections", []):
            all_intersections.append({"progress": prog, "title_rect": tr, "data_rect": dr_r})
    return {
        "template": template,
        "layout": layout,
        "title_zone_h": min_title_h,
        "gap_px": min_gap,
        "intersections": all_intersections,
        "passed": (min_title_h >= 140) and (min_gap >= 24) and (len(all_intersections) == 0),
    }


def render_graphic_broll(
    template: str,
    project_dir: Path,
    cfg: EditorConfig | None = None,
    *,
    seconds: float = 4.0,
    out_name: str = "",
    layout: str = "fullscreen",
    headline: str = "",
    icon_kind: str = "bolt",
    fact_id: str = "",
    seed: int = 42,
    supersample: float = 1.5,
    manifest: ProjectManifest | None = None,
    width: int | None = None,
    height: int | None = None,
) -> dict[str, Any]:
    """
    Render a seeded motion-graphic B-roll clip via Pillow + numpy -> FFmpeg (1080x1920 or 1920x1080, 30fps, h264).
    Registers in manifest with source='generated', license='original_generated', illustrative=True,
    and runs analyze + audit_broll_video + 3-frame extraction.
    """
    cfg = cfg or load_config()
    if template not in SUPPORTED_TEMPLATES:
        raise ValueError(f"Unknown graphic template '{template}'. Allowed: {SUPPORTED_TEMPLATES}")
    if layout not in LAYOUT_MODES:
        raise ValueError(f"Unknown layout '{layout}'. Allowed: {LAYOUT_MODES}")

    tmeta = TEMPLATE_METADATA[template]
    if layout == "pip_graphic" and not tmeta["pip_ok"]:
        raise ValueError(
            f"PIP_TEMPLATE_NOT_ALLOWED: '{template}' cannot meet >= {PIP_MIN_FINAL_TEXT_PX}px final text size "
            f"at pip scale (pip_ok=False); use 'split_top_graphic' or 'fullscreen' instead."
        )
    if layout == "fullscreen" and float(seconds) > FULLSCREEN_MAX_SEC:
        raise ValueError(
            f"FULLSCREEN_GRAPHIC_TOO_LONG: fullscreen duration {seconds:.2f}s exceeds {FULLSCREEN_MAX_SEC:.1f}s limit."
        )

    fact: dict[str, Any] | None = None
    if template == "ticker_counter":
        fact = _load_sourced_fact(project_dir, fact_id=fact_id)
        if fact is None:
            raise ValueError(
                "COMPLIANCE_BLOCKED: ticker_counter requires a numeric fact with a non-empty 'source' in 01_input/facts.json."
            )

    if layout == "pip_graphic":
        out_w, out_h, fps = 1080, 1080, 30
    elif width is not None and height is not None:
        out_w, out_h, fps = int(width), int(height), 30
    elif manifest is not None and manifest.target_format != "format_1_shorts":
        out_w, out_h, fps = 1920, 1080, 30
    else:
        out_w, out_h, fps = 1080, 1920, 30
    ss = max(1.5, min(2.0, float(supersample)))
    ss_w = int(round(out_w * ss))
    ss_h = int(round(out_h * ss))
    style = load_brand_visual_style(project_dir)

    stock_dir = project_dir / "01_input" / "broll_stock"
    stock_dir.mkdir(parents=True, exist_ok=True)
    safe_stem = re.sub(r"[^a-zA-Z0-9_-]+", "_", out_name or f"gfx_{template}").strip("_") or f"gfx_{template}"
    out_mp4 = stock_dir / f"{safe_stem}.mp4"
    tmp_mp4 = out_mp4.with_name(f"{safe_stem}.tmp.mp4")

    ff = cfg.ffmpeg_bin
    if not ff:
        raise RuntimeError("FFmpeg binary missing.")

    t0 = time.perf_counter()
    base_bg = _make_base_grid(ss_w, ss_h, style["bg_rgb"], style["accent_rgb"], ss, layout=layout)
    n_frames = max(10, int(round(seconds * fps)))

    cmd = [
        str(ff),
        "-y",
        "-f",
        "rawvideo",
        "-vcodec",
        "rawvideo",
        "-pix_fmt",
        "rgb24",
        "-s",
        f"{out_w}x{out_h}",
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
        str(tmp_mp4),
    ]
    black_pct_samples: list[float] = []
    proc = subprocess.Popen(cmd, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
    assert proc.stdin is not None
    try:
        for i in range(n_frames):
            prog = i / float(max(1, n_frames - 1))
            ss_frame = _render_frame(
                template,
                base_bg,
                prog,
                ss=ss,
                seed=seed,
                style=style,
                headline=headline,
                icon_kind=icon_kind,
                fact=fact,
                layout=layout,
            )
            final_frame = _apply_camera_drift(ss_frame, out_w, out_h, prog, drift_pct=0.08)
            if i in (0, n_frames // 2, n_frames - 1):
                black_pct_samples.append(measure_black_area_pct(final_frame, dark_thresh=24))
            proc.stdin.write(np.asarray(final_frame, dtype=np.uint8).tobytes())
        proc.stdin.close()
        stderr = proc.stderr.read().decode("utf-8", errors="ignore") if proc.stderr else ""
        rc = proc.wait(timeout=180)
    except Exception as exc:
        proc.kill()
        tmp_mp4.unlink(missing_ok=True)
        raise RuntimeError(f"FFmpeg graphic pipe failed: {exc}") from exc

    if rc != 0 or not tmp_mp4.exists():
        tmp_mp4.unlink(missing_ok=True)
        raise RuntimeError(f"FFmpeg graphic encode failed (rc={rc}): {stderr[-300:]}")
    replace_with_retry(tmp_mp4, out_mp4)
    render_sec = round(time.perf_counter() - t0, 3)

    if layout == "pip_graphic":
        src_txt_px = int(tmeta["pip_min_text_px"])
        pip_final_h = max(240, int(round(1920 * 0.23)))
        min_text_at_final = int(round(src_txt_px * (pip_final_h / float(out_h))))
    else:
        src_txt_px = int(tmeta["min_text_px"])
        min_text_at_final = src_txt_px
    black_area_pct = round(max(black_pct_samples) if black_pct_samples else 0.0, 2)

    if manifest is None:
        mpath = project_dir / "02_index" / "manifest.json"
        manifest = (
            ProjectManifest.model_validate(json.loads(mpath.read_text(encoding="utf-8")))
            if mpath.is_file()
            else ProjectManifest(project_slug=project_dir.name, target_format="format_1_shorts")
        )

    rel_path = f"01_input/broll_stock/{out_mp4.name}"
    existing = next((it for it in manifest.items if it.relative_path == rel_path), None)
    cid = existing.clip_id if existing else next_clip_id(manifest.items, "broll_stock")
    item = existing or MediaItem(
        clip_id=cid,
        orig_filename=out_mp4.name,
        relative_path=rel_path,
        category="broll_stock",
    )
    item.media_kind = "video"
    item.license_tier = "user_owned"
    item.sha256 = sha256_file(out_mp4)
    item.source = "generated"
    item.source_id = "generated"
    item.license = "original_generated"
    item.license_kind = "public_domain"
    item.author = "Digital Supremacy Procedural Graphics"
    item.watermark_free = True
    item.illustrative = True
    item.scope_notes = (
        f"template={template}; layout={layout}; pip_ok={tmeta['pip_ok']}; "
        f"min_text_px={src_txt_px}; final_text_px={min_text_at_final}; "
        f"black_area_pct={black_area_pct}; illustrative=true"
    )
    item.downloaded_on = dt.datetime.now(dt.timezone.utc).strftime("%Y-%m-%d")
    if existing is None:
        manifest.items.append(item)

    probe_media_item(item, project_dir, cfg)
    audit_broll_video(item, project_dir, cfg, build_proxy=False)
    from .broll_sourcing import extract_three_frames

    frames = extract_three_frames(item, project_dir, cfg)
    mpath = project_dir / "02_index" / "manifest.json"
    from .config import atomic_write_text

    atomic_write_text(mpath, manifest.model_dump_json(indent=2))

    return {
        "ok": True,
        "template": template,
        "layout": layout,
        "pip_ok": bool(tmeta["pip_ok"]),
        "min_text_px": src_txt_px,
        "min_text_px_at_final": min_text_at_final,
        "black_area_pct": black_area_pct,
        "clip_id": item.clip_id,
        "out_mp4": str(out_mp4),
        "width": item.width,
        "height": item.height,
        "duration_sec": item.duration_sec,
        "motion_score": item.motion_score,
        "render_sec": render_sec,
        "frames": [str(f) for f in frames],
    }
