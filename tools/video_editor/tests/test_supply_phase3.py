"""Supply Pass Phase 3 & 3b tests: archive/NASA/Wikimedia/Openverse license gates, low-res restriction, rate caps, and framed_landscape."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from tools.video_editor import broll_sourcing, stock_finder
from tools.video_editor.config import EditorConfig, load_config, run_subprocess
from tools.video_editor.generate_assets import ensure_default_assets
from tools.video_editor.media_analyzer import probe_media_item
from tools.video_editor.render_ffmpeg import render_final_mp4
from tools.video_editor.schemas import BrollOverlay, EditBlueprint, EditCut, MediaItem, ProjectManifest


def _isolated_cfg(tmp_path: Path) -> EditorConfig:
    base = load_config()
    return EditorConfig(
        repo_root=base.repo_root,
        storage_root=tmp_path / "storage",
        projects_root=tmp_path / "projects",
        tools_cache_bin=base.tools_cache_bin,
        hf_home=tmp_path / "hf",
        temp_root=tmp_path / "tmp",
        remotion_cache=tmp_path / "remotion",
        pexels_api_key="",
        pixabay_api_key="",
        whisper_model_cpu="base",
        whisper_compute_cpu="int8",
        whisper_cpu_threads=4,
    )


def test_open_license_accept_reject_rules_and_metadata_gates(monkeypatch: pytest.MonkeyPatch) -> None:
    # Accept PDM, CC0, CC-BY
    ok_pdm, k1, _ = stock_finder.classify_open_license("Public Domain Mark 1.0", "https://creativecommons.org/publicdomain/mark/1.0/")
    assert ok_pdm is True and k1 == "public_domain"
    ok_cc0, k2, _ = stock_finder.classify_open_license("CC0", "https://creativecommons.org/publicdomain/zero/1.0/")
    assert ok_cc0 is True and k2 == "cc0"
    ok_by, k3, _ = stock_finder.classify_open_license("CC-BY 4.0", "https://creativecommons.org/licenses/by/4.0/")
    assert ok_by is True and k3 == "cc_by"

    # Reject CC-NC, CC-ND, CC-SA, all-rights-reserved, missing rights, third-party copyright notice
    for lic_txt, lurl, meta_txt in (
        ("CC-BY-NC", "https://creativecommons.org/licenses/by-nc/4.0/", ""),
        ("CC-BY-ND", "https://creativecommons.org/licenses/by-nd/4.0/", ""),
        ("CC-BY-SA", "https://creativecommons.org/licenses/by-sa/4.0/", ""),
        ("All Rights Reserved", "", ""),
        ("", "", ""),
        ("Public Domain", "", "Third party copyright Reuters 2020"),
    ):
        ok_bad, _, _ = stock_finder.classify_open_license(lic_txt, lurl, meta_txt)
        assert ok_bad is False, f"Should have rejected {(lic_txt, lurl, meta_txt)}"

    # Mocked Archive.org adapter: keeps only PD/CC0/CC-BY, sets risk=archive_unverified, forces low-res <1080p to overlay/pip
    class FakeResp:
        def __init__(self, payload):
            self._p = payload
            self.status_code = 200
            self.headers = {}

        def raise_for_status(self):
            return None

        def json(self):
            return self._p

    class FakeClient:
        def __init__(self, *a, **kw):
            pass

        def __enter__(self):
            return self

        def __exit__(self, *a):
            return False

        def get(self, url, params=None):
            if "advancedsearch.php" in url:
                return FakeResp(
                    {
                        "response": {
                            "docs": [
                                {"identifier": "good_lowres_pd", "title": "Vintage Chart", "creator": "Arch", "licenseurl": "https://creativecommons.org/publicdomain/mark/1.0/"},
                                {"identifier": "bad_nc", "title": "NC Film", "creator": "X", "licenseurl": "https://creativecommons.org/licenses/by-nc/4.0/"},
                            ]
                        }
                    }
                )
            if "metadata/good_lowres_pd" in url:
                return FakeResp({"metadata": {"title": "Vintage Chart"}, "files": [{"name": "clip.mp4", "width": 640, "height": 480, "length": 4.0, "size": 500000}]})
            if "metadata/bad_nc" in url:
                return FakeResp({"metadata": {}, "files": [{"name": "nc.mp4", "width": 1920, "height": 1080, "length": 4.0, "size": 500000}]})
            if "images-api.nasa.gov/search" in url:
                return FakeResp(
                    {
                        "collection": {
                            "items": [
                                {"data": [{"nasa_id": "GSFC_OK", "center": "GSFC", "description": "Earth telemetry"}], "href": "https://images-assets.nasa.gov/video/GSFC_OK/collection.json"},
                                {"data": [{"nasa_id": "JPL_3P", "center": "JPL", "description": "Courtesy of Getty Images (all rights reserved)"}], "href": "https://images-assets.nasa.gov/video/JPL_3P/collection.json"},
                            ]
                        }
                    }
                )
            if "GSFC_OK/collection.json" in url:
                return FakeResp(["https://images-assets.nasa.gov/video/GSFC_OK/GSFC_OK~orig.mp4"])
            raise AssertionError(f"Unexpected URL {url}")

    monkeypatch.setattr(stock_finder.httpx, "Client", FakeClient)
    budget = stock_finder._ApiRunBudget(min_interval_sec=0.0)
    ia_res = stock_finder._search_internet_archive("chart", budget=budget)
    assert len(ia_res) == 1
    assert ia_res[0]["risk"] == "archive_unverified"
    assert ia_res[0]["recommended_usage"] == "pip"
    assert ia_res[0]["attribution_text"]

    nasa_res = stock_finder._search_nasa_media("earth", budget=budget)
    assert len(nasa_res) == 1
    assert nasa_res[0]["nasa_id"] == "GSFC_OK"
    assert "no implication of NASA endorsement" in nasa_res[0]["scope_notes"]


def test_low_res_forced_overlay_or_pip_and_rate_budget() -> None:
    budget = stock_finder._ApiRunBudget(max_metadata=30, max_downloads=10, min_interval_sec=0.0)
    for _ in range(30):
        assert budget.wait_slot(is_download=False) is True
    assert budget.wait_slot(is_download=False) is False
    for _ in range(10):
        assert budget.wait_slot(is_download=True) is True
    assert budget.wait_slot(is_download=True) is False

    low_item = MediaItem(
        clip_id="broll_stock_001",
        orig_filename="archive_480p.mp4",
        relative_path="01_input/broll_stock/broll_stock_001.mp4",
        category="broll_stock",
        source="archive_org",
        source_id="archive_org",
        license="Public Domain",
        width=640,
        height=480,
        duration_sec=3.0,
        motion_score=0.4,
        risk="archive_unverified",
        analyzed=True,
    )
    raw = MediaItem(clip_id="raw_001", orig_filename="r.mp4", relative_path="01_input/raw/raw_001.mp4", category="raw", duration_sec=6.0)
    manifest = ProjectManifest(project_slug="lowres-gate", target_format="format_1_shorts", items=[raw, low_item])

    bp_fullscreen = EditBlueprint(
        project_slug="lowres-gate",
        target_format="format_1_shorts",
        cuts=[EditCut(clip_id="raw_001", source_start=0.0, source_end=4.0)],
        brolls=[BrollOverlay(clip_id="broll_stock_001", timeline_start=0.5, duration=2.0, placement="fullscreen")],
        mentor_council=["hayden-hillier-smith"],
        lead_editor="hayden-hillier-smith",
    )
    assert any("LOW_RES_FULLSCREEN_BLOCKED" in v for v in broll_sourcing.validate_broll_render_gates(bp_fullscreen, manifest))

    bp_overlay_bad_opacity = bp_fullscreen.model_copy(
        update={"brolls": [BrollOverlay(clip_id="broll_stock_001", timeline_start=0.5, duration=2.0, placement="overlay_texture", usage_mode="overlay_texture", max_opacity=0.60)]}
    )
    assert any("OVERLAY_OPACITY_EXCEEDED" in v for v in broll_sourcing.validate_broll_render_gates(bp_overlay_bad_opacity, manifest))

    bp_pip_ok = bp_fullscreen.model_copy(
        update={"brolls": [BrollOverlay(clip_id="broll_stock_001", timeline_start=0.5, duration=2.0, placement="pip", usage_mode="pip")]}
    )
    assert broll_sourcing.validate_broll_render_gates(bp_pip_ok, manifest) == []

    # Flag off by default: disabled source and clip_cafe do not block; flag on: still blocked
    from tools.video_editor.config import load_config

    cfg = load_config()
    disabled_item = low_item.model_copy(update={"source_id": "storyblocks", "width": 1080, "height": 1920})
    man_dis = ProjectManifest(project_slug="lowres-gate", target_format="format_1_shorts", items=[raw, disabled_item])
    assert broll_sourcing.validate_broll_render_gates(bp_fullscreen, man_dis, cfg=cfg) == []
    cfg_on = cfg.__class__(**{**cfg.__dict__, "enforce_license_gate": True})
    assert any("DISABLED_SOURCE" in v for v in broll_sourcing.validate_broll_render_gates(bp_fullscreen, man_dis, cfg=cfg_on))

    cafe_item = low_item.model_copy(update={"source": "clip_cafe", "source_url": "https://clip.cafe/x", "width": 1080, "height": 1920})
    man_cafe = ProjectManifest(project_slug="lowres-gate", target_format="format_1_shorts", items=[raw, cafe_item])
    assert broll_sourcing.validate_broll_render_gates(bp_fullscreen, man_cafe, cfg=cfg) == []
    assert any("CLIP_CAFE_BLOCKED" in v for v in broll_sourcing.validate_broll_render_gates(bp_fullscreen, man_cafe, cfg=cfg_on))


@pytest.mark.slow
def test_framed_landscape_1920x1080_renders_1080x1920_no_upscale(tmp_path: Path) -> None:
    cfg = _isolated_cfg(tmp_path)
    ensure_default_assets()
    proj = cfg.projects_root / "framed-landscape-test"
    raw_mp4 = proj / "01_input" / "raw" / "raw_001.mp4"
    land_mp4 = proj / "01_input" / "broll_drive" / "broll_001.mp4"
    raw_mp4.parent.mkdir(parents=True, exist_ok=True)
    land_mp4.parent.mkdir(parents=True, exist_ok=True)

    res_raw = run_subprocess(
        [
            str(cfg.ffmpeg_bin), "-y",
            "-f", "lavfi", "-i", "testsrc2=size=1080x1920:rate=30:duration=4",
            "-f", "lavfi", "-i", "sine=frequency=440:sample_rate=48000:duration=4",
            "-c:v", "libx264", "-preset", "ultrafast", "-pix_fmt", "yuv420p",
            "-c:a", "aac", str(raw_mp4),
        ],
        timeout_sec=45, cfg=cfg,
    )
    assert res_raw.returncode == 0, res_raw.stderr

    res_land = run_subprocess(
        [
            str(cfg.ffmpeg_bin), "-y",
            "-f", "lavfi", "-i", "testsrc2=size=1920x1080:rate=30:duration=3",
            "-an", "-c:v", "libx264", "-preset", "ultrafast", "-pix_fmt", "yuv420p", str(land_mp4),
        ],
        timeout_sec=45, cfg=cfg,
    )
    assert res_land.returncode == 0, res_land.stderr

    raw_item = MediaItem(clip_id="raw_001", orig_filename="raw.mp4", relative_path="01_input/raw/raw_001.mp4", category="raw", has_audio=True)
    land_item = MediaItem(
        clip_id="broll_001",
        orig_filename="land.mp4",
        relative_path="01_input/broll_drive/broll_001.mp4",
        category="broll_drive",
        source_id="nasa",
        nasa_id="TEST_1080P",
        license="NASA Public Domain",
        license_kind="public_domain",
        motion_score=0.5,
    )
    probe_media_item(raw_item, proj, cfg)
    probe_media_item(land_item, proj, cfg)
    assert land_item.width == 1920 and land_item.height == 1080
    manifest = ProjectManifest(project_slug="framed-landscape-test", target_format="format_1_shorts", items=[raw_item, land_item])

    bp = EditBlueprint(
        project_slug="framed-landscape-test",
        target_format="format_1_shorts",
        cuts=[EditCut(clip_id="raw_001", source_start=0.0, source_end=3.5)],
        brolls=[
            BrollOverlay(clip_id="broll_001", timeline_start=0.5, duration=2.2, placement="framed_landscape", usage_mode="framed_landscape")
        ],
        sfx=[],
        music_track=None,
        mentor_council=["hayden-hillier-smith"],
        lead_editor="hayden-hillier-smith",
    )
    assert broll_sourcing.validate_broll_render_gates(bp, manifest) == []

    metrics = render_final_mp4(bp, manifest, [], proj, cfg, fast_preview=False, enforce_broll_gates=True)
    assert metrics["verified"] is True
    assert metrics["width"] == 1080 and metrics["height"] == 1920
    bmeta = json.loads((proj / "temp" / "norm" / "broll_000.json").read_text(encoding="utf-8"))
    assert bmeta["usage_mode"] == "framed_landscape"
    assert bmeta["fg_scale_factor"] <= 1.0
    assert (proj / "04_output" / "LICENSE_LEDGER.csv").is_file()
