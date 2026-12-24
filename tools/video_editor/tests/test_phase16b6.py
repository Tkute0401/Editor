from __future__ import annotations

import inspect
import json
from dataclasses import replace
from pathlib import Path

import httpx

from tools.video_editor import llm_router
from tools.video_editor.config import EditorConfig, load_config
from tools.video_editor.schemas import EditBlueprint, EditCut


def _iso_cfg(tmp_path: Path) -> EditorConfig:
    base = load_config()
    return replace(
        base,
        storage_root=tmp_path / "storage",
        projects_root=tmp_path / "storage" / "projects",
        enforce_license_gate=False,
    )


def test_classify_error_category_variants() -> None:
    assert llm_router.classify_error_category(200, "ok", ok=True) == "ok"
    assert llm_router.classify_error_category(401, "unauthorized") == "auth"
    assert llm_router.classify_error_category(403, "AiError: Model Agreement required") == "license_gate"
    assert llm_router.classify_error_category(410, "end of life") == "model_not_found"
    assert llm_router.classify_error_category(429, "rate limit") == "rate_limit"
    assert llm_router.classify_error_category(400, "unsupported response_format") == "bad_request/unsupported_param"
    assert llm_router.classify_error_category(503, "network_error: timed out") == "network"
    assert llm_router.classify_error_category(402, "paid_only") == "paid_only"


def test_comma_separated_key_rotation_on_failure(tmp_path: Path, monkeypatch) -> None:
    cfg = _iso_cfg(tmp_path)
    llm_router.reset_circuit_breakers(cfg=cfg)
    monkeypatch.setenv("NVIDIA_API_KEY", "nvapi-first-bad,nvapi-second-good")
    seen_auths: list[str] = []

    def _fake_post(provider, url, *, headers, json_body=None, files=None, data=None, timeout_sec=45.0, max_retries=0, cfg=None):
        auth = headers.get("Authorization", "")
        seen_auths.append(auth)
        if "nvapi-first-bad" in auth:
            return False, 401, "invalid key nvapi-first-bad", "http_401: invalid key"
        return True, 200, {"choices": [{"message": {"content": "OK"}}]}, "ok"

    monkeypatch.setattr(llm_router, "_post_with_retries", _fake_post)
    res = llm_router._invoke_single_candidate(
        "nvidia",
        "qwen/qwen4-35b-a3b",
        "text_fast",
        prompt="Reply OK.",
        max_tokens=16,
        max_retries=0,
        skip_cache=True,
        cfg=cfg,
    )
    assert res["ok"] is True
    assert len(seen_auths) == 2
    assert "nvapi-first-bad" in seen_auths[0]
    assert "nvapi-second-good" in seen_auths[1]


def test_failed_by_reason_and_auto_disabled_persistence_and_reset(tmp_path: Path, monkeypatch) -> None:
    cfg = _iso_cfg(tmp_path)
    llm_router.reset_circuit_breakers(cfg=cfg)
    monkeypatch.setenv("NVIDIA_API_KEY", "nvapi-secret-token-12345")

    def _fake_client(*args, **kwargs):
        class _Resp:
            status_code = 410
            text = "The model has reached end of life with nvapi-secret-token-12345"

            def json(self):
                return {"detail": self.text}

        class _C:
            def __enter__(self):
                return self

            def __exit__(self, *a):
                return False

            def post(self, *a, **kw):
                return _Resp()

        return _C()

    monkeypatch.setattr(httpx, "Client", _fake_client)
    for _ in range(llm_router.PROVIDER_AUTO_DISABLE_FAILS):
        llm_router._invoke_single_candidate(
            "nvidia",
            "qwen/qwen4-35b-a3b",
            "text_fast",
            prompt="ping",
            max_tokens=16,
            max_retries=0,
            skip_cache=True,
            cfg=cfg,
        )

    usage = llm_router.load_usage(cfg)
    assert usage["failed"]["nvidia"] == llm_router.PROVIDER_AUTO_DISABLE_FAILS
    assert usage["failed_by_reason"]["nvidia"]
    assert "nvidia" in usage["disabled_providers"]
    assert "since" in usage["disabled_providers"]["nvidia"]

    # Simulate fresh process by clearing in-memory dicts while keeping llm_usage.json
    llm_router._DISABLED_PROVIDERS.clear()
    llm_router._CIRCUIT_STATE.clear()
    st = llm_router.get_circuit_status("nvidia", cfg=cfg)["nvidia"]
    assert st["state"] == "disabled"
    assert st["since"]
    assert "nvapi-secret-token-12345" not in json.dumps(st)

    # Reset re-enables
    llm_router.reset_circuit_breakers(provider="nvidia", cfg=cfg)
    st_after = llm_router.get_circuit_status("nvidia", cfg=cfg)["nvidia"]
    assert st_after["state"] == "closed"


def test_smoke_test_providers_redacts_keys(tmp_path: Path, monkeypatch) -> None:
    cfg = _iso_cfg(tmp_path)
    llm_router.reset_circuit_breakers(cfg=cfg)
    monkeypatch.setenv("NVIDIA_API_KEY", "nvapi-super-secret-999")
    monkeypatch.setattr(
        llm_router,
        "_post_with_retries",
        lambda *a, **kw: (False, 401, "bad key nvapi-super-secret-999", "http_401: bad key nvapi-super-secret-999"),
    )
    rep = llm_router.smoke_test_providers(cfg, provider="nvidia")
    assert rep["tested"] >= 1
    assert rep["passed"] == 0
    dumped = json.dumps(rep)
    assert "nvapi-super-secret-999" not in dumped
    assert rep["results"][0]["error_category"] == "auth"
    assert rep["results"][0]["http_status"] == 401


def test_retired_groq_model_removed_and_sensitive_client_default_false() -> None:
    al = llm_router.load_allowlist()
    for role in ("text_fast", "text_heavy"):
        models = [e.get("model") for e in al["roles"][role] if e.get("provider") == "groq"]
        assert "qwen/qwen3-32b" not in models

    bp = EditBlueprint(
        project_slug="p",
        target_format="format_1_shorts",
        mentor_council=["hayden-hillier-smith"],
        lead_editor="hayden-hillier-smith",
        cuts=[EditCut(clip_id="raw_001", source_start=0.0, source_end=2.0)],
    )
    assert bp.sensitive_client is False
    for fn in (
        llm_router.preflight_llm_check,
        llm_router.get_role_candidates,
        llm_router._invoke_single_candidate,
        llm_router.call_role,
    ):
        assert inspect.signature(fn).parameters["sensitive_client"].default is False
