from __future__ import annotations

from pathlib import Path

import cv2
import numpy as np

from tools.video_editor import cli, planner, visual_qa
from tools.video_editor.schemas import MediaItem


def test_broll_frame_quality_rejects_dark_overexposed_cast_and_passes_clean(tmp_path: Path) -> None:
    dark = tmp_path / "dark.jpg"
    cv2.imwrite(str(dark), np.full((120, 120, 3), 10, dtype=np.uint8))
    r_dark = visual_qa.check_broll_frame_quality(dark)
    assert not r_dark["passed"]
    assert any("too_dark" in r for r in r_dark["reasons"])

    bright = tmp_path / "bright.jpg"
    cv2.imwrite(str(bright), np.full((120, 120, 3), 248, dtype=np.uint8))
    r_bright = visual_qa.check_broll_frame_quality(bright)
    assert not r_bright["passed"]
    assert any("overexposed" in r for r in r_bright["reasons"])

    cast = tmp_path / "cast.jpg"
    img_cast = np.zeros((120, 120, 3), dtype=np.uint8)
    img_cast[:, :, 2] = 160
    img_cast[:, :, 1] = 30
    img_cast[:, :, 0] = 30
    cv2.imwrite(str(cast), img_cast)
    r_cast = visual_qa.check_broll_frame_quality(cast)
    assert not r_cast["passed"]

    good = tmp_path / "good.jpg"
    rng = np.random.default_rng(7)
    arr = rng.integers(40, 210, size=(120, 120, 3), dtype=np.uint8)
    cv2.imwrite(str(good), arr)
    r_good = visual_qa.check_broll_frame_quality(good)
    assert r_good["passed"]


def test_score_broll_candidates_rejects_dark_clip(tmp_path: Path) -> None:
    proj = tmp_path / "proj"
    (proj / "01_input" / "broll_stock").mkdir(parents=True, exist_ok=True)
    dark_img = proj / "01_input" / "broll_stock" / "dark_code.jpg"
    good_img = proj / "01_input" / "broll_stock" / "good_code.jpg"
    cv2.imwrite(str(dark_img), np.full((120, 120, 3), 8, dtype=np.uint8))
    rng = np.random.default_rng(11)
    cv2.imwrite(str(good_img), rng.integers(45, 205, size=(120, 120, 3), dtype=np.uint8))

    items = [
        MediaItem(
            clip_id="stock_dark",
            category="broll_stock",
            media_kind="image",
            orig_filename="dark_code.jpg",
            relative_path="01_input/broll_stock/dark_code.jpg",
            title="coding laptop",
        ),
        MediaItem(
            clip_id="stock_good",
            category="broll_stock",
            media_kind="image",
            orig_filename="good_code.jpg",
            relative_path="01_input/broll_stock/good_code.jpg",
            title="coding screen",
        ),
    ]
    res = planner.score_broll_candidates("coding on laptop screen", items, project_dir=proj)
    cand_ids = [c["clip_id"] for c in res["candidates"]]
    assert "stock_dark" not in cand_ids
    assert "stock_good" in cand_ids


def test_preview_subcommand_parses_and_sets_fast_preview(monkeypatch) -> None:
    captured: dict[str, object] = {}

    def _fake_render(args):
        captured["fast_preview"] = args.fast_preview
        captured["skip_storyboard_gate"] = args.skip_storyboard_gate
        captured["client_delivery"] = args.client_delivery
        captured["project"] = args.project
        return 0

    monkeypatch.setattr(cli, "cmd_render", _fake_render)
    rc = cli.main(["preview", "--project", "demo-proj"])
    assert rc == 0
    assert captured == {
        "fast_preview": True,
        "skip_storyboard_gate": True,
        "client_delivery": False,
        "project": "demo-proj",
    }
