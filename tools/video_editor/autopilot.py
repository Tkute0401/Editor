"""End-to-end resumable Autopilot orchestrator with visual storyboard approval loop."""

from __future__ import annotations

import argparse
import datetime as dt
import hashlib
import json
import logging
import re
from pathlib import Path
from typing import Any, Callable

import httpx

from .brief import generate_brief_and_auto_prompt
from .captions import check_blueprint_sync_warnings, format_timeline_words, time_remap
from .config import EditorConfig, atomic_write_text, load_config, redact_secrets
from .council import run_two_round_council, validate_slug
from .ingest import ingest_local_path, ingest_reference_url
from .llm_router import call_role
from .media_analyzer import analyze_manifest
from .net_safety import validate_public_url
from .planner import evaluate_target_compliance, load_reference_targets, scaffold_draft_blueprint, write_reference_targets
from .schemas import EditBlueprint, FormatType, ProjectManifest, TranscriptSegment, normalize_format_type
from .storyboard_visual import render_storyboard_html
from .transcribe import transcribe_project_speech
from .trend_research import generate_viral_trends_report
from .workflow_gates import approve_storyboard, check_storyboard_gate, revise_project_from_notes, write_storyboard_md

logger = logging.getLogger(__name__)


def _now_iso() -> str:
    return dt.datetime.now(dt.timezone.utc).isoformat()


def _load_state(state_path: Path, *, project_slug: str, target_format: str, input_signature: str) -> dict[str, Any]:
    if state_path.is_file():
        try:
            data = json.loads(state_path.read_text(encoding="utf-8"))
            if isinstance(data, dict):
                data.setdefault("stages", {})
                data.setdefault("degradation_notes", [])
                if data.get("input_signature") and data.get("input_signature") != input_signature:
                    for st_name in ("ingest", "analyze", "brief", "discover", "storyboard", "approval", "render", "review", "report"):
                        data["stages"].pop(st_name, None)
                    data["degradation_notes"] = []
                data["project_slug"] = project_slug
                data["target_format"] = target_format
                data["input_signature"] = input_signature
                return data
        except (OSError, json.JSONDecodeError) as exc:
            logger.warning("Could not load existing autopilot_state.json; starting fresh state: %s", exc)
    return {
        "project_slug": project_slug,
        "target_format": target_format,
        "input_signature": input_signature,
        "created_at": _now_iso(),
        "updated_at": _now_iso(),
        "degradation_notes": [],
        "stages": {},
    }


def _save_state(state_path: Path, state: dict[str, Any]) -> None:
    state["updated_at"] = _now_iso()
    atomic_write_text(state_path, json.dumps(state, indent=2), encoding="utf-8")


def _stage_done(state: dict[str, Any], stage: str, required_paths: list[Path] | None = None) -> bool:
    entry = (state.get("stages") or {}).get(stage)
    if not isinstance(entry, dict) or entry.get("status") != "completed":
        return False
    for p in required_paths or []:
        if not p.exists():
            return False
    return True


def _compute_input_signature(
    *,
    raw_path: Path,
    client_ig: str,
    target_format: str,
    niche: str,
    references: list[str],
) -> str:
    payload = {
        "raw_path": str(raw_path.resolve()),
        "raw_mtime": raw_path.stat().st_mtime if raw_path.exists() else 0.0,
        "client_ig": client_ig.strip().lstrip("@").lower(),
        "target_format": target_format,
        "niche": niche.strip().lower(),
        "references": list(references),
    }
    return hashlib.sha256(json.dumps(payload, sort_keys=True).encode("utf-8")).hexdigest()[:24]


def _load_manifest_or_empty(project_dir: Path, project_slug: str, target_format: FormatType) -> ProjectManifest:
    mpath = project_dir / "02_index" / "manifest.json"
    if mpath.is_file():
        return ProjectManifest.model_validate(json.loads(mpath.read_text(encoding="utf-8")))
    return ProjectManifest(project_slug=project_slug, target_format=target_format)


def _save_manifest(project_dir: Path, manifest: ProjectManifest) -> None:
    atomic_write_text(project_dir / "02_index" / "manifest.json", manifest.model_dump_json(indent=2), encoding="utf-8")


def _load_transcript(project_dir: Path) -> list[TranscriptSegment]:
    tpath = project_dir / "02_index" / "transcript.json"
    if not tpath.is_file():
        return []
    try:
        raw = json.loads(tpath.read_text(encoding="utf-8"))
        return [TranscriptSegment.model_validate(item) for item in raw if isinstance(item, dict)]
    except (OSError, json.JSONDecodeError, ValueError) as exc:
        logger.warning("Failed reading transcript.json: %s", exc)
        return []


def _load_blueprint(project_dir: Path) -> EditBlueprint:
    bp_dir = project_dir / "03_blueprint"
    bp_path = bp_dir / "edit_blueprint.json"
    if not bp_path.is_file():
        bp_path = bp_dir / "edit_blueprint_draft.json"
    if not bp_path.is_file():
        bp_path = bp_dir / "edit_blueprint.draft.json"
    if not bp_path.is_file():
        raise FileNotFoundError(f"Missing blueprint JSON in {bp_dir}")
    return EditBlueprint.model_validate(json.loads(bp_path.read_text(encoding="utf-8")))


_TRADING_EFFECT_TOKENS = (
    "candlestick",
    "liquidity_heatmap",
    "order_flow_ladder",
    "candles_draw",
    "breakout_volume",
    "liquidity_zone",
    "trading chart",
)
_ALLOWED_ZOOM_PUNCH = frozenset({"none", "punch_in", "smooth_push", "pull_back", "handheld_drift", "screen_zoom"})
_ALLOWED_TRANSITIONS = frozenset(
    {"cut", "whip", "glitch", "crossfade", "light_leak", "blur_through", "flash_white", "zoom_in", "dissolve", "wipe_clean", "glow_burst"}
)
_ALLOWED_CROP_MODES = frozenset({"face_focus", "center_fill", "fit_blur_pad"})


def _validate_council_proposal(
    *,
    seat: str,
    note_text: str,
    edit: dict[str, Any] | None,
    niche: str,
    blueprint: EditBlueprint,
) -> tuple[bool, str]:
    """Validate a council note/edit against AGENTS.md quality guardrails and brief niche."""
    low_niche = (niche or "").lower()
    is_trading = any(t in low_niche for t in ("trading", "forex", "nifty", "stock", "crypto", "finance", "invest"))
    combined = f"{note_text} {json.dumps(edit or {})}".lower()

    if (not is_trading) and any(tok in combined for tok in _TRADING_EFFECT_TOKENS):
        return False, f"Off-niche conflict (AGENTS.md #2): trading-chart visual rejected on '{niche or 'general'}' brief."

    if "over caption" in combined or "cover caption" in combined or (
        isinstance(edit, dict) and edit.get("field") == "card_y_anchor" and str(edit.get("value") or "").lower() == "bottom"
    ):
        return False, "AGENTS.md #4 conflict: bottom card/overlay collides with active caption lane."

    if edit:
        field = str(edit.get("field") or "").strip()
        val = str(edit.get("value") or "").strip()
        c_idx = edit.get("cut_index")
        if not isinstance(c_idx, int) or c_idx < 1 or c_idx > len(blueprint.cuts):
            return False, f"Invalid cut_index '{c_idx}' outside blueprint range 1..{len(blueprint.cuts)}."
        if field == "zoom_punch" and val not in _ALLOWED_ZOOM_PUNCH:
            return False, f"Unsupported zoom_punch '{val}'."
        if field == "transition_in" and val not in _ALLOWED_TRANSITIONS:
            return False, f"Unsupported transition_in '{val}'."
        if field == "crop_mode" and val not in _ALLOWED_CROP_MODES:
            return False, f"Unsupported crop_mode '{val}'."
    return True, "ok"


def _run_council_storyboard_stage(
    project_dir: Path,
    blueprint: EditBlueprint,
    manifest_or_cfg: Any = None,
    segments: list[TranscriptSegment] | None = None,
    *,
    niche: str = "",
    cfg: EditorConfig | None = None,
    local_only: bool = False,
) -> dict[str, Any]:
    """
    Execute Phase 1.6b two-round council protocol (Round 1 proposals w/ 1 retry + snap,
    Round 2 lead merge w/ deterministic fallback, sequential validated apply, critique loop <=3 iters)
    while keeping `edit_blueprint_draft.json` and delegating calls via `autopilot.call_role`.
    """
    manifest_obj: ProjectManifest | None = None
    if isinstance(manifest_or_cfg, EditorConfig):
        if cfg is None:
            cfg = manifest_or_cfg
    elif isinstance(manifest_or_cfg, ProjectManifest):
        manifest_obj = manifest_or_cfg
    cfg = cfg or load_config()

    if manifest_obj is None:
        m_p = project_dir / "02_index" / "manifest.json"
        if m_p.is_file():
            try:
                manifest_obj = ProjectManifest.model_validate_json(m_p.read_text(encoding="utf-8"))
            except (OSError, ValueError) as exc:
                logger.warning("Could not load manifest for council stage: %s", exc)

    if segments is None:
        t_p = project_dir / "02_index" / "transcript.json"
        if t_p.is_file():
            try:
                raw_tr = json.loads(t_p.read_text(encoding="utf-8"))
                if isinstance(raw_tr, list):
                    segments = [TranscriptSegment.model_validate(s) for s in raw_tr if isinstance(s, dict)]
            except (OSError, ValueError) as exc:
                logger.warning("Could not load transcript for council stage: %s", exc)

    return run_two_round_council(
        project_dir,
        blueprint,
        manifest_obj,
        segments,
        niche=niche,
        cfg=cfg,
        local_only=local_only,
        llm_call_fn=call_role,
    )


def _write_delivery_report(
    project_dir: Path,
    *,
    project_slug: str,
    blueprint: EditBlueprint,
    manifest: ProjectManifest,
    storyboard_res: dict[str, Any],
    render_res: dict[str, Any],
    review_res: dict[str, Any],
    degradation_notes: list[str],
) -> Path:
    out_md = project_dir / "04_output" / "DELIVERY_REPORT.md"
    out_md.parent.mkdir(parents=True, exist_ok=True)
    refs = [it for it in manifest.items if it.category == "reference"]
    ref_lines = [f"- `{it.clip_id}` ({it.source or 'local'} | {it.source_url or it.orig_filename})" for it in refs] or [
        "- None (baseline pipeline pacing targets)"
    ]
    qa_verdict = str(review_res.get("verdict") or "NOT RUN")
    metrics = storyboard_res.get("metrics") or {}
    lines = [
        f"# Delivery Report — `{project_slug}`",
        "",
        f"- **Generated**: `{_now_iso()}`",
        f"- **Format**: `{blueprint.target_format}` ({blueprint.width}x{blueprint.height}@{blueprint.fps}fps)",
        f"- **Duration / Cuts**: `{metrics.get('duration_sec', 0.0)}s` across `{len(blueprint.cuts)}` cuts",
        f"- **Output MP4**: `{render_res.get('output_mp4') or (project_dir / '04_output' / 'final_ready.mp4')}`",
        f"- **Audio Mode / Bed**: `{getattr(blueprint, 'audio_mode', 'bake')}` | `{blueprint.music_track or 'none'}` (ducked `{blueprint.music_duck_db} dB`)",
        f"- **In-App Audio Guide**: {'Add track in Instagram app at posting' if getattr(blueprint, 'audio_mode', 'bake') in {'in_app', 'both'} else 'Baked into MP4'}",
        f"- **QA Verdict (`REVIEW.md`)**: `{qa_verdict}`",
        f"- **Storyboard HTML SHA-256**: `{storyboard_res.get('html_sha256', '')}`",
        "",
        "## References Used",
        *ref_lines,
        "",
        "## Notes",
        *(["- " + n for n in degradation_notes] if degradation_notes else ["- Clean end-to-end autopilot execution."]),
        "",
    ]
    atomic_write_text(out_md, "\n".join(lines), encoding="utf-8")
    return out_md


def _print_storyboard_prompt_info(sb_res: dict[str, Any], project_slug: str) -> None:
    print(f"[Autopilot] Visual Storyboard: {sb_res['html_path']}")
    print(f"[Autopilot] Storyboard HTML SHA-256: {sb_res['html_sha256']}")
    if sb_res.get("md_sha256"):
        print(f"[Autopilot] Storyboard MD SHA-256: {sb_res['md_sha256']}")
    print(f"[Autopilot] Approve CLI: python -m tools.video_editor.cli approve-storyboard --project {project_slug}")


def run_autopilot(
    *,
    project_slug: str,
    raw_path: str | Path,
    client_ig: str = "",
    target_format: str = "format_1_shorts",
    niche: str = "",
    references: list[str] | None = None,
    music: str = "",
    audio_mode: str = "bake",
    strict_targets: bool = False,
    no_wait: bool = False,
    local_only: bool = False,
    cfg: EditorConfig | None = None,
    input_fn: Callable[[str], str] | None = None,
    render_fn: Callable[..., dict[str, Any]] | None = None,
    review_fn: Callable[..., dict[str, Any]] | None = None,
    discover_fn: Callable[..., dict[str, Any]] | None = None,
) -> dict[str, Any]:
    """Run the end-to-end resumable autopilot pipeline with storyboard approval gate."""
    cfg = cfg or load_config()
    slug = validate_slug(project_slug)
    fmt_norm = str(normalize_format_type(target_format) or "format_1_shorts")
    if fmt_norm not in {"format_1_shorts", "format_2_youtube", "format_3_podcast", "format_4_faceless"}:
        raise ValueError(f"Unsupported format '{target_format}'.")
    fmt: FormatType = fmt_norm  # type: ignore[assignment]

    raw_src = Path(raw_path)
    refs_in = [str(r).strip() for r in (references or []) if str(r).strip()]
    project_dir = (cfg.projects_root / slug).resolve()
    if not project_dir.is_relative_to(cfg.projects_root.resolve()):
        raise ValueError(f"Project directory escapes projects_root for '{slug}'.")
    project_dir.mkdir(parents=True, exist_ok=True)

    input_sig = _compute_input_signature(
        raw_path=raw_src,
        client_ig=client_ig,
        target_format=fmt,
        niche=niche,
        references=refs_in,
    )
    state_path = project_dir / "autopilot_state.json"
    state = _load_state(state_path, project_slug=slug, target_format=fmt, input_signature=input_sig)
    degradation_notes: list[str] = list(state.get("degradation_notes") or [])

    # 1. Stage: INGEST
    manifest_path = project_dir / "02_index" / "manifest.json"
    if _stage_done(state, "ingest", [manifest_path]):
        manifest = _load_manifest_or_empty(project_dir, slug, fmt)
    else:
        manifest = _load_manifest_or_empty(project_dir, slug, fmt)
        added_raw = ingest_local_path(raw_src, project_dir, "raw", manifest)
        if not added_raw and not any(it.category == "raw" for it in manifest.items):
            raise FileNotFoundError(f"No supported raw media found at {raw_src}")
        ref_errors: list[str] = []
        for ref_item in refs_in:
            if re.match(r"^https?://", ref_item, re.I):
                safe_url = validate_public_url(ref_item, allow_http=True)
                try:
                    ingest_reference_url(safe_url, project_dir, manifest, cfg)
                except (RuntimeError, OSError, ValueError, httpx.HTTPError) as exc:
                    msg = f"Operator reference URL fetch failed ({safe_url}): {redact_secrets(str(exc), cfg)}"
                    logger.warning(msg)
                    ref_errors.append(msg)
                    degradation_notes.append(msg)
            else:
                local_ref = Path(ref_item)
                if local_ref.exists():
                    ingest_local_path(local_ref, project_dir, "reference", manifest)
                else:
                    msg = f"Operator reference path not found: {ref_item}"
                    logger.warning(msg)
                    ref_errors.append(msg)
                    degradation_notes.append(msg)
        _save_manifest(project_dir, manifest)
        state["stages"]["ingest"] = {
            "status": "completed",
            "completed_at": _now_iso(),
            "raw_count": len([it for it in manifest.items if it.category == "raw"]),
            "ref_count": len([it for it in manifest.items if it.category == "reference"]),
            "ref_errors": ref_errors,
        }
        state["degradation_notes"] = degradation_notes
        _save_state(state_path, state)

    # 2. Stage: ANALYZE
    transcript_path = project_dir / "02_index" / "transcript.json"
    if _stage_done(state, "analyze", [manifest_path]) and transcript_path.is_file():
        segments = _load_transcript(project_dir)
    else:
        try:
            analysis = analyze_manifest(manifest, project_dir, cfg)
            atomic_write_text(project_dir / "02_index" / "analysis.json", json.dumps(analysis, indent=2))
            _save_manifest(project_dir, manifest)
        except (OSError, RuntimeError, ValueError) as exc:
            msg = f"Media probe fallback triggered during analyze: {exc}"
            logger.warning(msg)
            degradation_notes.append(msg)

        if transcript_path.is_file():
            segments = _load_transcript(project_dir)
        else:
            try:
                segments = transcribe_project_speech(manifest, project_dir, cfg)
            except (OSError, RuntimeError, ValueError) as exc:
                msg = f"Speech transcription unavailable; continuing with empty transcript: {exc}"
                logger.warning(msg)
                degradation_notes.append(msg)
                segments = []
                atomic_write_text(transcript_path, "[]\n", encoding="utf-8")

        raw_clips = [it for it in manifest.items if it.category == "raw" and it.media_kind == "video"]
        if raw_clips and segments and cfg.ffmpeg_bin:
            raw_fp = project_dir / raw_clips[0].relative_path
            if raw_fp.is_file():
                try:
                    from .audio_boundaries import filter_director_takes

                    dt_res = filter_director_takes(segments, raw_fp, cfg)
                    atomic_write_text(
                        project_dir / "02_index" / "director_takes.json",
                        json.dumps(
                            {
                                "median_speech_db": dt_res["median_speech_db"],
                                "cutoff_db": dt_res["cutoff_db"],
                                "director_segments": dt_res["director_segments"],
                            },
                            indent=2,
                        ),
                        encoding="utf-8",
                    )
                    if dt_res.get("director_segments") and dt_res.get("speaker_segments"):
                        segments = list(dt_res["speaker_segments"])
                except (OSError, RuntimeError, ValueError) as exc:
                    logger.warning("Director-take separation skipped during analyze: %s", exc)

        state["stages"]["analyze"] = {
            "status": "completed",
            "completed_at": _now_iso(),
            "segments_count": len(segments),
        }
        state["degradation_notes"] = degradation_notes
        _save_state(state_path, state)

    # 3. Stage: BRIEF
    brief_md = project_dir / "02_index" / "VIDEO_BRIEF.md"
    auto_prompt_md = project_dir / "00_brief" / "AUTO_PROMPT.md"
    if _stage_done(state, "brief", [brief_md, auto_prompt_md]):
        brief_res = {"ok": True, "cached": True, "video_brief_md": str(brief_md), "auto_prompt_md": str(auto_prompt_md), "summary": {}}
    else:
        brief_res = generate_brief_and_auto_prompt(
            project_dir,
            manifest,
            cfg,
            segments=segments,
            niche=niche,
            client_ig=client_ig,
            target_format=fmt,
            local_only=local_only,
        )
        state["stages"]["brief"] = {
            "status": "completed",
            "completed_at": _now_iso(),
            "cache_key": brief_res["cache_key"],
            "mode": brief_res.get("mode", "cached"),
        }
        _save_state(state_path, state)

    eff_niche = niche.strip() or str((brief_res.get("summary") or {}).get("niche") or "general")

    # 4. Stage: DISCOVER (Phase 1 uses operator-supplied references; Phase 2 plugs discovery.py here)
    if _stage_done(state, "discover"):
        disc_res = dict((state.get("stages") or {}).get("discover") or {})
    else:
        if discover_fn is not None:
            try:
                disc_res = dict(
                    discover_fn(
                        project_dir=project_dir,
                        manifest=manifest,
                        cfg=cfg,
                        niche=eff_niche,
                        client_ig=client_ig,
                        references=refs_in,
                        local_only=local_only,
                    )
                    or {}
                )
            except (RuntimeError, OSError, ValueError, httpx.HTTPError) as exc:
                msg = f"Discovery failed safely ({redact_secrets(str(exc), cfg)}); continuing with available references."
                logger.warning(msg)
                degradation_notes.append(msg)
                disc_res = {"ok": False, "error": msg, "mode": "degraded"}
        else:
            ref_cnt = len([it for it in manifest.items if it.category == "reference"])
            disc_res = {
                "ok": True,
                "mode": "operator_references_only",
                "refs_used": ref_cnt,
            }

        ref_dir = project_dir / "00_reference"
        if ref_dir.is_dir() and any(ref_dir.rglob("*.mp4")) and not (project_dir / "02_index" / "style_targets.json").is_file():
            try:
                from .ig_style import aggregate_style_profile

                st_res = aggregate_style_profile(ref_dir, cfg, local_only=True)
                st_src = Path(str(st_res.get("style_targets_json") or ""))
                if st_src.is_file():
                    atomic_write_text(project_dir / "02_index" / "style_targets.json", st_src.read_text(encoding="utf-8"))
            except (OSError, RuntimeError, ValueError) as exc:
                logger.warning("Reference style aggregation skipped cleanly: %s", exc)

        try:
            generate_viral_trends_report(
                cfg.resolve_reference_ig_read_dir(project_dir),
                project_dir / "05_research",
                cfg,
                niche=eff_niche,
                target_format=fmt,
                local_only=local_only,
                project_dir=project_dir,
            )
        except (OSError, RuntimeError, ValueError, httpx.HTTPError) as exc:
            logger.warning("Trend report generation skipped cleanly: %s", exc)

        state["stages"]["discover"] = {"status": "completed", "completed_at": _now_iso(), **disc_res}
        state["degradation_notes"] = degradation_notes
        _save_state(state_path, state)

    # 5. Stage: PLAN (Stateful Revisions: preserve existing edit_blueprint.json on resume)
    main_bp_path = project_dir / "03_blueprint" / "edit_blueprint.json"
    if _stage_done(state, "plan", [main_bp_path]) or main_bp_path.is_file():
        blueprint = _load_blueprint(project_dir)
        state["stages"]["plan"] = {
            "status": "completed",
            "completed_at": state.get("stages", {}).get("plan", {}).get("completed_at") or _now_iso(),
            "cuts_count": len(blueprint.cuts),
            "reused_existing": True,
        }
        _save_state(state_path, state)
    else:
        blueprint, _draft_p, words_txt_p = scaffold_draft_blueprint(project_dir, manifest, segments, cfg)
        eff_am = audio_mode if audio_mode in {"bake", "in_app", "both"} else "bake"
        bp_updates: dict[str, Any] = {"audio_mode": eff_am}
        if music.strip():
            mus_val = music.strip()
            if mus_val.lower().startswith(("http://", "https://")):
                validate_public_url(mus_val)
                aud_dir = project_dir / "01_input" / "audio"
                aud_dir.mkdir(parents=True, exist_ok=True)
                ext = Path(mus_val.split("?", 1)[0]).suffix or ".mp3"
                dest = aud_dir / f"operator_music_{hashlib.sha256(mus_val.encode('utf-8')).hexdigest()[:8]}{ext}"
                if not dest.is_file():
                    with httpx.Client(timeout=30.0, follow_redirects=False) as hc:
                        resp = hc.get(validate_public_url(mus_val))
                        resp.raise_for_status()
                        tmp_m = dest.with_suffix(dest.suffix + ".tmp")
                        tmp_m.write_bytes(resp.content)
                        tmp_m.replace(dest)
                bp_updates["music_track"] = dest.name
            else:
                bp_updates["music_track"] = mus_val
        blueprint = blueprint.model_copy(update=bp_updates)
        atomic_write_text(main_bp_path, blueprint.model_dump_json(indent=2), encoding="utf-8")
        write_reference_targets(project_dir, manifest, cfg=cfg)
        state["stages"]["plan"] = {
            "status": "completed",
            "completed_at": _now_iso(),
            "cuts_count": len(blueprint.cuts),
            "timeline_words": str(words_txt_p),
            "reused_existing": False,
        }
        _save_state(state_path, state)

    # 6. Stage: COUNCIL
    csb_path = project_dir / "03_blueprint" / "council_storyboard.json"
    if _stage_done(state, "council", [csb_path]):
        try:
            council_sb = json.loads(csb_path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError) as exc:
            logger.warning("Re-running council stage because council_storyboard.json unreadable: %s", exc)
            council_sb = _run_council_storyboard_stage(project_dir, blueprint, manifest, segments, niche=eff_niche, cfg=cfg, local_only=local_only)
    else:
        council_sb = _run_council_storyboard_stage(project_dir, blueprint, manifest, segments, niche=eff_niche, cfg=cfg, local_only=local_only)
        blueprint = _load_blueprint(project_dir)
        state["stages"]["council"] = {
            "status": "completed",
            "completed_at": _now_iso(),
            "mode": council_sb.get("mode"),
            "seat_count": council_sb.get("seat_count"),
            "edits_applied": len(council_sb.get("beat_diffs") or []),
            "rejected_notes": len(council_sb.get("rejected_notes") or []),
        }
        _save_state(state_path, state)

    # 7. Stage: STORYBOARD (build storyboard.md + storyboard.html)
    sb_md_path = project_dir / "03_blueprint" / "storyboard.md"
    sb_html_path = project_dir / "03_blueprint" / "storyboard.html"
    if _stage_done(state, "storyboard", [sb_md_path, sb_html_path]):
        remapped = time_remap(segments, blueprint.cuts)
        sb_res = {
            "ok": True,
            "html_path": str(sb_html_path),
            "html_sha256": hashlib.sha256(sb_html_path.read_bytes()).hexdigest(),
            "md_path": str(sb_md_path),
            "md_sha256": hashlib.sha256(sb_md_path.read_bytes()).hexdigest(),
            "panel_count": len(blueprint.cuts),
            "metrics": state.get("stages", {}).get("storyboard", {}).get("metrics") or {},
        }
    else:
        remapped = time_remap(segments, blueprint.cuts)
        write_storyboard_md(project_dir, blueprint, manifest, remapped, cfg=cfg, transcript_segments=segments)
        sb_res = render_storyboard_html(
            project_dir,
            blueprint,
            manifest,
            remapped,
            cfg,
            extra_context={
                "council_mode": council_sb.get("mode"),
                "council_note": council_sb.get("summary_note"),
                "degradation_notes": degradation_notes,
                "strict_targets": strict_targets,
            },
        )
        state["stages"]["storyboard"] = {
            "status": "completed",
            "completed_at": _now_iso(),
            "html_path": sb_res["html_path"],
            "html_sha256": sb_res["html_sha256"],
            "md_sha256": sb_res["md_sha256"],
            "metrics": sb_res["metrics"],
        }
        _save_state(state_path, state)

    _print_storyboard_prompt_info(sb_res, slug)

    # 8. Stage: APPROVAL LOOP
    already_approved = False
    try:
        check_storyboard_gate(project_dir)
        already_approved = True
    except ValueError:
        already_approved = False

    if no_wait:
        if not already_approved:
            state["stages"]["approval"] = {
                "status": "awaiting_approval",
                "updated_at": _now_iso(),
                "html_sha256": sb_res["html_sha256"],
            }
            _save_state(state_path, state)
        return {
            "ok": True,
            "status": "awaiting_approval",
            "project_slug": slug,
            "project_dir": str(project_dir),
            "storyboard_html": sb_res["html_path"],
            "html_sha256": sb_res["html_sha256"],
            "md_sha256": sb_res["md_sha256"],
            "state": state,
        }

    if not already_approved:
        prompt_reader = input_fn or input
        revisions_applied = 0
        while True:
            try:
                ans_raw = prompt_reader("Approve? [y/N/notes]: ")
            except EOFError:
                ans_raw = "n"
            ans = str(ans_raw or "").strip()
            low = ans.lower()
            if low in {"y", "yes"}:
                app_path = approve_storyboard(project_dir)
                state["stages"]["approval"] = {
                    "status": "completed",
                    "approved_at": _now_iso(),
                    "storyboard_approved": str(app_path),
                    "revisions_applied": revisions_applied,
                }
                _save_state(state_path, state)
                break
            if low in {"", "n", "no"}:
                state["stages"]["approval"] = {
                    "status": "deferred",
                    "updated_at": _now_iso(),
                    "revisions_applied": revisions_applied,
                }
                _save_state(state_path, state)
                return {
                    "ok": True,
                    "status": "not_approved",
                    "project_slug": slug,
                    "project_dir": str(project_dir),
                    "storyboard_html": sb_res["html_path"],
                    "html_sha256": sb_res["html_sha256"],
                    "md_sha256": sb_res["md_sha256"],
                    "state": state,
                }

            # Free-text revision notes -> revise blueprint without rendering, regenerate storyboard, re-ask
            revise_project_from_notes(project_dir, ans, cfg, local_only=local_only, rerender=False)
            revisions_applied += 1
            blueprint = _load_blueprint(project_dir)
            remapped = time_remap(segments, blueprint.cuts)
            atomic_write_text(project_dir / "02_index" / "timeline_words.txt", format_timeline_words(remapped))
            check_blueprint_sync_warnings(blueprint, remapped, manifest)
            write_storyboard_md(project_dir, blueprint, manifest, remapped, cfg=cfg, transcript_segments=segments)
            sb_res = render_storyboard_html(
                project_dir,
                blueprint,
                manifest,
                remapped,
                cfg,
                extra_context={
                    "council_mode": council_sb.get("mode"),
                    "council_note": council_sb.get("summary_note"),
                    "degradation_notes": degradation_notes,
                },
            )
            state["stages"]["storyboard"] = {
                "status": "completed",
                "completed_at": _now_iso(),
                "html_path": sb_res["html_path"],
                "html_sha256": sb_res["html_sha256"],
                "md_sha256": sb_res["md_sha256"],
                "metrics": sb_res["metrics"],
            }
            for downstream in ("approval", "render", "review", "report"):
                state["stages"].pop(downstream, None)
            _save_state(state_path, state)
            _print_storyboard_prompt_info(sb_res, slug)
    else:
        state["stages"]["approval"] = {
            "status": "completed",
            "approved_at": state.get("stages", {}).get("approval", {}).get("approved_at") or _now_iso(),
            "storyboard_approved": str(project_dir / "03_blueprint" / "storyboard.approved"),
        }
        _save_state(state_path, state)

    # 9. Stage: RENDER (--client-delivery + strict hash gate; never bypassed)
    check_storyboard_gate(project_dir)
    if strict_targets:
        tgt_eval = evaluate_target_compliance(
            blueprint,
            load_reference_targets(project_dir, manifest),
            strict_targets=True,
        )
        if not tgt_eval.get("passed"):
            msg = "; ".join(tgt_eval.get("warnings") or ["Pacing targets missed"])
            state["stages"]["render"] = {"status": "failed", "completed_at": _now_iso(), "error": msg}
            _save_state(state_path, state)
            return {
                "ok": False,
                "status": "targets_missed",
                "error": msg,
                "warnings": list(tgt_eval.get("warnings") or []),
                "project_slug": slug,
                "project_dir": str(project_dir),
                "storyboard_html": sb_res["html_path"],
                "state": state,
            }
    out_final = project_dir / "04_output" / "final_ready.mp4"
    if _stage_done(state, "render", [out_final]):
        render_res = dict((state.get("stages") or {}).get("render") or {})
    else:
        if render_fn is not None:
            render_res = dict(
                render_fn(
                    blueprint=blueprint,
                    manifest=manifest,
                    segments=segments,
                    project_dir=project_dir,
                    cfg=cfg,
                    client_delivery=True,
                    skip_storyboard_gate=False,
                )
                or {}
            )
        else:
            from .cli import cmd_render

            ns = argparse.Namespace(
                project=slug,
                blueprint=None,
                rerender=False,
                yes_ffmpeg_cards=True,
                fast_preview=False,
                draft_720p=False,
                master_quality=False,
                hook_only=False,
                strict=bool(strict_targets),
                client_delivery=True,
                allow_unknown_license=True,
                skip_storyboard_gate=False,
                no_p0_effects_tracks=False,
                music=getattr(blueprint, "music_track", None),
                audio_mode=getattr(blueprint, "audio_mode", audio_mode),
                strict_targets=bool(strict_targets),
            )
            rc = cmd_render(ns)
            if rc != 0:
                state["stages"]["render"] = {"status": "failed", "completed_at": _now_iso(), "returncode": rc}
                _save_state(state_path, state)
                return {
                    "ok": False,
                    "status": "render_blocked",
                    "project_slug": slug,
                    "project_dir": str(project_dir),
                    "storyboard_html": sb_res["html_path"],
                    "state": state,
                }
            render_res = {"ok": True, "output_mp4": str(out_final)}
        state["stages"]["render"] = {"status": "completed", "completed_at": _now_iso(), **render_res}
        _save_state(state_path, state)

    # 10. Stage: REVIEW
    review_md = project_dir / "04_output" / "REVIEW.md"
    if _stage_done(state, "review", [review_md]):
        review_res = dict((state.get("stages") or {}).get("review") or {})
    else:
        if review_fn is not None:
            review_res = dict(
                review_fn(
                    project_dir=project_dir,
                    blueprint=blueprint,
                    manifest=manifest,
                    cfg=cfg,
                    segments=segments,
                    local_only=local_only,
                )
                or {}
            )
        else:
            from .review import run_creative_review

            mp4_target = Path(str(render_res.get("output_mp4") or out_final))
            review_res = run_creative_review(
                project_dir,
                blueprint,
                manifest,
                cfg,
                segments=segments,
                mp4_path=mp4_target if mp4_target.is_file() else None,
                allow_remote_vision=not local_only,
                stratified_passes=True,
            )
        state["stages"]["review"] = {
            "status": "completed",
            "completed_at": _now_iso(),
            "verdict": review_res.get("verdict", "PASS"),
            "review_md": str(review_md),
        }
        _save_state(state_path, state)

    # 11. Stage: DELIVERY REPORT
    report_path = _write_delivery_report(
        project_dir,
        project_slug=slug,
        blueprint=blueprint,
        manifest=manifest,
        storyboard_res=sb_res,
        render_res=render_res,
        review_res=review_res,
        degradation_notes=degradation_notes,
    )
    state["stages"]["report"] = {
        "status": "completed",
        "completed_at": _now_iso(),
        "report_md": str(report_path),
    }
    _save_state(state_path, state)

    return {
        "ok": True,
        "status": "completed",
        "project_slug": slug,
        "project_dir": str(project_dir),
        "storyboard_html": sb_res["html_path"],
        "html_sha256": sb_res["html_sha256"],
        "output_mp4": render_res.get("output_mp4") or str(out_final),
        "review_md": str(review_md),
        "delivery_report": str(report_path),
        "state": state,
    }
