"""Phase 1 tests: free-tier LLM router allowlist, LOCAL_ONLY, quota, cache, circuit breaker, paid_only."""

from __future__ import annotations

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


def test_disallowed_openrouter_and_unlisted_models_refused(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("LOCAL_ONLY", raising=False)
    cfg = _isolated_cfg(tmp_path)

    for bad_model in ("openai/gpt-4o", "google/gemma-4-31b-it", "openrouter/free", "anthropic/claude-3.5-sonnet"):
        allowed, reason = llm_router.validate_model_choice("openrouter", bad_model)
        assert allowed is False
        assert reason in {"disallowed_openrouter_id", "not_in_allowlist"}
        res = llm_router.call_role("vision", prompt="hi", model_override=("openrouter", bad_model), cfg=cfg)
        assert res["ok"] is False
        assert res["reason"] in {"disallowed_openrouter_id", "not_in_allowlist"}

    res_unlisted = llm_router.call_role("text_fast", prompt="hi", model_override=("groq", "llama-paid-nonexistent"), cfg=cfg)
    assert res_unlisted["ok"] is False
    assert res_unlisted["reason"] == "not_in_allowlist"


def test_local_only_blocks_all_hosted_calls(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    cfg = _isolated_cfg(tmp_path)
    monkeypatch.setenv("LOCAL_ONLY", "1")

    def _boom(*args, **kwargs):  # pragma: no cover
        raise AssertionError("HTTP call should never execute when LOCAL_ONLY=1")

    monkeypatch.setattr(llm_router, "_post_with_retries", _boom)

    for role in ("stt", "text_fast", "text_heavy", "vision", "image_gen"):
        res = llm_router.call_role(role, prompt="hello", cfg=cfg)
        assert res["ok"] is False
        assert res["reason"] == "local_only"


def test_openrouter_cap_40_and_quota_exhaustion(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    cfg = _isolated_cfg(tmp_path)
    monkeypatch.delenv("LOCAL_ONLY", raising=False)
    monkeypatch.setenv("OPENROUTER_API_KEY", "or-test-key-123456")

    usage = llm_router.load_usage(cfg)
    assert usage["caps"]["openrouter"] == 40

    # Exhaust OpenRouter 40-call daily cap
    for _ in range(40):
        ok, _ = llm_router._reserve_quota("openrouter", cfg)
        assert ok is True
    ok_41, _ = llm_router._reserve_quota("openrouter", cfg)
    assert ok_41 is False

    res = llm_router.call_role(
        "vision",
        prompt="test",
        model_override=("openrouter", "google/gemma-4-31b-it:free"),
        cfg=cfg,
    )
    assert res["ok"] is False
    assert res["reason"] == "quota"


def test_cache_hit_and_prompt_not_logged_by_default(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    cfg = _isolated_cfg(tmp_path)
    monkeypatch.delenv("LOCAL_ONLY", raising=False)
    monkeypatch.delenv("LOG_PROMPTS", raising=False)
    monkeypatch.setenv("GROQ_API_KEYS", "gsk_test_dummy_value_999999")
    llm_router.reset_circuit_breakers()

    calls = {"n": 0}

    def _fake_post(provider, url, **kwargs):
        calls["n"] += 1
        return True, 200, {"choices": [{"message": {"content": "OK"}}]}, "ok"

    monkeypatch.setattr(llm_router, "_post_with_retries", _fake_post)

    secret_prompt = "TOP_SECRET_PROMPT_STRING_XYZ"
    r1 = llm_router.call_role("text_fast", prompt=secret_prompt, cfg=cfg)
    assert r1["ok"] is True
    assert r1["cache_hit"] is False
    assert r1["text"] == "OK"

    r2 = llm_router.call_role("text_fast", prompt=secret_prompt, cfg=cfg)
    assert r2["ok"] is True
    assert r2["cache_hit"] is True
    assert calls["n"] == 1

    log_lines = (cfg.storage_root / "logs" / "llm_calls.jsonl").read_text(encoding="utf-8").splitlines()
    assert len(log_lines) == 2
    for ln in log_lines:
        assert secret_prompt not in ln
        assert "gsk_test_dummy_value" not in ln
        parsed = json.loads(ln)
        assert "prompt" not in parsed

    env_report = llm_router.inspect_env_key_names()
    assert "GROQ_API_KEYS" in env_report
    assert "gsk_test_dummy_value" not in json.dumps(env_report)


def test_circuit_breaker_and_paid_only_exclusion(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    cfg = _isolated_cfg(tmp_path)
    monkeypatch.delenv("LOCAL_ONLY", raising=False)
    monkeypatch.setenv("GROQ_API_KEYS", "gsk_test_dummy_value_888888")
    monkeypatch.setenv("CLOUDFLARE_API_TOKEN", "")
    monkeypatch.setenv("CLOUDFLARE_ACCOUNT_ID", "")
    llm_router.reset_circuit_breakers()

    # Trigger 2 consecutive 429s -> circuit opens
    llm_router._record_circuit_event("groq", 429, False)
    assert llm_router._is_circuit_open("groq") is False
    llm_router._record_circuit_event("groq", 429, False)
    assert llm_router._is_circuit_open("groq") is True

    res = llm_router.call_role("text_fast", prompt="hi", cfg=cfg)
    assert res["ok"] is False
    assert res["reason"] == "circuit_open"
    llm_router.reset_circuit_breakers()

    # paid_only model in model_health.json must be excluded
    allowlist = llm_router.load_allowlist()
    health_models = {
        f"{e['provider']}:{e['model']}": {
            "provider": e["provider"],
            "model": e["model"],
            "ok": False,
            "paid_only": True,
            "reason": "paid_only",
        }
        for e in allowlist["roles"]["image_gen"]
    }
    health = {"models": health_models}
    (cfg.storage_root).mkdir(parents=True, exist_ok=True)
    (cfg.storage_root / "model_health.json").write_text(json.dumps(health), encoding="utf-8")
    assert llm_router.get_role_candidates("image_gen", cfg) == []
    assert llm_router.is_role_healthy("image_gen", cfg) is False
