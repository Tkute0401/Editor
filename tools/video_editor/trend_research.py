"""Instagram Popular Trends & Viral Ideas Research (metrics ranking, hook bank, and niche ideation)."""

from __future__ import annotations

import csv
import datetime as dt
import hashlib
import json
import re
import time
from pathlib import Path
from typing import Any

import httpx

from .config import EditorConfig, atomic_write_text, build_https_ssl_context
from .global_library import LONGFORM_FORMATS, _normalize_format_type
from .llm_router import call_role
from .schemas import FormatType

TREND_CACHE_TTL_SEC = 6 * 3600
_TREND_UA = "DigitalSupremacyVideoEditor/1.0 (+https://github.com/digital-supremacy/video-editor)"


def _parse_num(val: Any) -> float:
    if val is None:
        return 0.0
    s = re.sub(r"[^0-9.]", "", str(val))
    try:
        return float(s) if s else 0.0
    except ValueError:
        return 0.0


def _scan_reference_corpus(ref_root: Path) -> list[dict[str, Any]]:
    """Collect metrics, hook text, caption, and audio cues from downloaded reference reel folders."""
    records: list[dict[str, Any]] = []
    if not ref_root.exists():
        return records

    candidates: list[Path] = []
    if list(ref_root.glob("*.mp4")) or (ref_root / "metrics.csv").is_file():
        candidates.append(ref_root)
    for sub in sorted(ref_root.rglob("metrics.csv")):
        if sub.parent not in candidates:
            candidates.append(sub.parent)

    for folder in candidates:
        mcsv = folder / "metrics.csv"
        row: dict[str, Any] = {}
        if mcsv.is_file():
            with mcsv.open(encoding="utf-8", newline="") as fh:
                rows = list(csv.DictReader(fh))
                if rows:
                    row = rows[0]

        likes = _parse_num(row.get("likes") or row.get("like_count"))
        comments = _parse_num(row.get("comments") or row.get("comment_count"))
        views = _parse_num(row.get("views") or row.get("video_view_count") or row.get("play_count"))
        caption = str(row.get("caption") or "").strip()
        engagement_score = round(views * 0.01 + likes * 1.0 + comments * 5.0, 1)

        hook_text = ""
        ref_md = folder / "REFERENCE_ANALYSIS.md"
        if ref_md.is_file():
            txt = ref_md.read_text(encoding="utf-8", errors="ignore")
            m_hook = re.search(r"## 3\. Hook.*?\n-\s*(.+)", txt)
            if m_hook:
                hook_text = m_hook.group(1).strip()[:220]

        style_json = folder / "STYLE_PROFILE.json"
        bpm = 0.0
        audio_attr = "NOT AVAILABLE"
        grade = "unknown"
        if style_json.is_file():
            try:
                sp = json.loads(style_json.read_text(encoding="utf-8"))
                bpm = float((sp.get("audio") or {}).get("median_bpm") or 0.0)
                attrs = (sp.get("audio") or {}).get("attributions") or []
                if attrs:
                    audio_attr = str(attrs[0])
                grade = str((sp.get("color_grade") or {}).get("dominant_grade") or "unknown")
            except (OSError, json.JSONDecodeError, ValueError, AttributeError):
                pass  # Optional IG style profile missing or malformed

        records.append(
            {
                "reel_id": folder.name,
                "folder": str(folder),
                "views": int(views),
                "likes": int(likes),
                "comments": int(comments),
                "engagement_score": engagement_score,
                "hook_preview": hook_text or (caption.splitlines()[0][:140] if caption else ""),
                "caption_preview": caption[:240],
                "bpm_est": bpm,
                "audio_attribution": audio_attr,
                "grade": grade,
            }
        )

    records.sort(key=lambda r: (r["engagement_score"], r["views"], r["likes"]), reverse=True)
    return records


def _extract_hook_formulas(records: list[dict[str, Any]], niche: str, cta_keyword: str = "INFO") -> list[dict[str, str]]:
    """Build reusable viral hook templates grounded in observed corpus patterns + niche."""
    niche_lbl = niche.strip() or "this space"
    kw = (cta_keyword or "INFO").strip().upper()
    formulas = [
        {
            "pattern": "Contrarian Myth-Buster",
            "template": f"Stop repeating the most common {niche_lbl} mistake — here is what actually moves the needle in 30 seconds.",
            "visual_cue": "0–2s bold word_slam + fast punch_zoom on stressed verb",
        },
        {
            "pattern": "Zero-to-Result Teardown",
            "template": f"I analyzed the top {niche_lbl} playbook so you don't have to — 3 things they all do in the first 3 seconds.",
            "visual_cue": "0–3s split_top_graphic proof + UI checklist",
        },
        {
            "pattern": "Cost/Time Shortcut",
            "template": f"Here is the exact 3-step {niche_lbl} workflow we use in production.",
            "visual_cue": "text_behind_head + before_after_slider reveal",
        },
        {
            "pattern": "Comment-to-DM Value Loop",
            "template": f"Comment '{kw}' and I'll send you the exact {niche_lbl} checklist.",
            "visual_cue": "dm_cta card in final 2.5s + sub_hit SFX",
        },
    ]
    for r in records[:3]:
        hp = r.get("hook_preview", "")
        if hp and hp != "NOT AVAILABLE":
            formulas.append(
                {
                    "pattern": f"Observed Winner ({r['reel_id']})",
                    "template": hp,
                    "visual_cue": f"Grade={r['grade']}, BPM={r['bpm_est'] or 'auto'}",
                }
            )
    return formulas


def infer_niche_from_project(
    project_dir: Path | None,
    raw_ctx: dict[str, Any] | None = None,
    client_ig: str = "",
) -> str:
    """Infer concrete niche from brand.json, handles/filenames, and transcript via weighted evidence."""
    if project_dir is not None:
        brand_p = project_dir / "01_input" / "brand_kit" / "brand.json"
        if brand_p.is_file():
            try:
                bj = json.loads(brand_p.read_text(encoding="utf-8"))
                for k in ("niche", "industry", "category"):
                    val = str(bj.get(k) or "").strip()
                    if val:
                        return val
            except Exception:
                pass
    blob_parts: list[str] = []
    meta_parts: list[str] = [str(client_ig or "")]
    if raw_ctx:
        blob_parts.append(str(raw_ctx.get("raw_opening_hook") or ""))
        blob_parts.append(" ".join(str(x) for x in (raw_ctx.get("topics") or [])))
        meta_parts.append(str(raw_ctx.get("client_ig") or ""))
    if project_dir is not None:
        meta_parts.append(project_dir.name)
        mf_p = project_dir / "02_index" / "manifest.json"
        if mf_p.is_file():
            try:
                mf_obj = json.loads(mf_p.read_text(encoding="utf-8"))
                for it in (mf_obj.get("items") or []):
                    if isinstance(it, dict) and it.get("category") == "raw":
                        meta_parts.append(str(it.get("orig_filename") or ""))
                        meta_parts.append(str(it.get("handle") or ""))
            except Exception:
                pass
        tr_p = project_dir / "02_index" / "transcript.json"
        if tr_p.is_file():
            try:
                segs = json.loads(tr_p.read_text(encoding="utf-8"))
                blob_parts.append(" ".join(str(s.get("text") or "") for s in segs if isinstance(s, dict)))
            except Exception:
                pass

    meta_blob = " ".join(meta_parts).lower()
    blob = " ".join(blob_parts).lower()

    scores: dict[str, int] = {
        "software & coding": 0,
        "trading & market analysis": 0,
        "real estate & property development": 0,
    }
    for t in ("code", "coding", "codebase", "software", "saas", "programming", "python", "react", "api", "debug", "backend", "frontend", "github", "typescript", "javascript", "docker"):
        if t in meta_blob:
            scores["software & coding"] += 4
        if re.search(rf"\b{re.escape(t)}\b", blob):
            scores["software & coding"] += 2

    for t in ("trading", "nifty", "forex", "candlestick", "stock market", "options", "drawdown", "liquidity"):
        if t in meta_blob:
            scores["trading & market analysis"] += 4
        if t in blob:
            scores["trading & market analysis"] += 2

    for t in ("real estate", "apartment", "housing", "realtor", "mortgage", "property", "properties", "square foot"):
        if t in meta_blob:
            scores["real estate & property development"] += 4
        if t in blob:
            scores["real estate & property development"] += 2

    best_niche, best_score = max(scores.items(), key=lambda kv: kv[1])
    if best_score >= 2:
        return best_niche
    return "general"


def _load_project_raw_context(project_dir: Path | None) -> dict[str, Any]:
    """Read current raw video transcript & IG style targets from `project_dir/02_index/` if present."""
    if project_dir is None:
        return {}
    idx_dir = Path(project_dir) / "02_index"
    ctx: dict[str, Any] = {}
    tr_path = idx_dir / "transcript.json"
    if tr_path.is_file():
        try:
            segs = json.loads(tr_path.read_text(encoding="utf-8"))
            if isinstance(segs, list) and segs:
                full_txt = " ".join(str(s.get("text") or "").strip() for s in segs if str(s.get("text") or "").strip())
                hook_txt = " ".join(
                    str(s.get("text") or "").strip()
                    for s in segs
                    if float(s.get("start", 99.0)) <= 4.0 and str(s.get("text") or "").strip()
                )
                ctx["raw_opening_hook"] = (hook_txt or full_txt)[:240]
                ctx["raw_transcript_preview"] = full_txt[:500]
                ctx["raw_segment_count"] = len(segs)
        except (OSError, json.JSONDecodeError, ValueError):
            pass  # Optional raw transcript unreadable
    st_path = idx_dir / "style_targets.json"
    if st_path.is_file():
        try:
            ctx["style_targets"] = json.loads(st_path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            pass  # Optional style_targets.json unreadable
    return ctx


def _build_format_guidance(target_format: str) -> dict[str, Any]:
    """Return format-specific pacing, audio mastering, caption, and licensing guidance."""
    if target_format == "format_3_podcast":
        return {
            "target_format": target_format,
            "aspect_ratio": "16:9",
            "visual_hold_target_sec": [6.0, 12.0],
            "cold_open_sec": [15.0, 30.0],
            "target_lufs": -16.0,
            "caption_mode": "selective_emphasis_and_lower_third",
            "licensing_policy": "strictly_copyright_free",
            "editing_notes": "Dual-cam or speaker+slide 16:9 framing with center-safe 9:16 margins for clipping; room-tone ambience and chapter lower-thirds.",
        }
    if target_format == "format_2_youtube":
        return {
            "target_format": target_format,
            "aspect_ratio": "16:9",
            "visual_hold_target_sec": [8.0, 12.0],
            "cold_open_sec": [15.0, 30.0],
            "target_lufs": -14.0,
            "caption_mode": "selective_emphasis_and_lower_third",
            "licensing_policy": "strictly_copyright_free",
            "editing_notes": "In-medias-res cold open matching title/thumbnail promise; modular Setup -> Tension -> Payoff -> Re-Hook segments with docuseries cards and 2.5D parallax.",
        }
    if target_format == "format_4_faceless":
        return {
            "target_format": target_format,
            "aspect_ratio": "16:9",
            "visual_hold_target_sec": [4.0, 8.0],
            "cold_open_sec": [10.0, 20.0],
            "target_lufs": -14.0,
            "caption_mode": "selective_emphasis_and_lower_third",
            "licensing_policy": "strictly_copyright_free",
            "editing_notes": "Voiceover-led visual storytelling alternating archival B-roll, animated charts/cards, and 2.5D depth parallax every 4-8s.",
        }
    return {
        "target_format": "format_1_shorts",
        "aspect_ratio": "9:16",
        "visual_hold_target_sec": [1.5, 3.5],
        "cold_open_sec": [0.5, 1.5],
        "target_lufs": -14.0,
        "caption_mode": "continuous_hormozi_or_phrase_box",
        "licensing_policy": "shortform_unrestricted",
        "editing_notes": "1s in-media-res frame-1 collision, aggressive silence subtraction, 2-4s pattern interrupts without confetti, 1-frame snap loop ending.",
    }


def _build_structured_hook_bank(niche: str, target_format: str, raw_ctx: dict[str, Any]) -> dict[str, Any]:
    """Build 1s hooks, Target-Transformation-Stakes hooks, But/Therefore arcs, and music dropout cues."""
    niche_lbl = niche.strip() or "creator growth"
    is_longform = target_format in LONGFORM_FORMATS
    opening_ref = str(raw_ctx.get("raw_opening_hook") or "").strip()

    one_sec_hooks = [
        {
            "label": "Frame-1 Contrast Collision",
            "spoken_0_to_1s": f"Stop doing this in {niche_lbl}.",
            "visual_0_to_1s": "Immediate punch_zoom + bold 2-4 word word_slam inside safe zone + sub_hit SFX.",
        },
        {
            "label": "Tactile Stakes Opener",
            "spoken_0_to_1s": f"Most {niche_lbl} workflows fail in the first 3 seconds.",
            "visual_0_to_1s": "before_after_slider or liquid_glass_graph flash + crisp UI click.",
        },
        {
            "label": "Curiosity Gap Claim",
            "spoken_0_to_1s": f"Here is the {niche_lbl} trick nobody measures.",
            "visual_0_to_1s": "match_cut_editorial lock-on keyword + 0.15s J-cut audio lead.",
        },
    ]
    if opening_ref:
        one_sec_hooks.insert(
            0,
            {
                "label": "Raw Opening Anchor",
                "spoken_0_to_1s": opening_ref[:90],
                "visual_0_to_1s": "Tight frame-1 punch_zoom + kinetic keyword card on first stressed noun.",
            },
        )

    tts_hooks = [
        {
            "target": f"Creators and teams building in {niche_lbl}",
            "transformation": "Cut wasted timeline friction and double retention past the first 30 seconds",
            "stakes": "Without fixing this pacing bottleneck, viewers swipe away before your core proof lands",
            "script_line": (
                f"If you make {niche_lbl} videos and lose viewers early, this 3-step pacing shift keeps attention locked "
                f"all the way to the payoff."
            ),
        },
        {
            "target": f"Anyone scaling a {niche_lbl} channel",
            "transformation": "Turn static talking-head explanations into high-contrast visual stories",
            "stakes": "Static holds past 10 seconds cause steep mid-roll drop-off",
            "script_line": (
                f"Most {niche_lbl} breakdowns look identical; swapping raw holds for visual proof resets changes retention immediately."
            ),
        },
    ]

    but_therefore_arcs = [
        {
            "arc_name": "Expectation Flip Arc",
            "setup": f"Everyone in {niche_lbl} starts by copying flashy edits.",
            "but": "BUT viewers tune out within 3 seconds when visuals have no narrative tension.",
            "therefore": "THEREFORE pair every claim with a concrete visual proof beat and a 0.35s music dropout right before the reveal.",
            "payoff": "Resulting in clean curiosity loops and higher completion.",
        },
        {
            "arc_name": "Constraint-to-Breakthrough Arc",
            "setup": f"We tested the standard {niche_lbl} workflow on a real project.",
            "but": "BUT half the timeline dragged with dead air and unmotivated B-roll.",
            "therefore": "THEREFORE we tightened silent gaps, matched visual treatments to each beat, and anchored key metrics on screen.",
            "payoff": "Turning a slow draft into a focused, high-retention edit.",
        },
    ]

    music_dropout_cues = [
        {
            "trigger_moment": "Pre-hook thesis / contrarian twist",
            "pre_offset_sec": 0.35 if not is_longform else 0.5,
            "duration_sec": 0.4,
            "attenuation_db": -36.0,
            "sfx_accent": "tape_stop or sub_hit on re-entry",
        },
        {
            "trigger_moment": "Before primary proof metric / verdict reveal",
            "pre_offset_sec": 0.3,
            "duration_sec": 0.45,
            "attenuation_db": -36.0,
            "sfx_accent": "riser leading into dropout, crisp hit on punchline",
        },
    ]

    return {
        "1s_hook": one_sec_hooks,
        "tts_hook": tts_hooks,
        "but_therefore_arcs": but_therefore_arcs,
        "music_dropout_cues": music_dropout_cues,
        "format_guidance": _build_format_guidance(target_format),
    }


def _fetch_live_trend_signals(
    niche: str,
    target_format: str,
    out_dir: Path,
) -> tuple[list[dict[str, str]], str]:
    """
    Execute bounded live HTTP trend/style research with disk cache and graceful offline fallback.
    Queries public creator/editing feeds with short timeouts; never raises on network failure.
    """
    cache_key = hashlib.sha256(f"{niche.lower()}|{target_format}".encode("utf-8")).hexdigest()[:16]
    cache_path = out_dir / "_trend_research_cache.json"
    if cache_path.is_file():
        try:
            cached = json.loads(cache_path.read_text(encoding="utf-8"))
            if (
                cached.get("cache_key") == cache_key
                and (time.time() - float(cached.get("fetched_epoch") or 0.0)) < TREND_CACHE_TTL_SEC
            ):
                return list(cached.get("signals") or []), "cached"
        except (OSError, json.JSONDecodeError, ValueError):
            pass  # Trend cache invalid; refresh from network

    fmt_term = "youtube podcast long form retention editing" if target_format in LONGFORM_FORMATS else "short form reels retention editing hooks"
    query_str = f"{niche} {fmt_term}".strip()
    signals: list[dict[str, str]] = []
    endpoints = [
        (
            "reddit_videoediting",
            "https://www.reddit.com/r/VideoEditing/search.json",
            {"q": f"{niche} editing retention", "restrict_sr": "on", "sort": "top", "t": "year", "limit": "4"},
        ),
        (
            "hn_algolia",
            "https://hn.algolia.com/api/v1/search",
            {"query": query_str[:80], "hitsPerPage": "4"},
        ),
    ]

    try:
        ctx = build_https_ssl_context()
        with httpx.Client(timeout=6.0, verify=ctx, headers={"User-Agent": _TREND_UA}, follow_redirects=True) as client:
            for src_name, url, params in endpoints:
                try:
                    resp = client.get(url, params=params)
                    if resp.status_code >= 400:
                        continue
                    payload = resp.json()
                    if src_name == "reddit_videoediting":
                        for child in ((payload.get("data") or {}).get("children") or [])[:4]:
                            d = child.get("data") or {}
                            title = str(d.get("title") or "").strip()
                            if title:
                                signals.append(
                                    {
                                        "source": "reddit/r/VideoEditing",
                                        "title": title[:160],
                                        "url": f"https://www.reddit.com{d.get('permalink', '')}",
                                    }
                                )
                    elif src_name == "hn_algolia":
                        for hit in (payload.get("hits") or [])[:4]:
                            title = str(hit.get("title") or "").strip()
                            if title:
                                signals.append(
                                    {
                                        "source": "hn_algolia",
                                        "title": title[:160],
                                        "url": str(hit.get("url") or f"https://news.ycombinator.com/item?id={hit.get('objectID', '')}"),
                                    }
                                )
                except (OSError, ValueError, KeyError, json.JSONDecodeError, httpx.HTTPError):
                    continue  # HN search query failed; try next query
    except (OSError, ValueError, httpx.HTTPError):
        pass  # Trend network fetch unavailable; return offline fallback

    status = "live_http" if signals else "offline_fallback"
    if signals:
        try:
            atomic_write_text(
                cache_path,
                json.dumps(
                    {
                        "cache_key": cache_key,
                        "fetched_epoch": time.time(),
                        "niche": niche,
                        "target_format": target_format,
                        "signals": signals,
                    },
                    indent=2,
                ),
                encoding="utf-8",
            )
        except OSError:
            pass  # Trend cache write is best-effort; next run rebuilds it
    return signals, status


def generate_viral_trends_report(
    ref_root: Path,
    out_dir: Path,
    cfg: EditorConfig,
    *,
    niche: str = "creator & business growth",
    target_format: FormatType = "format_1_shorts",
    local_only: bool = False,
    project_dir: Path | None = None,
) -> dict[str, Any]:
    """Produce 05_research/VIRAL_TRENDS_REPORT.md + 05_research/HOOK_BANK.json."""
    eff_format = _normalize_format_type(target_format)
    ref_root = Path(ref_root).resolve()
    out_dir = Path(out_dir).resolve()
    out_dir.mkdir(parents=True, exist_ok=True)

    raw_ctx = _load_project_raw_context(project_dir)
    if not niche or niche.strip().lower() == "creator & business growth":
        niche = infer_niche_from_project(project_dir, raw_ctx)
    records = _scan_reference_corpus(ref_root)
    hooks = _extract_hook_formulas(records, niche)
    structured = _build_structured_hook_bank(niche, eff_format, raw_ctx)

    live_signals: list[dict[str, str]] = []
    live_status = "skipped_local_only"
    llm_ideas = ""
    if not local_only:
        live_signals, live_status = _fetch_live_trend_signals(niche, eff_format, out_dir)
        summary_blob = json.dumps(
            {
                "niche": niche,
                "target_format": eff_format,
                "raw_context": raw_ctx,
                "top_reels": records[:5],
                "hook_patterns": hooks[:4],
                "live_trends": live_signals[:6],
                "format_guidance": structured["format_guidance"],
            },
            indent=2,
        )
        resp = call_role(
            "text_heavy",
            prompt=(
                f"Based on these creator metrics, live trend signals & hooks for niche '{niche}' "
                f"(target_format={eff_format}), propose 5 specific video concepts "
                f"(title, 1s/TTS hook, visual format, audio/music-dropout cue, CTA). "
                f"Never invent fake performance numbers.\n\n{summary_blob}"
            ),
            cfg=cfg,
            max_tokens=900,
            temperature=0.3,
        )
        if resp.get("ok") and str(resp.get("text") or "").strip():
            llm_ideas = str(resp["text"]).strip()

    hook_bank_path = out_dir / "HOOK_BANK.json"
    report_path = out_dir / "VIRAL_TRENDS_REPORT.md"

    hook_bank_payload = {
        "generated_at": dt.datetime.now(dt.timezone.utc).isoformat(),
        "niche": niche,
        "target_format": eff_format,
        "live_research_status": live_status,
        "live_trends": live_signals,
        "raw_context": raw_ctx,
        "corpus_count": len(records),
        "hooks": hooks,
        "1s_hook": structured["1s_hook"],
        "tts_hook": structured["tts_hook"],
        "but_therefore_arcs": structured["but_therefore_arcs"],
        "music_dropout_cues": structured["music_dropout_cues"],
        "format_guidance": structured["format_guidance"],
        "top_reels": records[:10],
    }

    atomic_write_text(
        hook_bank_path,
        json.dumps(hook_bank_payload, indent=2),
        encoding="utf-8",
    )

    fg = structured["format_guidance"]
    lines = [
        f"# Viral Trends & Hook Research — `{niche}` (`{eff_format}`)",
        "",
        f"- **Generated**: `{dt.datetime.now(dt.timezone.utc).isoformat()}`",
        f"- **Target Format**: `{eff_format}` (`{fg['aspect_ratio']}`, `{fg['target_lufs']} LUFS`, licensing=`{fg['licensing_policy']}`)",
        f"- **Live Research Status**: `{live_status}` ({len(live_signals)} signal(s))",
        f"- **Reference Reels Scanned**: `{len(records)}` (from `{ref_root}`)",
        "",
    ]
    if raw_ctx:
        lines.extend(["## 0. Current Raw Video & Reference Style Context"])
        if raw_ctx.get("raw_opening_hook"):
            lines.append(f"- **Raw Opening Hook**: `{raw_ctx['raw_opening_hook']}`")
        if raw_ctx.get("style_targets"):
            st = raw_ctx["style_targets"]
            lines.append(
                f"- **IG Style Target**: `{st.get('source', 'unknown')}` | "
                f"Intent: `{st.get('primary_intent', 'general_creator')}` | "
                f"Shot: `{st.get('avg_shot_len_sec')}s` | Grade: `{st.get('recommended_grade')}`"
            )
        lines.append("")
    lines.extend([
        "## 1. Top-Performing Reference Reels (Ranked by Engagement)",
        "| Rank | Reel ID | Views | Likes | Comments | BPM | Audio | Hook Preview |",
        "|---:|---|---:|---:|---:|---:|---|---|",
    ])
    if records:
        for i, r in enumerate(records[:10], start=1):
            lines.append(
                f"| {i} | `{r['reel_id']}` | {r['views']} | {r['likes']} | {r['comments']} | "
                f"{r['bpm_est']:.1f} | {r['audio_attribution'][:36]} | {r['hook_preview'][:60]} |"
            )
    else:
        lines.append("| 1 | `NONE` | 0 | 0 | 0 | 0.0 | NOT AVAILABLE | Run `cli style-analyze --target <ig_url>` first |")

    if live_signals:
        lines.extend(["", "## 1b. Live Trend Signals"])
        for sig in live_signals[:8]:
            lines.append(f"- **[{sig['source']}]** {sig['title']} ({sig['url']})")

    lines.extend(["", "## 2. Viral Hook Bank (1s Collision, TTS & But/Therefore Arcs)"])
    for h in hooks:
        lines.append(f"- **{h['pattern']}**: \"{h['template']}\" _(Visual: {h['visual_cue']})_")
    lines.append("")
    lines.append("### 1-Second Collision Hooks")
    for h1 in structured["1s_hook"]:
        lines.append(f"- **{h1['label']}**: \"{h1['spoken_0_to_1s']}\" _(Visual: {h1['visual_0_to_1s']})_")
    lines.append("")
    lines.append("### Target-Transformation-Stakes (TTS) Hooks")
    for tts in structured["tts_hook"]:
        lines.append(f"- **Target**: {tts['target']} | **Transform**: {tts['transformation']} | **Stakes**: {tts['stakes']}")
    lines.append("")
    lines.append("### But / Therefore Narrative Arcs")
    for arc in structured["but_therefore_arcs"]:
        lines.append(f"- **{arc['arc_name']}**: {arc['setup']} -> {arc['but']} -> {arc['therefore']} -> {arc['payoff']}")

    lines.extend(["", "## 3. Audio, Music Dropouts & Format Guidance"])
    lines.extend(
        [
            f"- **Format Guidance**: `{fg['aspect_ratio']}`, visual hold `{fg['visual_hold_target_sec'][0]}–{fg['visual_hold_target_sec'][1]}s`, "
            f"caption mode `{fg['caption_mode']}`, loudness `{fg['target_lufs']} LUFS`, licensing `{fg['licensing_policy']}`.",
            f"- **Notes**: {fg['editing_notes']}",
        ]
    )
    for mdc in structured["music_dropout_cues"]:
        lines.append(
            f"- **Music Dropout (`{mdc['trigger_moment']}`)**: drop `{mdc['pre_offset_sec']}s` pre-beat for `{mdc['duration_sec']}s` at `{mdc['attenuation_db']} dB` ({mdc['sfx_accent']})."
        )

    lines.extend(["", "## 4. Ready-to-Shoot Viral Video Ideas"])
    if llm_ideas:
        lines.append(llm_ideas)
    else:
        lines.extend(
            [
                f"1. **3-Second Proof Teardown ({niche})**: Open with a bold `word_slam` + `split_top_graphic` breakdown, pace cuts cleanly, end with `dm_cta`.",
                f"2. **Mistake vs Fix Split**: Use `before_after_slider` + `golden_hour_slider` to contrast the amateur vs pro workflow in `{niche}`.",
                "3. **Tools & Stack Reveal**: Use `tools_card` + `editorial_lower_third` with a pre-verdict music dropout and `punch_zoom` on key verbs.",
            ]
        )

    atomic_write_text(report_path, "\n".join(lines) + "\n", encoding="utf-8")
    return {
        "report_md": str(report_path),
        "hook_bank_json": str(hook_bank_path),
        "corpus_count": len(records),
        "hooks_count": len(hooks),
        "target_format": eff_format,
        "live_research_status": live_status,
        "live_trends_count": len(live_signals),
    }
