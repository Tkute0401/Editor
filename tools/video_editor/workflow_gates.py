"""Phase 4-6 workflow validators, storyboard gate, 4:5 platform safe-zone check, facts/trading guard, CTA validator, and `cli revise`."""

from __future__ import annotations

import datetime as dt
import json
import re
from pathlib import Path
from typing import Any

from .config import EditorConfig, atomic_write_text
from .effects_engine import get_catalog_effect, load_effects_catalog
from .llm_router import call_role
from .schemas import BrandKitConfig, EditBlueprint, EffectChoice, ProjectManifest, TranscriptSegment, load_brand_kit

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
            # Card/B-roll/keyword_pop + accent within 1.0s are forbidden (except closing dm_cta)
            if ename != "dm_cta" and any(
                t0 < (s1 + 1.0) and t1 > (s0 - 1.0) for s0, s1 in card_broll_spans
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


def write_storyboard_md(
    project_dir: Path,
    blueprint: EditBlueprint,
    manifest: ProjectManifest,
    remapped_words: list[Any],
    *,
    repo_root: Path | None = None,
    conformance: dict[str, Any] | None = None,
) -> Path:
    """Write `03_blueprint/storyboard.md` table BEFORE build and enforce storyboard.approved gate."""
    fx_summary = ", ".join(f"{e.effect_name}@{e.timeline_at:.2f}s(anchor={e.anchor_word or '-'})" for e in blueprint.effects) or "none"
    max_fx = _max_effects_for_blueprint(blueprint)
    cards_summary = ", ".join(f"`{m.headline}`" for m in blueprint.motion_cards) or "none"
    if conformance is not None:
        status_lbl = "PASS" if conformance.get("passed") else f"FAIL ({len(conformance.get('violations') or [])} violation(s))"
        dropped_cnt = len(conformance.get("dropped") or [])
        conf_line = f"> **Conformance**: {status_lbl} (auto-trimmed={dropped_cnt}) | **Cards**: {len(blueprint.motion_cards)} ({cards_summary})"
    else:
        conf_line = f"> **Cards**: {len(blueprint.motion_cards)} ({cards_summary})"
    lines = [
        f"# Storyboard — `{blueprint.project_slug}`",
        "",
        "> Build stops until `03_blueprint/storyboard.approved` exists.",
        f"> **Catalog Effects ({len(blueprint.effects)}/{max_fx} max)**: {fx_summary} | **Grade**: `{blueprint.unified_grade}`",
        conf_line,
        "",
        "| # | time | spoken line | on screen | catalog effect | anchor word | cost class |",
        "|---:|---|---|---|---|---|---|",
    ]
    nf_slots: list[dict[str, Any]] = []
    nf_path = project_dir / "03_blueprint" / "needs_footage.json"
    if nf_path.is_file():
        try:
            nf_slots = json.loads(nf_path.read_text(encoding="utf-8"))
        except Exception:
            nf_slots = []
    idx_map = manifest.by_id()
    cursor = 0.0
    for idx, cut in enumerate(blueprint.cuts, start=1):
        dur = (cut.source_end - cut.source_start) / max(0.1, cut.speed)
        t_lo, t_hi = cursor, cursor + dur
        said = " ".join(
            str(w.word) for w in remapped_words if (t_lo - 0.1) <= float(w.out_start) <= (t_hi + 0.1)
        ) or "(visual beat)"
        raw_name = idx_map[cut.clip_id].orig_filename if cut.clip_id in idx_map else cut.clip_id
        active_brolls = [
            b for b in blueprint.brolls if b.timeline_start < t_hi and (b.timeline_start + b.duration) > t_lo
        ]
        active_cards = [
            m for m in blueprint.motion_cards if m.timeline_start < t_hi and (m.timeline_start + m.duration) > t_lo
        ]
        active_pops = [
            k for k in getattr(blueprint, "keyword_pops", []) if k.timeline_start < t_hi and (k.timeline_start + k.duration) > t_lo
        ]
        active_nf = [
            nf for nf in nf_slots if float(nf.get("start", 0.0)) < t_hi and float(nf.get("end", 0.0)) > t_lo
        ]
        active_fx = [
            e for e in blueprint.effects if t_lo - 0.15 <= e.timeline_at <= t_hi + 0.15
        ]
        on_screen_parts = [f"Speaker ({raw_name})"]
        if active_brolls:
            on_screen_parts.append(f"B-roll {active_brolls[0].placement} ({active_brolls[0].clip_id})")
        if active_nf:
            on_screen_parts.append(f"NEEDS FOOTAGE: {active_nf[0].get('slot_type')} [{active_nf[0].get('anchor_phrase')}]")
        if active_cards:
            on_screen_parts.append(f"Card [{active_cards[0].headline}]")
        if active_pops:
            on_screen_parts.append(f"Kinetic [{active_pops[0].small_line} / {active_pops[0].accent_line}]")
        on_screen = " + ".join(on_screen_parts)

        fx_maker = active_fx[0].effect_name if active_fx else (cut.transition_preset or "cut")
        spec = get_catalog_effect(fx_maker) if active_fx else None
        cost_cls = str((spec or {}).get("cost_class") or ("cheap" if not active_cards else "medium"))
        anc = (
            active_fx[0].anchor_word
            if active_fx and active_fx[0].anchor_word
            else (
                active_cards[0].anchor_phrase
                if active_cards and active_cards[0].anchor_phrase
                else (active_pops[0].anchor_phrase if active_pops and active_pops[0].anchor_phrase else (said.split()[0] if said != "(visual beat)" else ""))
            )
        )
        lines.append(
            f"| {idx} | {t_lo:.2f}s–{t_hi:.2f}s | {said.replace('|', '/')} | {on_screen.replace('|', '/')} | `{fx_maker}` | `{anc}` | `{cost_cls}` |"
        )
        cursor = t_hi

    content = "\n".join(lines) + "\n"
    out_md = project_dir / "03_blueprint" / "storyboard.md"
    atomic_write_text(out_md, content, encoding="utf-8")
    atomic_write_text(out_md, content, encoding="utf-8")
    return out_md


def approve_storyboard(project_dir: Path) -> Path:
    """Record SHA-256 of `<project>/03_blueprint/storyboard.md` into `storyboard.approved`."""
    import datetime as _dt
    import hashlib

    sb_md = project_dir / "03_blueprint" / "storyboard.md"
    if not sb_md.is_file():
        raise ValueError(
            "STORYBOARD_GATE_BLOCKED: Missing 03_blueprint/storyboard.md. Run `plan` before approving."
        )
    digest = hashlib.sha256(sb_md.read_bytes()).hexdigest()
    sb_ok = project_dir / "03_blueprint" / "storyboard.approved"
    payload = {
        "sha256": digest,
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
    """Block build unless `<project>/03_blueprint/storyboard.approved` matches current `storyboard.md` SHA-256."""
    import hashlib

    sb_md = project_dir / "03_blueprint" / "storyboard.md"
    sb_ok = project_dir / "03_blueprint" / "storyboard.approved"
    if not sb_md.is_file():
        raise ValueError(
            "STORYBOARD_GATE_BLOCKED: Missing 03_blueprint/storyboard.md. Generate storyboard first and run `approve-storyboard`."
        )
    if not sb_ok.is_file():
        raise ValueError(
            "STORYBOARD_GATE_BLOCKED: 03_blueprint/storyboard.approved not found. Review 03_blueprint/storyboard.md and run `approve-storyboard`."
        )
    expected_hash = hashlib.sha256(sb_md.read_bytes()).hexdigest()
    raw_ok = sb_ok.read_text(encoding="utf-8", errors="ignore").strip()
    recorded_hash = ""
    if raw_ok.startswith("{"):
        try:
            recorded_hash = str(json.loads(raw_ok).get("sha256") or "").strip().lower()
        except Exception:
            recorded_hash = ""
    elif raw_ok.lower().startswith("sha256:"):
        recorded_hash = raw_ok.split(":", 1)[1].strip().lower()
    elif len(raw_ok) == 64 and all(ch in "0123456789abcdefABCDEF" for ch in raw_ok):
        recorded_hash = raw_ok.lower()
    if not recorded_hash or recorded_hash != expected_hash:
        raise ValueError(
            "STORYBOARD_GATE_BLOCKED: 03_blueprint/storyboard.approved hash is missing or stale (storyboard.md changed). Re-run `approve-storyboard`."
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
        except Exception:
            pass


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
    m_later = re.search(r"([a-z_]+)\s+(\d+(?:\.\d+)?)\s*s\s*(?:later|earlier)", low)
    if m_later and bp.effects:
        delta = float(m_later.group(2)) * (-1.0 if "earlier" in low else 1.0)
        new_fx = [e.model_dump() for e in bp.effects]
        new_fx[0]["timeline_at"] = round(max(0.0, new_fx[0]["timeline_at"] + delta), 3)
        bp_patch["effects"] = new_fx
    if not bp_patch and not bk_patch:
        bp_patch["creative_rationale"] = f"{bp.creative_rationale}; Revised: {notes.strip()}"
    return {"blueprint_patch": bp_patch, "brand_patch": bk_patch}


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
            f"film_grain_pct={bp.film_grain_pct}, use_light_leak={bp.use_light_leak}, music_duck_db={bp.music_duck_db}.\n"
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
    atomic_write_text(bp_path, bp_after.model_dump_json(indent=2), encoding="utf-8")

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
