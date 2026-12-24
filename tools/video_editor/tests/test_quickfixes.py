"""Tests for Quick Fixes + Review Sheet pass (Cloudflare counter, Coverr lock, Audio APIs, Planner fixes)."""

from __future__ import annotations

import base64
import io
import json
from pathlib import Path

import numpy as np
import pytest
from PIL import Image

from tools.video_editor import broll_sourcing, llm_router, planner, stock_finder
from tools.video_editor.config import EditorConfig, load_config
from tools.video_editor.schemas import ProjectManifest, TranscriptSegment, WordTimestamp


def _iso_cfg(tmp_path: Path, *, coverr_key: str = "", cf_token: str = "", cf_acct: str = "", freesound_key: str = "") -> EditorConfig:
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
        coverr_api_key=coverr_key,
        cloudflare_api_token=cf_token,
        cloudflare_account_id=cf_acct,
        freesound_api_key=freesound_key,
    )


def test_cloudflare_neurons_only_counted_when_sent_and_accepted(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    llm_router.reset_circuit_breakers()
    monkeypatch.delenv("LOCAL_ONLY", raising=False)

    # 1. Missing CLOUDFLARE_ACCOUNT_ID must charge ZERO neurons & ZERO counts
    cfg_no_acct = _iso_cfg(tmp_path / "no_acct", cf_token="tok_123", cf_acct="")
    monkeypatch.setenv("CLOUDFLARE_ACCOUNT_ID", "")

    class EmptyAccountsClient:
        def __init__(self, *a, **kw):
            pass

        def __enter__(self):
            return self

        def __exit__(self, *a):
            return False

        def get(self, *a, **kw):
            return type("R", (), {"status_code": 200, "json": lambda self: {"result": []}})()

    monkeypatch.setattr(llm_router.httpx, "Client", EmptyAccountsClient)
    r_miss = llm_router.call_role(
        "image_gen",
        prompt="abstract glow",
        model_override=("cloudflare", "@cf/black-forest-labs/flux-1-schnell"),
        cfg=cfg_no_acct,
    )
    assert r_miss["ok"] is False and r_miss["reason"] == "missing_cloudflare_account_id"
    u1 = json.loads((cfg_no_acct.storage_root / "llm_usage.json").read_text(encoding="utf-8")) if (cfg_no_acct.storage_root / "llm_usage.json").is_file() else {}
    assert float(u1.get("cloudflare_neurons_today", 0.0)) == 0.0
    assert int((u1.get("counts") or {}).get("cloudflare", 0)) == 0

    # 2. Validation/400 rejection must charge ZERO neurons
    cfg_ok = _iso_cfg(tmp_path / "with_acct", cf_token="tok_123", cf_acct="acct_999")
    monkeypatch.setattr(
        llm_router,
        "_post_with_retries",
        lambda *a, **kw: (False, 400, "schema validation failed", "http_400: invalid"),
    )
    r_bad = llm_router.call_role(
        "image_gen",
        prompt="abstract glow",
        model_override=("cloudflare", "@cf/black-forest-labs/flux-1-schnell"),
        cfg=cfg_ok,
    )
    assert r_bad["ok"] is False
    u2 = json.loads((cfg_ok.storage_root / "llm_usage.json").read_text(encoding="utf-8")) if (cfg_ok.storage_root / "llm_usage.json").is_file() else {}
    assert float(u2.get("cloudflare_neurons_today", 0.0)) == 0.0

    # 3. Accepted 200 response charges exact neurons AND strips unsupported width/height from flux-1-schnell payload
    seen_payloads: list[dict] = []
    buf = io.BytesIO()
    Image.fromarray(np.zeros((16, 16, 3), dtype=np.uint8)).save(buf, format="JPEG")
    fake_b64 = base64.b64encode(buf.getvalue()).decode("ascii")

    def _ok_post(*args, **kwargs):
        seen_payloads.append(dict(kwargs.get("json_body") or {}))
        return True, 200, {"result": {"image": fake_b64}}, "ok"

    monkeypatch.setattr(llm_router, "_post_with_retries", _ok_post)
    r_good = llm_router.call_role(
        "image_gen",
        prompt="abstract glow",
        model_override=("cloudflare", "@cf/black-forest-labs/flux-1-schnell"),
        flux_steps=4,
        cfg=cfg_ok,
    )
    assert r_good["ok"] is True
    assert "width" not in seen_payloads[0] and "height" not in seen_payloads[0]
    assert seen_payloads[0]["steps"] == 4
    u3 = json.loads((cfg_ok.storage_root / "llm_usage.json").read_text(encoding="utf-8"))
    assert float(u3["cloudflare_neurons_today"]) == 57.6
    assert int(u3["counts"]["cloudflare"]) == int(u3["success"]["cloudflare"]) + int(u3["failed"]["cloudflare"]) == 2


def test_coverr_never_called_while_terms_confirmed_false(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    cfg = _iso_cfg(tmp_path, coverr_key="secret_coverr_key_should_never_fire")
    coverr_http_hits: list[str] = []

    class TrapClient:
        def __init__(self, *a, **kw):
            pass

        def __enter__(self):
            return self

        def __exit__(self, *a):
            return False

        def get(self, url, *a, **kw):
            if "coverr.co" in str(url):
                coverr_http_hits.append(str(url))
            raise AssertionError(f"Unexpected HTTP call in offline Coverr lock test: {url}")

    monkeypatch.setattr(stock_finder.httpx, "Client", TrapClient)
    # 1. Default flag off allows Coverr; flag on blocks when COVERR_TERMS_CONFIRMED=false
    cfg_on = cfg.__class__(**{**cfg.__dict__, "enforce_license_gate": True})
    assert stock_finder._search_coverr("trading", "portrait", cfg.coverr_api_key, cfg=cfg_on) == []

    # 2. fetch_stock_broll does NOT hit Coverr even if all other open sources disabled when gate on
    proj = cfg.projects_root / "coverr-lock"
    proj.mkdir(parents=True)
    manifest = ProjectManifest(project_slug="coverr-lock", target_format="format_1_shorts")
    added, notes = stock_finder.fetch_stock_broll(
        ["trading"],
        "portrait",
        proj,
        manifest,
        cfg_on,
        include_wikimedia=False,
        include_openverse=False,
        include_internet_archive=False,
        include_nasa=False,
    )
    assert added == []
    assert any("disabled" in n.lower() for n in notes)

    # 3. source_broll_for_beats never hits Coverr even with allow_remote=True
    for fn_name in (
        "_search_wikimedia",
        "_search_wikimedia_images",
        "_search_wikimedia_gifs",
        "_search_openverse_images",
        "_search_internet_archive",
        "_search_nasa_media",
    ):
        monkeypatch.setattr(stock_finder, fn_name, lambda *a, **kw: [])
    segs = [TranscriptSegment(id=1, clip_id="raw_001", start=0.0, end=4.0, text="Order flow structure chart")]
    broll_sourcing.source_broll_for_beats(proj, manifest, segs, cfg_on, fetch_remote=True)
    assert coverr_http_hits == []


def test_openverse_audio_and_freesound_gating_plus_clearing(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    cfg_no_fs = _iso_cfg(tmp_path, freesound_key="")
    # Freesound skips silently when key absent
    assert stock_finder._search_freesound_audio("whoosh", cfg_no_fs.freesound_api_key, cfg=cfg_no_fs) == []

    # Mock Openverse /v1/audio/ returning mixed licenses (cc0, by, by-nc, by-sa)
    ov_calls = {"n": 0}

    class FakeOvClient:
        def __init__(self, *a, **kw):
            pass

        def __enter__(self):
            return self

        def __exit__(self, *a):
            return False

        def get(self, url, params=None, headers=None):
            ov_calls["n"] += 1
            assert params["license_type"] == "commercial"
            payload = {
                "results": [
                    {
                        "id": "ov1",
                        "title": "Clean Whoosh",
                        "creator": "Alice",
                        "license": "cc0",
                        "license_version": "1.0",
                        "license_url": "https://creativecommons.org/publicdomain/zero/1.0/",
                        "url": "https://cdn.freesound.org/previews/1/1-hq.mp3",
                        "foreign_landing_url": "https://freesound.org/people/Alice/sounds/1/",
                        "duration": 1200,
                    },
                    {
                        "id": "ov2",
                        "title": "Credit Hit",
                        "creator": "Bob",
                        "license": "by",
                        "license_version": "4.0",
                        "license_url": "https://creativecommons.org/licenses/by/4.0/",
                        "url": "https://cdn.freesound.org/previews/2/2-hq.mp3",
                        "foreign_landing_url": "https://freesound.org/people/Bob/sounds/2/",
                        "duration": 900,
                    },
                    {
                        "id": "ov_nc",
                        "title": "Bad NC",
                        "creator": "Mallory",
                        "license": "by-nc",
                        "license_version": "4.0",
                        "license_url": "https://creativecommons.org/licenses/by-nc/4.0/",
                        "url": "https://cdn.freesound.org/previews/3/3-hq.mp3",
                        "foreign_landing_url": "https://freesound.org/people/Mallory/sounds/3/",
                        "duration": 900,
                    },
                    {
                        "id": "ov_sa",
                        "title": "Bad SA",
                        "creator": "Eve",
                        "license": "by-sa",
                        "license_version": "4.0",
                        "license_url": "https://creativecommons.org/licenses/by-sa/4.0/",
                        "url": "https://cdn.freesound.org/previews/4/4-hq.mp3",
                        "foreign_landing_url": "https://freesound.org/people/Eve/sounds/4/",
                        "duration": 900,
                    },
                ]
            }
            return type("R", (), {"raise_for_status": lambda s: None, "json": lambda s: payload})()

    monkeypatch.setattr(stock_finder.httpx, "Client", FakeOvClient)
    hits = stock_finder._search_openverse_audio("whoosh", cfg=cfg_no_fs)
    hits_cached = stock_finder._search_openverse_audio("whoosh", cfg=cfg_no_fs)
    assert ov_calls["n"] == 1  # Second read strictly from 24h cache
    assert [h["id"] for h in hits] == ["ov1", "ov2"]
    assert all(h["license_kind"] in {"cc0", "cc_by"} for h in hits)
    assert len(hits_cached) == 2

    # Beat SFX derivation
    needs = stock_finder.derive_sfx_needs_for_beats(
        [
            {"sub_beat_id": "b1", "start": 0.0, "template": "flow_diagram", "usage_mode": "fullscreen"},
            {"sub_beat_id": "b2", "start": 3.1, "template": "candles_draw", "usage_mode": "split_top_graphic"},
            {"sub_beat_id": "b3", "start": 6.2, "template": "icon_pop", "usage_mode": "pip_graphic"},
        ]
    )
    assert [n["sfx_kind"] for n in needs] == ["riser", "hit", "pop"]


def test_planner_subbeats_speaker_40pct_hinglish_anchors_and_flat_hold(tmp_path: Path) -> None:
    proj = tmp_path / "planner-fix"
    (proj / "05_research").mkdir(parents=True)
    manifest = ProjectManifest(project_slug="planner-fix", target_format="format_1_shorts")

    # Long 12.4s Hinglish beat containing stopwords ("hamare", "ke", "mein", "hai", "aur", "ko", "se")
    segments = [
        TranscriptSegment(
            id=1,
            clip_id="raw_001",
            start=0.0,
            end=12.4,
            text="Hamare institutional footprints ke mein aur se market order flow chart analyze hai",
            words=[
                WordTimestamp(word=w, start=round(i * 0.9, 2), end=round((i + 1) * 0.9, 2))
                for i, w in enumerate(
                    ["Hamare", "institutional", "footprints", "ke", "mein", "aur", "se", "market", "order", "flow", "chart", "analyze", "hai"]
                )
            ],
        ),
        TranscriptSegment(
            id=2,
            clip_id="raw_001",
            start=12.4,
            end=21.2,
            text="Aap hamare niche click button ko free practical checklist master karna",
        ),
    ]
    res = planner.build_beat_treatment_plan(proj, manifest, segments)
    assert res["beats_count"] >= 5  # Both >4s beats split into 2-4s units
    for p in res["plans"]:
        assert 2.0 <= p["duration_sec"] <= 4.05
        if p["usage_mode"] == "fullscreen":
            assert p["duration_sec"] <= 4.0
        # Anchor must never be a Hinglish/English function word
        assert p["anchor_phrase"].lower() not in {"hamare", "ke", "mein", "hai", "aur", "ko", "se", "ka", "ki", "the", "and"}

    assert res["speaker_visible_pct"] >= 40.0
    assert res["speaker_gate_passed"] is True
    assert res["no_flat_hold_passed"] is True

    # Flat hold detector must FAIL on a 3.5s static speaker_stay window
    flat_fail = planner.measure_no_flat_hold(
        [{"sub_beat_id": "b1", "start": 0.0, "end": 4.0, "duration_sec": 4.0, "treatment_type": "speaker_stay", "usage_mode": "clean"}]
    )
    assert flat_fail["passed"] is False
    assert len(flat_fail["flat_hold_windows"]) >= 1
