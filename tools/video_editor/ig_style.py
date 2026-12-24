"""Instagram Editing Style & Audio Analyzer from a profile URL/handle, reel URL, or local reference folder."""

from __future__ import annotations

import datetime as dt
import json
import re
import statistics
from pathlib import Path
from typing import Any

from .audio_analysis import detect_audio_beats_and_onsets
from .config import EditorConfig, atomic_write_text
from .ig_fetch import fetch_ig_post, fetch_ig_profile, parse_shortcode
from .ref_analysis import (
    _detect_scene_cuts,
    _measure_loudness,
    _probe_video,
    _read_metrics_row,
    analyze_reference_reel,
)


def parse_ig_target(url_or_handle: str) -> tuple[str, str]:
    """Classify input as `('reel', shortcode_or_url)` or `('profile', handle)`."""
    raw = (url_or_handle or "").strip()
    if not raw:
        raise ValueError("Empty Instagram URL or handle.")
    if re.search(r"instagram\.com/(?:[^/]+/)?(?:reel|reels|p|tv)/", raw, re.I):
        return "reel", parse_shortcode(raw)
    m_prof = re.search(r"instagram\.com/([A-Za-z0-9_.]+)/?(?:\?.*)?$", raw, re.I)
    if m_prof and m_prof.group(1).lower() not in {"reel", "reels", "p", "tv", "explore", "stories"}:
        return "profile", m_prof.group(1)
    if raw.startswith("@"):
        return "profile", raw.lstrip("@").strip("/")
    if re.fullmatch(r"[A-Za-z0-9_-]{5,32}", raw) and any(ch.isdigit() for ch in raw):
        return "reel", raw
    return "profile", raw.lstrip("@").strip("/")


def _sample_color_fingerprint(mp4_path: Path, sample_count: int = 8) -> dict[str, Any]:
    """Measure brightness, saturation, contrast, and warm-vs-cool balance across sampled frames."""
    import cv2
    import numpy as np

    cap = cv2.VideoCapture(str(mp4_path))
    if not cap.isOpened():
        return {"mean_luma": 0.0, "mean_sat": 0.0, "warmth_rb": 0.0, "contrast_std": 0.0, "grade_guess": "unknown"}
    tot = max(1, int(cap.get(cv2.CAP_PROP_FRAME_COUNT) or 1))
    indices = sorted({min(tot - 1, int(tot * (i + 0.5) / max(1, sample_count))) for i in range(sample_count)})
    lumas: list[float] = []
    sats: list[float] = []
    warmths: list[float] = []
    contrasts: list[float] = []
    for idx in indices:
        cap.set(cv2.CAP_PROP_POS_FRAMES, idx)
        ok, fr = cap.read()
        if not ok or fr is None:
            continue
        hsv = cv2.cvtColor(fr, cv2.COLOR_BGR2HSV)
        gray = cv2.cvtColor(fr, cv2.COLOR_BGR2GRAY)
        lumas.append(float(np.mean(gray)))
        contrasts.append(float(np.std(gray)))
        sats.append(float(np.mean(hsv[..., 1])))
        # BGR channel order: R - B measures warm vs cool cast
        warmths.append(float(np.mean(fr[..., 2].astype(np.float32) - fr[..., 0].astype(np.float32))))
    cap.release()
    if not lumas:
        return {"mean_luma": 0.0, "mean_sat": 0.0, "warmth_rb": 0.0, "contrast_std": 0.0, "grade_guess": "unknown"}

    m_luma = round(statistics.mean(lumas), 1)
    m_sat = round(statistics.mean(sats), 1)
    m_warm = round(statistics.mean(warmths), 1)
    m_con = round(statistics.mean(contrasts), 1)

    if m_luma < 95 and m_con > 45:
        grade = "moody_contrast"
    elif m_warm > 12.0 and m_sat > 65.0:
        grade = "warm_film"
    elif m_warm < -8.0:
        grade = "cool_editorial"
    elif m_sat < 55.0:
        grade = "desaturated_film"
    else:
        grade = "clean_creator"
    return {
        "mean_luma": m_luma,
        "mean_sat": m_sat,
        "warmth_rb": m_warm,
        "contrast_std": m_con,
        "grade_guess": grade,
    }


def _extract_audio_profile(folder: Path, cfg: EditorConfig) -> dict[str, Any]:
    """Extract BPM, beat count, and Instagram audio metadata if present."""
    wav_path = folder / "audio_16k.wav"
    bpm = 0.0
    beat_count = 0
    if wav_path.is_file() and wav_path.stat().st_size > 1000:
        beats = detect_audio_beats_and_onsets(wav_path, cfg)
        beat_times = [float(b) for b in (beats.get("beat_grid_sec") or [])]
        beat_count = len(beat_times)
        bpm = round(float(beats.get("estimated_bpm") or 0.0), 1)

    audio_title = "NOT AVAILABLE"
    for jp in sorted(folder.glob("*.json")):
        if jp.name == "ig_manifest.json":
            continue
        try:
            raw = json.loads(jp.read_text(encoding="utf-8", errors="ignore"))
            node = raw.get("node", raw) if isinstance(raw, dict) else {}
            clips_meta = node.get("clips_music_attribution_info") or node.get("music_metadata") or {}
            if isinstance(clips_meta, dict) and (clips_meta.get("song_name") or clips_meta.get("artist_name")):
                audio_title = f"{clips_meta.get('song_name', 'Unknown')} — {clips_meta.get('artist_name', 'Unknown')}"
                break
        except (OSError, json.JSONDecodeError, ValueError):
            pass  # Optional IG audio attribution metadata missing or invalid
    return {"bpm_est": bpm, "beat_count": beat_count, "audio_attribution": audio_title}


def classify_post_intent(caption: str, transcript: str, cta_mechanism: str) -> str:
    """Classify the primary strategic intent of an Instagram reel/post from caption, transcript, and CTA."""
    blob = f"{caption}\n{transcript}".lower()
    if cta_mechanism in {"comment_keyword", "dm_keyword"} or re.search(r"\b(comment|dm me|send you)\b", blob):
        return "lead_magnet_dm_cta"
    if any(k in blob for k in ("mistake", "stop doing", "nobody tells you", "myth", "lie", "wrong")):
        return "contrarian_hook"
    if any(k in blob for k in ("step", "how to", "tutorial", "guide", "framework", "prompt", "tool")):
        return "educational_breakdown"
    if any(k in blob for k in ("this is my setup", "my setup", "behind the scenes", "working on it", "my desk", "my workspace")):
        return "behind_the_scenes"
    if any(k in blob for k in ("every day", "everyday", "day in the life", "daily", "routine", "growth opportunities")):
        return "day_in_the_life"
    if any(k in blob for k in ("client", "case study", "results", "revenue", "views", "proof", "analyzed", "solutions", "projects")):
        return "authority_proof"
    if any(k in blob for k in ("story", "journey", "when i", "years ago", "started")):
        return "storytelling_case_study"
    if cta_mechanism in {"link_in_bio", "click_below"} or any(k in blob for k in ("join", "masterclass", "enroll", "link in bio")):
        return "product_offer"
    return "general_creator"


def analyze_reel_style(
    folder: Path,
    cfg: EditorConfig,
    *,
    local_only: bool = True,
    run_ref_analysis: bool = True,
) -> dict[str, Any]:
    """Extract structural, color, pacing, and audio style metrics from a single reel folder."""
    folder = Path(folder).resolve()
    mp4s = sorted([p for p in folder.glob("*.mp4") if p.is_file()])
    if not mp4s:
        raise FileNotFoundError(f"No .mp4 found in {folder}")
    mp4_path = mp4s[0]

    ref_res: dict[str, Any] = {}
    if run_ref_analysis or not (folder / "REFERENCE_ANALYSIS.md").is_file():
        ref_res = analyze_reference_reel(folder, cfg, local_only=local_only)

    specs = _probe_video(mp4_path, cfg.ffprobe_bin)
    dur = float(specs.get("duration_sec") or 0.0)
    shots = _detect_scene_cuts(mp4_path, cfg.ffmpeg_bin, dur)
    loud = _measure_loudness(mp4_path, cfg.ffmpeg_bin)
    color = _sample_color_fingerprint(mp4_path)
    audio_prof = _extract_audio_profile(folder, cfg)
    metrics_row = _read_metrics_row(folder)

    lengths = [float(s["length_sec"]) for s in shots if float(s.get("length_sec", 0)) > 0]
    hook_cuts = sum(1 for s in shots if float(s.get("start_sec", 99.0)) <= 3.0 and float(s.get("start_sec", 0.0)) > 0.0)
    med_shot = round(statistics.median(lengths), 3) if lengths else dur
    cuts_per_min = round((len(shots) / max(0.1, dur)) * 60.0, 1) if dur > 0 else 0.0
    caption_txt = str(metrics_row.get("caption") or "")
    transcript_txt = str(ref_res.get("transcript_text") or "")
    cta_mech = str(ref_res.get("cta_mechanism") or "NOT AVAILABLE")
    post_intent = classify_post_intent(caption_txt, transcript_txt, cta_mech)

    return {
        "reel_id": folder.name,
        "mp4_path": str(mp4_path),
        "duration_sec": dur,
        "resolution": f"{specs.get('width', 0)}x{specs.get('height', 0)}",
        "shot_count": len(shots),
        "median_shot_sec": med_shot,
        "cuts_per_min": cuts_per_min,
        "hook_cuts_0_3s": hook_cuts,
        "integrated_lufs": loud.get("integrated_lufs"),
        "color": color,
        "audio": audio_prof,
        "matched_effects": ref_res.get("matched_effects", []),
        "cta_mechanism": cta_mech,
        "cta_keyword": ref_res.get("cta_keyword", "NOT AVAILABLE"),
        "post_intent": post_intent,
        "metrics": metrics_row,
    }


def aggregate_style_profile(
    target_dir: Path,
    cfg: EditorConfig,
    *,
    label: str | None = None,
    local_only: bool = True,
    refs_dir: Path | None = None,
) -> dict[str, Any]:
    """Aggregate editing style across one reel folder or a directory of multiple reel folders."""
    target_dir = Path(target_dir).resolve()

    def _find_reel_dirs(root: Path) -> list[Path]:
        if not root.exists():
            return []
        if list(root.glob("*.mp4")):
            return [root]
        return [sub for sub in sorted(root.iterdir()) if sub.is_dir() and list(sub.glob("*.mp4"))]

    reel_dirs = _find_reel_dirs(target_dir)
    if not reel_dirs and refs_dir is not None:
        reel_dirs = _find_reel_dirs(Path(refs_dir).resolve())

    if not reel_dirs:
        default_profile = {
            "generated_at": dt.datetime.now(dt.timezone.utc).isoformat(),
            "label": label or target_dir.name,
            "reels_analyzed": 0,
            "pacing": {
                "median_shot_sec": 2.5,
                "avg_cuts_per_min": 24.0,
                "avg_hook_cuts_0_3s": 1.0,
                "max_visual_hold_sec": 3.75,
            },
            "color_grade": {
                "dominant_grade": "clean_creator",
                "mean_luma": 0.0,
                "mean_sat": 0.0,
                "mean_warmth_rb": 0.0,
            },
            "audio": {"median_bpm": 0.0, "attributions": []},
            "top_effects": [],
            "post_intent": {"primary_intent": "general_creator", "distribution": {}},
            "reels": [],
        }
        if target_dir.exists():
            json_path = target_dir / "STYLE_PROFILE.json"
            targets_path = target_dir / "style_targets.json"
            md_path = target_dir / "STYLE_PROFILE.md"
            atomic_write_text(json_path, json.dumps(default_profile, indent=2), encoding="utf-8")
            atomic_write_text(
                targets_path,
                json.dumps(
                    {
                        "source": f"ig_style:{default_profile['label']}",
                        "avg_shot_len_sec": 2.5,
                        "max_visual_hold_sec": 3.75,
                        "card_cadence_sec": 10.0,
                        "min_speaker_ratio": 0.40,
                        "default_transition": "cut",
                        "recommended_grade": "clean_creator",
                        "recommended_effects": [],
                        "primary_intent": "general_creator",
                        "median_bpm": 0.0,
                    },
                    indent=2,
                ),
                encoding="utf-8",
            )
            atomic_write_text(
                md_path,
                f"# Instagram Editing Style Bible — `{default_profile['label']}`\n\n- **Reels Analyzed**: `0` (default creator targets)\n",
                encoding="utf-8",
            )
            return {
                "style_profile_json": str(json_path),
                "style_targets_json": str(targets_path),
                "style_profile_md": str(md_path),
                "profile": default_profile,
                "reels_analyzed": 0,
            }
        return {
            "style_profile_json": None,
            "style_targets_json": None,
            "style_profile_md": None,
            "profile": default_profile,
            "reels_analyzed": 0,
        }

    items = [analyze_reel_style(rd, cfg, local_only=local_only, run_ref_analysis=True) for rd in reel_dirs]
    med_shots = [float(it["median_shot_sec"]) for it in items if float(it.get("median_shot_sec", 0)) > 0]
    cuts_pm = [float(it["cuts_per_min"]) for it in items if float(it.get("cuts_per_min", 0)) > 0]
    hook_cuts = [int(it["hook_cuts_0_3s"]) for it in items]
    bpms = [float(it["audio"]["bpm_est"]) for it in items if float(it["audio"].get("bpm_est", 0)) > 0]
    grades = [str(it["color"].get("grade_guess", "clean_creator")) for it in items]

    effect_counts: dict[str, int] = {}
    for it in items:
        for fx in it.get("matched_effects", []):
            nm = str(fx.get("name", "")) if isinstance(fx, dict) else str(fx)
            if nm:
                effect_counts[nm] = effect_counts.get(nm, 0) + 1

    dominant_grade = max(set(grades), key=grades.count) if grades else "clean_creator"
    intents = [str(it.get("post_intent") or "general_creator") for it in items]
    intent_counts: dict[str, int] = {}
    for intent_val in intents:
        intent_counts[intent_val] = intent_counts.get(intent_val, 0) + 1
    primary_intent = max(intent_counts, key=lambda k: intent_counts[k]) if intent_counts else "general_creator"
    avg_shot = round(statistics.median(med_shots), 2) if med_shots else 2.5
    avg_cpm = round(statistics.mean(cuts_pm), 1) if cuts_pm else 24.0
    avg_hook_cuts = round(statistics.mean(hook_cuts), 1) if hook_cuts else 1.0
    med_bpm = round(statistics.median(bpms), 1) if bpms else 0.0

    style_profile = {
        "generated_at": dt.datetime.now(dt.timezone.utc).isoformat(),
        "label": label or target_dir.name,
        "reels_analyzed": len(items),
        "pacing": {
            "median_shot_sec": avg_shot,
            "avg_cuts_per_min": avg_cpm,
            "avg_hook_cuts_0_3s": avg_hook_cuts,
            "max_visual_hold_sec": round(min(4.5, max(2.0, avg_shot * 1.5)), 2),
        },
        "color_grade": {
            "dominant_grade": dominant_grade,
            "mean_luma": round(statistics.mean(float(it["color"]["mean_luma"]) for it in items), 1),
            "mean_sat": round(statistics.mean(float(it["color"]["mean_sat"]) for it in items), 1),
            "mean_warmth_rb": round(statistics.mean(float(it["color"]["warmth_rb"]) for it in items), 1),
        },
        "audio": {
            "median_bpm": med_bpm,
            "attributions": [it["audio"]["audio_attribution"] for it in items if it["audio"]["audio_attribution"] != "NOT AVAILABLE"],
        },
        "top_effects": [k for k, _ in sorted(effect_counts.items(), key=lambda kv: kv[1], reverse=True)],
        "post_intent": {"primary_intent": primary_intent, "distribution": intent_counts},
        "reels": items,
    }

    # Write STYLE_PROFILE.json, style_targets.json (planner-compatible), and STYLE_PROFILE.md
    json_path = target_dir / "STYLE_PROFILE.json"
    targets_path = target_dir / "style_targets.json"
    md_path = target_dir / "STYLE_PROFILE.md"
    atomic_write_text(json_path, json.dumps(style_profile, indent=2), encoding="utf-8")
    atomic_write_text(
        targets_path,
        json.dumps(
            {
                "source": f"ig_style:{style_profile['label']}",
                "avg_shot_len_sec": avg_shot,
                "max_visual_hold_sec": style_profile["pacing"]["max_visual_hold_sec"],
                "card_cadence_sec": 8.5 if avg_cpm >= 25.0 else 10.0,
                "min_speaker_ratio": 0.40,
                "default_transition": "cut",
                "recommended_grade": dominant_grade,
                "recommended_effects": style_profile["top_effects"][:6],
                "primary_intent": primary_intent,
                "median_bpm": med_bpm,
            },
            indent=2,
        ),
        encoding="utf-8",
    )

    lines = [
        f"# Instagram Editing Style Bible — `{style_profile['label']}`",
        "",
        f"- **Generated**: `{style_profile['generated_at']}`",
        f"- **Reels Analyzed**: `{len(items)}`",
        "",
        "## 1. Pacing & Hook Architecture",
        f"- **Median Shot Length**: `{avg_shot}s` (max visual hold target: `{style_profile['pacing']['max_visual_hold_sec']}s`)",
        f"- **Cut Density**: `{avg_cpm} cuts/min`",
        f"- **Hook Speed (0–3s)**: `{avg_hook_cuts}` visual cuts in the first 3 seconds",
        "",
        "## 2. Color & Visual Grade Fingerprint",
        f"- **Dominant Grade**: `{dominant_grade}`",
        f"- **Mean Luma / Sat / Warmth (R-B)**: `{style_profile['color_grade']['mean_luma']}` / `{style_profile['color_grade']['mean_sat']}` / `{style_profile['color_grade']['mean_warmth_rb']}`",
        "",
        "## 3. Audio & Music Profile",
        f"- **Estimated Median BPM**: `{med_bpm if med_bpm > 0 else 'NOT AVAILABLE'}`",
        f"- **Detected Music/Audio Tags**: `{', '.join(style_profile['audio']['attributions']) or 'NOT AVAILABLE'}`",
        "",
        "## 4. Signature Effects, Post Intent & CTA Patterns",
        f"- **Primary Post Intent**: `{primary_intent}` (`{json.dumps(intent_counts)}`)",
        f"- **Top Matched Catalog Effects**: `{', '.join(style_profile['top_effects']) or 'None matched'}`",
        "",
        "## 5. Per-Reel Breakdown",
        "| Reel | Dur (s) | Shots | Med Shot (s) | Cuts/min | Grade | BPM | Intent | CTA |",
        "|---|---:|---:|---:|---:|---|---:|---|---|",
    ]
    for it in items:
        lines.append(
            f"| `{it['reel_id']}` | {it['duration_sec']:.1f} | {it['shot_count']} | {it['median_shot_sec']:.2f} | "
            f"{it['cuts_per_min']:.1f} | `{it['color']['grade_guess']}` | {it['audio']['bpm_est']:.1f} | `{it['post_intent']}` | `{it['cta_mechanism']}` |"
        )
    atomic_write_text(md_path, "\n".join(lines) + "\n", encoding="utf-8")
    return {
        "style_profile_json": str(json_path),
        "style_targets_json": str(targets_path),
        "style_profile_md": str(md_path),
        "profile": style_profile,
    }


def analyze_instagram_target(
    url_or_handle: str,
    out_root: Path,
    cfg: EditorConfig,
    *,
    max_posts: int = 6,
    local_only: bool = False,
    refs_dir: Path | None = None,
) -> dict[str, Any]:
    """Fetch an Instagram reel or profile (policy-enforced) and run full Editing Style Analysis."""
    kind, ident = parse_ig_target(url_or_handle)
    out_root = Path(out_root).resolve()
    repo_ig_root = Path(refs_dir).resolve() if refs_dir is not None else (cfg.repo_root / "01_input" / "reference" / "ig").resolve()
    if kind == "reel":
        dest = out_root / ident
        repo_fallback = repo_ig_root / ident
        if not list(dest.glob("*.mp4")):
            if list(repo_fallback.glob("*.mp4")):
                dest = repo_fallback
            elif not local_only:
                fetch_res = fetch_ig_post(url_or_handle, purpose="analysis_sample", cfg=cfg)
                if not fetch_res.get("ok"):
                    return fetch_res
                resolved_dir = fetch_res.get("dest_dir") or fetch_res.get("output_dir")
                if resolved_dir:
                    dest = Path(str(resolved_dir))
            else:
                return {"ok": False, "error": f"Reel '{ident}' not found locally under {dest} or {repo_fallback}. Re-run without --local-only to fetch."}
        res = aggregate_style_profile(dest, cfg, label=ident, local_only=local_only)
        res["target_kind"] = "reel"
        return res

    dest = out_root / ident
    repo_fallback = repo_ig_root / ident
    if not any(dest.rglob("*.mp4")):
        if any(repo_fallback.rglob("*.mp4")):
            dest = repo_fallback
        elif not local_only:
            fetch_res = fetch_ig_profile(ident, purpose="analysis_sample", cfg=cfg, max_posts=max_posts)
            if not fetch_res.get("ok"):
                return fetch_res
            resolved_dir = fetch_res.get("dest_dir") or fetch_res.get("output_dir")
            if resolved_dir:
                dest = Path(str(resolved_dir))
        else:
            return {"ok": False, "error": f"Profile '@{ident}' not found locally under {dest} or {repo_fallback}. Re-run without --local-only to fetch."}
    res = aggregate_style_profile(dest, cfg, label=f"@{ident}", local_only=local_only)
    res["target_kind"] = "profile"
    return res
