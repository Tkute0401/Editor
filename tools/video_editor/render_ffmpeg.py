"""Deterministic FFmpeg + selective Remotion render engine with Windows path & audio safety."""

from __future__ import annotations

import inspect
import json
import math
import os
import re
import shutil
import socket
from pathlib import Path
from typing import Any, Literal

from .captions import (
    autofill_anchors_from_transcript,
    check_blueprint_sync_warnings,
    compute_split_bot_y,
    format_timeline_words,
    generate_ass_subtitles,
    generate_srt_subtitles,
    normalize_caption_casing,
    resolve_blueprint_anchors,
    validate_caption_transcript_alignment,
)
from .config import (
    REMOTION_DIR,
    EditorConfig,
    atomic_write_text,
    replace_with_retry,
    run_subprocess,
)
from .face_detector import track_video_faces_yunet
from .generate_assets import ensure_default_assets
from .global_library import (
    audit_overlay_safety,
    audit_used_assets_for_risk,
    resolve_ambient_path,
    resolve_music_path,
    resolve_overlay_path,
    resolve_sfx_path,
)
from .media_analyzer import probe_media_item
from .schemas import EditBlueprint, MediaItem, ProjectManifest, TranscriptSegment
from .visual_qa import audit_rendered_video_frames, build_dense_storyboard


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


def _build_music_dropout_expr(dropouts: list[Any]) -> str:
    """Build frame-evaluated FFmpeg volume multiplier expression for `MusicDropout` windows."""
    if not dropouts:
        return ""
    terms: list[str] = []
    for d in sorted(dropouts, key=lambda x: float(x.timeline_at)):
        t0 = max(0.0, float(d.timeline_at))
        dur = max(0.05, float(d.duration))
        t1 = t0 + dur
        r = max(0.005, min(float(getattr(d, "ramp_sec", 0.03)), dur * 0.4))
        g = 10.0 ** (float(getattr(d, "attenuation_db", -36.0)) / 20.0)
        in_win = (
            f"if(lt(t\\,{t0 + r:.4f})\\,1-(1-{g:.6f})*((t-{t0:.4f})/{r:.4f})\\,"
            f"if(gt(t\\,{t1 - r:.4f})\\,{g:.6f}+(1-{g:.6f})*((t-{t1 - r:.4f})/{r:.4f})\\,{g:.6f}))"
        )
        terms.append(f"if(between(t\\,{t0:.4f}\\,{t1:.4f})\\,{in_win}\\,1)")
    return "*".join(terms)


def _measure_loudnorm_pass1(
    inputs: list[str],
    audio_steps: list[str],
    audio_mix_labels: list[str],
    project_dir: Path,
    cfg: EditorConfig,
    *,
    target_i: float,
    target_tp: float,
    target_lra: float,
) -> str:
    """
    Run Pass-1 EBU R128 loudnorm measurement on the mixed audio graph and return
    a 2-pass linear loudnorm filter string, falling back cleanly to `anull` when
    Pass-1 `input_i` is non-finite (`-inf`/`NaN`) or single-pass `loudnorm` if unavailable.
    """
    ff = cfg.ffmpeg_bin
    if not ff:
        return f"loudnorm=I={target_i}:TP={target_tp}:LRA={target_lra}"

    pass1_steps = list(audio_steps)
    if len(audio_mix_labels) > 1:
        pass1_steps.append(
            f"{''.join(audio_mix_labels)}amix=inputs={len(audio_mix_labels)}:duration=first:dropout_transition=0:normalize=0[a_pre_ln]"
        )
        ln_in = "[a_pre_ln]"
    else:
        ln_in = audio_mix_labels[0]
    pass1_steps.append(f"{ln_in}loudnorm=I={target_i}:TP={target_tp}:LRA={target_lra}:print_format=json[a_ln_p1]")

    p1_script = project_dir / "temp" / "audio_pass1.fcs"
    p1_script.write_text(";\n".join(pass1_steps) + "\n", encoding="utf-8")
    fcs_flag = _ffmpeg_filter_complex_file_flag(cfg)
    cmd = [
        str(ff),
        "-y",
        *inputs,
        fcs_flag,
        p1_script.relative_to(project_dir).as_posix(),
        "-vn",
        "-map",
        "[a_ln_p1]",
        "-f",
        "null",
        "-",
    ]
    res = run_subprocess(cmd, cwd=project_dir, timeout_sec=300, cfg=cfg)
    txt = (res.stderr or "") + "\n" + (res.stdout or "")
    matches = re.findall(r"\{[^{}]*\"input_i\"[^{}]*\}", txt, flags=re.DOTALL)
    if not matches:
        return f"loudnorm=I={target_i}:TP={target_tp}:LRA={target_lra}"
    try:
        stats = json.loads(matches[-1])
        in_i = float(stats.get("input_i", "-inf"))
        in_tp = float(stats.get("input_tp", "-inf"))
        in_lra = float(stats.get("input_lra", "0"))
        in_th = float(stats.get("input_thresh", "-inf"))
        offset = float(stats.get("target_offset", "0"))
    except Exception:
        return f"loudnorm=I={target_i}:TP={target_tp}:LRA={target_lra}"

    vals = (in_i, in_tp, in_lra, in_th, offset)
    if not all(math.isfinite(v) for v in vals) or in_i <= -70.0:
        return "anull"
    return (
        f"loudnorm=I={target_i}:TP={target_tp}:LRA={target_lra}:"
        f"measured_I={in_i:.2f}:measured_TP={in_tp:.2f}:measured_LRA={in_lra:.2f}:"
        f"measured_thresh={in_th:.2f}:offset={offset:.2f}:linear=true"
    )


def _apply_blueprint_effects_to_video(
    in_mp4: Path,
    out_mp4: Path,
    blueprint: EditBlueprint,
    project_dir: Path,
    cfg: EditorConfig,
    total_dur: float,
) -> tuple[Path, list[dict[str, Any]]]:
    """
    Splice `blueprint.effects` onto `in_mp4` BEFORE burning captions or splitting captionless 5fps.
    Preserves exact `[0:a]` audio stream and `(width, height, fps)` parity.
    """
    from .effects_engine import render_catalog_effect
    from .workflow_gates import schedule_effects_by_track

    ff = cfg.ffmpeg_bin
    fp = cfg.ffprobe_bin
    if not ff or not blueprint.effects:
        return in_mp4, []

    actual_dur = total_dur
    if fp and in_mp4.is_file():
        pr = run_subprocess(
            [str(fp), "-v", "quiet", "-print_format", "json", "-show_streams", str(in_mp4)],
            timeout_sec=20,
            cfg=cfg,
        )
        strms = json.loads(pr.stdout or "{}").get("streams", [])
        v_durs = [float(s.get("duration") or 0.0) for s in strms if s.get("codec_type") == "video"]
        if v_durs and v_durs[0] > 0.1:
            actual_dur = v_durs[0]

    fx_dir = project_dir / "temp" / "fx_splice"
    if fx_dir.exists():
        shutil.rmtree(fx_dir, ignore_errors=True)
    fx_dir.mkdir(parents=True, exist_ok=True)

    facts_p = project_dir / "01_input" / "facts.json"
    facts_arg = facts_p if facts_p.is_file() else None

    grade_windows, accent_windows = schedule_effects_by_track(
        blueprint.effects,
        blueprint,
        actual_dur,
        use_tracks=bool(getattr(cfg, "p0_effects_tracks", True)),
    )
    if not grade_windows and not accent_windows:
        return in_mp4, []

    def _run_splice_pass(
        pass_in: Path,
        pass_out: Path,
        pass_windows: list[tuple[float, float, Any]],
        pass_dir: Path,
        track_label: str,
    ) -> list[dict[str, Any]]:
        pass_dir.mkdir(parents=True, exist_ok=True)
        segments_v: list[Path] = []
        pass_log: list[dict[str, Any]] = []
        cursor = 0.0
        seg_idx = 0

        def _extract_plain(s0: float, s1: float, dst: Path) -> None:
            dur_s = max(0.04, s1 - s0)
            res = run_subprocess(
                [
                    str(ff),
                    "-y",
                    "-ss",
                    f"{s0:.4f}",
                    "-t",
                    f"{dur_s:.4f}",
                    "-i",
                    str(pass_in),
                    "-an",
                    "-vf",
                    f"scale={blueprint.width}:{blueprint.height},fps={blueprint.fps},setsar=1,format=yuv420p",
                    "-c:v",
                    "libx264",
                    "-preset",
                    "ultrafast",
                    "-crf",
                    "16",
                    "-pix_fmt",
                    "yuv420p",
                    str(dst),
                ],
                timeout_sec=180,
                cfg=cfg,
            )
            if res.returncode != 0 or not dst.is_file():
                raise RuntimeError(f"Effect gap slice failed [{s0:.2f}..{s1:.2f}]: {res.stderr[-250:]}")

        for t0, t1, ec in pass_windows:
            if (t0 - cursor) >= 0.04:
                gap_p = pass_dir / f"seg_{seg_idx:03d}_gap.mp4"
                _extract_plain(cursor, t0, gap_p)
                segments_v.append(gap_p)
                seg_idx += 1

            raw_sub = pass_dir / f"seg_{seg_idx:03d}_in.mp4"
            fx_sub = pass_dir / f"seg_{seg_idx:03d}_fx.mp4"
            fx_norm = pass_dir / f"seg_{seg_idx:03d}_fx_norm.mp4"
            dur_fx = max(0.15, t1 - t0)
            res_in = run_subprocess(
                [
                    str(ff),
                    "-y",
                    "-ss",
                    f"{t0:.4f}",
                    "-t",
                    f"{dur_fx:.4f}",
                    "-i",
                    str(pass_in),
                    "-vf",
                    f"scale={blueprint.width}:{blueprint.height},fps={blueprint.fps},setsar=1,format=yuv420p",
                    "-c:v",
                    "libx264",
                    "-preset",
                    "ultrafast",
                    "-crf",
                    "16",
                    "-pix_fmt",
                    "yuv420p",
                    "-c:a",
                    "aac",
                    "-ar",
                    "48000",
                    "-ac",
                    "2",
                    str(raw_sub),
                ],
                timeout_sec=180,
                cfg=cfg,
            )
            if res_in.returncode != 0 or not raw_sub.is_file():
                raise RuntimeError(f"Effect input slice failed for '{ec.effect_name}': {res_in.stderr[-250:]}")

            eff_params = dict(ec.parameters or {})
            if (ec.anchor_word or "").strip() and "word" not in eff_params:
                eff_params["word"] = ec.anchor_word.strip()

            try:
                fx_res = render_catalog_effect(
                    ec.effect_name,
                    raw_sub,
                    fx_sub,
                    cfg,
                    params=eff_params,
                    facts_json=facts_arg,
                    width=blueprint.width,
                    height=blueprint.height,
                    fps=blueprint.fps,
                    duration_sec=dur_fx,
                )
            except ValueError as exc:
                raise ValueError(f"RENDER_BLOCKED: {exc}") from exc

            if not fx_sub.is_file():
                raise RuntimeError(f"Catalog effect '{ec.effect_name}' produced no output MP4.")

            res_norm = run_subprocess(
                [
                    str(ff),
                    "-y",
                    "-i",
                    str(fx_sub),
                    "-an",
                    "-vf",
                    f"scale={blueprint.width}:{blueprint.height},fps={blueprint.fps},setsar=1,format=yuv420p",
                    "-t",
                    f"{dur_fx:.4f}",
                    "-c:v",
                    "libx264",
                    "-preset",
                    "ultrafast",
                    "-crf",
                    "16",
                    "-pix_fmt",
                    "yuv420p",
                    str(fx_norm),
                ],
                timeout_sec=180,
                cfg=cfg,
            )
            if res_norm.returncode != 0 or not fx_norm.is_file():
                raise RuntimeError(f"Effect normalization failed for '{ec.effect_name}': {res_norm.stderr[-250:]}")
            segments_v.append(fx_norm)
            pass_log.append(
                {
                    "effect_name": ec.effect_name,
                    "track": track_label,
                    "timeline_at": t0,
                    "duration": round(dur_fx, 3),
                    "anchor_word": ec.anchor_word,
                    "tier": fx_res.get("tier"),
                }
            )
            cursor = t1
            seg_idx += 1

        if (actual_dur - cursor) >= 0.04:
            tail_p = pass_dir / f"seg_{seg_idx:03d}_tail.mp4"
            _extract_plain(cursor, actual_dur, tail_p)
            segments_v.append(tail_p)

        concat_list = pass_dir / "fx_concat.txt"
        concat_list.write_text(
            "\n".join(f"file '{p.relative_to(pass_dir).as_posix()}'" for p in segments_v),
            encoding="utf-8",
        )
        tmp_out = pass_out.with_name(f"{pass_out.stem}.tmp.mp4")
        mux_res = run_subprocess(
            [
                str(ff),
                "-y",
                "-protocol_whitelist",
                "file,pipe",
                "-f",
                "concat",
                "-safe",
                "0",
                "-i",
                str(concat_list),
                "-i",
                str(pass_in),
                "-map",
                "0:v:0",
                "-map",
                "1:a:0?",
                "-c:v",
                "copy",
                "-c:a",
                "copy",
                "-shortest",
                str(tmp_out),
            ],
            timeout_sec=300,
            cfg=cfg,
        )
        if mux_res.returncode != 0 or not tmp_out.is_file():
            tmp_out.unlink(missing_ok=True)
            raise RuntimeError(f"Effect concat+mux failed: {mux_res.stderr[-250:]}")
        replace_with_retry(tmp_out, pass_out, retries=3, delay_sec=1.0)
        return pass_log

    applied_log: list[dict[str, Any]] = []
    cur_in = in_mp4
    if grade_windows:
        grade_out = out_mp4 if not accent_windows else (fx_dir / "graded_stage.mp4")
        applied_log.extend(_run_splice_pass(cur_in, grade_out, grade_windows, fx_dir / "pass_grade", "grade"))
        cur_in = grade_out
    if accent_windows:
        applied_log.extend(_run_splice_pass(cur_in, out_mp4, accent_windows, fx_dir / "pass_accent", "accent"))
    return out_mp4, applied_log


def _color_norm_filter(item: MediaItem, has_zscale: bool) -> str:
    if not item.is_hdr:
        return "format=yuv420p"
    if has_zscale:
        return "zscale=t=linear:npl=100,format=gbrpf32le,zscale=p=bt709,tonemap=tonemap=hable:desat=0,zscale=t=bt709:m=bt709:r=tv,format=yuv420p"
    return "colorspace=bt709:iall=bt2020:fast=1,format=yuv420p"


def _aspect_filter(
    width: int,
    height: int,
    mode: str,
    face_cx: float = 0.5,
    face_cy: float = 0.4,
) -> str:
    if mode == "fit_blur_pad":
        return (
            f"split=2[bg][fg];"
            f"[bg]scale={width}:{height}:force_original_aspect_ratio=increase,crop={width}:{height},boxblur=20:5[blurred];"
            f"[fg]scale={width}:{height}:force_original_aspect_ratio=decrease[scaled];"
            f"[blurred][scaled]overlay=(W-w)/2:(H-h)/2,setsar=1"
        )
    if mode == "face_focus":
        cx = max(0.15, min(0.85, float(face_cx)))
        cy = max(0.15, min(0.80, float(face_cy)))
        return (
            f"scale={width}:{height}:force_original_aspect_ratio=increase,"
            f"crop={width}:{height}:"
            f"x='max(0,min(iw-{width},round(iw*{cx:.3f}-{width}/2)))':"
            f"y='max(0,min(ih-{height},round(ih*{cy:.3f}-{height}/2)))',"
            f"setsar=1"
        )
    return f"scale={width}:{height}:force_original_aspect_ratio=increase,crop={width}:{height},setsar=1"


def _ffmpeg_has_zscale(cfg: EditorConfig) -> bool:
    ff = cfg.ffmpeg_bin
    if not ff:
        return False
    res = run_subprocess([str(ff), "-hide_banner", "-filters"], timeout_sec=15, cfg=cfg)
    txt = res.stdout + res.stderr
    return ("zscale" in txt) and ("tonemap" in txt)


def _ffmpeg_filter_complex_file_flag(cfg: EditorConfig) -> str:
    """Use FFmpeg 8+/9+ '-/filter_complex' syntax when '-filter_complex_script' is deprecated/removed."""
    ff = cfg.ffmpeg_bin
    if not ff:
        return "-/filter_complex"
    res = run_subprocess([str(ff), "-hide_banner", "-h", "long"], timeout_sec=15, cfg=cfg)
    txt = res.stdout + res.stderr
    return "-filter_complex_script" if "-filter_complex_script" in txt else "-/filter_complex"


def _probe_has_audio(media_path: Path, cfg: EditorConfig) -> bool:
    """Verify via ffprobe whether `media_path` actually contains an audio stream."""
    fp = cfg.ffprobe_bin
    if not fp or not media_path.exists():
        return False
    res = run_subprocess(
        [str(fp), "-v", "quiet", "-select_streams", "a", "-show_entries", "stream=index", "-of", "csv=p=0", str(media_path)],
        timeout_sec=15,
        cfg=cfg,
    )
    return bool((res.stdout or "").strip())


TRANSITION_XFADE_MAP: dict[str, str] = {
    "cut": "none (hard cut)",
    "blur_through": "hblur",
    "flash_white": "fadewhite",
    "zoom_in": "zoomin",
    "dissolve": "dissolve",
    "wipe_clean": "wipeleft",
    "glow_burst": "fade",
    "light_leak": "fade",
    "glitch": "pixelize",
    "whip": "slideleft",
    "crossfade": "fade",
}


def get_transition_xfade_name(preset: str, wipe_dir: str = "left") -> str:
    """Return the exact FFmpeg xfade transition name used for a given blueprint transition preset."""
    if preset == "wipe_clean":
        return "wiperight" if wipe_dir == "right" else "wipeleft"
    return TRANSITION_XFADE_MAP.get(preset, "fade")


NO_CROSSFADE_OVERLAY_PRESETS: frozenset[str] = frozenset({"light_leak", "glow_burst", "flash_white"})


def _compute_cut_handles_and_overlaps(
    blueprint: EditBlueprint,
    manifest: ProjectManifest,
) -> tuple[list[float], list[float], list[float], list[float]]:
    """
    Compute per-cut normalized (pre_handle, post_handle), xfade boundary overlap (0.12-0.20s),
    and net timeline overlap after subtracting borrowed handle frames.
    Phase 2: `light_leak`, `glow_burst`, and `flash_white` NEVER use video crossfade underneath
    (hard cut hidden under peak overlay); xfade is reserved strictly for B-roll boundaries.
    """
    n = len(blueprint.cuts)
    index = manifest.by_id()
    cut_durs = [(c.source_end - c.source_start) / max(0.01, c.speed) for c in blueprint.cuts]
    xf_overlaps = [0.0] * n
    pre_handles = [0.0] * n
    post_handles = [0.0] * n
    net_overlaps = [0.0] * n
    broll_bounds = [
        (float(b.timeline_start), float(b.timeline_start + b.duration)) for b in (blueprint.brolls or [])
    ]

    t_run = 0.0
    for i in range(n - 1):
        t_run += cut_durs[i]
        nxt = blueprint.cuts[i + 1]
        cur = blueprint.cuts[i]
        preset = getattr(nxt, "transition_preset", None) or nxt.transition_in
        if preset == "cut" or preset in NO_CROSSFADE_OVERLAY_PRESETS:
            continue
        is_broll_boundary = (cur.clip_id != nxt.clip_id) or any(
            abs(bs - t_run) <= 0.40 or abs(be - t_run) <= 0.40 or (bs - 0.10 <= t_run <= be + 0.10)
            for bs, be in broll_bounds
        )
        if not is_broll_boundary:
            continue
        min_adj = min(cut_durs[i], cut_durs[i + 1])
        if min_adj < 0.35:
            continue
        ov = round(min(0.20, max(0.12, min_adj * 0.25)), 3)
        if min_adj >= 0.72:
            ov = 0.16
        xf_overlaps[i] = ov

        # Borrow handle frames from source footage at boundary so neither shot loses content
        cur_item = index.get(cur.clip_id)
        cur_max_dur = float(cur_item.duration_sec or 0.0) if cur_item else 0.0
        want_post = (ov * 0.5) * cur.speed
        post_h = min(want_post, max(0.0, cur_max_dur - cur.source_end)) if cur_max_dur > 0.0 else 0.0
        want_pre = (ov * 0.5) * nxt.speed
        pre_h = min(want_pre, max(0.0, nxt.source_start))

        post_handles[i] = round(post_h, 4)
        pre_handles[i + 1] = round(pre_h, 4)
        borrowed_out = (post_h / max(0.01, cur.speed)) + (pre_h / max(0.01, nxt.speed))
        net_overlaps[i] = round(max(0.0, ov - borrowed_out), 4)

    return pre_handles, post_handles, xf_overlaps, net_overlaps


def normalize_selected_subclips(
    blueprint: EditBlueprint,
    manifest: ProjectManifest,
    project_dir: Path,
    cfg: EditorConfig,
    *,
    norm_subdir: str = "norm",
    preset: str = "veryfast",
    crf: int = 19,
    pre_handles: list[float] | None = None,
    post_handles: list[float] | None = None,
) -> tuple[list[Path], dict[int, Path]]:
    """Lazy normalization: process ONLY the exact blueprint cuts & B-roll intervals."""
    ff = cfg.ffmpeg_bin
    if not ff:
        raise RuntimeError("FFmpeg binary missing; run preflight or setup.ps1 first.")

    norm_dir = project_dir / "temp" / norm_subdir
    norm_dir.mkdir(parents=True, exist_ok=True)
    has_zscale = _ffmpeg_has_zscale(cfg)
    index = manifest.by_id()

    cut_paths: list[Path] = []
    for idx, cut in enumerate(blueprint.cuts):
        item = index[cut.clip_id]
        src = project_dir / item.relative_path
        out = norm_dir / f"cut_{idx:03d}.mp4"
        tmp = out.with_name(f"{out.stem}.tmp.mp4")
        meta_file = norm_dir / f"cut_{idx:03d}.json"
        pre_h = float(pre_handles[idx]) if pre_handles and idx < len(pre_handles) else 0.0
        post_h = float(post_handles[idx]) if post_handles and idx < len(post_handles) else 0.0
        eff_s0 = max(0.0, cut.source_start - pre_h)
        eff_s1 = cut.source_end + post_h
        eff_preset = getattr(cut, "transition_preset", None) or cut.transition_in
        cut_sig = json.dumps(
            {
                "clip_id": cut.clip_id,
                "s0": round(eff_s0, 3),
                "s1": round(eff_s1, 3),
                "speed": round(cut.speed, 3),
                "crop": cut.crop_mode,
                "zoom": cut.zoom_punch,
                "grade": cut.cam_grade,
                "tr": eff_preset,
                "w": blueprint.width,
                "h": blueprint.height,
                "fps": blueprint.fps,
                "crf": crf,
                "has_audio": item.has_audio,
            },
            sort_keys=True,
        )
        if out.exists() and out.stat().st_size > 10000 and meta_file.exists() and meta_file.read_text(encoding="utf-8") == cut_sig:
            cut_paths.append(out)
            continue
        dur = eff_s1 - eff_s0
        out_dur = max(0.1, dur / cut.speed)

        color_f = _color_norm_filter(item, has_zscale)
        crop_f = _aspect_filter(
            blueprint.width,
            blueprint.height,
            cut.crop_mode,
            face_cx=item.face_center_x,
            face_cy=item.face_center_y,
        )
        zoom_f = ""
        if cut.zoom_punch == "punch_in":
            # Cubic ease-out 116% punch-in (>= 1.15x visible punch, avoids robotic linear keyframe ramps)
            zoom_f = (
                f",scale=w='max({blueprint.width},trunc({blueprint.width}*(1+0.16*(1-pow(1-min(1,t/0.22),3)))/2)*2)'"
                f":h='max({blueprint.height},trunc({blueprint.height}*(1+0.16*(1-pow(1-min(1,t/0.22),3)))/2)*2)':eval=frame"
                f",crop={blueprint.width}:{blueprint.height}"
            )
        elif cut.zoom_punch == "smooth_push":
            # Quadratic ease-out push across the cut duration
            zoom_f = (
                f",scale=w='max({blueprint.width},trunc({blueprint.width}*(1+0.13*(1-pow(1-min(1,t/{out_dur:.3f}),2)))/2)*2)'"
                f":h='max({blueprint.height},trunc({blueprint.height}*(1+0.13*(1-pow(1-min(1,t/{out_dur:.3f}),2)))/2)*2)':eval=frame"
                f",crop={blueprint.width}:{blueprint.height}"
            )
        elif cut.zoom_punch == "pull_back":
            # Cubic ease-out 115% -> 100.5% pull-back
            zoom_f = (
                f",scale=w='max({blueprint.width},trunc({blueprint.width}*(1.15-0.145*(1-pow(1-min(1,t/0.55),3)))/2)*2)'"
                f":h='max({blueprint.height},trunc({blueprint.height}*(1.15-0.145*(1-pow(1-min(1,t/0.55),3)))/2)*2)':eval=frame"
                f",crop={blueprint.width}:{blueprint.height}"
            )
        elif cut.zoom_punch == "handheld_drift":
            zoom_f = (
                f",scale=trunc({blueprint.width}*1.06/2)*2:trunc({blueprint.height}*1.06/2)*2"
                f",crop={blueprint.width}:{blueprint.height}:x='(iw-ow)/2+(iw-ow)*0.28*sin(t*1.6)':y='(ih-oh)/2+(ih-oh)*0.22*cos(t*1.2)'"
            )
        elif cut.zoom_punch == "screen_zoom":
            from .screen_zoom import build_screen_zoom_expr

            cx = int(cut.zoom_cx) if getattr(cut, "zoom_cx", None) is not None else blueprint.width // 2
            cy = int(cut.zoom_cy) if getattr(cut, "zoom_cy", None) is not None else blueprint.height // 2
            zoom_f = "," + build_screen_zoom_expr(
                cx,
                cy,
                zoom=1.5,
                enter_sec=0.35,
                width=blueprint.width,
                height=blueprint.height,
            )
        elif cut.jump_zoom == "alt_112" or (
            cut.jump_zoom == "auto" and idx > 0 and blueprint.cuts[idx - 1].clip_id == cut.clip_id and idx % 2 == 1
        ):
            zoom_f = (
                f",scale=trunc({blueprint.width}*1.12/2)*2:trunc({blueprint.height}*1.12/2)*2"
                f",crop={blueprint.width}:{blueprint.height}"
            )
        if zoom_f:
            zoom_f += ",setsar=1"

        grade_f = ""
        if cut.cam_grade == "clean_creator":
            grade_f = ",unsharp=5:5:0.45:3:3:0.0,eq=contrast=1.08:saturation=1.10:brightness=0.015,vignette=angle=PI/6"
        elif cut.cam_grade == "moody_contrast":
            grade_f = ",unsharp=5:5:0.55:3:3:0.0,eq=contrast=1.14:saturation=0.96,vignette=angle=PI/4.5"
        elif cut.cam_grade == "warm_film":
            grade_f = ",unsharp=5:5:0.50:3:3:0.0,eq=contrast=1.10:saturation=1.14:gamma=1.03,colorbalance=rs=0.045:gs=0.01:bs=-0.04,vignette=angle=PI/5.5"
        elif cut.cam_grade == "cool_editorial":
            grade_f = ",unsharp=5:5:0.45:3:3:0.0,eq=contrast=1.08:saturation=0.98,colorbalance=rs=-0.03:gs=0.0:bs=0.04,vignette=angle=PI/5"
        elif cut.cam_grade == "desaturated_film":
            grade_f = ",unsharp=5:5:0.40:3:3:0.0,eq=contrast=1.10:saturation=0.80,vignette=angle=PI/4.8"

        trans_f = ""
        if eff_preset == "whip":
            trans_f = (
                f",scale=w='max({blueprint.width},trunc({blueprint.width}*(1+0.12*max(0,1-t/0.16))/2)*2)'"
                f":h='max({blueprint.height},trunc({blueprint.height}*(1+0.12*max(0,1-t/0.16))/2)*2)':eval=frame"
                f",crop={blueprint.width}:{blueprint.height}:x='(iw-ow)*max(0,1-t/0.16)':y='(ih-oh)/2'"
                f",avgblur=sizeX=26:enable='lt(t,0.14)',eq=brightness=0.14:enable='lt(t,0.09)'"
            )
        elif eff_preset == "glitch":
            trans_f = ",eq=contrast=1.65:saturation=1.40:brightness=0.14:enable='lt(t,0.12)'"
        elif eff_preset == "blur_through":
            trans_f = ",gblur=sigma=8:enable='lt(t,0.16)'"
        elif eff_preset == "glow_burst":
            # Handled cleanly in final composite via <=0.20s Gaussian screen-blend (no curves clipping or halos)
            trans_f = ""
        elif eff_preset == "crossfade":
            trans_f = ",fade=t=in:st=0:d=0.16"

        speed_v = f"setpts=(PTS-STARTPTS)/{cut.speed:.3f}," if abs(cut.speed - 1.0) > 0.01 else "setpts=PTS-STARTPTS,"
        v_filter = f"{speed_v}{crop_f}{zoom_f}{grade_f}{trans_f},{color_f},setsar=1,fps={blueprint.fps}"

        cmd = [
            str(ff),
            "-y",
            "-protocol_whitelist",
            "file,pipe",
            "-ss",
            f"{eff_s0:.3f}",
            "-t",
            f"{dur:.3f}",
            "-i",
            str(src.relative_to(project_dir).as_posix()),
            "-vf",
            v_filter,
        ]
        src_has_audio = item.has_audio or _probe_has_audio(src, cfg)
        if src_has_audio:
            atempo = f"atempo={cut.speed:.3f}," if abs(cut.speed - 1.0) > 0.01 else ""
            vocal_eq = "highpass=f=85,afftdn=nf=-25,equalizer=f=3200:t=q:w=1.5:g=2.2,equalizer=f=6800:t=q:w=2.0:g=-2.5,acompressor=threshold=-18dB:ratio=2.2,"
            cmd.extend(["-af", f"{atempo}{vocal_eq}aresample=48000", "-c:a", "aac", "-b:a", "192k"])
        else:
            # Generate silent stereo track matching video segment so concatenation never breaks.
            cmd.extend(["-f", "lavfi", "-t", f"{dur / cut.speed:.3f}", "-i", "anullsrc=r=48000:cl=stereo"])
            cmd = [
                str(ff),
                "-y",
                "-protocol_whitelist",
                "file,pipe",
                "-ss",
                f"{eff_s0:.3f}",
                "-t",
                f"{dur:.3f}",
                "-i",
                str(src.relative_to(project_dir).as_posix()),
                "-f",
                "lavfi",
                "-t",
                f"{dur / cut.speed:.3f}",
                "-i",
                "anullsrc=r=48000:cl=stereo",
                "-map",
                "0:v:0",
                "-map",
                "1:a:0",
                "-vf",
                v_filter,
                "-c:a",
                "aac",
                "-b:a",
                "192k",
            ]
        cmd.extend(["-c:v", "libx264", "-preset", preset, "-crf", str(crf), "-pix_fmt", "yuv420p", str(tmp.relative_to(project_dir).as_posix())])
        res = run_subprocess(cmd, cwd=project_dir, timeout_sec=180, cfg=cfg)
        if res.returncode != 0:
            tmp.unlink(missing_ok=True)
            raise RuntimeError(f"Failed normalizing cut {idx} ({item.display_label()}): {res.stderr[-250:]}")
        os.replace(tmp, out)
        meta_file.write_text(cut_sig, encoding="utf-8")
        cut_paths.append(out)

    broll_paths: dict[int, Path] = {}
    for idx, broll in enumerate(blueprint.brolls):
        item = index[broll.clip_id]
        src = project_dir / item.relative_path
        out = norm_dir / f"broll_{idx:03d}.mp4"
        tmp = out.with_name(f"{out.stem}.tmp.mp4")
        from .local_vision import depth_model_ready, render_parallax_25d_opencv

        b_meta = norm_dir / f"broll_{idx:03d}.json"
        use_depth_parallax = (
            broll.placement == "parallax_25d"
            and item.media_kind == "image"
            and depth_model_ready(cfg)
        )
        b_sig = json.dumps(
            {
                "clip_id": broll.clip_id,
                "s0": round(broll.source_start, 3),
                "dur": round(broll.duration, 3),
                "speed": round(broll.speed, 3),
                "place": broll.placement,
                "usage_mode": broll.usage_mode,
                "max_opacity": round(float(getattr(broll, "max_opacity", 1.0)), 3),
                "w": blueprint.width,
                "h": blueprint.height,
                "fps": blueprint.fps,
                "crf": crf,
                "has_audio": item.has_audio,
                "depth_25d": use_depth_parallax,
            },
            sort_keys=True,
        )
        if out.exists() and out.stat().st_size > 10000 and b_meta.exists() and b_meta.read_text(encoding="utf-8") == b_sig:
            broll_paths[idx] = out
            continue

        if use_depth_parallax:
            p_res = render_parallax_25d_opencv(
                src,
                out,
                duration_sec=broll.duration,
                width=blueprint.width,
                height=blueprint.height,
                fps=blueprint.fps,
                cfg=cfg,
                motion_scale=max(1.12, float(getattr(item, "still_motion_scale", 0.0) or 0.0)),
            )
            if p_res.get("ok") and out.exists():
                b_meta.write_text(b_sig, encoding="utf-8")
                broll_paths[idx] = out
                continue

        color_f = _color_norm_filter(item, has_zscale)
        eff_mode = broll.usage_mode if broll.usage_mode != "auto" else broll.placement
        brand_hex = "0x84CC16"
        brand_json = project_dir / "01_input" / "brand_kit" / "brand.json"
        if brand_json.is_file():
            try:
                bdata = json.loads(brand_json.read_text(encoding="utf-8"))
                acc = str(bdata.get("accent_color") or bdata.get("primary_color") or "").strip()
                if re.match(r"^#[0-9A-Fa-f]{6}$", acc):
                    brand_hex = "0x" + acc[1:].upper()
            except (OSError, json.JSONDecodeError, ValueError):
                pass  # brand.json unreadable; keep default brand hex

        if eff_mode == "framed_landscape":
            w, h = blueprint.width, blueprint.height
            band_y0 = int(round(h * (285.0 / 1920.0)))
            band_y1 = int(round(h * (1330.0 / 1920.0)))
            band_h = max(120, band_y1 - band_y0)
            src_w = max(1, int(item.width or w))
            src_h = max(1, int(item.height or int(w * 9 / 16)))
            fg_w = min(w, src_w)  # NEVER upscale above 1.0x
            fg_h = max(2, int(round(src_h * (fg_w / float(src_w)))) // 2 * 2)
            if fg_h > band_h:
                scale_h = band_h / float(fg_h)
                fg_h = (band_h // 2) * 2
                fg_w = max(2, int(round(fg_w * scale_h)) // 2 * 2)
            scale_factor = round(fg_w / float(src_w), 4)
            pos_x = max(0, (w - fg_w) // 2)
            pos_y = band_y0 + max(0, (band_h - fg_h) // 2)
            border = 4
            r_px = 22
            speed_v = f"setpts=(PTS-STARTPTS)/{broll.speed:.3f}," if abs(broll.speed - 1.0) > 0.01 else "setpts=PTS-STARTPTS,"
            src_rel = str(src.relative_to(project_dir).as_posix())
            if item.media_kind == "image":
                media_in_args = ["-loop", "1", "-framerate", str(blueprint.fps), "-i", src_rel]
            else:
                media_in_args = [
                    "-stream_loop",
                    "-1",
                    "-ss",
                    f"{broll.source_start:.3f}",
                    "-t",
                    f"{broll.duration * broll.speed:.3f}",
                    "-i",
                    src_rel,
                ]
            fc = (
                f"[0:v]{speed_v}{color_f},fps={blueprint.fps},split=2[bg_src][fg_src];"
                f"[bg_src]scale={w}:{h}:force_original_aspect_ratio=increase,crop={w}:{h},"
                f"boxblur=28:4,eq=brightness=-0.28:saturation=0.85[bg];"
                f"[fg_src]scale={fg_w}:{fg_h}:flags=lanczos,setsar=1,format=yuva420p,"
                f"geq=lum='lum(X,Y)':cb='cb(X,Y)':cr='cr(X,Y)':a="
                f"'if(gt(abs(X-W/2),W/2-{r_px})*gt(abs(Y-H/2),H/2-{r_px}),"
                f"if(lte(hypot(abs(X-W/2)-(W/2-{r_px}),abs(Y-H/2)-(H/2-{r_px})),{r_px}),255,0),255)'[fg_round];"
                f"[bg]drawbox=x={max(0, pos_x - border)}:y={max(0, pos_y - border)}:"
                f"w={fg_w + 2 * border}:h={fg_h + 2 * border}:color={brand_hex}@0.92:t={border}[bg_box];"
                f"[bg_box][fg_round]overlay={pos_x}:{pos_y}:format=auto,format=yuv420p[vout]"
            )
            cmd = [
                str(ff),
                "-y",
                "-protocol_whitelist",
                "file,pipe",
                *media_in_args,
                "-an",
                "-filter_complex",
                fc,
                "-map",
                "[vout]",
                "-t",
                f"{broll.duration:.3f}",
                "-c:v",
                "libx264",
                "-preset",
                preset,
                "-crf",
                str(crf),
                "-pix_fmt",
                "yuv420p",
                str(tmp.relative_to(project_dir).as_posix()),
            ]
            res = run_subprocess(cmd, cwd=project_dir, timeout_sec=120, cfg=cfg)
            if res.returncode != 0:
                tmp.unlink(missing_ok=True)
                raise RuntimeError(f"Failed framed_landscape broll {idx} ({item.display_label()}): {res.stderr[-250:]}")
            replace_with_retry(tmp, out)
            b_meta_obj = json.loads(b_sig)
            b_meta_obj["fg_scale_factor"] = scale_factor
            b_meta_obj["usage_mode"] = "framed_landscape"
            b_meta.write_text(json.dumps(b_meta_obj, sort_keys=True), encoding="utf-8")
            broll_paths[idx] = out
            continue

        kb_f = ""
        if eff_mode in {"fullscreen", "parallax_25d", "screen_zoom"}:
            w, h = blueprint.width, blueprint.height
            crop_f = _aspect_filter(w, h, "center_fill")
            kb_f = ",eq=contrast=1.06:saturation=1.10,vignette=angle=PI/6"
        elif eff_mode == "split_top_graphic":
            top_h = max(120, int(round(blueprint.height * 0.45)) // 2 * 2)
            crop_f = _aspect_filter(blueprint.width, top_h, "center_fill")
        elif eff_mode in {"podcast_dual_cam", "dual_cam"}:
            half_w = (blueprint.width // 2) // 2 * 2
            crop_f = _aspect_filter(half_w, blueprint.height, "face_focus", face_cx=item.face_center_x, face_cy=item.face_center_y)
        elif eff_mode == "speaker_slide":
            left_w = (blueprint.width * 36 // 100) // 2 * 2
            slide_w = max(120, blueprint.width - left_w)
            crop_f = (
                f"scale={slide_w}:{blueprint.height}:force_original_aspect_ratio=decrease,"
                f"pad={slide_w}:{blueprint.height}:(ow-iw)/2:(oh-ih)/2:color=#0F172A,setsar=1"
            )
        elif eff_mode == "overlay_texture":
            w, h = blueprint.width, blueprint.height
            crop_f = _aspect_filter(w, h, "center_fill")
            op = min(0.40, float(getattr(broll, "max_opacity", 0.35)))
            kb_f = f",format=yuva420p,colorchannelmixer=aa={op:.2f}"
        elif eff_mode == "pip":
            max_w = int(blueprint.width * 0.50)
            max_h = int(blueprint.height * 0.28)
            crop_f = f"scale={max_w}:{max_h}:force_original_aspect_ratio=decrease,scale=trunc(iw/2)*2:trunc(ih/2)*2,setsar=1"
        else:
            w_frac = 0.50 if broll.placement in {"pip_top", "pip_graphic"} else 0.42
            max_w = int(blueprint.width * w_frac)
            max_h = int(blueprint.height * 0.16)
            crop_f = f"scale={max_w}:{max_h}:force_original_aspect_ratio=decrease,scale=trunc(iw/2)*2:trunc(ih/2)*2,setsar=1"
        speed_v = f"setpts=(PTS-STARTPTS)/{broll.speed:.3f}," if abs(broll.speed - 1.0) > 0.01 else "setpts=PTS-STARTPTS,"
        v_filter = f"{speed_v}{crop_f}{kb_f},{color_f},fps={blueprint.fps}"

        src_rel = str(src.relative_to(project_dir).as_posix())
        if item.media_kind == "image":
            media_in_args = ["-loop", "1", "-framerate", str(blueprint.fps), "-i", src_rel]
        elif item.media_kind == "gif":
            media_in_args = ["-ignore_loop", "0", "-i", src_rel]
        else:
            media_in_args = [
                "-stream_loop",
                "-1",
                "-ss",
                f"{broll.source_start:.3f}",
                "-t",
                f"{broll.duration * broll.speed:.3f}",
                "-i",
                src_rel,
            ]

        norm_b_dur = max(broll.duration, math.ceil(broll.duration * blueprint.fps) / max(1, blueprint.fps))
        cmd = [
            str(ff),
            "-y",
            "-protocol_whitelist",
            "file,pipe",
            *media_in_args,
            "-an",
            "-vf",
            v_filter,
            "-t",
            f"{norm_b_dur:.3f}",
            "-c:v",
            "libx264",
            "-preset",
            preset,
            "-crf",
            str(crf),
            "-pix_fmt",
            "yuv420p",
            str(tmp.relative_to(project_dir).as_posix()),
        ]
        res = run_subprocess(cmd, cwd=project_dir, timeout_sec=120, cfg=cfg)
        if res.returncode != 0:
            tmp.unlink(missing_ok=True)
            raise RuntimeError(f"Failed normalizing broll {idx} ({item.display_label()}): {res.stderr[-250:]}")
        os.replace(tmp, out)
        b_meta.write_text(b_sig, encoding="utf-8")
        broll_paths[idx] = out

    return cut_paths, broll_paths


def _ensure_remotion_bundle(cli_bin: Path, cfg: EditorConfig) -> str:
    """Cache Remotion Webpack bundle across cards/projects using source hash to avoid cold-bundling each card."""
    import hashlib

    src_dir = REMOTION_DIR / "src"
    hasher = hashlib.sha256()
    for p in sorted(src_dir.glob("*")):
        if p.is_file():
            hasher.update(p.name.encode("utf-8"))
            hasher.update(p.read_bytes())
    src_hash = hasher.hexdigest()[:12]
    bundle_dir = cfg.remotion_cache / f"bundle_{src_hash}"
    if (bundle_dir / "index.html").exists():
        return str(bundle_dir)
    bundle_dir.parent.mkdir(parents=True, exist_ok=True)
    res = run_subprocess(
        [str(cli_bin), "bundle", "src/index.ts", "--out-dir", str(bundle_dir)],
        cwd=REMOTION_DIR,
        timeout_sec=180,
        cfg=cfg,
    )
    if res.returncode == 0 and (bundle_dir / "index.html").exists():
        return str(bundle_dir)
    return "src/index.ts"


def _resolve_image_data_uris(paths: list[str], project_dir: Path) -> list[str]:
    """Convert small local project images to base64 data URIs so bundled Remotion loads them seamlessly."""
    import base64

    out: list[str] = []
    for raw in paths[:6]:
        p = Path(raw)
        if not p.is_absolute():
            p = project_dir / raw
        if not p.is_file():
            continue
        ext = p.suffix.lower().lstrip(".") or "png"
        if ext == "jpg":
            ext = "jpeg"
        b64 = base64.b64encode(p.read_bytes()).decode("ascii")
        out.append(f"data:image/{ext};base64,{b64}")
    return out


def render_remotion_cards(
    blueprint: EditBlueprint,
    project_dir: Path,
    cfg: EditorConfig,
    *,
    remotion_available: bool = False,
    cards_subdir: str = "cards",
) -> dict[int, Path]:
    """Render transparent libvpx-vp9 WebM overlays via cached Remotion bundle if available, else Pillow VP9 cards."""
    if not blueprint.motion_cards:
        return {}
    cli_bin = REMOTION_DIR / "node_modules" / ".bin" / ("remotion.cmd" if os.name == "nt" else "remotion")
    if not remotion_available or not cli_bin.exists():
        try:
            from .motion_graphics import render_pillow_motion_cards

            return render_pillow_motion_cards(blueprint, project_dir, cfg, cards_subdir=cards_subdir)
        except Exception:
            return {}

    entry_target = _ensure_remotion_bundle(cli_bin, cfg)
    cards_dir = project_dir / "temp" / cards_subdir
    cards_dir.mkdir(parents=True, exist_ok=True)
    out_map: dict[int, Path] = {}

    for idx, card in enumerate(blueprint.motion_cards):
        out_webm = cards_dir / f"card_{idx:03d}.webm"
        tmp_webm = out_webm.with_name(f"{out_webm.stem}.tmp.webm")
        props_file = cards_dir / f"props_{idx:03d}.json"
        props_payload = json.dumps(
            {
                "renderer": "remotion",
                "template": card.template,
                "headline": card.headline,
                "subtext": card.subtext,
                "accentColor": card.accent_color,
                "width": blueprint.width,
                "height": blueprint.height,
                "durationInFrames": max(15, int(round(card.duration * blueprint.fps))),
                "fps": blueprint.fps,
                "yAnchor": card.y_anchor,
                "badgeText": card.badge_text,
                "wordTimings": [w.model_dump() for w in card.word_timings],
                "imageDataUris": _resolve_image_data_uris(card.image_paths, project_dir),
                "tiltDeg": card.tilt_deg,
                "watermarkZones": blueprint.watermark_zones,
            }
        )
        if out_webm.exists() and props_file.exists() and props_file.read_text(encoding="utf-8") == props_payload:
            out_map[idx] = out_webm
            continue
        props_file.write_text(props_payload, encoding="utf-8")
        browser_arg: list[str] = []
        try:
            from .stock_finder import _find_headless_browser

            local_browser = _find_headless_browser()
            if local_browser is not None:
                browser_arg = [f"--browser-executable={local_browser}"]
        except Exception:
            browser_arg = []

        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as _sock:
            _sock.bind(("127.0.0.1", 0))
            _rem_port = int(_sock.getsockname()[1])

        cmd = [
            str(cli_bin),
            "render",
            entry_target,
            "MotionCard",
            str(tmp_webm),
            f"--props={props_file}",
            "--codec=vp9",
            "--image-format=png",
            "--pixel-format=yuva420p",
            f"--concurrency={max(1, int(getattr(cfg, 'remotion_concurrency', 2) or 2))}",
            f"--port={_rem_port}",
            "--muted",
            *browser_arg,
        ]
        res = run_subprocess(cmd, cwd=REMOTION_DIR, timeout_sec=180, cfg=cfg)
        if res.returncode != 0 or not tmp_webm.exists():
            tmp_webm.unlink(missing_ok=True)
            with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as _sock2:
                _sock2.bind(("127.0.0.1", 0))
                _rem_port2 = int(_sock2.getsockname()[1])
            cmd = [a if not a.startswith("--port=") else f"--port={_rem_port2}" for a in cmd]
            res = run_subprocess(cmd, cwd=REMOTION_DIR, timeout_sec=180, cfg=cfg)
        if res.returncode == 0 and tmp_webm.exists():
            os.replace(tmp_webm, out_webm)
            out_map[idx] = out_webm
        else:
            tmp_webm.unlink(missing_ok=True)
            try:
                from .motion_graphics import render_pillow_motion_cards

                single_bp = blueprint.model_copy(update={"motion_cards": [card]})
                pil_map = render_pillow_motion_cards(
                    single_bp,
                    project_dir,
                    cfg,
                    cards_subdir=cards_subdir,
                    card_indices=[idx],
                )
                if idx in pil_map and pil_map[idx].exists():
                    out_map[idx] = pil_map[idx]
            except Exception:
                import logging
                logging.getLogger(__name__).warning('PIL keyword-pop fallback render failed', exc_info=True)
    return out_map


def _escape_drawtext(text: str) -> str:
    return (
        text.replace("\\", "\\\\")
        .replace(":", "\\:")
        .replace("'", "\u2019")
        .replace("%", "\\%")
        .replace(",", "\\,")
    )


def render_final_mp4(
    blueprint: EditBlueprint,
    manifest: ProjectManifest,
    segments: list[TranscriptSegment],
    project_dir: Path,
    cfg: EditorConfig,
    *,
    remotion_available: bool = False,
    fast_preview: bool = False,
    enforce_broll_gates: bool = False,
    client_delivery: bool = False,
    enforce_creative_gates: bool = False,
    autofill_anchors: bool = False,
    allow_unknown_license: bool = False,
    master_quality: bool = False,
    audio_mode: Literal["bake", "in_app", "both"] | None = None,
) -> dict:
    """Compile EditBlueprint deterministically to 04_output/final_ready.mp4 (or draft_preview.mp4) + verification metrics."""
    ff = cfg.ffmpeg_bin
    if not ff:
        raise RuntimeError("FFmpeg missing.")

    from .schemas import load_brand_kit
    from .stock_finder import verify_project_sources, write_license_ledger

    eff_audio_mode = str(audio_mode or getattr(blueprint, "audio_mode", None) or "bake").strip().lower()
    if eff_audio_mode not in {"bake", "in_app", "both"}:
        eff_audio_mode = "bake"
    if eff_audio_mode == "both":
        clean_res = render_final_mp4(
            blueprint.model_copy(update={"audio_mode": "in_app"}),
            manifest,
            segments,
            project_dir,
            cfg,
            remotion_available=remotion_available,
            fast_preview=fast_preview,
            enforce_broll_gates=enforce_broll_gates,
            client_delivery=client_delivery,
            enforce_creative_gates=enforce_creative_gates,
            autofill_anchors=autofill_anchors,
            allow_unknown_license=allow_unknown_license,
            master_quality=master_quality,
            audio_mode="in_app",
        )
        clean_out = Path(clean_res["output_mp4"])
        clean_dest = clean_out.with_name(f"{clean_out.stem}_clean_in_app.mp4")
        shutil.copy2(clean_out, clean_dest)

        baked_res = render_final_mp4(
            blueprint.model_copy(update={"audio_mode": "bake"}),
            manifest,
            segments,
            project_dir,
            cfg,
            remotion_available=remotion_available,
            fast_preview=fast_preview,
            enforce_broll_gates=False,
            client_delivery=client_delivery,
            enforce_creative_gates=enforce_creative_gates,
            autofill_anchors=False,
            allow_unknown_license=allow_unknown_license,
            master_quality=master_quality,
            audio_mode="bake",
        )
        baked_out = Path(baked_res["output_mp4"])
        baked_dest = baked_out.with_name(f"{baked_out.stem}_baked.mp4")
        shutil.copy2(baked_out, baked_dest)
        baked_res["audio_mode"] = "both"
        baked_res["output_mp4s"] = {"in_app": str(clean_dest), "bake": str(baked_dest)}
        return baked_res

    brand_kit = load_brand_kit(project_dir)
    if brand_kit.disclaimer_enabled and not (brand_kit.disclaimer_text or "").strip():
        raise ValueError(
            "RENDER_BLOCKED: DISCLAIMER_TEXT_EMPTY: brand.json sets disclaimer_enabled=true but disclaimer_text is empty."
        )

    gate_on = bool(getattr(cfg, "enforce_license_gate", False))
    eff_allow_unknown = bool(allow_unknown_license) or (not gate_on)

    manifest.by_id()
    blueprint.validate_against_manifest(manifest)
    src_check = verify_project_sources(project_dir, manifest, cfg)
    if gate_on and not src_check["ok"]:
        raise ValueError("RENDER_BLOCKED: " + "; ".join(src_check["errors"]))
    ledger_path, ledger_blockers = write_license_ledger(blueprint, manifest, project_dir, cfg)
    if gate_on and ledger_blockers:
        raise ValueError("RENDER_BLOCKED: " + "; ".join(ledger_blockers))
    if enforce_broll_gates:
        from .broll_sourcing import validate_broll_render_gates

        broll_violations = validate_broll_render_gates(blueprint, manifest, cfg=cfg)
        if broll_violations:
            raise ValueError("RENDER_BLOCKED: " + "; ".join(broll_violations))
    if client_delivery and gate_on:
        eff_allow_unknown = False
        risk_res = _call_with_target_format(
            audit_used_assets_for_risk,
            blueprint,
            manifest,
            project_dir,
            cfg,
            write_report=True,
            client_delivery=True,
            target_format=blueprint.target_format,
        )
        if risk_res.get("blocked"):
            bad = ", ".join(f"{a['role']}:{a['ref']}({a['license']})" for a in risk_res.get("unknown_assets", []))
            raise ValueError(f"RENDER_BLOCKED: CLIENT_DELIVERY_UNKNOWN_LICENSE: {bad}")
    default_assets = ensure_default_assets()

    is_landscape = blueprint.width > blueprint.height
    preview_w, preview_h = (960, 540) if is_landscape else (540, 960)
    render_bp = (
        blueprint.model_copy(update={"width": preview_w, "height": preview_h, "fps": 30})
        if fast_preview
        else blueprint
    )

    # Compute cut overlaps + borrowed handles early so word anchors resolve accurately
    pre_handles, post_handles, cut_overlaps, net_overlaps = _compute_cut_handles_and_overlaps(render_bp, manifest)
    cut_durs = [
        (c.source_end - c.source_start + pre_handles[idx] + post_handles[idx]) / c.speed
        for idx, c in enumerate(render_bp.cuts)
    ]
    light_leak_times: list[float] = []
    flash_white_times: list[float] = []
    glow_burst_times: list[float] = []
    running_t = 0.0
    preset_xfade_log: dict[str, str] = {}
    for c_idx, _cut in enumerate(render_bp.cuts):
        dur_c = cut_durs[c_idx]
        cur_p = getattr(_cut, "transition_preset", None) or _cut.transition_in
        if cur_p in NO_CROSSFADE_OVERLAY_PRESETS:
            preset_xfade_log[cur_p] = f"hard_cut+{cur_p}_peak_overlay"
        else:
            preset_xfade_log[cur_p] = get_transition_xfade_name(cur_p, getattr(_cut, "wipe_dir", "left"))
        ov = cut_overlaps[c_idx]
        cut_end_t = running_t + max(0.05, dur_c - ov)
        if c_idx < len(render_bp.cuts) - 1:
            next_cut = render_bp.cuts[c_idx + 1]
            nxt_p = getattr(next_cut, "transition_preset", None) or next_cut.transition_in
            if nxt_p == "light_leak":
                light_leak_times.append(cut_end_t)
            elif nxt_p == "flash_white":
                flash_white_times.append(cut_end_t)
            elif nxt_p == "glow_burst":
                glow_burst_times.append(cut_end_t)
        running_t = cut_end_t
    total_tl_dur = max(0.5, running_t)
    print(f"[Transitions] xfade mapping: {json.dumps(preset_xfade_log)}")

    render_bp, remapped_words, anchor_notes = resolve_blueprint_anchors(
        render_bp, segments, cut_overlaps=net_overlaps
    )
    if autofill_anchors and remapped_words:
        render_bp, af_notes = autofill_anchors_from_transcript(render_bp, remapped_words)
        anchor_notes.extend(af_notes)
        render_bp, remapped_words, af_re_notes = resolve_blueprint_anchors(
            render_bp, segments, cut_overlaps=net_overlaps
        )
        anchor_notes.extend(af_re_notes)
    # Prevent motion cards from bleeding into subsequent B-roll starts
    if render_bp.motion_cards and render_bp.brolls:
        b_starts = sorted(float(b.timeline_start) for b in render_bp.brolls)
        for mc in render_bp.motion_cards:
            mc_s = float(mc.timeline_start)
            mc_e = mc_s + float(mc.duration)
            for bs in b_starts:
                if mc_s < bs < mc_e:
                    shift = mc_e - (bs - 0.04)
                    if shift > 0.0 and (mc_s - shift) >= 0.0:
                        mc.timeline_start = round(mc_s - shift, 3)
                    else:
                        mc.duration = round(max(1.2, (bs - 0.04) - mc_s), 3)
                    break
    if remapped_words and (render_bp.caption_style == "phrase_box" or enforce_creative_gates):
        remapped_words = normalize_caption_casing(remapped_words)
    if remapped_words:
        from .planner import snap_layout_changes_to_phrases

        render_bp, snap_notes = snap_layout_changes_to_phrases(
            render_bp,
            remapped_words,
            words_per_chunk=(4 if render_bp.caption_style == "phrase_box" else 3),
        )
        anchor_notes.extend(snap_notes)
    if remapped_words and enforce_creative_gates:
        align_check = validate_caption_transcript_alignment(remapped_words, segments, render_bp.cuts)
        if not align_check.get("passed"):
            raise ValueError("RENDER_BLOCKED: CAPTION_WORD_ALIGNMENT: " + "; ".join(align_check.get("errors") or []))
    if remapped_words:
        atomic_write_text(project_dir / "02_index" / "timeline_words.txt", format_timeline_words(remapped_words))
    sync_warnings = check_blueprint_sync_warnings(render_bp, remapped_words, manifest)
    pre_spoken_errs = [w for w in sync_warnings if "PRE_SPOKEN_VISUAL" in w]
    if pre_spoken_errs:
        raise ValueError("RENDER_BLOCKED: " + "; ".join(pre_spoken_errs))
    for w_msg in sync_warnings:
        print(f"[WARN] {w_msg}")

    if enforce_creative_gates:
        from .planner import validate_creative_gates

        cg_res = validate_creative_gates(render_bp, manifest, project_dir, remapped_words, brand_kit=brand_kit)
        if not cg_res.get("passed"):
            raise ValueError("RENDER_BLOCKED: " + "; ".join(cg_res.get("errors") or []))

    if render_bp.use_light_leak and not light_leak_times and render_bp.brolls:
        light_leak_times.append(max(0.0, render_bp.brolls[0].timeline_start - 0.25))

    # Copy local fonts + OFL fonts from storage/fonts cleanly into project temp/fonts so relative fontsdir= works.
    fonts_rel_dir = project_dir / "temp" / "fonts"
    fonts_rel_dir.mkdir(parents=True, exist_ok=True)
    if "default_font" in default_assets and default_assets["default_font"].exists():
        shutil.copy2(default_assets["default_font"], fonts_rel_dir / "default_bold.ttf")
    storage_fonts = cfg.storage_root / "fonts"
    if storage_fonts.is_dir():
        for tf in storage_fonts.glob("*.ttf"):
            shutil.copy2(tf, fonts_rel_dir / tf.name)

    from .schemas import load_brand_kit

    brand_kit = load_brand_kit(project_dir)
    raw_faces_y = [
        float(it.face_center_y)
        for it in manifest.items
        if it.category == "raw" and it.face_center_y is not None and it.face_center_y > 0.0
    ]
    face_cy = raw_faces_y[0] if raw_faces_y else None

    # Copy used SFX/music locally into project temp/audio_assets so relative paths stay inside cwd.
    assets_tmp = project_dir / "temp" / "audio_assets"
    assets_tmp.mkdir(parents=True, exist_ok=True)

    if render_bp.brolls:
        from .planner import enforce_blueprint_broll_quality

        render_bp, _vq_audit = enforce_blueprint_broll_quality(render_bp, manifest, project_dir, remapped_words=remapped_words, cfg=cfg)
        for rep in _vq_audit.get("replacements") or []:
            if rep.get("new_clip_id"):
                anchor_notes.append(f"B-roll quality gate replaced '{rep['old_clip_id']}' -> '{rep['new_clip_id']}' ({'; '.join(rep.get('reasons') or [])})")

    cut_paths, broll_paths = normalize_selected_subclips(
        render_bp,
        manifest,
        project_dir,
        cfg,
        norm_subdir=("norm_preview" if fast_preview else "norm"),
        preset=("ultrafast" if fast_preview else ("slow" if master_quality else "veryfast")),
        crf=(26 if fast_preview else (18 if master_quality else 19)),
        pre_handles=pre_handles,
        post_handles=post_handles,
    )
    cards_bp = (
        render_bp.model_copy(update={"width": blueprint.width * 2 if blueprint.width < 800 else blueprint.width, "height": blueprint.height * 2 if blueprint.height < 1200 else blueprint.height})
        if fast_preview
        else render_bp
    )
    remotion_cards = render_remotion_cards(
        cards_bp,
        project_dir,
        cfg,
        remotion_available=False,
        cards_subdir="cards",
    )

    fs_windows: list[tuple[float, float]] | None = None
    if render_bp.captions_on_broll_only:
        fs_windows = [
            (b.timeline_start, b.timeline_start + b.duration)
            for b in render_bp.brolls
            if b.placement == "fullscreen"
        ]
    face_tracks_by_clip: dict[str, dict] = {}
    idx_items = manifest.by_id()
    for cid in sorted({c.clip_id for c in render_bp.cuts}):
        it_c = idx_items.get(cid)
        if it_c and it_c.media_kind == "video" and (it_c.category == "raw" or it_c.has_speech):
            ft = track_video_faces_yunet(
                project_dir / it_c.relative_path,
                cfg,
                sample_interval_sec=0.2,
                carry_max_sec=1.0,
                cache_path=project_dir / "02_index" / f"face_track_{cid}.json",
                allow_download=True,
            )
            if ft.get("available"):
                face_tracks_by_clip[cid] = ft
    any_tracked_faces = any(int(t.get("detected_samples") or 0) > 0 for t in face_tracks_by_clip.values())

    ass_path = generate_ass_subtitles(
        remapped_words,
        project_dir / "03_blueprint" / "captions.ass",
        width=render_bp.width,
        height=render_bp.height,
        style_name=render_bp.caption_style,
        font_name=brand_kit.fonts.headline or "Arial",
        allowed_windows=fs_windows,
        brand_kit=brand_kit,
        keyword_pops=list(getattr(render_bp, "keyword_pops", []) or []),
        face_center_y=face_cy,
        blueprint=render_bp,
        manifest=manifest,
        face_tracks_by_clip=(face_tracks_by_clip if any_tracked_faces else None),
        cut_overlaps=net_overlaps,
        caption_lanes_csv=(project_dir / "04_output" / "CAPTION_LANES.csv"),
        project_dir=project_dir,
    )
    srt_path = generate_srt_subtitles(remapped_words, project_dir / "04_output" / "captions.srt")

    # Assemble base concat stream (concat for hard cuts, xfade+acrossfade only on transitions >= 5 frames).
    base_name = "base_timeline_preview.mp4" if fast_preview else "base_timeline.mp4"
    base_video = project_dir / "temp" / base_name
    tmp_base = base_video.with_name(f"{base_video.stem}.tmp.mp4")
    if any(ov >= 0.10 for ov in cut_overlaps) and len(cut_paths) > 1:
        # Collapse consecutive hard-cut runs via stream-copy concat so xfade only processes real transition boundaries.
        grouped_paths: list[Path] = []
        grouped_overlaps: list[float] = []
        grouped_trans: list[tuple[str, str]] = []
        grouped_durs: list[float] = []
        run_paths: list[Path] = [cut_paths[0]]
        run_dur: float = cut_durs[0]

        fp = cfg.ffprobe_bin
        fcs_flag_xf = _ffmpeg_filter_complex_file_flag(cfg)

        def _probe_v_dur(p: Path, fallback: float) -> float:
            if fp and p.exists():
                pr = run_subprocess([str(fp), "-v", "quiet", "-print_format", "json", "-show_streams", str(p)], timeout_sec=15, cfg=cfg)
                strms = json.loads(pr.stdout or "{}").get("streams", [])
                v_list = [float(s.get("duration") or 0.0) for s in strms if s.get("codec_type") == "video"]
                if v_list and v_list[0] > 0.1:
                    return v_list[0]
            return fallback

        def _flush_run(paths_in: list[Path], est_dur: float, seg_idx: int) -> Path:
            if len(paths_in) == 1:
                return paths_in[0]
            seg_out = paths_in[0].parent / f"seg_{seg_idx:03d}.mp4"
            seg_tmp = seg_out.with_name(f"{seg_out.stem}.tmp.mp4")
            seg_fcs = paths_in[0].parent / f"seg_{seg_idx:03d}.fcs"
            seg_inputs: list[str] = ["-protocol_whitelist", "file,pipe"]
            seg_steps: list[str] = []
            pins: list[str] = []
            for local_i, p in enumerate(paths_in):
                seg_inputs.extend(["-i", p.relative_to(project_dir).as_posix()])
                vd = _probe_v_dur(p, est_dur / len(paths_in))
                seg_steps.append(f"[{local_i}:v]fps={render_bp.fps},setsar=1,settb=AVTB,setpts=PTS-STARTPTS[vin{local_i}]")
                seg_steps.append(f"[{local_i}:a]aresample=48000,apad,atrim=0:{vd:.6f},asetpts=PTS-STARTPTS[ain{local_i}]")
                pins.append(f"[vin{local_i}][ain{local_i}]")
            seg_steps.append(f"{''.join(pins)}concat=n={len(paths_in)}:v=1:a=1[vout][aout]")
            seg_fcs.write_text(";\n".join(seg_steps) + "\n", encoding="utf-8")
            seg_res = run_subprocess(
                [
                    str(ff),
                    "-y",
                    *seg_inputs,
                    fcs_flag_xf,
                    seg_fcs.relative_to(project_dir).as_posix(),
                    "-map",
                    "[vout]",
                    "-map",
                    "[aout]",
                    "-c:v",
                    "libx264",
                    "-preset",
                    ("ultrafast" if fast_preview else "veryfast"),
                    "-crf",
                    ("24" if fast_preview else "18"),
                    "-pix_fmt",
                    "yuv420p",
                    "-c:a",
                    "aac",
                    "-b:a",
                    "192k",
                    str(seg_tmp.relative_to(project_dir).as_posix()),
                ],
                cwd=project_dir,
                timeout_sec=300,
                cfg=cfg,
            )
            if seg_res.returncode != 0:
                seg_tmp.unlink(missing_ok=True)
                raise RuntimeError(f"Segment concat failed: {seg_res.stderr[-250:]}")
            os.replace(seg_tmp, seg_out)
            return seg_out

        for idx in range(len(cut_paths) - 1):
            ov = cut_overlaps[idx]
            if ov < 0.10:
                run_paths.append(cut_paths[idx + 1])
                run_dur += cut_durs[idx + 1]
            else:
                grouped_paths.append(_flush_run(run_paths, run_dur, len(grouped_paths)))
                grouped_durs.append(run_dur)
                grouped_overlaps.append(ov)
                nxt_cut = render_bp.cuts[idx + 1]
                nxt_p = getattr(nxt_cut, "transition_preset", None) or nxt_cut.transition_in
                grouped_trans.append((nxt_p, getattr(nxt_cut, "wipe_dir", "left")))
                run_paths = [cut_paths[idx + 1]]
                run_dur = cut_durs[idx + 1]
        grouped_paths.append(_flush_run(run_paths, run_dur, len(grouped_paths)))
        grouped_durs.append(run_dur)

        xf_inputs: list[str] = ["-protocol_whitelist", "file,pipe"]
        fp = cfg.ffprobe_bin
        probed_v_durs: list[float] = []
        for c_i, p in enumerate(grouped_paths):
            xf_inputs.extend(["-i", p.relative_to(project_dir).as_posix()])
            vd = grouped_durs[c_i]
            if fp and p.exists():
                pr = run_subprocess([str(fp), "-v", "quiet", "-print_format", "json", "-show_streams", str(p)], timeout_sec=15, cfg=cfg)
                strms = json.loads(pr.stdout or "{}").get("streams", [])
                v_list = [float(s.get("duration") or 0.0) for s in strms if s.get("codec_type") == "video"]
                if v_list and v_list[0] > 0.1:
                    vd = v_list[0]
            probed_v_durs.append(vd)

        xf_steps: list[str] = []
        for idx in range(len(grouped_paths)):
            vd = probed_v_durs[idx]
            xf_steps.append(f"[{idx}:v]fps={render_bp.fps},setsar=1,settb=AVTB,setpts=PTS-STARTPTS[vin{idx}]")
            xf_steps.append(f"[{idx}:a]aresample=48000,apad,atrim=0:{vd:.6f},asetpts=PTS-STARTPTS[ain{idx}]")

        v_cur, a_cur = "[vin0]", "[ain0]"
        acc_dur = probed_v_durs[0]
        for idx in range(len(grouped_paths) - 1):
            ov = grouped_overlaps[idx]
            nxt_v, nxt_a = f"[vin{idx + 1}]", f"[ain{idx + 1}]"
            v_out, a_out = f"[xv{idx}]", f"[xa{idx}]"
            offset = max(0.05, acc_dur - ov)
            preset_i, wdir_i = grouped_trans[idx]
            xf_type = get_transition_xfade_name(preset_i, wdir_i)
            xf_steps.append(f"{v_cur}{nxt_v}xfade=transition={xf_type}:duration={ov:.3f}:offset={offset:.3f},settb=AVTB{v_out}")
            xf_steps.append(f"{a_cur}{nxt_a}acrossfade=d={ov:.3f}:c1=tri:c2=tri{a_out}")
            acc_dur = acc_dur + probed_v_durs[idx + 1] - ov
            v_cur, a_cur = v_out, a_out
        xf_script = project_dir / "temp" / "xfade.fcs"
        xf_script.write_text(";\n".join(xf_steps) + "\n", encoding="utf-8")
        fcs_flag_xf = _ffmpeg_filter_complex_file_flag(cfg)
        concat_cmd = [
            str(ff),
            "-y",
            *xf_inputs,
            fcs_flag_xf,
            "temp/xfade.fcs",
            "-map",
            v_cur,
            "-map",
            a_cur,
            "-c:v",
            "libx264",
            "-preset",
            ("ultrafast" if fast_preview else "veryfast"),
            "-crf",
            ("26" if fast_preview else "18"),
            "-pix_fmt",
            "yuv420p",
            "-c:a",
            "aac",
            "-b:a",
            "192k",
            str(tmp_base.relative_to(project_dir).as_posix()),
        ]
    else:
        concat_file = project_dir / "temp" / ("concat_cuts_preview.txt" if fast_preview else "concat_cuts.txt")
        concat_file.write_text(
            "\n".join(f"file '{p.relative_to(concat_file.parent).as_posix()}'" for p in cut_paths),
            encoding="utf-8",
        )
        concat_cmd = [
            str(ff),
            "-y",
            "-protocol_whitelist",
            "file,pipe",
            "-f",
            "concat",
            "-safe",
            "0",
            "-i",
            concat_file.relative_to(project_dir).as_posix(),
            "-c",
            "copy",
            str(tmp_base.relative_to(project_dir).as_posix()),
        ]
    res = run_subprocess(concat_cmd, cwd=project_dir, timeout_sec=600, cfg=cfg)
    if res.returncode != 0:
        tmp_base.unlink(missing_ok=True)
        raise RuntimeError(f"Base timeline concat failed: {res.stderr[-250:]}")
    os.replace(tmp_base, base_video)

    blueprint = render_bp
    inputs: list[str] = ["-protocol_whitelist", "file,pipe", "-i", f"temp/{base_name}"]
    next_idx = 1
    filter_steps: list[str] = []
    v_label = "[0:v]"
    eff_cover_burned = (
        any(bool(getattr(it, "has_burned_captions", False)) for it in manifest.items)
        if blueprint.cover_burned_captions == "auto"
        else bool(blueprint.cover_burned_captions)
    )
    if eff_cover_burned:
        # Heavy blur + moderate darken confined to the caption lane (y=73%..88%, clear of chin/collar),
        # opaque in the middle and cosine-feathered over ~50px (1920p) at top and bottom edges.
        import math as _math
        from PIL import Image as _PilImage

        band_y = (int(round(blueprint.height * 0.73)) // 2) * 2
        band_h = max(48, (int(round(blueprint.height * 0.15)) // 2) * 2)
        fade_px = max(18, min(band_h // 3, int(round(50.0 * blueprint.height / 1920.0))))
        mask_path = project_dir / "temp" / f"cover_grad_mask_{blueprint.width}x{blueprint.height}.png"
        mask_path.parent.mkdir(parents=True, exist_ok=True)
        grad_img = _PilImage.new("L", (4, band_h))
        g_px = grad_img.load()
        for gy in range(band_h):
            if gy < fade_px:
                a_val = int(round(255.0 * (0.5 - 0.5 * _math.cos(_math.pi * (gy / float(fade_px))))))
            elif gy > (band_h - 1 - fade_px):
                dist_bot = (band_h - 1) - gy
                a_val = int(round(255.0 * (0.5 - 0.5 * _math.cos(_math.pi * (dist_bot / float(fade_px))))))
            else:
                a_val = 255
            for gx in range(4):
                g_px[gx, gy] = max(0, min(255, a_val))
        grad_img.save(mask_path)
        mask_idx = next_idx
        inputs.extend(["-loop", "1", "-i", mask_path.relative_to(project_dir).as_posix()])
        next_idx += 1
        filter_steps.append(
            f"{v_label}split=2[cov_main][cov_roi];"
            f"[{mask_idx}:v]scale={blueprint.width}:{band_h},format=gray[cov_alpha];"
            f"[cov_roi]crop={blueprint.width}:{band_h}:0:{band_y},boxblur=36:5:cr=18:cp=4,eq=brightness=-0.22:contrast=0.45,format=yuva420p[cov_dark];"
            f"[cov_dark][cov_alpha]alphamerge[cov_grad];"
            f"[cov_main][cov_grad]overlay=0:{band_y}:shortest=1[vcov]"
        )
        v_label = "[vcov]"

    for b_idx, b_path in broll_paths.items():
        broll = blueprint.brolls[b_idx]
        inputs.extend(["-i", b_path.relative_to(project_dir).as_posix()])
        shifted = f"[br{b_idx}]"
        out_v = f"[vb{b_idx}]"
        end_t = broll.timeline_start + broll.duration
        eff_mode_comp = broll.usage_mode if broll.usage_mode != "auto" else broll.placement
        if eff_mode_comp in {"split_top_graphic", "split_top"}:
            half_h = (blueprint.height * 46 // 100) // 2 * 2
            bot_h = blueprint.height - half_h
            fcy = face_cy if face_cy is not None else 0.40
            bot_y = compute_split_bot_y(
                broll.timeline_start,
                end_t,
                render_bp,
                manifest,
                face_tracks_by_clip if any_tracked_faces else None,
                blueprint.width,
                blueprint.height,
                cut_overlaps=net_overlaps,
                fallback_face_cy=fcy,
            )
            div_col = brand_kit.accent or "#84CC16"
            filter_steps.append(f"{v_label}split=2[vsp_{b_idx}][vsb_{b_idx}]")
            filter_steps.append(f"[vsb_{b_idx}]crop={blueprint.width}:{bot_h}:0:{bot_y}[vbc_{b_idx}]")
            filter_steps.append(
                f"[vsp_{b_idx}][vbc_{b_idx}]overlay=0:{half_h}:enable='between(t,{broll.timeline_start:.3f},{end_t:.3f})'[vsp2_{b_idx}]"
            )
            v_label = f"[vsp2_{b_idx}]"
            filter_steps.append(
                f"[{next_idx}:v]scale={blueprint.width}:{half_h}:force_original_aspect_ratio=increase,"
                f"crop={blueprint.width}:{half_h}:x='(iw-ow)/2':y='min(max(0,round(ih*0.16)),ih-oh)',"
                f"tpad=stop_mode=clone:stop_duration=0.35,trim=duration={broll.duration + 0.05:.3f},"
                f"drawbox=x=0:y={half_h - 6}:w={blueprint.width}:h=6:color={div_col}@0.95:t=fill,"
                f"setpts=PTS-STARTPTS+{broll.timeline_start:.3f}/TB{shifted}"
            )
            x_expr, y_expr = "0", "0"
        elif eff_mode_comp in {"fullscreen", "parallax_25d", "screen_zoom", "framed_landscape", "overlay_texture"}:
            extra_fx = ""
            b_meta_file = project_dir / "temp" / ("norm_preview" if fast_preview else "norm") / f"broll_{b_idx:03d}.json"
            depth_already_applied = False
            if b_meta_file.is_file():
                try:
                    depth_already_applied = bool(json.loads(b_meta_file.read_text(encoding="utf-8")).get("depth_25d"))
                except Exception:
                    depth_already_applied = False
            if broll.placement == "parallax_25d" and not depth_already_applied:
                extra_fx = f"scale=trunc({blueprint.width}*1.12/2)*2:trunc({blueprint.height}*1.12/2)*2,crop={blueprint.width}:{blueprint.height}:x='(iw-ow)*min(1,t/{max(0.5, broll.duration):.2f})':y='(ih-oh)/2',"
            elif broll.placement == "screen_zoom":
                extra_fx = f"scale=trunc({blueprint.width}*1.14/2)*2:trunc({blueprint.height}*1.14/2)*2,crop={blueprint.width}:{blueprint.height}:x='(iw-ow)/2':y='(ih-oh)/2',"
            filter_steps.append(f"[{next_idx}:v]{extra_fx}setpts=PTS-STARTPTS+{broll.timeline_start:.3f}/TB{shifted}")
            x_expr, y_expr = "0", "0"
        elif eff_mode_comp in {"podcast_dual_cam", "dual_cam"}:
            half_w = (blueprint.width // 2) // 2 * 2
            div_col = brand_kit.accent or "#84CC16"
            filter_steps.append(f"{v_label}split=2[vdc_{b_idx}][vdl_{b_idx}]")
            filter_steps.append(
                f"[vdl_{b_idx}]{_aspect_filter(half_w, blueprint.height, 'face_focus', face_cx=(face_cy or 0.5))},"
                f"drawbox=x={half_w - 4}:y=0:w=4:h={blueprint.height}:color={div_col}@0.95:t=fill[vdl_crop_{b_idx}]"
            )
            filter_steps.append(
                f"[vdc_{b_idx}][vdl_crop_{b_idx}]overlay=0:0:enable='between(t,{broll.timeline_start:.3f},{end_t:.3f})'[vdc2_{b_idx}]"
            )
            v_label = f"[vdc2_{b_idx}]"
            filter_steps.append(
                f"[{next_idx}:v]scale={half_w}:{blueprint.height}:force_original_aspect_ratio=increase,"
                f"crop={half_w}:{blueprint.height},setpts=PTS-STARTPTS+{broll.timeline_start:.3f}/TB{shifted}"
            )
            x_expr, y_expr = str(half_w), "0"
        elif eff_mode_comp == "speaker_slide":
            left_w = (blueprint.width * 36 // 100) // 2 * 2
            slide_w = max(120, blueprint.width - left_w)
            div_col = brand_kit.accent or "#84CC16"
            filter_steps.append(f"{v_label}split=2[vss_{b_idx}][vsl_{b_idx}]")
            filter_steps.append(
                f"[vsl_{b_idx}]{_aspect_filter(left_w, blueprint.height, 'face_focus')},"
                f"drawbox=x={left_w - 4}:y=0:w=4:h={blueprint.height}:color={div_col}@0.95:t=fill[vsl_crop_{b_idx}]"
            )
            filter_steps.append(
                f"[vss_{b_idx}][vsl_crop_{b_idx}]overlay=0:0:enable='between(t,{broll.timeline_start:.3f},{end_t:.3f})'[vss2_{b_idx}]"
            )
            v_label = f"[vss2_{b_idx}]"
            filter_steps.append(
                f"[{next_idx}:v]scale={slide_w}:{blueprint.height}:force_original_aspect_ratio=decrease,"
                f"pad={slide_w}:{blueprint.height}:(ow-iw)/2:(oh-ih)/2:color=#0F172A,"
                f"setpts=PTS-STARTPTS+{broll.timeline_start:.3f}/TB{shifted}"
            )
            x_expr, y_expr = str(left_w), "0"
        elif broll.placement in {"split_left", "split_right"}:
            half_w = blueprint.width // 2
            filter_steps.append(
                f"[{next_idx}:v]scale={half_w}:{blueprint.height}:force_original_aspect_ratio=increase,"
                f"crop={half_w}:{blueprint.height},setpts=PTS-STARTPTS+{broll.timeline_start:.3f}/TB{shifted}"
            )
            x_expr = "0" if broll.placement == "split_left" else str(half_w)
            y_expr = "0"
        else:
            import math

            r_px = max(10, int(round(blueprint.width * 0.018)))
            pad_shadow = (
                f",format=yuva420p,"
                f"geq=lum='lum(X,Y)':cb='cb(X,Y)':cr='cr(X,Y)':a="
                f"'if(gt(abs(X-W/2),W/2-{r_px})*gt(abs(Y-H/2),H/2-{r_px}),"
                f"if(lte(hypot(abs(X-W/2)-(W/2-{r_px}),abs(Y-H/2)-(H/2-{r_px})),{r_px}),alpha(X,Y),0),alpha(X,Y))'"
            )
            if abs(broll.tilt_deg) > 0.05:
                rad = math.radians(broll.tilt_deg)
                pad_shadow += f",rotate={rad:.4f}:c=none:ow=rotw({rad:.4f}):oh=roth({rad:.4f})"
            pad_shadow += ",pad=iw+28:ih+28:14:14:color=black@0.0"
            fg_lbl = f"[fg{b_idx}]"
            sh_lbl = f"[sh{b_idx}]"
            shb_lbl = f"[shb{b_idx}]"
            max_pip_h = max(240, int(round(blueprint.height * 0.23)))
            ty_pip = 110 if blueprint.height > blueprint.width else 80
            if any_tracked_faces and blueprint.height > blueprint.width:
                from .captions import resolve_timeline_protected_face_at

                prot_tops: list[float] = []
                t_probe = broll.timeline_start
                while t_probe <= end_t + 1e-4:
                    fres = resolve_timeline_protected_face_at(
                        min(t_probe, end_t),
                        render_bp,
                        manifest,
                        face_tracks_by_clip,
                        blueprint.width,
                        blueprint.height,
                        cut_overlaps=net_overlaps,
                    )
                    if fres.get("speaker_visible") and fres.get("protected_box") is not None:
                        prot_tops.append(float(fres["protected_box"][1]))
                    t_probe += 0.1
                if prot_tops:
                    min_prot_top = min(prot_tops)
                    # Keep PiP visible bottom (ty_pip + 14 + max_pip_h) at least 40px above protected face top
                    max_bottom = int(math.floor(min_prot_top - 40.0))
                    ty_needed = max_bottom - max_pip_h - 14
                    if ty_needed < ty_pip:
                        if ty_needed >= 36:
                            ty_pip = ty_needed
                        else:
                            ty_pip = 36
                            max_pip_h = max(240, max_bottom - ty_pip - 14)

            filter_steps.append(
                f"[{next_idx}:v]scale=w=-2:h='min(ih\\,{max_pip_h})',setpts=PTS-STARTPTS+{broll.timeline_start:.3f}/TB{pad_shadow},"
                f"split=2{sh_lbl}{fg_lbl}"
            )
            filter_steps.append(f"{sh_lbl}colorchannelmixer=rr=0:gg=0:bb=0:aa=0.42,boxblur=12:2{shb_lbl}")
            filter_steps.append(f"{shb_lbl}{fg_lbl}overlay=-6:-6{shifted}")
            if broll.placement == "pip_top_left":
                x_expr = "56"
            elif broll.placement == "pip_top_right":
                x_expr = "W-w-56"
            else:
                x_expr = "(W-w)/2"
            if broll.duration >= 0.70:
                t0, t1, ty = broll.timeline_start, end_t, ty_pip
                y_expr = (
                    f"'if(lt(t\\,{t0 + 0.22:.3f})\\,-h+({ty}+h)*(1-pow(1-(t-{t0:.3f})/0.22\\,3))\\,"
                    f"if(gt(t\\,{t1 - 0.18:.3f})\\,{ty}-({ty}+h)*pow((t-{t1 - 0.18:.3f})/0.18\\,2)\\,{ty}))'"
                )
            else:
                y_expr = str(ty_pip)
        filter_steps.append(
            f"{v_label}{shifted}overlay={x_expr}:{y_expr}:enable='between(t,{broll.timeline_start:.3f},{end_t:.3f})':eof_action=pass{out_v}"
        )
        v_label = out_v
        next_idx += 1

    # Motion cards: Remotion libvpx-vp9 WebM alpha if generated, else stylized pure-FFmpeg drawbox+drawtext card.
    for c_idx, card in enumerate(blueprint.motion_cards):
        end_t = card.timeline_start + card.duration
        if c_idx in remotion_cards:
            inputs.extend(["-c:v", "libvpx-vp9", "-i", remotion_cards[c_idx].relative_to(project_dir).as_posix()])
            shifted = f"[mc{c_idx}]"
            out_v = f"[vm{c_idx}]"
            filter_steps.append(f"[{next_idx}:v]scale={blueprint.width}:{blueprint.height}:flags=lanczos,setpts=PTS-STARTPTS+{card.timeline_start:.3f}/TB{shifted}")
            filter_steps.append(
                f"{v_label}{shifted}overlay=0:0:enable='between(t,{card.timeline_start:.3f},{end_t:.3f})':eof_action=pass{out_v}"
            )
            v_label = out_v
            next_idx += 1
        else:
            out_v = f"[vm{c_idx}]"
            hl = _escape_drawtext(card.headline)
            st = _escape_drawtext(card.subtext)
            u_s = float(blueprint.width) / 1080.0
            y_box = int(round(blueprint.height * 0.11))
            box_h = int(round((118 if card.subtext else 86) * u_s))
            y_txt = y_box + int(round((18 if card.subtext else 22) * u_s))
            margin_x = int(round(70 * u_s))
            bar_w = max(4, int(round(10 * u_s)))
            fs_hl = max(16, int(round(38 * u_s)))
            fs_sub = max(12, int(round(26 * u_s)))
            draw_chain = (
                f"{v_label}drawbox=x={margin_x}:y={y_box}:w={blueprint.width - 2 * margin_x}:h={box_h}:color=0x0B0E14@0.82:t=fill:enable='between(t,{card.timeline_start:.3f},{end_t:.3f})',"
                f"drawbox=x={margin_x}:y={y_box}:w={bar_w}:h={box_h}:color={card.accent_color}@0.95:t=fill:enable='between(t,{card.timeline_start:.3f},{end_t:.3f})',"
                f"drawtext=fontfile=temp/fonts/default_bold.ttf:text='{hl}':fontcolor=white:fontsize={fs_hl}:x=(w-text_w)/2:y={y_txt}:enable='between(t,{card.timeline_start:.3f},{end_t:.3f})'"
            )
            if card.subtext:
                y_sub = y_txt + int(round(50 * u_s))
                draw_chain += (
                    f",drawtext=fontfile=temp/fonts/default_bold.ttf:text='{st}':fontcolor={card.accent_color}:fontsize={fs_sub}:x=(w-text_w)/2:y={y_sub}:enable='between(t,{card.timeline_start:.3f},{end_t:.3f})'"
                )
            filter_steps.append(f"{draw_chain}{out_v}")
            v_label = out_v

    # Hard-cut optical peak overlays (Phase 2: peak masks hard cut cleanly with zero face crossfade underneath)
    overlays_tmp = project_dir / "temp" / "overlays"
    overlays_tmp.mkdir(parents=True, exist_ok=True)
    if light_leak_times:
        ll_key = "light_leak_warm_16x9" if (blueprint.width > blueprint.height and "light_leak_warm_16x9" in default_assets) else "light_leak_warm"
        has_ll_file = ll_key in default_assets and default_assets[ll_key].exists()
        if has_ll_file:
            local_ll = overlays_tmp / default_assets[ll_key].name
            shutil.copy2(default_assets[ll_key], local_ll)
        for ll_idx, t_cut in enumerate(light_leak_times[:6]):
            if has_ll_file:
                # Edge-biased light leak <=0.30s, low opacity (0.32), center face box kept completely clear
                ll_start = max(0.0, t_cut - 0.833)
                en_s = max(0.0, t_cut - 0.14)
                en_e = t_cut + 0.15
                inputs.extend(["-i", local_ll.relative_to(project_dir).as_posix()])
                ll_lbl = f"[ll{ll_idx}]"
                out_ll = f"[vll{ll_idx}]"
                filter_steps.append(
                    f"[{next_idx}:v]scale={blueprint.width}:{blueprint.height}:flags=fast_bilinear,"
                    f"format=yuva420p,colorkey=0x000000:0.10:0.35,"
                    f"geq='r=r(X,Y):g=g(X,Y):b=b(X,Y):a=alpha(X,Y)*0.32*clip((hypot((X-W/2)/(W*0.44),(Y-H/2)/(H*0.36))-0.88)/0.32,0,1)',"
                    f"setpts=PTS-STARTPTS+{ll_start:.3f}/TB{ll_lbl}"
                )
                filter_steps.append(
                    f"{v_label}{ll_lbl}overlay=0:0:enable='between(t,{en_s:.3f},{en_e:.3f})':eof_action=pass{out_ll}"
                )
                v_label = out_ll
                next_idx += 1
            if face_cy is None:
                out_llw = f"[vllw{ll_idx}]"
                filter_steps.append(
                    f"{v_label}drawbox=x=0:y=0:w={blueprint.width}:h={blueprint.height}:color=0xF59E0B@0.20:t=fill:"
                    f"enable='between(t,{max(0.0, t_cut - 0.04):.3f},{t_cut + 0.05:.3f})'{out_llw}"
                )
                v_label = out_llw

    dt_fw = 1.0 / max(1.0, float(render_bp.fps))
    for fw_idx, t_cut in enumerate(flash_white_times[:6]):
        out_fw = f"[vfw{fw_idx}]"
        p0_s = max(0.0, t_cut - 0.5 * dt_fw)
        p0_e = t_cut + 0.5 * dt_fw
        p1_s, p1_e = p0_e + 0.001, t_cut + 1.5 * dt_fw
        p2_s, p2_e = p1_e + 0.001, t_cut + 2.5 * dt_fw
        # Non-overlapping 3-frame quadratic ease-out returning to normal exposure/saturation by +3 frames (no plateau)
        filter_steps.append(
            f"{v_label}drawbox=x=0:y=0:w={blueprint.width}:h={blueprint.height}:color=white@0.88:t=fill:"
            f"enable='between(t,{p0_s:.3f},{p0_e:.3f})',"
            f"drawbox=x=0:y=0:w={blueprint.width}:h={blueprint.height}:color=white@0.38:t=fill:"
            f"enable='between(t,{p1_s:.3f},{p1_e:.3f})',"
            f"drawbox=x=0:y=0:w={blueprint.width}:h={blueprint.height}:color=white@0.10:t=fill:"
            f"enable='between(t,{p2_s:.3f},{p2_e:.3f})'{out_fw}"
        )
        v_label = out_fw

    _ac_hex = (brand_kit.accent or "#84CC16").lstrip("#")
    _ac_r, _ac_g, _ac_b = (int(_ac_hex[0:2], 16) / 255.0, int(_ac_hex[2:4], 16) / 255.0, int(_ac_hex[4:6], 16) / 255.0)
    _glow_r = round(0.65 * 1.0 + 0.35 * _ac_r, 3)
    _glow_g = round(0.65 * 0.96 + 0.35 * _ac_g, 3)
    _glow_b = round(0.65 * 0.84 + 0.35 * _ac_b, 3)
    for gb_idx, t_cut in enumerate(glow_burst_times[:6]):
        # Phase 1(a): Process screen-blend bloom strictly inside rgb24 using warm-white + brand accent tint (zero YUV magenta wash)
        g_s = round(max(0.0, t_cut - 0.10), 3)
        g_e = round(g_s + 0.20, 3)
        d_in = round(max(0.02, t_cut - g_s), 3)
        d_out = round(max(0.02, g_e - t_cut), 3)
        vb_lbl = f"[vgbase{gb_idx}]"
        vb_rgb = f"[vgbrgb{gb_idx}]"
        vg_lbl = f"[vgglow{gb_idx}]"
        vp_lbl = f"[vgbloom{gb_idx}]"
        vm_rgb = f"[vgmix{gb_idx}]"
        out_gb = f"[vgb{gb_idx}]"
        filter_steps.append(f"{v_label}split=2{vb_lbl}{vg_lbl}")
        filter_steps.append(f"{vb_lbl}format=rgb24{vb_rgb}")
        filter_steps.append(
            f"{vg_lbl}format=rgb24,gblur=sigma=24,colorchannelmixer=rr={_glow_r:.3f}:gg={_glow_g:.3f}:bb={_glow_b:.3f},"
            f"fade=t=in:st={g_s:.3f}:d={d_in:.3f}:color=black,"
            f"fade=t=out:st={t_cut:.3f}:d={d_out:.3f}:color=black{vp_lbl}"
        )
        filter_steps.append(
            f"{vb_rgb}{vp_lbl}blend=all_mode=screen:all_opacity=0.38:"
            f"enable='between(t,{g_s:.3f},{g_e:.3f})'{vm_rgb}"
        )
        filter_steps.append(f"{vm_rgb}format=yuv420p{out_gb}")
        v_label = out_gb

    gr_key = "film_grain_subtle_16x9" if (blueprint.width > blueprint.height and "film_grain_subtle_16x9" in default_assets) else "film_grain_subtle"
    if blueprint.use_grain_overlay and gr_key in default_assets and default_assets[gr_key].exists():
        local_gr = overlays_tmp / default_assets[gr_key].name
        shutil.copy2(default_assets[gr_key], local_gr)
        inputs.extend(["-stream_loop", "-1", "-t", f"{total_tl_dur:.3f}", "-i", local_gr.relative_to(project_dir).as_posix()])
        gr_lbl = "[fgrain]"
        out_gr = "[vfgrain]"
        filter_steps.append(
            f"[{next_idx}:v]scale={blueprint.width}:{blueprint.height}:flags=fast_bilinear,"
            f"format=yuva420p,colorchannelmixer=aa=0.065{gr_lbl}"
        )
        filter_steps.append(f"{v_label}{gr_lbl}overlay=0:0:eof_action=pass{out_gr}")
        v_label = out_gr
        next_idx += 1

    overlay_warnings: list[str] = []
    if blueprint.texture_overlay and blueprint.texture_overlay_opacity > 0.01:
        tex_src = _call_with_target_format(
            resolve_overlay_path,
            blueprint.texture_overlay,
            project_dir,
            cfg,
            allow_unknown_license=eff_allow_unknown,
            target_format=blueprint.target_format,
        )
        if tex_src is not None and tex_src.is_file():
            ov_audit = audit_overlay_safety(tex_src)
            if not ov_audit.get("is_loop_safe", False):
                warn_msg = (
                    f"OVERLAY_NOT_LOOP_SAFE: '{tex_src.name}' (dur={ov_audit.get('duration_sec')}s, "
                    f"luma={ov_audit.get('mean_luma')}, sat={ov_audit.get('mean_sat')}) is a transition burst; "
                    f"skipped full-timeline texture_overlay to prevent color wash. Use transition_overlays[] instead."
                )
                overlay_warnings.append(warn_msg)
                print(f"[WARN] {warn_msg}")
            else:
                safe_op = min(0.10, blueprint.texture_overlay_opacity)
                local_tex = overlays_tmp / tex_src.name
                shutil.copy2(tex_src, local_tex)
                inputs.extend(["-stream_loop", "-1", "-t", f"{total_tl_dur:.3f}", "-i", local_tex.relative_to(project_dir).as_posix()])
                tx_lbl = "[ftex]"
                tx_base = "[vtex_base]"
                out_tx = "[vtex]"
                filter_steps.append(f"{v_label}format=yuv420p{tx_base}")
                filter_steps.append(
                    f"[{next_idx}:v]scale={blueprint.width}:{blueprint.height}:force_original_aspect_ratio=increase,"
                    f"crop={blueprint.width}:{blueprint.height},fps={blueprint.fps},eq=saturation=0.15,setsar=1,format=yuv420p{tx_lbl}"
                )
                filter_steps.append(
                    f"{tx_base}{tx_lbl}blend=all_mode=screen:all_opacity={safe_op:.2f}{out_tx}"
                )
                v_label = out_tx
                next_idx += 1

    # Short localized cut-burst transition overlays (e.g. 0.55s Retro Melt / Vintage Flicker at a cut boundary)
    for tr_idx, tr_ov in enumerate(blueprint.transition_overlays):
        tr_src = _call_with_target_format(
            resolve_overlay_path,
            tr_ov.overlay_ref,
            project_dir,
            cfg,
            allow_unknown_license=eff_allow_unknown,
            target_format=blueprint.target_format,
        )
        if tr_src is not None and tr_src.is_file():
            local_tr = overlays_tmp / f"tr_{tr_idx}_{tr_src.name}"
            shutil.copy2(tr_src, local_tr)
            inputs.extend(["-i", local_tr.relative_to(project_dir).as_posix()])
            tr_lbl = f"[trov{tr_idx}]"
            out_tr = f"[vtrov{tr_idx}]"
            t0 = tr_ov.timeline_at
            t1 = t0 + tr_ov.duration
            fade_d = min(0.12, tr_ov.duration * 0.25)
            filter_steps.append(
                f"[{next_idx}:v]scale={blueprint.width}:{blueprint.height}:force_original_aspect_ratio=increase,"
                f"crop={blueprint.width}:{blueprint.height},fps={blueprint.fps},setsar=1,"
                f"format=yuva420p,colorkey=0x000000:0.15:0.38,"
                f"fade=t=in:st=0:d={fade_d:.3f}:alpha=1,fade=t=out:st={max(0.05, tr_ov.duration - fade_d):.3f}:d={fade_d:.3f}:alpha=1,"
                f"colorchannelmixer=aa={tr_ov.opacity:.2f},setpts=PTS-STARTPTS+{t0:.3f}/TB{tr_lbl}"
            )
            filter_steps.append(
                f"{v_label}{tr_lbl}overlay=0:0:enable='between(t,{t0:.3f},{t1:.3f})':eof_action=pass{out_tr}"
            )
            v_label = out_tr
            next_idx += 1

    # Unified timeline grade + subtle film grain (3-6%) across whole composite on full renders
    if not fast_preview and (blueprint.unified_grade != "none" or blueprint.film_grain_pct > 0.0):
        fin_parts: list[str] = []
        if blueprint.unified_grade == "clean_creator":
            fin_parts.append("eq=contrast=1.03:saturation=1.04,vignette=angle=PI/7")
        elif blueprint.unified_grade == "moody_contrast":
            fin_parts.append("eq=contrast=1.06:saturation=0.96,vignette=angle=PI/5")
        elif blueprint.unified_grade == "warm_film":
            fin_parts.append("eq=contrast=1.03:saturation=1.05,colorbalance=rs=0.02:bs=-0.02,vignette=angle=PI/6")
        if blueprint.film_grain_pct > 0.0:
            grain_str = max(1, min(12, int(round(blueprint.film_grain_pct * 1.2))))
            fin_parts.append(f"noise=alls={grain_str}:allf=t")
        if fin_parts:
            out_fin = "[vfin]"
            filter_steps.append(f"{v_label}{','.join(fin_parts)}{out_fin}")
            v_label = out_fin

    # If blueprint.effects is non-empty, finalize pre-FX captionless intermediate, splice catalog effects BEFORE ASS/5fps split,
    # and then continue final pass with post_fx_captionless.mp4 as [0:v][0:a].
    effects_applied_log: list[dict[str, Any]] = []
    fcs_flag = _ffmpeg_filter_complex_file_flag(cfg)
    if blueprint.effects:
        pre_fx_mp4 = project_dir / "temp" / ("pre_fx_preview.mp4" if fast_preview else "pre_fx_captionless.mp4")
        tmp_pre_fx = pre_fx_mp4.with_name(f"{pre_fx_mp4.stem}.tmp.mp4")
        pre_fx_script = project_dir / "temp" / ("pre_fx_preview.fcs" if fast_preview else "pre_fx.fcs")
        if filter_steps:
            pre_fx_script.write_text(";\n".join(filter_steps) + "\n", encoding="utf-8")
            pre_cmd = [
                str(ff),
                "-y",
                *inputs,
                fcs_flag,
                pre_fx_script.relative_to(project_dir).as_posix(),
                "-map",
                v_label,
                "-map",
                "0:a:0?",
                "-c:v",
                "libx264",
                "-preset",
                "ultrafast",
                "-crf",
                ("24" if fast_preview else "16"),
                "-pix_fmt",
                "yuv420p",
                "-c:a",
                "copy",
                "-shortest",
                str(tmp_pre_fx.relative_to(project_dir).as_posix()),
            ]
            pre_res = run_subprocess(pre_cmd, cwd=project_dir, timeout_sec=600, cfg=cfg)
            if pre_res.returncode != 0 or not tmp_pre_fx.is_file():
                tmp_pre_fx.unlink(missing_ok=True)
                raise RuntimeError(f"Pre-effects captionless render failed: {pre_res.stderr[-300:]}")
            replace_with_retry(tmp_pre_fx, pre_fx_mp4, retries=3, delay_sec=1.0)
        else:
            shutil.copy2(base_video, pre_fx_mp4)

        post_fx_mp4 = project_dir / "temp" / ("post_fx_preview.mp4" if fast_preview else "post_fx_captionless.mp4")
        post_fx_mp4, effects_applied_log = _apply_blueprint_effects_to_video(
            pre_fx_mp4,
            post_fx_mp4,
            blueprint,
            project_dir,
            cfg,
            total_tl_dur,
        )
        # Reset filtergraph inputs cleanly onto post_fx_captionless.mp4 before ASS captions & 5fps occlusion split
        inputs = ["-protocol_whitelist", "file,pipe", "-i", post_fx_mp4.relative_to(project_dir).as_posix()]
        next_idx = 1
        filter_steps = []
        v_label = "[0:v]"

    # Split captionless intermediate for Phase 1 5fps occlusion verification (540x960 @ 5fps) before burning ASS subtitles
    occ_label: str | None = None
    capless_mp4 = project_dir / "temp" / "captionless_540_5fps.mp4"
    tmp_capless = capless_mp4.with_suffix(".tmp.mp4")
    if (remapped_words or getattr(blueprint, "keyword_pops", None)) and ass_path.exists():
        occ_w = 540 if blueprint.height >= blueprint.width else 960
        occ_h = int(round(occ_w * blueprint.height / max(1, blueprint.width))) // 2 * 2
        step_n = max(1, int(round(blueprint.fps / 5.0)))
        eff_fps = float(blueprint.fps) / float(step_n)
        filter_steps.append(f"{v_label}split=2[vpre_main][vpre_occ]")
        filter_steps.append(
            f"[vpre_occ]select='not(mod(n\\,{step_n}))',setpts=N/({eff_fps:.4f}*TB),fps=5,scale={occ_w}:{occ_h}:flags=fast_bilinear[vocc]"
        )
        v_label = "[vpre_main]"
        occ_label = "[vocc]"

    # Apply ASS captions & keyword_pop cleanly using relative path inside project cwd
    if (remapped_words or getattr(blueprint, "keyword_pops", None)) and ass_path.exists():
        out_sub = "[vsub]"
        filter_steps.append(f"{v_label}ass=03_blueprint/captions.ass:fontsdir=temp/fonts{out_sub}")
        v_label = out_sub

    # Optional subtle upper-left transparent brand logo (01_input/brand_kit/logo.png)
    brand_logo_p = project_dir / "01_input" / "brand_kit" / "logo.png"
    if brand_logo_p.is_file():
        local_logo = overlays_tmp / "brand_logo.png"
        shutil.copy2(brand_logo_p, local_logo)
        inputs.extend(["-i", local_logo.relative_to(project_dir).as_posix()])
        logo_w = max(120, int(round(blueprint.width * 0.16)))
        lx = max(32, int(round(blueprint.width * 0.04)))
        ly = max(48, int(round(blueprint.height * 0.06)))
        lg_lbl = "[vbrandlogo]"
        lg_shd = "[vbrandlogoshd]"
        out_lg_shd = "[vwithlogoshd]"
        out_lg = "[vwithlogo]"
        # Subtle dark drop-shadow behind transparent logo so it remains readable on bright B-roll
        filter_steps.append(f"[{next_idx}:v]scale={logo_w}:-2,format=rgba,split=2{lg_lbl}[vlogo_s]")
        filter_steps.append(f"[vlogo_s]colorchannelmixer=rr=0:gg=0:bb=0:aa=0.45,boxblur=4:2{lg_shd}")
        filter_steps.append(f"{v_label}{lg_shd}overlay={lx + 2}:{ly + 2}:eof_action=repeat{out_lg_shd}")
        filter_steps.append(f"{out_lg_shd}{lg_lbl}overlay={lx}:{ly}:eof_action=repeat{out_lg}")
        v_label = out_lg
        next_idx += 1

    # Persistent bottom safe-zone disclaimer banner on every frame when brand.json enables it
    if brand_kit.disclaimer_enabled and (brand_kit.disclaimer_text or "").strip():
        disc_txt = _escape_drawtext(brand_kit.disclaimer_text.strip()[:120])
        is_port_d = blueprint.height > blueprint.width
        disc_y = blueprint.height - (135 if is_port_d else 56)
        disc_fs = 20 if is_port_d else 18
        out_disc = "[vdisc]"
        filter_steps.append(
            f"{v_label}drawbox=x=40:y={disc_y - 8}:w={blueprint.width - 80}:h={disc_fs + 18}:color=0x0F172A@0.78:t=fill,"
            f"drawtext=fontfile=temp/fonts/default_bold.ttf:text='{disc_txt}':fontcolor=#F8FAFC:fontsize={disc_fs}:x=(w-text_w)/2:y={disc_y}{out_disc}"
        )
        v_label = out_disc

    # Phase 3 Draft Burn-In: small non-deliverable corner label only when enforce_license_gate is enabled and uncleared allowed
    if gate_on and (getattr(blueprint, "draft_watermark", False) or allow_unknown_license) and (not client_delivery):
        d_txt = _escape_drawtext(str(getattr(blueprint, "draft_watermark_text", "") or "DRAFT - UNCLEARED ASSETS"))
        d_fs = 20 if blueprint.height > blueprint.width else 16
        out_dw = "[vdraftwm]"
        filter_steps.append(
            f"{v_label}drawbox=x=24:y=24:w=360:h={d_fs + 16}:color=0x7F1D1D@0.85:t=fill,"
            f"drawtext=fontfile=temp/fonts/default_bold.ttf:text='{d_txt}':fontcolor=#FEF2F2:fontsize={d_fs}:x=36:y=32{out_dw}"
        )
        v_label = out_dw

    # Audio mixing: Speech [0:a] + Studio/Organic SFX delays (with cooldown & tone shaping) + Ambient + Music + 2-Pass EBU R128
    if eff_audio_mode == "in_app":
        music_src = None
    else:
        music_src = _call_with_target_format(
            resolve_music_path,
            blueprint.music_track,
            project_dir,
            cfg,
            allow_unknown_license=eff_allow_unknown,
            target_format=blueprint.target_format,
        )
    ambient_src = _call_with_target_format(
        resolve_ambient_path,
        blueprint.ambient_track,
        project_dir,
        cfg,
        target_format=blueprint.target_format,
    )

    audio_steps: list[str] = []
    audio_inputs: list[str] = []
    speech_label = "[0:a]"
    if music_src is not None:
        audio_steps.append("[0:a]asplit=2[a_voice][a_sc]")
        speech_label = "[a_voice]"

    audio_mix_labels: list[str] = [speech_label]
    last_trans_sfx_t = -99.0
    sfx_use_counts: dict[str, int] = {}
    sorted_sfx = sorted(blueprint.sfx, key=lambda x: x.timeline_at)
    for s_idx, sfx_item in enumerate(sorted_sfx):
        low_s = sfx_item.sfx_name.lower()
        is_trans_hit = any(k in low_s for k in ("whoosh", "woosh", "swish", "whip", "fire", "riser"))
        if is_trans_hit and (sfx_item.timeline_at - last_trans_sfx_t) < 1.80:
            continue
        if is_trans_hit:
            last_trans_sfx_t = sfx_item.timeline_at
        src_sfx = _call_with_target_format(
            resolve_sfx_path,
            sfx_item.sfx_name,
            project_dir,
            cfg,
            allow_unknown_license=eff_allow_unknown,
            target_format=blueprint.target_format,
        )
        if src_sfx is None or not src_sfx.exists():
            continue
        # 3-variation SFX rotation: avoid repeating identical sound files back-to-back
        occ = sfx_use_counts.get(low_s, 0)
        sfx_use_counts[low_s] = occ + 1
        if occ > 0:
            stem_prefix = re.split(r"[\d_\-]+$", src_sfx.stem)[0].lower()
            if len(stem_prefix) >= 3:
                siblings = sorted(
                    p
                    for p in src_sfx.parent.iterdir()
                    if p.is_file()
                    and p.suffix.lower() in {".wav", ".mp3", ".m4a", ".aac", ".ogg"}
                    and p.stem.lower().startswith(stem_prefix)
                )[:4]
                if len(siblings) > 1:
                    src_sfx = siblings[occ % len(siblings)]
        local_sfx = assets_tmp / f"sfx_{s_idx}_{src_sfx.name}"
        shutil.copy2(src_sfx, local_sfx)
        audio_inputs.extend(["-i", local_sfx.relative_to(project_dir).as_posix()])
        ms = int(round(sfx_item.timeline_at * 1000))
        safe_vol_db = min(-6.5, sfx_item.volume_db) if is_trans_hit else sfx_item.volume_db
        a_out = f"[sfx{s_idx}]"
        audio_steps.append(
            f"[{next_idx}:a]aresample=48000,afade=t=in:st=0:d=0.015,lowpass=f=7200,"
            f"adelay={ms}|{ms},volume={safe_vol_db:.1f}dB{a_out}"
        )
        audio_mix_labels.append(a_out)
        next_idx += 1

    if ambient_src is not None and ambient_src.is_file():
        local_amb = assets_tmp / ambient_src.name
        shutil.copy2(ambient_src, local_amb)
        audio_inputs.extend(["-stream_loop", "-1", "-t", f"{total_tl_dur:.3f}", "-i", local_amb.relative_to(project_dir).as_posix()])
        amb_out = "[amb_bed]"
        audio_steps.append(
            f"[{next_idx}:a]aresample=48000,lowpass=f=4500,volume={blueprint.ambient_volume_db:.1f}dB{amb_out}"
        )
        audio_mix_labels.append(amb_out)
        next_idx += 1

    if music_src is not None:
        local_mus = assets_tmp / music_src.name
        shutil.copy2(music_src, local_mus)
        audio_inputs.extend(["-stream_loop", "-1", "-i", local_mus.relative_to(project_dir).as_posix()])
        m_pre = "[mus_pre]"
        m_out = "[mus]"
        if blueprint.music_keyframes:
            kfs = sorted(blueprint.music_keyframes, key=lambda k: k.timeline_at)
            gains = [(k.timeline_at, 10.0 ** (k.volume_db / 20.0)) for k in kfs]
            expr = f"{gains[-1][1]:.5f}"
            for i in range(len(gains) - 2, -1, -1):
                t0, g0 = gains[i]
                t1, g1 = gains[i + 1]
                dt = max(0.05, t1 - t0)
                seg_expr = f"({g0:.5f}+({g1 - g0:.5f})*min(1\\,max(0\\,(t-{t0:.3f})/{dt:.3f})))"
                expr = f"if(lt(t\\,{t1:.3f})\\,{seg_expr}\\,{expr})"
            if gains[0][0] > 0.0:
                expr = f"if(lt(t\\,{gains[0][0]:.3f})\\,{gains[0][1]:.5f}\\,{expr})"
            audio_steps.append(f"[{next_idx}:a]volume='{expr}':eval=frame{m_pre}")
        else:
            audio_steps.append(f"[{next_idx}:a]volume={blueprint.music_duck_db:.1f}dB{m_pre}")
        dropout_expr = _build_music_dropout_expr(list(getattr(blueprint, "music_dropouts", []) or []))
        if dropout_expr:
            m_drop = "[mus_drop]"
            audio_steps.append(f"{m_pre}volume='{dropout_expr}':eval=frame{m_drop}")
            m_pre = m_drop
        audio_steps.append(f"{m_pre}[a_sc]sidechaincompress=threshold=0.015:ratio=4:attack=35:release=450[mus]")
        audio_mix_labels.append(m_out)
        next_idx += 1

    inputs.extend(audio_inputs)
    filter_steps.extend(audio_steps)

    is_podcast_fmt = blueprint.target_format == "format_3_podcast"
    ln_target_i = -16.0 if is_podcast_fmt else -14.0
    ln_target_tp = -2.0  # -0.5 dB safety margin so AAC lossy encode stays <= -1.5 dBFS
    ln_target_lra = 9.0 if is_podcast_fmt else 7.0

    if fast_preview:
        loudnorm_part = "anull"
    else:
        # Build Pass-1 audio-only input list (primary [0:a] + audio_inputs, re-indexed to 0, 1, ...)
        p1_inputs: list[str] = ["-protocol_whitelist", "file,pipe", "-i", inputs[3]]
        p1_steps: list[str] = []
        p1_speech = "[0:a]"
        if music_src is not None:
            p1_steps.append("[0:a]asplit=2[a_voice][a_sc]")
            p1_speech = "[a_voice]"
        p1_mix: list[str] = [p1_speech]
        # Map audio_steps indices cleanly using dedicated index offsets starting at 1
        step_remap: dict[int, int] = {}
        (len(inputs) - len(audio_inputs))
        # Parse each `-i <path>` from audio_inputs in order
        ai_ptr = 0
        # Recompute original indices assigned to audio_inputs
        orig_idx_cursor = next_idx - sum(1 for tok in audio_inputs if tok == "-i")
        p1_cur = 1
        while ai_ptr < len(audio_inputs):
            tok = audio_inputs[ai_ptr]
            p1_inputs.append(tok)
            if tok == "-i" and ai_ptr + 1 < len(audio_inputs):
                p1_inputs.append(audio_inputs[ai_ptr + 1])
                step_remap[orig_idx_cursor] = p1_cur
                orig_idx_cursor += 1
                p1_cur += 1
                ai_ptr += 2
            else:
                ai_ptr += 1
        for st in audio_steps:
            if st == "[0:a]asplit=2[a_voice][a_sc]":
                continue
            remapped_st = re.sub(
                r"\[(\d+):a\]",
                lambda m: f"[{step_remap.get(int(m.group(1)), int(m.group(1)))}:a]",
                st,
            )
            p1_steps.append(remapped_st)
        p1_mix = list(audio_mix_labels)
        loudnorm_part = _measure_loudnorm_pass1(
            p1_inputs,
            p1_steps,
            p1_mix,
            project_dir,
            cfg,
            target_i=ln_target_i,
            target_tp=ln_target_tp,
            target_lra=ln_target_lra,
        )

    if len(audio_mix_labels) > 1:
        ln_suffix = "" if loudnorm_part == "anull" else f",{loudnorm_part}"
        filter_steps.append(
            f"{''.join(audio_mix_labels)}amix=inputs={len(audio_mix_labels)}:duration=first:dropout_transition=0:normalize=0{ln_suffix}[aout]"
        )
    else:
        filter_steps.append(f"{audio_mix_labels[0]}{loudnorm_part}[aout]")

    script_path = project_dir / "temp" / ("render_preview.fcs" if fast_preview else "render.fcs")
    script_path.write_text(";\n".join(filter_steps) + "\n", encoding="utf-8")

    pre_risk = (
        _call_with_target_format(
            audit_used_assets_for_risk,
            render_bp,
            manifest,
            project_dir,
            cfg,
            write_report=False,
            target_format=render_bp.target_format,
        )
        if gate_on
        else {"warnings": []}
    )
    has_license_risk = bool(gate_on and pre_risk.get("warnings"))
    out_filename = (
        "draft_preview.mp4"
        if fast_preview
        else ("draft_not_client_deliverable.mp4" if has_license_risk else "final_ready.mp4")
    )
    out_mp4 = project_dir / "04_output" / out_filename
    out_mp4.parent.mkdir(parents=True, exist_ok=True)
    tmp_mp4 = out_mp4.with_name(f"{out_mp4.stem}.tmp.mp4")

    fcs_flag = _ffmpeg_filter_complex_file_flag(cfg)
    map_v = "0:v" if v_label == "[0:v]" else v_label
    # 1s VBV window keeps short 2s noisy/grained shorts strictly <=12 Mbps across x264 builds
    bitrate_cap_args = (
        ["-maxrate", "8M", "-bufsize", "8M"]
        if (not fast_preview and not master_quality)
        else []
    )
    final_cmd = [str(ff), "-y"] + inputs + [
        fcs_flag,
        script_path.relative_to(project_dir).as_posix(),
        "-map",
        map_v,
        "-map",
        "[aout]",
        "-c:v",
        "libx264",
        "-preset",
        ("ultrafast" if fast_preview else ("slow" if master_quality else "veryfast")),
        "-crf",
        ("26" if fast_preview else ("16" if master_quality else "18")),
        *bitrate_cap_args,
        "-pix_fmt",
        "yuv420p",
        "-c:a",
        "aac",
        "-ar",
        "48000",
        "-b:a",
        ("128k" if fast_preview else "192k"),
        "-shortest",
        "-movflags",
        "+faststart",
        str(tmp_mp4.relative_to(project_dir).as_posix()),
    ]
    if occ_label is not None:
        final_cmd.extend(
            [
                "-map",
                occ_label,
                "-an",
                "-c:v",
                "libx264",
                "-preset",
                "ultrafast",
                "-crf",
                "23",
                "-pix_fmt",
                "yuv420p",
                "-shortest",
                str(tmp_capless.relative_to(project_dir).as_posix()),
            ]
        )
    res = run_subprocess(final_cmd, cwd=project_dir, timeout_sec=1800, cfg=cfg)
    if res.returncode != 0:
        tmp_mp4.unlink(missing_ok=True)
        tmp_capless.unlink(missing_ok=True)
        raise RuntimeError(f"Final FFmpeg composite failed: {res.stderr[-400:]}")
    replace_with_retry(tmp_mp4, out_mp4, retries=3, delay_sec=1.0)
    if occ_label is not None and tmp_capless.is_file():
        replace_with_retry(tmp_capless, capless_mp4, retries=3, delay_sec=1.0)

    # Run post-render EBUR128 + ffprobe + dense frame storyboard + visual QA tint/void audit
    raw_ref_path: Path | None = None
    for it in manifest.items:
        if it.category == "raw" and it.media_kind == "video":
            cand = project_dir / it.relative_path
            if cand.exists():
                raw_ref_path = cand
                break

    metrics = verify_rendered_output(out_mp4, project_dir, cfg, raw_ref_path=raw_ref_path)
    out_dur = float(metrics.get("duration_sec") or 0.0)
    if metrics.get("verified") and out_dur < total_tl_dur * 0.85:
        raise RuntimeError(
            f"Rendered video duration ({out_dur:.2f}s) is unexpectedly shorter than timeline ({total_tl_dur:.2f}s)."
        )
    metrics["fast_preview"] = fast_preview
    metrics["anchor_notes"] = anchor_notes
    metrics["transition_xfade_map"] = preset_xfade_log
    metrics["effects_applied"] = effects_applied_log
    risk_audit = _call_with_target_format(
        audit_used_assets_for_risk,
        render_bp,
        manifest,
        project_dir,
        cfg,
        write_report=True,
        target_format=render_bp.target_format,
    )
    metrics["license_ledger"] = str(ledger_path)
    # Record any universal_resources asset used in this render into 05_research/UNIVERSAL_RESOURCES_PROVENANCE.md
    if allow_unknown_license and not client_delivery:
        from .universal_resources import record_universal_resources_provenance

        used_ur: list[dict[str, str]] = []
        for tr_ov in render_bp.transition_overlays:
            p_tr = _call_with_target_format(
                resolve_overlay_path,
                tr_ov.overlay_ref,
                project_dir,
                cfg,
                allow_unknown_license=True,
                target_format=render_bp.target_format,
            )
            if p_tr and "universal_resources" in str(p_tr).lower():
                used_ur.append({"ref": tr_ov.overlay_ref, "path": str(p_tr)})
        for sx_it in render_bp.sfx:
            p_sx = _call_with_target_format(
                resolve_sfx_path,
                sx_it.sfx_name,
                project_dir,
                cfg,
                allow_unknown_license=True,
                target_format=render_bp.target_format,
            )
            if p_sx and "universal_resources" in str(p_sx).lower():
                used_ur.append({"ref": sx_it.sfx_name, "path": str(p_sx)})
        if render_bp.music_track:
            p_mu = _call_with_target_format(
                resolve_music_path,
                render_bp.music_track,
                project_dir,
                cfg,
                allow_unknown_license=True,
                target_format=render_bp.target_format,
            )
            if p_mu and "universal_resources" in str(p_mu).lower():
                used_ur.append({"ref": render_bp.music_track, "path": str(p_mu)})
        prov_written = record_universal_resources_provenance(render_bp.project_slug, used_ur, cfg)
        if prov_written:
            metrics["universal_resources_provenance"] = str(prov_written)
    metrics["audio_mode"] = eff_audio_mode
    metrics["output_mp4s"] = {eff_audio_mode: str(out_mp4)}
    if eff_audio_mode == "in_app" and blueprint.music_track:
        metrics["recommended_in_app_audio"] = blueprint.music_track
    for rw in risk_audit["warnings"]:
        print(f"[WARN] {rw}")
    metrics["asset_risk_warnings"] = risk_audit["warnings"]
    metrics["asset_risk_report"] = risk_audit["report_path"]
    metrics["client_deliverable"] = (not gate_on) or (not bool(risk_audit["warnings"]))
    metrics["delivery_status"] = "not_client_deliverable" if (gate_on and risk_audit["warnings"]) else "client_deliverable"
    metrics["sync_warnings"] = sync_warnings + overlay_warnings + risk_audit["warnings"]
    metrics["srt_path"] = str(srt_path)
    metrics["ass_path"] = str(ass_path)
    if not fast_preview:
        from .visual_qa import extract_spot_frames

        spot_dir = project_dir / "02_index" / "sheets" / "spot_frames"
        spot_files = extract_spot_frames(out_mp4, blueprint, spot_dir, cfg)
        metrics["spot_frames_count"] = len(spot_files)
        if remapped_words and ass_path.is_file():
            from .review import verify_caption_lanes_5fps, verify_caption_occlusion_5fps

            cap_audit = verify_caption_lanes_5fps(
                out_mp4,
                ass_path,
                render_bp,
                cfg,
                face_tracks_by_clip=face_tracks_by_clip,
                manifest=manifest,
                captionless_mp4=(capless_mp4 if capless_mp4.is_file() else None),
                contact_sheet_out=project_dir / "05_research" / "caption_smallest_clearance_sheet.jpg",
            )
            metrics["caption_5fps_audit"] = cap_audit
            metrics["face_track_coverage"] = {
                cid: {"coverage_pct": t.get("coverage_pct"), "usable_coverage_pct": t.get("usable_coverage_pct")}
                for cid, t in face_tracks_by_clip.items()
            }
            if enforce_creative_gates and any_tracked_faces and int(cap_audit.get("intersecting_frames") or 0) > 0:
                raise ValueError(
                    f"RENDER_BLOCKED: CAPTION_FACE_INTERSECTION: {cap_audit['intersecting_frames']} visible-caption frame(s) "
                    f"intersect protected face box (min_clearance={cap_audit.get('min_clearance_px')}px)."
                )
            if enforce_creative_gates and int(cap_audit.get("mic_intersecting_frames") or 0) > 0:
                raise ValueError(
                    f"RENDER_BLOCKED: CAPTION_MIC_INTERSECTION: {cap_audit['mic_intersecting_frames']} visible-caption frame(s) "
                    f"intersect 16px-padded lavalier mic box (min_mic_clearance={cap_audit.get('min_mic_clearance_px')}px)."
                )

            occ_audit = verify_caption_occlusion_5fps(
                capless_mp4 if capless_mp4.is_file() else None,
                out_mp4,
                ass_path,
                render_bp,
                cfg,
                out_csv=project_dir / "04_output" / "CAPTION_OCCLUSION.csv",
                contact_sheet_out=project_dir / "05_research" / "caption_tightest_content_sheet.jpg",
            )
            metrics["caption_occlusion_audit"] = occ_audit
            if enforce_creative_gates and not occ_audit.get("passed", True):
                raise ValueError(
                    f"RENDER_BLOCKED: CAPTION_CONTENT_OCCLUSION: {occ_audit.get('failing_frames')} frame(s) overlapped "
                    f"chart/card content (>5%) or protected face (max_edge={occ_audit.get('max_content_frac', 0.0)*100.0:.2f}%)."
                )
            from .review import audit_caption_fragmentation

            frag_audit = audit_caption_fragmentation(
                ass_path,
                render_bp,
                out_csv=project_dir / "04_output" / "CAPTION_FRAGMENTS.csv",
                with_captions_mp4=out_mp4,
                short_sheet_out=project_dir / "05_research" / "caption_short_events_sheet.jpg",
            )
            metrics["caption_fragmentation_audit"] = frag_audit
        from .review import check_glow_burst_halo, check_layout_switch_face_framing, check_transition_ghosting

        gb_audit = check_glow_burst_halo(out_mp4, render_bp, cut_overlaps=cut_overlaps, accent_hex=brand_kit.accent)
        metrics["glow_burst_halo_audit"] = gb_audit
        if enforce_creative_gates and int(gb_audit.get("failing_count") or 0) > 0:
            raise ValueError(f"RENDER_BLOCKED: GLOW_BURST_HUE_OR_HALO: {gb_audit.get('samples')}")

        lsf_audit = check_layout_switch_face_framing(out_mp4, render_bp, cfg)
        metrics["layout_switch_framing_audit"] = lsf_audit
        if enforce_creative_gates and int(lsf_audit.get("failing_count") or 0) > 0:
            raise ValueError(f"RENDER_BLOCKED: LAYOUT_SWITCH_FACE_CLIPPED: {lsf_audit.get('failures')}")

        ghost_audit = check_transition_ghosting(
            out_mp4,
            render_bp,
            cfg,
            cut_overlaps=cut_overlaps,
        )
        metrics["transition_ghosting_audit"] = ghost_audit
        if enforce_creative_gates and int(ghost_audit.get("flagged_count") or 0) > 0:
            samples_str = "; ".join(
                f"{g['label']}@{g['timestamp']}s(double_edge={g['double_edge']})"
                for g in ghost_audit.get("flagged", [])[:4]
            )
            raise ValueError(
                f"RENDER_BLOCKED: TRANSITION_GHOSTING: {ghost_audit['flagged_count']} transition(s) showed blended "
                f"double-edge ghosting: {samples_str}"
            )

        from .audio_boundaries import audit_audio_boundaries, build_speech_map

        by_id_map = manifest.by_id()
        speech_maps_audio: dict[str, dict] = {}
        primary_smap_path = project_dir / "02_index" / "speech_map.json"
        cached_primary = None
        if primary_smap_path.is_file():
            try:
                cached_primary = json.loads(primary_smap_path.read_text(encoding="utf-8"))
            except Exception:
                cached_primary = None

        seen_speech_cids: set[str] = set()
        for c in render_bp.cuts:
            if c.clip_id in seen_speech_cids:
                continue
            seen_speech_cids.add(c.clip_id)
            it = by_id_map.get(c.clip_id)
            if not it or not it.has_audio:
                continue
            if cached_primary and cached_primary.get("clip_id") == c.clip_id and cached_primary.get("db_profile"):
                speech_maps_audio[c.clip_id] = cached_primary
            else:
                src_media = project_dir / it.relative_path
                if src_media.is_file():
                    s_out = primary_smap_path if len(seen_speech_cids) == 1 else (project_dir / "02_index" / f"speech_map_{c.clip_id}.json")
                    speech_maps_audio[c.clip_id] = build_speech_map(src_media, segments, cfg, clip_id=c.clip_id, out_path=s_out)

        if speech_maps_audio and len(render_bp.cuts) > 1:
            audio_audit = audit_audio_boundaries(
                out_mp4,
                render_bp,
                speech_maps_audio,
                cfg,
                out_csv=project_dir / "04_output" / "AUDIO_BOUNDARIES.csv",
            )
            metrics["audio_boundaries_audit"] = audio_audit
            if enforce_creative_gates and any(sm.get("speech_regions") for sm in speech_maps_audio.values()) and not audio_audit["passed"]:
                fail_str = "; ".join(
                    f"join#{j['join_index']}({j['prev_cut']}->{j['next_cut']} pause={j['total_pause_sec']}s bursts={j['non_script_bursts']} {j['status']})"
                    for j in audio_audit.get("failing_joins", [])[:4]
                )
                raise ValueError(f"RENDER_BLOCKED: AUDIO_BOUNDARY_VIOLATION: {fail_str}")
    return metrics


def verify_rendered_output(
    mp4_path: Path,
    project_dir: Path,
    cfg: EditorConfig,
    *,
    raw_ref_path: Path | None = None,
) -> dict:
    """Measure output stream specs, EBUR128 loudness/true-peak, A/V sync delta, and spot-check sheet."""
    ff = cfg.ffmpeg_bin
    fp = cfg.ffprobe_bin
    if not ff or not fp or not mp4_path.exists():
        return {"verified": False}

    probe_res = run_subprocess(
        [str(fp), "-v", "quiet", "-print_format", "json", "-show_format", "-show_streams", str(mp4_path)],
        timeout_sec=20,
        cfg=cfg,
    )
    info = json.loads(probe_res.stdout or "{}")
    v_streams = [s for s in info.get("streams", []) if s.get("codec_type") == "video"]
    a_streams = [s for s in info.get("streams", []) if s.get("codec_type") == "audio"]
    v_dur = float(v_streams[0].get("duration") or 0.0) if v_streams else 0.0
    a_dur = float(a_streams[0].get("duration") or 0.0) if a_streams else 0.0
    av_delta = round(abs(v_dur - a_dur), 4)

    ebur_res = run_subprocess(
        [str(ff), "-hide_banner", "-protocol_whitelist", "file,pipe", "-i", str(mp4_path), "-af", "ebur128=peak=true", "-f", "null", "-"],
        timeout_sec=60,
        cfg=cfg,
    )
    lufs_matches = re.findall(r"I:\s*([-\d.]+)\s*LUFS", ebur_res.stderr)
    peak_matches = re.findall(r"Peak:\s*([-\d.]+)\s*dBFS", ebur_res.stderr)
    lufs = float(lufs_matches[-1]) if lufs_matches else None
    peak = float(peak_matches[-1]) if peak_matches else None

    # Create final output multi-beat inspection sheet
    out_rel = mp4_path.relative_to(project_dir).as_posix()
    sheet_cid = "draft_preview" if mp4_path.stem == "draft_preview" else "final_preview"
    out_item = MediaItem(
        clip_id=sheet_cid,
        orig_filename=mp4_path.name,
        relative_path=out_rel,
        category="raw",
        sha256="",
    )
    probe_media_item(out_item, project_dir, cfg)
    from .media_analyzer import build_contact_sheet

    sheet = build_contact_sheet(out_item, project_dir, cfg, cols=3, rows=2)
    dense_path = project_dir / "02_index" / "sheets" / f"{sheet_cid}_dense_grid.jpg"
    dense = build_dense_storyboard(mp4_path, dense_path, cfg, fps_sample=1.0, max_frames=48)
    vqa_fps = 0.5 if out_item.duration_sec > 180.0 else (1.0 if out_item.duration_sec > 60.0 else 2.0)
    vqa = audit_rendered_video_frames(mp4_path, raw_ref_path=raw_ref_path, sample_fps=vqa_fps)
    vqa_warnings = list(vqa.get("visual_warnings", []))
    vqa_passed = bool(vqa.get("visual_qa_passed", True))
    if raw_ref_path and _probe_has_audio(raw_ref_path, cfg):
        vol_res = run_subprocess(
            [str(ff), "-hide_banner", "-i", str(mp4_path), "-t", "20", "-af", "volumedetect", "-f", "null", "-"],
            timeout_sec=30,
            cfg=cfg,
        )
        mv_match = re.search(r"mean_volume:\s*([-\d.]+)\s*dB", vol_res.stderr or "")
        if mv_match and float(mv_match.group(1)) <= -80.0:
            vqa_warnings.append(f"SILENT_RENDER_AUDIO: output mean_volume={mv_match.group(1)} dB while raw source has audio.")
            vqa_passed = False
    return {
        "verified": True,
        "output_mp4": str(mp4_path),
        "width": out_item.width,
        "height": out_item.height,
        "fps": out_item.fps,
        "is_vfr": out_item.is_vfr,
        "duration_sec": out_item.duration_sec,
        "av_sync_delta_sec": av_delta,
        "integrated_lufs": lufs,
        "true_peak_db": peak,
        "preview_sheet": str(sheet) if sheet else None,
        "dense_grid": str(dense) if dense else None,
        "visual_qa_passed": vqa_passed,
        "visual_warnings": vqa_warnings,
    }


def cleanup_project(
    project_dir: Path,
    cfg: EditorConfig,
    *,
    keep_final: bool = True,
    purge_models: bool = False,
) -> list[str]:
    """Remove intermediate normalized clips and scratch temp while keeping manifest/blueprint/final MP4."""
    removed: list[str] = []
    if keep_final:
        for rel in ("temp",):
            p = project_dir / rel
            if p.exists():
                shutil.rmtree(p, ignore_errors=True)
                removed.append(str(p))
        for tmp_glob in cfg.temp_root.glob(f"*{project_dir.name}*"):
            if tmp_glob.is_dir():
                shutil.rmtree(tmp_glob, ignore_errors=True)
                removed.append(str(tmp_glob))
    if purge_models and cfg.hf_home.exists():
        shutil.rmtree(cfg.hf_home, ignore_errors=True)
        removed.append(str(cfg.hf_home))
    return removed
