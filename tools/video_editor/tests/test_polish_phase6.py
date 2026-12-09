"""Polish Pass Phase 6 tests: Chart Polish (candles, alignment, axes, heatmap exclusivity + contact sheet)."""

from __future__ import annotations

import json
from pathlib import Path

import numpy as np
from PIL import Image, ImageDraw

from tools.video_editor.graphics_broll import (
    _make_base_grid,
    _render_frame,
    load_brand_visual_style,
)


def test_visual_treatments_restricts_heatmap_grid_to_heatmap_beats() -> None:
    vt_path = Path("tools/video_editor/visual_treatments.json")
    data = json.loads(vt_path.read_text(encoding="utf-8"))
    by_cls = {c["concept_class"]: c for c in data["catalog"]}
    assert "heatmap_grid" not in by_cls["institutional"]["templates"]
    assert "heatmap_grid" not in by_cls["study_charts"]["templates"]
    assert "heatmap_data" in by_cls
    assert by_cls["heatmap_data"]["templates"] == ["heatmap_grid"]
    assert any("heatmap" in kw for kw in by_cls["heatmap_data"]["keywords"])


def test_polished_charts_candles_thickness_and_contact_sheet() -> None:
    bench_dir = Path(".video_editor_storage/projects/graphics-bench")
    sheet_out = bench_dir / "05_research" / "polish_charts_sheet.jpg"
    sheet_out.parent.mkdir(parents=True, exist_ok=True)

    style = load_brand_visual_style(None)  # #84CC16 default
    ss = 1.5
    ss_w, ss_h = int(1080 * ss), int(1920 * ss)
    base_bg = _make_base_grid(ss_w, ss_h, style["bg_rgb"], style["accent_rgb"], ss)

    templates = ["candles_draw", "liquidity_zone", "breakout_volume", "heatmap_grid"]
    rendered_1080: dict[str, Image.Image] = {}

    for tpl in templates:
        im_ss = _render_frame(
            tpl,
            base_bg,
            0.96,
            ss=ss,
            seed=42,
            style=style,
            headline="",
            icon_kind="shield",
            fact=None,
        )
        im_1080 = im_ss.resize((1080, 1920), Image.Resampling.LANCZOS)
        rendered_1080[tpl] = im_1080

    # Programmatically check pixel candle body height (>= 10px, strictly > 8px thin-line threshold)
    # on each bar slot (at offset pixels x = cx +/- 12 px away from 2px center wick so wicks don't count)
    acc = np.array(style["accent_rgb"], dtype=np.int16)
    red = np.array((239, 68, 68), dtype=np.int16)
    for tpl in ("candles_draw", "liquidity_zone", "breakout_volume"):
        arr = np.asarray(rendered_1080[tpl], dtype=np.int16)
        # Main candle area y=[468..958], x=[158..980], 12 bars
        plot_x0, plot_x1 = 158, 980
        bar_span = (plot_x1 - plot_x0) / 12.0
        body_heights: list[int] = []
        for i in range(12):
            cx = int(plot_x0 + (i + 0.5) * bar_span)
            # Sample x = cx + 10 (inside bw ~ 42px body, completely outside 2px center wick!)
            col_slice = arr[468:958, min(1079, cx + 10), :]
            dist_acc = np.linalg.norm(col_slice - acc, axis=1)
            dist_red = np.linalg.norm(col_slice - red, axis=1)
            mask = (dist_acc < 35.0) | (dist_red < 35.0)
            ys = np.where(mask)[0]
            assert len(ys) > 0, f"{tpl} candle {i} missing solid body at offset cx+10"
            body_heights.append(int(ys.max() - ys.min() + 1))
        assert min(body_heights) >= 10, f"{tpl} min candle body height {min(body_heights)}px too small (shape=+ risk)"

    # Build 2x2 contact sheet at crisp readable size (540x960 per tile -> 1080x1920 sheet)
    tw, th = 540, 960
    sheet = Image.new("RGB", (tw * 2, th * 2), (12, 14, 20))
    dr = ImageDraw.Draw(sheet)
    for idx, tpl in enumerate(templates):
        r, c = divmod(idx, 2)
        ox, oy = c * tw, r * th
        tile = rendered_1080[tpl].resize((tw, th), Image.Resampling.LANCZOS)
        sheet.paste(tile, (ox, oy))
        dr.rectangle([ox + 8, oy + 8, ox + 260, oy + 36], fill=(0, 0, 0))
        dr.text((ox + 16, oy + 15), tpl.upper(), fill=(132, 204, 22))

    tmp_sheet = sheet_out.with_suffix(".jpg.tmp")
    sheet.save(tmp_sheet, "JPEG", quality=90)
    tmp_sheet.replace(sheet_out)
    assert sheet_out.is_file()
