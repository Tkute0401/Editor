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
from .effects_engine import catalog_effect_names, load_effects_catalog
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


def _match_catalog_effects(transcript_text: str, ocr_rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Match spotted visual/spoken effect cues by exact name against tools/video_editor/effects/catalog.json."""
    cat = load_effects_catalog()
    names = catalog_effect_names()
    synonyms: dict[str, tuple[str, ...]] = {
        "golden_hour_slider": ("golden hour", "golden-hour", "slider reveal", "warm"),
        "moody_grade": ("moody", "vignette", "highlights down", "blacks up", "curves"),
        "punch_zoom": ("punch zoom", "zoom"),
        "whip_pan_blur": ("whip", "threw the whole frame", "throw"),
        "prompt_bar": ("prompt bar", "prompt box", "claude prompt"),
        "tools_card": ("tool card", "github card", "tools"),
        "before_after_slider": ("before", "after", "slider"),
        "dm_cta": ("comment", "dm"),
        "text_behind_head": ("behind my head", "behind head", "cutout", "person cutout"),
        "3x3_wall": ("3x3", "wall"),
        "orbit_ring": ("orbit", "ring"),
        "apple_toggles": ("toggle", "switch"),
        "checklist": ("checklist", "to-do"),
        "glass_widgets": ("glass", "widget"),
        "counter_card": ("counter", "views", "followers"),
        "word_slam": ("caption", "slam", "bold"),
        "light_leak": ("light leak", "glow"),
        "cinema_bars_grain": ("letterbox", "cinema bars", "grain"),
    }
    matched: list[dict[str, Any]] = []
    ocr_blob = " | ".join(f"@{r['t_sec']:.2f}s:{r['text']}" for r in ocr_rows if r.get("text") not in {"", "NOT AVAILABLE"})
    combined_low = (transcript_text + "\n" + ocr_blob).lower()

    for cname in names:
        cues = synonyms.get(cname, (cname.replace("_", " "),))
        for cue in cues:
            if cue in combined_low:
                # Find timestamp in OCR if available
                hit_ts = "transcript/metadata"
                for r in ocr_rows:
                    if cue in str(r.get("text", "")).lower():
                        hit_ts = f"{r['t_sec']:.2f}s ({r['rel_path']})"
                        break
                eff_spec = next((e for e in cat.get("effects", []) if e["name"] == cname), {})
                matched.append({"name": cname, "tier": eff_spec.get("tier", "?"), "evidence": f"matched cue '{cue}' @ {hit_ts}"})
                break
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
    stt_lang = "auto"
    stt_words: list[dict[str, Any]] = []
    if not local_only and wav_path.is_file() and wav_path.stat().st_size > 1000:
        stt_resp = call_role("stt", prompt="", cfg=cfg, audio_path=wav_path, language="auto")
        if stt_resp.get("ok") and str(stt_resp.get("text") or "").strip():
            stt_text = str(stt_resp["text"]).strip()
            stt_lang = str((stt_resp.get("data") or {}).get("language") or "auto")
            for w in (stt_resp.get("words") or []):
                stt_words.append(w)

    # Router vision OCR on saved frames (narrow prompt requested by Phase 3)
    ocr_rows: list[dict[str, Any]] = []
    vision_calls = 0
    if frames:
        # Evenly sample up to max_vision_frames starting with dense first-3s hook frames
        first_3s = [f for f in frames if f["t_sec"] <= 3.0]
        rest_f = [f for f in frames if f["t_sec"] > 3.0]
        step_r = max(1, len(rest_f) // max(1, max_vision_frames - len(first_3s)))
        picked = first_3s + rest_f[::step_r][: max(0, max_vision_frames - len(first_3s))]
        picked_set = {f["rel_path"] for f in picked}
    else:
        picked_set = set()

    for f in frames:
        ocr_text = "NOT AVAILABLE"
        if (not local_only) and (f["rel_path"] in picked_set):
            v_resp = call_role(
                "vision",
                prompt="transcribe all on-screen text; give position top/middle/bottom (concise bullet list, no preamble)",
                cfg=cfg,
                image_paths=[f["path"]],
                max_tokens=800,
                temperature=0.0,
            )
            if v_resp.get("ok"):
                txt_cand = str(v_resp.get("text") or "").strip()
                if len(txt_cand) < 40:
                    try:
                        msg_obj = ((v_resp.get("data") or {}).get("choices") or [{}])[0].get("message", {})
                        txt_cand = str(msg_obj.get("content") or msg_obj.get("reasoning") or txt_cand).strip()
                    except Exception:
                        pass
                if txt_cand:
                    ocr_text = txt_cand.replace("\n", " | ")[:450]
                if not v_resp.get("cache_hit"):
                    vision_calls += 1
        ocr_rows.append({"t_sec": f["t_sec"], "rel_path": f["rel_path"], "text": ocr_text})

    caption_txt = str(metrics_row.get("caption") or "")
    matched_effects = _match_catalog_effects(f"{stt_text}\n{caption_txt}", ocr_rows)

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
            f"## 4. Audio Transcript (Router `stt`, `language={stt_lang}`)",
            f"- **Transcript**: `{stt_text}`",
            "",
            "## 5. On-Screen Text per Frame (`2 fps` first 5s, `1 fps` after; Router `vision`)",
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
            import httpx

            resp = httpx.get(funnel_url, timeout=15.0, follow_redirects=True)
            headings = re.findall(r"<h[1-3][^>]*>(.*?)</h[1-3]>", resp.text, re.I | re.S)
            clean_h = [re.sub(r"\s+", " ", re.sub(r"<[^>]+>", " ", h)).strip() for h in headings]
            clean_h = [h[:100] for h in clean_h if h][:8]
            landing_structure = f"HTTP {resp.status_code} ({funnel_url}); sections observed (DATA ONLY): {', '.join(clean_h) or 'none'}"
        except Exception as exc:
            landing_structure = f"Fetch error ({funnel_url}): {exc}"

    if funnel_out_dir is not None:
        funnel_md = Path(funnel_out_dir) / "FUNNEL_NOTES.md"
    else:
        try:
            folder.relative_to(cfg.repo_root.resolve())
            funnel_md = cfg.repo_root / "05_research" / "FUNNEL_NOTES.md"
        except ValueError:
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
        "matched_effects": [m["name"] for m in matched_effects],
        "cta_keyword": cta_kw,
    }
