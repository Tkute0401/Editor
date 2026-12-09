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


def select_catalog_effects_for_blueprint(
    blueprint: EditBlueprint,
    remapped_words: list[Any],
    project_dir: Path,
) -> tuple[list[EffectChoice], list[str]]:
    """
    Deterministically pick catalog-approved effects from `catalog.json` anchored to transcript words,
    and log every selection + rationale to `03_blueprint/effect_log.json`.
    """
    load_effects_catalog()
    total_dur = sum((c.source_end - c.source_start) / c.speed for c in blueprint.cuts)
    log_entries: list[dict[str, Any]] = []
    choices: list[EffectChoice] = []

    def _find_anchor_word(preferred_tokens: set[str], target_frac: float) -> tuple[str, float]:
        if not remapped_words:
            return "", round(total_dur * target_frac, 2)
        target_t = total_dur * target_frac
        best = None
        for w in remapped_words:
            tok = re.sub(r"[^\w]+", "", str(getattr(w, "word", "")).lower())
            if tok in preferred_tokens:
                return str(w.word), round(float(w.out_start), 2)
        # Fallback to word closest to target_t
        best = min(remapped_words, key=lambda w: abs(float(w.out_start) - target_t))
        return str(best.word), round(float(best.out_start), 2)

    # 1. Hook emphasis punch_zoom on first stressed / early word
    aw1, t1 = _find_anchor_word({"free", "edge", "institutional", "secret", "claude", "mistake", "trade"}, 0.08)
    if aw1:
        ec1 = EffectChoice(effect_name="punch_zoom", anchor_word=aw1, timeline_at=t1, duration=0.45, rationale="Hook emphasis crop on stressed keyword")
        choices.append(ec1)

    # 2. Mid-reel clean visual reset (moody_grade or spotlight) on second half if reel >= 12s
    if total_dur >= 12.0:
        aw2, t2 = _find_anchor_word({"strategy", "concept", "system", "prompt", "color", "moody", "workflow"}, 0.45)
        if aw2:
            ec2 = EffectChoice(effect_name="moody_grade", anchor_word=aw2, timeline_at=t2, duration=2.0, rationale="Visual contrast shift on mid-reel concept change")
            choices.append(ec2)

    # 3. CTA-matching ending effect when cta_style requires comment/dm keyword
    eff_cta = blueprint.cta_style
    if eff_cta in {"comment_keyword", "dm_keyword"} and (blueprint.cta_keyword or "").strip():
        aw3, t3 = _find_anchor_word({"comment", "dm", "below", "join", "link", "free"}, 0.88)
        ec3 = EffectChoice(
            effect_name="dm_cta",
            anchor_word=aw3,
            timeline_at=max(0.5, round(total_dur - 2.6, 2)),
            duration=2.4,
            rationale=f"Closing CTA matching cta_style={eff_cta}",
            parameters={"keyword": blueprint.cta_keyword.strip().upper()},
        )
        choices.append(ec3)

    for c in choices:
        log_entries.append(c.model_dump())

    log_path = project_dir / "03_blueprint" / "effect_log.json"
    atomic_write_text(log_path, json.dumps({"catalog_effects": log_entries}, indent=2), encoding="utf-8")
    notes = [f"Selected catalog effect '{c.effect_name}' @ {c.timeline_at:.2f}s (anchor='{c.anchor_word}'): {c.rationale}" for c in choices]
    return choices, notes


def validate_blueprint_effects(
    blueprint: EditBlueprint,
    remapped_words: list[Any] | None = None,
) -> list[str]:
    """Ensure every effect in blueprint.effects exists in catalog.json and has a valid transcript anchor word."""
    errors: list[str] = []
    transcript_tokens = {
        re.sub(r"[^\w]+", "", str(getattr(w, "word", "")).lower())
        for w in (remapped_words or [])
    }
    if len(blueprint.effects) > 8:
        errors.append(f"EFFECT_RESTRAINT_MAX_8: {len(blueprint.effects)} catalog effects exceeds 8-effect cap.")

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
) -> Path:
    """Write `03_blueprint/storyboard.md` table BEFORE build and enforce storyboard.approved gate."""
    fx_summary = ", ".join(f"{e.effect_name}@{e.timeline_at:.2f}s(anchor={e.anchor_word or '-'})" for e in blueprint.effects) or "none"
    lines = [
        f"# Storyboard — `{blueprint.project_slug}`",
        "",
        f"> Build stops until `03_blueprint/storyboard.approved` exists.",
        f"> **Catalog Effects ({len(blueprint.effects)}/8 max)**: {fx_summary} | **Grade**: `{blueprint.unified_grade}` | **Cards**: `FREE MASTERCLASS`, `CLICK BELOW TO JOIN`",
        "",
        "| # | time | spoken line | on screen | catalog effect | anchor word | cost class |",
        "|---:|---|---|---|---|---|---|",
    ]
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
        active_fx = [
            e for e in blueprint.effects if t_lo - 0.15 <= e.timeline_at <= t_hi + 0.15
        ]
        on_screen_parts = [f"Speaker ({raw_name})"]
        if active_brolls:
            on_screen_parts.append(f"B-roll {active_brolls[0].placement} ({active_brolls[0].clip_id})")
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
    if repo_root is not None:
        atomic_write_text(repo_root / "03_blueprint" / "storyboard.md", content, encoding="utf-8")
    return out_md


def check_storyboard_gate(project_dir: Path, repo_root: Path | None = None) -> None:
    """Block build when storyboard.approved has not been confirmed after storyboard.md."""
    sb_md = project_dir / "03_blueprint" / "storyboard.md"
    sb_ok = project_dir / "03_blueprint" / "storyboard.approved"
    root_md = (repo_root / "03_blueprint" / "storyboard.md") if repo_root is not None else None
    root_ok = (repo_root / "03_blueprint" / "storyboard.approved") if repo_root is not None else None
    has_md = sb_md.is_file() or bool(root_md and root_md.is_file())
    has_ok = sb_ok.is_file() or bool(root_ok and root_ok.is_file())
    if not has_md:
        raise ValueError(
            "STORYBOARD_GATE_BLOCKED: Missing 03_blueprint/storyboard.md. Generate storyboard first and wait for 03_blueprint/storyboard.approved."
        )
    if not has_ok:
        raise ValueError(
            "STORYBOARD_GATE_BLOCKED: 03_blueprint/storyboard.approved not found. Review 03_blueprint/storyboard.md and create storyboard.approved to proceed."
        )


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
        prompt = (
            "Map these editor revision notes to JSON diffs over `blueprint_patch` and `brand_patch`.\n"
            f"Current blueprint fields: caption_style={bp.caption_style}, unified_grade={bp.unified_grade}, "
            f"film_grain_pct={bp.film_grain_pct}, use_light_leak={bp.use_light_leak}, music_duck_db={bp.music_duck_db}.\n"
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
