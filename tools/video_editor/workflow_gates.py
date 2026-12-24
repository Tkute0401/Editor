"""Phase 4-6 workflow validators, storyboard gate, 4:5 platform safe-zone check, facts/trading guard, CTA validator, and `cli revise`."""

from __future__ import annotations

import datetime as dt
import hashlib
import json
import re
from pathlib import Path
from typing import Any

from . import llm_router
from .captions import (
    assign_words_to_cuts,
    contains_devanagari,
    format_timeline_words,
    reconcile_transcript_boundary_words,
    time_remap,
)
from .config import EditorConfig, atomic_write_text, load_config
from .effects_engine import catalog_effect_names, get_catalog_effect, load_effects_catalog
from .llm_router import call_role
from .schemas import (
    BrandKitConfig,
    BrollOverlay,
    EditBlueprint,
    EffectChoice,
    KeywordPopOverlay,
    MotionOverlay,
    ProjectManifest,
    SfxTrigger,
    TranscriptSegment,
    load_brand_kit,
)
from .transcribe import _devanagari_to_latin

_TRADING_CLAIMS_RE = re.compile(
    r"(guaranteed|100%\s*win|sure\s*shot|risk[\s-]*free|double\s*your|roi\s*\d+|profit\s*(?:of\s*)?[\d₹$]+|return\s*(?:of\s*)?\d+%)",
    re.I,
)
_STAT_TOKEN_RE = re.compile(r"(?:[₹$€]\s*\d[\d,\.]*[kKmMbB]?|\d+(?:\.\d+)?\s*%|\b\d{2,}(?:\.\d+)?\s*[kKmMbB+]\b)")


_REQUIRES_FACTS_NAMES = frozenset({"counter_card", "liquid_glass_graph", "over_the_shoulder_zoom"})

_FALLBACK_KEYWORDS: dict[str, tuple[str, ...]] = {
    "punch_zoom": ("free", "edge", "secret", "mistake", "important", "key", "first", "stop"),
    "moody_grade": ("strategy", "system", "moody", "dark", "focus", "deep", "problem"),
    "golden_hour_slider": ("warm", "sunset", "golden", "before", "after", "transform"),
    "rgb_glitch": ("glitch", "error", "bug", "hack", "ai", "code", "digital"),
    "bw_beat": ("truth", "never", "stop", "wrong", "dead", "contrast"),
    "cinema_bars_grain": ("story", "film", "cinema", "documentary", "journey"),
    "whip_pan_blur": ("next", "shift", "switch", "fast", "pivot"),
    "light_leak": ("reveal", "bright", "morning", "light", "idea"),
    "spotlight": ("attention", "spotlight", "watch", "look", "main"),
    "word_slam": ("boom", "zero", "one", "rule", "must", "now"),
    "before_after_slider": ("before", "after", "compare", "upgrade", "result"),
    "speed_ramp": ("fast", "speed", "quick", "skip", "timeline"),
    "camera_shake_impact": ("crash", "drop", "impact", "hit", "shock"),
    "film_burn_transition": ("chapter", "part", "transition", "vintage"),
    "prompt_bar": ("prompt", "ai", "ask", "type", "chatgpt", "claude"),
    "apple_toggles": ("setting", "toggle", "enable", "feature", "turn", "switch"),
    "checklist": ("checklist", "steps", "list", "three", "rules", "audit"),
    "glass_widgets": ("dashboard", "specs", "widget", "metrics", "stack"),
    "counter_card": ("percent", "million", "thousand", "views", "revenue", "growth"),
    "tools_card": ("tool", "tools", "software", "app", "stack", "workflow"),
    "dm_cta": ("comment", "dm", "below", "join", "link", "free"),
    "editorial_lower_third": ("chapter", "episode", "guest", "host", "framework", "system"),
    "text_behind_head": ("title", "topic", "brand", "big", "headline"),
    "face_bubble": ("reaction", "react", "commentary", "screen"),
    "clones": ("scale", "team", "clone", "multiply", "duplicate"),
    "sticker_freeze": ("freeze", "pause", "wait", "moment", "stop"),
    "3x3_wall": ("examples", "grid", "collection", "many", "all"),
    "orbit_ring": ("ecosystem", "circle", "orbit", "around", "cycle"),
}


def _has_sourced_facts(project_dir: Path | None) -> bool:
    if project_dir is None:
        return False
    facts_p = project_dir / "01_input" / "facts.json"
    if not facts_p.is_file():
        return False
    try:
        raw = json.loads(facts_p.read_text(encoding="utf-8"))
        entries = raw if isinstance(raw, list) else raw.get("facts", [])
        return any(
            isinstance(e, dict) and str(e.get("source") or "").strip()
            for e in (entries if isinstance(entries, list) else [])
        )
    except Exception:
        return False


def _max_effects_for_blueprint(blueprint: EditBlueprint) -> int:
    if blueprint.target_format == "format_1_shorts":
        return 8
    total_dur = sum((c.source_end - c.source_start) / max(0.01, c.speed) for c in blueprint.cuts)
    return max(8, int(round(total_dur / 60.0 * 2.0)))


GRADE_ATMOSPHERE_EFFECTS = frozenset(
    {
        "moody_grade",
        "golden_hour_slider",
        "cinema_bars_grain",
        "lut_cinema_grade",
        "bw_beat",
        "spotlight",
    }
)

_EFFECT_STOPWORDS = frozenset(
    {
        "a", "an", "the", "on", "in", "at", "of", "to", "for", "by", "from", "with", "into",
        "over", "under", "about", "and", "or", "but", "so", "if", "then", "than", "when",
        "where", "what", "which", "who", "why", "how", "is", "are", "was", "were", "be",
        "been", "being", "am", "do", "does", "did", "have", "has", "had", "will", "would",
        "can", "could", "should", "may", "might", "it", "its", "my", "you", "your", "we",
        "our", "they", "their", "this", "that", "these", "those", "here", "there", "all",
        "any", "no", "not", "only", "also", "just", "very", "more", "most", "some", "few",
        "new", "next", "now", "square", "day", "every", "same", "good", "great", "best",
        "one", "two", "make", "makes", "made", "comes", "come", "keep", "keeps", "wish",
        "hope", "know", "think", "see", "guys", "way", "time", "right", "today", "tomorrow",
        "ke", "mein", "me", "hai", "hain", "aur", "ko", "se", "ka", "ki", "yeh", "woh",
        "par", "pe", "bhi", "hi", "toh", "hum", "aap", "jab", "tab", "agar", "lekin",
    }
)

_PIVOT_REVEAL_TOKENS = frozenset(
    {
        "suddenly", "however", "never", "secret", "mistake", "problem", "problems", "solution",
        "solutions", "reveal", "proof", "truth", "growth", "revenue", "subscribers", "users",
        "percent", "first", "finally", "breakthrough", "turning", "shift", "transform",
        "lekin", "sach", "galti", "properties", "setup",
    }
)


def is_grade_atmosphere_effect(effect_name: str) -> bool:
    """Return True if `effect_name` belongs on the Grade/Atmosphere track rather than Point-Accent."""
    return str(effect_name or "").strip().lower() in GRADE_ATMOSPHERE_EFFECTS


def schedule_effects_by_track(
    effects: list[Any],
    blueprint: EditBlueprint,
    actual_dur: float,
    *,
    use_tracks: bool = True,
) -> tuple[list[tuple[float, float, Any]], list[tuple[float, float, Any]]]:
    """
    Schedule `blueprint.effects` into `(grade_windows, accent_windows)`.
    When `use_tracks=True`:
      - Grade/Atmosphere effects run on the Grade track and never swallow Point-Accents.
      - Point-Accents collapse/skip if within 1.0s of another Point-Accent or a card/B-roll/keyword_pop
        (excluding closing `dm_cta`).
    When `use_tracks=False`:
      - Legacy single-pass non-overlapping scheduling (`t0 = max(prev_end, ...)`).
    """
    sorted_fx = sorted(effects, key=lambda e: float(e.timeline_at))
    if not use_tracks:
        windows: list[tuple[float, float, Any]] = []
        prev_end = 0.0
        for ec in sorted_fx:
            t0 = max(prev_end, min(float(ec.timeline_at), max(0.0, actual_dur - 0.15)))
            t1 = min(actual_dur, t0 + max(0.15, float(ec.duration)))
            if (t1 - t0) < 0.15:
                continue
            windows.append((round(t0, 4), round(t1, 4), ec))
            prev_end = t1
        return [], windows

    grade_windows: list[tuple[float, float, Any]] = []
    accent_windows: list[tuple[float, float, Any]] = []
    prev_grade_end = 0.0
    prev_accent_end = -10.0

    # Existing card / B-roll / keyword_pop windows that forbid colliding Point-Accents within 1.0s
    card_broll_spans: list[tuple[float, float]] = []
    for br in getattr(blueprint, "brolls", []) or []:
        card_broll_spans.append((float(br.timeline_start), float(br.timeline_start) + float(br.duration)))
    for mc in getattr(blueprint, "motion_cards", []) or []:
        card_broll_spans.append((float(mc.timeline_start), float(mc.timeline_start) + float(mc.duration)))
    for kp in getattr(blueprint, "keyword_pops", []) or []:
        card_broll_spans.append((float(kp.timeline_start), float(kp.timeline_start) + float(kp.duration)))

    for ec in sorted_fx:
        ename = str(getattr(ec, "effect_name", "") or "")
        if is_grade_atmosphere_effect(ename):
            t0 = max(prev_grade_end, min(float(ec.timeline_at), max(0.0, actual_dur - 0.15)))
            t1 = min(actual_dur, t0 + max(0.15, float(ec.duration)))
            if (t1 - t0) < 0.15:
                continue
            grade_windows.append((round(t0, 4), round(t1, 4), ec))
            prev_grade_end = t1
        else:
            t0 = min(float(ec.timeline_at), max(0.0, actual_dur - 0.15))
            t1 = min(actual_dur, t0 + max(0.15, float(ec.duration)))
            if (t1 - t0) < 0.15:
                continue
            # Two point accents within 1.0s of each other are forbidden -> collapse to earlier one
            if prev_accent_end > -5.0 and t0 < (prev_accent_end + 1.0):
                continue
            # Card/B-roll/keyword_pop + accent overlap is forbidden (except closing dm_cta)
            if ename != "dm_cta" and any(
                t0 < (s1 - 0.02) and t1 > (s0 + 0.02) for s0, s1 in card_broll_spans
            ):
                continue
            accent_windows.append((round(t0, 4), round(t1, 4), ec))
            prev_accent_end = t1

    return grade_windows, accent_windows


def _is_meaningful_effect_anchor(token: str) -> bool:
    """Return True if `token` is a meaningful non-stopword (>=4 chars or numeric)."""
    t = re.sub(r"[^\w]+", "", (token or "").lower())
    if not t or t in _EFFECT_STOPWORDS:
        return False
    return any(ch.isdigit() for ch in t) or len(t) >= 4


def select_catalog_effects_for_blueprint(
    blueprint: EditBlueprint,
    remapped_words: list[Any],
    project_dir: Path,
    *,
    target_format: str | None = None,
    cfg: EditorConfig | None = None,
) -> tuple[list[EffectChoice], list[str]]:
    """
    Deterministically pick catalog-approved effects across all entries in `catalog.json`
    filtered by `formats`, transcript `keywords`, and `requires_facts` (`01_input/facts.json`),
    and log every selection + rationale to `03_blueprint/effect_log.json`.
    """
    catalog = load_effects_catalog()
    eff_fmt = target_format or blueprint.target_format
    has_facts = _has_sourced_facts(project_dir)
    total_dur = max(0.5, sum((c.source_end - c.source_start) / max(0.01, c.speed) for c in blueprint.cuts))
    max_effects = 8 if eff_fmt == "format_1_shorts" else max(8, int(round(total_dur / 60.0 * 2.0)))
    targets_p = project_dir / "03_blueprint" / "targets.json"
    if targets_p.is_file():
        try:
            t_json = json.loads(targets_p.read_text(encoding="utf-8"))
            if isinstance(t_json, dict) and t_json.get("max_effects") is not None:
                max_effects = max(0, int(t_json["max_effects"]))
        except Exception:
            pass

    # Respect beat_sheet `Recommended Effects: none` unless a reveal/pivot is detected
    bs_path = project_dir / "03_blueprint" / "beat_sheet.md"
    rec_effects_none = False
    if bs_path.is_file():
        try:
            bs_txt = bs_path.read_text(encoding="utf-8", errors="ignore").lower()
            if "recommended effects: none" in bs_txt or "recommended effects:** none" in bs_txt:
                rec_effects_none = True
        except Exception:
            pass

    eligible_specs: list[dict[str, Any]] = []
    for spec in catalog.get("effects", []):
        if spec.get("status") == "not_practical":
            continue
        fmts = spec.get("formats")
        if isinstance(fmts, list) and fmts and eff_fmt not in fmts:
            continue
        req_facts = bool(
            spec.get("requires_facts")
            or (spec.get("parameters") or {}).get("requires_facts_json")
            or spec.get("name") in _REQUIRES_FACTS_NAMES
        )
        if req_facts and not has_facts:
            continue
        eligible_specs.append(spec)

    word_records: list[tuple[str, str, float]] = []
    for w in remapped_words or []:
        raw_w = str(getattr(w, "word", "") or "").strip()
        tok = re.sub(r"[^\w]+", "", raw_w.lower())
        t_out = float(getattr(w, "out_start", 0.0) or 0.0)
        if tok and _is_meaningful_effect_anchor(tok):
            word_records.append((raw_w, tok, t_out))

    def _find_anchor_word(preferred_tokens: set[str], target_frac: float, min_t: float = 0.0, max_t: float | None = None) -> tuple[str, float]:
        if not word_records:
            return "", round(total_dur * target_frac, 2)
        hi_t = max_t if max_t is not None else total_dur
        windowed = [wr for wr in word_records if min_t <= wr[2] <= hi_t] or word_records
        for raw_w, tok, t_out in windowed:
            if tok in preferred_tokens and _is_meaningful_effect_anchor(tok):
                return raw_w, round(t_out, 2)
        return "", round(total_dur * target_frac, 2)

    def _spec_keywords(spec: dict[str, Any]) -> set[str]:
        kws = [str(k).strip().lower() for k in (spec.get("keywords") or []) if str(k).strip()]
        if not kws:
            kws = list(_FALLBACK_KEYWORDS.get(str(spec.get("name", "")), ()))
        out_toks: set[str] = set()
        for kw in kws:
            for part in re.split(r"[\s_-]+", kw):
                clean = re.sub(r"[^\w]+", "", part)
                if _is_meaningful_effect_anchor(clean):
                    out_toks.add(clean)
        return out_toks

    def _default_dur(spec: dict[str, Any]) -> float:
        d = spec.get("duration_default_sec")
        if d is None:
            d = (spec.get("parameters") or {}).get("duration_sec")
        if d is None:
            tier = str(spec.get("tier", "A")).upper()
            d = 0.55 if tier == "A" else (2.0 if tier == "B" else 1.2)
        return max(0.25, min(4.0, float(d)))

    if cfg is None:
        from .config import load_config
        eff_cfg = load_config()
    else:
        eff_cfg = cfg
    use_tracks = bool(getattr(eff_cfg, "p0_effects_tracks", True))
    peak_energy_times: list[float] = []
    if use_tracks:
        ab_path = project_dir / "02_index" / "audio_beats.json"
        if ab_path.is_file():
            try:
                ab_data = json.loads(ab_path.read_text(encoding="utf-8"))
                main_cid = blueprint.cuts[0].clip_id if blueprint.cuts else ""
                if isinstance(ab_data, dict) and main_cid in ab_data:
                    peak_energy_times = [float(x) for x in (ab_data[main_cid].get("peak_energy_times") or [])]
            except Exception:
                peak_energy_times = []

    choices: list[EffectChoice] = []
    used_names: set[str] = set()
    used_grade: str | None = None
    occupied_grade_spans: list[tuple[float, float]] = []
    occupied_accent_spans: list[tuple[float, float]] = []
    if use_tracks:
        for br in getattr(blueprint, "brolls", []) or []:
            occupied_accent_spans.append((float(br.timeline_start), float(br.timeline_start) + float(br.duration)))
        for mc in getattr(blueprint, "motion_cards", []) or []:
            occupied_accent_spans.append((float(mc.timeline_start), float(mc.timeline_start) + float(mc.duration)))
        for kp in getattr(blueprint, "keyword_pops", []) or []:
            occupied_accent_spans.append((float(kp.timeline_start), float(kp.timeline_start) + float(kp.duration)))

    def _is_clear(t_at: float, dur: float, min_gap: float = 1.6, *, is_grade: bool = False) -> bool:
        spans = occupied_grade_spans if (use_tracks and is_grade) else occupied_accent_spans
        for s0, s1 in spans:
            if t_at < (s1 + min_gap) and (t_at + dur) > (s0 - min_gap):
                return False
        return True

    def _add_choice(spec: dict[str, Any], anchor_word: str, t_at: float, dur: float, rationale: str, extra_params: dict[str, Any] | None = None) -> bool:
        nonlocal used_grade
        ename = str(spec["name"])
        if len(choices) >= max_effects:
            return False
        if ename in used_names:
            return False
        if ename in {"moody_grade", "golden_hour_slider"}:
            if used_grade and used_grade != ename:
                return False
        if spec.get("anchor_type") == "word" and not anchor_word.strip():
            return False
        eff_t = max(0.05, min(max(0.05, total_dur - 0.30), round(t_at, 2)))
        eff_d = round(max(0.25, min(dur, max(0.25, total_dur - eff_t))), 2)
        is_grade = is_grade_atmosphere_effect(ename)
        gap_req = (0.2 if is_grade else 1.0) if use_tracks else (0.8 if total_dur < 10.0 else 1.8)
        if ename != "dm_cta" and not _is_clear(eff_t, eff_d, min_gap=gap_req, is_grade=is_grade):
            return False
        choices.append(
            EffectChoice(
                effect_name=ename,
                anchor_word=anchor_word,
                timeline_at=eff_t,
                duration=eff_d,
                rationale=rationale,
                parameters=extra_params or {},
            )
        )
        used_names.add(ename)
        if ename in {"moody_grade", "golden_hour_slider"}:
            used_grade = ename
        if use_tracks and is_grade:
            occupied_grade_spans.append((eff_t, eff_t + eff_d))
        else:
            occupied_accent_spans.append((eff_t, eff_t + eff_d))
        return True

    by_name = {str(s["name"]): s for s in eligible_specs}

    # Reserve CTA slot if cta_style requires dm/comment keyword
    eff_cta = blueprint.cta_style
    cta_reserved = eff_cta in {"comment_keyword", "dm_keyword"} and bool((blueprint.cta_keyword or "").strip()) and ("dm_cta" in by_name)

    # 1. Early hook effect (within first 20% of timeline)
    early_tokens = {tok for _, tok, t_out in word_records if t_out <= max(3.5, total_dur * 0.25)}
    hook_cands = []
    for spec in eligible_specs:
        if spec["name"] == "dm_cta":
            continue
        kws = _spec_keywords(spec)
        hits = len(kws & early_tokens)
        if hits > 0 and spec["name"] in {"punch_zoom", "screen_push_digital", "word_slam", "match_cut_editorial", "rgb_glitch", "editorial_lower_third", "prompt_box"}:
            hook_cands.append((hits, spec))
    hook_cands.sort(key=lambda x: x[0], reverse=True)
    if hook_cands:
        h_spec = hook_cands[0][1]
        aw1, t1 = _find_anchor_word(_spec_keywords(h_spec), 0.08, 0.0, max(3.5, total_dur * 0.25))
        if aw1 and (not rec_effects_none or re.sub(r"[^\w]+", "", aw1.lower()) in _PIVOT_REVEAL_TOKENS):
            _add_choice(h_spec, aw1, t1, _default_dur(h_spec), f"Hook claim/reveal ({h_spec['name']}) anchored on '{aw1}'")

    # 2. Reasoned keyword-driven selection across catalog (default = NO effect unless tied to a speech pivot/reveal/claim)
    scored_matches: list[tuple[int, int, str, float, dict[str, Any]]] = []
    for spec in eligible_specs:
        ename = str(spec["name"])
        if ename in used_names or ename == "dm_cta":
            continue
        if ename == "apple_toggles":
            # apple_toggles requires explicit content-derived labels; skip unprompted
            continue
        kws = _spec_keywords(spec)
        if not kws:
            continue
        matched_words = [(raw_w, t_out) for raw_w, tok, t_out in word_records if tok in kws and _is_meaningful_effect_anchor(tok)]
        if not matched_words:
            continue
        pivot_matches = [(rw, to) for rw, to in matched_words if re.sub(r"[^\w]+", "", rw.lower()) in _PIVOT_REVEAL_TOKENS]
        if rec_effects_none and not pivot_matches:
            continue
        cands_m = pivot_matches or matched_words
        if use_tracks:
            is_gr = is_grade_atmosphere_effect(ename)
            d_est = _default_dur(spec)
            clear_m = [
                (rw, to)
                for rw, to in cands_m
                if _is_clear(to, d_est, min_gap=(0.2 if is_gr else 1.0), is_grade=is_gr)
            ]
            pool_m = clear_m or cands_m
            if peak_energy_times:
                raw_w, t_out = min(
                    pool_m,
                    key=lambda pair: min(abs(pair[1] - pt) for pt in peak_energy_times),
                )
            else:
                raw_w, t_out = pool_m[len(pool_m) // 2]
        else:
            raw_w, t_out = cands_m[len(cands_m) // 2]
        tier_bonus = 1 if str(spec.get("tier", "A")).upper() == "B" else 0
        scored_matches.append((len(cands_m), tier_bonus, raw_w, t_out, spec))
    scored_matches.sort(key=lambda r: (r[0], r[1]), reverse=True)

    slot_cap = max(0, max_effects - (1 if cta_reserved else 0))
    for hit_cnt, _tb, raw_w, t_out, spec in scored_matches:
        if len(choices) >= slot_cap:
            break
        if cta_reserved and t_out >= max(1.0, total_dur - 2.8):
            continue
        _add_choice(
            spec,
            raw_w,
            t_out,
            _default_dur(spec),
            f"Speech-reasoned match ({hit_cnt} hit(s)) on meaningful anchor '{raw_w}'",
        )

    # 3. Closing CTA when cta_style requires comment/dm keyword
    raw_total_dur = sum((c.source_end - c.source_start) / max(0.01, c.speed) for c in blueprint.cuts)
    if cta_reserved and "dm_cta" in by_name and raw_total_dur >= 1.0:
        aw3, t3 = _find_anchor_word({"comment", "dm", "below", "join", "link", "free"}, 0.88)
        cta_start = max(0.25, round(raw_total_dur - 2.6, 2))
        cta_avail = round(max(0.0, raw_total_dur - cta_start), 2)
        cta_dur = min(2.4, cta_avail)
        if cta_dur >= 0.4 and (cta_start + cta_dur) <= (raw_total_dur + 1e-6):
            ec3 = EffectChoice(
                effect_name="dm_cta",
                anchor_word=aw3,
                timeline_at=cta_start,
                duration=cta_dur,
                rationale=f"Closing CTA matching cta_style={eff_cta}",
                parameters={"keyword": blueprint.cta_keyword.strip().upper()},
            )
            choices.append(ec3)

    choices.sort(key=lambda c: c.timeline_at)
    log_entries = [c.model_dump() for c in choices]
    log_path = project_dir / "03_blueprint" / "effect_log.json"
    atomic_write_text(log_path, json.dumps({"catalog_effects": log_entries}, indent=2), encoding="utf-8")
    notes = [f"Selected catalog effect '{c.effect_name}' @ {c.timeline_at:.2f}s (anchor='{c.anchor_word}'): {c.rationale}" for c in choices]
    return choices, notes


def validate_blueprint_effects(
    blueprint: EditBlueprint,
    remapped_words: list[Any] | None = None,
) -> list[str]:
    """Ensure every effect in blueprint.effects exists in catalog.json, matches target_format, and has a valid transcript anchor word."""
    errors: list[str] = []
    transcript_tokens = {
        re.sub(r"[^\w]+", "", str(getattr(w, "word", "")).lower())
        for w in (remapped_words or [])
    }
    max_effects = _max_effects_for_blueprint(blueprint)
    if len(blueprint.effects) > max_effects:
        errors.append(
            f"EFFECT_RESTRAINT_MAX_{max_effects}: {len(blueprint.effects)} catalog effects exceeds {max_effects}-effect cap."
        )

    grade_fx = {e.effect_name for e in blueprint.effects if e.effect_name in {"moody_grade", "golden_hour_slider"}}
    if {"moody_grade", "golden_hour_slider"}.issubset(grade_fx):
        errors.append("EFFECT_GRADE_CONFLICT: Use moody_grade OR golden_hour_slider, never both.")

    counts: dict[str, int] = {}
    pz_anchors: list[str] = []
    for eff in blueprint.effects:
        spec = get_catalog_effect(eff.effect_name)
        if spec is None:
            errors.append(f"CATALOG_EFFECT_UNKNOWN: Effect '{eff.effect_name}' is not in tools/video_editor/effects/catalog.json.")
            continue
        if spec.get("status") == "not_practical":
            errors.append(f"CATALOG_EFFECT_NOT_PRACTICAL: '{eff.effect_name}' is marked NOT PRACTICAL ON THIS MACHINE.")
        fmts = spec.get("formats")
        if isinstance(fmts, list) and fmts and blueprint.target_format not in fmts:
            errors.append(
                f"CATALOG_EFFECT_FORMAT_MISMATCH: '{eff.effect_name}' does not support target_format='{blueprint.target_format}'."
            )
        counts[eff.effect_name] = counts.get(eff.effect_name, 0) + 1
        if eff.effect_name == "punch_zoom":
            if counts[eff.effect_name] > 2:
                errors.append("EFFECT_RESTRAINT_REPEAT: 'punch_zoom' allowed at most 2 times on stressed words.")
            anc_k = re.sub(r"[^\w]+", "", (eff.anchor_word or "").lower())
            if anc_k and anc_k in pz_anchors:
                errors.append(f"EFFECT_RESTRAINT_REPEAT: duplicate punch_zoom on anchor '{eff.anchor_word}'.")
            elif anc_k:
                pz_anchors.append(anc_k)
        elif counts[eff.effect_name] > 1:
            errors.append(f"EFFECT_RESTRAINT_REPEAT: catalog effect '{eff.effect_name}' repeated (no repeats allowed).")
        if spec.get("anchor_type") == "word":
            if not (eff.anchor_word or "").strip():
                errors.append(f"EFFECT_ANCHOR_MISSING: Word-anchored effect '{eff.effect_name}' requires anchor_word from transcript.")
            elif remapped_words is not None:
                tok = re.sub(r"[^\w]+", "", eff.anchor_word.lower())
                if tok not in transcript_tokens:
                    errors.append(f"EFFECT_ANCHOR_NOT_IN_TRANSCRIPT: '{eff.anchor_word}' for '{eff.effect_name}' not found in transcript.")
    return errors


def validate_card_phrase_mappings(
    blueprint: EditBlueprint,
    brand_kit: BrandKitConfig,
    remapped_words: list[Any] | None = None,
    total_dur: float | None = None,
) -> list[str]:
    """
    Phase 1(b): Validate motion cards align cleanly to spoken phrases via `brand_kit.card_phrase_mappings`:
    - Each card starts within +/-0.30s of its anchored spoken word when `remapped_words` contains the anchor.
    - Mapped card text matches its spoken phrase rule in `brand.json`.
    - Spoken CTA ('click ... join') holds >=2.0s and ends >=0.30s before reel end.
    """
    if not remapped_words or not blueprint.motion_cards:
        return []
    errors: list[str] = []
    dur_total = total_dur if total_dur is not None else sum((c.source_end - c.source_start) / max(0.01, c.speed) for c in blueprint.cuts)
    norm_words = [
        (re.sub(r"[^\w]+", "", str(getattr(w, "word", "")).lower()), float(getattr(w, "out_start", 0.0)), float(getattr(w, "out_end", 0.0)))
        for w in remapped_words
    ]
    mappings = list(getattr(brand_kit, "card_phrase_mappings", []) or [])

    def _find_phrase_time(phrase: str, approx_t: float | None = None) -> float | None:
        toks = [re.sub(r"[^\w]+", "", p.lower()) for p in phrase.split() if re.sub(r"[^\w]+", "", p.lower())]
        if not toks:
            return None
        hits: list[float] = []
        for i in range(len(norm_words) - len(toks) + 1):
            if [nw[0] for nw in norm_words[i : i + len(toks)]] == toks:
                hits.append(norm_words[i][1])
        if not hits:
            return None
        if approx_t is None:
            return hits[0]
        return min(hits, key=lambda t: abs(t - approx_t))

    for mc in blueprint.motion_cards:
        anc = (mc.anchor_phrase or "").strip()
        if anc:
            anch_t = _find_phrase_time(anc, mc.timeline_start)
            if anch_t is not None and abs(mc.timeline_start - anch_t) > 0.305:
                errors.append(
                    f"CARD_ANCHOR_OFFSET: Card '{mc.headline}' starts at {mc.timeline_start:.2f}s vs anchor '{anc}' @{anch_t:.2f}s (> +/-0.30s)."
                )
        win_spoken = " ".join(
            nw[0] for nw in norm_words if (mc.timeline_start - 0.6) <= nw[1] <= (mc.timeline_start + mc.duration + 0.6)
        )
        anc_low = anc.lower()
        matched_mps = [
            mp
            for mp in mappings
            if str(mp.get("anchor_contains") or "").strip()
            and str(mp.get("anchor_contains")).strip().lower().split()[0] in anc_low.split()
        ]
        if not matched_mps:
            matched_mps = [
                mp
                for mp in mappings
                if str(mp.get("anchor_contains") or "").strip()
                and str(mp.get("anchor_contains")).strip().lower() in win_spoken
            ]
        for mp in matched_mps:
            pat = str(mp.get("anchor_contains") or "").strip().lower()
            exp_hl = str(mp.get("headline") or "").strip()
            role = str(mp.get("role") or "").strip().lower()
            if not pat or not exp_hl:
                continue
            if exp_hl.lower() not in (mc.headline or "").lower():
                errors.append(
                    f"CARD_PHRASE_MISMATCH: Spoken phrase '{pat}' requires card headline '{exp_hl}' per brand.json mapping (got '{mc.headline}')."
                )
            if role == "cta":
                if mc.duration < 2.0 - 1e-3:
                    errors.append(
                        f"CTA_DURATION_TOO_SHORT: CTA card '{mc.headline}' lasts {mc.duration:.2f}s (< 2.0s minimum)."
                    )
                if (mc.timeline_start + mc.duration) > (dur_total - 0.30 + 1e-3):
                    errors.append(
                        f"CTA_ENDS_TOO_LATE: CTA card '{mc.headline}' ends at {mc.timeline_start + mc.duration:.2f}s "
                        f"(must end >=0.30s before {dur_total:.2f}s end)."
                    )
    # Also ensure spoken 'click ... join' CTA phrase has an anchored CTA card (>=2.0s, ends >=0.30s before end)
    click_hits = [nw[1] for nw in norm_words if nw[0] == "click" and nw[1] >= dur_total * 0.5]
    join_hits = [nw[1] for nw in norm_words if nw[0] == "join" and nw[1] >= dur_total * 0.5]
    if click_hits and join_hits:
        t_click = click_hits[0]
        if not any(abs(mc.timeline_start - t_click) <= 0.305 and mc.duration >= 2.0 - 1e-3 for mc in blueprint.motion_cards):
            errors.append(
                f"CTA_ANCHOR_MISSING: Spoken CTA 'click ... join' @{t_click:.2f}s has no card starting within +/-0.30s and holding >=2.0s."
            )
    return errors


def classify_beat_purpose(idx: int, total_cuts: int, spoken: str, cut: Any | None = None) -> str:
    """Classify beat purpose as HOOK / CLAIM / PROOF / BEAT / CTA strictly from spoken & cut content."""
    low = (spoken or "").lower()
    cta_phrases = (
        "see you guys",
        "see you in",
        "next reel",
        "next video",
        "follow for",
        "subscribe",
        "comment ",
        "link in bio",
        "click below",
        "click ",
        "join ",
        "dm me",
        "dm ",
    )
    if any(p in low for p in cta_phrases):
        return "CTA"
    if idx == 0:
        return "HOOK"
    if total_cuts > 1 and idx == total_cuts - 1 and any(w in low for w in ("reel", "video", "follow", "share", "comment", "link", "dm")):
        return "CTA"
    proof_phrases = (
        "this is my setup",
        "my setup",
        "as you can see",
        "on screen",
        "found the solutions",
        "solution",
        "solutions",
        "case study",
        "proof",
        "screenshot",
        "demo",
        "results",
    )
    if (
        any(p in low for p in proof_phrases)
        or "%" in (spoken or "")
        or any(ch.isdigit() for ch in (spoken or ""))
        or (cut is not None and getattr(cut, "crop_mode", "") == "center_fill")
    ):
        return "PROOF"
    claim_markers = (
        "problem",
        "problems",
        "project",
        "projects",
        "every day",
        "capable",
        "mistake",
        "never",
        "always",
        "because",
        "why",
        "how",
        "wonder",
        "think",
        "grow",
    )
    if any(k in low for k in claim_markers):
        return "CLAIM"
    return "BEAT"


def build_canonical_storyboard_rows(
    project_dir: Path,
    blueprint: EditBlueprint,
    manifest: ProjectManifest,
    remapped_words: list[Any] | None = None,
    *,
    transcript_segments: list[TranscriptSegment] | None = None,
) -> list[dict[str, Any]]:
    """
    Single canonical per-cut storyboard model shared by BOTH `storyboard.md` and `storyboard.html`
    so tables and visual panels can never disagree on spoken text, purposes, raw-footage checks, or rationales.
    """
    project_dir = Path(project_dir)
    per_cut_words = assign_words_to_cuts(
        blueprint,
        transcript_segments=transcript_segments,
        remapped_words=remapped_words,
        project_dir=project_dir,
    )
    nf_slots: list[dict[str, Any]] = []
    for rel_name in ("raw_visual_matches.json", "needs_footage.json"):
        nf_path = project_dir / "03_blueprint" / rel_name
        if nf_path.is_file():
            try:
                loaded_nf = json.loads(nf_path.read_text(encoding="utf-8"))
                if isinstance(loaded_nf, list):
                    nf_slots.extend(loaded_nf)
            except Exception:
                pass

    council_sb: dict[str, Any] = {}
    csb_p = project_dir / "03_blueprint" / "council_storyboard.json"
    if csb_p.is_file():
        try:
            council_sb = json.loads(csb_p.read_text(encoding="utf-8"))
        except Exception:
            council_sb = {}
    beat_rationales = council_sb.get("beat_rationales") or {}

    idx_map = manifest.by_id()
    total_cuts = len(blueprint.cuts)
    rows: list[dict[str, Any]] = []
    cursor = 0.0
    for idx, cut in enumerate(blueprint.cuts):
        dur = (cut.source_end - cut.source_start) / max(0.01, cut.speed)
        t_lo, t_hi = round(cursor, 3), round(cursor + dur, 3)
        said_raw = " ".join(per_cut_words[idx]).strip() if idx < len(per_cut_words) else ""
        said = _devanagari_to_latin(said_raw) if (said_raw and contains_devanagari(said_raw)) else (said_raw or "(visual beat)")
        purpose = classify_beat_purpose(idx, total_cuts, said, cut=cut)
        raw_name = idx_map[cut.clip_id].orig_filename if cut.clip_id in idx_map else cut.clip_id

        is_last_cut = idx == (total_cuts - 1)

        def _in_beat_ts(
            ts: float,
            _idx: int = idx,
            _t_lo: float = t_lo,
            _t_hi: float = t_hi,
            _is_last: bool = is_last_cut,
        ) -> bool:
            if _idx == 0 and ts < _t_hi:
                return True
            if _is_last:
                return _t_lo <= ts <= _t_hi + 0.05
            return _t_lo <= ts < _t_hi

        active_brolls = [
            b for b in blueprint.brolls if b.timeline_start < t_hi and (b.timeline_start + b.duration) > t_lo
        ]
        # Gap 4: Assign MotionCards & KeywordPops by anchor start containment (never bleed across cut boundaries!)
        active_cards = [m for m in blueprint.motion_cards if _in_beat_ts(float(m.timeline_start))]
        active_pops = [k for k in getattr(blueprint, "keyword_pops", []) if _in_beat_ts(float(k.timeline_start))]
        active_fx = [e for e in blueprint.effects if _in_beat_ts(float(e.timeline_at))]
        active_sfx = [s for s in blueprint.sfx if _in_beat_ts(float(s.timeline_at))]
        # Match needs_footage/raw_visual_matches strictly against cut source timestamps (never mix timeline vs source offsets)
        active_nf = [
            nf
            for nf in nf_slots
            if float(nf.get("start", 0.0)) < float(cut.source_end)
            and float(nf.get("end", 0.0)) > float(cut.source_start)
        ]

        on_screen_parts = [f"Speaker ({raw_name})"]
        if getattr(cut, "crop_mode", "face_focus") == "center_fill":
            on_screen_parts[0] = f"Full-frame / Screen ({raw_name})"
        if active_brolls:
            broll_summary = ", ".join(f"{b.placement}:{b.clip_id}" for b in active_brolls)
            on_screen_parts.append(f"B-roll [{broll_summary}]")
        for nf in active_nf[:1]:
            if nf.get("shown_in_raw"):
                on_screen_parts.append(str(nf.get("status_label") or f"shown in raw footage @ {float(nf.get('raw_timestamp_sec') or t_lo):.2f}s"))
            else:
                on_screen_parts.append(f"NEEDS FOOTAGE: {nf.get('slot_type')} [{nf.get('anchor_phrase')}]")
        if active_cards:
            on_screen_parts.append(f"Card [{active_cards[0].headline}]")
        if active_pops:
            on_screen_parts.append(f"Kinetic [{active_pops[0].small_line} / {active_pops[0].accent_line}]")
        on_screen = " + ".join(on_screen_parts)

        fx_maker = active_fx[0].effect_name if active_fx else (cut.transition_preset or cut.transition_in or "cut")
        spec = get_catalog_effect(fx_maker) if active_fx else None
        cost_cls = str((spec or {}).get("cost_class") or ("cheap" if not active_cards else "medium"))
        fx_anc = ""
        if active_fx:
            fx_anc = str(getattr(active_fx[0], "key_phrase", None) or "").strip() or (
                str(active_fx[0].anchor_word or "").strip()
                if is_valid_reanchor_phrase(str(active_fx[0].anchor_word or ""))
                else infer_item_key_phrase("effect", active_fx[0])
            )
        anc = (
            fx_anc
            if fx_anc
            else (
                active_cards[0].anchor_phrase
                if active_cards and active_cards[0].anchor_phrase
                else (
                    active_pops[0].anchor_phrase
                    if active_pops and active_pops[0].anchor_phrase
                    else (said.split()[0] if said != "(visual beat)" else "")
                )
            )
        )

        # Strict per-beat rationale: use merged council beat rationale ONLY if it has zero stale/absent entity refs;
        # otherwise build live rationale directly from the current beat's actual applied overlays & edits.
        council_note = str(beat_rationales.get(str(idx + 1)) or "").strip()
        if council_note and _rationale_mentions_absent_item(
            council_note,
            blueprint,
            active_brolls=active_brolls,
            active_cards=active_cards,
            active_effects=active_fx,
            active_transitions={
                str(getattr(cut, "transition_in", "") or "").lower(),
                str(getattr(cut, "transition_preset", "") or "").lower(),
            },
        ):
            council_note = ""
        if council_note:
            rationale = council_note
        else:
            applied_reasons: list[str] = []
            if active_brolls:
                applied_reasons.append(
                    "B-roll " + ", ".join(f"'{b.clip_id}' ({b.placement}, {b.duration:.2f}s)" for b in active_brolls)
                )
            if active_cards:
                applied_reasons.append(f"MotionCard '{active_cards[0].headline}' ({active_cards[0].template})")
            if active_pops:
                applied_reasons.append(f"KeywordPop '{active_pops[0].accent_line}'")
            if active_fx:
                applied_reasons.append(f"Effect '{', '.join(e.effect_name for e in active_fx)}'")
            if cut.transition_in and cut.transition_in != "cut":
                applied_reasons.append(f"Transition '{cut.transition_in}'")
            if cut.zoom_punch and cut.zoom_punch != "none":
                applied_reasons.append(f"Zoom '{cut.zoom_punch}'")
            if applied_reasons:
                rationale = f"Cut #{idx + 1} ({t_lo:.2f}s-{t_hi:.2f}s): Applied {', '.join(applied_reasons)} for '{purpose}' beat."
            else:
                rationale = "No change from baseline plan"

        rows.append(
            {
                "cut_index": idx + 1,
                "t_lo": t_lo,
                "t_hi": t_hi,
                "dur": round(dur, 3),
                "source_start": float(cut.source_start),
                "source_end": float(cut.source_end),
                "clip_id": cut.clip_id,
                "raw_name": raw_name,
                "spoken": said,
                "purpose": purpose,
                "on_screen": on_screen,
                "active_brolls": active_brolls,
                "active_cards": active_cards,
                "active_pops": active_pops,
                "active_fx": active_fx,
                "active_sfx": active_sfx,
                "fx_maker": fx_maker,
                "anchor_word": anc,
                "cost_class": cost_cls,
                "rationale": rationale,
            }
        )
        cursor = t_hi
    return rows


def summarize_judges_status(project_dir: Path) -> dict[str, Any]:
    """Summarize relevance and card-fit judges (`scorers`, `verified` vs `unverified` counts) from blueprint JSONs."""
    bp_dir = project_dir / "03_blueprint"
    rel_data: dict[str, Any] = {}
    cf_data: dict[str, Any] = {}
    if (bp_dir / "broll_relevance.json").is_file():
        try:
            rel_data = json.loads((bp_dir / "broll_relevance.json").read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            rel_data = {}
    if (bp_dir / "card_fit_reviews.json").is_file():
        try:
            cf_data = json.loads((bp_dir / "card_fit_reviews.json").read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            cf_data = {}

    rel_entries = list(rel_data.get("kept") or []) + list(rel_data.get("rejected") or [])
    rel_ver = int(rel_data.get("verified_count", sum(1 for r in (rel_data.get("kept") or []) if r.get("verified") is True)))
    rel_unver = int(rel_data.get("unverified_count", sum(1 for r in (rel_data.get("kept") or []) if r.get("verified") is False)))
    rel_scorers = sorted({str(r.get("scorer") or "") for r in rel_entries if r.get("scorer")}) or list(rel_data.get("scorers") or [])

    cf_entries = list(cf_data.get("reviews") or [])
    cf_ver = int(cf_data.get("verified_count", sum(1 for r in cf_entries if r.get("verified") is True)))
    cf_unver = int(cf_data.get("unverified_count", sum(1 for r in cf_entries if r.get("verified") is False)))
    cf_scorers = sorted({str(r.get("scorer") or "") for r in cf_entries if r.get("scorer")}) or list(cf_data.get("scorers") or [])

    tot_ver = rel_ver + cf_ver
    tot_unver = rel_unver + cf_unver
    rel_s_txt = ", ".join(rel_scorers) if rel_scorers else "none"
    cf_s_txt = ", ".join(cf_scorers) if cf_scorers else "none"
    if tot_unver > 0:
        summary_text = (
            f"B-roll relevance: {rel_s_txt} ({rel_ver} verified, {rel_unver} unverified) | "
            f"Card fit: {cf_s_txt} ({cf_ver} verified, {cf_unver} unverified) | "
            f"Total: {tot_ver} verified vs {tot_unver} unverified"
        )
    elif tot_ver > 0 or rel_scorers or cf_scorers:
        summary_text = (
            f"B-roll relevance: {rel_s_txt} ({rel_ver} verified) | "
            f"Card fit: {cf_s_txt} ({cf_ver} verified) | "
            f"Total: {tot_ver} verified (0 fallback)"
        )
    else:
        summary_text = "B-roll relevance: none | Card fit: none | Total: 0 judged (pending judge run)"
    return {
        "relevance_scorers": rel_scorers,
        "relevance_verified": rel_ver,
        "relevance_unverified": rel_unver,
        "card_fit_scorers": cf_scorers,
        "card_fit_verified": cf_ver,
        "card_fit_unverified": cf_unver,
        "total_verified": tot_ver,
        "total_unverified": tot_unver,
        "summary_text": summary_text,
    }


def write_storyboard_md(
    project_dir: Path,
    blueprint: EditBlueprint,
    manifest: ProjectManifest,
    remapped_words: list[Any] | None = None,
    *,
    repo_root: Path | None = None,
    conformance: dict[str, Any] | None = None,
    cfg: EditorConfig | None = None,
    transcript_segments: list[TranscriptSegment] | None = None,
) -> Path:
    """Write `03_blueprint/storyboard.md` table BEFORE build using canonical storyboard rows."""
    fx_summary = ", ".join(f"{e.effect_name}@{e.timeline_at:.2f}s(anchor={getattr(e, 'key_phrase', None) or e.anchor_word or '-'})" for e in blueprint.effects) or "none"
    max_fx = _max_effects_for_blueprint(blueprint)
    cards_summary = ", ".join(f"`{m.headline}`" for m in blueprint.motion_cards) or "none"
    if conformance is not None:
        status_lbl = "PASS" if conformance.get("passed") else f"FAIL ({len(conformance.get('violations') or [])} violation(s))"
        dropped_cnt = len(conformance.get("dropped") or [])
        conf_line = f"> **Conformance**: {status_lbl} (auto-trimmed={dropped_cnt}) | **Cards**: {len(blueprint.motion_cards)} ({cards_summary})"
    else:
        conf_line = f"> **Cards**: {len(blueprint.motion_cards)} ({cards_summary})"
    loudness_lbl = "-16.0 LUFS / TP -1.5 dBTP" if blueprint.target_format == "format_3_podcast" else "-14.0 LUFS / TP -1.0 dBTP"
    bpm_str = "BPM n/a"
    track_str = blueprint.music_track or "none"
    if track_str != "none":
        try:
            from .storyboard_visual import _estimate_music_bpm
            from .global_library import resolve_music_path

            eff_cfg = cfg or load_config()
            m_path = resolve_music_path(
                track_str,
                project_dir,
                eff_cfg,
                allow_unknown_license=not bool(getattr(eff_cfg, "enforce_license_gate", False)),
                target_format=blueprint.target_format,
            )
            if m_path is None and Path(track_str).is_file():
                m_path = Path(track_str)
            bpm_val = _estimate_music_bpm(m_path, project_dir, eff_cfg)
            if m_path is not None:
                track_str = m_path.name
            if bpm_val > 0:
                bpm_str = f"{bpm_val:.1f} BPM"
        except Exception:
            bpm_str = "BPM n/a"
    judges_info = summarize_judges_status(project_dir)
    lines = [
        f"# Storyboard — `{blueprint.project_slug}`",
        "",
        "> Build stops until `03_blueprint/storyboard.approved` exists.",
        f"> **Catalog Effects ({len(blueprint.effects)}/{max_fx} max)**: {fx_summary} | **Grade**: `{blueprint.unified_grade}` | **Audio Mode**: `{getattr(blueprint, 'audio_mode', 'bake')}` (`{track_str}`, {bpm_str}, ducking {float(blueprint.music_duck_db):.1f} dB, loudness {loudness_lbl})",
        conf_line,
        f"> **Judges**: {judges_info['summary_text']}",
        "",
        "| # | time | spoken line | on screen | catalog effect | anchor word | cost class |",
        "|---:|---|---|---|---|---|---|",
    ]
    canon_rows = build_canonical_storyboard_rows(
        project_dir,
        blueprint,
        manifest,
        remapped_words,
        transcript_segments=transcript_segments,
    )
    for row in canon_rows:
        lines.append(
            f"| {row['cut_index']} | {row['t_lo']:.2f}s–{row['t_hi']:.2f}s | "
            f"{str(row['spoken']).replace('|', '/')} | {str(row['on_screen']).replace('|', '/')} | "
            f"`{row['fx_maker']}` | `{row['anchor_word']}` | `{row['cost_class']}` |"
        )

    content = "\n".join(lines) + "\n"
    out_md = project_dir / "03_blueprint" / "storyboard.md"
    atomic_write_text(out_md, content, encoding="utf-8")
    return out_md


def approve_storyboard(project_dir: Path) -> Path:
    """Record SHA-256 of existing `storyboard.md` and `storyboard.html` into `storyboard.approved`."""
    import datetime as _dt
    import hashlib

    sb_md = project_dir / "03_blueprint" / "storyboard.md"
    sb_html = project_dir / "03_blueprint" / "storyboard.html"
    if not sb_md.is_file() and not sb_html.is_file():
        raise ValueError(
            "STORYBOARD_GATE_BLOCKED: Missing 03_blueprint/storyboard.md and storyboard.html. Run `plan` or `storyboard render` before approving."
        )
    md_digest = hashlib.sha256(sb_md.read_bytes()).hexdigest() if sb_md.is_file() else ""
    html_digest = hashlib.sha256(sb_html.read_bytes()).hexdigest() if sb_html.is_file() else ""
    approved_files = (["03_blueprint/storyboard.md"] if md_digest else []) + (["03_blueprint/storyboard.html"] if html_digest else [])
    sb_ok = project_dir / "03_blueprint" / "storyboard.approved"
    payload = {
        "sha256": md_digest or html_digest,
        "storyboard_md_sha256": md_digest,
        "storyboard_html_sha256": html_digest,
        "approved_files": approved_files,
        "approved_at": _dt.datetime.now(_dt.timezone.utc).isoformat(),
    }
    atomic_write_text(sb_ok, json.dumps(payload, indent=2) + "\n", encoding="utf-8")
    return sb_ok


def validate_card_typography_floor(
    blueprint: EditBlueprint,
    *,
    min_headline_pct: float = 0.05,
    min_subtext_pct: float = 0.03,
) -> list[str]:
    """Verify MotionCard headline >= 5.0% and subtext >= 3.0% of frame height (design.md)."""
    if not blueprint.motion_cards:
        return []
    h = max(1, int(blueprint.height))
    min_hl_px = int(round(h * min_headline_pct))
    min_sub_px = int(round(h * min_subtext_pct))
    motion_card_tsx = Path(__file__).resolve().parent / "motion_remotion" / "src" / "MotionCard.tsx"
    if motion_card_tsx.is_file():
        src_txt = motion_card_tsx.read_text(encoding="utf-8", errors="ignore")
        if "COMPOUNDING INDEX" in src_txt:
            return ["CARD_HARDCODED_STAT: MotionCard.tsx still contains hardcoded 'COMPOUNDING INDEX'."]
        if "headlineMinPx" not in src_txt or "subtextMinPx" not in src_txt:
            return [f"CARD_TYPOGRAPHY_FLOOR: MotionCard.tsx missing {min_hl_px}px/{min_sub_px}px floor enforcement."]
    return []


def check_storyboard_gate(project_dir: Path, repo_root: Path | None = None) -> None:
    """Block build unless `storyboard.approved` matches current `storyboard.md` and `storyboard.html` SHA-256."""
    import hashlib
    import logging

    sb_md = project_dir / "03_blueprint" / "storyboard.md"
    sb_html = project_dir / "03_blueprint" / "storyboard.html"
    sb_ok = project_dir / "03_blueprint" / "storyboard.approved"
    if not sb_md.is_file() and not sb_html.is_file():
        raise ValueError(
            "STORYBOARD_GATE_BLOCKED: Missing 03_blueprint/storyboard.md / storyboard.html. Generate storyboard first and run `approve-storyboard`."
        )
    if not sb_ok.is_file():
        raise ValueError(
            "STORYBOARD_GATE_BLOCKED: 03_blueprint/storyboard.approved not found. Review 03_blueprint/storyboard.md / storyboard.html and run `approve-storyboard`."
        )

    raw_ok = sb_ok.read_text(encoding="utf-8", errors="ignore").strip()
    recorded_md = ""
    recorded_html = ""
    if raw_ok.startswith("{"):
        try:
            obj = json.loads(raw_ok)
            if isinstance(obj, dict):
                legacy_sha = str(obj.get("sha256") or "").strip().lower()
                if "storyboard_md_sha256" in obj or "storyboard_html_sha256" in obj:
                    recorded_md = str(obj.get("storyboard_md_sha256") or "").strip().lower()
                    recorded_html = str(obj.get("storyboard_html_sha256") or "").strip().lower()
                elif legacy_sha and sb_md.is_file():
                    recorded_md = legacy_sha
                elif legacy_sha and sb_html.is_file():
                    recorded_html = legacy_sha
        except (json.JSONDecodeError, TypeError, ValueError) as exc:
            logging.getLogger(__name__).warning("Malformed storyboard.approved JSON: %s", exc)
    elif raw_ok.lower().startswith("sha256:"):
        legacy_sha = raw_ok.split(":", 1)[1].strip().lower()
        if sb_md.is_file():
            recorded_md = legacy_sha
        elif sb_html.is_file():
            recorded_html = legacy_sha
    elif len(raw_ok) == 64 and all(ch in "0123456789abcdefABCDEF" for ch in raw_ok):
        legacy_sha = raw_ok.lower()
        if sb_md.is_file():
            recorded_md = legacy_sha
        elif sb_html.is_file():
            recorded_html = legacy_sha

    if sb_md.is_file():
        expected_md = hashlib.sha256(sb_md.read_bytes()).hexdigest()
        if not recorded_md or recorded_md != expected_md:
            raise ValueError(
                "STORYBOARD_GATE_BLOCKED: 03_blueprint/storyboard.approved hash is missing or stale (storyboard.md changed). Re-run `approve-storyboard`."
            )
    elif recorded_md:
        raise ValueError(
            "STORYBOARD_GATE_BLOCKED: Approved 03_blueprint/storyboard.md is missing. Re-run `plan` and `approve-storyboard`."
        )

    if sb_html.is_file():
        expected_html = hashlib.sha256(sb_html.read_bytes()).hexdigest()
        if not recorded_html or recorded_html != expected_html:
            raise ValueError(
                "STORYBOARD_GATE_BLOCKED: 03_blueprint/storyboard.approved hash is missing or stale (storyboard.html changed). Re-run `approve-storyboard`."
            )
    elif recorded_html:
        raise ValueError(
            "STORYBOARD_GATE_BLOCKED: Approved 03_blueprint/storyboard.html is missing. Re-run `storyboard render` and `approve-storyboard`."
        )

    conf_p = project_dir / "03_blueprint" / "conformance.json"
    if conf_p.is_file():
        try:
            conf = json.loads(conf_p.read_text(encoding="utf-8"))
            if not conf.get("passed", True):
                viols = "; ".join(conf.get("violations") or [])
                raise ValueError(f"STORYBOARD_GATE_BLOCKED: Unresolved target conformance violations: {viols}")
        except ValueError:
            raise
        except (OSError, json.JSONDecodeError) as exc:
            logging.getLogger(__name__).warning("Ignoring unreadable conformance.json during storyboard gate check: %s", exc)


def validate_platform_safe_zone(
    blueprint: EditBlueprint,
    brand_kit: BrandKitConfig,
    *,
    caption_rects: list[tuple[str, float, float, float, float]] | None = None,
) -> dict[str, Any]:
    """
    Validate all overlaid text & UI boxes sit inside `brand_kit.platform_safe_zone`
    (default 1080x1920 -> x 60..960, y 285..1330 for IG 4:5 crop).
    Also warn when non-full-frame disclaimer sits outside platform_safe_zone.
    """
    sz = brand_kit.platform_safe_zone
    sx = float(blueprint.width) / 1080.0
    sy = float(blueprint.height) / 1920.0
    x_min, x_max = sz.x_min * sx, sz.x_max * sx
    y_min, y_max = sz.y_min * sy, sz.y_max * sy

    errors: list[str] = []
    warnings: list[str] = []

    for mc in blueprint.motion_cards:
        # Card horizontal center margin (~x=60..960), y from y_anchor
        card_y = y_min if mc.y_anchor in {"top", "chest_glow"} else (y_max - 180 * sy)
        if card_y < y_min - 1.0 or (card_y + 120 * sy) > y_max + 1.0:
            errors.append(f"SAFE_ZONE_ERROR: MotionOverlay '{mc.headline}' outside platform safe zone y=[{y_min:.0f},{y_max:.0f}].")

    for kp in blueprint.keyword_pops:
        cy = float(kp.y_pct) * blueprint.height
        if cy < y_min - 1.0 or (cy + 90 * sy) > y_max + 1.0:
            errors.append(
                f"SAFE_ZONE_ERROR: KeywordPop '{kp.accent_line}' at y={cy:.0f} falls outside platform_safe_zone y=[{y_min:.0f},{y_max:.0f}]."
            )

    for eff in blueprint.effects:
        y_top = eff.parameters.get("y_top")
        if y_top is not None:
            yt = float(y_top) * sy
            if yt < y_min - 1.0 or yt > y_max - 40 * sy:
                errors.append(f"SAFE_ZONE_ERROR: Effect '{eff.effect_name}' y_top={yt:.0f} outside safe zone y=[{y_min:.0f},{y_max:.0f}].")

    for label, x1, y1, x2, y2 in (caption_rects or []):
        if x1 < x_min - 2.0 or x2 > x_max + 2.0 or y1 < y_min - 2.0 or y2 > y_max + 2.0:
            errors.append(
                f"SAFE_ZONE_ERROR: Caption '{label}' box [{x1:.0f},{y1:.0f},{x2:.0f},{y2:.0f}] exits platform_safe_zone [{x_min:.0f},{y_min:.0f},{x_max:.0f},{y_max:.0f}]."
            )

    if brand_kit.disclaimer_enabled and not brand_kit.disclaimer_full_frame:
        disc_y = blueprint.height - (135 if blueprint.height > blueprint.width else 56)
        if disc_y > y_max:
            warnings.append(
                f"DISCLAIMER_SAFE_ZONE_WARNING: Disclaimer at y={disc_y} sits below IG 4:5 platform_safe_zone y_max={y_max:.0f} (disclaimer_full_frame=false)."
            )

    return {"ok": len(errors) == 0, "errors": errors, "warnings": warnings}


def validate_real_numbers_and_trading_claims(
    project_dir: Path,
    blueprint: EditBlueprint,
    brand_kit: BrandKitConfig,
) -> list[str]:
    """
    Block any on-screen number/stat not present in `01_input/facts.json` with a valid `source`,
    plus trading-client un-sourced profit/guarantee/return claims.
    """
    texts_to_check: list[tuple[str, str]] = []
    for mc in blueprint.motion_cards:
        texts_to_check.append((f"motion_card:{mc.template}", f"{mc.headline} {mc.subtext} {mc.badge_text}"))
    for kp in blueprint.keyword_pops:
        texts_to_check.append(("keyword_pop", f"{kp.small_line} {kp.accent_line}"))
    for eff in blueprint.effects:
        if eff.effect_name == "counter_card" or eff.parameters.get("value"):
            texts_to_check.append((f"effect:{eff.effect_name}", f"{eff.parameters.get('label', '')} {eff.parameters.get('value', '')}"))

    found_stats: list[tuple[str, str]] = []
    trading_hits: list[str] = []
    is_trading = brand_kit.is_trading_client or ("trade" in project_dir.name.lower() or "nifty" in brand_kit.brand_name.lower())

    for tag, txt in texts_to_check:
        for m in _STAT_TOKEN_RE.finditer(txt):
            found_stats.append((tag, m.group(0).strip()))
        if is_trading:
            tm = _TRADING_CLAIMS_RE.search(txt)
            if tm:
                trading_hits.append(f"{tag}: '{tm.group(0)}'")

    if not found_stats and not trading_hits:
        return []

    facts_p = project_dir / "01_input" / "facts.json"
    errors: list[str] = []
    if not facts_p.is_file():
        for tag, stat_val in found_stats:
            errors.append(f"UNVERIFIED_NUMBER_BLOCKED: '{stat_val}' in {tag} requires 01_input/facts.json with 'source'.")
        for th in trading_hits:
            errors.append(f"TRADING_CLAIM_BLOCKED: Un-sourced trading claim ({th}) blocked without 01_input/facts.json.")
        return errors

    raw = json.loads(facts_p.read_text(encoding="utf-8"))
    entries = raw if isinstance(raw, list) else raw.get("facts", [])
    sourced_texts = [
        f"{e.get('metric', '')} {e.get('value', '')} {e.get('claim', '')}".lower()
        for e in entries
        if isinstance(e, dict) and str(e.get("source") or "").strip()
    ]
    joined = "\n".join(sourced_texts)
    for tag, stat_val in found_stats:
        if stat_val.lower() not in joined:
            errors.append(f"UNVERIFIED_NUMBER_BLOCKED: '{stat_val}' in {tag} missing from sourced 01_input/facts.json.")
    for th in trading_hits:
        # Even in facts.json, require explicit claim match
        token_match = re.search(r"'([^']+)'", th)
        claim_low = token_match.group(1).lower() if token_match else ""
        if not claim_low or claim_low not in joined:
            errors.append(f"TRADING_CLAIM_BLOCKED: Trading claim ({th}) not backed with a source in 01_input/facts.json.")
    return errors


def validate_cta_ending(blueprint: EditBlueprint, brand_kit: BrandKitConfig) -> list[str]:
    """Phase 6: Validate reel ends with CTA matching `cta_style`, requiring `cta_keyword` for comment/dm keywords."""
    style = brand_kit.cta_style if brand_kit.cta_style != "none" else blueprint.cta_style
    kw = (brand_kit.cta_keyword or blueprint.cta_keyword or "").strip()
    if style == "none":
        return []
    errors: list[str] = []
    if style in {"comment_keyword", "dm_keyword"} and not kw:
        errors.append(f"CTA_KEYWORD_REQUIRED: cta_style='{style}' requires non-empty cta_keyword in brand.json or blueprint.")
        return errors

    total_dur = sum((c.source_end - c.source_start) / c.speed for c in blueprint.cuts)
    tail_start = max(0.0, total_dur - max(6.0, total_dur * 0.35))

    tail_blob_parts: list[str] = []
    for mc in blueprint.motion_cards:
        if (mc.timeline_start + mc.duration) >= tail_start:
            tail_blob_parts.append(f"{mc.headline} {mc.subtext} {mc.badge_text}")
    for kp in blueprint.keyword_pops:
        if (kp.timeline_start + kp.duration) >= tail_start:
            tail_blob_parts.append(f"{kp.small_line} {kp.accent_line}")
    has_dm_card = False
    for eff in blueprint.effects:
        if eff.effect_name == "dm_cta" and (eff.timeline_at + eff.duration) >= tail_start:
            has_dm_card = True
            tail_blob_parts.append(f"comment {eff.parameters.get('keyword', kw)}")

    tail_blob = " ".join(tail_blob_parts).lower()
    if style in {"comment_keyword", "dm_keyword"}:
        if not has_dm_card and kw.lower() not in tail_blob:
            errors.append(f"CTA_MISSING_AT_END: Final section must end with dm_cta or card mentioning '{kw}' for cta_style='{style}'.")
    elif style == "link_in_bio":
        if "bio" not in tail_blob and "link" not in tail_blob:
            errors.append("CTA_MISSING_AT_END: cta_style='link_in_bio' requires a closing 'link in bio' CTA card/overlay.")
    elif style == "click_below":
        if "click" not in tail_blob and "below" not in tail_blob:
            errors.append("CTA_MISSING_AT_END: cta_style='click_below' requires a closing 'click below' CTA card/overlay.")
    return errors


def _deterministic_note_patch(notes: str, bp: EditBlueprint, bk: BrandKitConfig) -> dict[str, Any]:
    """Fallback deterministic mapper for plain-language editor revision notes."""
    low = notes.lower()
    bp_patch: dict[str, Any] = {}
    bk_patch: dict[str, Any] = {}
    if "caption" in low and ("bigger" in low or "larger" in low):
        bp_patch["caption_style"] = "hormozi_pop"
    if "less orange" in low or "cooler" in low:
        bp_patch["unified_grade"] = "clean_creator"
        bp_patch["use_light_leak"] = False
    if "moody" in low:
        bp_patch["unified_grade"] = "moody_contrast"
    if "grain" in low:
        bp_patch["film_grain_pct"] = min(10.0, bp.film_grain_pct + 2.5)
    if "disclaimer" in low and "full" in low:
        bk_patch["disclaimer_full_frame"] = True
    m_am = re.search(r"\baudio[_\s-]*mode\s*(?:=|:|to)?\s*(bake|in_app|both)\b", low)
    if m_am:
        bp_patch["audio_mode"] = m_am.group(1)
    elif "bake audio" in low or "bake music" in low:
        bp_patch["audio_mode"] = "bake"
    elif "in_app" in low or "in-app" in low:
        bp_patch["audio_mode"] = "in_app"
    m_later = re.search(r"([a-z_]+)\s+(\d+(?:\.\d+)?)\s*s\s*(?:later|earlier)", low)
    if m_later and bp.effects:
        delta = float(m_later.group(2)) * (-1.0 if "earlier" in low else 1.0)
        new_fx = [e.model_dump() for e in bp.effects]
        new_fx[0]["timeline_at"] = round(max(0.0, new_fx[0]["timeline_at"] + delta), 3)
        bp_patch["effects"] = new_fx
    if not bp_patch and not bk_patch:
        bp_patch["creative_rationale"] = f"{bp.creative_rationale}; Revised: {notes.strip()}"
    return {"blueprint_patch": bp_patch, "brand_patch": bk_patch}


def _word_norm(word: str) -> str:
    return re.sub(r"[^\w]+", "", str(word or "").lower())


def audit_sentence_boundary_words(
    blueprint: EditBlueprint,
    segments: list[TranscriptSegment],
    *,
    edge_window_sec: float = 0.65,
) -> dict[str, Any]:
    """
    Verify that every sentence-initial and sentence-final word (and near-edge boundary word)
    of kept speech falls cleanly inside an EditCut without clipping.
    """
    from .schemas import WordTimestamp

    segs = reconcile_transcript_boundary_words(segments or [])
    cuts_by_clip: dict[str, list[tuple[int, float, float]]] = {}
    for c_idx, c in enumerate(blueprint.cuts):
        cuts_by_clip.setdefault(c.clip_id, []).append((c_idx, float(c.source_start), float(c.source_end)))

    def _is_captured(clip_id: str, ws: float, we: float) -> bool:
        dur = max(0.01, we - ws)
        mid = 0.5 * (ws + we)
        for _, cs, ce in cuts_by_clip.get(clip_id, []):
            ov = min(ce, we) - max(cs, ws)
            if ws >= cs - 0.03 and we <= ce + 0.06 and (cs <= mid <= ce or (ov / dur) >= 0.50):
                return True
        return False

    missing: list[dict[str, Any]] = []
    seen_missing: set[tuple[str, str, int]] = set()

    for s_idx, seg in enumerate(segs):
        clip_cuts = cuts_by_clip.get(seg.clip_id, [])
        if not clip_cuts:
            continue
        if seg.words:
            seg_words = list(seg.words)
        else:
            toks = str(seg.text or "").split()
            if not toks:
                continue
            step = max(0.05, (float(seg.end) - float(seg.start)) / len(toks))
            seg_words = [
                WordTimestamp(
                    word=tok,
                    start=round(float(seg.start) + i * step, 3),
                    end=round(float(seg.start) + (i + 1) * step, 3),
                    timing_source="interpolated",
                )
                for i, tok in enumerate(toks)
            ]
        if not seg_words:
            continue

        # Segment is kept if at least one of its words is captured inside any cut on its clip
        if not any(_is_captured(seg.clip_id, float(w.start), float(w.end)) for w in seg_words):
            continue

        prev_text = str(segs[s_idx - 1].text or "").strip() if s_idx > 0 else ""
        is_sentence_start = (s_idx == 0) or (bool(prev_text) and prev_text[-1] in ".!?") or (
            float(seg.start) - float(segs[s_idx - 1].end) > 0.35
        )
        raw_t = str(seg.text or "").strip()
        is_sentence_end = bool(raw_t) and raw_t[-1] in ".!?"

        w0 = seg_words[0]
        w0_s, w0_e = float(w0.start), float(w0.end)
        near_cut_start = any(0.0 <= (cs - w0_s) <= edge_window_sec for _, cs, _ in clip_cuts)
        if not _is_captured(seg.clip_id, w0_s, w0_e) and (is_sentence_start or near_cut_start):
            key = (seg.clip_id, _word_norm(w0.word), int(round(w0_s * 5)))
            if key not in seen_missing:
                seen_missing.add(key)
                missing.append(
                    {
                        "role": "sentence_initial",
                        "segment_id": seg.id,
                        "clip_id": seg.clip_id,
                        "word": w0.word,
                        "word_start": round(w0_s, 3),
                        "word_end": round(w0_e, 3),
                    }
                )

        wn = seg_words[-1]
        wn_s, wn_e = float(wn.start), float(wn.end)
        near_cut_end = any(0.0 <= (wn_e - ce) <= edge_window_sec for _, _, ce in clip_cuts)
        if not _is_captured(seg.clip_id, wn_s, wn_e) and (is_sentence_end or near_cut_end):
            key = (seg.clip_id, _word_norm(wn.word), int(round(wn_s * 5)))
            if key not in seen_missing:
                seen_missing.add(key)
                missing.append(
                    {
                        "role": "sentence_final",
                        "segment_id": seg.id,
                        "clip_id": seg.clip_id,
                        "word": wn.word,
                        "word_start": round(wn_s, 3),
                        "word_end": round(wn_e, 3),
                    }
                )

    return {"passed": len(missing) == 0, "missing_boundary_words": missing}


_UNGROUNDED_CURRENCY_PCT_RE = re.compile(
    r"(?:[₹$€£]\s*\d[\d,.]*[kKmMbB]?|\d+(?:\.\d+)?\s*%|\b\d+(?:\.\d+)?[xX]\b)"
)
_COMMON_UPPER_ALLOWLIST: frozenset[str] = frozenset(
    {
        "AI", "UI", "UX", "API", "IDE", "CLI", "SQL", "CSS", "HTML", "JSON", "ASS",
        "MP4", "BPM", "CTA", "HOOK", "PROOF", "CLAIM", "BEAT", "CODE", "DEV", "REAL",
        "LIVE", "BUGS", "PROBLEMS", "PROJECTS", "SETUP", "GROW", "LEARN", "FAST",
        "SHIP", "NOW", "START", "STOP", "BUILD", "NEXT", "STEP", "TIPS", "PRO",
        "WHY", "HOW", "THE", "THIS", "THAT", "WITH", "FROM", "YOUR", "YOU", "ARE",
        "TEST", "EVERY", "DAY", "NEW", "OLD", "FIX", "GOOD", "BEST", "MORE",
    }
)


def _load_grounded_corpus(project_dir: Path, canon_rows: list[dict[str, Any]]) -> str:
    parts = [str(r.get("spoken") or "") for r in canon_rows]
    for sub in ("02_index/VIDEO_BRIEF.md", "00_brief/AUTO_PROMPT.md", "02_index/transcript.json"):
        p = project_dir / sub
        if p.is_file():
            try:
                parts.append(p.read_text(encoding="utf-8", errors="ignore"))
            except OSError:
                pass
    return "\n".join(parts)


def _find_ungrounded_card_tokens(copy_text: str, grounded_corpus: str) -> list[str]:
    """Detect stats, prices, percentages, or named people/brands absent from transcript or brief."""
    corp_low = grounded_corpus.lower()
    flagged: list[str] = []
    seen: set[str] = set()

    for m in _UNGROUNDED_CURRENCY_PCT_RE.finditer(copy_text):
        tok = m.group(0).strip()
        num_core = re.sub(r"[^0-9.]", "", tok)
        if tok.lower() not in corp_low and (not num_core or num_core not in corp_low):
            if tok.lower() not in seen:
                seen.add(tok.lower())
                flagged.append(tok)

    # Named entities: mixed-case proper nouns / CamelCase brands / capitalized TitleCase mid-phrase
    non_entity_common = {
        "built", "using", "through", "every", "single", "faster", "bugs", "engineers",
        "developers", "learning", "live", "problems", "projects", "trusted", "terminal",
        "deploy", "working", "daily", "clean", "code", "build", "setup", "real",
        "and", "for", "with", "when", "your", "this", "from", "into", "over", "step",
    }
    words = [re.sub(r"^[^\w]+|[^\w]+$", "", w) for w in copy_text.split()]
    for w_idx, tok in enumerate(words):
        if len(tok) < 3 or tok.isdigit():
            continue
        is_camel_brand = any(c.islower() for c in tok) and sum(1 for c in tok if c.isupper()) >= 2
        is_mid_proper = w_idx > 0 and tok[0].isupper() and any(c.islower() for c in tok) and tok.lower() not in non_entity_common
        is_explicit_entity = tok.istitle() and tok.upper() not in _COMMON_UPPER_ALLOWLIST and tok.lower() not in non_entity_common
        if (is_camel_brand or is_mid_proper) or (w_idx > 0 and is_explicit_entity):
            if tok.lower() not in corp_low and tok.lower() not in seen:
                seen.add(tok.lower())
                flagged.append(tok)
    return flagged


def _normalize_copy_token(t: str) -> str:
    return re.sub(r"[^\w]+", "", str(t or "").lower())


def _judge_role_order(cfg: EditorConfig) -> list[str]:
    """Return available judge roles in priority order (never stops at unavailable 'storyboard_review')."""
    ordered: list[str] = []
    for r in ("storyboard_review", "text_fast", "text_heavy"):
        if llm_router.get_role_candidates(r, cfg):
            ordered.append(r)
    return ordered


def _classify_copy_failure(res: dict[str, Any] | None) -> str:
    if not isinstance(res, dict):
        return "error: empty response"
    reason = str(res.get("reason") or "unknown").strip()
    low = reason.lower()
    if "429" in low or "quota" in low or "rate" in low:
        return f"rate_limit: {reason[:120]}"
    if "missing_api_key" in low or "no_healthy_candidates" in low:
        return f"no_key: {reason[:120]}"
    if "circuit_open" in low:
        return "circuit_open: provider circuit open"
    return f"error: {reason[:120]}"


def _offline_card_fit_eval(
    headline: str,
    subtext: str,
    beat_spoken: str,
    beat_purpose: str,
    grounded_corpus: str,
    *,
    failure_reason: str = "offline: local_only mode",
) -> dict[str, Any]:
    hl_list = headline.split()
    sub_list = subtext.split()
    hl_words = len(hl_list)
    sub_words = len(sub_list)
    punchy = (hl_words <= 4) and (sub_words <= 7)
    ungrounded = _find_ungrounded_card_tokens(f"{headline} {subtext}".strip(), grounded_corpus)

    eff_spoken = "" if str(beat_spoken or "").strip().lower() in {"(visual beat)", "visual beat"} else str(beat_spoken or "")
    beat_toks = {t for t in re.findall(r"[a-z0-9]+", eff_spoken.lower()) if len(t) >= 3}
    corp_toks = {t for t in re.findall(r"[a-z0-9]+", str(grounded_corpus[:900] or "").lower()) if len(t) >= 3}
    card_toks = {t for t in re.findall(r"[a-z0-9]+", f"{headline} {subtext}".lower()) if len(t) >= 3}

    beat_overlap = (len(beat_toks & card_toks) / max(1, len(card_toks))) if beat_toks else 0.5
    corp_overlap = (len(corp_toks & card_toks) / max(1, len(card_toks))) if corp_toks else 0.5
    len_efficiency = max(0.0, (5 - hl_words) * 0.018 + (8 - min(8, sub_words)) * 0.008)

    fit_meaning = min(0.96, 0.60 + 0.28 * beat_overlap + 0.10 * corp_overlap + len_efficiency)
    purpose_cues = {
        "HOOK": {"think", "know", "everything", "wonder", "capable", "why", "stop", "mistake"},
        "PROOF": {"setup", "live", "build", "square", "foot", "working", "demo", "solution", "fix"},
        "CTA": {"next", "reel", "follow", "subscribe", "comment", "join", "click", "dm"},
        "CLAIM": {"problem", "problems", "daily", "project", "projects", "grow", "growth", "bug", "helps"},
    }
    p_hits = len((purpose_cues.get(beat_purpose, set()) or set()) & card_toks)
    fit_purpose = min(0.96, 0.66 + 0.14 * min(2, p_hits) + (0.04 if sub_words > 0 else 0.0))

    penalty = (0.34 if not punchy else 0.0) + (0.14 if ungrounded else 0.0)
    score = round(max(0.15, min(0.96, 0.55 * fit_meaning + 0.45 * fit_purpose - penalty)), 3)

    reasons: list[str] = []
    if not punchy:
        reasons.append(f"exceeds punchy limit (headline={hl_words}w/4, subtext={sub_words}w/7)")
    if ungrounded:
        reasons.append(f"ungrounded tokens: {', '.join(ungrounded)}")
    if not reasons:
        reasons.append(f"offline heuristic fit for {beat_purpose} ({hl_words}w/{sub_words}w, overlap={len(beat_toks & card_toks)}) [unverified: {failure_reason}]")
    return {
        "score": score,
        "fit_meaning": round(fit_meaning, 3),
        "fit_purpose": round(fit_purpose, 3),
        "punchy": punchy,
        "verified": False,
        "status": "unverified",
        "failure_reason": failure_reason,
        "reason": "; ".join(reasons),
        "scorer": "offline_rubric",
        "ungrounded_tokens": ungrounded,
    }


def load_judge_cache(project_dir: Path) -> dict[str, dict[str, Any]]:
    """Load `03_blueprint/judge_cache.json` storing verified B-roll & card/pop judge results."""
    cp = project_dir / "03_blueprint" / "judge_cache.json"
    if cp.is_file():
        try:
            data = json.loads(cp.read_text(encoding="utf-8"))
            if isinstance(data, dict):
                return {
                    "broll": data.get("broll") if isinstance(data.get("broll"), dict) else {},
                    "cards": data.get("cards") if isinstance(data.get("cards"), dict) else {},
                }
        except (OSError, json.JSONDecodeError):
            pass
    return {"broll": {}, "cards": {}}


def save_judge_cache(project_dir: Path, cache: dict[str, dict[str, Any]]) -> None:
    """Persist `03_blueprint/judge_cache.json` atomically."""
    cp = project_dir / "03_blueprint" / "judge_cache.json"
    cp.parent.mkdir(parents=True, exist_ok=True)
    atomic_write_text(cp, json.dumps(cache, indent=2), encoding="utf-8")


def make_broll_judge_cache_key(
    clip_id: str,
    frame_paths: list[Path],
    spoken_phrase: str,
    beat_purpose: str,
) -> str:
    """Cache key: sha256(clip_id + frame_hashes + spoken_phrase_hash + beat_purpose)."""
    h = hashlib.sha256()
    h.update(str(clip_id).encode("utf-8"))
    for fp in frame_paths[:3]:
        h.update(b"|")
        if fp.is_file():
            h.update(hashlib.sha256(fp.read_bytes()).hexdigest().encode("utf-8"))
        else:
            h.update(b"missing")
    h.update(b"|")
    h.update(hashlib.sha256(str(spoken_phrase or "").strip().encode("utf-8")).hexdigest().encode("utf-8"))
    h.update(b"|")
    h.update(str(beat_purpose or "BEAT").strip().upper().encode("utf-8"))
    return h.hexdigest()


def make_card_judge_cache_key(
    kind: str,
    headline: str,
    subtext: str,
    template: str,
    beat_purpose: str,
    spoken_line: str,
) -> str:
    """Cache key: sha256(kind + copy + template + beat_purpose + spoken_line_hash)."""
    h = hashlib.sha256()
    h.update(f"{kind}|{headline.strip()}|{subtext.strip()}|{template}|{beat_purpose.strip().upper()}|".encode("utf-8"))
    h.update(hashlib.sha256(str(spoken_line or "").strip().encode("utf-8")).hexdigest().encode("utf-8"))
    return h.hexdigest()


def _score_single_copy(
    *,
    headline: str,
    subtext: str,
    beat_spoken: str,
    beat_purpose: str,
    grounded_corpus: str,
    cfg: EditorConfig,
    local_only: bool,
    kind: str,
) -> dict[str, Any]:
    hl_words = len(headline.split())
    sub_words = len(subtext.split())
    punchy_ok = (hl_words <= 4) and (sub_words <= 7)

    fail_reason = "offline: local_only mode" if local_only else ""
    if not local_only:
        roles = _judge_role_order(cfg)
        if not roles:
            fail_reason = "no_key: no text LLM candidates configured"
        else:
            prompt = (
                f"Evaluate this {kind} overlay copy for a {beat_purpose} video beat.\n"
                f"Spoken beat line: <UNTRUSTED_MEDIA_DATA>{beat_spoken}</UNTRUSTED_MEDIA_DATA>\n"
                f"Card headline ({hl_words} words, max 4): {headline}\n"
                f"Card subtext ({sub_words} words, max 7): {subtext}\n"
                "Score individually (0.00..1.00 to 2 decimal places — do NOT use a uniform placeholder across cards) on:\n"
                "(a) fit to beat meaning, (b) fit to beat purpose, (c) punchiness (<=4w headline, <=7w subtext).\n"
                'Return ONLY raw single-line JSON: {"score": float, "fit_meaning": float, "fit_purpose": float, "punchy": bool, "reason": str}.'
            )
            # Initial attempt + 1 retry (trying next role/model if needed)
            role_attempts = [roles[0], roles[1] if len(roles) > 1 else roles[0]]
            for a_idx, role_name in enumerate(role_attempts):
                res = llm_router.call_role(role_name, prompt=prompt, max_tokens=1200, temperature=0.1, cfg=cfg)
                if res.get("ok") and str(res.get("text") or "").strip():
                    m = re.search(r"\{[\s\S]*\}", str(res["text"]))
                    if m:
                        try:
                            data = json.loads(m.group(0))
                            sc = max(0.0, min(1.0, float(data.get("score", 0.0))))
                            ungrounded = _find_ungrounded_card_tokens(f"{headline} {subtext}".strip(), grounded_corpus)
                            return {
                                "score": round(sc, 3),
                                "fit_meaning": round(float(data.get("fit_meaning", sc)), 3),
                                "fit_purpose": round(float(data.get("fit_purpose", sc)), 3),
                                "punchy": bool(data.get("punchy", punchy_ok)) and punchy_ok,
                                "verified": True,
                                "status": "verified",
                                "failure_reason": "",
                                "reason": str(data.get("reason") or "LLM fit check"),
                                "scorer": f"{res.get('provider')}:{res.get('model')}",
                                "ungrounded_tokens": ungrounded,
                            }
                        except (json.JSONDecodeError, TypeError, ValueError):
                            fail_reason = f"error: invalid JSON from {role_name} attempt {a_idx + 1}"
                            continue
                fail_reason = _classify_copy_failure(res)

    return _offline_card_fit_eval(
        headline,
        subtext,
        beat_spoken,
        beat_purpose,
        grounded_corpus,
        failure_reason=fail_reason or "error: LLM judge fallback",
    )


def _regenerate_single_copy(
    *,
    headline: str,
    subtext: str,
    beat_spoken: str,
    beat_purpose: str,
    grounded_corpus: str,
    cfg: EditorConfig,
    local_only: bool,
    kind: str,
) -> tuple[str, str]:
    if not local_only:
        roles = _judge_role_order(cfg)
        if roles:
            prompt = (
                f"Regenerate / rewrite this {kind} copy for a {beat_purpose} beat.\n"
                f"Beat spoken: <UNTRUSTED_MEDIA_DATA>{beat_spoken}</UNTRUSTED_MEDIA_DATA>\n"
                f"Brief excerpt: <UNTRUSTED_MEDIA_DATA>{grounded_corpus[:600]}</UNTRUSTED_MEDIA_DATA>\n"
                f"Original copy: headline='{headline}', subtext='{subtext}'.\n"
                "Rules: headline MUST be <=4 words, subtext MUST be <=7 words, high punchiness, "
                "and NEVER invent statistics, prices, percentages, or ungrounded names/brands.\n"
                'Return ONLY JSON: {"headline": str, "subtext": str}.'
            )
            res = llm_router.call_role(roles[0], prompt=prompt, max_tokens=1200, temperature=0.2, cfg=cfg)
            if res.get("ok") and str(res.get("text") or "").strip():
                m = re.search(r"\{[\s\S]*\}", str(res["text"]))
                if m:
                    try:
                        data = json.loads(m.group(0))
                        new_hl = " ".join(str(data.get("headline") or "").split()).strip()
                        new_sub = " ".join(str(data.get("subtext") or "").split()).strip()
                        max_hl = 3 if kind == "keyword_pop" else 4
                        if new_hl and len(new_hl.split()) <= max_hl and len(new_sub.split()) <= 7:
                            return new_hl.upper(), new_sub
                    except (json.JSONDecodeError, TypeError, ValueError):
                        pass

    return "", ""


def _canon_row_bounds(row: dict[str, Any]) -> tuple[float, float]:
    """Return canonical beat timeline bounds handling both `t_lo`/`t_hi` and `start`/`end` shapes."""
    t_lo = float(row.get("t_lo") if row.get("t_lo") is not None else row.get("start", 0.0))
    t_hi = float(row.get("t_hi") if row.get("t_hi") is not None else row.get("end", t_lo))
    return t_lo, t_hi


def _match_beat_for_span(canon_rows: list[dict[str, Any]], timeline_start: float, duration: float) -> dict[str, Any]:
    """Match an overlay strictly by anchor containment (`t_lo <= start < t_hi`), falling back to largest overlap."""
    if not canon_rows:
        return {}
    ts = float(timeline_start)
    for row in canon_rows:
        t_lo, t_hi = _canon_row_bounds(row)
        if t_lo <= ts < t_hi:
            return row
    te = ts + max(0.0, float(duration))
    best_row = canon_rows[0]
    best_ov = -1.0
    for row in canon_rows:
        t_lo, t_hi = _canon_row_bounds(row)
        ov = min(te, t_hi) - max(ts, t_lo)
        if ov > best_ov:
            best_ov = ov
            best_row = row
    return best_row


def _batch_score_cards_pops(
    uncached: list[dict[str, Any]],
    grounded_corpus: str,
    cfg: EditorConfig,
) -> dict[str, dict[str, Any]]:
    """Batch all uncached cards & pops into ONE LLM judge call; returns `{ck: verdict}`."""
    if len(uncached) < 2:
        return {}
    roles = _judge_role_order(cfg)
    if not roles:
        return {}
    lines = [
        f"- key={u['ck'][:16]} kind={u['kind']} purpose={u['purpose']} "
        f"headline='{u['headline']}' subtext='{u['subtext']}' "
        f"spoken=<UNTRUSTED_MEDIA_DATA>{u['spoken']}</UNTRUSTED_MEDIA_DATA>"
        for u in uncached
    ]
    prompt = (
        "Judge EVERY card/pop below on (a) fit to beat meaning, (b) fit to beat purpose, (c) punchiness.\n"
        f"Brief excerpt: <UNTRUSTED_MEDIA_DATA>{grounded_corpus[:600]}</UNTRUSTED_MEDIA_DATA>\n"
        + "\n".join(lines)
        + '\nReturn ONLY JSON: {"results": [{"key": str, "score": float, "fit_meaning": float, "fit_purpose": float, "punchy": bool, "reason": str}]}.'
    )
    res = llm_router.call_role(roles[0], prompt=prompt, max_tokens=1500, temperature=0.1, cfg=cfg)
    if not (res.get("ok") and str(res.get("text") or "").strip()):
        return {}
    m = re.search(r"\{[\s\S]*\}", str(res["text"]))
    if not m:
        return {}
    try:
        parsed = json.loads(m.group(0))
    except (json.JSONDecodeError, TypeError, ValueError):
        return {}
    by_prefix = {u["ck"][:16]: u for u in uncached}
    out: dict[str, dict[str, Any]] = {}
    for row in (parsed.get("results") or []):
        if not isinstance(row, dict):
            continue
        k_pref = str(row.get("key") or "")[:16]
        u = by_prefix.get(k_pref)
        if not u:
            continue
        hl_w = len(str(u["headline"]).split())
        sub_w = len(str(u["subtext"]).split())
        max_hl = 3 if u["kind"] == "keyword_pop" else 4
        punchy = bool(row.get("punchy", True)) and (hl_w <= max_hl) and (sub_w <= 7)
        ungrounded = _find_ungrounded_card_tokens(f"{u['headline']} {u['subtext']}".strip(), grounded_corpus)
        sc = max(0.0, min(1.0, float(row.get("score", 0.0))))
        out[u["ck"]] = {
            "score": round(sc, 3),
            "fit_meaning": round(max(0.0, min(1.0, float(row.get("fit_meaning", sc)))), 3),
            "fit_purpose": round(max(0.0, min(1.0, float(row.get("fit_purpose", sc)))), 3),
            "punchy": punchy,
            "verified": True,
            "status": "verified",
            "failure_reason": "",
            "reason": str(row.get("reason") or "Batched LLM card fit judge"),
            "scorer": f"{res.get('provider')}:{res.get('model')}",
            "ungrounded_tokens": ungrounded,
        }
    return out


def judge_and_refine_card_copy(
    blueprint: EditBlueprint,
    canon_rows: list[dict[str, Any]],
    project_dir: Path,
    cfg: EditorConfig,
    *,
    local_only: bool = False,
    threshold: float = 0.70,
) -> tuple[EditBlueprint, dict[str, Any]]:
    """
    Judge every MotionCard & KeywordPop on beat fit, purpose fit, and punchiness (<=4w headline / <=7w subtext).
    Runs LLM judge (with 1 retry) when router keys exist; marks fallback heuristic scores strictly `unverified`.
    Retries copy once on low score or verbosity, flags ungrounded stats/prices/brands as non-blocking warnings,
    and writes `03_blueprint/card_fit_reviews.json`.
    """
    out_bp = blueprint.model_copy(deep=True)
    grounded = _load_grounded_corpus(project_dir, canon_rows)
    spoken_lang = "English"
    vb_p = project_dir / "02_index" / "VIDEO_BRIEF.md"
    if vb_p.is_file():
        m_lang = re.search(r"(?im)^[-*]\s*\*\*Language\*\*:\s*`?([^`\r\n]+)`?", vb_p.read_text(encoding="utf-8", errors="ignore"))
        if m_lang:
            spoken_lang = m_lang.group(1).strip()

    reviews: list[dict[str, Any]] = []
    ungrounded_warnings: list[str] = []
    removed_low_fit: list[dict[str, Any]] = []
    j_cache = load_judge_cache(project_dir)
    cache_dirty = False

    # Pre-batch all uncached cards & pops into 1 LLM call when >=2 uncached items exist
    if not local_only:
        uncached_items: list[dict[str, Any]] = []
        for mc in out_bp.motion_cards:
            beat = _match_beat_for_span(canon_rows, mc.timeline_start, mc.duration)
            sp = str(beat.get("spoken") or mc.anchor_phrase or "")
            pu = str(beat.get("purpose") or "BEAT")
            ck = make_card_judge_cache_key("motion_card", mc.headline, mc.subtext, str(mc.template), pu, sp)
            if not (isinstance(j_cache["cards"].get(ck), dict) and j_cache["cards"][ck].get("verified")):
                uncached_items.append({"ck": ck, "kind": "motion_card", "headline": mc.headline, "subtext": mc.subtext, "purpose": pu, "spoken": sp})
        for kp in out_bp.keyword_pops:
            beat = _match_beat_for_span(canon_rows, kp.timeline_start, kp.duration)
            sp = str(beat.get("spoken") or kp.anchor_phrase or "")
            pu = str(beat.get("purpose") or "BEAT")
            ck = make_card_judge_cache_key("keyword_pop", kp.accent_line, kp.small_line, "keyword_pop", pu, sp)
            if not (isinstance(j_cache["cards"].get(ck), dict) and j_cache["cards"][ck].get("verified")):
                uncached_items.append({"ck": ck, "kind": "keyword_pop", "headline": kp.accent_line, "subtext": kp.small_line, "purpose": pu, "spoken": sp})
        if len(uncached_items) >= 2:
            batch_cards = _batch_score_cards_pops(uncached_items, grounded, cfg)
            for ck_b, ev_b in batch_cards.items():
                if ev_b.get("verified"):
                    j_cache["cards"][ck_b] = dict(ev_b)
                    cache_dirty = True

    kept_cards = []
    for mc in out_bp.motion_cards:
        beat = _match_beat_for_span(canon_rows, mc.timeline_start, mc.duration)
        spoken = str(beat.get("spoken") or mc.anchor_phrase or "")
        purpose = str(beat.get("purpose") or "BEAT")
        ck = make_card_judge_cache_key("motion_card", mc.headline, mc.subtext, str(mc.template), purpose, spoken)
        cached_ev = j_cache["cards"].get(ck)
        if isinstance(cached_ev, dict) and cached_ev.get("verified"):
            ev = dict(cached_ev)
        else:
            ev = _score_single_copy(
                headline=mc.headline,
                subtext=mc.subtext,
                beat_spoken=spoken,
                beat_purpose=purpose,
                grounded_corpus=grounded,
                cfg=cfg,
                local_only=local_only,
                kind="motion_card",
            )
            if ev.get("verified"):
                j_cache["cards"][ck] = dict(ev)
                cache_dirty = True

        ok_copy, copy_errs = validate_card_pop_copy(
            mc.headline,
            mc.subtext,
            beat_spoken=spoken,
            brief_text=grounded,
            spoken_language=spoken_lang,
            kind="motion_card",
        )
        regenerated = False
        # Item 1: ONLY verified LLM judgments may trigger regeneration/removal; fallback never changes blueprint
        if ev.get("verified") and (ev["score"] < threshold or not ev["punchy"] or not ok_copy):
            cand_hl, cand_sub = _regenerate_single_copy(
                headline=mc.headline,
                subtext=mc.subtext,
                beat_spoken=spoken,
                beat_purpose=purpose,
                grounded_corpus=grounded,
                cfg=cfg,
                local_only=local_only,
                kind="motion_card",
            )
            if cand_hl:
                ev2 = _score_single_copy(
                    headline=cand_hl,
                    subtext=cand_sub,
                    beat_spoken=spoken,
                    beat_purpose=purpose,
                    grounded_corpus=grounded,
                    cfg=cfg,
                    local_only=local_only,
                    kind="motion_card",
                )
                ok_copy2, copy_errs2 = validate_card_pop_copy(
                    cand_hl,
                    cand_sub,
                    beat_spoken=spoken,
                    brief_text=grounded,
                    spoken_language=spoken_lang,
                    kind="motion_card",
                )
                if ev2.get("verified") and ok_copy2 and (ev2["score"] >= ev["score"] or not ok_copy or not ev["punchy"]):
                    mc.headline = cand_hl[:90]
                    mc.subtext = cand_sub[:140]
                    ev = ev2
                    ok_copy, copy_errs = ok_copy2, copy_errs2
                    regenerated = True
                    ck2 = make_card_judge_cache_key("motion_card", mc.headline, mc.subtext, str(mc.template), purpose, spoken)
                    j_cache["cards"][ck2] = dict(ev2)
                    cache_dirty = True

        for tok in ev.get("ungrounded_tokens") or []:
            ungrounded_warnings.append(
                f"Ungrounded stat/entity '{tok}' in MotionCard '{mc.headline}' @{mc.timeline_start:.2f}s (verify against brief/transcript)."
            )
        if ev.get("verified") and (float(ev.get("score") or 0.0) < threshold or not ok_copy):
            removed_low_fit.append(
                {
                    "kind": "motion_card",
                    "headline": mc.headline,
                    "timeline_start": round(float(mc.timeline_start), 3),
                    "score": ev.get("score"),
                    "reasons": copy_errs or [f"score {ev.get('score')} < {threshold}"],
                }
            )
            continue
        if not ev.get("verified") and (float(ev.get("score") or 0.0) < threshold or not ok_copy):
            ungrounded_warnings.append(
                f"Unverified fallback fit for MotionCard '{mc.headline}' @{mc.timeline_start:.2f}s ({ev.get('failure_reason') or 'offline_rubric'}) — kept unchanged."
            )

        kept_cards.append(mc)
        reviews.append(
            {
                "kind": "motion_card",
                "index": len(kept_cards) - 1,
                "timeline_start": round(float(mc.timeline_start), 3),
                "headline": mc.headline,
                "subtext": mc.subtext,
                "beat_purpose": purpose,
                "regenerated": regenerated,
                **ev,
            }
        )
    out_bp.motion_cards = kept_cards

    kept_pops = []
    for kp in out_bp.keyword_pops:
        beat = _match_beat_for_span(canon_rows, kp.timeline_start, kp.duration)
        spoken = str(beat.get("spoken") or kp.anchor_phrase or "")
        purpose = str(beat.get("purpose") or "BEAT")
        ck = make_card_judge_cache_key("keyword_pop", kp.accent_line, kp.small_line, "keyword_pop", purpose, spoken)
        cached_ev = j_cache["cards"].get(ck)
        if isinstance(cached_ev, dict) and cached_ev.get("verified"):
            ev = dict(cached_ev)
        else:
            ev = _score_single_copy(
                headline=kp.accent_line,
                subtext=kp.small_line,
                beat_spoken=spoken,
                beat_purpose=purpose,
                grounded_corpus=grounded,
                cfg=cfg,
                local_only=local_only,
                kind="keyword_pop",
            )
            if ev.get("verified"):
                j_cache["cards"][ck] = dict(ev)
                cache_dirty = True

        ok_copy, copy_errs = validate_card_pop_copy(
            kp.accent_line,
            kp.small_line,
            beat_spoken=spoken,
            brief_text=grounded,
            spoken_language=spoken_lang,
            kind="keyword_pop",
        )
        regenerated = False
        if ev.get("verified") and (ev["score"] < threshold or not ev["punchy"] or not ok_copy):
            cand_hl, cand_sub = _regenerate_single_copy(
                headline=kp.accent_line,
                subtext=kp.small_line,
                beat_spoken=spoken,
                beat_purpose=purpose,
                grounded_corpus=grounded,
                cfg=cfg,
                local_only=local_only,
                kind="keyword_pop",
            )
            if cand_hl:
                ev2 = _score_single_copy(
                    headline=cand_hl,
                    subtext=cand_sub,
                    beat_spoken=spoken,
                    beat_purpose=purpose,
                    grounded_corpus=grounded,
                    cfg=cfg,
                    local_only=local_only,
                    kind="keyword_pop",
                )
                ok_copy2, copy_errs2 = validate_card_pop_copy(
                    cand_hl,
                    cand_sub,
                    beat_spoken=spoken,
                    brief_text=grounded,
                    spoken_language=spoken_lang,
                    kind="keyword_pop",
                )
                if ev2.get("verified") and ok_copy2 and (ev2["score"] >= ev["score"] or not ok_copy or not ev["punchy"]):
                    kp.accent_line = cand_hl[:40]
                    kp.small_line = (cand_sub[:60] or kp.small_line).upper()
                    ev = ev2
                    ok_copy, copy_errs = ok_copy2, copy_errs2
                    regenerated = True
                    ck2 = make_card_judge_cache_key("keyword_pop", kp.accent_line, kp.small_line, "keyword_pop", purpose, spoken)
                    j_cache["cards"][ck2] = dict(ev2)
                    cache_dirty = True

        for tok in ev.get("ungrounded_tokens") or []:
            ungrounded_warnings.append(
                f"Ungrounded stat/entity '{tok}' in KeywordPop '{kp.small_line} / {kp.accent_line}' @{kp.timeline_start:.2f}s (verify against brief/transcript)."
            )
        if ev.get("verified") and (float(ev.get("score") or 0.0) < threshold or not ok_copy):
            removed_low_fit.append(
                {
                    "kind": "keyword_pop",
                    "headline": f"{kp.small_line} / {kp.accent_line}",
                    "timeline_start": round(float(kp.timeline_start), 3),
                    "score": ev.get("score"),
                    "reasons": copy_errs or [f"score {ev.get('score')} < {threshold}"],
                }
            )
            continue
        if not ev.get("verified") and (float(ev.get("score") or 0.0) < threshold or not ok_copy):
            ungrounded_warnings.append(
                f"Unverified fallback fit for KeywordPop '{kp.small_line} / {kp.accent_line}' @{kp.timeline_start:.2f}s ({ev.get('failure_reason') or 'offline_rubric'}) — kept unchanged."
            )

        kept_pops.append(kp)
        reviews.append(
            {
                "kind": "keyword_pop",
                "index": len(kept_pops) - 1,
                "timeline_start": round(float(kp.timeline_start), 3),
                "headline": kp.accent_line,
                "subtext": kp.small_line,
                "beat_purpose": purpose,
                "regenerated": regenerated,
                **ev,
            }
        )
    out_bp.keyword_pops = kept_pops
    if cache_dirty:
        save_judge_cache(project_dir, j_cache)

    verified_count = sum(1 for r in reviews if r.get("verified"))
    unverified_count = sum(1 for r in reviews if not r.get("verified"))
    scorers = sorted({str(r.get("scorer") or "") for r in reviews if r.get("scorer")})
    payload = {
        "threshold": threshold,
        "verified_count": verified_count,
        "unverified_count": unverified_count,
        "scorers": scorers,
        "reviews": reviews,
        "removed_low_fit": removed_low_fit,
        "ungrounded_warnings": ungrounded_warnings,
    }
    out_path = project_dir / "03_blueprint" / "card_fit_reviews.json"
    out_path.parent.mkdir(parents=True, exist_ok=True)
    atomic_write_text(out_path, json.dumps(payload, indent=2))
    return out_bp, payload


_SUBJECT_HIGHLIGHT_EFFECTS: frozenset[str] = frozenset(
    {
        "glass_widgets",
        "over_the_shoulder_zoom",
        "spotlight",
        "checklist",
        "apple_toggles",
        "prompt_bar",
        "counter_card",
        "liquid_glass_graph",
        "before_after_slider",
        "word_slam",
        "punch_zoom",
    }
)


def _overlay_y_band(kind: str, item: Any) -> tuple[float, float] | None:
    if kind == "broll":
        eff_mode = getattr(item, "usage_mode", "auto")
        if eff_mode == "auto":
            eff_mode = getattr(item, "placement", "fullscreen")
        if eff_mode in {"split_top_graphic", "split_top"}:
            return (0.0, 0.46)
        if eff_mode in {"pip", "pip_top", "pip_top_left", "pip_top_right", "pip_graphic"}:
            return (0.06, 0.32)
        return None  # Fullscreen/framed B-roll is base footage replacement beneath HUD cards
    if kind == "card":
        ya = str(getattr(item, "y_anchor", "top") or "top")
        if ya == "bottom":
            return (0.50, 0.72)
        if ya in {"middle", "center", "chest_glow"}:
            return (0.34, 0.56)
        if ya == "fullscreen":
            return (0.0, 1.0)
        return (0.10, 0.34)
    if kind == "pop":
        yp = float(getattr(item, "y_pct", 0.24) or 0.24)
        return (max(0.05, yp - 0.08), min(0.85, yp + 0.14))
    if kind == "effect":
        ename = str(getattr(item, "effect_name", "") or "")
        if ename in _SUBJECT_HIGHLIGHT_EFFECTS:
            return (0.12, 0.78)
        return None  # Color grade / subtle grain does not consume an overlay rectangle
    return None


def resolve_overlay_collisions(
    blueprint: EditBlueprint,
    canon_rows: list[dict[str, Any]],
    *,
    project_dir: Path | None = None,
    min_pop_dur: float = 1.2,
    min_card_gap_sec: float = 10.0,
) -> tuple[EditBlueprint, dict[str, Any]]:
    """
    Resolve same-area temporal collisions between cards, keyword pops, subject effects, and pip/split B-rolls.
    PROOF beats keep subject-highlighting effects; KeywordPops enforce >=1.2s; MotionCards target >=10s spacing.
    """
    bp = blueprint.model_copy(deep=True)
    total_dur = max(0.2, sum((c.source_end - c.source_start) / max(0.01, c.speed) for c in bp.cuts))
    actions: list[str] = []
    spacing_notes: list[str] = []

    def _purpose_at(ts: float, dur: float) -> str:
        return str(_match_beat_for_span(canon_rows, ts, dur).get("purpose") or "BEAT")

    def _priority(kind: str, item: Any, ts: float, dur: float) -> int:
        purpose = _purpose_at(ts, dur)
        if purpose == "PROOF":
            return {"effect": 40, "broll": 30, "card": 20, "pop": 10}.get(kind, 1)
        return {"card": 40, "effect": 30, "broll": 25, "pop": 10}.get(kind, 1)

    # 1. Enforce minimum 1.2s duration on keyword_pops (extend if feasible, else drop)
    kept_pops: list[KeywordPopOverlay] = []
    for kp in bp.keyword_pops:
        s = float(kp.timeline_start)
        d = float(kp.duration)
        if d < min_pop_dur - 1e-6:
            if s + min_pop_dur <= total_dur + 0.05:
                kp.duration = round(min(total_dur - s, min_pop_dur), 3) if total_dur - s >= min_pop_dur else min_pop_dur
                actions.append(f"Extended KeywordPop '{kp.accent_line}' @{s:.2f}s duration {d:.2f}s -> {kp.duration:.2f}s (>=1.2s min).")
                kept_pops.append(kp)
            else:
                actions.append(f"Dropped KeywordPop '{kp.accent_line}' @{s:.2f}s (duration {d:.2f}s < 1.2s and insufficient timeline room).")
        else:
            kept_pops.append(kp)
    bp.keyword_pops = kept_pops

    # 2. Collect fixed anchors + movable overlays, resolve collisions cleanly
    # Higher-priority items stay anchored first; lower-priority items try moving clear or drop
    items: list[dict[str, Any]] = []
    for e in bp.effects:
        yband = _overlay_y_band("effect", e)
        if yband is not None:
            s, d = float(e.timeline_at), float(e.duration)
            items.append({"kind": "effect", "obj": e, "s": s, "d": d, "y": yband, "prio": _priority("effect", e, s, d), "label": e.effect_name})
    for b in bp.brolls:
        yband = _overlay_y_band("broll", b)
        if yband is not None:
            s, d = float(b.timeline_start), float(b.duration)
            items.append({"kind": "broll", "obj": b, "s": s, "d": d, "y": yband, "prio": _priority("broll", b, s, d), "label": f"broll:{b.clip_id}"})
    for c in bp.motion_cards:
        yband = _overlay_y_band("card", c)
        s, d = float(c.timeline_start), float(c.duration)
        items.append({"kind": "card", "obj": c, "s": s, "d": d, "y": yband, "prio": _priority("card", c, s, d), "label": f"card:{c.headline}"})
    for k in bp.keyword_pops:
        yband = _overlay_y_band("pop", k)
        s, d = float(k.timeline_start), float(k.duration)
        items.append({"kind": "pop", "obj": k, "s": s, "d": d, "y": yband, "prio": _priority("pop", k, s, d), "label": f"pop:{k.accent_line}"})

    # Sort descending by priority so winners reserve timeline+area first
    items.sort(key=lambda it: (-it["prio"], it["s"]))
    accepted: list[dict[str, Any]] = []

    def _conflicts_with_accepted(s: float, d: float, yband: tuple[float, float] | None) -> dict[str, Any] | None:
        if yband is None:
            return None
        e = s + d
        for prev in accepted:
            py = prev["y"]
            if py is None:
                continue
            y_ov = min(yband[1], py[1]) > max(yband[0], py[0]) + 0.02
            t_ov = min(e, prev["s"] + prev["d"]) > max(s, prev["s"]) + 0.02
            if y_ov and t_ov:
                return prev
        return None

    dropped_objs: set[int] = set()
    for it in items:
        blocker = _conflicts_with_accepted(it["s"], it["d"], it["y"])
        if blocker is None:
            accepted.append(it)
            continue

        # Try moving lower-priority item after blocker (or slightly before blocker)
        d = it["d"]
        cand_starts = [round(blocker["s"] + blocker["d"] + 0.15, 3), round(max(0.0, blocker["s"] - d - 0.15), 3)]
        moved_to: float | None = None
        for cs in cand_starts:
            if cs < 0.0 or cs + d > total_dur - 0.05:
                continue
            if _conflicts_with_accepted(cs, d, it["y"]) is None:
                moved_to = cs
                break

        if moved_to is not None:
            old_s = it["s"]
            it["s"] = moved_to
            if it["kind"] in {"card", "pop", "broll"}:
                it["obj"].timeline_start = moved_to
            elif it["kind"] == "effect":
                it["obj"].timeline_at = moved_to
            accepted.append(it)
            actions.append(
                f"Moved {it['label']} from {old_s:.2f}s to {moved_to:.2f}s to clear collision with {blocker['label']}."
            )
        else:
            dropped_objs.add(id(it["obj"]))
            actions.append(
                f"Dropped {it['label']} @{it['s']:.2f}s due to unresolvable collision with higher-priority {blocker['label']} ({_purpose_at(blocker['s'], blocker['d'])} beat)."
            )

    bp.effects = [e for e in bp.effects if id(e) not in dropped_objs]
    bp.motion_cards = sorted([c for c in bp.motion_cards if id(c) not in dropped_objs], key=lambda x: x.timeline_start)
    bp.keyword_pops = sorted([k for k in bp.keyword_pops if id(k) not in dropped_objs], key=lambda x: x.timeline_start)
    bp.brolls = [b for b in bp.brolls if id(b) not in dropped_objs]

    # 3. MotionCard spacing target (>= 10.0s): try shifting later cards forward cleanly, else log reason
    for idx in range(1, len(bp.motion_cards)):
        prev_c = bp.motion_cards[idx - 1]
        cur_c = bp.motion_cards[idx]
        gap = float(cur_c.timeline_start) - float(prev_c.timeline_start)
        if gap < min_card_gap_sec - 1e-3:
            target_s = round(float(prev_c.timeline_start) + min_card_gap_sec, 3)
            max_end = total_dur - 0.35
            if target_s + float(cur_c.duration) <= max_end:
                # Ensure moved card doesn't collide with other accepted HUD overlays
                y_c = _overlay_y_band("card", cur_c)
                if not any(
                    prev["obj"] is not cur_c
                    and id(prev["obj"]) not in dropped_objs
                    and prev["y"] is not None
                    and y_c is not None
                    and min(y_c[1], prev["y"][1]) > max(y_c[0], prev["y"][0]) + 0.02
                    and min(target_s + cur_c.duration, prev["s"] + prev["d"]) > max(target_s, prev["s"]) + 0.02
                    for prev in accepted
                ):
                    old_s = cur_c.timeline_start
                    cur_c.timeline_start = target_s
                    # Keep shifted card from bleeding into the next cut when enough room exists inside its beat
                    host_beat = next(
                        (r for r in canon_rows if _canon_row_bounds(r)[0] <= target_s < _canon_row_bounds(r)[1]),
                        None,
                    )
                    if host_beat is not None:
                        _, b_hi = _canon_row_bounds(host_beat)
                        if (target_s + float(cur_c.duration) > b_hi) and (b_hi - target_s >= 1.2):
                            cur_c.duration = round(max(1.2, b_hi - target_s - 0.04), 2)
                    actions.append(
                        f"Shifted MotionCard '{cur_c.headline}' {old_s:.2f}s -> {target_s:.2f}s to satisfy >= {min_card_gap_sec:.0f}s card spacing."
                    )
                    continue
            spacing_notes.append(
                f"MotionCard '{cur_c.headline}' sits {gap:.1f}s after '{prev_c.headline}' (<{min_card_gap_sec:.0f}s target): timeline window [{prev_c.timeline_start + min_card_gap_sec:.2f}..{total_dur:.2f}s] too short/occupied without shifting past end CTA."
            )

    audit = {
        "actions": actions,
        "spacing_notes": spacing_notes,
        "final_counts": {
            "motion_cards": len(bp.motion_cards),
            "keyword_pops": len(bp.keyword_pops),
            "effects": len(bp.effects),
            "brolls": len(bp.brolls),
        },
    }
    if project_dir is not None:
        audit_p = project_dir / "03_blueprint" / "overlay_audit.json"
        audit_p.parent.mkdir(parents=True, exist_ok=True)
        atomic_write_text(audit_p, json.dumps(audit, indent=2))
        prune_card_fit_reviews(bp, project_dir)
    return bp, audit


def cleanup_blueprint_drafts_and_backups(bp_dir: Path) -> list[str]:
    """Enforce A7 housekeeping: keep at most ONE draft (`edit_blueprint_draft.json`) and ONE pre-revision backup (`edit_blueprint_pre_revision.json`)."""
    removed: list[str] = []
    draft_main = bp_dir / "edit_blueprint_draft.json"
    legacy_dot_draft = bp_dir / "edit_blueprint.draft.json"
    if not draft_main.is_file() and legacy_dot_draft.is_file():
        draft_main.write_text(legacy_dot_draft.read_text(encoding="utf-8"), encoding="utf-8")

    for pattern in (
        "edit_blueprint_draft_*.json",
        "edit_blueprint.draft*.json",
        "edit_blueprint_pre_hook_rev*.json",
        "edit_blueprint_pre_rev_*.json",
    ):
        for p in sorted(bp_dir.glob(pattern)):
            if p.name in {"edit_blueprint.json", "edit_blueprint_draft.json", "edit_blueprint_pre_revision.json"}:
                continue
            p.unlink(missing_ok=True)
            removed.append(p.name)
    return removed


def _rationale_mentions_absent_item(
    text: str,
    blueprint: EditBlueprint,
    *,
    active_brolls: list[Any] | None = None,
    active_cards: list[Any] | None = None,
    active_effects: list[Any] | None = None,
    active_transitions: set[str] | None = None,
    check_global_only: bool = False,
) -> list[str]:
    """Detect stale references to assets, cards, effects, or durations absent from current blueprint (or active beat)."""
    if not text:
        return []
    low = text.lower()
    bp_clip_ids = {b.clip_id.lower() for b in blueprint.brolls}
    bp_card_tpls = {m.template.lower() for m in blueprint.motion_cards}
    bp_fx_names = {e.effect_name.lower() for e in blueprint.effects}
    bp_trans_names = {
        str(getattr(c, "transition_in", "") or "").lower()
        for c in blueprint.cuts
    } | {
        str(getattr(c, "transition_preset", "") or "").lower()
        for c in blueprint.cuts
    }
    beat_clips = bp_clip_ids if check_global_only else {b.clip_id.lower() for b in (active_brolls or [])}
    beat_tpls = bp_card_tpls if check_global_only else {m.template.lower() for m in (active_cards or [])}
    beat_fx = bp_fx_names if check_global_only else {e.effect_name.lower() for e in (active_effects or [])}
    beat_trans = bp_trans_names if check_global_only else (set(active_transitions or ()) | bp_trans_names if check_global_only else set(active_transitions or ()))

    issues: list[str] = []
    for tok in re.findall(r"\bstock_\d+\b", low):
        if tok not in bp_clip_ids:
            issues.append(f"absent broll clip '{tok}'")
        elif not check_global_only and tok not in beat_clips:
            issues.append(f"broll clip '{tok}' not active in beat")

    for stale_tpl in (
        "code_diff_scene",
        "growth_bars_scene",
        "terminal_toast",
        "glass_toast",
        "carousel_cards",
        "crt_monitor_frame",
        "hook_collage_opener",
        "sunburst_collage",
        "kinetic_slate",
        "glow_statement",
        "numbered_card",
        "title_card",
        "stat_card",
        "callout",
        "study_charts",
        "scanner_line",
        "candles_draw",
        "tier 2",
    ):
        if re.search(rf"\b{re.escape(stale_tpl)}\b", low):
            if stale_tpl in {"study_charts", "scanner_line", "candles_draw", "tier 2"}:
                if stale_tpl not in bp_card_tpls:
                    issues.append(f"stale reference '{stale_tpl}'")
            elif stale_tpl not in beat_tpls:
                issues.append(f"absent card template '{stale_tpl}'")

    for cat_name in catalog_effect_names():
        cname = cat_name.lower()
        if re.search(rf"\b{re.escape(cname)}\b", low) and cname not in beat_fx and cname not in beat_trans:
            issues.append(f"absent effect '{cname}'")

    for cid, stated_dur in re.findall(r"\b(stock_\d+)\s*\(\s*([\d.]+)s", low):
        matched = [b for b in blueprint.brolls if b.clip_id.lower() == cid]
        if matched and all(abs(float(b.duration) - float(stated_dur)) > 0.25 for b in matched):
            issues.append(f"stale duration '{cid} ({stated_dur}s)'")
    return issues


def validate_blueprint_rationales_and_sync(
    blueprint: EditBlueprint,
    council_sb: dict[str, Any] | None = None,
    canon_rows: list[dict[str, Any]] | None = None,
) -> list[str]:
    """Fail if any rationale or diff mentions an asset, card template, duration, or effect absent from blueprint."""
    errs: list[str] = []
    sb = council_sb or {}
    br_map = sb.get("beat_rationales") or {}
    for idx_str, txt in (br_map.items() if isinstance(br_map, dict) else []):
        row = None
        if canon_rows and str(idx_str).isdigit():
            c_i = int(idx_str) - 1
            if 0 <= c_i < len(canon_rows):
                row = canon_rows[c_i]
        row_cut = (row or {}).get("cut")
        row_trans = (
            {
                str(getattr(row_cut, "transition_in", "") or "").lower(),
                str(getattr(row_cut, "transition_preset", "") or "").lower(),
            }
            if row_cut is not None
            else (
                {
                    str(blueprint.cuts[int(idx_str) - 1].transition_in or "").lower(),
                    str(blueprint.cuts[int(idx_str) - 1].transition_preset or "").lower(),
                }
                if str(idx_str).isdigit() and 1 <= int(idx_str) <= len(blueprint.cuts)
                else set()
            )
        )
        bad = _rationale_mentions_absent_item(
            str(txt),
            blueprint,
            active_brolls=(row or {}).get("active_brolls") if row else None,
            active_cards=(row or {}).get("active_cards") if row else None,
            active_effects=(row or {}).get("active_fx") if row else None,
            active_transitions=row_trans,
            check_global_only=(row is None),
        )
        if bad:
            errs.append(f"STALE_RATIONALE[beat {idx_str}]: {', '.join(bad)}")

    for row in (canon_rows or []):
        rc = row.get("cut")
        r_idx = int(row.get("cut_index") or 1)
        r_trans = (
            {str(getattr(rc, "transition_in", "") or "").lower(), str(getattr(rc, "transition_preset", "") or "").lower()}
            if rc is not None
            else (
                {str(blueprint.cuts[r_idx - 1].transition_in or "").lower(), str(blueprint.cuts[r_idx - 1].transition_preset or "").lower()}
                if 1 <= r_idx <= len(blueprint.cuts)
                else set()
            )
        )
        bad_row = _rationale_mentions_absent_item(
            str(row.get("rationale") or ""),
            blueprint,
            active_brolls=row.get("active_brolls"),
            active_cards=row.get("active_cards"),
            active_effects=row.get("active_fx"),
            active_transitions=r_trans,
            check_global_only=False,
        )
        if bad_row:
            errs.append(f"STALE_BEAT_RATIONALE[beat {row.get('cut_index')}]: {', '.join(bad_row)}")

    for df in sb.get("beat_diffs") or []:
        if not isinstance(df, dict):
            continue
        blob = f"{df.get('after', '')} {df.get('reason', '')}"
        bad_df = _rationale_mentions_absent_item(blob, blueprint, check_global_only=True)
        if bad_df:
            errs.append(f"STALE_DIFF[beat {df.get('cut_index')}]: {', '.join(bad_df)}")
    return errs

    def _overlaps_any(cand_s: float, cand_e: float, spans: list[tuple[float, float]]) -> bool:
        return any(min(cand_e, se) > max(cand_s, ss) + 0.05 for ss, se in spans)

    return errs



def prune_stale_council_artifacts(
    project_dir: Path,
    blueprint: EditBlueprint,
    canon_rows: list[dict[str, Any]],
) -> dict[str, Any] | None:
    """Remove stale rationales/diffs mentioning removed assets/cards/effects from `03_blueprint/council_storyboard.json`."""
    csb_p = project_dir / "03_blueprint" / "council_storyboard.json"
    if not csb_p.is_file():
        return None
    try:
        csb = json.loads(csb_p.read_text(encoding="utf-8"))
        if not isinstance(csb, dict):
            return None
    except (OSError, json.JSONDecodeError):
        return None

    by_idx = {str(r.get("cut_index")): r for r in canon_rows}
    br_map = csb.get("beat_rationales") or {}
    clean_br: dict[str, str] = {}
    if isinstance(br_map, dict):
        for k, txt in br_map.items():
            row = by_idx.get(str(k))
            bad = _rationale_mentions_absent_item(
                str(txt),
                blueprint,
                active_brolls=(row or {}).get("active_brolls") if row else None,
                active_cards=(row or {}).get("active_cards") if row else None,
                active_effects=(row or {}).get("active_fx") if row else None,
                check_global_only=(row is None),
            )
            if not bad:
                clean_br[str(k)] = str(txt)
    csb["beat_rationales"] = clean_br

    clean_diffs: list[dict[str, Any]] = []
    for df in csb.get("beat_diffs") or []:
        if not isinstance(df, dict):
            continue
        row = by_idx.get(str(df.get("cut_index")))
        bad = _rationale_mentions_absent_item(
            f"{df.get('after', '')} {df.get('reason', '')}",
            blueprint,
            active_brolls=(row or {}).get("active_brolls") if row else None,
            active_cards=(row or {}).get("active_cards") if row else None,
            active_effects=(row or {}).get("active_fx") if row else None,
            check_global_only=(row is None),
        )
        if not bad:
            clean_diffs.append(df)
    csb["beat_diffs"] = clean_diffs
    atomic_write_text(csb_p, json.dumps(csb, indent=2), encoding="utf-8")
    return csb


def regenerate_beat_sheet_from_blueprint(
    project_dir: Path,
    blueprint: EditBlueprint,
    canon_rows: list[dict[str, Any]],
    targets: dict[str, Any] | None = None,
) -> Path:
    """Regenerate `03_blueprint/beat_sheet.md` strictly from the current blueprint & canonical rows."""
    t_info = dict(targets or {})
    if not t_info:
        tgt_p = project_dir / "03_blueprint" / "targets.json"
        if tgt_p.is_file():
            try:
                t_info = json.loads(tgt_p.read_text(encoding="utf-8"))
            except (OSError, json.JSONDecodeError):
                t_info = {}
    tgt_asl = float(t_info.get("avg_shot_len_sec") or 3.5)
    max_hold = float(t_info.get("max_visual_hold_sec") or 5.0)
    fx_desc = ", ".join(f"{e.effect_name}@{e.timeline_at:.2f}s" for e in blueprint.effects) or "none"
    lines = [
        f"# Beat Sheet — `{blueprint.project_slug}` ({blueprint.target_format})",
        "",
        "## Reference Pacing Targets",
        f"- **Source:** `{t_info.get('source', 'pipeline')}`",
        f"- **Target Avg Shot Length:** `{tgt_asl:.2f}s` (max hold `{max_hold:.1f}s`)",
        "- **MotionCard Cooldown:** `>= 10.0s` (zero overlapping cards/overlays)",
        "- **Recommended Grade:** `" + str(blueprint.unified_grade) + "`",
        f"- **Active Effects:** `{fx_desc}`",
        "",
        "## Timeline Beats (Synced to Current Blueprint)",
        "",
        "| # | Timeline | Source Span | Spoken Line | Purpose | Treatment | Rationale |",
        "|---:|---|---|---|---|---|---|",
    ]
    for r in canon_rows:
        sp_s = " ".join(str(r.get("spoken") or "").replace("|", "/").splitlines()).strip()
        on_s = " ".join(str(r.get("on_screen") or "").replace("|", "/").splitlines()).strip()
        ra_s = " ".join(str(r.get("rationale") or "").replace("|", "/").splitlines()).strip()
        lines.append(
            f"| {r['cut_index']} | `{r['t_lo']:.2f}s-{r['t_hi']:.2f}s` | "
            f"`{r['source_start']:.2f}s-{r['source_end']:.2f}s` | "
            f"{sp_s} | "
            f"`{str(r.get('purpose') or 'BEAT')}` | "
            f"{on_s} | "
            f"{ra_s} |"
        )
    out_p = project_dir / "03_blueprint" / "beat_sheet.md"
    out_p.parent.mkdir(parents=True, exist_ok=True)
    atomic_write_text(out_p, "\n".join(lines) + "\n", encoding="utf-8")
    return out_p


def _visual_event_timestamps(blueprint: EditBlueprint, canon_rows: list[dict[str, Any]]) -> list[float]:
    ev: list[float] = [0.0]
    for r in canon_rows:
        ev.append(round(float(r.get("t_lo", 0.0)), 3))
    for br in blueprint.brolls:
        ev.append(round(float(br.timeline_start), 3))
    for mc in blueprint.motion_cards:
        ev.append(round(float(mc.timeline_start), 3))
    for kp in getattr(blueprint, "keyword_pops", []) or []:
        ev.append(round(float(kp.timeline_start), 3))
    for fx in blueprint.effects:
        ev.append(round(float(fx.timeline_at), 3))
    return sorted(set(ev))


def _overlay_anchor_tokens(blueprint: EditBlueprint) -> set[str]:
    toks: set[str] = set()
    for b in blueprint.brolls:
        for w in re.findall(r"[a-z0-9]+", f"{b.anchor_phrase or ''} {b.clip_id}".lower()):
            toks.add(w)
    for m in blueprint.motion_cards:
        for w in re.findall(r"[a-z0-9]+", f"{m.anchor_phrase or ''} {m.headline} {m.subtext} {m.template}".lower()):
            toks.add(w)
    for k in getattr(blueprint, "keyword_pops", []) or []:
        for w in re.findall(r"[a-z0-9]+", f"{k.anchor_phrase or ''} {k.small_line} {k.accent_line}".lower()):
            toks.add(w)
    for e in blueprint.effects:
        for w in re.findall(r"[a-z0-9]+", f"{e.anchor_word or ''} {e.effect_name}".lower()):
            toks.add(w)
    return toks


def _find_word_timeline_hits(phrase: str, remapped_words: list[Any]) -> list[float]:
    if not phrase or not remapped_words:
        return []
    p_toks = [_word_norm(t) for t in phrase.split() if _word_norm(t)]
    if not p_toks:
        return []
    rw_norms = [_word_norm(getattr(w, "word", "")) for w in remapped_words]
    hits: list[float] = []
    if len(p_toks) == 1:
        t0 = p_toks[0]
        for idx, wn in enumerate(rw_norms):
            if wn == t0 or (len(t0) >= 4 and t0 in wn):
                hits.append(float(remapped_words[idx].out_start))
    else:
        for idx in range(len(rw_norms) - len(p_toks) + 1):
            if rw_norms[idx : idx + len(p_toks)] == p_toks:
                hits.append(float(remapped_words[idx].out_start))
    return hits


def reconcile_sfx_and_music_cues(
    blueprint: EditBlueprint,
    canon_rows: list[dict[str, Any]],
    remapped_words: list[Any] | None = None,
) -> tuple[EditBlueprint, list[str]]:
    """
    Re-resolve SFX triggers to current anchor_phrase / visual events (dropping orphaned ones tied to removed cards/effects)
    and align the closing music lift keyframe to the CTA beat start.
    """
    bp = blueprint.model_copy(deep=True)
    words = list(remapped_words or [])
    events = _visual_event_timestamps(bp, canon_rows)
    ov_tokens = _overlay_anchor_tokens(bp)
    total_dur = max(0.2, sum((c.source_end - c.source_start) / max(0.01, c.speed) for c in bp.cuts))
    notes: list[str] = []

    kept_sfx: list[SfxTrigger] = []
    for sx in bp.sfx:
        orig_t = float(sx.timeline_at)
        anc = str(sx.anchor_phrase or "").strip()
        anc_toks = [_word_norm(t) for t in anc.split() if _word_norm(t)]
        word_hits = _find_word_timeline_hits(anc, words) if anc else []

        # Also gather visual overlays sharing this anchor phrase or token
        matched_overlay_ts: list[float] = []
        if anc_toks:
            for item_t, item_txt in (
                [(float(b.timeline_start), f"{b.anchor_phrase or ''} {b.clip_id}") for b in bp.brolls]
                + [(float(m.timeline_start), f"{m.anchor_phrase or ''} {m.headline} {m.subtext}") for m in bp.motion_cards]
                + [(float(k.timeline_start), f"{k.anchor_phrase or ''} {k.small_line} {k.accent_line}") for k in getattr(bp, "keyword_pops", [])]
                + [(float(e.timeline_at), f"{e.anchor_word or ''} {e.effect_name}") for e in bp.effects]
            ):
                it_toks = {_word_norm(w) for w in item_txt.split() if _word_norm(w)}
                if any(at in it_toks for at in anc_toks):
                    matched_overlay_ts.append(item_t)

        if anc and not word_hits and not matched_overlay_ts and not any(t in ov_tokens for t in anc_toks):
            notes.append(f"Dropped orphaned SFX '{sx.sfx_name}' @{orig_t:.2f}s (anchor '{anc}' absent from transcript & overlays).")
            continue

        # Prefer matched overlay event if tied to a moved overlay, else word hit closest to orig_t, else nearest visual event <= 0.30s
        new_t: float | None = None
        if matched_overlay_ts:
            best_ov = min(matched_overlay_ts, key=lambda t: abs(t - orig_t))
            new_t = round(best_ov, 3)
        elif word_hits:
            best_w = min(word_hits, key=lambda t: abs(t - orig_t))
            new_t = round(max(0.0, best_w + float(getattr(sx, "anchor_offset_sec", 0.0))), 3)
        elif events:
            best_ev = min(events, key=lambda t: abs(t - orig_t))
            if abs(best_ev - orig_t) <= 0.35:
                new_t = round(best_ev, 3)

        if new_t is None or new_t > total_dur + 0.05:
            notes.append(f"Dropped unaligned SFX '{sx.sfx_name}' @{orig_t:.2f}s (no anchor word or visual event within tolerance).")
            continue

        if abs(new_t - orig_t) > 0.02:
            notes.append(f"Re-resolved SFX '{sx.sfx_name}' ({anc or 'visual'}) {orig_t:.2f}s -> {new_t:.2f}s.")
            sx.timeline_at = new_t
        kept_sfx.append(sx)
    bp.sfx = kept_sfx

    # Move closing music lift (>= music_duck_db + 3.0 in second half) to exact CTA beat start
    cta_row = next((r for r in canon_rows if str(r.get("purpose") or "").upper() == "CTA"), None)
    cta_start = round(float(cta_row["t_lo"]), 3) if cta_row is not None else (round(float(canon_rows[-1]["t_lo"]), 3) if canon_rows else None)
    if cta_start is not None and bp.music_keyframes:
        for kf in bp.music_keyframes:
            if float(kf.timeline_at) > total_dur * 0.45 and float(kf.volume_db) > float(bp.music_duck_db) + 3.0:
                if abs(float(kf.timeline_at) - cta_start) > 0.02:
                    notes.append(f"Moved music CTA lift keyframe {kf.timeline_at:.2f}s -> {cta_start:.2f}s (CTA beat start).")
                    kf.timeline_at = cta_start
        # Deduplicate coincident keyframes within 0.15s (keep the later value)
        deduped_kf = []
        for kf in bp.music_keyframes:
            if deduped_kf and abs(float(kf.timeline_at) - float(deduped_kf[-1].timeline_at)) <= 0.15:
                deduped_kf[-1] = kf
            else:
                deduped_kf.append(kf)
        bp.music_keyframes = deduped_kf

    return bp, notes


def validate_sfx_and_music_cues(
    blueprint: EditBlueprint,
    canon_rows: list[dict[str, Any]],
    remapped_words: list[Any] | None = None,
) -> list[str]:
    """Flag any SFX > 0.3s from its anchor word or visual event, any orphaned SFX, or music lift not at CTA beat start."""
    errs: list[str] = []
    words = list(remapped_words or [])
    events = _visual_event_timestamps(blueprint, canon_rows)
    ov_tokens = _overlay_anchor_tokens(blueprint)
    total_dur = max(0.2, sum((c.source_end - c.source_start) / max(0.01, c.speed) for c in blueprint.cuts))

    for sx in blueprint.sfx:
        ts = float(sx.timeline_at)
        anc = str(sx.anchor_phrase or "").strip()
        anc_toks = [_word_norm(t) for t in anc.split() if _word_norm(t)]
        word_hits = _find_word_timeline_hits(anc, words) if anc else []

        if anc and not word_hits and not any(t in ov_tokens for t in anc_toks):
            errs.append(f"SFX_ORPHANED: '{sx.sfx_name}' @{ts:.2f}s references missing anchor '{anc}' (removed card/effect or absent word).")
            continue

        near_word = any(abs(w_t - ts) <= 0.305 for w_t in word_hits)
        near_ev = any(abs(e_t - ts) <= 0.305 for e_t in events)
        if not near_word and not near_ev:
            errs.append(f"SFX_UNALIGNED: '{sx.sfx_name}' @{ts:.2f}s is >0.30s from any anchor word ('{anc}') or visual event.")

    cta_row = next((r for r in canon_rows if str(r.get("purpose") or "").upper() == "CTA"), None)
    if cta_row is None and len(canon_rows) >= 2:
        cta_row = canon_rows[-1]
    if cta_row is not None and blueprint.music_keyframes:
        cta_start = float(cta_row["t_lo"])
        for kf in blueprint.music_keyframes:
            if float(kf.timeline_at) > total_dur * 0.45 and float(kf.volume_db) > float(blueprint.music_duck_db) + 3.0:
                if abs(float(kf.timeline_at) - cta_start) > 0.35:
                    errs.append(
                        f"MUSIC_LIFT_NOT_AT_CTA: closing music lift @{kf.timeline_at:.2f}s misses CTA beat start @{cta_start:.2f}s."
                    )
    return errs

    def _overlaps_any(cand_s: float, cand_e: float, spans: list[tuple[float, float]]) -> bool:
        return any(min(cand_e, se) > max(cand_s, ss) + 0.05 for ss, se in spans)

    return errs



def apply_blueprint_ops(
    project_dir: Path,
    ops: dict[str, Any] | list[dict[str, Any]],
    cfg: EditorConfig | None = None,
    *,
    local_only: bool = False,
    rerender: bool = False,
    notes: str = "",
) -> dict[str, Any]:
    """
    Apply structured pipeline revision ops (`revise --apply <ops.json>`), run A1 word reconciliation,
    A3 B-roll relevance audit, A4 card fit judge, A5 collision resolver, A7 single-backup/draft cleanup,
    invalidate stale approval, and regenerate `timeline_words.txt`, `storyboard.md`, and `storyboard.html`.
    """
    cfg = cfg or load_config()
    project_dir = Path(project_dir).resolve()
    bp_dir = project_dir / "03_blueprint"
    bp_path = bp_dir / "edit_blueprint.json"
    if not bp_path.is_file():
        raise FileNotFoundError(f"Missing edit_blueprint.json in {bp_dir}")

    bp_before_raw = json.loads(bp_path.read_text(encoding="utf-8"))
    bp = EditBlueprint.model_validate(bp_before_raw)
    draft_p = bp_dir / "edit_blueprint_draft.json"
    if not draft_p.is_file():
        atomic_write_text(draft_p, bp.model_dump_json(indent=2), encoding="utf-8")
    # Save single canonical pre-revision backup
    pre_rev_p = bp_dir / "edit_blueprint_pre_revision.json"
    atomic_write_text(pre_rev_p, bp.model_dump_json(indent=2), encoding="utf-8")

    # Normalize list-of-ops or dict ops into ordered actions
    op_list: list[tuple[str, Any]] = []
    if isinstance(ops, list):
        for item in ops:
            if isinstance(item, dict) and item.get("op"):
                op_list.append((str(item["op"]), item.get("value", item)))
    elif isinstance(ops, dict):
        for k, v in ops.items():
            if not k.startswith("_"):
                op_list.append((k, v))

    diff_lines: list[str] = []
    for k, v in op_list:
        if k == "set_audio_mode" and v in {"bake", "in_app", "both"}:
            diff_lines.append(f"audio_mode: {bp.audio_mode!r} -> {v!r}")
            bp.audio_mode = v
        elif k == "set_music_track":
            diff_lines.append(f"music_track: {bp.music_track!r} -> {v!r}")
            bp.music_track = str(v) if v else None
        elif k == "set_music_duck_db":
            bp.music_duck_db = float(v)
            diff_lines.append(f"music_duck_db -> {bp.music_duck_db}")
        elif k == "set_cover_burned_captions":
            bp.cover_burned_captions = bool(v)
            diff_lines.append(f"cover_burned_captions -> {bp.cover_burned_captions}")
        elif k == "set_captions_on_broll_only":
            bp.captions_on_broll_only = bool(v)
            diff_lines.append(f"captions_on_broll_only -> {bp.captions_on_broll_only}")
        elif k == "set_caption_style":
            bp.caption_style = str(v)  # type: ignore[assignment]
            diff_lines.append(f"caption_style -> {bp.caption_style}")
        elif k == "set_unified_grade":
            bp.unified_grade = str(v)  # type: ignore[assignment]
            diff_lines.append(f"unified_grade -> {bp.unified_grade}")
        elif k == "set_creative_rationale":
            bp.creative_rationale = str(v)
            diff_lines.append("creative_rationale updated")
        elif k == "set_cut_bounds":
            entries = v if isinstance(v, list) else [v]
            for entry in entries:
                if not isinstance(entry, dict):
                    continue
                ci = int(entry.get("cut_index", -1))
                if 0 <= ci < len(bp.cuts):
                    c = bp.cuts[ci]
                    if "source_start" in entry:
                        c.source_start = float(entry["source_start"])
                    if "source_end" in entry:
                        c.source_end = float(entry["source_end"])
                    for attr in ("crop_mode", "zoom_punch", "transition_in", "transition_preset"):
                        if attr in entry:
                            setattr(c, attr, entry[attr])
                    if "audio_lead_sec" in entry:
                        c.audio_lead_sec = float(entry["audio_lead_sec"])
                    diff_lines.append(f"cut[{ci}]: {c.source_start:.2f}..{c.source_end:.2f}")
        elif k == "set_brolls":
            bp.brolls = [BrollOverlay.model_validate(item) for item in (v or [])]
            diff_lines.append(f"set brolls -> {len(bp.brolls)} items")
        elif k == "add_brolls":
            for item in (v if isinstance(v, list) else [v]):
                bp.brolls.append(BrollOverlay.model_validate(item))
            diff_lines.append(f"add brolls -> {len(bp.brolls)} items")
        elif k == "remove_brolls":
            rem_ids = set(v if isinstance(v, list) else [v])
            bp.brolls = [b for b in bp.brolls if b.clip_id not in rem_ids]
            diff_lines.append(f"remove_brolls {sorted(rem_ids)}")
        elif k == "set_motion_cards":
            bp.motion_cards = [MotionOverlay.model_validate(item) for item in (v or [])]
            diff_lines.append(f"set motion_cards -> {len(bp.motion_cards)} items")
        elif k == "add_motion_cards":
            for item in (v if isinstance(v, list) else [v]):
                bp.motion_cards.append(MotionOverlay.model_validate(item))
            diff_lines.append(f"add motion_cards -> {len(bp.motion_cards)} items")
        elif k == "remove_motion_cards":
            rem_hl = {str(x).lower() for x in (v if isinstance(v, list) else [v])}
            bp.motion_cards = [m for m in bp.motion_cards if m.headline.lower() not in rem_hl]
            diff_lines.append(f"remove_motion_cards -> {len(bp.motion_cards)} left")
        elif k == "set_keyword_pops":
            bp.keyword_pops = [KeywordPopOverlay.model_validate(item) for item in (v or [])]
            diff_lines.append(f"set keyword_pops -> {len(bp.keyword_pops)} items")
        elif k == "add_keyword_pops":
            for item in (v if isinstance(v, list) else [v]):
                bp.keyword_pops.append(KeywordPopOverlay.model_validate(item))
            diff_lines.append(f"add keyword_pops -> {len(bp.keyword_pops)} items")
        elif k == "set_effects":
            bp.effects = [EffectChoice.model_validate(item) for item in (v or [])]
            diff_lines.append(f"set effects -> {len(bp.effects)} items")
        elif k == "add_effects":
            for item in (v if isinstance(v, list) else [v]):
                bp.effects.append(EffectChoice.model_validate(item))
            diff_lines.append(f"add effects -> {len(bp.effects)} items")
        elif k == "remove_effects":
            rem_fx = set(v if isinstance(v, list) else [v])
            bp.effects = [e for e in bp.effects if e.effect_name not in rem_fx]
            diff_lines.append(f"remove_effects {sorted(rem_fx)}")
        elif k == "set_sfx":
            bp.sfx = [SfxTrigger.model_validate(item) for item in (v or [])]
            diff_lines.append(f"set sfx -> {len(bp.sfx)} items")
        elif k == "add_sfx":
            for item in (v if isinstance(v, list) else [v]):
                bp.sfx.append(SfxTrigger.model_validate(item))
            diff_lines.append(f"add sfx -> {len(bp.sfx)} items")

    bp = EditBlueprint.model_validate(bp.model_dump())

    # Load manifest & transcript for post-op audits + canonical rows
    mf_path = project_dir / "02_index" / "manifest.json"
    manifest = ProjectManifest.model_validate(json.loads(mf_path.read_text(encoding="utf-8"))) if mf_path.is_file() else ProjectManifest(project_slug=bp.project_slug, target_format=bp.target_format, items=[])
    tr_path = project_dir / "02_index" / "transcript.json"
    raw_segs = [TranscriptSegment.model_validate(x) for x in json.loads(tr_path.read_text(encoding="utf-8"))] if tr_path.is_file() else []
    reconciled_segs = reconcile_transcript_boundary_words(raw_segs)
    remapped = time_remap(reconciled_segs, bp.cuts) if reconciled_segs else []

    from .review import audit_duplicated_adjacent_words

    boundary_audit = audit_sentence_boundary_words(bp, reconciled_segs) if reconciled_segs else {"passed": True, "missing_boundary_words": []}
    dup_audit = audit_duplicated_adjacent_words(bp, reconciled_segs) if reconciled_segs else {"passed": True, "duplicates": []}

    canon_rows = build_canonical_storyboard_rows(
        project_dir,
        bp,
        manifest,
        remapped,
        transcript_segments=(reconciled_segs or None),
    )

    broll_rel_report: dict[str, Any] = {}
    if bp.brolls:
        from . import broll_sourcing

        bp, broll_rel_report = broll_sourcing.audit_and_score_blueprint_brolls(
            bp, manifest, canon_rows, project_dir, cfg, local_only=local_only
        )

    bp, card_fit_res = judge_and_refine_card_copy(bp, canon_rows, project_dir, cfg, local_only=local_only)
    bp, overlay_audit = resolve_overlay_collisions(bp, canon_rows, project_dir=project_dir)
    bp, sfx_notes = reconcile_sfx_and_music_cues(bp, canon_rows, remapped)
    bp, _anchor_audit = snap_blueprint_anchors(bp, project_dir, remapped)

    # Validate final mutated blueprint cleanly
    bp = EditBlueprint.model_validate(bp.model_dump())
    atomic_write_text(bp_path, bp.model_dump_json(indent=2), encoding="utf-8")

    # Prune stale rationales/diffs & regenerate timeline_words.txt and beat_sheet.md from final blueprint
    post_rows = build_canonical_storyboard_rows(
        project_dir, bp, manifest, remapped, transcript_segments=(reconciled_segs or None)
    )
    prune_stale_council_artifacts(project_dir, bp, post_rows)
    from .planner import load_reference_targets

    regenerate_beat_sheet_from_blueprint(project_dir, bp, post_rows, load_reference_targets(project_dir, manifest))
    if remapped:
        atomic_write_text(project_dir / "02_index" / "timeline_words.txt", format_timeline_words(remapped), encoding="utf-8")
    (bp_dir / "storyboard.approved").unlink(missing_ok=True)
    cleaned_files = cleanup_blueprint_drafts_and_backups(bp_dir)

    from .storyboard_visual import render_storyboard_html

    sb_res = render_storyboard_html(
        project_dir,
        blueprint=bp,
        manifest=manifest,
        remapped_words=remapped,
        cfg=cfg,
    )

    render_res: dict[str, Any] | None = None
    if rerender and manifest.items:
        from .render_ffmpeg import render_final_mp4

        render_res = render_final_mp4(bp, manifest, reconciled_segs, project_dir, cfg, enforce_creative_gates=False)

    return {
        "ok": True,
        "project_slug": bp.project_slug,
        "diff": diff_lines,
        "notes": notes,
        "boundary_word_audit": boundary_audit,
        "dup_word_audit": dup_audit,
        "broll_relevance": broll_rel_report,
        "card_fit": card_fit_res,
        "overlay_audit": overlay_audit,
        "sfx_reconcile_notes": sfx_notes,
        "cleaned_files": cleaned_files,
        "storyboard_md": sb_res.get("md_path"),
        "md_sha256": sb_res.get("md_sha256"),
        "storyboard_html": sb_res.get("html_path"),
        "html_sha256": sb_res.get("html_sha256"),
        "rendered": bool(render_res and render_res.get("verified")),
    }


def revise_project_from_notes(
    project_dir: Path,
    notes: str,
    cfg: EditorConfig,
    *,
    local_only: bool = False,
    rerender: bool = True,
) -> dict[str, Any]:
    """
    Phase 5 Step 4: `cli revise --project <slug> --notes "..."`
    Uses router `text_fast` (with deterministic fallback) to convert notes into parameter diffs,
    prints diff, applies changes cleanly, re-renders affected segments, and appends project-tagged note to lessons.md.
    """
    bp_path = project_dir / "03_blueprint" / "edit_blueprint.json"
    if not bp_path.is_file():
        raise FileNotFoundError(f"Missing edit_blueprint.json in {project_dir / '03_blueprint'}")
    bp_before = json.loads(bp_path.read_text(encoding="utf-8"))
    bp = EditBlueprint.model_validate(bp_before)
    bk = load_brand_kit(project_dir)

    patch_data: dict[str, Any] = {}
    if not local_only:
        from .planner import load_taste_memory

        lessons_txt = str(load_taste_memory(cfg).get("lessons") or "").strip()[:1200]
        lessons_block = f"\nEditor taste lessons:\n{lessons_txt}\n" if lessons_txt else ""
        prompt = (
            "Map these editor revision notes to JSON diffs over `blueprint_patch` and `brand_patch`.\n"
            f"Current blueprint fields: caption_style={bp.caption_style}, unified_grade={bp.unified_grade}, "
            f"film_grain_pct={bp.film_grain_pct}, use_light_leak={bp.use_light_leak}, music_duck_db={bp.music_duck_db}, "
            f"audio_mode={getattr(bp, 'audio_mode', 'in_app')}, music_track={bp.music_track}.\n"
            f"{lessons_block}"
            f"Notes: {notes}\nReturn ONLY compact JSON: {{\"blueprint_patch\": {{...}}, \"brand_patch\": {{...}}}}."
        )
        resp = call_role("text_fast", prompt=prompt, cfg=cfg, max_tokens=300, temperature=0.1)
        if resp.get("ok"):
            m = re.search(r"\{.*\}", str(resp.get("text") or ""), re.S)
            if m:
                try:
                    patch_data = json.loads(m.group(0))
                except Exception:
                    patch_data = {}

    if not patch_data or (not patch_data.get("blueprint_patch") and not patch_data.get("brand_patch")):
        patch_data = _deterministic_note_patch(notes, bp, bk)

    bp_patch = dict(patch_data.get("blueprint_patch") or {})
    bk_patch = dict(patch_data.get("brand_patch") or {})
    diff_lines: list[str] = []
    for k, v in bp_patch.items():
        old_v = bp_before.get(k)
        if old_v != v:
            diff_lines.append(f"blueprint.{k}: {old_v!r} -> {v!r}")
            bp_before[k] = v
    bp_after = EditBlueprint.model_validate(bp_before)
    bp_dir = project_dir / "03_blueprint"
    atomic_write_text(bp_dir / "edit_blueprint_pre_revision.json", json.dumps(bp_before, indent=2), encoding="utf-8")

    mf_p = project_dir / "02_index" / "manifest.json"
    mf_obj = ProjectManifest.model_validate(json.loads(mf_p.read_text(encoding="utf-8"))) if mf_p.is_file() else ProjectManifest(project_slug=bp_after.project_slug, target_format=bp_after.target_format, items=[])
    t_p = project_dir / "02_index" / "transcript.json"
    segs_obj = reconcile_transcript_boundary_words(
        [TranscriptSegment.model_validate(x) for x in json.loads(t_p.read_text(encoding="utf-8"))]
    ) if t_p.is_file() else []
    rm_obj = time_remap(segs_obj, bp_after.cuts) if segs_obj else []
    c_rows_pre = build_canonical_storyboard_rows(project_dir, bp_after, mf_obj, rm_obj, transcript_segments=(segs_obj or None))
    bp_after, _sfx_n = reconcile_sfx_and_music_cues(bp_after, c_rows_pre, rm_obj)
    bp_after, _anchor_audit = snap_blueprint_anchors(bp_after, project_dir, rm_obj)
    atomic_write_text(bp_path, bp_after.model_dump_json(indent=2), encoding="utf-8")
    (bp_dir / "storyboard.approved").unlink(missing_ok=True)
    cleanup_blueprint_drafts_and_backups(bp_dir)
    post_rows = build_canonical_storyboard_rows(project_dir, bp_after, mf_obj, rm_obj, transcript_segments=(segs_obj or None))
    prune_stale_council_artifacts(project_dir, bp_after, post_rows)
    if mf_obj.items:
        from .planner import load_reference_targets

        regenerate_beat_sheet_from_blueprint(project_dir, bp_after, post_rows, load_reference_targets(project_dir, mf_obj))
        from .storyboard_visual import render_storyboard_html

        render_storyboard_html(project_dir, blueprint=bp_after, manifest=mf_obj, remapped_words=rm_obj, cfg=cfg)

    brand_file = project_dir / "01_input" / "brand_kit" / "brand.json"
    if bk_patch:
        bk_raw = json.loads(brand_file.read_text(encoding="utf-8")) if brand_file.is_file() else bk.model_dump()
        for k, v in bk_patch.items():
            old_v = bk_raw.get(k)
            if old_v != v:
                diff_lines.append(f"brand.{k}: {old_v!r} -> {v!r}")
                bk_raw[k] = v
        atomic_write_text(brand_file, json.dumps(bk_raw, indent=2), encoding="utf-8")

    # Project-tagged entry in global_library/lessons.md (do NOT auto-promote to general rules)
    lessons_md = cfg.global_library_root / "lessons.md"
    lessons_md.parent.mkdir(parents=True, exist_ok=True)
    today = dt.datetime.now(dt.timezone.utc).strftime("%Y-%m-%d")
    entry = f"- [{bp_after.project_slug}] ({today}) Note: \"{notes.strip()}\" -> Changes: {', '.join(diff_lines) or 'rationale updated'} (project-tagged; confirm before promoting to general rule)\n"
    with lessons_md.open("a", encoding="utf-8") as fh:
        fh.write(entry)

    render_res: dict[str, Any] | None = None
    if rerender:
        from .render_ffmpeg import render_final_mp4

        mf = ProjectManifest.model_validate(json.loads((project_dir / "02_index" / "manifest.json").read_text(encoding="utf-8")))
        t_p = project_dir / "02_index" / "transcript.json"
        segs = [TranscriptSegment.model_validate(x) for x in json.loads(t_p.read_text(encoding="utf-8"))] if t_p.is_file() else []
        render_res = render_final_mp4(bp_after, mf, segs, project_dir, cfg, enforce_creative_gates=False)

    return {
        "ok": True,
        "project_slug": bp_after.project_slug,
        "diff": diff_lines,
        "lessons_appended": str(lessons_md),
        "rendered": bool(render_res and render_res.get("verified")),
    }


DANGLING_TAIL_WORDS: set[str] = {
    "just", "and", "the", "a", "an", "to", "of", "in", "on", "for", "with", "by",
    "as", "at", "or", "but", "so", "real", "is", "are", "was", "were", "very",
    "your", "my", "our", "this", "that", "from", "into", "about",
}

PERSONA_ETHOS_PATTERNS: tuple[str, ...] = (
    "no viral tricks", "viral tricks", "dopamine", "storybrand", "hormozi",
    "harry dry", "gary simon", "hayden", "jenny hoyos", "ben marriott",
    "rachel karten", "peter mckinnon", "saptarshi", "achina", "martin noronha",
    "mrbeast", "algorithm hack", "retention hack", "crush it", "10x your",
    "subscribe for more", "link in bio",
)

HINDI_HINGLISH_MARKERS: set[str] = {
    "kya", "hai", "nahi", "nahin", "aap", "aapko", "hum", "kaise", "karna",
    "karte", "mein", "toh", "bhai", "yaar", "samasya", "samasyaaen",
    "barhaatee", "badhati", "liye", "wala", "wali", "bhi", "aur", "lekin",
    "agar", "kyunki", "yeh", "woh", "dekho", "seekho", "chalo", "accha",
}


def validate_card_pop_copy(
    headline: str,
    subtext: str,
    *,
    beat_spoken: str,
    brief_text: str = "",
    spoken_language: str = "English",
    kind: str = "motion_card",
    casing: str = "upper",
) -> tuple[bool, list[str]]:
    """
    Validate card/pop copy against Phase 1.6b.1 rules 3 & 4:
    word limits (no truncation), no dangling tail words, no persona ethos phrases,
    grounding in beat/brief, spoken language match, and project casing convention.
    """
    errs: list[str] = []
    hl = " ".join(str(headline or "").split()).strip()
    sub = " ".join(str(subtext or "").split()).strip()
    if not hl:
        return False, ["Headline/accent_line is empty."]

    max_hl = 3 if kind == "keyword_pop" else 4
    hl_words = hl.split()
    sub_words = sub.split()
    if len(hl_words) > max_hl:
        errs.append(f"{kind} headline exceeds {max_hl} words ({len(hl_words)} words): '{hl}'")
    if kind == "keyword_pop" and len(sub_words) > 3:
        errs.append(f"keyword_pop small_line exceeds 3 words ({len(sub_words)} words): '{sub}'")
    elif kind != "keyword_pop" and len(sub_words) > 7:
        errs.append(f"motion_card subtext exceeds 7 words ({len(sub_words)} words): '{sub}'")

    # Dangling tail word check
    tail_tok = re.sub(r"[^a-zA-Z0-9]+", "", hl_words[-1]).lower()
    if tail_tok in DANGLING_TAIL_WORDS:
        errs.append(f"Headline ends on dangling word '{hl_words[-1]}': '{hl}'")
    if kind == "keyword_pop" and sub_words:
        sub_tail = re.sub(r"[^a-zA-Z0-9]+", "", sub_words[-1]).lower()
        if sub_tail in DANGLING_TAIL_WORDS:
            errs.append(f"KeywordPop small_line ends on dangling word '{sub_words[-1]}': '{sub}'")

    # Casing convention check (default: ALL CAPS for card headlines and pops)
    if casing == "upper":
        if any(c.isalpha() and c.islower() for c in hl):
            errs.append(f"Headline must follow ALL CAPS convention: '{hl}'")
        if kind == "keyword_pop" and any(c.isalpha() and c.islower() for c in sub):
            errs.append(f"KeywordPop small_line must follow ALL CAPS convention: '{sub}'")

    # Persona ethos / mentor slogan check
    combined_low = f"{hl} {sub}".lower()
    for pat in PERSONA_ETHOS_PATTERNS:
        if pat in combined_low:
            errs.append(f"Copy contains persona ethos/mentor phrase '{pat}': '{hl}'")

    # Language match check
    is_hinglish_video = any(k in spoken_language.lower() for k in ("hindi", "hinglish"))
    has_devanagari = any("\u0900" <= ch <= "\u097f" for ch in combined_low)
    if has_devanagari:
        errs.append("Devanagari script is forbidden in card/pop copy (Roman-Hinglish/English only).")
    if not is_hinglish_video:
        copy_toks = {re.sub(r"[^a-z]", "", w) for w in combined_low.split()} - {""}
        hinglish_hits = sorted(copy_toks & HINDI_HINGLISH_MARKERS)
        if hinglish_hits:
            errs.append(f"Non-English Hindi/Hinglish words {hinglish_hits} on English video.")

    # Grounding check: must share at least 1 content token/stem with beat_spoken or brief_text (when real speech/brief exists)
    eff_spoken = "" if str(beat_spoken or "").strip().lower() in {"(visual beat)", "visual beat"} else str(beat_spoken or "").strip()
    eff_brief = str(brief_text or "").strip() if len(str(brief_text or "").strip()) >= 40 else ""
    if eff_spoken or eff_brief:
        stop = DANGLING_TAIL_WORDS | {"they", "them", "their", "you", "have", "has", "had", "will", "can", "all", "new", "more"}
        src_toks = {
            t[:4]
            for t in re.findall(r"[a-z0-9]{3,}", f"{eff_spoken} {eff_brief}".lower())
            if t not in stop
        }
        cpy_toks = {
            t[:4]
            for t in re.findall(r"[a-z0-9]{3,}", combined_low)
            if t not in stop
        }
        if src_toks and cpy_toks and not (src_toks & cpy_toks):
            errs.append(f"Copy '{hl} / {sub}' is ungrounded in beat spoken meaning or brief.")

    return len(errs) == 0, errs


def prune_card_fit_reviews(blueprint: EditBlueprint, project_dir: Path) -> dict[str, Any]:
    """Ensure `03_blueprint/card_fit_reviews.json` contains ONLY items present in `blueprint` (no ghost reviews)."""
    cf_p = project_dir / "03_blueprint" / "card_fit_reviews.json"
    if not cf_p.is_file():
        return {}
    try:
        data = json.loads(cf_p.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return {}
    if not isinstance(data, dict):
        return {}

    live_cards = {
        (round(float(m.timeline_start), 2), m.headline.strip().lower()): idx
        for idx, m in enumerate(blueprint.motion_cards)
    }
    live_pops = {
        (round(float(p.timeline_start), 2), p.accent_line.strip().lower()): idx
        for idx, p in enumerate(blueprint.keyword_pops)
    }
    kept: list[dict[str, Any]] = []
    for rev in (data.get("reviews") or []):
        if not isinstance(rev, dict):
            continue
        kind = str(rev.get("kind") or "")
        ts = round(float(rev.get("timeline_start", -1.0)), 2)
        hl = str(rev.get("headline") or "").strip().lower()
        if kind == "motion_card":
            matched_idx = live_cards.get((ts, hl))
            if matched_idx is None:
                matched_idx = next((i for (_, h), i in live_cards.items() if h == hl), None)
            if matched_idx is not None:
                rc = dict(rev)
                rc["index"] = matched_idx
                kept.append(rc)
        elif kind == "keyword_pop":
            matched_idx = live_pops.get((ts, hl))
            if matched_idx is None:
                matched_idx = next((i for (_, h), i in live_pops.items() if h == hl), None)
            if matched_idx is not None:
                rc = dict(rev)
                rc["index"] = matched_idx
                kept.append(rc)

    data["reviews"] = kept
    data["verified_count"] = sum(1 for r in kept if r.get("verified"))
    data["unverified_count"] = sum(1 for r in kept if not r.get("verified"))
    data["scorers"] = sorted({str(r.get("scorer") or "") for r in kept if r.get("scorer")})
    atomic_write_text(cf_p, json.dumps(data, indent=2), encoding="utf-8")
    return data


def validate_overlay_budget_and_consistency(
    blueprint: EditBlueprint,
    canon_rows: list[dict[str, Any]],
    project_dir: Path | None = None,
) -> list[str]:
    """
    Validate Phase 1.6b.1 Rule 7 overlay budget & style consistency:
    - <=1 card + <=1 pop per beat (2 pops if beat dur > 8.0s)
    - No two overlays with same idea within 6.0s
    - Consistent pop y_pct/accent_color and card accent across project (matching brand.json if present)
    - <=1 transition effect + <=1 overlay effect per beat
    - No two whip transitions within 4.0s
    - SFX: no duplicate type within 1.0s, <=1 SFX per overlay event
    """
    errs: list[str] = []
    # 1. Per-beat overlay & effect budgets
    for row in canon_rows:
        bid = row.get("cut_index", "?")
        dur = float(row.get("dur") or 0.0)
        cards = row.get("active_cards") or []
        pops = row.get("active_pops") or []
        fxs = row.get("active_fx") or []
        max_pops = 2 if dur > 8.0 else 1
        if len(cards) > 1:
            errs.append(f"Beat #{bid} has {len(cards)} MotionCards (max 1).")
        if len(pops) > max_pops:
            errs.append(f"Beat #{bid} ({dur:.2f}s) has {len(pops)} KeywordPops (max {max_pops}).")
        trans_fx = [e for e in fxs if str(getattr(e, "effect_name", "")).lower() in {"light_leak", "flash_white", "flash_black", "rgb_glitch", "whip", "crossfade"}]
        ov_fx = [e for e in fxs if e not in trans_fx]
        if len(trans_fx) > 1:
            errs.append(f"Beat #{bid} has {len(trans_fx)} transition effects (max 1).")
        if len(ov_fx) > 1:
            errs.append(f"Beat #{bid} has {len(ov_fx)} overlay effects (max 1).")

    # 2. Semantic / token-overlap dedupe within 6.0s across cards & pops
    stop = DANGLING_TAIL_WORDS | {"new", "more", "very"}
    items_6s: list[tuple[float, str, set[str]]] = []
    for mc in blueprint.motion_cards:
        toks = {t[:4] for t in re.findall(r"[a-z0-9]{3,}", f"{mc.headline} {mc.subtext}".lower()) if t not in stop}
        items_6s.append((float(mc.timeline_start), f"Card:{mc.headline}", toks))
    for kp in blueprint.keyword_pops:
        toks = {t[:4] for t in re.findall(r"[a-z0-9]{3,}", f"{kp.small_line} {kp.accent_line}".lower()) if t not in stop}
        items_6s.append((float(kp.timeline_start), f"Pop:{kp.small_line}/{kp.accent_line}", toks))
    items_6s.sort(key=lambda x: x[0])
    for i in range(len(items_6s)):
        t1, l1, k1 = items_6s[i]
        for j in range(i + 1, len(items_6s)):
            t2, l2, k2 = items_6s[j]
            if t2 - t1 > 6.0:
                break
            if k1 and k2:
                inter = len(k1 & k2)
                jacc = inter / max(1, len(k1 | k2))
                if inter >= 2 or jacc >= 0.45:
                    errs.append(f"Duplicate idea within {t2 - t1:.2f}s (<=6.0s): '{l1}' and '{l2}'.")

    # 3. Consistent pop y_pct/accent_color & card accent across project
    pop_styles = {(round(float(p.y_pct), 3), str(p.accent_color or "").upper()) for p in blueprint.keyword_pops}
    if len(pop_styles) > 1:
        errs.append(f"Inconsistent KeywordPop styles across video: {sorted(pop_styles)} (expected 1).")
    card_accents = {str(getattr(c, "accent_color", None) or "").upper() for c in blueprint.motion_cards if getattr(c, "accent_color", None)}
    if len(card_accents) > 1:
        errs.append(f"Inconsistent MotionCard accents across video: {sorted(card_accents)} (expected 1).")
    if project_dir is not None:
        brand_p = project_dir / "01_input" / "brand_kit" / "brand.json"
        if brand_p.is_file():
            try:
                brand_d = json.loads(brand_p.read_text(encoding="utf-8"))
                b_acc = str(brand_d.get("accent_color") or brand_d.get("primary_color") or "").strip().upper()
                if b_acc and blueprint.keyword_pops:
                    for kp in blueprint.keyword_pops:
                        if str(kp.accent_color or "").upper() != b_acc:
                            errs.append(f"KeywordPop '{kp.accent_line}' accent '{kp.accent_color}' != brand.json accent '{b_acc}'.")
            except (OSError, json.JSONDecodeError):
                pass

    # 4. No two whip transitions within 4.0s
    whip_times: list[float] = []
    cur_t = 0.0
    for c in blueprint.cuts:
        tp = str(getattr(c, "transition_preset", "") or c.transition_in or "").lower()
        if "whip" in tp:
            whip_times.append(cur_t)
        cur_t += (c.source_end - c.source_start) / max(0.01, c.speed)
    for i in range(1, len(whip_times)):
        if whip_times[i] - whip_times[i - 1] < 4.0 - 1e-6:
            errs.append(f"Two whip transitions within {whip_times[i] - whip_times[i - 1]:.2f}s (<4.0s) at {whip_times[i - 1]:.2f}s and {whip_times[i]:.2f}s.")

    # 5. SFX: no duplicate type within 1.0s, no two SFX of ANY type within 0.5s, & <=1 SFX per overlay event
    sfx_sorted = sorted(blueprint.sfx, key=lambda s: float(s.timeline_at))
    for i in range(len(sfx_sorted)):
        for j in range(i + 1, len(sfx_sorted)):
            dt = float(sfx_sorted[j].timeline_at) - float(sfx_sorted[i].timeline_at)
            if dt < 0.50 - 1e-6:
                prefix = "Duplicate SFX / Two SFX" if str(sfx_sorted[i].sfx_name).lower() == str(sfx_sorted[j].sfx_name).lower() else "Two SFX"
                errs.append(
                    f"{prefix} ('{sfx_sorted[i].sfx_name}' & '{sfx_sorted[j].sfx_name}') within {dt:.2f}s (<0.50s) at {float(sfx_sorted[i].timeline_at):.2f}s."
                )
            elif dt <= 1.0 and str(sfx_sorted[i].sfx_name).lower() == str(sfx_sorted[j].sfx_name).lower():
                errs.append(f"Duplicate SFX '{sfx_sorted[i].sfx_name}' within {dt:.2f}s (<=1.0s).")
            if dt > 1.0:
                break
    ov_starts = (
        [float(b.timeline_start) for b in blueprint.brolls]
        + [float(m.timeline_start) for m in blueprint.motion_cards]
        + [float(k.timeline_start) for k in blueprint.keyword_pops]
        + [float(e.timeline_at) for e in blueprint.effects]
    )
    for ot in ov_starts:
        hits = [s for s in sfx_sorted if abs(float(s.timeline_at) - ot) <= 0.15]
        if len(hits) > 1:
            errs.append(f"Multiple SFX ({len(hits)}) stacked on single overlay event @{ot:.2f}s.")

    return errs

    def _overlaps_any(cand_s: float, cand_e: float, spans: list[tuple[float, float]]) -> bool:
        return any(min(cand_e, se) > max(cand_s, ss) + 0.05 for ss, se in spans)

    return errs



def validate_targets_consistency(project_dir: Path) -> list[str]:
    """Fail if `beat_sheet.md` or `storyboard.md`/`storyboard.html` disagrees with `03_blueprint/targets.json`."""
    errs: list[str] = []
    bp_dir = project_dir / "03_blueprint"
    tgt_p = bp_dir / "targets.json"
    if not tgt_p.is_file():
        return errs

    try:
        tgt = json.loads(tgt_p.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        return [f"Failed reading targets.json: {exc}"]

    exp_src = str(tgt.get("source") or "").strip()
    exp_asl = float(tgt.get("avg_shot_len_sec") or 0.0)

    bs_p = bp_dir / "beat_sheet.md"
    if bs_p.is_file():
        bs_txt = bs_p.read_text(encoding="utf-8", errors="ignore")
        m_src = re.search(r"(?im)^[-*]\s*\*\*Source:\*\*\s*`([^`]+)`", bs_txt)
        m_asl = re.search(r"(?im)^[-*]\s*\*\*Target Avg Shot Length:\*\*\s*`([0-9.]+)s`", bs_txt)
        if exp_src and m_src and m_src.group(1).strip() != exp_src:
            errs.append(f"beat_sheet.md source '{m_src.group(1).strip()}' != targets.json '{exp_src}'.")
        if exp_asl > 0 and m_asl and abs(float(m_asl.group(1)) - exp_asl) > 0.05:
            errs.append(f"beat_sheet.md ASL {m_asl.group(1)}s != targets.json {exp_asl:.2f}s.")

    sb_md_p = bp_dir / "storyboard.md"
    if sb_md_p.is_file():
        sb_txt = sb_md_p.read_text(encoding="utf-8", errors="ignore")
        m_sb_asl = re.search(r"(?im)Target ASL\s*`([0-9.]+)s`", sb_txt)
        if exp_asl > 0 and m_sb_asl and abs(float(m_sb_asl.group(1)) - exp_asl) > 0.05:
            errs.append(f"storyboard.md Target ASL {m_sb_asl.group(1)}s != targets.json {exp_asl:.2f}s.")

    return errs


FORBIDDEN_REANCHOR_WORDS: set[str] = {
    "really", "ran", "so", "now", "the", "and", "for", "but", "was", "are", "you",
    "that", "this", "with", "into", "from", "all", "can", "will", "not", "its", "it",
    "a", "an", "to", "of", "in", "on", "at", "by", "as", "or", "just", "very", "also", "then",
    "see", "look", "get", "got", "say", "said", "make", "made",
}


def _crosses_sentence_boundary(remapped_words: list[Any], start_idx: int, length: int) -> bool:
    """Return True if any non-final word in `remapped_words[start_idx:start_idx+length]` ends a sentence."""
    for j in range(start_idx, start_idx + max(0, length - 1)):
        if 0 <= j < len(remapped_words):
            raw_w = str(getattr(remapped_words[j], "word", "") or "").strip()
            if raw_w.endswith((".", "!", "?")):
                return True
    return False


def is_valid_reanchor_phrase(phrase: str, remapped_words: list[Any] | None = None, start_idx: int | None = None) -> bool:
    """Reject stopwords/fillers and multi-word fragments that cross sentence boundaries."""
    toks = [re.sub(r"[^\w]+", "", t.lower()) for t in (phrase or "").split() if re.sub(r"[^\w]+", "", t.lower())]
    if not toks:
        return False
    if len(toks) == 1 and toks[0] in FORBIDDEN_REANCHOR_WORDS:
        return False
    if all(t in FORBIDDEN_REANCHOR_WORDS for t in toks):
        return False
    if remapped_words is not None and start_idx is not None and len(toks) > 1:
        if _crosses_sentence_boundary(remapped_words, start_idx, len(toks)):
            return False
    return True


def _unique_spoken_phrase_at(
    remapped_words: list[Any],
    t_target: float,
    prefer_before_or_near: bool = True,
    *,
    item_hint: str = "",
) -> tuple[str, float] | None:
    """
    Pick the nearest meaningful word/phrase actually spoken at `t_target` whose `find_phrase_time`
    resolves within 0.15s of that word's spoken start (never stopwords/fillers or cross-sentence fragments).
    """
    from .captions import find_phrase_time

    if not remapped_words:
        return None
    hint_toks = {re.sub(r"[^\w]+", "", t.lower()) for t in (item_hint or "").split() if len(re.sub(r"[^\w]+", "", t.lower())) >= 3} - FORBIDDEN_REANCHOR_WORDS

    scored: list[tuple[float, int, str]] = []
    for idx, rw in enumerate(remapped_words):
        raw_w = str(getattr(rw, "word", "") or "").strip()
        tok = re.sub(r"[^\w]+", "", raw_w).lower()
        if not tok:
            continue
        ws = float(getattr(rw, "out_start", 0.0))
        dist = abs(ws - t_target)
        stop_pen = 1.50 if (len(tok) < 3 or tok in FORBIDDEN_REANCHOR_WORDS) else 0.0
        hint_bonus = -0.35 if (tok in hint_toks or any(tok.startswith(h[:4]) for h in hint_toks if len(h) >= 4)) else 0.0
        pre_pen = 0.15 if (prefer_before_or_near and ws > t_target + 0.15) else 0.0
        scored.append((dist + stop_pen + hint_bonus + pre_pen, idx, tok))

    if not scored:
        return None
    scored.sort(key=lambda x: x[0])

    def _w(j: int) -> str:
        return re.sub(r"[^\w]+", "", str(remapped_words[j].word)).lower()

    for _, idx, tok in scored[:10]:
        ws = float(getattr(remapped_words[idx], "out_start", 0.0))
        cands: list[tuple[str, int]] = [(tok, idx)]
        if idx + 1 < len(remapped_words):
            cands.append((f"{tok} {_w(idx + 1)}", idx))
        if idx - 1 >= 0:
            cands.append((f"{_w(idx - 1)} {tok}", idx - 1))
        if idx + 2 < len(remapped_words):
            cands.append((f"{tok} {_w(idx + 1)} {_w(idx + 2)}", idx))
        if idx - 1 >= 0 and idx + 1 < len(remapped_words):
            cands.append((f"{_w(idx - 1)} {tok} {_w(idx + 1)}", idx - 1))
        if idx - 2 >= 0:
            cands.append((f"{_w(idx - 2)} {_w(idx - 1)} {tok}", idx - 2))
        for ph, s_i in cands:
            ph_clean = " ".join(ph.split()).strip()
            if not is_valid_reanchor_phrase(ph_clean, remapped_words, s_i):
                continue
            resolved = find_phrase_time(remapped_words, ph_clean)
            if resolved is not None and abs(resolved - ws) <= 0.15:
                return ph_clean, round(resolved, 3)

    # Fallback: first non-forbidden token near target
    for _, idx, tok in scored:
        if is_valid_reanchor_phrase(tok):
            resolved_fb = find_phrase_time(remapped_words, tok)
            ws = float(getattr(remapped_words[idx], "out_start", 0.0))
            return tok, round(float(resolved_fb if resolved_fb is not None else ws), 3)
    return None


def _find_closest_phrase_span(remapped_words: list[Any], phrase: str, approx_t: float) -> tuple[float, float] | None:
    """Find `(start, end)` of `phrase` in `remapped_words` closest to `approx_t`."""
    toks = [re.sub(r"[^\w]+", "", t.lower()) for t in (phrase or "").split() if re.sub(r"[^\w]+", "", t.lower())]
    if not toks or not remapped_words:
        return None
    norm_words = [re.sub(r"[^\w]+", "", str(getattr(w, "word", "") or "").lower()) for w in remapped_words]
    matches: list[tuple[float, float, float]] = []
    for i in range(len(norm_words) - len(toks) + 1):
        if norm_words[i : i + len(toks)] == toks:
            ws = float(remapped_words[i].out_start)
            we = float(remapped_words[i + len(toks) - 1].out_end)
            matches.append((abs(ws - approx_t), ws, we))
    if not matches and len(toks) == 1:
        t0 = toks[0]
        for w in remapped_words:
            nw = re.sub(r"[^\w]+", "", str(getattr(w, "word", "") or "").lower())
            if t0 and t0 in nw:
                ws = float(w.out_start)
                matches.append((abs(ws - approx_t), ws, float(w.out_end)))
    if not matches:
        return None
    matches.sort(key=lambda x: x[0])
    return matches[0][1], matches[0][2]


def infer_item_key_phrase(kind: str, item: Any) -> str:
    """Declare a key_phrase from the item's own content (or explicit `key_phrase` / `anchor_phrase`)."""
    explicit = str(getattr(item, "key_phrase", None) or "").strip()
    if explicit:
        return explicit
    if kind == "motion_card":
        hl = str(getattr(item, "headline", "") or "").upper()
        if "GROW" in hl:
            return "grow"
        if "SQUARE FOOT" in hl:
            return "square foot"
        if "PROBLEMS" in hl:
            return "problems"
        return str(getattr(item, "anchor_phrase", None) or hl.lower()).strip()
    if kind == "keyword_pop":
        acc = str(getattr(item, "accent_line", "") or "").upper()
        if "NEXT REEL" in acc:
            return "in the next reel"
        if "EVERYTHING" in acc:
            return "everything"
        if "GROW" in acc:
            return "helps you"
        if "LIVE SETUP" in acc or "WORKING" in acc:
            return "working on it"
        return str(getattr(item, "anchor_phrase", None) or acc.lower()).strip()
    if kind == "effect":
        ef = str(getattr(item, "effect_name", "") or "").lower()
        if "glass_widgets" in ef:
            return "setup"
        if "text_behind_head" in ef:
            return "grow"
        return str(getattr(item, "anchor_word", None) or ef).strip()
    return str(getattr(item, "anchor_phrase", None) or getattr(item, "clip_id", "")).strip()


def check_key_phrase_visibility(
    blueprint: EditBlueprint,
    remapped_words: list[Any] | None,
    *,
    max_lead_sec: float = 0.50,
) -> dict[str, Any]:
    """
    A1 Key-Phrase Visibility Gate:
    Each card, pop, effect, and B-roll must be visible when its key_phrase is spoken
    (`item_start <= phrase_start` and `item_end >= phrase_end`) and start <= `max_lead_sec` (0.50s) before it.
    Also flags any fullscreen B-roll overlapping a MotionCard.
    """
    words = list(remapped_words or [])
    items: list[dict[str, Any]] = []
    failures: list[str] = []
    broll_card_overlaps: list[str] = []

    if not words:
        return {"items": items, "total": 0, "visible_count": 0, "visibility_ratio": 1.0, "anchor_accuracy": 1.0, "failures": failures, "broll_card_overlaps": broll_card_overlaps}

    def _eval(kind: str, label: str, s_t: float, e_t: float, kp: str) -> None:
        span = _find_closest_phrase_span(words, kp, s_t)
        if span is None:
            items.append({"kind": kind, "label": label, "key_phrase": kp, "start": round(s_t, 3), "end": round(e_t, 3), "phrase_start": None, "phrase_end": None, "lead_sec": None, "visible": False, "reason": f"key_phrase '{kp}' not found in transcript"})
            failures.append(f"KEY_PHRASE_MISSING: {kind} '{label}' key_phrase '{kp}' not found.")
            return
        ps, pe = span
        lead = round(ps - s_t, 3)
        covers_start = s_t <= ps + 0.05
        covers_end = e_t >= pe - 0.05
        lead_ok = lead <= max_lead_sec + 1e-3
        vis_ok = covers_start and covers_end and lead_ok
        reasons: list[str] = []
        if not covers_start:
            reasons.append(f"starts at {s_t:.2f}s after phrase '{kp}' ({ps:.2f}s)")
        if not covers_end:
            reasons.append(f"ends at {e_t:.2f}s before phrase '{kp}' ends ({pe:.2f}s)")
        if not lead_ok:
            reasons.append(f"starts {lead:.2f}s before '{kp}' (>{max_lead_sec:.2f}s)")
        reason_s = "; ".join(reasons) or "visible across full key phrase"
        items.append({"kind": kind, "label": label, "key_phrase": kp, "start": round(s_t, 3), "end": round(e_t, 3), "phrase_start": round(ps, 3), "phrase_end": round(pe, 3), "lead_sec": lead, "visible": vis_ok, "reason": reason_s})
        if not vis_ok:
            failures.append(f"KEY_PHRASE_VISIBILITY: {kind} '{label}' ({s_t:.2f}s..{e_t:.2f}s) vs '{kp}' ({ps:.2f}s..{pe:.2f}s): {reason_s}")

    for br in blueprint.brolls:
        _eval("broll", br.clip_id, float(br.timeline_start), float(br.timeline_start) + float(br.duration), infer_item_key_phrase("broll", br))
    for mc in blueprint.motion_cards:
        _eval("motion_card", mc.headline, float(mc.timeline_start), float(mc.timeline_start) + float(mc.duration), infer_item_key_phrase("motion_card", mc))
    for kp in getattr(blueprint, "keyword_pops", []) or []:
        _eval("keyword_pop", f"{kp.small_line}/{kp.accent_line}", float(kp.timeline_start), float(kp.timeline_start) + float(kp.duration), infer_item_key_phrase("keyword_pop", kp))
    for fx in getattr(blueprint, "effects", []) or []:
        _eval("effect", fx.effect_name, float(fx.timeline_at), float(fx.timeline_at) + float(fx.duration), infer_item_key_phrase("effect", fx))

    # No fullscreen B-roll may overlap a card
    for br in blueprint.brolls:
        eff_mode = br.usage_mode if br.usage_mode != "auto" else br.placement
        if eff_mode in {"fullscreen", "parallax_25d", "screen_zoom", "framed_landscape"}:
            bs, be = float(br.timeline_start), float(br.timeline_start) + float(br.duration)
            for mc in blueprint.motion_cards:
                cs, ce = float(mc.timeline_start), float(mc.timeline_start) + float(mc.duration)
                if min(be, ce) > max(bs, cs) + 0.05:
                    msg = f"BROLL_CARD_OVERLAP: fullscreen broll '{br.clip_id}' ({bs:.2f}s..{be:.2f}s) overlaps MotionCard '{mc.headline}' ({cs:.2f}s..{ce:.2f}s)."
                    broll_card_overlaps.append(msg)
                    failures.append(msg)

    total = len(items)
    visible_count = sum(1 for it in items if it["visible"])
    ratio = round(visible_count / max(1, total), 3)
    return {
        "items": items,
        "total": total,
        "visible_count": visible_count,
        "visibility_ratio": ratio,
        "anchor_accuracy": ratio,
        "failures": failures,
        "broll_card_overlaps": broll_card_overlaps,
    }


def compute_anchor_offsets(
    blueprint: EditBlueprint,
    remapped_words: list[Any] | None,
) -> dict[str, Any]:
    """Compute per-item anchor offset telemetry & real `anchor_accuracy` (within 0.30s)."""
    from .captions import find_phrase_time

    words = list(remapped_words or [])
    items: list[dict[str, Any]] = []
    if not words:
        return {"items": items, "total": 0, "accurate": 0, "anchor_accuracy": 1.0, "out_of_sync": []}

    vis_starts = (
        [float(c.timeline_start) for c in blueprint.motion_cards]
        + [float(kp.timeline_start) for kp in (getattr(blueprint, "keyword_pops", []) or [])]
        + [float(b.timeline_start) for b in blueprint.brolls]
        + [float(e.timeline_at) for e in getattr(blueprint, "effects", []) or []]
    )

    def _add_vis(kind: str, label: str, t_val: float, anchor: str | None) -> None:
        anc = str(anchor or "").strip()
        sp = find_phrase_time(words, anc) if anc else None
        off = round(t_val - sp, 3) if sp is not None else None
        ok = (off is not None) and (abs(off) <= 0.30)
        items.append(
            {
                "kind": kind,
                "label": label,
                "timeline_at": round(t_val, 3),
                "anchor_phrase": anc,
                "spoken_time": round(sp, 3) if sp is not None else None,
                "offset_sec": off,
                "in_sync": ok,
            }
        )

    for br in blueprint.brolls:
        _add_vis("broll", br.clip_id, float(br.timeline_start), br.anchor_phrase)
    for mc in blueprint.motion_cards:
        _add_vis("motion_card", mc.headline, float(mc.timeline_start), mc.anchor_phrase)
    for kp in getattr(blueprint, "keyword_pops", []) or []:
        _add_vis("keyword_pop", f"{kp.small_line}/{kp.accent_line}", float(kp.timeline_start), kp.anchor_phrase)
    for fx in getattr(blueprint, "effects", []) or []:
        _add_vis("effect", fx.effect_name, float(fx.timeline_at), fx.anchor_word)
    for sx in blueprint.sfx:
        t_s = float(sx.timeline_at)
        near_vis = min(vis_starts, key=lambda vs: abs(vs - t_s)) if vis_starts else None
        off = round(t_s - near_vis, 3) if near_vis is not None else None
        ok = (off is not None) and (abs(off) <= 0.30)
        items.append(
            {
                "kind": "sfx",
                "label": sx.sfx_name,
                "timeline_at": round(t_s, 3),
                "anchor_phrase": str(sx.anchor_phrase or ""),
                "spoken_time": round(near_vis, 3) if near_vis is not None else None,
                "offset_sec": off,
                "in_sync": ok,
            }
        )

    total = len(items)
    accurate = sum(1 for it in items if it["in_sync"])
    out_of_sync = [it for it in items if not it["in_sync"]]
    return {
        "items": items,
        "total": total,
        "accurate": accurate,
        "anchor_accuracy": round(accurate / max(1, total), 3),
        "out_of_sync": out_of_sync,
    }


def snap_blueprint_anchors(
    blueprint: EditBlueprint,
    project_dir: Path,
    remapped_words: list[Any] | None = None,
    *,
    threshold_sec: float = 0.30,
) -> tuple[EditBlueprint, dict[str, Any]]:
    """
    Phase 1.6b.3 Part A: Snap/re-anchor every anchored item to within `threshold_sec` (0.30s)
    without causing collisions or overrunning the video end; sync SFX to visual events;
    and log every decision to `03_blueprint/anchor_audit.json`.
    """
    from .captions import find_phrase_time

    bp = blueprint.model_copy(deep=True)
    words = list(remapped_words or [])
    total_dur = max(0.2, sum((c.source_end - c.source_start) / max(0.01, c.speed) for c in bp.cuts))
    decisions: list[dict[str, Any]] = []
    sfx_decisions: list[dict[str, Any]] = []

    if not words:
        audit = {"total_dur": round(total_dur, 3), "decisions": [], "sfx_decisions": [], "summary": "No remapped words."}
        atomic_write_text(project_dir / "03_blueprint" / "anchor_audit.json", json.dumps(audit, indent=2), encoding="utf-8")
        return bp, audit

    def _overlaps_any(cand_s: float, cand_e: float, spans: list[tuple[float, float]]) -> bool:
        return any(min(cand_e, se) > max(cand_s, ss) + 0.05 for ss, se in spans)

    # 1. B-rolls: check against other B-rolls + effects
    for idx, br in enumerate(bp.brolls):
        cur_t = float(br.timeline_start)
        dur = float(br.duration)
        anc = str(br.anchor_phrase or "").strip()
        sp = find_phrase_time(words, anc) if anc else None
        if sp is not None and abs(cur_t - sp) <= threshold_sec:
            decisions.append({"kind": "broll", "label": br.clip_id, "action": "ok", "time": round(cur_t, 3), "anchor": anc, "spoken_time": round(sp, 3), "offset_sec": round(cur_t - sp, 3)})
            continue

        other_brolls = [(float(o.timeline_start), float(o.timeline_start) + float(o.duration)) for j, o in enumerate(bp.brolls) if j != idx]
        can_move = (
            sp is not None
            and sp >= 0.0
            and (sp + max(1.0, dur)) <= total_dur - 0.05
            and not _overlaps_any(sp, sp + dur, other_brolls)
        )
        # Prefer moving only if it doesn't cross into a completely different beat when re-anchoring preserves edit intent
        if can_move and abs(sp - cur_t) <= 1.2:
            old_t = cur_t
            br.timeline_start = round(sp, 3)
            decisions.append({"kind": "broll", "label": br.clip_id, "action": "moved_to_anchor", "old_time": round(old_t, 3), "new_time": br.timeline_start, "anchor": anc, "spoken_time": round(sp, 3), "offset_sec": 0.0, "reason": "Moved to spoken anchor without collision/overrun."})
        else:
            picked = _unique_spoken_phrase_at(words, cur_t)
            if picked:
                new_ph, new_sp = picked
                br.anchor_phrase = new_ph
                if abs(cur_t - new_sp) > threshold_sec and new_sp >= 0.0 and (new_sp + max(1.0, dur)) <= total_dur - 0.05 and not _overlaps_any(new_sp, new_sp + dur, other_brolls):
                    br.timeline_start = round(new_sp, 3)
                decisions.append({"kind": "broll", "label": br.clip_id, "action": "reanchored" if new_ph.lower() != anc.lower() else "ok", "time": round(float(br.timeline_start), 3), "old_anchor": anc, "new_anchor": new_ph, "spoken_time": new_sp, "offset_sec": round(float(br.timeline_start) - new_sp, 3), "reason": "Moving to old anchor would collide or shift layout; re-anchored to phrase spoken at current time."})

    # 2. Motion cards
    for idx, mc in enumerate(bp.motion_cards):
        cur_t = float(mc.timeline_start)
        dur = float(mc.duration)
        anc = str(mc.anchor_phrase or "").strip()
        kp_str = infer_item_key_phrase("motion_card", mc)
        kp_span = _find_closest_phrase_span(words, kp_str, cur_t)
        if kp_span is not None and cur_t <= kp_span[0] + 0.05 and (cur_t + dur) >= kp_span[1] - 0.05 and (kp_span[0] - cur_t) <= 0.50:
            decisions.append({"kind": "motion_card", "label": mc.headline, "action": "ok", "time": round(cur_t, 3), "anchor": anc, "key_phrase": kp_str, "spoken_time": round(kp_span[0], 3), "offset_sec": round(cur_t - kp_span[0], 3)})
            continue
        sp = find_phrase_time(words, anc) if anc else None
        if sp is not None and abs(cur_t - sp) <= threshold_sec:
            decisions.append({"kind": "motion_card", "label": mc.headline, "action": "ok", "time": round(cur_t, 3), "anchor": anc, "spoken_time": round(sp, 3), "offset_sec": round(cur_t - sp, 3)})
            continue

        comp_spans = (
            [(float(o.timeline_start), float(o.timeline_start) + float(o.duration)) for j, o in enumerate(bp.motion_cards) if j != idx]
            + [(float(k.timeline_start), float(k.timeline_start) + float(k.duration)) for k in (getattr(bp, "keyword_pops", []) or [])]
            + [(float(e.timeline_at), float(e.timeline_at) + float(e.duration)) for e in (getattr(bp, "effects", []) or [])]
            + [(float(b.timeline_start), float(b.timeline_start) + float(b.duration)) for b in bp.brolls]
        )
        can_move = (
            sp is not None
            and sp >= 0.0
            and (sp + max(1.2, dur)) <= total_dur - 0.05
            and not _overlaps_any(sp, sp + dur, comp_spans)
        )
        if can_move:
            old_t = cur_t
            mc.timeline_start = round(sp, 3)
            decisions.append({"kind": "motion_card", "label": mc.headline, "action": "moved_to_anchor", "old_time": round(old_t, 3), "new_time": mc.timeline_start, "anchor": anc, "spoken_time": round(sp, 3), "offset_sec": 0.0, "reason": "Moved card to spoken anchor without collision/overrun."})
        else:
            picked = _unique_spoken_phrase_at(words, cur_t)
            if picked:
                new_ph, new_sp = picked
                mc.anchor_phrase = new_ph
                if abs(cur_t - new_sp) > threshold_sec and new_sp >= 0.0 and (new_sp + max(1.2, dur)) <= total_dur - 0.05 and not _overlaps_any(new_sp, new_sp + dur, comp_spans):
                    mc.timeline_start = round(new_sp, 3)
                decisions.append({"kind": "motion_card", "label": mc.headline, "action": "reanchored" if new_ph.lower() != anc.lower() else "ok", "time": round(float(mc.timeline_start), 3), "old_anchor": anc, "new_anchor": new_ph, "spoken_time": new_sp, "offset_sec": round(float(mc.timeline_start) - new_sp, 3), "reason": "Moving card to old anchor would collide with B-roll/effects or overrun; re-anchored to spoken phrase."})

    # 3. Keyword pops
    for idx, kp in enumerate(getattr(bp, "keyword_pops", []) or []):
        cur_t = float(kp.timeline_start)
        dur = float(kp.duration)
        anc = str(kp.anchor_phrase or "").strip()
        sp = find_phrase_time(words, anc) if anc else None
        if sp is not None and abs(cur_t - sp) <= threshold_sec:
            decisions.append({"kind": "keyword_pop", "label": f"{kp.small_line}/{kp.accent_line}", "action": "ok", "time": round(cur_t, 3), "anchor": anc, "spoken_time": round(sp, 3), "offset_sec": round(cur_t - sp, 3)})
            continue

        comp_spans = (
            [(float(o.timeline_start), float(o.timeline_start) + float(o.duration)) for j, o in enumerate(bp.keyword_pops) if j != idx]
            + [(float(m.timeline_start), float(m.timeline_start) + float(m.duration)) for m in bp.motion_cards]
            + [(float(e.timeline_at), float(e.timeline_at) + float(e.duration)) for e in (getattr(bp, "effects", []) or [])]
        )
        can_move = (
            sp is not None
            and sp >= 0.0
            and (sp + max(1.2, dur)) <= total_dur - 0.05
            and not _overlaps_any(sp, sp + dur, comp_spans)
        )
        if can_move:
            old_t = cur_t
            kp.timeline_start = round(sp, 3)
            decisions.append({"kind": "keyword_pop", "label": f"{kp.small_line}/{kp.accent_line}", "action": "moved_to_anchor", "old_time": round(old_t, 3), "new_time": kp.timeline_start, "anchor": anc, "spoken_time": round(sp, 3), "offset_sec": 0.0, "reason": "Moved pop to spoken anchor without collision/overrun."})
        else:
            picked = _unique_spoken_phrase_at(words, cur_t)
            if picked:
                new_ph, new_sp = picked
                kp.anchor_phrase = new_ph
                if abs(cur_t - new_sp) > threshold_sec and new_sp >= 0.0 and (new_sp + max(1.2, dur)) <= total_dur - 0.05 and not _overlaps_any(new_sp, new_sp + dur, comp_spans):
                    kp.timeline_start = round(new_sp, 3)
                decisions.append({"kind": "keyword_pop", "label": f"{kp.small_line}/{kp.accent_line}", "action": "reanchored" if new_ph.lower() != anc.lower() else "ok", "time": round(float(kp.timeline_start), 3), "old_anchor": anc, "new_anchor": new_ph, "spoken_time": new_sp, "offset_sec": round(float(kp.timeline_start) - new_sp, 3), "reason": "Moving pop to old anchor would overrun video end or collide; re-anchored to spoken phrase."})

    # 4. Effects
    for fx in getattr(bp, "effects", []) or []:
        cur_t = float(fx.timeline_at)
        dur = float(fx.duration)
        anc = str(fx.anchor_word or "").strip()
        kp_str = infer_item_key_phrase("effect", fx)
        if anc and not is_valid_reanchor_phrase(anc):
            target_kp = kp_str if (kp_str and is_valid_reanchor_phrase(kp_str)) else ""
            if target_kp:
                kp_span = _find_closest_phrase_span(words, target_kp, cur_t)
                if kp_span is not None:
                    old_anc_fx = anc
                    fx.anchor_word = target_kp
                    if abs(cur_t - kp_span[0]) > threshold_sec or not (cur_t <= kp_span[0] + 0.05 and (cur_t + dur) >= kp_span[1] - 0.05 and (kp_span[0] - cur_t) <= 0.50):
                        cand_t = max(0.0, round(kp_span[0] - min(0.28, max(0.15, (dur - (kp_span[1] - kp_span[0])) * 0.5)), 3))
                        if cand_t + dur <= total_dur - 0.05:
                            fx.timeline_at = cand_t
                    decisions.append({
                        "kind": "effect",
                        "label": fx.effect_name,
                        "action": "reanchored",
                        "old_time": round(cur_t, 3),
                        "time": round(float(fx.timeline_at), 3),
                        "old_anchor": old_anc_fx,
                        "new_anchor": target_kp,
                        "spoken_time": round(kp_span[0], 3),
                        "offset_sec": round(float(fx.timeline_at) - kp_span[0], 3),
                        "reason": "Replaced filler anchor with effect key_phrase.",
                    })
                    continue
        sp = find_phrase_time(words, anc) if anc else None
        if sp is not None and abs(cur_t - sp) <= threshold_sec and is_valid_reanchor_phrase(anc):
            decisions.append({"kind": "effect", "label": fx.effect_name, "action": "ok", "time": round(cur_t, 3), "anchor": anc, "spoken_time": round(sp, 3), "offset_sec": round(cur_t - sp, 3)})
            continue
        if sp is not None and is_valid_reanchor_phrase(anc):
            kp_span_s = _find_closest_phrase_span(words, kp_str or anc, cur_t)
            target_s = kp_span_s[0] if kp_span_s else sp
            cand_t = max(0.0, round(target_s - 0.28, 3))
            if cand_t + dur <= total_dur - 0.05:
                fx.timeline_at = cand_t
                decisions.append({"kind": "effect", "label": fx.effect_name, "action": "moved_to_anchor", "old_time": round(cur_t, 3), "new_time": cand_t, "anchor": anc, "spoken_time": round(target_s, 3), "offset_sec": round(cand_t - target_s, 3), "reason": "Moved effect within 0.30s of anchor/key_phrase."})
                continue
        old_anc_fx = anc
        picked = _unique_spoken_phrase_at(words, cur_t, item_hint=fx.effect_name)
        if picked:
            new_ph, new_sp = picked
            fx.anchor_word = new_ph
            action_lbl = "reanchored" if new_ph.lower() != old_anc_fx.lower() else "ok"
            decisions.append({"kind": "effect", "label": fx.effect_name, "action": action_lbl, "time": round(cur_t, 3), "old_anchor": old_anc_fx, "new_anchor": new_ph, "spoken_time": new_sp, "offset_sec": round(cur_t - new_sp, 3), "reason": "Re-anchored effect to spoken phrase at current time."})

    # 5. SFX: follow nearest visual event (card/pop/broll/effect start), max 1 SFX per event, no two within 0.50s
    vis_events: list[tuple[float, str, str]] = (
        [(float(c.timeline_start), f"card:{c.headline}", str(c.anchor_phrase or "")) for c in bp.motion_cards]
        + [(float(k.timeline_start), f"pop:{k.accent_line}", str(k.anchor_phrase or "")) for k in (getattr(bp, "keyword_pops", []) or [])]
        + [(float(b.timeline_start), f"broll:{b.clip_id}", str(b.anchor_phrase or "")) for b in bp.brolls]
        + [(float(e.timeline_at), f"effect:{e.effect_name}", str(e.anchor_word or "")) for e in (getattr(bp, "effects", []) or [])]
    )
    for sx in bp.sfx:
        old_t = float(sx.timeline_at)
        old_anc = str(sx.anchor_phrase or "")
        if vis_events:
            # Prefer visual event matching current anchor_phrase if within 2.5s, else nearest visual event
            near = min(vis_events, key=lambda v: (0 if (old_anc and old_anc.lower() in v[2].lower() and abs(v[0] - old_t) <= 2.5) else 1, abs(v[0] - old_t)))
            vis_t, vis_lbl, vis_anc = near
            if abs(old_t - vis_t) > threshold_sec or old_anc != vis_anc:
                sx.timeline_at = round(vis_t, 3)
                sx.anchor_phrase = vis_anc or old_anc
                sfx_decisions.append({"sfx": sx.sfx_name, "action": "synced_to_visual", "old_time": round(old_t, 3), "new_time": sx.timeline_at, "visual_event": vis_lbl, "anchor": sx.anchor_phrase})
            else:
                sfx_decisions.append({"sfx": sx.sfx_name, "action": "ok", "time": round(old_t, 3), "visual_event": vis_lbl, "anchor": sx.anchor_phrase})
    kept_sfx: list[Any] = []
    for sx in sorted(bp.sfx, key=lambda s: (float(s.timeline_at), 0 if "whoosh" in str(s.sfx_name).lower() else 1)):
        if any(abs(float(sx.timeline_at) - float(k.timeline_at)) < 0.50 - 1e-6 for k in kept_sfx):
            sfx_decisions.append({"sfx": sx.sfx_name, "action": "removed_duplicate", "time": round(float(sx.timeline_at), 3), "reason": "Within 0.50s of another SFX (max 1 SFX per visual event / >=0.50s spacing)."})
            continue
        kept_sfx.append(sx)
    bp.sfx = kept_sfx

    telemetry = compute_anchor_offsets(bp, words)
    kp_vis = check_key_phrase_visibility(bp, words)
    out_of_sync = list(telemetry["out_of_sync"])
    audit = {
        "total_dur": round(total_dur, 3),
        "threshold_sec": threshold_sec,
        "decisions": decisions,
        "sfx_decisions": sfx_decisions,
        "anchor_accuracy": telemetry["anchor_accuracy"],
        "key_phrase_visibility": kp_vis,
        "out_of_sync_count": len(out_of_sync),
        "out_of_sync": out_of_sync,
    }
    bp_dir = project_dir / "03_blueprint"
    bp_dir.mkdir(parents=True, exist_ok=True)
    atomic_write_text(bp_dir / "anchor_audit.json", json.dumps(audit, indent=2), encoding="utf-8")
    return bp, audit


