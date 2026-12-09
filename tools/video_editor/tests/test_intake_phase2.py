"""Unit tests for Phase 2: Client library indexing, 1-call/clip vision tagging, priority search, and brand_voice <=10w quote rule."""

from __future__ import annotations

import json
import subprocess
from dataclasses import replace
from pathlib import Path
from unittest.mock import patch

from tools.video_editor.client_library import (
    build_client_brand_voice,
    enforce_max_quote_words,
    index_client_library,
    search_client_library,
)
from tools.video_editor.config import load_config
from tools.video_editor.schemas import ProjectManifest
from tools.video_editor.stock_finder import fetch_stock_broll


def _make_sample_mp4(mp4_path: Path, cfg) -> None:
    mp4_path.parent.mkdir(parents=True, exist_ok=True)
    subprocess.run(
        [
            str(cfg.ffmpeg_bin),
            "-y",
            "-f",
            "lavfi",
            "-i",
            "testsrc2=size=540x960:rate=30:duration=1.2",
            "-c:v",
            "libx264",
            "-preset",
            "ultrafast",
            "-pix_fmt",
            "yuv420p",
            str(mp4_path),
        ],
        check=True,
        capture_output=True,
    )


def test_phase2_client_library_indexing_vision_cache_search_and_priority(tmp_path: Path) -> None:
    cfg_real = load_config()
    if not cfg_real.ffmpeg_bin:
        return
    cfg = replace(cfg_real, repo_root=tmp_path, storage_root=tmp_path / "storage", projects_root=tmp_path / "storage" / "projects")
    lib_dir = tmp_path / "clients" / "arthenic" / "library" / "arthenic.luxe"
    mp4_1 = lib_dir / "2026-01-05_12-00-00_UTC.mp4"
    _make_sample_mp4(mp4_1, cfg_real)
    (lib_dir / "2026-01-05_12-00-00_UTC.txt").write_text(
        "Pure handwoven banarasi silk saree draped in studio light #arthenic #handloom #silk",
        encoding="utf-8",
    )

    vision_calls = []

    def _fake_call_role(role: str, **kwargs):
        vision_calls.append(role)
        if role == "vision":
            return {
                "ok": True,
                "cache_hit": False,
                "provider": "mock",
                "model": "mock-vision",
                "text": json.dumps(
                    {
                        "subject": "handwoven banarasi silk saree",
                        "setting": "studio",
                        "dominant_colors": ["gold", "crimson"],
                        "motion_level": "medium",
                        "people": True,
                        "text_overlay": False,
                        "orientation": "portrait",
                    }
                ),
            }
        return {"ok": True, "cache_hit": False, "text": "## Themes\n- Silk weave \"This handwoven silk saree represents centuries of heritage craft and artisan dedication\" #arthenic"}

    with patch("tools.video_editor.client_library.call_role", side_effect=_fake_call_role):
        res = index_client_library("arthenic", cfg, local_only=False)
        assert res["videos_analyzed"] == 1
        assert res["videos_tagged"] == 1
        assert res["vision_calls_used"] == 1
        assert res["rights_confirmed"] is False

        voice = build_client_brand_voice("arthenic", cfg, local_only=False)
        assert Path(voice["brand_voice_md"]).is_file()

    # Check quote word-limit enforcement <= 10 words (words 11+ truncated cleanly)
    bv_txt = (tmp_path / "clients" / "arthenic" / "brand_voice.md").read_text(encoding="utf-8")
    assert "artisan dedication" not in bv_txt
    assert "centuries of heritage craft" in bv_txt
    assert enforce_max_quote_words('"one two three four five six seven eight nine ten eleven twelve"', 10).count("eleven") == 0

    # Keyword search over client_library.json
    hits = search_client_library("banarasi silk", "arthenic", cfg, orientation="portrait")
    assert len(hits) == 1
    assert hits[0]["tags"]["setting"] == "studio"

    # Stock sourcing MUST check client_library BEFORE any external API
    proj = tmp_path / "storage" / "projects" / "arthenic-reel-1"
    (proj / "01_input" / "broll_drive").mkdir(parents=True, exist_ok=True)
    mf = ProjectManifest(project_slug="arthenic-reel-1", target_format="format_1_shorts")
    added, notes = fetch_stock_broll(
        ["banarasi silk"],
        "portrait",
        proj,
        mf,
        cfg,
        include_wikimedia=False,
        include_openverse=False,
        include_internet_archive=False,
        include_nasa=False,
        include_unsplash=False,
        include_picsum=False,
        include_imgflip=False,
        client_slug="arthenic",
    )
    assert len(added) == 1
    assert added[0].owner == "client"
    assert added[0].rights_confirmed is False
    assert any("prioritized over external APIs" in n for n in notes)
