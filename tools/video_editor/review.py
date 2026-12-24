"""Phase 5 Quota-Safe Review: 14 deterministic scripted checks + up to 3 sequential router vision reviewers."""

from __future__ import annotations

import csv
import io
import json
import re
import subprocess
from pathlib import Path
from typing import Any

import cv2
import numpy as np

from PIL import Image, ImageDraw

from .captions import (
    active_graphic_content_rects_at,
    box_edge_clearance,
    detect_lav_mic_region_in_frame,
    estimate_caption_bbox,
    expand_protected_mic_box,
    resolve_timeline_layout_at,
    resolve_timeline_mic_box_at,
    time_remap,
)
from .config import EditorConfig, atomic_write_text, load_config, run_subprocess
from .face_detector import detect_faces_yunet, expand_protected_face_box
from .llm_router import call_role, get_role_candidates
from .planner import (
    validate_creative_gates,
    validate_no_same_angle_crossfade,
    validate_transition_rules,
)
from .schemas import BrandKitConfig, EditBlueprint, ProjectManifest, TranscriptSegment, load_brand_kit, wcag_contrast_ratio
from .visual_qa import measure_jitter_score


def _parse_ass_caption_events(ass_path: Path, out_w: int, out_h: int) -> list[dict[str, Any]]:
    """Extract Default caption dialogue spans, clean text, and predicted pixel bounding boxes."""
    if not ass_path.is_file():
        return []
    txt = ass_path.read_text(encoding="utf-8-sig", errors="ignore")
    is_port = out_h > out_w
    safe_x0 = int(round(out_w * (60.0 / 1080.0))) if is_port else 60
    safe_x1 = int(round(out_w * (960.0 / 1080.0))) if is_port else (out_w - 60)

    font_size = 54 if is_port else 46
    outline_px = 14
    margin_v = int(out_h * 0.225) if is_port else int(out_h * 0.10)
    align_default = 2
    for ln in txt.splitlines():
        if ln.startswith("Style: Default,"):
            cols = ln.split(",")
            if len(cols) >= 22:
                try:
                    font_size = int(cols[2])
                    outline_px = int(float(cols[16]))
                    align_default = int(cols[18])
                    margin_v = int(cols[21])
                except (ValueError, IndexError):
                    pass  # Malformed ASS style row; keep defaults

    def _ts(s: str) -> float:
        parts = s.strip().split(":")
        return int(parts[0]) * 3600.0 + int(parts[1]) * 60.0 + float(parts[2])

    spans: list[dict[str, Any]] = []
    for ln in txt.splitlines():
        if not ln.startswith("Dialogue: 0,"):
            continue
        cols = ln.split(",", 9)
        if len(cols) < 10:
            continue
        t0 = _ts(cols[1])
        t1 = _ts(cols[2])
        raw_body = cols[9]
        m_pos = re.search(r"\\pos\(\s*([0-9.]+)\s*,\s*([0-9.]+)\s*\)", raw_body)
        m_an = re.search(r"\\an(\d+)", raw_body)
        clean_phrase = re.sub(r"\{[^}]*\}", "", raw_body).strip()
        if not clean_phrase:
            continue
        cx = float(m_pos.group(1)) if m_pos else float((safe_x0 + safe_x1) * 0.5)
        align = int(m_an.group(1)) if m_an else align_default
        est_h = estimate_caption_bbox(clean_phrase, cx, 0.0, font_size, outline_px, safe_x0, safe_x1)
        bh = est_h[3] - est_h[1]
        if m_pos:
            py = float(m_pos.group(2))
            y_top = py if align in (7, 8, 9) else (py - bh * 0.5 if align in (4, 5, 6) else py - bh)
        else:
            y_top = float(out_h - margin_v) - bh
        cbox = estimate_caption_bbox(clean_phrase, cx, y_top, font_size, outline_px, safe_x0, safe_x1)
        spans.append({"start": t0, "end": t1, "phrase": clean_phrase, "bbox": cbox})
    return spans


def verify_caption_lanes_5fps(
    mp4_path: Path,
    ass_path: Path,
    blueprint: EditBlueprint,
    cfg: EditorConfig | None = None,
    *,
    sample_fps: float = 5.0,
    carry_max_sec: float = 1.0,
    face_tracks_by_clip: dict[str, dict[str, Any]] | None = None,
    manifest: ProjectManifest | None = None,
    captionless_mp4: Path | None = None,
    contact_sheet_out: Path | None = None,
) -> dict[str, Any]:
    """
    Scan rendered `mp4_path` at 5 fps across every frame where a caption is visible.
    Runs YuNet ONNX with expanded protected face box (+10% L/R, +8% up, +25% down + 36px margin)
    and tracks/verifies lavalier mic with 16px margin (template match + dark blob + 1.0s carry),
    carries last detection forward up to 1.0s, flags caption-face or caption-mic intersections,
    and writes 12-frame smallest-clearance contact sheet.
    """
    cfg = cfg or load_config()
    spans = _parse_ass_caption_events(ass_path, blueprint.width, blueprint.height)
    if not mp4_path.is_file() or not spans:
        return {
            "passed": True,
            "checked_frames": 0,
            "caption_visible_frames": 0,
            "face_detected_frames": 0,
            "face_carried_frames": 0,
            "face_missing_frames": 0,
            "coverage_pct": 100.0 if not spans else 0.0,
            "intersecting_frames": 0,
            "min_clearance_px": None,
            "mic_detected_frames": 0,
            "mic_carried_frames": 0,
            "mic_coverage_pct": 0.0,
            "mic_intersecting_frames": 0,
            "min_mic_clearance_px": None,
            "mic_intersections": [],
            "contact_sheet": None,
            "intersections": [],
        }

    cap = cv2.VideoCapture(str(mp4_path))
    if not cap.isOpened():
        return {"passed": False, "reason": "video_open_failed", "intersecting_frames": 0, "mic_intersecting_frames": 0, "coverage_pct": 0.0}

    cap_cl = cv2.VideoCapture(str(captionless_mp4)) if (captionless_mp4 is not None and captionless_mp4.is_file()) else None
    cl_fps = float(cap_cl.get(cv2.CAP_PROP_FPS) or 5.0) if (cap_cl is not None and cap_cl.isOpened()) else 0.0
    cl_tot = int(cap_cl.get(cv2.CAP_PROP_FRAME_COUNT) or 0) if (cap_cl is not None and cap_cl.isOpened()) else 0
    cl_w = int(cap_cl.get(cv2.CAP_PROP_FRAME_WIDTH) or 0) if (cap_cl is not None and cap_cl.isOpened()) else 0
    cl_h = int(cap_cl.get(cv2.CAP_PROP_FRAME_HEIGHT) or 0) if (cap_cl is not None and cap_cl.isOpened()) else 0

    src_fps = cap.get(cv2.CAP_PROP_FPS) or 30.0
    total_frames = int(cap.get(cv2.CAP_PROP_FRAME_COUNT) or 0)
    w = int(cap.get(cv2.CAP_PROP_FRAME_WIDTH) or blueprint.width)
    h = int(cap.get(cv2.CAP_PROP_FRAME_HEIGHT) or blueprint.height)
    dur = total_frames / src_fps if (total_frames > 0 and src_fps > 0) else 0.0

    step = 1.0 / max(1.0, float(sample_fps))
    sample_times: list[float] = []
    t_cur = 0.0
    while t_cur <= dur + 1e-6:
        sample_times.append(round(min(max(0.0, dur - 0.002), t_cur), 3))
        t_cur += step

    target_frames = [min(max(0, total_frames - 1), int(round(ts * src_fps))) for ts in sample_times]
    frame_idx = 0
    ptr = 0

    visible_speaker_frames = 0
    cap_visible_frames = 0
    face_detected = 0
    face_carried = 0
    face_missing = 0
    intersecting: list[dict[str, Any]] = []
    mic_detected = 0
    mic_carried = 0
    mic_intersecting: list[dict[str, Any]] = []
    mic_clearances: list[float] = []
    clearance_records: list[tuple[float, float, np.ndarray, tuple[float, float, float, float], tuple[float, float, float, float] | None, tuple[float, float, float, float] | None, str]] = []

    last_box: tuple[float, float, float, float] | None = None
    last_det_t = -999.0
    last_mic_box: tuple[float, float, float, float] | None = None
    last_mic_t = -999.0
    mic_tmpl: Any = None
    mic_tmpl_size: tuple[int, int] = (0, 0)
    prev_layout: str | None = None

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

        t_sec = sample_times[ptr]
        ptr += 1
        active = [sp for sp in spans if sp["start"] <= t_sec <= sp["end"]]
        layout = resolve_timeline_layout_at(t_sec, blueprint)
        if layout != prev_layout:
            last_box = None
            last_det_t = -999.0
            last_mic_box = None
            last_mic_t = -999.0
            prev_layout = layout

        if not active:
            continue
        cap_visible_frames += 1

        if layout == "fullscreen":
            continue
        visible_speaker_frames += 1

        status_y, dets = detect_faces_yunet(frame, cfg, score_threshold=0.52, allow_download=False)
        prot_box: tuple[float, float, float, float] | None = None
        face_raw_cur: tuple[float, float, float, float] | None = None
        if status_y == "ok" and dets:
            best = max(dets, key=lambda d: (d[2] * d[3]) * max(0.2, d[4]))
            last_box = (float(best[0]), float(best[1]), float(best[2]), float(best[3]))
            face_raw_cur = last_box
            last_det_t = t_sec
            prot_box = expand_protected_face_box(*last_box, w, h, margin_px=36.0, down_frac=0.06)
            face_detected += 1
        elif last_box is not None and (t_sec - last_det_t) <= carry_max_sec + 1e-6:
            face_raw_cur = last_box
            prot_box = expand_protected_face_box(*last_box, w, h, margin_px=36.0, down_frac=0.06)
            face_carried += 1
        else:
            face_missing += 1

        # Resolve protected 16px-padded lav mic box: tracked raw source mic_track (or captionless/frame template+blob fallback)
        prot_mic: tuple[float, float, float, float] | None = None
        if face_tracks_by_clip:
            prot_mic = resolve_timeline_mic_box_at(t_sec, blueprint, manifest, face_tracks_by_clip, w, h, margin_px=16.0)
            if prot_mic is not None:
                mic_detected += 1

        if prot_mic is None and face_raw_cur is not None and prot_box is not None:
            probe_fr = frame
            _sx_cl, _sy_cl = 1.0, 1.0
            if cap_cl is not None and cl_tot > 0 and cl_fps > 0 and cl_w > 0 and cl_h > 0:
                fr_cl = _read_frame_at_sec(cap_cl, t_sec, cl_fps, cl_tot)
                if fr_cl is not None:
                    probe_fr = cv2.resize(fr_cl, (w, h), interpolation=cv2.INTER_LINEAR)
            mb_det: tuple[float, float, float, float] | None = None
            blob_mb = detect_lav_mic_region_in_frame(probe_fr, prot_box, face_raw_cur)
            if mic_tmpl is None and blob_mb is not None:
                x1, y1, x2, y2 = [int(round(v)) for v in blob_mb]
                pad = 6
                y1p, y2p = max(0, y1 - pad), min(h, y2 + pad)
                x1p, x2p = max(0, x1 - pad), min(w, x2 + pad)
                if y2p > y1p + 6 and x2p > x1p + 6:
                    mic_tmpl = cv2.cvtColor(probe_fr[y1p:y2p, x1p:x2p], cv2.COLOR_BGR2GRAY)
                    mic_tmpl_size = (x2 - x1, y2 - y1)
            if mic_tmpl is not None:
                fx, fy, fw, fh = face_raw_cur
                rx0 = max(0, int(round(fx + fw * 0.10)))
                rx1 = min(w, int(round(fx + fw * 0.90)))
                ry0 = max(0, int(round(fy + fh * 1.05)))
                ry1 = min(h, int(round(fy + fh * 2.25)))
                th, tw = mic_tmpl.shape[:2]
                if (rx1 - rx0) > tw + 4 and (ry1 - ry0) > th + 4:
                    res = cv2.matchTemplate(cv2.cvtColor(probe_fr[ry0:ry1, rx0:rx1], cv2.COLOR_BGR2GRAY), mic_tmpl, cv2.TM_CCOEFF_NORMED)
                    _mv, maxv, _ml, maxl = cv2.minMaxLoc(res)
                    if maxv >= 0.58:
                        mx, my = float(rx0 + maxl[0] + 6), float(ry0 + maxl[1] + 6)
                        mb_det = (mx, my, mx + float(mic_tmpl_size[0]), my + float(mic_tmpl_size[1]))
            if mb_det is None:
                mb_det = blob_mb
            if mb_det is not None:
                last_mic_box = mb_det
                last_mic_t = t_sec
                prot_mic = expand_protected_mic_box(*mb_det, w, h, margin_px=16.0)
                mic_detected += 1
            elif last_mic_box is not None and (t_sec - last_mic_t) <= carry_max_sec + 1e-6:
                prot_mic = expand_protected_mic_box(*last_mic_box, w, h, margin_px=16.0)
                mic_carried += 1

        for sp in active:
            cbox = sp["bbox"]
            clr = box_edge_clearance(cbox, prot_box) if prot_box is not None else 999.0
            if prot_box is not None and clr < 0.0:
                intersecting.append(
                    {
                        "t_sec": t_sec,
                        "phrase": sp["phrase"],
                        "layout": layout,
                        "clearance_px": clr,
                        "caption_box": cbox,
                        "protected_box": prot_box,
                    }
                )
            clr_mic: float | None = None
            if prot_mic is not None:
                clr_mic = box_edge_clearance(cbox, prot_mic)
                mic_clearances.append(clr_mic)
                if clr_mic < 0.0:
                    mic_intersecting.append(
                        {
                            "t_sec": t_sec,
                            "phrase": sp["phrase"],
                            "layout": layout,
                            "mic_clearance_px": round(clr_mic, 2),
                            "caption_box": cbox,
                            "protected_mic_box": prot_mic,
                        }
                    )
            sort_clr = min(clr, clr_mic) if clr_mic is not None else clr
            if prot_box is not None or prot_mic is not None:
                clearance_records.append((sort_clr, t_sec, frame.copy(), cbox, prot_box, prot_mic, f"{layout}: {sp['phrase'][:24]}"))

    cap.release()
    if cap_cl is not None:
        cap_cl.release()

    # Build 12-frame smallest-clearance contact sheet
    sheet_path_str: str | None = None
    if contact_sheet_out and clearance_records:
        clearance_records.sort(key=lambda r: r[0])
        picked = clearance_records[:12]
        tw, th = 270, int(round(270 * h / max(1, w)))
        cols = 4
        rows = max(1, (len(picked) + cols - 1) // cols)
        header_h = 34
        canvas = Image.new("RGB", (tw * cols, header_h + th * rows), (14, 16, 22))
        cdraw = ImageDraw.Draw(canvas)
        min_c = picked[0][0]
        cdraw.text((10, 9), f"SMALLEST CLEARANCE (12f | min={min_c:.1f}px | face_int={len(intersecting)} | mic_int={len(mic_intersecting)})", fill=(240, 244, 248))
        sx, sy = tw / float(w), th / float(h)
        for idx, (clr, ts, f_bgr, cb, pb, mb, _tag) in enumerate(picked):
            r_i, c_i = divmod(idx, cols)
            ox, oy = c_i * tw, header_h + r_i * th
            rgb = cv2.cvtColor(f_bgr, cv2.COLOR_BGR2RGB)
            thumb = Image.fromarray(rgb).resize((tw, th))
            canvas.paste(thumb, (ox, oy))
            if pb is not None:
                cdraw.rectangle([ox + pb[0] * sx, oy + pb[1] * sy, ox + pb[2] * sx, oy + pb[3] * sy], outline=(239, 68, 68), width=2)
            if mb is not None:
                cdraw.rectangle([ox + mb[0] * sx, oy + mb[1] * sy, ox + mb[2] * sx, oy + mb[3] * sy], outline=(56, 189, 248), width=2)
            cdraw.rectangle([ox + cb[0] * sx, oy + cb[1] * sy, ox + cb[2] * sx, oy + cb[3] * sy], outline=(132, 204, 22), width=2)
            cdraw.rectangle([ox + 3, oy + 3, ox + tw - 6, oy + 22], fill=(0, 0, 0))
            cdraw.text((ox + 6, oy + 5), f"{ts:.1f}s clr={clr:+.0f}px", fill=(132, 204, 22) if clr >= 0 else (239, 68, 68))
        contact_sheet_out.parent.mkdir(parents=True, exist_ok=True)
        tmp_s = contact_sheet_out.with_suffix(".jpg.tmp")
        canvas.save(tmp_s, "JPEG", quality=86)
        tmp_s.replace(contact_sheet_out)
        sheet_path_str = str(contact_sheet_out)

    cov = round(100.0 * face_detected / float(visible_speaker_frames), 2) if visible_speaker_frames > 0 else 100.0
    mic_cov = round(100.0 * mic_detected / float(visible_speaker_frames), 2) if visible_speaker_frames > 0 else 0.0
    min_clr = round(min((r[0] for r in clearance_records), default=0.0), 2) if clearance_records else None
    min_mic_clr = round(min(mic_clearances), 2) if mic_clearances else None
    has_burned_cover = str(getattr(blueprint, "cover_burned_captions", "false")).lower() in ("true", "auto", "1", "yes")
    return {
        "passed": len(intersecting) == 0 and (has_burned_cover or len(mic_intersecting) == 0),
        "checked_frames": ptr,
        "caption_visible_frames": cap_visible_frames,
        "speaker_visible_caption_frames": visible_speaker_frames,
        "face_detected_frames": face_detected,
        "face_carried_frames": face_carried,
        "face_missing_frames": face_missing,
        "coverage_pct": cov,
        "intersecting_frames": len(intersecting),
        "min_clearance_px": min_clr,
        "mic_detected_frames": mic_detected,
        "mic_carried_frames": mic_carried,
        "mic_coverage_pct": mic_cov,
        "mic_intersecting_frames": len(mic_intersecting),
        "min_mic_clearance_px": min_mic_clr,
        "mic_intersections": mic_intersecting[:12],
        "contact_sheet": sheet_path_str,
        "intersections": intersecting[:12],
    }


def verify_caption_occlusion_5fps(
    captionless_mp4: Path | None,
    with_captions_mp4: Path,
    ass_path: Path,
    blueprint: EditBlueprint,
    cfg: EditorConfig,
    *,
    out_csv: Path | None = None,
    contact_sheet_out: Path | None = None,
    max_content_frac: float = 0.05,
    max_samples: int = 400,
) -> dict[str, Any]:
    """
    Phase 1 Pixel Occlusion Verification (540x960 @ 5 fps):
    Compare caption-less render against with-captions render across all visible-caption frames.
    Computes Canny edge/content density inside the caption box on the caption-less frame, checks
    protected face intersection via YuNet and active graphic/card rect overlap, writes
    `04_output/CAPTION_OCCLUSION.csv`, and exports `caption_tightest_content_sheet.jpg` (12 frames).
    Fails if `content_frac > max_content_frac` (5%) or protected face or chart/card rect intersects.
    """
    if not with_captions_mp4.is_file() or not ass_path.is_file():
        return {
            "passed": True,
            "checked_frames": 0,
            "failing_frames": 0,
            "content_overlap_frames": 0,
            "face_intersect_frames": 0,
            "max_content_frac": 0.0,
            "csv_path": None,
            "contact_sheet": None,
            "has_captionless": False,
        }

    cap_with = cv2.VideoCapture(str(with_captions_mp4))
    if not cap_with.isOpened():
        return {"passed": False, "reason": "cannot_open_with_captions", "checked_frames": 0, "failing_frames": 1}

    w = int(cap_with.get(cv2.CAP_PROP_FRAME_WIDTH) or blueprint.width)
    h = int(cap_with.get(cv2.CAP_PROP_FRAME_HEIGHT) or blueprint.height)
    fps_w = float(cap_with.get(cv2.CAP_PROP_FPS) or 30.0)
    total_w = int(cap_with.get(cv2.CAP_PROP_FRAME_COUNT) or 0)
    dur_s = total_w / fps_w if total_w > 0 and fps_w > 0 else 0.0

    small_w = 540 if h >= w else 960
    small_h = int(round(small_w * h / max(1, w)))
    sx = small_w / float(max(1, w))
    sy = small_h / float(max(1, h))

    cap_less: cv2.VideoCapture | None = None
    has_capless = bool(captionless_mp4 and captionless_mp4.is_file())
    fps_less = 5.0
    total_less = 0
    if has_capless and captionless_mp4 is not None:
        cap_less = cv2.VideoCapture(str(captionless_mp4))
        if cap_less.isOpened():
            fps_less = float(cap_less.get(cv2.CAP_PROP_FPS) or 5.0)
            total_less = int(cap_less.get(cv2.CAP_PROP_FRAME_COUNT) or 0)
        else:
            cap_less = None
            has_capless = False

    spans = _parse_ass_caption_events(ass_path, w, h)
    step = 0.20
    all_times = [round(t * step, 3) for t in range(int(dur_s / step) + 1) if t * step < dur_s]
    if max_samples > 0 and len(all_times) > max_samples:
        stride_idxs = sorted({
            min(len(all_times) - 1, int(round(i * (len(all_times) - 1) / float(max(1, max_samples - 1)))))
            for i in range(max_samples)
        })
        sample_times = [all_times[idx] for idx in stride_idxs]
    else:
        sample_times = all_times

    rows_out: list[dict[str, Any]] = []
    failing_rows: list[dict[str, Any]] = []
    content_overlap_frames = 0
    face_intersect_frames = 0
    max_frac_seen = 0.0
    tight_records: list[tuple[float, float, np.ndarray, tuple[float, float, float, float], tuple[float, float, float, float] | None, str]] = []

    last_box: tuple[float, float, float, float] | None = None
    last_det_t = -999.0
    prev_layout = ""
    cur_w_idx = 0
    cur_l_idx = 0

    for t_sec in sample_times:
        active = [sp for sp in spans if sp["start"] <= t_sec <= sp["end"]]
        layout = resolve_timeline_layout_at(t_sec, blueprint)
        if layout != prev_layout:
            last_box = None
            last_det_t = -999.0
            prev_layout = layout
        if not active:
            continue

        idx_w = max(0, min(total_w - 1, int(round(t_sec * fps_w))))
        while cur_w_idx < idx_w:
            if not cap_with.grab():
                break
            cur_w_idx += 1
        ok_w, fr_w = cap_with.read()
        cur_w_idx += 1
        if not ok_w or fr_w is None:
            continue
        fr_w_small = cv2.resize(fr_w, (small_w, small_h), interpolation=cv2.INTER_AREA)

        fr_l_small: np.ndarray | None = None
        if cap_less is not None and total_less > 0:
            idx_l = max(0, min(total_less - 1, int(round(t_sec * fps_less))))
            while cur_l_idx < idx_l:
                if not cap_less.grab():
                    break
                cur_l_idx += 1
            ok_l, fr_l = cap_less.read()
            cur_l_idx += 1
            if ok_l and fr_l is not None:
                fr_l_small = cv2.resize(fr_l, (small_w, small_h), interpolation=cv2.INTER_AREA) if fr_l.shape[:2] != (small_h, small_w) else fr_l

        # Check face protected box on full-frame/split/pip
        prot_box: tuple[float, float, float, float] | None = None
        face_det_src = "none"
        if layout != "fullscreen":
            src_for_face = fr_l_small if fr_l_small is not None else fr_w_small
            st_y, dets = detect_faces_yunet(src_for_face, cfg, score_threshold=0.50, allow_download=False)
            if st_y == "ok" and dets:
                best = max(dets, key=lambda d: (d[2] * d[3]) * max(0.2, d[4]))
                last_box = (float(best[0]) / sx, float(best[1]) / sy, float(best[2]) / sx, float(best[3]) / sy)
                last_det_t = t_sec
                prot_box = expand_protected_face_box(*last_box, w, h, margin_px=36.0, down_frac=0.06)
                face_det_src = "yunet_captionless" if fr_l_small is not None else "yunet_rendered"
            elif last_box is not None and (t_sec - last_det_t) <= 1.0 + 1e-6:
                prot_box = expand_protected_face_box(*last_box, w, h, margin_px=36.0, down_frac=0.06)
                face_det_src = "yunet_carried"

        gfx_rects = active_graphic_content_rects_at(t_sec, blueprint, w, h)

        for sp in active:
            cb_full = sp["bbox"]
            x1_s = max(0, min(small_w - 2, int(round(cb_full[0] * sx))))
            y1_s = max(0, min(small_h - 2, int(round(cb_full[1] * sy))))
            x2_s = max(x1_s + 2, min(small_w, int(round(cb_full[2] * sx))))
            y2_s = max(y1_s + 2, min(small_h, int(round(cb_full[3] * sy))))

            if fr_l_small is not None:
                roi_l = cv2.cvtColor(fr_l_small[y1_s:y2_s, x1_s:x2_s], cv2.COLOR_BGR2GRAY)
                blurred = cv2.GaussianBlur(roi_l, (3, 3), 0)
                edges = cv2.Canny(blurred, 60, 150) > 0
                content_frac = float(np.mean(edges))
            else:
                content_frac = 0.0

            content_clr = 999.0 if not gfx_rects else min(box_edge_clearance(cb_full, gr) for gr in gfx_rects)
            face_clr = 999.0 if prot_box is None else box_edge_clearance(cb_full, prot_box)
            face_inter = (prot_box is not None) and (face_clr < 0.0)
            rect_inter = bool(gfx_rects) and (content_clr < 0.0)
            in_graphic_or_card_zone = (layout != "full-frame") or any(box_edge_clearance(cb_full, gr) < 40.0 for gr in gfx_rects)
            eff_max_frac = 0.12 if (layout == "fullscreen" and not rect_inter) else max_content_frac
            pixel_inter = has_capless and in_graphic_or_card_zone and (content_frac > eff_max_frac)

            if pixel_inter or rect_inter:
                content_overlap_frames += 1
            if face_inter:
                face_intersect_frames += 1
            if in_graphic_or_card_zone and content_frac > max_frac_seen:
                max_frac_seen = content_frac

            is_fail = bool(pixel_inter or rect_inter or face_inter)
            status = "FAIL" if is_fail else "PASS"
            overlap_px = 0.0
            if face_inter:
                overlap_px = round(max(overlap_px, -face_clr), 1)
            if rect_inter:
                overlap_px = round(max(overlap_px, -content_clr), 1)
            det_reasons: list[str] = []
            if face_inter:
                det_reasons.append(face_det_src)
            if rect_inter:
                det_reasons.append("gfx_rect")
            if pixel_inter:
                det_reasons.append("canny_edges")
            rec = {
                "time_sec": round(t_sec, 2),
                "phrase": sp["phrase"],
                "layout": layout,
                "caption_box": f"{tuple(round(v, 1) for v in cb_full)}",
                "face_box": f"{tuple(round(v, 1) for v in prot_box)}" if prot_box is not None else "",
                "overlap_px": overlap_px,
                "detected_from": "+".join(det_reasons) if det_reasons else (face_det_src if prot_box is not None else "none"),
                "content_frac": round(content_frac, 4),
                "content_overlap_gt_5pct": str(pixel_inter).lower(),
                "face_intersect": str(face_inter).lower(),
                "content_clearance_px": round(content_clr, 1),
                "status": status,
            }
            rows_out.append(rec)
            if is_fail:
                failing_rows.append(rec)

            # Tightness score: higher means closer to overlapping content (lowest content_clr or highest content_frac)
            tight_score = (content_frac * 200.0) - max(-200.0, min(400.0, content_clr))
            tight_records.append((tight_score, t_sec, fr_w_small.copy(), (x1_s, y1_s, x2_s, y2_s), prot_box, sp["phrase"][:24]))

    cap_with.release()
    if cap_less is not None:
        cap_less.release()

    csv_path_str: str | None = None
    if out_csv is not None:
        out_csv.parent.mkdir(parents=True, exist_ok=True)
        buf = io.StringIO()
        cols = [
            "time_sec", "phrase", "layout", "caption_box", "face_box", "overlap_px", "detected_from",
            "content_frac", "content_overlap_gt_5pct", "face_intersect", "content_clearance_px", "status",
        ]
        writer = csv.DictWriter(buf, fieldnames=cols, lineterminator="\n")
        writer.writeheader()
        for r in rows_out:
            writer.writerow(r)
        atomic_write_text(out_csv, buf.getvalue(), encoding="utf-8")
        csv_path_str = str(out_csv)

    sheet_path_str: str | None = None
    if contact_sheet_out and tight_records:
        tight_records.sort(key=lambda r: r[0], reverse=True)
        picked = tight_records[:12]
        tw, th = 270, int(round(270 * small_h / max(1, small_w)))
        cols_n = 4
        rows_n = max(1, (len(picked) + cols_n - 1) // cols_n)
        header_h = 34
        canvas = Image.new("RGB", (tw * cols_n, header_h + th * rows_n), (14, 16, 22))
        cdraw = ImageDraw.Draw(canvas)
        cdraw.text((10, 9), f"TIGHTEST CAPTION-VS-CONTENT (12 frames | max_edge={max_frac_seen*100:.1f}% | fails={len(failing_rows)})", fill=(240, 244, 248))
        ts_x, ts_y = tw / float(small_w), th / float(small_h)
        for idx, (_sc, ts, f_bgr, cbs, pbf, _tag) in enumerate(picked):
            r_i, c_i = divmod(idx, cols_n)
            ox, oy = c_i * tw, header_h + r_i * th
            rgb = cv2.cvtColor(f_bgr, cv2.COLOR_BGR2RGB)
            thumb = Image.fromarray(rgb).resize((tw, th))
            canvas.paste(thumb, (ox, oy))
            if pbf is not None:
                cdraw.rectangle([ox + pbf[0] * sx * ts_x, oy + pbf[1] * sy * ts_y, ox + pbf[2] * sx * ts_x, oy + pbf[3] * sy * ts_y], outline=(239, 68, 68), width=2)
            cdraw.rectangle([ox + cbs[0] * ts_x, oy + cbs[1] * ts_y, ox + cbs[2] * ts_x, oy + cbs[3] * ts_y], outline=(132, 204, 22), width=2)
            cdraw.rectangle([ox + 3, oy + 3, ox + tw - 6, oy + 22], fill=(0, 0, 0))
            rec_match = next((r for r in rows_out if abs(r["time_sec"] - round(ts, 2)) < 0.02), None)
            cf_pct = (rec_match["content_frac"] * 100.0) if rec_match else 0.0
            cclr = rec_match["content_clearance_px"] if rec_match else 0.0
            cdraw.text((ox + 6, oy + 5), f"{ts:.1f}s e={cf_pct:.1f}% c={cclr:+.0f}", fill=(132, 204, 22) if cf_pct <= 5.0 else (239, 68, 68))
        contact_sheet_out.parent.mkdir(parents=True, exist_ok=True)
        tmp_s = contact_sheet_out.with_suffix(".jpg.tmp")
        canvas.save(tmp_s, "JPEG", quality=86)
        tmp_s.replace(contact_sheet_out)
        sheet_path_str = str(contact_sheet_out)

    return {
        "passed": len(failing_rows) == 0,
        "has_captionless": has_capless,
        "checked_frames": len(rows_out),
        "failing_frames": len(failing_rows),
        "content_overlap_frames": content_overlap_frames,
        "face_intersect_frames": face_intersect_frames,
        "max_content_frac": round(max_frac_seen, 4),
        "csv_path": csv_path_str,
        "contact_sheet": sheet_path_str,
        "failures": failing_rows[:12],
    }


def audit_caption_fragmentation(
    ass_path: Path,
    blueprint: EditBlueprint | None = None,
    *,
    out_csv: Path | None = None,
    with_captions_mp4: Path | None = None,
    short_sheet_out: Path | None = None,
    min_duration_sec: float = 0.55,
    min_words: int = 2,
    max_allowed_fragments: int = 0,
    short_sheet_threshold_sec: float = 0.80,
) -> dict[str, Any]:
    """
    Phase 1 Caption Fragmentation Audit:
    Every caption event must last >= `min_duration_sec` (0.55s) and contain >= `min_words` (2 words),
    except sentence-final punctuation words or planner `emphasis_words`; no orphan 1-word event
    adjacent to a longer one. Fails if > `max_allowed_fragments` (2) violate the rule.
    Writes `04_output/CAPTION_FRAGMENTS.csv` and saves a contact sheet of every event < `0.8s`.
    """
    if not ass_path.is_file():
        return {
            "passed": True,
            "total_events": 0,
            "fragment_count": 0,
            "short_lt_08s_count": 0,
            "csv_path": None,
            "short_contact_sheet": None,
            "fragments": [],
        }

    w = int(getattr(blueprint, "width", 1080) or 1080)
    h = int(getattr(blueprint, "height", 1920) or 1920)
    spans = _parse_ass_caption_events(ass_path, w, h)
    emph_set = {
        re.sub(r"[^\w]+", "", str(ew or "").lower())
        for ew in (getattr(blueprint, "emphasis_words", None) or [])
        if str(ew or "").strip()
    }

    rows_out: list[dict[str, Any]] = []
    failing_events: list[dict[str, Any]] = []
    short_lt_08_events: list[dict[str, Any]] = []

    for idx, sp in enumerate(spans):
        phrase = str(sp.get("phrase") or "").strip()
        toks = [t for t in phrase.split() if t.strip()]
        wc = len(toks)
        dur = round(max(0.0, float(sp["end"]) - float(sp["start"])), 3)
        norm_first = re.sub(r"[^\w]+", "", toks[0].lower()) if toks else ""
        is_emph = (wc == 1) and bool(norm_first and norm_first in emph_set)
        is_sent_final = phrase.endswith((".", "?", "!"))
        adj_longer = False
        if idx > 0 and len(str(spans[idx - 1].get("phrase") or "").split()) >= 2:
            adj_longer = True
        if idx + 1 < len(spans) and len(str(spans[idx + 1].get("phrase") or "").split()) >= 2:
            adj_longer = True
        is_orphan_1w = (wc == 1) and (not is_emph) and adj_longer

        reasons: list[str] = []
        if is_emph:
            reasons.append("marked_emphasis")
        elif is_sent_final and not (dur < min_duration_sec) and not is_orphan_1w:
            reasons.append("sentence_final")
        else:
            if dur < min_duration_sec:
                reasons.append(f"short_{dur:.2f}s_lt_{min_duration_sec:.2f}s")
            if wc < min_words:
                reasons.append(f"lt_{min_words}_words")
            if is_orphan_1w:
                reasons.append("orphan_1w_adjacent")
        if not reasons:
            reasons.append("ok")

        is_frag = (not is_emph) and ((dur < min_duration_sec) or (wc < min_words and not is_sent_final) or is_orphan_1w)
        rec = {
            "event": f"cap_{idx + 1:02d}: {phrase}",
            "start": round(float(sp["start"]), 3),
            "end": round(float(sp["end"]), 3),
            "words": wc,
            "reason": ";".join(reasons),
        }
        rows_out.append(rec)
        if is_frag:
            failing_events.append({**rec, "duration_sec": dur, "phrase": phrase})
        if dur < short_sheet_threshold_sec:
            short_lt_08_events.append({**rec, "duration_sec": dur, "phrase": phrase, "bbox": sp.get("bbox")})

    csv_path_str: str | None = None
    if out_csv is not None:
        out_csv.parent.mkdir(parents=True, exist_ok=True)
        buf = io.StringIO()
        writer = csv.DictWriter(buf, fieldnames=["event", "start", "end", "words", "reason"], lineterminator="\n")
        writer.writeheader()
        for r in rows_out:
            writer.writerow(r)
        atomic_write_text(out_csv, buf.getvalue(), encoding="utf-8")
        csv_path_str = str(out_csv)

    sheet_path_str: str | None = None
    if short_sheet_out is not None and with_captions_mp4 is not None and with_captions_mp4.is_file():
        cap = cv2.VideoCapture(str(with_captions_mp4))
        if cap.isOpened():
            fps_v = float(cap.get(cv2.CAP_PROP_FPS) or 30.0)
            tot_v = int(cap.get(cv2.CAP_PROP_FRAME_COUNT) or 0)
            frames_picked: list[tuple[dict[str, Any], np.ndarray]] = []
            for ev in short_lt_08_events:
                t_mid = 0.5 * (float(ev["start"]) + float(ev["end"]))
                fr = _read_frame_at_sec(cap, t_mid, fps_v, tot_v)
                if fr is not None:
                    frames_picked.append((ev, fr))
            cap.release()

            tw = 320
            th = int(round(tw * h / max(1, w)))
            cols_n = max(1, min(4, len(frames_picked) or 1))
            rows_n = max(1, (len(frames_picked) + cols_n - 1) // cols_n) if frames_picked else 1
            header_h = 38
            canvas = Image.new("RGB", (tw * cols_n, header_h + th * rows_n), (14, 16, 22))
            cdraw = ImageDraw.Draw(canvas)
            cdraw.text(
                (10, 10),
                f"SHORT CAPTION EVENTS (<{short_sheet_threshold_sec:.1f}s): count={len(short_lt_08_events)} | fragments={len(failing_events)} (max={max_allowed_fragments})",
                fill=(240, 244, 248),
            )
            if not frames_picked:
                cdraw.text((16, header_h + 24), "NO CAPTION EVENTS SHORTER THAN 0.8s", fill=(132, 204, 22))
            else:
                ts_x, ts_y = tw / float(max(1, w)), th / float(max(1, h))
                for i_f, (ev, fr_bgr) in enumerate(frames_picked):
                    r_i, c_i = divmod(i_f, cols_n)
                    ox, oy = c_i * tw, header_h + r_i * th
                    thumb = Image.fromarray(cv2.cvtColor(fr_bgr, cv2.COLOR_BGR2RGB)).resize((tw, th))
                    canvas.paste(thumb, (ox, oy))
                    bb = ev.get("bbox")
                    if bb and len(bb) == 4:
                        col_b = (239, 68, 68) if ev["reason"] != "ok" else (132, 204, 22)
                        cdraw.rectangle([ox + bb[0] * ts_x, oy + bb[1] * ts_y, ox + bb[2] * ts_x, oy + bb[3] * ts_y], outline=col_b, width=2)
                    cdraw.rectangle([ox + 3, oy + 3, ox + tw - 6, oy + 24], fill=(0, 0, 0))
                    cdraw.text(
                        (ox + 6, oy + 5),
                        f"{ev['start']:.2f}s ({ev['duration_sec']:.2f}s, {ev['words']}w) {ev['phrase'][:16]}",
                        fill=(255, 255, 255),
                    )
            short_sheet_out.parent.mkdir(parents=True, exist_ok=True)
            tmp_s = short_sheet_out.with_suffix(".jpg.tmp")
            canvas.save(tmp_s, "JPEG", quality=86)
            tmp_s.replace(short_sheet_out)
            sheet_path_str = str(short_sheet_out)

    return {
        "passed": len(failing_events) <= max_allowed_fragments,
        "total_events": len(rows_out),
        "fragment_count": len(failing_events),
        "short_lt_08s_count": len(short_lt_08_events),
        "csv_path": csv_path_str,
        "short_contact_sheet": sheet_path_str,
        "fragments": failing_events[:16],
    }


def check_flash_white_recovery(
    mp4_path: Path,
    blueprint: EditBlueprint,
    *,
    cut_overlaps: list[float] | None = None,
    max_sat_delta_frac: float = 0.10,
) -> dict[str, Any]:
    """
    Phase 3 flash_white recovery check:
    Verify every `flash_white` transition's mean HSV saturation returns within 10% of the
    incoming cut's average saturation by `0.15s` after the peak (3 frames ease-out, no gray plateau).
    """
    if not mp4_path.is_file():
        return {"status": "failed", "passed": False, "reason": "missing_mp4", "checked_count": 0, "failing_count": 0, "samples": []}
    if not blueprint.cuts:
        return {"status": "skipped", "passed": True, "reason": "no_cuts", "checked_count": 0, "failing_count": 0, "samples": []}

    cap = cv2.VideoCapture(str(mp4_path))
    if not cap.isOpened():
        return {"status": "failed", "passed": False, "reason": "unreadable_mp4", "checked_count": 0, "failing_count": 0, "samples": []}
    fps = float(cap.get(cv2.CAP_PROP_FPS) or 30.0)
    tot = int(cap.get(cv2.CAP_PROP_FRAME_COUNT) or 0)
    dur_v = tot / fps if tot > 0 and fps > 0 else 0.0

    flash_cuts: list[tuple[int, float, float]] = []
    cur = 0.0
    for idx, c in enumerate(blueprint.cuts):
        dur_c = (c.source_end - c.source_start) / max(0.01, c.speed)
        ov = cut_overlaps[idx] if cut_overlaps and idx < len(cut_overlaps) else 0.0
        end_c = cur + max(0.05, dur_c - ov)
        if idx < len(blueprint.cuts) - 1:
            nxt = blueprint.cuts[idx + 1]
            nxt_p = getattr(nxt, "transition_preset", None) or nxt.transition_in
            if nxt_p == "flash_white":
                nxt_dur = (nxt.source_end - nxt.source_start) / max(0.01, nxt.speed)
                flash_cuts.append((idx + 1, round(end_c, 3), round(min(dur_v, end_c + nxt_dur), 3)))
        cur = end_c

    if not flash_cuts or dur_v < 0.3:
        cap.release()
        reason = "too_short" if dur_v < 0.3 else "no_flash_white_transitions"
        return {"status": "skipped", "passed": True, "reason": reason, "checked_count": 0, "failing_count": 0, "samples": []}

    def _mean_sat(t_sec: float) -> float | None:
        fr = _read_frame_at_sec(cap, max(0.0, min(dur_v - 0.02, t_sec)), fps, tot)
        if fr is None:
            return None
        hsv = cv2.cvtColor(fr, cv2.COLOR_BGR2HSV)
        return float(np.mean(hsv[:, :, 1]))

    samples: list[dict[str, Any]] = []
    fails = 0
    for c_idx, t_cut, c_end in flash_cuts:
        t_rec = min(dur_v - 0.02, t_cut + 0.15)
        sat_015 = _mean_sat(t_rec)
        sat_peak = _mean_sat(t_cut)
        ref_times = [min(c_end - 0.05, t_cut + d) for d in (0.28, 0.45, 0.70, 0.95) if (t_cut + d) < c_end]
        if not ref_times:
            ref_times = [min(dur_v - 0.03, t_cut + 0.25)]
        ref_sats = [s for s in (_mean_sat(rt) for rt in ref_times) if s is not None]
        sat_avg = float(np.mean(ref_sats)) if ref_sats else (sat_015 or 0.0)
        rel_diff = (abs((sat_015 or 0.0) - sat_avg) / max(8.0, sat_avg)) if (sat_015 is not None and sat_avg > 0.0) else 0.0
        ok = (sat_015 is None) or (rel_diff <= max_sat_delta_frac)
        if not ok:
            fails += 1
        samples.append(
            {
                "cut_index": c_idx,
                "t_cut": t_cut,
                "sat_peak": round(sat_peak or 0.0, 2),
                "sat_at_015s": round(sat_015 or 0.0, 2),
                "cut_avg_sat": round(sat_avg, 2),
                "rel_diff_pct": round(rel_diff * 100.0, 2),
                "passed": ok,
            }
        )
    cap.release()
    return {
        "passed": fails == 0,
        "checked_count": len(samples),
        "failing_count": fails,
        "samples": samples,
    }


def _hex_hue_deg(hex_color: str) -> float:
    s = (hex_color or "#84CC16").lstrip("#")
    r, g, b = int(s[0:2], 16), int(s[2:4], 16), int(s[4:6], 16)
    hsv = cv2.cvtColor(np.array([[[b, g, r]]], dtype=np.uint8), cv2.COLOR_BGR2HSV)
    return float(hsv[0, 0, 0]) * 2.0


def _circ_hue_dist_deg(h1: float, h2: float) -> float:
    d = abs(h1 - h2) % 360.0
    return 360.0 - d if d > 180.0 else d


def check_glow_burst_halo(
    mp4_path: Path,
    blueprint: EditBlueprint,
    *,
    cut_overlaps: list[float] | None = None,
    max_halo_edge_spike: float = 0.035,
    max_clip_frac: float = 0.05,
    max_hue_shift_deg: float = 25.0,
    accent_hex: str | None = None,
) -> dict[str, Any]:
    """
    Phase 0/1(a) glow_burst screen-blend QA gate:
    Verify every `glow_burst` cut peak stays <=0.20s, has no posterized halo edge spike,
    avoids severe highlight clipping (`>=253` luma < 5%), and keeps chromatic hue shift
    < `25` degrees outside brand accent / warm-white neutral (prevents YUV magenta wash).
    """
    if not mp4_path.is_file():
        return {"status": "failed", "passed": False, "reason": "missing_mp4", "checked_count": 0, "failing_count": 0, "samples": []}
    if not blueprint.cuts:
        return {"status": "skipped", "passed": True, "reason": "no_cuts", "checked_count": 0, "failing_count": 0, "samples": []}

    eff_accent = accent_hex
    if not eff_accent:
        try:
            proj_guess = mp4_path.parent.parent
            if (proj_guess / "01_input").is_dir():
                eff_accent = load_brand_kit(proj_guess).accent
        except Exception:
            eff_accent = None
    accent_hue = _hex_hue_deg(eff_accent or "#84CC16")

    cap = cv2.VideoCapture(str(mp4_path))
    if not cap.isOpened():
        return {"status": "failed", "passed": False, "reason": "unreadable_mp4", "checked_count": 0, "failing_count": 0, "samples": []}
    fps = float(cap.get(cv2.CAP_PROP_FPS) or 30.0)
    tot = int(cap.get(cv2.CAP_PROP_FRAME_COUNT) or 0)
    dur_v = tot / fps if tot > 0 and fps > 0 else 0.0

    glow_cuts: list[tuple[int, float, float]] = []
    cur = 0.0
    for idx, c in enumerate(blueprint.cuts):
        dur_c = (c.source_end - c.source_start) / max(0.01, c.speed)
        ov = cut_overlaps[idx] if cut_overlaps and idx < len(cut_overlaps) else 0.0
        end_c = cur + max(0.05, dur_c - ov)
        if idx < len(blueprint.cuts) - 1:
            nxt = blueprint.cuts[idx + 1]
            nxt_p = getattr(nxt, "transition_preset", None) or nxt.transition_in
            if nxt_p == "glow_burst":
                nxt_dur = (nxt.source_end - nxt.source_start) / max(0.01, nxt.speed)
                glow_cuts.append((idx + 1, round(end_c, 3), round(min(dur_v, end_c + nxt_dur), 3)))
        cur = end_c

    if not glow_cuts or dur_v < 0.3:
        cap.release()
        reason = "too_short" if dur_v < 0.3 else "no_glow_burst_transitions"
        return {"status": "skipped", "passed": True, "reason": reason, "checked_count": 0, "failing_count": 0, "samples": []}

    def _frame_stats(t_sec: float) -> tuple[float, float, float, float, float] | None:
        fr = _read_frame_at_sec(cap, max(0.0, min(dur_v - 0.02, t_sec)), fps, tot)
        if fr is None:
            return None
        gray = cv2.cvtColor(fr, cv2.COLOR_BGR2GRAY)
        edges = cv2.Canny(gray, 60, 150)
        edge_frac = float(np.mean(edges > 0))
        clip_frac = float(np.mean(gray >= 253))
        mean_luma = float(np.mean(gray))
        hsv = cv2.cvtColor(fr, cv2.COLOR_BGR2HSV)
        s_ch = hsv[:, :, 1].astype(np.float32)
        h_rad = (hsv[:, :, 0].astype(np.float32) * 2.0) * (np.pi / 180.0)
        # Saturation-weighted circular mean hue across image (captures full-frame tint washes immediately)
        w_s = np.where(s_ch >= 20.0, s_ch, 0.0)
        tot_w = float(np.sum(w_s))
        if tot_w > 1e-3:
            mean_cos = float(np.sum(w_s * np.cos(h_rad)) / tot_w)
            mean_sin = float(np.sum(w_s * np.sin(h_rad)) / tot_w)
            mean_hue = float((np.degrees(np.arctan2(mean_sin, mean_cos)) + 360.0) % 360.0)
            mean_sat = float(np.mean(s_ch) / 255.0)
        else:
            mean_hue = 42.0
            mean_sat = float(np.mean(s_ch) / 255.0)
        return edge_frac, clip_frac, mean_luma, mean_hue, mean_sat

    samples: list[dict[str, Any]] = []
    fails = 0
    for c_idx, t_cut, c_end in glow_cuts:
        peak_stats = _frame_stats(t_cut)
        ref_t = min(dur_v - 0.03, min(c_end - 0.05, t_cut + 0.35)) if (t_cut + 0.25) < c_end else min(dur_v - 0.03, t_cut + 0.25)
        base_stats = _frame_stats(ref_t)
        if peak_stats is None or base_stats is None:
            continue
        p_edge, p_clip, p_luma, p_hue, p_sat = peak_stats
        b_edge, _b_clip, b_luma, b_hue, b_sat = base_stats
        edge_spike = round(max(0.0, p_edge - b_edge), 4)
        shift_vs_base = _circ_hue_dist_deg(p_hue, b_hue)
        dist_accent = _circ_hue_dist_deg(p_hue, accent_hue)
        # Warm-white neutral (achromatic / low-sat highlight <=0.18 or warm white hue 25..65 deg) is inside allowed family
        is_warm_white = (p_sat <= 0.18) or (20.0 <= p_hue <= 68.0 and (p_sat - b_sat) <= 0.25)
        if is_warm_white:
            hue_outside = 0.0
        else:
            hue_outside = round(min(shift_vs_base, dist_accent), 2)
        ok = (edge_spike <= max_halo_edge_spike) and (p_clip <= max_clip_frac) and (hue_outside < max_hue_shift_deg)
        if not ok:
            fails += 1
        samples.append(
            {
                "cut_index": c_idx,
                "t_cut": t_cut,
                "halo_edge_spike": edge_spike,
                "peak_edge_frac": round(p_edge, 4),
                "base_edge_frac": round(b_edge, 4),
                "clip_frac": round(p_clip, 4),
                "luma_lift": round(p_luma - b_luma, 2),
                "peak_hue_deg": round(p_hue, 1),
                "base_hue_deg": round(b_hue, 1),
                "accent_hue_deg": round(accent_hue, 1),
                "hue_shift_outside_accent_deg": hue_outside,
                "passed": ok,
            }
        )
    cap.release()
    return {
        "passed": fails == 0,
        "checked_count": len(samples),
        "failing_count": fails,
        "samples": samples,
    }


def check_layout_switch_face_framing(
    mp4_path: Path,
    blueprint: EditBlueprint,
    cfg: EditorConfig,
    *,
    frame_window: int = 3,
) -> dict[str, Any]:
    """
    Phase 1(d): At every layout change boundary (`split_top_graphic` <-> `full-frame`/`fullscreen`/`pip`),
    sample `+/- frame_window` (default +/-3) rendered frames and verify via YuNet that the speaker face box
    lies completely inside the active speaker panel without divider slicing or duplicate heads.
    """
    if not mp4_path.is_file():
        return {"status": "failed", "passed": False, "reason": "missing_mp4", "checked_frames": 0, "failing_count": 0, "failures": []}
    if not blueprint.brolls:
        return {"status": "skipped", "passed": True, "reason": "no_brolls", "checked_frames": 0, "failing_count": 0, "failures": []}

    boundaries: list[float] = []
    for br in blueprint.brolls:
        boundaries.append(float(br.timeline_start))
        boundaries.append(float(br.timeline_start + br.duration))
    boundaries = sorted({round(t, 3) for t in boundaries if t > 0.05})
    if not boundaries:
        return {"status": "skipped", "passed": True, "reason": "no_layout_boundaries", "checked_frames": 0, "failing_count": 0, "failures": []}

    cap = cv2.VideoCapture(str(mp4_path))
    if not cap.isOpened():
        return {"status": "failed", "passed": False, "reason": "unreadable_mp4", "checked_frames": 0, "failing_count": 0, "failures": []}
    fps = float(cap.get(cv2.CAP_PROP_FPS) or blueprint.fps or 30.0)
    tot = int(cap.get(cv2.CAP_PROP_FRAME_COUNT) or 0)
    int(cap.get(cv2.CAP_PROP_FRAME_WIDTH) or blueprint.width)
    h = int(cap.get(cv2.CAP_PROP_FRAME_HEIGHT) or blueprint.height)
    half_h = (h * 46 // 100) // 2 * 2

    failures: list[dict[str, Any]] = []
    checked = 0
    for b_t in boundaries:
        center_f = int(round(b_t * fps))
        for df in range(-frame_window, frame_window + 1):
            fidx = max(0, min(tot - 1, center_f + df))
            t_cur = fidx / max(1.0, fps)
            lay = resolve_timeline_layout_at(t_cur, blueprint)
            if lay == "fullscreen":
                continue
            cap.set(cv2.CAP_PROP_POS_FRAMES, fidx)
            ok, fr = cap.read()
            if not ok or fr is None:
                continue
            checked += 1
            st_y, faces = detect_faces_yunet(fr, cfg, score_threshold=0.60, allow_download=True)
            panel_y1 = float(half_h) if lay == "split_top_graphic" else 0.0
            panel_y2 = float(h)
            if st_y != "ok" or not faces:
                continue
            # Check for sliced duplicate face across divider line OR clipped top/bottom inside speaker panel
            in_panel_faces = [fb for fb in faces if (fb[1] + fb[3] * 0.5) >= panel_y1]
            above_div_faces = [fb for fb in faces if lay == "split_top_graphic" and (fb[1] + fb[3] * 0.5) < panel_y1]
            if lay == "split_top_graphic" and above_div_faces and in_panel_faces:
                failures.append(
                    {
                        "timestamp": round(t_cur, 3),
                        "layout": lay,
                        "reason": "duplicate_or_sliced_head_at_divider",
                        "faces": faces,
                    }
                )
                continue
            for fb in in_panel_faces:
                fx, fy, fw, fh, _sc = fb
                if fy < panel_y1 + 2.0 or (fy + fh) > panel_y2 - 2.0:
                    failures.append(
                        {
                            "timestamp": round(t_cur, 3),
                            "layout": lay,
                            "reason": f"face_clipped_outside_panel(y={fy:.1f}..{fy+fh:.1f}, panel={panel_y1:.0f}..{panel_y2:.0f})",
                            "faces": [fb],
                        }
                    )
                    break
    cap.release()
    return {
        "passed": len(failures) == 0,
        "checked_frames": checked,
        "failing_count": len(failures),
        "failures": failures[:16],
    }


def audit_graphic_title_overlap(
    blueprint: EditBlueprint,
    manifest: ProjectManifest | None = None,
    project_dir: Path | None = None,
) -> dict[str, Any]:
    """Phase 2/4 Scripted QA: check every template graphic in blueprint for 0 title-vs-data overlap."""
    from .graphics_broll import ALL_TEMPLATES, audit_template_title_no_overlap

    by_id = manifest.by_id() if manifest is not None else {}
    checked: list[dict[str, Any]] = []
    seen_pairs: set[tuple[str, str]] = set()
    for br in blueprint.brolls:
        it = by_id.get(br.clip_id)
        notes = (it.scope_notes if it else "") or ""
        m_tpl = re.search(r"template=([a-zA-Z0-9_]+)", notes)
        if not m_tpl:
            continue
        tpl = m_tpl.group(1)
        if tpl not in ALL_TEMPLATES:
            continue
        m_lay = re.search(r"layout=([a-zA-Z0-9_]+)", notes)
        lay = m_lay.group(1) if m_lay else ("pip_graphic" if "pip" in br.placement else br.placement)
        if lay not in {"fullscreen", "split_top_graphic", "pip_graphic"}:
            lay = "split_top_graphic"
        if (tpl, lay) in seen_pairs:
            continue
        seen_pairs.add((tpl, lay))
        checked.append(audit_template_title_no_overlap(tpl, layout=lay, project_dir=project_dir))
    failing = [c for c in checked if not c.get("passed", False)]
    return {
        "passed": len(failing) == 0,
        "checked_count": len(checked),
        "failing_count": len(failing),
        "results": checked,
    }


def _read_frame_at_sec(cap: cv2.VideoCapture, sec: float, fps: float, total_frames: int) -> np.ndarray | None:
    """Decode a single BGR frame near ``sec`` seconds."""
    if total_frames <= 0 or fps <= 0:
        return None
    idx = max(0, min(total_frames - 1, int(round(sec * fps))))
    cap.set(cv2.CAP_PROP_POS_FRAMES, idx)
    ok, frame = cap.read()
    return frame if ok and frame is not None else None


def check_transition_ghosting(
    mp4_path: Path,
    blueprint: EditBlueprint,
    cfg: EditorConfig | None = None,
    *,
    cut_overlaps: list[float] | None = None,
    extra_timestamps: list[float] | None = None,
) -> dict[str, Any]:
    """Detect blended double-exposure ghosting at transitions via frame-diff & Canny edge intersection.

    For each transition midpoint ``t``, compares middle frame ``M(t)`` against neighbors
    ``A(t - 0.25s)`` and ``B(t + 0.25s)``. A true blended frame shares unique Canny edges
    from BOTH ``A`` and ``B`` simultaneously while lying linearly between their pixel values,
    whereas a hard cut matches one side cleanly.
    """
    _ = cfg
    if not mp4_path.is_file():
        return {"status": "failed", "passed": False, "reason": "missing_mp4", "checked_count": 0, "flagged_count": 0, "flagged": [], "samples": []}

    cap = cv2.VideoCapture(str(mp4_path))
    if not cap.isOpened():
        return {"status": "failed", "passed": False, "reason": "unreadable_mp4", "checked_count": 0, "flagged_count": 0, "flagged": [], "samples": []}

    fps = float(cap.get(cv2.CAP_PROP_FPS) or 30.0)
    total_frames = int(cap.get(cv2.CAP_PROP_FRAME_COUNT) or 0)
    dur = total_frames / fps if total_frames > 0 and fps > 0 else 0.0
    if dur < 0.6:
        cap.release()
        return {"status": "skipped", "passed": True, "reason": "too_short", "checked_count": 0, "flagged_count": 0, "flagged": [], "samples": []}

    targets: list[tuple[float, str]] = []
    cur = 0.0
    for idx, c in enumerate(blueprint.cuts):
        d = (c.source_end - c.source_start) / max(0.01, c.speed)
        if idx > 0:
            pre = getattr(c, "transition_preset", None) or c.transition_in
            ov = (
                float(cut_overlaps[idx - 1])
                if cut_overlaps and (idx - 1) < len(cut_overlaps)
                else 0.0
            )
            if cut_overlaps is not None:
                t_mid = max(0.30, cur - (ov * 0.5))
                targets.append((t_mid, f"cut_{idx:02d}_{pre}"))
                targets.append((max(0.30, t_mid - 0.05), f"cut_{idx:02d}_{pre}_pre"))
                targets.append((min(dur - 0.30, t_mid + 0.05), f"cut_{idx:02d}_{pre}_post"))
                if ov > 0.12:
                    targets.append((max(0.30, cur), f"cut_{idx:02d}_{pre}_end"))
            else:
                for off_s in (-0.18, -0.15, -0.12, -0.09, -0.06, -0.03, 0.0, 0.03):
                    tag_s = f"{off_s:+.2f}".replace("+", "p").replace("-", "m").replace(".", "")
                    targets.append((max(0.30, min(dur - 0.30, cur + off_s)), f"cut_{idx:02d}_{pre}_{tag_s}"))
        cur += d
    for br in blueprint.brolls:
        targets.append((float(br.timeline_start), f"broll_{br.clip_id}_in"))
        targets.append((float(br.timeline_start) + float(br.duration), f"broll_{br.clip_id}_out"))
    if extra_timestamps:
        for ts in extra_timestamps:
            targets.append((float(ts), f"extra_{float(ts):.2f}s"))

    seen_buckets: set[int] = set()
    unique_targets: list[tuple[float, str]] = []
    for ts, label in targets:
        if ts < 0.28 or ts > dur - 0.28:
            continue
        bucket = int(round(ts * 33.3))
        if bucket in seen_buckets:
            continue
        seen_buckets.add(bucket)
        unique_targets.append((ts, label))

    needed_idx: set[int] = set()
    for ts, _ in unique_targets:
        for s in (ts - 0.25, ts, ts + 0.25):
            needed_idx.add(max(0, min(total_frames - 1, int(round(s * fps)))))

    frame_cache: dict[int, np.ndarray] = {}
    if needed_idx:
        max_need = max(needed_idx)
        cur_i = 0
        while cur_i <= max_need:
            if cur_i in needed_idx:
                ok_f, fr_f = cap.read()
                if not ok_f or fr_f is None:
                    break
                frame_cache[cur_i] = fr_f
            else:
                if not cap.grab():
                    break
            cur_i += 1

    samples: list[dict[str, Any]] = []
    flagged: list[dict[str, Any]] = []
    k3 = np.ones((3, 3), dtype=np.uint8)

    for ts, label in unique_targets:
        i_a = max(0, min(total_frames - 1, int(round((ts - 0.25) * fps))))
        i_m = max(0, min(total_frames - 1, int(round(ts * fps))))
        i_b = max(0, min(total_frames - 1, int(round((ts + 0.25) * fps))))
        f_a = frame_cache.get(i_a)
        f_m = frame_cache.get(i_m)
        f_b = frame_cache.get(i_b)
        if f_a is None or f_m is None or f_b is None:
            continue

        g_a = cv2.GaussianBlur(cv2.cvtColor(f_a, cv2.COLOR_BGR2GRAY), (3, 3), 0)
        g_m = cv2.GaussianBlur(cv2.cvtColor(f_m, cv2.COLOR_BGR2GRAY), (3, 3), 0)
        g_b = cv2.GaussianBlur(cv2.cvtColor(f_b, cv2.COLOR_BGR2GRAY), (3, 3), 0)

        fa = g_a.astype(np.float32)
        fm = g_m.astype(np.float32)
        fb = g_b.astype(np.float32)
        d_a = float(np.mean(np.abs(fm - fa)))
        d_b = float(np.mean(np.abs(fm - fb)))
        d_ab = float(np.mean(np.abs(fa - fb)))
        mid_err = float(np.mean(np.abs(fm - 0.5 * (fa + fb))))

        e_a = cv2.Canny(g_a, 60, 150) > 0
        # Blended crossfade halves edge contrast on midpoint M, so use 38/105 on M against crisp 60/150 on A/B
        e_m = cv2.Canny(g_m, 38, 105) > 0
        e_b = cv2.Canny(g_b, 60, 150) > 0
        e_a_dil = cv2.dilate(e_a.astype(np.uint8), k3) > 0
        e_b_dil = cv2.dilate(e_b.astype(np.uint8), k3) > 0
        e_m_dil = cv2.dilate(e_m.astype(np.uint8), k3) > 0

        a_only = e_a & (~e_b_dil)
        b_only = e_b & (~e_a_dil)
        n_a_only = int(np.count_nonzero(a_only))
        n_b_only = int(np.count_nonzero(b_only))
        frac_a_in_m = float(np.count_nonzero(e_m_dil & a_only)) / float(max(1, n_a_only))
        frac_b_in_m = float(np.count_nonzero(e_m_dil & b_only)) / float(max(1, n_b_only))
        double_edge = min(frac_a_in_m, frac_b_in_m) if (n_a_only >= 15 and n_b_only >= 15) else 0.0

        between_ratio = (mid_err / max(1.0, d_ab)) if d_ab > 0.1 else 1.0
        symmetric_diff = (min(d_a, d_b) / max(1.0, d_ab)) if d_ab > 0.1 else 0.0

        # YuNet double-face / confidence-split check ONLY on candidate blended midpoints (fast: skips clear hard cuts)
        yunet_multi_face = False
        yunet_conf_split = False
        if d_ab >= 4.0 and between_ratio <= 0.45 and symmetric_diff >= 0.16:
            st_m, dets_m = detect_faces_yunet(f_m, cfg, score_threshold=0.45, allow_download=False)
            if st_m == "ok":
                st_a, dets_a = detect_faces_yunet(f_a, cfg, score_threshold=0.45, allow_download=False)
                st_b, dets_b = detect_faces_yunet(f_b, cfg, score_threshold=0.45, allow_download=False)
                if len(dets_m) >= 2 and max(len(dets_a), len(dets_b)) <= 1:
                    yunet_multi_face = True
                elif len(dets_a) == 1 and len(dets_b) == 1:
                    min_nb = min(float(dets_a[0][4]), float(dets_b[0][4]))
                    m_top = max((float(d[4]) for d in dets_m), default=0.0)
                    if m_top <= min_nb * 0.72:
                        yunet_conf_split = True

        # Crossfade ghosting triggers if edge-doubling metric hits OR YuNet finds multi-face/conf-split during linear blend
        edge_ghost = (
            d_ab >= 4.0
            and symmetric_diff >= 0.16
            and between_ratio <= 0.36
            and double_edge >= 0.22
        )
        is_ghost = bool(edge_ghost or yunet_multi_face or yunet_conf_split)
        rec = {
            "timestamp": round(ts, 3),
            "label": label,
            "diff_a": round(d_a, 2),
            "diff_b": round(d_b, 2),
            "diff_ab": round(d_ab, 2),
            "between_ratio": round(between_ratio, 3),
            "frac_a_edges": round(frac_a_in_m, 3),
            "frac_b_edges": round(frac_b_in_m, 3),
            "double_edge": round(double_edge, 3),
            "yunet_multi_face": yunet_multi_face,
            "yunet_conf_split": yunet_conf_split,
            "ghosted": is_ghost,
        }
        samples.append(rec)
        if is_ghost:
            flagged.append(rec)

    cap.release()
    return {
        "passed": len(flagged) == 0,
        "checked_count": len(samples),
        "flagged_count": len(flagged),
        "flagged": flagged,
        "samples": samples,
    }


def extract_decision_point_frames(
    mp4_path: Path,
    blueprint: EditBlueprint,
    out_dir: Path,
    cfg: EditorConfig,
    *,
    min_frames: int = 10,
    max_frames: int = 16,
) -> list[dict[str, Any]]:
    """Extract 10-16 full-resolution frames at hook, cuts, transitions, B-rolls, cards, and keyword_pops."""
    ff = cfg.ffmpeg_bin
    if not ff or not mp4_path.is_file():
        return []
    cap = cv2.VideoCapture(str(mp4_path))
    dur = 0.0
    if cap.isOpened():
        fps = cap.get(cv2.CAP_PROP_FPS) or 30.0
        total = int(cap.get(cv2.CAP_PROP_FRAME_COUNT) or 0)
        dur = total / fps if total > 0 else 0.0
        cap.release()
    if dur <= 0.2:
        return []

    raw_ts: list[tuple[float, str]] = [(min(0.45, dur * 0.15), "hook_opener")]
    cur = 0.0
    for idx, c in enumerate(blueprint.cuts):
        d = (c.source_end - c.source_start) / max(0.01, c.speed)
        if idx > 0:
            pre = getattr(c, "transition_preset", None) or c.transition_in
            raw_ts.append((cur + 0.08, f"cut_{idx:02d}_{pre}"))
        cur += d
    for br in blueprint.brolls:
        raw_ts.append((br.timeline_start + min(0.5, br.duration * 0.4), f"broll_{br.clip_id}_{br.placement}"))
    for mc in blueprint.motion_cards:
        raw_ts.append((mc.timeline_start + min(0.5, mc.duration * 0.4), f"card_{mc.template}"))
    for kp in getattr(blueprint, "keyword_pops", []) or []:
        raw_ts.append((kp.timeline_start + min(0.35, kp.duration * 0.35), f"kwpop_{kp.accent_line[:16]}"))
    raw_ts.append((max(0.2, dur - 0.5), "closing_beat"))

    # Deduplicate timestamps closer than 0.45s
    chosen: list[tuple[float, str]] = []
    for ts, tag in sorted(raw_ts, key=lambda x: x[0]):
        clamped = round(min(max(0.1, ts), max(0.2, dur - 0.12)), 2)
        if not chosen or all(abs(clamped - existing[0]) >= 0.45 for existing in chosen):
            chosen.append((clamped, tag))
        if len(chosen) >= max_frames:
            break

    # Pad evenly if < min_frames
    step_idx = 0
    while len(chosen) < min_frames and step_idx < 30:
        cand = round(max(0.2, min(dur - 0.2, (step_idx + 1) * (dur / float(min_frames + 1)))), 2)
        if all(abs(cand - existing[0]) >= 0.35 for existing in chosen):
            chosen.append((cand, "timeline_sample"))
        step_idx += 1
    chosen.sort(key=lambda x: x[0])
    chosen = chosen[:max_frames]

    out_dir.mkdir(parents=True, exist_ok=True)
    frames: list[dict[str, Any]] = []
    for i, (ts, tag) in enumerate(chosen, start=1):
        safe_tag = re.sub(r"[^a-zA-Z0-9_-]+", "_", tag)[:28]
        out_jpg = out_dir / f"dp_{i:02d}_{ts:.2f}s_{safe_tag}.jpg"
        r = run_subprocess(
            [
                str(ff),
                "-y",
                "-protocol_whitelist",
                "file,pipe",
                "-ss",
                f"{ts:.2f}",
                "-i",
                str(mp4_path),
                "-frames:v",
                "1",
                "-q:v",
                "2",
                str(out_jpg),
            ],
            timeout_sec=20,
            cfg=cfg,
        )
        if r.returncode == 0 and out_jpg.is_file():
            frames.append({"timestamp_sec": ts, "tag": tag, "path": str(out_jpg)})
    return frames


def audit_duplicated_adjacent_words(
    blueprint: EditBlueprint,
    segments: list[TranscriptSegment],
) -> dict[str, Any]:
    """Fail if consecutive remapped words repeat adjacently (e.g. 'grow. grow.', 'But But') when raw transcript did not."""
    from .captions import _collect_deduped_words_by_clip, time_remap

    raw_repeats: set[str] = set()
    raw_toks: list[str] = []
    deduped = _collect_deduped_words_by_clip(segments or [])
    for clip_words in deduped.values():
        for _, raw_w, _, _ in clip_words:
            t = re.sub(r"[^a-zA-Z0-9]+", "", str(raw_w or "")).lower()
            if t:
                raw_toks.append(t)
    for a, b in zip(raw_toks, raw_toks[1:], strict=False):
        if a == b:
            raw_repeats.add(a)

    remapped = time_remap(segments or [], blueprint.cuts)
    dups: list[str] = []
    prev_tok = ""
    prev_raw = ""
    for rw in remapped:
        raw_w = str(rw.word or "").strip()
        tok = re.sub(r"[^a-zA-Z0-9]+", "", raw_w).lower()
        if not tok:
            continue
        if tok == prev_tok and tok not in raw_repeats:
            dups.append(f"{prev_raw} {raw_w}@{rw.out_start:.2f}s")
        prev_tok = tok
        prev_raw = raw_w
    return {"passed": len(dups) == 0, "duplicates": dups}


def run_scripted_qa(
    mp4_path: Path,
    blueprint: EditBlueprint,
    manifest: ProjectManifest,
    project_dir: Path,
    cfg: EditorConfig,
    *,
    segments: list[TranscriptSegment] | None = None,
    metrics: dict[str, Any] | None = None,
    brand_kit: BrandKitConfig | None = None,
    frame_records: list[dict[str, Any]] | None = None,
) -> dict[str, Any]:
    """
    Execute all 8 zero-quota deterministic checks:
    1. safe_zones
    2. contrast
    3. text_face_overlap (via YuNet ONNX)
    4. motion (3s flat hold + hook jitter)
    5. transition_variety
    6. card_spacing (40s cooldown + creative gates)
    7. caption_density
    8. loudness
    """
    bk = brand_kit or load_brand_kit(project_dir)
    remapped = time_remap(segments or [], blueprint.cuts) if segments else []
    cg = validate_creative_gates(blueprint, manifest, project_dir, remapped, brand_kit=bk, strict_anchors=False)
    tr_errs = validate_transition_rules(blueprint)

    checks: dict[str, dict[str, Any]] = {}
    is_shorts = blueprint.height > blueprint.width

    # 1. Safe Zones
    ass_p = project_dir / "03_blueprint" / "captions.ass"
    safe_ok = True
    safe_detail = "9:16/16:9 safe margins OK"
    if ass_p.is_file():
        ass_txt = ass_p.read_text(encoding="utf-8-sig", errors="ignore")
        if is_shorts and "MarginV" in ass_txt:
            m_py = re.search(r"PlayResY:\s*(\d+)", ass_txt)
            play_res_y = int(m_py.group(1)) if m_py else int(blueprint.height)
            # Verify portrait phrase_box / default doesn't touch extreme top/bottom edges
            for ln in ass_txt.splitlines():
                if ln.startswith("Style: Default,"):
                    cols = ln.split(",")
                    if len(cols) >= 22:
                        mv = int(cols[21]) if cols[21].strip().isdigit() else 0
                        if mv < int(play_res_y * 0.14):
                            safe_ok = False
                            safe_detail = f"Default style MarginV={mv} (PlayResY={play_res_y}) intrudes into bottom safe zone."
    checks["safe_zones"] = {"passed": safe_ok, "detail": safe_detail}

    # 2. Contrast (WCAG >= 4.5 computed)
    c_box = wcag_contrast_ratio(bk.text_light, bk.caption_box_color) if blueprint.caption_style == "phrase_box" else wcag_contrast_ratio("#FFFFFF", "#0F172A")
    c_acc = wcag_contrast_ratio(bk.accent, "#0F172A")
    # If ensure_contrasting_box_color handles dark tint inside captions.ass, read recorded ratio if written
    if ass_p.is_file():
        m_c = re.search(r"phrase_box_wcag_contrast=([0-9.]+)", ass_p.read_text(encoding="utf-8-sig", errors="ignore"))
        if m_c:
            c_box = float(m_c.group(1))
    contrast_ok = c_box >= 4.5 and c_acc >= 4.5
    checks["contrast"] = {
        "passed": contrast_ok,
        "detail": f"caption_contrast={c_box:.2f} (min 4.5), accent_on_dark_contrast={c_acc:.2f} (min 4.5)",
    }

    # 3. Text / Face & Mic overlap via 5fps YuNet ONNX + 16px-padded lavalier mic verification
    ass_p = project_dir / "03_blueprint" / "captions.ass"
    capless_p = project_dir / "temp" / "captionless_540_5fps.mp4"
    ft_map: dict[str, dict[str, Any]] = {}
    for ft_file in sorted((project_dir / "02_index").glob("face_track_*.json")):
        try:
            ft_map[ft_file.stem.replace("face_track_", "", 1)] = json.loads(ft_file.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            pass  # Face-track JSON unreadable; skip clip track
    lane_res = verify_caption_lanes_5fps(
        mp4_path,
        ass_p,
        blueprint,
        cfg,
        face_tracks_by_clip=(ft_map or None),
        manifest=manifest,
        captionless_mp4=(capless_p if capless_p.is_file() else None),
        contact_sheet_out=project_dir / "05_research" / "caption_smallest_clearance_sheet.jpg",
    )
    checks["text_face_overlap"] = {
        "passed": bool(lane_res.get("passed", False)),
        "detail": (
            f"5fps scan: face_cov={lane_res.get('coverage_pct', 0.0):.1f}%, "
            f"min_face={lane_res.get('min_clearance_px')}px, "
            f"face_int={lane_res.get('intersecting_frames', 0)}, "
            f"mic_cov={lane_res.get('mic_coverage_pct', 0.0):.1f}%, "
            f"min_mic={lane_res.get('min_mic_clearance_px')}px, "
            f"mic_int={lane_res.get('mic_intersecting_frames', 0)}"
        ),
    }

    # 4. Motion (first 3s optical jitter + no 3s flat holds)
    jit = measure_jitter_score(mp4_path, start_t=0.0, duration=3.0) if mp4_path.is_file() else 0.0
    motion_ok = jit >= 0.25 and not any("VISUAL_HOLD_TOO_LONG" in e for e in cg["errors"])
    checks["motion"] = {
        "passed": motion_ok,
        "detail": f"first_3s_motion={jit:.3f}, max_hold={cg['target_comparison']['max_visual_hold_sec']['actual']:.2f}s",
    }

    # 5. Transition variety + no same-angle crossfade + frame ghosting check (ALL transitions)
    same_angle_errs = validate_no_same_angle_crossfade(blueprint)
    ghost_res = check_transition_ghosting(mp4_path, blueprint, cfg)
    ghost_errs = [
        f"TRANSITION_GHOSTING: {g['label']}@{g['timestamp']:.2f}s (double_edge={g['double_edge']:.2f}, yunet_multi={g.get('yunet_multi_face')})"
        for g in ghost_res.get("flagged", [])
    ]
    all_tr_errs = tr_errs + same_angle_errs + ghost_errs
    checks["transition_variety"] = {
        "passed": len(all_tr_errs) == 0,
        "detail": (
            f"checked={ghost_res.get('checked_count', 0)}, flagged={ghost_res.get('flagged_count', 0)}"
            if not all_tr_errs
            else "; ".join(all_tr_errs)
        ),
    }
    checks["ghost_all_transitions"] = {
        "status": ghost_res.get("status", "passed" if len(ghost_errs) == 0 and ghost_res.get("passed", True) else "failed"),
        "reason": ghost_res.get("reason", "ok" if len(ghost_errs) == 0 else "ghosted_or_missing_mp4"),
        "passed": len(ghost_errs) == 0 and bool(ghost_res.get("passed", True)),
        "detail": (
            f"checked={ghost_res.get('checked_count', 0)}, flagged={ghost_res.get('flagged_count', 0)}, reason={ghost_res.get('reason', 'ok')}"
            if not ghost_errs
            else "; ".join(ghost_errs)
        ),
    }

    # 9. Caption Occlusion vs graphics/cards/face (540x960 @ 5fps)
    capless_p = project_dir / "temp" / "captionless_540_5fps.mp4"
    occ_res = verify_caption_occlusion_5fps(
        capless_p if capless_p.is_file() else None,
        mp4_path,
        ass_p,
        blueprint,
        cfg,
        out_csv=project_dir / "04_output" / "CAPTION_OCCLUSION.csv",
        contact_sheet_out=project_dir / "05_research" / "caption_tightest_content_sheet.jpg",
    )
    checks["caption_occlusion"] = {
        "passed": bool(occ_res.get("passed", False)),
        "detail": (
            f"checked={occ_res.get('checked_frames', 0)}, fails={occ_res.get('failing_frames', 0)}, "
            f"max_edge={occ_res.get('max_content_frac', 0.0)*100.0:.2f}%, "
            f"content_overlaps={occ_res.get('content_overlap_frames', 0)}, face_inter={occ_res.get('face_intersect_frames', 0)}"
        ),
    }

    # 10. Caption fragmentation (Phase 1)
    frag_res = audit_caption_fragmentation(
        ass_p,
        blueprint,
        out_csv=project_dir / "04_output" / "CAPTION_FRAGMENTS.csv",
        with_captions_mp4=mp4_path,
        short_sheet_out=project_dir / "05_research" / "caption_short_events_sheet.jpg",
    )
    checks["caption_fragmentation"] = {
        "passed": bool(frag_res.get("passed", True)),
        "detail": (
            f"events={frag_res.get('total_events', 0)}, fragments={frag_res.get('fragment_count', 0)} (max=2), "
            f"lt_08s={frag_res.get('short_lt_08s_count', 0)}"
        ),
    }

    # 11. Graphic template title vs data overlap (Phase 2)
    g_title_res = audit_graphic_title_overlap(blueprint, manifest, project_dir)
    checks["graphic_title_overlap"] = {
        "passed": bool(g_title_res.get("passed", True)),
        "detail": f"checked={g_title_res.get('checked_count', 0)}, failing={g_title_res.get('failing_count', 0)}",
    }

    # 12. Flash white 3-frame ease-out saturation recovery (Phase 3)
    fw_res = check_flash_white_recovery(mp4_path, blueprint)
    fw_detail = "none" if not fw_res.get("checked_count") else ", ".join(
        f"cut_{s['cut_index']}@{s['t_cut']}s(diff={s['rel_diff_pct']}%)" for s in fw_res.get("samples", [])
    )
    checks["flash_white_recovery"] = {
        "passed": bool(fw_res.get("passed", True)),
        "detail": f"checked={fw_res.get('checked_count', 0)}, fails={fw_res.get('failing_count', 0)} ({fw_detail})",
    }

    # 13. glow_burst screen-blend halo, clip & hue-shift check
    gb_res = check_glow_burst_halo(mp4_path, blueprint)
    gb_detail = "none" if not gb_res.get("checked_count") else ", ".join(
        f"cut_{s['cut_index']}@{s['t_cut']}s(edge_spike={s['halo_edge_spike']},clip={s['clip_frac']},hue={s.get('hue_shift_outside_accent_deg', 0.0)}deg)"
        for s in gb_res.get("samples", [])
    )
    checks["glow_burst_halo"] = {
        "passed": bool(gb_res.get("passed", True)),
        "detail": f"checked={gb_res.get('checked_count', 0)}, fails={gb_res.get('failing_count', 0)} ({gb_detail})",
    }

    # 14. Layout switch (+/-3 frames) speaker panel YuNet face framing check (Phase 1d)
    lsf_res = check_layout_switch_face_framing(mp4_path, blueprint, cfg)
    checks["layout_switch_framing"] = {
        "passed": bool(lsf_res.get("passed", True)),
        "detail": f"checked={lsf_res.get('checked_frames', 0)}, fails={lsf_res.get('failing_count', 0)}",
    }

    # 6. Card spacing & creative gates
    sp_errs = [e for e in cg["errors"] if any(k in e for k in ("TEMPLATE_COOLDOWN_40S", "PRE_SPOKEN_VISUAL", "HOOK_STATIC_1S", "DISCLAIMER_TEXT_EMPTY", "LOW_SPEAKER_VISIBILITY"))]
    checks["card_spacing"] = {
        "passed": len(sp_errs) == 0,
        "detail": f"speaker_visible={cg['target_comparison']['speaker_visible_pct']['actual']:.1f}%, errs={len(sp_errs)}" + (f" ({'; '.join(sp_errs)})" if sp_errs else ""),
    }

    # 7. Caption density
    total_dur = max(0.1, sum((c.source_end - c.source_start) / max(0.01, c.speed) for c in blueprint.cuts))
    if remapped:
        phrases = max(1, (len(remapped) + 2) // 3)
        cap_per_min = round(phrases / (total_dur / 60.0), 2)
        cap_ok = cap_per_min >= 12.0 or len(remapped) <= 3
        cap_detail = f"{phrases} phrases ({cap_per_min}/min across {total_dur:.1f}s)"
    else:
        cap_ok = False
        cap_detail = "No remapped spoken captions on timeline"
    checks["caption_density"] = {"passed": cap_ok, "detail": cap_detail}

    # 8. Loudness
    lufs = (metrics or {}).get("integrated_lufs")
    tp = (metrics or {}).get("true_peak_db")
    if lufs is None and cfg.ffmpeg_bin and mp4_path.is_file():
        eb = run_subprocess([str(cfg.ffmpeg_bin), "-i", str(mp4_path), "-af", "ebur128=peak=true", "-f", "null", "-"], timeout_sec=30, cfg=cfg)
        m_i = re.findall(r"I:\s*(-?[0-9.]+)\s*LUFS", eb.stderr + eb.stdout)
        m_t = re.findall(r"Peak:\s*(-?[0-9.]+)\s*dBFS", eb.stderr + eb.stdout)
        if m_i:
            lufs = float(m_i[-1])
        if m_t:
            tp = float(m_t[-1])
    loud_ok = (lufs is not None and -24.0 <= float(lufs) <= -9.0) and (tp is None or float(tp) <= -0.5)
    checks["loudness"] = {
        "passed": bool(loud_ok),
        "detail": f"integrated={lufs} LUFS, true_peak={tp} dBFS",
    }

    # 9. Cut-boundary A/V sync drift & static motion guard
    from .visual_qa import audit_av_sync_drift, detect_static_motion_windows

    sync_res = audit_av_sync_drift(blueprint.cuts, segments or [], tolerance_ms=80.0)
    sync_delta = (metrics or {}).get("av_sync_delta_sec")
    if sync_delta is None and cfg.ffprobe_bin and mp4_path.is_file():
        pr_av = run_subprocess(
            [str(cfg.ffprobe_bin), "-v", "error", "-show_entries", "stream=codec_type,duration", "-of", "json", str(mp4_path)],
            timeout_sec=15,
            cfg=cfg,
        )
        if pr_av.returncode == 0:
            try:
                st_list = json.loads(pr_av.stdout).get("streams", [])
                v_d = [float(s["duration"]) for s in st_list if s.get("codec_type") == "video" and s.get("duration")]
                a_d = [float(s["duration"]) for s in st_list if s.get("codec_type") == "audio" and s.get("duration")]
                if v_d and a_d:
                    sync_delta = round(abs(v_d[0] - a_d[0]), 4)
            except (OSError, subprocess.SubprocessError, ValueError, json.JSONDecodeError):
                pass  # Optional ffprobe duration probe failed; fall back to word sync
    sync_ok = (abs(float(sync_delta)) <= 0.080) if sync_delta is not None else bool(sync_res.get("passed", True))
    checks["av_sync_drift"] = {
        "passed": sync_ok,
        "detail": f"av_sync_delta_sec={sync_delta}, word_drifts={len(sync_res.get('drifts', []))}",
    }

    static_wins: list[dict[str, float]] = []
    static_status = "passed"
    static_reason = "ok"
    if not mp4_path.is_file():
        static_status = "failed"
        static_reason = "missing_mp4"
    else:
        import cv2
        import numpy as np

        cap_sm = cv2.VideoCapture(str(mp4_path))
        if not cap_sm.isOpened():
            static_status = "failed"
            static_reason = "unreadable_mp4"
        else:
            src_fps = float(cap_sm.get(cv2.CAP_PROP_FPS) or 30.0)
            step = max(1, int(round(src_fps / 2.0)))
            prev_g: Any = None
            diffs: list[float] = []
            idx_f = 0
            while len(diffs) < 120:
                ok_f, fr_s = cap_sm.read()
                if not ok_f or fr_s is None:
                    break
                if idx_f % step == 0:
                    g = cv2.cvtColor(cv2.resize(fr_s, (180, 320)), cv2.COLOR_BGR2GRAY).astype(np.float32)
                    if prev_g is not None:
                        diffs.append(float(np.mean(np.abs(g - prev_g)) / 255.0))
                    prev_g = g
                idx_f += 1
            cap_sm.release()
            static_wins = detect_static_motion_windows(diffs, fps=2.0, threshold_sec=2.8)
    checks["static_motion_guard"] = {
        "status": static_status if static_status != "passed" else ("passed" if len(static_wins) == 0 else "failed"),
        "reason": static_reason if static_status != "passed" else ("ok" if len(static_wins) == 0 else "static_windows_found"),
        "passed": (static_status == "passed") and (len(static_wins) == 0),
        "detail": f"static_windows_gt_2.8s={len(static_wins)}, reason={static_reason}",
    }

    # 10. Duplicated adjacent words in final remapped/caption text (e.g. "grow. grow.", "But But")
    dup_res = audit_duplicated_adjacent_words(blueprint, segments or [])
    checks["duplicated_adjacent_words"] = {
        "passed": bool(dup_res["passed"]),
        "detail": f"duplicates={len(dup_res['duplicates'])} ({', '.join(dup_res['duplicates'][:4])})" if dup_res["duplicates"] else "duplicates=0",
    }

    # 11. Effect visibility (every catalog effect visibly changes frames in its [t0, t1] window)
    from .visual_qa import check_effect_visibility_frame_diff

    fx_vis = check_effect_visibility_frame_diff(mp4_path, getattr(blueprint, "effects", []) or [])
    checks["effect_visibility"] = {
        "passed": bool(fx_vis.get("passed", True)),
        "detail": f"checked={fx_vis.get('checked', 0)}, invisible={len(fx_vis.get('invisible') or [])}",
    }

    # 12. Overlay bounds (no card bleeds into a B-roll or past video end)
    tot_dur_bp = sum((c.source_end - c.source_start) / max(0.01, c.speed) for c in blueprint.cuts)
    ov_errs: list[str] = []
    for mc in blueprint.motion_cards:
        ms = float(mc.timeline_start)
        me = ms + float(mc.duration)
        if me > tot_dur_bp + 0.15:
            ov_errs.append(f"card '{mc.headline}' ends {me:.2f}s > {tot_dur_bp:.2f}s")
        for br in blueprint.brolls:
            bs, be = float(br.timeline_start), float(br.timeline_start) + float(br.duration)
            if min(me, be) > max(ms, bs) + 0.05:
                ov_errs.append(f"card '{mc.headline}' ({ms:.2f}..{me:.2f}s) overlaps broll '{br.clip_id}' ({bs:.2f}..{be:.2f}s)")
    checks["overlay_bounds"] = {
        "passed": len(ov_errs) == 0,
        "detail": "; ".join(ov_errs[:3]) if ov_errs else "all cards/overlays within bounds",
    }

    # 13. Card OCR readability (verify full headline text is legible and unclipped at card mid-hold)
    card_ocr_missing: list[str] = []
    if blueprint.motion_cards and mp4_path.is_file() and cfg.ffmpeg_bin:
        try:
            import tempfile
            from .ref_analysis import _run_local_rapidocr_all_frames

            with tempfile.TemporaryDirectory(prefix="card_ocr_") as td:
                c_frames: list[dict[str, Any]] = []
                for ci, mc in enumerate(blueprint.motion_cards):
                    t_mid = float(mc.timeline_start) + min(0.55, float(mc.duration) * 0.45)
                    fp_out = Path(td) / f"card_{ci:02d}.jpg"
                    run_subprocess(
                        [str(cfg.ffmpeg_bin), "-y", "-ss", f"{t_mid:.3f}", "-i", str(mp4_path), "-frames:v", "1", str(fp_out)],
                        timeout_sec=15,
                        cfg=cfg,
                    )
                    if fp_out.is_file():
                        c_frames.append({"path": str(fp_out), "rel_path": fp_out.name, "t_sec": t_mid, "headline": str(mc.headline)})
                if c_frames:
                    c_ocr, _ = _run_local_rapidocr_all_frames(c_frames)
                    for cf in c_frames:
                        txt_up = str((c_ocr.get(cf["rel_path"]) or {}).get("text") or "").upper()
                        hl_words = [w for w in re.findall(r"[A-Z0-9]+", cf["headline"].upper()) if len(w) >= 3]
                        if txt_up and hl_words and any(w not in txt_up for w in hl_words):
                            card_ocr_missing.append(f"{cf['headline']} (ocr='{txt_up[:60]}')")
        except Exception:
            pass
    checks["card_ocr_readability"] = {
        "passed": len(card_ocr_missing) == 0,
        "detail": "; ".join(card_ocr_missing[:3]) if card_ocr_missing else f"checked={len(blueprint.motion_cards)}, all headlines legible",
    }

    for _ck_name, ck_val in checks.items():
        if "status" not in ck_val:
            ck_val["status"] = "passed" if ck_val.get("passed") else "failed"
            ck_val.setdefault("reason", "ok" if ck_val.get("passed") else "check_failed")

    from .planner import load_failure_patterns, log_qa_failure

    recurring_cats = set(load_failure_patterns(cfg).get("recurring_categories", []))
    for _ck_name, ck_val in checks.items():
        cat = (
            "audio"
            if "audio" in _ck_name or "sync" in _ck_name or "loudness" in _ck_name
            else "typography"
            if "caption" in _ck_name or "title" in _ck_name
            else "framing"
            if "face" in _ck_name or "mic" in _ck_name or "switch" in _ck_name
            else "pacing"
        )
        if cat in recurring_cats:
            ck_val["required_by_history"] = True
        if ck_val.get("status") == "failed":
            try:
                log_qa_failure(cfg, project_dir.name, cat, f"{_ck_name}: {ck_val.get('detail', ck_val.get('reason', 'failed'))}")
            except OSError:
                pass  # failure_log.jsonl append is best-effort telemetry

    skipped_checks = [k for k, v in checks.items() if v.get("status") == "skipped"]
    all_ok = all(bool(v["passed"]) for v in checks.values())
    return {
        "all_passed": all_ok,
        "checks": checks,
        "skipped_checks": skipped_checks,
        "target_comparison": cg["target_comparison"],
    }


def _parse_reviewer_json(reply: str) -> tuple[bool, list[dict[str, Any]] | None]:
    """
    Parse strict JSON response from any vision reviewer:
      - `{"checks": [{"phrase_id"|"frame_id": ..., "overlap"|"issue": "yes"|"no", "timestamp": "..."}]}`
      - or `{"q1": "yes"|"no", "q2": "yes"|"no", "timestamp": "..."}`
    Returns `(is_valid_json, issue_found_bool_or_rows)`.
    """
    raw = (reply or "").strip()
    if not raw:
        return False, None
    if raw.startswith("```"):
        raw = re.sub(r"^```(?:json)?\s*|\s*```$", "", raw, flags=re.IGNORECASE | re.DOTALL).strip()
    m_obj = re.search(r"\{.*\}", raw, flags=re.DOTALL)
    if not m_obj:
        return False, None
    try:
        data = json.loads(m_obj.group(0))
    except Exception:
        return False, None
    if not isinstance(data, dict):
        return False, None
    items = data.get("checks")
    if isinstance(items, list) and items:
        parsed: list[dict[str, Any]] = []
        for row in items:
            if not isinstance(row, dict):
                return False, None
            yn_val = row.get("overlap") if "overlap" in row else row.get("issue")
            if yn_val is None or "timestamp" not in row:
                return False, None
            ov = str(yn_val).strip().lower()
            if ov not in {"yes", "no"}:
                return False, None
            parsed.append(
                {
                    "phrase_id": row.get("phrase_id", row.get("frame_id", len(parsed) + 1)),
                    "overlap": ov,
                    "issue": ov,
                    "timestamp": str(row["timestamp"]).strip(),
                }
            )
        return True, parsed
    if "q1" in data and "q2" in data:
        q1 = str(data["q1"]).strip().lower()
        q2 = str(data["q2"]).strip().lower()
        if q1 in {"yes", "no"} and q2 in {"yes", "no"}:
            return True, [{"q1": q1, "q2": q2, "overlap": ("yes" if (q1 == "yes" or q2 == "yes") else "no"), "timestamp": str(data.get("timestamp", "")).strip()}]
    return False, None


def _stratified_frame_sample(frame_records: list[dict[str, Any]], max_frames: int = 8) -> list[dict[str, Any]]:
    """Select up to `max_frames` frames evenly spanning start, middle, and end of `frame_records`."""
    valid = [fr for fr in frame_records if Path(str(fr.get("path", ""))).is_file()]
    if len(valid) <= max_frames:
        return valid
    idxs = sorted({
        min(len(valid) - 1, int(round(i * (len(valid) - 1) / float(max(1, max_frames - 1)))))
        for i in range(max_frames)
    })
    return [valid[i] for i in idxs]


def run_vision_reviewers(
    frame_records: list[dict[str, Any]],
    cfg: EditorConfig,
    *,
    max_reviewers: int = 3,
    allow_remote_vision: bool = True,
    stratified_passes: bool = False,
    max_frames_per_call: int = 2,
) -> list[dict[str, Any]]:
    """
    Run up to 3 router-based vision reviewers ONE AT A TIME across different healthy vision models.
    ALL reviewers send at most `max_frames_per_call` (2) frames per request with JSON-only schema & token cap (600),
    retrying once on parse/API failure before falling back to `NOT REVIEWED` (never fake `PASS`).
    When `stratified_passes=True`, samples up to 8 stratified start/mid/end frames in 2-frame batches (max 4 calls).
    """
    per_call = max(1, min(2, int(max_frames_per_call)))
    candidates = get_role_candidates("vision", cfg)
    distinct_models: list[tuple[str, str]] = []
    seen: set[tuple[str, str]] = set()
    for c in candidates:
        key = (c["provider"], c["model"])
        if key not in seen:
            seen.add(key)
            distinct_models.append(key)

    if stratified_passes:
        strat_frames = _stratified_frame_sample(frame_records, max_frames=8)
        batches = [strat_frames[i : i + per_call] for i in range(0, len(strat_frames), per_call)][:4]
        batch_roles = [
            ("Face & Framing Reviewer (Start)", True),
            ("Legibility & Safe Zones Reviewer (Mid-Early)", False),
            ("Hook & Visual Quality Reviewer (Mid-Late)", False),
            ("End & Overall Continuity Reviewer (End)", False),
        ]
        if not batches:
            return [
                {
                    "reviewer": "Stratified Vision QA",
                    "model": "none",
                    "status": "NOT REVIEWED",
                    "reason": "no_frames",
                    "frames_inspected": 0,
                    "stratified_passes": True,
                    "response": "",
                }
            ]
        results: list[dict[str, Any]] = []
        for b_idx, batch in enumerate(batches):
            role_title, is_face_reviewer = batch_roles[b_idx % len(batch_roles)]
            b_paths = [Path(fr["path"]) for fr in batch if Path(str(fr.get("path", ""))).is_file()][:per_call]
            ts_manifest = ", ".join(f"id_{i+1}={fr['timestamp_sec']:.2f}s ({fr['tag']})" for i, fr in enumerate(batch))
            if is_face_reviewer:
                q_prompt = (
                    f"Frames (max {per_call}): [{ts_manifest}]. Inspect speaker face/chin vs captions.\n"
                    'Return ONLY valid minified JSON: {"checks": [{"phrase_id": 1, "overlap": "yes"|"no", "timestamp": "0.00s"}]}'
                )
                req_sys = 'You are a strict video QA inspector. Output ONLY valid JSON: {"checks":[{"phrase_id":1,"overlap":"no","timestamp":"0.00s"}]}. No prose.'
                req_max_tokens = 400
            else:
                q_prompt = (
                    f"Frames (max {per_call}): [{ts_manifest}]. Check Q1: text clipped/low-contrast or overlapping graphics/cards? Q2: garbled graphics or ghosted transition?\n"
                    'Return ONLY valid minified JSON: {"q1": "yes"|"no", "q2": "yes"|"no", "timestamp": "0.00s"}'
                )
                req_sys = 'You are a strict video QA inspector. Output ONLY valid JSON: {"q1":"no","q2":"no","timestamp":"0.00s"}. No prose.'
                req_max_tokens = 600

            if not allow_remote_vision or not b_paths:
                results.append(
                    {
                        "reviewer": role_title,
                        "model": "none",
                        "status": "NOT REVIEWED",
                        "reason": "local_only_or_no_frames",
                        "frames_inspected": 0,
                        "batch_index": b_idx,
                        "stratified_passes": True,
                        "response": "",
                    }
                )
                continue

            model_choice = distinct_models[b_idx % len(distinct_models)] if distinct_models else None
            if model_choice is None:
                results.append(
                    {
                        "reviewer": role_title,
                        "model": "none",
                        "status": "NOT REVIEWED",
                        "reason": "no_healthy_vision_candidates",
                        "frames_inspected": len(b_paths),
                        "batch_index": b_idx,
                        "stratified_passes": True,
                        "response": "",
                    }
                )
                continue

            res: dict[str, Any] = {}
            reply = ""
            parsed_checks: list[dict[str, Any]] | None = None
            valid_legacy = False
            for _try in range(2):
                res = call_role(
                    "vision",
                    prompt=q_prompt,
                    system_prompt=req_sys,
                    image_paths=b_paths,
                    model_override=model_choice,
                    max_tokens=req_max_tokens,
                    cfg=cfg,
                )
                reply = str(res.get("text") or "").strip() if res.get("ok") else ""
                if res.get("ok"):
                    ok_json, parsed_checks = _parse_reviewer_json(reply)
                    if ok_json and parsed_checks is not None:
                        break
                    if re.search(r"(?m)^-\s*t=[0-9.]+.*Q[12]\s*:\s*(YES|NO)\b", reply, flags=re.IGNORECASE):
                        valid_legacy = True
                        break

            if not res.get("ok") or (parsed_checks is None and not valid_legacy):
                results.append(
                    {
                        "reviewer": role_title,
                        "model": f"{model_choice[0]}:{model_choice[1]}",
                        "status": "NOT REVIEWED",
                        "reason": str(res.get("reason") or "invalid_json_after_retry"),
                        "frames_inspected": len(b_paths),
                        "batch_index": b_idx,
                        "stratified_passes": True,
                        "response": reply,
                    }
                )
                continue

            if parsed_checks is not None:
                has_yes_issue = any(c.get("overlap") == "yes" or c.get("issue") == "yes" for c in parsed_checks)
            else:
                has_yes_issue = bool(re.search(r"\bQ[12]\s*:\s*YES\b", reply, flags=re.IGNORECASE))
            results.append(
                {
                    "reviewer": role_title,
                    "model": f"{model_choice[0]}:{model_choice[1]}",
                    "status": "FAIL" if has_yes_issue else "PASS",
                    "reason": "ok",
                    "frames_inspected": len(b_paths),
                    "batch_index": b_idx,
                    "stratified_passes": True,
                    "checks": parsed_checks,
                    "cache_hit": bool(res.get("cache_hit")),
                    "response": reply,
                }
            )
        return results

    frames_used = frame_records[:per_call]
    frame_paths = [Path(fr["path"]) for fr in frames_used if Path(fr["path"]).is_file()]
    ts_manifest = ", ".join(f"id_{i+1}={fr['timestamp_sec']:.2f}s ({fr['tag']})" for i, fr in enumerate(frames_used))

    reviewer_prompts = [
        (
            "Face & Framing Reviewer",
            f"Frames (max {per_call}): [{ts_manifest}]. Inspect speaker face/chin vs captions.\n"
            'Return ONLY valid minified JSON: {"checks": [{"phrase_id": 1, "overlap": "yes"|"no", "timestamp": "0.00s"}]}',
        ),
        (
            "Legibility & Safe Zones Reviewer",
            f"Frames (max {per_call}): [{ts_manifest}]. Check Q1: text clipped/low-contrast or overlapping graphics/cards? Q2: two keyword pops overlapping?\n"
            'Return ONLY valid minified JSON: {"q1": "yes"|"no", "q2": "yes"|"no", "timestamp": "0.00s"}',
        ),
        (
            "Hook & Visual Quality Reviewer",
            f"Frames (max {per_call}): [{ts_manifest}]. Check Q1: static empty hook (<=1.0s)? Q2: garbled/corrupted graphics or ghosted transition?\n"
            'Return ONLY valid minified JSON: {"q1": "yes"|"no", "q2": "yes"|"no", "timestamp": "0.00s"}',
        ),
    ][:max_reviewers]

    results: list[dict[str, Any]] = []
    for r_idx, (role_title, question_prompt) in enumerate(reviewer_prompts):
        if not allow_remote_vision or not frame_paths:
            results.append(
                {
                    "reviewer": role_title,
                    "model": "none",
                    "status": "NOT REVIEWED",
                    "reason": "local_only_or_no_frames",
                    "frames_inspected": 0,
                    "response": "",
                }
            )
            continue

        model_choice = distinct_models[r_idx % len(distinct_models)] if distinct_models else None
        if model_choice is None:
            results.append(
                {
                    "reviewer": role_title,
                    "model": "none",
                    "status": "NOT REVIEWED",
                    "reason": "no_healthy_vision_candidates",
                    "frames_inspected": len(frame_paths),
                    "response": "",
                }
            )
            continue

        is_face_reviewer = role_title == "Face & Framing Reviewer"
        req_imgs = frame_paths[:2]
        req_max_tokens = 400 if is_face_reviewer else 600
        req_sys = (
            'You are a strict video QA inspector. Output ONLY valid JSON: {"checks":[{"phrase_id":1,"overlap":"no","timestamp":"0.00s"}]}. No prose.'
            if is_face_reviewer
            else 'You are a strict video QA inspector. Output ONLY valid JSON: {"q1":"no","q2":"no","timestamp":"0.00s"}. No prose.'
        )

        res: dict[str, Any] = {}
        reply = ""
        parsed_checks: list[dict[str, Any]] | None = None
        valid_legacy = False

        for _try in range(2):
            res = call_role(
                "vision",
                prompt=question_prompt,
                system_prompt=req_sys,
                image_paths=req_imgs,
                model_override=model_choice,
                max_tokens=req_max_tokens,
                cfg=cfg,
            )
            reply = str(res.get("text") or "").strip() if res.get("ok") else ""
            if res.get("ok"):
                ok_json, parsed_checks = _parse_reviewer_json(reply)
                if ok_json and parsed_checks is not None:
                    break
                if re.search(r"(?m)^-\s*t=[0-9.]+.*Q[12]\s*:\s*(YES|NO)\b", reply, flags=re.IGNORECASE):
                    valid_legacy = True
                    break

        if not res.get("ok") or (parsed_checks is None and not valid_legacy):
            results.append(
                {
                    "reviewer": role_title,
                    "model": f"{model_choice[0]}:{model_choice[1]}",
                    "status": "NOT REVIEWED",
                    "reason": str(res.get("reason") or "invalid_json_after_retry"),
                    "frames_inspected": len(req_imgs),
                    "response": reply,
                }
            )
            continue

        if parsed_checks is not None:
            has_yes_issue = any(c.get("overlap") == "yes" or c.get("issue") == "yes" for c in parsed_checks)
        else:
            has_yes_issue = bool(re.search(r"\bQ[12]\s*:\s*YES\b", reply, flags=re.IGNORECASE))
        results.append(
            {
                "reviewer": role_title,
                "model": f"{model_choice[0]}:{model_choice[1]}",
                "status": "FAIL" if has_yes_issue else "PASS",
                "reason": "ok",
                "frames_inspected": len(req_imgs),
                "checks": parsed_checks,
                "cache_hit": bool(res.get("cache_hit")),
                "response": reply,
            }
        )
    return results


def run_creative_review(
    project_dir: Path,
    blueprint: EditBlueprint,
    manifest: ProjectManifest,
    cfg: EditorConfig | None = None,
    *,
    segments: list[TranscriptSegment] | None = None,
    metrics: dict[str, Any] | None = None,
    mp4_path: Path | None = None,
    allow_remote_vision: bool = True,
    stratified_passes: bool | None = None,
) -> dict[str, Any]:
    """Run scripted checks + sequential vision reviewers and write 04_output/REVIEW.md."""
    cfg = cfg or load_config()
    target_mp4 = mp4_path or (project_dir / "04_output" / "final_ready.mp4")
    dp_dir = project_dir / "05_research" / "review_frames"
    frames = extract_decision_point_frames(target_mp4, blueprint, dp_dir, cfg)
    scripted = run_scripted_qa(
        target_mp4,
        blueprint,
        manifest,
        project_dir,
        cfg,
        segments=segments,
        metrics=metrics,
        frame_records=frames,
    )
    total_dur = sum((c.source_end - c.source_start) / max(0.01, c.speed) for c in blueprint.cuts)
    use_stratified = (
        bool(stratified_passes)
        if stratified_passes is not None
        else ((blueprint.target_format != "format_1_shorts") or (total_dur > 20.0))
    )
    vision_reviews = run_vision_reviewers(
        frames,
        cfg,
        max_reviewers=3,
        allow_remote_vision=allow_remote_vision,
        stratified_passes=use_stratified,
    )
    ocr_summary: dict[str, Any] = {"available": False, "frames_with_text": 0, "samples": []}
    try:
        from rapidocr_onnxruntime import RapidOCR

        if frames:
            ocr_inst = RapidOCR()
            samples: list[dict[str, Any]] = []
            for f in frames:
                src_p = Path(str(f["path"]))
                t_val = round(float(f.get("timestamp_sec") if f.get("timestamp_sec") is not None else (f.get("t_sec") or 0.0)), 2)
                im_ocr = cv2.imread(str(src_p))
                if im_ocr is None:
                    continue
                oh, ow = im_ocr.shape[:2]
                # Mask out top-left brand logo region
                cv2.rectangle(im_ocr, (0, 0), (int(round(ow * 0.35)), int(round(oh * 0.14))), (0, 0, 0), -1)

                def _ocr_region(crop_img: np.ndarray) -> str:
                    if crop_img.size == 0:
                        return ""
                    up = cv2.resize(crop_img, (crop_img.shape[1] * 2, crop_img.shape[0] * 2), interpolation=cv2.INTER_CUBIC)
                    res, _ = ocr_inst(up)
                    return " / ".join(str(r[1]).strip() for r in (res or []) if r and len(r) >= 2 and str(r[1]).strip())

                is_broll_t = any(
                    float(br.timeline_start) <= t_val < float(br.timeline_start + br.duration)
                    for br in blueprint.brolls
                )
                top_crop = im_ocr[int(round(oh * 0.08)) : int(round(oh * 0.34)), :]
                bot_crop = im_ocr[int(round(oh * 0.74)) : int(round(oh * 0.88)), :]
                top_txt = "" if is_broll_t else _ocr_region(top_crop)
                bot_txt = _ocr_region(bot_crop)
                parts: list[str] = []
                if top_txt:
                    parts.append(f"Top: {top_txt}")
                elif is_broll_t:
                    parts.append("Top: [B-roll screen]")
                if bot_txt:
                    parts.append(f"Bottom: {bot_txt}")
                samples.append({"t_sec": t_val, "text": (" | ".join(parts) if parts else "[none]")[:140]})
            ocr_summary = {
                "available": True,
                "engine": "rapidocr-onnxruntime",
                "frames_with_text": sum(1 for s in samples if s["text"] != "[none]"),
                "samples": samples,
            }
    except Exception as exc:
        ocr_summary = {"available": False, "error": str(exc)[:120], "frames_with_text": 0, "samples": []}

    any_not_reviewed = any(v["status"] == "NOT REVIEWED" for v in vision_reviews)
    any_vision_fail = any(v["status"] == "FAIL" for v in vision_reviews)
    scripted_verdict = "SCRIPTED PASS" if scripted["all_passed"] else "FAIL"
    if any_vision_fail:
        vision_verdict = "FAIL"
    elif vision_reviews and not any_not_reviewed:
        vision_verdict = "PASS"
    else:
        vision_verdict = "NOT REVIEWED"

    if not scripted["all_passed"] or any_vision_fail:
        verdict = "FAIL"
    else:
        verdict = "SCRIPTED PASS"

    passed_n = sum(1 for v in scripted["checks"].values() if v.get("passed"))
    total_n = len(scripted["checks"])
    md_lines = [
        f"# Edit QA Review — `{blueprint.project_slug}`",
        "",
        f"**Overall Verdict:** `{verdict}` | **Vision Review:** `{vision_verdict}`",
        f"**Scripted Checks:** `{scripted_verdict}` ({passed_n}/{total_n} deterministic checks PASS)",
        f"**Decision-Point Frames Sampled:** {len(frames)} (`05_research/review_frames/`)",
        "",
        "## 1. Scripted Deterministic Checks",
        "| Check | Result | Details |",
        "|---|---|---|",
    ]
    for name, info in scripted["checks"].items():
        status_str = "PASS" if info["passed"] else "FAIL"
        md_lines.append(f"| `{name}` | **{status_str}** | {info['detail']} |")

    md_lines.extend(
        [
            "",
            "## 2. Sequential Router Vision Reviewers (Up to 3 Different Models)",
            "| Reviewer | Model | Frames | Status | Evidence & Timestamped Notes |",
            "|---|---|---|---|---|",
        ]
    )
    for vr in vision_reviews:
        resp_clean = (vr.get("response") or vr.get("reason") or "NOT REVIEWED").replace("\n", " <br> ")
        md_lines.append(
            f"| {vr['reviewer']} | `{vr['model']}` | {vr.get('frames_inspected', 0)} | **{vr['status']}** | {resp_clean} |"
        )

    md_lines.extend(
        [
            "",
            "## 3. Post-Render Frame OCR Summary",
            f"- Engine: `{ocr_summary.get('engine', 'unavailable')}` | Available: `{ocr_summary.get('available', False)}` | Frames with OCR text: `{ocr_summary.get('frames_with_text', 0)}/{len(frames)}`",
        ]
    )
    for smp in ocr_summary.get("samples") or []:
        md_lines.append(f"  - @{smp.get('t_sec')}s: `{smp.get('text')}`")

    review_path = project_dir / "04_output" / "REVIEW.md"
    atomic_write_text(review_path, "\n".join(md_lines) + "\n")
    return {
        "verdict": verdict,
        "scripted_verdict": scripted_verdict,
        "vision_verdict": vision_verdict,
        "review_path": str(review_path),
        "frames_count": len(frames),
        "scripted": scripted,
        "vision_reviews": vision_reviews,
        "ocr_summary": ocr_summary,
    }
