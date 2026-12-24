"""CLI entrypoint for preflight, ingestion, analysis, stock sourcing, rendering, tweaks, and cleanup."""

from __future__ import annotations

import argparse
from dataclasses import replace
import inspect
import json
import logging
import shutil
import sys
from pathlib import Path
from typing import Any

from .config import atomic_write_text, load_config, redact_secrets
from .global_library import pull_global_asset, scan_global_library, search_global_library, stage_library_asset_to_project
from .ingest import ingest_drive_url, ingest_local_path, ingest_reference_url
from .media_analyzer import analyze_manifest
from .preflight import run_interactive_env_setup, run_preflight, sync_video_editor_skills
from .render_ffmpeg import cleanup_project, render_final_mp4
from .schemas import CacheKey, EditBlueprint, EditCut, FormatType, ProjectManifest, TranscriptSegment, normalize_format_type, render_edit_summary
from .stock_finder import fetch_stock_broll
from .transcribe import transcribe_project_speech

VALID_FORMATS: tuple[str, ...] = (
    "format_1_shorts",
    "format_2_youtube",
    "format_3_podcast",
    "format_4_faceless",
)


def _call_with_target_format(fn: Any, *args: Any, target_format: FormatType, **kwargs: Any) -> Any:
    """Pass `target_format` when supported by `fn` signature (cross-milestone safe)."""
    try:
        sig = inspect.signature(fn)
        if "target_format" in sig.parameters or any(
            p.kind == inspect.Parameter.VAR_KEYWORD for p in sig.parameters.values()
        ):
            kwargs["target_format"] = target_format
    except (ValueError, TypeError):
        pass  # Target helper does not expose inspectable signature
    return fn(*args, **kwargs)


def _setup_logger(project_dir: Path) -> logging.Logger:
    log_dir = project_dir / "logs"
    log_dir.mkdir(parents=True, exist_ok=True)
    logger = logging.getLogger(f"video_editor.{project_dir.name}")
    logger.setLevel(logging.INFO)
    if not logger.handlers:
        fh = logging.FileHandler(log_dir / "run.log", encoding="utf-8")
        fh.setFormatter(logging.Formatter("%(asctime)s [%(levelname)s] %(message)s"))
        logger.addHandler(fh)
    return logger


def _load_or_init_manifest(project_dir: Path, slug: str, target_format: FormatType) -> ProjectManifest:
    mpath = project_dir / "02_index" / "manifest.json"
    if mpath.exists():
        return ProjectManifest.model_validate(json.loads(mpath.read_text(encoding="utf-8")))
    return ProjectManifest(project_slug=slug, target_format=target_format)


def _save_manifest(project_dir: Path, manifest: ProjectManifest) -> None:
    atomic_write_text(project_dir / "02_index" / "manifest.json", manifest.model_dump_json(indent=2))


def cmd_preflight(args: argparse.Namespace) -> int:
    if args.sync_skills:
        ok = sync_video_editor_skills()
        print("Synced canonical skills/ SKILL.md files to external skills dir." if ok else "Canonical skills/video-editor/SKILL.md not found.")
        if not ok:
            return 1
    if args.setup:
        run_interactive_env_setup()
    cfg = load_config()
    report = run_preflight(cfg, with_voxcpm=args.with_voxcpm)
    for line in report.info:
        print(f"[INFO] {line}")
    for line in report.warnings:
        print(f"[WARN] {line}")
    for line in report.errors:
        print(f"[ERROR] {line}")
    return 0 if report.ok else 1


def _normalize_and_validate_format(fmt: str) -> FormatType:
    norm = str(normalize_format_type(fmt) or "").strip()
    if norm not in VALID_FORMATS:
        raise ValueError(
            f"Unsupported format '{fmt}'. Supported formats: {', '.join(VALID_FORMATS)}."
        )
    return norm  # type: ignore[return-value]


def cmd_ingest(args: argparse.Namespace) -> int:
    fmt = _normalize_and_validate_format(args.format)
    cfg = load_config()
    project_dir = cfg.projects_root / args.project
    project_dir.mkdir(parents=True, exist_ok=True)
    logger = _setup_logger(project_dir)
    manifest = _load_or_init_manifest(project_dir, args.project, fmt)

    print(f"[Stage 1/4] Ingesting assets for '{args.project}'...")
    for raw_dir in args.raw_dir or []:
        ingest_local_path(Path(raw_dir), project_dir, "raw", manifest)
    for broll_dir in args.broll_dir or []:
        ingest_local_path(Path(broll_dir), project_dir, "broll_drive", manifest)
    for url in args.drive_raw or []:
        ingest_drive_url(url, project_dir, "raw", manifest, cfg)
    for url in args.drive_broll or []:
        ingest_drive_url(url, project_dir, "broll_drive", manifest, cfg)
    for ref_local in args.reference or []:
        ingest_local_path(Path(ref_local), project_dir, "reference", manifest)
    for ref_url in args.ref_url or []:
        ingest_reference_url(ref_url, project_dir, manifest, cfg)

    _save_manifest(project_dir, manifest)
    logger.info("Ingested %d total media items.", len(manifest.items))
    print(f"Ingested complete: {len(manifest.items)} items saved in {project_dir / '02_index' / 'manifest.json'}")
    return 0


def cmd_analyze(args: argparse.Namespace) -> int:
    fmt = _normalize_and_validate_format(args.format)
    cfg = load_config()
    project_dir = cfg.projects_root / args.project
    manifest = _load_or_init_manifest(project_dir, args.project, fmt)

    brief_text = Path(args.brief_file).read_text(encoding="utf-8") if args.brief_file else (args.brief or "")
    ck_path = project_dir / "02_index" / "cache_key.json"
    new_key = CacheKey.compute(brief_text, manifest.target_format, manifest.items)
    skip_raw = False
    if not args.force and ck_path.exists():
        old_key = CacheKey.model_validate(json.loads(ck_path.read_text(encoding="utf-8")))
        if old_key == new_key and (project_dir / "02_index" / "transcript.json").exists():
            print("[Stage 1/4] Cache key unchanged; reusing existing contact sheets & transcript.")
            skip_raw = True

    segments: list[Any] = []
    if not skip_raw:
        print("[Stage 1/4] Probing media & building contact-sheet keyframes...")
        analysis = analyze_manifest(manifest, project_dir, cfg)
        _save_manifest(project_dir, manifest)
        atomic_write_text(project_dir / "02_index" / "analysis.json", json.dumps(analysis, indent=2))

        if args.srt:
            from .transcribe import import_srt_to_transcript

            segments = import_srt_to_transcript(Path(args.srt), project_dir)
        else:
            print(f"[Stage 1/4] Transcribing speech on {'CUDA' if run_preflight(cfg).cuda_available else f'CPU ({cfg.whisper_model_cpu} {cfg.whisper_compute_cpu})'}...")
            segments = transcribe_project_speech(
                manifest,
                project_dir,
                cfg,
                language=args.language or None,
                cleanup_with_llm=bool(getattr(args, "cleanup_hinglish", False)),
            )
        atomic_write_text(ck_path, new_key.model_dump_json(indent=2))
        print(f"Indexed {len(manifest.items)} assets and {len(segments)} transcript segments.")

    # Phase 1.5: Optional IG profile/reel editing style & post intent analysis
    ig_target = str(getattr(args, "ig_target", "") or "").strip()
    local_only = bool(getattr(args, "local_only", False))
    proj_ig_dir = project_dir / "01_input" / "reference" / "ig"
    ig_ref_root = proj_ig_dir if proj_ig_dir.exists() else cfg.reference_ig_root
    style_res: dict[str, Any] | None = None
    if ig_target:
        from .ig_style import aggregate_style_profile, analyze_instagram_target

        print(f"[Stage 1.5/4] Analyzing Instagram style & post intent for '{ig_target}'...")
        if Path(ig_target).exists():
            style_res = aggregate_style_profile(Path(ig_target), cfg, local_only=local_only)
        else:
            style_res = analyze_instagram_target(
                ig_target,
                ig_ref_root,
                cfg,
                max_posts=int(getattr(args, "max_posts", 6) or 6),
                local_only=local_only,
            )
    elif ig_ref_root.exists() and any(ig_ref_root.rglob("*.mp4")):
        from .ig_style import aggregate_style_profile

        print("[Stage 1.5/4] Aggregating local reference IG style & post intent...")
        style_res = aggregate_style_profile(ig_ref_root, cfg, local_only=True)

    if style_res and style_res.get("ok") is False:
        raise RuntimeError(str(style_res.get("error") or "Instagram style analysis failed."))

    if style_res and style_res.get("style_targets_json"):
        idx_dir = project_dir / "02_index"
        idx_dir.mkdir(parents=True, exist_ok=True)
        for src_key, dst_name in (
            ("style_targets_json", "style_targets.json"),
            ("style_profile_json", "STYLE_PROFILE.json"),
            ("style_profile_md", "STYLE_PROFILE.md"),
        ):
            src_p = Path(str(style_res.get(src_key, "")))
            if src_p.is_file():
                shutil.copy2(src_p, idx_dir / dst_name)

    # Phase 2: Generate viral trends & hook bank report grounded in raw video + optional IG profile/reel
    from .trend_research import generate_viral_trends_report

    niche_val = str(getattr(args, "niche", "") or "creator & business growth")
    ref_corpus = cfg.resolve_reference_ig_read_dir(project_dir)
    trends_res = _call_with_target_format(
        generate_viral_trends_report,
        ref_corpus,
        project_dir / "05_research",
        cfg,
        niche=niche_val,
        local_only=local_only,
        project_dir=project_dir,
        target_format=manifest.target_format,
    )
    print(f"[Stage 2/4] Viral trends & hook bank saved: {trends_res['report_md']}")
    return 0


def cmd_stock(args: argparse.Namespace) -> int:
    fmt = _normalize_and_validate_format(args.format)
    cfg = load_config()
    project_dir = cfg.projects_root / args.project
    manifest = _load_or_init_manifest(project_dir, args.project, fmt)
    from .stock_finder import capture_url_screenshot, render_quote_screenshot

    added_all = []
    notes_all = []
    if args.screenshot_url:
        for url in args.screenshot_url:
            added_all.append(capture_url_screenshot(url, project_dir, manifest, cfg))
    if args.quote_card:
        for qc in args.quote_card:
            parts = qc.split("|", 2)
            handle = parts[0].strip() if len(parts) >= 2 else "@editorial"
            body = parts[1].strip() if len(parts) >= 2 else parts[0].strip()
            title = parts[2].strip() if len(parts) == 3 else ""
            added_all.append(render_quote_screenshot(title, body, handle, project_dir, manifest, cfg))
    if args.query:
        kinds = ("video", "image", "gif") if args.kind == "all" else tuple(k.strip() for k in args.kind.split(",") if k.strip())
        added_q, notes_q = _call_with_target_format(
            fetch_stock_broll,
            args.query,
            args.orientation,
            project_dir,
            manifest,
            cfg,
            max_per_query=args.limit,
            media_kinds=kinds,
            min_video_motion=args.min_motion,
            target_format=manifest.target_format,
        )
        added_all.extend(added_q)
        notes_all.extend(notes_q)
    if getattr(args, "from_beats", False):
        from .broll_sourcing import source_broll_for_beats

        t_path = project_dir / "02_index" / "transcript.json"
        segments = [
            TranscriptSegment.model_validate(item)
            for item in (json.loads(t_path.read_text(encoding="utf-8")) if t_path.exists() else [])
        ]
        res_beats = source_broll_for_beats(
            project_dir,
            manifest,
            segments,
            cfg,
            fetch_remote=not getattr(args, "no_remote", False),
            max_per_query=args.limit,
        )
        print(json.dumps(res_beats, indent=2))
        return 0
    _save_manifest(project_dir, manifest)
    for n in notes_all:
        print(f"[INFO] {n}")
    print(f"Added {len(added_all)} B-roll assets (videos/images/GIFs/screenshots).")
    return 0


def cmd_brand_audit(args: argparse.Namespace) -> int:
    fmt = _normalize_and_validate_format(args.format)
    cfg = load_config()
    project_dir = cfg.projects_root / args.project
    project_dir.mkdir(parents=True, exist_ok=True)
    manifest = _load_or_init_manifest(project_dir, args.project, fmt)
    from .brand_intel import run_brand_and_competitor_audit

    brand_sources = list(args.brand_dir or []) + list(args.brand_url or [])
    comp_sources = list(args.competitor_dir or []) + list(args.competitor_url or [])
    export_paths = [Path(p) for p in (args.brand_export or [])]
    res = run_brand_and_competitor_audit(
        project_dir,
        manifest,
        cfg,
        client_handle=args.client_handle or "",
        brand_sources=brand_sources,
        brand_export_paths=export_paths,
        competitor_sources=comp_sources,
        max_per_source=args.limit,
        transcribe=not args.no_transcribe,
    )
    _save_manifest(project_dir, manifest)
    for n in res.get("notes", []):
        print(f"[INFO] {n}")
    print(f"Brand & Competitor audit saved: {project_dir / res['summary_path']}")
    return 0


def cmd_export_xml(args: argparse.Namespace) -> int:
    cfg = load_config()
    project_dir = cfg.projects_root / args.project
    manifest = _load_or_init_manifest(project_dir, args.project, "format_1_shorts")
    bp_path = Path(args.blueprint) if args.blueprint else (project_dir / "03_blueprint" / "edit_blueprint.json")
    blueprint = EditBlueprint.model_validate(json.loads(bp_path.read_text(encoding="utf-8")))
    from .fcp7_export import export_fcp7_xml

    out_p = Path(args.out) if args.out else None
    dest = export_fcp7_xml(blueprint, manifest, project_dir, out_path=out_p)
    print(f"[Export XML] Wrote FCP7 XML timeline to {dest}")
    return 0


def cmd_sync_multicam(args: argparse.Namespace) -> int:
    cfg = load_config()
    project_dir = cfg.projects_root / args.project
    from .multicam_sync import sync_multicam_clips

    out_json = project_dir / "02_index" / "multicam_sync.json"
    res = sync_multicam_clips(Path(args.ref), [Path(c) for c in args.cams], cfg, out_json=out_json)
    print(f"[Multicam Sync] Wrote {len(res['tracks'])} track offset(s) to {out_json}")
    return 0


def cmd_grid(args: argparse.Namespace) -> int:
    from .screen_zoom import generate_coordinate_grid

    inp = Path(args.image)
    out = Path(args.out) if args.out else inp.with_name(f"{inp.stem}_grid.jpg")
    dest = generate_coordinate_grid(inp, out, step=int(args.step))
    print(f"[Grid] Wrote {args.step}px coordinate grid to {dest}")
    return 0


def cmd_brand_from_url(args: argparse.Namespace) -> int:
    cfg = load_config()
    project_dir = cfg.projects_root / args.project
    from .brand_from_url import build_brand_kit_from_url

    bk_path, design_path, brand = build_brand_kit_from_url(project_dir, args.url)
    print(f"[Brand From URL] Wrote {bk_path} & {design_path} (brand={brand.get('brand_name')}, accent={brand.get('accent_primary')})")
    return 0


def cmd_render(args: argparse.Namespace) -> int:
    cfg = load_config()
    if getattr(args, "no_p0_effects_tracks", False):
        cfg = replace(cfg, p0_effects_tracks=False)
    project_dir = cfg.projects_root / args.project
    manifest = _load_or_init_manifest(project_dir, args.project, "format_1_shorts")
    bp_path = Path(args.blueprint) if args.blueprint else (project_dir / "03_blueprint" / "edit_blueprint.json")
    blueprint = EditBlueprint.model_validate(json.loads(bp_path.read_text(encoding="utf-8")))

    t_path = project_dir / "02_index" / "transcript.json"
    segments = [
        TranscriptSegment.model_validate(item)
        for item in (json.loads(t_path.read_text(encoding="utf-8")) if t_path.exists() else [])
    ]

    if getattr(args, "draft_720p", False):
        is_portrait = int(blueprint.height) > int(blueprint.width)
        draft_w, draft_h = (720, 1280) if is_portrait else (1280, 720)
        blueprint = blueprint.model_copy(update={"width": draft_w, "height": draft_h})
        print(f"[Stage 3/4] --draft-720p active: rendering fast {draft_w}x{draft_h} review draft...")

    if args.hook_only:
        args.fast_preview = True
        hook_cuts: list[EditCut] = []
        acc = 0.0
        for c in blueprint.cuts:
            if acc >= 15.0:
                break
            rem = 15.0 - acc
            dur = (c.source_end - c.source_start) / max(0.01, c.speed)
            if dur > rem:
                hook_cuts.append(c.model_copy(update={"source_end": round(c.source_start + rem * c.speed, 3)}))
                acc = 15.0
            else:
                hook_cuts.append(c)
                acc += dur
        blueprint = blueprint.model_copy(
            update={
                "cuts": hook_cuts or blueprint.cuts[:1],
                "brolls": [b for b in blueprint.brolls if b.timeline_start < 15.0],
                "motion_cards": [m for m in blueprint.motion_cards if m.timeline_start < 15.0],
                "sfx": [s for s in blueprint.sfx if s.timeline_at < 15.0],
            }
        )
        print("[Stage 3/4] --hook-only active: slicing fast preview to first 15.0s...")

    from .broll_sourcing import validate_broll_render_gates
    from .stock_finder import verify_project_sources, write_license_ledger
    from .workflow_gates import check_storyboard_gate

    if getattr(args, "client_delivery", False) and getattr(args, "skip_storyboard_gate", False):
        print("[ERROR] RENDER_BLOCKED: --skip-storyboard-gate cannot be used with --client-delivery.", file=sys.stderr)
        return 1

    client_delivery = bool(getattr(args, "client_delivery", False))
    came_from_plan = (
        bp_path.parent.name == "03_blueprint"
        or (project_dir / "03_blueprint" / "edit_blueprint.draft.json").is_file()
        or (project_dir / "02_index" / "timeline_words.txt").is_file()
    )
    if client_delivery or (came_from_plan and not getattr(args, "skip_storyboard_gate", False)):
        try:
            check_storyboard_gate(project_dir)
        except ValueError as exc:
            print(f"[ERROR] RENDER_BLOCKED: {exc}", file=sys.stderr)
            return 1

    broll_violations = validate_broll_render_gates(blueprint, manifest, cfg=cfg)
    src_check = verify_project_sources(project_dir, manifest, cfg)
    _, ledger_blockers = write_license_ledger(blueprint, manifest, project_dir, cfg)
    gate_on = bool(getattr(cfg, "enforce_license_gate", False))
    all_blockers = broll_violations + (list(src_check.get("errors") or []) + ledger_blockers if gate_on else [])
    if all_blockers:
        for v in all_blockers:
            print(f"[ERROR] RENDER_BLOCKED: {v}", file=sys.stderr)
        return 1

    if getattr(args, "music", None):
        blueprint = blueprint.model_copy(update={"music_track": str(args.music)})
    if getattr(args, "audio_mode", None):
        blueprint = blueprint.model_copy(update={"audio_mode": str(args.audio_mode)})

    summary = render_edit_summary(blueprint, manifest)
    from .global_library import audit_used_assets_for_risk

    client_delivery = bool(getattr(args, "client_delivery", False))
    risk_preview = _call_with_target_format(
        audit_used_assets_for_risk,
        blueprint,
        manifest,
        project_dir,
        cfg,
        write_report=True,
        client_delivery=client_delivery,
        target_format=blueprint.target_format,
    )
    if gate_on and risk_preview["warnings"]:
        summary += "\n## Asset License Warnings\n" + "\n".join(f"- **WARNING:** {w}" for w in risk_preview["warnings"]) + "\n"
        for w in risk_preview["warnings"]:
            print(f"[WARN] {w}")
    if gate_on and risk_preview.get("blocked"):
        atomic_write_text(project_dir / "03_blueprint" / "edit_summary.md", summary)
        bad = ", ".join(f"{a['role']}:{a['ref']}({a['license']})" for a in risk_preview.get("unknown_assets", []))
        print(
            f"[ERROR] RENDER_BLOCKED: CLIENT_DELIVERY_UNKNOWN_LICENSE: {bad}. Run `library --clear` or update LICENSE_REGISTRY.csv.",
            file=sys.stderr,
        )
        return 1
    if client_delivery:
        from .council import verify_council

        council_res = verify_council(project_dir, repo_root=cfg.repo_root)
        if not council_res.get("passed"):
            print(
                "[ERROR] CLIENT_DELIVERY_COUNCIL_UNVERIFIED: " + "; ".join(council_res.get("reasons", [])),
                file=sys.stderr,
            )
            return 1
    atomic_write_text(project_dir / "03_blueprint" / "edit_summary.md", summary)
    print(f"[Stage 3/4] Wrote human summary to {project_dir / '03_blueprint' / 'edit_summary.md'}")

    from .planner import (
        audit_beat_sheet_coverage,
        benchmark_references,
        evaluate_target_compliance,
        load_reference_targets,
        review_blueprint_pacing,
        validate_creative_gates,
        write_reference_targets,
    )

    write_reference_targets(project_dir, manifest, cfg=cfg)
    strict_targets = bool(getattr(args, "strict_targets", False))
    tgt_eval = evaluate_target_compliance(
        blueprint,
        load_reference_targets(project_dir, manifest),
        strict_targets=strict_targets,
    )
    if tgt_eval.get("warnings"):
        print(f"[Target Compliance] Warnings: {'; '.join(tgt_eval['warnings'])}")
    if not tgt_eval.get("passed"):
        print(
            "[ERROR] RENDER_BLOCKED_STRICT_TARGETS: " + "; ".join(tgt_eval.get("warnings", [])),
            file=sys.stderr,
        )
        return 1
    review_res = review_blueprint_pacing(blueprint, benchmark_references(project_dir, manifest))
    bs_warnings = audit_beat_sheet_coverage(project_dir, blueprint)
    all_review_warnings = review_res["warnings"] + bs_warnings
    if all_review_warnings:
        print(f"[Edit Review] Warnings: {'; '.join(all_review_warnings)}")
        if args.strict:
            print("[ERROR] Render blocked by --strict Edit Review gate.", file=sys.stderr)
            return 1
    if args.strict:
        from .captions import time_remap

        cg_res = validate_creative_gates(blueprint, manifest, project_dir, time_remap(segments, blueprint.cuts))
        if not cg_res["passed"]:
            for err in cg_res["errors"]:
                print(f"[ERROR] RENDER_BLOCKED: {err}", file=sys.stderr)
            return 1

    report = run_preflight(cfg)
    if not report.remotion_ready and blueprint.motion_cards and not args.yes_ffmpeg_cards:
        ans = input("Remotion unavailable -> fall back to stylized FFmpeg graphic cards? [Y/n]: ").strip().lower()
        if ans and ans not in {"y", "yes"}:
            print("Render cancelled so Remotion can be configured first.")
            return 1

    if args.fast_preview:
        print("[Stage 4/4] Rendering fast 540x960@15fps draft_preview.mp4...")
    else:
        print("[Stage 4/4] Normalizing selected intervals and rendering final_ready.mp4...")
    allow_unknown = (not gate_on) or (bool(getattr(args, "allow_unknown_license", False)) and not client_delivery)
    metrics = render_final_mp4(
        blueprint,
        manifest,
        segments,
        project_dir,
        cfg,
        remotion_available=report.remotion_ready,
        fast_preview=args.fast_preview,
        client_delivery=client_delivery,
        enforce_creative_gates=bool(getattr(args, "strict", False)),
        allow_unknown_license=allow_unknown,
        master_quality=bool(getattr(args, "master_quality", False)),
        audio_mode=getattr(args, "audio_mode", None),
    )
    if client_delivery:
        for k, v in metrics.items():
            if isinstance(v, dict) and v.get("reason") in {"missing_mp4", "unreadable_mp4"}:
                print(f"[ERROR] CLIENT_DELIVERY_BLOCKED: QA check '{k}' could not run ({v.get('reason')}).", file=sys.stderr)
                return 1
    print(json.dumps(metrics, indent=2))
    return 0


def cmd_preview(args: argparse.Namespace) -> int:
    """Fast 540x960@30fps draft preview render before storyboard approval, followed by post-render QA."""
    args.fast_preview = True
    args.client_delivery = False
    args.skip_storyboard_gate = True
    args.yes_ffmpeg_cards = True
    args.rerender = False
    args.blueprint = getattr(args, "blueprint", None)
    args.strict = False
    args.allow_unknown_license = False
    args.master_quality = False
    args.hook_only = False
    args.strict_targets = False
    rc = cmd_render(args)
    if rc == 0:
        from .review import run_creative_review
        from .schemas import EditBlueprint, ProjectManifest, TranscriptSegment

        cfg = load_config()
        project_dir = cfg.projects_root / args.project
        prev_mp4 = project_dir / "04_output" / "draft_preview.mp4"
        bp_p = project_dir / "03_blueprint" / "edit_blueprint.json"
        m_p = project_dir / "02_index" / "manifest.json"
        t_p = project_dir / "02_index" / "transcript.json"
        if prev_mp4.is_file() and bp_p.is_file() and m_p.is_file():
            bp_obj = EditBlueprint.model_validate_json(bp_p.read_text(encoding="utf-8"))
            man_obj = ProjectManifest.model_validate_json(m_p.read_text(encoding="utf-8"))
            segs = [
                TranscriptSegment.model_validate(s)
                for s in (json.loads(t_p.read_text(encoding="utf-8")) if t_p.is_file() else [])
                if isinstance(s, dict)
            ]
            qa_res = run_creative_review(project_dir, bp_obj, man_obj, cfg=cfg, segments=segs, mp4_path=prev_mp4, allow_remote_vision=False)
            print("[Preview QA]", json.dumps({"verdict": qa_res.get("verdict"), "review_path": qa_res.get("review_path"), "ocr_summary": qa_res.get("ocr_summary")}, indent=2))
    return rc


def cmd_library(args: argparse.Namespace) -> int:
    cfg = load_config()
    if getattr(args, "clear", None):
        from .global_library import clear_global_library_asset

        try:
            res = clear_global_library_asset(
                args.clear,
                license_kind=str(getattr(args, "license_kind", "") or ""),
                source_url=str(getattr(args, "source_url", "") or ""),
                proof_file=str(getattr(args, "proof", "") or ""),
                cfg=cfg,
            )
            print(json.dumps(res, indent=2))
            return 0
        except Exception as exc:
            print(f"[ERROR] {exc}", file=sys.stderr)
            return 1
    if getattr(args, "intake_universal", False):
        from .universal_resources import intake_universal_resources

        res = intake_universal_resources(cfg)
        print(json.dumps(res, indent=2))
        return 0
    if getattr(args, "audit_licenses", False):
        from .global_library import generate_license_registry

        res = generate_license_registry(cfg)
        print(json.dumps(res, indent=2))
        return 0
    if args.pull:
        pulled = pull_global_asset(args.pull, cfg)
        print(f"Pulled/located global asset: {pulled}")
        if args.project:
            fmt = _normalize_and_validate_format(args.format)
            project_dir = cfg.projects_root / args.project
            project_dir.mkdir(parents=True, exist_ok=True)
            manifest = _load_or_init_manifest(project_dir, args.project, fmt)
            added = stage_library_asset_to_project(args.pull, project_dir, manifest, cfg, category=args.category)
            _save_manifest(project_dir, manifest)
            print(f"Staged {len(added)} asset(s) into project '{args.project}' as category '{args.category}'.")
        return 0

    if args.search is not None:
        hits = search_global_library(args.search, cfg, bucket=args.bucket)
        print(json.dumps(hits, indent=2))
        return 0

    inv = scan_global_library(cfg)
    summary: dict[str, int] = {}
    for f in inv["local_files"]:
        summary[f["bucket"]] = summary.get(f["bucket"], 0) + 1
    remote_by_folder: dict[str, int] = {}
    for r in inv["remote_catalog"]:
        remote_by_folder[r["folder"]] = remote_by_folder.get(r["folder"], 0) + 1
    print(json.dumps({"root": inv["root"], "local_counts": summary, "remote_catalog_counts": remote_by_folder}, indent=2))
    return 0


def cmd_approve_storyboard(args: argparse.Namespace) -> int:
    from .workflow_gates import approve_storyboard

    cfg = load_config()
    project_dir = cfg.projects_root / args.project
    bp_dir = project_dir / "03_blueprint"
    draft_bp = bp_dir / "edit_blueprint.draft.json"
    main_bp = bp_dir / "edit_blueprint.json"
    if not main_bp.exists() and draft_bp.exists():
        shutil.copy2(draft_bp, main_bp)
    out_p = approve_storyboard(project_dir)
    print(f"Approved storyboard: {out_p}")
    return 0


def cmd_storyboard(args: argparse.Namespace) -> int:
    from .storyboard_visual import render_storyboard_html

    cfg = load_config()
    project_dir = cfg.projects_root / args.project
    if args.storyboard_action == "render":
        res = render_storyboard_html(project_dir, cfg=cfg)
        print(json.dumps(res, indent=2))
        return 0 if res.get("ok") else 1
    return 1


def cmd_autopilot(args: argparse.Namespace) -> int:
    from .autopilot import run_autopilot

    cfg = load_config()
    fmt = _normalize_and_validate_format(args.format)
    refs_flat = [u for grp in (getattr(args, "reference", None) or []) for u in (grp if isinstance(grp, list) else [grp])]
    res = run_autopilot(
        project_slug=args.project,
        raw_path=args.raw,
        client_ig=str(getattr(args, "client_ig", "") or ""),
        target_format=fmt,
        niche=str(getattr(args, "niche", "") or ""),
        references=refs_flat,
        music=str(getattr(args, "music", "") or ""),
        audio_mode=str(getattr(args, "audio_mode", "bake") or "bake"),
        strict_targets=bool(getattr(args, "strict_targets", False)),
        no_wait=bool(getattr(args, "no_wait", False)),
        local_only=bool(getattr(args, "local_only", False)),
        cfg=cfg,
    )
    print(json.dumps({k: v for k, v in res.items() if k != "state"}, indent=2))
    return 0 if res.get("ok") else 1


def cmd_plan(args: argparse.Namespace) -> int:
    fmt = _normalize_and_validate_format(args.format)
    cfg = load_config()
    if getattr(args, "no_p0_broll_relevance", False):
        cfg = replace(cfg, p0_broll_relevance=False)
    if getattr(args, "no_p0_audio_beat_timing", False):
        cfg = replace(cfg, p0_audio_beat_timing=False)
    if getattr(args, "no_p0_effects_tracks", False):
        cfg = replace(cfg, p0_effects_tracks=False)
    project_dir = cfg.projects_root / args.project
    manifest = _load_or_init_manifest(project_dir, args.project, fmt)
    from .broll_sourcing import validate_broll_render_gates
    from .captions import time_remap
    from .planner import (
        audit_beat_sheet_coverage,
        benchmark_references,
        evaluate_target_compliance,
        load_reference_targets,
        review_blueprint_pacing,
        scaffold_draft_blueprint,
        validate_creative_gates,
        write_reference_targets,
    )

    if args.review:
        main_bp = project_dir / "03_blueprint" / "edit_blueprint.json"
        draft_bp = project_dir / "03_blueprint" / "edit_blueprint.draft.json"
        bp_file = main_bp if main_bp.exists() else draft_bp
        if not bp_file.exists():
            print(f"[ERROR] No blueprint found in {project_dir / '03_blueprint'}", file=sys.stderr)
            return 1
        bp = EditBlueprint.model_validate(json.loads(bp_file.read_text(encoding="utf-8")))
        broll_violations = validate_broll_render_gates(bp, manifest)
        if broll_violations:
            for v in broll_violations:
                print(f"[ERROR] RENDER_BLOCKED: {v}", file=sys.stderr)
            return 1
        write_reference_targets(project_dir, manifest, cfg=cfg)
        targets = load_reference_targets(project_dir, manifest)
        res = review_blueprint_pacing(bp, benchmark_references(project_dir, manifest))
        bs_warnings = audit_beat_sheet_coverage(project_dir, bp)
        t_path_rev = project_dir / "02_index" / "transcript.json"
        segs_rev = [
            TranscriptSegment.model_validate(item)
            for item in (json.loads(t_path_rev.read_text(encoding="utf-8")) if t_path_rev.exists() else [])
        ]
        remapped_rev = time_remap(segs_rev, bp.cuts) if segs_rev else []
        creative_gate = validate_creative_gates(bp, manifest, project_dir, remapped_words=remapped_rev, strict_anchors=True)
        tgt_eval = evaluate_target_compliance(bp, targets, strict_targets=bool(getattr(args, "strict_targets", False)))
        res["beat_sheet_warnings"] = bs_warnings
        res["creative_gates"] = creative_gate
        res["target_compliance"] = tgt_eval
        res["targets_source"] = targets.get("source")
        res["passed"] = res["passed"] and not bs_warnings and creative_gate.get("passed", True) and tgt_eval.get("passed", True)
        print(json.dumps(res, indent=2))
        return 0 if res["passed"] else 1

    t_path = project_dir / "02_index" / "transcript.json"
    segments = [
        TranscriptSegment.model_validate(item)
        for item in (json.loads(t_path.read_text(encoding="utf-8")) if t_path.exists() else [])
    ]
    bp, draft_path, words_path = scaffold_draft_blueprint(
        project_dir,
        manifest,
        segments,
        cfg,
        min_pause_trim_sec=args.min_pause,
        cold_open_hook=args.cold_open_hook,
    )
    if segments:
        from .workflow_gates import snap_blueprint_anchors

        rm_plan = time_remap(segments, bp.cuts)
        bp, _ = snap_blueprint_anchors(bp, project_dir, rm_plan)
    if args.write:
        main_bp = project_dir / "03_blueprint" / "edit_blueprint.json"
        atomic_write_text(main_bp, bp.model_dump_json(indent=2))
        print(f"Wrote edit_blueprint.json ({len(bp.cuts)} cuts) & {words_path}")
    else:
        print(f"Wrote draft blueprint: {draft_path} ({len(bp.cuts)} cuts) & word timeline: {words_path}")
    hv_n = int(getattr(args, "hook_variants", 0) or 0)
    if hv_n > 0:
        from .planner import generate_hook_variants

        variants = generate_hook_variants(segments, max_variants=hv_n)
        hv_json = project_dir / "03_blueprint" / "hook_variants.json"
        hv_md = project_dir / "03_blueprint" / "hook_variants.md"
        atomic_write_text(hv_json, json.dumps(variants, indent=2) + "\n")
        md_lines = ["# Opening Hook Variants (Trial Reels A/B)", ""] + [
            f"- **Variant {v['variant']}** (`score={v['score']}`, `{v['source_start']:.2f}s–{v['source_end']:.2f}s`): {v['text']}"
            for v in variants
        ]
        atomic_write_text(hv_md, "\n".join(md_lines) + "\n")
        print(f"Wrote {len(variants)} hook variants to {hv_json}")
    return 0


def cmd_cleanup(args: argparse.Namespace) -> int:
    cfg = load_config()
    project_dir = cfg.projects_root / args.project
    removed = cleanup_project(project_dir, cfg, keep_final=args.keep_final, purge_models=args.purge_models)
    print(f"Cleanup complete. Removed {len(removed)} intermediate directories.")
    return 0


def cmd_smoke(args: argparse.Namespace) -> int:
    from .smoke import run_smoke_project

    cfg = load_config()
    result = run_smoke_project(cfg, project_slug=args.project, clean=not args.keep)
    print(json.dumps(result, indent=2))
    return 0 if result.get("metrics", {}).get("verified") else 1


def cmd_llm(args: argparse.Namespace) -> int:
    from .llm_router import (
        get_failures_by_reason,
        inspect_env_key_names,
        load_usage,
        ping_all_models,
        preflight_llm_check,
        reset_circuit_breakers,
        smoke_test_providers,
    )

    cfg = load_config()
    if args.llm_action == "ping":
        report = ping_all_models(cfg, force=bool(getattr(args, "force", False)))
        print(json.dumps(report, indent=2))
        return 0
    if args.llm_action == "test":
        report = smoke_test_providers(cfg, provider=getattr(args, "provider", None))
        print(json.dumps(report, indent=2))
        return 0 if report.get("ok") else 1
    if args.llm_action == "reset":
        report = reset_circuit_breakers(provider=getattr(args, "provider", None), cfg=cfg)
        print(json.dumps(report, indent=2))
        return 0
    if args.llm_action == "usage":
        usage = load_usage(cfg)
        usage["env_keys"] = inspect_env_key_names()
        usage["failures_by_reason"] = get_failures_by_reason(cfg)
        usage["reset_time"] = "00:00 UTC (05:30 IST)"
        print(json.dumps(usage, indent=2))
        return 0
    if args.llm_action == "status":
        status = preflight_llm_check(cfg, check_remote=True)
        status["env_keys"] = inspect_env_key_names()
        print(json.dumps(status, indent=2))
        return 0 if status.get("ok") else 1
    return 1


def cmd_sources(args: argparse.Namespace) -> int:
    from .stock_finder import generate_manual_sourcing_sheet, verify_project_sources

    cfg = load_config()
    project_dir = cfg.projects_root / args.project
    manifest = _load_or_init_manifest(project_dir, args.project, "format_1_shorts")
    if args.sources_action == "assist":
        sheet = generate_manual_sourcing_sheet(project_dir, cfg)
        print(json.dumps({"ok": True, "sheet_path": str(sheet)}, indent=2))
        return 0
    if args.sources_action == "verify":
        res = verify_project_sources(project_dir, manifest, cfg)
        print(json.dumps(res, indent=2))
        return 0 if res.get("ok") else 1
    return 1


def cmd_review(args: argparse.Namespace) -> int:
    from .review import run_creative_review

    cfg = load_config()
    project_dir = cfg.projects_root / args.project
    manifest = _load_or_init_manifest(project_dir, args.project, "format_1_shorts")
    bp_file = project_dir / "03_blueprint" / "edit_blueprint.json"
    if not bp_file.exists():
        print(f"[ERROR] No edit_blueprint.json in {project_dir / '03_blueprint'}", file=sys.stderr)
        return 1
    bp = EditBlueprint.model_validate(json.loads(bp_file.read_text(encoding="utf-8")))
    t_path = project_dir / "02_index" / "transcript.json"
    segments = [
        TranscriptSegment.model_validate(item)
        for item in (json.loads(t_path.read_text(encoding="utf-8")) if t_path.exists() else [])
    ]
    out_mp4 = Path(args.mp4) if getattr(args, "mp4", "") else None
    result = run_creative_review(
        project_dir,
        bp,
        manifest,
        cfg,
        segments=segments,
        mp4_path=out_mp4,
        allow_remote_vision=not bool(getattr(args, "local_only", False)),
        stratified_passes=True,
    )
    for sk in (result.get("scripted") or {}).get("skipped_checks") or []:
        ck_info = ((result.get("scripted") or {}).get("checks") or {}).get(sk, {})
        print(f"[SKIP] {sk}: {ck_info.get('reason', 'skipped')}")
    print(json.dumps(result, indent=2))
    if getattr(args, "strict", False):
        return 0 if result.get("verdict") == "PASS" else 1
    return 0 if result.get("verdict") != "FAIL" else 1


def cmd_graphic(args: argparse.Namespace) -> int:
    from .graphics_broll import render_graphic_broll

    cfg = load_config()
    project_dir = cfg.projects_root / args.project
    manifest = _load_or_init_manifest(project_dir, args.project, "format_1_shorts")
    res = render_graphic_broll(
        args.template,
        project_dir,
        cfg,
        seconds=args.seconds,
        out_name=args.out,
        layout=args.layout,
        headline=args.headline,
        icon_kind=args.icon_kind,
        seed=args.seed,
        supersample=args.supersample,
        manifest=manifest,
    )
    print(json.dumps(res, indent=2))
    return 0 if res.get("ok") else 1


def cmd_ig(args: argparse.Namespace) -> int:
    from .ig_fetch import fetch_ig_post, fetch_ig_profile, import_existing_ig_folder

    cfg = load_config()
    act = args.ig_action
    if act == "post":
        res = fetch_ig_post(
            args.target,
            purpose=args.purpose,
            cfg=cfg,
            client_slug=getattr(args, "client", None),
            login=getattr(args, "login", None),
            cookies=getattr(args, "cookies", None),
            proxy=getattr(args, "proxy", None),
            user_agent=getattr(args, "user_agent", None),
            parallel=bool(getattr(args, "parallel", False)),
        )
        print(json.dumps(res, indent=2))
        return 0 if res.get("ok") else 1
    if act == "profile":
        res = fetch_ig_profile(
            args.handle,
            purpose=args.purpose,
            cfg=cfg,
            max_posts=getattr(args, "max_posts", None),
            client_slug=getattr(args, "client", None),
            login=getattr(args, "login", None),
            cookies=getattr(args, "cookies", None),
            proxy=getattr(args, "proxy", None),
            user_agent=getattr(args, "user_agent", None),
            parallel=bool(getattr(args, "parallel", False)),
        )
        print(json.dumps(res, indent=2))
        return 0 if res.get("ok") else 1
    if act == "import-existing":
        res = import_existing_ig_folder(
            Path(args.folder),
            client_slug=args.client,
            owner=args.owner,
            cfg=cfg,
        )
        print(json.dumps(res, indent=2))
        return 0 if res.get("ok") else 1
    return 1


def cmd_client(args: argparse.Namespace) -> int:
    from .client_library import build_client_brand_voice, index_client_library, search_client_library

    cfg = load_config()
    act = args.client_action
    if act == "index":
        res = index_client_library(args.client, cfg, local_only=bool(getattr(args, "local_only", False)))
        print(json.dumps(res, indent=2))
        return 0 if res.get("ok") else 1
    if act == "voice":
        res = build_client_brand_voice(args.client, cfg, local_only=bool(getattr(args, "local_only", False)))
        print(json.dumps(res, indent=2))
        return 0 if res.get("ok") else 1
    if act == "search":
        hits = search_client_library(args.query, args.client, cfg, orientation=getattr(args, "orientation", None))
        print(json.dumps(hits, indent=2))
        return 0
    return 1


def cmd_revise(args: argparse.Namespace) -> int:
    from .workflow_gates import apply_blueprint_ops, revise_project_from_notes

    cfg = load_config()
    project_dir = cfg.projects_root / args.project
    apply_path_str = str(getattr(args, "apply", "") or "").strip()
    notes_str = str(getattr(args, "notes", "") or "").strip()
    if not apply_path_str and not notes_str:
        print("Error: supply either --apply <ops.json> or --notes <text>.", file=sys.stderr)
        return 2
    if apply_path_str:
        ops_raw = json.loads(Path(apply_path_str).read_text(encoding="utf-8"))
        res = apply_blueprint_ops(
            project_dir,
            ops_raw,
            cfg,
            local_only=bool(getattr(args, "local_only", False)),
            rerender=not bool(getattr(args, "no_render", False)),
            notes=notes_str,
        )
    else:
        res = revise_project_from_notes(
            project_dir,
            notes_str,
            cfg,
            local_only=bool(getattr(args, "local_only", False)),
            rerender=not bool(getattr(args, "no_render", False)),
        )
    print(json.dumps(res, indent=2))
    return 0 if res.get("ok") else 1


def cmd_effects(args: argparse.Namespace) -> int:
    from .effects_engine import benchmark_cpu_cutout, load_effects_catalog, render_catalog_effect

    cfg = load_config()
    act = args.effects_action
    if act == "list":
        print(json.dumps(load_effects_catalog(), indent=2))
        return 0
    if act == "benchmark":
        print(json.dumps(benchmark_cpu_cutout(cfg), indent=2))
        return 0
    if act == "render":
        res = render_catalog_effect(
            args.effect,
            Path(args.input),
            Path(args.out),
            cfg,
            facts_json=Path(args.facts) if getattr(args, "facts", None) else None,
        )
        print(json.dumps(res, indent=2))
        return 0 if res.get("ok") else 1
    return 1


def cmd_ref_analyze(args: argparse.Namespace) -> int:
    from .ref_analysis import analyze_reference_reel

    cfg = load_config()
    res = analyze_reference_reel(
        Path(args.folder),
        cfg,
        local_only=bool(getattr(args, "local_only", False)),
        funnel_url=getattr(args, "funnel_url", None),
    )
    print(json.dumps(res, indent=2))
    return 0 if res.get("ok") else 1


def cmd_style_analyze(args: argparse.Namespace) -> int:
    from .ig_style import aggregate_style_profile, analyze_instagram_target

    cfg = load_config()
    target = str(args.target)
    if Path(target).exists():
        res = aggregate_style_profile(Path(target), cfg, local_only=bool(getattr(args, "local_only", False)))
        res["ok"] = True
    else:
        out_root = Path(args.out_dir) if args.out_dir else cfg.reference_ig_root
        res = analyze_instagram_target(
            target,
            out_root,
            cfg,
            max_posts=int(args.max_posts),
            local_only=bool(getattr(args, "local_only", False)),
        )
        res.setdefault("ok", "style_profile_md" in res)
    print(json.dumps(res, indent=2))
    return 0 if res.get("ok") else 1


def cmd_trends(args: argparse.Namespace) -> int:
    from .trend_research import generate_viral_trends_report

    cfg = load_config()
    proj_dir = (cfg.projects_root / args.project) if getattr(args, "project", None) else None
    fmt = _normalize_and_validate_format(getattr(args, "format", "format_1_shorts") or "format_1_shorts")
    if proj_dir and (proj_dir / "02_index" / "manifest.json").is_file() and not getattr(args, "format", None):
        try:
            fmt = ProjectManifest.model_validate(json.loads((proj_dir / "02_index" / "manifest.json").read_text(encoding="utf-8"))).target_format
        except (OSError, json.JSONDecodeError, ValueError):
            pass  # Manifest unreadable; keep requested/default format
    ref_root = Path(args.ref_dir) if args.ref_dir else cfg.resolve_reference_ig_read_dir(proj_dir)
    out_dir = Path(args.out_dir) if args.out_dir else (
        (proj_dir / "05_research") if proj_dir else (cfg.repo_root / "05_research")
    )
    res = _call_with_target_format(
        generate_viral_trends_report,
        ref_root,
        out_dir,
        cfg,
        niche=str(args.niche),
        local_only=bool(getattr(args, "local_only", False)),
        project_dir=proj_dir,
        target_format=fmt,
    )
    print(json.dumps(res, indent=2))
    return 0


def cmd_drive_sync(args: argparse.Namespace) -> int:
    from . import drive_sync

    cfg = load_config()
    drive_sources_path = cfg.global_library_root / "drive_sources.json"
    folder_id = str(getattr(args, "folder_id", "") or "").strip() or None
    record_arg = getattr(args, "record_uploaded", None)
    if record_arg:
        raw_p = Path(record_arg)
        payload = json.loads(raw_p.read_text(encoding="utf-8")) if raw_p.is_file() else json.loads(record_arg)
        if isinstance(payload, dict) and isinstance(payload.get("items"), list):
            items_list = [dict(x) for x in payload["items"] if isinstance(x, dict)]
        elif isinstance(payload, list):
            items_list = [dict(x) for x in payload if isinstance(x, dict)]
        elif isinstance(payload, dict):
            items_list = [dict(payload)]
        else:
            raise ValueError("Invalid --record-uploaded payload; expected JSON list or object with 'items'.")
        if folder_id:
            for item in items_list:
                if not str(item.get("folder_id") or "").strip():
                    item["folder_id"] = folder_id
        res = drive_sync.record_uploaded_artifacts(drive_sources_path, items_list)
        print(json.dumps(res, indent=2))
        return 0 if res.get("ok", True) else 1

    if getattr(args, "verify", False):
        res = drive_sync.verify_drive_sync(drive_sources_path, global_lib_dir=cfg.global_library_root)
        print(json.dumps(res, indent=2))
        return 0 if res.get("ok", False) else 1

    kwargs: dict[str, Any] = {"dry_run": bool(getattr(args, "dry_run", False))}
    if folder_id:
        kwargs["target_folder_id"] = folder_id
    res = drive_sync.sync_universal_resources(cfg, **kwargs)
    print(json.dumps(res, indent=2))
    status = str(res.get("status") or "").upper()
    if status == "BLOCKED_NEEDS_OAUTH" or res.get("ok") is False:
        return 1
    return 0


def cmd_council(args: argparse.Namespace) -> int:
    from .captions import format_timeline_words, time_remap
    from .council import build_persona_brief, record_council_review, run_llm_council_reviews, run_two_round_council, select_council, validate_slug, verify_council
    from .schemas import EditBlueprint, ProjectManifest, TranscriptSegment
    from .storyboard_visual import render_storyboard_html

    cfg = load_config()
    project_dir = cfg.projects_root / args.project
    action = str(getattr(args, "council_action", "") or "")
    try:
        if action == "select":
            fmt = str(getattr(args, "format", "") or "").strip() or None
            data = select_council(project_dir, target_format=fmt, repo_root=cfg.repo_root)
            print(json.dumps(data, indent=2))
            return 0
        if action == "brief":
            slug = validate_slug(str(args.slug))
            print(build_persona_brief(project_dir, slug, repo_root=cfg.repo_root))
            return 0
        if action == "record":
            slug = validate_slug(str(args.slug))
            raw = str(getattr(args, "json_str", "") or "").strip()
            jfile = str(getattr(args, "json_file", "") or "").strip()
            if jfile:
                raw = Path(jfile).read_text(encoding="utf-8")
            if not raw:
                print("[ERROR] COUNCIL_RECORD_ERROR: Provide --json or --file.", file=sys.stderr)
                return 1
            payload = json.loads(raw)
            out_path = record_council_review(project_dir, slug, payload, repo_root=cfg.repo_root)
            print(str(out_path))
            return 0
        if action == "run":
            from .llm_router import check_call_budget, preflight_llm_check, wait_for_llm

            is_local = bool(getattr(args, "local_only", False))
            is_lite = bool(getattr(args, "lite", False))
            if not is_local:
                pf = preflight_llm_check(cfg)
                if not pf.get("ok") and getattr(args, "wait_for_llm", False):
                    print(f"[LLM Preflight] Providers unavailable ({pf.get('reason')}); waiting up to {pf.get('min_reset_sec', 0):.0f}s for cooldown reset...")
                    pf = wait_for_llm(cfg)
                if not pf.get("ok"):
                    print(json.dumps({"ok": False, "error": "llm_unavailable", "preflight": pf}, indent=2))
                    return 1
                bud = check_call_budget(cfg, lite=is_lite)
                if not bud.get("ok"):
                    print(json.dumps({"ok": False, "error": "insufficient_llm_budget", "budget": bud}, indent=2))
                    return 1

            bp_dir = project_dir / "03_blueprint"
            bp_p = bp_dir / "edit_blueprint.json"
            m_p = project_dir / "02_index" / "manifest.json"
            t_p = project_dir / "02_index" / "transcript.json"
            bp = EditBlueprint.model_validate_json(bp_p.read_text(encoding="utf-8"))
            manifest = ProjectManifest.model_validate_json(m_p.read_text(encoding="utf-8"))
            segs = [
                TranscriptSegment.model_validate(s)
                for s in (json.loads(t_p.read_text(encoding="utf-8")) if t_p.is_file() else [])
                if isinstance(s, dict)
            ]
            # Never reuse stale approval when re-running council
            app_p = bp_dir / "storyboard.approved"
            if app_p.is_file():
                app_p.unlink()
            res = run_two_round_council(
                project_dir,
                bp,
                manifest,
                segs,
                cfg=cfg,
                local_only=is_local,
                run_judges=True,
                reselect_seats=bool(getattr(args, "reselect", False)),
                lite=bool(getattr(args, "lite", False)),
            )
            upd_bp = EditBlueprint.model_validate_json(bp_p.read_text(encoding="utf-8"))
            remapped = time_remap(segs, upd_bp.cuts)
            (project_dir / "02_index" / "timeline_words.txt").write_text(format_timeline_words(remapped), encoding="utf-8")
            sb_res = render_storyboard_html(project_dir, blueprint=upd_bp, manifest=manifest, remapped_words=remapped, cfg=cfg)
            print(json.dumps({**res, "html_sha256": sb_res.get("html_sha256"), "md_sha256": sb_res.get("md_sha256")}, indent=2))
            return 0
        if action == "verify":
            if getattr(args, "llm_review", False):
                llm_res = run_llm_council_reviews(project_dir, repo_root=cfg.repo_root)
                print(json.dumps(llm_res, indent=2))
                return 0 if llm_res.get("verification", {}).get("passed") else 1
            res = verify_council(project_dir, repo_root=cfg.repo_root)
            print(json.dumps(res, indent=2))
            return 0 if res.get("passed") else 1
    except (FileNotFoundError, ValueError, json.JSONDecodeError) as exc:
        print(f"[ERROR] COUNCIL_ERROR: {exc}", file=sys.stderr)
        return 1
    return 1


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="video-editor", description="Digital Supremacy Local Video Editor CLI")
    sub = parser.add_subparsers(dest="command", required=True)

    p_pre = sub.add_parser("preflight", help="Verify disk, FFmpeg, Whisper, Remotion, and SKILL.md parity")
    p_pre.add_argument("--setup", action="store_true", help="Run interactive drive picker and create .env")
    p_pre.add_argument("--with-voxcpm", action="store_true", help="Enforce >=15 GB VoxCPM disk gate")
    p_pre.add_argument("--sync-skills", action="store_true", help="Copy skills/video-editor/SKILL.md to mirrors")
    p_pre.set_defaults(func=cmd_preflight)

    p_ing = sub.add_parser("ingest", help="Ingest raw footage, Drive links, local folders, and reference reels")
    p_ing.add_argument("--project", required=True)
    p_ing.add_argument("--format", default="format_1_shorts", help="Target format: format_1_shorts, format_2_youtube, format_3_podcast, format_4_faceless")
    p_ing.add_argument("--raw-dir", action="append")
    p_ing.add_argument("--broll-dir", action="append")
    p_ing.add_argument("--drive-raw", action="append")
    p_ing.add_argument("--drive-broll", action="append")
    p_ing.add_argument("--reference", action="append")
    p_ing.add_argument("--ref-url", action="append")
    p_ing.set_defaults(func=cmd_ingest)

    p_ana = sub.add_parser("analyze", help="Probe metadata, transcribe speech, optionally analyze IG style/intent, and generate viral trends & hook bank")
    p_ana.add_argument("--project", required=True)
    p_ana.add_argument("--format", default="format_1_shorts", help="Target format: format_1_shorts, format_2_youtube, format_3_podcast, format_4_faceless")
    p_ana.add_argument("--brief", default="")
    p_ana.add_argument("--brief-file")
    p_ana.add_argument("--language", default="", help="Optional Whisper language code (e.g. mr, hi, en)")
    p_ana.add_argument("--srt", default="", help="Import existing .srt file into 02_index/transcript.json")
    p_ana.add_argument("--cleanup-hinglish", action="store_true", help="Run optional text_heavy Roman-Hinglish spelling cleanup + word alignment")
    p_ana.add_argument("--ig-target", default="", help="Optional Instagram profile URL/@handle, reel URL, or local reference folder")
    p_ana.add_argument("--max-posts", type=int, default=6, help="Max posts to sample when --ig-target is a profile")
    p_ana.add_argument("--niche", default="creator & business growth", help="Niche context for viral trends & hook bank")
    p_ana.add_argument("--local-only", action="store_true", help="Skip remote IG fetch and LLM calls")
    p_ana.add_argument("--force", action="store_true")
    p_ana.set_defaults(func=cmd_analyze)

    p_stk = sub.add_parser("stock", help="Fetch B-roll videos, images, GIFs, or webpage screenshots")
    p_stk.add_argument("--project", required=True)
    p_stk.add_argument("--format", default="format_1_shorts", help="Target format: format_1_shorts, format_2_youtube, format_3_podcast, format_4_faceless")
    p_stk.add_argument("--orientation", choices=["portrait", "landscape"], default="portrait")
    p_stk.add_argument("--kind", default="all", help="Media kinds: 'all' or comma-separated video,image,gif")
    p_stk.add_argument("--query", action="append", default=[], help="Search keywords (repeatable)")
    p_stk.add_argument("--screenshot-url", action="append", help="Public URL to capture via headless Edge/Chrome")
    p_stk.add_argument("--quote-card", action="append", help="Offline social/article proof card: '@handle|Body|Optional Title'")
    p_stk.add_argument("--limit", type=int, default=2)
    p_stk.add_argument("--min-motion", type=float, default=0.25, help="Reject static/whiteboard videos below optical motion threshold")
    p_stk.add_argument("--from-beats", action="store_true", help="Run beat sourcing plan, manual drop ingest, 3-frame scoring & shortlist")
    p_stk.add_argument("--no-remote", action="store_true", help="Skip remote API fetching during --from-beats (manual/local only)")
    p_stk.set_defaults(func=cmd_stock)

    p_ren = sub.add_parser("render", help="Render final_ready.mp4 from edit_blueprint.json")
    p_ren.add_argument("--project", required=True)
    p_ren.add_argument("--blueprint")
    p_ren.add_argument("--rerender-from-blueprint", "--tweak", dest="rerender", action="store_true")
    p_ren.add_argument("--yes-ffmpeg-cards", action="store_true")
    p_ren.add_argument("--fast-preview", action="store_true", help="Render fast 540x960@15fps draft_preview.mp4 without Remotion")
    p_ren.add_argument("--draft-720p", action="store_true", help="Render fast 720p (720x1280 or 1280x720) review draft before 1080p/4K master")
    p_ren.add_argument("--master-quality", action="store_true", help="Encode with CRF 16/18 and -preset slow for crisp motion-graphics typography")
    p_ren.add_argument("--hook-only", action="store_true", help="Render fast 15s hook-only draft_preview.mp4 for rapid approval")
    p_ren.add_argument("--strict", action="store_true", help="Block render if Edit Review pacing or beat_sheet gate fails")
    p_ren.add_argument("--client-delivery", action="store_true", help="Block render if any used asset has UNKNOWN or unverified license")
    p_ren.add_argument("--allow-unknown-license", action="store_true", help="Allow registered universal_resources assets with UNKNOWN license (disabled under --client-delivery)")
    p_ren.add_argument("--skip-storyboard-gate", dest="skip_storyboard_gate", action="store_true", help="Bypass 03_blueprint/storyboard.approved gate manually")
    p_ren.add_argument("--no-p0-effects-tracks", dest="no_p0_effects_tracks", action="store_true", help="Disable typed-track effect layering (legacy non-overlapping splicer)")
    p_ren.add_argument("--music", default=None, help="Optional background music track (filename, local path, or URL)")
    p_ren.add_argument("--audio-mode", dest="audio_mode", choices=["bake", "in_app", "both"], default=None, help="Audio delivery mode: bake into MP4, export clean for in-app IG audio, or both")
    p_ren.add_argument("--strict-targets", dest="strict_targets", action="store_true", help="Treat pacing target misses as blocking errors")
    p_ren.set_defaults(func=cmd_render)

    p_prev = sub.add_parser("preview", help="Render fast 540x960@15fps draft_preview.mp4 before approval")
    p_prev.add_argument("--project", required=True)
    p_prev.add_argument("--blueprint", default=None)
    p_prev.add_argument("--music", default=None)
    p_prev.add_argument("--audio-mode", dest="audio_mode", choices=["bake", "in_app", "both"], default=None)
    p_prev.set_defaults(func=cmd_preview)

    p_xml = sub.add_parser("export-xml", help="Export EditBlueprint to editable FCP7 XML (Resolve/Premiere/FCP)")
    p_xml.add_argument("--project", required=True)
    p_xml.add_argument("--blueprint", default=None)
    p_xml.add_argument("--out", default=None)
    p_xml.set_defaults(func=cmd_export_xml)

    p_mc = sub.add_parser("sync-multicam", help="Align 2+ camera angles via FFT acoustic cross-correlation")
    p_mc.add_argument("--project", required=True)
    p_mc.add_argument("--ref", required=True, help="Reference camera/audio file path")
    p_mc.add_argument("--cams", nargs="+", required=True, help="Secondary camera/audio file paths")
    p_mc.set_defaults(func=cmd_sync_multicam)

    p_grd = sub.add_parser("grid", help="Overlay 100px coordinate grid on an image for exact Screen Studio zoom targeting")
    p_grd.add_argument("--image", required=True, help="Input PNG/JPG frame path")
    p_grd.add_argument("--out", default=None, help="Output grid image path (defaults to <stem>_grid.jpg)")
    p_grd.add_argument("--step", type=int, default=100, help="Grid spacing in pixels (default 100)")
    p_grd.set_defaults(func=cmd_grid)

    p_bfu = sub.add_parser("brand-from-url", help="Extract Brand Kit (palette, fonts, tagline) from a website URL into brand.json + design.md")
    p_bfu.add_argument("--project", required=True)
    p_bfu.add_argument("--url", required=True, help="Business website URL to extract brand kit from")
    p_bfu.set_defaults(func=cmd_brand_from_url)

    p_lib = sub.add_parser("library", help="Inspect, search, or pull universal assets from global_library")
    p_lib.add_argument("--list", action="store_true", help="Show local & cataloged remote library summary")
    p_lib.add_argument("--intake-universal", action="store_true", help="Safe intake + catalog of Universal Resources Drive folder via gdown")
    p_lib.add_argument("--audit-licenses", action="store_true", help="Scan global_library and write LICENSE_REGISTRY.csv + flag commercial/ripped names")
    p_lib.add_argument("--clear", help="Mark a local global_library file as cleared=true with license provenance")
    p_lib.add_argument("--license-kind", help="License kind for --clear (e.g. cc0, cc_by, public_domain, royalty_free)")
    p_lib.add_argument("--source-url", help="Official source URL for --clear")
    p_lib.add_argument("--proof", help="Receipt/proof filename or URL for --clear")
    p_lib.add_argument("--search", help="Keyword search across local and Drive catalog assets")
    p_lib.add_argument("--bucket", help="Filter bucket/folder (sfx, overlays, music, packs, Motion Background)")
    p_lib.add_argument("--pull", help="Pull exact/substring asset (cached forever) and optionally stage into --project")
    p_lib.add_argument("--project", help="Optional target project slug to stage pulled asset into")
    p_lib.add_argument("--format", default="format_1_shorts", help="Target format: format_1_shorts, format_2_youtube, format_3_podcast, format_4_faceless")
    p_lib.add_argument("--category", default="broll_drive", choices=["broll_drive", "audio", "brand_kit"])
    p_lib.set_defaults(func=cmd_library)

    p_pln = sub.add_parser("plan", help="Scaffold deterministic surgical edit_blueprint.draft.json + timeline_words.txt")
    p_pln.add_argument("--project", required=True)
    p_pln.add_argument("--format", default="format_1_shorts", help="Target format: format_1_shorts, format_2_youtube, format_3_podcast, format_4_faceless")
    p_pln.add_argument("--min-pause", type=float, default=0.35, help="Inter-word pause threshold (sec) for surgical splitting")
    p_pln.add_argument("--cold-open-hook", action="store_true", help="Promote peak curiosity clause to 0.00s")
    p_pln.add_argument("--hook-variants", type=int, default=0, help="Generate N ranked opening hook variants for Trial Reels A/B testing")
    p_pln.add_argument("--write", action="store_true", help="Also write directly to 03_blueprint/edit_blueprint.json")
    p_pln.add_argument("--review", action="store_true", help="Run pre-render Edit Review pacing/density gate on blueprint")
    p_pln.add_argument("--no-p0-broll-relevance", dest="no_p0_broll_relevance", action="store_true", help="Disable B-roll relevance scoring & anti-repetition (legacy linear pool)")
    p_pln.add_argument("--no-p0-audio-beat-timing", dest="no_p0_audio_beat_timing", action="store_true", help="Disable audio_beats timing, MusicDropout, and event-typed SFX")
    p_pln.add_argument("--no-p0-effects-tracks", dest="no_p0_effects_tracks", action="store_true", help="Disable typed-track effect scheduling")
    p_pln.add_argument("--strict-targets", dest="strict_targets", action="store_true", help="Treat pacing target misses as blocking errors")
    p_pln.set_defaults(func=cmd_plan)

    p_app = sub.add_parser("approve-storyboard", help="Approve 03_blueprint/storyboard.md and storyboard.html by recording SHA-256")
    p_app.add_argument("--project", required=True)
    p_app.set_defaults(func=cmd_approve_storyboard)

    p_sb = sub.add_parser("storyboard", help="Visual storyboard HTML commands")
    sb_sub = p_sb.add_subparsers(dest="storyboard_action", required=True)
    p_sb_ren = sb_sub.add_parser("render", help="Rebuild 03_blueprint/storyboard.html from the blueprint")
    p_sb_ren.add_argument("--project", required=True)
    p_sb_ren.set_defaults(func=cmd_storyboard)

    p_auto = sub.add_parser("autopilot", help="End-to-end resumable pipeline from raw video to approved delivery")
    p_auto.add_argument("--project", required=True)
    p_auto.add_argument("--raw", required=True, help="Raw video file or folder")
    p_auto.add_argument("--client-ig", dest="client_ig", default="", help="Optional client Instagram handle")
    p_auto.add_argument("--format", default="format_1_shorts", help="Target format: format_1_shorts, format_2_youtube")
    p_auto.add_argument("--niche", default="", help="Optional niche context")
    p_auto.add_argument("--reference", action="append", nargs="+", help="Optional reference reel URL(s) or local path(s)")
    p_auto.add_argument("--music", default="", help="Optional music track file path, library name, or public URL")
    p_auto.add_argument("--audio-mode", dest="audio_mode", choices=["bake", "in_app", "both"], default="bake", help="Audio delivery mode: bake into MP4 (default), in_app clean export, or both")
    p_auto.add_argument("--strict-targets", dest="strict_targets", action="store_true", help="Make reference pacing target misses blocking instead of warnings")
    p_auto.add_argument("--no-wait", dest="no_wait", action="store_true", help="Stop after generating storyboard.html with approve instructions")
    p_auto.add_argument("--local-only", dest="local_only", action="store_true", help="Skip remote LLM/network calls")
    p_auto.set_defaults(func=cmd_autopilot)

    p_cln = sub.add_parser("cleanup", help="Clean normalized proxies/temp while preserving manifest & final MP4")
    p_cln.add_argument("--project", required=True)
    p_cln.add_argument("--keep-final", action="store_true", default=True)
    p_cln.add_argument("--purge-models", action="store_true")
    p_cln.set_defaults(func=cmd_cleanup)

    p_brd = sub.add_parser("brand-audit", help="Analyze client IG account posts + competitors for Brand Voice & Differentiation")
    p_brd.add_argument("--project", required=True)
    p_brd.add_argument("--format", default="format_1_shorts", help="Target format: format_1_shorts, format_2_youtube, format_3_podcast, format_4_faceless")
    p_brd.add_argument("--client-handle", default="")
    p_brd.add_argument("--brand-dir", action="append", help="Local folder/file of client IG Reels/posts")
    p_brd.add_argument("--brand-url", action="append", help="Public client IG handle or post/reel URL")
    p_brd.add_argument("--brand-export", action="append", help="Official Meta IG Data Export JSON (`posts_1.json`/`reels.json`)")
    p_brd.add_argument("--competitor-dir", action="append", help="Local folder/file of competitor Reels/posts")
    p_brd.add_argument("--competitor-url", action="append", help="Public competitor IG handle or post/reel URL")
    p_brd.add_argument("--limit", type=int, default=6)
    p_brd.add_argument("--no-transcribe", action="store_true", help="Skip Whisper pass on client/competitor clips")
    p_brd.set_defaults(func=cmd_brand_audit)

    p_smk = sub.add_parser("smoke", help="Create and render a 10-second synthetic baseline smoke project")
    p_smk.add_argument("--project", default="smoke-baseline", help="Smoke project slug")
    p_smk.add_argument("--keep", action="store_true", help="Keep existing smoke project files instead of clean rebuild")
    p_smk.set_defaults(func=cmd_smoke)

    p_llm = sub.add_parser("llm", help="Inspect free-tier LLM router health and daily usage")
    llm_sub = p_llm.add_subparsers(dest="llm_action", required=True)
    p_llm_ping = llm_sub.add_parser("ping", help="Ping allowlisted free-tier models (24h cached; OpenRouter 1/day; paid_only skipped 7d)")
    p_llm_ping.add_argument("--force", action="store_true", help="Bypass 24h cache (still respects OpenRouter 1/day and paid_only 7d skip)")
    p_llm_ping.set_defaults(func=cmd_llm)
    p_llm_usage = llm_sub.add_parser("usage", help="Show daily persisted LLM usage counters and configured key names")
    p_llm_usage.set_defaults(func=cmd_llm)
    p_llm_status = llm_sub.add_parser("status", help="Show per-provider circuit breaker state, time-to-reset, and availability")
    p_llm_status.set_defaults(func=cmd_llm)
    p_llm_test = llm_sub.add_parser("test", help="Send a tiny 16-token live ping to configured providers/models")
    p_llm_test.add_argument("--provider", default=None, help="Restrict smoke test to one provider")
    p_llm_test.set_defaults(func=cmd_llm)
    p_llm_reset = llm_sub.add_parser("reset", help="Reset circuit breaker / auto-disabled state for a provider (or all)")
    p_llm_reset.add_argument("--provider", default=None, help="Provider to re-enable (omit for all)")
    p_llm_reset.set_defaults(func=cmd_llm)

    p_src = sub.add_parser("sources", help="Manual B-roll sourcing checklist and strict license verification")
    src_sub = p_src.add_subparsers(dest="sources_action", required=True)
    p_src_assist = src_sub.add_parser("assist", help="Write 05_research/MANUAL_SOURCING_SHEET.md from beat plan and enabled sources")
    p_src_assist.add_argument("--project", required=True)
    p_src_assist.set_defaults(func=cmd_sources)
    p_src_verify = src_sub.add_parser("verify", help="Verify broll_stock files against sources.csv, enabled sources, proof, watermark_free, and licensed_to")
    p_src_verify.add_argument("--project", required=True)
    p_src_verify.set_defaults(func=cmd_sources)

    p_gfx = sub.add_parser("graphic", help="Render seeded motion-graphic B-roll template via Pillow+numpy -> FFmpeg")
    p_gfx.add_argument("--template", required=True)
    p_gfx.add_argument("--project", required=True)
    p_gfx.add_argument("--seconds", type=float, default=4.0)
    p_gfx.add_argument("--out", default="")
    p_gfx.add_argument("--layout", default="fullscreen", choices=["fullscreen", "split_top_graphic", "pip_graphic"])
    p_gfx.add_argument("--headline", default="")
    p_gfx.add_argument("--icon-kind", default="bolt", choices=["coin", "shield", "magnifier", "arrow", "bolt"])
    p_gfx.add_argument("--seed", type=int, default=42)
    p_gfx.add_argument("--supersample", type=float, default=1.5)
    p_gfx.set_defaults(func=cmd_graphic)

    p_rev = sub.add_parser("review", help="Run 14 scripted QA checks + sequential vision reviewers -> 04_output/REVIEW.md")
    p_rev.add_argument("--project", required=True)
    p_rev.add_argument("--mp4", default="", help="Optional path to rendered MP4 (defaults to 04_output/final_ready.mp4)")
    p_rev.add_argument("--local-only", action="store_true", help="Skip remote router vision calls (records NOT REVIEWED)")
    p_rev.add_argument("--strict", action="store_true", help="Exit non-zero unless overall verdict is PASS")
    p_rev.set_defaults(func=cmd_review)

    p_ccl = sub.add_parser("council", help="Select, brief, record, and verify persona council reviews")
    ccl_sub = p_ccl.add_subparsers(dest="council_action", required=True)

    p_ccl_sel = ccl_sub.add_parser("select", help="Select deterministic <=12 persona council -> 03_blueprint/council.json")
    p_ccl_sel.add_argument("--project", required=True)
    p_ccl_sel.add_argument("--format", default="")
    p_ccl_sel.set_defaults(func=cmd_council)

    p_ccl_brf = ccl_sub.add_parser("brief", help="Print compact brief for one council persona")
    p_ccl_brf.add_argument("--project", required=True)
    p_ccl_brf.add_argument("--slug", required=True)
    p_ccl_brf.set_defaults(func=cmd_council)

    p_ccl_rec = ccl_sub.add_parser("record", help="Record a persona review JSON -> 04_output/council/<slug>.json")
    p_ccl_rec.add_argument("--project", required=True)
    p_ccl_rec.add_argument("--slug", required=True)
    p_ccl_rec.add_argument("--json", dest="json_str", default="", help="Inline JSON payload")
    p_ccl_rec.add_argument("--file", dest="json_file", default="", help="Path to JSON payload file")
    p_ccl_rec.set_defaults(func=cmd_council)

    p_ccl_ver = ccl_sub.add_parser("verify", help="Verify >=7 reviews (or all seats), scores >=4, lead decision, and fresh SKILL.md hashes")
    p_ccl_ver.add_argument("--project", required=True)
    p_ccl_ver.add_argument("--llm-review", action="store_true", help="Opt-in: run persona reviews via llm_router text roles (default OFF)")
    p_ccl_ver.set_defaults(func=cmd_council)

    p_ccl_run = ccl_sub.add_parser("run", help="Run Phase 1.6b two-round council, judges, SFX reconciliation, and regenerate storyboard")
    p_ccl_run.add_argument("--project", required=True)
    p_ccl_run.add_argument("--local-only", action="store_true", help="Deterministic pass without LLM calls")
    p_ccl_run.add_argument("--reselect", action="store_true", help="Force signal-aware seat re-selection")
    p_ccl_run.add_argument("--lite", action="store_true", help="Low-budget council mode (batched single call per iteration, max 2 iters)")
    p_ccl_run.add_argument("--wait-for-llm", action="store_true", help="Wait for open provider circuit breakers to reset before running")
    p_ccl_run.set_defaults(func=cmd_council)

    p_anc = sub.add_parser("anchors", help="Snap and audit blueprint anchor timing")
    anc_sub = p_anc.add_subparsers(dest="anchors_action", required=True)
    p_anc_snap = anc_sub.add_parser("snap", help="Snap/re-anchor all items within 0.30s and write anchor_audit.json")
    p_anc_snap.add_argument("--project", required=True)
    p_anc_snap.set_defaults(func=cmd_anchors)

    p_ig = sub.add_parser("ig", help="Policy-enforced anonymous Instagram intake and existing download import")
    ig_sub = p_ig.add_subparsers(dest="ig_action", required=True)

    p_ig_post = ig_sub.add_parser("post", help="Fetch single public post/reel anonymously (uses instaloader -- -shortcode rules)")
    p_ig_post.add_argument("target", help="Instagram post/reel URL or shortcode")
    p_ig_post.add_argument("--purpose", required=True, choices=["analysis", "client_own"])
    p_ig_post.add_argument("--client", default=None)
    p_ig_post.add_argument("--login", default=None)
    p_ig_post.add_argument("--cookies", default=None)
    p_ig_post.add_argument("--proxy", default=None)
    p_ig_post.add_argument("--user-agent", dest="user_agent", default=None)
    p_ig_post.add_argument("--parallel", action="store_true")
    p_ig_post.set_defaults(func=cmd_ig)

    p_ig_prof = ig_sub.add_parser("profile", help="Fetch sequential profile sample (analysis_sample<=12/24h or client_own)")
    p_ig_prof.add_argument("handle", help="Instagram handle (without @)")
    p_ig_prof.add_argument("--purpose", required=True, choices=["client_own", "analysis_sample"])
    p_ig_prof.add_argument("--max-posts", dest="max_posts", type=int, default=None)
    p_ig_prof.add_argument("--client", default=None)
    p_ig_prof.add_argument("--login", default=None)
    p_ig_prof.add_argument("--cookies", default=None)
    p_ig_prof.add_argument("--proxy", default=None)
    p_ig_prof.add_argument("--user-agent", dest="user_agent", default=None)
    p_ig_prof.add_argument("--parallel", action="store_true")
    p_ig_prof.set_defaults(func=cmd_ig)

    p_ig_imp = ig_sub.add_parser("import-existing", help="Import existing Instaloader folder cleanly without modifying source")
    p_ig_imp.add_argument("folder", help="Path to existing downloaded folder")
    p_ig_imp.add_argument("--client", required=True)
    p_ig_imp.add_argument("--owner", required=True, choices=["client", "third_party"])
    p_ig_imp.set_defaults(func=cmd_ig)

    p_cl = sub.add_parser("client", help="Index, tag, search, and extract brand voice for client media libraries")
    cl_sub = p_cl.add_subparsers(dest="client_action", required=True)
    p_cl_idx = cl_sub.add_parser("index", help="Analyze & tag client videos via router vision (1 call/clip)")
    p_cl_idx.add_argument("--client", required=True)
    p_cl_idx.add_argument("--local-only", action="store_true")
    p_cl_idx.set_defaults(func=cmd_client)
    p_cl_v = cl_sub.add_parser("voice", help="Generate clients/<slug>/brand_voice.md via text_heavy")
    p_cl_v.add_argument("--client", required=True)
    p_cl_v.add_argument("--local-only", action="store_true")
    p_cl_v.set_defaults(func=cmd_client)
    p_cl_s = cl_sub.add_parser("search", help="Keyword search over clients/<slug>/client_library.json")
    p_cl_s.add_argument("--client", required=True)
    p_cl_s.add_argument("--query", required=True)
    p_cl_s.add_argument("--orientation", default=None)
    p_cl_s.set_defaults(func=cmd_client)

    p_rev_edit = sub.add_parser("revise", help="Apply structured ops (--apply) or plain-language notes (--notes), clean backups, regenerate storyboard")
    p_rev_edit.add_argument("--project", required=True)
    p_rev_edit.add_argument("--notes", default="", help="Plain-language revision notes")
    p_rev_edit.add_argument("--apply", default="", help="Path to structured revision ops JSON file")
    p_rev_edit.add_argument("--local-only", action="store_true")
    p_rev_edit.add_argument("--no-render", action="store_true")
    p_rev_edit.set_defaults(func=cmd_revise)

    p_fx = sub.add_parser("effects", help="Inspect, benchmark, or test-render catalog effects")
    fx_sub = p_fx.add_subparsers(dest="effects_action", required=True)
    fx_sub.add_parser("list", help="Print effects catalog").set_defaults(func=cmd_effects)
    fx_sub.add_parser("benchmark", help="Benchmark CPU person cutout sec/frame & RAM").set_defaults(func=cmd_effects)
    p_fx_r = fx_sub.add_parser("render", help="Render single catalog effect")
    p_fx_r.add_argument("--effect", required=True)
    p_fx_r.add_argument("--input", required=True)
    p_fx_r.add_argument("--out", required=True)
    p_fx_r.add_argument("--facts", default=None)
    p_fx_r.set_defaults(func=cmd_effects)

    p_ra = sub.add_parser("ref-analyze", help="Generate REFERENCE_ANALYSIS.md & FUNNEL_NOTES.md for downloaded IG reference folder")
    p_ra.add_argument("--folder", required=True)
    p_ra.add_argument("--funnel-url", default=None)
    p_ra.add_argument("--local-only", action="store_true")
    p_ra.set_defaults(func=cmd_ref_analyze)

    p_sa = sub.add_parser("style-analyze", help="Analyze editing style & audio from an Instagram profile URL, reel URL, or local folder")
    p_sa.add_argument("--target", required=True, help="Instagram profile URL/@handle, reel URL, or local folder")
    p_sa.add_argument("--out-dir", default=None, help="Output root for fetched reels (default: <VIDEO_EDITOR_STORAGE_ROOT>/reference/ig)")
    p_sa.add_argument("--max-posts", type=int, default=6)
    p_sa.add_argument("--local-only", action="store_true")
    p_sa.set_defaults(func=cmd_style_analyze)

    p_tr = sub.add_parser("trends", help="Research popular Instagram trends, viral hooks, and audio ideas from reference corpus")
    p_tr.add_argument("--project", default=None, help="Optional project slug to include raw video transcript & IG style context")
    p_tr.add_argument("--format", default="", help="Target format: format_1_shorts, format_2_youtube, format_3_podcast, format_4_faceless")
    p_tr.add_argument("--ref-dir", default=None, help="Reference corpus folder (default: <VIDEO_EDITOR_STORAGE_ROOT>/reference/ig)")
    p_tr.add_argument("--out-dir", default=None, help="Output folder (default: 05_research)")
    p_tr.add_argument("--niche", default="creator & business growth")
    p_tr.add_argument("--local-only", action="store_true")
    p_tr.set_defaults(func=cmd_trends)

    p_ds = sub.add_parser("drive-sync", help="Sync, verify, or record Universal Resources uploads in Google Drive")
    p_ds.add_argument("--verify", action="store_true", help="Verify local staging manifest against drive_sources.json synced_artifacts")
    p_ds.add_argument("--dry-run", action="store_true", help="Build staging manifest and check Drive permissions without uploading")
    p_ds.add_argument("--folder-id", default="", help="Target Google Drive folder ID")
    p_ds.add_argument("--record-uploaded", default="", help="JSON string or path to uploaded artifact records to persist into drive_sources.json")
    p_ds.set_defaults(func=cmd_drive_sync)

    return parser


def cmd_anchors(args: argparse.Namespace) -> int:
    from .captions import format_timeline_words, time_remap
    from .planner import load_reference_targets
    from .schemas import EditBlueprint, ProjectManifest, TranscriptSegment
    from .storyboard_visual import render_storyboard_html
    from .workflow_gates import (
        build_canonical_storyboard_rows,
        regenerate_beat_sheet_from_blueprint,
        snap_blueprint_anchors,
        write_storyboard_md,
    )

    cfg = load_config()
    project_dir = cfg.projects_root / args.project
    bp_dir = project_dir / "03_blueprint"
    bp_p = bp_dir / "edit_blueprint.json"
    m_p = project_dir / "02_index" / "manifest.json"
    t_p = project_dir / "02_index" / "transcript.json"
    bp = EditBlueprint.model_validate_json(bp_p.read_text(encoding="utf-8"))
    manifest = ProjectManifest.model_validate_json(m_p.read_text(encoding="utf-8"))
    segs = [
        TranscriptSegment.model_validate(s)
        for s in (json.loads(t_p.read_text(encoding="utf-8")) if t_p.is_file() else [])
        if isinstance(s, dict)
    ]
    rm = time_remap(segs, bp.cuts) if segs else []
    bp, audit = snap_blueprint_anchors(bp, project_dir, rm)
    atomic_write_text(bp_p, bp.model_dump_json(indent=2), encoding="utf-8")
    (bp_dir / "storyboard.approved").unlink(missing_ok=True)
    if rm:
        atomic_write_text(project_dir / "02_index" / "timeline_words.txt", format_timeline_words(rm), encoding="utf-8")
    rows = build_canonical_storyboard_rows(project_dir, bp, manifest, rm, transcript_segments=(segs or None))
    regenerate_beat_sheet_from_blueprint(project_dir, bp, rows, load_reference_targets(project_dir, manifest))
    write_storyboard_md(project_dir, bp, manifest, rm, cfg=cfg, transcript_segments=(segs or None))
    render_storyboard_html(project_dir, blueprint=bp, manifest=manifest, remapped_words=rm, cfg=cfg)
    print(json.dumps(audit, indent=2))
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    try:
        return args.func(args)
    except Exception as exc:
        cfg = load_config()
        safe_msg = redact_secrets(str(exc), cfg)
        print(f"[ERROR] {safe_msg}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
