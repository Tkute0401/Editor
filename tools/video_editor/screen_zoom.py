"""Screen Studio-style optical zoom expressions and 100px coordinate grid overlays."""

from __future__ import annotations

from pathlib import Path

from PIL import Image, ImageDraw


def generate_coordinate_grid(
    image_path: Path,
    out_path: Path,
    *,
    step: int = 100,
) -> Path:
    """
    Overlay a 100px coordinate grid with pixel labels onto a frame/screenshot
    so editors or agents can pick exact `(cx, cy)` screen-zoom targets.
    """
    img = Image.open(image_path).convert("RGBA")
    overlay = Image.new("RGBA", img.size, (0, 0, 0, 0))
    draw = ImageDraw.Draw(overlay)
    w, h = img.size

    for x in range(0, w, max(20, int(step))):
        draw.line([(x, 0), (x, h)], fill=(0, 220, 255, 110), width=1)
        draw.rectangle([(x + 2, 2), (x + 42, 16)], fill=(0, 0, 0, 170))
        draw.text((x + 4, 3), str(x), fill=(0, 240, 255, 235))

    for y in range(0, h, max(20, int(step))):
        draw.line([(0, y), (w, y)], fill=(0, 220, 255, 110), width=1)
        draw.rectangle([(2, y + 2), (42, y + 16)], fill=(0, 0, 0, 170))
        draw.text((4, y + 3), str(y), fill=(255, 220, 0, 235))

    combined = Image.alpha_composite(img, overlay).convert("RGB")
    out_path.parent.mkdir(parents=True, exist_ok=True)
    combined.save(out_path, quality=92)
    return out_path


def build_screen_zoom_expr(
    cx: int,
    cy: int,
    *,
    zoom: float = 1.6,
    enter_sec: float = 0.35,
    width: int = 1920,
    height: int = 1080,
) -> str:
    """
    Build an FFmpeg cubic-eased fixed-point optical zoom filter (`scale` + `crop`)
    centered on `(cx, cy)` with endpoint clamping to prevent out-of-bounds panning.
    """
    z = max(1.05, min(3.5, float(zoom)))
    es = max(0.1, float(enter_sec))
    cx_clamped = max(0, min(int(width), int(cx)))
    cy_clamped = max(0, min(int(height), int(cy)))
    ease = f"(1-pow(1-min(1,t/{es:.3f}),3))"
    scale_w = f"trunc({width}*(1+{z - 1.0:.3f}*{ease})/2)*2"
    scale_h = f"trunc({height}*(1+{z - 1.0:.3f}*{ease})/2)*2"
    rx = cx_clamped / max(1.0, float(width))
    ry = cy_clamped / max(1.0, float(height))
    crop_x = f"max(0,min(iw-{width},trunc((iw-{width})*{rx:.4f})))"
    crop_y = f"max(0,min(ih-{height},trunc((ih-{height})*{ry:.4f})))"
    return f"scale=w='{scale_w}':h='{scale_h}':eval=frame,crop={width}:{height}:x='{crop_x}':y='{crop_y}'"
