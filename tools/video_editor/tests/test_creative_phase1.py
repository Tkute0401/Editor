"""Creative Pass Phase 1 tests: per-client BrandKitConfig overriding design_system.json + OFL fonts."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from tools.video_editor.config import load_config
from tools.video_editor.schemas import BrandKitConfig, load_brand_kit, wcag_contrast_ratio


def test_brand_kit_overrides_design_system_and_defaults(tmp_path: Path) -> None:
    proj = tmp_path / "client-a"
    (proj / "01_input" / "brand_kit").mkdir(parents=True)

    # Without brand.json, falls back to design_system.json defaults
    base_bk = load_brand_kit(proj)
    assert base_bk.accent == "#F59E0B"
    assert base_bk.disclaimer_text == ""
    assert base_bk.disclaimer_enabled is False

    # With 01_input/brand_kit/brand.json, client overrides apply cleanly
    (proj / "01_input" / "brand_kit" / "brand.json").write_text(
        json.dumps(
            {
                "brand_name": "TradeWithEdge",
                "accent": "#84CC16",
                "caption_box_color": "#14532D",
                "text_light": "#FFFFFF",
                "text_dark": "#0F172A",
                "fonts": {"headline": "Montserrat"},
                "caption_style": "phrase_box",
                "watermark_zones": ["top_right"],
            }
        ),
        encoding="utf-8",
    )
    bk = load_brand_kit(proj)
    assert isinstance(bk, BrandKitConfig)
    assert bk.accent == "#84CC16"
    assert bk.caption_box_color == "#14532D"
    assert bk.fonts.headline == "Montserrat"
    assert bk.fonts.devanagari == "Noto Sans Devanagari"
    assert bk.disclaimer_text == ""  # Never invented
    assert bk.disclaimer_enabled is False
    assert bk.watermark_zones == ["top_right"]
    assert wcag_contrast_ratio(bk.text_light, bk.caption_box_color) >= 4.5


@pytest.mark.requires_local_state
def test_official_ofl_fonts_registered_and_present() -> None:
    cfg = load_config()
    fonts_dir = cfg.storage_root / "fonts"
    md = fonts_dir / "FONTS.md"
    if not md.is_file():
        pytest.skip("Local OFL fonts not installed in storage_root/fonts/ (requires_local_state)")
    assert md.is_file()
    txt = md.read_text(encoding="utf-8")
    for fname in ("Inter[opsz,wght].ttf", "Montserrat[wght].ttf", "Anton-Regular.ttf", "NotoSansDevanagari[wdth,wght].ttf"):
        assert (fonts_dir / fname).is_file()
        assert fname in txt
        assert "OFL-1.1" in txt
