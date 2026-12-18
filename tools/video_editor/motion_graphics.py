"""Multi-layer spring-animated RGBA motion graphics (TradeHub / Rohit Saraf style) via Pillow + VP9 alpha."""

from __future__ import annotations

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
        p = win_fonts / name
        if p.is_file():
            try:
                return ImageFont.truetype(str(p), size=size)
            except OSError:
                continue  # Safe fallback: non-fatal optional probe/cache/cleanup error
    if fallback.is_file():
        try:
            return ImageFont.truetype(str(fallback), size=size)
        except OSError:
            pass  # Safe fallback: non-fatal optional probe/cache/cleanup error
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

    if card.y_anchor == "middle":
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

    # Frosted dark glass / crimson callout card
    sw, sh = int(width * 0.90), 160 if card.subtext else 118
    base = Image.new("RGBA", (sw, sh), (0, 0, 0, 0))
    shadow = Image.new("RGBA", (sw, sh), (0, 0, 0, 0))
    ImageDraw.Draw(shadow).rounded_rectangle(
        [12, 16, sw - 8, sh - 4],
        radius=24,
        fill=(r, g, b, 95) if card.template == "callout" else (0, 0, 0, 185),
    )
    shadow = shadow.filter(ImageFilter.GaussianBlur(radius=16))
    base = Image.alpha_composite(base, shadow)

    d = ImageDraw.Draw(base)
    fill_col = (int(r * 0.24), int(g * 0.14), int(b * 0.14), 236) if card.template == "callout" else (12, 15, 22, 232)
    d.rounded_rectangle([8, 8, sw - 12, sh - 12], radius=22, fill=fill_col, outline=(r, g, b, 210), width=3 if card.template == "callout" else 2)
    d.rounded_rectangle([8, 8, 24, sh - 12], radius=10, fill=(r, g, b, 255))

    f_hl = _load_font(["georgiai.ttf", "segoeuib.ttf"] if card.template == "callout" else ["bahnschrift.ttf", "segoeuib.ttf"], 40)
    f_sub = _load_font(["segoeuib.ttf", "bahnschrift.ttf"], 28)
    hb = d.textbbox((0, 0), card.headline, font=f_hl)
    hw = hb[2] - hb[0]
    hx = max(42, (sw - hw) // 2)
    hy = 28 if card.subtext else (sh - (hb[3] - hb[1])) // 2 - 4
    d.text((hx, hy), card.headline, font=f_hl, fill=(255, 255, 255, 255))
    if card.subtext:
        sb = d.textbbox((0, 0), card.subtext, font=f_sub)
        sx = max(42, (sw - (sb[2] - sb[0])) // 2)
        d.text((sx, hy + 52), card.subtext, font=f_sub, fill=(r, g, b, 248))

    return base, (width - sw) // 2, int(height * anchor_y_ratio)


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

            else:
                # Spring-eased rounded frosted glass cards (callout, numbered_card, title_card, stat_card)
                sprite, ax, ay = _render_card_sprite(card, w, h)
                enter_frames = min(10, max(5, n_frames // 5))
                exit_frames = min(6, max(3, n_frames // 7))
                static_frame_bytes: bytes | None = None

                for f in range(n_frames):
                    is_entering = f < enter_frames
                    is_exiting = f >= n_frames - exit_frames
                    if not is_entering and not is_exiting:
                        if static_frame_bytes is None:
                            canvas = Image.new("RGBA", (w, h), (0, 0, 0, 0))
                            canvas.alpha_composite(sprite, dest=(ax, ay))
                            static_frame_bytes = canvas.tobytes()
                        proc.stdin.write(static_frame_bytes)
                        continue

                    if is_entering:
                        p = (f + 1) / enter_frames
                        eased = _ease_out_back(p)
                        alpha_mul = _ease_out_cubic(p)
                        dx = int((1.0 - eased) * 160) if card.template == "callout" else 0
                        dy = 0 if card.template == "callout" else int((1.0 - eased) * -48)
                    else:
                        rem = (n_frames - 1 - f) / max(1, exit_frames - 1)
                        alpha_mul = _ease_out_cubic(rem)
                        dx, dy = 0, int((1.0 - alpha_mul) * -24)

                    canvas = Image.new("RGBA", (w, h), (0, 0, 0, 0))
                    if alpha_mul < 0.99:
                        r_c, g_c, b_c, a_c = sprite.split()
                        mod = Image.merge("RGBA", (r_c, g_c, b_c, a_c.point(lambda v, m=alpha_mul: int(v * m))))
                    else:
                        mod = sprite
                    px = max(0, min(w - mod.width, ax + dx))
                    py = max(0, min(h - mod.height, ay + dy))
                    canvas.alpha_composite(mod, dest=(px, py))
                    proc.stdin.write(canvas.tobytes())

            proc.stdin.close()
        except BrokenPipeError:
            pass  # Safe fallback: non-fatal optional probe/cache/cleanup error
        stderr_data = proc.stderr.read().decode("utf-8", errors="ignore") if proc.stderr else ""
        rc = proc.wait(timeout=120)
        if rc == 0 and tmp_webm.exists():
            os.replace(tmp_webm, out_webm)
            out_map[idx] = out_webm
        else:
            tmp_webm.unlink(missing_ok=True)
            raise RuntimeError(f"Failed rendering motion card {idx} ({card.template}): {stderr_data[-250:]}")

    return out_map
