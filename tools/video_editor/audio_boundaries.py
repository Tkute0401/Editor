"""Phase 8 Polish: PCM speech-boundary mapping, non-script cue detection, pause trimming, and AUDIO_BOUNDARIES.csv audit."""

from __future__ import annotations

import csv
import datetime as dt
import json
import math
import subprocess
from pathlib import Path
from typing import Any

import numpy as np

from .config import EditorConfig, atomic_write_text, load_config
from .schemas import EditBlueprint, EditCut, ProjectManifest, TranscriptSegment

AUDIO_BOUNDARY_COLUMNS = [
    "join_index",
    "prev_cut",
    "next_cut",
    "tail_silence_sec",
    "head_silence_sec",
    "total_pause_sec",
    "non_script_bursts",
    "status",
]


def _extract_pcm_mono_16k(media_path: Path, cfg: EditorConfig | None = None) -> np.ndarray:
    """Decode audio stream to float32 mono 16kHz numpy array via FFmpeg (no PyAV dependency)."""
    cfg = cfg or load_config()
    ff = str(cfg.ffmpeg_bin or "ffmpeg")
    if not media_path.is_file():
        return np.zeros(0, dtype=np.float32)
    cmd = [
        ff,
        "-v",
        "error",
        "-i",
        str(media_path),
        "-vn",
        "-ac",
        "1",
        "-ar",
        "16000",
        "-f",
        "f32le",
        "-",
    ]
    proc = subprocess.run(cmd, capture_output=True, timeout=120)
    if proc.returncode != 0 or not proc.stdout:
        return np.zeros(0, dtype=np.float32)
    return np.frombuffer(proc.stdout, dtype=np.float32)


def compute_rms_profile(
    pcm: np.ndarray,
    sample_rate: int = 16000,
    win_sec: float = 0.025,
) -> dict[str, Any]:
    """Compute fixed-window RMS dBFS profile, noise floor, and active median speech level."""
    if pcm.size == 0 or sample_rate <= 0:
        return {
            "win_sec": win_sec,
            "times": [],
            "db": [],
            "noise_floor_db": -65.0,
            "median_speech_db": -18.0,
            "speech_thresh_db": -30.0,
            "silence_thresh_db": -42.0,
        }
    hop = max(80, int(round(sample_rate * win_sec)))
    n_win = int(pcm.size // hop)
    if n_win <= 0:
        return {
            "win_sec": win_sec,
            "times": [],
            "db": [],
            "noise_floor_db": -65.0,
            "median_speech_db": -18.0,
            "speech_thresh_db": -30.0,
            "silence_thresh_db": -42.0,
        }
    trimmed = pcm[: n_win * hop].reshape(n_win, hop).astype(np.float64)
    rms = np.sqrt(np.mean(trimmed * trimmed, axis=1))
    db = np.where(rms > 1e-6, 20.0 * np.log10(np.maximum(rms, 1e-6)), -120.0)
    times = [round(i * win_sec, 4) for i in range(n_win)]

    valid = db[db > -115.0]
    noise_floor = float(np.percentile(valid, 15)) if valid.size > 0 else -65.0
    noise_floor = max(-75.0, min(-28.0, noise_floor))

    loud_candidates = db[(db > noise_floor + 12.0) & (db > -34.0)]
    if loud_candidates.size < 4:
        loud_candidates = db[db > noise_floor + 8.0]
    median_speech = float(np.median(loud_candidates)) if loud_candidates.size > 0 else -18.0

    # Active speech threshold: within 12 dB of active speaker median (and well above noise floor)
    speech_thresh = max(noise_floor + 10.0, median_speech - 12.0)
    # Silence threshold for gaps/cues
    silence_thresh = min(speech_thresh - 4.0, max(noise_floor + 7.0, median_speech - 16.0))
    return {
        "win_sec": win_sec,
        "times": times,
        "db": [round(float(x), 2) for x in db.tolist()],
        "noise_floor_db": round(noise_floor, 2),
        "median_speech_db": round(median_speech, 2),
        "speech_thresh_db": round(speech_thresh, 2),
        "silence_thresh_db": round(silence_thresh, 2),
    }


def _find_contiguous_runs(mask: list[bool], win_sec: float, min_dur: float, bridge_gap: float = 0.0) -> list[tuple[int, int]]:
    """Return index intervals `(i0, i1_excl)` for True runs after optional gap bridging."""
    m = list(mask)
    if bridge_gap > 0.0 and m:
        max_gap_bins = int(round(bridge_gap / win_sec))
        i = 0
        n = len(m)
        while i < n:
            if not m[i]:
                j = i
                while j < n and not m[j]:
                    j += 1
                if i > 0 and j < n and (j - i) <= max_gap_bins:
                    for k in range(i, j):
                        m[k] = True
                i = j
            else:
                i += 1

    runs: list[tuple[int, int]] = []
    min_bins = max(1, int(math.ceil(min_dur / win_sec)))
    i = 0
    n = len(m)
    while i < n:
        if m[i]:
            j = i
            while j < n and m[j]:
                j += 1
            if (j - i) >= min_bins:
                runs.append((i, j))
            i = j
        else:
            i += 1
    return runs


def build_speech_map(
    media_path: Path,
    transcript_segments: list[TranscriptSegment],
    cfg: EditorConfig | None = None,
    *,
    clip_id: str = "raw_001",
    out_path: Path | None = None,
) -> dict[str, Any]:
    """
    Build `speech_map.json` combining 25ms FFmpeg PCM RMS VAD with transcript word timestamps.
    Detects:
      - `speech_regions`: contiguous active speaker utterances (`>= median_speech_db - 12 dB`)
      - `non_script_sounds`: short soft bursts (`peak_db <= median_speech_db - 12 dB`, `< 0.6s`)
        adjacent to `>= 0.25s` silence and outside continuous active speech
      - `words`: word timestamps with energy-refined onset when segment start spans silence/cue
    """
    cfg = cfg or load_config()
    pcm = _extract_pcm_mono_16k(media_path, cfg)
    prof = compute_rms_profile(pcm, 16000, win_sec=0.025)
    win = float(prof["win_sec"])
    dbs: list[float] = prof["db"]
    n_bins = len(dbs)
    med_db = float(prof["median_speech_db"])
    noise_db = float(prof["noise_floor_db"])
    sp_thresh = float(prof["speech_thresh_db"])
    sil_thresh = float(prof["silence_thresh_db"])

    sp_mask = [d >= sp_thresh for d in dbs]
    sp_runs = _find_contiguous_runs(sp_mask, win, min_dur=0.075, bridge_gap=0.14)
    speech_regions: list[dict[str, Any]] = []
    for i0, i1 in sp_runs:
        sl = dbs[i0:i1]
        speech_regions.append(
            {
                "start": round(i0 * win, 3),
                "end": round(i1 * win, 3),
                "mean_db": round(sum(sl) / len(sl), 2),
                "peak_db": round(max(sl), 2),
            }
        )

    # Non-script soft bursts: >12 dB below median speech level, above noise floor + 6 dB, <0.6s,
    # outside active speech_regions, with >=0.25s silence immediately before OR after.
    cue_upper = med_db - 12.0
    cue_lower = noise_db + 5.0
    in_active = [False] * n_bins
    for i0, i1 in sp_runs:
        for k in range(i0, i1):
            in_active[k] = True

    burst_mask = [
        (not in_active[idx]) and (cue_lower <= d <= cue_upper)
        for idx, d in enumerate(dbs)
    ]
    burst_runs = _find_contiguous_runs(burst_mask, win, min_dur=0.05, bridge_gap=0.05)

    # Energy-refine segment word starts so a soft cue + >=0.25s silence at segment head never masquerades as active speech
    adj_silence_bins = max(1, int(round(0.25 / win)))
    non_script_sounds: list[dict[str, Any]] = []
    for i0, i1 in burst_runs:
        dur = (i1 - i0) * win
        if dur >= 0.60 or dur < 0.05:
            continue
        # Adjacent >=0.25s silence check before or after burst (not touching active speech immediately on that side)
        b0 = max(0, i0 - adj_silence_bins)
        pre_ok = (i0 >= adj_silence_bins) and all(not in_active[k] and dbs[k] < sp_thresh for k in range(b0, i0))
        a1 = min(n_bins, i1 + adj_silence_bins)
        post_ok = (i1 + adj_silence_bins <= n_bins) and all(not in_active[k] and dbs[k] < sp_thresh for k in range(i1, a1))
        if not (pre_ok or post_ok):
            continue
        # Reject if directly bridged right into loud active speech with <0.10s gap on BOTH sides
        gap_before_loud = 0.0
        k = i0 - 1
        while k >= 0 and not in_active[k]:
            gap_before_loud += win
            k -= 1
        if k < 0:
            gap_before_loud = max(gap_before_loud, 0.25)

        gap_after_loud = 0.0
        k = i1
        while k < n_bins and not in_active[k]:
            gap_after_loud += win
            k += 1
        if k >= n_bins:
            gap_after_loud = max(gap_after_loud, 0.25)

        # Require isolation from active loud speech on BOTH sides (prevents trailing consonant fadeouts
        # attached directly to active words from triggering false positive non-script bursts).
        if (pre_ok or post_ok) and gap_before_loud >= 0.12 and gap_after_loud >= 0.12:
            pk = max(dbs[i0:i1])
            non_script_sounds.append(
                {
                    "start": round(i0 * win, 3),
                    "end": round(i1 * win, 3),
                    "duration_sec": round(dur, 3),
                    "peak_db": round(pk, 2),
                    "rel_to_median_db": round(pk - med_db, 2),
                }
            )

    words_out: list[dict[str, Any]] = []
    for seg in transcript_segments:
        if seg.clip_id != clip_id:
            continue
        if seg.words:
            for _w_idx, w in enumerate(seg.words):
                ws, we = float(w.start), float(w.end)
                peak = _max_db_in_span(dbs, win, ws, we)
                covered_by_cue = any(
                    not (we <= ns["start"] or ws >= ns["end"]) and peak <= cue_upper
                    for ns in non_script_sounds
                )
                words_out.append(
                    {
                        "word": w.word,
                        "start": round(ws, 3),
                        "end": round(we, 3),
                        "segment_id": seg.id,
                        "timing_source": w.timing_source,
                        "peak_db": round(peak, 2),
                        "is_cue_overlap": covered_by_cue,
                    }
                )
        else:
            words_out.append(
                {
                    "word": seg.text.strip(),
                    "start": round(float(seg.start), 3),
                    "end": round(float(seg.end), 3),
                    "segment_id": seg.id,
                    "timing_source": "interpolated",
                    "peak_db": round(_max_db_in_span(dbs, win, seg.start, seg.end), 2),
                    "is_cue_overlap": False,
                }
            )

    payload = {
        "schema_version": 1,
        "clip_id": clip_id,
        "media_path": str(media_path),
        "generated_at": dt.datetime.now(dt.timezone.utc).isoformat(),
        "duration_sec": round(n_bins * win, 3),
        "win_sec": win,
        "noise_floor_db": round(noise_db, 2),
        "median_speech_db": round(med_db, 2),
        "speech_thresh_db": round(sp_thresh, 2),
        "silence_thresh_db": round(sil_thresh, 2),
        "speech_regions": speech_regions,
        "non_script_sounds": non_script_sounds,
        "words": words_out,
        "db_profile": dbs,
    }
    if out_path is not None:
        atomic_write_text(out_path, json.dumps(payload, indent=2, ensure_ascii=False))
    return payload


def _max_db_in_span(dbs: list[float], win_sec: float, t0: float, t1: float) -> float:
    if not dbs or win_sec <= 0:
        return -120.0
    i0 = max(0, int(math.floor(t0 / win_sec)))
    i1 = min(len(dbs), max(i0 + 1, int(math.ceil(t1 / win_sec))))
    sl = dbs[i0:i1]
    return max(sl) if sl else -120.0


def _measure_cut_edge_silences(cut: EditCut, smap: dict[str, Any]) -> tuple[float, float, list[dict[str, Any]]]:
    """Return `(head_silence_sec, tail_silence_sec, overlapping_non_script_bursts)` for `cut`."""
    dbs = smap.get("db_profile") or []
    win = float(smap.get("win_sec") or 0.025)
    sp_thresh = float(smap.get("speech_thresh_db") or -30.0)
    spd = max(0.01, float(cut.speed))
    if not dbs:
        return 0.0, 0.0, []

    i0 = max(0, int(math.floor(cut.source_start / win)))
    i1 = min(len(dbs), int(math.ceil(cut.source_end / win)))
    if i1 <= i0:
        return 0.0, 0.0, []

    active_bins = [k for k in range(i0, i1) if dbs[k] >= sp_thresh]
    if not active_bins:
        dur = (cut.source_end - cut.source_start) / spd
        bursts = _bursts_in_span(smap, cut.source_start, cut.source_end)
        return round(dur * 0.5, 4), round(dur * 0.5, 4), bursts

    head_bins = active_bins[0] - i0
    tail_bins = (i1 - 1) - active_bins[-1]
    head_s = (head_bins * win) / spd
    tail_s = (tail_bins * win) / spd
    bursts = _bursts_in_span(smap, cut.source_start, cut.source_end)
    return round(head_s, 4), round(tail_s, 4), bursts


def _bursts_in_span(smap: dict[str, Any], s0: float, s1: float) -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    for ns in smap.get("non_script_sounds") or []:
        # Strict interior/edge overlap (>= 30ms inside cut window)
        ov_s = max(s0, float(ns["start"]))
        ov_e = min(s1, float(ns["end"]))
        if ov_e - ov_s >= 0.03:
            out.append(ns)
    return out


def _find_internal_pauses(
    dbs: list[float],
    win_sec: float,
    sp_thresh: float,
    src_start: float,
    src_end: float,
    min_pause_sec: float,
) -> list[tuple[float, float]]:
    """Find contiguous low-energy pauses `>= min_pause_sec` strictly between active speech inside `[src_start, src_end]`."""
    i0 = max(0, int(math.floor(src_start / win_sec)))
    i1 = min(len(dbs), int(math.ceil(src_end / win_sec)))
    if i1 - i0 < 6:
        return []

    active = [k for k in range(i0, i1) if dbs[k] >= sp_thresh]
    if len(active) < 2:
        return []
    first_act, last_act = active[0], active[-1]
    low_mask = [dbs[k] < sp_thresh for k in range(first_act, last_act + 1)]
    runs = _find_contiguous_runs(low_mask, win_sec, min_dur=min_pause_sec, bridge_gap=0.05)
    pauses: list[tuple[float, float]] = []
    for r0, r1 in runs:
        ps = round((first_act + r0) * win_sec, 3)
        pe = round((first_act + r1) * win_sec, 3)
        if pe - ps >= min_pause_sec:
            pauses.append((ps, pe))
    return pauses


def snap_and_trim_cuts_to_speech_map(
    blueprint: EditBlueprint,
    manifest: ProjectManifest,
    speech_maps: dict[str, dict[str, Any]],
    *,
    dramatic_pause_cuts: set[int] | None = None,
    internal_pause_thresh: float = 0.35,
    internal_pause_target: float = 0.15,
    max_join_pause_sec: float = 0.18,
    min_room_tone_sec: float = 0.06,
) -> EditBlueprint:
    """
    Phase 8 Cut Snapper & Internal Pause Trimmer:
      1. Snap cut starts to `first_kept_speech - 0.10s`, ends to `last_kept_speech + 0.15s`
         (`+0.25s` if dramatic), strictly excluding flagged `non_script_sounds`.
      2. Split and trim any internal pause `> 0.35s` down to `0.15s` (`0.075s` each side) and apply
         hard `cut` + `punch_in` (`alt_112`) on the following piece so zero same-angle crossfade occurs.
      3. Enforce total pause `(tail_A + head_B) <= 0.18s` (`<= 0.30s` if `dramatic_pause`), trimming excess
         from the longer side while keeping `~0.06s` room tone on each side.
    """
    bp = blueprint.model_copy(deep=True)
    by_id = manifest.by_id()
    dramatic = set(dramatic_pause_cuts or ())
    snapped_cuts: list[EditCut] = []

    for c_idx, cut in enumerate(bp.cuts):
        smap = speech_maps.get(cut.clip_id)
        if not smap:
            snapped_cuts.append(cut)
            continue

        dbs = smap.get("db_profile") or []
        win = float(smap.get("win_sec") or 0.025)
        sp_thresh = float(smap.get("speech_thresh_db") or -30.0)
        med_db = float(smap.get("median_speech_db") or -18.0)
        item = by_id.get(cut.clip_id)
        max_dur = float(item.duration_sec or smap.get("duration_sec") or cut.source_end) if item else float(smap.get("duration_sec") or cut.source_end)

        # Kept active speech regions overlapping this cut (never anchor on non_script_sounds)
        regions = [
            r
            for r in (smap.get("speech_regions") or [])
            if float(r["end"]) > cut.source_start + 0.05 and float(r["start"]) < cut.source_end - 0.05
        ]
        if regions:
            # Drop soft short leading bursts (e.g. director cue <0.6s separated by >=0.25s silence before louder main utterance)
            while len(regions) >= 2:
                r0, r1 = regions[0], regions[1]
                dur0 = float(r0["end"]) - float(r0["start"])
                gap01 = float(r1["start"]) - float(r0["end"])
                if dur0 < 0.60 and gap01 >= 0.25 and (float(r1["mean_db"]) - float(r0["mean_db"]) >= 3.0 or float(r0["peak_db"]) <= med_db - 2.0):
                    regions.pop(0)
                else:
                    break
            first_sp = max(cut.source_start - 0.15, float(regions[0]["start"]))
            last_sp = min(cut.source_end + 0.15, float(regions[-1]["end"]))
            new_s = max(0.0, round(first_sp - 0.10, 3))
            tail_pad = 0.25 if c_idx in dramatic else 0.15
            new_e = min(max_dur, round(last_sp + tail_pad, 3))
            # Push past any non-script burst overlapping the head
            for ns in _bursts_in_span(smap, new_s, first_sp):
                if float(ns["end"]) <= first_sp:
                    new_s = max(new_s, round(max(float(ns["end"]) + 0.02, first_sp - 0.10), 3))
            if new_e - new_s >= 0.25:
                cut.source_start = new_s
                cut.source_end = new_e

        # Split internal pauses > internal_pause_thresh (0.35s) down to internal_pause_target (0.15s)
        half_keep = max(min_room_tone_sec, round(internal_pause_target * 0.5, 3))
        pauses = _find_internal_pauses(dbs, win, sp_thresh, cut.source_start, cut.source_end, internal_pause_thresh)
        if not pauses:
            snapped_cuts.append(cut)
        else:
            sub_start = cut.source_start
            toggle = False
            for p_idx, (ps, pe) in enumerate(pauses):
                seg_end = round(min(cut.source_end, ps + half_keep), 3)
                if seg_end - sub_start >= 0.20:
                    piece = cut.model_copy(deep=True)
                    piece.source_start = sub_start
                    piece.source_end = seg_end
                    if p_idx > 0 or toggle:
                        piece.transition_in = "cut"
                        piece.transition_preset = "cut"
                        piece.zoom_punch = "punch_in"
                        piece.jump_zoom = "alt_112"
                    snapped_cuts.append(piece)
                    toggle = True
                sub_start = round(max(seg_end + 0.01, pe - half_keep), 3)
            if cut.source_end - sub_start >= 0.20:
                piece = cut.model_copy(deep=True)
                piece.source_start = sub_start
                piece.source_end = cut.source_end
                piece.transition_in = "cut"
                piece.transition_preset = "cut"
                piece.zoom_punch = "punch_in"
                piece.jump_zoom = "alt_112"
                snapped_cuts.append(piece)

    # Pass 3: enforce join pause budget across adjacent cuts
    for idx in range(len(snapped_cuts) - 1):
        c_a = snapped_cuts[idx]
        c_b = snapped_cuts[idx + 1]
        sm_a = speech_maps.get(c_a.clip_id)
        sm_b = speech_maps.get(c_b.clip_id)
        if not sm_a or not sm_b:
            continue
        _, tail_a, _ = _measure_cut_edge_silences(c_a, sm_a)
        head_b, _, _ = _measure_cut_edge_silences(c_b, sm_b)
        total_p = tail_a + head_b
        budget = 0.30 if (idx in dramatic) else max_join_pause_sec
        if total_p > budget:
            excess = total_p - min(budget, max_join_pause_sec)
            # Trim from the longer side first while keeping at least min_room_tone_sec room tone
            avail_a = max(0.0, tail_a - min_room_tone_sec) * float(c_a.speed)
            avail_b = max(0.0, head_b - min_room_tone_sec) * float(c_b.speed)
            if avail_a >= avail_b:
                t_a = min(avail_a, excess * float(c_a.speed))
                if c_a.source_end - t_a > c_a.source_start + 0.20:
                    c_a.source_end = round(c_a.source_end - t_a, 3)
                    excess = max(0.0, excess - (t_a / float(c_a.speed)))
                if excess > 0.0 and avail_b > 0.0:
                    t_b = min(avail_b, excess * float(c_b.speed))
                    if c_b.source_end - (c_b.source_start + t_b) > 0.20:
                        c_b.source_start = round(c_b.source_start + t_b, 3)
            else:
                t_b = min(avail_b, excess * float(c_b.speed))
                if c_b.source_end - (c_b.source_start + t_b) > 0.20:
                    c_b.source_start = round(c_b.source_start + t_b, 3)
                    excess = max(0.0, excess - (t_b / float(c_b.speed)))
                if excess > 0.0 and avail_a > 0.0:
                    t_a = min(avail_a, excess * float(c_a.speed))
                    if c_a.source_end - t_a > c_a.source_start + 0.20:
                        c_a.source_end = round(c_a.source_end - t_a, 3)

    bp.cuts = snapped_cuts
    return bp


def audit_audio_boundaries(
    mp4_path: Path | None,
    blueprint: EditBlueprint,
    speech_maps: dict[str, dict[str, Any]],
    cfg: EditorConfig | None = None,
    *,
    dramatic_pause_cuts: set[int] | None = None,
    out_csv: Path | None = None,
    max_pause_fail_sec: float = 0.30,
) -> dict[str, Any]:
    """
    Write `04_output/AUDIO_BOUNDARIES.csv` and fail render if any join has `> 0.30s` total silence
    or any flagged `non_script_sounds` burst. Also reports remaining internal pauses `>= 0.30s`.
    """
    cfg = cfg or load_config()
    dramatic = set(dramatic_pause_cuts or ())
    joins: list[dict[str, Any]] = []
    failing: list[dict[str, Any]] = []

    for idx in range(len(blueprint.cuts) - 1):
        c_prev = blueprint.cuts[idx]
        c_next = blueprint.cuts[idx + 1]
        sm_prev = speech_maps.get(c_prev.clip_id)
        sm_next = speech_maps.get(c_next.clip_id)

        tail_s, bursts_prev = 0.0, []
        if sm_prev:
            _, tail_s, all_b_p = _measure_cut_edge_silences(c_prev, sm_prev)
            bursts_prev = [b for b in all_b_p if float(b["end"]) >= c_prev.source_end - 0.60]

        head_s, bursts_next = 0.0, []
        if sm_next:
            head_s, _, all_b_n = _measure_cut_edge_silences(c_next, sm_next)
            bursts_next = [b for b in all_b_n if float(b["start"]) <= c_next.source_start + 0.60]

        n_bursts = len(bursts_prev) + len(bursts_next)
        total_p = round(tail_s + head_s, 3)
        limit = max_pause_fail_sec
        if n_bursts > 0:
            status = "FAIL_NON_SCRIPT_BURST"
        elif total_p > limit and idx not in dramatic:
            status = "FAIL_PAUSE_GT_030"
        elif total_p > 0.35:
            status = "FAIL_PAUSE_GT_030"
        else:
            status = "PASS"

        row = {
            "join_index": idx + 1,
            "prev_cut": f"cut_{idx:02d}",
            "next_cut": f"cut_{idx + 1:02d}",
            "tail_silence_sec": round(tail_s, 3),
            "head_silence_sec": round(head_s, 3),
            "total_pause_sec": total_p,
            "non_script_bursts": n_bursts,
            "status": status,
        }
        joins.append(row)
        if status != "PASS":
            failing.append(row)

    # Also inspect every cut for remaining internal pauses >= 0.30s
    internal_pauses: list[dict[str, Any]] = []
    tl_cur = 0.0
    for c_idx, c in enumerate(blueprint.cuts):
        dur = (c.source_end - c.source_start) / max(0.01, c.speed)
        sm = speech_maps.get(c.clip_id)
        if sm:
            for ps, pe in _find_internal_pauses(
                sm.get("db_profile") or [],
                float(sm.get("win_sec") or 0.025),
                float(sm.get("speech_thresh_db") or -30.0),
                c.source_start,
                c.source_end,
                0.30,
            ):
                p_dur = round((pe - ps) / max(0.01, c.speed), 3)
                tl_p0 = round(tl_cur + (ps - c.source_start) / max(0.01, c.speed), 3)
                tl_p1 = round(tl_p0 + p_dur, 3)
                internal_pauses.append(
                    {
                        "cut_index": c_idx,
                        "timeline_start": tl_p0,
                        "timeline_end": tl_p1,
                        "duration_sec": p_dur,
                    }
                )
        tl_cur += dur

    csv_path_str: str | None = None
    if out_csv is not None:
        out_csv.parent.mkdir(parents=True, exist_ok=True)
        tmp_csv = out_csv.with_suffix(".csv.tmp")
        with tmp_csv.open("w", newline="", encoding="utf-8") as fh:
            writer = csv.DictWriter(fh, fieldnames=AUDIO_BOUNDARY_COLUMNS)
            writer.writeheader()
            for r in joins:
                writer.writerow(r)
        tmp_csv.replace(out_csv)
        csv_path_str = str(out_csv)

    return {
        "passed": len(failing) == 0,
        "csv_path": csv_path_str,
        "join_count": len(joins),
        "failing_count": len(failing),
        "joins": joins,
        "failing_joins": failing,
        "internal_pauses_ge_030s": internal_pauses,
    }


def filter_director_takes(
    segments: list[TranscriptSegment],
    media_path: Path,
    cfg: EditorConfig | None = None,
    *,
    drop_below_median_db: float = 6.0,
) -> dict[str, Any]:
    """
    Separate on-camera lav-mic speaker takes from quieter off-camera director dictation
    by comparing each segment's RMS dBFS against the active median speech level.
    """
    pcm = _extract_pcm_mono_16k(media_path, cfg)
    prof = compute_rms_profile(pcm, sample_rate=16000, win_sec=0.025)
    median_db = float(prof["median_speech_db"])
    cutoff_db = median_db - float(drop_below_median_db)

    speaker_segments: list[TranscriptSegment] = []
    director_segments: list[dict[str, Any]] = []
    sr = 16000
    for seg in segments:
        i0 = max(0, int(round(seg.start * sr)))
        i1 = min(pcm.size, int(round(seg.end * sr)))
        if i1 > i0 and pcm.size > 0:
            chunk = pcm[i0:i1].astype(np.float64)
            seg_rms = float(np.sqrt(np.mean(chunk * chunk)))
            seg_db = round(20.0 * math.log10(max(seg_rms, 1e-6)), 2)
        else:
            seg_db = -120.0
        if seg_db < cutoff_db:
            director_segments.append({"id": seg.id, "start": seg.start, "end": seg.end, "rms_db": seg_db, "text": seg.text})
        else:
            speaker_segments.append(seg)

    return {
        "median_speech_db": round(median_db, 2),
        "cutoff_db": round(cutoff_db, 2),
        "speaker_segments": speaker_segments,
        "director_segments": director_segments,
    }
