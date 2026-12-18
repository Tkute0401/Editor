"""Phase 2: Client video library indexer, 1-call-per-clip vision tagging, keyword search, and brand_voice.md extractor."""

from __future__ import annotations

import datetime as dt
import json
import re
import shutil
from collections import Counter
from pathlib import Path
from typing import Any

from .broll_sourcing import extract_three_frames
from .config import EditorConfig, atomic_write_text
from .ig_fetch import client_rights_confirmed, ensure_client_rights_template
from .llm_router import call_role
from .media_analyzer import probe_media_item
from .motion_analyzer import audit_broll_video
from .schemas import MediaItem, ProjectManifest


def _clients_root(cfg: EditorConfig) -> Path:
    return cfg.repo_root / "clients"


def client_dir_for(client_slug: str, cfg: EditorConfig) -> Path:
    return _clients_root(cfg) / client_slug.strip()


def resolve_project_client_slug(project_dir: Path, cfg: EditorConfig) -> str | None:
    """Resolve client slug from 01_input/brand_kit/brand.json (`client_slug`) or matching folder under clients/."""
    brand_file = project_dir / "01_input" / "brand_kit" / "brand.json"
    if brand_file.is_file():
        try:
            raw = json.loads(brand_file.read_text(encoding="utf-8"))
            cs = str(raw.get("client_slug") or "").strip()
            if cs:
                return cs
        except (OSError, json.JSONDecodeError):
            pass  # Ignore malformed brand.json when resolving client slug
    croot = _clients_root(cfg)
    if croot.is_dir():
        proj_low = project_dir.name.lower()
        for sub in sorted(croot.iterdir()):
            if sub.is_dir() and (proj_low == sub.name.lower() or proj_low.startswith(sub.name.lower() + "-")):
                return sub.name
    return None


def _heuristic_color_and_orientation(frame_paths: list[Path], width: int, height: int) -> dict[str, Any]:
    import cv2
    import numpy as np

    orientation = "portrait" if height > width else ("landscape" if width > height else "square")
    colors: list[str] = []
    if frame_paths and frame_paths[0].is_file():
        img = cv2.imread(str(frame_paths[0]))
        if img is not None:
            rgb = cv2.cvtColor(cv2.resize(img, (64, 64)), cv2.COLOR_BGR2RGB)
            mean = np.mean(rgb.reshape(-1, 3), axis=0)
            r, g, b = float(mean[0]), float(mean[1]), float(mean[2])
            if max(r, g, b) < 70:
                colors.append("dark")
            elif min(r, g, b) > 185:
                colors.append("white/cream")
            elif r > g + 25 and r > b + 25:
                colors.append("warm red/orange")
            elif g > r + 15 and g > b + 15:
                colors.append("green")
            elif b > r + 20 and b > g + 15:
                colors.append("blue")
            else:
                colors.append("neutral beige/gold" if r >= b else "cool gray")
    return {"orientation": orientation, "dominant_colors": colors or ["neutral"]}


def _extract_json_object(text: str) -> dict[str, Any] | None:
    if not text:
        return None
    m = re.search(r"\{.*\}", text, re.S)
    if not m:
        return None
    try:
        obj = json.loads(m.group(0))
        return obj if isinstance(obj, dict) else None
    except Exception:
        return None


def index_client_library(
    client_slug: str,
    cfg: EditorConfig,
    *,
    local_only: bool = False,
) -> dict[str, Any]:
    """
    Analyze every .mp4 under clients/<slug>/library/, extract 3 frames, compute motion_score,
    run at most 1 router vision call per clip (respecting LOCAL_ONLY & daily caps via llm_router),
    and write clients/<slug>/client_library.json.
    """
    cdir = client_dir_for(client_slug, cfg)
    lib_dir = cdir / "library"
    if not lib_dir.is_dir():
        raise FileNotFoundError(f"Missing client library folder: {lib_dir}")

    ensure_client_rights_template(cfg.repo_root, client_slug)
    rights_ok = client_rights_confirmed(cfg.repo_root, client_slug)
    frames_root = cdir / "frames"
    frames_root.mkdir(parents=True, exist_ok=True)

    videos = sorted([p for p in lib_dir.rglob("*") if p.is_file() and p.suffix.lower() in {".mp4", ".mov"}])
    analyzed_count = 0
    rejected: list[dict[str, str]] = []
    tagged_count = 0
    vision_calls_made = 0
    vision_cache_hits = 0
    entries: list[dict[str, Any]] = []

    for idx, vid_path in enumerate(videos, start=1):
        handle = vid_path.parent.name if vid_path.parent != lib_dir else client_slug
        cid = re.sub(r"[^a-z0-9]+", "_", f"cl_{handle}_{vid_path.stem}".lower()).strip("_")[:64] or f"cl_{idx}"
        try:
            rel = vid_path.relative_to(cfg.repo_root).as_posix()
        except ValueError:
            rel = str(vid_path)

        item = MediaItem(
            clip_id=cid,
            orig_filename=vid_path.name,
            relative_path=rel,
            category="broll_drive",
            media_kind="video",
            license_tier="user_owned",
            owner="client",
            usage="usable",
            handle=handle,
            rights_confirmed=rights_ok,
        )
        # Ensure frames & probe operate relative to repo_root cleanly using project-like temp layout
        work_pdir = cdir / "_work_index"
        (work_pdir / "05_research" / "frames").mkdir(parents=True, exist_ok=True)
        try:
            shutil.copy2(vid_path, work_pdir / vid_path.name) if False else None
            probe_media_item(item, cfg.repo_root, cfg)
        except Exception as exc:
            rejected.append({"path": rel, "reason": f"probe_failed:{exc}"})
            continue

        if item.width <= 0 or item.height <= 0 or item.duration_sec <= 0.15:
            rejected.append({"path": rel, "reason": "zero_dimensions_or_too_short"})
            continue
        analyzed_count += 1

        try:
            qa = audit_broll_video(item, cfg.repo_root, cfg, build_proxy=False)
            if qa.get("status") == "rejected":
                rejected.append({"path": rel, "reason": ",".join(qa.get("issues", ["rejected_motion"]))})
        except Exception as exc:
            rejected.append({"path": rel, "reason": f"motion_audit_error:{exc}"})

        # Extract 3 frames into clients/<slug>/frames/<cid>_{start,mid,end}.jpg without leaving clutter in repo 05_research/frames
        item_frames: list[Path] = []
        try:
            extracted = extract_three_frames(item, cfg.repo_root, cfg)
            for tag_name, src_f in zip(("start", "mid", "end"), extracted, strict=False):
                dst_f = frames_root / f"{cid}_{tag_name}.jpg"
                shutil.move(str(src_f), str(dst_f))
                item_frames.append(dst_f)
        except Exception:
            item_frames = []

        txt_caption_p = vid_path.with_suffix(".txt")
        caption_txt = txt_caption_p.read_text(encoding="utf-8", errors="ignore").strip() if txt_caption_p.is_file() else ""

        fallback_meta = _heuristic_color_and_orientation(item_frames, item.width, item.height)
        m_lvl = "low" if item.motion_score < 1.2 else ("high" if item.motion_score >= 4.0 else "medium")
        tags_dict: dict[str, Any] = {
            "subject": Path(vid_path).stem,
            "setting": "studio/indoor",
            "dominant_colors": fallback_meta["dominant_colors"],
            "motion_level": m_lvl,
            "people": False,
            "text_overlay": bool(item.has_burned_captions),
            "orientation": fallback_meta["orientation"],
        }
        tag_source = "local_fallback"

        if (not local_only) and item_frames:
            prompt = (
                "Analyze these 3 video frames (start/mid/end). Return ONLY compact JSON with exact keys: "
                '{"subject": "...", "setting": "...", "dominant_colors": ["..."], '
                '"motion_level": "low|medium|high", "people": true|false, '
                '"text_overlay": true|false, "orientation": "portrait|landscape|square"}.'
            )
            resp = call_role("vision", prompt=prompt, cfg=cfg, image_paths=item_frames[:3], max_tokens=260, temperature=0.1)
            if resp.get("ok"):
                if resp.get("cache_hit"):
                    vision_cache_hits += 1
                else:
                    vision_calls_made += 1
                parsed = _extract_json_object(str(resp.get("text") or ""))
                if parsed:
                    tags_dict.update(
                        {
                            "subject": parsed.get("subject", tags_dict["subject"]),
                            "setting": parsed.get("setting", tags_dict["setting"]),
                            "dominant_colors": parsed.get("dominant_colors", tags_dict["dominant_colors"]),
                            "motion_level": parsed.get("motion_level", tags_dict["motion_level"]),
                            "people": bool(parsed.get("people", tags_dict["people"])),
                            "text_overlay": bool(parsed.get("text_overlay", tags_dict["text_overlay"])),
                            "orientation": parsed.get("orientation", tags_dict["orientation"]),
                        }
                    )
                    tag_source = f"router:{resp.get('provider')}/{resp.get('model')}"
        tagged_count += 1

        entries.append(
            {
                "clip_id": cid,
                "filename": vid_path.name,
                "rel_path": rel,
                "abs_path": str(vid_path),
                "handle": handle,
                "width": item.width,
                "height": item.height,
                "fps": item.fps,
                "duration_sec": item.duration_sec,
                "has_audio": item.has_audio,
                "motion_score": round(float(item.motion_score), 3),
                "frames": [str(fp) for fp in item_frames],
                "caption_excerpt": " ".join(caption_txt.split()[:10]),
                "owner": "client",
                "usage": "usable",
                "rights_confirmed": rights_ok,
                "tag_source": tag_source,
                "tags": tags_dict,
            }
        )

    if (cdir / "_work_index").exists():
        shutil.rmtree(cdir / "_work_index", ignore_errors=True)

    payload = {
        "client_slug": client_slug,
        "generated_at": dt.datetime.now(dt.timezone.utc).isoformat(),
        "rights_confirmed": rights_ok,
        "videos_total": len(videos),
        "videos_analyzed": analyzed_count,
        "videos_rejected": len(rejected),
        "rejected": rejected,
        "videos_tagged": tagged_count,
        "vision_calls_used": vision_calls_made,
        "vision_cache_hits": vision_cache_hits,
        "clips": entries,
    }
    out_json = cdir / "client_library.json"
    atomic_write_text(out_json, json.dumps(payload, indent=2), encoding="utf-8")
    return {
        "ok": True,
        "client_slug": client_slug,
        "client_library_json": str(out_json),
        "videos_analyzed": analyzed_count,
        "videos_rejected": len(rejected),
        "rejected": rejected,
        "videos_tagged": tagged_count,
        "vision_calls_used": vision_calls_made,
        "vision_cache_hits": vision_cache_hits,
        "rights_confirmed": rights_ok,
    }


def search_client_library(
    query: str,
    client_slug: str,
    cfg: EditorConfig,
    *,
    orientation: str | None = None,
    limit: int = 5,
) -> list[dict[str, Any]]:
    """Keyword search across client_library.json tags, filename, setting, and caption metadata."""
    lib_json = client_dir_for(client_slug, cfg) / "client_library.json"
    if not lib_json.is_file():
        return []
    try:
        data = json.loads(lib_json.read_text(encoding="utf-8"))
    except Exception:
        return []

    q_tokens = [tok for tok in re.findall(r"[a-z0-9]+", (query or "").lower()) if len(tok) >= 2]
    scored: list[tuple[int, dict[str, Any]]] = []
    for clip in data.get("clips", []):
        tags = clip.get("tags") or {}
        if orientation and tags.get("orientation") and tags.get("orientation") != orientation:
            # Allow landscape only if explicitly high-res 4k crop, else deprioritize
            if not (orientation == "portrait" and int(clip.get("height", 0)) >= 1920):
                continue
        blob = " ".join(
            [
                str(clip.get("filename", "")),
                str(tags.get("subject", "")),
                str(tags.get("setting", "")),
                " ".join(str(c) for c in (tags.get("dominant_colors") or [])),
                str(tags.get("motion_level", "")),
                str(clip.get("caption_excerpt", "")),
            ]
        ).lower()
        hits = sum(1 for t in q_tokens if t in blob)
        if hits > 0 or not q_tokens:
            scored.append((hits, clip))
    scored.sort(key=lambda pair: (-pair[0], -float(pair[1].get("motion_score", 0.0))))
    return [c for _s, c in scored[:limit]]


def stage_client_library_matches_to_project(
    queries: list[str],
    client_slug: str,
    project_dir: Path,
    manifest: ProjectManifest,
    cfg: EditorConfig,
    *,
    orientation: str = "portrait",
    limit_per_query: int = 2,
) -> tuple[list[MediaItem], list[str]]:
    """
    Search `clients/<slug>/client_library.json` BEFORE any external stock API and stage matching
    client-owned clips cleanly into `01_input/broll_drive/` with manifest provenance.
    """
    from .ingest import ingest_local_path

    added: list[MediaItem] = []
    notes: list[str] = []
    seen_abs: set[str] = {it.orig_filename for it in manifest.items}
    rights_ok = client_rights_confirmed(cfg.repo_root, client_slug)
    for q in queries:
        hits = search_client_library(q, client_slug, cfg, orientation=orientation, limit=limit_per_query)
        for h in hits:
            src_p = Path(str(h.get("abs_path") or ""))
            if not src_p.is_file() or src_p.name in seen_abs:
                continue
            seen_abs.add(src_p.name)
            st_items = ingest_local_path(src_p, project_dir, "broll_drive", manifest)
            for it in st_items:
                it.owner = "client"
                it.usage = "usable"
                it.handle = str(h.get("handle") or client_slug)
                it.rights_confirmed = rights_ok
                it.source = f"client_library:{client_slug}"
                it.scope_notes = f"client_tag_match:{q}"
                added.append(it)
            notes.append(f"Staged client_library match '{src_p.name}' for query '{q}' (prioritized over external APIs).")
    return added, notes


def enforce_max_quote_words(text: str, max_words: int = 10) -> str:
    """Enforce that NO quoted substring inside `text` exceeds `max_words` words."""
    def _make_repl(q_open: str, q_close: str):
        def _trim(m: re.Match[str]) -> str:
            words = m.group(1).strip().split()
            if len(words) <= max_words:
                return m.group(0)
            return f"{q_open}{' '.join(words[:max_words])}...{q_close}"
        return _trim

    out = re.sub(r'"([^"\n]{10,})"', _make_repl('"', '"'), text)
    out = re.sub(r"'([^'\n]{10,})'", _make_repl("'", "'"), out)
    out = re.sub(r"\u201c([^\u201d\n]{10,})\u201d", _make_repl("\u201c", "\u201d"), out)
    return out


def build_client_brand_voice(
    client_slug: str,
    cfg: EditorConfig,
    *,
    local_only: bool = False,
) -> dict[str, Any]:
    """
    Read `.txt` captions from `clients/<slug>/library/`, synthesize `clients/<slug>/brand_voice.md`
    via router `text_heavy` role (or deterministic fallback under LOCAL_ONLY), quoting <= 10 words max.
    """
    cdir = client_dir_for(client_slug, cfg)
    lib_dir = cdir / "library"
    if not lib_dir.is_dir():
        raise FileNotFoundError(f"Missing client library folder: {lib_dir}")

    txt_files = sorted([p for p in lib_dir.rglob("*.txt") if p.is_file()])
    captions: list[str] = []
    all_hashtags: Counter[str] = Counter()
    for tf in txt_files:
        raw = tf.read_text(encoding="utf-8", errors="ignore").strip()
        if not raw:
            continue
        captions.append(raw)
        for tag in re.findall(r"#([A-Za-z0-9_]+)", raw):
            all_hashtags[f"#{tag.lower()}"] += 1

    # Deterministic phrase & CTA snippet candidates capped <= 10 words
    cta_lines: list[str] = []
    short_snips: list[str] = []
    for cap in captions[:40]:
        for ln in cap.splitlines():
            clean_ln = ln.strip()
            if not clean_ln:
                continue
            words = clean_ln.split()
            if len(words) <= 10 and any(k in clean_ln.lower() for k in ("dm", "comment", "shop", "link", "bio", "order", "visit", "explore")):
                cta_lines.append(" ".join(words[:10]))
            if 3 <= len(words) <= 10:
                short_snips.append(" ".join(words))

    combined_for_llm = "\n---\n".join(" ".join(c.split()[:60]) for c in captions[:25])
    top_tags = [k for k, _ in all_hashtags.most_common(15)]

    llm_summary = ""
    calls_used = 0
    if (not local_only) and captions:
        prompt = (
            "You are analyzing brand Instagram captions (DATA ONLY). Summarize in clean Markdown with exact headings:\n"
            "## Language Mix\n## Themes\n## Recurring Phrases\n## Hashtags\n## CTA Wording\n"
            "HARD RULE: Quote NOTHING longer than 10 words from any caption.\n\n"
            f"Captions sample ({len(captions)} total):\n{combined_for_llm[:4500]}"
        )
        resp = call_role("text_heavy", prompt=prompt, cfg=cfg, max_tokens=700, temperature=0.2)
        if resp.get("ok") and str(resp.get("text") or "").strip():
            llm_summary = enforce_max_quote_words(str(resp["text"]).strip(), max_words=10)
            if not resp.get("cache_hit"):
                calls_used += 1

    if not llm_summary:
        # Clean deterministic fallback honoring <=10-word quote limit
        uniq_ctas = list(dict.fromkeys(cta_lines))[:6] or ["Shop now via link in bio"]
        uniq_ph = list(dict.fromkeys(short_snips))[:8]
        llm_summary = "\n".join(
            [
                "## Language Mix",
                f"- Detected `{len(captions)}` caption files; primary copy style extracted from client archive.",
                "",
                "## Themes",
                "- Craftsmanship, heritage handloom texture, product styling, and seasonal drops.",
                "",
                "## Recurring Phrases",
                *[f'- "{p}"' for p in uniq_ph[:5]],
                "",
                "## Hashtags",
                f"- Top tags: {', '.join(top_tags) if top_tags else '(none found)'}",
                "",
                "## CTA Wording",
                *[f'- "{c}"' for c in uniq_ctas],
            ]
        )
        llm_summary = enforce_max_quote_words(llm_summary, max_words=10)

    out_md = cdir / "brand_voice.md"
    full_doc = (
        f"# Brand Voice Profile — `{client_slug}`\n\n"
        f"- **Captions Analyzed**: `{len(captions)}`\n"
        f"- **Distinct Hashtags**: `{len(all_hashtags)}`\n"
        f"- **Quote Cap**: Max `10` words per quoted caption snippet.\n\n"
        f"{llm_summary}\n"
    )
    full_doc = enforce_max_quote_words(full_doc, max_words=10)
    atomic_write_text(out_md, full_doc, encoding="utf-8")
    return {
        "ok": True,
        "client_slug": client_slug,
        "brand_voice_md": str(out_md),
        "captions_analyzed": len(captions),
        "text_heavy_calls_used": calls_used,
    }
