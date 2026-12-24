"""Deterministic surgical EditBlueprint scaffolder: word-gap cutting, false-start trimming, and word timeline export."""

from __future__ import annotations

import inspect
import json
import os
import re
from pathlib import Path
from typing import Any

from .captions import RemappedWord, check_blueprint_sync_warnings, find_phrase_time, format_timeline_words, time_remap
from .config import TOOLS_DIR, EditorConfig, atomic_write_text
from .global_library import resolve_music_path, scan_global_library
from .schemas import BrandKitConfig, BrollOverlay, EditBlueprint, EditCut, MotionOverlay, MusicDropout, MusicKeyframe, ProjectManifest, SfxTrigger, TranscriptSegment, WordTimestamp, load_brand_kit


def _call_with_target_format(fn: Any, *args: Any, target_format: str, **kwargs: Any) -> Any:
    try:
        sig = inspect.signature(fn)
        if "target_format" in sig.parameters or any(
            p.kind == inspect.Parameter.VAR_KEYWORD for p in sig.parameters.values()
        ):
            kwargs["target_format"] = target_format
    except (ValueError, TypeError):
        pass  # Target helper does not expose inspectable signature
    return fn(*args, **kwargs)

_LEADING_FILLERS = frozenset({"so", "and", "uh", "um", "uhh", "umm", "basically", "actually", "literally"})
_STOPWORDS = frozenset(
    {
        # English function words
        "i", "am", "was", "were", "are", "is", "be", "been", "being", "a", "an", "the",
        "on", "in", "at", "of", "to", "it", "its", "my", "you", "your", "we", "our", "they", "their",
        "and", "or", "so", "but", "for", "with", "from", "by", "as", "into", "over", "under", "about",
        "this", "that", "these", "those", "if", "then", "than", "when", "where", "what", "which", "who", "why", "how",
        "do", "does", "did", "have", "has", "had", "will", "would", "can", "could", "should", "may", "might",
        "just", "very", "more", "most", "some", "few", "all", "any", "no", "not", "only", "also", "here", "there",
        # Hinglish / Roman-Hindi function words
        "hamare", "hamara", "hamari", "hum", "humne", "humko", "humse", "humein",
        "ke", "mein", "me", "mai", "main", "hai", "hain", "ho", "hota", "hoti", "hote",
        "aur", "ko", "se", "ka", "ki", "yeh", "ye", "woh", "vo", "iss", "uss", "us",
        "par", "pe", "bhi", "hi", "toh", "tu", "tum", "aap", "apna", "apne", "apni",
        "unka", "unke", "unki", "inka", "inke", "inki", "iska", "iske", "iski",
        "jab", "tab", "agar", "lekin", "magar", "kyunki", "liye", "kar", "karna", "karte", "karti", "kiya", "karke",
        "gaya", "gayi", "gaye", "raha", "rahi", "rahe", "wala", "wali", "wale",
        "jaise", "waise", "kuch", "sab", "bahut", "sirf", "bas", "yahan", "wahan", "tha", "thi",
    }
)


def _clean_tok(word: str) -> str:
    return re.sub(r"[^a-z0-9]+", "", word.lower())


def _split_segment_into_word_clauses(
    segments: list[TranscriptSegment],
    min_pause_trim_sec: float = 0.35,
) -> list[list[WordTimestamp]]:
    """
    Split Whisper segments into tight spoken sub-phrases wherever inter-word silence > `min_pause_trim_sec`,
    at sentence boundaries, or across sluggish stretched conjunction/filler holds (>= 0.72s).
    """
    clauses: list[list[WordTimestamp]] = []
    cur: list[WordTimestamp] = []
    for seg in segments:
        words = seg.words or [
            WordTimestamp(word=tok, start=seg.start, end=seg.end)
            for tok in seg.text.split()
            if tok.strip()
        ]
        for w in words:
            tok = _clean_tok(w.word)
            dur_w = w.end - w.start
            # Drop ultra-sluggish standalone stretched filler tokens (e.g. drawn "and@46.22..46.94" or "uh")
            if tok in _LEADING_FILLERS and dur_w >= 0.68:
                if cur:
                    clauses.append(cur)
                    cur = []
                continue
            if cur:
                gap = w.start - cur[-1].end
                prev_end_punct = cur[-1].word.endswith((".", "?", "!", ","))
                if gap > min_pause_trim_sec or (prev_end_punct and gap > 0.18):
                    clauses.append(cur)
                    cur = []
            cur.append(w)
        if cur:
            clauses.append(cur)
            cur = []
    return clauses


def _trim_clause_fillers_and_false_starts(clauses: list[list[WordTimestamp]]) -> tuple[list[list[WordTimestamp]], list[str]]:
    """Trim leading filler restarts & drop redundant false-start clauses superseded by the next clause."""
    notes: list[str] = []
    cleaned: list[list[WordTimestamp]] = []
    for words in clauses:
        wlist = list(words)
        stripped_filler = False
        # Strip leading 1-word verbal crutches ("So,", "Um,") or 3-word crutch ("As I said,")
        first_three = " ".join(_clean_tok(w.word) for w in wlist[:3])
        if first_three == "as i said" and len(wlist) > 4:
            notes.append("Trimmed filler lead-in: 'As I said'")
            wlist = wlist[3:]
            stripped_filler = True
        elif wlist and _clean_tok(wlist[0].word) in _LEADING_FILLERS and len(wlist) > 2:
            if wlist[0].word.endswith(",") or (wlist[0].end - wlist[0].start) >= 0.42:
                notes.append(f"Trimmed sluggish lead-in: '{wlist[0].word}'")
                wlist = wlist[1:]
                stripped_filler = True
        if len(wlist) == 1 and _clean_tok(wlist[0].word) in _LEADING_FILLERS:
            notes.append(f"Dropped standalone filler utterance: '{wlist[0].word}'")
            continue
        if wlist:
            cleaned.append((wlist, stripped_filler))

    # Drop superseded repetitive false starts (e.g. "So, I was working on a few projects," -> "I am working on square foot properties")
    kept: list[list[WordTimestamp]] = []
    i = 0
    while i < len(cleaned):
        cur, cur_had_filler = cleaned[i]
        cur_content = {_clean_tok(w.word) for w in cur if len(_clean_tok(w.word)) >= 3 and _clean_tok(w.word) not in _STOPWORDS}
        dropped = False
        if i + 1 < len(cleaned):
            nxt, _ = cleaned[i + 1]
            nxt_content = {_clean_tok(w.word) for w in nxt if len(_clean_tok(w.word)) >= 3 and _clean_tok(w.word) not in _STOPWORDS}
            overlap = cur_content & nxt_content
            false_start_signal = (len(overlap) >= 2) or (
                len(overlap) >= 1 and (cur_had_filler or cur[-1].word.endswith(","))
            )
            if false_start_signal and len(cur) <= 7 and len(nxt) >= len(cur):
                notes.append(f"Dropped redundant false start/repeat: '{' '.join(w.word for w in cur)}'")
                dropped = True
        if not dropped:
            kept.append(cur)
        i += 1
    return kept, notes


def _pick_default_music(project_dir: Path, cfg: EditorConfig, brand_profile: dict[str, Any]) -> str | None:
    audio_dir = project_dir / "01_input" / "audio"
    if audio_dir.exists():
        tracks = sorted(p.name for p in audio_dir.iterdir() if p.is_file() and p.suffix.lower() in {".mp3", ".wav", ".m4a"})
        if tracks:
            return tracks[0]

    lib_info = scan_global_library(cfg)
    music_files = [f for f in lib_info["local_files"] if f["bucket"] == "music"]
    if not music_files:
        return "ambient_bed"

    traits = " ".join(str(t).lower() for t in brand_profile.get("tone_traits", []))
    pref_folders = ("Talking Head", "Educational", "Mini Vlog", "Cinematic")
    if "cinematic" in traits or "curiosity" in traits:
        pref_folders = ("Cinematic", "Talking Head", "Educational")
    elif "humor" in traits or "meme" in traits:
        pref_folders = ("Relatable_ funny", "Mini Vlog", "Talking Head")

    for folder in pref_folders:
        for f in music_files:
            if folder.lower() in f["rel_path"].lower():
                return f["rel_path"].replace("music/", "", 1)
    return music_files[0]["rel_path"].replace("music/", "", 1)


def extract_in_camera_editor_cues(segments: list[TranscriptSegment]) -> list[dict[str, Any]]:
    """
    Detect spoken in-camera editing cues (e.g. 'Editor, zoom in on me', 'Editor, freeze the frame',
    'Editor, cut that') from transcript segments so editors/planners can act on them deterministically.
    """
    cues: list[dict[str, Any]] = []
    cue_re = re.compile(r"\beditor\s*[,:\-]\s*(.+)", re.IGNORECASE)
    for seg in segments:
        txt = str(seg.text or "").strip()
        m = cue_re.search(txt)
        if not m:
            continue
        directive = m.group(1).strip()
        low = directive.lower()
        if any(k in low for k in ("zoom", "punch in", "punch-in", "close up", "closeup")):
            action = "punch_in"
        elif any(k in low for k in ("freeze", "pause frame", "hold frame")):
            action = "freeze_frame"
        elif any(k in low for k in ("cut", "delete", "remove", "retake", "redo")):
            action = "cut_retake"
        elif any(k in low for k in ("b-roll", "broll", "show ", "overlay")):
            action = "broll_cue"
        else:
            action = "note"
        cues.append(
            {
                "clip_id": seg.clip_id,
                "start": round(float(seg.start), 3),
                "end": round(float(seg.end), 3),
                "directive": directive,
                "action": action,
            }
        )
    return cues


def write_reference_targets(
    project_dir: Path,
    manifest: ProjectManifest,
    *,
    cfg: EditorConfig | None = None,
    reference_dir: Path | None = None,
) -> Path:
    """
    Single source of truth for creative pacing targets (`03_blueprint/targets.json` synced with `02_index/style_targets.json`).
    Preserves measured `style_targets.json` metrics when reference clips were analyzed there so `AUTO_PROMPT.md`,
    `storyboard.html`, and gating never disagree.
    """
    from .motion_analyzer import analyze_video_motion

    is_shorts = manifest.target_format == "format_1_shorts"
    targets: dict[str, Any] = {
        "source": "target_look_default",
        "avg_shot_len_sec": 3.2 if is_shorts else 7.0,
        "max_visual_hold_sec": 4.0 if is_shorts else 10.0,
        "card_cadence_sec": 10.0 if is_shorts else 40.0,
        "text_changes_per_min": 28.0 if is_shorts else 12.0,
        "broll_pct_target": 0.45,
        "min_speaker_ratio": 0.40,
        "transition_mix": {"cut": 0.40, "whip": 0.15, "zoom_in": 0.15, "blur_through": 0.10, "flash_white": 0.10, "dissolve": 0.10},
    }

    style_targets_path = project_dir / "02_index" / "style_targets.json"
    existing_st: dict[str, Any] = {}
    if style_targets_path.is_file():
        try:
            loaded_st = json.loads(style_targets_path.read_text(encoding="utf-8"))
            if isinstance(loaded_st, dict) and float(loaded_st.get("avg_shot_len_sec") or 0.0) > 0.0:
                existing_st = loaded_st
        except (OSError, json.JSONDecodeError):
            existing_st = {}

    cand_dirs = [reference_dir] if reference_dir else [project_dir / "01_input" / "reference", project_dir / "00_reference"]
    ref_videos: list[Path] = []
    used_dir: Path | None = None
    for d in cand_dirs:
        if d and d.is_dir():
            vids = sorted(p for p in d.rglob("*") if p.is_file() and p.suffix.lower() in {".mp4", ".mov", ".mkv", ".webm"})
            if vids:
                ref_videos = vids[:4]
                used_dir = d
                break

    if ref_videos:
        shot_lens: list[float] = []
        trans_counts: dict[str, int] = {}
        motion_scores: list[float] = []
        for rp in ref_videos:
            prof = analyze_video_motion(rp, sample_fps=6.0, max_sec=45.0)
            if float(prof.get("avg_cut_interval_sec") or 0.0) > 0.2:
                shot_lens.append(float(prof["avg_cut_interval_sec"]))
            motion_scores.append(float(prof.get("motion_score") or 0.0))
            for sh in prof.get("shots") or []:
                tr = str(sh.get("transition_in") or "cut")
                trans_counts[tr] = trans_counts.get(tr, 0) + 1
        avg_shot = round(sum(shot_lens) / len(shot_lens), 2) if shot_lens else targets["avg_shot_len_sec"]
        tot_tr = max(1, sum(trans_counts.values()))
        targets.update(
            {
                "source": f"analyzed:{used_dir.relative_to(project_dir).as_posix() if used_dir.is_relative_to(project_dir) else used_dir} ({len(ref_videos)} clips)",
                "avg_shot_len_sec": avg_shot,
                "max_visual_hold_sec": round(min(5.0 if is_shorts else 10.0, max(3.0, avg_shot * 1.3)), 2),
                "avg_motion_score": round(sum(motion_scores) / max(1, len(motion_scores)), 3),
                "transition_mix": {k: round(v / tot_tr, 3) for k, v in sorted(trans_counts.items())},
            }
        )
    else:
        ref_bench = benchmark_references(project_dir, manifest)
        if targets["source"] == "target_look_default" and ref_bench.get("source") != "format_default":
            targets["source"] = str(ref_bench["source"])
            targets["avg_shot_len_sec"] = float(ref_bench["avg_shot_len_sec"])
            targets["max_visual_hold_sec"] = float(ref_bench["max_visual_hold_sec"])

    # Anchor numeric pacing targets to style_targets.json when available so brief & storyboard never diverge
    if existing_st:
        for k in (
            "avg_shot_len_sec",
            "max_visual_hold_sec",
            "card_cadence_sec",
            "min_speaker_ratio",
            "default_transition",
            "recommended_grade",
            "recommended_effects",
            "primary_intent",
        ):
            if k in existing_st and existing_st[k] is not None:
                targets[k] = existing_st[k]
        if existing_st.get("source"):
            targets["source"] = str(existing_st["source"])

    out_path = project_dir / "03_blueprint" / "targets.json"
    atomic_write_text(out_path, json.dumps(targets, indent=2) + "\n")
    # Sync 02_index/style_targets.json whenever 02_index exists or style_targets didn't exist yet
    if (project_dir / "02_index").is_dir() or style_targets_path.is_file():
        synced_st = {
            **existing_st,
            "source": targets.get("source", "target_look_default"),
            "avg_shot_len_sec": targets["avg_shot_len_sec"],
            "max_visual_hold_sec": targets["max_visual_hold_sec"],
            "card_cadence_sec": targets["card_cadence_sec"],
            "min_speaker_ratio": targets["min_speaker_ratio"],
        }
        atomic_write_text(style_targets_path, json.dumps(synced_st, indent=2) + "\n")

    from .style_bible import build_brand_design_doc, build_style_bible

    build_brand_design_doc(project_dir, load_design_system())
    build_style_bible(project_dir, manifest, targets)
    return out_path


def load_reference_targets(project_dir: Path, manifest: ProjectManifest) -> dict[str, Any]:
    """Load canonical pacing targets from `03_blueprint/targets.json` synced with `02_index/style_targets.json`."""
    t_path = project_dir / "03_blueprint" / "targets.json"
    st_path = project_dir / "02_index" / "style_targets.json"
    loaded: dict[str, Any] = {}
    if t_path.is_file():
        try:
            obj = json.loads(t_path.read_text(encoding="utf-8"))
            if isinstance(obj, dict):
                loaded = obj
        except (OSError, json.JSONDecodeError):
            pass
    if st_path.is_file():
        try:
            st_obj = json.loads(st_path.read_text(encoding="utf-8"))
            if isinstance(st_obj, dict):
                if not loaded:
                    return {**benchmark_references(project_dir, manifest), **st_obj}
                for k in ("avg_shot_len_sec", "max_visual_hold_sec", "card_cadence_sec", "min_speaker_ratio"):
                    if k in st_obj and st_obj[k] is not None:
                        loaded[k] = st_obj[k]
        except (OSError, json.JSONDecodeError):
            pass
    if loaded:
        return loaded
    return benchmark_references(project_dir, manifest)


def evaluate_target_compliance(
    blueprint: EditBlueprint,
    targets: dict[str, Any],
    *,
    strict_targets: bool = False,
) -> dict[str, Any]:
    """Evaluate actual blueprint metrics against canonical targets; return miss warnings and strict pass/fail."""
    total_dur = round(sum((c.source_end - c.source_start) / max(0.01, c.speed) for c in blueprint.cuts), 2)
    cut_count = max(1, len(blueprint.cuts))
    actual_asl = round(total_dur / cut_count, 2)
    tgt_asl = float(targets.get("avg_shot_len_sec") or 2.5)
    cards_per_min = round((len(blueprint.motion_cards) / max(0.05, total_dur / 60.0)), 2) if total_dur > 0 else 0.0
    tgt_cadence_sec = float(targets.get("card_cadence_sec") or 10.0)
    tgt_cpm = round(60.0 / max(1.0, tgt_cadence_sec), 2)

    fullscreen_broll_dur = sum(
        b.duration
        for b in blueprint.brolls
        if (b.usage_mode if b.usage_mode != "auto" else b.placement) in {"fullscreen", "parallax_25d", "screen_zoom"}
    )
    speaker_pct = round(max(0.0, 1.0 - (fullscreen_broll_dur / max(0.1, total_dur))) * 100.0, 1)
    tgt_speaker_pct = round(float(targets.get("min_speaker_ratio") or 0.40) * 100.0, 1)

    misses: list[str] = []
    if total_dur > 0 and (actual_asl < tgt_asl * 0.65 or actual_asl > tgt_asl * 1.35):
        misses.append(f"ASL {actual_asl:.2f}s misses reference target {tgt_asl:.2f}s")
    if total_dur > 0 and cards_per_min > tgt_cpm + 0.5:
        misses.append(f"Card cadence {cards_per_min:.2f}/min exceeds target <={tgt_cpm:.2f}/min (1 per >= {tgt_cadence_sec:.1f}s)")
    if total_dur > 0 and speaker_pct + 0.1 < tgt_speaker_pct:
        misses.append(f"Speaker presence {speaker_pct:.1f}% below target >={tgt_speaker_pct:.1f}%")

    return {
        "passed": (not misses) or (not strict_targets),
        "strict_targets": bool(strict_targets),
        "warnings": misses,
        "metrics": {
            "duration_sec": total_dur,
            "cut_count": len(blueprint.cuts),
            "actual_asl_sec": actual_asl,
            "target_asl_sec": tgt_asl,
            "cards_per_min": cards_per_min,
            "target_cards_per_min": tgt_cpm,
            "target_card_cadence_sec": tgt_cadence_sec,
            "speaker_pct": speaker_pct,
            "target_speaker_pct": tgt_speaker_pct,
        },
    }


def validate_no_source_overlap(cuts: list[EditCut], max_overlap_sec: float = 0.10) -> list[str]:
    """Fail if consecutive cuts on the same clip replay > `max_overlap_sec` of source footage."""
    errs: list[str] = []
    for i in range(len(cuts) - 1):
        prev = cuts[i]
        nxt = cuts[i + 1]
        if prev.clip_id != nxt.clip_id:
            continue
        # Ignore intentional cold-open jump where nxt jumps cleanly to a non-overlapping later region
        if nxt.source_end <= prev.source_start:
            continue
        overlap = round(float(prev.source_end) - float(nxt.source_start), 4)
        if overlap > max_overlap_sec:
            errs.append(
                f"SOURCE_OVERLAP: cut_{i:02d} ends at {prev.source_end:.3f}s and cut_{i+1:02d} starts at "
                f"{nxt.source_start:.3f}s (overlap={overlap:.3f}s > {max_overlap_sec:.2f}s)."
            )
    return errs


def validate_creative_gates(
    blueprint: EditBlueprint,
    manifest: ProjectManifest,
    project_dir: Path,
    remapped_words: list[RemappedWord] | None = None,
    *,
    brand_kit: BrandKitConfig | None = None,
    strict_anchors: bool = True,
) -> dict[str, Any]:
    """
    Phase 4 Creative Validator with teeth:
    - PRE_SPOKEN_VISUAL is BLOCKING
    - Require anchor_phrase on cards, B-roll, keyword_pops, and SFX when transcript words exist
    - No card/graphic template used twice within 40.0s
    - Visual change at least every 3-5s on reels
    - Hook check: within first 1.0s there must be BOTH motion and text (unless creative_rationale explains)
    - Compares against 03_blueprint/targets.json (shot length, text changes/min, B-roll %, transition mix)
    - Blocks render if brand.json disclaimer_enabled=true and disclaimer_text is empty
    """
    bk = brand_kit or load_brand_kit(project_dir)
    targets = load_reference_targets(project_dir, manifest)
    is_shorts = blueprint.target_format == "format_1_shorts"

    errors: list[str] = []
    warnings: list[str] = []
    info_notes: list[str] = []

    rel_report_path = project_dir / "03_blueprint" / "broll_relevance.json"
    has_relevant_visuals = False
    if blueprint.brolls:
        has_relevant_visuals = True
        if rel_report_path.is_file():
            try:
                rel_data = json.loads(rel_report_path.read_text(encoding="utf-8"))
                if rel_data.get("rejected") and not rel_data.get("kept"):
                    has_relevant_visuals = False
            except (OSError, json.JSONDecodeError):
                pass

    if bk.disclaimer_enabled and not (bk.disclaimer_text or "").strip():
        errors.append("DISCLAIMER_TEXT_EMPTY: brand.json sets disclaimer_enabled=true but disclaimer_text is empty.")
    errors.extend(validate_no_source_overlap(blueprint.cuts, max_overlap_sec=0.10))
    from .workflow_gates import validate_card_typography_floor
    errors.extend(validate_card_typography_floor(blueprint))

    # Compute cut timeline & transitions
    cursor = 0.0
    visual_events: list[float] = [0.0]
    cut_durs: list[float] = []
    transition_counts: dict[str, int] = {}
    for idx, c in enumerate(blueprint.cuts):
        dur = (c.source_end - c.source_start) / max(0.01, c.speed)
        cut_durs.append(dur)
        preset = getattr(c, "transition_preset", None) or c.transition_in
        if idx > 0:
            visual_events.append(cursor)
            transition_counts[preset] = transition_counts.get(preset, 0) + 1
        # Simulated zoom_punch / motion breakpoints for long talking-head cuts
        if c.zoom_punch != "none" and dur >= 3.5:
            visual_events.append(round(cursor + dur * 0.5, 2))
        cursor += dur
    total_dur = max(0.1, cursor)
    visual_events.append(total_dur)

    # 1. PRE_SPOKEN_VISUAL blocking & required anchor_phrase check
    words = remapped_words or []
    sync_errs = check_blueprint_sync_warnings(blueprint, words, manifest)
    for err in sync_errs:
        if "PRE_SPOKEN_VISUAL" in err:
            errors.append(err)

    if strict_anchors and words:
        from .workflow_gates import check_key_phrase_visibility, compute_anchor_offsets

        kp_vis = check_key_phrase_visibility(blueprint, words)
        errors.extend(kp_vis.get("failures") or [])
        tel = compute_anchor_offsets(blueprint, words)
        for oos in tel.get("out_of_sync") or []:
            if oos.get("kind") == "sfx":
                continue
            errors.append(
                f"ANCHOR_OUT_OF_SYNC: {oos['kind']} '{oos['label']}' @{oos['timeline_at']:.2f}s "
                f"is {oos['offset_sec']}s from '{oos['anchor_phrase']}' @{oos['spoken_time']}s (>0.30s)."
            )
        for br in blueprint.brolls:
            if not br.anchor_phrase and br.timeline_start >= 0.35:
                errors.append(f"MISSING_ANCHOR_PHRASE: broll '{br.clip_id}' @{br.timeline_start:.2f}s lacks anchor_phrase.")
        for card in blueprint.motion_cards:
            if not card.anchor_phrase and card.timeline_start >= 0.35:
                errors.append(f"MISSING_ANCHOR_PHRASE: motion_card '{card.headline}' @{card.timeline_start:.2f}s lacks anchor_phrase.")
        for kp in getattr(blueprint, "keyword_pops", []) or []:
            if not kp.anchor_phrase and kp.timeline_start >= 0.35:
                errors.append(f"MISSING_ANCHOR_PHRASE: keyword_pop '{kp.accent_line}' @{kp.timeline_start:.2f}s lacks anchor_phrase.")
        for sx in blueprint.sfx:
            if not sx.anchor_phrase and sx.timeline_at >= 0.35:
                errors.append(f"MISSING_ANCHOR_PHRASE: sfx '{sx.sfx_name}' @{sx.timeline_at:.2f}s lacks anchor_phrase.")

    # 2. No card template twice in 40.0s + collect visual events + measure speaker/broll %
    last_tpl_at: dict[str, float] = {}
    for card in sorted(blueprint.motion_cards, key=lambda m: m.timeline_start):
        visual_events.append(card.timeline_start)
        prev_t = last_tpl_at.get(card.template)
        if prev_t is not None and (card.timeline_start - prev_t) < 40.0:
            errors.append(
                f"TEMPLATE_COOLDOWN_40S: template '{card.template}' reused at {card.timeline_start:.2f}s "
                f"({card.timeline_start - prev_t:.1f}s after {prev_t:.2f}s; min 40s)."
            )
        last_tpl_at[card.template] = card.timeline_start

    index = manifest.by_id()
    fullscreen_broll_dur = 0.0
    any_broll_dur = 0.0
    for br in sorted(blueprint.brolls, key=lambda b: b.timeline_start):
        visual_events.extend([br.timeline_start, br.timeline_start + br.duration])
        any_broll_dur += br.duration
        eff_mode = br.usage_mode if br.usage_mode != "auto" else br.placement
        if eff_mode in {"fullscreen", "parallax_25d", "screen_zoom", "framed_landscape"}:
            fullscreen_broll_dur += br.duration
            if br.duration > 2.80:
                it = index.get(br.clip_id)
                if it and (it.source or "") == "generated":
                    errors.append(
                        f"FULLSCREEN_GRAPHIC_OVER_2_8S: '{br.clip_id}' runs {br.duration:.2f}s (> 2.8s max; use split_top_graphic or shorten)."
                    )
        # Check generated template reuse in scope_notes within 40s
        it = index.get(br.clip_id)
        if it and "template=" in (it.scope_notes or ""):
            m_tpl = re.search(r"template=([a-z0-9_]+)", it.scope_notes)
            if m_tpl:
                gtpl = m_tpl.group(1)
                prev_t = last_tpl_at.get(gtpl)
                if prev_t is not None and (br.timeline_start - prev_t) < 40.0:
                    errors.append(
                        f"TEMPLATE_COOLDOWN_40S: generated template '{gtpl}' reused within {br.timeline_start - prev_t:.1f}s (<40s)."
                    )
                last_tpl_at[gtpl] = br.timeline_start

    for kp in getattr(blueprint, "keyword_pops", []) or []:
        visual_events.append(kp.timeline_start)

    speaker_visible_pct = round(max(0.0, 1.0 - (fullscreen_broll_dur / total_dur)) * 100.0, 2)
    broll_pct = round((any_broll_dur / total_dur) * 100.0, 2)
    if speaker_visible_pct < 40.0:
        if has_relevant_visuals:
            info_notes.append(
                f"LOW_SPEAKER_VISIBILITY: {speaker_visible_pct:.1f}% speaker visible (info only: relevant B-roll sequence)."
            )
        else:
            errors.append(f"LOW_SPEAKER_VISIBILITY: {speaker_visible_pct:.1f}% < 40.0% minimum.")

    # 3. Visual change cadence guardrail (Shorts: 3-5s max; Long-form YT/Podcast/Faceless: 8-12s max)
    events = sorted(set(round(t, 2) for t in visual_events if 0.0 <= t <= total_dur + 0.01))
    if is_shorts:
        max_hold_limit = min(5.0, max(3.0, float(targets.get("max_visual_hold_sec") or 5.0)))
    else:
        max_hold_limit = min(12.0, max(8.0, float(targets.get("max_visual_hold_sec") or 10.0)))
    max_gap = max((events[i + 1] - events[i] for i in range(len(events) - 1)), default=0.0)
    if max_gap > max_hold_limit + 0.05:
        if has_relevant_visuals:
            info_notes.append(
                f"VISUAL_HOLD_TOO_LONG: {max_gap:.2f}s without cut/card change (info only: relevant B-roll active)."
            )
        else:
            errors.append(
                f"VISUAL_HOLD_TOO_LONG: {max_gap:.2f}s without visual change "
                f"({'reel' if is_shorts else 'long-form'} max {max_hold_limit:.1f}s)."
            )

    # 4. Hook check within 1.0s: MUST have motion AND text unless creative_rationale explains static opener
    first_cut = blueprint.cuts[0]
    has_hook_motion = (
        first_cut.zoom_punch != "none"
        or any(br.timeline_start < 1.0 for br in blueprint.brolls)
        or len(blueprint.cuts) > 1 and (cut_durs[0] < 1.0)
    )
    has_hook_text = (
        any(rw.out_start < 1.0 for rw in words)
        or any(mc.timeline_start < 1.0 for mc in blueprint.motion_cards)
        or any(kp.timeline_start < 1.0 for kp in (getattr(blueprint, "keyword_pops", []) or []))
    )
    if not (has_hook_motion and has_hook_text):
        rationale_ok = len((blueprint.creative_rationale or "").strip()) >= 12
        if not rationale_ok:
            errors.append(
                f"HOOK_STATIC_1S: first 1.0s missing {'motion' if not has_hook_motion else 'text'} "
                f"(motion={has_hook_motion}, text={has_hook_text}); add kinetic opener or written creative_rationale."
            )

    # 5. Transition validator rules & same-angle crossfade guard
    errors.extend(validate_transition_rules(blueprint, total_dur=total_dur))
    errors.extend(validate_no_same_angle_crossfade(blueprint))

    # 6. Compare against 03_blueprint/targets.json
    avg_shot_len = round(total_dur / max(1, len(blueprint.cuts)), 2)
    text_changes = len(blueprint.motion_cards) + len(getattr(blueprint, "keyword_pops", []) or [])
    if words:
        # Approximate 1-2s phrase changes (~3 words per chunk)
        text_changes += max(1, (len(words) + 2) // 3)
    text_changes_per_min = round(text_changes / max(0.1, total_dur / 60.0), 2)

    target_comparison = {
        "targets_source": targets.get("source", "default"),
        "avg_shot_len_sec": {"actual": avg_shot_len, "target": float(targets.get("avg_shot_len_sec", 3.5))},
        "text_changes_per_min": {"actual": text_changes_per_min, "target": float(targets.get("text_changes_per_min", 24.0))},
        "broll_pct": {"actual": broll_pct, "target": round(float(targets.get("broll_pct_target", 0.45)) * 100.0, 1)},
        "speaker_visible_pct": {"actual": speaker_visible_pct, "target": 40.0},
        "max_visual_hold_sec": {"actual": round(max_gap, 2), "target": max_hold_limit},
        "transition_mix": {"actual": transition_counts, "target": targets.get("transition_mix", {})},
    }
    from .workflow_gates import (
        validate_blueprint_effects,
        validate_card_phrase_mappings,
        validate_cta_ending,
        validate_platform_safe_zone,
        validate_real_numbers_and_trading_claims,
        validate_sfx_and_music_cues,
    )

    errors.extend(validate_blueprint_effects(blueprint, words if words else None))
    errors.extend(validate_card_phrase_mappings(blueprint, bk, words if words else None, total_dur=total_dur))
    errors.extend(validate_real_numbers_and_trading_claims(project_dir, blueprint, bk))
    if words and (blueprint.sfx or blueprint.music_keyframes):
        from .workflow_gates import build_canonical_storyboard_rows

        c_rows = build_canonical_storyboard_rows(project_dir, blueprint, manifest, words)
        sfx_errs = validate_sfx_and_music_cues(blueprint, c_rows, words)
        for se in sfx_errs:
            if strict_anchors or "MUSIC_LIFT" in se or "SFX_ORPHANED" in se:
                errors.append(se)
            else:
                warnings.append(se)
    sz_res = validate_platform_safe_zone(blueprint, bk)
    errors.extend(sz_res["errors"])
    warnings.extend(sz_res["warnings"])
    errors.extend(validate_cta_ending(blueprint, bk))

    if is_shorts and words and text_changes_per_min < float(targets.get("text_changes_per_min", 24.0)) * 0.6:
        warnings.append(
            f"LOW_TEXT_DENSITY: {text_changes_per_min:.1f} text changes/min vs target {targets.get('text_changes_per_min', 24.0):.1f}/min."
        )

    return {
        "passed": len(errors) == 0,
        "errors": errors,
        "warnings": warnings,
        "info_notes": info_notes,
        "target_comparison": target_comparison,
    }


_STRESS_OR_PIVOT_WORDS = frozenset(
    {
        "but", "however", "never", "secret", "mistake", "stop", "actually", "truth",
        "real", "free", "reveal", "warning", "wrong", "problem", "smart", "money",
        "lekin", "magar", "sach", "galti", "nahi", "kyun", "kya",
    }
)


def _load_audio_beats_for_clip(project_dir: Path, clip_id: str) -> dict[str, Any]:
    """Load `02_index/audio_beats.json` for `clip_id`, degrading gracefully to `{}` if missing."""
    ab_path = project_dir / "02_index" / "audio_beats.json"
    if not ab_path.is_file():
        return {}
    try:
        data = json.loads(ab_path.read_text(encoding="utf-8"))
        if isinstance(data, dict):
            entry = data.get(clip_id)
            if isinstance(entry, dict):
                return entry
    except Exception:
        return {}
    return {}


def snap_time_to_beat(
    t: float,
    beat_times: list[float],
    words: list[Any] | None = None,
    *,
    max_delta: float = 0.120,
    protect_speech: bool = True,
) -> float:
    """
    Snap `t` to the nearest beat/onset in `beat_times` within `±max_delta` seconds.
    When `protect_speech=True`, refuses any target that falls strictly inside a spoken word
    (`[word_start + 0.015, word_end - 0.015]`) so speech is never clipped.
    """
    if not beat_times:
        return round(max(0.0, t), 3)
    cands = [float(b) for b in beat_times if abs(float(b) - t) <= max_delta]
    if not cands:
        return round(max(0.0, t), 3)
    cands.sort(key=lambda b: abs(b - t))
    for cand in cands:
        if cand < 0.0:
            continue
        if protect_speech and words:
            inside_word = False
            for w in words:
                ws = float(getattr(w, "out_start", getattr(w, "start", 0.0)))
                we = float(getattr(w, "out_end", getattr(w, "end", 0.0)))
                if (ws + 0.015) < cand < (we - 0.015):
                    inside_word = True
                    break
            if inside_word:
                continue
        return round(cand, 3)
    return round(max(0.0, t), 3)


def _compute_event_anchored_music_keyframes(
    total_dur: float,
    cuts: list[EditCut],
    brolls: list[BrollOverlay],
    cta_style: str,
) -> list[MusicKeyframe]:
    """Anchor music ducking/swells to hook end, B-roll windows, and CTA start."""
    if total_dur <= 0.5:
        return [MusicKeyframe(timeline_at=0.0, volume_db=-16.0)]

    pts: list[tuple[float, float]] = [(0.0, -16.0)]
    hook_end = round((cuts[0].source_end - cuts[0].source_start) / max(0.01, cuts[0].speed), 2) if cuts else 3.0
    hook_end = max(0.6, min(total_dur * 0.45, hook_end))
    pts.append((hook_end, -20.0))

    cta_start = round(max(hook_end + 0.5, total_dur - (2.8 if cta_style != "none" else 3.5)), 2)
    for b in sorted(brolls, key=lambda x: x.timeline_start):
        bs = round(float(b.timeline_start), 2)
        be = round(min(cta_start - 0.3, bs + float(b.duration)), 2)
        if bs > hook_end + 0.4 and be > bs + 0.3 and bs < cta_start - 0.4:
            pts.append((bs, -17.0))
            if (cta_start - be) >= 0.6:
                pts.append((be, -20.0))

    if cta_start < total_dur - 0.2:
        pts.append((cta_start, -14.0))

    pts.sort(key=lambda x: x[0])
    dedup: list[MusicKeyframe] = []
    for t_val, db_val in pts:
        if dedup and abs(t_val - dedup[-1].timeline_at) < 0.25:
            continue
        dedup.append(MusicKeyframe(timeline_at=round(max(0.0, t_val), 2), volume_db=db_val))
    return dedup


def _compute_music_dropouts(
    remapped: list[RemappedWord],
    cuts: list[EditCut],
    total_dur: float,
    max_dropouts: int = 2,
) -> list[MusicDropout]:
    """
    Auto-generate up to 2 short MusicDropout windows (0.35-0.65s) strictly inside non-speech pauses
    immediately before a contrarian pivot or reveal word; never during speech.
    """
    if len(remapped) < 2 or total_dur < 3.0:
        return []
    dropouts: list[MusicDropout] = []
    for i in range(1, len(remapped)):
        if len(dropouts) >= max_dropouts:
            break
        prev_w = remapped[i - 1]
        next_w = remapped[i]
        gap = round(next_w.out_start - prev_w.out_end, 3)
        if gap < 0.30:
            continue
        tok = re.sub(r"[^a-zA-Z0-9]+", "", next_w.word).lower()
        is_pivot = tok in _STRESS_OR_PIVOT_WORDS or ("?" in prev_w.word)
        if not is_pivot:
            continue
        dur_d = round(min(0.65, max(0.30, gap - 0.01)), 3)
        t_start = round(prev_w.out_end + 0.005, 3)
        if t_start + dur_d > next_w.out_start - 0.002 or t_start + dur_d >= total_dur:
            continue
        if dropouts and (t_start - dropouts[-1].timeline_at) < 4.0:
            continue
        dropouts.append(
            MusicDropout(
                timeline_at=t_start,
                duration=dur_d,
                attenuation_db=-36.0,
                ramp_sec=0.03,
            )
        )
    return dropouts


def _build_event_typed_sfx(
    blueprint: EditBlueprint,
    pick_anchor_fn: Any,
    cooldown_sec: float = 2.0,
) -> list[SfxTrigger]:
    """
    Map visual/editorial events to existing `assets_default/sfx/` triggers with cooldown:
      - word_slam -> sub_hit
      - keyword_pop / motion_card -> ui_click / pop
      - broll / whip / topic_change -> whoosh / swoosh_deep
    """
    events: list[tuple[float, str, float]] = []
    for fx in blueprint.effects:
        if fx.effect_name == "word_slam":
            events.append((float(fx.timeline_at), "sub_hit", -11.5))
        elif fx.effect_name in {"whip_pan_blur", "rgb_glitch"}:
            events.append((float(fx.timeline_at), "whoosh", -13.0))

    for kp in blueprint.keyword_pops:
        events.append((float(kp.timeline_start), "pop", -13.5))

    for idx_mc, mc in enumerate(blueprint.motion_cards):
        events.append((float(mc.timeline_start), "ui_click" if idx_mc % 2 == 0 else "pop", -13.5))

    for idx_br, br in enumerate(blueprint.brolls):
        events.append((max(0.0, float(br.timeline_start) - 0.08), "whoosh" if idx_br % 2 == 0 else "swoosh_deep", -13.0))

    cursor = 0.0
    for idx_c, c in enumerate(blueprint.cuts):
        if idx_c > 0 and (getattr(c, "is_topic_change", False) or getattr(c, "transition_in", "cut") in {"whip", "light_leak"}):
            events.append((max(0.0, cursor - 0.08), "whoosh", -13.0))
        cursor += (c.source_end - c.source_start) / max(0.01, c.speed)

    events.sort(key=lambda e: e[0])
    out: list[SfxTrigger] = []
    last_t = -99.0
    for t_ev, sfx_name, vol_db in events:
        if (t_ev - last_t) < cooldown_sec:
            continue
        t_clean = round(max(0.0, t_ev), 3)
        out.append(
            SfxTrigger(
                sfx_name=sfx_name,
                timeline_at=t_clean,
                volume_db=vol_db,
                anchor_phrase=pick_anchor_fn(t_clean),
            )
        )
        last_t = t_clean
    return out


def scaffold_draft_blueprint(
    project_dir: Path,
    manifest: ProjectManifest,
    segments: list[TranscriptSegment],
    cfg: EditorConfig,
    *,
    min_pause_trim_sec: float = 0.35,
    pad_sec: float = 0.04,
    cold_open_hook: bool = False,
    face_at_fn: Any | None = None,
) -> tuple[EditBlueprint, Path, Path]:
    """
    Build a surgical EditBlueprint draft from Whisper word timestamps (`>0.35s` pause cuts,
    sluggish filler & false-start trimming, optional curiosity cold-open reordering),
    write `02_index/timeline_words.txt`, and save `03_blueprint/edit_blueprint.draft.json`.
    """
    raw_items = [it for it in manifest.items if it.category == "raw" and it.media_kind == "video"]
    if not raw_items:
        raise RuntimeError("Cannot scaffold blueprint: no raw video found in manifest.")
    main_raw = raw_items[0]

    brand_profile: dict[str, Any] = {}
    bp_path = project_dir / "02_index" / "brand_voice_profile.json"
    if bp_path.exists():
        try:
            brand_profile = json.loads(bp_path.read_text(encoding="utf-8"))
        except Exception:
            brand_profile = {}

    style_targets: dict[str, Any] = {}
    st_path = project_dir / "02_index" / "style_targets.json"
    if st_path.is_file():
        try:
            style_targets = json.loads(st_path.read_text(encoding="utf-8"))
        except Exception:
            style_targets = {}

    grade = str(style_targets.get("recommended_grade") or brand_profile.get("recommended_cam_grade") or "clean_creator")
    if grade not in {"none", "clean_creator", "moody_contrast", "warm_film", "cool_editorial", "desaturated_film"}:
        grade = "clean_creator"

    raw_segs = [s for s in segments if s.clip_id == main_raw.clip_id]
    use_audio_beats = bool(getattr(cfg, "p0_audio_beat_timing", True))
    audio_beats_data = _load_audio_beats_for_clip(project_dir, main_raw.clip_id) if use_audio_beats else {}
    beat_grid_all = sorted(
        {
            round(float(x), 3)
            for x in (list(audio_beats_data.get("beat_grid_sec") or []) + list(audio_beats_data.get("onset_times_sec") or []))
        }
    )
    peak_energy_times = [float(x) for x in (audio_beats_data.get("peak_energy_times") or [])]

    editor_cues = extract_in_camera_editor_cues(raw_segs)
    if editor_cues:
        atomic_write_text(project_dir / "02_index" / "editor_cues.json", json.dumps(editor_cues, indent=2) + "\n")
    cuts: list[EditCut] = []
    cut_notes: list[str] = [f"In-camera cue ({c['start']:.2f}s): {c['action']} -> {c['directive']}" for c in editor_cues]

    if raw_segs:
        clauses = _split_segment_into_word_clauses(raw_segs, min_pause_trim_sec=min_pause_trim_sec)
        kept_clauses, cut_notes = _trim_clause_fillers_and_false_starts(clauses)

        if cold_open_hook and len(kept_clauses) >= 2:
            # Promote highest-curiosity/question clause ONLY if strictly better than the opening line
            def _hook_score(cl: list[WordTimestamp]) -> int:
                txt = " ".join(w.word.lower() for w in cl)
                return sum(
                    w_val
                    for kw, w_val in (("?", 3), ("wonder", 2), ("capable", 2), ("problem", 1), ("never", 2), ("secret", 2))
                    if kw in txt
                )

            hook_idx = 0
            best_score = _hook_score(kept_clauses[0])
            for idx, cl in enumerate(kept_clauses[1:], start=1):
                score = _hook_score(cl)
                if score > best_score and 1.2 <= (cl[-1].end - cl[0].start) <= 6.0:
                    best_score = score
                    hook_idx = idx
            if hook_idx > 0 and best_score > _hook_score(kept_clauses[0]):
                promoted = kept_clauses.pop(hook_idx)
                kept_clauses.insert(0, promoted)
                cut_notes.append(f"Promoted curiosity cold-open hook: '{' '.join(w.word for w in promoted)}'")

        # Convert tight clauses into windows; never allow overlapping source windows (merge or clamp)
        windows: list[list[float]] = []
        max_src = main_raw.duration_sec or kept_clauses[-1][-1].end
        for cl in kept_clauses:
            st = max(0.0, cl[0].start - pad_sec)
            en = min(max_src, cl[-1].end + pad_sec)
            if en - st < 0.20:
                continue
            if windows and en > windows[-1][0] and st <= (windows[-1][1] + 0.14):
                windows[-1][1] = max(windows[-1][1], en)
            else:
                windows.append([st, en])

        # Guarantee zero unintended source overlap across consecutive windows
        clean_windows: list[list[float]] = []
        for st, en in windows:
            if clean_windows and en > clean_windows[-1][0] and st < clean_windows[-1][1]:
                st = clean_windows[-1][1]
            if (en - st) >= 0.20:
                clean_windows.append([round(st, 3), round(en, 3)])
        windows = clean_windows

        # Anti-arm-reach post-speech tail cutoff: cap trailing silence after final word at 0.15s
        if windows and main_raw.duration_sec > windows[-1][1]:
            tail_gap = main_raw.duration_sec - windows[-1][1]
            if tail_gap <= 0.15:
                windows[-1][1] = round(main_raw.duration_sec, 3)
            else:
                cut_notes.append(f"Anti-arm-reach tail cutoff: trimmed {tail_gap:.2f}s post-speech tail at {windows[-1][1]:.2f}s")

        zoom_cycle = ("smooth_push", "punch_in", "handheld_drift", "punch_in")
        punch_cue_times = [c["start"] for c in editor_cues if c["action"] == "punch_in"]
        all_raw_words = [w for seg in raw_segs for w in (seg.words or [])]
        _stress_words = frozenset(
            {
                "fascinated", "problems", "problem", "wonder", "capable", "grow", "growth",
                "properties", "property", "setup", "solutions", "solution", "opportunities",
                "never", "secret", "mistake", "stop", "but", "suddenly", "however", "free",
            }
        )
        _supported_non_cut_trans = ("whip", "flash_white", "light_leak")
        raw_fp = project_dir / main_raw.relative_path
        cached_face_track: dict[str, Any] | None = None
        if face_at_fn is None and raw_fp.is_file():
            try:
                from .face_detector import track_video_faces_yunet

                ft = track_video_faces_yunet(
                    raw_fp,
                    cfg,
                    sample_interval_sec=0.5,
                    allow_download=False,
                    cache_path=project_dir / "02_index" / f"face_track_{main_raw.clip_id}.json",
                )
                if ft.get("available"):
                    cached_face_track = ft
            except Exception:
                cached_face_track = None

        def _has_face_in_cut(s_t: float, e_t: float) -> bool:
            span = max(0.05, e_t - s_t)
            sample_ts = (s_t + 0.2 * span, s_t + 0.5 * span, s_t + 0.8 * span)
            if face_at_fn is not None:
                hits = 0
                for ts in sample_ts:
                    try:
                        dets = face_at_fn(raw_fp, ts, cfg)
                        if dets:
                            hits += 1
                    except Exception:
                        pass
                return hits >= 2
            if cached_face_track is not None:
                from .face_detector import sample_raw_face_at

                hits = sum(1 for ts in sample_ts if sample_raw_face_at(cached_face_track, ts).get("box") is not None)
                return hits >= 2
            return True

        _zoom_alt_cycle = ("punch_in", "smooth_push", "none", "handheld_drift")
        last_non_cut_t = -99.0
        cur_tl_t = 0.0
        for idx, (st, en) in enumerate(windows):
            prev_en = windows[idx - 1][1] if idx > 0 else st
            win_words = [w for w in all_raw_words if w.start >= (st - 0.05) and w.end <= (en + 0.05)]
            win_toks = {_clean_tok(w.word) for w in win_words}
            has_stress = bool(win_toks & _stress_words) or any(any(ch.isdigit() for ch in w.word) or "?" in w.word or "!" in w.word for w in win_words)
            is_topic_shift = idx > 0 and ((st - prev_en) >= 1.2 or bool(win_toks & {"but", "suddenly", "however", "see"}))
            has_punch_cue = any((st - 0.5) <= ct <= (en + 0.5) for ct in punch_cue_times)
            if use_audio_beats:
                has_energy_peak = any(st <= pt <= en for pt in peak_energy_times)
                has_stress_word = any(
                    (re.sub(r"[^a-zA-Z0-9]+", "", w.word).lower() in _STRESS_OR_PIVOT_WORDS)
                    or any(ch.isdigit() for ch in w.word)
                    or ("?" in w.word or "!" in w.word)
                    for w in win_words
                )
                zoom_val = "punch_in" if (has_punch_cue or has_energy_peak or has_stress_word or has_stress) else "smooth_push"
                # Snap punch_in cut start to nearest beat within ±120ms ONLY if it does not clip speech
                if zoom_val == "punch_in" and beat_grid_all and idx > 0:
                    snapped_st = snap_time_to_beat(st, beat_grid_all, all_raw_words, max_delta=0.120, protect_speech=True)
                    first_w_start = min((w.start for w in win_words), default=st)
                    prev_w_end = max((w.end for w in all_raw_words if w.end <= st + 0.02), default=prev_en)
                    if prev_w_end <= snapped_st <= first_w_start and snapped_st < en - 0.20:
                        st = snapped_st
            else:
                zoom_val = "punch_in" if (has_punch_cue or has_stress) else zoom_cycle[idx % len(zoom_cycle)]

            cut_has_face = _has_face_in_cut(st, en)
            if not cut_has_face:
                crop_val = "center_fill"
                zoom_val = "none"
            else:
                crop_val = "face_focus"
                # Enforce zoom variety: max 3 consecutive cuts may share identical zoom_punch
                if len(cuts) >= 3 and cuts[-1].zoom_punch == cuts[-2].zoom_punch == cuts[-3].zoom_punch == zoom_val:
                    next_alts = [z for z in _zoom_alt_cycle if z != zoom_val]
                    zoom_val = next_alts[idx % len(next_alts)]

            trans_val = "cut"
            if is_topic_shift and (cur_tl_t - last_non_cut_t) >= 5.0:
                trans_val = _supported_non_cut_trans[idx % len(_supported_non_cut_trans)]
                last_non_cut_t = cur_tl_t
            cuts.append(
                EditCut(
                    clip_id=main_raw.clip_id,
                    source_start=round(st, 3),
                    source_end=round(en, 3),
                    speed=1.0,
                    crop_mode=crop_val,  # type: ignore[arg-type]
                    zoom_punch=zoom_val,
                    transition_in=trans_val,  # type: ignore[arg-type]
                    is_topic_change=is_topic_shift,
                    cam_grade=grade,  # type: ignore[arg-type]
                )
            )
            cur_tl_t += (en - st)
    else:
        cuts.append(
            EditCut(
                clip_id=main_raw.clip_id,
                source_start=0.0,
                source_end=round(max(1.0, main_raw.duration_sec or 5.0), 3),
                crop_mode="face_focus",
                zoom_punch="smooth_push",
                cam_grade=grade,  # type: ignore[arg-type]
            )
        )

    remapped = time_remap(segments, cuts)
    words_txt_path = project_dir / "02_index" / "timeline_words.txt"
    atomic_write_text(words_txt_path, format_timeline_words(remapped))

    total_dur = sum((c.source_end - c.source_start) / c.speed for c in cuts)
    music_track = _pick_default_music(project_dir, cfg, brand_profile)
    if music_track == "ambient_bed" and style_targets:
        st_bpm = float(style_targets.get("median_bpm") or 0.0)
        st_intent = str(style_targets.get("primary_intent") or "")
        cand_bed = None
        if st_bpm >= 115.0 or st_intent in {"contrarian_hook", "educational_breakdown"}:
            cand_bed = "tech_pulse_bed"
        elif st_intent == "storytelling_case_study" or (0.0 < st_bpm < 95.0):
            cand_bed = "cinematic_tension_bed"
        if cand_bed and _call_with_target_format(resolve_music_path, cand_bed, project_dir, cfg, target_format=manifest.target_format) is not None:
            music_track = cand_bed
    if _call_with_target_format(resolve_music_path, music_track, project_dir, cfg, target_format=manifest.target_format) is None:
        music_track = "ambient_bed"

    keyframes = [
        MusicKeyframe(timeline_at=0.0, volume_db=-16.0),
        MusicKeyframe(timeline_at=round(min(total_dur * 0.25, 8.0), 2), volume_db=-20.0),
        MusicKeyframe(timeline_at=round(max(0.5, total_dur - 4.0), 2), volume_db=-14.0),
    ]

    def _pick_anchor_near(t_target: float) -> str | None:
        if not remapped:
            return None
        cands = [
            w
            for w in remapped
            if abs(w.out_start - t_target) <= 2.5 and len(re.sub(r"[^a-zA-Z0-9]+", "", w.word)) >= 3
        ]
        if not cands:
            cands = [w for w in remapped if len(re.sub(r"[^a-zA-Z0-9]+", "", w.word)) >= 1] or remapped
        safe_cands = [w for w in cands if w.out_start <= t_target + 0.75]
        best = min(safe_cands if safe_cands else cands, key=lambda w: abs(w.out_start - t_target))
        return re.sub(r"[^a-zA-Z0-9'-]+", "", best.word) or best.word

    # Restrained real transition SFX spaced >= 3.0s apart on cut boundaries
    sfx_list: list[SfxTrigger] = []
    sfx_cycle = ("swish", "whoosh", "whip_rl")
    cursor = 0.0
    last_sfx_t = -99.0
    for idx, c in enumerate(cuts):
        if idx > 0 and (cursor - last_sfx_t) >= 3.2:
            t_sfx = round(max(0.0, cursor - 0.12), 3)
            sfx_list.append(
                SfxTrigger(
                    sfx_name=sfx_cycle[len(sfx_list) % len(sfx_cycle)],
                    timeline_at=t_sfx,
                    volume_db=-13.0,
                    anchor_phrase=_pick_anchor_near(t_sfx),
                )
            )
            last_sfx_t = cursor
        cursor += (c.source_end - c.source_start) / c.speed

    has_burned = any(it.has_burned_captions for it in raw_items)
    bk_cfg = load_brand_kit(project_dir)
    is_shorts = manifest.target_format == "format_1_shorts"
    if has_burned:
        cap_style = "clean_minimal"
    elif manifest.target_format in {"format_2_youtube", "format_3_podcast"}:
        cap_style = "selective_emphasis"
    else:
        cap_style = "hormozi_pop"

    rationale = "Surgical word-gap & filler-trimmed scaffold"
    if cut_notes:
        rationale += ": " + "; ".join(cut_notes[:6])
    taste_mem = load_taste_memory(cfg)
    if taste_mem.get("lessons") or taste_mem.get("golden_examples"):
        rationale += f" | taste_memory(golden={len(taste_mem.get('golden_examples', []))})"
    patterns = load_failure_patterns(cfg)
    for rec_cat in patterns.get("recurring_categories", []):
        projs = patterns["by_category"][rec_cat]["projects"]
        print(f"[WARN] RECURRING_QA_FAILURE: category '{rec_cat}' failed in {len(projs)} projects ({', '.join(projs[:5])}).")
    from .council import DEFAULT_LEAD_EDITOR, select_council

    council_data = select_council(project_dir, target_format=manifest.target_format)
    council_slugs = [str(s["slug"]) for s in council_data.get("seats", []) if s.get("slug")]
    lead_slug = str(council_data.get("lead_editor") or DEFAULT_LEAD_EDITOR)

    blueprint = EditBlueprint(
        project_slug=manifest.project_slug,
        target_format=manifest.target_format,
        width=1080 if is_shorts else 1920,
        height=1920 if is_shorts else 1080,
        fps=30,
        cuts=cuts,
        sfx=sfx_list,
        music_track=music_track,
        music_duck_db=-18.5 if manifest.target_format != "format_3_podcast" else -22.0,
        music_keyframes=keyframes,
        caption_style=cap_style,  # type: ignore[arg-type]
        captions_on_broll_only=has_burned,
        unified_grade=grade,  # type: ignore[arg-type]
        cta_style=bk_cfg.cta_style,
        cta_keyword=bk_cfg.cta_keyword,
        mentor_council=council_slugs,
        lead_editor=lead_slug,
        creative_rationale=rationale,
    )

    # Auto-hydrate Tier 2 generated_* beats (and existing Tier 1 stock items) from build_beat_treatment_plan
    hydrated_cards: list[MotionOverlay] = []
    hydrated_brolls: list[BrollOverlay] = []
    manifest_index = manifest.by_id()
    if raw_segs and remapped:
        try:
            beat_plan = build_beat_treatment_plan(project_dir, manifest, segments, cfg, write_shortlist=False)
            plans_list = list(beat_plan.get("plans") or [])
        except Exception:
            plans_list = []

        _TPL_MAP: dict[str, str] = {
            "candles_draw": "growth_bars_scene",
            "liquidity_zone": "callout",
            "breakout_volume": "growth_bars_scene",
            "order_flow_ladder": "split_label",
            "flow_diagram": "split_label",
            "ticker_counter": "stat_card",
            "saas_metric_card": "stat_card",
            "heatmap_grid": "kinetic_slate",
            "scanner_line": "terminal_toast",
            "checklist_reveal": "numbered_card",
            "icon_pop": "glow_statement",
            "kinetic_text_bg": "kinetic_slate",
            "docu_chapter_slate": "title_card",
            "creator_callout_banner": "callout",
            "comparison_split_card": "split_label",
        }
        last_card_end = 0.0
        last_card_start = -999.0
        ref_targets = load_reference_targets(project_dir, manifest)
        global_card_cadence = float(ref_targets.get("card_cadence_sec", 40.0) or 40.0)
        cta_reserve_after = (total_dur - 2.8) if bk_cfg.cta_style != "none" else (total_dur - 0.1)
        for p_item in plans_list:
            ttype = str(p_item.get("treatment_type") or "")
            anchor = str(p_item.get("anchor_phrase") or "").strip()
            if not anchor:
                continue
            hit_t = find_phrase_time(remapped, anchor)
            if hit_t is None:
                continue
            if use_audio_beats and ttype == "licensed_stock" and beat_grid_all:
                hit_t = snap_time_to_beat(hit_t, beat_grid_all, remapped, max_delta=0.120, protect_speech=False)
            dur_p = max(1.2, min(3.2, float(p_item.get("duration_sec") or 2.0)))
            if ttype == "licensed_stock":
                cid_p = str(p_item.get("clip_id") or "")
                if cid_p and cid_p in manifest_index:
                    umode = str(p_item.get("usage_mode") or "fullscreen")
                    if umode not in {"fullscreen", "framed_landscape", "overlay_texture", "pip", "split_top_graphic", "pip_graphic", "speaker_slide", "podcast_dual_cam", "dual_cam"}:
                        umode = "fullscreen"
                    if hit_t + dur_p <= total_dur - 0.1 and not any(
                        hit_t < (b.timeline_start + b.duration) and (hit_t + dur_p) > b.timeline_start
                        for b in hydrated_brolls
                    ):
                        hydrated_brolls.append(
                            BrollOverlay(
                                clip_id=cid_p,
                                timeline_start=round(hit_t, 3),
                                duration=round(min(2.6, dur_p), 2),
                                placement=umode,  # type: ignore[arg-type]
                                usage_mode=umode,  # type: ignore[arg-type]
                                anchor_phrase=anchor,
                            )
                        )
            elif ttype.startswith("generated_"):
                gen_tpl = str(p_item.get("template") or "")
                mc_tpl = _TPL_MAP.get(gen_tpl, "callout")
                if (hit_t - last_card_start) < global_card_cadence:
                    continue
                if hit_t < last_card_end + 0.35:
                    continue
                if (hit_t + dur_p) > cta_reserve_after:
                    continue
                card_copy = extract_speech_card_copy(anchor, str(p_item.get("beat_text") or anchor), project_dir)
                if card_copy is None:
                    continue
                hl_txt, sub_txt = card_copy
                y_anch = "bottom" if manifest.target_format == "format_3_podcast" else "top"
                hydrated_cards.append(
                    MotionOverlay(
                        template=mc_tpl,  # type: ignore[arg-type]
                        timeline_start=round(hit_t, 3),
                        duration=round(dur_p, 2),
                        headline=hl_txt,
                        subtext=sub_txt,
                        accent_color=bk_cfg.accent,
                        y_anchor=y_anch,  # type: ignore[arg-type]
                        anchor_phrase=anchor,
                    )
                )
                last_card_end = hit_t + dur_p
                last_card_start = hit_t

        # Podcast dual-cam layout when 2+ raw camera items exist in manifest
        if manifest.target_format == "format_3_podcast" and len(raw_items) >= 2 and total_dur >= 6.0 and not hydrated_brolls:
            cam2 = raw_items[1]
            dur_cam = round(min(6.0, max(2.0, total_dur * 0.25)), 2)
            if (total_dur - 0.1) >= 2.0 and dur_cam <= (total_dur - 0.1):
                mid_t = round(total_dur * 0.30, 2)
                raw_mid = remapped[min(len(remapped) - 1, len(remapped) // 3)].word
                cand_mid = re.sub(r"[^a-zA-Z0-9'-]+", "", raw_mid)
                anchor_mid: str | None = cand_mid if re.sub(r"[^a-zA-Z0-9]+", "", cand_mid) else None
                if anchor_mid is None:
                    picked = _pick_anchor_near(mid_t)
                    if picked and re.sub(r"[^a-zA-Z0-9]+", "", picked):
                        anchor_mid = picked
                hit_mid = find_phrase_time(remapped, anchor_mid) if anchor_mid else None
                if hit_mid is None:
                    hit_mid = mid_t
                if (hit_mid + dur_cam) > (total_dur - 0.1):
                    hit_mid = max(0.0, round(total_dur - 0.1 - dur_cam, 3))
                if (hit_mid + dur_cam) <= (total_dur - 0.1 + 1e-6):
                    hydrated_brolls.append(
                        BrollOverlay(
                            clip_id=cam2.clip_id,
                            timeline_start=round(hit_mid, 3),
                            duration=dur_cam,
                            placement="podcast_dual_cam",
                            usage_mode="podcast_dual_cam",
                            anchor_phrase=anchor_mid,
                        )
                    )

    if hydrated_cards:
        blueprint.motion_cards = hydrated_cards
    if hydrated_brolls:
        blueprint.brolls = hydrated_brolls

    from .workflow_gates import select_catalog_effects_for_blueprint, write_storyboard_md

    fx_choices, fx_notes = select_catalog_effects_for_blueprint(
        blueprint, remapped, project_dir, target_format=manifest.target_format, cfg=cfg
    )
    if fx_choices:
        blueprint.effects = fx_choices
        blueprint.creative_rationale = (blueprint.creative_rationale + " | " + "; ".join(fx_notes)).strip(" |")
    if use_audio_beats:
        blueprint.music_keyframes = _compute_event_anchored_music_keyframes(
            total_dur, blueprint.cuts, blueprint.brolls, bk_cfg.cta_style
        )
        blueprint.music_dropouts = _compute_music_dropouts(remapped, blueprint.cuts, total_dur, max_dropouts=2)
        blueprint.sfx = _build_event_typed_sfx(blueprint, _pick_anchor_near, cooldown_sec=2.0)

    conformance = enforce_target_conformance(blueprint, project_dir, manifest, ref_targets, auto_trim=True)
    write_storyboard_md(project_dir, blueprint, manifest, remapped, conformance=conformance)
    draft_path = project_dir / "03_blueprint" / "edit_blueprint.draft.json"
    atomic_write_text(draft_path, blueprint.model_dump_json(indent=2))
    scaffold_beat_sheet(project_dir, manifest, segments, ref_targets, blueprint=blueprint, plans=plans_list if raw_segs and remapped else None)
    return blueprint, draft_path, words_txt_path


def enforce_target_conformance(
    blueprint: EditBlueprint,
    project_dir: Path,
    manifest: ProjectManifest,
    targets: dict[str, Any] | None = None,
    *,
    auto_trim: bool = True,
) -> dict[str, Any]:
    """
    Compare `blueprint` against `targets.json` (card_cadence_sec global, broll_pct, transition_mix,
    avg_shot_len_sec, min_speaker_ratio, effect count, and effect/card collisions).
    When `auto_trim=True`, drops lowest-scoring/colliding cards and effects to fit targets and logs drops.
    """
    _grade_fx = frozenset({"moody_grade", "golden_hour_slider", "cinema_bars_grain", "lut_cinema_grade", "bw_beat", "spotlight"})
    t = targets or load_reference_targets(project_dir, manifest)
    total_dur = max(0.1, sum((c.source_end - c.source_start) / max(0.01, c.speed) for c in blueprint.cuts))
    cadence = float(t.get("card_cadence_sec", 40.0) or 40.0)
    min_speaker_ratio = float(t.get("min_speaker_ratio", 0.40) or 0.40)
    broll_target = float(t.get("broll_pct_target", 0.45) or 0.45)
    max_fx = int(t.get("max_effects") or (8 if blueprint.target_format == "format_1_shorts" else max(8, int(round(total_dur / 60.0 * 2.0)))))

    dropped_log: list[str] = []
    violations: list[str] = []
    warnings: list[str] = []

    # 1. Global card cadence enforcement (one card per cadence globally, not per template)
    cards_sorted = sorted(list(blueprint.motion_cards), key=lambda m: float(m.timeline_start))
    kept_cards: list[MotionOverlay] = []
    last_c_t = -999.0
    max_cards = max(1, int(total_dur // max(1.0, cadence)) + 1) if total_dur >= 5.0 else 0
    for mc in cards_sorted:
        if (mc.timeline_start - last_c_t) < cadence or len(kept_cards) >= max_cards:
            if auto_trim:
                dropped_log.append(f"Dropped card '{mc.headline}'@{mc.timeline_start:.2f}s (cadence {cadence:.1f}s / max {max_cards})")
                continue
            violations.append(f"CARD_CADENCE_VIOLATION: '{mc.headline}'@{mc.timeline_start:.2f}s violates global cadence {cadence:.1f}s")
        kept_cards.append(mc)
        last_c_t = float(mc.timeline_start)
    if auto_trim and len(kept_cards) != len(blueprint.motion_cards):
        blueprint.motion_cards = kept_cards

    # 2. Effect count & card/B-roll/accent collision enforcement
    card_broll_spans = [(b.timeline_start, b.timeline_start + b.duration) for b in blueprint.brolls] + [
        (m.timeline_start, m.timeline_start + m.duration) for m in blueprint.motion_cards
    ]
    fx_sorted = sorted(list(blueprint.effects), key=lambda e: float(e.timeline_at))
    kept_fx: list[Any] = []
    last_accent_end = -10.0
    for ec in fx_sorted:
        is_grade = str(ec.effect_name or "").strip().lower() in _grade_fx
        collides_card = (not is_grade) and (ec.effect_name != "dm_cta") and any(
            ec.timeline_at < (s1 + 1.0) and (ec.timeline_at + ec.duration) > (s0 - 1.0)
            for s0, s1 in card_broll_spans
        )
        collides_accent = (not is_grade) and (ec.effect_name != "dm_cta") and (last_accent_end > -5.0) and (ec.timeline_at < last_accent_end + 1.0)
        over_cap = len(kept_fx) >= max_fx
        if collides_card or collides_accent or over_cap:
            reason = "collides_card_or_broll" if collides_card else ("collides_accent" if collides_accent else f"over_max_{max_fx}")
            if auto_trim:
                dropped_log.append(f"Dropped effect '{ec.effect_name}'@{ec.timeline_at:.2f}s ({reason})")
                continue
            violations.append(f"EFFECT_CONFORMANCE_VIOLATION: '{ec.effect_name}'@{ec.timeline_at:.2f}s ({reason})")
        kept_fx.append(ec)
        if not is_grade:
            last_accent_end = float(ec.timeline_at) + float(ec.duration)
    if auto_trim and len(kept_fx) != len(blueprint.effects):
        blueprint.effects = kept_fx

    # 3. Speaker ratio, B-roll %, avg shot length, transition mix telemetry
    fullscreen_broll_sec = sum(
        float(b.duration) for b in blueprint.brolls if b.placement in {"fullscreen", "framed_landscape"}
    )
    total_broll_sec = sum(float(b.duration) for b in blueprint.brolls)
    speaker_ratio = round(max(0.0, 1.0 - (fullscreen_broll_sec / total_dur)), 3)
    broll_pct = round(total_broll_sec / total_dur, 3)
    avg_shot = round(total_dur / max(1, len(blueprint.cuts)), 2)
    info_notes_conf: list[str] = []
    if speaker_ratio < min_speaker_ratio:
        if blueprint.brolls:
            info_notes_conf.append(
                f"MIN_SPEAKER_RATIO: {speaker_ratio:.2f} < {min_speaker_ratio:.2f} (info only: relevant B-roll sequence)"
            )
        else:
            violations.append(f"MIN_SPEAKER_RATIO: {speaker_ratio:.2f} < {min_speaker_ratio:.2f}")
    if broll_pct < (broll_target * 0.5):
        warnings.append(f"BROLL_PCT_BELOW_TARGET: actual={broll_pct:.2f} vs target={broll_target:.2f}")

    res = {
        "passed": len(violations) == 0,
        "violations": violations,
        "warnings": warnings,
        "info_notes": info_notes_conf,
        "dropped": dropped_log,
        "metrics": {
            "total_dur_sec": round(total_dur, 2),
            "card_count": len(blueprint.motion_cards),
            "card_cadence_sec": cadence,
            "effect_count": len(blueprint.effects),
            "max_effects": max_fx,
            "broll_pct": broll_pct,
            "broll_pct_target": broll_target,
            "speaker_ratio": speaker_ratio,
            "min_speaker_ratio": min_speaker_ratio,
            "avg_shot_len_sec": avg_shot,
        },
    }
    conf_path = project_dir / "03_blueprint" / "conformance.json"
    atomic_write_text(conf_path, json.dumps(res, indent=2))
    return res


def benchmark_references(project_dir: Path, manifest: ProjectManifest) -> dict[str, Any]:
    """Extract numeric pacing targets from `03_blueprint/targets.json` or `00_reference` / `reference` clips."""
    targets_p = project_dir / "03_blueprint" / "targets.json"
    if targets_p.is_file():
        try:
            loaded = json.loads(targets_p.read_text(encoding="utf-8"))
            if isinstance(loaded, dict) and "card_cadence_sec" in loaded:
                return loaded
        except Exception:
            pass
    is_shorts = manifest.target_format == "format_1_shorts"
    defaults: dict[str, Any] = {
        "source": "format_default",
        "avg_shot_len_sec": 3.2 if is_shorts else 7.0,
        "max_visual_hold_sec": 4.0 if is_shorts else 10.0,
        "card_cadence_sec": 10.0 if is_shorts else 40.0,
        "broll_pct_target": 0.45,
        "min_speaker_ratio": 0.40,
        "default_transition": "cut",
    }
    ref_items = [it for it in manifest.items if it.category == "reference" and it.duration_sec > 0.5]
    style_targets_p = project_dir / "02_index" / "style_targets.json"
    if style_targets_p.is_file():
        try:
            st = json.loads(style_targets_p.read_text(encoding="utf-8"))
            if isinstance(st, dict):
                for k in (
                    "avg_shot_len_sec",
                    "max_visual_hold_sec",
                    "card_cadence_sec",
                    "min_speaker_ratio",
                    "default_transition",
                    "recommended_grade",
                    "recommended_effects",
                    "primary_intent",
                    "source",
                ):
                    if k in st and st[k] is not None:
                        defaults[k] = st[k]
        except (OSError, json.JSONDecodeError):
            pass  # style_targets.json unreadable; keep format defaults
    if not ref_items:
        if defaults.get("source") == "format_default":
            from .config import load_config as _load_cfg

            golden_dir = _load_cfg().storage_root / "global_library" / "golden_examples"
            if golden_dir.is_dir():
                for gp in sorted(golden_dir.glob("*.json")):
                    try:
                        gst = json.loads(gp.read_text(encoding="utf-8"))
                        if isinstance(gst, dict):
                            for k in ("avg_shot_len_sec", "max_visual_hold_sec", "card_cadence_sec", "min_speaker_ratio", "default_transition"):
                                if k in gst and gst[k] is not None:
                                    defaults[k] = gst[k]
                            defaults["source"] = f"golden_examples:{gp.name}"
                            break
                    except (OSError, json.JSONDecodeError):
                        continue  # Malformed golden example JSON skipped; try next file
        return defaults

    mp_path = project_dir / "02_index" / "motion_profile.json"
    mp_data: dict[str, Any] = json.loads(mp_path.read_text(encoding="utf-8")) if mp_path.exists() else {}
    cut_intervals: list[float] = []
    for it in ref_items:
        prof = mp_data.get(it.clip_id, {}) if isinstance(mp_data, dict) else {}
        if isinstance(prof, dict) and float(prof.get("avg_cut_interval_sec") or 0.0) > 0.2:
            cut_intervals.append(float(prof["avg_cut_interval_sec"]))

    if cut_intervals:
        avg_shot = round(sum(cut_intervals) / len(cut_intervals), 2)
        defaults["avg_shot_len_sec"] = avg_shot
        defaults["max_visual_hold_sec"] = round(min(10.0 if not is_shorts else 5.0, max(3.0, avg_shot * 1.6)), 2)
        defaults["source"] = f"reference_telemetry ({len(cut_intervals)} clips)"
    else:
        defaults["source"] = f"reference_items ({len(ref_items)} clips)"
    return defaults


def scaffold_beat_sheet(
    project_dir: Path,
    manifest: ProjectManifest,
    segments: list[TranscriptSegment],
    ref_targets: dict[str, Any] | None = None,
    *,
    blueprint: EditBlueprint | None = None,
    plans: list[dict[str, Any]] | None = None,
) -> Path:
    """Scaffold `03_blueprint/beat_sheet.md` with reference targets and concrete visual intent rows (zero TODOs)."""
    targets = ref_targets or benchmark_references(project_dir, manifest)
    if blueprint is not None:
        fx_str = ", ".join(f"{e.effect_name}@{e.timeline_at:.2f}s" for e in blueprint.effects) or "none"
    else:
        fx_str = ", ".join(targets.get("recommended_effects") or []) or "none"
    lines = [
        f"# Beat Sheet — {manifest.project_slug} ({manifest.target_format})",
        "",
        "## Reference Pacing Targets",
        f"- **Source:** {targets['source']}",
        f"- **Target Avg Shot Length:** `{targets['avg_shot_len_sec']}s` (max hold `{targets['max_visual_hold_sec']}s`)",
        f"- **MotionCard Cooldown:** `>= {targets['card_cadence_sec']}s` (zero overlapping cards)",
        f"- **Min Speaker Presence:** `{int(targets['min_speaker_ratio'] * 100)}%` (no cutaways on emotional/key claims)",
        f"- **Default Transition:** `{targets.get('default_transition', 'cut')}` (`whip`/`flash_white` only at topic shifts)",
        f"- **Recommended Grade / Intent:** `{targets.get('recommended_grade', 'clean_creator')}` / `{targets.get('primary_intent', 'general_creator')}`",
        f"- **Recommended Effects:** `{fx_str}`",
        "",
        "## Sentence-by-Sentence Edit Intent",
        "",
        "| Time | What's said | Purpose (`hook`/`claim`/`proof`/`transition`/`CTA`) | Visual treatment (`talking_head`/`punch_in`/`broll`/`motion_card`/`needs_footage`) | Why |",
        "|---|---|---|---|---|",
    ]
    plan_list = list(plans or [])
    for idx, seg in enumerate(segments):
        txt = seg.text.replace("|", "/").strip()
        if not txt:
            continue
        purpose = "hook" if idx == 0 else ("CTA" if idx == len(segments) - 1 else "claim")
        matched_plan = next(
            (p for p in plan_list if float(p.get("start", 0.0)) < seg.end and float(p.get("end", 0.0)) > seg.start),
            None,
        )
        if matched_plan is not None:
            ttype = str(matched_plan.get("treatment_type") or "")
            if ttype == "needs_footage":
                vis = f"needs_footage ({matched_plan.get('usage_mode')})"
            elif ttype == "licensed_stock":
                vis = f"broll ({matched_plan.get('clip_id')})"
            elif ttype.startswith("generated_"):
                vis = f"motion_card ({matched_plan.get('template')})"
            else:
                vis = str(matched_plan.get("usage_mode") or "talking_head")
            why = str(matched_plan.get("reason") or "Speaker delivery aligned with pacing targets.").replace("|", "/")
        else:
            vis = "talking_head"
            why = "Opening hook on speaker." if idx == 0 else ("Closing CTA on speaker." if idx == len(segments) - 1 else "Maintain speaker presence and pacing.")
        lines.append(f"| `{seg.start:.2f}–{seg.end:.2f}` | {txt} | `{purpose}` | `{vis}` | {why} |")
    if len(lines) == 13:
        lines.append("| `0.00–0.00` | *(No transcript segments yet)* | `hook` | `talking_head` | Populate after watching proxy |")

    out_path = project_dir / "03_blueprint" / "beat_sheet.md"
    atomic_write_text(out_path, "\n".join(lines) + "\n")
    return out_path


def validate_transition_rules(blueprint: EditBlueprint, *, total_dur: float | None = None) -> list[str]:
    """
    Phase 3 transition discipline rules:
    - >= 4 distinct transition types per 60s (>= 3 distinct when total_dur < 45s and >= 3 cuts)
    - No more than 2 consecutive identical non-cut presets
    - light_leak and glow_burst only allowed at topic changes (is_topic_change=True)
    - Hard cut stays default for punchlines (is_punchline=True must use 'cut')
    """
    cuts = list(blueprint.cuts or [])
    if len(cuts) <= 1:
        return []
    if total_dur is None:
        total_dur = sum((c.source_end - c.source_start) / max(0.01, c.speed) for c in cuts)

    errors: list[str] = []
    presets = [getattr(c, "transition_preset", None) or c.transition_in for c in cuts]
    boundary_presets = presets[1:]
    distinct = set(presets)  # includes 'cut' and transitions

    min_distinct = 4 if total_dur >= 45.0 else (3 if len(cuts) >= 4 else len(distinct))
    if len(cuts) >= 4 and len(distinct) < min_distinct:
        errors.append(
            f"TRANSITION_VARIETY_LOW: {len(distinct)} distinct transition type(s) ({sorted(distinct)}), "
            f"requires >= {min_distinct} for {total_dur:.1f}s timeline."
        )

    consec = 1
    for i in range(1, len(boundary_presets)):
        if boundary_presets[i] == boundary_presets[i - 1] and boundary_presets[i] != "cut":
            consec += 1
            if consec > 2:
                errors.append(
                    f"CONSECUTIVE_TRANSITION_PRESET: '{boundary_presets[i]}' used {consec}x consecutively (max 2)."
                )
        else:
            consec = 1

    for idx, c in enumerate(cuts):
        p = getattr(c, "transition_preset", None) or c.transition_in
        if p in {"light_leak", "glow_burst"} and not getattr(c, "is_topic_change", False):
            errors.append(
                f"TRANSITION_TOPIC_ONLY: cut[{idx}] uses '{p}' without is_topic_change=True."
            )
        if getattr(c, "is_punchline", False) and p != "cut":
            errors.append(
                f"PUNCHLINE_NOT_HARD_CUT: cut[{idx}] marked is_punchline=True must stay 'cut' (got '{p}')."
            )
    return errors


CROSSFADE_PRESETS: frozenset[str] = frozenset({"dissolve", "crossfade", "blur_through"})


def validate_no_same_angle_crossfade(blueprint: EditBlueprint) -> list[str]:
    """
    Phase 5 Transition Rule: prohibit `dissolve`, `blur_through`, or `crossfade` between two shots
    of the same take/angle (`prev.clip_id == cur.clip_id`), unless `is_topic_change=True` or a B-roll
    boundary sits within 0.40s of the cut join. Recommend `cut` or `punch_in` instead.
    """
    cuts = list(blueprint.cuts or [])
    if len(cuts) <= 1:
        return []
    broll_bounds: list[tuple[float, float]] = [
        (float(b.timeline_start), float(b.timeline_start + b.duration)) for b in (blueprint.brolls or [])
    ]
    errors: list[str] = []
    t_cur = 0.0
    for idx, c in enumerate(cuts):
        dur = (c.source_end - c.source_start) / max(0.01, c.speed)
        if idx > 0:
            prev_c = cuts[idx - 1]
            preset = getattr(c, "transition_preset", None) or c.transition_in
            if preset in CROSSFADE_PRESETS and prev_c.clip_id == c.clip_id:
                is_topic = bool(getattr(c, "is_topic_change", False))
                near_broll = any(
                    abs(bs - t_cur) <= 0.40 or abs(be - t_cur) <= 0.40 or (bs - 0.15 <= t_cur <= be + 0.15)
                    for bs, be in broll_bounds
                )
                if not is_topic and not near_broll:
                    errors.append(
                        f"SAME_ANGLE_CROSSFADE: cut[{idx}] @{t_cur:.2f}s uses '{preset}' on same take '{c.clip_id}' "
                        f"without B-roll boundary or topic change; use 'cut' or scale 'punch_in' instead."
                    )
        t_cur += dur
    return errors


def review_blueprint_pacing(
    blueprint: EditBlueprint,
    ref_targets: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Pre-render Edit Review gate checking density, speaker presence, card spacing, and template limits."""
    is_shorts = blueprint.target_format == "format_1_shorts"
    max_hold = float((ref_targets or {}).get("max_visual_hold_sec") or (5.0 if is_shorts else 10.0))
    warnings: list[str] = []

    # Build timeline cut intervals & measure total duration + non-cut transitions
    cursor = 0.0
    visual_events: list[float] = [0.0]
    non_cut_count = 0
    for idx, c in enumerate(blueprint.cuts):
        dur = (c.source_end - c.source_start) / max(0.01, c.speed)
        if idx > 0:
            visual_events.append(cursor)
            if c.transition_in != "cut":
                non_cut_count += 1
        cursor += dur
    total_dur = max(0.1, cursor)
    visual_events.append(total_dur)

    # Fullscreen & full-frame B-roll coverage & visual change timestamps
    broll_dur = 0.0
    for br in blueprint.brolls:
        visual_events.extend([br.timeline_start, br.timeline_start + br.duration])
        if br.placement in {"fullscreen", "framed_landscape", "parallax_25d", "screen_zoom", "split_screen", "split_left", "split_right", "split_top_graphic"}:
            broll_dur += br.duration
    speaker_ratio = max(0.0, 1.0 - (broll_dur / total_dur))
    if speaker_ratio < 0.30:
        warnings.append(f"LOW_SPEAKER_PRESENCE: {speaker_ratio * 100:.1f}% on speaker (minimum 30%).")

    # MotionCard spacing, overlaps, and template caps
    cards = sorted(blueprint.motion_cards, key=lambda m: m.timeline_start)
    tpl_counts: dict[str, int] = {}
    for i, mc in enumerate(cards):
        visual_events.append(mc.timeline_start)
        tpl_counts[mc.template] = tpl_counts.get(mc.template, 0) + 1
        if i > 0:
            prev = cards[i - 1]
            if mc.timeline_start < (prev.timeline_start + prev.duration):
                warnings.append(f"OVERLAPPING_CARDS: '{prev.headline}' and '{mc.headline}' overlap around {mc.timeline_start:.2f}s.")
            elif (mc.timeline_start - prev.timeline_start) < 10.0:
                warnings.append(f"CARD_COOLDOWN: '{mc.headline}' starts {mc.timeline_start - prev.timeline_start:.1f}s after '{prev.headline}' (<10s).")

    if tpl_counts.get("sunburst_collage", 0) > 2:
        warnings.append(f"TEMPLATE_CAP: sunburst_collage used {tpl_counts['sunburst_collage']}x (max 2).")
    if tpl_counts.get("glow_statement", 0) > 3:
        warnings.append(f"TEMPLATE_CAP: glow_statement used {tpl_counts['glow_statement']}x (max 3).")

    # Max visual hold check
    events = sorted(set(round(t, 2) for t in visual_events))
    max_gap = max((events[i + 1] - events[i] for i in range(len(events) - 1)), default=0.0)
    if max_gap > max_hold:
        warnings.append(f"LONG_VISUAL_HOLD: {max_gap:.1f}s without visual change (target <= {max_hold:.1f}s).")

    # Transition discipline
    if len(blueprint.cuts) > 2 and (non_cut_count / (len(blueprint.cuts) - 1)) > 0.50:
        warnings.append(f"EXCESS_TRANSITIONS: {non_cut_count}/{len(blueprint.cuts) - 1} cuts use non-cut transitions (default to 'cut').")

    return {
        "passed": len(warnings) == 0,
        "duration_sec": round(total_dur, 2),
        "speaker_ratio": round(speaker_ratio, 3),
        "broll_ratio": round(broll_dur / total_dur, 3),
        "cards_per_minute": round(len(cards) / max(0.1, total_dur / 60.0), 2),
        "max_visual_hold_sec": round(max_gap, 2),
        "card_count": len(cards),
        "broll_count": len(blueprint.brolls),
        "warnings": warnings,
    }


def load_design_system() -> dict[str, Any]:
    """Load the locked motion design system specification."""
    ds_path = Path(__file__).resolve().parent / "design_system.json"
    return json.loads(ds_path.read_text(encoding="utf-8")) if ds_path.exists() else {}


_TRADING_CONCEPT_CLASSES = frozenset(
    {
        "price_move",
        "order_flow",
        "key_levels",
        "heatmap_data",
        "institutional",
        "protection_risk",
        "saas_metrics",
        "docuseries_chapter",
    }
)

_CARD_FILLER_WORDS = _STOPWORDS | _LEADING_FILLERS | frozenset(
    {
        "literally", "helps", "help", "thing", "things", "stuff", "something", "everything",
        "nothing", "anything", "today", "tomorrow", "yesterday", "always", "never", "really",
        "actually", "basically", "suddenly", "working", "comes", "come", "make", "makes",
        "made", "throws", "wish", "hope", "kept", "keep", "keeps", "also", "every", "same",
        "next", "new", "good", "great", "best", "right", "now", "see", "guys", "way", "time",
        "look", "watch", "know", "think", "wonder", "capable", "feel", "want", "need",
        "bahut", "zyada", "abhi", "jaise", "kaise", "kyun", "kya", "matlab", "dekho", "bhai",
    }
)

_TRADING_NICHE_TERMS = frozenset(
    {
        "trading", "trader", "nifty", "banknifty", "forex", "stock", "stocks", "candlestick",
        "orderflow", "order flow", "institutional", "footprints", "price levels", "market",
        "liquidity", "breakout", "support", "resistance", "crypto", "options",
        "futures", "scalping", "swing", "bid", "ask", "pips", "drawdown",
    }
)


def is_trading_niche(project_dir: Path, brand_kit: BrandKitConfig, segments: list[TranscriptSegment]) -> bool:
    """Return True only when brand_kit/brand.json or transcript explicitly indicates trading/finance."""
    if getattr(brand_kit, "is_trading_client", False):
        return True
    bname = (getattr(brand_kit, "brand_name", "") or "").lower()
    if any(t in bname for t in ("trade", "trading", "nifty", "forex", "capital", "invest")):
        return True
    transcript_blob = " ".join(str(s.text or "") for s in segments).lower()
    hits = sum(
        1
        for t in _TRADING_NICHE_TERMS
        if (t in transcript_blob if " " in t else bool(re.search(r"\b" + re.escape(t) + r"\b", transcript_blob)))
    )
    return hits >= 2


def extract_speech_card_copy(
    anchor: str,
    beat_text: str,
    project_dir: Path,
) -> tuple[str, str] | None:
    """
    Build speech-grounded `(headline, subtext)` for a MotionCard.
    Rejects filler/stop words and <4-letter words (unless numeric/claim).
    Never falls back to `concept_class.title()`; subtext comes from facts.json or transcript or is empty.
    """
    def _valid_hl(cand: str) -> bool:
        clean = re.sub(r"[^a-zA-Z0-9%$+\- ]+", "", cand).strip()
        if not clean:
            return False
        toks = [t for t in clean.lower().split() if t]
        if not toks:
            return False
        if len(toks) == 1:
            t = toks[0]
            has_digit = any(ch.isdigit() for ch in t)
            if not has_digit and (len(t) < 4 or t in _CARD_FILLER_WORDS):
                return False
            return True
        return any(any(ch.isdigit() for ch in t) or (len(t) >= 4 and t not in _CARD_FILLER_WORDS) for t in toks)

    hl = re.sub(r"[^a-zA-Z0-9%$+\- ]+", "", anchor).strip()
    if not _valid_hl(hl):
        hl = ""
        for raw_w in beat_text.split():
            cand = re.sub(r"[^a-zA-Z0-9%$+\-]+", "", raw_w).strip()
            if _valid_hl(cand):
                hl = cand
                break
    if not hl:
        return None

    sub = ""
    facts_p = project_dir / "01_input" / "facts.json"
    if facts_p.is_file():
        try:
            raw_f = json.loads(facts_p.read_text(encoding="utf-8"))
            entries = raw_f.get("facts", []) if isinstance(raw_f, dict) else (raw_f if isinstance(raw_f, list) else [])
            for ent in entries:
                if isinstance(ent, dict) and str(ent.get("source") or "").strip():
                    val = str(ent.get("label") or ent.get("claim") or ent.get("value") or "").strip()
                    if val and hl.lower() in val.lower():
                        sub = val[:80]
                        break
        except Exception:
            sub = ""
    if not sub:
        words = [re.sub(r"[^a-zA-Z0-9'-]+", "", w) for w in beat_text.split()]
        words = [w for w in words if w]
        for idx, w in enumerate(words):
            if w.lower() == hl.lower():
                lo = max(0, idx - 1)
                hi = min(len(words), idx + 3)
                frag = " ".join(words[lo:hi])
                if len(frag.split()) >= 2 and frag.lower() != hl.lower():
                    sub = frag[:80]
                break
    return hl.upper()[:40], sub


def load_taste_memory(cfg: EditorConfig) -> dict[str, Any]:
    """Load `global_library/lessons.md` and list `global_library/golden_examples/` before planning."""
    lib_root = cfg.storage_root / "global_library"
    lessons_path = lib_root / "lessons.md"
    golden_dir = lib_root / "golden_examples"
    lessons = lessons_path.read_text(encoding="utf-8") if lessons_path.exists() else ""
    examples = sorted(p.name for p in golden_dir.iterdir() if p.is_file() and p.suffix.lower() in {".mp4", ".md"}) if golden_dir.exists() else []
    return {"lessons": lessons, "golden_examples": examples}


def log_qa_failure(cfg: EditorConfig, project_slug: str, category: str, note: str) -> Path:
    """Append a categorized QA failure (`broll_relevance`/`pacing`/`typography`/`audio`/`framing`) to `failure_log.jsonl`."""
    log_path = cfg.storage_root / "global_library" / "failure_log.jsonl"
    log_path.parent.mkdir(parents=True, exist_ok=True)
    entry = json.dumps({"project": project_slug, "category": category, "note": note})
    with log_path.open("a", encoding="utf-8") as fh:
        fh.write(entry + "\n")
    return log_path


def load_failure_patterns(cfg: EditorConfig) -> dict[str, Any]:
    """Read `failure_log.jsonl`, group failures by category and distinct project, and flag >=3 project recurrences."""
    log_path = cfg.storage_root / "global_library" / "failure_log.jsonl"
    by_cat: dict[str, dict[str, Any]] = {}
    if log_path.is_file():
        for raw_line in log_path.read_text(encoding="utf-8", errors="ignore").splitlines():
            line = raw_line.strip()
            if not line:
                continue
            try:
                row = json.loads(line)
            except json.JSONDecodeError:
                continue  # Ignore partial/corrupted JSONL lines
            if not isinstance(row, dict):
                continue
            cat = str(row.get("category") or "").strip() or "unknown"
            proj = str(row.get("project") or "").strip() or "unknown"
            bucket = by_cat.setdefault(cat, {"count": 0, "projects": set()})
            bucket["count"] += 1
            bucket["projects"].add(proj)
    formatted: dict[str, dict[str, Any]] = {}
    recurring: list[str] = []
    for cat, data in sorted(by_cat.items()):
        projs = sorted(data["projects"])
        formatted[cat] = {"count": data["count"], "projects": projs}
        if len(projs) >= 3:
            recurring.append(cat)
    return {"by_category": formatted, "recurring_categories": recurring}


def generate_hook_variants(segments: list[TranscriptSegment], max_variants: int = 3) -> list[dict[str, Any]]:
    """Suggest A/B/C opening hook candidates by ranking transcript lines with numbers, questions, or contrast."""
    variants: list[dict[str, Any]] = []
    for idx, seg in enumerate(segments):
        txt = seg.text.strip()
        if not txt or (seg.end - seg.start) < 1.2:
            continue
        score = 1.0
        if idx == 0:
            score += 0.4
        if any(ch.isdigit() for ch in txt):
            score += 0.8
        if "?" in txt or any(k in txt.lower() for k in ("why", "but", "never", "secret", "mistake", "risk")):
            score += 0.6
        variants.append(
            {
                "variant": chr(65 + len(variants)),
                "clip_id": seg.clip_id,
                "source_start": seg.start,
                "source_end": min(seg.end, seg.start + 5.0),
                "text": txt,
                "score": round(score, 2),
            }
        )
    variants.sort(key=lambda v: v["score"], reverse=True)
    for i, v in enumerate(variants[:max_variants]):
        v["variant"] = chr(65 + i)
    return variants[:max_variants]


def score_broll_candidates(
    beat_text: str,
    items: list[Any],
    *,
    min_score: float = 0.25,
    shortlist_scores: dict[str, float] | None = None,
    project_dir: Path | None = None,
    cfg: EditorConfig | None = None,
) -> dict[str, Any]:
    """Score candidate B-rolls against a spoken beat via Hybrid BM25 + Semantic RRF, resolution, visual quality, and motion."""
    from .hybrid_search import hybrid_rank_candidates
    from .visual_qa import check_broll_visual_quality

    beat_tokens = {_clean_tok(t) for t in beat_text.split() if len(_clean_tok(t)) >= 3 and _clean_tok(t) not in _STOPWORDS}
    broll_items = [it for it in items if getattr(it, "category", "") in {"broll_drive", "broll_stock"}]
    rejected_vq: list[dict[str, Any]] = []
    if project_dir is not None:
        filtered_items: list[Any] = []
        for it in broll_items:
            rel = str(getattr(it, "relative_path", "") or "")
            clip_p = (Path(project_dir) / rel) if rel else None
            if clip_p and clip_p.is_file():
                vq = check_broll_visual_quality(clip_p, cfg=cfg)
                if not vq.get("passed", True):
                    rejected_vq.append({"clip_id": it.clip_id, "reasons": vq.get("reasons", [])})
                    continue
            filtered_items.append(it)
        broll_items = filtered_items
    if not broll_items:
        return {"decision": "NO_BROLL_STAY_ON_SPEAKER", "top_score": 0.0, "candidates": [], "rejected_visual_quality": rejected_vq}

    docs: list[dict[str, Any]] = []
    item_by_id: dict[str, Any] = {}
    sl_map = shortlist_scores or {}
    for it in broll_items:
        desc = " ".join(
            [
                str(getattr(it, "orig_filename", "") or ""),
                str(getattr(it, "clip_id", "") or ""),
                str(getattr(it, "title", "") or ""),
                str(getattr(it, "description", "") or ""),
                " ".join(getattr(it, "tags", []) or []),
                str(getattr(it, "ocr_text", "") or ""),
                str(getattr(it, "transcript", "") or ""),
            ]
        ).strip()
        dense_val = getattr(it, "clip_score", None)
        if dense_val is None and it.clip_id in sl_map:
            dense_val = sl_map[it.clip_id]
        docs.append(
            {
                "id": it.clip_id,
                "text": desc,
                "dense_score": dense_val,
            }
        )
        item_by_id[it.clip_id] = (it, desc)

    rrf_ranked = hybrid_rank_candidates(beat_text, docs)
    scored: list[dict[str, Any]] = []
    for row in rrf_ranked:
        cid = row["id"]
        it, desc = item_by_id[cid]
        clip_tokens = {_clean_tok(t) for t in re.split(r"[^a-zA-Z0-9]+", desc) if len(_clean_tok(t)) >= 3}
        overlap = len(beat_tokens & clip_tokens)
        kw_score = min(1.0, overlap / max(1, min(3, len(beat_tokens)))) if beat_tokens else 0.0
        has_signal = (overlap > 0) or (row["bm25_score"] > 0.0) or (row["dense_score"] > 0.08)
        hybrid_rel = row["rrf_score"] if has_signal else 0.0
        rel_score = max(kw_score, hybrid_rel * 0.85) if has_signal else 0.0

        w = int(getattr(it, "width", 0) or 0)
        res_score = 1.0 if w >= 1280 else (0.5 if w >= 720 else 0.1)
        mot_score = min(1.0, float(getattr(it, "motion_score", 0.5) or 0.5))
        total = round(0.55 * rel_score + 0.30 * res_score + 0.15 * mot_score, 3) if has_signal else round(0.30 * res_score + 0.15 * mot_score, 3)
        # Never let a zero-signal clip clear a relevance threshold purely via resolution/motion
        if not has_signal:
            total = min(total, max(0.0, min_score - 0.05))
        scored.append(
            {
                "clip_id": cid,
                "score": total,
                "literal_match": overlap > 0,
                "kw_overlap": overlap,
                "rrf_score": row["rrf_score"],
                "bm25_score": row["bm25_score"],
                "width": w,
            }
        )
    # Preserve literal-only B-roll rule: literal keyword overlap outranks non-literal/abstract matches
    scored.sort(key=lambda x: (1 if x["literal_match"] else 0, x["score"]), reverse=True)
    top = scored[0] if scored and scored[0]["score"] >= min_score else None
    return {
        "decision": top["clip_id"] if top else "NO_BROLL_STAY_ON_SPEAKER",
        "top_score": top["score"] if top else 0.0,
        "candidates": scored[:5],
        "rejected_visual_quality": rejected_vq,
    }


def enforce_blueprint_broll_quality(
    blueprint: EditBlueprint,
    manifest: ProjectManifest,
    project_dir: Path,
    remapped_words: list[Any] | None = None,
    cfg: EditorConfig | None = None,
) -> tuple[EditBlueprint, dict[str, Any]]:
    """
    Stage 0c: Run `check_broll_visual_quality` on B-roll already placed in `blueprint.brolls`.
    Auto-replace any failing clip from remaining quality-passing candidates in `manifest`,
    preserving relevance & logging replacements to `03_blueprint/broll_quality_audit.json`.
    """
    from .visual_qa import check_broll_visual_quality
    from .workflow_gates import atomic_write_text

    bp = blueprint.model_copy(deep=True)
    by_id = manifest.by_id()
    words = list(remapped_words or [])
    used_ids = {b.clip_id for b in bp.brolls}
    replacements: list[dict[str, Any]] = []
    checked = 0

    for idx, br in enumerate(bp.brolls):
        it = by_id.get(br.clip_id)
        if it is None:
            continue
        clip_p = project_dir / str(it.relative_path or "")
        if not clip_p.is_file():
            continue
        checked += 1
        vq = check_broll_visual_quality(clip_p, cfg=cfg)
        if vq.get("passed", True):
            continue
        s_t = float(br.timeline_start)
        e_t = s_t + float(br.duration)
        span_words = [str(w.word) for w in words if float(w.out_start) >= s_t - 0.5 and float(w.out_start) <= e_t + 0.5]
        phrase = " ".join(span_words).strip() or str(br.anchor_phrase or "coding project")
        avail_items = [
            cand for cand in manifest.items
            if cand.category in {"broll_drive", "broll_stock"} and cand.clip_id not in used_ids
        ]
        if not avail_items:
            avail_items = [cand for cand in manifest.items if cand.category in {"broll_drive", "broll_stock"} and cand.clip_id != br.clip_id]
        ranked = score_broll_candidates(phrase, avail_items, min_score=0.0, project_dir=project_dir, cfg=cfg)
        cands = ranked.get("candidates") or []
        if cands:
            new_id = str(cands[0]["clip_id"])
            old_id = br.clip_id
            br.clip_id = new_id
            used_ids.add(new_id)
            replacements.append({
                "index": idx,
                "old_clip_id": old_id,
                "new_clip_id": new_id,
                "reasons": vq.get("reasons", []),
                "spoken_phrase": phrase,
                "new_score": cands[0].get("score"),
            })
        else:
            replacements.append({
                "index": idx,
                "old_clip_id": br.clip_id,
                "new_clip_id": None,
                "reasons": vq.get("reasons", []),
                "spoken_phrase": phrase,
                "note": "no_passing_replacement_available",
            })

    audit = {"checked": checked, "replaced_count": sum(1 for r in replacements if r.get("new_clip_id")), "replacements": replacements}
    atomic_write_text(project_dir / "03_blueprint" / "broll_quality_audit.json", json.dumps(audit, indent=2) + "\n", encoding="utf-8")
    return bp, audit


def audit_beat_sheet_coverage(project_dir: Path, blueprint: EditBlueprint) -> list[str]:
    """Verify `03_blueprint/beat_sheet.md` exists and has zero TODO placeholders."""
    bs_path = project_dir / "03_blueprint" / "beat_sheet.md"
    if not bs_path.exists():
        return ["MISSING_BEAT_SHEET: 03_blueprint/beat_sheet.md not found (run `plan` first)."]
    txt = bs_path.read_text(encoding="utf-8")
    todo_count = len(re.findall(r"\btodo\b|<!--\s*todo", txt, flags=re.IGNORECASE))
    if todo_count > 0:
        return [f"UNFILLED_BEAT_SHEET: {todo_count} beat rows still have TODO placeholders."]
    return []


VISUAL_TREATMENTS_PATH = TOOLS_DIR / "visual_treatments.json"


def load_visual_treatments(path: Path = VISUAL_TREATMENTS_PATH) -> dict[str, Any]:
    """Load the strict spoken-concept -> visual-treatment catalog."""
    if not path.is_file():
        return {"catalog": [], "speaker_variations": ["punch_in", "alternate_crop"]}
    return json.loads(path.read_text(encoding="utf-8"))


def _pick_spoken_anchor_word(beat_text: str, keywords: list[str] | None = None) -> str:
    """Pick a content word (noun, verb, or number) from `beat_text`; never return function/stopwords."""
    low = beat_text.lower()
    for kw in keywords or []:
        kw_toks = [re.sub(r"[^a-zA-Z0-9'-]+", "", w).lower() for w in kw.split()]
        if not kw_toks or all(t in _STOPWORDS for t in kw_toks):
            continue
        if kw.lower() in low:
            m = re.search(r"\b" + re.escape(kw) + r"\b", beat_text, flags=re.IGNORECASE) or re.search(
                re.escape(kw), beat_text, flags=re.IGNORECASE
            )
            if m:
                return m.group(0).strip()
    tokens = [re.sub(r"[^a-zA-Z0-9.%'-]+", "", w).strip(".-'") for w in beat_text.split()]
    tokens = [t for t in tokens if t]
    # Prefer numeric figures or substantive words (>= 3 chars) not in English/Hinglish stoplist
    numbers = [t for t in tokens if any(ch.isdigit() for ch in t) and t.lower() not in _STOPWORDS]
    if numbers:
        return numbers[0]
    salient = [t for t in tokens if len(t) >= 3 and t.lower() not in _STOPWORDS]
    if salient:
        return max(salient, key=lambda t: (len(t) >= 5, len(t)))
    return "chart"


def _subsegment_beat(
    beat: dict[str, Any],
    segments: list[TranscriptSegment],
    *,
    min_sub_sec: float = 2.0,
    max_sub_sec: float = 4.0,
) -> list[dict[str, Any]]:
    """
    Split any beat longer than `max_sub_sec` (4.0s) into visual sub-beats of 2.0-4.0s,
    snapping near word timestamps when available so every visual unit runs <= 4.0s.
    """
    import math

    b_start = float(beat["start"])
    b_end = float(beat["end"])
    b_dur = round(b_end - b_start, 2)
    b_text = str(beat.get("text") or "").strip()
    if b_dur <= max_sub_sec:
        return [
            {
                "beat_id": beat["beat_id"],
                "sub_beat_id": f"{beat['beat_id']}_01",
                "start": round(b_start, 2),
                "end": round(b_end, 2),
                "text": b_text,
            }
        ]

    # Collect words inside this beat window
    beat_words: list[WordTimestamp] = []
    for seg in segments:
        for w in seg.words or []:
            if w.end > b_start - 0.05 and w.start < b_end + 0.05:
                beat_words.append(w)

    n_units = max(2, int(math.ceil(b_dur / max_sub_sec)))
    while n_units > 1 and (b_dur / float(n_units)) < min_sub_sec:
        n_units -= 1

    boundaries: list[float] = [round(b_start, 2)]
    for k in range(1, n_units):
        prev_t = boundaries[-1]
        remaining_units = n_units - k
        lo_bound = max(prev_t + min_sub_sec, b_end - remaining_units * max_sub_sec)
        hi_bound = min(prev_t + max_sub_sec, b_end - remaining_units * min_sub_sec)
        ideal_t = b_start + (b_dur * k) / float(n_units)
        split_t = min(max(ideal_t, lo_bound), hi_bound) if lo_bound <= hi_bound else ideal_t
        if beat_words and lo_bound <= hi_bound:
            cands = [float(w.end) for w in beat_words if lo_bound <= float(w.end) <= hi_bound]
            if cands:
                split_t = min(cands, key=lambda wt: abs(wt - ideal_t))
        boundaries.append(round(split_t, 2))
    boundaries.append(round(b_end, 2))

    sub_beats: list[dict[str, Any]] = []
    for i in range(len(boundaries) - 1):
        s_t, e_t = boundaries[i], boundaries[i + 1]
        if beat_words:
            sub_toks = [w.word for w in beat_words if (w.start + w.end) * 0.5 >= s_t - 0.02 and (w.start + w.end) * 0.5 <= e_t + 0.02]
            sub_txt = " ".join(sub_toks).strip()
        else:
            words_all = b_text.split()
            if words_all:
                i0 = int(round((i / float(len(boundaries) - 1)) * len(words_all)))
                i1 = int(round(((i + 1) / float(len(boundaries) - 1)) * len(words_all)))
                sub_txt = " ".join(words_all[i0:max(i0 + 1, i1)]).strip()
            else:
                sub_txt = b_text
        if not sub_txt:
            sub_txt = b_text
        sub_beats.append(
            {
                "beat_id": beat["beat_id"],
                "sub_beat_id": f"{beat['beat_id']}_{i + 1:02d}",
                "start": s_t,
                "end": e_t,
                "text": sub_txt,
                "parent_text": b_text,
            }
        )
    return sub_beats


def _is_speaker_visible_plan(item: dict[str, Any]) -> bool:
    """Return True when the visual unit keeps the speaker visible (no fullscreen cutaway/graphic)."""
    umode = str(item.get("usage_mode") or "").lower()
    ttype = str(item.get("treatment_type") or "").lower()
    if umode in {"fullscreen", "parallax_25d", "screen_zoom", "framed_landscape"}:
        return False
    if umode in {"split_top_graphic", "punch_in", "alternate_crop", "pip_graphic", "pip", "pip_top", "pip_top_left", "pip_top_right", "split_left", "split_right"}:
        return True
    return ttype in {"speaker_stay", "speaker_variation"}


def measure_no_flat_hold(
    plans: list[dict[str, Any]],
    *,
    window_sec: float = 3.0,
) -> dict[str, Any]:
    """
    Compute per-second visual difference metric on the planned timeline.
    Fails (`passed=False`) if ANY `3s` window has zero visual change (flat hold >= 3s
    on a single unvaried speaker frame or repeated static unit).
    """
    if not plans:
        return {"passed": True, "per_second_deltas": [], "flat_hold_windows": [], "total_seconds": 0}

    start_0 = min(float(p["start"]) for p in plans)
    end_n = max(float(p["end"]) for p in plans)
    total_sec = max(1, int(round(end_n - start_0)))

    per_sec_states: list[tuple[str, float]] = []
    for sec in range(total_sec):
        t_mid = start_0 + sec + 0.5
        active = next(
            (p for p in plans if float(p["start"]) <= t_mid < float(p["end"])),
            plans[-1],
        )
        unit_id = str(active.get("sub_beat_id") or active.get("beat_id") or "")
        ttype = str(active.get("treatment_type") or "")
        umode = str(active.get("usage_mode") or "")
        tpl = str(active.get("template") or active.get("clip_id") or umode)
        dur = float(active.get("duration_sec") or 0.0)
        # Active graphic/motion/punch-in change produces visual delta inside unit; pure long speaker_stay >=3s does not
        is_flat_unit = (ttype == "speaker_stay" and umode not in {"punch_in", "alternate_crop"} and dur >= 3.0)
        sig = f"{unit_id}|{ttype}|{umode}|{tpl}"
        internal_delta = 0.0 if is_flat_unit else 1.0
        per_sec_states.append((sig, internal_delta))

    per_second_deltas: list[dict[str, Any]] = []
    for sec, (sig, internal_delta) in enumerate(per_sec_states):
        cut_delta = 1.0 if (sec == 0 or sig != per_sec_states[sec - 1][0]) else 0.0
        score = round(max(cut_delta, internal_delta), 2)
        per_second_deltas.append({"sec": sec, "state": sig, "frame_diff": score})

    win_len = max(2, int(round(window_sec)))
    flat_windows: list[dict[str, Any]] = []
    if len(per_second_deltas) >= win_len:
        for i in range(0, len(per_second_deltas) - win_len + 1):
            win = per_second_deltas[i : i + win_len]
            # Check if zero boundary transition AND zero internal motion across all seconds in window
            same_state = len({w["state"] for w in win}) == 1
            zero_motion = all(w["frame_diff"] <= 0.05 for w in win)
            if same_state and zero_motion:
                flat_windows.append({"start_sec": i, "end_sec": i + win_len, "state": win[0]["state"]})
    # Also flag any explicit single plan unit exceeding 4.0s fullscreen or >= 3.0s speaker_stay
    for p in plans:
        if float(p.get("duration_sec") or 0.0) > 4.05 and str(p.get("usage_mode") or "") == "fullscreen":
            flat_windows.append(
                {
                    "start_sec": p["start"],
                    "end_sec": p["end"],
                    "state": f"fullscreen_over_4s:{p.get('template') or p.get('sub_beat_id')}",
                }
            )

    return {
        "passed": len(flat_windows) == 0,
        "total_seconds": total_sec,
        "per_second_deltas": per_second_deltas,
        "flat_hold_windows": flat_windows,
    }


def _detect_screen_rectangle_heuristic(frame_bgr: Any) -> bool:
    """Cheap OpenCV/NumPy screen/monitor contour detector for raw-frame subject inspection."""
    try:
        import cv2
        import numpy as np

        if frame_bgr is None or not hasattr(frame_bgr, "shape"):
            return False
        h, w = frame_bgr.shape[:2]
        img_area = float(max(1, h * w))
        gray = cv2.cvtColor(frame_bgr, cv2.COLOR_BGR2GRAY) if len(frame_bgr.shape) == 3 else frame_bgr
        edges = cv2.Canny(cv2.GaussianBlur(gray, (5, 5), 0), 50, 150)
        contours, _ = cv2.findContours(edges, cv2.RETR_LIST, cv2.CHAIN_APPROX_SIMPLE)
        for cnt in contours:
            area = float(cv2.contourArea(cnt))
            if area < 0.08 * img_area or area > 0.92 * img_area:
                continue
            peri = cv2.arcLength(cnt, True)
            approx = cv2.approxPolyDP(cnt, 0.04 * peri, True)
            if len(approx) == 4 and cv2.isContourConvex(approx):
                return True
        # Secondary rectangular interior contrast check (bright bezel around dark screen or bright screen window)
        med = float(np.median(gray))
        p95 = float(np.percentile(gray, 95))
        if p95 - med >= 80.0 and float(edges.mean()) > 1.5:
            return True
    except Exception:
        return False
    return False


def _inspect_raw_frame_for_subject(
    project_dir: Path,
    manifest: ProjectManifest,
    subject_phrase: str,
    t_start: float,
    t_end: float,
    cfg: EditorConfig,
    *,
    local_only: bool = False,
) -> dict[str, Any]:
    """Check raw video frames across [t_start, t_end] via vision LLM or screen-rectangle heuristic before flagging NEEDS FOOTAGE."""
    t_lo = float(t_start)
    t_hi = max(t_lo + 0.1, float(t_end))
    span = t_hi - t_lo
    t_mid = round(0.5 * (t_lo + t_hi), 2)
    sample_ts = sorted({round(t_lo + 0.15 * span, 2), t_mid, round(t_hi - 0.15 * span, 2)})
    raw_items = [it for it in manifest.items if it.category == "raw" and it.media_kind == "video"]
    if not raw_items:
        return {"shown": False, "t": t_mid, "method": "no_raw"}
    raw_fp = project_dir / raw_items[0].relative_path
    if not raw_fp.is_file():
        return {"shown": False, "t": t_mid, "method": "missing_raw"}

    sampled_frames: list[tuple[float, Path, Any]] = []
    tmp_dir = project_dir / "temp"
    tmp_dir.mkdir(parents=True, exist_ok=True)
    for ts in sample_ts:
        jpg = tmp_dir / f"raw_inspect_{int(ts * 100)}.jpg"
        frame_bgr = None
        try:
            import cv2

            cap = cv2.VideoCapture(str(raw_fp))
            if cap.isOpened():
                cap.set(cv2.CAP_PROP_POS_MSEC, ts * 1000.0)
                ok, img = cap.read()
                if ok and img is not None:
                    frame_bgr = img
                    cv2.imwrite(str(jpg), img)
                cap.release()
        except Exception:
            frame_bgr = None

        if not jpg.is_file() and cfg.ffmpeg_bin:
            from .config import run_subprocess

            res = run_subprocess(
                [str(cfg.ffmpeg_bin), "-y", "-ss", f"{ts:.3f}", "-i", str(raw_fp), "-frames:v", "1", "-q:v", "3", str(jpg)],
                timeout=15,
            )
            if res.returncode == 0 and jpg.is_file():
                try:
                    import cv2

                    frame_bgr = cv2.imread(str(jpg))
                except Exception:
                    frame_bgr = None
        sampled_frames.append((ts, jpg, frame_bgr))

    mid_jpg = next((jpg for ts, jpg, _ in sampled_frames if ts == t_mid and jpg.is_file()), None)
    env_local = os.environ.get("LOCAL_ONLY", "").strip().lower() in {"1", "true", "yes"}
    if mid_jpg is not None and not local_only and not env_local:
        try:
            from .llm_router import call_role, inspect_env_key_names

            if any(bool(v.get("configured")) for v in inspect_env_key_names().values()):
                v_resp = call_role(
                    "vision",
                    prompt=(
                        f"Inspect this raw video frame at {t_mid:.2f}s. Does it already show '{subject_phrase}' "
                        "(e.g. a computer screen, app UI, workspace setup, desk, or referenced object)? "
                        "Reply ONLY JSON: {\"shown\": true/false, \"reason\": \"...\"}."
                    ),
                    image_paths=[mid_jpg],
                    max_tokens=150,
                    temperature=0.1,
                    cfg=cfg,
                )
                if v_resp.get("ok"):
                    m_j = re.search(r"\{.*\}", str(v_resp.get("text") or ""), re.S)
                    if m_j:
                        parsed = json.loads(m_j.group(0))
                        if isinstance(parsed, dict) and parsed.get("shown") is True:
                            return {"shown": True, "t": t_mid, "method": "vision_llm"}
        except Exception:
            pass

    if subject_phrase.lower() in {"setup", "screen", "laptop", "desk", "dashboard", "properties", "square foot", "product", "office"}:
        for ts, _jpg, frame_bgr in sampled_frames:
            if frame_bgr is not None and _detect_screen_rectangle_heuristic(frame_bgr):
                return {"shown": True, "t": ts, "method": "screen_rect_heuristic"}
    return {"shown": False, "t": t_mid, "method": "not_found"}


def build_beat_treatment_plan(
    project_dir: Path,
    manifest: ProjectManifest,
    segments: list[TranscriptSegment],
    cfg: EditorConfig | None = None,
    *,
    write_shortlist: bool = True,
    raw_duration: float | None = None,
    local_only: bool = False,
) -> dict[str, Any]:
    """
    Phase 4b + QuickFix Treatment Ladder:
    - Splits every beat > 4.0s into 2-4s sub-beats (`sub_beats`).
    - Enforces fullscreen generated graphic <= 4.0s.
    - Ensures speaker stays visible (no fullscreen cutaway) >= 40% of total runtime.
    - Selects English/Hinglish content-word anchors (stoplist filtered).
    - Alternates split_top_graphic, punch_in/alternate_crop, kinetic_text_bg, and templates.
    - Validates `measure_no_flat_hold` (fails if any 3s window lacks visual change).
    """
    from .broll_sourcing import evaluate_hard_rejects, split_transcript_into_beats
    from .config import load_config
    from .graphics_broll import _load_sourced_fact

    cfg = cfg or load_config()
    catalog_data = load_visual_treatments()
    catalog = list(catalog_data.get("catalog") or [])
    bk_cfg = load_brand_kit(project_dir)
    if not is_trading_niche(project_dir, bk_cfg, segments):
        catalog = [e for e in catalog if str(e.get("concept_class") or "") not in _TRADING_CONCEPT_CLASSES]
    rules = dict(catalog_data.get("rules") or {})
    min_sub = float(rules.get("sub_beat_min_sec", 2.0))
    max_sub = float(rules.get("sub_beat_max_sec", 4.0))
    min_speaker_pct = float(rules.get("min_speaker_visible_pct", 40.0))
    list(catalog_data.get("speaker_variations") or ["punch_in", "alternate_crop"])

    raw_beats = split_transcript_into_beats(segments)
    sub_beats: list[dict[str, Any]] = []
    for rb in raw_beats:
        sub_beats.extend(_subsegment_beat(rb, segments, min_sub_sec=min_sub, max_sub_sec=max_sub))

    out_w = 1080 if manifest.target_format == "format_1_shorts" else 1920
    out_h = 1920 if manifest.target_format == "format_1_shorts" else 1080
    has_fact = _load_sourced_fact(project_dir) is not None

    stock_pool = [it for it in manifest.items if it.category in {"broll_stock", "broll_drive"} and it.source != "generated"]
    used_stock_ids: set[str] = set()
    used_templates: list[str] = []
    treatment_types_used: set[str] = set()
    plans: list[dict[str, Any]] = []

    speaker_var_idx = 0
    total_runtime = sum(max(0.0, float(sb["end"]) - float(sb["start"])) for sb in sub_beats)
    speaker_vis_sec = 0.0
    elapsed_plan_sec = 0.0
    last_tpl = ""
    last_mode = ""
    last_concept_class = ""
    use_relevance = bool(getattr(cfg, "p0_broll_relevance", True))
    shortlist_scores: dict[str, float] = {}
    if use_relevance:
        sl_path = project_dir / "05_research" / "BROLL_SHORTLIST.md"
        if sl_path.is_file():
            try:
                for line in sl_path.read_text(encoding="utf-8", errors="ignore").splitlines():
                    m_cid = re.search(r"\b((?:stock|broll|ai)_\d+|raw_\d+)\b", line)
                    m_sc = re.search(r"(?:score|clip_score)\s*[:=]\s*([0-9]+(?:\.[0-9]+)?)", line, re.IGNORECASE)
                    if m_cid and m_sc:
                        shortlist_scores[m_cid.group(1)] = float(m_sc.group(1))
            except Exception:
                pass

    for idx, sb in enumerate(sub_beats):
        dur = round(float(sb["end"]) - float(sb["start"]), 2)
        text = str(sb["text"] or "").strip()
        anchor_context = str(sb.get("parent_text") or text)
        words_count = len([w for w in text.split() if w.strip()])
        is_punchline = (words_count <= 3 and dur <= 3.0)

        # Compute running speaker ratio to guarantee >= 40% speaker visibility across the reel
        need_speaker_now = (total_runtime > 0) and (
            (speaker_vis_sec / max(0.01, elapsed_plan_sec or dur)) < (min_speaker_pct / 100.0 + 0.05)
        )
        chosen: dict[str, Any] | None = None

        # Tier 1: Licensed stock/archival passing all hard gates (avoid fullscreen if we need speaker time)
        if use_relevance:
            from .stock_finder import recommended_usage_for_dims

            eligible_cands: list[tuple[Any, str]] = []
            for it in stock_pool:
                if it.clip_id in used_stock_ids:
                    continue
                errs = evaluate_hard_rejects(it, out_w, out_h, used_stock_ids, requested_mode="auto")
                if errs:
                    continue
                umode = recommended_usage_for_dims(it.width, it.height)
                if umode == "fullscreen" and (dur > 4.0 or need_speaker_now):
                    continue
                if umode in {"fullscreen", "framed_landscape", "pip", "overlay_texture"}:
                    eligible_cands.append((it, umode))
            if eligible_cands:
                scored_res = score_broll_candidates(
                    text,
                    [it for it, _ in eligible_cands],
                    min_score=0.25,
                    shortlist_scores=shortlist_scores,
                )
                win_id = scored_res.get("decision")
                if win_id and win_id != "NO_BROLL_STAY_ON_SPEAKER":
                    win_pair = next(((it, um) for it, um in eligible_cands if it.clip_id == win_id), None)
                    if win_pair is not None:
                        it, umode = win_pair
                        used_stock_ids.add(it.clip_id)
                        treatment_types_used.add("licensed_stock")
                        chosen = {
                            "beat_id": sb["beat_id"],
                            "sub_beat_id": sb["sub_beat_id"],
                            "start": sb["start"],
                            "end": sb["end"],
                            "duration_sec": dur,
                            "tier": 1,
                            "treatment_type": "licensed_stock",
                            "usage_mode": umode,
                            "clip_id": it.clip_id,
                            "template": None,
                            "anchor_phrase": _pick_spoken_anchor_word(text),
                            "score": scored_res.get("top_score", 0.0),
                            "reason": (
                                f"Tier 1 relevance-scored stock '{it.clip_id}' "
                                f"(score={scored_res.get('top_score', 0.0):.3f}, {it.source or it.category}, {umode}) passes all gates."
                            ),
                        }
        else:
            for it in stock_pool:
                if it.clip_id in used_stock_ids:
                    continue
                errs = evaluate_hard_rejects(it, out_w, out_h, used_stock_ids, requested_mode="auto")
                if errs:
                    continue
                from .stock_finder import recommended_usage_for_dims

                umode = recommended_usage_for_dims(it.width, it.height)
                if umode == "fullscreen" and (dur > 4.0 or need_speaker_now):
                    continue
                if umode in {"fullscreen", "framed_landscape", "pip", "overlay_texture"}:
                    used_stock_ids.add(it.clip_id)
                    treatment_types_used.add("licensed_stock")
                    chosen = {
                        "beat_id": sb["beat_id"],
                        "sub_beat_id": sb["sub_beat_id"],
                        "start": sb["start"],
                        "end": sb["end"],
                        "duration_sec": dur,
                        "tier": 1,
                        "treatment_type": "licensed_stock",
                        "usage_mode": umode,
                        "clip_id": it.clip_id,
                        "template": None,
                        "anchor_phrase": _pick_spoken_anchor_word(text),
                        "reason": f"Tier 1 licensed stock '{it.clip_id}' ({it.source or it.category}, {umode}) passes all gates.",
                    }
                    break

        # Concrete object/topic with no literal stock/library match -> explicit needs_footage slot (never invent a card)
        _concrete_terms = (
            "square foot", "properties", "property", "setup", "laptop", "desk",
            "screen", "dashboard", "office", "building", "apartment", "house", "product",
        )
        low_text = text.lower()
        matched_concrete = next((ct for ct in _concrete_terms if re.search(r"\b" + re.escape(ct) + r"\b", low_text)), None)
        if chosen is None and matched_concrete:
            anchor_cf = _pick_spoken_anchor_word(text, [matched_concrete]) or matched_concrete
            raw_check = _inspect_raw_frame_for_subject(
                project_dir,
                manifest,
                matched_concrete,
                float(sb["start"]),
                float(sb["end"]),
                cfg,
                local_only=local_only,
            )
            if raw_check.get("shown"):
                t_raw = float(raw_check.get("t") or sb["start"])
                vis_lbl = f"shown in raw footage @ {t_raw:.2f}s"
                chosen = {
                    "beat_id": sb["beat_id"],
                    "sub_beat_id": sb["sub_beat_id"],
                    "start": sb["start"],
                    "end": sb["end"],
                    "duration_sec": dur,
                    "tier": 1,
                    "treatment_type": "raw_visual_shown",
                    "usage_mode": "raw_frame",
                    "clip_id": None,
                    "template": None,
                    "needs_footage": False,
                    "shown_in_raw": True,
                    "raw_timestamp_sec": t_raw,
                    "visual_note": vis_lbl,
                    "anchor_phrase": anchor_cf,
                    "beat_text": text,
                    "reason": f"Subject '{matched_concrete}' {vis_lbl} ({raw_check.get('method', 'heuristic')}).",
                }
            else:
                chosen = {
                    "beat_id": sb["beat_id"],
                    "sub_beat_id": sb["sub_beat_id"],
                    "start": sb["start"],
                    "end": sb["end"],
                    "duration_sec": dur,
                    "tier": 1,
                    "treatment_type": "needs_footage",
                    "usage_mode": "screen_recording_or_client_library",
                    "clip_id": None,
                    "template": None,
                    "needs_footage": True,
                    "anchor_phrase": anchor_cf,
                    "beat_text": text,
                    "reason": f"Concrete subject ('{matched_concrete}') named in speech with no literal stock/library match — needs footage (screen-recording / client-library).",
                }

        # Short beats/punchlines OR speaker cadence alternation -> speaker variation (punch_in / alternate_crop)
        if chosen is None and (is_punchline or (need_speaker_now and idx % 2 == 1)):
            punch_modes = [v for v in ("punch_in", "alternate_crop") if v != last_mode] or ["punch_in"]
            var = punch_modes[speaker_var_idx % len(punch_modes)]
            speaker_var_idx += 1
            treatment_types_used.add("speaker_variation")
            anchor = _pick_spoken_anchor_word(text) or _pick_spoken_anchor_word(anchor_context)
            chosen = {
                "beat_id": sb["beat_id"],
                "sub_beat_id": sb["sub_beat_id"],
                "start": sb["start"],
                "end": sb["end"],
                "duration_sec": dur,
                "tier": 3,
                "treatment_type": "speaker_variation",
                "usage_mode": var,
                "clip_id": None,
                "template": None,
                "anchor_phrase": anchor,
                "reason": f"Speaker visible cadence ({var}) anchored to '{anchor}' (maintains >=40% speaker visibility).",
            }

        # Tier 2: Generated graphic from visual_treatments.json (fullscreen <= 4.0s; prefer split_top_graphic when speaker needed)
        if chosen is None:
            low = (text + " " + anchor_context).lower()
            ranked_classes: list[tuple[float, dict[str, Any]]] = []
            for entry in catalog:
                kws = [str(k).lower() for k in (entry.get("keywords") or [])]
                hits = float(sum(1 for k in kws if k in low))
                cclass = str(entry.get("concept_class") or "")
                if use_relevance and last_concept_class and cclass == last_concept_class:
                    hits -= 100.0
                ranked_classes.append((hits, entry))
            ranked_classes.sort(key=lambda pair: pair[0], reverse=True)

            # First look for templates not used yet; fallback to templates not equal to last_tpl
            for allow_reuse in (False, True):
                if chosen is not None:
                    break
                for _hits, entry in ranked_classes:
                    if chosen is not None:
                        break
                    blocked_tpls = set(entry.get("requires_fact_for") or []) if not has_fact else set()
                    for tpl in entry.get("templates") or []:
                        if tpl in blocked_tpls or tpl == last_tpl:
                            continue
                        if not allow_reuse and tpl in used_templates:
                            continue
                        layouts = list(entry.get("preferred_layouts") or ["split_top_graphic"])
                        if need_speaker_now or dur > 4.0:
                            # Keep speaker visible on bottom half when fullscreen budget is tight or dur > 4s
                            layout = "split_top_graphic" if "split_top_graphic" in layouts or need_speaker_now else "pip_graphic"
                        else:
                            cand_layouts = [l for l in layouts if l != last_mode] or layouts
                            layout = cand_layouts[idx % len(cand_layouts)]
                        if layout == "fullscreen" and dur > 4.0:
                            layout = "split_top_graphic"
                        used_templates.append(tpl)
                        if tpl in {"candles_draw", "liquidity_zone", "breakout_volume", "order_flow_ladder"}:
                            ttype = "generated_chart"
                        elif tpl in {"flow_diagram", "heatmap_grid", "scanner_line", "checklist_reveal", "icon_pop"}:
                            ttype = "generated_diagram"
                        else:
                            ttype = "generated_kinetic_card"
                        treatment_types_used.add(ttype)
                        anchor = _pick_spoken_anchor_word(text, entry.get("keywords"))
                        if anchor.lower() in _STOPWORDS:
                            anchor = _pick_spoken_anchor_word(anchor_context, entry.get("keywords"))
                        chosen = {
                            "beat_id": sb["beat_id"],
                            "sub_beat_id": sb["sub_beat_id"],
                            "start": sb["start"],
                            "end": sb["end"],
                            "duration_sec": dur,
                            "tier": 2,
                            "treatment_type": ttype,
                            "concept_class": entry.get("concept_class"),
                            "usage_mode": layout,
                            "clip_id": None,
                            "template": tpl,
                            "anchor_phrase": anchor,
                            "beat_text": text,
                            "reason": f"Tier 2 catalog '{entry.get('concept_class')}' -> '{tpl}' ({layout}) anchored to '{anchor}'.",
                        }
                        break

        # Tier 3 fallback: Speaker variation (never a flat hold >= 3s)
        if chosen is None:
            var = "punch_in" if last_mode != "punch_in" else "alternate_crop"
            treatment_types_used.add("speaker_variation")
            anchor = _pick_spoken_anchor_word(text)
            chosen = {
                "beat_id": sb["beat_id"],
                "sub_beat_id": sb["sub_beat_id"],
                "start": sb["start"],
                "end": sb["end"],
                "duration_sec": dur,
                "tier": 3,
                "treatment_type": "speaker_variation",
                "usage_mode": var,
                "clip_id": None,
                "template": None,
                "anchor_phrase": anchor,
                "reason": f"Tier 3 speaker variation '{var}' anchored to '{anchor}' (no flat hold).",
            }

        chosen["speaker_visible"] = _is_speaker_visible_plan(chosen)
        if chosen["speaker_visible"]:
            speaker_vis_sec += dur
        elapsed_plan_sec += dur
        last_tpl = str(chosen.get("template") or "")
        last_mode = str(chosen.get("usage_mode") or "")
        last_concept_class = str(chosen.get("concept_class") or "")
        plans.append(chosen)

    # Final pass safety check: if speaker_visible_pct < 40%, flip longest fullscreen items to split_top_graphic
    speaker_pct = round((100.0 * speaker_vis_sec / total_runtime) if total_runtime > 0 else 100.0, 2)
    if total_runtime > 0 and speaker_pct < min_speaker_pct:
        for p in sorted(plans, key=lambda x: x["duration_sec"], reverse=True):
            if p.get("usage_mode") == "fullscreen":
                p["usage_mode"] = "split_top_graphic"
                p["speaker_visible"] = True
                p["reason"] += " [auto-adjusted fullscreen->split_top_graphic for >=40% speaker visibility]"
                speaker_vis_sec += float(p["duration_sec"])
                speaker_pct = round(100.0 * speaker_vis_sec / total_runtime, 2)
                if speaker_pct >= min_speaker_pct:
                    break

    flat_check = measure_no_flat_hold(plans, window_sec=3.0)
    lines = [
        f"# Beat Treatment Ladder Shortlist — `{manifest.project_slug}` ({out_w}x{out_h})",
        "",
        f"- **Sub-beats:** {len(plans)} (from {len(raw_beats)} transcript beats, every visual unit `<= 4.0s`)",
        f"- **Speaker Visible:** {speaker_pct:.1f}% (`>= {min_speaker_pct:.0f}%` gate: {'PASS' if speaker_pct >= min_speaker_pct else 'FAIL'})",
        f"- **No Flat Hold (>=3s):** {'PASS' if flat_check['passed'] else 'FAIL'}",
        "",
    ]
    for p in plans:
        lines.append(f"## {p['sub_beat_id']} (`{p['start']:.2f}s - {p['end']:.2f}s`, `{p['duration_sec']:.2f}s`)")
        lines.append(f"- **Treatment:** `{p['treatment_type']}` | Mode: `{p['usage_mode']}` | Speaker Visible: `{p['speaker_visible']}` | Template: `{p.get('template') or 'N/A'}` | Anchor: `{p['anchor_phrase']}`")
        lines.append(f"- **Reason:** {p['reason']}")
        lines.append("")

    needs_footage_slots = [
        {
            "beat_id": p["beat_id"],
            "start": p["start"],
            "end": p["end"],
            "anchor_phrase": p.get("anchor_phrase"),
            "slot_type": p.get("usage_mode"),
            "reason": p.get("reason"),
        }
        for p in plans
        if p.get("treatment_type") == "needs_footage"
    ]
    raw_shown_slots = [
        {
            "beat_id": p["beat_id"],
            "start": p["start"],
            "end": p["end"],
            "anchor_phrase": p.get("anchor_phrase"),
            "shown_in_raw": True,
            "raw_timestamp_sec": p.get("raw_timestamp_sec"),
            "status_label": p.get("visual_note"),
            "reason": p.get("reason"),
        }
        for p in plans
        if p.get("shown_in_raw")
    ]
    atomic_write_text(project_dir / "03_blueprint" / "needs_footage.json", json.dumps(needs_footage_slots, indent=2))
    atomic_write_text(project_dir / "03_blueprint" / "raw_visual_matches.json", json.dumps(raw_shown_slots, indent=2))
    summary = {
        "raw_beats_count": len(raw_beats),
        "beats_count": len(plans),
        "speaker_visible_sec": round(speaker_vis_sec, 2),
        "total_duration_sec": round(total_runtime, 2),
        "speaker_visible_pct": speaker_pct,
        "speaker_gate_passed": speaker_pct >= min_speaker_pct,
        "flat_holds_over_3s": len(flat_check["flat_hold_windows"]),
        "no_flat_hold_passed": flat_check["passed"],
        "flat_hold_windows": flat_check["flat_hold_windows"],
        "per_second_deltas": flat_check["per_second_deltas"],
        "distinct_treatment_types": sorted(treatment_types_used),
        "templates_used": sorted(set(used_templates)),
        "needs_footage": needs_footage_slots,
        "raw_visual_matches": raw_shown_slots,
        "plans": plans,
    }
    if write_shortlist:
        shortlist_path = project_dir / "05_research" / "BROLL_SHORTLIST.md"
        atomic_write_text(shortlist_path, "\n".join(lines))
        summary["shortlist_path"] = str(shortlist_path)
    return summary


def snap_layout_changes_to_phrases(
    blueprint: EditBlueprint,
    remapped_words: list[RemappedWord],
    *,
    max_shift_sec: float = 0.30,
    words_per_chunk: int = 3,
    min_phrase_sec: float = 0.55,
    max_fullscreen_sec: float | None = None,
) -> tuple[EditBlueprint, list[str]]:
    """
    Phase 1 (Fix A): Snap layout changes (B-roll starts/ends and motion card starts/ends)
    to the nearest phrase or safe word boundary within +/-`max_shift_sec` (default 0.30s)
    without moving any cut off a word boundary or making an anchor phrase pre-spoken.
    """
    if not remapped_words or (not blueprint.brolls and not blueprint.motion_cards):
        return blueprint, []

    bp = blueprint.model_copy(deep=True)
    # Build natural base phrase chunks (pause- and punctuation-aware, no hard-cut splits)
    base_phrases: list[list[RemappedWord]] = []
    cur: list[RemappedWord] = []
    for rw in remapped_words:
        if cur and (rw.out_start - cur[-1].out_end) > 0.45:
            base_phrases.append(cur)
            cur = []
        cur.append(rw)
        ends_sent = rw.word.strip().endswith((".", "?", "!"))
        if len(cur) >= words_per_chunk or ends_sent:
            base_phrases.append(cur)
            cur = []
    if cur:
        if len(cur) == 1 and base_phrases:
            base_phrases[-1].extend(cur)
        else:
            base_phrases.append(cur)

    # Merge any tiny trailing/1-word phrase into neighbor before boundary extraction
    merged_phrases: list[list[RemappedWord]] = []
    for ph in base_phrases:
        if (len(ph) < 2 or (ph[-1].out_end - ph[0].out_start) < min_phrase_sec) and merged_phrases:
            merged_phrases[-1].extend(ph)
        else:
            merged_phrases.append(ph)
    base_phrases = merged_phrases

    # Candidate start boundaries: (time, priority_penalty, kind)
    # Priority 0 = exact phrase start; 1 = safe intra-phrase split (>=2 words & >=0.55s on each half)
    phrase_start_cands: list[tuple[float, float]] = [(round(ph[0].out_start, 3), 0.0) for ph in base_phrases]
    phrase_end_cands: list[tuple[float, float]] = []
    for idx_p, ph in enumerate(base_phrases):
        p_end = ph[-1].out_end
        if idx_p + 1 < len(base_phrases):
            nxt_s = base_phrases[idx_p + 1][0].out_start
            # End strictly at p_end (<= next phrase start) so layout transitions never bleed 20ms into the next phrase
            b_e = min(p_end, nxt_s)
            phrase_end_cands.append((round(b_e, 3), 0.0))
        else:
            phrase_end_cands.append((round(p_end, 3), 0.0))

    word_split_starts: list[tuple[float, float]] = []
    word_split_ends: list[tuple[float, float]] = []
    for ph in base_phrases:
        for split_i in range(2, len(ph) - 1):
            l_part, r_part = ph[:split_i], ph[split_i:]
            l_dur = l_part[-1].out_end - l_part[0].out_start
            r_dur = r_part[-1].out_end - r_part[0].out_start
            if len(l_part) >= 2 and len(r_part) >= 2 and l_dur >= min_phrase_sec and r_dur >= min_phrase_sec:
                word_split_starts.append((round(r_part[0].out_start, 3), 0.06))
                word_split_ends.append((round(l_part[-1].out_end, 3), 0.06))

    all_start_cands = phrase_start_cands + word_split_starts
    all_end_cands = phrase_end_cands + word_split_ends

    def _find_anchor_span(anchor_phrase: str, approx_t: float) -> tuple[float, float] | None:
        toks = [re.sub(r"[^\w]+", "", t.lower()) for t in (anchor_phrase or "").split() if re.sub(r"[^\w]+", "", t.lower())]
        if not toks:
            return None
        matches: list[tuple[float, float, float]] = []
        norm_words = [re.sub(r"[^\w]+", "", w.word.lower()) for w in remapped_words]
        for i in range(len(norm_words)):
            if norm_words[i : i + len(toks)] == toks:
                ws = remapped_words[i].out_start
                we = remapped_words[i + len(toks) - 1].out_end
                matches.append((abs(ws - approx_t), ws, we))
        if not matches and len(toks) == 1:
            t0 = toks[0]
            for w in remapped_words:
                nw = re.sub(r"[^\w]+", "", w.word.lower())
                if t0 and t0 in nw:
                    matches.append((abs(w.out_start - approx_t), w.out_start, w.out_end))
        if not matches:
            return None
        matches.sort(key=lambda r: r[0])
        return matches[0][1], matches[0][2]

    def _causes_fragment(t_b: float) -> bool:
        """Return True if placing a layout boundary at `t_b` splits a phrase into <2 words or <0.55s."""
        for ph in base_phrases:
            ps, pe = ph[0].out_start, ph[-1].out_end
            if ps + 0.04 < t_b < pe - 0.04:
                lw = [w for w in ph if 0.5 * (w.out_start + w.out_end) <= t_b]
                rw = [w for w in ph if 0.5 * (w.out_start + w.out_end) > t_b]
                if len(lw) < 2 or len(rw) < 2:
                    return True
                if (min(t_b, lw[-1].out_end) - ps) < min_phrase_sec or (pe - max(t_b, rw[0].out_start)) < min_phrase_sec:
                    return True
        return False

    notes: list[str] = []
    sorted_brolls = sorted(bp.brolls, key=lambda b: b.timeline_start)
    for b_idx, br in enumerate(sorted_brolls):
        orig_s = float(br.timeline_start)
        orig_d = float(br.duration)
        orig_e = orig_s + orig_d
        is_full = (br.usage_mode == "fullscreen") or (br.placement == "fullscreen")
        anch = _find_anchor_span(br.anchor_phrase, orig_s)
        prev_end = (sorted_brolls[b_idx - 1].timeline_start + sorted_brolls[b_idx - 1].duration) if b_idx > 0 else 0.0
        next_start = sorted_brolls[b_idx + 1].timeline_start if b_idx + 1 < len(sorted_brolls) else 1e9

        best_s = orig_s
        s_options: list[tuple[float, float]] = []
        for cs, pen in all_start_cands:
            if abs(cs - orig_s) > max_shift_sec + 1e-4:
                continue
            if cs < prev_end - 1e-3:
                continue
            if anch is not None:
                a_s, a_e = anch
                if cs < a_s - 0.02 or cs > a_e - 0.15:
                    continue
            frag_pen = 1.0 if _causes_fragment(cs) else 0.0
            s_options.append((frag_pen + pen + abs(cs - orig_s), cs))
        if s_options:
            s_options.sort(key=lambda x: x[0])
            best_s = s_options[0][1]

        best_e = best_s + orig_d
        min_b_dur = min(1.0, orig_d)
        e_options: list[tuple[float, float]] = []
        for ce, pen in all_end_cands:
            if abs(ce - orig_e) > max_shift_sec + 1e-4:
                continue
            dur_cand = ce - best_s
            if dur_cand < min_b_dur or (max_fullscreen_sec is not None and is_full and dur_cand > max_fullscreen_sec + 1e-4):
                continue
            if ce > next_start + 1e-3:
                continue
            if anch is not None and ce < anch[0] + 0.20:
                continue
            frag_pen = 1.0 if _causes_fragment(ce) else 0.0
            e_options.append((frag_pen + pen + abs(ce - orig_e), ce))
        if e_options:
            e_options.sort(key=lambda x: x[0])
            best_e = e_options[0][1]
        elif max_fullscreen_sec is not None and is_full and (best_e - best_s) > max_fullscreen_sec:
            best_e = best_s + max_fullscreen_sec

        new_dur = round(max(min_b_dur, best_e - best_s), 3)
        if max_fullscreen_sec is not None and is_full:
            new_dur = min(new_dur, max_fullscreen_sec)
        if abs(best_s - orig_s) > 1e-3 or abs(new_dur - orig_d) > 1e-3:
            notes.append(
                f"Snapped broll '{br.clip_id}' ({br.placement}): [{orig_s:.3f}..{orig_e:.3f}] -> [{best_s:.3f}..{best_s + new_dur:.3f}]"
            )
            br.timeline_start = round(best_s, 3)
            br.duration = new_dur

    for mc in bp.motion_cards:
        orig_s = float(mc.timeline_start)
        orig_d = float(mc.duration)
        anch = _find_anchor_span(mc.anchor_phrase, orig_s)
        cands = []
        for cs, pen in all_start_cands:
            if abs(cs - orig_s) > max_shift_sec + 1e-4:
                continue
            if anch is not None and (cs < anch[0] - 0.02 or cs > anch[1] - 0.15):
                continue
            frag_pen = 1.0 if _causes_fragment(cs) else 0.0
            cands.append((frag_pen + pen + abs(cs - orig_s), cs))
        if cands:
            cands.sort(key=lambda x: x[0])
            new_s = cands[0][1]
            if abs(new_s - orig_s) > 1e-3:
                notes.append(f"Snapped card '{mc.headline}': {orig_s:.3f} -> {new_s:.3f}")
                mc.timeline_start = round(new_s, 3)

    return bp, notes

