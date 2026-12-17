"""Brand Design System (`design.md`) and Quantitative Style Bible (`style_bible.md`/`.json`) generator."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from .config import atomic_write_text
from .schemas import ProjectManifest


def _load_json_if_exists(path: Path) -> dict[str, Any]:
    if not path.is_file():
        return {}
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except Exception:
        return {}


def build_brand_design_doc(
    project_dir: Path,
    design_system: dict[str, Any] | None = None,
    brand_kit: dict[str, Any] | None = None,
) -> tuple[Path, str]:
    """Generate `03_blueprint/design.md` locking 60-30-10 palette, 2-font limit, safe zones, and motion/audio rules."""
    ds = dict(design_system or {})
    if not ds:
        ds = _load_json_if_exists(Path(__file__).resolve().parent / "design_system.json")

    bk = dict(brand_kit or {})
    if not bk:
        bk = _load_json_if_exists(project_dir / "01_input" / "brand_kit" / "brand.json")

    typo = dict(ds.get("typography") or {})
    pal = dict(ds.get("palette") or {})
    motion = dict(ds.get("motion") or {})
    safe = dict(ds.get("safe_zones") or {})
    bans = list(ds.get("bans") or [])

    headline_font = bk.get("headline_font") or typo.get("headline_font") or "Inter, Segoe UI, sans-serif"
    mono_font = bk.get("mono_font") or typo.get("mono_font") or "JetBrains Mono, Consolas, monospace"
    accent_primary = bk.get("accent_primary") or pal.get("accent_primary") or "#F59E0B"
    accent_secondary = bk.get("accent_secondary") or pal.get("accent_secondary") or "#2563EB"
    neutral_dark = bk.get("neutral_dark") or pal.get("neutral_dark") or "#0F172A"
    neutral_light = bk.get("neutral_light") or pal.get("neutral_light") or "#F8FAFC"
    min_contrast = float(typo.get("min_contrast_ratio") or 4.5)

    lines = [
        "# Brand Design System (`design.md`)",
        "",
        "## 1. 60-30-10 Color Palette",
        f"- **60% Dominant Base:** `{neutral_dark}` (dark canvas/cards) / `{neutral_light}` (light canvas/headlines)",
        f"- **30% Secondary:** `{accent_secondary}` (chapter tags, secondary badges, borders)",
        f"- **10% Accent:** `{accent_primary}` (keyword highlights, stats, active pills)",
        "",
        "## 2. Typography & Mobile Legibility (Max 2 Fonts)",
        f"- **Headline / Body Font:** `{headline_font}`",
        f"- **Mono / Data Font:** `{mono_font}`",
        f"- **Contrast Gate:** Minimum `{min_contrast}:1` (WCAG AA) with Drop Shadow, Outline, or Dimmed Backing.",
        f"- **Scale Floor:** Headline >= `{float(typo.get('headline_min_pct_height') or 0.05) * 100:.1f}%` frame height; Subtext >= `{float(typo.get('subtext_min_pct_height') or 0.03) * 100:.1f}%`.",
        "",
        "## 3. Motion Physics & Safe Zones",
        f"- **Easing:** Cubic ease-out / spring (`damping={motion.get('spring', {}).get('damping', 14)}`, `stiffness={motion.get('spring', {}).get('stiffness', 190)}`), `enter={motion.get('enter_sec', 0.25)}s`, `out={motion.get('out_sec', 0.20)}s`.",
        f"- **Density Cap:** Max `{int(motion.get('max_animated_elements_per_card') or 2)}` animated elements per card.",
        f"- **Safe Zones:** `9:16` -> {json.dumps(safe.get('9:16', {}))} | `16:9` -> {json.dumps(safe.get('16:9', {}))}",
        "",
        "## 4. Audio Headroom & SFX Discipline",
        "- **Dialogue Level:** Target `-6 dB` peaks (Mono track); total mix ceiling `< -3 dB` (`-14 LUFS` Shorts/YT, `-16 LUFS` Podcast).",
        "- **SFX Rotation:** Rotate 2–3 variations per category (`whoosh`, `hit`, `click`, `riser`); keep `>= 1.8s` apart.",
        "- **Dramatic Silence:** Drop music `0.25–0.50s` right before punchlines or key reveals.",
        "",
        "## 5. Bans (Never Do)",
        *[f"- `{b}`" for b in bans],
        "",
    ]
    md_text = "\n".join(lines)
    out_path = project_dir / "03_blueprint" / "design.md"
    atomic_write_text(out_path, md_text)
    return out_path, md_text


def build_style_bible(
    project_dir: Path,
    manifest: ProjectManifest,
    targets: dict[str, Any],
    *,
    brand_profile: dict[str, Any] | None = None,
    style_targets: dict[str, Any] | None = None,
) -> tuple[Path, Path, dict[str, Any]]:
    """
    Generate quantitative `03_blueprint/style_bible.json` and `03_blueprint/style_bible.md`
    from measured reference targets and brand/style profiles.
    """
    bp = dict(brand_profile or _load_json_if_exists(project_dir / "02_index" / "brand_voice_profile.json"))
    st = dict(style_targets or _load_json_if_exists(project_dir / "02_index" / "style_targets.json"))

    is_shorts = manifest.target_format == "format_1_shorts"
    avg_shot = float(targets.get("avg_shot_len_sec") or (3.2 if is_shorts else 7.0))
    max_hold = float(targets.get("max_visual_hold_sec") or (4.0 if is_shorts else 10.0))
    vpm_mode = "snappy" if avg_shot <= 2.5 else ("balanced" if avg_shot <= 5.5 else "unhurried")

    bible: dict[str, Any] = {
        "project_slug": manifest.project_slug,
        "target_format": manifest.target_format,
        "source": str(targets.get("source") or "target_look_default"),
        "vpm_mode": vpm_mode,
        "avg_shot_len_sec": round(avg_shot, 2),
        "max_visual_hold_sec": round(max_hold, 2),
        "min_speaker_ratio": float(targets.get("min_speaker_ratio") or 0.40),
        "broll_pct_target": float(targets.get("broll_pct_target") or 0.45),
        "word_budget": {
            "words_per_scene": 15 if is_shorts else 25,
            "target_words_30s": 76,
            "target_words_60s": 142,
        },
        "transition_mix": dict(targets.get("transition_mix") or {"cut": 0.65, "punch_in": 0.25, "wipe_clean": 0.10}),
        "silence_drop_rule": {
            "enabled": True,
            "duration_sec_range": [0.25, 0.50],
            "trigger": "before_punchline_or_reveal",
        },
        "recommended_grade": str(st.get("recommended_grade") or bp.get("recommended_cam_grade") or "clean_creator"),
        "negative_rules": [
            "Do not copy reference watermarks, burned-in captions, or channel logos.",
            "Do not use linear keyframe zooms or cheap crossfades on same-angle cuts.",
            "Do not place captions over the speaker's face, lavalier mic, or platform UI edges.",
            "Do not repeat identical SFX files back-to-back without variant rotation.",
        ],
    }

    json_path = project_dir / "03_blueprint" / "style_bible.json"
    md_path = project_dir / "03_blueprint" / "style_bible.md"
    atomic_write_text(json_path, json.dumps(bible, indent=2) + "\n")

    md_lines = [
        f"# Quantitative Style Bible — `{manifest.project_slug}`",
        "",
        f"- **Format:** `{manifest.target_format}` | **Source:** `{bible['source']}`",
        f"- **Pacing Mode:** `{vpm_mode}` (`avg_shot_len={bible['avg_shot_len_sec']}s`, `max_visual_hold={bible['max_visual_hold_sec']}s`)",
        f"- **Speaker Presence:** `>= {int(bible['min_speaker_ratio'] * 100)}%` | **B-Roll Target:** `{int(bible['broll_pct_target'] * 100)}%`",
        f"- **Word Budget:** `~{bible['word_budget']['words_per_scene']} words/scene` (`~{bible['word_budget']['target_words_30s']} words/30s`, `~{bible['word_budget']['target_words_60s']} words/60s`)",
        f"- **Recommended Grade:** `{bible['recommended_grade']}`",
        f"- **Transition Mix:** `{json.dumps(bible['transition_mix'])}`",
        f"- **Silence Drop Rule:** `{bible['silence_drop_rule']['duration_sec_range'][0]}–{bible['silence_drop_rule']['duration_sec_range'][1]}s` music dropout before punchlines/reveals",
        "",
        "## Negative Rules (What NOT to Copy)",
        *[f"- {r}" for r in bible["negative_rules"]],
        "",
    ]
    atomic_write_text(md_path, "\n".join(md_lines))
    return json_path, md_path, bible
