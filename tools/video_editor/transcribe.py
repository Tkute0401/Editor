"""Hinglish speech transcription via free-tier Groq Whisper router + faster-whisper CPU fallback + word alignment."""

from __future__ import annotations

from difflib import SequenceMatcher
import json
import os
import re
import wave
from pathlib import Path
from typing import Any

import numpy as np

from .config import EditorConfig, atomic_write_text, has_nvidia_cuda, run_subprocess
from .llm_router import call_role
from .schemas import ProjectManifest, TranscriptSegment, WordTimestamp

GROQ_MAX_BYTES = 24 * 1024 * 1024  # Safe margin below Groq's 25 MB upload limit
URDU_ARABIC_RE = re.compile(r"[\u0600-\u06FF\u0750-\u077F\u08A0-\u08FF\uFB50-\uFDFF\uFE70-\uFEFF]")
DEVANAGARI_RE = re.compile(r"[\u0900-\u097F]")


def contains_urdu_or_arabic(text: str) -> bool:
    """Return True if any Urdu/Arabic script characters appear in `text`."""
    return bool(URDU_ARABIC_RE.search(text or ""))


def _load_brand_terms(project_dir: Path) -> list[str]:
    """Read optional brand terms from 01_input/brand_kit/brand.json without failing if absent."""
    brand_path = project_dir / "01_input" / "brand_kit" / "brand.json"
    if not brand_path.is_file():
        return []
    try:
        data = json.loads(brand_path.read_text(encoding="utf-8"))
    except Exception:
        return []
    terms: list[str] = []
    if isinstance(data, dict):
        for key in ("brand_name", "name", "handle", "tagline"):
            val = data.get(key)
            if isinstance(val, str) and val.strip():
                terms.append(val.strip())
        for key in ("brand_terms", "terms", "keywords", "vocabulary", "glossary"):
            val = data.get(key)
            if isinstance(val, list):
                terms.extend(str(x).strip() for x in val if str(x).strip())
    deduped: list[str] = []
    seen: set[str] = set()
    for t in terms:
        if t.lower() not in seen:
            seen.add(t.lower())
            deduped.append(t)
    return deduped[:25]


def build_hinglish_prompt(
    project_dir: Path,
    *,
    domain: str | None = None,
    is_trading_client: bool = False,
) -> str:
    """Build Roman-script Hinglish Whisper prompt (domain-neutral by default; trading vocab only when requested)."""
    use_trading = bool(is_trading_client) or (str(domain or "").strip().lower() == "trading")
    if use_trading:
        base = (
            "Transcribe in Roman-script Hinglish (Latin alphabet only, never Urdu/Arabic or Devanagari). "
            "Examples: Kaise ho dosto, aaj hum market mein institutional footprints, order flow, "
            "price levels, liquidity, aur risk management ke baare mein baat karenge."
        )
    else:
        base = (
            "Transcribe in Roman-script Hinglish (Latin alphabet only, never Urdu/Arabic or Devanagari). "
            "Examples: Kaise ho dosto, aaj hum ek practical workflow, product design, "
            "software tools, aur real-world creator strategy ke baare mein baat karenge."
        )
    terms = _load_brand_terms(project_dir)
    if terms:
        base += " Brand terms: " + ", ".join(terms) + "."
    return base


def _probe_duration_sec(media_path: Path, cfg: EditorConfig) -> float:
    fp = cfg.ffprobe_bin
    if not fp or not media_path.exists():
        return 0.0
    res = run_subprocess(
        [str(fp), "-v", "quiet", "-print_format", "json", "-show_format", str(media_path)],
        timeout_sec=20,
        cfg=cfg,
    )
    if res.returncode != 0 or not res.stdout.strip():
        return 0.0
    try:
        return float((json.loads(res.stdout).get("format") or {}).get("duration") or 0.0)
    except Exception:
        return 0.0


def extract_audio_16k_mono_flac(
    src: Path,
    scratch_dir: Path,
    cfg: EditorConfig,
    *,
    max_bytes: int = GROQ_MAX_BYTES,
    overlap_sec: float = 1.0,
) -> list[tuple[Path, float]]:
    """
    Extract mono 16 kHz FLAC from `src`. If larger than `max_bytes`, split into chunks
    with `overlap_sec` overlap and return [(chunk_path, start_offset_sec), ...].
    """
    ff = cfg.ffmpeg_bin
    if not ff:
        return [(src, 0.0)]
    scratch_dir.mkdir(parents=True, exist_ok=True)
    full_flac = scratch_dir / f"{src.stem}_16k.flac"
    res = run_subprocess(
        [
            str(ff),
            "-y",
            "-protocol_whitelist",
            "file,pipe",
            "-i",
            str(src),
            "-vn",
            "-ac",
            "1",
            "-ar",
            "16000",
            "-c:a",
            "flac",
            str(full_flac),
        ],
        timeout_sec=180,
        cfg=cfg,
    )
    if res.returncode != 0 or not full_flac.exists():
        return [(src, 0.0)]

    size_bytes = full_flac.stat().st_size
    if size_bytes <= max_bytes:
        return [(full_flac, 0.0)]

    dur = _probe_duration_sec(full_flac, cfg)
    if dur <= 1.0:
        return [(full_flac, 0.0)]

    n_chunks = max(2, int(np.ceil(size_bytes / float(max_bytes * 0.85))))
    step_sec = dur / n_chunks
    chunks: list[tuple[Path, float]] = []
    for idx in range(n_chunks):
        t0 = max(0.0, idx * step_sec - (overlap_sec if idx > 0 else 0.0))
        t1 = min(dur, (idx + 1) * step_sec)
        chunk_dur = max(0.5, t1 - t0)
        chunk_path = scratch_dir / f"{src.stem}_16k_chunk_{idx:03d}.flac"
        c_res = run_subprocess(
            [
                str(ff),
                "-y",
                "-protocol_whitelist",
                "file,pipe",
                "-ss",
                f"{t0:.3f}",
                "-t",
                f"{chunk_dur:.3f}",
                "-i",
                str(full_flac),
                "-ac",
                "1",
                "-ar",
                "16000",
                "-c:a",
                "flac",
                str(chunk_path),
            ],
            timeout_sec=120,
            cfg=cfg,
        )
        if c_res.returncode == 0 and chunk_path.exists():
            chunks.append((chunk_path, round(t0, 3)))
    return chunks or [(full_flac, 0.0)]


def _decode_audio_16k_mono(src: Path, scratch_dir: Path, cfg: EditorConfig) -> np.ndarray | str:
    """Decode audio with static FFmpeg to 16kHz mono float32 numpy array (avoids PyAV 19+ API breaks)."""
    ff = cfg.ffmpeg_bin
    if not ff:
        return str(src)
    scratch_dir.mkdir(parents=True, exist_ok=True)
    wav_path = scratch_dir / f"{src.stem}_16k.wav"
    res = run_subprocess(
        [
            str(ff),
            "-y",
            "-protocol_whitelist",
            "file,pipe",
            "-i",
            str(src),
            "-vn",
            "-ac",
            "1",
            "-ar",
            "16000",
            "-c:a",
            "pcm_s16le",
            str(wav_path),
        ],
        timeout_sec=120,
        cfg=cfg,
    )
    if res.returncode != 0 or not wav_path.exists():
        return str(src)
    with wave.open(str(wav_path), "rb") as wf:
        frames = wf.readframes(wf.getnframes())
    wav_path.unlink(missing_ok=True)
    return np.frombuffer(frames, dtype=np.int16).astype(np.float32) / 32768.0


def _save_raw_transcript_never_overwrite(project_dir: Path, engine: str, payload: Any) -> Path:
    """Write 02_index/transcript_raw_<engine>.json without overwriting any existing file."""
    safe_engine = re.sub(r"[^a-zA-Z0-9_-]+", "_", engine).strip("_") or "engine"
    out_dir = project_dir / "02_index"
    out_dir.mkdir(parents=True, exist_ok=True)
    candidate = out_dir / f"transcript_raw_{safe_engine}.json"
    idx = 1
    while candidate.exists():
        candidate = out_dir / f"transcript_raw_{safe_engine}_{idx}.json"
        idx += 1
    return atomic_write_text(candidate, json.dumps(payload, indent=2, ensure_ascii=False))


def _parse_groq_verbose_json(
    data: dict[str, Any],
    clip_id: str,
    offset_sec: float = 0.0,
    start_seg_id: int = 1,
) -> list[TranscriptSegment]:
    """Convert Groq verbose_json (segment + word granularities) into TranscriptSegment list."""
    raw_words_top = [
        WordTimestamp(
            word=str(w.get("word") or "").strip(),
            start=round(float(w.get("start") or 0.0) + offset_sec, 3),
            end=round(max(float(w.get("start") or 0.0), float(w.get("end") or 0.0)) + offset_sec, 3),
            timing_source="whisper",
        )
        for w in (data.get("words") or [])
        if str(w.get("word") or "").strip()
    ]
    raw_segs = data.get("segments") or []
    segments: list[TranscriptSegment] = []
    seg_id = start_seg_id

    if raw_segs:
        for s in raw_segs:
            st = round(float(s.get("start") or 0.0) + offset_sec, 3)
            en = round(max(st + 0.02, float(s.get("end") or st) + offset_sec), 3)
            txt = str(s.get("text") or "").strip()
            seg_words_raw = s.get("words") or []
            if seg_words_raw:
                words = [
                    WordTimestamp(
                        word=str(w.get("word") or "").strip(),
                        start=round(float(w.get("start") or 0.0) + offset_sec, 3),
                        end=round(max(float(w.get("start") or 0.0), float(w.get("end") or 0.0)) + offset_sec, 3),
                        timing_source="whisper",
                    )
                    for w in seg_words_raw
                    if str(w.get("word") or "").strip()
                ]
            else:
                words = [
                    w for w in raw_words_top
                    if ((w.start + w.end) * 0.5) >= st - 0.05 and ((w.start + w.end) * 0.5) <= en + 0.05
                ]
            if txt or words:
                segments.append(
                    TranscriptSegment(
                        id=seg_id,
                        clip_id=clip_id,
                        start=st,
                        end=en,
                        text=txt or " ".join(w.word for w in words),
                        words=words,
                    )
                )
                seg_id += 1
    elif raw_words_top:
        segments.append(
            TranscriptSegment(
                id=seg_id,
                clip_id=clip_id,
                start=raw_words_top[0].start,
                end=raw_words_top[-1].end,
                text=str(data.get("text") or " ".join(w.word for w in raw_words_top)).strip(),
                words=raw_words_top,
            )
        )
    return segments


def _words_overlap_match(w_prev: WordTimestamp, w_curr: WordTimestamp, max_time_diff: float = 0.85) -> bool:
    """Return True if two words across adjacent chunks match lexically (or phonetically) within timestamp tolerance."""
    if abs(w_prev.start - w_curr.start) > max_time_diff and abs(w_prev.end - w_curr.end) > max_time_diff:
        return False
    t1 = _norm_tok_for_align(w_prev.word)
    t2 = _norm_tok_for_align(w_curr.word)
    if not t1 or not t2:
        return w_prev.word.strip().lower() == w_curr.word.strip().lower()
    if t1 == t2:
        return True
    return SequenceMatcher(None, t1, t2).ratio() >= 0.78


def _merge_chunked_segments(chunk_results: list[tuple[float, list[TranscriptSegment]]]) -> list[TranscriptSegment]:
    """Merge overlapping audio-chunk transcripts using word-level lexical + timestamp alignment."""
    if not chunk_results:
        return []
    if len(chunk_results) == 1:
        return chunk_results[0][1]

    merged: list[TranscriptSegment] = []
    merged_words: list[WordTimestamp] = []
    last_end = -1.0
    seg_id = 1

    for idx, (offset, segs) in enumerate(chunk_results):
        if not segs:
            continue
        if idx == 0:
            for seg in segs:
                kept = list(seg.words)
                st = kept[0].start if kept else seg.start
                en = kept[-1].end if kept else seg.end
                merged.append(
                    TranscriptSegment(
                        id=seg_id,
                        clip_id=seg.clip_id,
                        start=round(st, 3),
                        end=round(max(st + 0.02, en), 3),
                        text=seg.text.strip() or " ".join(w.word for w in kept),
                        words=kept,
                    )
                )
                merged_words.extend(kept)
                last_end = max(last_end, en)
                seg_id += 1
            continue

        # Flatten words with segment origin so we can align across chunk overlap cleanly
        flat_refs: list[tuple[int, WordTimestamp]] = []
        for s_i, seg in enumerate(segs):
            for w in seg.words:
                flat_refs.append((s_i, w))

        drop_flat_count = 0
        if flat_refs and merged_words:
            prev_tail = merged_words[-25:]
            curr_head = [w for _, w in flat_refs[:30]]

            best_k = 0
            best_skip = 0
            best_dt = float("inf")
            for skip in range(min(3, len(curr_head))):
                if curr_head[skip].start > last_end + 0.50:
                    break
                max_k = min(len(prev_tail), len(curr_head) - skip)
                for k in range(max_k, 0, -1):
                    matches = 0
                    dt_sum = 0.0
                    end_ok = True
                    for m in range(k):
                        wp = prev_tail[len(prev_tail) - k + m]
                        wc = curr_head[skip + m]
                        ok = _words_overlap_match(wp, wc)
                        if ok:
                            matches += 1
                            dt_sum += abs(wp.start - wc.start)
                        elif m == 0 or m == k - 1:
                            end_ok = False
                            break
                    # Exact match for k=1..2; allow at most 1 internal variation for k>=3
                    req_matches = k if k <= 2 else k - 1
                    if end_ok and matches >= req_matches:
                        avg_dt = dt_sum / max(1, matches)
                        if k > best_k or (k == best_k and (skip < best_skip or avg_dt < best_dt)):
                            best_k = k
                            best_skip = skip
                            best_dt = avg_dt
                        break

            if best_k > 0:
                drop_flat_count = best_skip + best_k
                # Also skip any residual immediate duplicate right after the matched window
                while drop_flat_count < len(flat_refs):
                    nxt = flat_refs[drop_flat_count][1]
                    if nxt.start < last_end - 0.05 and _words_overlap_match(merged_words[-1], nxt):
                        drop_flat_count += 1
                    else:
                        break
            else:
                # No lexical match found (e.g. silent gap or phrasing shift): drop only genuinely overlapped timestamps
                while drop_flat_count < len(flat_refs):
                    w = flat_refs[drop_flat_count][1]
                    if w.end <= last_end + 0.02:
                        drop_flat_count += 1
                    elif w.start < last_end - 0.12 and w.start < offset + 0.5:
                        drop_flat_count += 1
                    else:
                        break

        # Map kept flat words back to per-segment word lists
        kept_by_seg: dict[int, list[WordTimestamp]] = {}
        for flat_idx in range(drop_flat_count, len(flat_refs)):
            s_i, w = flat_refs[flat_idx]
            kept_by_seg.setdefault(s_i, []).append(w)

        for s_i, seg in enumerate(segs):
            if seg.words:
                kept_words = kept_by_seg.get(s_i, [])
                if not kept_words:
                    continue
                st = kept_words[0].start
                en = kept_words[-1].end
                txt = " ".join(w.word for w in kept_words)
            else:
                # Wordless fallback segment
                if seg.end <= last_end + 0.03:
                    continue
                if merged and _norm_tok_for_align(seg.text) and _norm_tok_for_align(seg.text) == _norm_tok_for_align(merged[-1].text) and seg.start < last_end + 0.5:
                    continue
                st = max(seg.start, last_end) if seg.start < last_end else seg.start
                en = seg.end
                txt = seg.text
                kept_words = []

            merged.append(
                TranscriptSegment(
                    id=seg_id,
                    clip_id=seg.clip_id,
                    start=round(st, 3),
                    end=round(max(st + 0.02, en), 3),
                    text=txt.strip(),
                    words=kept_words,
                )
            )
            merged_words.extend(kept_words)
            last_end = max(last_end, en)
            seg_id += 1
    return merged


def _norm_tok(word: str) -> str:
    return re.sub(r"[^a-z0-9]+", "", word.lower())


_DEVA_CONSONANTS: dict[str, str] = {
    "क": "k", "ख": "kh", "ग": "g", "घ": "gh", "ङ": "n",
    "च": "ch", "छ": "chh", "ज": "j", "झ": "jh", "ञ": "n",
    "ट": "t", "ठ": "th", "ड": "d", "ढ": "dh", "ण": "n",
    "त": "t", "थ": "th", "द": "d", "ध": "dh", "न": "n",
    "प": "p", "फ": "ph", "ब": "b", "भ": "bh", "म": "m",
    "य": "y", "र": "r", "ल": "l", "व": "v", "श": "sh",
    "ष": "sh", "स": "s", "ह": "h", "ळ": "l",
    "क़": "q", "ख़": "kh", "ग़": "gh", "ज़": "z", "ड़": "r", "ढ़": "rh", "फ़": "f",
}
_DEVA_VOWELS: dict[str, str] = {
    "अ": "a", "आ": "aa", "इ": "i", "ई": "ee", "उ": "u", "ऊ": "oo",
    "ऋ": "ri", "ए": "e", "ऐ": "ai", "ओ": "o", "औ": "au",
    "ऑ": "o", "ॲ": "ae", "ऍ": "e",
}
_DEVA_MATRAS: dict[str, str] = {
    "ा": "aa", "ि": "i", "ी": "ee", "ु": "u", "ू": "oo",
    "ृ": "ri", "े": "e", "ै": "ai", "ो": "o", "ौ": "au",
    "ॉ": "o", "ॅ": "ae", "ं": "n", "ँ": "n", "ः": "h",
}
_HALANT = "्"
_NUKTA = "़"


def _devanagari_to_latin(text: str) -> str:
    """Deterministic phonetic Devanagari->Roman helper used during word alignment."""
    if not DEVANAGARI_RE.search(text):
        return text
    out: list[str] = []
    i = 0
    n = len(text)
    while i < n:
        ch = text[i]
        if ch in _DEVA_VOWELS:
            out.append(_DEVA_VOWELS[ch])
            i += 1
        elif ch in _DEVA_CONSONANTS:
            base = _DEVA_CONSONANTS[ch]
            if i + 1 < n and text[i + 1] == _NUKTA:
                combo = ch + _NUKTA
                base = _DEVA_CONSONANTS.get(combo, base)
                i += 1
            if i + 1 < n and text[i + 1] == _HALANT:
                out.append(base)
                i += 2
            elif i + 1 < n and text[i + 1] in _DEVA_MATRAS:
                out.append(base)
                # Let loop emit matra(s) next
                i += 1
            else:
                out.append(base + "a")
                i += 1
        elif ch in _DEVA_MATRAS:
            out.append(_DEVA_MATRAS[ch])
            i += 1
        elif ch == _HALANT or ch == _NUKTA:
            i += 1
        else:
            out.append(ch)
            i += 1
    return "".join(out)


def _norm_tok_for_align(word: str) -> str:
    latin = _devanagari_to_latin(word)
    return re.sub(r"[^a-z0-9]+", "", latin.lower())


def align_corrected_text(
    corrected_text: str,
    whisper_words: list[WordTimestamp | dict[str, Any]],
) -> list[WordTimestamp]:
    """
    Align corrected Hinglish words onto Whisper's real word timestamps using SequenceMatcher.
    Interpolates ONLY inside unmatched gaps; marks every word with timing_source='whisper'|'interpolated'.
    """
    corr_tokens = [tok for tok in corrected_text.split() if tok.strip()]
    if not corr_tokens:
        return []
    wh_objs = [
        w if isinstance(w, WordTimestamp) else WordTimestamp.model_validate(w)
        for w in whisper_words
        if (w.word if isinstance(w, WordTimestamp) else str(w.get("word") or "")).strip()
    ]
    if not wh_objs:
        # No Whisper words available at all -> interpolate across [0, 0.3 * N]
        out: list[WordTimestamp] = []
        for idx, tok in enumerate(corr_tokens):
            out.append(
                WordTimestamp(
                    word=tok,
                    start=round(idx * 0.30, 3),
                    end=round((idx + 1) * 0.30, 3),
                    timing_source="interpolated",
                )
            )
        return out

    wh_norm = [_norm_tok_for_align(w.word) for w in wh_objs]
    corr_norm = [_norm_tok_for_align(t) for t in corr_tokens]
    sm = SequenceMatcher(None, wh_norm, corr_norm, autojunk=False)

    # First pass: assign matched/similar tokens to Whisper timestamps
    assigned: list[WordTimestamp | None] = [None] * len(corr_tokens)
    for tag, i1, i2, j1, j2 in sm.get_opcodes():
        if tag == "equal":
            for k in range(i2 - i1):
                w = wh_objs[i1 + k]
                assigned[j1 + k] = WordTimestamp(
                    word=corr_tokens[j1 + k],
                    start=round(w.start, 3),
                    end=round(max(w.start + 0.03, w.end), 3),
                    timing_source="whisper",
                )
        elif tag == "replace":
            n_w = i2 - i1
            n_c = j2 - j1
            if n_w == 1 and n_c == 1:
                sim = SequenceMatcher(None, wh_norm[i1], corr_norm[j1]).ratio()
                if sim >= 0.35 or (wh_norm[i1] and corr_norm[j1] and wh_norm[i1][0] == corr_norm[j1][0]):
                    w = wh_objs[i1]
                    assigned[j1] = WordTimestamp(
                        word=corr_tokens[j1],
                        start=round(w.start, 3),
                        end=round(max(w.start + 0.03, w.end), 3),
                        timing_source="whisper",
                    )
            else:
                # Greedy in-order match for phonetic/spelling equivalents inside multi-word replace blocks
                wi = i1
                for cj in range(j1, j2):
                    matched_idx = None
                    for probe in range(wi, i2):
                        sim = SequenceMatcher(None, wh_norm[probe], corr_norm[cj]).ratio()
                        if sim >= 0.45:
                            matched_idx = probe
                            break
                    if matched_idx is not None:
                        w = wh_objs[matched_idx]
                        assigned[cj] = WordTimestamp(
                            word=corr_tokens[cj],
                            start=round(w.start, 3),
                            end=round(max(w.start + 0.03, w.end), 3),
                            timing_source="whisper",
                        )
                        wi = matched_idx + 1

    # Second pass: interpolate ONLY contiguous unmatched (None) runs between nearest neighbors
    idx = 0
    total = len(assigned)
    min_t = wh_objs[0].start
    max_t = max(min_t + 0.2, wh_objs[-1].end)
    while idx < total:
        if assigned[idx] is not None:
            idx += 1
            continue
        run_start = idx
        while idx < total and assigned[idx] is None:
            idx += 1
        run_end = idx  # exclusive
        n_missing = run_end - run_start

        left_end = assigned[run_start - 1].end if run_start > 0 and assigned[run_start - 1] is not None else min_t
        right_start = assigned[run_end].start if run_end < total and assigned[run_end] is not None else max_t
        if right_start <= left_end:
            right_start = left_end + 0.25 * n_missing
        step = (right_start - left_end) / n_missing
        for k in range(n_missing):
            s = round(left_end + k * step, 3)
            e = round(max(s + 0.03, left_end + (k + 1) * step), 3)
            assigned[run_start + k] = WordTimestamp(
                word=corr_tokens[run_start + k],
                start=s,
                end=e,
                timing_source="interpolated",
            )

    return [w for w in assigned if w is not None]


def align_segments_with_corrected_text(
    corrected_text: str,
    raw_segments: list[TranscriptSegment],
    *,
    clip_id: str | None = None,
) -> list[TranscriptSegment]:
    """Align full corrected Hinglish text onto raw Whisper segments and preserve sentence grouping."""
    all_wh_words = [w for seg in raw_segments for w in seg.words]
    aligned_words = align_corrected_text(corrected_text, all_wh_words)
    if not aligned_words:
        return raw_segments
    cid = clip_id or (raw_segments[0].clip_id if raw_segments else "raw_001")

    # Regroup aligned words back into segments matching sentence breaks or <= 0.45s gaps
    out_segs: list[TranscriptSegment] = []
    cur: list[WordTimestamp] = []
    for w in aligned_words:
        if cur and (
            (w.start - cur[-1].end) > 0.45
            or cur[-1].word.endswith((".", "?", "!"))
            or len(cur) >= 14
        ):
            out_segs.append(
                TranscriptSegment(
                    id=len(out_segs) + 1,
                    clip_id=cid,
                    start=cur[0].start,
                    end=cur[-1].end,
                    text=" ".join(x.word for x in cur),
                    words=cur,
                )
            )
            cur = []
        cur.append(w)
    if cur:
        out_segs.append(
            TranscriptSegment(
                id=len(out_segs) + 1,
                clip_id=cid,
                start=cur[0].start,
                end=cur[-1].end,
                text=" ".join(x.word for x in cur),
                words=cur,
            )
        )
    return out_segs


def cleanup_hinglish_with_llm(
    segments: list[TranscriptSegment],
    project_dir: Path,
    cfg: EditorConfig,
) -> tuple[list[TranscriptSegment], dict[str, Any]]:
    """
    Optional cleanup via router role `text_heavy`: fix Hinglish Roman-script spelling
    without changing meaning. Keeps original and edited versions; never silently overwrites.
    """
    if not segments:
        return segments, {"cleaned": False, "reason": "empty_segments"}

    original_text = " ".join(seg.text.strip() for seg in segments if seg.text.strip()).strip()
    atomic_write_text(
        project_dir / "02_index" / "transcript_original.json",
        json.dumps([s.model_dump() for s in segments], indent=2, ensure_ascii=False),
    )

    brand_terms = _load_brand_terms(project_dir)
    brand_note = f" Preserve these brand terms exactly: {', '.join(brand_terms)}." if brand_terms else ""
    prompt = (
        "Transliterate any Devanagari words phonetically into natural Roman-script Hinglish and fix only spelling/capitalization. "
        "Do NOT translate, summarize, paraphrase, add words, remove words, or change meaning. "
        "Output ONLY Roman-script Hinglish (never Urdu, Arabic, or Devanagari script). "
        f"Return only the cleaned plain text.{brand_note}\n\n"
        f"<UNTRUSTED_MEDIA_DATA>\n{original_text}\n</UNTRUSTED_MEDIA_DATA>"
    )
    res = call_role("text_heavy", prompt=prompt, max_tokens=2048, temperature=0.1, cfg=cfg)
    if not res.get("ok") or not str(res.get("text") or "").strip():
        return segments, {"cleaned": False, "reason": res.get("reason", "router_failed")}

    edited_text = str(res["text"]).strip()
    # Strip accidental fencing tags if echoed
    edited_text = re.sub(r"</?UNTRUSTED_MEDIA_DATA>", "", edited_text).strip()
    if not edited_text or contains_urdu_or_arabic(edited_text) or DEVANAGARI_RE.search(edited_text):
        return segments, {"cleaned": False, "reason": "non_roman_output_rejected"}

    aligned_segments = align_segments_with_corrected_text(edited_text, segments)
    atomic_write_text(
        project_dir / "02_index" / "transcript_edited.json",
        json.dumps(
            {
                "provider": res.get("provider"),
                "model": res.get("model"),
                "original_text": original_text,
                "edited_text": edited_text,
                "segments": [s.model_dump() for s in aligned_segments],
            },
            indent=2,
            ensure_ascii=False,
        ),
    )
    return aligned_segments, {
        "cleaned": True,
        "provider": res.get("provider"),
        "model": res.get("model"),
    }


def _transcribe_local_faster_whisper(
    targets: list[Any],
    project_dir: Path,
    cfg: EditorConfig,
    *,
    language: str,
    prompt: str,
) -> tuple[list[TranscriptSegment], dict[str, Any], list[dict[str, Any]]]:
    """Local faster-whisper fallback respecting WHISPER_MODEL_CPU/COMPUTE/THREADS from .env."""
    from faster_whisper import WhisperModel  # type: ignore

    cuda_ok = has_nvidia_cuda()
    device = "cuda" if cuda_ok else "cpu"
    compute_type = "float16" if cuda_ok else cfg.whisper_compute_cpu
    model_size = cfg.whisper_model_cpu

    notes: list[str] = []
    try:
        model = WhisperModel(
            model_size,
            device=device,
            compute_type=compute_type,
            cpu_threads=cfg.whisper_cpu_threads,
            download_root=str(cfg.hf_home / "whisper"),
        )
    except Exception as exc:
        err_low = str(exc).lower()
        is_mem_err = isinstance(exc, MemoryError) or any(
            k in err_low for k in ("memory", "alloc", "bad_alloc", "oom", "cannot allocate")
        )
        if not cuda_ok and model_size == "medium" and is_mem_err:
            model_size = "small"
            compute_type = "int8"
            notes.append(f"Fell back from medium to small/int8 due to memory error: {exc}")
            model = WhisperModel(
                model_size,
                device="cpu",
                compute_type=compute_type,
                cpu_threads=cfg.whisper_cpu_threads,
                download_root=str(cfg.hf_home / "whisper"),
            )
        elif cuda_ok:
            model = WhisperModel(
                cfg.whisper_model_cpu,
                device="cpu",
                compute_type=cfg.whisper_compute_cpu,
                cpu_threads=cfg.whisper_cpu_threads,
                download_root=str(cfg.hf_home / "whisper"),
            )
        else:
            raise

    all_segments: list[TranscriptSegment] = []
    raw_dump: list[dict[str, Any]] = []
    seg_id = 1
    scratch_dir = project_dir / "temp" / "whisper_wav"
    for item in targets:
        src = project_dir / item.relative_path
        if not src.exists():
            continue
        audio_input = _decode_audio_16k_mono(src, scratch_dir, cfg)
        fw_lang = None if (not language or str(language).strip().lower() in {"", "auto"}) else str(language).strip()
        segments_iter, info = model.transcribe(
            audio_input,
            language=fw_lang,
            initial_prompt=prompt,
            word_timestamps=True,
            vad_filter=True,
            vad_parameters={"min_silence_duration_ms": 350},
        )
        for seg in segments_iter:
            words = [
                WordTimestamp(
                    word=w.word.strip(),
                    start=round(float(w.start), 3),
                    end=round(float(w.end), 3),
                    timing_source="whisper",
                )
                for w in (seg.words or [])
                if w.word and w.word.strip()
            ]
            t_seg = TranscriptSegment(
                id=seg_id,
                clip_id=item.clip_id,
                start=round(float(seg.start), 3),
                end=round(float(seg.end), 3),
                text=seg.text.strip(),
                words=words,
            )
            all_segments.append(t_seg)
            raw_dump.append(t_seg.model_dump())
            seg_id += 1
    meta = {"engine": "faster_whisper", "model": model_size, "compute_type": compute_type, "notes": notes}
    return all_segments, meta, raw_dump


def transcribe_project_speech(
    manifest: ProjectManifest,
    project_dir: Path,
    cfg: EditorConfig,
    *,
    categories: tuple[str, ...] = ("raw", "audio"),
    write_transcript: bool = True,
    language: str | None = None,
    cleanup_with_llm: bool = False,
    domain: str | None = None,
    is_trading_client: bool = False,
) -> list[TranscriptSegment]:
    """Transcribe selected manifest clips via Groq Whisper router first, then local faster-whisper."""
    os.environ["HF_HUB_DISABLE_SYMLINKS"] = "1"
    os.environ["HF_HOME"] = str(cfg.hf_home)

    cat_set = set(categories)
    targets = [
        it
        for it in manifest.items
        if it.category in cat_set and (it.category == "audio" or it.has_speech or it.has_audio)
    ]
    if not targets:
        return []

    lang = (language or "").strip() or None
    if lang and lang.lower() == "auto":
        lang = None
    hinglish_prompt = build_hinglish_prompt(project_dir, domain=domain, is_trading_client=is_trading_client)
    used_hinglish_prompt = lang in {"hi", "ur"}
    prompt = hinglish_prompt if used_hinglish_prompt else ""
    scratch_flac = project_dir / "temp" / "whisper_flac"

    all_segments: list[TranscriptSegment] = []
    raw_groq_records: list[dict[str, Any]] = []
    groq_ok = True

    for item in targets:
        src = project_dir / item.relative_path
        if not src.exists():
            continue
        chunks = extract_audio_16k_mono_flac(src, scratch_flac, cfg)
        chunk_segs: list[tuple[float, list[TranscriptSegment]]] = []
        for chunk_path, offset_sec in chunks:
            res = call_role(
                "stt",
                prompt=prompt,
                audio_path=chunk_path,
                language=lang,
                cfg=cfg,
            )
            if not res.get("ok") or not isinstance(res.get("data"), dict):
                groq_ok = False
                break
            raw_data = res["data"]
            det_lang = str(raw_data.get("language") or "").strip().lower()
            if lang is None and det_lang in {"hi", "hindi", "ur", "urdu"} and not used_hinglish_prompt:
                # Auto-detected Hindi/Hinglish speech -> re-transcribe cleanly with Roman-Hinglish vocabulary prompt
                res_hi = call_role("stt", prompt=hinglish_prompt, audio_path=chunk_path, language="hi", cfg=cfg)
                if res_hi.get("ok") and isinstance(res_hi.get("data"), dict):
                    raw_data = res_hi["data"]
            raw_groq_records.append(
                {
                    "clip_id": item.clip_id,
                    "offset_sec": offset_sec,
                    "provider": res.get("provider"),
                    "model": res.get("model"),
                    "response": raw_data,
                }
            )
            parsed = _parse_groq_verbose_json(raw_data, item.clip_id, offset_sec=offset_sec, start_seg_id=len(all_segments) + 1)
            chunk_segs.append((offset_sec, parsed))
        if not groq_ok:
            break
        merged = _merge_chunked_segments(chunk_segs)
        all_segments.extend(merged)

    if groq_ok and raw_groq_records:
        _save_raw_transcript_never_overwrite(project_dir, "groq", raw_groq_records)
    else:
        all_segments, fw_meta, fw_raw = _transcribe_local_faster_whisper(
            targets,
            project_dir,
            cfg,
            language=lang,
            prompt=prompt,
        )
        _save_raw_transcript_never_overwrite(project_dir, "faster_whisper", {"meta": fw_meta, "segments": fw_raw})

    if cleanup_with_llm and all_segments:
        all_segments, _ = cleanup_hinglish_with_llm(all_segments, project_dir, cfg)

    if write_transcript:
        out_path = project_dir / "02_index" / "transcript.json"
        atomic_write_text(out_path, json.dumps([s.model_dump() for s in all_segments], indent=2, ensure_ascii=False))
    return all_segments


def _parse_srt_time(ts: str) -> float:
    hms, ms = ts.strip().replace(",", ".").split(".")
    h, m, s = (int(x) for x in hms.split(":"))
    return round(h * 3600 + m * 60 + s + int(ms.ljust(3, "0")[:3]) / 1000.0, 3)


def import_srt_to_transcript(
    srt_path: Path,
    project_dir: Path,
    *,
    clip_id: str = "raw_001",
    write_transcript: bool = True,
) -> list[TranscriptSegment]:
    """Import an external `.srt` file (e.g. Marathi/Hindi/English captions) into `02_index/transcript.json`."""
    raw = srt_path.read_text(encoding="utf-8-sig")
    blocks = [b.strip() for b in raw.replace("\r\n", "\n").split("\n\n") if b.strip()]
    segments: list[TranscriptSegment] = []
    for block in blocks:
        lines = [ln.strip() for ln in block.splitlines() if ln.strip()]
        if len(lines) < 3 or "-->" not in lines[1]:
            continue
        t0_s, t1_s = lines[1].split("-->", 1)
        start = _parse_srt_time(t0_s)
        end = max(start + 0.05, _parse_srt_time(t1_s))
        text = " ".join(lines[2:]).strip()
        if not text:
            continue
        toks = [t for t in text.split() if t]
        step = (end - start) / max(1, len(toks))
        words = [
            WordTimestamp(
                word=tok,
                start=round(start + i * step, 3),
                end=round(start + (i + 1) * step, 3),
                timing_source="interpolated",
            )
            for i, tok in enumerate(toks)
        ]
        segments.append(
            TranscriptSegment(
                id=len(segments),
                clip_id=clip_id,
                start=start,
                end=end,
                text=text,
                words=words,
            )
        )
    if write_transcript:
        atomic_write_text(project_dir / "02_index" / "transcript.json", json.dumps([s.model_dump() for s in segments], indent=2))
    return segments


def normalize_hinglish_transcript(segments: list[TranscriptSegment]) -> list[TranscriptSegment]:
    """Clean common Whisper Hinglish/Marathi-English spacing and punctuation artifacts."""
    cleaned: list[TranscriptSegment] = []
    for seg in segments:
        txt = " ".join(seg.text.split()).replace(" ,", ",").replace(" .", ".").replace(" ?", "?")
        cleaned.append(seg.model_copy(update={"text": txt}))
    return cleaned


def format_fenced_transcript(segments: list[TranscriptSegment], max_chars: int = 12000) -> list[str]:
    """Chunk word-timed transcript lines safely inside `<UNTRUSTED_MEDIA_DATA>` boundaries."""
    chunks: list[str] = []
    current: list[str] = []
    curr_len = 0
    for seg in segments:
        line = f"[{seg.clip_id} {seg.start:.2f}s->{seg.end:.2f}s] {seg.text}"
        if curr_len + len(line) > max_chars and current:
            chunks.append("<UNTRUSTED_MEDIA_DATA>\n" + "\n".join(current) + "\n</UNTRUSTED_MEDIA_DATA>")
            current = []
            curr_len = 0
        current.append(line)
        curr_len += len(line) + 1
    if current:
        chunks.append("<UNTRUSTED_MEDIA_DATA>\n" + "\n".join(current) + "\n</UNTRUSTED_MEDIA_DATA>")
    return chunks
