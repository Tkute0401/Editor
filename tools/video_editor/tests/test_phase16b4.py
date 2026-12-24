from __future__ import annotations

from dataclasses import replace
from pathlib import Path
from unittest.mock import patch

from tools.video_editor import llm_router, workflow_gates
from tools.video_editor.captions import RemappedWord
from tools.video_editor.config import EditorConfig, load_config
from tools.video_editor.schemas import (
    BrollOverlay,
    EditBlueprint,
    EditCut,
    EffectChoice,
    MotionOverlay,
)


def _iso_cfg(tmp_path: Path) -> EditorConfig:
    base = load_config()
    return replace(
        base,
        storage_root=tmp_path / "storage",
        projects_root=tmp_path / "storage" / "projects",
        enforce_license_gate=False,
    )


def _words() -> list[RemappedWord]:
    toks = [
        ("I", 0.10, 0.25),
        ("really", 0.25, 0.55),
        ("hope", 0.55, 0.85),
        ("it", 0.85, 1.00),
        ("helps", 1.00, 1.30),
        ("you", 1.30, 1.55),
        ("grow.", 1.55, 2.00),
        ("New", 2.10, 2.40),
        ("day", 2.40, 2.70),
        ("projects", 2.70, 3.20),
        ("build", 3.20, 3.60),
        ("setup.", 3.60, 4.10),
    ]
    return [RemappedWord(word=w, out_start=s, out_end=e) for w, s, e in toks]


def test_key_phrase_visibility_start_end_lead_and_broll_card_overlap() -> None:
    words = _words()
    # 1) Too early lead (>0.50s) + fullscreen B-roll overlapping card
    bp_bad = EditBlueprint(
        project_slug="kp-bad",
        target_format="format_1_shorts",
        mentor_council=["hayden-hillier-smith"],
        lead_editor="hayden-hillier-smith",
        cuts=[EditCut(clip_id="raw_001", source_start=0.0, source_end=5.0)],
        brolls=[BrollOverlay(clip_id="stock_001", timeline_start=0.50, duration=2.0, placement="fullscreen", key_phrase="helps you")],
        motion_cards=[MotionOverlay(template="title_card", timeline_start=0.80, duration=1.5, headline="PROBLEMS HELP YOU GROW", key_phrase="grow")],
    )
    res_bad = workflow_gates.check_key_phrase_visibility(bp_bad, words)
    assert res_bad["visibility_ratio"] < 1.0
    assert any("KEY_PHRASE_VISIBILITY" in f for f in res_bad["failures"])
    assert any("BROLL_CARD_OVERLAP" in f for f in res_bad["failures"])

    # 2) Properly aligned: card starts 0.30s before "grow" and covers end; no B-roll overlap
    bp_ok = EditBlueprint(
        project_slug="kp-ok",
        target_format="format_1_shorts",
        mentor_council=["hayden-hillier-smith"],
        lead_editor="hayden-hillier-smith",
        cuts=[EditCut(clip_id="raw_001", source_start=0.0, source_end=5.0)],
        brolls=[BrollOverlay(clip_id="stock_001", timeline_start=2.40, duration=1.5, placement="fullscreen", key_phrase="projects")],
        motion_cards=[MotionOverlay(template="title_card", timeline_start=1.25, duration=0.90, headline="PROBLEMS HELP YOU GROW", key_phrase="grow")],
    )
    res_ok = workflow_gates.check_key_phrase_visibility(bp_ok, words)
    assert res_ok["visibility_ratio"] == 1.0
    assert res_ok["failures"] == []


def test_forbidden_reanchor_targets_and_non_silent_effect_logging(tmp_path: Path) -> None:
    cfg = _iso_cfg(tmp_path)
    proj = cfg.projects_root / "reanc"
    (proj / "03_blueprint").mkdir(parents=True, exist_ok=True)
    words = _words()

    # Forbidden single stopwords & cross-sentence fragments ("grow. New")
    assert workflow_gates.is_valid_reanchor_phrase("really") is False
    assert workflow_gates.is_valid_reanchor_phrase("ran") is False
    assert workflow_gates.is_valid_reanchor_phrase("now") is False
    assert workflow_gates.is_valid_reanchor_phrase("grow New", words, 6) is False
    assert workflow_gates.is_valid_reanchor_phrase("projects build", words, 9) is True

    # Effect anchor change must be logged as "reanchored" (never "ok")
    bp = EditBlueprint(
        project_slug="reanc",
        target_format="format_1_shorts",
        mentor_council=["hayden-hillier-smith"],
        lead_editor="hayden-hillier-smith",
        cuts=[EditCut(clip_id="raw_001", source_start=0.0, source_end=5.0)],
        effects=[EffectChoice(effect_name="rgb_glitch", anchor_word="wrong_anchor", timeline_at=2.75, duration=0.6)],
    )
    snapped, audit = workflow_gates.snap_blueprint_anchors(bp, proj, words)
    fx_dec = [d for d in audit["decisions"] if d["kind"] == "effect"][0]
    assert fx_dec["action"] == "reanchored"
    assert snapped.effects[0].anchor_word not in {"wrong_anchor", "really", "now", "so"}


def test_quota_reservation_not_inflated_by_retries_and_max_retries_zero(tmp_path: Path, monkeypatch) -> None:
    cfg = _iso_cfg(tmp_path)
    llm_router.reset_circuit_breakers()
    assert llm_router.MAX_RETRIES == 0

    monkeypatch.setenv("OPENROUTER_API_KEY", "or-dummy-key")
    monkeypatch.delenv("LOCAL_ONLY", raising=False)

    # Simulate 1 failed HTTP 503 call (no in-place retries) -> counts == success + failed == 1
    class FailClient:
        def __init__(self, *a, **kw):
            pass

        def __enter__(self):
            return self

        def __exit__(self, *a):
            return False

        def post(self, *a, **kw):
            return type("R", (), {"status_code": 503, "text": "upstream 503", "headers": {}})()

    monkeypatch.setattr(llm_router.httpx, "Client", FailClient)
    res = llm_router.call_role("vision", prompt="test", model_override=("openrouter", "google/gemma-4-31b-it:free"), cfg=cfg)
    assert res["ok"] is False
    usage = llm_router.load_usage(cfg)
    assert usage["failed"]["openrouter"] == 1
    assert usage["counts"]["openrouter"] == usage["success"]["openrouter"] + usage["failed"]["openrouter"] == 1


def test_provider_ordering_with_nvidia_mistral_and_groq_rotation_retired_flag(tmp_path: Path, monkeypatch) -> None:
    cfg = _iso_cfg(tmp_path)
    monkeypatch.delenv("VIDEO_EDITOR_TEXT_PROVIDER_ORDER", raising=False)
    order = llm_router.get_effective_provider_order("text_heavy")
    assert order[:4] == ["nvidia", "groq", "mistral", "cloudflare"]
    assert order[-1] == "gemini"

    cands_1 = llm_router.get_role_candidates("text_heavy", cfg)
    cands_2 = llm_router.get_role_candidates("text_heavy", cfg)
    assert cands_1[0]["provider"] == "nvidia"
    groq_1 = [c["model"] for c in cands_1 if c["provider"] == "groq"]
    groq_2 = [c["model"] for c in cands_2 if c["provider"] == "groq"]
    assert len(groq_1) >= 2 and groq_1 != groq_2

    # Retired Groq model ID flagging
    monkeypatch.setenv("GROQ_API_KEY", "gsk_dummy")
    monkeypatch.delenv("LOCAL_ONLY", raising=False)

    class GroqModelsClient:
        def __init__(self, *a, **kw):
            pass

        def __enter__(self):
            return self

        def __exit__(self, *a):
            return False

        def get(self, *a, **kw):
            return type("R", (), {"status_code": 200, "json": lambda self: {"data": [{"id": "openai/gpt-oss-120b"}]}})()

    monkeypatch.setattr(llm_router.httpx, "Client", GroqModelsClient)
    g_res = llm_router.verify_groq_models(cfg, force=True)
    assert "openai/gpt-oss-20b" in g_res["retired"]


def test_cloudflare_startup_check_and_license_gated_model_skipping(tmp_path: Path, monkeypatch) -> None:
    cfg = replace(_iso_cfg(tmp_path), cloudflare_account_id="")
    monkeypatch.setenv("CLOUDFLARE_API_TOKEN", "cf_tok")
    monkeypatch.setenv("CLOUDFLARE_ACCOUNT_ID", "")
    cf_not_ready = llm_router.check_cloudflare_readiness(cfg)
    assert cf_not_ready["ready"] is False
    assert "@cf/meta/llama-3.2-11b-vision-instruct" in cf_not_ready["license_gated_models"]

    # License-gated llama-3.2-11b-vision is skipped from vision candidates
    vis_cands = llm_router.get_role_candidates("vision", cfg)
    assert not any(c["model"] == "@cf/meta/llama-3.2-11b-vision-instruct" for c in vis_cands)


def test_sensitive_client_provider_filtering(tmp_path: Path, monkeypatch) -> None:
    cfg = _iso_cfg(tmp_path)
    cands = llm_router.get_role_candidates("text_heavy", cfg, sensitive_client=True)
    provs = {c["provider"] for c in cands}
    assert not (provs & {"gemini", "mistral", "openrouter"})
    assert "nvidia" in provs and "groq" in provs

    monkeypatch.delenv("LOCAL_ONLY", raising=False)
    with patch.dict("os.environ", {"GEMINI_API_KEY": "gem_key"}):
        blocked = llm_router.call_role("vision", prompt="secret frame", model_override=("gemini", "gemini-3.5-flash"), sensitive_client=True, cfg=cfg)
        assert blocked["ok"] is False
        assert blocked["reason"] == "skipped_sensitive_client"
