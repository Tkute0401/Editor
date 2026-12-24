"""Free-tier-only LLM router with strict allowlist, circuit breaker, caching, and daily caps."""

from __future__ import annotations

import base64
import datetime as dt
import hashlib
import json
import math
import os
import random
import re
import ssl
import threading
import time
import wave
from pathlib import Path
from typing import Any

import httpx

from .config import TOOLS_DIR, EditorConfig, atomic_write_text, load_config, redact_secrets

ALLOWLIST_PATH = TOOLS_DIR / "model_allowlist.json"

PROVIDER_ENV_VARS: dict[str, tuple[str, ...]] = {
    "nvidia": ("NVIDIA_API_KEY", "NVIDIA_NIM_API_KEY"),
    "groq": ("GROQ_API_KEYS", "GROQ_API_KEY"),
    "mistral": ("MISTRAL_API_KEY",),
    "gemini": ("GEMINI_API_KEYS", "GEMINI_API_KEY", "GOOGLE_API_KEY"),
    "openrouter": ("OPENROUTER_API_KEYS", "OPENROUTER_API_KEY"),
    "cloudflare": ("CLOUDFLARE_API_TOKEN",),
}

DEFAULT_DAILY_CAPS: dict[str, int] = {
    "nvidia": 1000,
    "groq": 500,
    "mistral": 500,
    "gemini": 250,
    "openrouter": 40,
    "cloudflare": 120,
}

DEFAULT_TEXT_PROVIDER_ORDER: tuple[str, ...] = ("nvidia", "groq", "mistral", "cloudflare", "openrouter", "gemini")
DEFAULT_VISION_PROVIDER_ORDER: tuple[str, ...] = ("gemini", "openrouter", "cloudflare")
SENSITIVE_CLIENT_BLOCKED_PROVIDERS: set[str] = {"gemini", "mistral", "openrouter"}
CLOUDFLARE_LICENSE_GATED_MODELS: set[str] = {"@cf/meta/llama-3.2-11b-vision-instruct"}

CLOUDFLARE_IMAGE_NEURON_CAP = 8000.0
CLOUDFLARE_TEXT_NEURON_CAP = 1500.0

CIRCUIT_BREAKER_SEC = 600.0
MAX_RETRIES = 0
PING_CACHE_TTL_SEC = 24 * 3600
PAID_ONLY_SKIP_SEC = 7 * 86400
PROVIDER_AUTO_DISABLE_FAILS = 5

# NOTE: Multi-key rotation is OFF by default (require KEY_ROTATION=1).
# Rotating API keys across separate accounts to obtain extra free-tier quota
# may violate provider Terms of Service.

_PROVIDER_LOCKS: dict[str, threading.Lock] = {
    "nvidia": threading.Lock(),
    "groq": threading.Lock(),
    "mistral": threading.Lock(),
    "gemini": threading.Lock(),
    "openrouter": threading.Lock(),
    "cloudflare": threading.Lock(),
}
_GROQ_ROTATION_IDX = 0
_STATE_LOCK = threading.Lock()
_CIRCUIT_UNTIL: dict[str, float] = {}
_CIRCUIT_STATE: dict[str, str] = {}
_CONSECUTIVE_FAILS: dict[str, int] = {}
_DISABLED_PROVIDERS: dict[str, str] = {}
_KEY_ROUND_ROBIN: dict[str, int] = {}


def _build_ssl_context() -> ssl.SSLContext | bool:
    """Prefer OS truststore when available, else certifi CA bundle."""
    try:
        import truststore  # type: ignore

        return truststore.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
    except Exception:
        try:
            import certifi  # type: ignore

            return ssl.create_default_context(cafile=certifi.where())
        except Exception:
            return True


def _today_utc() -> str:
    return dt.datetime.now(dt.timezone.utc).strftime("%Y-%m-%d")


def _now_iso() -> str:
    return dt.datetime.now(dt.timezone.utc).isoformat()


def _is_local_only() -> bool:
    return os.environ.get("LOCAL_ONLY", "").strip().lower() in {"1", "true", "yes", "on"}


def _log_prompts_enabled() -> bool:
    return os.environ.get("LOG_PROMPTS", "").strip().lower() in {"1", "true", "yes", "on"}


def inspect_env_key_names(env_path: Path | None = None) -> dict[str, dict[str, Any]]:
    """Return which LLM/stock key variable NAMES exist in .env or environment (never values)."""
    from dotenv import dotenv_values

    cfg = load_config(env_path)
    target_env = env_path or (cfg.repo_root / ".env")
    dotenv_map = dotenv_values(target_env) if target_env.is_file() else {}
    names = [
        "GROQ_API_KEY",
        "GROQ_API_KEYS",
        "GEMINI_API_KEY",
        "GEMINI_API_KEYS",
        "GOOGLE_API_KEY",
        "OPENROUTER_API_KEY",
        "OPENROUTER_API_KEYS",
        "PEXELS_API_KEY",
        "PIXABAY_API_KEY",
        "GIPHY_API_KEY",
        "TENOR_API_KEY",
        "COVERR_API_KEY",
        "CLOUDFLARE_API_TOKEN",
        "CLOUDFLARE_ACCOUNT_ID",
        "FREESOUND_API_KEY",
        "UNSPLASH_ACCESS_KEY",
        "IMGFLIP_API_KEY",
    ]
    report: dict[str, dict[str, Any]] = {}
    for var in names:
        raw = str(dotenv_map.get(var) or os.environ.get(var) or "").strip()
        in_dotenv = var in dotenv_map
        tokens = [t.strip() for t in raw.split(",") if t.strip()] if raw else []
        report[var] = {
            "in_dotenv": in_dotenv,
            "configured": len(tokens) > 0,
            "key_count": len(tokens),
        }
    return report


def _get_provider_keys(provider: str, cfg: EditorConfig) -> list[str]:
    """Load non-empty API keys for `provider` from environment/.env (comma-separated supported)."""
    load_config()
    keys: list[str] = []
    seen: set[str] = set()
    for var in PROVIDER_ENV_VARS.get(provider, ()):
        raw = os.environ.get(var, "").strip()
        if not raw:
            continue
        for part in raw.split(","):
            tok = part.strip()
            if tok and tok not in seen:
                seen.add(tok)
                keys.append(tok)
    if provider == "cloudflare" and getattr(cfg, "cloudflare_api_token", ""):
        tok = str(cfg.cloudflare_api_token).strip()
        if tok and tok not in seen:
            keys.append(tok)
    return keys


def _is_key_rotation_enabled() -> bool:
    """Return True only when KEY_ROTATION=1 (or true/yes/on) is explicitly set."""
    return os.environ.get("KEY_ROTATION", "").strip().lower() in {"1", "true", "yes", "on"}


def _pick_provider_key(provider: str, cfg: EditorConfig) -> str | None:
    """
    Pick an API key for `provider`.
    By default uses ONLY the first configured key (key rotation OFF).
    Requires KEY_ROTATION=1 to rotate; note that rotating keys from different
    accounts to multiply free-tier quota may violate provider terms of service.
    """
    keys = _get_provider_keys(provider, cfg)
    if not keys:
        return None
    if not _is_key_rotation_enabled() or len(keys) == 1:
        return keys[0]
    with _STATE_LOCK:
        idx = _KEY_ROUND_ROBIN.get(provider, 0)
        _KEY_ROUND_ROBIN[provider] = (idx + 1) % len(keys)
    return keys[idx % len(keys)]


def load_allowlist(path: Path = ALLOWLIST_PATH) -> dict[str, Any]:
    """Load and validate model_allowlist.json, enforcing free-tier-only rules."""
    if not path.is_file():
        raise FileNotFoundError(f"Missing model allowlist: {path}")
    data = json.loads(path.read_text(encoding="utf-8"))
    roles = data.get("roles")
    if not isinstance(roles, dict):
        raise ValueError("model_allowlist.json must contain a 'roles' object.")
    for role, entries in roles.items():
        if not isinstance(entries, list):
            raise ValueError(f"Allowlist role '{role}' must be a list.")
        for ent in entries:
            prov = str(ent.get("provider") or "").strip().lower()
            model = str(ent.get("model") or "").strip()
            if prov not in PROVIDER_ENV_VARS:
                raise ValueError(f"Unsupported provider '{prov}' in allowlist role '{role}'.")
            if not model:
                raise ValueError(f"Empty model ID in allowlist role '{role}'.")
            if prov == "openrouter":
                if model == "openrouter/free" or not model.endswith(":free"):
                    raise ValueError(f"Disallowed OpenRouter model '{model}': must end with ':free' and never be 'openrouter/free'.")
    return data


def is_model_allowed(provider: str, model: str, allowlist: dict[str, Any] | None = None) -> bool:
    """Strictly check allowlist membership and free-tier OpenRouter rules."""
    prov = (provider or "").strip().lower()
    mod = (model or "").strip()
    if not prov or not mod:
        return False
    if prov == "openrouter":
        if mod == "openrouter/free" or not mod.endswith(":free"):
            return False
    al = allowlist or load_allowlist()
    for entries in (al.get("roles") or {}).values():
        for ent in entries:
            if str(ent.get("provider") or "").strip().lower() == prov and str(ent.get("model") or "").strip() == mod:
                return True
    return False


def validate_model_choice(provider: str, model: str, allowlist: dict[str, Any] | None = None) -> tuple[bool, str]:
    """Return (allowed, reason) for a provider+model pair."""
    prov = (provider or "").strip().lower()
    mod = (model or "").strip()
    if prov == "openrouter" and (mod == "openrouter/free" or not mod.endswith(":free")):
        return False, "disallowed_openrouter_id"
    if not is_model_allowed(prov, mod, allowlist):
        return False, "not_in_allowlist"
    return True, "ok"


def _usage_path(cfg: EditorConfig) -> Path:
    return cfg.storage_root / "llm_usage.json"


def _health_path(cfg: EditorConfig) -> Path:
    return cfg.storage_root / "model_health.json"


def _cache_dir(cfg: EditorConfig) -> Path:
    return cfg.storage_root / "llm_cache"


def _calls_log_path(cfg: EditorConfig) -> Path:
    return cfg.storage_root / "logs" / "llm_calls.jsonl"


def estimate_flux_neurons(width: int = 1024, height: int = 1024, steps: int = 4) -> float:
    """
    Cloudflare Workers AI official pricing for @cf/black-forest-labs/flux-1-schnell:
    4.80 neurons per 512x512 tile + 9.60 neurons per step, sized by larger dimension.
    """
    larger_dim = max(512, int(max(width, height)))
    tiles_per_axis = math.ceil(larger_dim / 512.0)
    tiles = tiles_per_axis * tiles_per_axis
    return round(tiles * 4.80 + max(1, int(steps)) * 9.60, 2)


def sanitize_flux_prompt(prompt: str) -> str:
    """Enforce zero text, logos, real people, brand names, or close-up hands in image prompts."""
    clean = re.sub(r"\b(logo|brand\s*name|watermark|celebrity|real\s*person|close[- ]?up\s*hands?)\b", "", prompt, flags=re.IGNORECASE)
    clean = re.sub(r"\s+", " ", clean).strip(" ,.")
    suffix = "abstract visual composition, no text, no typography, no logos, no real people, no brand names, no hands in close-up"
    return f"{clean}, {suffix}" if clean else suffix


def _empty_usage_payload(today: str, caps: dict[str, int]) -> dict[str, Any]:
    return {
        "date": today,
        "caps": caps,
        "counts": {p: 0 for p in PROVIDER_ENV_VARS},
        "success": {p: 0 for p in PROVIDER_ENV_VARS},
        "failed": {p: 0 for p in PROVIDER_ENV_VARS},
        "failed_by_reason": {p: {} for p in PROVIDER_ENV_VARS},
        "disabled_providers": {},
        "cache_hits": 0,
        "cloudflare_neurons_today": 0.0,
        "cloudflare_neuron_cap": CLOUDFLARE_IMAGE_NEURON_CAP,
        "cloudflare_text_neurons_today": 0.0,
        "cloudflare_text_neuron_cap": CLOUDFLARE_TEXT_NEURON_CAP,
    }


def load_usage(cfg: EditorConfig) -> dict[str, Any]:
    """Load persisted daily usage counters, resetting cleanly on new UTC day."""
    today = _today_utc()
    allowlist = load_allowlist()
    caps = dict(DEFAULT_DAILY_CAPS)
    caps.update({k: int(v) for k, v in (allowlist.get("daily_caps") or {}).items()})

    path = _usage_path(cfg)
    with _STATE_LOCK:
        data: dict[str, Any] = {}
        if path.is_file():
            try:
                data = json.loads(path.read_text(encoding="utf-8"))
            except Exception:
                data = {}
        if data.get("date") != today:
            data = _empty_usage_payload(today, caps)
            atomic_write_text(path, json.dumps(data, indent=2))
        else:
            data.setdefault("caps", caps)
            data.setdefault("counts", {})
            data.setdefault("success", {})
            data.setdefault("failed", {})
            data.setdefault("failed_by_reason", {})
            data.setdefault("disabled_providers", {})
            for p in PROVIDER_ENV_VARS:
                data["counts"].setdefault(p, 0)
                data["success"].setdefault(p, 0)
                data["failed"].setdefault(p, 0)
                if not isinstance(data["failed_by_reason"].get(p), dict):
                    data["failed_by_reason"][p] = {}
            data.setdefault("cache_hits", 0)
            data.setdefault("cloudflare_neurons_today", 0.0)
            data.setdefault("cloudflare_neuron_cap", CLOUDFLARE_IMAGE_NEURON_CAP)
            data.setdefault("cloudflare_text_neurons_today", 0.0)
            data.setdefault("cloudflare_text_neuron_cap", CLOUDFLARE_TEXT_NEURON_CAP)
        return data


def _has_quota_headroom(
    provider: str,
    cfg: EditorConfig,
    *,
    cf_neurons: float = 0.0,
    cf_bucket: str = "image",
) -> tuple[bool, dict[str, Any]]:
    """Read-only check whether daily call & Cloudflare neuron caps permit another call."""
    today = _today_utc()
    allowlist = load_allowlist()
    caps = dict(DEFAULT_DAILY_CAPS)
    caps.update({k: int(v) for k, v in (allowlist.get("daily_caps") or {}).items()})

    path = _usage_path(cfg)
    with _STATE_LOCK:
        data: dict[str, Any] = {}
        if path.is_file():
            try:
                data = json.loads(path.read_text(encoding="utf-8"))
            except Exception:
                data = {}
        if data.get("date") != today:
            data = _empty_usage_payload(today, caps)
        cap = int((data.get("caps") or caps).get(provider, caps.get(provider, 100)))
        used = max(
            int((data.get("counts") or {}).get(provider, 0)),
            int((data.get("success") or {}).get(provider, 0)) + int((data.get("failed") or {}).get(provider, 0)),
        )
        if used >= cap:
            return False, data
        if provider == "cloudflare" and cf_neurons > 0.0:
            if cf_bucket == "text":
                t_used = float(data.get("cloudflare_text_neurons_today", 0.0))
                t_cap = float(data.get("cloudflare_text_neuron_cap", CLOUDFLARE_TEXT_NEURON_CAP))
                if t_used + cf_neurons > t_cap:
                    return False, data
            else:
                i_used = float(data.get("cloudflare_neurons_today", 0.0))
                i_cap = float(data.get("cloudflare_neuron_cap", CLOUDFLARE_IMAGE_NEURON_CAP))
                if i_used + cf_neurons > i_cap:
                    return False, data
        return True, data


def _reserve_quota(
    provider: str,
    cfg: EditorConfig,
    *,
    cf_neurons: float = 0.0,
    cf_bucket: str = "image",
) -> tuple[bool, dict[str, Any]]:
    """Atomically increment daily counter/neurons (resets at 00:00 UTC)."""
    today = _today_utc()
    allowlist = load_allowlist()
    caps = dict(DEFAULT_DAILY_CAPS)
    caps.update({k: int(v) for k, v in (allowlist.get("daily_caps") or {}).items()})

    path = _usage_path(cfg)
    with _STATE_LOCK:
        data: dict[str, Any] = {}
        if path.is_file():
            try:
                data = json.loads(path.read_text(encoding="utf-8"))
            except Exception:
                data = {}
        if data.get("date") != today:
            data = _empty_usage_payload(today, caps)
        cap = int((data.get("caps") or caps).get(provider, caps.get(provider, 100)))
        used = max(
            int((data.get("counts") or {}).get(provider, 0)),
            int((data.get("success") or {}).get(provider, 0)) + int((data.get("failed") or {}).get(provider, 0)),
        )
        if used >= cap:
            return False, data
        if provider == "cloudflare" and cf_neurons > 0.0:
            if cf_bucket == "text":
                t_used = float(data.get("cloudflare_text_neurons_today", 0.0))
                t_cap = float(data.get("cloudflare_text_neuron_cap", CLOUDFLARE_TEXT_NEURON_CAP))
                if t_used + cf_neurons > t_cap:
                    return False, data
                data["cloudflare_text_neurons_today"] = round(t_used + cf_neurons, 2)
            else:
                i_used = float(data.get("cloudflare_neurons_today", 0.0))
                i_cap = float(data.get("cloudflare_neuron_cap", CLOUDFLARE_IMAGE_NEURON_CAP))
                if i_used + cf_neurons > i_cap:
                    return False, data
                data["cloudflare_neurons_today"] = round(i_used + cf_neurons, 2)
        data.setdefault("counts", {})[provider] = used + 1
        atomic_write_text(path, json.dumps(data, indent=2))
        return True, data


def _record_outcome(provider: str, ok: bool, cfg: EditorConfig, *, cache_hit: bool = False, reason: str = "") -> None:
    path = _usage_path(cfg)
    today = _today_utc()
    allowlist = load_allowlist()
    caps = dict(DEFAULT_DAILY_CAPS)
    caps.update({k: int(v) for k, v in (allowlist.get("daily_caps") or {}).items()})
    with _STATE_LOCK:
        data = {}
        if path.is_file():
            try:
                data = json.loads(path.read_text(encoding="utf-8"))
            except Exception:
                data = {}
        if data.get("date") != today:
            data = _empty_usage_payload(today, caps)
        data.setdefault("success", {})
        data.setdefault("failed", {})
        data.setdefault("failed_by_reason", {})
        data.setdefault("disabled_providers", {})
        data.setdefault("counts", {})
        if not isinstance(data["failed_by_reason"].get(provider), dict):
            data["failed_by_reason"][provider] = {}
        if cache_hit:
            data["cache_hits"] = int(data.get("cache_hits", 0)) + 1
        elif ok:
            data["success"][provider] = int(data["success"].get(provider, 0)) + 1
        else:
            data["failed"][provider] = int(data["failed"].get(provider, 0)) + 1
            short_rsn = (reason or "unknown").split("\n", 1)[0][:80]
            data["failed_by_reason"][provider][short_rsn] = int(data["failed_by_reason"][provider].get(short_rsn, 0)) + 1
        for p in set(PROVIDER_ENV_VARS) | set(data["success"]) | set(data["failed"]):
            data["counts"][p] = int(data["success"].get(p, 0)) + int(data["failed"].get(p, 0))
        atomic_write_text(path, json.dumps(data, indent=2))


def _load_persisted_disabled(cfg: EditorConfig | None = None) -> dict[str, dict[str, str]]:
    eff_cfg = cfg or load_config()
    path = _usage_path(eff_cfg)
    if not path.is_file():
        return {}
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        dp = data.get("disabled_providers")
        return {str(k): v for k, v in dp.items() if isinstance(v, dict)} if isinstance(dp, dict) else {}
    except Exception:
        return {}


def _save_persisted_disabled(provider: str, info: dict[str, str] | None, cfg: EditorConfig | None = None) -> None:
    eff_cfg = cfg or load_config()
    path = _usage_path(eff_cfg)
    data = load_usage(eff_cfg)
    dp = dict(data.get("disabled_providers") or {})
    if info is None:
        dp.pop(provider, None)
    else:
        dp[provider] = info
    data["disabled_providers"] = dp
    atomic_write_text(path, json.dumps(data, indent=2))


def _is_circuit_open(provider: str, cfg: EditorConfig | None = None) -> bool:
    persisted = _load_persisted_disabled(cfg)
    with _STATE_LOCK:
        if provider in _DISABLED_PROVIDERS or provider in persisted:
            _CIRCUIT_STATE[provider] = "disabled"
            if provider in persisted and provider not in _DISABLED_PROVIDERS:
                _DISABLED_PROVIDERS[provider] = str(persisted[provider].get("reason") or "auto-disabled")
            return True
        until = _CIRCUIT_UNTIL.get(provider, 0.0)
        if until <= 0.0:
            return False
        if time.monotonic() >= until:
            _CIRCUIT_UNTIL[provider] = 0.0
            _CONSECUTIVE_FAILS[provider] = 0
            _CIRCUIT_STATE[provider] = "half_open"
            return False
        _CIRCUIT_STATE[provider] = "open"
        return True


def _record_circuit_event(
    provider: str,
    status_code: int | None,
    ok: bool,
    *,
    reason: str = "",
    cfg: EditorConfig | None = None,
) -> None:
    should_persist: dict[str, str] | None = None
    clear_persist = False
    with _STATE_LOCK:
        if ok:
            _CONSECUTIVE_FAILS[provider] = 0
            _CIRCUIT_UNTIL[provider] = 0.0
            _CIRCUIT_STATE[provider] = "closed"
            _DISABLED_PROVIDERS.pop(provider, None)
            clear_persist = True
        else:
            fails = _CONSECUTIVE_FAILS.get(provider, 0) + 1
            _CONSECUTIVE_FAILS[provider] = fails
            if fails >= PROVIDER_AUTO_DISABLE_FAILS:
                rsn = reason or f"{fails} consecutive failures"
                _DISABLED_PROVIDERS[provider] = rsn
                _CIRCUIT_STATE[provider] = "disabled"
                should_persist = {"reason": rsn[:180], "since": _now_iso()}
            elif status_code is not None and (status_code == 429 or 500 <= status_code < 600):
                if _CIRCUIT_STATE.get(provider) == "half_open":
                    _CIRCUIT_STATE[provider] = "open"
                    _CIRCUIT_UNTIL[provider] = time.monotonic() + CIRCUIT_BREAKER_SEC
                elif fails >= 2:
                    _CIRCUIT_STATE[provider] = "open"
                    _CIRCUIT_UNTIL[provider] = time.monotonic() + CIRCUIT_BREAKER_SEC
    if clear_persist:
        try:
            _save_persisted_disabled(provider, None, cfg)
        except Exception:
            pass
    elif should_persist is not None:
        try:
            _save_persisted_disabled(provider, should_persist, cfg)
        except Exception:
            pass


def reset_circuit_breakers(provider: str | None = None, cfg: EditorConfig | None = None) -> dict[str, Any]:
    """Clear circuit breakers and auto-disabled state (for one provider or all)."""
    with _STATE_LOCK:
        if provider:
            _CIRCUIT_UNTIL.pop(provider, None)
            _CIRCUIT_STATE.pop(provider, None)
            _CONSECUTIVE_FAILS.pop(provider, None)
            _DISABLED_PROVIDERS.pop(provider, None)
        else:
            _CIRCUIT_UNTIL.clear()
            _CIRCUIT_STATE.clear()
            _CONSECUTIVE_FAILS.clear()
            _DISABLED_PROVIDERS.clear()
    try:
        eff_cfg = cfg or load_config()
        data = load_usage(eff_cfg)
        dp = dict(data.get("disabled_providers") or {})
        if provider:
            dp.pop(provider, None)
        else:
            dp.clear()
        data["disabled_providers"] = dp
        atomic_write_text(_usage_path(eff_cfg), json.dumps(data, indent=2))
    except Exception:
        pass
    return {"reset": provider or "all", "breakers": get_circuit_status(provider, cfg=cfg)}


def estimate_calls_needed(
    *,
    seats_count: int = 10,
    broll_count: int = 6,
    cards_count: int = 7,
    lite: bool = False,
) -> dict[str, int]:
    """Estimate LLM calls needed for council + judges in full vs lite/batched mode."""
    if lite:
        text_calls = 3
        vision_calls = 1 if broll_count > 0 else 0
    else:
        text_calls = max(1, seats_count) + 2 + (1 if cards_count > 0 else 0)
        vision_calls = 1 if broll_count > 0 else 0
    return {"text": text_calls, "vision": vision_calls, "total": text_calls + vision_calls}


def check_call_budget(
    cfg: EditorConfig | None = None,
    *,
    seats_count: int = 10,
    broll_count: int = 6,
    cards_count: int = 7,
    lite: bool = False,
) -> dict[str, Any]:
    """Preflight check comparing estimated call volume against remaining daily budget per provider."""
    cfg = cfg or load_config()
    needed = estimate_calls_needed(seats_count=seats_count, broll_count=broll_count, cards_count=cards_count, lite=lite)
    usage = load_usage(cfg)
    caps = usage.get("caps") or DEFAULT_DAILY_CAPS
    succ = usage.get("success") or {}
    fail = usage.get("failed") or {}

    remaining: dict[str, int] = {}
    for p in PROVIDER_ENV_VARS:
        cap = int(caps.get(p, DEFAULT_DAILY_CAPS.get(p, 100)))
        used = int(succ.get(p, 0)) + int(fail.get(p, 0))
        remaining[p] = max(0, cap - used)

    pf = preflight_llm_check(cfg)
    avail = set(pf.get("available_providers") or [])
    text_provs = {c["provider"] for r in ("text_heavy", "text_fast") for c in (pf.get("role_candidates", {}).get(r) or [])} & avail
    vis_provs = {c["provider"] for c in (pf.get("role_candidates", {}).get("vision") or [])} & avail
    text_rem = sum(remaining.get(p, 0) for p in text_provs)
    vis_rem = sum(remaining.get(p, 0) for p in vis_provs)

    ok_budget = (text_rem >= needed["text"]) and (vis_rem >= needed["vision"])
    msg = "ok"
    if not ok_budget:
        msg = (
            f"Insufficient daily LLM budget: need {needed['text']} text + {needed['vision']} vision calls, "
            f"remaining text={text_rem}, vision={vis_rem} (per-provider={remaining})."
            + ("" if lite else " Re-run with --lite to reduce calls via batched council/judges.")
        )
    return {
        "ok": ok_budget,
        "lite": lite,
        "needed": needed,
        "remaining_by_provider": remaining,
        "text_remaining": text_rem,
        "vision_remaining": vis_rem,
        "suggest_lite": (not lite) and (not ok_budget),
        "message": msg,
    }


def get_circuit_status(provider: str | None = None, cfg: EditorConfig | None = None) -> dict[str, dict[str, Any]]:
    """Return per-provider breaker state (`closed|open|half_open|disabled`), consecutive fails, and `time_to_reset_sec`."""
    now = time.monotonic()
    provs = [provider] if provider else list(PROVIDER_ENV_VARS.keys())
    persisted = _load_persisted_disabled(cfg)
    out: dict[str, dict[str, Any]] = {}
    with _STATE_LOCK:
        for p in provs:
            if p in _DISABLED_PROVIDERS or p in persisted:
                p_info = persisted.get(p) or {}
                out[p] = {
                    "state": "disabled",
                    "consecutive_fails": int(_CONSECUTIVE_FAILS.get(p, PROVIDER_AUTO_DISABLE_FAILS if p in persisted else 0)),
                    "time_to_reset_sec": 0.0,
                    "reason": str(_DISABLED_PROVIDERS.get(p) or p_info.get("reason") or "auto-disabled"),
                    "since": str(p_info.get("since") or ""),
                }
                continue
            until = _CIRCUIT_UNTIL.get(p, 0.0)
            if until > now:
                st = "open"
                rem = round(until - now, 1)
            elif until > 0.0:
                _CIRCUIT_UNTIL[p] = 0.0
                _CONSECUTIVE_FAILS[p] = 0
                _CIRCUIT_STATE[p] = "half_open"
                st = "half_open"
                rem = 0.0
            else:
                st = _CIRCUIT_STATE.get(p, "closed")
                rem = 0.0
            out[p] = {
                "state": st,
                "consecutive_fails": int(_CONSECUTIVE_FAILS.get(p, 0)),
                "time_to_reset_sec": rem,
            }
    return out


def get_effective_provider_order(role: str = "text_heavy") -> list[str]:
    """Return configurable provider order (NVIDIA NIM -> Groq -> Mistral -> Cloudflare -> OpenRouter -> Gemini for text)."""
    env_ord = os.environ.get("VIDEO_EDITOR_TEXT_PROVIDER_ORDER", "").strip()
    if role != "vision" and env_ord:
        return [p.strip().lower() for p in env_ord.split(",") if p.strip()]
    try:
        al = load_allowlist()
        po = al.get("provider_order") if isinstance(al.get("provider_order"), dict) else {}
        key = "vision" if role == "vision" else "text"
        if isinstance(po.get(key), list) and po[key]:
            return [str(p).strip().lower() for p in po[key] if str(p).strip()]
    except Exception:
        pass
    return list(DEFAULT_VISION_PROVIDER_ORDER if role == "vision" else DEFAULT_TEXT_PROVIDER_ORDER)


def get_failures_by_reason(cfg: EditorConfig) -> dict[str, dict[str, int]]:
    """Aggregate logged failure counts per provider & reason from `llm_calls.jsonl`."""
    out: dict[str, dict[str, int]] = {p: {} for p in PROVIDER_ENV_VARS}
    log_p = _calls_log_path(cfg)
    if not log_p.is_file():
        return out
    try:
        for line in log_p.read_text(encoding="utf-8", errors="ignore").splitlines():
            if not line.strip():
                continue
            d = json.loads(line)
            if not isinstance(d, dict) or d.get("success"):
                continue
            prov = str(d.get("provider") or "").lower()
            if prov not in out:
                continue
            rsn = str(d.get("reason") or "unknown").split("\n", 1)[0][:80]
            out[prov][rsn] = int(out[prov].get(rsn, 0)) + 1
    except Exception:
        pass
    return out


def verify_groq_models(cfg: EditorConfig, *, force: bool = False) -> dict[str, Any]:
    """Verify allowlisted Groq model IDs against Groq's /openai/v1/models list (24h cached)."""
    cache_p = cfg.storage_root / "groq_models_cache.json"
    allowlist = load_allowlist()
    groq_configured = sorted({
        str(e["model"])
        for cl in (allowlist.get("roles") or {}).values()
        for e in (cl if isinstance(cl, list) else [])
        if isinstance(e, dict) and str(e.get("provider") or "").lower() == "groq"
    })
    if not force and cache_p.is_file():
        try:
            c = json.loads(cache_p.read_text(encoding="utf-8"))
            if time.time() - float(c.get("ts", 0)) < PING_CACHE_TTL_SEC:
                return c
        except Exception:
            pass
    keys = _get_provider_keys("groq", cfg)
    if not keys or _is_local_only():
        return {"checked": False, "configured": groq_configured, "retired": [], "reason": "no_key_or_local_only"}
    try:
        ssl_ctx = _build_ssl_context()
        with httpx.Client(timeout=12.0, verify=ssl_ctx, follow_redirects=True) as client:
            resp = client.get("https://api.groq.com/openai/v1/models", headers={"Authorization": f"Bearer {keys[0]}"})
        if resp.status_code == 200:
            live_ids = {str(m.get("id") or "") for m in (resp.json().get("data") or []) if isinstance(m, dict)}
            retired = [m for m in groq_configured if m not in live_ids]
            res = {"checked": True, "ts": time.time(), "configured": groq_configured, "live_count": len(live_ids), "retired": retired}
            atomic_write_text(cache_p, json.dumps(res, indent=2))
            return res
    except Exception as exc:
        return {"checked": False, "configured": groq_configured, "retired": [], "reason": redact_secrets(str(exc), cfg)}
    return {"checked": False, "configured": groq_configured, "retired": [], "reason": "http_error"}


def check_openrouter_key_status(cfg: EditorConfig) -> dict[str, Any]:
    """Query GET /api/v1/key for OpenRouter free_model_daily_requests and credit status."""
    keys = _get_provider_keys("openrouter", cfg)
    if not keys or _is_local_only():
        return {"checked": False, "reason": "no_key_or_local_only"}
    try:
        ssl_ctx = _build_ssl_context()
        with httpx.Client(timeout=12.0, verify=ssl_ctx, follow_redirects=True) as client:
            resp = client.get("https://openrouter.ai/api/v1/key", headers={"Authorization": f"Bearer {keys[0]}"})
        if resp.status_code == 200:
            d = resp.json().get("data") if isinstance(resp.json(), dict) else {}
            if not isinstance(d, dict):
                d = {}
            return {
                "checked": True,
                "is_free_tier": d.get("is_free_tier"),
                "limit": d.get("limit"),
                "limit_remaining": d.get("limit_remaining"),
                "usage": d.get("usage"),
                "free_model_daily_requests": d.get("free_model_daily_requests", d.get("limit_remaining")),
            }
        return {"checked": False, "status": resp.status_code}
    except Exception as exc:
        return {"checked": False, "reason": redact_secrets(str(exc), cfg)}


def check_cloudflare_readiness(cfg: EditorConfig) -> dict[str, Any]:
    """Startup check for CLOUDFLARE_ACCOUNT_ID and license-gated Workers AI models."""
    acct = (cfg.cloudflare_account_id or os.environ.get("CLOUDFLARE_ACCOUNT_ID", "")).strip()
    tok = bool(_get_provider_keys("cloudflare", cfg))
    gated = {m: "403 Model Agreement required on Cloudflare Workers AI" for m in sorted(CLOUDFLARE_LICENSE_GATED_MODELS)}
    return {
        "has_token": tok,
        "has_account_id": bool(acct),
        "ready": tok and bool(acct),
        "license_gated_models": gated,
    }


def preflight_llm_check(
    cfg: EditorConfig | None = None,
    *,
    roles: tuple[str, ...] = ("text_heavy", "text_fast", "vision"),
    sensitive_client: bool = False,
    check_remote: bool = False,
) -> dict[str, Any]:
    """
    Check per-provider keys, circuit breakers, daily budget, failures_by_reason, and role candidates.
    """
    cfg = cfg or load_config()
    breakers = get_circuit_status(cfg=cfg)
    usage = load_usage(cfg)
    caps = usage.get("caps") or DEFAULT_DAILY_CAPS
    succ = usage.get("success") or {}
    fail = usage.get("failed") or {}
    failures_by_reason = get_failures_by_reason(cfg)
    effective_text_order = get_effective_provider_order("text_heavy")

    remaining_budget: dict[str, int] = {}
    for p in PROVIDER_ENV_VARS:
        cap = int(caps.get(p, DEFAULT_DAILY_CAPS.get(p, 100)))
        used = int(succ.get(p, 0)) + int(fail.get(p, 0))
        remaining_budget[p] = max(0, cap - used)

    if _is_local_only():
        return {
            "ok": False,
            "reason": "local_only",
            "available_providers": [],
            "unavailable": {"all": "LOCAL_ONLY=1"},
            "breakers": breakers,
            "remaining_budget": remaining_budget,
            "failures_by_reason": failures_by_reason,
            "reset_time": "00:00 UTC (05:30 IST)",
            "effective_text_order": effective_text_order,
            "role_candidates": {r: [] for r in roles},
            "min_reset_sec": 0.0,
        }

    configured: dict[str, bool] = {}
    for prov in PROVIDER_ENV_VARS:
        has_key = bool(_get_provider_keys(prov, cfg))
        if prov == "cloudflare":
            has_key = has_key and bool((cfg.cloudflare_account_id or os.environ.get("CLOUDFLARE_ACCOUNT_ID", "")).strip())
        configured[prov] = has_key

    available_provs: list[str] = []
    unavailable: dict[str, str] = {}
    reset_times: list[float] = []
    for prov, has_key in configured.items():
        br = breakers.get(prov, {"state": "closed", "time_to_reset_sec": 0.0})
        if sensitive_client and prov in SENSITIVE_CLIENT_BLOCKED_PROVIDERS:
            unavailable[prov] = "skipped (sensitive_client=true)"
        elif not has_key:
            unavailable[prov] = "missing_api_key" if prov != "cloudflare" else "missing_api_key_or_cloudflare_account_id"
        elif br["state"] == "disabled":
            unavailable[prov] = f"disabled ({br.get('reason', 'consecutive failures')})"
        elif br["state"] == "open":
            rem = float(br["time_to_reset_sec"])
            reset_times.append(rem)
            unavailable[prov] = f"circuit_open (resets in {rem:.0f}s)"
        elif remaining_budget.get(prov, 0) <= 0:
            unavailable[prov] = "daily_quota_exhausted (resets 00:00 UTC / 05:30 IST)"
        else:
            available_provs.append(prov)

    role_cands: dict[str, list[dict[str, str]]] = {}
    for r in roles:
        cands = [c for c in get_role_candidates(r, cfg, sensitive_client=sensitive_client) if c["provider"] in available_provs]
        role_cands[r] = cands

    usable_provs = sorted({c["provider"] for cl in role_cands.values() for c in cl})
    out: dict[str, Any] = {
        "ok": len(usable_provs) > 0,
        "reason": "ok" if usable_provs else ("circuit_open" if reset_times else "no_configured_providers"),
        "sensitive_client": sensitive_client,
        "effective_text_order": effective_text_order,
        "available_providers": usable_provs,
        "unavailable": unavailable,
        "breakers": breakers,
        "remaining_budget": remaining_budget,
        "failures_by_reason": failures_by_reason,
        "reset_time": "00:00 UTC (05:30 IST)",
        "role_candidates": role_cands,
        "min_reset_sec": min(reset_times) if reset_times else 0.0,
        "cloudflare": check_cloudflare_readiness(cfg),
    }
    if check_remote:
        out["groq_models"] = verify_groq_models(cfg)
        out["nvidia_models"] = verify_nvidia_models(cfg)
        out["openrouter_key"] = check_openrouter_key_status(cfg)
    return out


def wait_for_llm(
    cfg: EditorConfig | None = None,
    *,
    roles: tuple[str, ...] = ("text_heavy", "text_fast", "vision"),
    timeout_sec: float = 630.0,
    poll_sec: float = 5.0,
) -> dict[str, Any]:
    """Wait for any open provider circuit breaker to reach half-open/closed up to `timeout_sec`."""
    cfg = cfg or load_config()
    deadline = time.monotonic() + max(0.0, float(timeout_sec))
    res = preflight_llm_check(cfg, roles=roles)
    while not res["ok"] and res.get("min_reset_sec", 0.0) > 0.0:
        rem = deadline - time.monotonic()
        if rem <= 0.0:
            break
        sleep_s = min(rem, max(0.1, float(poll_sec)), float(res["min_reset_sec"]) + 0.05)
        time.sleep(sleep_s)
        res = preflight_llm_check(cfg, roles=roles)
    return res


def _log_call(
    cfg: EditorConfig,
    *,
    provider: str,
    model: str,
    role: str,
    latency_ms: float,
    cache_hit: bool,
    success: bool,
    reason: str = "",
    prompt: str = "",
) -> None:
    log_path = _calls_log_path(cfg)
    log_path.parent.mkdir(parents=True, exist_ok=True)
    entry: dict[str, Any] = {
        "ts": _now_iso(),
        "provider": provider,
        "model": model,
        "role": role,
        "latency_ms": round(latency_ms, 2),
        "cache_hit": cache_hit,
        "success": success,
        "reason": redact_secrets(reason, cfg),
    }
    if _log_prompts_enabled() and prompt:
        entry["prompt"] = redact_secrets(prompt, cfg)
    with _STATE_LOCK:
        with log_path.open("a", encoding="utf-8") as fh:
            fh.write(json.dumps(entry) + "\n")


def compute_cache_key(model: str, prompt: str, image_hashes: list[str] | None = None, extra: str = "") -> str:
    h = hashlib.sha256()
    h.update(model.encode("utf-8"))
    h.update(b"\x00")
    h.update(prompt.encode("utf-8"))
    for ih in image_hashes or []:
        h.update(b"\x00")
        h.update(ih.encode("utf-8"))
    if extra:
        h.update(b"\x00")
        h.update(extra.encode("utf-8"))
    return h.hexdigest()


def _read_cache(cache_key: str, cfg: EditorConfig) -> dict[str, Any] | None:
    p = _cache_dir(cfg) / f"{cache_key}.json"
    if not p.is_file():
        return None
    try:
        data = json.loads(p.read_text(encoding="utf-8"))
        if isinstance(data, dict) and data.get("ok"):
            return data
    except Exception:
        return None
    return None


def _write_cache(cache_key: str, payload: dict[str, Any], cfg: EditorConfig) -> None:
    p = _cache_dir(cfg) / f"{cache_key}.json"
    atomic_write_text(p, json.dumps(payload, indent=2))


def _load_health(cfg: EditorConfig) -> dict[str, Any]:
    p = _health_path(cfg)
    if not p.is_file():
        return {}
    try:
        return json.loads(p.read_text(encoding="utf-8"))
    except Exception:
        return {}


def _detect_paid_only(status_code: int, body_text: str) -> bool:
    low = body_text.lower()
    if status_code == 402:
        return True
    paid_markers = (
        "limit: 0",
        "\"quota_value\": \"0\"",
        "quota_value: 0",
        "not available on the free",
        "free tier is not available",
        "enable billing",
        "requires billing",
        "billing account",
        "insufficient credits",
        "payment required",
        "spend limit",
        "workers paid",
        "upgrade to paid",
        "exceeded free allocation",
    )
    if any(m in low for m in paid_markers):
        return True
    if status_code in {400, 403, 404} and any(m in low for m in ("not found", "not supported", "does not exist", "permission denied")):
        return True
    return False


def is_role_healthy(role: str, cfg: EditorConfig | None = None) -> bool:
    """Return True only when model_health.json confirms at least one healthy non-paid model for `role`."""
    cfg = cfg or load_config()
    health = _load_health(cfg)
    models = health.get("models") or {}
    allowlist = load_allowlist()
    for ent in (allowlist.get("roles") or {}).get(role, []):
        prov = str(ent.get("provider") or "").strip().lower()
        mod = str(ent.get("model") or "").strip()
        ok_al, _ = validate_model_choice(prov, mod, allowlist)
        if not ok_al:
            continue
        info = models.get(f"{prov}:{mod}")
        if isinstance(info, dict) and info.get("ok") is True and not info.get("paid_only"):
            return True
    return False


def get_role_candidates(
    role: str,
    cfg: EditorConfig | None = None,
    *,
    sensitive_client: bool = False,
) -> list[dict[str, str]]:
    """
    Return ordered candidates for `role`:
    - Ordered by configured provider_order (NVIDIA NIM -> Groq -> Mistral -> Cloudflare -> OpenRouter -> Gemini for text; Gemini first for vision)
    - Skips paid_only, Cloudflare license-gated models, and `sensitive_client`-blocked providers
    - Rotates across multiple Groq models per call so per-model limits are spread cleanly.
    """
    global _GROQ_ROTATION_IDX
    cfg = cfg or load_config()
    allowlist = load_allowlist()
    raw_list = list((allowlist.get("roles") or {}).get(role, []))
    health = _load_health(cfg).get("models", {})
    p_order = get_effective_provider_order(role)
    p_rank = {p: i for i, p in enumerate(p_order)}

    buckets: list[tuple[int, int, int, dict[str, str]]] = []
    for idx_e, ent in enumerate(raw_list):
        prov = str(ent["provider"]).strip().lower()
        mod = str(ent["model"]).strip()
        if sensitive_client and prov in SENSITIVE_CLIENT_BLOCKED_PROVIDERS:
            continue
        if prov == "cloudflare" and mod in CLOUDFLARE_LICENSE_GATED_MODELS:
            continue
        ok_al, _ = validate_model_choice(prov, mod, allowlist)
        if not ok_al:
            continue
        key = f"{prov}:{mod}"
        h_info = health.get(key)
        h_rank = 1
        if isinstance(h_info, dict):
            if h_info.get("paid_only"):
                continue
            if h_info.get("ok") is True:
                h_rank = 0
            elif h_info.get("ok") is False:
                h_rank = 2
        buckets.append((p_rank.get(prov, 99), h_rank, idx_e, {"provider": prov, "model": mod}))

    buckets.sort(key=lambda x: (x[0], x[1], x[2]))
    ordered = [b[3] for b in buckets]

    # Rotate Groq models across calls (per-model rate limits)
    groq_idxs = [i for i, c in enumerate(ordered) if c["provider"] == "groq"]
    if len(groq_idxs) > 1:
        with _STATE_LOCK:
            shift = _GROQ_ROTATION_IDX % len(groq_idxs)
            _GROQ_ROTATION_IDX += 1
        if shift:
            groq_items = [ordered[i] for i in groq_idxs]
            rotated = groq_items[shift:] + groq_items[:shift]
            for pos, item in zip(groq_idxs, rotated, strict=False):
                ordered[pos] = item

    return ordered


def _retry_after_sec(resp: httpx.Response, attempt: int) -> float:
    ra = resp.headers.get("Retry-After", "").strip()
    if ra:
        try:
            return min(30.0, max(0.2, float(ra)))
        except ValueError:
            pass  # Non-numeric Retry-After header; use exponential backoff
    base = 0.75 * (2 ** attempt)
    jitter = random.uniform(0.0, 0.35)
    return min(15.0, base + jitter)


def _post_with_retries(
    provider: str,
    url: str,
    *,
    headers: dict[str, str],
    json_body: dict[str, Any] | None = None,
    files: Any = None,
    data: Any = None,
    timeout_sec: float = 45.0,
    max_retries: int = MAX_RETRIES,
    cfg: EditorConfig,
) -> tuple[bool, int, dict[str, Any] | str, str]:
    """Execute HTTP POST inside provider lock with max 3 retries, Retry-After, and circuit breaker."""
    lock = _PROVIDER_LOCKS[provider]
    ssl_ctx = _build_ssl_context()
    last_status = 0
    last_err = "unknown_error"

    with lock:
        for attempt in range(max_retries + 1):
            if attempt > 0:
                reserved, _ = _reserve_quota(provider, cfg)
                if not reserved:
                    return False, 429, "", "quota"
            try:
                with httpx.Client(timeout=timeout_sec, verify=ssl_ctx, follow_redirects=True) as client:
                    resp = client.post(url, headers=headers, json=json_body, files=files, data=data)
                last_status = resp.status_code
                if 200 <= resp.status_code < 300:
                    _record_circuit_event(provider, resp.status_code, True, cfg=cfg)
                    return True, resp.status_code, resp.json(), "ok"

                body_safe = redact_secrets(resp.text[:500], cfg)
                if _detect_paid_only(resp.status_code, body_safe):
                    return False, resp.status_code, body_safe, "paid_only"

                last_err = f"http_{resp.status_code}: {body_safe[:180]}"
                if resp.status_code == 429 or 500 <= resp.status_code < 600:
                    if attempt < max_retries:
                        time.sleep(_retry_after_sec(resp, attempt))
                        continue
                    _record_circuit_event(provider, resp.status_code, False, reason=last_err, cfg=cfg)
                    return False, resp.status_code, body_safe, last_err

                _record_circuit_event(provider, resp.status_code, False, reason=last_err, cfg=cfg)
                return False, resp.status_code, body_safe, last_err
            except httpx.HTTPError as exc:
                last_err = redact_secrets(f"network_error: {exc}", cfg)
                if attempt < max_retries:
                    time.sleep(min(8.0, 0.6 * (2 ** attempt) + random.uniform(0.0, 0.25)))
                    continue
                _record_circuit_event(provider, 503, False, reason=last_err, cfg=cfg)
                return False, last_status, "", last_err
            except Exception as exc:
                return False, last_status, "", redact_secrets(f"error: {exc}", cfg)

    return False, last_status, "", last_err


def _post_across_keys(
    provider: str,
    url: str,
    *,
    keys: list[str],
    header_builder: Any,
    json_body: dict[str, Any] | None = None,
    files: Any = None,
    data: Any = None,
    timeout_sec: float = 45.0,
    max_retries: int = MAX_RETRIES,
    cfg: EditorConfig,
) -> tuple[bool, int, dict[str, Any] | str, str]:
    """Try `keys` in order; rotate to next comma-separated key on 401/402/403/429."""
    last: tuple[bool, int, dict[str, Any] | str, str] = (False, 0, "", "missing_api_key")
    for idx, key in enumerate(keys):
        ok, status, body, reason = _post_with_retries(
            provider,
            url,
            headers=header_builder(key),
            json_body=json_body,
            files=files,
            data=data,
            timeout_sec=timeout_sec,
            max_retries=max_retries,
            cfg=cfg,
        )
        last = (ok, status, body, reason)
        if ok or status not in {401, 402, 403, 429} or idx + 1 >= len(keys):
            return last
    return last


def _invoke_single_candidate(
    provider: str,
    model: str,
    role: str,
    *,
    prompt: str = "",
    system_prompt: str = "",
    image_paths: list[Path] | None = None,
    audio_path: Path | None = None,
    language: str | None = None,
    max_tokens: int = 1024,
    temperature: float = 0.2,
    max_retries: int = MAX_RETRIES,
    image_width: int = 576,
    image_height: int = 1024,
    flux_steps: int = 4,
    sensitive_client: bool = False,
    skip_cache: bool = False,
    cfg: EditorConfig,
) -> dict[str, Any]:
    """Execute one allowlisted model call without raising unhandled exceptions."""
    if sensitive_client and provider in SENSITIVE_CLIENT_BLOCKED_PROVIDERS:
        return {"ok": False, "reason": "skipped_sensitive_client", "provider": provider, "model": model}
    if provider == "cloudflare" and model in CLOUDFLARE_LICENSE_GATED_MODELS:
        return {"ok": False, "reason": "license_gated_model_agreement_required", "provider": provider, "model": model}

    allowed, allow_reason = validate_model_choice(provider, model)
    if not allowed:
        return {"ok": False, "reason": allow_reason, "provider": provider, "model": model}

    if _is_local_only():
        return {"ok": False, "reason": "local_only", "provider": provider, "model": model}

    if _is_circuit_open(provider, cfg):
        return {"ok": False, "reason": "circuit_open", "provider": provider, "model": model}

    all_keys = _get_provider_keys(provider, cfg)
    api_key = _pick_provider_key(provider, cfg)
    if not api_key:
        return {"ok": False, "reason": "missing_api_key", "provider": provider, "model": model}
    ordered_keys = [api_key] + [k for k in all_keys if k != api_key]

    img_paths = [Path(p) for p in (image_paths or []) if Path(p).is_file()]
    img_hashes: list[str] = []
    img_b64s: list[tuple[str, str]] = []
    for p in img_paths:
        raw_bytes = p.read_bytes()
        img_hashes.append(hashlib.sha256(raw_bytes).hexdigest())
        ext = p.suffix.lower().lstrip(".")
        mime = "image/png" if ext == "png" else ("image/webp" if ext == "webp" else "image/jpeg")
        img_b64s.append((mime, base64.b64encode(raw_bytes).decode("ascii")))

    extra_hash = ""
    if audio_path and Path(audio_path).is_file():
        extra_hash = f"audio:{hashlib.sha256(Path(audio_path).read_bytes()).hexdigest()}:lang={language or 'auto'}"

    cache_key = compute_cache_key(
        f"{provider}:{model}:{role}",
        f"{system_prompt}\n{prompt}",
        img_hashes,
        extra=extra_hash,
    )
    cached = None if skip_cache else _read_cache(cache_key, cfg)
    if cached is not None:
        _record_outcome(provider, True, cfg, cache_hit=True)
        _log_call(
            cfg,
            provider=provider,
            model=model,
            role=role,
            latency_ms=0.0,
            cache_hit=True,
            success=True,
            reason="cache_hit",
            prompt=prompt,
        )
        out = dict(cached)
        out["cache_hit"] = True
        return out

    if role == "stt" and (provider != "groq" or not audio_path or not Path(audio_path).is_file()):
        return {"ok": False, "reason": "invalid_stt_input", "provider": provider, "model": model}

    cf_neurons_req = 0.0
    cf_bucket = "image"
    cf_account_id = ""
    if provider == "cloudflare":
        if role == "image_gen":
            # FLUX.1-schnell outputs 1024x1024 (no width/height schema fields accepted)
            eff_w = 1024 if "flux-1-schnell" in model else image_width
            eff_h = 1024 if "flux-1-schnell" in model else image_height
            cf_neurons_req = estimate_flux_neurons(eff_w, eff_h, flux_steps)
            cf_bucket = "image"
        else:
            cf_neurons_req = 20.0
            cf_bucket = "text"

        # Validate/resolve account_id BEFORE charging any neurons or quota
        cf_account_id = (cfg.cloudflare_account_id or os.environ.get("CLOUDFLARE_ACCOUNT_ID", "")).strip()
        if not cf_account_id:
            acct_cache = cfg.storage_root / "cf_account.json"
            if acct_cache.is_file():
                try:
                    cf_account_id = str(json.loads(acct_cache.read_text(encoding="utf-8")).get("account_id") or "").strip()
                except Exception:
                    cf_account_id = ""
        if not cf_account_id:
            try:
                ssl_ctx = _build_ssl_context()
                with httpx.Client(timeout=15.0, verify=ssl_ctx, follow_redirects=True) as client:
                    acc_resp = client.get(
                        "https://api.cloudflare.com/client/v4/accounts",
                        headers={"Authorization": f"Bearer {api_key}"},
                    )
                if acc_resp.status_code == 200:
                    accts = acc_resp.json().get("result") or []
                    if accts:
                        cf_account_id = str(accts[0].get("id") or "").strip()
                        if cf_account_id:
                            atomic_write_text(cfg.storage_root / "cf_account.json", json.dumps({"account_id": cf_account_id}))
            except (OSError, ValueError, KeyError, json.JSONDecodeError):
                pass  # Cloudflare account lookup optional; fall back to env var
        if not cf_account_id:
            _log_call(
                cfg,
                provider=provider,
                model=model,
                role=role,
                latency_ms=0.0,
                cache_hit=False,
                success=False,
                reason="missing_cloudflare_account_id",
                prompt=prompt,
            )
            return {
                "ok": False,
                "provider": provider,
                "model": model,
                "role": role,
                "reason": "missing_cloudflare_account_id",
                "status": 400,
            }
        # Only check neuron headroom now; neurons are billed strictly AFTER request is sent and accepted
        has_headroom, _ = _has_quota_headroom(provider, cfg, cf_neurons=cf_neurons_req, cf_bucket=cf_bucket)
        if not has_headroom:
            _log_call(cfg, provider=provider, model=model, role=role, latency_ms=0.0, cache_hit=False, success=False, reason="quota", prompt=prompt)
            return {"ok": False, "reason": "quota", "provider": provider, "model": model}
    else:
        reserved, _ = _reserve_quota(provider, cfg)
        if not reserved:
            _log_call(cfg, provider=provider, model=model, role=role, latency_ms=0.0, cache_hit=False, success=False, reason="quota", prompt=prompt)
            return {"ok": False, "reason": "quota", "provider": provider, "model": model}

    t0 = time.perf_counter()
    result: dict[str, Any]

    if role == "stt":
        audio_bytes = Path(audio_path).read_bytes()
        mime_a = "audio/flac" if Path(audio_path).suffix.lower() == ".flac" else "audio/wav"
        files_payload = {"file": (Path(audio_path).name, audio_bytes, mime_a)}
        form_data: dict[str, Any] = {
            "model": model,
            "response_format": "verbose_json",
            "timestamp_granularities[]": ["word", "segment"],
        }
        if language and str(language).strip().lower() not in {"", "auto"}:
            form_data["language"] = str(language).strip()
        if prompt:
            form_data["prompt"] = prompt
        ok, status, data, reason = _post_with_retries(
            "groq",
            "https://api.groq.com/openai/v1/audio/transcriptions",
            headers={"Authorization": f"Bearer {api_key}"},
            files=files_payload,
            data=form_data,
            timeout_sec=120.0,
            max_retries=max_retries,
            cfg=cfg,
        )
        latency_ms = (time.perf_counter() - t0) * 1000.0
        if ok and isinstance(data, dict):
            result = {
                "ok": True,
                "provider": provider,
                "model": model,
                "role": role,
                "data": data,
                "text": str(data.get("text") or ""),
                "cache_hit": False,
                "reason": "ok",
            }
        else:
            result = {"ok": False, "provider": provider, "model": model, "role": role, "reason": reason, "status": status}

    elif provider in {"groq", "nvidia", "mistral"}:
        oai_url = {
            "groq": "https://api.groq.com/openai/v1/chat/completions",
            "nvidia": "https://integrate.api.nvidia.com/v1/chat/completions",
            "mistral": "https://api.mistral.ai/v1/chat/completions",
        }[provider]
        msgs: list[dict[str, str]] = []
        if system_prompt:
            msgs.append({"role": "system", "content": system_prompt})
        msgs.append({"role": "user", "content": prompt})
        ok, status, data, reason = _post_across_keys(
            provider,
            oai_url,
            keys=ordered_keys,
            header_builder=lambda k: {"Authorization": f"Bearer {k}", "Content-Type": "application/json"},
            json_body={
                "model": model,
                "messages": msgs,
                "max_tokens": max_tokens,
                "temperature": temperature,
            },
            max_retries=max_retries,
            cfg=cfg,
        )
        latency_ms = (time.perf_counter() - t0) * 1000.0
        if ok and isinstance(data, dict):
            choices = data.get("choices") or []
            txt = str(((choices[0] or {}).get("message") or {}).get("content") or "") if choices else ""
            if not txt.strip():
                result = {"ok": False, "provider": provider, "model": model, "role": role, "reason": "empty_completion_budget", "status": status}
            else:
                result = {"ok": True, "provider": provider, "model": model, "role": role, "text": txt, "data": data, "cache_hit": False, "reason": "ok"}
        else:
            result = {"ok": False, "provider": provider, "model": model, "role": role, "reason": reason, "status": status}

    elif provider == "openrouter":
        content: Any
        if img_b64s:
            parts: list[dict[str, Any]] = [{"type": "text", "text": prompt}]
            for mime, b64 in img_b64s:
                parts.append({"type": "image_url", "image_url": {"url": f"data:{mime};base64,{b64}"}})
            content = parts
        else:
            content = prompt
        msgs_or: list[dict[str, Any]] = []
        if system_prompt:
            msgs_or.append({"role": "system", "content": system_prompt})
        msgs_or.append({"role": "user", "content": content})
        ok, status, data, reason = _post_across_keys(
            "openrouter",
            "https://openrouter.ai/api/v1/chat/completions",
            keys=ordered_keys,
            header_builder=lambda k: {
                "Authorization": f"Bearer {k}",
                "Content-Type": "application/json",
                "HTTP-Referer": "https://github.com/digital-supremacy/video-editor",
                "X-Title": "Digital Supremacy Video Editor",
            },
            json_body={
                "model": model,
                "messages": msgs_or,
                "max_tokens": max_tokens,
                "temperature": temperature,
            },
            max_retries=max_retries,
            cfg=cfg,
        )
        latency_ms = (time.perf_counter() - t0) * 1000.0
        if ok and isinstance(data, dict):
            choices = data.get("choices") or []
            txt = str(((choices[0] or {}).get("message") or {}).get("content") or "") if choices else ""
            if not txt.strip():
                result = {"ok": False, "provider": provider, "model": model, "role": role, "reason": "empty_completion_budget", "status": status}
            else:
                result = {"ok": True, "provider": provider, "model": model, "role": role, "text": txt, "data": data, "cache_hit": False, "reason": "ok"}
        else:
            result = {"ok": False, "provider": provider, "model": model, "role": role, "reason": reason, "status": status}

    elif provider == "gemini":
        parts_g: list[dict[str, Any]] = []
        full_prompt = f"{system_prompt}\n\n{prompt}".strip() if system_prompt else prompt
        if full_prompt:
            parts_g.append({"text": full_prompt})
        for mime, b64 in img_b64s:
            parts_g.append({"inlineData": {"mimeType": mime, "data": b64}})

        gen_cfg: dict[str, Any] = {"temperature": temperature, "maxOutputTokens": max_tokens}
        if role == "image_gen":
            gen_cfg["responseModalities"] = ["TEXT", "IMAGE"]

        ok, status, data, reason = _post_across_keys(
            "gemini",
            f"https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent",
            keys=ordered_keys,
            header_builder=lambda k: {"x-goog-api-key": k, "Content-Type": "application/json"},
            json_body={"contents": [{"parts": parts_g}], "generationConfig": gen_cfg},
            max_retries=max_retries,
            cfg=cfg,
        )
        latency_ms = (time.perf_counter() - t0) * 1000.0
        if ok and isinstance(data, dict):
            cands = data.get("candidates") or []
            cand_parts = (((cands[0] or {}).get("content") or {}).get("parts") or []) if cands else []
            texts = [str(p.get("text")) for p in cand_parts if p.get("text")]
            images = [p["inlineData"] for p in cand_parts if p.get("inlineData")]
            if role == "image_gen" and not images:
                result = {"ok": False, "provider": provider, "model": model, "role": role, "reason": "no_image_returned", "status": status}
            else:
                result = {
                    "ok": True,
                    "provider": provider,
                    "model": model,
                    "role": role,
                    "text": "\n".join(texts).strip(),
                    "images": images,
                    "data": data,
                    "cache_hit": False,
                    "reason": "ok",
                }
        else:
            result = {"ok": False, "provider": provider, "model": model, "role": role, "reason": reason, "status": status}

    elif provider == "cloudflare":
        account_id = cf_account_id
        cf_url = f"https://api.cloudflare.com/client/v4/accounts/{account_id}/ai/run/{model}"
        if role == "image_gen":
            safe_p = sanitize_flux_prompt(prompt)
            payload_cf: dict[str, Any] = {
                "prompt": safe_p,
                "steps": max(1, min(8, int(flux_steps))),
            }
            if "flux-1-schnell" not in model and image_width > 0 and image_height > 0:
                payload_cf["width"] = int(image_width)
                payload_cf["height"] = int(image_height)
        elif img_b64s:
            payload_cf = {
                "messages": [
                    {"role": "system", "content": system_prompt or "Be concise."},
                    {"role": "user", "content": prompt},
                ],
                "max_tokens": max_tokens,
            }
        else:
            payload_cf = {
                "messages": [
                    *([] if not system_prompt else [{"role": "system", "content": system_prompt}]),
                    {"role": "user", "content": prompt},
                ],
                "max_tokens": max_tokens,
            }
        ok, status, data, reason = _post_with_retries(
            "cloudflare",
            cf_url,
            headers={"Authorization": f"Bearer {api_key}", "Content-Type": "application/json"},
            json_body=payload_cf,
            max_retries=max_retries,
            cfg=cfg,
        )
        latency_ms = (time.perf_counter() - t0) * 1000.0
        if ok and isinstance(data, dict):
            res_obj = data.get("result") if isinstance(data.get("result"), dict) else data
            if role == "image_gen":
                b64_img = str((res_obj or {}).get("image") or "")
                if not b64_img:
                    result = {"ok": False, "provider": provider, "model": model, "role": role, "reason": "no_image_returned", "status": status}
                else:
                    # Request sent AND accepted with valid image -> record neurons now
                    _reserve_quota("cloudflare", cfg, cf_neurons=cf_neurons_req, cf_bucket=cf_bucket)
                    result = {
                        "ok": True,
                        "provider": provider,
                        "model": model,
                        "role": role,
                        "text": "",
                        "images": [{"mimeType": "image/jpeg", "data": b64_img}],
                        "neurons_used": cf_neurons_req,
                        "width": 1024 if "flux-1-schnell" in model else image_width,
                        "height": 1024 if "flux-1-schnell" in model else image_height,
                        "steps": flux_steps,
                        "cache_hit": False,
                        "reason": "ok",
                    }
            else:
                _reserve_quota("cloudflare", cfg, cf_neurons=cf_neurons_req, cf_bucket=cf_bucket)
                txt = str((res_obj or {}).get("response") or "")
                result = {
                    "ok": True,
                    "provider": provider,
                    "model": model,
                    "role": role,
                    "text": txt,
                    "neurons_used": cf_neurons_req,
                    "data": data,
                    "cache_hit": False,
                    "reason": "ok",
                }
        else:
            result = {"ok": False, "provider": provider, "model": model, "role": role, "reason": reason, "status": status}
    else:
        return {"ok": False, "reason": "unsupported_provider", "provider": provider, "model": model}

    _record_outcome(provider, bool(result.get("ok")), cfg, cache_hit=False, reason=str(result.get("reason") or ""))
    _log_call(
        cfg,
        provider=provider,
        model=model,
        role=role,
        latency_ms=latency_ms,
        cache_hit=False,
        success=bool(result.get("ok")),
        reason=str(result.get("reason") or ""),
        prompt=prompt,
    )
    if result.get("ok"):
        _write_cache(cache_key, result, cfg)
    return result


def call_role(
    role: str,
    *,
    prompt: str = "",
    system_prompt: str = "",
    image_paths: list[Path] | None = None,
    audio_path: Path | None = None,
    language: str | None = None,
    max_tokens: int = 1024,
    temperature: float = 0.2,
    model_override: tuple[str, str] | None = None,
    image_width: int = 576,
    image_height: int = 1024,
    flux_steps: int = 4,
    sensitive_client: bool = False,
    cfg: EditorConfig | None = None,
) -> dict[str, Any]:
    """Call the best healthy allowlisted candidate for `role`, never raising on provider failure."""
    cfg = cfg or load_config()
    if _is_local_only():
        return {"ok": False, "reason": "local_only", "role": role}

    try:
        allowlist = load_allowlist()
    except Exception as exc:
        return {"ok": False, "reason": f"allowlist_error: {exc}", "role": role}

    if model_override is not None:
        prov, mod = model_override
        ok_al, allow_reason = validate_model_choice(prov, mod, allowlist)
        if not ok_al:
            return {"ok": False, "reason": allow_reason, "provider": prov, "model": mod, "role": role}
        candidates = [{"provider": prov, "model": mod}]
    else:
        candidates = get_role_candidates(role, cfg, sensitive_client=sensitive_client)

    if not candidates:
        return {"ok": False, "reason": "no_healthy_candidates", "role": role}

    # Return cached hit across any candidate before rotating to uncached models
    img_paths_pre = [Path(p) for p in (image_paths or []) if Path(p).is_file()]
    img_hashes_pre = [hashlib.sha256(p.read_bytes()).hexdigest() for p in img_paths_pre]
    extra_pre = f"w={image_width}:h={image_height}:s={flux_steps}" if role == "image_gen" else (
        f"audio:{hashlib.sha256(Path(audio_path).read_bytes()).hexdigest()}:lang={language or 'auto'}"
        if role == "stt" and audio_path and Path(audio_path).is_file()
        else ""
    )
    for cand in candidates:
        ck_pre = compute_cache_key(
            f"{cand['provider']}:{cand['model']}:{role}",
            f"{system_prompt}\n{prompt}",
            img_hashes_pre,
            extra=extra_pre,
        )
        hit_pre = _read_cache(ck_pre, cfg)
        if hit_pre is not None:
            _record_outcome(cand["provider"], True, cfg, cache_hit=True)
            _log_call(
                cfg,
                provider=cand["provider"],
                model=cand["model"],
                role=role,
                latency_ms=0.0,
                cache_hit=True,
                success=True,
                reason="cache_hit",
                prompt=prompt,
            )
            out_pre = dict(hit_pre)
            out_pre["cache_hit"] = True
            return out_pre

    attempts: list[dict[str, Any]] = []
    saw_quota = False
    saw_circuit = False
    for cand in candidates:
        res = _invoke_single_candidate(
            cand["provider"],
            cand["model"],
            role,
            prompt=prompt,
            system_prompt=system_prompt,
            image_paths=image_paths,
            audio_path=audio_path,
            language=language,
            max_tokens=max_tokens,
            temperature=temperature,
            image_width=image_width,
            image_height=image_height,
            flux_steps=flux_steps,
            sensitive_client=sensitive_client,
            cfg=cfg,
        )
        if res.get("ok"):
            return res
        attempts.append({"provider": cand["provider"], "model": cand["model"], "reason": res.get("reason")})
        if res.get("reason") == "quota":
            saw_quota = True
        elif res.get("reason") == "circuit_open":
            saw_circuit = True

    meaningful = [
        a["reason"]
        for a in attempts
        if a.get("reason") not in {"missing_api_key", "missing_cloudflare_account_id", "local_only"}
    ]
    return {
        "ok": False,
        "reason": "quota" if saw_quota else ("circuit_open" if saw_circuit else (meaningful[-1] if meaningful else (attempts[-1]["reason"] if attempts else "all_candidates_failed"))),
        "role": role,
        "attempts": attempts,
    }


def _make_tiny_ping_wav(path: Path) -> Path:
    """Create a 0.6s 16kHz mono sine WAV for STT health pings without external dependencies."""
    import math
    import struct

    sr = 16000
    n_samples = int(sr * 0.6)
    with wave.open(str(path), "wb") as wf:
        wf.setnchannels(1)
        wf.setsampwidth(2)
        wf.setframerate(sr)
        frames = b"".join(struct.pack("<h", int(8000 * math.sin(2.0 * math.pi * 440.0 * i / sr))) for i in range(n_samples))
        wf.writeframes(frames)
    return path


def _make_tiny_ping_jpeg(path: Path) -> Path:
    from PIL import Image

    im = Image.new("RGB", (32, 32), (24, 96, 220))
    im.save(path, "JPEG", quality=85)
    return path


def _parse_iso_dt(value: Any) -> dt.datetime | None:
    if not isinstance(value, str) or not value.strip():
        return None
    try:
        parsed = dt.datetime.fromisoformat(value.strip())
        if parsed.tzinfo is None:
            parsed = parsed.replace(tzinfo=dt.timezone.utc)
        return parsed
    except Exception:
        return None


def _all_allowlisted_keys(allowlist: dict[str, Any]) -> set[str]:
    keys: set[str] = set()
    for entries in (allowlist.get("roles") or {}).values():
        for ent in entries:
            keys.add(f"{str(ent.get('provider') or '').strip().lower()}:{str(ent.get('model') or '').strip()}")
    return keys


def _is_paid_only_active(entry: Any, now: dt.datetime) -> bool:
    if not isinstance(entry, dict) or not entry.get("paid_only"):
        return False
    marked_dt = _parse_iso_dt(entry.get("paid_only_marked_at")) or _parse_iso_dt(entry.get("checked_at"))
    if marked_dt is None:
        return True
    return (now - marked_dt).total_seconds() < PAID_ONLY_SKIP_SEC


def _rebuild_roles_summary(allowlist: dict[str, Any], models_health: dict[str, Any]) -> dict[str, Any]:
    roles_summary: dict[str, Any] = {}
    for role, entries in (allowlist.get("roles") or {}).items():
        role_results: list[dict[str, Any]] = []
        for ent in entries:
            prov = str(ent["provider"]).strip().lower()
            mod = str(ent["model"]).strip()
            key = f"{prov}:{mod}"
            if key in models_health:
                row = dict(models_health[key])
                row["role"] = role
                role_results.append(row)
        ordered = [r for r in role_results if r.get("ok") and not r.get("paid_only")] + [
            r for r in role_results if (not r.get("ok")) and (not r.get("paid_only"))
        ]
        roles_summary[role] = {
            "ordered_candidates": [{"provider": r["provider"], "model": r["model"]} for r in ordered],
            "excluded_paid_only": [
                {"provider": r["provider"], "model": r["model"], "reason": r.get("reason", "paid_only")}
                for r in role_results
                if r.get("paid_only")
            ],
            "results": role_results,
        }
    return roles_summary


def ping_all_models(cfg: EditorConfig | None = None, *, force: bool = False) -> dict[str, Any]:
    """
    Ping allowlisted models, write model_health.json, and reorder by health.
    - Caches health results for 24 hours unless force=True.
    - Never pings OpenRouter more than once per UTC day.
    - Skips models marked paid_only for 7 days.
    """
    cfg = cfg or load_config()
    allowlist = load_allowlist()
    env_keys = inspect_env_key_names()
    now = dt.datetime.now(dt.timezone.utc)
    today_utc = _today_utc()
    local_only = _is_local_only()

    prev_report = _load_health(cfg)
    prev_models = dict(prev_report.get("models") or {}) if isinstance(prev_report, dict) else {}
    needed_keys = _all_allowlisted_keys(allowlist)

    # Check 24-hour health cache
    prev_checked = _parse_iso_dt(prev_report.get("checked_at")) if isinstance(prev_report, dict) else None
    if (
        not force
        and prev_checked is not None
        and (now - prev_checked).total_seconds() < PING_CACHE_TTL_SEC
        and prev_report.get("local_only") == local_only
        and needed_keys.issubset(prev_models.keys())
    ):
        cached_out = dict(prev_report)
        cached_out["cached_report"] = True
        cached_out["env_keys"] = env_keys
        return cached_out

    # Determine whether OpenRouter was already pinged today (UTC)
    openrouter_pinged_today = str(prev_report.get("last_openrouter_ping_date") or "") == today_utc
    if not openrouter_pinged_today:
        for k, v in prev_models.items():
            if k.startswith("openrouter:") and isinstance(v, dict):
                dt_v = _parse_iso_dt(v.get("checked_at"))
                if dt_v is not None and dt_v.strftime("%Y-%m-%d") == today_utc and str(v.get("reason") or "") != "local_only":
                    openrouter_pinged_today = True
                    break

    scratch = cfg.temp_root / "llm_ping"
    scratch.mkdir(parents=True, exist_ok=True)
    wav_path = _make_tiny_ping_wav(scratch / "ping_16k.wav")
    jpg_path = _make_tiny_ping_jpeg(scratch / "ping_32.jpg")

    models_health: dict[str, Any] = {}
    openrouter_called_this_run = False

    for role, entries in (allowlist.get("roles") or {}).items():
        for ent in entries:
            prov = str(ent["provider"]).strip().lower()
            mod = str(ent["model"]).strip()
            key = f"{prov}:{mod}"
            if key in models_health:
                continue

            prev_entry = prev_models.get(key)
            # Rule: skip models marked paid_only for 7 days
            if _is_paid_only_active(prev_entry, now):
                kept = dict(prev_entry)
                kept["skipped_reason"] = "paid_only_7d_cache"
                models_health[key] = kept
                continue

            # Rule: never ping OpenRouter more than once per UTC day
            if prov == "openrouter" and openrouter_pinged_today and not local_only:
                if isinstance(prev_entry, dict):
                    kept = dict(prev_entry)
                    kept["skipped_reason"] = "openrouter_once_per_day"
                    models_health[key] = kept
                else:
                    models_health[key] = {
                        "provider": prov,
                        "model": mod,
                        "role": role,
                        "status": "skipped",
                        "ok": False,
                        "paid_only": False,
                        "reason": "openrouter_once_per_day",
                        "latency_ms": 0.0,
                        "checked_at": now.isoformat(),
                    }
                continue

            t0 = time.perf_counter()
            reset_circuit_breakers()
            if local_only:
                res = {"ok": False, "reason": "local_only"}
            elif role == "stt":
                res = _invoke_single_candidate(
                    prov, mod, role,
                    prompt="Ping test.",
                    audio_path=wav_path,
                    language="en",
                    max_retries=0,
                    cfg=cfg,
                )
            elif role == "vision":
                if prov == "openrouter":
                    openrouter_called_this_run = True
                res = _invoke_single_candidate(
                    prov, mod, role,
                    prompt="Name the solid color in 2 words.",
                    image_paths=[jpg_path],
                    max_tokens=16,
                    temperature=0.0,
                    max_retries=0,
                    cfg=cfg,
                )
            elif role == "image_gen":
                res = _invoke_single_candidate(
                    prov, mod, role,
                    prompt="A minimal solid blue square icon on white background.",
                    max_tokens=64,
                    temperature=0.2,
                    max_retries=0,
                    cfg=cfg,
                )
            else:
                if prov == "openrouter":
                    openrouter_called_this_run = True
                res = _invoke_single_candidate(
                    prov, mod, role,
                    prompt="Reply with OK.",
                    max_tokens=16,
                    temperature=0.0,
                    max_retries=0,
                    cfg=cfg,
                )
            lat = round((time.perf_counter() - t0) * 1000.0, 2)
            ok = bool(res.get("ok"))
            reason = str(res.get("reason") or ("ok" if ok else "failed"))
            paid_only = reason == "paid_only"
            now_iso = _now_iso()
            entry_health: dict[str, Any] = {
                "provider": prov,
                "model": mod,
                "role": role,
                "status": "ok" if ok else "failed",
                "ok": ok,
                "paid_only": paid_only,
                "reason": reason,
                "latency_ms": lat,
                "checked_at": now_iso,
            }
            if paid_only:
                entry_health["paid_only_marked_at"] = now_iso
            models_health[key] = entry_health

    roles_summary = _rebuild_roles_summary(allowlist, models_health)
    last_or_date = today_utc if (openrouter_called_this_run or openrouter_pinged_today) else str(prev_report.get("last_openrouter_ping_date") or "")

    report = {
        "checked_at": _now_iso(),
        "local_only": local_only,
        "cached_report": False,
        "last_openrouter_ping_date": last_or_date,
        "env_keys": env_keys,
        "models": models_health,
        "roles": roles_summary,
    }
    atomic_write_text(_health_path(cfg), json.dumps(report, indent=2))
    return report


def classify_error_category(status_code: int | None, reason: str, *, ok: bool = False) -> str:
    """Classify a provider response into a canonical error category."""
    if ok:
        return "ok"
    low = (reason or "").lower()
    if "license_gated" in low or "model agreement" in low:
        return "license_gate"
    if status_code == 401 or "missing_api_key" in low or "unauthorized" in low or "invalid api key" in low:
        return "auth"
    if status_code == 403:
        return "auth"
    if status_code == 402 or "paid_only" in low or "billing_no_api_budget" in low or "subscription" in low:
        return "paid_only"
    if status_code in {404, 410} or "end of life" in low or "not found" in low or "retired" in low:
        return "model_not_found"
    if status_code == 429 or "quota" in low or "rate limit" in low or "rate_limit" in low:
        return "rate_limit"
    if status_code in {400, 422} or "unsupported" in low or "response_format" in low or "bad_request" in low:
        return "bad_request/unsupported_param"
    if "network_error" in low or "timed out" in low or "getaddrinfo" in low:
        return "network"
    if "empty_completion" in low:
        return "empty_completion"
    return "error"


def verify_nvidia_models(cfg: EditorConfig, *, force: bool = False) -> dict[str, Any]:
    """Verify allowlisted NVIDIA NIM model IDs against GET /v1/models (24h cached)."""
    cache_p = cfg.storage_root / "nvidia_models_cache.json"
    allowlist = load_allowlist()
    nv_models: list[str] = []
    for entries in (allowlist.get("roles") or {}).values():
        if isinstance(entries, list):
            for e in entries:
                if isinstance(e, dict) and str(e.get("provider") or "").lower() == "nvidia":
                    m = str(e.get("model") or "")
                    if m and m not in nv_models:
                        nv_models.append(m)

    if not force and cache_p.is_file():
        try:
            cached = json.loads(cache_p.read_text(encoding="utf-8"))
            if time.time() - float(cached.get("ts") or 0.0) < 86400 and cached.get("configured") == nv_models:
                return cached
        except Exception:
            pass

    api_key = _pick_provider_key("nvidia", cfg)
    if not api_key or _is_local_only():
        return {"checked": False, "configured": nv_models, "retired": [], "reason": "no_key_or_local_only"}

    try:
        with httpx.Client(timeout=15.0, verify=_build_ssl_context(), follow_redirects=True) as client:
            resp = client.get("https://integrate.api.nvidia.com/v1/models", headers={"Authorization": f"Bearer {api_key}"})
        if resp.status_code != 200:
            return {"checked": False, "configured": nv_models, "retired": [], "reason": f"http_{resp.status_code}"}
        live_ids = {str(m.get("id") or "") for m in (resp.json().get("data") or []) if isinstance(m, dict)}
        retired = [m for m in nv_models if m not in live_ids]
        out = {"checked": True, "ts": time.time(), "configured": nv_models, "live_count": len(live_ids), "retired": retired}
        atomic_write_text(cache_p, json.dumps(out, indent=2))
        return out
    except Exception as exc:
        return {"checked": False, "configured": nv_models, "retired": [], "reason": redact_secrets(str(exc), cfg)}


def smoke_test_providers(cfg: EditorConfig | None = None, *, provider: str | None = None) -> dict[str, Any]:
    """Send a tiny 16-token ping to each configured provider/model and return redacted status & error categories."""
    eff_cfg = cfg or load_config()
    allowlist = load_allowlist()
    roles_map = allowlist.get("roles") if isinstance(allowlist.get("roles"), dict) else {}
    target_prov = provider.strip().lower() if provider else None

    seen: set[tuple[str, str]] = set()
    targets: list[tuple[str, str, str]] = []
    for role in ("text_heavy", "text_fast", "vision"):
        for entry in roles_map.get(role) or []:
            if not isinstance(entry, dict):
                continue
            prov = str(entry.get("provider") or "").lower()
            mod = str(entry.get("model") or "")
            if not prov or not mod:
                continue
            if target_prov and prov != target_prov:
                continue
            if not _get_provider_keys(prov, eff_cfg):
                continue
            if prov == "cloudflare" and mod in CLOUDFLARE_LICENSE_GATED_MODELS:
                continue
            if (prov, mod) not in seen:
                seen.add((prov, mod))
                targets.append((prov, mod, role))

    ping_img: Path | None = None
    if any(r == "vision" for _, _, r in targets):
        ping_img = _make_tiny_ping_jpeg(eff_cfg.storage_root / "smoke_ping.jpg")

    results: list[dict[str, Any]] = []
    for prov, mod, role in targets:
        t0 = time.perf_counter()
        res = _invoke_single_candidate(
            prov,
            mod,
            role,
            prompt="Reply with exactly OK.",
            image_paths=[ping_img] if (role == "vision" and ping_img) else None,
            max_tokens=32,
            temperature=0.0,
            max_retries=0,
            skip_cache=True,
            cfg=eff_cfg,
        )
        lat = round((time.perf_counter() - t0) * 1000.0, 1)
        ok = bool(res.get("ok"))
        status_code = res.get("status") or (200 if ok else None)
        reason_raw = redact_secrets(str(res.get("reason") or ""), eff_cfg)
        err_cat = classify_error_category(status_code if isinstance(status_code, int) else None, reason_raw, ok=ok)
        results.append(
            {
                "provider": prov,
                "model": mod,
                "role": role,
                "ok": ok,
                "http_status": status_code,
                "error_category": err_cat,
                "error_body": "" if ok else reason_raw[:200],
                "latency_ms": lat,
            }
        )

    any_ok = any(r["ok"] for r in results)
    return {"ok": any_ok, "tested": len(results), "passed": sum(1 for r in results if r["ok"]), "results": results}
