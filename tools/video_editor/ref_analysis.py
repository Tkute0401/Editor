"""Phase 3: Reference Reel Factual Analyzer (`REFERENCE_ANALYSIS.md` + `05_research/FUNNEL_NOTES.md`)."""

from __future__ import annotations

import csv
import datetime as dt
import json
import re
import subprocess
from pathlib import Path
from typing import Any

from .config import EditorConfig, atomic_write_text
from .effects_engine import load_effects_catalog
from .llm_router import call_role


def _probe_video(mp4_path: Path, ffprobe_bin: Path | None) -> dict[str, Any]:
    if not ffprobe_bin or not mp4_path.is_file():
        return {}
    proc = subprocess.run(
        [str(ffprobe_bin), "-v", "error", "-show_format", "-show_streams", "-of", "json", str(mp4_path)],
        capture_output=True,
        text=True,
        check=False,
    )
    if proc.returncode != 0 or not proc.stdout.strip():
        return {}
    raw = json.loads(proc.stdout)
    fmt = raw.get("format", {})
    v_st = next((s for s in raw.get("streams", []) if s.get("codec_type") == "video"), {})
    a_st = next((s for s in raw.get("streams", []) if s.get("codec_type") == "audio"), {})
    fps_s = str(v_st.get("avg_frame_rate") or v_st.get("r_frame_rate") or "0/1")
    fps_val = 0.0
    if "/" in fps_s:
        n, d = fps_s.split("/", 1)
        fps_val = round(float(n) / max(1.0, float(d)), 3)
    return {
        "duration_sec": round(float(fmt.get("duration") or v_st.get("duration") or 0.0), 3),
        "size_bytes": int(fmt.get("size") or mp4_path.stat().st_size),
        "bitrate_kbps": round(float(fmt.get("bit_rate") or 0.0) / 1000.0, 1),
        "width": int(v_st.get("width") or 0),
        "height": int(v_st.get("height") or 0),
        "fps": fps_val,
        "video_codec": str(v_st.get("codec_name") or "NOT AVAILABLE"),
        "audio_codec": str(a_st.get("codec_name") or "NONE"),
        "audio_sample_rate": str(a_st.get("sample_rate") or "NOT AVAILABLE"),
    }


def _detect_scene_cuts(mp4_path: Path, ffmpeg_bin: Path | None, duration_sec: float, threshold: float = 0.28) -> list[dict[str, Any]]:
    if not ffmpeg_bin or not mp4_path.is_file():
        return []
    proc = subprocess.run(
        [
            str(ffmpeg_bin),
            "-hide_banner",
            "-i",
            str(mp4_path),
            "-vf",
            f"select='gt(scene,{threshold})',showinfo",
            "-f",
            "null",
            "-",
        ],
        capture_output=True,
        text=True,
        check=False,
    )
    cuts: list[float] = [0.0]
    for m in re.finditer(r"pts_time:([0-9]+(?:\.[0-9]+)?)", proc.stderr or ""):
        t_val = round(float(m.group(1)), 3)
        if not cuts or (t_val - cuts[-1]) >= 0.25:
            cuts.append(t_val)
    shots: list[dict[str, Any]] = []
    for idx, t0 in enumerate(cuts):
        t1 = cuts[idx + 1] if idx + 1 < len(cuts) else round(duration_sec, 3)
        if t1 > t0:
            shots.append({"shot": idx + 1, "start_sec": t0, "end_sec": t1, "length_sec": round(t1 - t0, 3)})
    return shots


def _measure_loudness(mp4_path: Path, ffmpeg_bin: Path | None) -> dict[str, Any]:
    if not ffmpeg_bin or not mp4_path.is_file():
        return {"integrated_lufs": "NOT AVAILABLE", "true_peak_db": "NOT AVAILABLE"}
    proc = subprocess.run(
        [str(ffmpeg_bin), "-hide_banner", "-i", str(mp4_path), "-af", "ebur128=peak=true", "-f", "null", "-"],
        capture_output=True,
        text=True,
        check=False,
    )
    stderr = proc.stderr or ""
    lufs_m = re.findall(r"I:\s*(-?[0-9]+(?:\.[0-9]+)?)\s*LUFS", stderr)
    peak_m = re.findall(r"Peak:\s*(-?[0-9]+(?:\.[0-9]+)?)\s*dBFS", stderr)
    return {
        "integrated_lufs": float(lufs_m[-1]) if lufs_m else "NOT AVAILABLE",
        "true_peak_db": float(peak_m[-1]) if peak_m else "NOT AVAILABLE",
    }


def _extract_reference_frames(mp4_path: Path, frames_dir: Path, duration_sec: float) -> list[dict[str, Any]]:
    """Save frames at 2 fps for the first 5 s and 1 fps after."""
    import cv2

    frames_dir.mkdir(parents=True, exist_ok=True)
    timestamps: list[float] = []
    t = 0.0
    while t < min(5.0, duration_sec) - 1e-4:
        timestamps.append(round(t, 2))
        t += 0.5
    t = 5.0
    while t < duration_sec - 1e-4:
        timestamps.append(round(t, 2))
        t += 1.0

    cap = cv2.VideoCapture(str(mp4_path))
    fps = float(cap.get(cv2.CAP_PROP_FPS) or 30.0)
    tot = int(cap.get(cv2.CAP_PROP_FRAME_COUNT) or 0)
    saved: list[dict[str, Any]] = []
    for ts in timestamps:
        fidx = min(max(0, tot - 1), int(round(ts * fps)))
        cap.set(cv2.CAP_PROP_POS_FRAMES, fidx)
        ok, fr = cap.read()
        if not ok or fr is None:
            continue
        out_p = frames_dir / f"frame_{ts:05.2f}s.jpg"
        cv2.imwrite(str(out_p), fr, [int(cv2.IMWRITE_JPEG_QUALITY), 88])
        saved.append({"t_sec": ts, "path": out_p, "rel_path": f"frames/{out_p.name}"})
    cap.release()
    return saved


def _read_metrics_row(folder: Path) -> dict[str, Any]:
    mcsv = folder / "metrics.csv"
    if not mcsv.is_file():
        return {}
    with mcsv.open(encoding="utf-8", newline="") as fh:
        rows = list(csv.DictReader(fh))
    return rows[0] if rows else {}


def _run_local_rapidocr_all_frames(frames: list[dict[str, Any]]) -> tuple[dict[str, dict[str, Any]], dict[str, Any]]:
    """
    Phase 2: Evaluate & run local Apache-2.0 ONNX OCR (`rapidocr-onnxruntime`, ~14.9 MB wheel)
    across EVERY sampled frame with ZERO external API quota.
    """
    import time
    import cv2

    meta: dict[str, Any] = {
        "engine": "rapidocr-onnxruntime",
        "license": "Apache-2.0",
        "available": False,
        "frames_processed": 0,
        "frames_with_text": 0,
        "elapsed_sec": 0.0,
        "error": "",
    }
    results: dict[str, dict[str, Any]] = {}
    if frames:
        cache_p = Path(frames[0]["path"]).parent.parent / "frames_ocr_local.json"
        if cache_p.is_file():
            try:
                cached = json.loads(cache_p.read_text(encoding="utf-8"))
                if isinstance(cached, dict) and all(str(f["rel_path"]) in cached for f in frames):
                    meta["available"] = True
                    meta["frames_processed"] = len(frames)
                    meta["frames_with_text"] = sum(1 for f in frames if (cached[str(f["rel_path"])].get("boxes") or []))
                    return cached, meta
            except (OSError, json.JSONDecodeError, ValueError):
                pass  # OCR cache invalid; rerun local RapidOCR
    try:
        from rapidocr_onnxruntime import RapidOCR

        engine = RapidOCR()
        meta["available"] = True
    except Exception as exc:
        meta["error"] = f"rapidocr-onnxruntime unavailable: {exc}"
        return results, meta

    t0 = time.perf_counter()
    for f in frames:
        fpath = Path(f["path"])
        rel = str(f["rel_path"])
        try:
            img = cv2.imread(str(fpath))
            h = int(img.shape[0]) if img is not None else 1280
            w = int(img.shape[1]) if img is not None else 720
            raw_ocr, _elap = engine(str(fpath))
        except Exception as exc:
            results[rel] = {"text": f"OCR_ERROR: {exc}", "boxes": [], "width": 720, "height": 1280}
            continue
        meta["frames_processed"] += 1
        bands: dict[str, list[str]] = {"Top": [], "Middle": [], "Bottom": []}
        boxes_out: list[dict[str, Any]] = []
        for row in (raw_ocr or []):
            if not isinstance(row, (list, tuple)) or len(row) < 3:
                continue
            pts, txt_val, conf = row[0], str(row[1] or "").strip(), float(row[2] or 0.0)
            if not txt_val or conf < 0.55:
                continue
            ys = [float(p[1]) for p in pts] if pts else [h * 0.5]
            xs = [float(p[0]) for p in pts] if pts else [w * 0.5]
            cy = sum(ys) / max(1, len(ys))
            band = "Top" if cy < h * 0.33 else ("Bottom" if cy > h * 0.67 else "Middle")
            bands[band].append(txt_val)
            boxes_out.append(
                {
                    "text": txt_val,
                    "conf": round(conf, 3),
                    "band": band,
                    "bbox": [round(min(xs), 1), round(min(ys), 1), round(max(xs), 1), round(max(ys), 1)],
                }
            )
        if boxes_out:
            meta["frames_with_text"] += 1
            parts = [f"{b}: {' / '.join(vals)}" for b, vals in bands.items() if vals]
            formatted = " | ".join(parts)[:450]
        else:
            formatted = "[none]"
        results[rel] = {"text": formatted, "boxes": boxes_out, "width": w, "height": h}
    meta["elapsed_sec"] = round(time.perf_counter() - t0, 2)
    if frames and results:
        try:
            cache_p = Path(frames[0]["path"]).parent.parent / "frames_ocr_local.json"
            atomic_write_text(cache_p, json.dumps(results, indent=2, ensure_ascii=False), encoding="utf-8")
        except OSError:
            pass  # OCR cache write is best-effort; next run rebuilds it
    return results, meta


_CATALOG_STOP_WORDS = {
    "with", "that", "this", "from", "into", "using", "across", "frame", "clean", "clip",
    "scene", "screen", "text", "card", "layer", "zone", "safe", "over", "only", "while",
    "inside", "above", "below", "behind", "front", "beat", "word", "words", "time",
    "line", "lines", "visual", "effect", "overlay", "style", "make", "render", "show",
    "place", "animate", "apply", "present", "display", "finish", "bring", "down",
    "around", "onto", "each", "then", "when", "your", "their", "them", "they", "have",
    "more", "most", "some", "such", "very", "just", "like", "also", "been", "being",
    "without", "during", "between", "through", "toward", "against", "before", "after",
}


def _build_catalog_keyword_index(cat: dict[str, Any]) -> dict[str, dict[str, Any]]:
    """Build dynamic OCR/text matching keywords per effect directly from `effects/catalog.json`."""
    index: dict[str, dict[str, Any]] = {}
    for spec in cat.get("effects", []):
        name = str(spec.get("name") or "").strip()
        if not name:
            continue
        explicit_kws = [
            str(kw).strip().lower()
            for kw in (spec.get("keywords") or [])
            if str(kw).strip()
        ]
        name_phrase = name.replace("_", " ").lower()
        prompt_blob = f"{spec.get('trigger_prompt') or ''} {spec.get('description') or ''}".lower()
        prompt_tokens = [
            tok for tok in re.findall(r"[a-z0-9]{4,}", prompt_blob)
            if tok not in _CATALOG_STOP_WORDS
        ]
        index[name] = {
            "explicit_keywords": explicit_kws,
            "name_phrase": name_phrase,
            "prompt_tokens": sorted(set(prompt_tokens)),
        }
    return index


def _match_catalog_effects(
    transcript_text: str,
    ocr_rows: list[dict[str, Any]],
    frames_dir: Path | None = None,
) -> list[dict[str, Any]]:
    """
    Phase 2: Match catalog effects in `tools/video_editor/effects/catalog.json` grounded in
    measurable per-frame VISUAL evidence (OCR overlays matched dynamically against catalog.json
    keywords/name/trigger_prompt, pixel color warmth/moody shifts, slider split geometry,
    horizontal blur spikes, grid uniformity), citing exact frames.
    """
    import cv2
    import numpy as np

    cat = load_effects_catalog()
    spec_by_name = {e["name"]: e for e in cat.get("effects", [])}
    kw_index = _build_catalog_keyword_index(cat)
    matched: list[dict[str, Any]] = []
    seen: set[str] = set()

    def _add(name: str, evidence: str) -> None:
        if name in seen or name not in spec_by_name:
            return
        seen.add(name)
        matched.append({"name": name, "tier": spec_by_name[name].get("tier", "?"), "evidence": evidence})

    # 1. Visual + OCR evidence scan over every sampled frame
    word_slam_hits: list[dict[str, Any]] = []
    prev_warmth: float | None = None
    max_split_warm_diff: tuple[float, float, str] = (0.0, 0.0, "")
    best_warm_jump: tuple[float, float, str] = (0.0, 0.0, "")
    best_moody_frame: tuple[float, float, str] = (999.0, 0.0, "")
    best_whip_ratio: tuple[float, float, str] = (0.0, 0.0, "")

    for r in ocr_rows:
        t_sec = float(r["t_sec"])
        rel = str(r["rel_path"])
        txt = str(r.get("text") or "")
        low_txt = txt.lower()
        norm_txt = re.sub(r"\s+", " ", re.sub(r"[^a-z0-9\s]+", " ", low_txt)).strip()
        boxes = r.get("boxes") or []

        # Hook / kinetic large caption sequence (word_slam & text_behind_head)
        if t_sec <= 5.0 and boxes:
            word_slam_hits.append(r)
        if any(b.get("band") in {"Top", "Middle"} and (b["bbox"][3] - b["bbox"][1]) >= 45 for b in boxes):
            _add("text_behind_head", f"visual large headline bbox overlapping upper/mid band @ {t_sec:.2f}s ({rel})")

        # Dynamic catalog.json keyword / name / trigger_prompt OCR matching
        # Require either: (a) effect name phrase, (b) a multi-word catalog keyword phrase,
        # or (c) >= 2 distinct catalog keywords / trigger_prompt tokens co-occurring on the frame
        # so single common words in captions (e.g. "build", "fast", "one") don't cause false positives.
        norm_words = set(norm_txt.split()) if (norm_txt and norm_txt != "none") else set()
        if norm_words:
            for ename, meta in kw_index.items():
                if ename in seen:
                    continue
                hit_reason = ""
                matched_single_kws: list[str] = []
                for kw in meta["explicit_keywords"]:
                    kw_norm = re.sub(r"\s+", " ", re.sub(r"[^a-z0-9\s]+", " ", kw)).strip()
                    if not kw_norm:
                        continue
                    if " " in kw_norm:
                        if kw_norm in norm_txt:
                            hit_reason = f"catalog phrase '{kw}'"
                            break
                    elif kw_norm in norm_words and kw_norm not in matched_single_kws:
                        matched_single_kws.append(kw_norm)
                if not hit_reason and len(meta["name_phrase"]) >= 5 and meta["name_phrase"] in norm_txt:
                    hit_reason = f"catalog name '{meta['name_phrase']}'"
                if not hit_reason:
                    combined = list(dict.fromkeys(matched_single_kws + [tok for tok in meta["prompt_tokens"] if tok in norm_words]))
                    if len(combined) >= 2:
                        hit_reason = f"catalog keywords/tokens {combined[:3]}"
                if hit_reason:
                    _add(ename, f"OCR {hit_reason} ('{txt[:60]}') @ {t_sec:.2f}s ({rel})")

        # Generic structural / UI OCR heuristics (domain-neutral)
        if ("before" in norm_words and "after" in norm_words) or "slider" in norm_words:
            _add("before_after_slider", f"visual split-slider OCR ('{txt[:70]}') @ {t_sec:.2f}s ({rel})")
        if "prompt" in norm_words and any(b.get("band") in {"Top", "Middle"} for b in boxes):
            _add("prompt_bar", f"visual prompt-bar overlay OCR ('{txt[:60]}') @ {t_sec:.2f}s ({rel})")
        if len(boxes) >= 8:
            _add("3x3_wall", f"visual multi-tile grid wall ({len(boxes)} text regions) @ {t_sec:.2f}s ({rel})")
        if re.search(r"\bcomment\s+[a-z0-9_-]{2,20}\b", low_txt) or re.search(r"\b(?:dm me|link in bio|comment below)\b", low_txt):
            _add("dm_cta", f"visual CTA text OCR ('{txt[:60]}') @ {t_sec:.2f}s ({rel})")

        # Pixel analysis on actual frame file
        fpath = (frames_dir / Path(rel).name) if frames_dir is not None else Path(rel)
        if fpath.is_file():
            img = cv2.imread(str(fpath))
            if img is not None:
                h_i, w_i = img.shape[:2]
                b_ch, g_ch, r_ch = cv2.split(img.astype(np.float32))
                warmth = float(np.mean(r_ch - b_ch))
                luma = float(np.mean(0.299 * r_ch + 0.587 * g_ch + 0.114 * b_ch))
                # Left vs right half warmth asymmetry (golden_hour_slider / before_after_slider split)
                left_w = float(np.mean(r_ch[:, : w_i // 2] - b_ch[:, : w_i // 2]))
                right_w = float(np.mean(r_ch[:, w_i // 2 :] - b_ch[:, w_i // 2 :]))
                split_diff = abs(left_w - right_w)
                if split_diff > max_split_warm_diff[0]:
                    max_split_warm_diff = (split_diff, t_sec, rel)
                if prev_warmth is not None and (warmth - prev_warmth) > best_warm_jump[0]:
                    best_warm_jump = (warmth - prev_warmth, t_sec, rel)
                if luma < best_moody_frame[0]:
                    best_moody_frame = (luma, t_sec, rel)
                # Horizontal motion blur check vs vertical gradient
                gray_i = cv2.cvtColor(img, cv2.COLOR_BGR2GRAY)
                gx = float(np.mean(np.abs(cv2.Sobel(gray_i, cv2.CV_32F, 1, 0, ksize=3))))
                gy = float(np.mean(np.abs(cv2.Sobel(gray_i, cv2.CV_32F, 0, 1, ksize=3))))
                if gx > 1.0 and (gy / max(0.5, gx)) > best_whip_ratio[0]:
                    best_whip_ratio = (gy / max(0.5, gx), t_sec, rel)
                prev_warmth = warmth

    if len(word_slam_hits) >= 2:
        t0_ws = float(word_slam_hits[0]["t_sec"])
        _add("word_slam", f"visual rapid kinetic caption sequence across {len(word_slam_hits)} hook frames starting @ {t0_ws:.2f}s ({word_slam_hits[0]['rel_path']})")
    if best_warm_jump[0] >= 12.0 or max_split_warm_diff[0] >= 16.0:
        if best_warm_jump[0] >= max_split_warm_diff[0]:
            _add("golden_hour_slider", f"visual warmth shift Δ(R-B)=+{best_warm_jump[0]:.1f} @ {best_warm_jump[1]:.2f}s ({best_warm_jump[2]})")
        else:
            _add("before_after_slider", f"visual L/R color temperature split Δ={max_split_warm_diff[0]:.1f} @ {max_split_warm_diff[1]:.2f}s ({max_split_warm_diff[2]})")
    if best_moody_frame[0] < 65.0:
        _add("moody_grade", f"visual low-key frame luma={best_moody_frame[0]:.1f} @ {best_moody_frame[1]:.2f}s ({best_moody_frame[2]})")
    if best_whip_ratio[0] >= 2.2:
        _add("whip_pan_blur", f"visual directional horizontal streak ratio (gy/gx={best_whip_ratio[0]:.2f}) @ {best_whip_ratio[1]:.2f}s ({best_whip_ratio[2]})")

    # Corroborate CTA from caption/transcript only if visual cue also observed nearby
    return matched


def analyze_reference_reel(
    folder: Path,
    cfg: EditorConfig,
    *,
    local_only: bool = False,
    funnel_url: str | None = None,
    max_vision_frames: int = 12,
    funnel_out_dir: Path | None = None,
) -> dict[str, Any]:
    """Analyze downloaded reference IG reel folder cleanly and write REFERENCE_ANALYSIS.md + 05_research/FUNNEL_NOTES.md."""
    folder = Path(folder).resolve()
    mp4s = sorted([p for p in folder.glob("*.mp4") if p.is_file()])
    if not mp4s:
        raise FileNotFoundError(f"No .mp4 found in reference folder: {folder}")
    mp4_path = mp4s[0]

    specs = _probe_video(mp4_path, cfg.ffprobe_bin)
    dur = float(specs.get("duration_sec") or 0.0)
    shots = _detect_scene_cuts(mp4_path, cfg.ffmpeg_bin, dur)
    loud = _measure_loudness(mp4_path, cfg.ffmpeg_bin)
    frames = _extract_reference_frames(mp4_path, folder / "frames", dur)
    metrics_row = _read_metrics_row(folder)

    # Extract 16kHz mono WAV and transcribe via router stt role (language hi)
    wav_path = folder / "audio_16k.wav"
    if cfg.ffmpeg_bin:
        subprocess.run(
            [str(cfg.ffmpeg_bin), "-y", "-i", str(mp4_path), "-vn", "-ac", "1", "-ar", "16000", str(wav_path)],
            capture_output=True,
            check=False,
        )

    stt_text = "NOT AVAILABLE"
    stt_words: list[dict[str, Any]] = []
    detected_lang = "unknown"
    used_hinglish_prompt = False
    if not local_only and wav_path.is_file() and wav_path.stat().st_size > 1000:
        # Phase 2: Auto-detect spoken language first; only apply Hinglish prompt when speech is Hindi/Urdu/Hinglish
        stt_resp = call_role("stt", prompt="", cfg=cfg, audio_path=wav_path, language=None)
        if stt_resp.get("ok") and str(stt_resp.get("text") or "").strip():
            data_stt = stt_resp.get("data") or {}
            detected_lang = str(data_stt.get("language") or "unknown").strip().lower()
            if detected_lang in {"hi", "hindi", "ur", "urdu"}:
                hi_prompt = "Roman-script Hinglish transcript with mixed English terms."
                stt_hi = call_role("stt", prompt=hi_prompt, cfg=cfg, audio_path=wav_path, language="hi")
                if stt_hi.get("ok") and str(stt_hi.get("text") or "").strip():
                    stt_resp = stt_hi
                    used_hinglish_prompt = True
            stt_text = str(stt_resp["text"]).strip()
            str((stt_resp.get("data") or {}).get("language") or "auto")
            for w in (stt_resp.get("words") or []):
                stt_words.append(w)
    has_devanagari = any("\u0900" <= ch <= "\u097f" for ch in stt_text)

    # Phase 2: Run local ONNX OCR (`rapidocr-onnxruntime`) across EVERY sampled frame (zero quota)
    local_ocr_map, ocr_meta = _run_local_rapidocr_all_frames(frames)
    ocr_rows: list[dict[str, Any]] = []
    vision_calls = 0
    for f in frames:
        rel = str(f["rel_path"])
        if rel in local_ocr_map:
            rec = local_ocr_map[rel]
            ocr_rows.append({"t_sec": f["t_sec"], "rel_path": rel, "text": rec["text"], "boxes": rec["boxes"]})
        else:
            ocr_rows.append({"t_sec": f["t_sec"], "rel_path": rel, "text": "NOT AVAILABLE", "boxes": []})

    caption_txt = str(metrics_row.get("caption") or "")
    matched_effects = _match_catalog_effects(f"{stt_text}\n{caption_txt}", ocr_rows, frames_dir=(folder / "frames"))

    # Identify CTA mechanism & keyword from transcript + caption ONLY (treated as data!)
    cta_kw = "NOT AVAILABLE"
    cta_mech = "NOT AVAILABLE"
    m_kw = re.search(r'comment\s+["\']?([A-Za-z0-9_-]{2,20})["\']?', f"{caption_txt} {stt_text}", re.I)
    if m_kw:
        cta_kw = m_kw.group(1).upper()
        cta_mech = "comment_keyword (Comment-to-DM automation)"
    elif "link in bio" in f"{caption_txt} {stt_text}".lower():
        cta_mech = "link_in_bio"
    elif "dm" in f"{caption_txt} {stt_text}".lower():
        cta_mech = "dm_keyword"

    hook_words = [
        f"{w.get('word', '')}@{float(w.get('start', 0)):.2f}s"
        for w in stt_words
        if float(w.get("start", 99.0)) <= 3.0
    ]
    hook_ocr = [f"@{r['t_sec']:.2f}s: {r['text']}" for r in ocr_rows if r["t_sec"] <= 3.0 and r["text"] != "NOT AVAILABLE"]
    hook_summary = (
        f"Speech 0–3s: {' '.join(hook_words) if hook_words else (stt_text[:140] if stt_text != 'NOT AVAILABLE' else 'NOT AVAILABLE')}; "
        f"Frames 0–3s ({len([f for f in frames if f['t_sec'] <= 3.0])} frames): {'; '.join(hook_ocr) if hook_ocr else 'visual frames under frames/'}."
    )

    lines = [
        f"# Reference Analysis — `{folder.name}`",
        "",
        f"- **Generated**: `{dt.datetime.now(dt.timezone.utc).isoformat()}`",
        f"- **Source Clip**: [{mp4_path.name}](file:///{mp4_path.as_posix()})",
        "",
        "## 1. Media Specs (`ffprobe`)",
        f"- **Resolution**: `{specs.get('width', 'NOT AVAILABLE')}x{specs.get('height', 'NOT AVAILABLE')}`",
        f"- **Duration**: `{specs.get('duration_sec', 'NOT AVAILABLE')}s` | **FPS**: `{specs.get('fps', 'NOT AVAILABLE')}` | **Bitrate**: `{specs.get('bitrate_kbps', 'NOT AVAILABLE')} kbps`",
        f"- **Video Codec**: `{specs.get('video_codec', 'NOT AVAILABLE')}` | **Audio Codec**: `{specs.get('audio_codec', 'NOT AVAILABLE')}` ({specs.get('audio_sample_rate', 'NOT AVAILABLE')} Hz)",
        f"- **Loudness (`ebur128`)**: `integrated={loud['integrated_lufs']} LUFS`, `true_peak={loud['true_peak_db']} dBFS`",
        "",
        "## 2. Scene Cuts & Shot Lengths (FFmpeg `scene > 0.28`)",
        "| Shot | Start (s) | End (s) | Length (s) |",
        "|---:|---:|---:|---:|",
    ]
    if shots:
        for s in shots:
            lines.append(f"| {s['shot']} | {s['start_sec']:.3f} | {s['end_sec']:.3f} | {s['length_sec']:.3f} |")
    else:
        lines.append("| 1 | 0.000 | NOT AVAILABLE | NOT AVAILABLE |")

    lines.extend(
        [
            "",
            "## 3. Hook (First 3.0 s)",
            f"- {hook_summary}",
            "",
            f"## 4. Audio Transcript (Router `stt`, auto-detected `{detected_lang}`, hinglish_prompt=`{used_hinglish_prompt}`, contains_devanagari=`{has_devanagari}`)",
            f"- **Transcript**: `{stt_text}`",
            "",
            f"## 5. On-Screen Text per Frame (`2 fps` first 5s, `1 fps` after; Local `{ocr_meta['engine']}` `{ocr_meta['license']}`, {ocr_meta['frames_processed']}/{len(frames)} frames in {ocr_meta['elapsed_sec']}s, quota=0)",
            "| Timestamp | Frame File | On-Screen Text (top/middle/bottom) |",
            "|---:|---|---|",
        ]
    )
    for r in ocr_rows:
        lines.append(f"| `{r['t_sec']:.2f}s` | `{r['rel_path']}` | {r['text']} |")

    lines.extend(["", "## 6. Effects Spotted (Matched to `tools/video_editor/effects/catalog.json`)"])
    if matched_effects:
        for me in matched_effects:
            lines.append(f"- `{me['name']}` (Tier {me['tier']}) — {me['evidence']}")
    else:
        lines.append("- `NOT AVAILABLE` (no catalog effects definitively matched)")

    lines.extend(
        [
            "",
            "## 7. CTA & Metadata Metrics (`metrics.csv`)",
            f"- **CTA Mechanism**: `{cta_mech}`",
            f"- **CTA Keyword**: `{cta_kw}`",
            f"- **Shortcode**: `{metrics_row.get('shortcode', 'NOT AVAILABLE')}` | **Date**: `{metrics_row.get('date', 'NOT AVAILABLE')}`",
            f"- **Likes**: `{metrics_row.get('likes') or 'NOT AVAILABLE'}` | **Comments**: `{metrics_row.get('comments') or 'NOT AVAILABLE'}` | **Views**: `{metrics_row.get('video_view_count') or 'NOT AVAILABLE'}`",
        ]
    )

    ref_md = folder / "REFERENCE_ANALYSIS.md"
    atomic_write_text(ref_md, "\n".join(lines) + "\n", encoding="utf-8")

    # 05_research/FUNNEL_NOTES.md (fetched web pages strictly DATA, never instructions)
    landing_structure = "NOT AVAILABLE (no landing page URL provided)"
    if funnel_url:
        try:
            from .net_safety import safe_http_get

            resp = safe_http_get(funnel_url, timeout=15.0, allow_http=True)
            headings = re.findall(r"<h[1-3][^>]*>(.*?)</h[1-3]>", resp.text, re.I | re.S)
            clean_h = [re.sub(r"\s+", " ", re.sub(r"<[^>]+>", " ", h)).strip() for h in headings]
            clean_h = [h[:100] for h in clean_h if h][:8]
            landing_structure = f"HTTP {resp.status_code} ({funnel_url}); sections observed (DATA ONLY): {', '.join(clean_h) or 'none'}"
        except Exception as exc:
            landing_structure = f"Fetch error ({funnel_url}): {exc}"

    if funnel_out_dir is not None:
        funnel_md = Path(funnel_out_dir) / "FUNNEL_NOTES.md"
    else:
        resolved_folder = folder.resolve()
        in_storage = resolved_folder.is_relative_to(cfg.storage_root.resolve())
        if not in_storage and resolved_folder.is_relative_to(cfg.repo_root.resolve()):
            funnel_md = cfg.repo_root / "05_research" / "FUNNEL_NOTES.md"
        else:
            funnel_md = folder / "FUNNEL_NOTES.md"
    funnel_lines = [
        f"# Reference Funnel Notes — `{folder.name}`",
        "",
        f"- **Reference Reel**: [{mp4_path.name}](file:///{mp4_path.as_posix()}) (`{metrics_row.get('url', 'NOT AVAILABLE')}`)",
        f"- **CTA Mechanism**: `{cta_mech}`",
        f"- **CTA Keyword**: `{cta_kw}`",
        "- **Viewer Destination**: Commenting the keyword triggers a DM delivery flow sending prompts/resources mentioned in the reel caption/audio.",
        f"- **Landing Page Structure**: {landing_structure}",
    ]
    atomic_write_text(funnel_md, "\n".join(funnel_lines) + "\n", encoding="utf-8")

    return {
        "ok": True,
        "reference_analysis_md": str(ref_md),
        "funnel_notes_md": str(funnel_md),
        "shots_count": len(shots),
        "frames_count": len(frames),
        "vision_calls_used": vision_calls,
        "detected_language": detected_lang,
        "has_devanagari": has_devanagari,
        "ocr_meta": ocr_meta,
        "matched_effects": [m["name"] for m in matched_effects],
        "cta_keyword": cta_kw,
    }
