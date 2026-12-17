"""Website-to-Brand-Kit extractor (clean-room Agent 1 pattern): extracts palette, fonts, and messaging from a URL."""

from __future__ import annotations

import json
import re
from collections import Counter
from pathlib import Path
from typing import Any

import requests

from .config import atomic_write_text
from .planner import load_design_system
from .style_bible import build_brand_design_doc

_HEX_RE = re.compile(r"#([0-9a-fA-F]{6})\b")
_FONT_RE = re.compile(r"font-family\s*:\s*([^;}{]+)", re.I)


def extract_brand_from_html(html: str, url: str = "") -> dict[str, Any]:
    """Parse title, description, theme colors, and font families from raw HTML."""
    title_m = re.search(r"<title[^>]*>(.*?)</title>", html, re.I | re.S)
    title = re.sub(r"\s+", " ", title_m.group(1)).strip() if title_m else ""

    desc_m = re.search(
        r'<meta[^>]+name=["\']description["\'][^>]+content=["\']([^"\']*)["\']',
        html,
        re.I,
    )
    description = desc_m.group(1).strip() if desc_m else ""

    theme_m = re.search(
        r'<meta[^>]+name=["\']theme-color["\'][^>]+content=["\'](#[0-9a-fA-F]{6})["\']',
        html,
        re.I,
    )
    theme_color = theme_m.group(1).upper() if theme_m else ""

    hex_counts = Counter(f"#{h.upper()}" for h in _HEX_RE.findall(html))
    # Filter out pure black/white when picking brand accents
    non_bw = [c for c, _ in hex_counts.most_common(12) if c not in {"#000000", "#FFFFFF", "#FFF", "#000"}]
    accent_primary = theme_color or (non_bw[0] if non_bw else "#F59E0B")
    accent_secondary = non_bw[1] if len(non_bw) > 1 else "#2563EB"

    fonts = []
    for fm in _FONT_RE.findall(html):
        first = fm.split(",")[0].strip().strip("\"'")
        if first and first.lower() not in {"inherit", "sans-serif", "serif", "monospace", "system-ui"}:
            if first not in fonts:
                fonts.append(first)
    headline_font = f"{fonts[0]}, Inter, sans-serif" if fonts else "Inter, Segoe UI, sans-serif"

    # Extract clean H1/H2 copy for brand positioning context
    headings = [
        re.sub(r"\s+", " ", re.sub(r"<[^>]+>", " ", h)).strip()
        for h in re.findall(r"<h[12][^>]*>(.*?)</h[12]>", html, re.I | re.S)
    ]
    headings = [h for h in headings if 3 <= len(h) <= 140][:6]

    return {
        "source_url": url,
        "brand_name": title.split(" - ")[0].split("|")[0].strip() if title else "",
        "tagline": description,
        "headings": headings,
        "accent_primary": accent_primary,
        "accent_secondary": accent_secondary,
        "neutral_dark": "#0F172A",
        "neutral_light": "#F8FAFC",
        "headline_font": headline_font,
        "mono_font": "JetBrains Mono, Consolas, monospace",
    }


def build_brand_kit_from_url(
    project_dir: Path,
    url: str,
    *,
    timeout_sec: int = 15,
) -> tuple[Path, Path, dict[str, Any]]:
    """Fetch `url`, extract brand identity, write `01_input/brand_kit/brand.json` and `03_blueprint/design.md`."""
    r = requests.get(
        url,
        headers={"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) DigitalSupremacy/1.0"},
        timeout=timeout_sec,
    )
    r.raise_for_status()
    brand = extract_brand_from_html(r.text, url=url)

    bk_path = project_dir / "01_input" / "brand_kit" / "brand.json"
    atomic_write_text(bk_path, json.dumps(brand, indent=2) + "\n")
    design_path, _ = build_brand_design_doc(project_dir, load_design_system(), brand_kit=brand)
    return bk_path, design_path, brand
