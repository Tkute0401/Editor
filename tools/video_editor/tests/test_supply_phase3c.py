"""Supply Pass Phase 3c tests: Coverr terms/cap, Pixabay 24h cache, Cloudflare neurons/caps/paid_only/parallax."""

from __future__ import annotations

import base64
import io
import json
from dataclasses import replace
from pathlib import Path

import pytest
from PIL import Image

from tools.video_editor import broll_sourcing, llm_router, stock_finder
from tools.video_editor.config import EditorConfig, load_config
from tools.video_editor.schemas import ProjectManifest


def _isolated_cfg(tmp_path: Path, *, pixabay_key: str = "", coverr_key: str = "", cf_token: str = "", cf_acct: str = "") -> EditorConfig:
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
        pixabay_api_key=pixabay_key,
        whisper_model_cpu="base",
        whisper_compute_cpu="int8",
        whisper_cpu_threads=4,
        coverr_api_key=coverr_key,
        cloudflare_api_token=cf_token,
        cloudflare_account_id=cf_acct,
    )


def test_phase3c_sources_registered_and_coverr_terms_gate(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    cfg = load_config()
    reg = stock_finder.load_broll_sources(cfg)
    for sid in ("coverr", "pixabay", "pexels", "cloudflare_flux"):
        assert sid in reg
        assert (cfg.repo_root / "licenses" / f"{sid}.md").is_file()

    # Coverr is enabled when flag off, and blocked until COVERR_TERMS_CONFIRMED=true when enforce_license_gate=True
    iso = _isolated_cfg(tmp_path, coverr_key="coverr_dummy_key_123")
    monkeypatch.setenv("COVERR_API_KEY", "coverr_dummy_key_123")
    assert stock_finder.load_broll_sources(iso)["coverr"]["enabled"] is True

    iso_on = replace(iso, enforce_license_gate=True)
    reg_default = stock_finder.load_broll_sources(iso_on)
    assert reg_default["coverr"]["enabled"] is False
    assert reg_default["coverr"]["terms_confirmed"] is False

    # Confirming COVERR_TERMS_CONFIRMED=true in storage licenses/coverr.md enables Coverr even with gate on
    (iso_on.storage_root / "licenses").mkdir(parents=True)
    (iso_on.storage_root / "licenses" / "coverr.md").write_text("COVERR_TERMS_CONFIRMED=true\n", encoding="utf-8")
    reg_on = stock_finder.load_broll_sources(iso_on)
    assert reg_on["coverr"]["enabled"] is True


def test_coverr_hourly_cap_and_portrait_filter(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    cfg = _isolated_cfg(tmp_path, coverr_key="coverr_dummy_key_123")
    calls: list[dict] = []

    class FakeResp:
        status_code = 200

        def raise_for_status(self):
            return None

        def json(self):
            return {
                "hits": [
                    {
                        "id": "v1",
                        "title": "Workspace",
                        "is_premium": False,
                        "width": 1080,
                        "height": 1920,
                        "duration": 5.0,
                        "urls": {"mp4": "https://cdn.coverr.co/videos/v1.mp4"},
                    },
                    {
                        "id": "v_prem",
                        "title": "Sponsored",
                        "is_premium": True,
                        "width": 1080,
                        "height": 1920,
                        "duration": 5.0,
                        "urls": {"mp4": "https://cdn.coverr.co/videos/vprem.mp4"},
                    },
                ]
            }

    class FakeClient:
        def __init__(self, *a, **kw):
            pass

        def __enter__(self):
            return self

        def __exit__(self, *a):
            return False

        def get(self, url, headers=None, params=None):
            calls.append({"url": url, "headers": headers, "params": params})
            return FakeResp()

    monkeypatch.setattr(stock_finder.httpx, "Client", FakeClient)
    hits = stock_finder._search_coverr("desk", "portrait", "coverr_dummy_key_123", cfg=cfg, enforce_terms_gate=False)
    assert len(hits) == 1
    assert hits[0]["source"] == "coverr"
    assert calls[0]["headers"]["x-api-key"] == "coverr_dummy_key_123"
    assert calls[0]["params"]["filter"] == "is_vertical:true"

    # Burn remaining 39 hourly slots and ensure 41st fails cap cleanly
    for _ in range(39):
        ok, _ = stock_finder._reserve_coverr_hour_slot(cfg)
        assert ok is True
    with pytest.raises(RuntimeError, match="40/hour"):
        stock_finder._search_coverr("desk", "portrait", "coverr_dummy_key_123", cfg=cfg, enforce_terms_gate=False)


def test_pixabay_skips_silently_when_unset_and_caches_24h(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    cfg_no_key = _isolated_cfg(tmp_path, pixabay_key="")
    assert stock_finder._search_pixabay("chart", "portrait", "", cfg=cfg_no_key) == []

    cfg_key = _isolated_cfg(tmp_path, pixabay_key="px_dummy_123")
    http_calls = {"n": 0}

    class FakeResp:
        def raise_for_status(self):
            return None

        def json(self):
            return {
                "hits": [
                    {
                        "id": 999,
                        "user": "JaneDoe",
                        "pageURL": "https://pixabay.com/videos/id-999/",
                        "duration": 6,
                        "videos": {"medium": {"url": "https://cdn.pixabay.com/video/999.mp4", "width": 1080, "height": 1920}},
                    }
                ]
            }

    class FakeClient:
        def __init__(self, *a, **kw):
            pass

        def __enter__(self):
            return self

        def __exit__(self, *a):
            return False

        def get(self, url, headers=None, params=None):
            http_calls["n"] += 1
            return FakeResp()

    monkeypatch.setattr(stock_finder.httpx, "Client", FakeClient)
    r1 = stock_finder._search_pixabay("trading", "portrait", "px_dummy_123", cfg=cfg_key)
    r2 = stock_finder._search_pixabay("trading", "portrait", "px_dummy_123", cfg=cfg_key)
    assert len(r1) == 1 and len(r2) == 1
    assert r1[0]["attribution_text"] == "Video by JaneDoe from Pixabay"
    assert http_calls["n"] == 1  # Second call served strictly from 24h cache


def test_cloudflare_neurons_cap_paid_only_and_parallax_gate(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    # Pricing formula: 4.80 per 512x512 tile + 9.60 per step, sized by larger dim
    assert llm_router.estimate_flux_neurons(576, 1024, 4) == round(4 * 4.80 + 4 * 9.60, 2)
    sanitized = llm_router.sanitize_flux_prompt("stock desk with Apple logo and real person")
    assert "no text" in sanitized and "no logos" in sanitized and "no real people" in sanitized

    cfg = _isolated_cfg(tmp_path, cf_token="cf_tok_dummy_123", cf_acct="acct_123456")
    llm_router.reset_circuit_breakers()
    monkeypatch.delenv("LOCAL_ONLY", raising=False)
    monkeypatch.setenv("CLOUDFLARE_API_TOKEN", "cf_tok_dummy_123")
    monkeypatch.setenv("CLOUDFLARE_ACCOUNT_ID", "acct_123456")

    # Paid-only response detection marks model paid_only cleanly
    monkeypatch.setattr(
        llm_router,
        "_post_with_retries",
        lambda *a, **kw: (False, 402, "Workers Paid plan required", "paid_only"),
    )
    res_paid = llm_router.call_role(
        "image_gen",
        prompt="minimal trading desk",
        model_override=("cloudflare", "@cf/black-forest-labs/flux-1-schnell"),
        cfg=cfg,
    )
    assert res_paid["ok"] is False and res_paid["reason"] == "paid_only"

    # Exhaust 8,000 neuron image cap & separate 1,500 neuron text cap
    usage_p = cfg.storage_root / "llm_usage.json"
    u = json.loads(usage_p.read_text(encoding="utf-8"))
    u["cloudflare_neurons_today"] = 7980.0
    u["cloudflare_text_neurons_today"] = 1490.0
    usage_p.write_text(json.dumps(u), encoding="utf-8")

    res_img_cap = llm_router.call_role(
        "image_gen",
        prompt="geometric candles",
        model_override=("cloudflare", "@cf/black-forest-labs/flux-1-schnell"),
        cfg=cfg,
    )
    assert res_img_cap["ok"] is False and res_img_cap["reason"] == "quota"

    res_txt_cap = llm_router.call_role(
        "text_fast",
        prompt="hello",
        model_override=("cloudflare", "@cf/meta/llama-3.1-8b-instruct"),
        cfg=cfg,
    )
    assert res_txt_cap["ok"] is False and res_txt_cap["reason"] == "quota"

    # Valid flux generation -> must run through parallax_25d depth and set ai_generated=True & Apache-2.0
    u["cloudflare_neurons_today"] = 0.0
    usage_p.write_text(json.dumps(u), encoding="utf-8")

    import numpy as np

    buf = io.BytesIO()
    arr = np.zeros((320, 180, 3), dtype=np.uint8)
    for y in range(0, 320, 24):
        arr[y : y + 12, :] = (220, 180, 60)
    arr[60:260, 40:140] = (40, 220, 130)
    Image.fromarray(arr).save(buf, format="JPEG")
    fake_b64 = base64.b64encode(buf.getvalue()).decode("ascii")

    monkeypatch.setattr(
        llm_router,
        "_post_with_retries",
        lambda *a, **kw: (True, 200, {"result": {"image": fake_b64}}, "ok"),
    )
    from tools.video_editor import local_vision

    load_config()
    # Borrow real depth model from storage if present; else mock depth render output cleanly
    if not local_vision.depth_model_ready(cfg):
        monkeypatch.setattr(
            local_vision,
            "estimate_depth_map",
            lambda p, cfg_in, **kw: {"depth": __import__("numpy").linspace(0.0, 1.0, 320 * 180, dtype=__import__("numpy").float32).reshape(320, 180), "elapsed_sec": 0.01},
        )
    else:
        cfg = _isolated_cfg(tmp_path, cf_token="cf_tok_dummy_123", cf_acct="acct_123456")

    # Always inject synthetic depth map so test stays offline/fast
    monkeypatch.setattr(
        local_vision,
        "estimate_depth_map",
        lambda p, cfg_in, **kw: {"depth": __import__("numpy").linspace(0.0, 1.0, 320 * 180, dtype=__import__("numpy").float32).reshape(320, 180), "elapsed_sec": 0.01},
    )

    proj = cfg.projects_root / "flux-parallax-proj"
    manifest = ProjectManifest(project_slug="flux-parallax-proj", target_format="format_1_shorts")
    gen = broll_sourcing.generate_cloudflare_flux_broll(
        "glowing emerald geometric waves",
        proj,
        manifest,
        cfg,
        width=180,
        height=320,
        duration_sec=1.6,
    )
    assert gen["ok"] is True, gen
    it = gen["item"]
    assert it.ai_generated is True
    assert it.source == "cloudflare_flux"
    assert it.license == "Apache-2.0"
    assert it.still_motion_scale >= 1.10
    assert it.motion_score > 0.01
