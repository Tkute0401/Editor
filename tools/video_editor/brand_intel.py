"""Client Instagram brand-voice extraction & competitor Reel benchmarking (00_reference quarantined)."""

from __future__ import annotations

import ipaddress
import json
import re
import socket
from collections import Counter
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

import cv2
import numpy as np

from .audio_analysis import detect_audio_beats_and_onsets
from .config import EditorConfig, atomic_write_text, find_binary, run_subprocess
from .ingest import ingest_local_path
from .media_analyzer import probe_media_item
from .motion_analyzer import analyze_video_motion
from .schemas import MediaCategory, MediaItem, ProjectManifest, TranscriptSegment
from .transcribe import transcribe_project_speech

_HINGLISH_MARKERS = frozenset(
    {
        "hai",
        "hain",
        "bhai",
        "karo",
        "karna",
        "karte",
        "dekho",
        "yeh",
        "woh",
        "mein",
        "mai",
        "toh",
        "samjhe",
        "samjho",
        "nahi",
        "kya",
        "kaise",
        "kyunki",
        "aur",
        "agar",
        "lekin",
        "apna",
        "apne",
        "bahut",
        "sabse",
        "paisa",
        "kaam",
    }
)

_CTA_KEYWORDS = ("follow", "save", "share", "comment", "dm", "link in bio", "subscribe", "next video", "next reel")


def _normalize_ig_target(target: str) -> str:
    """Convert an Instagram @handle into its public reels URL or validate public http(s) URL safely."""
    raw = target.strip()
    if raw.startswith("@") or re.fullmatch(r"[A-Za-z0-9_.]{1,30}", raw):
        handle = raw.lstrip("@")
        return f"https://www.instagram.com/{handle}/reels/"

    parsed = urlparse(raw)
    if parsed.scheme.lower() not in {"http", "https"} or not parsed.netloc:
        raise ValueError(f"Unsupported Instagram target or URL: {target}")
    host = (parsed.hostname or "").lower()
    if host in {"localhost", "127.0.0.1", "0.0.0.0", "::1"} or host.endswith(".local"):
        raise ValueError(f"Private/local host blocked: {host}")
    try:
        for res in socket.getaddrinfo(host, None):
            ip_str = res[4][0].split("%", 1)[0]
            ip = ipaddress.ip_address(ip_str)
            if ip.is_private or ip.is_loopback or ip.is_link_local or ip.is_reserved or ip.is_multicast:
                raise ValueError(f"Non-public IP blocked: {ip_str}")
    except socket.gaierror:
        pass  # Safe fallback: non-fatal optional probe/cache/cleanup error
    return raw


def load_instagram_export_posts(export_path: Path) -> list[dict[str, Any]]:
    """
    Parse official Meta/Instagram Data Export JSON (`posts_1.json` / `reels.json`) or custom metadata list.
    Returns normalized list of `{title, caption, timestamp, uri}` dicts.
    """
    if not export_path.exists():
        return []
    raw_data = json.loads(export_path.read_text(encoding="utf-8"))
    if isinstance(raw_data, dict):
        # Support Meta export wrappers such as `{"ig_reels_media": [...]}` or `{"posts": [...]}`
        candidates: list[Any] = []
        for val in raw_data.values():
            if isinstance(val, list):
                candidates.extend(val)
        records = candidates
    elif isinstance(raw_data, list):
        records = raw_data
    else:
        return []

    out: list[dict[str, Any]] = []
    for entry in records:
        if not isinstance(entry, dict):
            continue
        media_list = entry.get("media") if isinstance(entry.get("media"), list) else [entry]
        top_title = str(entry.get("title") or entry.get("caption") or entry.get("description") or "").strip()
        for m in media_list:
            if not isinstance(m, dict):
                continue
            cap = str(m.get("title") or m.get("caption") or m.get("description") or top_title).strip()
            out.append(
                {
                    "title": cap[:120],
                    "caption": cap,
                    "timestamp": m.get("creation_timestamp") or entry.get("creation_timestamp") or m.get("timestamp"),
                    "uri": str(m.get("uri") or m.get("url") or ""),
                    "likes": int(m.get("like_count") or entry.get("like_count") or 0),
                    "comments": int(m.get("comment_count") or entry.get("comment_count") or 0),
                    "views": int(m.get("view_count") or entry.get("view_count") or 0),
                }
            )
    return out


def fetch_instagram_posts(
    target: str,
    stage_dir: Path,
    cfg: EditorConfig,
    *,
    max_posts: int = 8,
) -> tuple[list[Path], list[dict[str, Any]], list[str]]:
    """
    Download public Instagram Reels/posts via yt-dlp OR collect local folder/file media + `.info.json` captions.
    Respects login/rate-limit gates cleanly without bypassing auth or anti-bot checks.
    """
    stage_dir.mkdir(parents=True, exist_ok=True)
    notes: list[str] = []
    meta_records: list[dict[str, Any]] = []
    p = Path(target)
    if p.exists():
        files = [p] if p.is_file() else sorted(x for x in p.rglob("*") if x.is_file())
        media_files: list[Path] = []
        for f in files:
            if f.suffix.lower() in {".json"}:
                meta_records.extend(load_instagram_export_posts(f))
            elif f.suffix.lower() in {".txt"}:
                txt = f.read_text(encoding="utf-8", errors="ignore").strip()
                if txt:
                    meta_records.append({"title": txt[:100], "caption": txt, "uri": f.name, "likes": 0, "comments": 0, "views": 0})
            else:
                media_files.append(f)
        return media_files[: max_posts * 2], meta_records, notes

    safe_url = _normalize_ig_target(target)
    ytdlp = find_binary("yt-dlp", extra_dirs=[cfg.tools_cache_bin]) or find_binary("yt-dlp")
    cmd_base = [str(ytdlp)] if ytdlp else ["python", "-m", "yt_dlp"]
    out_tpl = str(stage_dir / "post_%(id)s.%(ext)s")
    cmd = cmd_base + [
        "--no-warnings",
        "--ignore-errors",
        "--playlist-end",
        str(max_posts),
        "--max-filesize",
        "250M",
        "--write-info-json",
        "-f",
        "bv*[height<=1080]+ba/b[height<=1080]/b",
        "--merge-output-format",
        "mp4",
        "-o",
        out_tpl,
        safe_url,
    ]
    res = run_subprocess(cmd, timeout_sec=180, cfg=cfg)
    stderr_low = (res.stderr or "").lower()
    if any(tok in stderr_low for tok in ("login required", "cookies", "rate-limit", "challenge", "429")):
        notes.append(
            f"Instagram public fetch gated for '{target}'. Export/download posts locally and re-run with --brand-dir / --competitor-dir."
        )

    for info_file in sorted(stage_dir.glob("*.info.json")):
        try:
            data = json.loads(info_file.read_text(encoding="utf-8"))
            cap = str(data.get("description") or data.get("title") or "").strip()
            meta_records.append(
                {
                    "title": str(data.get("title") or cap[:80]),
                    "caption": cap,
                    "timestamp": data.get("timestamp"),
                    "uri": str(data.get("webpage_url") or safe_url),
                    "likes": int(data.get("like_count") or 0),
                    "comments": int(data.get("comment_count") or 0),
                    "views": int(data.get("view_count") or 0),
                }
            )
        except Exception:
            pass  # Safe fallback: non-fatal optional probe/cache/cleanup error

    media_files = sorted(
        f
        for f in stage_dir.iterdir()
        if f.is_file() and f.suffix.lower() in {".mp4", ".mov", ".webm", ".mkv", ".jpg", ".jpeg", ".png", ".webp"}
    )
    return media_files, meta_records, notes


def extract_visual_palette(media_paths: list[Path], *, top_k: int = 5) -> dict[str, Any]:
    """Sample frames/images cleanly to extract dominant brand hex palette and overall contrast vibe."""
    samples: list[np.ndarray] = []
    for mp in media_paths[:8]:
        if not mp.exists():
            continue
        if mp.suffix.lower() in {".jpg", ".jpeg", ".png", ".webp"}:
            img = cv2.imread(str(mp))
            if img is not None:
                samples.append(cv2.resize(img, (96, 96), interpolation=cv2.INTER_AREA))
        else:
            cap = cv2.VideoCapture(str(mp))
            if cap.isOpened():
                total = int(cap.get(cv2.CAP_PROP_FRAME_COUNT) or 0)
                picks = [0, max(1, total // 3), max(2, (2 * total) // 3)] if total > 5 else [0]
                for idx in picks:
                    cap.set(cv2.CAP_PROP_POS_FRAMES, idx)
                    ok, frame = cap.read()
                    if ok:
                        samples.append(cv2.resize(frame, (96, 96), interpolation=cv2.INTER_AREA))
                cap.release()

    if not samples:
        return {"palette_hex": ["#0F172A", "#00E5FF", "#FAF6ED"], "accent_hex": "#00E5FF", "visual_vibe": "dark_tech"}

    stacked = np.concatenate([s.reshape(-1, 3) for s in samples], axis=0).astype(np.float32)
    # Quantize BGR colors into 24-level buckets for crisp deterministic clustering
    quant = (np.round(stacked / 24.0) * 24.0).clip(0, 255).astype(np.uint8)
    packed = (quant[:, 2].astype(np.int32) << 16) | (quant[:, 1].astype(np.int32) << 8) | quant[:, 0].astype(np.int32)
    vals, counts = np.unique(packed, return_counts=True)
    order = np.argsort(counts)[::-1]

    palette: list[str] = []
    best_accent = "#00E5FF"
    best_sat = -1.0
    lumas: list[float] = []
    for idx in order[:20]:
        code = int(vals[idx])
        r, g, b = (code >> 16) & 255, (code >> 8) & 255, code & 255
        luma = 0.299 * r + 0.587 * g + 0.114 * b
        lumas.append(luma)
        mx, mn = max(r, g, b), min(r, g, b)
        sat = (mx - mn) / float(max(1, mx))
        hex_code = f"#{r:02X}{g:02X}{b:02X}"
        if len(palette) < top_k and (mx > 18 or mn < 240):
            palette.append(hex_code)
        if sat > best_sat and 50 < luma < 235 and sat > 0.25:
            best_sat = sat
            best_accent = hex_code

    mean_luma = float(np.mean(lumas)) if lumas else 110.0
    vibe = "warm_editorial" if mean_luma >= 150.0 else ("dark_tech" if mean_luma <= 105.0 else "balanced_creator")
    return {
        "palette_hex": palette or ["#0F172A", "#00E5FF"],
        "accent_hex": best_accent,
        "visual_vibe": vibe,
    }


def analyze_speech_and_copy_style(
    posts_meta: list[dict[str, Any]],
    transcripts: list[TranscriptSegment],
    items_by_id: dict[str, MediaItem],
) -> dict[str, Any]:
    """Analyze spoken lexicon, WPM cadence, Hinglish vs English blend, hooks, CTAs, and hashtags."""
    spoken_texts = [s.text.strip() for s in transcripts if s.text.strip()]
    caption_texts = [str(m.get("caption") or "").strip() for m in posts_meta if m.get("caption")]

    total_words = sum(len(s.words) if s.words else len(s.text.split()) for s in transcripts)
    clip_ids = {s.clip_id for s in transcripts}
    total_dur = sum(items_by_id[cid].duration_sec for cid in clip_ids if cid in items_by_id and items_by_id[cid].duration_sec > 0)
    if total_dur <= 0.5 and transcripts:
        total_dur = max(1.0, max(s.end for s in transcripts))
    wpm = round((total_words / max(1.0, total_dur)) * 60.0, 1) if total_words > 0 else 0.0

    all_tokens = re.findall(r"[a-zA-Z0-9']+", " ".join(spoken_texts + caption_texts).lower())
    hinglish_hits = sum(1 for tok in all_tokens if tok in _HINGLISH_MARKERS)
    hinglish_ratio = round(hinglish_hits / max(1, len(all_tokens)), 4)
    language_style = "hinglish_conversational" if hinglish_ratio >= 0.03 else "english_clear"

    # First-segment hooks per clip
    first_by_clip: dict[str, str] = {}
    for seg in sorted(transcripts, key=lambda x: (x.clip_id, x.start)):
        if seg.clip_id not in first_by_clip and seg.text.strip():
            first_by_clip[seg.clip_id] = seg.text.strip()
    hook_samples = list(first_by_clip.values())[:6]
    if not hook_samples:
        hook_samples = [c.splitlines()[0][:110] for c in caption_texts if c][:5]

    combined_lower = "\n".join(spoken_texts + caption_texts).lower()
    cta_hits = [kw for kw in _CTA_KEYWORDS if kw in combined_lower]
    hashtags = Counter(re.findall(r"#[A-Za-z0-9_]+", " ".join(caption_texts)))

    tone_traits: list[str] = []
    if wpm >= 145:
        tone_traits.append("fast_high_energy")
    elif wpm > 0:
        tone_traits.append("measured_authentic_storytelling")
    if hinglish_ratio >= 0.03:
        tone_traits.append("relatable_indian_hinglish")
    if "?" in " ".join(hook_samples) or any(w in combined_lower for w in ("why ", "how ", "stop ", "mistake", "problem")):
        tone_traits.append("curiosity_problem_solver")
    if any(w in combined_lower for w in ("build", "code", "project", "ship", "grow", "startup")):
        tone_traits.append("builder_founder_transparent")

    avg_cap_words = round(sum(len(c.split()) for c in caption_texts) / max(1, len(caption_texts)), 1) if caption_texts else 0.0
    return {
        "words_per_min": wpm,
        "hinglish_ratio": hinglish_ratio,
        "language_style": language_style,
        "tone_traits": tone_traits or ["authentic_creator"],
        "hook_samples": hook_samples,
        "cta_signals": cta_hits,
        "top_hashtags": [h for h, _ in hashtags.most_common(10)],
        "avg_caption_words": avg_cap_words,
    }


def _collect_video_metrics(
    items: list[MediaItem],
    project_dir: Path,
    cfg: EditorConfig,
) -> tuple[float, float, float, int]:
    """Compute average cut interval, optical motion score, estimated BPM, and overlay event count."""
    cut_intervals: list[float] = []
    motion_scores: list[float] = []
    bpms: list[float] = []
    overlay_events = 0

    for it in items:
        abs_p = project_dir / it.relative_path
        if not abs_p.exists() or it.media_kind != "video":
            continue
        m_data = analyze_video_motion(abs_p, sample_fps=8.0, max_sec=60.0)
        it.motion_score = float(m_data.get("motion_score") or 0.0)
        motion_scores.append(it.motion_score)
        cut_intervals.append(float(m_data.get("avg_cut_interval_sec") or it.duration_sec or 3.0))
        overlay_events += len(m_data.get("layer_events") or [])
        if it.has_audio:
            beats = detect_audio_beats_and_onsets(abs_p, cfg, max_sec=45.0)
            if beats.get("estimated_bpm"):
                bpms.append(float(beats["estimated_bpm"]))

    avg_cut = round(float(np.mean(cut_intervals)), 2) if cut_intervals else 2.5
    avg_mot = round(float(np.mean(motion_scores)), 3) if motion_scores else 0.0
    avg_bpm = round(float(np.mean(bpms)), 1) if bpms else 120.0
    return avg_cut, avg_mot, avg_bpm, overlay_events


def build_brand_voice_profile(
    project_dir: Path,
    client_handle: str,
    brand_items: list[MediaItem],
    brand_meta: list[dict[str, Any]],
    brand_transcripts: list[TranscriptSegment],
    cfg: EditorConfig,
    *,
    items_by_id: dict[str, MediaItem] | None = None,
) -> dict[str, Any]:
    """Synthesize client brand DNA -> `02_index/brand_voice_profile.json`."""
    idx_map = items_by_id or {it.clip_id: it for it in brand_items}
    media_paths = [project_dir / it.relative_path for it in brand_items if (project_dir / it.relative_path).exists()]
    palette = extract_visual_palette(media_paths)
    copy_style = analyze_speech_and_copy_style(brand_meta, brand_transcripts, idx_map)
    avg_cut, avg_mot, avg_bpm, overlay_cnt = _collect_video_metrics(brand_items, project_dir, cfg)

    vibe = palette["visual_vibe"]
    recommended_grade = "warm_film" if vibe == "warm_editorial" else "clean_creator"
    recommended_captions = "editorial_box" if vibe == "warm_editorial" else "clean_minimal"
    never_do = [
        "Never replace genuine builder/product shots with unrelated foreign stock footage.",
        "Never leave pre-burned subtitles colliding under unanchored bottom text.",
        f"Preserve client voice cadence ({copy_style['language_style']}, ~{copy_style['words_per_min'] or 130} WPM) without robotic buzzwords.",
    ]

    profile = {
        "client_handle": client_handle or "client",
        "analyzed_posts_count": max(len(brand_items), len(brand_meta)),
        "visual_system": palette,
        "copy_and_speech": copy_style,
        "pacing_and_motion": {
            "avg_cut_interval_sec": avg_cut,
            "avg_motion_score": avg_mot,
            "avg_audio_bpm": avg_bpm,
            "detected_overlay_events": overlay_cnt,
        },
        "recommended_blueprint_defaults": {
            "accent_color": palette["accent_hex"],
            "cam_grade": recommended_grade,
            "caption_style": recommended_captions,
            "target_bpm_range": [max(80, int(avg_bpm - 15)), min(170, int(avg_bpm + 15))],
        },
        "never_do_guardrails": never_do,
    }
    atomic_write_text(project_dir / "02_index" / "brand_voice_profile.json", json.dumps(profile, indent=2))
    return profile


def build_competitor_gap_report(
    project_dir: Path,
    brand_profile: dict[str, Any],
    competitor_items: list[MediaItem],
    comp_meta: list[dict[str, Any]],
    comp_transcripts: list[TranscriptSegment],
    cfg: EditorConfig,
    *,
    items_by_id: dict[str, MediaItem] | None = None,
) -> dict[str, Any]:
    """Compare competitor Reel pacing/hooks/visuals against the client profile -> `02_index/competitor_gap_report.json`."""
    idx_map = items_by_id or {it.clip_id: it for it in competitor_items}
    media_paths = [project_dir / it.relative_path for it in competitor_items if (project_dir / it.relative_path).exists()]
    comp_palette = extract_visual_palette(media_paths)
    comp_copy = analyze_speech_and_copy_style(comp_meta, comp_transcripts, idx_map)
    comp_cut, comp_mot, comp_bpm, comp_overlays = _collect_video_metrics(competitor_items, project_dir, cfg)

    brand_cut = float(brand_profile.get("pacing_and_motion", {}).get("avg_cut_interval_sec") or 3.5)
    brand_mot = float(brand_profile.get("pacing_and_motion", {}).get("avg_motion_score") or 1.5)
    brand_wpm = float(brand_profile.get("copy_and_speech", {}).get("words_per_min") or 125.0)

    pacing_delta = round(brand_cut - comp_cut, 2)
    motion_delta = round(comp_mot - brand_mot, 3)
    diff_rules: list[str] = []
    if pacing_delta > 0.6:
        diff_rules.append(
            f"Tighten cut/pattern-interrupt rhythm from {brand_cut:.1f}s toward competitor pace (~{comp_cut:.1f}s) using fullscreen Remotion collages & tilted cutouts."
        )
    if motion_delta > 0.4:
        diff_rules.append(
            f"Boost visual velocity (competitors average motion_score {comp_mot:.2f} vs client {brand_mot:.2f}) via animated word reveals, zoom_punch, and motion GIFs."
        )
    if comp_copy["hook_samples"]:
        diff_rules.append("Model opening 0-3s curiosity gap after winning competitor hook cadence while staying authentic to the client's voice.")
    if not diff_rules:
        diff_rules.append("Maintain client's strong native pacing while differentiating with bespoke Remotion motion scenes & dynamic audio drops.")

    report = {
        "analyzed_competitors_count": max(len(competitor_items), len(comp_meta)),
        "competitor_benchmarks": {
            "avg_cut_interval_sec": comp_cut,
            "avg_motion_score": comp_mot,
            "avg_audio_bpm": comp_bpm,
            "detected_overlay_events": comp_overlays,
            "words_per_min": comp_copy["words_per_min"],
            "palette": comp_palette,
            "top_hooks": comp_copy["hook_samples"],
            "cta_signals": comp_copy["cta_signals"],
        },
        "gaps_vs_client": {
            "pacing_delta_sec": pacing_delta,
            "motion_delta": motion_delta,
            "wpm_delta": round(comp_copy["words_per_min"] - brand_wpm, 1),
        },
        "differentiation_rules": diff_rules,
    }
    atomic_write_text(project_dir / "02_index" / "competitor_gap_report.json", json.dumps(report, indent=2))
    return report


def run_brand_and_competitor_audit(
    project_dir: Path,
    manifest: ProjectManifest,
    cfg: EditorConfig,
    *,
    client_handle: str = "",
    brand_sources: list[str] | None = None,
    brand_export_paths: list[Path] | None = None,
    competitor_sources: list[str] | None = None,
    max_per_source: int = 6,
    transcribe: bool = True,
) -> dict[str, Any]:
    """
    End-to-end client IG + competitor intelligence pipeline:
    1. Ingest client & competitor posts strictly into quarantined `00_reference/brand/` & `00_reference/competitor/`
    2. Probe metadata, extract visual palette, transcribe speech (optional), measure motion & BPM
    3. Write `02_index/brand_voice_profile.json`, `02_index/competitor_gap_report.json`, and `02_index/brand_audit_summary.md`
    """
    brand_meta: list[dict[str, Any]] = []
    comp_meta: list[dict[str, Any]] = []
    notes: list[str] = []

    for exp in brand_export_paths or []:
        brand_meta.extend(load_instagram_export_posts(exp))

    def _ingest_bucket(sources: list[str], category: MediaCategory, meta_bucket: list[dict[str, Any]]) -> list[MediaItem]:
        added_items: list[MediaItem] = []
        stage = cfg.temp_root / f"ig_{manifest.project_slug}_{category}"
        for idx, src in enumerate(sources):
            sub_stage = stage / f"src_{idx}"
            files, meta, src_notes = fetch_instagram_posts(src, sub_stage, cfg, max_posts=max_per_source)
            meta_bucket.extend(meta)
            notes.extend(src_notes)
            for f in files:
                added_items.extend(ingest_local_path(f, project_dir, category, manifest))
        for it in added_items:
            probe_media_item(it, project_dir, cfg)
        return added_items

    new_brand = _ingest_bucket(brand_sources or [], "brand", brand_meta)
    new_comp = _ingest_bucket(competitor_sources or [], "competitor", comp_meta)

    brand_items = [it for it in manifest.items if it.category == "brand"] or new_brand
    comp_items = [it for it in manifest.items if it.category == "competitor"] or new_comp

    brand_tx: list[TranscriptSegment] = []
    comp_tx: list[TranscriptSegment] = []
    if transcribe and brand_items:
        brand_tx = transcribe_project_speech(manifest, project_dir, cfg, categories=("brand",), write_transcript=False)
    if transcribe and comp_items:
        comp_tx = transcribe_project_speech(manifest, project_dir, cfg, categories=("competitor",), write_transcript=False)

    by_id = manifest.by_id()
    brand_profile = build_brand_voice_profile(
        project_dir, client_handle, brand_items, brand_meta, brand_tx, cfg, items_by_id=by_id
    )
    comp_report = build_competitor_gap_report(
        project_dir, brand_profile, comp_items, comp_meta, comp_tx, cfg, items_by_id=by_id
    )

    summary_lines = [
        f"# Client Brand & Competitor Intelligence: `{brand_profile['client_handle']}`",
        f"- **Brand Posts Analyzed:** {brand_profile['analyzed_posts_count']} | **Competitor Posts Analyzed:** {comp_report['analyzed_competitors_count']}",
        f"- **Visual Palette:** {', '.join(brand_profile['visual_system']['palette_hex'])} (Recommended Accent: `{brand_profile['recommended_blueprint_defaults']['accent_color']}`, Grade: `{brand_profile['recommended_blueprint_defaults']['cam_grade']}`)",
        f"- **Brand Voice:** `{brand_profile['copy_and_speech']['language_style']}` @ `{brand_profile['copy_and_speech']['words_per_min']}` WPM | Traits: {', '.join(brand_profile['copy_and_speech']['tone_traits'])}",
        f"- **Pacing Benchmark:** Client `{brand_profile['pacing_and_motion']['avg_cut_interval_sec']}s` avg shot vs Competitor `{comp_report['competitor_benchmarks']['avg_cut_interval_sec']}s`",
        "",
        "## Competitor Differentiation Strategy",
        *[f"- {r}" for r in comp_report["differentiation_rules"]],
        "",
        "## Brand Guardrails",
        *[f"- {g}" for g in brand_profile["never_do_guardrails"]],
    ]
    if notes:
        summary_lines.extend(["", "## Notes", *[f"- {n}" for n in notes]])

    atomic_write_text(project_dir / "02_index" / "brand_audit_summary.md", "\n".join(summary_lines))
    return {
        "brand_voice_profile": brand_profile,
        "competitor_gap_report": comp_report,
        "notes": notes,
        "summary_path": "02_index/brand_audit_summary.md",
    }
