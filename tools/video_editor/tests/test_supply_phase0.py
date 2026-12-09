"""Supply Pass Phase 0 tests: LLM key rotation default OFF, ping 24h cache, OpenRouter 1/day, paid_only 7d skip."""

from __future__ import annotations

import datetime as dt
import json
from pathlib import Path

import pytest

from tools.video_editor import llm_router
from tools.video_editor.config import EditorConfig, load_config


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


def test_key_rotation_off_by_default_and_enabled_only_with_env(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    cfg = _isolated_cfg(tmp_path)
    monkeypatch.delenv("KEY_ROTATION", raising=False)
    monkeypatch.setenv("GEMINI_API_KEYS", "gem_first_key_1111,gem_second_key_2222,gem_third_key_3333")
    monkeypatch.delenv("GEMINI_API_KEY", raising=False)
    monkeypatch.setenv("GROQ_API_KEYS", "groq_first_1111,groq_second_2222")
    monkeypatch.delenv("GROQ_API_KEY", raising=False)

    # Default: always returns first key only
    picks = [llm_router._pick_provider_key("gemini", cfg) for _ in range(5)]
    assert picks == ["gem_first_key_1111"] * 5
    groq_picks = [llm_router._pick_provider_key("groq", cfg) for _ in range(4)]
    assert groq_picks == ["groq_first_1111"] * 4

    # Enabled via KEY_ROTATION=1
    monkeypatch.setenv("KEY_ROTATION", "1")
    llm_router._KEY_ROUND_ROBIN.clear()
    rotated = [llm_router._pick_provider_key("gemini", cfg) for _ in range(3)]
    assert rotated == ["gem_first_key_1111", "gem_second_key_2222", "gem_third_key_3333"]


def test_ping_caches_24h_limits_openrouter_once_per_day_and_skips_paid_only_7d(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    cfg = _isolated_cfg(tmp_path)
    monkeypatch.delenv("LOCAL_ONLY", raising=False)

    now = dt.datetime.now(dt.timezone.utc)
    recent_iso = (now - dt.timedelta(hours=2)).isoformat()
    two_days_ago_iso = (now - dt.timedelta(days=2)).isoformat()

    allowlist = llm_router.load_allowlist()
    img_ent = allowlist["roles"]["image_gen"][0]
    img_key = f"{img_ent['provider']}:{img_ent['model']}"
    or_ent = next(e for e in allowlist["roles"]["vision"] if e["provider"] == "openrouter")
    or_key = f"{or_ent['provider']}:{or_ent['model']}"

    # 1) Full 24h cache hit when all allowlisted models exist cleanly within 24h
    all_models = {}
    for entries in allowlist["roles"].values():
        for e in entries:
            k = f"{e['provider']}:{e['model']}"
            all_models[k] = {
                "provider": e["provider"],
                "model": e["model"],
                "ok": k != img_key,
                "paid_only": k == img_key,
                "reason": "paid_only" if k == img_key else "ok",
                "checked_at": recent_iso,
            }
    cfg.storage_root.mkdir(parents=True, exist_ok=True)
    (cfg.storage_root / "model_health.json").write_text(
        json.dumps(
            {
                "checked_at": recent_iso,
                "local_only": False,
                "last_openrouter_ping_date": now.strftime("%Y-%m-%d"),
                "models": all_models,
            }
        ),
        encoding="utf-8",
    )

    called: list[str] = []

    def _fake_invoke(prov, mod, role, **kwargs):
        called.append(f"{prov}:{mod}")
        return {"ok": True, "reason": "ok", "provider": prov, "model": mod, "role": role}

    monkeypatch.setattr(llm_router, "_invoke_single_candidate", _fake_invoke)

    r_cached = llm_router.ping_all_models(cfg)
    assert r_cached["cached_report"] is True
    assert called == []

    # 2) Force ping: still MUST skip paid_only (<7 days) and OpenRouter (already pinged today)
    all_models[img_key]["checked_at"] = two_days_ago_iso
    all_models[img_key]["paid_only_marked_at"] = two_days_ago_iso
    (cfg.storage_root / "model_health.json").write_text(
        json.dumps(
            {
                "checked_at": two_days_ago_iso,
                "local_only": False,
                "last_openrouter_ping_date": now.strftime("%Y-%m-%d"),
                "models": all_models,
            }
        ),
        encoding="utf-8",
    )
    r_forced = llm_router.ping_all_models(cfg, force=True)
    assert r_forced["cached_report"] is False
    assert img_key not in called
    assert or_key not in called
    assert all(not c.startswith("openrouter:") for c in called)
    assert r_forced["models"][img_key]["paid_only"] is True
    assert r_forced["models"][img_key].get("skipped_reason") == "paid_only_7d_cache"
