"""Post-cut timeline word remapping and kinetic ASS subtitle generation."""

from __future__ import annotations

from dataclasses import dataclass
import csv
import json
import math
from pathlib import Path
import re
from typing import Any

from .config import atomic_write_text
from .face_detector import expand_protected_face_box, sample_raw_face_at
from .schemas import BrandKitConfig, EditBlueprint, EditCut, KeywordPopOverlay, ProjectManifest, TranscriptSegment, WordTimestamp, wcag_contrast_ratio


HINGLISH_FUNCTION_WORDS: frozenset[str] = frozenset(
    {
        "lekin",
        "toh",
        "hum",
        "kis",
        "aur",
        "ke",
        "ko",
        "mein",
        "hai",
        "pe",
        "ka",
        "ki",
        "se",
        "par",
        "in",
        "ho",
        "ab",
        "agar",
        "ye",
        "yeh",
        "woh",
        "jo",
        "bhi",
        "na",
    }
)

PROPER_NOUN_WHITELIST: frozenset[str] = frozenset(
    {"nifty", "sensex", "banknifty", "sebi", "nse", "bse", "india", "indian", "english", "hinglish"}
)


def contains_devanagari(text: str) -> bool:
    """Return True if any Unicode character lies in the Devanagari block (U+0900..U+097F)."""
    return any("\u0900" <= ch <= "\u097f" for ch in (text or ""))


def hex_to_ass_color(hex_color: str, alpha_hex: str = "00") -> str:
    """Convert #RRGGBB hex string to ASS &HAABBGGRR color code."""
    h = (hex_color or "#FFFFFF").strip().lstrip("#")
    if len(h) != 6:
        h = "FFFFFF"
    rr, gg, bb = h[0:2], h[2:4], h[4:6]
    aa = alpha_hex.upper().zfill(2)[:2]
    return f"&H{aa}{bb.upper()}{gg.upper()}{rr.upper()}"


def ensure_contrasting_box_color(text_hex: str, box_hex: str, min_ratio: float = 4.5) -> tuple[str, float]:
    """Ensure `box_hex` achieves >= `min_ratio` WCAG contrast against `text_hex` by darkening cleanly if bright."""
    ratio = wcag_contrast_ratio(text_hex, box_hex)
    if ratio >= min_ratio:
        return box_hex.upper(), ratio
    h = box_hex.lstrip("#")
    r, g, b = int(h[0:2], 16), int(h[2:4], 16), int(h[4:6], 16)
    for step in range(1, 20):
        scale = max(0.10, 1.0 - step * 0.05)
        cand = f"#{int(r * scale):02X}{int(g * scale):02X}{int(b * scale):02X}"
        cand_ratio = wcag_contrast_ratio(text_hex, cand)
        if cand_ratio >= min_ratio:
            return cand, cand_ratio
    return "#14532D", wcag_contrast_ratio(text_hex, "#14532D")


@dataclass
class RemappedWord:
    word: str
    out_start: float
    out_end: float


def escape_ass_text(text: str) -> str:
    """Escape characters that carry syntax meaning inside Advanced SubStation Alpha (.ass)."""
    return (
        text.replace("\\", r"\\")
        .replace("{", r"\{")
        .replace("}", r"\}")
        .replace("\r", " ")
        .replace("\n", r"\N")
    )


def format_ass_timestamp(sec: float) -> str:
    sec = max(0.0, sec)
    hours = int(sec // 3600)
    minutes = int((sec % 3600) // 60)
    secs = sec % 60.0
    return f"{hours}:{minutes:02d}:{secs:05.2f}"


def _norm_word_token(text: str) -> str:
    return re.sub(r"[^\w]+", "", str(text or "").lower())


def reconcile_transcript_boundary_words(segments: list[TranscriptSegment]) -> list[TranscriptSegment]:
    """Recover missing sentence/segment boundary words present in `seg.text` but omitted from `seg.words`."""
    seg_list = list(segments or [])
    out: list[TranscriptSegment] = []
    for idx, seg in enumerate(seg_list):
        seg_c = seg.model_copy(deep=True)
        raw_text = str(seg_c.text or "").strip()
        if not raw_text or not seg_c.words:
            out.append(seg_c)
            continue

        tokens = [t for t in raw_text.split() if _norm_word_token(t)]
        if not tokens:
            out.append(seg_c)
            continue

        prev_seg = out[-1] if out and out[-1].clip_id == seg_c.clip_id else None
        next_seg = seg_list[idx + 1] if idx + 1 < len(seg_list) and seg_list[idx + 1].clip_id == seg_c.clip_id else None

        words = list(seg_c.words)
        first_norm = _norm_word_token(words[0].word)
        last_norm = _norm_word_token(words[-1].word)

        # Recover missing leading words (up to 2) within [seg.start, words[0].start]
        # Skip if Whisper placed an adjacent tail word before the real head word or if previous segment already ends with it.
        if first_norm and _norm_word_token(tokens[0]) != first_norm and not _norm_word_token(tokens[0]).startswith(first_norm):
            lead_k = next(
                (k for k in range(1, min(3, len(tokens))) if _norm_word_token(tokens[k]) == first_norm),
                0,
            )
            head_already_in_words = any(
                _norm_word_token(w.word) == _norm_word_token(tokens[0]) for w in words[: lead_k + 2]
            )
            head_on_prev_tail = bool(
                prev_seg is not None
                and prev_seg.words
                and _norm_word_token(prev_seg.words[-1].word) == _norm_word_token(tokens[0])
                and float(prev_seg.words[-1].end) >= float(seg_c.start) - 0.15
            )
            if lead_k > 0 and not head_already_in_words and not head_on_prev_tail:
                w0_s = float(words[0].start)
                gap_s = float(seg_c.start)
                if w0_s - gap_s < 0.04 * lead_k:
                    gap_s = max(0.0, w0_s - 0.14 * lead_k)
                step = max(0.05, (w0_s - gap_s) / lead_k)
                prepended: list[WordTimestamp] = []
                for i in range(lead_k):
                    ws = round(gap_s + i * step, 3)
                    we = round(max(ws + 0.05, gap_s + (i + 1) * step), 3)
                    prepended.append(
                        WordTimestamp(word=tokens[i], start=ws, end=we, timing_source="interpolated")
                    )
                words = prepended + words
                seg_c.start = min(float(seg_c.start), prepended[0].start)

        # Recover missing trailing words (up to 2) within [words[-1].end, seg.end]
        if last_norm and _norm_word_token(tokens[-1]) != last_norm and not _norm_word_token(tokens[-1]).endswith(last_norm):
            trail_k = next(
                (k for k in range(1, min(3, len(tokens))) if _norm_word_token(tokens[-1 - k]) == last_norm),
                0,
            )
            tail_already_in_words = any(
                _norm_word_token(w.word) == _norm_word_token(tokens[-1]) for w in words[max(0, len(words) - (trail_k + 2)) :]
            )
            tail_on_next_head = bool(
                next_seg is not None
                and next_seg.words
                and _norm_word_token(next_seg.words[0].word) == _norm_word_token(tokens[-1])
                and float(next_seg.words[0].start) <= float(seg_c.end) + 0.15
            )
            if trail_k > 0 and not tail_already_in_words and not tail_on_next_head:
                wn_e = float(words[-1].end)
                gap_e = max(float(seg_c.end), wn_e + 0.18 * trail_k)
                step = max(0.06, (gap_e - wn_e) / trail_k)
                appended: list[WordTimestamp] = []
                tail_toks = tokens[len(tokens) - trail_k :]
                for i, tok in enumerate(tail_toks):
                    ws = round(wn_e + i * step, 3)
                    we = round(max(ws + 0.06, wn_e + (i + 1) * step), 3)
                    appended.append(
                        WordTimestamp(word=tok, start=ws, end=we, timing_source="interpolated")
                    )
                words = words + appended
                seg_c.end = max(float(seg_c.end), appended[-1].end)

        seg_c.words = words
        out.append(seg_c)
    return out


def _collect_deduped_words_by_clip(
    segments: list[TranscriptSegment],
) -> dict[str, list[tuple[int, str, float, float]]]:
    """Collect per-clip word spans while deduplicating overlapping Whisper segment boundary repeats."""
    words_by_clip: dict[str, list[tuple[int, str, float, float]]] = {}
    uid = 0
    for seg in segments or []:
        bucket = words_by_clip.setdefault(seg.clip_id, [])
        if seg.words:
            raw_items = [(w.word, float(w.start), float(w.end)) for w in seg.words]
        else:
            tokens = str(seg.text or "").split()
            if not tokens:
                continue
            step = max(0.05, (float(seg.end) - float(seg.start)) / len(tokens))
            raw_items = [
                (tok, float(seg.start + idx * step), float(seg.start + (idx + 1) * step))
                for idx, tok in enumerate(tokens)
            ]
        first_text_norm = next((_norm_word_token(t) for t in str(seg.text or "").split() if _norm_word_token(t)), "")
        for w_idx_in_seg, (w_txt, w_s, w_e) in enumerate(raw_items):
            norm_tok = _norm_word_token(w_txt)
            # Suppress overlapping Whisper tail/head repeats and unprompted boundary leaks
            if norm_tok and any(
                _norm_word_token(prev_txt) == norm_tok
                and (
                    abs(w_s - prev_s) <= 0.35
                    or (w_idx_in_seg == 0 and first_text_norm != norm_tok and abs(w_s - prev_e) <= 0.15)
                )
                for _, prev_txt, prev_s, prev_e in bucket[-8:]
            ):
                continue
            bucket.append((uid, str(w_txt), w_s, w_e))
            uid += 1
    return words_by_clip


def time_remap(
    segments: list[TranscriptSegment],
    cuts: list[EditCut],
    *,
    cut_overlaps: list[float] | None = None,
    normalize_casing: bool = False,
) -> list[RemappedWord]:
    """
    Map raw Whisper word timestamps cleanly onto the post-cut & speed-ramped timeline.
    Assigns boundary-straddling words to the cut holding their majority/midpoint overlap so
    sub-beat splits never duplicate words across adjacent cut edges.
    """
    words_by_clip = _collect_deduped_words_by_clip(segments)

    remapped: list[RemappedWord] = []
    timeline_cursor = 0.0
    prev_cut: EditCut | None = None
    emitted_abutting_ids: set[int] = set()

    for c_idx, cut in enumerate(cuts):
        cut_out_dur = (cut.source_end - cut.source_start) / cut.speed
        is_abutting = (
            prev_cut is not None
            and prev_cut.clip_id == cut.clip_id
            and abs(cut.source_start - prev_cut.source_end) <= 0.06
        )
        if not is_abutting:
            emitted_abutting_ids.clear()

        for word_uid, word_text, w_start, w_end in words_by_clip.get(cut.clip_id, []):
            if w_end <= cut.source_start or w_start >= cut.source_end:
                continue
            ov = min(cut.source_end, w_end) - max(cut.source_start, w_start)
            w_dur = max(0.01, w_end - w_start)
            mid = 0.5 * (w_start + w_end)
            # Only keep words whose midpoint or >=50% duration falls inside this cut
            if (ov / w_dur) < 0.50 and not (cut.source_start <= mid < cut.source_end):
                continue
            if word_uid in emitted_abutting_ids:
                continue
            clipped_start = max(cut.source_start, w_start)
            clipped_end = min(cut.source_end, w_end)
            if clipped_end <= clipped_start:
                continue
            emitted_abutting_ids.add(word_uid)
            out_s = timeline_cursor + (clipped_start - cut.source_start) / cut.speed
            out_e = timeline_cursor + (clipped_end - cut.source_start) / cut.speed
            remapped.append(
                RemappedWord(word=word_text, out_start=round(out_s, 3), out_end=round(max(out_s + 0.08, out_e), 3))
            )
        prev_cut = cut
        overlap_after = cut_overlaps[c_idx] if cut_overlaps and c_idx < len(cut_overlaps) else 0.0
        timeline_cursor += max(0.05, cut_out_dur - overlap_after)

    if normalize_casing:
        return normalize_caption_casing(remapped)
    return remapped


def assign_words_to_cuts(
    blueprint: Any,
    *,
    transcript_segments: list[TranscriptSegment] | None = None,
    remapped_words: list[Any] | None = None,
    project_dir: Path | None = None,
) -> list[list[str]]:
    """
    Assign spoken words exclusively to each cut by matching raw word `start` inside `[cut.source_start, cut.source_end]`.
    Never duplicates a word across beats and deduplicates overlapping Whisper segment repeats.
    """
    cuts = list(getattr(blueprint, "cuts", []) or [])
    per_cut: list[list[str]] = [[] for _ in cuts]
    if not cuts:
        return per_cut

    segs: list[TranscriptSegment] = []
    if transcript_segments:
        segs = list(transcript_segments)
    elif remapped_words and hasattr(remapped_words[0], "text") and hasattr(remapped_words[0], "start"):
        segs = list(remapped_words)
    elif project_dir is not None:
        tr_path = Path(project_dir) / "02_index" / "transcript.json"
        if tr_path.is_file():
            try:
                raw_tr = json.loads(tr_path.read_text(encoding="utf-8"))
                segs = [TranscriptSegment.model_validate(s) for s in raw_tr if isinstance(s, dict)]
            except (OSError, json.JSONDecodeError, ValueError):
                segs = []

    if segs:
        segs = reconcile_transcript_boundary_words(segs)
        words_by_clip = _collect_deduped_words_by_clip(segs)

        claimed: set[int] = set()
        for c_idx, cut in enumerate(cuts):
            next_starts = [c.source_start for c in cuts[c_idx + 1 :] if c.clip_id == cut.clip_id]
            next_s = min(next_starts) if next_starts else None
            for w_uid, w_txt, w_s, _w_e in words_by_clip.get(cut.clip_id, []):
                if w_uid in claimed:
                    continue
                if not (float(cut.source_start) <= w_s <= float(cut.source_end)):
                    continue
                if abs(w_s - float(cut.source_end)) < 1e-6 and next_s is not None and next_s <= w_s:
                    continue
                claimed.add(w_uid)
                per_cut[c_idx].append(str(w_txt))
        return per_cut

    # Fallback when only timeline RemappedWords are available: strict non-overlapping partition (never bleed +/-0.08s)
    if remapped_words:
        claimed_rw: set[int] = set()
        cursor = 0.0
        for c_idx, cut in enumerate(cuts):
            dur = (float(cut.source_end) - float(cut.source_start)) / max(0.1, float(getattr(cut, "speed", 1.0)))
            t_lo, t_hi = cursor, cursor + dur
            is_last = c_idx == len(cuts) - 1
            for r_idx, rw in enumerate(remapped_words):
                if r_idx in claimed_rw:
                    continue
                os_t = float(getattr(rw, "out_start", -1.0))
                if (t_lo <= os_t < t_hi) or (is_last and t_lo <= os_t <= t_hi):
                    claimed_rw.add(r_idx)
                    per_cut[c_idx].append(str(getattr(rw, "word", "")))
            cursor = t_hi
    return per_cut


def normalize_caption_casing(words: list[RemappedWord]) -> list[RemappedWord]:
    """
    Keep sentence starts and proper nouns capitalized; lowercase Hinglish function words
    mid-sentence (lekin, toh, hum, kis, aur, ke, ko, mein, hai, ...).
    """
    out: list[RemappedWord] = []
    for idx, rw in enumerate(words):
        raw = rw.word.strip()
        if not raw or contains_devanagari(raw):
            out.append(rw)
            continue
        is_sent_start = (idx == 0) or (words[idx - 1].word.strip().endswith((".", "?", "!")))
        m = re.match(r"^([^A-Za-z0-9]*)([A-Za-z0-9'-]+)([^A-Za-z0-9]*)$", raw)
        if not m:
            out.append(rw)
            continue
        pre, core, post = m.groups()
        low = core.lower()
        # Preserve all-caps acronyms (e.g. AI, SEBI, GDP) of len >= 2
        if core.isupper() and len(core) >= 2 and core.isalpha():
            new_word = raw
        elif low in PROPER_NOUN_WHITELIST:
            new_word = pre + low.capitalize() + post
        elif is_sent_start:
            new_word = pre + (core[0].upper() + core[1:] if len(core) > 1 else core.upper()) + post
        elif low in HINGLISH_FUNCTION_WORDS:
            new_word = pre + low + post
        else:
            new_word = raw
        out.append(RemappedWord(word=new_word, out_start=rw.out_start, out_end=rw.out_end))
    return out


def validate_caption_transcript_alignment(
    remapped_words: list[RemappedWord],
    segments: list[TranscriptSegment],
    cuts: list[EditCut],
) -> dict[str, Any]:
    """
    Verify aligned caption words match transcript segments covered by `cuts`:
    fails on any duplicated adjacent word (unless present consecutively in transcript)
    or any dropped/missing transcript word.
    """
    errors: list[str] = []
    # Collect expected source words covered by cuts (at most once across abutting cuts)
    src_words_by_clip: dict[str, list[tuple[int, str, float, float]]] = {}
    uid = 0
    for seg in segments:
        bucket = src_words_by_clip.setdefault(seg.clip_id, [])
        if seg.words:
            for w in seg.words:
                bucket.append((uid, w.word, float(w.start), float(w.end)))
                uid += 1
        else:
            toks = seg.text.split()
            step = max(0.05, (seg.end - seg.start) / max(1, len(toks)))
            for i, tok in enumerate(toks):
                bucket.append((uid, tok, seg.start + i * step, seg.start + (i + 1) * step))
                uid += 1

    expected: list[str] = []
    seen_uids: set[int] = set()
    prev_cut: EditCut | None = None
    for cut in cuts:
        is_abut = prev_cut is not None and prev_cut.clip_id == cut.clip_id and abs(cut.source_start - prev_cut.source_end) <= 0.06
        if not is_abut:
            seen_uids.clear()
        for wuid, wt, ws, we in src_words_by_clip.get(cut.clip_id, []):
            if we <= cut.source_start or ws >= cut.source_end:
                continue
            ov = min(cut.source_end, we) - max(cut.source_start, ws)
            mid = 0.5 * (ws + we)
            if (ov / max(0.01, we - ws)) < 0.50 and not (cut.source_start <= mid < cut.source_end):
                continue
            if wuid in seen_uids:
                continue
            seen_uids.add(wuid)
            nt = _norm_tok(wt)
            if nt:
                expected.append(nt)
        prev_cut = cut

    actual = [_norm_tok(rw.word) for rw in remapped_words if _norm_tok(rw.word)]
    # Allowed adjacent pairs directly from transcript
    allowed_adj: set[tuple[str, str]] = set()
    for seg in segments:
        stoks = [_norm_tok(t) for t in seg.text.split() if _norm_tok(t)]
        for i in range(len(stoks) - 1):
            if stoks[i] == stoks[i + 1]:
                allowed_adj.add((stoks[i], stoks[i + 1]))
    for i in range(len(expected) - 1):
        if expected[i] == expected[i + 1]:
            allowed_adj.add((expected[i], expected[i + 1]))

    for i in range(len(actual) - 1):
        if actual[i] == actual[i + 1] and (actual[i], actual[i + 1]) not in allowed_adj:
            errors.append(f"DUPLICATE_ADJACENT_WORD: '{actual[i]} {actual[i + 1]}' at word index {i}")

    # Check sequence equality / missing words
    e_idx = 0
    missing: list[str] = []
    for tok in actual:
        if e_idx < len(expected) and tok == expected[e_idx]:
            e_idx += 1
        elif e_idx < len(expected) and tok in expected[e_idx : e_idx + 4]:
            jump = expected[e_idx : e_idx + 4].index(tok)
            missing.extend(expected[e_idx : e_idx + jump])
            e_idx += jump + 1
    if e_idx < len(expected):
        missing.extend(expected[e_idx:])
    if missing:
        errors.append(f"MISSING_TRANSCRIPT_WORDS: {missing[:10]}")

    return {
        "passed": len(errors) == 0,
        "expected_count": len(expected),
        "actual_count": len(actual),
        "errors": errors,
    }


def _chunk_words(
    words: list[RemappedWord],
    words_per_chunk: int,
    max_gap_sec: float = 0.45,
) -> list[list[RemappedWord]]:
    """Group consecutive words into chunks, breaking on silence gaps or sentence boundaries."""
    chunks: list[list[RemappedWord]] = []
    cur: list[RemappedWord] = []
    for w in words:
        if cur and (
            len(cur) >= words_per_chunk
            or (w.out_start - cur[-1].out_end) > max_gap_sec
            or str(cur[-1].word or "").strip().endswith((".", "!", "?"))
        ):
            chunks.append(cur)
            cur = []
        cur.append(w)
    if cur:
        chunks.append(cur)
    return chunks


_CAPTION_FUNCTION_WORDS: frozenset[str] = frozenset(
    {
        "the", "a", "an", "and", "or", "but", "if", "of", "to", "in", "on", "at",
        "by", "for", "with", "that", "this", "is", "are", "was", "were",
        "its", "my", "your", "as", "so", "from", "into",
    }
)


def _ends_on_function_word(ch: list[RemappedWord]) -> bool:
    if not ch:
        return False
    raw = str(ch[-1].word or "").strip()
    if raw.endswith((".", "!", "?", ",", ";", ":")):
        return False
    tok = re.sub(r"[^\w]+", "", raw.lower())
    return tok in _CAPTION_FUNCTION_WORDS


def _chunk_phrase_words(words: list[RemappedWord], min_words: int = 2, max_words: int = 5) -> list[list[RemappedWord]]:
    """Group words into 2-5 word phrases aligned to word timings, never crossing sentences, avoiding function-word endings and <0.8s fragments."""
    deduped: list[RemappedWord] = []
    for w in words:
        tok = re.sub(r"[^\w]+", "", str(w.word or "").lower())
        if deduped and tok and tok == re.sub(r"[^\w]+", "", str(deduped[-1].word or "").lower()):
            continue
        deduped.append(w)

    chunks = _chunk_words(deduped, max_words, max_gap_sec=0.35)
    if not chunks:
        return []

    # Shift trailing function words onto the next same-sentence chunk so no chunk ends on a function word
    adjusted: list[list[RemappedWord]] = [list(c) for c in chunks]
    idx = 0
    while idx < len(adjusted) - 1:
        cur = adjusted[idx]
        nxt = adjusted[idx + 1]
        cur_ends_sent = str(cur[-1].word or "").strip().endswith((".", "!", "?"))
        if not cur_ends_sent and (nxt[0].out_start - cur[-1].out_end) <= 0.45:
            while len(cur) > min_words and len(nxt) < max_words and _ends_on_function_word(cur):
                nxt.insert(0, cur.pop())
        idx += 1

    # Merge or rebalance short (< min_words or < 0.80s) chunks within the same sentence
    merged: list[list[RemappedWord]] = []
    for ch in adjusted:
        if not ch:
            continue
        dur = float(ch[-1].out_end - ch[0].out_start)
        if merged:
            prev = merged[-1]
            prev_dur = float(prev[-1].out_end - prev[0].out_start)
            gap = float(ch[0].out_start - prev[-1].out_end)
            prev_ends_sent = str(prev[-1].word or "").strip().endswith((".", "!", "?"))
            needs_fix = (
                len(ch) < min_words
                or dur < 0.80
                or prev_dur < 0.80
                or _ends_on_function_word(prev)
            )
            if not prev_ends_sent and gap <= 0.55 and needs_fix:
                if len(prev) + len(ch) <= max_words:
                    prev.extend(ch)
                    continue
                # Rebalance prev + ch so neither ends on a function word and both have >= min_words and >= 0.80s if possible
                comb = prev + ch
                best_split: tuple[float, int] | None = None
                for k in range(min_words, len(comb) - min_words + 1):
                    lh, rh = comb[:k], comb[k:]
                    if _ends_on_function_word(lh):
                        continue
                    l_dur = float(lh[-1].out_end - lh[0].out_start)
                    r_dur = float(rh[-1].out_end - rh[0].out_start)
                    score = min(l_dur, r_dur) + (0.5 if (l_dur >= 0.80 and r_dur >= 0.80) else 0.0)
                    if best_split is None or score > best_split[0]:
                        best_split = (score, k)
                if best_split is not None:
                    k = best_split[1]
                    merged[-1] = comb[:k]
                    merged.append(comb[k:])
                    continue
        merged.append(ch)
    return merged


def _pick_clear_keyword_y(base_y_pct: float, face_center_y: float | None) -> float:
    """Keep keyword_pop upper-middle (`~0.16`) and strictly clear of face center if detected."""
    y = max(0.11, min(0.76, float(base_y_pct)))
    if face_center_y is not None and 0.05 < face_center_y < 0.95:
        if abs(y - face_center_y) < 0.22:
            y = 0.13 if face_center_y >= 0.34 else min(0.70, face_center_y + 0.26)
    return round(y, 3)


def box_edge_clearance(
    box_a: tuple[float, float, float, float],
    box_b: tuple[float, float, float, float],
) -> float:
    """Return >=0 edge-to-edge Euclidean gap in px between two AABBs, or negative overlap depth if intersecting."""
    ax1, ay1, ax2, ay2 = box_a
    bx1, by1, bx2, by2 = box_b
    dx = max(bx1 - ax2, ax1 - bx2, 0.0)
    dy = max(by1 - ay2, ay1 - by2, 0.0)
    if dx == 0.0 and dy == 0.0:
        ox = min(ax2, bx2) - max(ax1, bx1)
        oy = min(ay2, by2) - max(ay1, by1)
        return -round(min(ox, oy), 2)
    return round(math.hypot(dx, dy), 2)


def estimate_caption_bbox(
    phrase_text: str,
    cx: float,
    y_top: float,
    font_size: int,
    outline_px: int,
    safe_x0: int,
    safe_x1: int,
) -> tuple[float, float, float, float]:
    """Conservative pixel AABB `(x1, y1, x2, y2)` for a phrase caption anchored top-center at `(cx, y_top)`."""
    avail_w = max(200.0, float(safe_x1 - safe_x0 - 2 * outline_px))
    est_char_w = float(font_size) * 0.56
    text_w = max(est_char_w * 2.0, len(phrase_text.strip()) * est_char_w)
    n_lines = max(1, int(math.ceil(text_w / avail_w)))
    bw = min(avail_w, text_w) + 2.0 * outline_px
    bh = n_lines * (float(font_size) * 1.18) + 2.0 * outline_px
    x1 = max(float(safe_x0), float(cx) - bw * 0.5)
    x2 = min(float(safe_x1), float(cx) + bw * 0.5)
    return (round(x1, 1), round(float(y_top), 1), round(x2, 1), round(float(y_top) + bh, 1))


def estimate_keyword_pop_bbox(
    small_line: str,
    accent_line: str,
    cx: float,
    y_top: float,
    small_sz: int,
    large_sz: int,
    out_w: int,
) -> tuple[float, float, float, float]:
    """Conservative pixel AABB covering two-tier `keyword_pop` stacked lines."""
    gap = max(8, int(round(small_sz * 1.25)))
    w_small = len(small_line.strip()) * float(small_sz) * 0.58 + 16.0
    # Anton / bold accent is slightly condensed (~0.50*size per uppercase char)
    w_large = len(accent_line.strip()) * float(large_sz) * 0.50 + 24.0
    bw = min(float(out_w) - 100.0, max(w_small, w_large))
    bh = float(gap) + float(large_sz) * 1.05 + 16.0
    x1 = max(0.0, float(cx) - bw * 0.5)
    x2 = min(float(out_w), float(cx) + bw * 0.5)
    return (round(x1, 1), round(float(y_top), 1), round(x2, 1), round(float(y_top) + bh, 1))


def resolve_timeline_layout_at(t_out: float, blueprint: EditBlueprint | None) -> str:
    """Return active layout mode at timeline timestamp `t_out`: fullscreen, split_top_graphic, pip, or full-frame."""
    if blueprint is None:
        return "full-frame"
    for br in reversed(blueprint.brolls):
        br_end = max(br.timeline_start, br.timeline_start + br.duration - 1e-4)
        if br.timeline_start <= t_out < br_end:
            eff = br.usage_mode if br.usage_mode != "auto" else br.placement
            if eff in {"fullscreen", "parallax_25d", "screen_zoom", "framed_landscape"}:
                return "fullscreen"
            if eff in {"split_top_graphic", "split_top"}:
                return "split_top_graphic"
            if eff in {"pip", "pip_top", "pip_top_left", "pip_top_right", "pip_graphic"}:
                return "pip"
    return "full-frame"


def active_graphic_content_rects_at(
    t_out: float,
    blueprint: EditBlueprint | None,
    out_w: int,
    out_h: int,
) -> list[tuple[float, float, float, float]]:
    """Return bounding rects occupied by active B-roll charts/cards or MotionOverlays at `t_out`."""
    rects: list[tuple[float, float, float, float]] = []
    if blueprint is None:
        return rects
    is_port = out_h > out_w
    for br in blueprint.brolls:
        br_end = max(br.timeline_start, br.timeline_start + br.duration - 1e-4)
        if br.timeline_start <= t_out < br_end:
            eff = br.usage_mode if br.usage_mode != "auto" else br.placement
            if eff in {"split_top_graphic", "split_top"}:
                half_h = (out_h * 46 // 100) // 2 * 2
                # Protect the ENTIRE top graphic panel + divider bar (0..half_h) so captions NEVER enter the panel.
                rects.append((0.0, 0.0, float(out_w), float(half_h)))
            elif eff in {"fullscreen", "parallax_25d", "screen_zoom", "framed_landscape"}:
                # Fullscreen chart/graphic panels occupy y ~ 8%..72% (clear of bottom caption lane y ~ 73.5%..85%).
                if is_port:
                    rects.append((30.0, float(int(round(out_h * 0.08))), float(out_w - 30), float(int(round(out_h * 0.72)))))
                else:
                    rects.append((float(int(round(out_w * 0.06))), float(int(round(out_h * 0.12))), float(int(round(out_w * 0.94))), float(int(round(out_h * 0.76)))))
            elif eff in {"pip", "pip_top", "pip_top_left", "pip_top_right", "pip_graphic"}:
                pip_h = float(max(240, int(round(out_h * 0.23))))
                pip_w = float(min(int(round(out_w * 0.50)), max(int(round(pip_h * 0.90)), int(round(out_w * 0.36)))))
                ty = 110.0 if is_port else 80.0
                if br.placement == "pip_top_left":
                    rects.append((50.0, ty - 6.0, 62.0 + pip_w, ty + pip_h + 12.0))
                elif br.placement == "pip_top_right":
                    rects.append((float(out_w) - 62.0 - pip_w, ty - 6.0, float(out_w) - 50.0, ty + pip_h + 12.0))
                else:
                    mx = float(out_w) * 0.5
                    rects.append((mx - pip_w * 0.5 - 6.0, ty - 6.0, mx + pip_w * 0.5 + 6.0, ty + pip_h + 12.0))
    for mc in blueprint.motion_cards:
        mc_end = max(mc.timeline_start, mc.timeline_start + mc.duration - 1e-4)
        if mc.timeline_start <= t_out < mc_end:
            yb = float(int(out_h * 0.11))
            box_h = 118.0 if mc.subtext else 86.0
            rects.append((64.0, yb - 4.0, float(out_w - 64), yb + box_h + 10.0))
    return rects


def _active_keyword_pop_reserved_rects_at(
    t_out: float,
    blueprint: EditBlueprint | None,
    keyword_pops: list[KeywordPopOverlay] | None,
    cx: float,
    small_sz: int,
    large_sz: int,
    out_w: int,
    out_h: int,
) -> list[tuple[float, float, float, float]]:
    """Return conservative rects for any `keyword_pop` active at `t_out` so captions avoid top-card overlap."""
    pops = list(keyword_pops or (blueprint.keyword_pops if blueprint else []) or [])
    rects: list[tuple[float, float, float, float]] = []
    min_safe_top = int(round(out_h * 0.06))
    for kp in pops:
        kp_end = max(kp.timeline_start, kp.timeline_start + kp.duration - 1e-4)
        if kp.timeline_start <= t_out < kp_end:
            yt = max(min_safe_top, int(round(out_h * min(0.18, float(kp.y_pct)))))
            box = estimate_keyword_pop_bbox(kp.small_line, kp.accent_line, cx, float(yt), small_sz, large_sz, out_w)
            rects.append((box[0] - 8.0, box[1] - 8.0, box[2] + 8.0, box[3] + 8.0))
    return rects


def _collect_timeline_boundaries(
    blueprint: EditBlueprint | None,
    cut_overlaps: list[float] | None,
) -> list[float]:
    """
    Collect sorted layout-transition boundaries (B-roll start/end, plus crossfade or
    clip/crop-changing cuts). Does NOT split phrases across hard speaker cuts when
    layout and framing remain unchanged.
    """
    if blueprint is None:
        return []
    bounds: set[float] = set()
    cur = 0.0
    for idx, c in enumerate(blueprint.cuts):
        dur = (c.source_end - c.source_start) / max(0.01, c.speed)
        ov = cut_overlaps[idx] if cut_overlaps and idx < len(cut_overlaps) else 0.0
        cur += max(0.05, dur - ov)
        if idx < len(blueprint.cuts) - 1:
            nxt = blueprint.cuts[idx + 1]
            # Only split at cut if camera/clip/crop changes or crossfade overlaps;
            # keep phrases continuous across same-angle hard cuts when layout is unchanged.
            if (ov > 0.01) or (nxt.clip_id != c.clip_id) or (nxt.crop_mode != c.crop_mode):
                bounds.add(round(cur, 3))
    for br in blueprint.brolls:
        eff = br.usage_mode if br.usage_mode != "auto" else br.placement
        if eff in {"split_top_graphic", "split_top", "pip", "pip_top", "pip_top_left", "pip_top_right", "pip_graphic"}:
            bounds.add(round(float(br.timeline_start), 3))
            bounds.add(round(float(br.timeline_start + br.duration), 3))
    return sorted(b for b in bounds if b > 0.05)


def _split_grouped_at_boundaries(
    grouped: list[tuple[list[RemappedWord], float | None, float | None]],
    boundaries: list[float],
) -> list[tuple[list[RemappedWord], float | None, float | None]]:
    """Split any caption chunk spanning a layout boundary without duplicating single words."""
    if not boundaries:
        return grouped
    result: list[tuple[list[RemappedWord], float | None, float | None]] = []

    def _emit_split(chunk: list[RemappedWord], lo: float, hi: float) -> None:
        if hi - lo < 0.08 or not chunk:
            return
        cuts_inside = [b for b in boundaries if lo + 0.08 < b < hi - 0.08]
        if not cuts_inside:
            result.append((chunk, lo, hi))
            return
        b = cuts_inside[0]
        if len(chunk) >= 2:
            left_w = [w for w in chunk if 0.5 * (w.out_start + w.out_end) <= b]
            right_w = [w for w in chunk if 0.5 * (w.out_start + w.out_end) > b]
            if left_w and right_w:
                _emit_split(left_w, lo, min(b - 0.05, max(left_w[-1].out_end, lo + 0.08)))
                _emit_split(right_w, max(b + 0.02, min(right_w[0].out_start, hi - 0.08)), hi)
                return
        # Single word (or indivisible span) near boundary: assign cleanly to the dominant side
        # instead of emitting two duplicate 1-word flashes.
        mid_all = 0.5 * (lo + hi)
        if mid_all <= b:
            _emit_split(chunk, lo, min(hi, b - 0.05))
        else:
            _emit_split(chunk, max(lo, b + 0.02), hi)

    for ch, c_min, c_max in grouped:
        if not ch:
            continue
        rs = max(c_min, ch[0].out_start) if c_min is not None else ch[0].out_start
        re_t = min(c_max, ch[-1].out_end) if c_max is not None else ch[-1].out_end
        _emit_split(ch, rs, re_t)
    return result


def expand_protected_mic_box(
    x1: float,
    y1: float,
    x2: float,
    y2: float,
    frame_w: int,
    frame_h: int,
    *,
    margin_px: float = 16.0,
) -> tuple[float, float, float, float]:
    """Expand detected lavalier mic box by `margin_px` (16px default) clamped cleanly inside frame."""
    return (
        max(0.0, float(x1) - margin_px),
        max(0.0, float(y1) - margin_px),
        min(float(frame_w), float(x2) + margin_px),
        min(float(frame_h), float(y2) + margin_px),
    )


def detect_lav_mic_region_in_frame(
    frame_bgr: Any,
    prot_box: tuple[float, float, float, float] | None,
    face_box: tuple[float, float, float, float] | None = None,
) -> tuple[float, float, float, float] | None:
    """
    Detect a dark compact chest lavalier microphone region just below the protected chin box.
    Returns `(x1, y1, x2, y2)` in frame pixels, or `None` if no compact dark mic clip is present.
    """
    if frame_bgr is None or prot_box is None:
        return None
    import cv2
    import numpy as np

    fh_img, fw_img = frame_bgr.shape[:2]
    px1, _py1, px2, py2 = prot_box
    fx1, fw_box = (face_box[0], face_box[2]) if face_box is not None else (px1, max(80.0, px2 - px1))
    rx0 = max(0, int(round(fx1 + fw_box * 0.12)))
    rx1 = min(fw_img, int(round(fx1 + fw_box * 0.88)))
    ry0 = max(0, int(round(py2 - 40.0)))
    ry1 = min(fh_img, int(round(py2 + max(200.0, 0.72 * fw_box))))
    if rx1 - rx0 < 24 or ry1 - ry0 < 24:
        return None

    roi = cv2.cvtColor(frame_bgr[ry0:ry1, rx0:rx1], cv2.COLOR_BGR2GRAY)
    # Must sit on visible upper torso/shirt brighter than dark background on average
    if float(np.percentile(roi, 80)) < 95.0:
        return None
    mask = (roi < 48).astype(np.uint8)
    n_lbl, _lbls, stats, _ = cv2.connectedComponentsWithStats(mask)
    best: tuple[int, tuple[float, float, float, float]] | None = None
    scale_ref = (fw_img / 1080.0) * (fh_img / 1920.0)
    min_area = max(80, int(round(250 * scale_ref)))
    max_area = max(1200, int(round(9000 * scale_ref)))
    for i in range(1, n_lbl):
        area = int(stats[i, cv2.CC_STAT_AREA])
        bw_c = int(stats[i, cv2.CC_STAT_WIDTH])
        bh_c = int(stats[i, cv2.CC_STAT_HEIGHT])
        if min_area <= area <= max_area and bw_c <= int(0.45 * (rx1 - rx0)) and bh_c <= int(0.50 * (ry1 - ry0)):
            box_c = (
                float(rx0 + stats[i, cv2.CC_STAT_LEFT]),
                float(ry0 + stats[i, cv2.CC_STAT_TOP]),
                float(rx0 + stats[i, cv2.CC_STAT_LEFT] + bw_c),
                float(ry0 + stats[i, cv2.CC_STAT_TOP] + bh_c),
            )
            if best is None or area > best[0]:
                best = (area, box_c)
    return best[1] if best is not None else None


def track_clip_lav_mic(
    video_path: Path,
    face_track: dict[str, Any],
    *,
    sample_step_sec: float = 0.2,
    carry_max_sec: float = 1.0,
) -> dict[str, Any]:
    """
    Track chest lavalier mic every `0.2s` across `video_path` using template match from the first clean
    detection plus dark-blob fallback near the chest, linear interpolation <= 1.0s, and carry-forward <= 1.0s.
    """
    import cv2

    cap = cv2.VideoCapture(str(video_path))
    if not cap.isOpened():
        return {"available": False, "samples": [], "coverage_pct": 0.0, "usable_coverage_pct": 0.0}

    fps = float(cap.get(cv2.CAP_PROP_FPS) or 30.0)
    total_frames = int(cap.get(cv2.CAP_PROP_FRAME_COUNT) or 0)
    sw = int(cap.get(cv2.CAP_PROP_FRAME_WIDTH) or face_track.get("width") or 1080)
    sh = int(cap.get(cv2.CAP_PROP_FRAME_HEIGHT) or face_track.get("height") or 1920)
    dur = total_frames / fps if (total_frames > 0 and fps > 0) else float(face_track.get("duration_sec") or 0.0)

    sample_times: list[float] = []
    t_cur = 0.0
    step = max(0.05, float(sample_step_sec))
    while t_cur <= dur + 1e-6:
        sample_times.append(round(min(max(0.0, dur - 0.01), t_cur), 3))
        t_cur += step

    raw_samples: list[dict[str, Any]] = []
    tmpl_gray: Any = None
    tmpl_size: tuple[int, int] = (0, 0)
    pad = 6
    target_frames = [min(max(0, total_frames - 1), int(round(ts * fps))) for ts in sample_times]
    frame_idx = 0
    ptr = 0

    while ptr < len(target_frames):
        wanted = target_frames[ptr]
        if wanted - frame_idx > 10:
            cap.set(cv2.CAP_PROP_POS_FRAMES, wanted)
            frame_idx = wanted
        ok, frame = False, None
        while frame_idx <= wanted:
            ok, frame = cap.read()
            frame_idx += 1
            if not ok:
                break
        if not ok or frame is None:
            break
        ts = sample_times[ptr]
        ptr += 1

        f_rec = sample_raw_face_at(face_track, ts)
        fb_raw = f_rec.get("box")
        if fb_raw is None:
            raw_samples.append({"t": ts, "box": None, "status": "no_face"})
            continue

        fb = (float(fb_raw[0]), float(fb_raw[1]), float(fb_raw[2]), float(fb_raw[3]))
        prot = expand_protected_face_box(*fb, sw, sh, margin_px=36.0)
        blob_box = detect_lav_mic_region_in_frame(frame, prot, fb)

        if tmpl_gray is None and blob_box is not None:
            bx1, by1, bx2, by2 = [int(round(v)) for v in blob_box]
            y1p, y2p = max(0, by1 - pad), min(sh, by2 + pad)
            x1p, x2p = max(0, bx1 - pad), min(sw, bx2 + pad)
            if y2p > y1p + 6 and x2p > x1p + 6:
                tmpl_gray = cv2.cvtColor(frame[y1p:y2p, x1p:x2p], cv2.COLOR_BGR2GRAY)
                tmpl_size = (bx2 - bx1, by2 - by1)

        chosen_box: tuple[float, float, float, float] | None = None
        if tmpl_gray is not None:
            fx, fy, fw, fh = fb
            rx0 = max(0, int(round(fx + fw * 0.10)))
            rx1 = min(sw, int(round(fx + fw * 0.90)))
            ry0 = max(0, int(round(fy + fh * 1.05)))
            ry1 = min(sh, int(round(fy + fh * 2.25)))
            th, tw = tmpl_gray.shape[:2]
            if (rx1 - rx0) > tw + 4 and (ry1 - ry0) > th + 4:
                gray_roi = cv2.cvtColor(frame[ry0:ry1, rx0:rx1], cv2.COLOR_BGR2GRAY)
                res = cv2.matchTemplate(gray_roi, tmpl_gray, cv2.TM_CCOEFF_NORMED)
                _minv, maxv, _minl, maxl = cv2.minMaxLoc(res)
                if maxv >= 0.58:
                    mx = float(rx0 + maxl[0] + pad)
                    my = float(ry0 + maxl[1] + pad)
                    chosen_box = (mx, my, mx + float(tmpl_size[0]), my + float(tmpl_size[1]))

        if chosen_box is None:
            chosen_box = blob_box

        if chosen_box is not None:
            raw_samples.append({"t": ts, "box": [round(v, 1) for v in chosen_box], "status": "detected"})
        else:
            raw_samples.append({"t": ts, "box": None, "status": "missing"})

    cap.release()

    # Interpolate gaps <= carry_max_sec between detected boxes, then carry forward <= carry_max_sec
    det_indices = [i for i, r in enumerate(raw_samples) if r.get("box") is not None]
    for a_i, b_i in zip(det_indices, det_indices[1:], strict=False):
        if b_i - a_i > 1:
            t_a, t_b = float(raw_samples[a_i]["t"]), float(raw_samples[b_i]["t"])
            if (t_b - t_a) <= carry_max_sec + 1e-6:
                ba, bb = raw_samples[a_i]["box"], raw_samples[b_i]["box"]
                for k in range(a_i + 1, b_i):
                    alpha = (float(raw_samples[k]["t"]) - t_a) / max(1e-6, t_b - t_a)
                    raw_samples[k]["box"] = [round(ba[j] + alpha * (bb[j] - ba[j]), 1) for j in range(4)]
                    raw_samples[k]["status"] = "interpolated"

    last_box: list[float] | None = None
    last_t = -999.0
    for r in raw_samples:
        if r["status"] in {"detected", "interpolated"} and r.get("box") is not None:
            last_box = list(r["box"])
            last_t = float(r["t"])
        elif r["status"] == "missing" and last_box is not None and (float(r["t"]) - last_t) <= carry_max_sec + 1e-6:
            r["box"] = list(last_box)
            r["status"] = "carried"

    n_tot = len(raw_samples)
    n_det = sum(1 for r in raw_samples if r["status"] == "detected")
    n_use = sum(1 for r in raw_samples if r.get("box") is not None)
    cov_pct = round(100.0 * n_det / float(n_tot), 2) if n_tot > 0 else 0.0
    usable_pct = round(100.0 * n_use / float(n_tot), 2) if n_tot > 0 else 0.0
    return {
        "available": True,
        "width": sw,
        "height": sh,
        "duration_sec": round(dur, 3),
        "sample_step_sec": step,
        "carry_max_sec": carry_max_sec,
        "detected_samples": n_det,
        "total_samples": n_tot,
        "coverage_pct": cov_pct,
        "usable_coverage_pct": usable_pct,
        "samples": raw_samples,
    }


def sample_raw_mic_at(
    mic_track: dict[str, Any] | None,
    t_sec: float,
    *,
    carry_max_sec: float = 1.0,
) -> dict[str, Any]:
    """Interpolate tracked source mic box at `t_sec`, carrying last detection up to `carry_max_sec`."""
    samples = (mic_track or {}).get("samples") or []
    if not samples:
        return {"box": None, "status": "missing"}
    if t_sec <= float(samples[0]["t"]):
        return {"box": samples[0].get("box"), "status": samples[0].get("status", "missing")}
    prev = samples[0]
    for cur in samples[1:]:
        tc = float(cur["t"])
        if t_sec <= tc:
            tp = float(prev["t"])
            if prev.get("box") is not None and cur.get("box") is not None and (tc - tp) <= carry_max_sec + 1e-4:
                a = (t_sec - tp) / max(1e-6, tc - tp)
                b0, b1 = prev["box"], cur["box"]
                return {"box": [b0[j] + a * (b1[j] - b0[j]) for j in range(4)], "status": "interpolated"}
            if prev.get("box") is not None and (t_sec - tp) <= carry_max_sec + 1e-4:
                return {"box": list(prev["box"]), "status": "carried"}
            return {"box": cur.get("box"), "status": cur.get("status", "missing")}
        prev = cur
    if prev.get("box") is not None and (t_sec - float(prev["t"])) <= carry_max_sec + 1e-4:
        return {"box": list(prev["box"]), "status": "carried"}
    return {"box": None, "status": "missing"}


def ensure_clip_mic_boxes(
    manifest: ProjectManifest | None,
    face_tracks_by_clip: dict[str, dict[str, Any]] | None,
    project_dir: Path | None = None,
) -> None:
    """Populate `mic_track` (0.2s tracking + median `mic_box`) on raw speaker tracks."""
    if manifest is None or not face_tracks_by_clip:
        return

    by_id = manifest.by_id()
    p_dir = project_dir
    if p_dir is None and getattr(manifest, "project_root", None):
        p_dir = Path(str(manifest.project_root))
    for cid, track in face_tracks_by_clip.items():
        if not isinstance(track, dict):
            continue
        has_full_track = isinstance(track.get("mic_track"), dict) and bool(track["mic_track"].get("samples"))
        if track.get("mic_box_checked") and (has_full_track or track.get("mic_box")):
            continue
        track["mic_box_checked"] = True
        item = by_id.get(cid)
        samples = track.get("samples") or []
        if item is None or item.category != "raw" or not samples:
            continue
        vpath = (p_dir / item.relative_path) if p_dir is not None else Path(item.relative_path)
        if not vpath.is_file():
            continue
        m_track = track_clip_lav_mic(vpath, track)
        track["mic_track"] = m_track
        det_boxes = [s["box"] for s in m_track.get("samples", []) if s.get("box") is not None]
        if det_boxes:
            found_arr = sorted(det_boxes, key=lambda b: b[1])
            track["mic_box"] = [round(v, 1) for v in found_arr[len(found_arr) // 2]]
        # Persist mic_track into cached face_track JSON when project_dir is on disk
        if p_dir is not None and (p_dir / "02_index" / f"face_track_{cid}.json").is_file():
            try:
                atomic_write_text(p_dir / "02_index" / f"face_track_{cid}.json", json.dumps(track, indent=2))
            except OSError:
                pass  # Safe to skip cache persistence when storage is read-only


def _cut_at_timeline_t(
    t_out: float,
    blueprint: EditBlueprint,
    cut_overlaps: list[float] | None = None,
) -> tuple[EditCut | None, float]:
    cursor = 0.0
    for c_idx, c in enumerate(blueprint.cuts):
        dur = (c.source_end - c.source_start) / max(0.01, c.speed)
        ov = cut_overlaps[c_idx] if cut_overlaps and c_idx < len(cut_overlaps) else 0.0
        end_c = cursor + dur
        if t_out <= end_c + 1e-4 or c_idx == len(blueprint.cuts) - 1:
            return c, max(0.0, t_out - cursor)
        cursor += max(0.05, dur - ov)
    return None, 0.0


def _split_window_bounds_at(t_out: float, blueprint: EditBlueprint) -> tuple[float, float]:
    for b in blueprint.brolls:
        eff = b.usage_mode if b.usage_mode != "auto" else b.placement
        if eff in {"split_top_graphic", "split_top"} and (b.timeline_start - 1e-4) <= t_out <= (b.timeline_start + b.duration + 1e-4):
            return float(b.timeline_start), float(b.timeline_start + b.duration)
    return float(t_out), float(t_out)


def compute_split_bot_y(
    t_start: float,
    t_end: float,
    blueprint: EditBlueprint | None,
    manifest: ProjectManifest | None,
    face_tracks_by_clip: dict[str, dict[str, Any]] | None,
    out_w: int,
    out_h: int,
    *,
    cut_overlaps: list[float] | None = None,
    fallback_face_cy: float = 0.40,
) -> int:
    """
    Compute speaker bottom-panel crop `bot_y` for `split_top_graphic` over `[t_start, t_end]`
    using tracked YuNet face boxes so head + hair stay strictly below the divider bar + caption lane.
    """
    half_h = (out_h * 46 // 100) // 2 * 2
    bot_h = out_h - half_h
    default_y = min(out_h - bot_h, max(0, int(round(fallback_face_cy * out_h - bot_h * 0.36))))
    default_y = (default_y // 2) * 2
    if blueprint is None or not face_tracks_by_clip:
        return default_y

    idx_items = manifest.by_id() if manifest is not None else {}
    head_tops: list[float] = []
    cap_head_tops: list[float] = []
    chin_bots: list[float] = []
    ideals: list[float] = []
    t = t_start
    while t <= t_end + 1e-4:
        tt = min(t, t_end)
        chosen_cut, cut_local_t = _cut_at_timeline_t(tt, blueprint, cut_overlaps)
        if chosen_cut is not None:
            track = face_tracks_by_clip.get(chosen_cut.clip_id)
            if isinstance(track, dict) and track.get("samples"):
                t_src = chosen_cut.source_start + cut_local_t * chosen_cut.speed
                box = sample_raw_face_at(track, t_src).get("box")
                if box is not None:
                    src_w = float(track.get("width") or out_w)
                    src_h = float(track.get("height") or out_h)
                    scale = max(out_w / src_w, out_h / src_h)
                    scaled_h = src_h * scale
                    raw_item = idx_items.get(chosen_cut.clip_id)
                    fcy = float(raw_item.face_center_y) if (raw_item and raw_item.face_center_y) else fallback_face_cy
                    if chosen_cut.crop_mode == "face_focus":
                        crop_y = min(scaled_h - out_h, max(0.0, fcy * scaled_h - out_h * 0.35))
                    else:
                        crop_y = (scaled_h - out_h) * 0.5
                    fy = float(box[1]) * scale - crop_y
                    fh = float(box[3]) * scale
                    if chosen_cut.zoom_punch in {"punch_in", "smooth_push", "pull_back"}:
                        cy_box = fy + fh * 0.5
                        fh_z = fh * 1.15
                        fy_z = (cy_box - out_h * 0.5) * 1.15 + out_h * 0.5 - fh_z * 0.5
                        fy = min(fy, fy_z)
                        fh = max(fy + fh, fy_z + fh_z) - fy
                    head_tops.append(fy - max(42.0, fh * 0.28))
                    # Extra headroom so split_below_divider caption (~112px) clears 36px-expanded face box cleanly (>=60px)
                    cap_head_tops.append(fy - (0.08 * fh + 36.0 + 164.0))
                    chin_bots.append(fy + fh + max(24.0, fh * 0.22))
                    ideals.append((fy + fh * 0.42) - bot_h * 0.36)
        t += 0.1

    if not head_tops:
        return default_y
    min_head = min(head_tops)
    min_cap_head = min(cap_head_tops)
    max_chin = max(chin_bots)
    bot_y = int(round(sum(ideals) / len(ideals)))
    hi_allowed = int(math.floor(min_head))
    lo_allowed = int(math.ceil(max_chin - bot_h))
    if lo_allowed <= hi_allowed:
        target_hi = max(lo_allowed, int(math.floor(min_cap_head)))
        bot_y = max(lo_allowed, min(target_hi, hi_allowed, bot_y))
    else:
        bot_y = hi_allowed
    bot_y = min(out_h - bot_h, max(0, bot_y))
    return (bot_y // 2) * 2


def resolve_timeline_mic_box_at(
    t_out: float,
    blueprint: EditBlueprint | None,
    manifest: ProjectManifest | None,
    face_tracks_by_clip: dict[str, dict[str, Any]] | None,
    out_w: int,
    out_h: int,
    *,
    cut_overlaps: list[float] | None = None,
    margin_px: float = 16.0,
) -> tuple[float, float, float, float] | None:
    """Map dynamic `0.2s` source `mic_track` (fallback median `mic_box`) onto output coordinates with `16px` margin."""
    if blueprint is None or not face_tracks_by_clip:
        return None
    layout = resolve_timeline_layout_at(t_out, blueprint)
    if layout == "fullscreen":
        return None
    cursor = 0.0
    chosen_cut: EditCut | None = None
    cut_local_t = 0.0
    for c_idx, c in enumerate(blueprint.cuts):
        dur = (c.source_end - c.source_start) / max(0.01, c.speed)
        ov = cut_overlaps[c_idx] if cut_overlaps and c_idx < len(cut_overlaps) else 0.0
        end_c = cursor + dur
        if t_out <= end_c + 1e-4 or c_idx == len(blueprint.cuts) - 1:
            chosen_cut = c
            cut_local_t = max(0.0, t_out - cursor)
            break
        cursor += max(0.05, dur - ov)
    if chosen_cut is None:
        return None
    track = face_tracks_by_clip.get(chosen_cut.clip_id)
    if not isinstance(track, dict):
        return None
    t_src = chosen_cut.source_start + cut_local_t * chosen_cut.speed
    m_track = track.get("mic_track")
    mb = sample_raw_mic_at(m_track, t_src).get("box") if isinstance(m_track, dict) and m_track.get("samples") else None
    if not mb:
        mb = track.get("mic_box")
    if not mb or len(mb) != 4:
        return None
    src_w = float(track.get("width") or out_w)
    src_h = float(track.get("height") or out_h)
    scale = max(out_w / src_w, out_h / src_h)
    scaled_w, scaled_h = src_w * scale, src_h * scale
    crop_x = (scaled_w - out_w) * 0.5
    idx_items = manifest.by_id() if manifest is not None else {}
    raw_item = idx_items.get(chosen_cut.clip_id)
    face_cy = float(raw_item.face_center_y) if (raw_item and raw_item.face_center_y) else 0.40
    if chosen_cut.crop_mode == "face_focus":
        crop_y = min(scaled_h - out_h, max(0.0, face_cy * scaled_h - out_h * 0.35))
    else:
        crop_y = (scaled_h - out_h) * 0.5
    x1 = float(mb[0]) * scale - crop_x
    y1 = float(mb[1]) * scale - crop_y
    x2 = float(mb[2]) * scale - crop_x
    y2 = float(mb[3]) * scale - crop_y
    if chosen_cut.zoom_punch in {"punch_in", "smooth_push", "pull_back"}:
        cx_box = (x1 + x2) * 0.5
        cy_box = (y1 + y2) * 0.5
        mw_z, mh_z = (x2 - x1) * 1.15, (y2 - y1) * 1.15
        nx_c = (cx_box - out_w * 0.5) * 1.15 + out_w * 0.5
        ny_c = (cy_box - out_h * 0.5) * 1.15 + out_h * 0.5
        x1 = min(x1, nx_c - mw_z * 0.5)
        y1 = min(y1, ny_c - mh_z * 0.5)
        x2 = max(x2, nx_c + mw_z * 0.5)
        y2 = max(y2, ny_c + mh_z * 0.5)
    if layout == "split_top_graphic":
        half_h = (out_h * 46 // 100) // 2 * 2
        sp_s, sp_e = _split_window_bounds_at(t_out, blueprint)
        bot_y = compute_split_bot_y(
            sp_s,
            sp_e,
            blueprint,
            manifest,
            face_tracks_by_clip,
            out_w,
            out_h,
            cut_overlaps=cut_overlaps,
            fallback_face_cy=face_cy,
        )
        y1 = float(half_h) + (y1 - float(bot_y))
        y2 = float(half_h) + (y2 - float(bot_y))
    return expand_protected_mic_box(x1, y1, x2, y2, out_w, out_h, margin_px=margin_px)


def resolve_timeline_protected_face_at(
    t_out: float,
    blueprint: EditBlueprint,
    manifest: ProjectManifest | None,
    face_tracks_by_clip: dict[str, dict[str, Any]],
    out_w: int,
    out_h: int,
    *,
    cut_overlaps: list[float] | None = None,
    margin_px: float = 36.0,
) -> dict[str, Any]:
    """
    Map source YuNet face track box cleanly onto `(out_w, out_h)` at timeline time `t_out`,
    accounting for cut offset, aspect fill crop, split_top_graphic bottom-panel reframing,
    and protected face expansion (+10% L/R, +8% up, +25% down + `margin_px`).
    Never treats missing detections as clear.
    """
    layout = resolve_timeline_layout_at(t_out, blueprint)
    if layout == "fullscreen":
        return {"layout": layout, "speaker_visible": False, "status": "occluded_by_broll", "protected_box": None}

    cursor = 0.0
    chosen_cut: EditCut | None = None
    cut_local_t = 0.0
    for c_idx, c in enumerate(blueprint.cuts):
        dur = (c.source_end - c.source_start) / max(0.01, c.speed)
        ov = cut_overlaps[c_idx] if cut_overlaps and c_idx < len(cut_overlaps) else 0.0
        step = max(0.05, dur - ov)
        end_c = cursor + dur
        if t_out <= end_c + 1e-4 or c_idx == len(blueprint.cuts) - 1:
            chosen_cut = c
            cut_local_t = max(0.0, t_out - cursor)
            break
        cursor += step

    if chosen_cut is None:
        return {"layout": layout, "speaker_visible": True, "status": "missing", "protected_box": None}

    t_src = chosen_cut.source_start + cut_local_t * chosen_cut.speed
    track = face_tracks_by_clip.get(chosen_cut.clip_id)
    if not track or not track.get("samples"):
        return {"layout": layout, "speaker_visible": True, "status": "missing", "protected_box": None}

    s_rec = sample_raw_face_at(track, t_src)
    box = s_rec.get("box")
    if box is None:
        return {"layout": layout, "speaker_visible": True, "status": "missing", "protected_box": None}

    src_w = float(track.get("width") or out_w)
    src_h = float(track.get("height") or out_h)
    scale = max(out_w / src_w, out_h / src_h)
    scaled_w, scaled_h = src_w * scale, src_h * scale
    crop_x = (scaled_w - out_w) * 0.5
    # center_fill or face_focus offset
    idx_items = manifest.by_id() if manifest is not None else {}
    raw_item = idx_items.get(chosen_cut.clip_id)
    face_cy = float(raw_item.face_center_y) if (raw_item and raw_item.face_center_y) else 0.40
    if chosen_cut.crop_mode == "face_focus":
        crop_y = min(scaled_h - out_h, max(0.0, face_cy * scaled_h - out_h * 0.35))
    else:
        crop_y = (scaled_h - out_h) * 0.5

    fx = box[0] * scale - crop_x
    fy = box[1] * scale - crop_y
    fw = box[2] * scale
    fh = box[3] * scale

    # Zoom punch conservative box union (1.0x..1.16x center crop)
    if chosen_cut.zoom_punch in {"punch_in", "smooth_push", "pull_back"}:
        # Center crop expansion amplifies face size up to 1.16x around center
        cx_box = fx + fw * 0.5
        cy_box = fy + fh * 0.5
        fw_z, fh_z = fw * 1.15, fh * 1.15
        fx_z = (cx_box - out_w * 0.5) * 1.15 + out_w * 0.5 - fw_z * 0.5
        fy_z = (cy_box - out_h * 0.5) * 1.15 + out_h * 0.5 - fh_z * 0.5
        x1_u = min(fx, fx_z)
        y1_u = min(fy, fy_z)
        x2_u = max(fx + fw, fx_z + fw_z)
        y2_u = max(fy + fh, fy_z + fh_z)
        fx, fy, fw, fh = x1_u, y1_u, x2_u - x1_u, y2_u - y1_u

    if layout == "split_top_graphic":
        half_h = (out_h * 46 // 100) // 2 * 2
        sp_s, sp_e = _split_window_bounds_at(t_out, blueprint)
        bot_y = compute_split_bot_y(
            sp_s,
            sp_e,
            blueprint,
            manifest,
            face_tracks_by_clip,
            out_w,
            out_h,
            cut_overlaps=cut_overlaps,
            fallback_face_cy=face_cy,
        )
        fy = float(half_h) + (fy - float(bot_y))

    prot = expand_protected_face_box(fx, fy, fw, fh, out_w, out_h, margin_px=margin_px)
    return {"layout": layout, "speaker_visible": True, "status": s_rec["status"], "protected_box": prot}


def _candidate_lanes_for_layout(
    layout: str,
    prot_box: tuple[float, float, float, float] | None,
    content_rects: list[tuple[float, float, float, float]],
    box_h: float,
    out_w: int,
    out_h: int,
    *,
    mic_prot_box: tuple[float, float, float, float] | None = None,
) -> list[tuple[str, float]]:
    """Compute ordered geometric candidate `(lane_name, y_top)` positions from layout geometry, NEVER inside graphic panel."""
    is_port = out_h > out_w
    # Keep bottom safe strictly above Instagram Reels UI overlay band (y ~ 1587-1667)
    reel_y_max = float(int(round(out_h * (1560.0 / 1920.0)))) if is_port else float(out_h - int(round(out_h * 0.06)))
    half_h = float((out_h * 46 // 100) // 2 * 2)

    py2 = prot_box[3] if prot_box else float(out_h) * 0.56

    fixed_lower_y = round(out_h * 0.768, 1)

    if layout == "fullscreen":
        return [
            ("broll_below_panel", fixed_lower_y),
        ]
    if layout == "split_top_graphic":
        # Phase 1(c): Always prefer below-divider lane when clear of face; face-to-mic lane is ONLY for full-frame shots;
        # never push split captions down into Reels UI area (y > reel_y_max = 1560).
        split_max_y = reel_y_max
        cands: list[tuple[str, float]] = [
            ("split_below_divider", round(half_h + 24.0, 1)),
            ("split_below_divider_tight", round(half_h + 12.0, 1)),
        ]
        if content_rects:
            chart_contents_in_panel = [r[3] for r in content_rects if r[3] < half_h - 4.0]
            if chart_contents_in_panel:
                c_bot = max(chart_contents_in_panel)
                if (half_h - c_bot) >= (box_h + 48.0):
                    cands.append(("split_strip_above_divider", round(c_bot + 24.0, 1)))
        if (py2 + 36.0 + box_h) <= split_max_y:
            cands.append(("split_below_face", round(py2 + 36.0, 1)))
        elif (py2 + 24.0 + box_h) <= split_max_y:
            cands.append(("split_below_face", round(py2 + 24.0, 1)))
        cands.append(("split_below_margin", round(reel_y_max - box_h, 1)))
        return cands

    # Fixed lower safe caption lane: identical y for speaker and B-roll alike (~74% H).
    return [("full_below_lower", fixed_lower_y)]


def _union_face_boxes_over_span(
    t_start: float,
    t_end: float,
    blueprint: EditBlueprint | None,
    manifest: ProjectManifest | None,
    face_tracks_by_clip: dict[str, dict[str, Any]] | None,
    out_w: int,
    out_h: int,
    *,
    cut_overlaps: list[float] | None = None,
    last_known_prot: tuple[float, float, float, float] | None = None,
) -> tuple[str, list[tuple[float, float, float, float]], bool]:
    """
    Sample timeline protected face boxes at <=0.1s resolution across `[t_start, t_end]`.
    Returns `(dominant_layout, list_of_protected_boxes, had_missing_detection)`.
    Never treats missing detections on speaker-visible frames as clear.
    """
    if blueprint is None or not face_tracks_by_clip:
        return resolve_timeline_layout_at(0.5 * (t_start + t_end), blueprint), [], False

    from collections import Counter

    boxes: list[tuple[float, float, float, float]] = []
    layouts_seen: list[str] = []
    had_missing = False
    span = max(0.0, t_end - t_start)
    pad = min(0.04, span * 0.2)
    sample_start = t_start + pad
    sample_end = t_end - pad
    t = sample_start
    while t <= sample_end + 1e-4:
        res = resolve_timeline_protected_face_at(
            min(t, sample_end),
            blueprint,
            manifest,
            face_tracks_by_clip,
            out_w,
            out_h,
            cut_overlaps=cut_overlaps,
            margin_px=36.0,
        )
        layouts_seen.append(res["layout"])
        if res["speaker_visible"]:
            if res["protected_box"] is not None:
                boxes.append(res["protected_box"])
            else:
                had_missing = True
                if last_known_prot is not None:
                    boxes.append(last_known_prot)
        t += 0.1
    if layouts_seen:
        dom = Counter(layouts_seen).most_common(1)[0][0]
    else:
        dom = "full-frame"
    return dom, boxes, had_missing


def write_caption_lanes_csv(rows: list[dict[str, Any]], out_csv: Path) -> Path:
    """Write `04_output/CAPTION_LANES.csv` with per-phrase placement, face clearance, and mic clearance."""
    out_csv.parent.mkdir(parents=True, exist_ok=True)
    fieldnames = [
        "phrase",
        "start",
        "end",
        "layout",
        "lane",
        "min_clearance_px",
        "min_content_clearance_px",
        "min_mic_clearance_px",
        "mic_coverage_pct",
    ]
    import io

    buf = io.StringIO()
    writer = csv.DictWriter(buf, fieldnames=fieldnames, lineterminator="\n")
    writer.writeheader()
    for row in rows:
        writer.writerow({k: row.get(k, "") for k in fieldnames})
    return atomic_write_text(out_csv, buf.getvalue(), encoding="utf-8")


def generate_ass_subtitles(
    remapped_words: list[RemappedWord],
    out_path: Path,
    *,
    width: int = 1080,
    height: int = 1920,
    style_name: str = "hormozi_pop",
    font_name: str = "Arial",
    words_per_chunk: int = 3,
    allowed_windows: list[tuple[float, float]] | None = None,
    brand_kit: BrandKitConfig | None = None,
    keyword_pops: list[KeywordPopOverlay] | None = None,
    face_center_y: float | None = None,
    blueprint: EditBlueprint | None = None,
    manifest: ProjectManifest | None = None,
    face_tracks_by_clip: dict[str, dict[str, Any]] | None = None,
    cut_overlaps: list[float] | None = None,
    caption_lanes_csv: Path | None = None,
    project_dir: Path | None = None,
) -> Path:
    """Write kinetic .ass file supporting face-aware lanes, phrase_box, keyword_pop (>=8% height, zero face/chart overlap), Devanagari switch, and legacy styles."""
    is_portrait = height > width
    bk = brand_kit or BrandKitConfig()
    latin_font = (bk.fonts.headline if brand_kit is not None else font_name) or font_name
    dev_font = bk.fonts.devanagari or "Noto Sans Devanagari"
    accent_font = bk.fonts.accent or latin_font

    safe_x0 = int(round(width * (60.0 / 1080.0))) if is_portrait else 60
    safe_x1 = int(round(width * (960.0 / 1080.0))) if is_portrait else (width - 60)
    margin_l = safe_x0
    margin_r = width - safe_x1
    margin_v = int(height * 0.225) if is_portrait else int(height * 0.10)

    if style_name == "phrase_box":
        font_size = 54 if is_portrait else 46
        border_style = 3
        safe_box_hex, box_contrast = ensure_contrasting_box_color(bk.text_light, bk.caption_box_color, min_ratio=4.5)
        ass_box = hex_to_ass_color(safe_box_hex, "00")
        ass_primary = hex_to_ass_color(bk.text_light, "00")
        ass_secondary = ass_primary
        ass_outline_col = ass_box
        ass_back_col = ass_box
        outline_px = 14
        shadow_px = 0
        words_per_chunk = max(2, min(4, int(words_per_chunk or 3)))
    elif style_name == "selective_emphasis":
        font_size = 48 if is_portrait else 42
        border_style = 3
        safe_box_hex, box_contrast = ensure_contrasting_box_color(bk.text_light, bk.caption_box_color, min_ratio=4.5)
        ass_box = hex_to_ass_color(safe_box_hex, "00")
        ass_primary = hex_to_ass_color(bk.text_light, "00")
        ass_secondary = hex_to_ass_color(bk.accent, "00")
        ass_outline_col = ass_box
        ass_back_col = ass_box
        outline_px = 12
        shadow_px = 0
        margin_v = int(height * 0.16) if is_portrait else int(height * 0.065)
        words_per_chunk = max(3, min(6, int(words_per_chunk or 4)))
    elif style_name == "clean_minimal":
        font_size = 72 if is_portrait else 50
        border_style = 1
        ass_primary = "&H00FFFFFF"
        ass_secondary = "&H0024BFFB"
        ass_outline_col = "&H000B0E14"
        ass_back_col = "&H9606080C"
        outline_px = 5
        shadow_px = 3
        box_contrast = wcag_contrast_ratio("#FFFFFF", "#0B0E14")
        words_per_chunk = max(2, min(4, int(words_per_chunk or 3)))
    else:
        base_fs = 76 if style_name == "hormozi_pop" else (58 if style_name == "editorial_box" else max(34, int(round(height * 0.044))))
        font_size = int(round(base_fs * (height / 1920.0))) if (is_portrait and style_name in ("hormozi_pop", "editorial_box")) else base_fs
        border_style = 3 if style_name == "editorial_box" else 1
        ass_primary = "&H00FFFFFF"
        ass_secondary = "&H0000D7FF" if style_name == "hormozi_pop" else "&H00E0E0E0"
        ass_outline_col = "&H00000000"
        ass_back_col = "&H80000000"
        outline_px = 4
        shadow_px = 2
        box_contrast = wcag_contrast_ratio("#FFFFFF", "#000000")

    # Redesigned Phase 3 KeywordPop: >=8% frame height accent headline, crisp soft shadow (no brown/translucent box)
    kp_accent_hex = bk.accent or "#84CC16"
    if wcag_contrast_ratio(kp_accent_hex, "#0F172A") < 4.5:
        kp_accent_hex = "#FFFFFF"
    kp_accent_ass = hex_to_ass_color(kp_accent_hex, "00")
    kp_large_sz = max(76, int(round(height * 0.082))) if is_portrait else max(62, int(round(height * 0.085)))
    kp_small_sz = max(34, int(round(height * 0.025))) if is_portrait else max(26, int(round(height * 0.030)))
    kp_edge_col = "&H00120E0A"  # solid opaque deep charcoal outline/shadow (zero translucent brown panel)

    header = f"""[Script Info]
ScriptType: v4.00+
PlayResX: {width}
PlayResY: {height}
ScaledBorderAndShadow: yes
; phrase_box_wcag_contrast={box_contrast}

[V4+ Styles]
Format: Name, Fontname, Fontsize, PrimaryColour, SecondaryColour, OutlineColour, BackColour, Bold, Italic, Underline, StrikeOut, ScaleX, ScaleY, Spacing, Angle, BorderStyle, Outline, Shadow, Alignment, MarginL, MarginR, MarginV, Encoding
Style: Default,{latin_font},{font_size},{ass_primary},{ass_secondary},{ass_outline_col},{ass_back_col},-1,0,0,0,100,100,0,0,{border_style},{outline_px},{shadow_px},2,{margin_l},{margin_r},{margin_v},1
Style: KeywordPopSmall,{latin_font},{kp_small_sz},&H00FFFFFF,&H00FFFFFF,{kp_edge_col},{kp_edge_col},-1,0,0,0,100,100,0,0,1,3,5,8,{margin_l},{margin_r},40,1
Style: KeywordPopAccent,{accent_font},{kp_large_sz},{kp_accent_ass},{kp_accent_ass},{kp_edge_col},{kp_edge_col},-1,0,0,0,100,100,0,0,1,4,6,8,{margin_l},{margin_r},40,1

[Events]
Format: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text
"""
    grouped: list[tuple[list[RemappedWord], float | None, float | None]] = []
    chunk_fn = lambda ws, n: _chunk_phrase_words(ws, min_words=2, max_words=max(4, min(5, n + 1)))
    if allowed_windows is not None:
        merged: list[list[float]] = []
        for ws, we in sorted(allowed_windows):
            if merged and ws <= merged[-1][1] + 0.05:
                merged[-1][1] = max(merged[-1][1], we)
            else:
                merged.append([ws, we])
        for ws, we in merged:
            win_words = [w for w in remapped_words if ws <= (w.out_start + w.out_end) / 2.0 <= we]
            for ch in chunk_fn(win_words, words_per_chunk):
                grouped.append((ch, ws + 0.04, we - 0.04))
    else:
        for ch in chunk_fn(remapped_words, words_per_chunk):
            grouped.append((ch, None, None))

    use_face_lanes = bool(face_tracks_by_clip and blueprint is not None)
    cx = int(round((safe_x0 + safe_x1) * 0.5)) if is_portrait else int(width // 2)
    reel_y_max = float(int(round(height * (1560.0 / 1920.0)))) if is_portrait else float(height - int(round(height * 0.06)))
    ig45_y_max = float(int(round(height * (1330.0 / 1920.0)))) if is_portrait else float(height - int(round(height * 0.08)))
    mic_coverage_pct = 0.0
    if use_face_lanes:
        eff_proj = project_dir or (out_path.parent.parent if (out_path.parent.parent / "02_index").is_dir() else None)
        ensure_clip_mic_boxes(manifest, face_tracks_by_clip, project_dir=eff_proj)
        covs = [
            float((tr.get("mic_track") or {}).get("coverage_pct") or (100.0 if tr.get("mic_box") else 0.0))
            for tr in face_tracks_by_clip.values()
            if isinstance(tr, dict)
        ]
        if covs:
            mic_coverage_pct = round(max(covs), 2)
        bounds = _collect_timeline_boundaries(blueprint, cut_overlaps)
        grouped = _split_grouped_at_boundaries(grouped, bounds)

    lane_rows: list[dict[str, Any]] = []
    active_caption_spans: list[tuple[float, float, tuple[float, float, float, float]]] = []
    prev_lane: tuple[str, str, float] | None = None  # (layout, lane_name, y_top)
    last_lane_change_t: float = -10.0
    last_known_prot: tuple[float, float, float, float] | None = None
    emphasis_set = {
        re.sub(r"[^\w]+", "", str(ew or "").lower())
        for ew in (getattr(blueprint, "emphasis_words", None) or [])
        if str(ew or "").strip()
    }
    if style_name == "selective_emphasis" and len(grouped) > 3:
        _sel_signals = {"not", "never", "secret", "mistake", "rule", "key", "first", "step", "important", "why", "how", "but", "therefore", "truth", "system", "framework"}
        filtered_grouped: list[tuple[list[RemappedWord], float | None, float | None]] = []
        last_sel_t = -99.0
        for g_idx, (ch, c_min, c_max) in enumerate(grouped):
            if not ch:
                continue
            ch_t0 = max(c_min, ch[0].out_start) if c_min is not None else ch[0].out_start
            raw_txt = " ".join(w.word for w in ch)
            toks_low = {re.sub(r"[^\w]+", "", w.word.lower()) for w in ch}
            has_emph = bool(emphasis_set & toks_low)
            has_num = any(ch_c.isdigit() for ch_c in raw_txt) or any(sym in raw_txt for sym in ("%", "$", "?", "!"))
            has_sig = bool(_sel_signals & toks_low)
            is_anchor_edge = (g_idx == 0) or (g_idx == len(grouped) - 1)
            long_gap = (ch_t0 - last_sel_t) >= 7.0
            if is_anchor_edge or has_emph or has_num or has_sig or long_gap:
                filtered_grouped.append((ch, c_min, c_max))
                last_sel_t = ch_t0
        if filtered_grouped:
            grouped = filtered_grouped

    def _is_fragment_chunk(ch_list: list[RemappedWord], rs: float, re_t: float) -> bool:
        if not ch_list:
            return False
        dur_c = re_t - rs
        if len(ch_list) == 1:
            tok = re.sub(r"[^\w]+", "", ch_list[0].word.lower())
            if tok and tok in emphasis_set:
                return False
            return True
        return dur_c < 0.75 or _ends_on_function_word(ch_list)

    def _collect_protected_content_over_span(rs: float, re_t: float) -> list[tuple[float, float, float, float]]:
        rects: list[tuple[float, float, float, float]] = []
        pad = min(0.04, max(0.0, re_t - rs) * 0.2)
        s0, s1 = rs + pad, re_t - pad
        t = s0
        while t <= s1 + 1e-4:
            tt = min(t, s1)
            rects.extend(active_graphic_content_rects_at(tt, blueprint, width, height))
            rects.extend(
                _active_keyword_pop_reserved_rects_at(tt, blueprint, keyword_pops, cx, kp_small_sz, kp_large_sz, width, height)
            )
            t += 0.1
        return list(set(rects))

    def _collect_mic_boxes_over_span(rs: float, re_t: float) -> list[tuple[float, float, float, float]]:
        mboxes: list[tuple[float, float, float, float]] = []
        t = rs
        while t <= re_t + 1e-4:
            mb = resolve_timeline_mic_box_at(
                min(t, re_t), blueprint, manifest, face_tracks_by_clip, width, height, cut_overlaps=cut_overlaps
            )
            if mb is not None:
                mboxes.append(mb)
            t += 0.2
        return mboxes

    def _span_layouts(rs: float, re_t: float) -> set[str]:
        if blueprint is None:
            return {"full-frame"}
        seen: set[str] = set()
        pad = min(0.04, max(0.0, re_t - rs) * 0.2)
        s0, s1 = rs + pad, re_t - pad
        t = s0
        while t <= s1 + 1e-4:
            seen.add(resolve_timeline_layout_at(min(t, s1), blueprint))
            t += 0.1
        return seen

    def _can_merge_safely(merged_ch: list[RemappedWord], rs: float, re_t: float) -> bool:
        if len(merged_ch) > 5 or (re_t - rs) < 0.08:
            return False
        if not use_face_lanes:
            return True
        dom_l, f_boxes, _ = _union_face_boxes_over_span(
            rs, re_t, blueprint, manifest, face_tracks_by_clip, width, height, cut_overlaps=cut_overlaps, last_known_prot=last_known_prot
        )
        u_p = (
            (min(b[0] for b in f_boxes), min(b[1] for b in f_boxes), max(b[2] for b in f_boxes), max(b[3] for b in f_boxes))
            if f_boxes
            else None
        )
        c_rects = _collect_protected_content_over_span(rs, re_t)
        m_boxes = _collect_mic_boxes_over_span(rs, re_t)
        u_m = (
            (min(b[0] for b in m_boxes), min(b[1] for b in m_boxes), max(b[2] for b in m_boxes), max(b[3] for b in m_boxes))
            if m_boxes
            else None
        )
        ptext = " ".join(w.word for w in merged_ch)
        pbox = estimate_caption_bbox(ptext, cx, 0.0, font_size, outline_px, safe_x0, safe_x1)
        bh_m = pbox[3] - pbox[1]
        cands = _candidate_lanes_for_layout(dom_l, u_p, c_rects, bh_m, width, height, mic_prot_box=u_m)
        if "fullscreen" in _span_layouts(rs, re_t) and dom_l != "fullscreen":
            cands.extend(_candidate_lanes_for_layout("fullscreen", u_p, c_rects, bh_m, width, height, mic_prot_box=u_m))
        split_y_lim = round(height * 0.90, 1) if is_portrait else reel_y_max
        for _ln, ly in cands:
            cb = estimate_caption_bbox(ptext, cx, ly, font_size, outline_px, safe_x0, safe_x1)
            fc = 999.0 if not f_boxes else min(box_edge_clearance(cb, fb) for fb in f_boxes)
            cc = 999.0 if not c_rects else min(box_edge_clearance(cb, cr) for cr in c_rects)
            mc = 999.0 if not m_boxes else min(box_edge_clearance(cb, mb) for mb in m_boxes)
            req_cc = 16.0 if _ln == "broll_below_panel" else 24.0
            req_fc = 0.0 if _ln in ("full_below_lower", "broll_below_panel") else 24.0
            if fc >= req_fc and cc >= req_cc and (mc >= 0.0 or _ln in ("full_below_lower", "broll_below_panel")) and cb[3] <= split_y_lim:
                return True
        return False

    # Fix B: merge or carry over any fragment (<2 words or <0.75s) into compatible adjacent phrase
    if grouped:
        norm_g: list[tuple[list[RemappedWord], float, float]] = []
        prev_end_norm: float = 0.0
        for ch, c_min, c_max in grouped:
            if not ch:
                continue
            s0 = max(c_min, ch[0].out_start) if c_min is not None else ch[0].out_start
            e0 = min(c_max, ch[-1].out_end) if c_max is not None else ch[-1].out_end
            if s0 < prev_end_norm:
                s0 = round(prev_end_norm, 3)
            if e0 - s0 >= 0.08:
                norm_g.append((list(ch), s0, e0))
                prev_end_norm = e0

        changed = True
        iters = 0
        max_iters = len(norm_g) * 4 + 10
        while changed and len(norm_g) > 1 and iters < max_iters:
            iters += 1
            changed = False
            for idx_g, (ch, rs, re_t) in enumerate(norm_g):
                if not _is_fragment_chunk(ch, rs, re_t):
                    continue
                can_prev = False
                can_next = False
                if idx_g > 0:
                    p_ch, p_s, _p_e = norm_g[idx_g - 1]
                    p_ends_sent = str(p_ch[-1].word or "").strip().endswith((".", "!", "?"))
                    if not p_ends_sent and (rs - _p_e) <= 0.65 and _can_merge_safely(p_ch + ch, p_s, re_t):
                        can_prev = True
                if idx_g + 1 < len(norm_g):
                    n_ch, _n_s, n_e = norm_g[idx_g + 1]
                    c_ends_sent = str(ch[-1].word or "").strip().endswith((".", "!", "?"))
                    if not c_ends_sent and (_n_s - re_t) <= 0.65 and _can_merge_safely(ch + n_ch, rs, n_e):
                        can_next = True
                # Prefer neighbor sharing the same layout, otherwise carry into next event when safe
                merged_done = False
                if can_prev and can_next and blueprint is not None:
                    cur_l = resolve_timeline_layout_at(0.5 * (rs + re_t), blueprint)
                    prev_l = resolve_timeline_layout_at(0.5 * (norm_g[idx_g - 1][1] + norm_g[idx_g - 1][2]), blueprint)
                    next_l = resolve_timeline_layout_at(0.5 * (norm_g[idx_g + 1][1] + norm_g[idx_g + 1][2]), blueprint)
                    prefer_prev = (prev_l == cur_l) and (next_l != cur_l)
                else:
                    prefer_prev = can_prev and not can_next

                if prefer_prev and can_prev:
                    p_ch, p_s, _ = norm_g[idx_g - 1]
                    norm_g[idx_g - 1] = (p_ch + ch, p_s, re_t)
                    del norm_g[idx_g]
                    changed = True
                    merged_done = True
                elif can_next:
                    n_ch, _, n_e = norm_g[idx_g + 1]
                    norm_g[idx_g + 1] = (ch + n_ch, rs, n_e)
                    del norm_g[idx_g]
                    changed = True
                    merged_done = True
                elif can_prev:
                    p_ch, p_s, _ = norm_g[idx_g - 1]
                    norm_g[idx_g - 1] = (p_ch + ch, p_s, re_t)
                    del norm_g[idx_g]
                    changed = True
                    merged_done = True
                if not merged_done:
                    # Try rebalancing (re-partitioning) adjacent neighbor words so BOTH halves have >=2 words & >=0.55s
                    for nb_i in ([idx_g + 1] if idx_g + 1 < len(norm_g) else []) + ([idx_g - 1] if idx_g > 0 else []):
                        if nb_i == idx_g + 1:
                            comb = ch + norm_g[nb_i][0]
                            lo_c, hi_c = rs, norm_g[nb_i][2]
                            gap_ok = (norm_g[nb_i][1] - re_t) <= 0.65
                            left_idx, right_idx = idx_g, nb_i
                        else:
                            comb = norm_g[nb_i][0] + ch
                            lo_c, hi_c = norm_g[nb_i][1], re_t
                            gap_ok = (rs - norm_g[nb_i][2]) <= 0.65
                            left_idx, right_idx = nb_i, idx_g
                        if not gap_ok or len(comb) < 4:
                            continue
                        if any(str(w.word or "").strip().endswith((".", "!", "?")) for w in comb[:-1]):
                            continue
                        best_rebal: tuple[float, int, list[RemappedWord], float, float, list[RemappedWord], float, float] | None = None
                        cur_min_d = re_t - rs
                        for sp_k in range(2, len(comb) - 1):
                            lh, rh = comb[:sp_k], comb[sp_k:]
                            l_lo, l_hi = max(lo_c, lh[0].out_start), min(hi_c, lh[-1].out_end)
                            r_lo, r_hi = max(lo_c, rh[0].out_start), min(hi_c, rh[-1].out_end)
                            ld, rd = l_hi - l_lo, r_hi - r_lo
                            if ld >= 0.55 and rd >= 0.55 and min(ld, rd) > cur_min_d + 0.05 and not _ends_on_function_word(lh) and not _ends_on_function_word(rh):
                                if _can_merge_safely(lh, l_lo, l_hi) and _can_merge_safely(rh, r_lo, r_hi):
                                    sc = min(ld, rd) + (0.5 if (ld >= 0.75 and rd >= 0.75) else 0.0)
                                    if best_rebal is None or sc > best_rebal[0]:
                                        best_rebal = (sc, sp_k, lh, l_lo, l_hi, rh, r_lo, r_hi)
                        if best_rebal is not None:
                            _, _, lh, l_lo, l_hi, rh, r_lo, r_hi = best_rebal
                            norm_g[left_idx] = (lh, l_lo, l_hi)
                            norm_g[right_idx] = (rh, r_lo, r_hi)
                            changed = True
                            merged_done = True
                            break
                        if merged_done:
                            break
                if merged_done:
                    break
        grouped = [(ch, rs, re_t) for ch, rs, re_t in norm_g]

    def _choose_chunk_lane(ch_list: list[RemappedWord], rs: float, re_t: float) -> tuple[str, str, float, float, float, float, tuple[float, float, float, float]]:
        nonlocal last_known_prot, last_lane_change_t
        ptext = " ".join(w.word for w in ch_list)
        dom_layout, face_boxes, _missing = _union_face_boxes_over_span(
            rs, re_t, blueprint, manifest, face_tracks_by_clip, width, height, cut_overlaps=cut_overlaps, last_known_prot=last_known_prot
        )
        if face_boxes:
            u_prot = (
                min(b[0] for b in face_boxes),
                min(b[1] for b in face_boxes),
                max(b[2] for b in face_boxes),
                max(b[3] for b in face_boxes),
            )
            last_known_prot = u_prot
        else:
            u_prot = None

        content_rects = _collect_protected_content_over_span(rs, re_t)
        mic_boxes = _collect_mic_boxes_over_span(rs, re_t)
        u_mic = (
            (
                min(b[0] for b in mic_boxes),
                min(b[1] for b in mic_boxes),
                max(b[2] for b in mic_boxes),
                max(b[3] for b in mic_boxes),
            )
            if mic_boxes
            else None
        )
        probe_box = estimate_caption_bbox(ptext, cx, 0.0, font_size, outline_px, safe_x0, safe_x1)
        bh = probe_box[3] - probe_box[1]
        cands = _candidate_lanes_for_layout(dom_layout, u_prot, content_rects, bh, width, height, mic_prot_box=u_mic)
        if "fullscreen" in _span_layouts(rs, re_t) and dom_layout != "fullscreen":
            cands.extend(_candidate_lanes_for_layout("fullscreen", u_prot, content_rects, bh, width, height, mic_prot_box=u_mic))

        # Lane stability across cuts/phrases:
        # Try keeping previous `(lane_name, ly_top)` first if valid in this layout (>=24px clear of face + content + >=0px clear of 16px-padded mic).
        if prev_lane is not None:
            p_layout, p_lname, p_ly = prev_lane
            allow_prev = (
                (p_lname != "full_above_head" or dom_layout == "full-frame")
                and not (dom_layout == "split_top_graphic" and p_lname.startswith("full_"))
                and not (dom_layout != "split_top_graphic" and p_lname.startswith("split_"))
                and not (dom_layout == "fullscreen" and not p_lname.startswith("broll_"))
                and not (dom_layout != "fullscreen" and p_lname.startswith("broll_"))
            )
            if allow_prev:
                # Keep stale prev_y first for stability, followed by ALL refreshed candidates (including refreshed p_lname!)
                cands = [(p_lname, p_ly)] + list(cands)

        def _eval_cand(lname: str, ly_top: float) -> tuple[float, float, float, float, tuple[float, float, float, float]]:
            eff_y = ly_top
            cbox = estimate_caption_bbox(ptext, cx, eff_y, font_size, outline_px, safe_x0, safe_x1)
            f_clr = 999.0 if not face_boxes else min(box_edge_clearance(cbox, fb) for fb in face_boxes)
            c_clr = 999.0 if not content_rects else min(box_edge_clearance(cbox, cr) for cr in content_rects)
            m_clr = 999.0 if not mic_boxes else min(box_edge_clearance(cbox, mb) for mb in mic_boxes)
            return eff_y, f_clr, c_clr, m_clr, cbox

        # Evaluate previous lane first for <= 1 change per 2.0s unless forced by face/content/mic intersection or Reels bottom band
        eff_y_max = reel_y_max
        # Force re-pick if current mic clearance is below 6px buffer (handles zoom/compression jitter safely)
        if prev_lane is not None:
            p_lname, p_ly = prev_lane[1], prev_lane[2]
            if any(c[0] == p_lname for c in cands) and not (dom_layout == "split_top_graphic" and not p_lname.startswith("split_below_divider")):
                eff_y, pf, pc, pm, pbox = _eval_cand(p_lname, p_ly)
                if pf >= 36.0 and pc >= 24.0 and pm >= 8.0 and pbox[3] <= reel_y_max and (p_layout == dom_layout or (rs - last_lane_change_t) < 2.0):
                    return dom_layout, p_lname, eff_y, pf, pc, pm, pbox

        best_choice: tuple[str, float, float, float, float, tuple[float, float, float, float]] | None = None
        if dom_layout == "split_top_graphic":
            # Prefer split_below_divider whenever it satisfies >=24px face clearance before considering lower lanes
            for lname, ly_top in cands:
                if not lname.startswith("split_below_divider"):
                    continue
                eff_y, f_clr, c_clr, m_clr, cbox = _eval_cand(lname, ly_top)
                if f_clr >= 24.0 and c_clr >= 24.0 and m_clr >= 8.0 and cbox[3] <= reel_y_max:
                    if prev_lane is not None and prev_lane[1] != lname:
                        last_lane_change_t = rs
                    return dom_layout, lname, eff_y, f_clr, c_clr, m_clr, cbox
        for lim_y in ((reel_y_max, eff_y_max) if eff_y_max > reel_y_max else (reel_y_max,)):
            for req_face_clr in (36.0, 24.0):
                for lname, ly_top in cands:
                    eff_y, f_clr, c_clr, m_clr, cbox = _eval_cand(lname, ly_top)
                    if f_clr >= req_face_clr and c_clr >= 24.0 and m_clr >= 8.0 and cbox[3] <= lim_y:
                        if prev_lane is not None and prev_lane[1] != lname:
                            last_lane_change_t = rs
                        return dom_layout, lname, eff_y, f_clr, c_clr, m_clr, cbox
                    pen_m = -1000.0 if m_clr < 0.0 else 0.0
                    score_min = min(f_clr, c_clr, m_clr + 24.0) + pen_m - (1000.0 if cbox[3] > eff_y_max else (40.0 if cbox[3] > reel_y_max else 0.0))
                    if best_choice is not None:
                        b_pen_m = -1000.0 if best_choice[4] < 0.0 else 0.0
                        b_score = min(best_choice[2], best_choice[3], best_choice[4] + 24.0) + b_pen_m - (1000.0 if best_choice[5][3] > eff_y_max else (40.0 if best_choice[5][3] > reel_y_max else 0.0))
                    else:
                        b_score = -1e9
                    if best_choice is None or score_min > b_score:
                        best_choice = (lname, eff_y, f_clr, c_clr, m_clr, cbox)
        assert best_choice is not None
        if prev_lane is not None and prev_lane[1] != best_choice[0]:
            last_lane_change_t = rs
        return dom_layout, best_choice[0], best_choice[1], best_choice[2], best_choice[3], best_choice[4], best_choice[5]

    # Expand chunks with 2-word shrink fallback when face/content clearance < 24px, mic intersected, or chest overflows y > 1330 in full-frame
    expanded_groups: list[tuple[list[RemappedWord], float | None, float | None, tuple[str, str, float, float, float, float, tuple[float, float, float, float]] | None]] = []
    for chunk, clamp_min, clamp_max in grouped:
        if not chunk:
            continue
        raw_s = chunk[0].out_start
        raw_e = chunk[-1].out_end
        if clamp_min is not None and clamp_max is not None:
            raw_s = max(clamp_min, raw_s)
            raw_e = min(clamp_max, raw_e)
            if raw_e - raw_s < 0.08:
                continue
        if not use_face_lanes:
            expanded_groups.append((chunk, clamp_min, clamp_max, None))
            continue
        chosen = _choose_chunk_lane(chunk, raw_s, raw_e)
        chosen_y_bot = chosen[6][3]
        needs_shrink = (
            (chosen[1] not in ("full_below_lower", "broll_below_panel") and (min(chosen[3], chosen[4]) < 24.0 or chosen[5] < 0.0))
            or (chosen[0] == "full-frame" and chosen_y_bot > ig45_y_max and chosen[1] not in ("full_above_head", "full_below_lower"))
        )
        if needs_shrink and len(chunk) >= 4:
            # Fallback: split phrase into >=2-word halves for shorter height & tighter chest fit
            mid_idx = len(chunk) // 2
            sub_a, sub_b = chunk[:mid_idx], chunk[mid_idx:]
            sa_s = max(clamp_min, sub_a[0].out_start) if clamp_min is not None else sub_a[0].out_start
            sa_e = min(clamp_max, sub_a[-1].out_end) if clamp_max is not None else sub_a[-1].out_end
            sb_s = max(clamp_min, sub_b[0].out_start) if clamp_min is not None else sub_b[0].out_start
            sb_e = min(clamp_max, sub_b[-1].out_end) if clamp_max is not None else sub_b[-1].out_end
            if (sa_e - sa_s) >= 0.55 and (sb_e - sb_s) >= 0.55:
                for sub, ss_t, se_t in ((sub_a, sa_s, sa_e), (sub_b, sb_s, sb_e)):
                    sub_chosen = _choose_chunk_lane(sub, ss_t, se_t)
                    prev_lane = (sub_chosen[0], sub_chosen[1], sub_chosen[2])
                    expanded_groups.append((sub, ss_t, se_t, sub_chosen))
                continue
        prev_lane = (chosen[0], chosen[1], chosen[2])
        expanded_groups.append((chunk, clamp_min, clamp_max, chosen))

    events: list[str] = []
    prev_end_t: float = 0.0
    for chunk, clamp_min, clamp_max, lane_info in expanded_groups:
        raw_s = max(clamp_min, chunk[0].out_start) if clamp_min is not None else chunk[0].out_start
        raw_e = min(clamp_max, chunk[-1].out_end) if clamp_max is not None else chunk[-1].out_end
        if raw_s < prev_end_t:
            raw_s = round(prev_end_t, 3)
        if raw_e - raw_s < 0.08:
            continue
        prev_end_t = raw_e
        start_str = format_ass_timestamp(raw_s)
        end_str = format_ass_timestamp(raw_e)
        phrase_raw = " ".join(w.word for w in chunk)
        fn_tag = f"\\fn{dev_font}\\fs84" if contains_devanagari(phrase_raw) else ""

        pos_prefix = ""
        if lane_info is not None:
            dom_layout, lname, ly_top, clr_px, c_clr_px, mic_clr_px, cbox = lane_info
            pos_prefix = f"\\an8\\pos({cx},{int(round(ly_top))})"
            lane_rows.append(
                {
                    "phrase": phrase_raw,
                    "start": round(raw_s, 3),
                    "end": round(raw_e, 3),
                    "layout": dom_layout,
                    "lane": lname,
                    "min_clearance_px": round(clr_px, 2),
                    "min_content_clearance_px": round(c_clr_px, 2),
                    "min_mic_clearance_px": round(mic_clr_px, 2),
                    "mic_coverage_pct": mic_coverage_pct,
                    "x1": cbox[0],
                    "y1": cbox[1],
                    "x2": cbox[2],
                    "y2": cbox[3],
                }
            )
            active_caption_spans.append((raw_s, raw_e, cbox))

        if style_name == "phrase_box":
            safe_phrase = escape_ass_text(phrase_raw)
            anim = f"{{{fn_tag}{pos_prefix}\\fad(80,40)\\fscx90\\fscy90\\t(0,90,\\fscx103\\fscy103)\\t(90,170,\\fscx100\\fscy100)}}"
            events.append(f"Dialogue: 0,{start_str},{end_str},Default,,0,0,0,,{anim}{safe_phrase}")
        elif style_name == "selective_emphasis":
            safe_phrase = escape_ass_text(phrase_raw)
            lt_pos = pos_prefix or f"\\an2\\pos({cx},{height - margin_v})"
            anim = f"{{{fn_tag}{lt_pos}\\fad(120,160)}}"
            events.append(f"Dialogue: 0,{start_str},{end_str},Default,,0,0,0,,{anim}{safe_phrase}")
        elif style_name == "clean_minimal":
            w_parts: list[str] = []
            for w in chunk:
                ws_w = max(raw_s, w.out_start)
                we_w = min(raw_e, w.out_end)
                rel_s_ms = max(0, int(round((ws_w - raw_s) * 1000)))
                rel_e_ms = max(rel_s_ms + 60, int(round((we_w - raw_s) * 1000)))
                tok_clean = re.sub(r"[^\w]+", "", str(w.word or "").lower())
                is_emph = tok_clean in emphasis_set
                active_col = "&H00F8BD38&" if is_emph else "&H0024BFFB&"
                settle_col = "&H006CE0FF&" if is_emph else "&H00FFFFFF&"
                safe_w = escape_ass_text(w.word)
                w_parts.append(
                    f"{{\\1c&H00E2E8F0&\\t({rel_s_ms},{rel_s_ms + 35},\\1c{active_col})\\t({rel_e_ms},{rel_e_ms + 55},\\1c{settle_col})}}{safe_w}"
                )
            pop_tag = f"{{{fn_tag}{pos_prefix}\\blur0.7\\fad(55,45)\\fscx94\\fscy94\\t(0,95,\\fscx102\\fscy102)\\t(95,180,\\fscx100\\fscy100)}}"
            events.append(f"Dialogue: 0,{start_str},{end_str},Default,,0,0,0,,{pop_tag}{' '.join(w_parts)}")
        else:
            k_parts: list[str] = []
            for w in chunk:
                ws_w = max(raw_s, w.out_start)
                we_w = min(raw_e, w.out_end)
                cs = max(8, int(round((we_w - ws_w) * 100)))
                safe_w = escape_ass_text(w.word.upper() if style_name == "hormozi_pop" else w.word)
                k_parts.append(f"{{\\kf{cs}}}{safe_w}")
            if style_name == "hormozi_pop":
                pop_tag = f"{{{fn_tag}{pos_prefix}\\fscx92\\fscy92\\t(0,90,\\fscx104\\fscy104)\\t(90,180,\\fscx100\\fscy100)}}"
            elif fn_tag or pos_prefix:
                pop_tag = f"{{{fn_tag}{pos_prefix}}}"
            else:
                pop_tag = ""
            events.append(f"Dialogue: 0,{start_str},{end_str},Default,,0,0,0,,{pop_tag}{' '.join(k_parts)}")

    if caption_lanes_csv is not None and lane_rows:
        write_caption_lanes_csv(lane_rows, caption_lanes_csv)

    # Render two-tier keyword_pop overlays: strictly max ONE on screen at a time, >=40px clear of protected face & graphic content
    if keyword_pops:
        sorted_kps = sorted(keyword_pops, key=lambda k: k.timeline_start)
        last_kp_end = -1.0
        for kp in sorted_kps:
            ks = float(kp.timeline_start)
            ke = ks + float(kp.duration)
            if ks < last_kp_end + 0.04 or (ke - ks) < 0.30:
                continue

            s_txt_raw = kp.small_line.strip()
            a_txt_raw = kp.accent_line.strip().upper()
            gap_lines = max(10, int(round(kp_small_sz * 1.25)))

            chosen_y_top: int | None = None
            if use_face_lanes:
                dom_l, face_boxes, _miss = _union_face_boxes_over_span(
                    ks, ke, blueprint, manifest, face_tracks_by_clip, width, height, cut_overlaps=cut_overlaps
                )
                gfx_rects: list[tuple[float, float, float, float]] = []
                t_g = ks
                while t_g <= ke + 1e-4:
                    gfx_rects.extend(active_graphic_content_rects_at(min(t_g, ke), blueprint, width, height))
                    t_g += 0.1
                cap_rects = [cb for (cs_t, ce_t, cb) in active_caption_spans if ce_t >= ks and cs_t <= ke]

                if dom_l == "fullscreen":
                    cand_y_fracs = [0.06, 0.72, 0.78]
                else:
                    cand_y_fracs = [0.09, 0.13, float(kp.y_pct), 0.18, 0.62]
                min_safe_top = int(round(height * 0.06))
                max_safe_bot = int(round(height * 0.86))

                for yf in cand_y_fracs:
                    yt = max(min_safe_top, int(round(height * yf)))
                    kbox = estimate_keyword_pop_bbox(s_txt_raw, a_txt_raw, cx, float(yt), kp_small_sz, kp_large_sz, width)
                    if kbox[3] > max_safe_bot:
                        continue
                    ok_face = all(box_edge_clearance(kbox, fb) >= 40.0 for fb in face_boxes)
                    ok_gfx = all(box_edge_clearance(kbox, gr) >= 40.0 for gr in gfx_rects)
                    ok_cap = all(box_edge_clearance(kbox, cr) >= 24.0 for cr in cap_rects)
                    if ok_face and ok_gfx and ok_cap:
                        chosen_y_top = yt
                        break
                if chosen_y_top is None:
                    # Skip keyword_pop when no empty >=40px region exists (e.g. dense fullscreen graphic/hair)
                    continue
            else:
                y_frac = _pick_clear_keyword_y(kp.y_pct, face_center_y)
                chosen_y_top = int(round(height * y_frac))

            last_kp_end = ke
            y_top = chosen_y_top
            y_bot = y_top + gap_lines
            k_start = format_ass_timestamp(ks)
            k_end = format_ass_timestamp(ke)

            s_txt = escape_ass_text(s_txt_raw)
            a_txt = escape_ass_text(a_txt_raw)
            s_fn = f"\\fn{dev_font}" if contains_devanagari(kp.small_line) else ""
            a_fn = f"\\fn{dev_font}" if contains_devanagari(kp.accent_line) else ""
            kp_col_tag = ""
            if kp.accent_color and wcag_contrast_ratio(kp.accent_color, "#0F172A") >= 4.5:
                kp_col_tag = f"\\1c{hex_to_ass_color(kp.accent_color, '00')}"

            s_anim = f"{{{s_fn}\\an8\\pos({cx},{y_top})\\fad(60,160)\\fscx90\\fscy90\\t(0,110,\\fscx100\\fscy100)}}"
            a_anim = f"{{{a_fn}{kp_col_tag}\\an8\\pos({cx},{y_bot})\\fad(60,180)\\fscx82\\fscy82\\t(0,120,\\fscx105\\fscy105)\\t(120,210,\\fscx100\\fscy100)}}"
            events.append(f"Dialogue: 1,{k_start},{k_end},KeywordPopSmall,,0,0,0,,{s_anim}{s_txt}")
            events.append(f"Dialogue: 2,{k_start},{k_end},KeywordPopAccent,,0,0,0,,{a_anim}{a_txt}")

    return atomic_write_text(out_path, header + "\n".join(events) + "\n", encoding="utf-8-sig")


def generate_srt_subtitles(remapped_words: list[RemappedWord], out_path: Path, words_per_chunk: int = 5) -> Path:
    """Export clean plain .srt sidecar synced strictly to post-cut output timeline."""
    lines: list[str] = []

    def _srt_ts(s: float) -> str:
        s = max(0.0, s)
        h = int(s // 3600)
        m = int((s % 3600) // 60)
        rem = s % 60.0
        sec_i = int(rem)
        ms = int(round((rem - sec_i) * 1000))
        return f"{h:02d}:{m:02d}:{sec_i:02d},{ms:03d}"

    idx = 1
    for i in range(0, len(remapped_words), words_per_chunk):
        chunk = remapped_words[i : i + words_per_chunk]
        if not chunk:
            continue
        lines.append(str(idx))
        lines.append(f"{_srt_ts(chunk[0].out_start)} --> {_srt_ts(chunk[-1].out_end)}")
        lines.append(" ".join(w.word for w in chunk))
        lines.append("")
        idx += 1

    return atomic_write_text(out_path, "\n".join(lines), encoding="utf-8")


def _norm_tok(word: str) -> str:
    return re.sub(r"[^a-z0-9]+", "", word.lower())


def format_timeline_words(remapped_words: list[RemappedWord]) -> str:
    """Render readable post-cut timeline word map (`[12.40s] square`) for accurate anchor planning."""
    lines: list[str] = []
    cur_line: list[str] = []
    line_start: float | None = None
    for rw in remapped_words:
        if line_start is None:
            line_start = rw.out_start
        cur_line.append(f"{rw.word}@{rw.out_start:.2f}")
        if len(cur_line) >= 8 or rw.word.endswith((".", "?", "!")):
            lines.append(f"[{line_start:06.2f}s -> {rw.out_end:06.2f}s] " + " ".join(cur_line))
            cur_line = []
            line_start = None
    if cur_line and line_start is not None:
        lines.append(f"[{line_start:06.2f}s -> {remapped_words[-1].out_end:06.2f}s] " + " ".join(cur_line))
    return "\n".join(lines) + ("\n" if lines else "")


def find_phrase_time(remapped_words: list[RemappedWord], phrase: str) -> float | None:
    """Locate the first post-cut out_start timestamp where `phrase` words appear sequentially."""
    tokens = [_norm_tok(t) for t in phrase.split() if _norm_tok(t)]
    if not tokens or not remapped_words:
        return None
    normed = [_norm_tok(rw.word) for rw in remapped_words]
    n = len(tokens)
    for i in range(0, len(normed) - n + 1):
        if normed[i : i + n] == tokens:
            return remapped_words[i].out_start
    # Fallback: single token substring match
    if n == 1:
        tok = tokens[0]
        for idx, nw in enumerate(normed):
            if tok and tok in nw:
                return remapped_words[idx].out_start
    return None


def resolve_blueprint_anchors(
    blueprint: EditBlueprint,
    segments: list[TranscriptSegment],
    *,
    cut_overlaps: list[float] | None = None,
) -> tuple[EditBlueprint, list[RemappedWord], list[str]]:
    """
    Resolve symbolic `anchor_phrase` triggers on B-rolls, motion cards, and SFX strictly against
    post-cut remapped word timestamps so visuals never spoil words seconds before spoken.
    """
    remapped = time_remap(segments, blueprint.cuts, cut_overlaps=cut_overlaps)
    notes: list[str] = []
    if not remapped:
        return blueprint, remapped, notes

    new_brolls = []
    for br in blueprint.brolls:
        if br.anchor_phrase:
            hit = find_phrase_time(remapped, br.anchor_phrase)
            if hit is not None:
                resolved_t = round(max(0.0, hit + br.anchor_offset_sec), 3)
                new_brolls.append(br.model_copy(update={"timeline_start": resolved_t}))
                notes.append(f"Anchored broll {br.clip_id} ('{br.anchor_phrase}') -> {resolved_t:.2f}s")
                continue
            notes.append(f"WARN: broll {br.clip_id} anchor_phrase '{br.anchor_phrase}' not found; keeping {br.timeline_start:.2f}s")
        new_brolls.append(br)

    new_cards = []
    for card in blueprint.motion_cards:
        if card.anchor_phrase:
            hit = find_phrase_time(remapped, card.anchor_phrase)
            if hit is not None:
                resolved_t = round(max(0.0, hit + card.anchor_offset_sec), 3)
                new_cards.append(card.model_copy(update={"timeline_start": resolved_t}))
                notes.append(f"Anchored motion card '{card.headline}' ('{card.anchor_phrase}') -> {resolved_t:.2f}s")
                continue
            notes.append(f"WARN: motion card '{card.headline}' anchor_phrase '{card.anchor_phrase}' not found; keeping {card.timeline_start:.2f}s")
        new_cards.append(card)

    new_sfx = []
    for sx in blueprint.sfx:
        if sx.anchor_phrase:
            hit = find_phrase_time(remapped, sx.anchor_phrase)
            if hit is not None:
                resolved_t = round(max(0.0, hit + sx.anchor_offset_sec), 3)
                new_sfx.append(sx.model_copy(update={"timeline_at": resolved_t}))
                continue
        new_sfx.append(sx)

    new_kps = []
    for kp in getattr(blueprint, "keyword_pops", []) or []:
        if kp.anchor_phrase:
            hit = find_phrase_time(remapped, kp.anchor_phrase)
            if hit is not None:
                resolved_t = round(max(0.0, hit + kp.anchor_offset_sec), 3)
                new_kps.append(kp.model_copy(update={"timeline_start": resolved_t}))
                nodes_msg = f"Anchored keyword_pop '{kp.accent_line}' ('{kp.anchor_phrase}') -> {resolved_t:.2f}s"
                notes.append(nodes_msg)
                continue
            notes.append(f"WARN: keyword_pop '{kp.accent_line}' anchor_phrase '{kp.anchor_phrase}' not found; keeping {kp.timeline_start:.2f}s")
        new_kps.append(kp)

    resolved_bp = blueprint.model_copy(
        update={"brolls": new_brolls, "motion_cards": new_cards, "sfx": new_sfx, "keyword_pops": new_kps}
    )
    return resolved_bp, remapped, notes


def autofill_anchors_from_transcript(
    blueprint: EditBlueprint,
    remapped_words: list[RemappedWord],
) -> tuple[EditBlueprint, list[str]]:
    """
    Auto-fill missing `anchor_phrase` and align `timeline_start` / `timeline_at` from nearest
    post-cut transcript word timestamps for B-rolls, cards, keyword_pops, and SFX.
    """
    notes: list[str] = []
    if not remapped_words:
        return blueprint, notes

    def _nearest_content_word(t_sec: float) -> tuple[str, float]:
        cands = [rw for rw in remapped_words if abs(rw.out_start - t_sec) <= 2.5 and len(_norm_tok(rw.word)) >= 3]
        if not cands:
            cands = remapped_words
        best = min(cands, key=lambda rw: abs(rw.out_start - t_sec))
        return (re.sub(r"[^a-zA-Z0-9'-]+", "", best.word) or best.word), float(best.out_start)

    new_brolls = []
    for br in blueprint.brolls:
        if not br.anchor_phrase:
            ap, hit_t = _nearest_content_word(br.timeline_start)
            t_new = round(max(0.0, hit_t + br.anchor_offset_sec), 3)
            new_brolls.append(br.model_copy(update={"anchor_phrase": ap, "timeline_start": t_new}))
            notes.append(f"Auto-filled broll {br.clip_id} anchor_phrase='{ap}' -> {t_new:.2f}s")
        else:
            hit = find_phrase_time(remapped_words, br.anchor_phrase)
            t_new = round(max(0.0, hit + br.anchor_offset_sec), 3) if hit is not None else br.timeline_start
            new_brolls.append(br.model_copy(update={"timeline_start": t_new}))

    new_cards = []
    for card in blueprint.motion_cards:
        if not card.anchor_phrase:
            ap, hit_t = _nearest_content_word(card.timeline_start)
            t_new = round(max(0.0, hit_t + card.anchor_offset_sec), 3)
            new_cards.append(card.model_copy(update={"anchor_phrase": ap, "timeline_start": t_new}))
            notes.append(f"Auto-filled card '{card.headline}' anchor_phrase='{ap}' -> {t_new:.2f}s")
        else:
            hit = find_phrase_time(remapped_words, card.anchor_phrase)
            t_new = round(max(0.0, hit + card.anchor_offset_sec), 3) if hit is not None else card.timeline_start
            new_cards.append(card.model_copy(update={"timeline_start": t_new}))

    new_kps = []
    for kp in getattr(blueprint, "keyword_pops", []) or []:
        if not kp.anchor_phrase:
            ap, hit_t = _nearest_content_word(kp.timeline_start)
            t_new = round(max(0.0, hit_t + kp.anchor_offset_sec), 3)
            new_kps.append(kp.model_copy(update={"anchor_phrase": ap, "timeline_start": t_new}))
            notes.append(f"Auto-filled keyword_pop '{kp.accent_line}' anchor_phrase='{ap}' -> {t_new:.2f}s")
        else:
            hit = find_phrase_time(remapped_words, kp.anchor_phrase)
            t_new = round(max(0.0, hit + kp.anchor_offset_sec), 3) if hit is not None else kp.timeline_start
            new_kps.append(kp.model_copy(update={"timeline_start": t_new}))

    new_sfx = []
    for sx in blueprint.sfx:
        if not sx.anchor_phrase:
            ap, hit_t = _nearest_content_word(sx.timeline_at)
            t_new = round(max(0.0, hit_t + sx.anchor_offset_sec), 3)
            new_sfx.append(sx.model_copy(update={"anchor_phrase": ap, "timeline_at": t_new}))
            notes.append(f"Auto-filled sfx '{sx.sfx_name}' anchor_phrase='{ap}' -> {t_new:.2f}s")
        else:
            hit = find_phrase_time(remapped_words, sx.anchor_phrase)
            t_new = round(max(0.0, hit + sx.anchor_offset_sec), 3) if hit is not None else sx.timeline_at
            new_sfx.append(sx.model_copy(update={"timeline_at": t_new}))

    return (
        blueprint.model_copy(update={"brolls": new_brolls, "motion_cards": new_cards, "keyword_pops": new_kps, "sfx": new_sfx}),
        notes,
    )


def check_blueprint_sync_warnings(
    blueprint: EditBlueprint,
    remapped_words: list[RemappedWord],
    manifest: ProjectManifest,
) -> list[str]:
    """Flag cards, keyword_pops, B-rolls, or SFX appearing >0.75s before their spoken words."""
    warnings: list[str] = []
    if not remapped_words:
        return warnings
    first_word_time: dict[str, float] = {}
    for rw in remapped_words:
        nw = _norm_tok(rw.word)
        if len(nw) >= 5 and nw not in first_word_time:
            first_word_time[nw] = rw.out_start

    ignore = {"every", "daily", "video", "reels", "today", "build", "growth", "solve", "project", "projects", "problems"}
    for card in blueprint.motion_cards:
        if card.timeline_start < 0.25 and card.template in {"hook_collage_opener", "borderless_glow"}:
            continue
        if card.anchor_phrase:
            sp = find_phrase_time(remapped_words, card.anchor_phrase)
            if sp is not None and card.timeline_start < sp - 0.75:
                warnings.append(
                    f"PRE_SPOKEN_VISUAL: motion card '{card.headline}' starts at {card.timeline_start:.2f}s "
                    f"before anchored '{card.anchor_phrase}' at {sp:.2f}s."
                )
            continue
        card_tokens = [_norm_tok(t) for t in f"{card.headline} {card.subtext}".split() if len(_norm_tok(t)) >= 5]
        for tok in card_tokens:
            if tok in ignore:
                continue
            spoken_at = first_word_time.get(tok)
            if spoken_at is not None and card.timeline_start < spoken_at - 0.75:
                warnings.append(
                    f"PRE_SPOKEN_VISUAL: motion card '{card.headline}' starts at {card.timeline_start:.2f}s, "
                    f"before spoken '{tok}' at {spoken_at:.2f}s. Use anchor_phrase or delay start."
                )
                break

    for kp in getattr(blueprint, "keyword_pops", []) or []:
        if kp.anchor_phrase:
            sp = find_phrase_time(remapped_words, kp.anchor_phrase)
            if sp is not None and kp.timeline_start < sp - 0.75:
                warnings.append(
                    f"PRE_SPOKEN_VISUAL: keyword_pop '{kp.accent_line}' starts at {kp.timeline_start:.2f}s "
                    f"before spoken '{kp.anchor_phrase}' at {sp:.2f}s."
                )

    for br in blueprint.brolls:
        if br.anchor_phrase:
            sp = find_phrase_time(remapped_words, br.anchor_phrase)
            if sp is not None and br.timeline_start < sp - 0.75:
                warnings.append(
                    f"PRE_SPOKEN_VISUAL: broll '{br.clip_id}' starts at {br.timeline_start:.2f}s "
                    f"before spoken '{br.anchor_phrase}' at {sp:.2f}s."
                )

    vis_starts = (
        [float(c.timeline_start) for c in blueprint.motion_cards]
        + [float(kp.timeline_start) for kp in (getattr(blueprint, "keyword_pops", []) or [])]
        + [float(b.timeline_start) for b in blueprint.brolls]
        + [float(e.timeline_at) for e in getattr(blueprint, "effects", []) or []]
    )
    for sx in blueprint.sfx:
        # SFX follow their visual event (<=0.30s) rather than a separate word anchor
        if any(abs(float(sx.timeline_at) - vs) <= 0.30 for vs in vis_starts):
            continue
        if sx.anchor_phrase:
            sp = find_phrase_time(remapped_words, sx.anchor_phrase)
            if sp is not None and sx.timeline_at < sp - 0.75:
                warnings.append(
                    f"PRE_SPOKEN_VISUAL: sfx '{sx.sfx_name}' triggers at {sx.timeline_at:.2f}s "
                    f"before spoken '{sx.anchor_phrase}' at {sp:.2f}s."
                )
    return warnings


def load_caption_presets() -> dict[str, Any]:
    """Load the 13 curated caption presets and motion templates from `caption_presets.json`."""
    import json

    p = Path(__file__).resolve().parent / "caption_presets.json"
    if not p.is_file():
        return {"caption_presets": {}, "motion_templates": []}
    return json.loads(p.read_text(encoding="utf-8"))
