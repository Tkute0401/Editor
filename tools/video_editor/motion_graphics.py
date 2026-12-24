"""Multi-layer spring-animated RGBA motion graphics (TradeHub / Rohit Saraf style) via Pillow + VP9 alpha."""

from __future__ import annotations

import math
import os
import subprocess
from pathlib import Path

from PIL import Image, ImageDraw, ImageFilter, ImageFont

from .config import ASSETS_DEFAULT_DIR, EditorConfig
from .schemas import EditBlueprint, MotionOverlay


def _load_font(candidates: list[str], size: int) -> ImageFont.FreeTypeFont | ImageFont.ImageFont:
    win_fonts = Path("C:/Windows/Fonts")
    fallback = ASSETS_DEFAULT_DIR / "fonts" / "default_bold.ttf"
    for name in candidates:
        p = Path(name) if Path(name).is_file() else (win_fonts / name)
        if p.is_file():
            try:
                return ImageFont.truetype(str(p), size=size)
            except OSError:
                continue  # Candidate font unreadable; try next path
    if fallback.is_file():
        try:
            return ImageFont.truetype(str(fallback), size=size)
        except OSError:
            pass  # Fallback font unreadable; use PIL default font
    return ImageFont.load_default()


def _hex_to_rgb(hex_color: str) -> tuple[int, int, int]:
    s = hex_color.lstrip("#")
    return (int(s[0:2], 16), int(s[2:4], 16), int(s[4:6], 16))


def _ease_out_back(t: float) -> float:
    t = max(0.0, min(1.0, t))
    c1 = 1.70158
    c3 = c1 + 1.0
    return 1.0 + c3 * pow(t - 1.0, 3) + c1 * pow(t - 1.0, 2)


def _ease_out_cubic(t: float) -> float:
    t = max(0.0, min(1.0, t))
    return 1.0 - pow(1.0 - t, 3)


def _wrap_lines(draw: ImageDraw.ImageDraw, text: str, font: ImageFont.ImageFont, max_w: int) -> list[str]:
    words = text.split()
    lines: list[str] = []
    cur = ""
    for w in words:
        cand = f"{cur} {w}".strip()
        bbox = draw.textbbox((0, 0), cand, font=font)
        if bbox[2] - bbox[0] <= max_w or not cur:
            cur = cand
        else:
            lines.append(cur)
            cur = w
    if cur:
        lines.append(cur)
    return lines or [""]


def _paste_scaled_fade(
    canvas: Image.Image,
    sprite: Image.Image,
    cx: int,
    cy: int,
    scale: float,
    alpha: float,
) -> None:
    """Alpha-composite `sprite` centered near (cx, cy) with smooth scaling and opacity."""
    if alpha <= 0.01 or scale <= 0.05:
        return
    mod = sprite
    if abs(scale - 1.0) > 0.008:
        nw = max(4, int(round(sprite.width * scale)))
        nh = max(4, int(round(sprite.height * scale)))
        mod = sprite.resize((nw, nh), Image.Resampling.BILINEAR)
    if alpha < 0.99:
        r_ch, g_ch, b_ch, a_ch = mod.split()
        a_ch = a_ch.point(lambda v: int(v * alpha))
        mod = Image.merge("RGBA", (r_ch, g_ch, b_ch, a_ch))
    px = cx - mod.width // 2
    py = cy - mod.height // 2
    # Safely clip if slightly outside canvas bounds
    canvas.alpha_composite(mod, dest=(max(0, min(canvas.width - 1, px)), max(0, min(canvas.height - 1, py))))


def _render_editorial_paper_bg(width: int, height: int, rgb: tuple[int, int, int]) -> Image.Image:
    """Build textured off-white / editorial studio backdrop with subtle graph lines & vignette (ref_001 aesthetic)."""
    bg = Image.new("RGBA", (width, height), (236, 238, 243, 252))
    draw = ImageDraw.Draw(bg)
    # Subtle architectural blueprint grid lines
    step = 72
    for gx in range(0, width, step):
        draw.line([(gx, 0), (gx, height)], fill=(214, 219, 228, 120), width=1)
    for gy in range(0, height, step):
        draw.line([(0, gy), (width, gy)], fill=(214, 219, 228, 120), width=1)

    # Soft radial color wash behind center focal subject
    r, g, b = rgb
    wash = Image.new("RGBA", (width, height), (0, 0, 0, 0))
    wd = ImageDraw.Draw(wash)
    wd.ellipse(
        [int(width * 0.12), int(height * 0.28), int(width * 0.88), int(height * 0.72)],
        fill=(r, g, b, 95),
    )
    wash = wash.filter(ImageFilter.GaussianBlur(radius=110))
    bg = Image.alpha_composite(bg, wash)

    # Edge framing border vignette
    vig = Image.new("RGBA", (width, height), (0, 0, 0, 0))
    vd = ImageDraw.Draw(vig)
    vd.rectangle([0, 0, width, height], outline=(24, 28, 38, 90), width=28)
    vig = vig.filter(ImageFilter.GaussianBlur(radius=36))
    return Image.alpha_composite(bg, vig)


def _render_text_sprite(
    text: str,
    font: ImageFont.ImageFont,
    fill_rgba: tuple[int, int, int, int],
    glow_rgba: tuple[int, int, int, int] | None = None,
    max_w: int = 920,
    align_center: bool = True,
) -> Image.Image:
    """Create tight padded RGBA sprite for crisp multi-line text + optional neon/drop glow."""
    probe = Image.new("RGBA", (max_w + 120, 400), (0, 0, 0, 0))
    pd = ImageDraw.Draw(probe)
    lines = _wrap_lines(pd, text, font, max_w)[:3]
    line_heights = []
    max_lw = 10
    for ln in lines:
        bb = pd.textbbox((0, 0), ln, font=font)
        max_lw = max(max_lw, bb[2] - bb[0])
        line_heights.append(max(24, bb[3] - bb[1] + 16))

    pad = 44
    sw = max_lw + pad * 2
    sh = sum(line_heights) + pad * 2
    base = Image.new("RGBA", (sw, sh), (0, 0, 0, 0))
    glow = Image.new("RGBA", (sw, sh), (0, 0, 0, 0))
    bd = ImageDraw.Draw(base)
    gd = ImageDraw.Draw(glow)

    yc = pad - 4
    for ln, lh in zip(lines, line_heights, strict=False):
        bb = bd.textbbox((0, 0), ln, font=font)
        lw = bb[2] - bb[0]
        lx = (sw - lw) // 2 if align_center else pad
        if glow_rgba:
            gd.text((lx, yc), ln, font=font, fill=glow_rgba)
        bd.text((lx + 2, yc + 3), ln, font=font, fill=(0, 0, 0, 175))
        bd.text((lx, yc), ln, font=font, fill=fill_rgba)
        yc += lh

    if glow_rgba:
        glow = glow.filter(ImageFilter.GaussianBlur(radius=18))
        return Image.alpha_composite(glow, base)
    return base


def _render_card_sprite(card: MotionOverlay, width: int, height: int) -> tuple[Image.Image, int, int]:
    """Static high-craft sprite for standard cards (callout, numbered_card, title_card, stat_card)."""
    rgb = _hex_to_rgb(card.accent_color)
    r, g, b = rgb

    if card.y_anchor == "chest_glow":
        anchor_y_ratio = 0.65
    elif card.y_anchor == "middle":
        anchor_y_ratio = 0.38
    elif card.y_anchor == "bottom":
        anchor_y_ratio = 0.72
    else:
        anchor_y_ratio = 0.11

    if card.template == "numbered_card":
        sw, sh = int(width * 0.90), 178
        base = Image.new("RGBA", (sw, sh), (0, 0, 0, 0))
        shadow = Image.new("RGBA", (sw, sh), (0, 0, 0, 0))
        ImageDraw.Draw(shadow).rounded_rectangle([12, 16, sw - 8, sh - 6], radius=24, fill=(0, 0, 0, 195))
        shadow = shadow.filter(ImageFilter.GaussianBlur(radius=15))
        base = Image.alpha_composite(base, shadow)

        d = ImageDraw.Draw(base)
        d.rounded_rectangle(
            [10, 10, sw - 14, sh - 14],
            radius=22,
            fill=(14, 17, 25, 234),
            outline=(r, g, b, 170),
            width=2,
        )
        num = card.badge_text.strip() or "1"
        f_num = _load_font(["impact.ttf", "segoeuib.ttf"], 86)
        f_hl = _load_font(["bahnschrift.ttf", "segoeuib.ttf"], 38)
        f_sub = _load_font(["segoeuii.ttf", "segoeuib.ttf"], 27)

        # Glow behind number badge
        nglow = Image.new("RGBA", (sw, sh), (0, 0, 0, 0))
        ImageDraw.Draw(nglow).text((36, 32), num, font=f_num, fill=(r, g, b, 210))
        nglow = nglow.filter(ImageFilter.GaussianBlur(radius=12))
        base = Image.alpha_composite(base, nglow)
        d = ImageDraw.Draw(base)
        d.text((36, 32), num, font=f_num, fill=(r, g, b, 255))

        text_x = 112
        lines = _wrap_lines(d, card.headline.upper(), f_hl, sw - text_x - 32)[:2]
        ty = 30 if not card.subtext else 24
        for line in lines:
            d.text((text_x, ty), line, font=f_hl, fill=(255, 255, 255, 255))
            ty += 44
        if card.subtext:
            d.text((text_x, ty + 6), card.subtext, font=f_sub, fill=(r, g, b, 240))
        return base, (width - sw) // 2, int(height * anchor_y_ratio)

    if card.badge_text == "CTA_PILL":
        u = max(0.35, float(width) / 1080.0)
        sw = int(width * 0.66)
        sh = max(54, int(round(104 * u)))
        base = Image.new("RGBA", (sw, sh), (0, 0, 0, 0))
        pad = max(6, int(round(10 * u)))
        x0, y0, x1, y1 = pad, pad, sw - pad - 2, sh - pad - 2
        pill_r = (y1 - y0) // 2

        shadow = Image.new("RGBA", (sw, sh), (0, 0, 0, 0))
        ImageDraw.Draw(shadow).rounded_rectangle([x0 + 2, y0 + 5, x1 + 2, y1 + 6], radius=pill_r, fill=(0, 0, 0, 195))
        shadow = shadow.filter(ImageFilter.GaussianBlur(radius=max(4, int(round(12 * u)))))
        base = Image.alpha_composite(base, shadow)

        d = ImageDraw.Draw(base)
        d.rounded_rectangle([x0, y0, x1, y1], radius=pill_r, fill=(15, 23, 42, 242), outline=(r, g, b, 245), width=max(2, int(round(3 * u))))

        # Left orange circle phone badge
        badge_d = (y1 - y0) - int(round(18 * u))
        bx0 = x0 + int(round(10 * u))
        by0 = y0 + int(round(9 * u))
        d.ellipse([bx0, by0, bx0 + badge_d, by0 + badge_d], fill=(r, g, b, 255))
        cx_b, cy_b = bx0 + badge_d // 2, by0 + badge_d // 2
        # Crisp upright phone handset icon inside orange circle
        icon_sz = max(24, int(round(badge_d * 0.72)))
        icon_im = Image.new("RGBA", (icon_sz, icon_sz), (0, 0, 0, 0))
        idraw = ImageDraw.Draw(icon_im)
        ic = icon_sz // 2
        # Handset spine + earpiece + mouthpiece (drawn upright, then rotated -42 deg)
        sw_h = max(3, int(round(6 * u)))
        idraw.arc(
            [ic - int(round(12 * u)), ic - int(round(16 * u)), ic + int(round(12 * u)), ic + int(round(16 * u))],
            start=120,
            end=240,
            fill=(255, 255, 255, 255),
            width=sw_h,
        )
        # Earpiece (top-left of arc) and mouthpiece (bottom-left of arc) pads
        idraw.rounded_rectangle(
            [ic - int(round(8 * u)), ic - int(round(17 * u)), ic + int(round(1 * u)), ic - int(round(8 * u))],
            radius=max(2, int(round(3 * u))),
            fill=(255, 255, 255, 255),
        )
        idraw.rounded_rectangle(
            [ic - int(round(8 * u)), ic + int(round(8 * u)), ic + int(round(1 * u)), ic + int(round(17 * u))],
            radius=max(2, int(round(3 * u))),
            fill=(255, 255, 255, 255),
        )
        icon_rot = icon_im.rotate(-35, resample=Image.BICUBIC)
        base.alpha_composite(icon_rot, dest=(cx_b - icon_rot.width // 2 + int(round(2 * u)), cy_b - icon_rot.height // 2))

        hl_sz = max(16, int(round(40 * u)))
        text_x = bx0 + badge_d + int(round(18 * u))
        max_tw = x1 - text_x - int(round(26 * u))
        f_hl = _load_font([".video_editor_storage/fonts/Montserrat-ExtraBold.ttf", "segoeuib.ttf"], hl_sz)
        while hl_sz > 14 and (d.textbbox((0, 0), card.headline, font=f_hl)[2] - d.textbbox((0, 0), card.headline, font=f_hl)[0]) > max_tw:
            hl_sz -= 2
            f_hl = _load_font([".video_editor_storage/fonts/Montserrat-ExtraBold.ttf", "segoeuib.ttf"], hl_sz)
        d.text(((text_x + x1 - int(round(16 * u))) // 2, (y0 + y1) // 2), card.headline, font=f_hl, fill=(255, 255, 255, 255), anchor="mm")
        return base, (width - sw) // 2, int(height * anchor_y_ratio)

    # Prominent Editorial Card (warm ivory paper + bold accent kicker pill + live chart + deep 3D shadow)
    u = max(0.35, float(width) / 1080.0)
    sw = int(width * 0.92)
    sh = max(84, int(round((236 if card.subtext else 176) * u)))
    base = Image.new("RGBA", (sw, sh), (0, 0, 0, 0))
    pad = max(8, int(round(14 * u)))
    rad = max(12, int(round(28 * u)))
    x0, y0, x1, y1 = pad, pad, sw - pad - 2, sh - pad - 2

    # 1. Deep 3D drop shadow + subtle warm rim
    shadow = Image.new("RGBA", (sw, sh), (0, 0, 0, 0))
    ImageDraw.Draw(shadow).rounded_rectangle(
        [x0 + 2, y0 + 8, x1 + 2, y1 + 10],
        radius=rad,
        fill=(0, 0, 0, 195),
    )
    shadow = shadow.filter(ImageFilter.GaussianBlur(radius=max(6, int(round(18 * u)))))
    base = Image.alpha_composite(base, shadow)

    # 2. Warm ivory/parchment card body with crisp accent border
    card_body = Image.new("RGBA", (sw, sh), (0, 0, 0, 0))
    grad = Image.new("RGBA", (sw, sh), (0, 0, 0, 0))
    g_draw = ImageDraw.Draw(grad)
    span_y = max(1, y1 - y0)
    for yy in range(y0, y1 + 1):
        t_y = (yy - y0) / span_y
        cr = int(255 - 8 * t_y)
        cg = int(253 - 10 * t_y)
        cb = int(246 - 14 * t_y)
        g_draw.line([(x0, yy), (x1, yy)], fill=(cr, cg, cb, 248))
    mask = Image.new("L", (sw, sh), 0)
    ImageDraw.Draw(mask).rounded_rectangle([x0, y0, x1, y1], radius=rad, fill=255)
    card_body.paste(grad, (0, 0), mask)
    cb_draw = ImageDraw.Draw(card_body)
    cb_draw.rounded_rectangle([x0, y0, x1, y1], radius=rad, outline=(r, g, b, 235), width=max(2, int(round(3.5 * u))))
    # Left bold accent stripe inside card
    cb_draw.rounded_rectangle([x0, y0, x0 + int(round(14 * u)), y1], radius=max(4, int(round(8 * u))), fill=(r, g, b, 255))
    base = Image.alpha_composite(base, card_body)

    d = ImageDraw.Draw(base)
    # 3. Kicker pill badge at top-left
    kicker_txt = "CTA • FREE ACCESS" if "WEBINAR" in card.headline.upper() or "JOIN" in card.headline.upper() else "KEY INSIGHT"
    f_kick = _load_font([".video_editor_storage/fonts/PlusJakartaSans-ExtraBold.ttf", "segoeuib.ttf"], max(10, int(round(20 * u))))
    kb = d.textbbox((0, 0), kicker_txt, font=f_kick)
    kw = (kb[2] - kb[0]) + int(round(28 * u))
    kh = max(20, int(round(34 * u)))
    kx0 = x0 + int(round(34 * u))
    ky0 = y0 + int(round(22 * u))
    d.rounded_rectangle([kx0, ky0, kx0 + kw, ky0 + kh], radius=kh // 2, fill=(r, g, b, 255))
    d.text((kx0 + kw // 2, ky0 + kh // 2), kicker_txt, font=f_kick, fill=(255, 255, 255, 255), anchor="mm")

    # 4. Typography: Large 54px Montserrat ExtraBold headline + dark slate subtext
    hl_sz = max(18, int(round(52 * u)))
    sub_sz = max(12, int(round(28 * u)))
    text_x = kx0
    # Reserve right-side 160px for live animated sparkline/bars
    right_viz_w = int(round(165 * u))
    max_text_w = x1 - text_x - right_viz_w - int(round(24 * u))
    hl_fonts = [
        ".video_editor_storage/fonts/Montserrat-ExtraBold.ttf",
        ".video_editor_storage/fonts/PlusJakartaSans-ExtraBold.ttf",
        "segoeuib.ttf",
    ]
    sub_fonts = [
        ".video_editor_storage/fonts/PlusJakartaSans-Bold.ttf",
        ".video_editor_storage/fonts/Montserrat-Bold.ttf",
        "segoeuib.ttf",
    ]
    f_hl = _load_font(hl_fonts, hl_sz)
    while hl_sz > 16 and (d.textbbox((0, 0), card.headline, font=f_hl)[2] - d.textbbox((0, 0), card.headline, font=f_hl)[0]) > max_text_w:
        hl_sz -= 2
        f_hl = _load_font(hl_fonts, hl_sz)
    f_sub = _load_font(sub_fonts, sub_sz)
    while sub_sz > 12 and card.subtext and (d.textbbox((0, 0), card.subtext, font=f_sub)[2] - d.textbbox((0, 0), card.subtext, font=f_sub)[0]) > max_text_w:
        sub_sz -= 2
        f_sub = _load_font(sub_fonts, sub_sz)

    hy = ky0 + kh + int(round(14 * u))
    d.text((text_x, hy), card.headline, font=f_hl, fill=(15, 23, 42, 255))
    if card.subtext:
        hb = d.textbbox((0, 0), card.headline, font=f_hl)
        sy = hy + (hb[3] - hb[1]) + int(round(14 * u))
        d.text((text_x, sy), card.subtext, font=f_sub, fill=(71, 85, 105, 255))

    # Position slightly higher (y=0.075) so taller 236px card clears the speaker's head cleanly
    top_y = int(round(height * 0.115)) if card.y_anchor == "top" else int(height * anchor_y_ratio)
    return base, (width - sw) // 2, top_y


def render_card_preview_still(
    card: MotionOverlay,
    width: int,
    height: int,
    *,
    out_png: Path | None = None,
) -> Image.Image:
    """Render a deterministic full-resolution RGBA still matching `render_pillow_motion_cards` for storyboard mockups."""
    w = max(16, int(width))
    h = max(16, int(height))
    rgb = _hex_to_rgb(card.accent_color)
    r, g, b = rgb

    if card.template == "kinetic_slate":
        frame = _render_editorial_paper_bg(w, h, rgb)
        f_sub = _load_font(["bahnschrift.ttf", "segoeuib.ttf"], max(16, int(w * 0.048)))
        f_main = _load_font(["georgiai.ttf", "impact.ttf", "segoeuib.ttf"], max(28, int(w * 0.125)))
        if card.subtext:
            sub_sprite = _render_text_sprite(card.subtext.lower(), f_sub, fill_rgba=(55, 62, 75, 235), max_w=int(w * 0.84))
            _paste_scaled_fade(frame, sub_sprite, w // 2, int(h * 0.40), scale=1.0, alpha=1.0)
        hl_sprite = _render_text_sprite(
            card.headline.upper(),
            f_main,
            fill_rgba=(max(165, r), int(g * 0.35), int(b * 0.35), 255) if r > 180 else (18, 22, 32, 255),
            glow_rgba=(r, g, b, 195),
            max_w=int(w * 0.88),
        )
        _paste_scaled_fade(frame, hl_sprite, w // 2, int(h * 0.50), scale=1.0, alpha=1.0)
    elif card.template == "glow_statement":
        frame = Image.new("RGBA", (w, h), (0, 0, 0, 0))
        f_sub = _load_font(["bahnschrift.ttf", "segoeuib.ttf"], max(14, int(round(38 * (w / 1080.0)))))
        f_hl = _load_font(["impact.ttf", "segoeuib.ttf", "arialbd.ttf"], max(22, int(round(66 * (w / 1080.0)))))
        cy_base = int(h * (0.14 if card.y_anchor == "top" else (0.40 if card.y_anchor == "middle" else 0.74)))
        if card.subtext:
            sub_sprite = _render_text_sprite(
                card.subtext.upper(),
                f_sub,
                fill_rgba=(250, 252, 255, 255),
                glow_rgba=(r, g, b, 200),
                max_w=int(w * 0.90),
            )
            _paste_scaled_fade(frame, sub_sprite, w // 2, cy_base - 38, scale=1.0, alpha=1.0)
        hl_sprite = _render_text_sprite(
            card.headline.upper(),
            f_hl,
            fill_rgba=(r, g, b, 255),
            glow_rgba=(r, g, b, 240),
            max_w=int(w * 0.92),
        )
        _paste_scaled_fade(frame, hl_sprite, w // 2, cy_base + 24, scale=1.0, alpha=1.0)
    else:
        sprite, ax, ay = _render_card_sprite(card, w, h)
        frame = Image.new("RGBA", (w, h), (0, 0, 0, 0))
        px = max(0, min(w - sprite.width, ax)) if w >= sprite.width else 0
        py = max(0, min(h - sprite.height, ay)) if h >= sprite.height else 0
        if sprite.width > w or sprite.height > h:
            sprite.thumbnail((w, h), Image.Resampling.LANCZOS)
        frame.alpha_composite(sprite, dest=(px, py))

    if out_png is not None:
        out_png.parent.mkdir(parents=True, exist_ok=True)
        frame.save(out_png, format="PNG")
    return frame


def render_pillow_motion_cards(
    blueprint: EditBlueprint,
    project_dir: Path,
    cfg: EditorConfig,
    *,
    cards_subdir: str = "cards",
    card_indices: list[int] | None = None,
) -> dict[int, Path]:
    """Render true multi-element spring & staggered VP9 alpha WebM overlays for every MotionOverlay card."""
    import json

    ff = cfg.ffmpeg_bin
    if not blueprint.motion_cards or not ff:
        return {}

    cards_dir = project_dir / "temp" / cards_subdir
    cards_dir.mkdir(parents=True, exist_ok=True)
    out_map: dict[int, Path] = {}
    w, h, fps = blueprint.width, blueprint.height, blueprint.fps

    for seq_i, card in enumerate(blueprint.motion_cards):
        idx = card_indices[seq_i] if (card_indices is not None and seq_i < len(card_indices)) else seq_i
        out_webm = cards_dir / f"card_{idx:03d}.webm"
        tmp_webm = out_webm.with_name(f"{out_webm.stem}.tmp.webm")
        props_file = cards_dir / f"props_{idx:03d}.json"
        props_payload = json.dumps(
            {
                "renderer": "pillow",
                "template": card.template,
                "headline": card.headline,
                "subtext": card.subtext,
                "accentColor": card.accent_color,
                "width": w,
                "height": h,
                "durationInFrames": max(14, int(round(card.duration * fps))),
                "fps": fps,
                "yAnchor": card.y_anchor,
                "badgeText": card.badge_text,
            }
        )
        if out_webm.exists() and props_file.exists() and props_file.read_text(encoding="utf-8") == props_payload:
            out_map[idx] = out_webm
            continue
        props_file.write_text(props_payload, encoding="utf-8")
        n_frames = max(14, int(round(card.duration * fps)))
        rgb = _hex_to_rgb(card.accent_color)
        r, g, b = rgb

        # Open VP9 pipe encoder
        cmd = [
            str(ff),
            "-y",
            "-f",
            "rawvideo",
            "-vcodec",
            "rawvideo",
            "-pix_fmt",
            "rgba",
            "-s",
            f"{w}x{h}",
            "-r",
            str(fps),
            "-i",
            "pipe:0",
            "-an",
            "-c:v",
            "libvpx-vp9",
            "-pix_fmt",
            "yuva420p",
            "-crf",
            "25",
            "-b:v",
            "0",
            "-deadline",
            "realtime",
            "-cpu-used",
            "6",
            str(tmp_webm),
        ]
        creationflags = getattr(subprocess, "CREATE_NO_WINDOW", 0) if os.name == "nt" else 0
        proc = subprocess.Popen(
            cmd,
            stdin=subprocess.PIPE,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.PIPE,
            creationflags=creationflags,
        )
        assert proc.stdin is not None

        try:
            if card.template == "kinetic_slate":
                # Staggered Ref_001 Editorial Light Grid Slate + Giant Accent Italic Typography + Scale Drift!
                bg = _render_editorial_paper_bg(w, h, rgb)
                f_sub = _load_font(["bahnschrift.ttf", "segoeuib.ttf"], int(w * 0.048))
                f_main = _load_font(["georgiai.ttf", "impact.ttf", "segoeuib.ttf"], int(w * 0.125))
                sub_sprite = _render_text_sprite(
                    card.subtext.lower(),
                    f_sub,
                    fill_rgba=(55, 62, 75, 235),
                    max_w=int(w * 0.84),
                ) if card.subtext else None
                # Red/dark-accent headline sprite with bright halo glow
                hl_sprite = _render_text_sprite(
                    card.headline.upper(),
                    f_main,
                    fill_rgba=(max(165, r), int(g * 0.35), int(b * 0.35), 255) if r > 180 else (18, 22, 32, 255),
                    glow_rgba=(r, g, b, 195),
                    max_w=int(w * 0.88),
                )

                for f in range(n_frames):
                    p_bg = _ease_out_cubic(min(1.0, (f + 1) / 5.0))
                    p_sub = _ease_out_back(min(1.0, max(0.0, f - 1) / 7.0))
                    p_hl = _ease_out_back(min(1.0, max(0.0, f - 4) / 8.0))
                    exit_rem = (n_frames - 1 - f) / 4.0 if f >= n_frames - 5 else 1.0
                    alpha_all = _ease_out_cubic(exit_rem)
                    drift_scale = 1.0 + 0.045 * (f / max(1, n_frames - 1))

                    frame = Image.new("RGBA", (w, h), (0, 0, 0, 0))
                    bg_alpha = min(1.0, p_bg * alpha_all)
                    if bg_alpha > 0.99:
                        frame = bg.copy()
                    else:
                        r_c, g_c, b_c, a_c = bg.split()
                        frame = Image.merge("RGBA", (r_c, g_c, b_c, a_c.point(lambda v, m=bg_alpha: int(v * m))))

                    if sub_sprite and f >= 1:
                        _paste_scaled_fade(
                            frame,
                            sub_sprite,
                            w // 2,
                            int(h * 0.40 - (1.0 - p_sub) * 28),
                            scale=0.92 + 0.08 * p_sub,
                            alpha=min(1.0, p_sub * alpha_all),
                        )
                    if f >= 4:
                        _paste_scaled_fade(
                            frame,
                            hl_sprite,
                            w // 2,
                            int(h * 0.50 + (1.0 - p_hl) * 34),
                            scale=(1.18 - 0.18 * p_hl) * drift_scale,
                            alpha=min(1.0, p_hl * alpha_all),
                        )
                    proc.stdin.write(frame.tobytes())

            elif card.template == "glow_statement":
                # Staggered Neon Statement (ref_001 Frames 7-8 aesthetic): eyebrow snaps first, big glow headline slams in!
                f_sub = _load_font(["bahnschrift.ttf", "segoeuib.ttf"], 38)
                f_hl = _load_font(["impact.ttf", "segoeuib.ttf", "arialbd.ttf"], 66)
                sub_sprite = _render_text_sprite(
                    card.subtext.upper(),
                    f_sub,
                    fill_rgba=(250, 252, 255, 255),
                    glow_rgba=(r, g, b, 200),
                    max_w=int(w * 0.90),
                ) if card.subtext else None
                hl_sprite = _render_text_sprite(
                    card.headline.upper(),
                    f_hl,
                    fill_rgba=(r, g, b, 255),
                    glow_rgba=(r, g, b, 240),
                    max_w=int(w * 0.92),
                )
                cy_base = int(h * (0.14 if card.y_anchor == "top" else (0.40 if card.y_anchor == "middle" else 0.74)))

                for f in range(n_frames):
                    p_sub = _ease_out_back(min(1.0, (f + 1) / 6.0))
                    p_hl = _ease_out_back(min(1.0, max(0.0, f - 3) / 7.0))
                    exit_rem = (n_frames - 1 - f) / 5.0 if f >= n_frames - 6 else 1.0
                    alpha_all = _ease_out_cubic(exit_rem)

                    frame = Image.new("RGBA", (w, h), (0, 0, 0, 0))
                    if sub_sprite:
                        _paste_scaled_fade(
                            frame,
                            sub_sprite,
                            w // 2,
                            cy_base - 38 + int((1.0 - p_sub) * -20),
                            scale=0.90 + 0.10 * p_sub,
                            alpha=min(1.0, p_sub * alpha_all),
                        )
                    if f >= 3:
                        _paste_scaled_fade(
                            frame,
                            hl_sprite,
                            w // 2,
                            cy_base + 24 + int((1.0 - p_hl) * 24),
                            scale=1.22 - 0.22 * p_hl,
                            alpha=min(1.0, p_hl * alpha_all),
                        )
                    proc.stdin.write(frame.tobytes())

            if card.badge_text == "CTA_PILL":
                base_sprite, ax, ay = _render_card_sprite(card, w, h)
                u = max(0.35, float(w) / 1080.0)
                sw, sh = base_sprite.width, base_sprite.height
                enter_frames = min(10, max(5, n_frames // 5))
                exit_frames = min(6, max(3, n_frames // 7))
                for f in range(n_frames):
                    t_sec = f / float(fps)
                    if f < enter_frames:
                        p = (f + 1) / enter_frames
                        eased = _ease_out_back(p)
                        alpha_mul = _ease_out_cubic(p)
                        scale_cur = 0.85 + 0.15 * eased
                        dy = int((1.0 - eased) * 28)
                    elif f >= n_frames - exit_frames:
                        rem = (n_frames - 1 - f) / max(1, exit_frames - 1)
                        alpha_mul = _ease_out_cubic(rem)
                        scale_cur = 0.94 + 0.06 * alpha_mul
                        dy = int((1.0 - alpha_mul) * 18)
                    else:
                        alpha_mul = 1.0
                        scale_cur = 1.0 + 0.012 * math.sin(t_sec * 3.0)
                        dy = int(round(math.sin(t_sec * 3.2) * 3.5 * u))
                    canvas = Image.new("RGBA", (w, h), (0, 0, 0, 0))
                    _paste_scaled_fade(canvas, base_sprite, ax + sw // 2, ay + sh // 2 + dy, scale=scale_cur, alpha=alpha_mul)
                    proc.stdin.write(canvas.tobytes())
            else:
                # Continuously animated prominent ivory editorial card (live 5-bar chart, sweeping sheen, progress bar, spring enter)
                base_sprite, ax, ay = _render_card_sprite(card, w, h)
                u = max(0.35, float(w) / 1080.0)
                rgb = _hex_to_rgb(card.accent_color)
                r_a, g_a, b_a = rgb
                sw, sh = base_sprite.width, base_sprite.height
                pad = max(8, int(round(14 * u)))
                rad = max(12, int(round(28 * u)))
                x0, y0, x1, y1 = pad, pad, sw - pad - 2, sh - pad - 2

                # Right-side animated 5-bar live chart box
                viz_w = int(round(138 * u))
                viz_h = int(round(126 * u))
                vx0 = x1 - viz_w - int(round(24 * u))
                vy0 = (y0 + y1 - viz_h) // 2
                vx1, vy1 = vx0 + viz_w, vy0 + viz_h
                bw = max(5, int(round(14 * u)))
                gap_b = max(4, int(round(8 * u)))
                bx_start = vx0 + (viz_w - (5 * bw + 4 * gap_b)) // 2
                bar_bot = vy1 - int(round(16 * u))

                card_mask = Image.new("L", (sw, sh), 0)
                ImageDraw.Draw(card_mask).rounded_rectangle([x0, y0, x1, y1], radius=rad, fill=255)

                enter_frames = min(12, max(6, n_frames // 5))
                exit_frames = min(7, max(4, n_frames // 7))

                for f in range(n_frames):
                    t_sec = f / float(fps)
                    p_life = f / float(max(1, n_frames - 1))
                    frame_sprite = base_sprite.copy()

                    # 1. Sweeping warm highlight sheen across ivory card
                    sheen_phase = (t_sec * 0.85) % 1.35 - 0.18
                    if 0.0 <= sheen_phase <= 1.0:
                        sheen_layer = Image.new("RGBA", (sw, sh), (0, 0, 0, 0))
                        sd = ImageDraw.Draw(sheen_layer)
                        sx_c = int(x0 + sheen_phase * (x1 - x0))
                        band_w = max(28, int(round(80 * u)))
                        sd.polygon(
                            [
                                (sx_c - band_w, y1),
                                (sx_c, y1),
                                (sx_c + int(round(110 * u)), y0),
                                (sx_c + int(round(110 * u)) - band_w, y0),
                            ],
                            fill=(r_a, g_a, b_a, 24),
                        )
                        sheen_masked = Image.new("RGBA", (sw, sh), (0, 0, 0, 0))
                        sheen_masked.paste(sheen_layer, (0, 0), card_mask)
                        frame_sprite = Image.alpha_composite(frame_sprite, sheen_masked)

                    fd = ImageDraw.Draw(frame_sprite)

                    # 2. Right-side dark mini-chart tile with 5 live animated bars
                    fd.rounded_rectangle(
                        [vx0, vy0, vx1, vy1],
                        radius=max(8, int(round(18 * u))),
                        fill=(15, 23, 42, 245),
                        outline=(r_a, g_a, b_a, 180),
                        width=max(1, int(round(2 * u))),
                    )
                    for bi, base_frac in enumerate((0.35, 0.55, 0.45, 0.78, 0.90)):
                        wave = 0.16 * math.sin(t_sec * 6.5 + bi * 1.1)
                        bh_frac = max(0.20, min(0.94, base_frac + wave))
                        bh = int(round((viz_h - int(round(34 * u))) * bh_frac))
                        bx = bx_start + bi * (bw + gap_b)
                        bar_col = (r_a, g_a, b_a, 255) if bi in (3, 4) else (56, 189, 248, 235)
                        fd.rounded_rectangle(
                            [bx, bar_bot - bh, bx + bw, bar_bot],
                            radius=max(2, int(round(4 * u))),
                            fill=bar_col,
                        )

                    # 3. Bottom progress bar filling smoothly across card duration
                    prog_w = max(10, int(round((x1 - x0 - 2 * rad) * p_life)))
                    py_bar = y1 - max(4, int(round(6 * u)))
                    fd.rounded_rectangle(
                        [x0 + rad, py_bar, x0 + rad + prog_w, py_bar + max(3, int(round(4 * u)))],
                        radius=2,
                        fill=(r_a, g_a, b_a, 235),
                    )

                    # 4. Spring scale + floating breath + alpha
                    if f < enter_frames:
                        p = (f + 1) / enter_frames
                        eased = _ease_out_back(p)
                        alpha_mul = _ease_out_cubic(p)
                        scale_cur = 0.84 + 0.16 * eased
                        dx = int((1.0 - eased) * 140) if card.template == "callout" else 0
                        dy = 0 if card.template == "callout" else int((1.0 - eased) * -58)
                    elif f >= n_frames - exit_frames:
                        rem = (n_frames - 1 - f) / max(1, exit_frames - 1)
                        alpha_mul = _ease_out_cubic(rem)
                        scale_cur = 0.92 + 0.08 * alpha_mul
                        dx, dy = 0, int((1.0 - alpha_mul) * -32)
                    else:
                        alpha_mul = 1.0
                        scale_cur = 1.0 + 0.010 * math.sin(t_sec * 2.8)
                        dx = 0
                        dy = int(round(math.sin(t_sec * 3.2) * 5.0 * u))

                    canvas = Image.new("RGBA", (w, h), (0, 0, 0, 0))
                    _paste_scaled_fade(
                        canvas,
                        frame_sprite,
                        ax + sw // 2 + dx,
                        ay + sh // 2 + dy,
                        scale=scale_cur,
                        alpha=alpha_mul,
                    )
                    proc.stdin.write(canvas.tobytes())

            proc.stdin.close()
        except BrokenPipeError:
            pass  # FFmpeg closed stdin early; stderr read below captures error
        stderr_data = proc.stderr.read().decode("utf-8", errors="ignore") if proc.stderr else ""
        rc = proc.wait(timeout=120)
        if rc == 0 and tmp_webm.exists():
            os.replace(tmp_webm, out_webm)
            out_map[idx] = out_webm
        else:
            tmp_webm.unlink(missing_ok=True)
            raise RuntimeError(f"Failed rendering motion card {idx} ({card.template}): {stderr_data[-250:]}")

    return out_map
