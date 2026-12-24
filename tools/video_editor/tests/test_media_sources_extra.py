"""Unit & hygiene tests for Unsplash, Lorem Picsum, Imgflip, Giphy, secret rules, and Getty MCP gating."""

from __future__ import annotations

import csv
import io
import json
from pathlib import Path

import numpy as np
import pytest
from PIL import Image

from tools.video_editor import broll_sourcing, face_detector, global_library, local_vision, stock_finder
from tools.video_editor.config import ALLOWED_DOWNLOAD_DOMAINS, EditorConfig, load_config, redact_secrets
from tools.video_editor.schemas import BrollOverlay, EditBlueprint, EditCut, MediaItem, ProjectManifest


def _iso_cfg(
    tmp_path: Path,
    *,
    unsplash_access: str = "test_unsplash_access_123456",
    imgflip_key: str = "imgflip_sk_test_abcdef123456",
    giphy_key: str = "test_giphy_key_xyz987654",
) -> EditorConfig:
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
        giphy_api_key=giphy_key,
        unsplash_access_key=unsplash_access,
        imgflip_api_key=imgflip_key,
    )


def _png_bytes(w: int = 128, h: int = 192) -> bytes:
    buf = io.BytesIO()
    Image.fromarray(np.full((h, w, 3), 90, dtype=np.uint8)).save(buf, format="PNG")
    return buf.getvalue()


def test_secret_redaction_no_unsplash_secret_and_picsum_disabled_default(tmp_path: Path) -> None:
    cfg = _iso_cfg(tmp_path)
    leaked = f"u={cfg.unsplash_access_key} i={cfg.imgflip_api_key} g={cfg.giphy_api_key}"
    redacted = redact_secrets(leaked, cfg)
    for tok in (cfg.unsplash_access_key, cfg.imgflip_api_key, cfg.giphy_api_key):
        assert tok not in redacted

    # Ensure UNSPLASH_SECRET_KEY is never read in any production module under tools/video_editor/
    pkg_dir = Path(__file__).resolve().parents[1]
    for py_file in pkg_dir.glob("*.py"):
        assert "UNSPLASH_SECRET_KEY" not in py_file.read_text(encoding="utf-8"), py_file.name

    for dom in ("api.unsplash.com", "images.unsplash.com", "picsum.photos", "fastly.picsum.photos", "api.imgflip.com", "i.imgflip.com"):
        assert dom in ALLOWED_DOWNLOAD_DOMAINS

    keys_status = broll_sourcing.check_stock_api_keys(cfg)
    assert keys_status["UNSPLASH_ACCESS_KEY"] is True
    assert keys_status["IMGFLIP_API_KEY"] is True
    assert keys_status["GIPHY_API_KEY"] is True

    sources = stock_finder.load_broll_sources(cfg)
    assert sources["unsplash"]["enabled"] is True
    assert sources["picsum"]["enabled"] is True
    assert sources["imgflip"]["enabled"] is True
    from dataclasses import replace

    sources_on = stock_finder.load_broll_sources(replace(cfg, enforce_license_gate=True))
    assert sources_on["picsum"]["enabled"] is False
    assert sources["giphy"]["enabled"] is True
    assert sources_on["getty_images_mcp"]["enabled"] is False


def test_unsplash_adapter_rules_cache_hourly_cap_and_ledger(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    cfg = _iso_cfg(tmp_path)
    proj = tmp_path / "proj"
    (proj / "01_input" / "broll_stock").mkdir(parents=True, exist_ok=True)
    manifest = ProjectManifest(project_slug="proj", project_root=str(proj), target_format="format_1_shorts", items=[])

    search_calls: list[str] = []
    dl_loc_calls: list[tuple[str, dict]] = []
    png_data = _png_bytes(1080, 1920)

    class FakeResp:
        def __init__(self, status_code: int = 200, json_data=None, content: bytes = b"", headers=None):
            self.status_code = status_code
            self._j = json_data
            self._c = content
            self.headers = headers or {"content-type": "image/png"}

        def raise_for_status(self):
            if self.status_code >= 400:
                raise RuntimeError(f"http {self.status_code}")

        def json(self):
            return self._j

        def __enter__(self):
            return self

        def __exit__(self, *a):
            return False

        def iter_bytes(self, chunk_size: int = 65536):
            yield self._c

    class FakeClient:
        def __init__(self, *a, **kw):
            pass

        def __enter__(self):
            return self

        def __exit__(self, *a):
            return False

        def get(self, url, params=None, headers=None):
            if "api.unsplash.com/search/photos" in url:
                search_calls.append(url)
                return FakeResp(
                    json_data={
                        "total": 4,
                        "results": [
                            {
                                "id": "prem_1",
                                "premium": True,
                                "width": 1080,
                                "height": 1920,
                                "urls": {"full": "https://plus.unsplash.com/premium_photo-1"},
                                "links": {"download_location": "https://api.unsplash.com/photos/prem_1/download", "html": "https://unsplash.com/photos/prem_1"},
                                "user": {"name": "Paid User", "username": "paiduser"},
                            },
                            {
                                "id": "land_1",
                                "premium": False,
                                "width": 1920,
                                "height": 1080,
                                "urls": {"full": "https://images.unsplash.com/photo-land"},
                                "links": {"download_location": "https://api.unsplash.com/photos/land_1/download", "html": "https://unsplash.com/photos/land_1"},
                                "user": {"name": "Landscape User", "username": "landuser"},
                            },
                            {
                                "id": "small_1",
                                "premium": False,
                                "width": 800,
                                "height": 1200,
                                "urls": {"full": "https://images.unsplash.com/photo-small"},
                                "links": {"download_location": "https://api.unsplash.com/photos/small_1/download", "html": "https://unsplash.com/photos/small_1"},
                                "user": {"name": "Small User", "username": "smalluser"},
                            },
                            {
                                "id": "free_1",
                                "premium": False,
                                "width": 1080,
                                "height": 1920,
                                "urls": {"full": "https://images.unsplash.com/photo-123", "raw": "https://images.unsplash.com/photo-123"},
                                "links": {"download_location": "https://api.unsplash.com/photos/free_1/download?ixid=abc", "html": "https://unsplash.com/photos/free_1"},
                                "user": {"name": "Annie Spratt", "username": "anniespratt"},
                            },
                        ],
                    }
                )
            if "api.unsplash.com/photos/free_1/download" in url:
                dl_loc_calls.append((url, dict(headers or {})))
                return FakeResp(json_data={"url": "https://images.unsplash.com/photo-123"})
            return FakeResp(json_data={})

        def stream(self, method, url):
            return FakeResp(content=png_data, headers={"content-type": "image/png"})

    monkeypatch.setattr(stock_finder.httpx, "Client", FakeClient)
    monkeypatch.setattr(stock_finder, "validate_public_url", lambda u: u)
    monkeypatch.setattr(face_detector, "detect_faces_yunet", lambda *a, **k: ("ok", []))
    monkeypatch.setattr(
        local_vision,
        "score_frames_with_clip",
        lambda *a, **k: {
            "query_scores": {
                "company brand logo trademark signage watermark": 0.16,
                "branded product packaging commercial logo": 0.15,
                "clean landscape architecture abstract minimal background": 0.25,
            }
        },
    )

    cands1 = stock_finder._search_unsplash_photos("trading desk", "portrait", cfg.unsplash_access_key, cfg=cfg)
    assert len(cands1) == 1
    assert cands1[0]["id"] == "free_1"
    assert cands1[0]["recommended_usage"] == "parallax_25d"
    assert "Photo by Annie Spratt on Unsplash" in cands1[0]["attribution_text"]

    # Second identical call uses 24h cache (hourly usage remains 1, search_calls remains 1)
    cands2 = stock_finder._search_unsplash_photos("trading desk", "portrait", cfg.unsplash_access_key, cfg=cfg)
    assert len(cands2) == 1
    assert len(search_calls) == 1

    # Hourly 40-request cap enforcement
    usage_p = cfg.storage_root / "stock_api_usage.json"
    u_data = json.loads(usage_p.read_text(encoding="utf-8"))
    u_data["unsplash_requests_hour"] = 40
    usage_p.write_text(json.dumps(u_data), encoding="utf-8")
    with pytest.raises(RuntimeError, match="Unsplash hourly cap exceeded"):
        stock_finder._search_unsplash_photos("uncached query", "portrait", cfg.unsplash_access_key, cfg=cfg)

    # fetch_stock_broll downloads photo, triggers download_location, and never touches disabled Picsum
    added, notes = stock_finder.fetch_stock_broll(
        ["trading desk"],
        "portrait",
        proj,
        manifest,
        cfg,
        max_per_query=1,
        include_wikimedia=False,
        include_openverse=False,
        include_internet_archive=False,
        include_nasa=False,
        include_unsplash=True,
        include_picsum=True,
        media_kinds=("image",),
    )
    assert len(added) == 1, notes
    assert added[0].source == "unsplash"
    assert added[0].risk == ""
    assert len(dl_loc_calls) == 1
    assert f"Client-ID {cfg.unsplash_access_key}" == dl_loc_calls[0][1].get("Authorization")

    # Unsplash plain-pan still blocked; requires parallax_25d + >=10% camera move
    bp_pan = EditBlueprint(
        project_slug="proj",
        target_format="format_1_shorts",
        cuts=[EditCut(clip_id="raw_001", source_start=0.0, source_end=3.0)],
        brolls=[BrollOverlay(clip_id=added[0].clip_id, timeline_start=0.0, duration=2.0, placement="fullscreen")],
        mentor_council=["qa"],
        lead_editor="qa",
    )
    violations_pan = broll_sourcing.validate_broll_render_gates(bp_pan, manifest)
    assert any("UNSPLASH_PARALLAX_25D_REQUIRED" in v for v in violations_pan)

    added[0].still_motion_scale = 1.12
    bp_par = EditBlueprint(
        project_slug="proj",
        target_format="format_1_shorts",
        cuts=[EditCut(clip_id="raw_001", source_start=0.0, source_end=3.0)],
        brolls=[BrollOverlay(clip_id=added[0].clip_id, timeline_start=0.0, duration=2.0, placement="parallax_25d")],
        mentor_council=["qa"],
        lead_editor="qa",
    )
    assert not any("UNSPLASH_PARALLAX_25D_REQUIRED" in v for v in broll_sourcing.validate_broll_render_gates(bp_par, manifest))

    # Ledger preserves photographer attribution
    ledger_path, _ = stock_finder.write_license_ledger(bp_par, manifest, proj, cfg)
    with ledger_path.open("r", encoding="utf-8", newline="") as fh:
        rows = {r["clip_id_or_ref"]: r for r in csv.DictReader(fh)}
    assert "Photo by Annie Spratt on Unsplash" in rows[added[0].clip_id]["attribution_text"]


def test_unsplash_face_and_clip_logo_flag_needs_manual_clearance(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    cfg = _iso_cfg(tmp_path)
    proj = tmp_path / "proj"
    (proj / "01_input" / "broll_stock").mkdir(parents=True, exist_ok=True)
    img_p = proj / "01_input" / "broll_stock" / "u1.png"
    img_p.write_bytes(_png_bytes(1080, 1920))

    item = MediaItem(
        clip_id="stock_001",
        orig_filename="unsplash_1",
        relative_path="01_input/broll_stock/u1.png",
        category="broll_stock",
        media_kind="image",
        source="unsplash",
        source_id="unsplash",
        license="Unsplash License",
        license_kind="royalty_free",
        width=1080,
        height=1920,
        still_motion_scale=1.12,
        analyzed=True,
    )
    monkeypatch.setattr(face_detector, "detect_faces_yunet", lambda *a, **k: ("ok", [(100, 100, 200, 220, 0.91)]))
    monkeypatch.setattr(
        local_vision,
        "score_frames_with_clip",
        lambda *a, **k: {
            "query_scores": {
                "company brand logo trademark signage watermark": 0.27,
                "branded product packaging commercial logo": 0.25,
                "clean landscape architecture abstract minimal background": 0.16,
            }
        },
    )
    clr = broll_sourcing.inspect_unsplash_clearance(img_p, item, cfg)
    assert clr["needs_manual_clearance"] is True
    assert item.risk == "needs_manual_clearance"
    assert any("yunet_face_detected" in r for r in clr["reasons"])
    assert any("clip_brand_logo_flagged" in r for r in clr["reasons"])

    mf = ProjectManifest(project_slug="proj", project_root=str(proj), target_format="format_1_shorts", items=[item])
    bp = EditBlueprint(
        project_slug="proj",
        target_format="format_1_shorts",
        cuts=[EditCut(clip_id="raw_001", source_start=0.0, source_end=3.0)],
        brolls=[BrollOverlay(clip_id="stock_001", timeline_start=0.0, duration=2.0, placement="parallax_25d")],
        mentor_council=["qa"],
        lead_editor="qa",
    )
    risk_off = global_library.audit_used_assets_for_risk(bp, mf, proj, cfg, write_report=True, client_delivery=True)
    assert risk_off["blocked"] is False
    from dataclasses import replace

    risk = global_library.audit_used_assets_for_risk(
        bp, mf, proj, replace(cfg, enforce_license_gate=True), write_report=True, client_delivery=True
    )
    assert risk["blocked"] is True
    assert any(a["flag"] == "needs_manual_clearance" for a in risk["unknown_assets"])


def test_picsum_and_imgflip_adapters(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    cfg = _iso_cfg(tmp_path)

    class FakeResp:
        def __init__(self, payload):
            self._p = payload
            self.status_code = 200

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

        def get(self, url, params=None, headers=None):
            if "picsum.photos/v2/list" in url:
                return FakeResp(
                    [
                        {
                            "id": "10",
                            "author": "Paul Jarvis",
                            "width": 2500,
                            "height": 1667,
                            "url": "https://unsplash.com/photos/6J--NXulQCs",
                            "download_url": "https://picsum.photos/id/10/2500/1667",
                        }
                    ]
                )
            if "api.imgflip.com/get_memes" in url:
                return FakeResp(
                    {
                        "success": True,
                        "data": {
                            "memes": [
                                {"id": "181913649", "name": "Drake Hotline Bling", "url": "https://i.imgflip.com/30b1gx.jpg", "width": 1200, "height": 1200, "captions": 1000},
                                {"id": "87743020", "name": "Two Buttons Trading Decision", "url": "https://i.imgflip.com/1g8my4.jpg", "width": 600, "height": 908, "captions": 900},
                            ]
                        },
                    }
                )
            return FakeResp({})

    monkeypatch.setattr(stock_finder.httpx, "Client", FakeClient)

    pics = stock_finder._search_picsum_photos("abstract studio", "portrait", cfg=cfg)
    assert len(pics) == 1
    assert pics[0]["url"] == "https://picsum.photos/id/10/1080/1920.jpg"
    assert pics[0]["author"] == "Paul Jarvis"

    memes = stock_finder._search_imgflip_memes("trading decision", cfg.imgflip_api_key, cfg=cfg)
    assert len(memes) == 1
    assert memes[0]["id"] == "87743020"
    assert memes[0]["license_tier"] == "editorial_meme"
    assert memes[0]["risk"] == "third_party_meme_unverified"
