"""Self-contained visual HTML storyboard renderer with Pillow composition mockups."""

from __future__ import annotations

import base64
import datetime as dt
import hashlib
import html
import io
import json
import logging
import re
import tempfile
from pathlib import Path
from typing import Any

from PIL import Image, ImageDraw, ImageFont, ImageOps

from .captions import (
    active_graphic_content_rects_at,
    contains_devanagari,
    load_caption_presets,
    reconcile_transcript_boundary_words,
    resolve_timeline_layout_at,
    time_remap,
)
from .config import EditorConfig, atomic_write_text, load_config, run_subprocess
from .planner import evaluate_target_compliance, load_reference_targets, validate_creative_gates
from .schemas import BrandKitConfig, EditBlueprint, EditCut, ProjectManifest, TranscriptSegment, load_brand_kit
from .transcribe import _devanagari_to_latin

logger = logging.getLogger(__name__)


def _parse_hex_rgb(val: str, default: tuple[int, int, int] = (24, 30, 44)) -> tuple[int, int, int]:
    cleaned = str(val or "").strip()
    if cleaned.startswith("#") and len(cleaned) == 7:
        try:
            return (int(cleaned[1:3], 16), int(cleaned[3:5], 16), int(cleaned[5:7], 16))
        except ValueError:
            return default
    m = re.match(r"rgba?\(\s*(\d+)\s*,\s*(\d+)\s*,\s*(\d+)", cleaned, re.I)
    if m:
        return (
            max(0, min(255, int(m.group(1)))),
            max(0, min(255, int(m.group(2)))),
            max(0, min(255, int(m.group(3)))),
        )
    return default


def _load_preview_font(size: int) -> ImageFont.FreeTypeFont | ImageFont.ImageFont:
    for cand in ("arial.ttf", "DejaVuSans-Bold.ttf", "DejaVuSans.ttf"):
        try:
            return ImageFont.truetype(cand, size=max(10, int(size)))
        except OSError:
            continue
    return ImageFont.load_default()


def _draw_dashed_rect(
    draw: ImageDraw.ImageDraw,
    box: tuple[float, float, float, float],
    color: tuple[int, int, int, int],
    *,
    width: int = 2,
    dash: int = 8,
    gap: int = 5,
) -> None:
    x1, y1, x2, y2 = [int(round(v)) for v in box]
    for x in range(x1, x2, dash + gap):
        xe = min(x2, x + dash)
        draw.line([(x, y1), (xe, y1)], fill=color, width=width)
        draw.line([(x, y2), (xe, y2)], fill=color, width=width)
    for y in range(y1, y2, dash + gap):
        ye = min(y2, y + dash)
        draw.line([(x1, y), (x1, ye)], fill=color, width=width)
        draw.line([(x2, y), (x2, ye)], fill=color, width=width)


def _fallback_raw_frame_jpg(
    target_w: int,
    target_h: int,
    *,
    clip_id: str,
    t_mid: float,
    cut_idx: int,
) -> bytes:
    im = Image.new("RGB", (target_w, target_h), (24, 32, 48))
    draw = ImageDraw.Draw(im)
    for y in range(0, target_h, 24):
        shade = 24 + int(12 * (y / max(1, target_h)))
        draw.line([(0, y), (target_w, y)], fill=(shade, shade + 8, shade + 24), width=1)
    # Stylized silhouette so raw fallback visibly indicates talking head area
    cx, cy = target_w // 2, int(target_h * 0.40)
    r_head = max(24, min(target_w, target_h) // 8)
    draw.ellipse([cx - r_head, cy - r_head, cx + r_head, cy + r_head], fill=(54, 68, 92), outline=(148, 163, 184), width=2)
    draw.rounded_rectangle(
        [cx - r_head * 2, cy + r_head + 8, cx + r_head * 2, int(target_h * 0.86)],
        radius=20,
        fill=(44, 56, 78),
        outline=(100, 116, 139),
        width=2,
    )
    font = _load_preview_font(14)
    draw.text((14, 14), f"Cut #{cut_idx} | {clip_id} @ {t_mid:.2f}s", font=font, fill=(226, 232, 240))
    buf = io.BytesIO()
    im.save(buf, format="JPEG", quality=84)
    return buf.getvalue()


def extract_raw_frame_bytes(
    raw_path: Path | None,
    ts_sec: float,
    target_w: int,
    target_h: int,
    cfg: EditorConfig,
    *,
    clip_id: str = "raw_001",
    cut_idx: int = 1,
    cover_crop: bool = False,
) -> bytes:
    """Extract a real JPEG frame from `raw_path` at `ts_sec` via FFmpeg or Pillow, falling back cleanly if unavailable."""
    if raw_path is not None and raw_path.is_file() and raw_path.suffix.lower() in {".png", ".jpg", ".jpeg", ".webp"}:
        try:
            with Image.open(raw_path) as src_im:
                fitted = (
                    ImageOps.fit(src_im.convert("RGB"), (target_w, target_h), Image.Resampling.LANCZOS)
                    if cover_crop
                    else ImageOps.contain(src_im.convert("RGB"), (target_w, target_h), Image.Resampling.LANCZOS)
                )
                buf = io.BytesIO()
                fitted.save(buf, format="JPEG", quality=86)
                return buf.getvalue()
        except OSError as exc:
            logger.warning("Failed reading image %s for storyboard frame: %s", raw_path.name, exc)

    ff = cfg.ffmpeg_bin
    if ff and raw_path is not None and raw_path.is_file():
        if cover_crop:
            vf = f"scale={target_w}:{target_h}:force_original_aspect_ratio=increase,crop={target_w}:{target_h}"
        else:
            vf = (
                f"scale={target_w}:{target_h}:force_original_aspect_ratio=decrease,"
                f"pad={target_w}:{target_h}:(ow-iw)/2:(oh-ih)/2:color=#0B1020"
            )
        try:
            with tempfile.TemporaryDirectory(prefix="sb_frame_") as tmp_dir:
                out_jpg = Path(tmp_dir) / "frame.jpg"
                cmd = [
                    str(ff),
                    "-y",
                    "-ss",
                    f"{max(0.0, ts_sec):.3f}",
                    "-i",
                    str(raw_path),
                    "-frames:v",
                    "1",
                    "-vf",
                    vf,
                    "-q:v",
                    "5",
                    str(out_jpg),
                ]
                res = run_subprocess(cmd, timeout_sec=20, cfg=cfg)
                if res.returncode == 0 and out_jpg.is_file() and out_jpg.stat().st_size > 128:
                    return out_jpg.read_bytes()
                logger.warning("FFmpeg frame extraction returned code %s for %s @ %.2fs", res.returncode, raw_path.name, ts_sec)
        except (OSError, RuntimeError, ValueError, TimeoutError) as exc:
            logger.warning("FFmpeg frame extraction failed for %s: %s", raw_path.name, exc)
    return _fallback_raw_frame_jpg(target_w, target_h, clip_id=clip_id, t_mid=ts_sec, cut_idx=cut_idx)


def render_panel_mockup_bytes(
    raw_jpg_bytes: bytes,
    *,
    panel_idx: int,
    cut: EditCut,
    t_lo: float,
    t_hi: float,
    spoken: str,
    purpose: str,
    blueprint: EditBlueprint,
    manifest: ProjectManifest,
    brand_kit: BrandKitConfig,
    caption_presets: dict[str, Any],
    project_dir: Path,
    has_face: bool | None = None,
    cfg: EditorConfig | None = None,
) -> bytes:
    """Draw a deterministic Pillow mockup of final composition layers on top of the raw frame."""
    eff_cfg = cfg or load_config()
    base = Image.open(io.BytesIO(raw_jpg_bytes)).convert("RGBA")
    pw, ph = base.size
    full_w = max(1, int(blueprint.width))
    full_h = max(1, int(blueprint.height))
    sy = float(ph) / float(full_h)

    overlay = Image.new("RGBA", (pw, ph), (0, 0, 0, 0))
    draw = ImageDraw.Draw(overlay)
    f_sm = _load_preview_font(max(11, int(round(12 * max(0.85, sy * 2.5)))))
    f_md = _load_preview_font(max(13, int(round(14 * max(0.85, sy * 2.6)))))

    t_mid = 0.5 * (t_lo + t_hi)
    layout_mode = resolve_timeline_layout_at(t_mid, blueprint)
    accent_rgb = _parse_hex_rgb(brand_kit.accent, (245, 158, 11))

    # 1. B-roll / Split-top / PiP real first-frame compositing
    idx_map = manifest.by_id()
    active_brolls = [b for b in blueprint.brolls if b.timeline_start < t_hi and (b.timeline_start + b.duration) > t_lo]
    mid_brolls = [b for b in active_brolls if b.timeline_start <= t_mid < (b.timeline_start + b.duration)]
    has_opaque_fullscreen_broll = False
    if active_brolls:
        br = mid_brolls[0] if mid_brolls else active_brolls[0]
        eff_mode = br.usage_mode if br.usage_mode != "auto" else br.placement
        b_item = idx_map.get(br.clip_id)
        b_path = (project_dir / b_item.relative_path) if b_item is not None else None
        if eff_mode in {"split_top_graphic", "split_top"}:
            top_h = int(round(ph * 0.46))
            if b_path is not None and b_path.is_file():
                b_bytes = extract_raw_frame_bytes(b_path, float(br.source_start), pw, top_h, eff_cfg, clip_id=br.clip_id, cut_idx=panel_idx, cover_crop=True)
                b_img = Image.open(io.BytesIO(b_bytes)).convert("RGBA")
                base.paste(b_img, (0, 0))
            else:
                draw.rectangle([0, 0, pw, top_h], fill=(15, 23, 42, 224), outline=accent_rgb + (240,), width=2)
                draw.text((12, max(12, top_h // 2 - 10)), f"SPLIT TOP B-ROLL: {br.clip_id}", font=f_md, fill=(248, 250, 252, 255))
            draw.rectangle([0, max(0, top_h - 4), pw, top_h], fill=accent_rgb + (255,))
        elif eff_mode in {"pip", "pip_top", "pip_top_left", "pip_top_right", "pip_graphic"}:
            pip_w, pip_h = int(pw * 0.44), int(ph * 0.22)
            px0 = 14 if "left" in br.placement else (pw - pip_w - 14 if "right" in br.placement else (pw - pip_w) // 2)
            py0 = int(ph * 0.08)
            if b_path is not None and b_path.is_file():
                b_bytes = extract_raw_frame_bytes(b_path, float(br.source_start), pip_w, pip_h, eff_cfg, clip_id=br.clip_id, cut_idx=panel_idx, cover_crop=True)
                b_img = Image.open(io.BytesIO(b_bytes)).convert("RGBA")
                base.paste(b_img, (px0, py0))
                draw.rounded_rectangle([px0, py0, px0 + pip_w, py0 + pip_h], radius=6, outline=accent_rgb + (235,), width=2)
            else:
                draw.rounded_rectangle([px0, py0, px0 + pip_w, py0 + pip_h], radius=8, fill=(15, 23, 42, 215), outline=accent_rgb + (235,), width=2)
                draw.text((px0 + 8, py0 + 8), f"PiP: {br.clip_id}", font=f_sm, fill=(248, 250, 252, 255))
        elif eff_mode in {"fullscreen", "framed_landscape", "parallax_25d", "screen_zoom"}:
            has_opaque_fullscreen_broll = float(getattr(br, "max_opacity", 1.0)) >= 0.85
            if b_path is not None and b_path.is_file():
                b_bytes = extract_raw_frame_bytes(b_path, float(br.source_start), pw, ph, eff_cfg, clip_id=br.clip_id, cut_idx=panel_idx, cover_crop=True)
                base = Image.open(io.BytesIO(b_bytes)).convert("RGBA")
            else:
                bx1, by1, bx2, by2 = int(pw * 0.06), int(ph * 0.10), int(pw * 0.94), int(ph * 0.70)
                draw.rounded_rectangle([bx1, by1, bx2, by2], radius=10, fill=(15, 23, 42, 190), outline=accent_rgb + (235,), width=2)
                draw.text((bx1 + 12, by1 + 12), f"B-ROLL ({eff_mode}): {br.clip_id}", font=f_md, fill=(248, 250, 252, 255))
        else:
            bx1, by1, bx2, by2 = int(pw * 0.06), int(ph * 0.10), int(pw * 0.94), int(ph * 0.70)
            draw.rounded_rectangle([bx1, by1, bx2, by2], radius=10, fill=(15, 23, 42, 160), outline=accent_rgb + (235,), width=2)
            draw.text((bx1 + 12, by1 + 12), f"B-ROLL ({eff_mode}): {br.clip_id}", font=f_md, fill=(248, 250, 252, 255))

    # 2. Platform safe-zone overlay (scaled from 1080x1920 IG 4:5 safe box for portrait or 6% margin for landscape)
    sz = brand_kit.platform_safe_zone
    if full_h >= full_w:
        sz_box = (sz.x_min * (pw / 1080.0), sz.y_min * (ph / 1920.0), sz.x_max * (pw / 1080.0), sz.y_max * (ph / 1920.0))
    else:
        sz_box = (pw * 0.06, ph * 0.07, pw * 0.94, ph * 0.93)
    _draw_dashed_rect(draw, sz_box, (56, 189, 248, 220), width=2)
    draw.text((int(sz_box[0]) + 4, max(4, int(sz_box[1]) - 15)), "SAFE ZONE", font=f_sm, fill=(56, 189, 248, 240))

    # 3. Face overlay box ONLY when speaker is visible (no opaque fullscreen B-roll) and face is present
    cut_has_face = False if has_opaque_fullscreen_broll else (
        (getattr(cut, "crop_mode", "face_focus") != "center_fill")
        if has_face is None
        else bool(has_face and getattr(cut, "crop_mode", "face_focus") != "center_fill")
    )
    if cut_has_face:
        item = idx_map.get(cut.clip_id)
        fcx = float(item.face_center_x) if item else 0.5
        fcy = float(item.face_center_y) if item else 0.40
        if layout_mode == "split_top_graphic":
            fcy = max(0.56, min(0.84, 0.50 + fcy * 0.45))
        fw, fh = pw * 0.30, ph * 0.22
        fx1 = max(8.0, min(pw - fw - 8.0, fcx * pw - fw * 0.5))
        fy1 = max(8.0, min(ph - fh - 8.0, fcy * ph - fh * 0.5))
        _draw_dashed_rect(draw, (fx1, fy1, fx1 + fw, fy1 + fh), (250, 204, 21, 220), width=2)
        draw.text((int(fx1) + 4, max(4, int(fy1) - 14)), "FACE", font=f_sm, fill=(250, 204, 21, 245))
    # 4. Upper-left subtle brand logo position (~16% width per AGENTS.md #3)
    logo_w = max(44, int(round(pw * 0.16)))
    logo_h = max(18, int(round(logo_w * 0.42)))
    lx, ly = int(pw * 0.04), int(ph * 0.03)
    logo_file = project_dir / "01_input" / "brand_kit" / "logo.png"
    if logo_file.is_file():
        try:
            with Image.open(logo_file) as lg_im:
                lg_rgba = lg_im.convert("RGBA")
                lg_rgba.thumbnail((logo_w, logo_h))
                overlay.alpha_composite(lg_rgba, (lx, ly))
        except OSError as exc:
            logger.warning("Could not composite logo.png in storyboard mockup: %s", exc)
            draw.rounded_rectangle([lx, ly, lx + logo_w, ly + logo_h], radius=5, fill=(15, 23, 42, 165), outline=(248, 250, 252, 175), width=1)
            draw.text((lx + 6, ly + 3), "LOGO 16%", font=f_sm, fill=(248, 250, 252, 230))
    else:
        draw.rounded_rectangle([lx, ly, lx + logo_w, ly + logo_h], radius=5, fill=(15, 23, 42, 165), outline=(248, 250, 252, 175), width=1)
        draw.text((lx + 6, ly + 3), "LOGO", font=f_sm, fill=(248, 250, 252, 230))

    if (not cut_has_face) and (not has_opaque_fullscreen_broll):
        draw.text((lx, ly + logo_h + 6), "CENTER FILL / SCREEN (NO FACE)", font=f_sm, fill=(148, 163, 184, 240))

    # 5. MotionCard mockup using actual rendered card template still PNG (strict anchor containment)
    is_last_cut = panel_idx == len(blueprint.cuts)

    def _in_panel_ts(ts: float) -> bool:
        if panel_idx == 1 and ts < t_hi:
            return True
        if is_last_cut:
            return t_lo <= ts <= t_hi + 0.05
        return t_lo <= ts < t_hi

    indexed_active_cards = [
        (c_idx, m)
        for c_idx, m in enumerate(blueprint.motion_cards)
        if _in_panel_ts(float(m.timeline_start))
    ]
    if indexed_active_cards:
        mc_idx, mc = indexed_active_cards[0]
        try:
            from .motion_graphics import render_card_preview_still

            card_png = project_dir / "03_blueprint" / "card_previews" / f"card_{mc_idx:03d}_{mc.template}.png"
            card_still = render_card_preview_still(mc, full_w, full_h, out_png=card_png)
            card_scaled = card_still.resize((pw, ph), Image.Resampling.LANCZOS)
            overlay = Image.alpha_composite(overlay, card_scaled)
            draw = ImageDraw.Draw(overlay)
        except Exception as exc:
            logger.warning("Falling back to simplified card preview for %s: %s", mc.headline, exc)
            card_x1, card_x2 = int(pw * 0.08), int(pw * 0.92)
            card_y1 = int(ph * (0.56 if mc.y_anchor == "bottom" else (0.40 if mc.y_anchor in {"middle", "center"} else 0.14)))
            card_h = max(46, int(ph * 0.11))
            card_accent = _parse_hex_rgb(mc.accent_color or brand_kit.accent, accent_rgb)
            draw.rounded_rectangle([card_x1, card_y1, card_x2, card_y1 + card_h], radius=10, fill=(10, 15, 28, 235), outline=card_accent + (245,), width=2)
            draw.text((card_x1 + 16, card_y1 + 8), (mc.headline or "CARD")[:28], font=f_md, fill=(248, 250, 252, 255))

    # 6. KeywordPop mockup (strict anchor containment)
    active_pops = [k for k in getattr(blueprint, "keyword_pops", []) if _in_panel_ts(float(k.timeline_start))]
    if active_pops:
        kp = active_pops[0]
        ky = int(ph * float(kp.y_pct or 0.18))
        draw.rounded_rectangle([int(pw * 0.16), ky, int(pw * 0.84), ky + 34], radius=8, fill=(15, 23, 42, 215), outline=accent_rgb + (230,), width=2)
        draw.text((int(pw * 0.20), ky + 8), f"{kp.small_line} {kp.accent_line.upper()}"[:32], font=f_sm, fill=(250, 204, 21, 255))

    # 7. Caption lane mockup (suppress [RAW BURNED CAPTIONS KEPT] beneath opaque fullscreen B-roll)
    presets = caption_presets.get("caption_presets") or {}
    preset_key = str(blueprint.caption_style or brand_kit.caption_style or "phrase_box")
    preset = presets.get(preset_key) or presets.get("black_bar") or {}
    cap_bg = _parse_hex_rgb(str(preset.get("bg") or brand_kit.caption_box_color), _parse_hex_rgb(brand_kit.caption_box_color))
    cap_fg = _parse_hex_rgb(str(preset.get("text") or brand_kit.text_light), (255, 255, 255))

    active_rects = active_graphic_content_rects_at(t_mid, blueprint, full_w, full_h)
    cap_y = int(round(ph * 0.48)) if layout_mode == "split_top_graphic" else int(round(ph * 0.72))
    if active_rects and layout_mode != "split_top_graphic":
        max_rect_bot = max(r[3] for r in active_rects) * sy
        if max_rect_bot + 10 < ph * 0.84:
            cap_y = max(cap_y, int(round(max_rect_bot + 8)))
    cap_x1, cap_x2 = int(sz_box[0] + 6), int(sz_box[2] - 6)
    cap_h = 30
    suppress_caption = bool(getattr(blueprint, "captions_on_broll_only", False) and not active_brolls)
    if suppress_caption and not has_opaque_fullscreen_broll:
        badge_y = ph - 26
        _draw_dashed_rect(draw, (cap_x1, badge_y - 4, cap_x2, badge_y + 18), (148, 163, 184, 180), width=1)
        draw.text((cap_x1 + 8, badge_y), "[RAW BURNED CAPTIONS KEPT]", font=f_sm, fill=(226, 232, 240, 225))
    else:
        cap_text = _devanagari_to_latin(spoken) if contains_devanagari(spoken) else spoken
        cap_snip = (" ".join(cap_text.split()[:5]) or "[caption lane]")[:34]
        draw.rounded_rectangle([cap_x1, cap_y, cap_x2, min(ph - 6, cap_y + cap_h)], radius=8, fill=cap_bg + (228,), outline=(255, 255, 255, 130), width=1)
        draw.text((cap_x1 + 10, cap_y + 7), cap_snip, font=f_sm, fill=cap_fg + (255,))

    # 8. Corner effect/transition & beat pill (dynamic width so transition names never truncate mid-word)
    pill = f"#{panel_idx} {purpose.upper()} | {cut.zoom_punch} | {cut.transition_in}"
    pill_w = min(pw - 18, max(200, int(len(pill) * 6.8 + 16)))
    draw.rounded_rectangle([pw - pill_w - 6, 6, pw - 6, 26], radius=6, fill=(15, 23, 42, 215), outline=accent_rgb + (200,), width=1)
    draw.text((pw - pill_w, 9), pill[:38], font=f_sm, fill=(248, 250, 252, 240))

    composited = Image.alpha_composite(base, overlay).convert("RGB")
    buf = io.BytesIO()
    composited.save(buf, format="JPEG", quality=85)
    return buf.getvalue()


def _find_alternative_hook_candidate(project_dir: Path, blueprint: EditBlueprint) -> dict[str, Any] | None:
    """Compare Cut #1 against Hook Candidates in VIDEO_BRIEF.md / transcript and return higher-scoring alternative."""
    vb_path = project_dir / "02_index" / "VIDEO_BRIEF.md"
    cands: list[dict[str, Any]] = []
    if vb_path.is_file():
        txt = vb_path.read_text(encoding="utf-8", errors="ignore")
        for m in re.finditer(r"^\d+\.\s+`([\d.]+)s[–-]([\d.]+)s`\s*\(score=([\d.]+)[^)]*\)(?::\s*(.*))?$", txt, re.M):
            cands.append(
                {
                    "start": float(m.group(1)),
                    "end": float(m.group(2)),
                    "score": float(m.group(3)),
                    "text": (m.group(4) or "").strip(),
                }
            )
    if not cands:
        return None
    open_cut = blueprint.cuts[0] if blueprint.cuts else None
    if open_cut is None:
        return None
    open_cands = [c for c in cands if c["start"] <= open_cut.source_end and c["end"] >= open_cut.source_start]
    open_score = max((c["score"] for c in open_cands), default=0.0)
    better = [
        c
        for c in cands
        if c["start"] > open_cut.source_end - 0.1 and c["score"] > open_score
    ]
    if not better:
        return None
    better.sort(key=lambda c: (-c["score"], c["start"]))
    alt = better[0]
    if not alt.get("text"):
        tr_p = project_dir / "02_index" / "transcript.json"
        if tr_p.is_file():
            try:
                segs = json.loads(tr_p.read_text(encoding="utf-8"))
                matched = [
                    str(s.get("text") or "").strip()
                    for s in segs
                    if isinstance(s, dict) and float(s.get("start", 0.0)) < alt["end"] and float(s.get("end", 0.0)) > alt["start"]
                ]
                alt["text"] = " ".join(matched).strip()[:160]
            except Exception:
                pass
    return alt


def _loudness_target_label(target_format: str) -> str:
    if target_format == "format_3_podcast":
        return "-16.0 LUFS / TP -1.5 dBTP"
    return "-14.0 LUFS / TP -1.0 dBTP"


def _estimate_music_bpm(music_path: Path | None, project_dir: Path | None, cfg: EditorConfig) -> float:
    if music_path is None or not music_path.is_file():
        return 0.0
    cache_key = f"music:{music_path.name}"
    beats_path = (project_dir / "02_index" / "audio_beats.json") if project_dir is not None else None
    cached: dict[str, Any] = {}
    if beats_path is not None and beats_path.is_file():
        try:
            cached = json.loads(beats_path.read_text(encoding="utf-8"))
            if isinstance(cached.get(cache_key), dict) and float(cached[cache_key].get("estimated_bpm") or 0.0) > 0:
                return float(cached[cache_key]["estimated_bpm"])
        except (OSError, json.JSONDecodeError, ValueError):
            cached = {}

    bpm = 0.0
    try:
        from .audio_analysis import detect_audio_beats_and_onsets

        res = detect_audio_beats_and_onsets(music_path, cfg, max_sec=60.0)
        bpm = float(res.get("estimated_bpm") or 0.0)
    except Exception as exc:
        logger.warning("detect_audio_beats_and_onsets failed for %s: %s", music_path.name, exc)

    if bpm <= 0.0 and music_path.suffix.lower() == ".wav":
        try:
            import wave
            import numpy as _np

            with wave.open(str(music_path), "rb") as wf:
                sr = wf.getframerate()
                n_ch = wf.getnchannels()
                raw_bytes = wf.readframes(min(wf.getnframes(), sr * 60))
            arr = _np.frombuffer(raw_bytes, dtype=_np.int16).astype(_np.float32)
            if n_ch > 1 and arr.size >= n_ch:
                arr = arr[: (arr.size // n_ch) * n_ch].reshape(-1, n_ch).mean(axis=1)
            hop = max(1, int(0.02 * sr))
            n_frames = arr.size // hop
            if n_frames > 16:
                rms = _np.sqrt(_np.mean(arr[: n_frames * hop].reshape(n_frames, hop) ** 2, axis=1) + 1e-12)
                onset = _np.maximum(0.0, _np.diff(rms, prepend=rms[0]))
                onset = onset - float(_np.mean(onset))
                ac = _np.correlate(onset, onset, mode="full")[len(onset) - 1 :]
                lo_lag = max(1, int(50 * 60 / 180))
                hi_lag = min(len(ac) - 1, int(50 * 60 / 60))
                if hi_lag > lo_lag:
                    best_lag = int(_np.argmax(ac[lo_lag : hi_lag + 1])) + lo_lag
                    bpm = round(60.0 / (best_lag * 0.02), 1)
        except Exception as exc:
            logger.warning("WAV BPM fallback failed for %s: %s", music_path.name, exc)

    if bpm > 0.0 and beats_path is not None and isinstance(cached, dict):
        try:
            cached[cache_key] = {"estimated_bpm": round(bpm, 1)}
            beats_path.parent.mkdir(parents=True, exist_ok=True)
            atomic_write_text(beats_path, json.dumps(cached, indent=2), encoding="utf-8")
        except OSError as exc:
            logger.warning("Failed caching BPM for %s: %s", music_path.name, exc)
    return bpm


def _resolve_audio_bed_info(
    blueprint: EditBlueprint,
    cfg: EditorConfig,
    project_dir: Path | None = None,
) -> str:
    track = blueprint.music_track or "none"
    mode = getattr(blueprint, "audio_mode", "bake") or "bake"
    loudness = _loudness_target_label(blueprint.target_format)
    if track == "none":
        return f"none (voice-only | audio_mode={mode} | loudness={loudness})"
    music_path: Path | None = None
    if project_dir is not None:
        try:
            from .global_library import resolve_music_path

            music_path = resolve_music_path(
                track,
                project_dir,
                cfg,
                allow_unknown_license=not bool(getattr(cfg, "enforce_license_gate", False)),
                target_format=blueprint.target_format,
            )
        except Exception as exc:
            logger.warning("resolve_music_path failed for %s: %s", track, exc)
    if music_path is None:
        cand = Path(track)
        if cand.is_file():
            music_path = cand
    bpm = _estimate_music_bpm(music_path, project_dir, cfg)
    track_lbl = music_path.name if music_path is not None else Path(track).name or track
    bpm_part = f", {bpm:.1f} BPM" if bpm > 0 else ", BPM n/a"
    return (
        f"{track_lbl} (audio_mode={mode}{bpm_part}; "
        f"ducking {float(blueprint.music_duck_db):.1f} dB; loudness {loudness})"
    )


def _collect_reference_reels_info(project_dir: Path, manifest: ProjectManifest) -> list[dict[str, str]]:
    refs: list[dict[str, str]] = []
    seen: set[str] = set()
    disc_path = project_dir / "05_research" / "discovered_references.json"
    if disc_path.is_file():
        try:
            data = json.loads(disc_path.read_text(encoding="utf-8"))
            for item in (data.get("selected") or data.get("reels") or []):
                if not isinstance(item, dict):
                    continue
                rid = str(item.get("shortcode") or item.get("id") or item.get("url") or "ref")
                seen.add(rid)
                refs.append(
                    {
                        "id": rid,
                        "source": str(item.get("source") or "discovery"),
                        "handle": str(item.get("handle") or ""),
                        "sampled_at": str(item.get("sampled_at") or "unknown"),
                        "label": str(item.get("url") or item.get("title") or rid),
                    }
                )
        except (OSError, json.JSONDecodeError) as exc:
            logger.warning("Failed reading discovered_references.json: %s", exc)

    for it in manifest.items:
        if it.category == "reference" and it.clip_id not in seen:
            refs.append(
                {
                    "id": it.clip_id,
                    "source": it.source or "operator_reference",
                    "handle": it.handle or "",
                    "sampled_at": it.downloaded_at or "operator_local",
                    "label": it.source_url or it.orig_filename,
                }
            )
    return refs


def render_storyboard_html(
    project_dir: Path,
    blueprint: EditBlueprint | None = None,
    manifest: ProjectManifest | None = None,
    remapped_words: list[Any] | None = None,
    cfg: EditorConfig | None = None,
    *,
    extra_context: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """
    Generate self-contained `03_blueprint/storyboard.html` with inline CSS, real/fallback raw frames,
    Pillow composition mockups, metrics header, SHA-256 digest, and approve command.
    """
    cfg = cfg or load_config()
    project_dir = Path(project_dir).resolve()
    bp_dir = project_dir / "03_blueprint"
    bp_dir.mkdir(parents=True, exist_ok=True)

    if blueprint is None:
        bp_path = bp_dir / "edit_blueprint.json"
        if not bp_path.is_file():
            bp_path = bp_dir / "edit_blueprint.draft.json"
        if not bp_path.is_file():
            raise FileNotFoundError(f"Missing edit_blueprint.json or edit_blueprint.draft.json in {bp_dir}")
        blueprint = EditBlueprint.model_validate(json.loads(bp_path.read_text(encoding="utf-8")))

    if manifest is None:
        mf_path = project_dir / "02_index" / "manifest.json"
        if not mf_path.is_file():
            raise FileNotFoundError(f"Missing 02_index/manifest.json in {project_dir}")
        manifest = ProjectManifest.model_validate(json.loads(mf_path.read_text(encoding="utf-8")))

    segments: list[TranscriptSegment] = []
    if remapped_words is None:
        t_path = project_dir / "02_index" / "transcript.json"
        if t_path.is_file():
            try:
                raw_t = json.loads(t_path.read_text(encoding="utf-8"))
                segments = reconcile_transcript_boundary_words(
                    [TranscriptSegment.model_validate(item) for item in raw_t if isinstance(item, dict)]
                )
            except (OSError, json.JSONDecodeError, ValueError) as exc:
                logger.warning("Failed reading transcript.json for storyboard render: %s", exc)
        remapped_words = time_remap(segments, blueprint.cuts)

    # Ensure companion storyboard.md exists (and remains hash-synchronized with blueprint)
    from .workflow_gates import (
        _rationale_mentions_absent_item,
        build_canonical_storyboard_rows,
        summarize_judges_status,
        write_storyboard_md,
    )

    sb_md_path = bp_dir / "storyboard.md"
    write_storyboard_md(
        project_dir,
        blueprint,
        manifest,
        remapped_words,
        cfg=cfg,
        transcript_segments=(segments or None),
    )

    brand_kit = load_brand_kit(project_dir)
    caption_presets = load_caption_presets()
    targets = load_reference_targets(project_dir, manifest)
    canon_rows = build_canonical_storyboard_rows(
        project_dir,
        blueprint,
        manifest,
        remapped_words,
        transcript_segments=(segments or None),
    )

    # Council & Trending audio context
    council_data: dict[str, Any] = {}
    council_p = bp_dir / "council.json"
    if council_p.is_file():
        try:
            council_data = json.loads(council_p.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError) as exc:
            logger.warning("Failed reading council.json: %s", exc)

    council_sb: dict[str, Any] = {}
    csb_p = bp_dir / "council_storyboard.json"
    if csb_p.is_file():
        try:
            council_sb = json.loads(csb_p.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError) as exc:
            logger.warning("Failed reading council_storyboard.json: %s", exc)

    trending_info: dict[str, Any] = {}
    tr_aud_p = project_dir / "05_research" / "TRENDING_AUDIO.json"
    if tr_aud_p.is_file():
        try:
            trending_info = json.loads(tr_aud_p.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError) as exc:
            logger.warning("Failed reading TRENDING_AUDIO.json: %s", exc)

    broll_rel_data: dict[str, Any] = {}
    if (bp_dir / "broll_relevance.json").is_file():
        try:
            broll_rel_data = json.loads((bp_dir / "broll_relevance.json").read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError) as exc:
            logger.warning("Failed reading broll_relevance.json: %s", exc)

    card_fit_data: dict[str, Any] = {}
    if (bp_dir / "card_fit_reviews.json").is_file():
        try:
            card_fit_data = json.loads((bp_dir / "card_fit_reviews.json").read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError) as exc:
            logger.warning("Failed reading card_fit_reviews.json: %s", exc)

    overlay_audit_data: dict[str, Any] = {}
    if (bp_dir / "overlay_audit.json").is_file():
        try:
            overlay_audit_data = json.loads((bp_dir / "overlay_audit.json").read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError) as exc:
            logger.warning("Failed reading overlay_audit.json: %s", exc)

    # Compute header metrics & canonical target compliance once
    strict_targets = bool((extra_context or {}).get("strict_targets", False))
    compliance = evaluate_target_compliance(blueprint, targets, strict_targets=strict_targets)
    creative_gates = validate_creative_gates(blueprint, manifest, project_dir, remapped_words, strict_anchors=False)
    from .workflow_gates import compute_anchor_offsets

    anchor_tel = compute_anchor_offsets(blueprint, remapped_words)
    m_vals = compliance["metrics"]
    total_dur = float(m_vals["duration_sec"])
    cut_count = int(m_vals["cut_count"])
    actual_asl = float(m_vals["actual_asl_sec"])
    tgt_asl = float(m_vals["target_asl_sec"])
    cards_per_min = float(m_vals["cards_per_min"])
    tgt_cadence_sec = float(m_vals["target_card_cadence_sec"])
    tgt_cpm = float(m_vals["target_cards_per_min"])
    speaker_pct = float(m_vals["speaker_pct"])
    tgt_speaker_pct = float(m_vals["target_speaker_pct"])

    preview_w, preview_h = (360, 640) if blueprint.height >= blueprint.width else (640, 360)
    idx_map = manifest.by_id()
    beat_diffs_by_idx: dict[str, dict[str, Any]] = {}
    for d in (council_sb.get("beat_diffs") or []):
        if not isinstance(d, dict):
            continue
        c_key = str(d.get("cut_index"))
        row_for_d = canon_rows[int(c_key) - 1] if c_key.isdigit() and 1 <= int(c_key) <= len(canon_rows) else None
        if row_for_d and _rationale_mentions_absent_item(
            f"{d.get('after', '')} {d.get('reason', '')}",
            blueprint,
            active_brolls=row_for_d.get("active_brolls"),
            active_cards=row_for_d.get("active_cards"),
            active_effects=row_for_d.get("active_fx"),
        ):
            continue
        beat_diffs_by_idx[c_key] = d

    # Source vs output resolution & burned-in captions info (Item 10)
    raw_items = [it for it in manifest.items if it.category == "raw" and it.media_kind == "video"]
    primary_raw = raw_items[0] if raw_items else None
    src_w = int(primary_raw.width) if primary_raw and primary_raw.width > 0 else int(blueprint.width)
    src_h = int(primary_raw.height) if primary_raw and primary_raw.height > 0 else int(blueprint.height)
    upscale_factor = round(max(float(blueprint.width) / max(1, src_w), float(blueprint.height) / max(1, src_h)), 2)
    res_summary = f"Source {src_w}x{src_h} -> Output {blueprint.width}x{blueprint.height} ({upscale_factor:.2f}x)"
    has_burned_kept = bool(primary_raw and primary_raw.has_burned_captions and not getattr(blueprint, "cover_burned_captions", False))

    panels_html: list[str] = []
    for idx, cut in enumerate(blueprint.cuts):
        row = canon_rows[idx] if idx < len(canon_rows) else {}
        dur = float(row.get("dur") or (cut.source_end - cut.source_start) / max(0.01, cut.speed))
        t_lo = float(row.get("t_lo") or 0.0)
        t_hi = float(row.get("t_hi") or dur)
        t_src_mid = 0.5 * (cut.source_start + cut.source_end)
        spoken_display = str(row.get("spoken") or "(visual beat)")
        purpose = str(row.get("purpose") or "BEAT")
        on_screen_lbl = str(row.get("on_screen") or f"Speaker ({cut.clip_id})")

        item = idx_map.get(cut.clip_id)
        raw_fp = (project_dir / item.relative_path) if item is not None else None
        raw_jpg = extract_raw_frame_bytes(
            raw_fp,
            t_src_mid,
            preview_w,
            preview_h,
            cfg,
            clip_id=cut.clip_id,
            cut_idx=idx + 1,
        )
        cut_has_face = getattr(cut, "crop_mode", "face_focus") != "center_fill"
        mock_jpg = render_panel_mockup_bytes(
            raw_jpg,
            panel_idx=idx + 1,
            cut=cut,
            t_lo=t_lo,
            t_hi=t_hi,
            spoken=spoken_display,
            purpose=purpose,
            blueprint=blueprint,
            manifest=manifest,
            brand_kit=brand_kit,
            caption_presets=caption_presets,
            project_dir=project_dir,
            has_face=cut_has_face,
            cfg=cfg,
        )
        raw_b64 = base64.b64encode(raw_jpg).decode("ascii")
        mock_b64 = base64.b64encode(mock_jpg).decode("ascii")

        active_fx = list(row.get("active_fx") or [])
        active_sfx = list(row.get("active_sfx") or [])

        treatment_bits = [
            f"Crop: {cut.crop_mode}" + (" (no face detected)" if not cut_has_face else ""),
            f"Zoom: {cut.zoom_punch}",
            f"Transition: {cut.transition_in}",
            f"Visual: {on_screen_lbl}",
        ]
        if active_fx:
            treatment_bits.append("Effects: " + ", ".join(e.effect_name for e in active_fx))
        if active_sfx:
            treatment_bits.append("SFX: " + ", ".join(s.sfx_name for s in active_sfx))

        rationale = str(row.get("rationale") or "No change from baseline plan")
        diff_info = beat_diffs_by_idx.get(str(idx + 1))
        diff_html = ""
        if diff_info:
            diff_html = (
                f"<p><strong>Council Edit Diff:</strong> <code>{html.escape(str(diff_info.get('before', '')))}</code>"
                f" &rarr; <code>{html.escape(str(diff_info.get('after', '')))}</code>"
                + (f" ({html.escape(str(diff_info.get('seat', '')))})" if diff_info.get("seat") else "")
                + "</p>"
            )

        # Per-beat relevance & card fit annotations (exact beat span assignment; unverified & scorer labels surfaced clearly)
        active_brolls_beat = list(row.get("active_brolls") or [])
        broll_notes_html = ""
        if active_brolls_beat and broll_rel_data:
            br_Entries = []
            for br_b in active_brolls_beat:
                hit = next(
                    (
                        r for r in (broll_rel_data.get("kept") or [])
                        if r.get("clip_id") == br_b.clip_id and abs(float(r.get("timeline_start", -1)) - float(br_b.timeline_start)) <= 0.15
                    ),
                    None,
                )
                if hit:
                    status_tag = "VERIFIED" if hit.get("verified") else f"UNVERIFIED ({hit.get('failure_reason') or 'fallback'})"
                    scorer_tag = str(hit.get("scorer") or "unknown")
                    br_Entries.append(
                        f"<code>{html.escape(br_b.clip_id)}</code> [{html.escape(status_tag)}] "
                        f"score={hit['score']} by <code>{html.escape(scorer_tag)}</code> ({html.escape(str(hit.get('reason') or ''))})"
                    )
            if br_Entries:
                broll_notes_html = "<p><strong>B-roll Relevance:</strong> " + "; ".join(br_Entries) + "</p>"

        card_notes_html = ""
        if card_fit_data:
            c_entries = []
            for rev in (card_fit_data.get("reviews") or []):
                ts = float(rev.get("timeline_start", -1.0))
                in_beat = (t_lo <= ts < t_hi) or (idx == cut_count - 1 and t_lo <= ts <= t_hi)
                if in_beat:
                    tag = f"{rev.get('kind', 'card')}: {rev.get('headline', '')}"
                    c_status = "VERIFIED" if rev.get("verified") else "UNVERIFIED"
                    c_scorer = str(rev.get("scorer") or "offline_rubric")
                    c_entries.append(
                        f"<code>{html.escape(tag)}</code> [{html.escape(c_status)}] "
                        f"fit={rev.get('score')} by <code>{html.escape(c_scorer)}</code> ({html.escape(str(rev.get('reason') or ''))})"
                    )
            if c_entries:
                card_notes_html = "<p><strong>Card / Pop Fit:</strong> " + "; ".join(c_entries) + "</p>"

        anchor_notes_html = ""
        beat_anc_items = [
            it
            for it in (anchor_tel.get("items") or [])
            if (t_lo <= float(it.get("timeline_at", -1.0)) < t_hi) or (idx == cut_count - 1 and t_lo <= float(it.get("timeline_at", -1.0)) <= t_hi)
        ]
        if beat_anc_items:
            a_bits = []
            for it in beat_anc_items:
                off_s = f"{it['offset_sec']:+.2f}s" if it.get("offset_sec") is not None else "n/a"
                sp_s = f"{it['spoken_time']:.2f}s" if it.get("spoken_time") is not None else "unmatched"
                flag_cls = "" if it.get("in_sync") else " [>0.3s OFF]"
                a_bits.append(
                    f"<code>{html.escape(str(it['kind']))}:{html.escape(str(it['label']))}</code> "
                    f"anchor=<code>{html.escape(str(it.get('anchor_phrase') or '-'))}</code> "
                    f"spoken={sp_s} offset=<code>{off_s}{flag_cls}</code>"
                )
            anchor_notes_html = "<p><strong>Anchor Timing:</strong> " + "; ".join(a_bits) + "</p>"

        panels_html.append(
            f"""
        <article class="storyboard-panel" data-cut-index="{idx + 1}">
          <div class="panel-head">
            <span class="beat-num">Beat #{idx + 1}</span>
            <span class="badge badge-{html.escape(purpose.lower())}">{html.escape(purpose.upper())}</span>
            <span class="timing">{t_lo:.2f}s &ndash; {t_hi:.2f}s ({dur:.2f}s | src {cut.source_start:.2f}s&ndash;{cut.source_end:.2f}s)</span>
          </div>
          <div class="panel-frames">
            <figure>
              <img src="data:image/jpeg;base64,{raw_b64}" alt="Raw frame cut {idx + 1}" />
              <figcaption>Raw Frame ({html.escape(cut.clip_id)} @ {t_src_mid:.2f}s)</figcaption>
            </figure>
            <figure>
              <img src="data:image/jpeg;base64,{mock_b64}" alt="Composed mockup cut {idx + 1}" />
              <figcaption>Composition Mockup ({html.escape(blueprint.caption_style)})</figcaption>
            </figure>
          </div>
          <div class="panel-meta">
            <p><strong>Spoken line:</strong> <span class="spoken">{html.escape(spoken_display)}</span></p>
            <p><strong>Visual / FX / Transition:</strong> {html.escape(" | ".join(treatment_bits))}</p>
            {broll_notes_html}
            {card_notes_html}
            {anchor_notes_html}
            {diff_html}
            <p><strong>Persona rationale:</strong> {html.escape(rationale)}</p>
          </div>
        </article>"""
        )

    md_sha256 = hashlib.sha256(sb_md_path.read_bytes()).hexdigest() if sb_md_path.is_file() else ""
    bp_json_path = bp_dir / ("edit_blueprint.json" if (bp_dir / "edit_blueprint.json").is_file() else "edit_blueprint.draft.json")
    bp_sha256 = hashlib.sha256(bp_json_path.read_bytes()).hexdigest() if bp_json_path.is_file() else ""
    approve_cmd = f".video_editor_storage\\.venv\\Scripts\\python.exe -m tools.video_editor.cli approve-storyboard --project {blueprint.project_slug}"
    approve_cmd_alt = f"python -m tools.video_editor.cli approve-storyboard --project {blueprint.project_slug}"

    audio_bed = _resolve_audio_bed_info(blueprint, cfg, project_dir=project_dir)
    eff_mode = getattr(blueprint, "audio_mode", "bake") or "bake"
    rec_track_name = (blueprint.music_track or "").strip()
    if trending_info:
        top_tracks = trending_info.get("tracks") or trending_info.get("trending_audio") or []
        if top_tracks:
            top0 = top_tracks[0]
            label = top0.get("title") or top0.get("song_name") or str(top0)
            bpm_txt = f" (~{top0['bpm']} BPM)" if isinstance(top0, dict) and top0.get("bpm") else ""
            rec_track_name = f"{label}{bpm_txt}"
    if eff_mode == "bake":
        rec_audio_str = f"audio_mode=bake (mixing '{rec_track_name or 'chosen bed'}' into MP4)"
    elif eff_mode == "both":
        rec_audio_str = f"audio_mode=both (exports clean MP4 + baked MP4; in-app: add '{rec_track_name or 'chosen track'}' in the Instagram app)"
    elif rec_track_name:
        rec_audio_str = f"audio_mode=in_app (clean MP4 export; add '{rec_track_name}' in the Instagram app)"
    else:
        rec_audio_str = "audio_mode=in_app (clean MP4 export; add trending audio in the Instagram app)"

    refs = _collect_reference_reels_info(project_dir, manifest)
    if refs:
        refs_html = "".join(
            f"<li><code>{html.escape(r['id'])}</code> ({html.escape(r['source'])}"
            f"{' @' + html.escape(r['handle']) if r['handle'] else ''}) &mdash; "
            f"sampled_at=<code>{html.escape(r['sampled_at'])}</code> | {html.escape(r['label'])}</li>"
            for r in refs
        )
    else:
        refs_html = "<li>No external or operator reference reels supplied; using pipeline baseline pacing targets.</li>"

    seats = council_data.get("seats") or []
    lead_ed = council_data.get("lead_editor") or blueprint.lead_editor
    council_mode = str(council_sb.get("mode") or (extra_context or {}).get("council_mode") or "deterministic_roster")
    council_status = str(council_sb.get("status") or "")
    applied_ops_cnt = council_sb.get("applied_count")
    sc_before = council_sb.get("score_before")
    sc_after = council_sb.get("score_after")
    iter_cnt = council_sb.get("iterations")
    council_note = str(council_sb.get("summary_note") or (extra_context or {}).get("council_note") or "")
    if council_status == "not_run: llm_unavailable":
        council_metrics_str = "Council did not run (LLM unavailable)"
    elif council_status == "council no-op":
        council_metrics_str = f"council no-op (0 ops applied, score {sc_before} -> {sc_after}, {iter_cnt or 1} iter)"
    elif applied_ops_cnt is not None and sc_before is not None and sc_after is not None:
        council_metrics_str = f"{applied_ops_cnt} ops applied, score {sc_before} -> {sc_after} ({iter_cnt or 1} iter)"
    else:
        council_metrics_str = council_mode
    extra_note = f" ({council_note})" if (council_note and council_note not in council_metrics_str and council_status != "not_run: llm_unavailable") else ""
    council_summary = f"{len(seats) or len(blueprint.mentor_council)} seats, lead={lead_ed} | {council_metrics_str}{extra_note}"
    judges_info = summarize_judges_status(project_dir)

    degradation_notes = list((extra_context or {}).get("degradation_notes") or [])
    if not degradation_notes:
        disc_stat = project_dir / "05_research" / "discovery_status.json"
        if disc_stat.is_file():
            try:
                ds_obj = json.loads(disc_stat.read_text(encoding="utf-8"))
                degradation_notes.extend(str(n) for n in (ds_obj.get("notes") or ds_obj.get("errors") or []) if n)
            except (OSError, json.JSONDecodeError) as exc:
                logger.warning("Failed reading discovery_status.json: %s", exc)

    warn_items: list[str] = [str(n) for n in degradation_notes if str(n).strip()]
    strict_lbl = "BLOCKING (--strict-targets enabled)" if strict_targets else "non-blocking unless --strict-targets"
    for miss in compliance.get("warnings") or []:
        warn_items.append(f"Pacing target miss ({strict_lbl}): {miss}")
    if upscale_factor > 1.5:
        warn_items.append(
            f"Resolution upscale warning: source {src_w}x{src_h} upscaled {upscale_factor:.2f}x (>1.50x) to {blueprint.width}x{blueprint.height}."
        )
    if has_burned_kept:
        warn_items.append(
            "Raw burned-in captions kept (cover_burned_captions=false, captions_on_broll_only=true): verify original burned captions do not clash with lower-third graphics."
        )
    for u_warn in card_fit_data.get("ungrounded_warnings") or []:
        warn_items.append(str(u_warn))
    if not card_fit_data:
        from .workflow_gates import _load_grounded_corpus, _find_ungrounded_card_tokens

        corp = _load_grounded_corpus(project_dir, canon_rows)
        for mc in blueprint.motion_cards:
            for tok in _find_ungrounded_card_tokens(f"{mc.headline} {mc.subtext}".strip(), corp):
                warn_items.append(f"Ungrounded stat/entity '{tok}' in MotionCard '{mc.headline}' @{mc.timeline_start:.2f}s.")
        for kp in getattr(blueprint, "keyword_pops", []) or []:
            for tok in _find_ungrounded_card_tokens(f"{kp.small_line} {kp.accent_line}".strip(), corp):
                warn_items.append(f"Ungrounded stat/entity '{tok}' in KeywordPop '{kp.accent_line}' @{kp.timeline_start:.2f}s.")

    info_items: list[str] = [str(n) for n in (creative_gates.get("info_notes") or []) if str(n).strip()]
    info_items.extend(str(n) for n in (overlay_audit_data.get("spacing_notes") or []) if str(n).strip())
    info_items.extend(str(n) for n in (overlay_audit_data.get("actions") or []) if str(n).strip())
    for rej in (broll_rel_data.get("rejected") or []):
        info_items.append(f"B-roll rejected: {rej.get('clip_id')} score={rej.get('score')} ({rej.get('reason')})")
    if broll_rel_data.get("unverified"):
        cur_br_by_id = {b.clip_id: b for b in blueprint.brolls}
        for uv in broll_rel_data["unverified"]:
            cid = str(uv.get("clip_id") or "")
            cur_t = float(cur_br_by_id[cid].timeline_start) if cid in cur_br_by_id else float(uv.get("timeline_start") or 0.0)
            warn_items.append(
                f"B-roll UNVERIFIED: '{cid}' @{cur_t:.2f}s fell back to {uv.get('scorer')} ({uv.get('failure_reason') or 'vision unavailable'})."
            )
    for oos in anchor_tel.get("out_of_sync") or []:
        off_v = f"{oos['offset_sec']:+.2f}s" if oos.get("offset_sec") is not None else "missing/unmatched"
        warn_items.append(
            f"Anchor offset >0.30s: {oos['kind']} '{oos['label']}' @{oos['timeline_at']:.2f}s vs anchor '{oos.get('anchor_phrase')}' ({off_v}). Run `anchors snap`."
        )
    if judges_info["card_fit_unverified"] > 0:
        warn_items.append(
            f"Card-fit UNVERIFIED: {judges_info['card_fit_unverified']} card/pop item(s) scored via offline_rubric instead of live LLM judge."
        )

    degrad_html = (
        "<div class=\"warn-box\"><strong>Warnings &amp; Review Notes:</strong><ul>"
        + "".join(f"<li>{html.escape(w)}</li>" for w in warn_items)
        + "</ul></div>"
        if warn_items
        else ""
    )
    info_html = (
        "<div class=\"info-box\"><strong>Info Notes (Visual Relevance &amp; Layout Audit):</strong><ul>"
        + "".join(f"<li>{html.escape(x)}</li>" for x in info_items)
        + "</ul></div>"
        if info_items
        else ""
    )

    alt_hook = _find_alternative_hook_candidate(project_dir, blueprint)
    alt_hook_html = ""
    if alt_hook:
        alt_hook_html = (
            "<div class=\"warn-box\" style=\"border-color:#38bdf8;background:#0f1d36;\">"
            f"<strong>Alternative Opening Hook Candidate Available:</strong> "
            f"Segment <code>{alt_hook['start']:.2f}s&ndash;{alt_hook['end']:.2f}s</code> scored <code>{alt_hook['score']}</code> "
            f"(higher than current opening). "
            + (f"Quote: &ldquo;{html.escape(alt_hook['text'])}&rdquo;. " if alt_hook.get("text") else "")
            + "Current Beat #1 is preserved (never reordered silently); apply via revision note if preferred."
            "</div>"
        )

    seat_reviews_list = list(council_sb.get("seat_opinions") or [])
    per_seat_data = council_sb.get("per_seat") if isinstance(council_sb.get("per_seat"), dict) else {}
    snap_log = list(council_sb.get("snap_log") or [])
    rejected_notes = list(council_sb.get("rejected_notes") or [])
    lead_dec_str = str(council_sb.get("lead_decision") or "")
    if seat_reviews_list or rejected_notes or per_seat_data:
        li_rows: list[str] = []
        if lead_dec_str:
            li_rows.append(f"<li><strong>Lead Decision ({html.escape(lead_ed)})</strong>: {html.escape(lead_dec_str)}</li>")
        for op in seat_reviews_list:
            if not isinstance(op, dict):
                continue
            s_slug = str(op.get("seat", "seat"))
            status_tag = str(op.get("status") or "accepted").upper()
            ps = per_seat_data.get(s_slug) or {}
            stats_part = ""
            if ps:
                stats_part = (
                    f" [proposed={ps.get('proposed', 0)}, accepted={ps.get('accepted', 0)}, "
                    f"modified={ps.get('modified', 0)}, rejected={ps.get('rejected', 0)}, "
                    f"score={ps.get('score_before')}->{ps.get('score_after')}]"
                )
            li_rows.append(
                f"<li><strong>{html.escape(s_slug)}</strong> [{html.escape(status_tag)}]{html.escape(stats_part)}: "
                f"{html.escape(str(op.get('summary') or op.get('note') or ''))}</li>"
            )
        for sn in snap_log[:12]:
            if isinstance(sn, dict):
                li_rows.append(
                    f"<li><strong>SNAP [{html.escape(str(sn.get('seat', '')))} Beat #{sn.get('beat_id', '?')}]</strong>: "
                    f"<code>{html.escape(str(sn.get('raw_op', '')))}={html.escape(str(sn.get('raw_value', '')))}</code> &rarr; "
                    f"<code>{html.escape(str(sn.get('snapped_op', '')))}={html.escape(str(sn.get('snapped_value', '')))}</code> "
                    f"({html.escape(str(sn.get('reason', '')))})</li>"
                )
        for rj in rejected_notes:
            if isinstance(rj, dict):
                li_rows.append(
                    f"<li><strong>{html.escape(str(rj.get('seat', 'seat')))} [REJECTED]</strong>: "
                    f"{html.escape(str(rj.get('note', '')))} &mdash; <em>Reason:</em> {html.escape(str(rj.get('reason', '')))}</li>"
                )
        council_details_html = (
            "<details style=\"margin-top:12px;background:#0d1426;border:1px solid var(--border);border-radius:10px;padding:10px 14px;\">"
            f"<summary style=\"cursor:pointer;font-weight:600;\">Council Seats ({len(seats) or len(blueprint.mentor_council)} consulted, {html.escape(council_metrics_str)}, {len(rejected_notes)} rejected note(s))</summary>"
            f"<ul>{''.join(li_rows)}</ul></details>"
        )
    else:
        seat_items_html = "".join(
            f"<li><code>{html.escape(str(s.get('slug') or s.get('role') or s) if isinstance(s, dict) else str(s))}</code></li>"
            for s in (seats or blueprint.mentor_council)
        )
        council_details_html = (
            "<details style=\"margin-top:12px;background:#0d1426;border:1px solid var(--border);border-radius:10px;padding:10px 14px;\">"
            f"<summary style=\"cursor:pointer;font-weight:600;\">Council Seats ({len(seats) or len(blueprint.mentor_council)} consulted)</summary>"
            f"<ul>{seat_items_html}</ul></details>"
        )

    now_iso = dt.datetime.now(dt.timezone.utc).isoformat()
    html_doc = f"""<!DOCTYPE html>
<html lang="en">
<head>
  <meta charset="utf-8" />
  <meta name="viewport" content="width=device-width, initial-scale=1" />
  <title>Visual Storyboard &mdash; {html.escape(blueprint.project_slug)}</title>
  <style>
    :root {{
      --bg: #0b1020;
      --panel: #11182c;
      --border: #24314f;
      --text: #e2e8f0;
      --muted: #94a3b8;
      --accent: {html.escape(brand_kit.accent)};
      --cyan: #38bdf8;
    }}
    * {{ box-sizing: border-box; }}
    body {{
      margin: 0; padding: 24px; background: var(--bg); color: var(--text);
      font-family: -apple-system, BlinkMacSystemFont, "Segoe UI", Roboto, sans-serif;
      line-height: 1.45;
    }}
    header {{
      background: var(--panel); border: 1px solid var(--border); border-radius: 14px;
      padding: 20px 24px; margin-bottom: 24px;
    }}
    h1 {{ margin: 0 0 8px 0; font-size: 1.45rem; }}
    .meta-grid {{
      display: grid; grid-template-columns: repeat(auto-fit, minmax(230px, 1fr));
      gap: 12px; margin-top: 14px;
    }}
    .meta-card {{
      background: #0d1426; border: 1px solid var(--border); border-radius: 10px;
      padding: 10px 14px; font-size: 0.9rem;
    }}
    .meta-card .lbl {{ color: var(--muted); font-size: 0.78rem; text-transform: uppercase; letter-spacing: 0.04em; }}
    .meta-card .val {{ font-weight: 600; margin-top: 2px; word-break: break-word; }}
    .approve-box {{
      margin-top: 16px; padding: 12px 14px; background: #0f1b33;
      border: 1px solid var(--accent); border-radius: 10px; font-size: 0.88rem;
    }}
    code {{
      background: #090e1a; padding: 2px 6px; border-radius: 5px; color: #f8fafc;
      font-family: Consolas, Monaco, monospace; font-size: 0.84em;
    }}
    .warn-box {{
      margin-top: 12px; padding: 10px 14px; background: #2b1d0e;
      border: 1px solid #f59e0b; border-radius: 8px; font-size: 0.88rem;
    }}
    .info-box {{
      margin-top: 12px; padding: 10px 14px; background: #0e1b2e;
      border: 1px solid #38bdf8; border-radius: 8px; font-size: 0.88rem;
    }}
    .panels-grid {{
      display: grid; grid-template-columns: repeat(auto-fit, minmax(560px, 1fr)); gap: 18px;
    }}
    .storyboard-panel {{
      background: var(--panel); border: 1px solid var(--border); border-radius: 14px;
      padding: 16px; display: flex; flex-direction: column; gap: 12px;
    }}
    .panel-head {{
      display: flex; align-items: center; gap: 10px; flex-wrap: wrap;
      border-bottom: 1px solid var(--border); padding-bottom: 8px;
    }}
    .beat-num {{ font-weight: 700; color: var(--accent); }}
    .badge {{
      padding: 2px 8px; border-radius: 999px; font-size: 0.75rem; font-weight: 700;
      background: #1e293b; color: #f8fafc; border: 1px solid var(--border);
    }}
    .timing {{ color: var(--muted); font-size: 0.85rem; margin-left: auto; }}
    .panel-frames {{
      display: grid; grid-template-columns: 1fr 1fr; gap: 12px;
    }}
    figure {{ margin: 0; background: #090e1a; border: 1px solid var(--border); border-radius: 10px; padding: 8px; text-align: center; }}
    figure img {{ width: 100%; height: auto; border-radius: 6px; display: block; }}
    figcaption {{ margin-top: 6px; color: var(--muted); font-size: 0.78rem; }}
    .panel-meta p {{ margin: 4px 0; font-size: 0.9rem; }}
    .spoken {{ color: #fde68a; }}
    ul {{ margin: 6px 0 0 18px; padding: 0; font-size: 0.88rem; }}
  </style>
</head>
<body>
  <header>
    <h1>Visual Storyboard &mdash; <code>{html.escape(blueprint.project_slug)}</code></h1>
    <div class="subtitle">Generated <code>{html.escape(now_iso)}</code> &bull; Zero-external-request self-contained preview</div>
    <div class="meta-grid">
      <div class="meta-card">
        <div class="lbl">Format, Resolution &amp; Duration</div>
        <div class="val">{html.escape(blueprint.target_format)} &bull; {html.escape(res_summary)}@{blueprint.fps}fps &bull; {total_dur:.2f}s ({cut_count} cuts)</div>
      </div>
      <div class="meta-card">
        <div class="lbl">ASL &amp; Cards/Min vs Targets</div>
        <div class="val">ASL {actual_asl:.2f}s (target {tgt_asl:.2f}s) &bull; Cards/min {cards_per_min:.2f} (target &le;{tgt_cpm:.2f} / &ge;{tgt_cadence_sec:.1f}s)</div>
      </div>
      <div class="meta-card">
        <div class="lbl">Speaker Presence &amp; Captions</div>
        <div class="val">{speaker_pct:.1f}% (target &ge;{tgt_speaker_pct:.1f}%) &bull; cover_burned_captions={str(bool(getattr(blueprint, 'cover_burned_captions', False))).lower()}</div>
      </div>
      <div class="meta-card">
        <div class="lbl">Audio Bed</div>
        <div class="val">{html.escape(audio_bed)}</div>
      </div>
      <div class="meta-card">
        <div class="lbl">Audio Delivery Mode (--audio-mode)</div>
        <div class="val">{html.escape(rec_audio_str)} (change before approving via note e.g. <code>audio mode bake</code> / <code>in_app</code> / <code>both</code>)</div>
      </div>
      <div class="meta-card">
        <div class="lbl">Council Summary</div>
        <div class="val">{html.escape(council_summary)}</div>
      </div>
      <div class="meta-card">
        <div class="lbl">Judges (Relevance &amp; Card Fit)</div>
        <div class="val">{html.escape(judges_info['summary_text'])}</div>
      </div>
    </div>
    <div style="margin-top: 12px;">
      <strong>Reference Reels Used:</strong>
      <ul>{refs_html}</ul>
    </div>
    {council_details_html}
    {alt_hook_html}
    {degrad_html}
    {info_html}
    <div class="approve-box">
      <div><strong>Storyboard MD SHA-256:</strong> <code>{html.escape(md_sha256 or 'none')}</code> &bull; <strong>Blueprint SHA-256:</strong> <code>{html.escape(bp_sha256 or 'none')}</code></div>
      <div style="margin-top: 6px;"><strong>Approve Command (PowerShell / Shell):</strong></div>
      <div><code>{html.escape(approve_cmd)}</code></div>
      <div><code>{html.escape(approve_cmd_alt)}</code></div>
    </div>
  </header>
  <main class="panels-grid">
    {"".join(panels_html)}
  </main>
</body>
</html>
"""

    out_html = bp_dir / "storyboard.html"
    atomic_write_text(out_html, html_doc, encoding="utf-8")
    html_sha256 = hashlib.sha256(out_html.read_bytes()).hexdigest()
    return {
        "ok": True,
        "html_path": str(out_html),
        "html_sha256": html_sha256,
        "md_path": str(sb_md_path),
        "md_sha256": md_sha256,
        "blueprint_sha256": bp_sha256,
        "panel_count": cut_count,
        "metrics": {
            "duration_sec": total_dur,
            "cuts": cut_count,
            "actual_asl_sec": actual_asl,
            "target_asl_sec": tgt_asl,
            "cards_per_min": cards_per_min,
            "target_cards_per_min": tgt_cpm,
            "speaker_presence_pct": speaker_pct,
            "target_speaker_pct": tgt_speaker_pct,
        },
    }
