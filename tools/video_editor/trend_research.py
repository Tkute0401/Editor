"""Instagram Popular Trends & Viral Ideas Research (metrics ranking, hook bank, and niche ideation)."""

from __future__ import annotations

import csv
import datetime as dt
import json
import re
from pathlib import Path
from typing import Any

from .config import EditorConfig, atomic_write_text
from .llm_router import call_role


def _parse_num(val: Any) -> float:
    if val is None:
        return 0.0
    s = re.sub(r"[^0-9.]", "", str(val))
    try:
        return float(s) if s else 0.0
    except ValueError:
        return 0.0


def _scan_reference_corpus(ref_root: Path) -> list[dict[str, Any]]:
    """Collect metrics, hook text, caption, and audio cues from downloaded reference reel folders."""
    records: list[dict[str, Any]] = []
    if not ref_root.exists():
        return records

    candidates: list[Path] = []
    if list(ref_root.glob("*.mp4")) or (ref_root / "metrics.csv").is_file():
        candidates.append(ref_root)
    for sub in sorted(ref_root.rglob("metrics.csv")):
        if sub.parent not in candidates:
            candidates.append(sub.parent)

    for folder in candidates:
        mcsv = folder / "metrics.csv"
        row: dict[str, Any] = {}
        if mcsv.is_file():
            with mcsv.open(encoding="utf-8", newline="") as fh:
                rows = list(csv.DictReader(fh))
                if rows:
                    row = rows[0]

        likes = _parse_num(row.get("likes") or row.get("like_count"))
        comments = _parse_num(row.get("comments") or row.get("comment_count"))
        views = _parse_num(row.get("views") or row.get("video_view_count") or row.get("play_count"))
        caption = str(row.get("caption") or "").strip()
        engagement_score = round(views * 0.01 + likes * 1.0 + comments * 5.0, 1)

        hook_text = ""
        ref_md = folder / "REFERENCE_ANALYSIS.md"
        if ref_md.is_file():
            txt = ref_md.read_text(encoding="utf-8", errors="ignore")
            m_hook = re.search(r"## 3\. Hook.*?\n-\s*(.+)", txt)
            if m_hook:
                hook_text = m_hook.group(1).strip()[:220]

        style_json = folder / "STYLE_PROFILE.json"
        bpm = 0.0
        audio_attr = "NOT AVAILABLE"
        grade = "unknown"
        if style_json.is_file():
            try:
                sp = json.loads(style_json.read_text(encoding="utf-8"))
                bpm = float((sp.get("audio") or {}).get("median_bpm") or 0.0)
                attrs = (sp.get("audio") or {}).get("attributions") or []
                if attrs:
                    audio_attr = str(attrs[0])
                grade = str((sp.get("color_grade") or {}).get("dominant_grade") or "unknown")
            except Exception:
                pass

        records.append(
            {
                "reel_id": folder.name,
                "folder": str(folder),
                "views": int(views),
                "likes": int(likes),
                "comments": int(comments),
                "engagement_score": engagement_score,
                "hook_preview": hook_text or (caption.splitlines()[0][:140] if caption else "NOT AVAILABLE"),
                "caption_preview": caption[:240],
                "bpm_est": bpm,
                "audio_attribution": audio_attr,
                "grade": grade,
            }
        )

    records.sort(key=lambda r: (r["engagement_score"], r["views"], r["likes"]), reverse=True)
    return records


def _extract_hook_formulas(records: list[dict[str, Any]], niche: str) -> list[dict[str, str]]:
    """Build reusable viral hook templates grounded in observed corpus patterns + niche."""
    niche_lbl = niche.strip() or "your niche"
    formulas = [
        {
            "pattern": "Contrarian Myth-Buster",
            "template": f"Stop doing [common {niche_lbl} mistake] — here is what actually moves the needle in 30 seconds.",
            "visual_cue": "0–2s bold word_slam + fast punch_zoom on stressed verb",
        },
        {
            "pattern": "Zero-to-Result Teardown",
            "template": f"I analyzed the top {niche_lbl} playbook so you don't have to — 3 things they all do in the first 3 seconds.",
            "visual_cue": "0–3s split_top_graphic proof + UI checklist",
        },
        {
            "pattern": "Cost/Time Shortcut",
            "template": f"People pay for this {niche_lbl} workflow — here is the exact 3-step setup for free.",
            "visual_cue": "text_behind_head + before_after_slider reveal",
        },
        {
            "pattern": "Comment-to-DM Value Loop",
            "template": f"Comment '[KEYWORD]' and I'll send you the exact {niche_lbl} checklist.",
            "visual_cue": "dm_cta card in final 2.5s + sub_hit SFX",
        },
    ]
    for r in records[:3]:
        hp = r.get("hook_preview", "")
        if hp and hp != "NOT AVAILABLE":
            formulas.append(
                {
                    "pattern": f"Observed Winner ({r['reel_id']})",
                    "template": hp,
                    "visual_cue": f"Grade={r['grade']}, BPM={r['bpm_est'] or 'N/A'}",
                }
            )
    return formulas


def _load_project_raw_context(project_dir: Path | None) -> dict[str, Any]:
    """Read current raw video transcript & IG style targets from `project_dir/02_index/` if present."""
    if project_dir is None:
        return {}
    idx_dir = Path(project_dir) / "02_index"
    ctx: dict[str, Any] = {}
    tr_path = idx_dir / "transcript.json"
    if tr_path.is_file():
        try:
            segs = json.loads(tr_path.read_text(encoding="utf-8"))
            if isinstance(segs, list) and segs:
                full_txt = " ".join(str(s.get("text") or "").strip() for s in segs if str(s.get("text") or "").strip())
                hook_txt = " ".join(
                    str(s.get("text") or "").strip()
                    for s in segs
                    if float(s.get("start", 99.0)) <= 4.0 and str(s.get("text") or "").strip()
                )
                ctx["raw_opening_hook"] = (hook_txt or full_txt)[:240]
                ctx["raw_transcript_preview"] = full_txt[:500]
                ctx["raw_segment_count"] = len(segs)
        except Exception:
            pass
    st_path = idx_dir / "style_targets.json"
    if st_path.is_file():
        try:
            ctx["style_targets"] = json.loads(st_path.read_text(encoding="utf-8"))
        except Exception:
            pass
    return ctx


def generate_viral_trends_report(
    ref_root: Path,
    out_dir: Path,
    cfg: EditorConfig,
    *,
    niche: str = "creator & business growth",
    local_only: bool = False,
    project_dir: Path | None = None,
) -> dict[str, Any]:
    """Produce 05_research/VIRAL_TRENDS_REPORT.md + 05_research/HOOK_BANK.json."""
    ref_root = Path(ref_root).resolve()
    out_dir = Path(out_dir).resolve()
    out_dir.mkdir(parents=True, exist_ok=True)

    raw_ctx = _load_project_raw_context(project_dir)
    records = _scan_reference_corpus(ref_root)
    hooks = _extract_hook_formulas(records, niche)

    llm_ideas = ""
    if not local_only:
        summary_blob = json.dumps(
            {"niche": niche, "raw_context": raw_ctx, "top_reels": records[:5], "hook_patterns": hooks[:4]},
            indent=2,
        )
        resp = call_role(
            "text_heavy",
            prompt=(
                f"Based on these Instagram reference metrics & hooks for niche '{niche}', "
                f"propose 5 specific viral Reel concepts (title, 0-3s hook, visual format, audio vibe, CTA). "
                f"Never invent fake performance numbers.\n\n{summary_blob}"
            ),
            cfg=cfg,
            max_tokens=900,
            temperature=0.3,
        )
        if resp.get("ok") and str(resp.get("text") or "").strip():
            llm_ideas = str(resp["text"]).strip()

    hook_bank_path = out_dir / "HOOK_BANK.json"
    report_path = out_dir / "VIRAL_TRENDS_REPORT.md"

    atomic_write_text(
        hook_bank_path,
        json.dumps(
            {
                "generated_at": dt.datetime.now(dt.timezone.utc).isoformat(),
                "niche": niche,
                "raw_context": raw_ctx,
                "corpus_count": len(records),
                "hooks": hooks,
                "top_reels": records[:10],
            },
            indent=2,
        ),
        encoding="utf-8",
    )

    lines = [
        f"# Instagram Viral Trends & Ideas Research — `{niche}`",
        "",
        f"- **Generated**: `{dt.datetime.now(dt.timezone.utc).isoformat()}`",
        f"- **Reference Reels Scanned**: `{len(records)}` (from `{ref_root}`)",
        "",
    ]
    if raw_ctx:
        lines.extend(["## 0. Current Raw Video & Reference Style Context"])
        if raw_ctx.get("raw_opening_hook"):
            lines.append(f"- **Raw Opening Hook**: `{raw_ctx['raw_opening_hook']}`")
        if raw_ctx.get("style_targets"):
            st = raw_ctx["style_targets"]
            lines.append(
                f"- **IG Style Target**: `{st.get('source', 'unknown')}` | "
                f"Intent: `{st.get('primary_intent', 'general_creator')}` | "
                f"Shot: `{st.get('avg_shot_len_sec')}s` | Grade: `{st.get('recommended_grade')}`"
            )
        lines.append("")
    lines.extend([
        "## 1. Top-Performing Reference Reels (Ranked by Engagement)",
        "| Rank | Reel ID | Views | Likes | Comments | BPM | Audio | Hook Preview |",
        "|---:|---|---:|---:|---:|---:|---|---|",
    ])
    if records:
        for i, r in enumerate(records[:10], start=1):
            lines.append(
                f"| {i} | `{r['reel_id']}` | {r['views']} | {r['likes']} | {r['comments']} | "
                f"{r['bpm_est']:.1f} | {r['audio_attribution'][:36]} | {r['hook_preview'][:60]} |"
            )
    else:
        lines.append("| 1 | `NONE` | 0 | 0 | 0 | 0.0 | NOT AVAILABLE | Run `cli style-analyze --target <ig_url>` first |")

    lines.extend(["", "## 2. Viral Hook Bank (First 3.0s Formulas)"])
    for h in hooks:
        lines.append(f"- **{h['pattern']}**: \"{h['template']}\" _(Visual: {h['visual_cue']})_")

    lines.extend(["", "## 3. Audio & Sound Design Trends"])
    lines.extend(
        [
            "- **Recommended Tempo Band**: `115–130 BPM` (`tech_pulse_bed.wav`) for tactical/educational Reels; `70–90 BPM` (`cinematic_tension_bed.wav`) for storytelling.",
            "- **J-Cut / Audio-Lead Rule**: Lead visual cuts by `0.15s` of speech or riser (`tension_swell.wav` / `swoosh_deep.wav`) for seamless agency-grade flow.",
            "- **SFX Layering**: Anchor `sub_hit.wav` on hook reveals, `glitch_zap.wav` on `rgb_glitch`, and `tape_stop.wav` before punchline pauses.",
        ]
    )

    lines.extend(["", "## 4. Ready-to-Shoot Viral Video Ideas"])
    if llm_ideas:
        lines.append(llm_ideas)
    else:
        lines.extend(
            [
                f"1. **3-Second Proof Teardown ({niche})**: Open with a bold `word_slam` + `split_top_graphic` breakdown, pace cuts at `<=2.2s`, end with `dm_cta`.",
                f"2. **Mistake vs Fix Split**: Use `before_after_slider` + `golden_hour_slider` to contrast the amateur vs pro workflow in `{niche}`.",
                f"3. **Tools & Stack Reveal**: Use `tools_card` + `editorial_lower_third` over `tech_pulse_bed.wav` with `punch_zoom` on key verbs.",
            ]
        )

    atomic_write_text(report_path, "\n".join(lines) + "\n", encoding="utf-8")
    return {
        "report_md": str(report_path),
        "hook_bank_json": str(hook_bank_path),
        "corpus_count": len(records),
        "hooks_count": len(hooks),
    }
