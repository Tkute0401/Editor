"""Preflight diagnostics, interactive drive setup, skill parity sync, and Windows gates."""

from __future__ import annotations

import hashlib
import json
import os
import shutil
import string
from dataclasses import dataclass, field
from pathlib import Path

from .config import (
    ASSETS_DEFAULT_DIR,
    REMOTION_DIR,
    REPO_ROOT,
    EditorConfig,
    find_binary,
    format_plain_error,
    free_disk_gb,
    has_nvidia_cuda,
    load_config,
    replace_with_retry,
    run_subprocess,
)


@dataclass
class PreflightReport:
    ok: bool = True
    errors: list[str] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)
    info: list[str] = field(default_factory=list)
    remotion_ready: bool = False
    cuda_available: bool = False


def _external_skills_dir() -> Path:
    """Return external skills mirror dir (`VIDEO_EDITOR_SKILLS_DIR` or `~/.gemini/config/skills`)."""
    env_dir = os.environ.get("VIDEO_EDITOR_SKILLS_DIR", "").strip()
    if env_dir:
        return Path(env_dir).expanduser()
    return Path.home() / ".gemini" / "config" / "skills"


def skill_paths(repo_root: Path = REPO_ROOT, skill_name: str = "video-editor") -> list[Path]:
    """Return canonical (`skills/`) + external mirrored SKILL.md paths for `skill_name`."""
    return [
        repo_root / "skills" / skill_name / "SKILL.md",
        _external_skills_dir() / skill_name / "SKILL.md",
    ]


def _normalized_skill_sha256(path: Path) -> str:
    """Hash SKILL.md after normalizing CRLF/LF line endings and stripping trailing whitespace per line."""
    raw = path.read_text(encoding="utf-8")
    norm_lines = [ln.rstrip() for ln in raw.replace("\r\n", "\n").replace("\r", "\n").split("\n")]
    canonical = "\n".join(norm_lines).rstrip("\n") + "\n"
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


def sync_video_editor_skills(repo_root: Path = REPO_ROOT) -> bool:
    """Copy canonical skills/{video-editor,video-editor-effects}/SKILL.md safely to the external skills dir."""
    synced_any = False
    for sname in ("video-editor", "video-editor-effects"):
        canonical, global_copy = skill_paths(repo_root, sname)
        if not canonical.exists():
            continue
        norm_text = "\n".join(
            ln.rstrip() for ln in canonical.read_text(encoding="utf-8").replace("\r\n", "\n").replace("\r", "\n").split("\n")
        ).rstrip("\n") + "\n"
        canonical_tmp = canonical.with_suffix(".md.tmp")
        canonical_tmp.write_text(norm_text, encoding="utf-8", newline="\n")
        replace_with_retry(canonical_tmp, canonical)
        global_copy.parent.mkdir(parents=True, exist_ok=True)
        tmp = global_copy.with_suffix(".md.tmp")
        tmp.write_text(norm_text, encoding="utf-8", newline="\n")
        replace_with_retry(tmp, global_copy)
        synced_any = True
    return synced_any


def check_skill_parity(repo_root: Path = REPO_ROOT) -> tuple[bool, str]:
    checked = 0
    for sname in ("video-editor", "video-editor-effects"):
        paths = skill_paths(repo_root, sname)
        existing = [p for p in paths if p.exists()]
        if not existing:
            continue
        checked += 1
        if len(existing) != len(paths):
            missing = [str(p) for p in paths if not p.exists()]
            return False, format_plain_error(
                "SKILL_MISSING",
                f"Missing mirrored {sname} SKILL.md copies: {', '.join(missing)}",
                "Run: python -m tools.video_editor.cli preflight --sync-skills",
            )
        hashes = {_normalized_skill_sha256(p) for p in paths}
        if len(hashes) != 1:
            return False, format_plain_error(
                "SKILL_DRIFT",
                f"Mirrored {sname} SKILL.md differs between skills/ and external skills dir.",
                "Run: python -m tools.video_editor.cli preflight --sync-skills",
            )
    if checked == 0:
        return True, "video-editor SKILL.md not yet created (skip parity check)."
    return True, f"3-way video-editor SKILL.md SHA-256 parity verified ({checked} skills)."


def list_mounted_drives() -> list[tuple[str, float, float]]:
    """List available local filesystem drives as (root, free_gb, total_gb)."""
    found: list[tuple[str, float, float]] = []
    if os.name == "nt":
        for letter in string.ascii_uppercase:
            drive = Path(f"{letter}:\\")
            if drive.exists():
                try:
                    usage = shutil.disk_usage(str(drive))
                    found.append((str(drive), round(usage.free / (1024 ** 3), 2), round(usage.total / (1024 ** 3), 2)))
                except OSError:
                    continue  # Safe fallback: non-fatal optional probe/cache/cleanup error
    else:
        usage = shutil.disk_usage("/")
        found.append(("/", round(usage.free / (1024 ** 3), 2), round(usage.total / (1024 ** 3), 2)))
    return found


def check_ffmpeg_capabilities(cfg: EditorConfig) -> tuple[bool, list[str], list[str]]:
    """Verify ffmpeg + ffprobe and check ass, libvpx-vp9, zscale/tonemap/colorspace, ebur128, libx264."""
    errors: list[str] = []
    warnings: list[str] = []
    ff = cfg.ffmpeg_bin
    fp = cfg.ffprobe_bin
    if not ff or not fp:
        errors.append(
            format_plain_error(
                "FFMPEG_MISSING",
                "ffmpeg/ffprobe not found on PATH or inside tools_cache/bin/.",
                "Run .\\setup.ps1 or place static Windows ffmpeg.exe and ffprobe.exe into tools/bin/ (or VIDEO_EDITOR_STORAGE_ROOT\\tools_cache\\bin).",
            )
        )
        return False, errors, warnings

    filters_res = run_subprocess([str(ff), "-hide_banner", "-filters"], timeout_sec=15, cfg=cfg)
    enc_res = run_subprocess([str(ff), "-hide_banner", "-encoders"], timeout_sec=15, cfg=cfg)
    filters_txt = filters_res.stdout + filters_res.stderr
    enc_txt = enc_res.stdout + enc_res.stderr

    if " ass " not in filters_txt and "ass " not in filters_txt:
        errors.append(
            format_plain_error(
                "FFMPEG_NO_ASS",
                "Installed FFmpeg build lacks the `ass` (libass) subtitle filter.",
                "Install a full static Windows FFmpeg build (Gyan.dev or BtbN GPL build) into tools_cache/bin/.",
            )
        )
    if "ebur128" not in filters_txt:
        errors.append(
            format_plain_error(
                "FFMPEG_NO_EBUR128",
                "Installed FFmpeg build lacks the `ebur128` loudness measurement filter.",
                "Upgrade FFmpeg to a standard full static build.",
            )
        )
    if "libx264" not in enc_txt:
        errors.append(
            format_plain_error(
                "FFMPEG_NO_X264",
                "Installed FFmpeg build lacks the `libx264` encoder.",
                "Install a GPL static FFmpeg build containing libx264.",
            )
        )
    if "libvpx-vp9" not in enc_txt:
        warnings.append("FFmpeg lacks `libvpx-vp9`; Remotion alpha WebM overlays will auto-fallback to pure FFmpeg cards.")
    if "zscale" not in filters_txt or "tonemap" not in filters_txt:
        if "colorspace" in filters_txt:
            warnings.append("FFmpeg lacks `zscale`/`tonemap`; HDR->SDR conversion will fall back to `colorspace=bt709`.")
        else:
            warnings.append("FFmpeg lacks both `zscale`/`tonemap` and `colorspace`; verify HDR clips manually.")

    return len(errors) == 0, errors, warnings


def check_remotion_health(cfg: EditorConfig) -> tuple[bool, str]:
    """Check Node, Remotion node_modules, and perform lightweight bundle/CLI check."""
    node = find_binary("node")
    if not node:
        return False, "Node.js not found; Remotion overlays unavailable (pure FFmpeg card fallback active)."
    node_modules = REMOTION_DIR / "node_modules"
    if not node_modules.exists():
        return False, "Remotion dependencies not installed yet (`motion_remotion/node_modules` missing). Run `npm install` inside tools/video_editor/motion_remotion or pass --SkipRemotion=false."
    cli_bin = REMOTION_DIR / "node_modules" / ".bin" / ("remotion.cmd" if os.name == "nt" else "remotion")
    if not cli_bin.exists():
        return False, "Remotion CLI missing from node_modules; pure FFmpeg card fallback active."
    pkg_json = REMOTION_DIR / "node_modules" / "@remotion" / "cli" / "package.json"
    ver = "installed"
    if pkg_json.exists():
        try:
            ver = json.loads(pkg_json.read_text(encoding="utf-8")).get("version", "installed")
        except Exception:
            pass  # Safe fallback: non-fatal optional probe/cache/cleanup error
    from .stock_finder import _find_headless_browser

    browser = _find_headless_browser()
    browser_note = browser.name if browser else "Remotion headless-shell"
    return True, f"Remotion ready (@remotion/cli {ver}, browser={browser_note}) under Node."


def run_preflight(cfg: EditorConfig | None = None, *, with_voxcpm: bool = False) -> PreflightReport:
    """Execute all disk, FFmpeg, hardware, Remotion, stock-key, and skill-parity checks."""
    cfg = cfg or load_config()
    report = PreflightReport()

    # 1. Disk space gate
    min_gb = 15.0 if with_voxcpm else 5.0
    free_gb = free_disk_gb(cfg.storage_root)
    if free_gb < min_gb:
        report.ok = False
        report.errors.append(
            format_plain_error(
                "LOW_DISK_SPACE",
                f"Target storage drive ({cfg.storage_root}) has {free_gb:.2f} GB free, below the {min_gb:.1f} GB minimum gate.",
                f"Free at least {min_gb:.1f} GB or set VIDEO_EDITOR_STORAGE_ROOT in .env to another drive.",
            )
        )
    else:
        report.info.append(f"Storage OK: {cfg.storage_root} ({free_gb:.2f} GB free >= {min_gb:.1f} GB gate).")

    # 2. Hardware check
    report.cuda_available = has_nvidia_cuda()
    if report.cuda_available:
        report.info.append("Hardware: NVIDIA CUDA GPU detected.")
    else:
        report.info.append(
            f"Hardware: CPU-only mode active (Whisper={cfg.whisper_model_cpu}/{cfg.whisper_compute_cpu}, threads={cfg.whisper_cpu_threads}; VoxCPM capped <=800 chars/pass)."
        )

    # 3. FFmpeg capabilities
    ff_ok, ff_errs, ff_warns = check_ffmpeg_capabilities(cfg)
    if not ff_ok:
        report.ok = False
    report.errors.extend(ff_errs)
    report.warnings.extend(ff_warns)
    if ff_ok:
        report.info.append(f"FFmpeg OK: {cfg.ffmpeg_bin}")

    # 4. Default CC0 assets check
    if not (ASSETS_DEFAULT_DIR / "LICENSES.md").exists():
        report.warnings.append("Missing tools/video_editor/assets_default/LICENSES.md.")

    # 5. Optional stock API keys
    if not cfg.pexels_api_key and not cfg.pixabay_api_key:
        report.info.append("Stock APIs: PEXELS_API_KEY and PIXABAY_API_KEY not set (optional). Stage 2 council will use Drive/local B-roll + motion cards.")
    else:
        enabled = [name for name, val in (("Pexels", cfg.pexels_api_key), ("Pixabay", cfg.pixabay_api_key)) if val]
        report.info.append(f"Stock APIs enabled: {', '.join(enabled)}.")

    # 6. Remotion check
    rem_ok, rem_msg = check_remotion_health(cfg)
    report.remotion_ready = rem_ok
    if rem_ok:
        report.info.append(rem_msg)
    else:
        report.warnings.append(rem_msg)

    # 7. Skill 3-way parity check
    parity_ok, parity_msg = check_skill_parity(cfg.repo_root)
    if not parity_ok:
        report.ok = False
        report.errors.append(parity_msg)
    else:
        report.info.append(parity_msg)

    # 8. Default council persona resolution check
    from .council import check_default_roster_personas

    roster_ok, _missing_personas, roster_msg = check_default_roster_personas(repo_root=cfg.repo_root)
    if roster_ok:
        report.info.append(roster_msg)
    else:
        report.warnings.append(roster_msg)

    return report


def run_interactive_env_setup() -> Path:
    """Interactive Windows drive picker writing .env cleanly from .env.example."""
    drives = list_mounted_drives()
    print("\n=== Digital Supremacy Video Editor Drive Setup ===")
    for idx, (root, free_gb, total_gb) in enumerate(drives, start=1):
        print(f"  [{idx}] {root}  — Free: {free_gb:.2f} GB / {total_gb:.2f} GB")

    choice = input("Choose drive number for heavy caches & projects [1]: ").strip() or "1"
    idx = max(1, min(len(drives), int(choice))) if choice.isdigit() else 1
    chosen_root = drives[idx - 1][0]
    storage_dir = (
        REPO_ROOT / ".video_editor_storage"
        if chosen_root.upper().startswith("C:")
        else Path(chosen_root) / "DigitalSupremacyStorage"
    )
    storage_dir.mkdir(parents=True, exist_ok=True)

    import re

    example = (REPO_ROOT / ".env.example").read_text(encoding="utf-8")
    updated = re.sub(
        r"^VIDEO_EDITOR_STORAGE_ROOT=.*$",
        f"VIDEO_EDITOR_STORAGE_ROOT={storage_dir}",
        example,
        count=1,
        flags=re.MULTILINE,
    )
    env_file = REPO_ROOT / ".env"
    env_file.write_text(updated, encoding="utf-8")
    print(f"Saved .env with VIDEO_EDITOR_STORAGE_ROOT={storage_dir}")
    return env_file
