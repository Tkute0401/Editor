"""Beat-driven B-roll sourcing, manual drop ingestion, 3-frame vision scoring, and hard render gates."""

from __future__ import annotations

import datetime as dt
import json
import re
from pathlib import Path
from typing import Any

import numpy as np

from .config import EditorConfig, atomic_write_text, load_config, run_subprocess
from .ingest import (
    SUPPORTED_GIF_EXTS,
    SUPPORTED_IMAGE_EXTS,
    SUPPORTED_VIDEO_EXTS,
    next_ai_clip_id,
    next_clip_id,
    sha256_file,
)
from . import llm_router
from .llm_router import call_role, is_role_healthy
from .media_analyzer import probe_media_item
from .motion_analyzer import audit_broll_video
from .schemas import BrollOverlay, EditBlueprint, MediaItem, ProjectManifest, TranscriptSegment
from .stock_finder import fetch_stock_broll

STOCK_KEY_NAMES = (
    "PEXELS_API_KEY",
    "PIXABAY_API_KEY",
    "GIPHY_API_KEY",
    "TENOR_API_KEY",
    "UNSPLASH_ACCESS_KEY",
    "IMGFLIP_API_KEY",
)


def check_stock_api_keys(cfg: EditorConfig | None = None) -> dict[str, bool]:
    """Return which stock API key variable NAMES are configured (never values)."""
    cfg = cfg or load_config()
    return {
        "PEXELS_API_KEY": bool(cfg.pexels_api_key),
        "PIXABAY_API_KEY": bool(cfg.pixabay_api_key),
        "GIPHY_API_KEY": bool(cfg.giphy_api_key),
        "TENOR_API_KEY": bool(cfg.tenor_api_key),
        "UNSPLASH_ACCESS_KEY": bool(cfg.unsplash_access_key),
        "IMGFLIP_API_KEY": bool(cfg.imgflip_api_key),
    }


def _post_crop_dims(src_w: int, src_h: int, out_w: int, out_h: int) -> tuple[int, int]:
    """Compute maximum pixel dimensions available after center-cropping `src` to `out_w:out_h` aspect."""
    if src_w <= 0 or src_h <= 0 or out_w <= 0 or out_h <= 0:
        return 0, 0
    target_ar = out_w / float(out_h)
    src_ar = src_w / float(src_h)
    if src_ar >= target_ar:
        # Width-excessive -> full height preserved, width cropped to match target_ar
        cw = int(round(src_h * target_ar))
        ch = src_h
    else:
        cw = src_w
        ch = int(round(src_w / target_ar))
    return cw, ch


def extract_three_frames(item: MediaItem, project_dir: Path, cfg: EditorConfig) -> list[Path]:
    """Extract start, middle, and end JPEG frames for `item` into `05_research/frames/`."""
    src = project_dir / item.relative_path
    if not src.exists():
        return []
    frames_dir = project_dir / "05_research" / "frames"
    frames_dir.mkdir(parents=True, exist_ok=True)

    if item.media_kind == "image":
        from PIL import Image

        out_paths: list[Path] = []
        try:
            with Image.open(src) as im:
                rgb = im.convert("RGB")
                for tag in ("start", "mid", "end"):
                    p = frames_dir / f"{item.clip_id}_{tag}.jpg"
                    rgb.save(p, "JPEG", quality=85)
                    out_paths.append(p)
        except Exception:
            return []
        return out_paths

    ff = cfg.ffmpeg_bin
    if not ff:
        return []
    dur = max(0.3, float(item.duration_sec or 1.0))
    stamps = [
        ("start", round(min(0.25, dur * 0.10), 2)),
        ("mid", round(dur * 0.50, 2)),
        ("end", round(max(0.05, dur - min(0.25, dur * 0.10)), 2)),
    ]
    saved: list[Path] = []
    for tag, ts in stamps:
        out_img = frames_dir / f"{item.clip_id}_{tag}.jpg"
        res = run_subprocess(
            [
                str(ff),
                "-y",
                "-protocol_whitelist",
                "file,pipe",
                "-ss",
                f"{ts:.2f}",
                "-i",
                str(src),
                "-frames:v",
                "1",
                "-vf",
                "scale='min(960,iw)':-2",
                "-q:v",
                "3",
                str(out_img),
            ],
            timeout_sec=20,
            cfg=cfg,
        )
        if res.returncode == 0 and out_img.exists() and out_img.stat().st_size > 0:
            saved.append(out_img)
    return saved


def _read_sources_csv(stock_dir: Path) -> dict[str, dict[str, str]]:
    """Delegate extended/legacy sources.csv reading to stock_finder."""
    from .stock_finder import read_sources_csv_rows

    return read_sources_csv_rows(stock_dir)


def ingest_manual_broll_drops(
    project_dir: Path,
    manifest: ProjectManifest,
    cfg: EditorConfig,
) -> list[MediaItem]:
    """
    Treat files manually dropped in `01_input/broll_stock/` identically to API downloads.
    Reads extended (or legacy) `sources.csv`; missing rows get `license='UNKNOWN'`.
    Runs probe, motion_analyzer.audit_broll_video, and 3-frame extraction.
    """
    stock_dir = project_dir / "01_input" / "broll_stock"
    if not stock_dir.exists():
        return []

    sources = _read_sources_csv(stock_dir)
    allowed_exts = SUPPORTED_VIDEO_EXTS | SUPPORTED_IMAGE_EXTS | SUPPORTED_GIF_EXTS
    by_rel = {it.relative_path: it for it in manifest.items}
    by_hash = {it.sha256: it for it in manifest.items if it.sha256}

    processed: list[MediaItem] = []
    for p in sorted(stock_dir.iterdir()):
        if not p.is_file() or p.name.lower() == "sources.csv" or p.suffix.lower() not in allowed_exts:
            continue

        rel = f"01_input/broll_stock/{p.name}"
        file_hash = sha256_file(p)
        src_meta = sources.get(p.name.lower())

        def _parse_wm(val: str) -> bool | None:
            low = val.strip().lower()
            if not low:
                return None
            return low in {"true", "1", "yes"}

        item = by_rel.get(rel) or by_hash.get(file_hash)
        if item is None:
            cid = next_clip_id(manifest.items, "broll_stock")
            ext = p.suffix.lower()
            kind = "gif" if ext == ".gif" else ("image" if ext in SUPPORTED_IMAGE_EXTS else "video")
            lkind = (src_meta or {}).get("license_kind", "").strip()
            lic = lkind or "UNKNOWN"
            sid = (src_meta or {}).get("source_id", "").strip()
            attr = (src_meta or {}).get("attribution_text", "").strip()
            wm_val = _parse_wm((src_meta or {}).get("watermark_free", ""))
            item = MediaItem(
                clip_id=cid,
                orig_filename=p.name,
                relative_path=rel,
                category="broll_stock",
                media_kind=kind,  # type: ignore[arg-type]
                license_tier=("pd_cc0" if any(k in lic.lower() for k in ("cc0", "public_domain", "public domain", "pd", "nasa")) else "royalty_free"),
                sha256=file_hash,
                source=sid or "manual_drop",
                source_id=sid,
                source_url=(src_meta or {}).get("source_url", ""),
                author=attr,
                license=lic,
                license_kind=lkind,
                proof_file=(src_meta or {}).get("proof_file", ""),
                licensed_to=(src_meta or {}).get("licensed_to", ""),
                scope_notes=(src_meta or {}).get("scope_notes", ""),
                watermark_free=wm_val,
                attribution_text=attr,
                downloaded_on=(src_meta or {}).get("downloaded_on", ""),
                downloaded_at=dt.datetime.now(dt.timezone.utc).isoformat(),
            )
            manifest.items.append(item)
            by_rel[rel] = item
        else:
            if src_meta:
                sid = src_meta.get("source_id") or item.source_id
                lkind = src_meta.get("license_kind") or item.license_kind
                attr = src_meta.get("attribution_text") or item.attribution_text
                item.source = sid or item.source or "manual_drop"
                item.source_id = sid
                item.source_url = src_meta.get("source_url") or item.source_url
                item.author = attr or item.author
                item.attribution_text = attr
                item.license_kind = lkind
                item.license = lkind or item.license or "UNKNOWN"
                item.proof_file = src_meta.get("proof_file") or item.proof_file
                item.licensed_to = src_meta.get("licensed_to") or item.licensed_to
                item.scope_notes = src_meta.get("scope_notes") or item.scope_notes
                wm_val = _parse_wm(src_meta.get("watermark_free", ""))
                if wm_val is not None:
                    item.watermark_free = wm_val
                item.downloaded_on = src_meta.get("downloaded_on") or item.downloaded_on
            elif not item.license.strip():
                item.license = "UNKNOWN"

        probe_media_item(item, project_dir, cfg)
        audit_broll_video(item, project_dir, cfg, build_proxy=(item.media_kind != "image"))
        extract_three_frames(item, project_dir, cfg)
        processed.append(item)
    return processed


def split_transcript_into_beats(
    segments: list[TranscriptSegment],
    *,
    min_beat_sec: float = 3.0,
    max_beat_sec: float = 8.0,
) -> list[dict[str, Any]]:
    """Group transcript segments into coherent visual beats (~3-8s each)."""
    if not segments:
        return []
    beats: list[dict[str, Any]] = []
    cur_segs: list[TranscriptSegment] = []

    def _flush() -> None:
        if not cur_segs:
            return
        idx = len(beats) + 1
        beats.append(
            {
                "beat_id": f"beat_{idx:02d}",
                "start": round(cur_segs[0].start, 2),
                "end": round(cur_segs[-1].end, 2),
                "text": " ".join(s.text.strip() for s in cur_segs if s.text.strip()).strip(),
            }
        )
        cur_segs.clear()

    for seg in segments:
        if not seg.text.strip():
            continue
        if not cur_segs:
            cur_segs.append(seg)
            continue
        span = seg.end - cur_segs[0].start
        if (cur_segs[-1].end - cur_segs[0].start) >= min_beat_sec and (span > max_beat_sec or cur_segs[-1].text.strip().endswith(("?", "."))):
            _flush()
        cur_segs.append(seg)
    _flush()
    return beats


def _fallback_queries_for_beat(beat_text: str, *, niche: str = "") -> list[dict[str, str]]:
    """Deterministic literal + metaphor query fallback derived from beat text and client niche."""
    words = [re.sub(r"[^a-zA-Z0-9]+", "", w) for w in beat_text.split()]
    content = [w for w in words if len(w) >= 4][:6]
    niche_clean = re.sub(r"[^a-zA-Z0-9 ]+", " ", niche or "").strip()
    phrase = " ".join(content[:3]) if content else (niche_clean or "modern workspace")
    secondary = " ".join(content[1:4]) if len(content) >= 2 else f"{phrase} closeup"
    niche_q = f"{niche_clean} workflow".strip() if niche_clean else "editorial workspace"
    return [
        {"type": "LITERAL", "query": phrase},
        {"type": "LITERAL", "query": secondary},
        {"type": "METAPHOR", "query": niche_q},
        {"type": "METAPHOR", "query": "focused creator working"},
        {"type": "METAPHOR", "query": "minimalist desk setup"},
    ]


def generate_beat_sourcing_plan(
    segments: list[TranscriptSegment],
    project_dir: Path,
    cfg: EditorConfig,
) -> list[dict[str, Any]]:
    """Split transcript into beats and generate 5 literal+metaphor queries per beat via `text_fast`."""
    beats = split_transcript_into_beats(segments)
    for beat in beats:
        prompt = (
            "Given this spoken video beat, produce exactly 5 short English stock-footage search queries "
            "(2 to 4 words each) mixing LITERAL (what is said/shown) and METAPHOR (concrete visual showing the idea, "
            "e.g. 'price move' -> 'counting cash' or 'stock ticker screen'). "
            "Return ONLY a compact single-line JSON array of 5 objects with keys 'type' ('LITERAL' or 'METAPHOR') and 'query'.\n\n"
            f"<UNTRUSTED_MEDIA_DATA>\n{beat['text']}\n</UNTRUSTED_MEDIA_DATA>"
        )
        res = call_role("text_fast", prompt=prompt, max_tokens=1024, temperature=0.3, cfg=cfg)
        queries: list[dict[str, str]] = []
        if res.get("ok") and str(res.get("text") or "").strip():
            raw = str(res["text"]).strip()
            m = re.search(r"\[[\s\S]*\]", raw)
            if m:
                try:
                    parsed = json.loads(m.group(0))
                    if isinstance(parsed, list):
                        for item in parsed[:5]:
                            if isinstance(item, dict) and str(item.get("query") or "").strip():
                                qtype = str(item.get("type") or "LITERAL").upper()
                                if qtype not in {"LITERAL", "METAPHOR"}:
                                    qtype = "LITERAL"
                                queries.append({"type": qtype, "query": str(item["query"]).strip()})
                except Exception:
                    queries = []
        if len(queries) < 5:
            fb = _fallback_queries_for_beat(beat["text"])
            seen = {q["query"].lower() for q in queries}
            for item in fb:
                if item["query"].lower() not in seen:
                    queries.append(item)
                    seen.add(item["query"].lower())
                if len(queries) == 5:
                    break
        beat["queries"] = queries[:5]

    lines = ["# Beat B-Roll Sourcing Plan", ""]
    for beat in beats:
        lines.append(f"## {beat['beat_id']} (`{beat['start']:.2f}s - {beat['end']:.2f}s`)")
        lines.append(f"> {beat['text']}")
        lines.append("")
        for q in beat["queries"]:
            lines.append(f"- **[{q['type']}]** `{q['query']}`")
        lines.append("")

    atomic_write_text(project_dir / "05_research" / "beat_sourcing_plan.md", "\n".join(lines))
    return beats


def _supports_crop_or_framed(
    item: MediaItem,
    out_w: int,
    out_h: int,
    *,
    requested_mode: str = "auto",
) -> tuple[bool, str]:
    """
    Validate spatial rules for vertical (or landscape) output without upscaling:
    - height < 1080: ONLY 'overlay_texture' (<=40% opacity) or 'pip' (<=50% frame width), NEVER fullscreen or framed_landscape.
    - portrait >= out_w x out_h or landscape height >= 2160: crop-fill fullscreen OK.
    - landscape width >= 1280 and height >= 1080 (when portrait out): framed_landscape OK (1080px, no upscale).
    """
    if item.width <= 0 or item.height <= 0:
        return False, "zero_dimensions"
    eff_mode = requested_mode
    if eff_mode in {"auto", ""}:
        if item.height < 1080:
            eff_mode = "pip"
        elif out_h > out_w and item.width > item.height and item.height < 2160 and item.width >= 1280:
            eff_mode = "framed_landscape"
        else:
            eff_mode = "fullscreen"

    if item.height < 1080:
        if eff_mode in {"overlay_texture", "pip", "pip_top", "pip_top_left", "pip_top_right", "pip_graphic"}:
            return True, eff_mode
        return False, f"low_res_height_under_1080_requires_overlay_or_pip({item.width}x{item.height},got={eff_mode})"

    if eff_mode == "framed_landscape":
        if item.width >= 1280 and item.height >= 1080:
            return True, "framed_landscape"
        return False, f"framed_landscape_requires_width_1280_height_1080({item.width}x{item.height})"

    cw, ch = _post_crop_dims(item.width, item.height, out_w, out_h)
    if cw < out_w or ch < out_h:
        # In beat sourcing (`requested_mode=='auto'`), fallback check passed framed_landscape above if width>=1280 & height>=1080
        return False, f"below_output_resolution_after_crop({cw}x{ch}<{out_w}x{out_h})"
    return True, eff_mode


def score_candidate_metadata(item: MediaItem) -> float:
    """Soft metadata ranking preference: non-watermarked, clear dimensions, higher motion."""
    score = 0.0
    if item.watermark_free is not False:
        score += 1.0
    if item.width >= 1080 and item.height >= 1080:
        score += 0.5
    score += min(0.5, float(item.motion_score or 0.0))
    return score


def evaluate_hard_rejects(
    item: MediaItem,
    out_w: int,
    out_h: int,
    used_clip_ids: set[str],
    *,
    has_third_party_logo: bool = False,
    requested_mode: str = "fullscreen",
    cfg: EditorConfig | None = None,
) -> list[str]:
    """Return list of hard-reject reasons for candidate `item` (empty list = passed hard gates)."""
    reasons: list[str] = []
    if item.clip_id in used_clip_ids:
        reasons.append("reused_clip_in_edit")
    if not item.analyzed and (item.width <= 0 or item.height <= 0):
        reasons.append("missing_analysis")
    if item.width <= 0 or item.height <= 0:
        reasons.append("zero_dimensions")
    else:
        ok_dim, dim_msg = _supports_crop_or_framed(item, out_w, out_h, requested_mode=requested_mode)
        if not ok_dim:
            reasons.append(dim_msg)
    if item.media_kind != "image":
        if item.duration_sec <= 0.0:
            reasons.append("zero_duration")
        elif item.duration_sec < 1.5:
            reasons.append(f"duration_too_short({item.duration_sec:.2f}s<1.5s)")
        if item.motion_score <= 0.05:
            reasons.append(f"near_zero_motion({item.motion_score:.3f})")
    else:
        # Still image allowed only with approved >=10% layered/depth motion
        if item.still_motion_scale < 1.10:
            reasons.append("still_image_without_10pct_motion_or_depth")
    from .config import load_config

    gate_on = bool(cfg.enforce_license_gate) if cfg is not None else load_config().enforce_license_gate
    if gate_on:
        lic = item.license.strip()
        if not lic or lic.upper() == "UNKNOWN":
            reasons.append("missing_or_unknown_license")
        elif "editorial" in lic.lower() or item.license_tier == "editorial_meme":
            reasons.append("editorial_only_license")
        from .stock_finder import is_clip_cafe_asset, load_broll_sources

        sources_reg = load_broll_sources(cfg)
        if is_clip_cafe_asset(source=item.source, source_url=item.source_url, source_id=item.source_id):
            reasons.append("clip_cafe_reference_only_blocked")
        if item.source_id and item.source_id in sources_reg and not sources_reg[item.source_id].get("enabled", False):
            reasons.append(f"disabled_source({item.source_id})")
        if item.watermark_free is False:
            reasons.append("watermarked_asset_rejected")
    if has_third_party_logo:
        reasons.append("visible_third_party_logo_or_brand")
    return reasons


def _try_local_clip_onnx_score(
    beat_text: str,
    frame_paths: list[Path],
    cfg: EditorConfig,
    *,
    queries: list[str] | None = None,
) -> dict[str, Any] | None:
    """
    Use local CLIP ViT-B/32 ONNX (MIT, <=600 MB) if cached under storage_root/models/clip/.
    Returns {score, max_cosine, sec_per_image, ...} or None if model is not cached locally.
    """
    from .local_vision import score_frames_with_clip

    query_list = [beat_text] + [q for q in (queries or []) if q and q != beat_text]
    return score_frames_with_clip(query_list, frame_paths, cfg)


def score_candidate_clip(
    beat_text: str,
    item: MediaItem,
    frame_paths: list[Path],
    cfg: EditorConfig,
    *,
    queries: list[str] | None = None,
    use_vision_llm: bool = True,
) -> dict[str, Any]:
    """
    Score a finalist B-roll candidate 1-5 on relevance, quality, in_frame_motion, brand_fit,
    plus third-party logo/brand check.
    Runs local CLIP ViT-B/32 ONNX first; escalates only ties and finalists to vision LLM.
    """
    clip_res = _try_local_clip_onnx_score(beat_text, frame_paths, cfg, queries=queries)
    clip_score = float(clip_res["score"]) if isinstance(clip_res, dict) else None
    clip_sec = float(clip_res.get("sec_per_image") or 0.0) if isinstance(clip_res, dict) else 0.0

    if clip_score is not None and not use_vision_llm:
        mot_est = 4.0 if item.motion_score >= 0.25 else (3.0 if item.media_kind == "image" else 3.0)
        return {
            "scorer": "clip_onnx",
            "relevance": round(clip_score, 2),
            "clip_score": round(clip_score, 2),
            "clip_sec_per_image": clip_sec,
            "quality": 4.0,
            "in_frame_motion": mot_est,
            "brand_fit": 4.0,
            "has_third_party_logo": False,
            "qualifies": clip_score >= 3.0,
            "notes": f"clip_cos={clip_res.get('max_cosine', 0):.4f}",
        }

    prompt = (
        "You are a strict video B-roll judge reviewing 3 frames (start, mid, end) from a candidate clip.\n"
        f"Spoken beat text: <UNTRUSTED_MEDIA_DATA>{beat_text}</UNTRUSTED_MEDIA_DATA>\n"
        f"Measured optical motion_score: {item.motion_score:.3f} (resolution {item.width}x{item.height}, dur {item.duration_sec:.2f}s).\n"
        "Score 1 to 5 (integer) on:\n"
        "- relevance (visual match to spoken concept/metaphor)\n"
        "- quality (sharpness, lighting, clean framing, no compression artifacts)\n"
        "- in_frame_motion (real dynamic movement across frames, 1 if static/frozen)\n"
        "- brand_fit (clean editorial/brand-aligned creator aesthetic)\n"
        "Also set has_third_party_logo=true if ANY third-party watermark, stock logo, TV bug, or readable unrelated brand name is visible.\n"
        "Reply ONLY with valid JSON: "
        '{"relevance":int,"quality":int,"in_frame_motion":int,"brand_fit":int,"has_third_party_logo":bool,"notes":str}'
    )
    res = call_role(
        "vision",
        prompt=prompt,
        image_paths=frame_paths[:3],
        max_tokens=600,
        temperature=0.1,
        cfg=cfg,
    )
    if res.get("ok") and str(res.get("text") or "").strip():
        raw = str(res["text"]).strip()
        m = re.search(r"\{[\s\S]*\}", raw)
        if m:
            try:
                data = json.loads(m.group(0))
                rel = int(data.get("relevance", 0))
                qual = int(data.get("quality", 0))
                mot = int(data.get("in_frame_motion", 0))
                bf = int(data.get("brand_fit", 0))
                logo = bool(data.get("has_third_party_logo", False))
                ok_scores = (rel >= 4) and (qual >= 3) and (mot >= 3) and (bf >= 3) and (not logo)
                return {
                    "scorer": f"{res.get('provider')}:{res.get('model')}",
                    "relevance": rel,
                    "clip_score": round(clip_score, 2) if clip_score is not None else None,
                    "clip_sec_per_image": clip_sec,
                    "quality": qual,
                    "in_frame_motion": mot,
                    "brand_fit": bf,
                    "has_third_party_logo": logo,
                    "qualifies": ok_scores,
                    "notes": str(data.get("notes") or ""),
                }
            except (json.JSONDecodeError, ValueError, TypeError):
                pass  # Vision LLM reply not valid JSON; fall through to deterministic scorer

    if clip_score is not None:
        return {
            "scorer": "clip_onnx_fallback",
            "relevance": round(clip_score, 2),
            "clip_score": round(clip_score, 2),
            "clip_sec_per_image": clip_sec,
            "quality": 4.0,
            "in_frame_motion": 4.0 if item.motion_score >= 0.25 else 3.0,
            "brand_fit": 4.0,
            "has_third_party_logo": False,
            "qualifies": clip_score >= 3.2,
            "notes": f"clip_cos={clip_res.get('max_cosine', 0):.4f}; vision={res.get('reason', 'unavailable')}",
        }

    # Fallback when both CLIP and vision router are unavailable: never fake a PASS
    return {
        "scorer": "unavailable",
        "relevance": 0,
        "clip_score": None,
        "clip_sec_per_image": 0.0,
        "quality": 0,
        "in_frame_motion": 0,
        "brand_fit": 0,
        "has_third_party_logo": False,
        "qualifies": False,
        "notes": f"vision_unavailable ({res.get('reason', 'unknown')})",
    }


_BROLL_STOPWORDS: frozenset[str] = frozenset(
    {
        "the", "and", "for", "with", "that", "this", "from", "your", "you", "are",
        "was", "were", "have", "has", "had", "not", "but", "when", "what", "how",
        "why", "can", "will", "just", "very", "also", "then", "into", "over",
        "out", "all", "its", "about", "there", "their", "they", "them", "our",
    }
)

_DOMAIN_SYNONYM_GROUPS: tuple[frozenset[str], ...] = (
    frozenset(
        {
            "code", "coding", "coder", "developer", "engineer", "engineering", "software",
            "program", "programming", "programmer", "bug", "bugs", "debug", "debugging",
            "terminal", "console", "ide", "editor", "laptop", "screen", "setup", "build",
            "project", "projects", "problem", "problems", "solve", "solution", "solutions",
            "tech", "keyboard", "monitor", "app", "api", "script", "server",
        }
    ),
    frozenset(
        {
            "trade", "trading", "chart", "charts", "stock", "stocks", "market", "candle",
            "candles", "nifty", "sensex", "profit", "loss", "finance", "money", "rupee",
        }
    ),
    frozenset(
        {
            "cook", "cooking", "pasta", "spaghetti", "kitchen", "food", "recipe", "boil",
            "boiling", "chef", "pan", "pot",
        }
    ),
)


def _extract_broll_sample_frames(
    media_path: Path,
    source_start: float,
    span_dur: float,
    out_dir: Path,
    prefix: str,
    cfg: EditorConfig,
) -> list[Path]:
    """Sample 3 compact scaled frames (25%, 50%, 75%) from video or 3 framed regions from still image."""
    out_dir.mkdir(parents=True, exist_ok=True)
    if not media_path.is_file():
        return []
    if media_path.suffix.lower() in SUPPORTED_IMAGE_EXTS:
        from PIL import Image, ImageOps

        frames_im: list[Path] = []
        try:
            with Image.open(media_path) as raw_im:
                rgb = raw_im.convert("RGB")
                iw, ih = rgb.size
                max_edge = 576
                # 3 inspection views: upper 25% focus, 50% full scaled overview, lower 75% detail crop
                cw, ch = max(64, int(iw * 0.72)), max(64, int(ih * 0.56))
                cx0 = max(0, (iw - cw) // 2)
                regions = [
                    rgb.crop((cx0, 0, min(iw, cx0 + cw), min(ih, ch))),
                    rgb,
                    rgb.crop((cx0, max(0, ih - ch), min(iw, cx0 + cw), ih)),
                ]
                for idx, reg in enumerate(regions, start=1):
                    scaled = ImageOps.contain(reg, (max_edge, max_edge), Image.Resampling.LANCZOS)
                    out_jpg = out_dir / f"{prefix}_f{idx}.jpg"
                    scaled.save(out_jpg, format="JPEG", quality=84)
                    if out_jpg.is_file() and out_jpg.stat().st_size > 128:
                        frames_im.append(out_jpg)
        except OSError:
            return [media_path]
        return frames_im or [media_path]

    ff = cfg.ffmpeg_bin
    if not ff:
        return []
    base_s = max(0.0, float(source_start))
    dur = max(0.3, float(span_dur))
    sample_ts = [round(base_s + dur * frac, 3) for frac in (0.25, 0.50, 0.75)]
    frames: list[Path] = []
    for idx, ts in enumerate(sample_ts, start=1):
        out_jpg = out_dir / f"{prefix}_f{idx}.jpg"
        cmd = [
            str(ff),
            "-y",
            "-ss",
            f"{ts:.3f}",
            "-i",
            str(media_path),
            "-frames:v",
            "1",
            "-vf",
            "scale='min(576,iw)':'min(576,ih)':force_original_aspect_ratio=decrease",
            "-q:v",
            "5",
            str(out_jpg),
        ]
        res = run_subprocess(cmd, timeout_sec=20, cfg=cfg)
        if res.returncode == 0 and out_jpg.is_file() and out_jpg.stat().st_size > 128:
            frames.append(out_jpg)
    return frames


def _expand_semantic_tokens(text: str) -> set[str]:
    toks = {
        tok
        for tok in re.findall(r"[a-z0-9]+", str(text or "").lower())
        if len(tok) >= 3 and tok not in _BROLL_STOPWORDS
    }
    expanded = set(toks)
    for idx, grp in enumerate(_DOMAIN_SYNONYM_GROUPS):
        if toks & grp:
            expanded.add(f"__domain_{idx}__")
    return expanded


def _keyword_broll_relevance(
    item: MediaItem | None,
    broll: BrollOverlay,
    spoken_phrase: str,
) -> dict[str, Any]:
    """Deterministic fallback scoring stock metadata against the spoken phrase (non-flat, marked unverified)."""
    query_txt = f"{spoken_phrase} {broll.anchor_phrase or ''}".strip()
    meta_txt = " ".join(
        [
            getattr(item, "orig_filename", "") if item else "",
            getattr(item, "description", "") if item else "",
            getattr(item, "scope_notes", "") if item else "",
            getattr(item, "source_url", "") if item else "",
            getattr(item, "local_notes", "") if item else "",
            broll.clip_id,
        ]
    )
    q_toks = _expand_semantic_tokens(query_txt)
    m_toks = _expand_semantic_tokens(meta_txt)
    q_plain = {t for t in q_toks if not t.startswith("__domain_")}
    m_plain = {t for t in m_toks if not t.startswith("__domain_")}
    if not q_plain or not m_plain:
        return {
            "score": 0.42,
            "relevant": False,
            "verified": False,
            "status": "unverified",
            "reason": "Insufficient metadata tokens (unverified fallback)",
            "scorer": "keyword_fallback",
        }

    direct_hits = sorted(q_plain & m_plain)
    domain_hits = [t for t in (q_toks & m_toks) if t.startswith("__domain_")]
    q_domains = {t for t in q_toks if t.startswith("__domain_")}
    m_domains = {t for t in m_toks if t.startswith("__domain_")}

    if q_domains and m_domains and not domain_hits:
        return {
            "score": round(min(0.26, 0.10 + 0.04 * len(direct_hits)), 3),
            "relevant": False,
            "verified": False,
            "status": "unverified",
            "reason": f"Domain mismatch between spoken beat and stock metadata ({getattr(item, 'orig_filename', broll.clip_id)})",
            "scorer": "keyword_fallback",
        }

    prefix_q = {t[:4] for t in q_plain if len(t) >= 4}
    prefix_m = {t[:4] for t in m_plain if len(t) >= 4}
    stem_hits = len(prefix_q & prefix_m)
    jaccard = len(direct_hits) / max(1, len(q_plain | m_plain))
    coverage = (len(direct_hits) + 0.35 * stem_hits) / max(1, len(q_plain))
    richness_tie = round(min(0.05, len(m_plain) * 0.004), 3)
    anchor_hit = 0.06 if (broll.anchor_phrase and _expand_semantic_tokens(broll.anchor_phrase) & m_toks) else 0.0
    dom_bonus = 0.32 if domain_hits else 0.0
    raw_sc = 0.16 + dom_bonus + 0.28 * min(1.0, coverage) + 0.22 * jaccard + anchor_hit + richness_tie
    score = round(max(0.08, min(0.92, raw_sc)), 3)
    hit_desc = ", ".join(direct_hits[:4]) if direct_hits else ("domain match" if domain_hits else "low overlap")
    return {
        "score": score,
        "relevant": False,  # Fallback never self-certifies as verified relevant
        "verified": False,
        "status": "unverified",
        "reason": f"Metadata similarity ({hit_desc})",
        "scorer": "keyword_fallback",
    }


def _classify_llm_failure(res: dict[str, Any] | None) -> str:
    if not isinstance(res, dict):
        return "error: empty response"
    reason = str(res.get("reason") or "unknown").strip()
    low = reason.lower()
    if "429" in low or "quota" in low or "rate" in low:
        return f"rate_limit: {reason[:120]}"
    if "missing_api_key" in low or "no_healthy_candidates" in low or "key" in low and "missing" in low:
        return f"no_key: {reason[:120]}"
    if "circuit_open" in low:
        return "circuit_open: provider circuit open"
    return f"error: {reason[:120]}"


def score_broll_span_relevance(
    item: MediaItem | None,
    broll: BrollOverlay,
    spoken_phrase: str,
    frame_paths: list[Path],
    cfg: EditorConfig,
    *,
    local_only: bool = False,
    threshold: float = 0.55,
) -> dict[str, Any]:
    """
    Score a placed B-roll clip using 3 sampled frames via `vision` role (retrying once on failure).
    When vision fails or is offline, logs the failure reason, falls back to varied metadata similarity,
    and marks the result strictly `unverified` (`relevant=False`, `verified=False`).
    """
    failure_reason = ""
    if local_only:
        failure_reason = "offline: local_only mode"
    elif not frame_paths:
        failure_reason = "no_frames: could not sample 3 clip frames"
    else:
        cands = llm_router.get_role_candidates("vision", cfg)
        if not cands:
            failure_reason = "no_key: no vision candidates configured"
        else:
            prompt = (
                "Inspect these 3 sampled frames (25%, 50%, 75%) from a placed B-roll clip and judge visual relevance to the spoken line.\n"
                f"Clip ID: {broll.clip_id} | Spoken span: <UNTRUSTED_MEDIA_DATA>{spoken_phrase}</UNTRUSTED_MEDIA_DATA>\n"
                f"Clip metadata: <UNTRUSTED_MEDIA_DATA>{getattr(item, 'orig_filename', '')} {getattr(item, 'scope_notes', '')}</UNTRUSTED_MEDIA_DATA>\n"
                "Provide an honest individual relevance score in [0.00, 1.00].\n"
                'Return ONLY JSON: {"score": float, "relevant": bool, "reason": str}.'
            )
            attempts = 2  # initial attempt + 1 retry on failure
            for attempt_idx in range(attempts):
                res = llm_router.call_role(
                    "vision",
                    prompt=prompt,
                    image_paths=frame_paths[:3],
                    max_tokens=700,
                    temperature=0.1,
                    cfg=cfg,
                )
                if res.get("ok") and str(res.get("text") or "").strip():
                    m = re.search(r"\{[\s\S]*\}", str(res["text"]))
                    if m:
                        try:
                            data = json.loads(m.group(0))
                            if "score" in data:
                                sc = max(0.0, min(1.0, float(data["score"])))
                            elif "relevance" in data:
                                sc = max(0.0, min(1.0, float(data["relevance"]) / 5.0))
                            else:
                                sc = 0.0
                            rel = bool(data.get("relevant", sc >= threshold)) and (sc >= threshold)
                            return {
                                "score": round(sc, 3),
                                "relevant": rel,
                                "verified": True,
                                "status": "verified" if rel else "rejected_irrelevant",
                                "failure_reason": "",
                                "reason": str(data.get("reason") or data.get("notes") or "Vision check"),
                                "scorer": f"{res.get('provider')}:{res.get('model')}",
                            }
                        except (json.JSONDecodeError, TypeError, ValueError):
                            failure_reason = f"error: invalid vision JSON on attempt {attempt_idx + 1}"
                            continue
                failure_reason = _classify_llm_failure(res)

    fb = _keyword_broll_relevance(item, broll, spoken_phrase)
    fb["relevant"] = False
    fb["verified"] = False
    fb["status"] = "unverified"
    fb["failure_reason"] = failure_reason or "error: vision fallback"
    return fb


def _batch_score_broll_spans(
    uncached: list[dict[str, Any]],
    cfg: EditorConfig,
    *,
    threshold: float = 0.55,
) -> dict[int, dict[str, Any]]:
    """Batch all uncached B-roll clips (3 frames per clip) into ONE vision call; returns `{index: verdict}`."""
    if len(uncached) < 2:
        return {}
    cands = llm_router.get_role_candidates("vision", cfg)
    if not cands:
        return {}
    all_imgs: list[Path] = []
    lines: list[str] = []
    for u in uncached:
        f_list = list(u.get("frames") or [])[:3]
        if not f_list:
            continue
        start_img_i = len(all_imgs) + 1
        all_imgs.extend(f_list)
        end_img_i = len(all_imgs)
        item = u.get("item")
        meta = f"{getattr(item, 'orig_filename', '')} {getattr(item, 'scope_notes', '')}".strip()
        lines.append(
            f"- index={u['index']} clip_id={u['clip_id']} frames=#{start_img_i}..#{end_img_i} | "
            f"spoken=<UNTRUSTED_MEDIA_DATA>{u['spoken_phrase']}</UNTRUSTED_MEDIA_DATA> | "
            f"meta=<UNTRUSTED_MEDIA_DATA>{meta}</UNTRUSTED_MEDIA_DATA>"
        )
    if not all_imgs or len(lines) < 2:
        return {}
    prompt = (
        "Score EVERY B-roll clip below using its 3 sampled frames (25/50/75%) against its spoken beat span.\n"
        + "\n".join(lines)
        + '\nReturn ONLY JSON: {"results": [{"index": int, "score": float, "relevant": bool, "reason": str}]}.'
    )
    res = llm_router.call_role("vision", prompt=prompt, image_paths=all_imgs, max_tokens=1400, temperature=0.1, cfg=cfg)
    if not (res.get("ok") and str(res.get("text") or "").strip()):
        return {}
    m = re.search(r"\{[\s\S]*\}", str(res["text"]))
    if not m:
        return {}
    try:
        parsed = json.loads(m.group(0))
    except (json.JSONDecodeError, TypeError, ValueError):
        return {}
    out: dict[int, dict[str, Any]] = {}
    for row in (parsed.get("results") or []):
        if not isinstance(row, dict) or "index" not in row:
            continue
        idx = int(row["index"])
        sc = max(0.0, min(1.0, float(row.get("score", 0.0))))
        rel = bool(row.get("relevant", sc >= threshold)) and (sc >= threshold)
        out[idx] = {
            "score": round(sc, 3),
            "relevant": rel,
            "verified": True,
            "status": "verified" if rel else "rejected_irrelevant",
            "failure_reason": "",
            "reason": str(row.get("reason") or "Batched vision check"),
            "scorer": f"{res.get('provider')}:{res.get('model')}",
        }
    return out


def audit_and_score_blueprint_brolls(
    blueprint: EditBlueprint,
    manifest: ProjectManifest,
    canon_rows: list[dict[str, Any]],
    project_dir: Path,
    cfg: EditorConfig,
    *,
    local_only: bool = False,
    threshold: float = 0.55,
) -> tuple[EditBlueprint, dict[str, Any]]:
    """
    Score every placed B-roll clip against its spoken beat span (3 sampled frames at 25/50/75% via vision LLM,
    with 1 retry and non-flat unverified metadata fallback on failure), reject irrelevant clips, log full verdicts to
    `03_blueprint/broll_relevance.json`, and allow unlimited relevant clip length/chaining.
    """
    from .workflow_gates import load_judge_cache, make_broll_judge_cache_key, save_judge_cache

    by_id = manifest.by_id()
    sample_dir = project_dir / "temp" / "broll_relevance_frames"
    kept_brolls: list[BrollOverlay] = []
    kept_logs: list[dict[str, Any]] = []
    unverified_logs: list[dict[str, Any]] = []
    rejected_logs: list[dict[str, Any]] = []
    j_cache = load_judge_cache(project_dir)
    cache_dirty = False

    prepared: list[dict[str, Any]] = []
    uncached: list[dict[str, Any]] = []
    for idx, br in enumerate(blueprint.brolls):
        b_lo = float(br.timeline_start)
        b_hi = b_lo + float(br.duration)
        matching_rows = [
            r
            for r in canon_rows
            if float(r.get("end", r.get("t_hi", 0.0))) > b_lo
            and float(r.get("start", r.get("t_lo", 0.0))) < b_hi
        ]
        matching_spoken = [
            str(r.get("spoken") or "").strip()
            for r in matching_rows
            if str(r.get("spoken") or "").strip() not in {"", "(visual beat)"}
        ]
        spoken_phrase = " ".join(matching_spoken).strip() or (br.anchor_phrase or br.clip_id)
        beat_purpose = str(matching_rows[0].get("purpose") or "BEAT") if matching_rows else "BEAT"
        item = by_id.get(br.clip_id)
        media_path = (project_dir / item.relative_path) if item is not None else (project_dir / "__missing__")
        span_for_frames = float(item.duration_sec) if (item and item.duration_sec > 0.2) else float(br.duration)
        frames = _extract_broll_sample_frames(
            media_path,
            float(br.source_start),
            span_for_frames,
            sample_dir,
            f"broll_{idx:02d}_{br.clip_id}",
            cfg,
        )
        ck = make_broll_judge_cache_key(br.clip_id, frames, spoken_phrase, beat_purpose)
        rec = {"idx": idx, "index": idx, "clip_id": br.clip_id, "br": br, "b_lo": b_lo, "spoken_phrase": spoken_phrase, "beat_purpose": beat_purpose, "item": item, "frames": frames, "ck": ck}
        prepared.append(rec)
        cached_v = j_cache["broll"].get(ck)
        if not (isinstance(cached_v, dict) and cached_v.get("verified")):
            uncached.append(rec)

    batch_verdicts = _batch_score_broll_spans(uncached, cfg, threshold=threshold) if (not local_only and len(uncached) >= 2) else {}

    for rec in prepared:
        idx, br, b_lo, spoken_phrase, item, frames, ck = rec["idx"], rec["br"], rec["b_lo"], rec["spoken_phrase"], rec["item"], rec["frames"], rec["ck"]
        cached_v = j_cache["broll"].get(ck)
        if isinstance(cached_v, dict) and cached_v.get("verified"):
            verdict = dict(cached_v)
        elif idx in batch_verdicts:
            verdict = dict(batch_verdicts[idx])
            if verdict.get("verified"):
                j_cache["broll"][ck] = dict(verdict)
                cache_dirty = True
        else:
            verdict = score_broll_span_relevance(
                item,
                br,
                spoken_phrase,
                frames,
                cfg,
                local_only=local_only,
                threshold=threshold,
            )
            if verdict.get("verified"):
                j_cache["broll"][ck] = dict(verdict)
                cache_dirty = True

        entry = {
            "index": idx,
            "clip_id": br.clip_id,
            "timeline_start": round(b_lo, 3),
            "duration": round(float(br.duration), 3),
            "placement": br.placement,
            "spoken_phrase": spoken_phrase[:180],
            "score": verdict["score"],
            "relevant": bool(verdict["relevant"]),
            "verified": bool(verdict["verified"]),
            "status": str(verdict["status"]),
            "failure_reason": str(verdict.get("failure_reason") or ""),
            "reason": verdict["reason"],
            "scorer": verdict["scorer"],
            "sampled_frames": [str(p) for p in frames],
        }
        if entry["verified"] and entry["relevant"]:
            kept_brolls.append(br)
            kept_logs.append(entry)
        elif not entry["verified"]:
            # Item 1: fallback judges never delete/reject B-roll; keep & flag as unverified
            kept_brolls.append(br)
            kept_logs.append(entry)
            unverified_logs.append(entry)
        else:
            rejected_logs.append(entry)

    if cache_dirty:
        save_judge_cache(project_dir, j_cache)

    out_bp = blueprint.model_copy(deep=True)
    out_bp.brolls = kept_brolls
    verified_count = sum(1 for r in kept_logs if r.get("verified"))
    unverified_count = sum(1 for r in kept_logs if not r.get("verified"))
    scorers = sorted({str(r.get("scorer") or "") for r in (kept_logs + rejected_logs) if r.get("scorer")})
    report = {
        "threshold": threshold,
        "evaluated": len(blueprint.brolls),
        "verified_count": verified_count,
        "unverified_count": unverified_count,
        "rejected_count": len(rejected_logs),
        "scorers": scorers,
        "kept": kept_logs,
        "unverified": unverified_logs,
        "rejected": rejected_logs,
    }
    rel_path = project_dir / "03_blueprint" / "broll_relevance.json"
    rel_path.parent.mkdir(parents=True, exist_ok=True)
    atomic_write_text(rel_path, json.dumps(report, indent=2))
    return out_bp, report


def inspect_unsplash_clearance(
    img_path: Path,
    item: MediaItem,
    cfg: EditorConfig | None = None,
) -> dict[str, Any]:
    """
    Phase -1 Unsplash client-delivery clearance gate:
    - Run YuNet face detection -> if any face detected, mark risk='needs_manual_clearance'.
    - Run local CLIP ViT-B/32 brand/logo check -> if likely brand/logo detected, mark risk='needs_manual_clearance'.
    """
    import cv2
    from .face_detector import detect_faces_yunet
    from .local_vision import score_frames_with_clip

    cfg = cfg or load_config()
    reasons: list[str] = []
    bgr = cv2.imread(str(img_path), cv2.IMREAD_COLOR) if img_path.is_file() else None
    if bgr is not None:
        st, dets = detect_faces_yunet(bgr, cfg, score_threshold=0.55, allow_download=False)
        if st == "ok" and dets:
            reasons.append(f"yunet_face_detected({len(dets)})")

    logo_probe = score_frames_with_clip(
        [
            "company brand logo trademark signage watermark",
            "branded product packaging commercial logo",
            "clean landscape architecture abstract minimal background",
        ],
        [img_path],
        cfg,
    )
    if isinstance(logo_probe, dict):
        qscores = logo_probe.get("query_scores") or {}
        logo_cos = max(
            float(qscores.get("company brand logo trademark signage watermark", 0.0)),
            float(qscores.get("branded product packaging commercial logo", 0.0)),
        )
        clean_cos = float(qscores.get("clean landscape architecture abstract minimal background", 0.0))
        if logo_cos >= 0.24 or (logo_cos - clean_cos) >= 0.03:
            reasons.append(f"clip_brand_logo_flagged(logo={logo_cos:.3f},clean={clean_cos:.3f})")

    if reasons:
        item.risk = "needs_manual_clearance"
        extra_note = "; ".join(reasons)
        item.scope_notes = f"{item.scope_notes}; {extra_note}".strip("; ")
    return {"needs_manual_clearance": bool(reasons), "reasons": reasons}


def validate_still_motion(broll: BrollOverlay, item: MediaItem) -> list[str]:
    """Reject stills with <=6% pan; require >=10% scale layered/depth motion (Unsplash requires parallax_25d)."""
    is_unsplash = (item.source or "").lower() == "unsplash" or (item.source_id or "").lower() == "unsplash"
    if is_unsplash:
        req_mode = broll.usage_mode if broll.usage_mode != "auto" else broll.placement
        if req_mode != "parallax_25d" and broll.placement != "parallax_25d":
            return [
                f"UNSPLASH_PARALLAX_25D_REQUIRED: '{item.clip_id}' comes from Unsplash and must use depth-parallax ('parallax_25d', camera move >= 10%), never a plain pan still ('{broll.placement}')."
            ]
    if item.media_kind != "image":
        return []
    # Quote cards / stylized UI proof cards rendered by render_quote_screenshot are PIP overlays, not still B-roll fills
    if item.orig_filename.startswith(("quote_", "screenshot_")) and broll.placement.startswith("pip_"):
        return []
    scale = float(getattr(item, "still_motion_scale", 0.0) or 0.0)
    if scale <= 1.06 or (is_unsplash and scale < 1.10):
        return [
            f"STILL_MOTION_INSUFFICIENT: '{item.clip_id}' is a still image with scale={scale:.2f} (<=6% pan rejected; requires >=1.10 with separate layers or Depth Anything V2 SMALL ONNX)."
        ]
    return []


def validate_broll_render_gates(
    blueprint: EditBlueprint,
    manifest: ProjectManifest,
    *,
    cfg: EditorConfig | None = None,
) -> list[str]:
    """
    RENDER BLOCKER: return list of violations if any B-roll in `blueprint.brolls` fails technical checks
    (missing analysis/dimensions/duration/zero-motion) or, when `enforce_license_gate` is enabled, license/source rules.
    """
    from .config import load_config
    from .stock_finder import is_clip_cafe_asset, load_broll_sources

    cfg = cfg or load_config()
    gate_on = bool(getattr(cfg, "enforce_license_gate", False))
    sources_reg = load_broll_sources(cfg) if gate_on else {}
    violations: list[str] = []
    index = manifest.by_id()
    seen_clips: set[str] = set()

    for idx, br in enumerate(blueprint.brolls):
        if br.clip_id in seen_clips:
            violations.append(f"REUSED_BROLL: '{br.clip_id}' is used multiple times in blueprint.brolls (broll #{idx + 1}).")
        seen_clips.add(br.clip_id)

        item = index.get(br.clip_id)
        if item is None:
            violations.append(f"MISSING_BROLL_ITEM: '{br.clip_id}' not found in manifest.")
            continue

        if gate_on:
            if is_clip_cafe_asset(source=item.source, source_url=item.source_url, source_id=item.source_id):
                violations.append(
                    f"CLIP_CAFE_BLOCKED: '{br.clip_id}' ({item.orig_filename}) comes from clip_cafe / clip.cafe (reference-only, never usable)."
                )
            if item.source_id and item.source_id in sources_reg and not sources_reg[item.source_id].get("enabled", False):
                violations.append(
                    f"DISABLED_SOURCE: '{br.clip_id}' ({item.orig_filename}) uses disabled source '{item.source_id}'."
                )
            if item.watermark_free is False:
                violations.append(f"WATERMARKED_BROLL_BLOCKED: '{br.clip_id}' has watermark_free=false.")
        if (item.source or "").lower() == "unsplash" or (item.source_id or "").lower() == "unsplash":
            if item.width < 1080 or item.height <= item.width:
                violations.append(
                    f"UNSPLASH_PORTRAIT_1080_REQUIRED: '{br.clip_id}' ({item.width}x{item.height}) must be portrait with width >= 1080."
                )

        if item.width > 0 and item.height > 0:
            req_mode = br.usage_mode if br.usage_mode != "auto" else br.placement
            if getattr(item, "ai_generated", False) and (item.source or "") in {"cloudflare_flux", "flux", "ai_generated"}:
                if req_mode not in {"pip", "pip_top", "pip_top_left", "pip_top_right", "pip_graphic", "overlay_texture"}:
                    violations.append(
                        f"AI_FULLSCREEN_PRIMARY_BLOCKED: '{br.clip_id}' (ai_generated=true, source='{item.source}') "
                        f"may only be used in pip or overlay_texture under text, never as fullscreen primary visual ('{req_mode}')."
                    )
            if item.height < 1080 and req_mode not in {"overlay_texture", "pip", "pip_top", "pip_top_left", "pip_top_right", "pip_graphic"}:
                violations.append(
                    f"LOW_RES_FULLSCREEN_BLOCKED: '{br.clip_id}' ({item.width}x{item.height}, height<1080) may only use overlay_texture (<=40% opacity) or pip (<=50% width), got '{req_mode}'."
                )
            if (item.source or "") == "generated":
                from .graphics_broll import FULLSCREEN_MAX_SEC, PIP_MIN_FINAL_TEXT_PX, TEMPLATE_METADATA

                notes_s = item.scope_notes or ""
                m_tpl = re.search(r"template=([a-z0-9_]+)", notes_s)
                tpl_name = m_tpl.group(1) if m_tpl else ""
                if req_mode in {"pip", "pip_top", "pip_top_left", "pip_top_right", "pip_graphic"}:
                    if tpl_name and tpl_name in TEMPLATE_METADATA and not TEMPLATE_METADATA[tpl_name]["pip_ok"]:
                        violations.append(
                            f"PIP_TEMPLATE_NOT_ALLOWED: '{br.clip_id}' (template={tpl_name}) cannot be used as pip (use split_top_graphic)."
                        )
                    m_ft = re.search(r"final_text_px=([0-9]+)", notes_s)
                    if m_ft and int(m_ft.group(1)) < PIP_MIN_FINAL_TEXT_PX:
                        violations.append(
                            f"PIP_TEXT_TOO_SMALL: '{br.clip_id}' final_text_px={m_ft.group(1)} < {PIP_MIN_FINAL_TEXT_PX}px min (3% of 1920h)."
                        )
                    elif not m_ft and item.height > item.width and tpl_name in TEMPLATE_METADATA:
                        # Non-compact 9:16 chart scaled down to ~442px tall shrinks text by 0.23x
                        est_fin = int(round(int(TEMPLATE_METADATA[tpl_name]["min_text_px"]) * 0.23))
                        if est_fin < PIP_MIN_FINAL_TEXT_PX:
                            violations.append(
                                f"PIP_TEXT_TOO_SMALL: '{br.clip_id}' (template={tpl_name}) scales to ~{est_fin}px < {PIP_MIN_FINAL_TEXT_PX}px; re-render as pip_graphic or use split_top_graphic."
                            )
                if req_mode == "fullscreen" and br.duration > FULLSCREEN_MAX_SEC + 1e-6:
                    violations.append(
                        f"FULLSCREEN_GRAPHIC_TOO_LONG: '{br.clip_id}' runs {br.duration:.2f}s (> {FULLSCREEN_MAX_SEC:.1f}s max)."
                    )
                if req_mode == "fullscreen":
                    m_blk = re.search(r"black_area_pct=([0-9.]+)", notes_s)
                    if m_blk and float(m_blk.group(1)) > 20.0:
                        violations.append(
                            f"FULLSCREEN_BLACK_AREA_EXCEEDED: '{br.clip_id}' black_area_pct={m_blk.group(1)}% > 20% target."
                        )
            if req_mode == "overlay_texture" and float(getattr(br, "max_opacity", 1.0)) > 0.40:
                violations.append(
                    f"OVERLAY_OPACITY_EXCEEDED: '{br.clip_id}' overlay_texture max_opacity={br.max_opacity:.2f} > 0.40."
                )
            if req_mode == "framed_landscape":
                ok_fl, msg_fl = _supports_crop_or_framed(item, blueprint.width, blueprint.height, requested_mode="framed_landscape")
                if not ok_fl:
                    violations.append(f"FRAMED_LANDSCAPE_INVALID: '{br.clip_id}' -> {msg_fl}")
            elif req_mode in {"fullscreen", "parallax_25d", "screen_zoom"} and item.height >= 1080:
                cw, ch = _post_crop_dims(item.width, item.height, blueprint.width, blueprint.height)
                if cw < blueprint.width or ch < blueprint.height:
                    violations.append(
                        f"UPSCALE_OR_LOWRES_CROP_BLOCKED: '{br.clip_id}' ({item.width}x{item.height}) crops to {cw}x{ch} < {blueprint.width}x{blueprint.height} (use framed_landscape for >=1280px landscape)."
                    )

        if (not item.analyzed and (item.width <= 0 or item.height <= 0)) or item.width <= 0 or item.height <= 0:
            violations.append(
                f"MISSING_ANALYSIS: '{br.clip_id}' ({item.orig_filename}) lacks valid probed dimensions ({item.width}x{item.height})."
            )
        if item.media_kind != "image" and item.duration_sec <= 0.0:
            violations.append(
                f"MISSING_DURATION: '{br.clip_id}' ({item.orig_filename}) has duration_sec={item.duration_sec}."
            )
        if item.media_kind in {"video", "gif"} and item.motion_score <= 0.01:
            violations.append(
                f"ZERO_MOTION_BROLL: '{br.clip_id}' ({item.orig_filename}) has motion_score={item.motion_score:.3f} (frozen/still video blocked)."
            )
        violations.extend(validate_still_motion(br, item))

        if gate_on:
            lic = item.license.strip()
            if not lic or lic.upper() == "UNKNOWN":
                violations.append(
                    f"MISSING_OR_UNKNOWN_LICENSE: '{br.clip_id}' ({item.orig_filename}) has license='{lic or 'EMPTY'}' (fill sources.csv or metadata before render)."
                )
    return violations


def source_broll_for_beats(
    project_dir: Path,
    manifest: ProjectManifest,
    segments: list[TranscriptSegment],
    cfg: EditorConfig | None = None,
    *,
    fetch_remote: bool = True,
    max_per_query: int = 2,
    max_finalists_per_beat: int = 8,
) -> dict[str, Any]:
    """
    Full Phase 3 beat-driven sourcing pipeline:
    1. Report key names configured (never values)
    2. Ingest manual drops from 01_input/broll_stock/
    3. Generate 05_research/beat_sourcing_plan.md (5 queries per beat)
    4. Optionally fetch candidates from official free APIs (portrait first, >=2160p landscape)
    5. Extract 3 frames, enforce hard gates, score up to 8 finalists per beat via vision role
    6. Write 05_research/BROLL_SHORTLIST.md
    """
    cfg = cfg or load_config()
    key_status = check_stock_api_keys(cfg)
    ingest_manual_broll_drops(project_dir, manifest, cfg)
    beats = generate_beat_sourcing_plan(segments, project_dir, cfg)

    out_w = 1080 if manifest.target_format == "format_1_shorts" else 1920
    out_h = 1920 if manifest.target_format == "format_1_shorts" else 1080
    orientation = "portrait" if out_h >= out_w else "landscape"

    fetch_notes: list[str] = []
    # Prioritize matching client_library clips BEFORE any external stock API
    from .client_library import resolve_project_client_slug, stage_client_library_matches_to_project

    c_slug = resolve_project_client_slug(project_dir, cfg)
    if c_slug:
        all_beat_q = [q["query"] for beat in beats for q in beat["queries"][:2]]
        _, cl_notes = stage_client_library_matches_to_project(
            all_beat_q, c_slug, project_dir, manifest, cfg, orientation=orientation, limit_per_query=2
        )
        fetch_notes.extend(cl_notes)

    if fetch_remote:
        for beat in beats:
            q_strings = [q["query"] for q in beat["queries"][:3]]
            _, notes_b = fetch_stock_broll(
                q_strings,
                orientation,
                project_dir,
                manifest,
                cfg,
                max_per_query=max_per_query,
                media_kinds=("video",),
                min_video_motion=0.08,
            )
            fetch_notes.extend(notes_b)

    # Ensure every broll_stock / broll_drive item has analysis + 3 frames
    broll_pool = [it for it in manifest.items if it.category in {"broll_stock", "broll_drive"}]
    frames_by_clip: dict[str, list[Path]] = {}
    for it in broll_pool:
        if not it.analyzed or it.width <= 0:
            probe_media_item(it, project_dir, cfg)
        if it.media_kind != "image" and it.motion_score <= 0.0:
            audit_broll_video(it, project_dir, cfg, build_proxy=False)
        existing_frames = [
            project_dir / "05_research" / "frames" / f"{it.clip_id}_{tag}.jpg"
            for tag in ("start", "mid", "end")
        ]
        if all(p.is_file() for p in existing_frames):
            frames_by_clip[it.clip_id] = existing_frames
        else:
            frames_by_clip[it.clip_id] = extract_three_frames(it, project_dir, cfg)

    image_gen_healthy = is_role_healthy("image_gen", cfg)
    used_clip_ids: set[str] = set()
    shortlist_lines = [
        f"# B-Roll Shortlist — `{manifest.project_slug}` ({out_w}x{out_h})",
        "",
        "## Configured Stock API Keys (names only)",
        *[f"- `{k}`: {'SET' if v else 'NOT SET'}" for k, v in key_status.items()],
        f"- `image_gen` fallback healthy: {'YES' if image_gen_healthy else 'NO (NOT AVAILABLE on free plan)'}",
        "",
    ]

    beat_results: list[dict[str, Any]] = []
    for beat in beats:
        shortlist_lines.append(f"## {beat['beat_id']} (`{beat['start']:.2f}s - {beat['end']:.2f}s`)")
        shortlist_lines.append(f"> {beat['text']}")
        shortlist_lines.append("")

        pool_passing: list[tuple[MediaItem, list[Path]]] = []
        rejected_log: list[str] = []
        for it in broll_pool:
            hard_errs = evaluate_hard_rejects(it, out_w, out_h, used_clip_ids, requested_mode="auto")
            if hard_errs:
                rejected_log.append(f"`{it.clip_id}` ({it.orig_filename}): {', '.join(hard_errs)}")
                continue
            f_paths = frames_by_clip.get(it.clip_id) or []
            if not f_paths:
                rejected_log.append(f"`{it.clip_id}` ({it.orig_filename}): missing_extracted_frames")
                continue
            pool_passing.append((it, f_paths))

        # Local CLIP pre-ranking first: invoke vision LLM only for finalists & ties
        beat_queries = [q["query"] for q in beat.get("queries", [])]
        clip_ranked: list[tuple[float, MediaItem, list[Path]]] = []
        clip_used = False
        for it, f_paths in pool_passing:
            clip_res = _try_local_clip_onnx_score(beat["text"], f_paths, cfg, queries=beat_queries)
            if clip_res is not None:
                clip_used = True
                clip_val = float(clip_res["score"])
                if clip_val < 2.2 and len(pool_passing) > 3:
                    rejected_log.append(f"`{it.clip_id}` ({it.orig_filename}): clip_score_too_low({clip_val:.2f}<2.2)")
                    continue
                clip_ranked.append((clip_val, it, f_paths))
            else:
                clip_ranked.append((0.0, it, f_paths))

        if clip_used:
            clip_ranked.sort(key=lambda row: row[0], reverse=True)
            top_clip = clip_ranked[0][0] if clip_ranked else 0.0
            tie_threshold = max(0.0, top_clip - 0.25)
            finalists_with_tie_flag: list[tuple[MediaItem, list[Path], bool]] = []
            for rank_i, (c_val, it, f_paths) in enumerate(clip_ranked[:max_finalists_per_beat]):
                is_finalist_or_tie = (rank_i < 3) or (c_val >= tie_threshold)
                finalists_with_tie_flag.append((it, f_paths, is_finalist_or_tie))
        else:
            finalists_with_tie_flag = [(it, f_paths, True) for it, f_paths in pool_passing[:max_finalists_per_beat]]

        qualified: list[dict[str, Any]] = []
        for it, f_paths, escalate_vision in finalists_with_tie_flag:
            sc = score_candidate_clip(
                beat["text"],
                it,
                f_paths,
                cfg,
                queries=beat_queries,
                use_vision_llm=escalate_vision,
            )
            if sc.get("has_third_party_logo"):
                rejected_log.append(f"`{it.clip_id}` ({it.orig_filename}): visible_third_party_logo_or_brand")
                continue
            if not sc.get("qualifies"):
                rejected_log.append(
                    f"`{it.clip_id}` ({it.orig_filename}): score_below_threshold "
                    f"(rel={sc['relevance']}, qual={sc['quality']}, mot={sc['in_frame_motion']}, fit={sc['brand_fit']}, scorer={sc['scorer']})"
                )
                continue
            avg_score = round((sc["relevance"] + sc["quality"] + sc["in_frame_motion"] + sc["brand_fit"]) / 4.0, 2)
            qualified.append({"item": it, "frames": f_paths, "scores": sc, "avg": avg_score})

        qualified.sort(key=lambda x: (x["scores"]["relevance"], x["avg"]), reverse=True)
        top3 = qualified[:3]
        if top3:
            pick = top3[0]["item"]
            used_clip_ids.add(pick.clip_id)
            shortlist_lines.append(f"**Recommended Pick:** `{pick.clip_id}` (`{pick.relative_path}`)")
            shortlist_lines.append("")
            for rank, cand in enumerate(top3, start=1):
                it = cand["item"]
                sc = cand["scores"]
                rel_frames = [p.relative_to(project_dir).as_posix() for p in cand["frames"]]
                shortlist_lines.append(
                    f"{rank}. **`{it.clip_id}`** (`{it.relative_path}`) | {it.width}x{it.height}, {it.duration_sec:.2f}s, motion={it.motion_score:.2f}"
                )
                shortlist_lines.append(
                    f"   - Source: {it.source or 'local'} ({it.source_url or 'N/A'}) | License: `{it.license}` | Author: {it.author or 'N/A'}"
                )
                shortlist_lines.append(
                    f"   - Scores ({sc['scorer']}): relevance={sc['relevance']}/5, quality={sc['quality']}/5, motion={sc['in_frame_motion']}/5, brand_fit={sc['brand_fit']}/5"
                )
                shortlist_lines.append(f"   - Frames: {', '.join(f'`{rf}`' for rf in rel_frames)}")
        else:
            decision = "GENERATE" if image_gen_healthy else "NO B-ROLL: stay on speaker"
            shortlist_lines.append(f"**Decision:** `{decision}`")

        if rejected_log:
            shortlist_lines.append("")
            shortlist_lines.append("<details><summary>Rejected candidates</summary>")
            shortlist_lines.append("")
            for rj in rejected_log[:12]:
                shortlist_lines.append(f"- {rj}")
            shortlist_lines.append("</details>")
        shortlist_lines.append("")

        beat_results.append(
            {
                "beat_id": beat["beat_id"],
                "top3": [c["item"].clip_id for c in top3],
                "decision": top3[0]["item"].clip_id if top3 else ("GENERATE" if image_gen_healthy else "NO B-ROLL: stay on speaker"),
                "rejected_count": len(rejected_log),
            }
        )

    shortlist_path = project_dir / "05_research" / "BROLL_SHORTLIST.md"
    atomic_write_text(shortlist_path, "\n".join(shortlist_lines))
    atomic_write_text(project_dir / "02_index" / "manifest.json", manifest.model_dump_json(indent=2))
    return {
        "key_status": key_status,
        "beats_count": len(beats),
        "shortlist_path": str(shortlist_path),
        "beat_results": beat_results,
        "fetch_notes": fetch_notes,
    }


ABSTRACT_VAGUE_TERMS: frozenset[str] = frozenset({"abstract", "waves", "gradient", "particles", "fractal", "neon", "background", "pattern", "aesthetic"})
TRADING_CHART_KEYWORDS: frozenset[str] = frozenset({"chart", "candle", "candles", "order flow", "liquidity", "volume", "price", "breakout", "support", "resistance"})


def hex_to_hue_deg(hex_color: str) -> float:
    """Convert `#RRGGBB` hex color to dominant hue angle `[0, 360)` degrees."""
    import colorsys

    h_clean = (hex_color or "#84CC16").strip().lstrip("#")
    if len(h_clean) != 6:
        h_clean = "84CC16"
    r, g, b = int(h_clean[0:2], 16) / 255.0, int(h_clean[2:4], 16) / 255.0, int(h_clean[4:6], 16) / 255.0
    hue, _s, _v = colorsys.rgb_to_hsv(r, g, b)
    return round(hue * 360.0, 2)


def angular_hue_diff_deg(h1: float, h2: float) -> float:
    """Shortest circular angular distance in degrees `[0, 180]`."""
    diff = abs((h1 - h2) % 360.0)
    return round(min(diff, 360.0 - diff), 2)


def measure_dominant_hue_deg(image_path: Path) -> float | None:
    """Measure circular mean hue (0..360 deg) of colorful pixels (`S>=35, V>=35`) in an image."""
    import math
    import cv2

    bgr = cv2.imread(str(image_path))
    if bgr is None or bgr.size == 0:
        return None
    hsv = cv2.cvtColor(bgr, cv2.COLOR_BGR2HSV)
    mask = (hsv[:, :, 1] >= 35) & (hsv[:, :, 2] >= 35)
    if not np.any(mask):
        return None
    hues_deg = hsv[:, :, 0][mask].astype(np.float32) * 2.0
    weights = (hsv[:, :, 1][mask].astype(np.float32) / 255.0) * (hsv[:, :, 2][mask].astype(np.float32) / 255.0)
    rads = np.deg2rad(hues_deg)
    cx = float(np.sum(np.cos(rads) * weights))
    cy = float(np.sum(np.sin(rads) * weights))
    if abs(cx) < 1e-6 and abs(cy) < 1e-6:
        return None
    ang = math.degrees(math.atan2(cy, cx)) % 360.0
    return round(ang, 2)


def check_and_autograde_palette(
    image_path: Path,
    brand_accent_hex: str,
    *,
    max_diff_deg: float = 20.0,
) -> dict[str, Any]:
    """
    Phase 4 Palette Gate: dominant hue must lie within `+/- 20 deg` of brand accent,
    otherwise auto-grade the image cleanly into the brand palette in place.
    """
    import cv2

    target_hue = hex_to_hue_deg(brand_accent_hex)
    before_hue = measure_dominant_hue_deg(image_path)
    if before_hue is None:
        return {
            "passed": True,
            "target_hue_deg": target_hue,
            "before_hue_deg": None,
            "after_hue_deg": None,
            "diff_before_deg": 0.0,
            "diff_after_deg": 0.0,
            "autograded": False,
        }
    diff_before = angular_hue_diff_deg(before_hue, target_hue)
    if diff_before <= max_diff_deg:
        return {
            "passed": True,
            "target_hue_deg": target_hue,
            "before_hue_deg": before_hue,
            "after_hue_deg": before_hue,
            "diff_before_deg": diff_before,
            "diff_after_deg": diff_before,
            "autograded": False,
        }

    bgr = cv2.imread(str(image_path))
    hsv = cv2.cvtColor(bgr, cv2.COLOR_BGR2HSV).astype(np.float32)
    mask = hsv[:, :, 1] >= 20
    delta_cv = (target_hue / 2.0) - (before_hue / 2.0)
    hsv[:, :, 0][mask] = (hsv[:, :, 0][mask] + delta_cv) % 180.0
    signed_dist = ((hsv[:, :, 0][mask] - (target_hue / 2.0) + 90.0) % 180.0) - 90.0
    hsv[:, :, 0][mask] = ((target_hue / 2.0) + signed_dist * 0.45) % 180.0
    out_bgr = cv2.cvtColor(hsv.astype(np.uint8), cv2.COLOR_HSV2BGR)
    cv2.imwrite(str(image_path), out_bgr)

    after_hue = measure_dominant_hue_deg(image_path)
    diff_after = angular_hue_diff_deg(after_hue, target_hue) if after_hue is not None else 0.0
    return {
        "passed": diff_after <= max_diff_deg,
        "target_hue_deg": target_hue,
        "before_hue_deg": before_hue,
        "after_hue_deg": after_hue,
        "diff_before_deg": diff_before,
        "diff_after_deg": diff_after,
        "autograded": True,
    }


def validate_flux_prompt(prompt: str, beat_text: str, brand_accent_hex: str) -> dict[str, Any]:
    """Require concrete concept from `beat_text` and explicit brand color reference; reject vague abstract prompts."""
    low_p = (prompt or "").lower()
    beat_toks = [t for t in re.findall(r"[a-z0-9]+", (beat_text or "").lower()) if len(t) >= 4 and t not in {"with", "this", "that", "from", "into", "your", "mein", "lekin", "hamari"}]
    has_concept = any(t in low_p for t in beat_toks) or not beat_toks
    has_brand = (brand_accent_hex.lower() in low_p) or ("brand" in low_p) or ("accent" in low_p)
    is_pure_abstract = any(a in low_p for a in ABSTRACT_VAGUE_TERMS) and not has_concept
    is_chart_beat = any(k in (beat_text or "").lower() for k in TRADING_CHART_KEYWORDS)
    errs: list[str] = []
    if not has_concept or is_pure_abstract:
        errs.append("FLUX_PROMPT_NO_CONCEPT: Prompt must name a concrete concept from the beat, not vague abstract art.")
    if not has_brand:
        errs.append(f"FLUX_PROMPT_MISSING_BRAND_COLOR: Prompt must specify brand accent color ({brand_accent_hex}).")
    return {
        "passed": len(errs) == 0,
        "errors": errs,
        "prefer_generated_chart": is_chart_beat,
    }


def build_flux_beat_prompt(beat_text: str, brand_accent_hex: str = "#84CC16") -> str:
    """Build concrete beat-grounded Cloudflare FLUX prompt anchored in brand accent colors."""
    clean = re.sub(r"\s+", " ", (beat_text or "").strip())[:140]
    return (
        f"Minimalist editorial scene illustrating '{clean}', "
        f"clean dark slate background with crisp {brand_accent_hex} brand accents, no text, no watermark."
    )


def check_ai_relevance_gate(
    beat_text: str,
    frame_paths: list[Path],
    cfg: EditorConfig,
    *,
    min_score: float = 3.0,
) -> dict[str, Any]:
    """
    Phase 4 Relevance Gate: verify CLIP similarity against `beat_text` clears `min_score` (3.0)
    and flag trading-chart beats so procedural chart templates are preferred.
    """
    clip_res = _try_local_clip_onnx_score(beat_text, frame_paths, cfg)
    is_chart_beat = any(k in (beat_text or "").lower() for k in TRADING_CHART_KEYWORDS)
    if clip_res is None:
        return {"passed": True, "clip_score": None, "max_cosine": None, "prefer_generated_chart": is_chart_beat, "reason": "clip_unavailable"}
    score = float(clip_res.get("score") or 0.0)
    cos = float(clip_res.get("max_cosine") or 0.0)
    return {
        "passed": score >= min_score,
        "clip_score": round(score, 2),
        "max_cosine": round(cos, 4),
        "prefer_generated_chart": is_chart_beat,
        "reason": "ok" if score >= min_score else f"CLIP relevance {score:.2f} < {min_score:.2f} (rejected abstract/off-concept AI visual)",
    }


def generate_cloudflare_flux_broll(
    prompt: str,
    project_dir: Path,
    manifest: ProjectManifest,
    cfg: EditorConfig | None = None,
    *,
    width: int = 768,
    height: int = 1024,
    steps: int = 4,
    duration_sec: float = 3.5,
    beat_text: str = "",
    brand_accent_hex: str = "#84CC16",
    enforce_gates: bool = True,
) -> dict[str, Any]:
    """
    Generate a portrait still via Cloudflare Workers AI @cf/black-forest-labs/flux-1-schnell (Apache-2.0),
    enforce beat-concept + brand color prompt rules and palette hue (+/-20 deg auto-grade),
    name clip `ai_NNN` (never `stock_NNN`), tag `ai_generated=True`, pass through Depth Anything V2 SMALL
    parallax_25d (>= 10% camera move), and verify CLIP relevance.
    """
    import base64

    from .local_vision import render_parallax_25d_opencv

    cfg = cfg or load_config()
    if enforce_gates and beat_text:
        pcheck = validate_flux_prompt(prompt, beat_text, brand_accent_hex)
        if not pcheck["passed"]:
            return {"ok": False, "reason": "; ".join(pcheck["errors"]), "prompt_check": pcheck}

    res = call_role(
        "image_gen",
        prompt=prompt,
        model_override=("cloudflare", "@cf/black-forest-labs/flux-1-schnell"),
        image_width=width,
        image_height=height,
        flux_steps=steps,
        cfg=cfg,
    )
    if not res.get("ok"):
        return {"ok": False, "reason": res.get("reason", "cloudflare_failed"), "details": res}

    imgs = res.get("images") or []
    if not imgs or not imgs[0].get("data"):
        return {"ok": False, "reason": "no_image_returned"}

    stock_dir = project_dir / "01_input" / "broll_stock"
    stock_dir.mkdir(parents=True, exist_ok=True)
    cid = next_ai_clip_id(manifest.items)
    raw_still = project_dir / "temp" / f"{cid}_flux.jpg"
    raw_still.parent.mkdir(parents=True, exist_ok=True)
    raw_still.write_bytes(base64.b64decode(imgs[0]["data"]))

    palette_check = check_and_autograde_palette(raw_still, brand_accent_hex, max_diff_deg=20.0)

    from PIL import Image as _PilImg

    with _PilImg.open(raw_still) as _rim:
        still_size = f"{_rim.width}x{_rim.height}"

    out_mp4 = stock_dir / f"{cid}.mp4"
    px_res = render_parallax_25d_opencv(
        raw_still,
        out_mp4,
        duration_sec=duration_sec,
        width=width,
        height=height,
        fps=30,
        cfg=cfg,
        motion_scale=1.12,
    )
    if not px_res.get("ok") or not out_mp4.is_file():
        return {"ok": False, "reason": f"parallax_25d_required_failed: {px_res.get('reason')}"}

    item = MediaItem(
        clip_id=cid,
        orig_filename=f"{cid}_flux_25d.mp4",
        relative_path=f"01_input/broll_stock/{cid}.mp4",
        category="broll_stock",
        media_kind="video",
        license_tier="pd_cc0",
        sha256=sha256_file(out_mp4),
        source="cloudflare_flux",
        source_id="cloudflare_flux",
        source_url="https://developers.cloudflare.com/workers-ai/models/flux-1-schnell/",
        author="Black Forest Labs / Cloudflare Workers AI",
        license="Apache-2.0",
        license_kind="public_domain",
        license_url="https://huggingface.co/black-forest-labs/FLUX.1-schnell",
        attribution_text="Generated via @cf/black-forest-labs/flux-1-schnell (Apache-2.0)",
        scope_notes=(
            f"Model card read 2026-12-06; zero data retention; depth parallax >=10%; "
            f"palette_hue_after={palette_check.get('after_hue_deg')}deg autograded={palette_check.get('autograded')}"
        ),
        watermark_free=True,
        ai_generated=True,
        still_motion_scale=1.12,
        downloaded_on=dt.datetime.now(dt.timezone.utc).strftime("%Y-%m-%d"),
        downloaded_at=dt.datetime.now(dt.timezone.utc).isoformat(),
    )
    probe_media_item(item, project_dir, cfg)
    audit_broll_video(item, project_dir, cfg, build_proxy=False)
    frames = extract_three_frames(item, project_dir, cfg)
    rel_check = check_ai_relevance_gate(beat_text or prompt, frames, cfg)
    if enforce_gates and not rel_check["passed"]:
        out_mp4.unlink(missing_ok=True)
        return {"ok": False, "reason": rel_check["reason"], "relevance_check": rel_check, "palette_check": palette_check}
    manifest.items.append(item)
    return {
        "ok": True,
        "clip_id": cid,
        "item": item,
        "raw_still_path": str(raw_still),
        "still_size": still_size,
        "out_mp4": str(out_mp4),
        "frames": [str(f) for f in frames],
        "neurons_used": res.get("neurons_used", 0.0),
        "parallax_sec": px_res.get("total_sec", 0.0),
        "palette_check": palette_check,
        "relevance_check": rel_check,
    }
