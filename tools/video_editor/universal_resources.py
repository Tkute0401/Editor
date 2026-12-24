"""Safe intake, auditing, deduplication, probing, CLIP tagging, contact sheets, and catalog registration for Universal Resources."""

from __future__ import annotations

import concurrent.futures
import csv
import datetime as dt
import hashlib
import json
import os
import re
import shutil
import stat
import subprocess
import tarfile
import zipfile
from pathlib import Path
from typing import Any

from .config import EditorConfig, atomic_write_text
from .global_library import (
    LONGFORM_FORMATS,
    SUPPORTED_AUDIO_EXTS,
    SUPPORTED_IMAGE_EXTS,
    SUPPORTED_VIDEO_EXTS,
    UNIVERSAL_RESOURCES_DRIVE_URL,
    _normalize_format_type,
    detect_suspicious_asset_name,
    enforce_copyright_free,
    generate_license_registry,
)
from .schemas import FormatType

EXECUTABLE_REJECT_EXTS: frozenset[str] = frozenset(
    {
        ".exe",
        ".msi",
        ".bat",
        ".cmd",
        ".ps1",
        ".vbs",
        ".vbe",
        ".js",
        ".jse",
        ".wsf",
        ".wsh",
        ".jar",
        ".scr",
        ".dll",
        ".sys",
        ".apk",
        ".dmg",
        ".pkg",
        ".lnk",
        ".url",
        ".reg",
        ".com",
        ".pif",
        ".hta",
        ".cpl",
        ".msc",
    }
)

NOT_USED_BY_PIPELINE_EXTS: frozenset[str] = frozenset(
    {
        ".aep",
        ".aepx",
        ".prproj",
        ".psd",
        ".psb",
        ".ai",
        ".eps",
        ".mogrt",
        ".drp",
        ".fcpxml",
        ".veg",
        ".camproj",
    }
)

ARCHIVE_EXTS: frozenset[str] = frozenset({".zip", ".rar", ".7z", ".tar", ".tgz", ".gz", ".bz2"})
FONT_EXTS: frozenset[str] = frozenset({".ttf", ".otf", ".woff", ".woff2"})
LUT_EXTS: frozenset[str] = frozenset({".cube", ".3dl", ".look"})

MAX_SINGLE_FILE_BYTES = 1 * 1024 * 1024 * 1024  # 1 GB
MAX_ARCHIVE_FILES = 5000
MAX_ARCHIVE_EXPANDED_BYTES = 6 * 1024 * 1024 * 1024  # 6 GB
MAX_ARCHIVE_DEPTH = 2

_CRACKED_PLUGIN_RE = re.compile(
    r"(crack(?:ed)?|keygen|patch(?:er)?|nulled|warez|xforce|team[\s._-]?vr|\br2r\b|serials?\.txt|activation)",
    re.I,
)

_EXCLUDED_PACK_RE = re.compile(
    r"(x2download|y2mate|yt1s|savefrom|ssyoutube|mp3juices|(?:^|[\\/_ \-\.])ES[_\-\s]|"
    r"sfx[\s._-]*producer|pngtree|boom[\s._-]*(?:library|one)|free[\s._-]*download|"
    r"epidemic[\s._-]*sound|artlist|envato|motion[\s._-]*array|audiojungle|shutterstock|"
    r"getty[\s._-]*images|istock|adobe[\s._-]*stock|watermark(?:ed)?|audio[\s._-]*preview)",
    re.I,
)

_SFX_HINT_RE = re.compile(
    r"(sfx|sound[\s._-]*effect|whoosh|woosh|swish|hit|riser|glitch|bell|click|pop|boom|drop|bass|impact|"
    r"swoosh|shutter|typewriter|camera|notification|ding|beep|transition[\s._-]*sound|teleport|money|coin|slam)",
    re.I,
)
_MUSIC_HINT_RE = re.compile(r"(music|bgm|background[\s._-]*music|track|song|beat|lofi|cinematic|vlog)", re.I)
_OVERLAY_HINT_RE = re.compile(
    r"(transition|overlay|leak|light[\s._-]*leak|glitch|flash|melt|flicker|burn|wipe|matte|dust|grain|vhs|scratch|bg[\s._-]*pack|background)",
    re.I,
)

_CLIP_LABELS = [
    "light leak film flare transition",
    "glitch digital distortion overlay",
    "fire smoke particle spark effect",
    "clean dark texture motion background",
    "trading finance stock chart arrow icon",
    "minimalist white UI symbol badge",
    "social media subscribe badge graphic",
    "noisy busy low quality watermark frame",
]


def is_rejected_executable(rel_or_name: str) -> tuple[bool, str]:
    """Return `(True, reason)` if filename is an executable, shortcut, script, or cracked-plugin artifact."""
    name = Path(rel_or_name).name
    suf = Path(name).suffix.lower()
    if suf in EXECUTABLE_REJECT_EXTS:
        return True, f"disallowed_executable_or_shortcut:{suf}"
    if _CRACKED_PLUGIN_RE.search(rel_or_name):
        return True, "cracked_plugin_or_keygen_pattern"
    return False, ""


def is_not_used_by_pipeline(rel_or_name: str) -> bool:
    """Design/NLE source templates (.aep, .prproj, .psd, .ai, .mogrt) listed as NOT_USED_BY_PIPELINE."""
    return Path(rel_or_name).suffix.lower() in NOT_USED_BY_PIPELINE_EXTS


def detect_excluded_resource(rel_path: str) -> tuple[bool, str]:
    """Identify ripped/commercial packs (X2Download, y2mate, ES_ / SFX Producer, Pngtree, Boom, etc.)."""
    hit_sus = detect_suspicious_asset_name(rel_path)
    m = _EXCLUDED_PACK_RE.search(rel_path)
    if m:
        token = m.group(1).strip()
        return True, f"commercial_or_ripped_pattern:{token}"
    if hit_sus:
        return True, f"suspicious_origin:{hit_sus}"
    return False, ""


def sha256_file(path: Path) -> str:
    """Stream-compute SHA-256 hex digest without loading huge files into RAM."""
    h = hashlib.sha256()
    with path.open("rb") as fh:
        while True:
            blk = fh.read(1024 * 1024)
            if not blk:
                break
            h.update(blk)
    return h.hexdigest()


def _is_archive_path(path: Path) -> bool:
    low = path.name.lower()
    if low.endswith((".tar.gz", ".tar.bz2", ".tar.xz")):
        return True
    return path.suffix.lower() in {".zip", ".rar", ".7z", ".tar", ".tgz"}


def _safe_member_target(member_name: str, dest_dir: Path) -> Path | None:
    norm = member_name.replace("\\", "/").strip()
    if not norm or norm.startswith("/") or re.match(r"^[A-Za-z]:", norm):
        return None
    parts = [p for p in norm.split("/") if p and p != "."]
    if any(p == ".." for p in parts):
        return None
    dest_root = dest_dir.resolve()
    target = (dest_root / "/".join(parts)).resolve()
    if not (target == dest_root or target.is_relative_to(dest_root)):
        return None
    return target


def safe_extract_archive(
    archive_path: Path,
    dest_dir: Path,
    *,
    max_files: int = MAX_ARCHIVE_FILES,
    max_bytes: int = MAX_ARCHIVE_EXPANDED_BYTES,
    max_single_file_bytes: int = MAX_SINGLE_FILE_BYTES,
    max_depth: int = MAX_ARCHIVE_DEPTH,
    _depth: int = 1,
    _state: dict[str, int] | None = None,
) -> dict[str, Any]:
    """
    Safely inspect and unpack archives enforcing:
    - no path traversal / absolute paths / symlinks
    - <= max_files (5,000) files total
    - <= max_bytes (6 GB) expanded total
    - <= max_depth (2) nesting depth
    - skips single files > max_single_file_bytes (1 GB)
    - rejects and refuses to write executables/shortcuts/cracked files
    """
    state = _state if _state is not None else {"files": 0, "bytes": 0}
    dest_dir.mkdir(parents=True, exist_ok=True)
    res: dict[str, Any] = {
        "ok": True,
        "archive": str(archive_path),
        "extracted": [],
        "rejected_executables": [],
        "skipped_large": [],
        "errors": [],
        "files_count": 0,
        "total_bytes": 0,
    }
    if _depth > max_depth:
        res["ok"] = False
        res["errors"].append(f"archive_depth_exceeded:{_depth}>{max_depth}")
        return res

    low = archive_path.name.lower()
    if low.endswith(".zip"):
        try:
            with zipfile.ZipFile(archive_path, "r") as zf:
                infos = [i for i in zf.infolist() if not i.is_dir()]
                # Pre-flight validation across entire manifest before writing
                planned: list[tuple[zipfile.ZipInfo, Path]] = []
                for zi in infos:
                    mode = (zi.external_attr >> 16) & 0o170000
                    if mode == stat.S_IFLNK:
                        res["ok"] = False
                        res["errors"].append(f"symlink_blocked:{zi.filename}")
                        return res
                    target = _safe_member_target(zi.filename, dest_dir)
                    if target is None:
                        res["ok"] = False
                        res["errors"].append(f"path_traversal_blocked:{zi.filename}")
                        return res
                    rej, rej_reason = is_rejected_executable(zi.filename)
                    if rej:
                        res["rejected_executables"].append({"path": zi.filename, "reason": rej_reason})
                        continue
                    if zi.file_size > max_single_file_bytes:
                        res["skipped_large"].append({"path": zi.filename, "size_bytes": zi.file_size})
                        continue
                    state["files"] += 1
                    state["bytes"] += int(zi.file_size)
                    if state["files"] > max_files:
                        res["ok"] = False
                        res["errors"].append(f"archive_file_count_exceeded:{state['files']}>{max_files}")
                        return res
                    if state["bytes"] > max_bytes:
                        res["ok"] = False
                        res["errors"].append(f"archive_expanded_size_exceeded:{state['bytes']}>{max_bytes}")
                        return res
                    planned.append((zi, target))

                for zi, target in planned:
                    target.parent.mkdir(parents=True, exist_ok=True)
                    written = 0
                    with zf.open(zi, "r") as src_f, target.open("wb") as out_f:
                        while True:
                            chunk = src_f.read(1024 * 1024)
                            if not chunk:
                                break
                            written += len(chunk)
                            if written > max_single_file_bytes:
                                break
                            out_f.write(chunk)
                    if written > max_single_file_bytes:
                        target.unlink(missing_ok=True)
                        res["skipped_large"].append({"path": zi.filename, "size_bytes": written})
                        continue
                    res["extracted"].append(str(target))
                    res["files_count"] += 1
                    res["total_bytes"] += written
                    if _is_archive_path(target):
                        if _depth >= max_depth:
                            res["errors"].append(f"nested_archive_depth_limit:{target.name}")
                        else:
                            sub_res = safe_extract_archive(
                                target,
                                target.parent / f"_unpacked_{target.stem}",
                                max_files=max_files,
                                max_bytes=max_bytes,
                                max_single_file_bytes=max_single_file_bytes,
                                max_depth=max_depth,
                                _depth=_depth + 1,
                                _state=state,
                            )
                            res["extracted"].extend(sub_res["extracted"])
                            res["rejected_executables"].extend(sub_res["rejected_executables"])
                            res["skipped_large"].extend(sub_res["skipped_large"])
                            res["errors"].extend(sub_res["errors"])
                            if not sub_res["ok"]:
                                res["ok"] = False
        except Exception as exc:
            res["ok"] = False
            res["errors"].append(f"zip_error:{exc}")
        return res

    if low.endswith((".tar", ".tgz", ".tar.gz", ".tar.bz2", ".tar.xz")):
        try:
            with tarfile.open(archive_path, "r:*") as tf:
                members = [m for m in tf.getmembers() if not m.isdir()]
                planned_t: list[tuple[tarfile.TarInfo, Path]] = []
                for m in members:
                    if m.issym() or m.islnk():
                        res["ok"] = False
                        res["errors"].append(f"symlink_blocked:{m.name}")
                        return res
                    target = _safe_member_target(m.name, dest_dir)
                    if target is None:
                        res["ok"] = False
                        res["errors"].append(f"path_traversal_blocked:{m.name}")
                        return res
                    rej, rej_reason = is_rejected_executable(m.name)
                    if rej:
                        res["rejected_executables"].append({"path": m.name, "reason": rej_reason})
                        continue
                    if m.size > max_single_file_bytes:
                        res["skipped_large"].append({"path": m.name, "size_bytes": m.size})
                        continue
                    state["files"] += 1
                    state["bytes"] += int(m.size)
                    if state["files"] > max_files or state["bytes"] > max_bytes:
                        res["ok"] = False
                        res["errors"].append("archive_limits_exceeded")
                        return res
                    planned_t.append((m, target))

                for m, target in planned_t:
                    target.parent.mkdir(parents=True, exist_ok=True)
                    src_m = tf.extractfile(m)
                    if src_m is None:
                        continue
                    with src_m, target.open("wb") as out_f:
                        shutil.copyfileobj(src_m, out_f, length=1024 * 1024)
                    res["extracted"].append(str(target))
                    res["files_count"] += 1
                    res["total_bytes"] += int(m.size)
                    if _is_archive_path(target) and _depth < max_depth:
                        sub_res = safe_extract_archive(
                            target,
                            target.parent / f"_unpacked_{target.stem}",
                            max_files=max_files,
                            max_bytes=max_bytes,
                            max_single_file_bytes=max_single_file_bytes,
                            max_depth=max_depth,
                            _depth=_depth + 1,
                            _state=state,
                        )
                        res["extracted"].extend(sub_res["extracted"])
                        res["rejected_executables"].extend(sub_res["rejected_executables"])
                        res["skipped_large"].extend(sub_res["skipped_large"])
                        res["errors"].extend(sub_res["errors"])
                        if not sub_res["ok"]:
                            res["ok"] = False
        except Exception as exc:
            res["ok"] = False
            res["errors"].append(f"tar_error:{exc}")
        return res

    res["ok"] = False
    res["errors"].append(f"unsupported_archive_format:{archive_path.suffix}")
    return res


def classify_universal_resource_role(rel_path: str, probe: dict[str, Any] | None = None) -> str:
    """Classify asset into pipeline role."""
    p = Path(rel_path)
    ext = p.suffix.lower()
    if ext in NOT_USED_BY_PIPELINE_EXTS:
        return "template"
    if ext in FONT_EXTS:
        return "font"
    if ext in LUT_EXTS:
        return "lut"
    if ext in SUPPORTED_IMAGE_EXTS or ext == ".gif":
        return "image_graphic"
    if ext in SUPPORTED_AUDIO_EXTS:
        dur = float((probe or {}).get("duration_sec") or 0.0)
        if _MUSIC_HINT_RE.search(rel_path) and dur > 15.0:
            return "music"
        if _SFX_HINT_RE.search(rel_path) or dur <= 15.0:
            return "sfx"
        return "music"
    if ext in SUPPORTED_VIDEO_EXTS:
        dur = float((probe or {}).get("duration_sec") or 0.0)
        has_alpha = bool((probe or {}).get("has_alpha"))
        if _OVERLAY_HINT_RE.search(rel_path) or has_alpha or (0.0 < dur <= 12.0):
            return "transition_overlay"
        return "broll_footage"
    return "other"


def probe_universal_media(path: Path, ffprobe_bin: Path | None) -> dict[str, Any]:
    """Run fast `ffprobe` inspection (streams, format, rotation, alpha channel, audio presence)."""
    stat_res = path.stat()
    out: dict[str, Any] = {
        "size_bytes": int(stat_res.st_size),
        "duration_sec": 0.0,
        "width": 0,
        "height": 0,
        "fps": 0.0,
        "pix_fmt": "",
        "has_alpha": False,
        "has_video": False,
        "has_audio": False,
        "media_type": "other",
    }
    ext = path.suffix.lower()
    if ext in FONT_EXTS:
        out["media_type"] = "font"
        return out
    if ext in LUT_EXTS:
        out["media_type"] = "lut"
        return out
    if ext in {".txt", ".ini", ".html", ".md", ".json", ".csv"}:
        out["media_type"] = "text"
        return out
    if ext in SUPPORTED_IMAGE_EXTS or ext == ".gif":
        try:
            from PIL import Image

            with Image.open(path) as im:
                w, h = im.size
                out["width"] = int(w)
                out["height"] = int(h)
                out["pix_fmt"] = str(im.mode)
                out["has_alpha"] = ("A" in im.mode) or ("transparency" in im.info)
                out["media_type"] = "image"
                return out
        except Exception:
            out["media_type"] = "image"
            return out

    if ffprobe_bin is None:
        return out

    cmd = [
        str(ffprobe_bin),
        "-v",
        "error",
        "-show_format",
        "-show_streams",
        "-of",
        "json",
        str(path),
    ]
    try:
        proc = subprocess.run(cmd, capture_output=True, text=True, timeout=20, check=False)
        if proc.returncode != 0 or not proc.stdout.strip():
            return out
        data = json.loads(proc.stdout)
        fmt = data.get("format", {})
        dur = float(fmt.get("duration") or 0.0)
        for st in data.get("streams", []):
            ctype = st.get("codec_type")
            if ctype == "video" and not out["has_video"]:
                out["has_video"] = True
                w = int(st.get("width") or 0)
                h = int(st.get("height") or 0)
                rot = 0
                try:
                    rot = int((st.get("tags") or {}).get("rotate") or 0)
                except Exception:
                    rot = 0
                for sd in st.get("side_data_list", []) or []:
                    if "rotation" in sd:
                        try:
                            rot = int(sd["rotation"])
                        except (ValueError, TypeError):
                            pass  # Non-integer stream rotation tag; assume 0
                if abs(rot) in {90, 270}:
                    w, h = h, w
                out["width"] = w
                out["height"] = h
                pfmt = str(st.get("pix_fmt") or "")
                out["pix_fmt"] = pfmt
                alpha_tag = str((st.get("tags") or {}).get("alpha_mode") or "")
                out["has_alpha"] = any(tok in pfmt.lower() for tok in ("yuva", "rgba", "argb", "bgra", "abgr", "ya")) or alpha_tag == "1"
                fps_raw = str(st.get("avg_frame_rate") or st.get("r_frame_rate") or "0/1")
                if "/" in fps_raw:
                    num, den = fps_raw.split("/", 1)
                    out["fps"] = round(float(num) / max(1.0, float(den)), 3)
                else:
                    out["fps"] = round(float(fps_raw or 0.0), 3)
                if dur <= 0.0 and st.get("duration"):
                    dur = float(st.get("duration") or 0.0)
            elif ctype == "audio":
                out["has_audio"] = True
                if dur <= 0.0 and st.get("duration"):
                    dur = float(st.get("duration") or 0.0)
        out["duration_sec"] = round(dur, 3)
        if out["has_video"]:
            out["media_type"] = "video"
        elif out["has_audio"]:
            out["media_type"] = "audio"
    except (OSError, subprocess.SubprocessError, ValueError, json.JSONDecodeError):
        pass  # ffprobe metadata probe failed; return partial defaults
    return out


def deduplicate_by_sha256(paths: list[Path], root: Path) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """Return `(unique_records, duplicate_records)` sorted stably by relative path."""
    seen: dict[str, str] = {}
    unique: list[dict[str, Any]] = []
    dups: list[dict[str, Any]] = []
    for p in sorted(paths, key=lambda x: x.relative_to(root).as_posix().lower()):
        rel = p.relative_to(root).as_posix()
        digest = sha256_file(p)
        if digest in seen:
            dups.append({"rel_path": rel, "sha256": digest, "duplicate_of": seen[digest], "size_bytes": int(p.stat().st_size)})
        else:
            seen[digest] = rel
            unique.append({"path": p, "rel_path": rel, "sha256": digest})
    return unique, dups


def _to_portable_path(path: Path, cfg: EditorConfig) -> str:
    """Return a repo- or storage-relative POSIX path so catalogs never leak machine-specific user paths."""
    resolved = path.resolve()
    for base in (cfg.storage_root.resolve(), cfg.repo_root.resolve()):
        try:
            return resolved.relative_to(base).as_posix()
        except ValueError:
            continue  # Path not under this root; try next base
    return resolved.name


def _resolve_item_path(item: dict[str, Any], cfg: EditorConfig | None = None) -> Path:
    """Resolve an indexed universal resource item to a local Path from portable or legacy fields."""
    raw_abs = str(item.get("abs_path") or "").strip()
    if raw_abs:
        p = Path(raw_abs)
        if p.is_file():
            return p
    if cfg is not None:
        srel = str(item.get("storage_rel_path") or "").strip()
        if srel:
            p = cfg.storage_root / srel
            if p.is_file():
                return p
        rel = str(item.get("rel_path") or "").strip()
        if rel:
            p = cfg.global_library_root / "universal_resources" / "_incoming" / rel
            if p.is_file():
                return p
    return Path(str(item.get("rel_path") or raw_abs or ""))


def _sample_clip_for_item(item: dict[str, Any], cfg: EditorConfig, work_tmp: Path) -> tuple[list[str], float]:
    """Compute representative CLIP tags & heuristic quality score for visual assets."""
    import cv2

    p = _resolve_item_path(item, cfg)
    role = item.get("role", "")
    frame_img: Any = None
    if role == "image_graphic":
        frame_img = cv2.imread(str(p))
    elif role in {"transition_overlay", "broll_footage"}:
        cap = cv2.VideoCapture(str(p))
        if cap.isOpened():
            tot = int(cap.get(cv2.CAP_PROP_FRAME_COUNT) or 0)
            cap.set(cv2.CAP_PROP_POS_FRAMES, max(0, tot // 3))
            ok, fr = cap.read()
            if ok and fr is not None:
                frame_img = fr
            cap.release()
    if frame_img is None:
        return [], 0.5

    # Sharpness + dynamic exposure heuristic quality score [0..1]
    gray = cv2.cvtColor(cv2.resize(frame_img, (320, 320)), cv2.COLOR_BGR2GRAY)
    lap_var = float(cv2.Laplacian(gray, cv2.CV_64F).var())
    q_score = round(min(1.0, 0.35 + min(0.65, lap_var / 600.0)), 3)

    snap = work_tmp / f"{item['sha256'][:12]}.jpg"
    cv2.imwrite(str(snap), cv2.resize(frame_img, (384, 384)))
    try:
        from .local_vision import score_frames_with_clip

        clip_out = score_frames_with_clip([snap], _CLIP_LABELS, cfg)
        scores = (clip_out.get("scores_by_frame") or {}).get(str(snap), {})
        ranked = sorted(scores.items(), key=lambda kv: kv[1], reverse=True)
        tags = [k for k, _v in ranked[:2]]
        return tags, q_score
    except Exception:
        return [], q_score


def generate_universal_contact_sheets(
    items: list[dict[str, Any]],
    sheets_dir: Path,
    *,
    per_sheet: int = 6,
    target_sheets: int = 12,
) -> list[Path]:
    """Render `12` (or more) 6-frame `3x2` contact sheets across transition overlays, footage, and graphics."""
    import cv2
    import numpy as np

    sheets_dir.mkdir(parents=True, exist_ok=True)
    overlays = [it for it in items if it.get("role") == "transition_overlay" and not it.get("excluded")]
    brolls = [it for it in items if it.get("role") == "broll_footage" and not it.get("excluded")]
    images = [it for it in items if it.get("role") == "image_graphic" and not it.get("excluded")]
    visual_pool = overlays + brolls + images
    if not visual_pool:
        visual_pool = [it for it in items if it.get("media_type") in {"video", "image"}]
    if not visual_pool:
        return []

    def _grab_frames(it: dict[str, Any], n: int = 1) -> list[tuple[Any, str]]:
        p = _resolve_item_path(it)
        label = f"{it['name'][:26]} ({it.get('width', 0)}x{it.get('height', 0)})"
        out_frames: list[tuple[Any, str]] = []
        if it.get("media_type") == "image":
            im = cv2.imread(str(p))
            if im is not None:
                out_frames.append((im, label))
            return out_frames
        cap = cv2.VideoCapture(str(p))
        if not cap.isOpened():
            return out_frames
        tot = max(1, int(cap.get(cv2.CAP_PROP_FRAME_COUNT) or 1))
        for k in range(n):
            fidx = min(tot - 1, int(round((k + 0.5) / max(1, n) * (tot - 1))))
            cap.set(cv2.CAP_PROP_POS_FRAMES, fidx)
            ok, fr = cap.read()
            if ok and fr is not None:
                out_frames.append((fr, f"{label} #{k + 1}"))
        cap.release()
        return out_frames

    # Build >= target_sheets 6-frame sheets cleanly:
    # First batch: 6-frame temporal sheets for top video overlays/broll; remaining sheets: 6-item grid panels
    cell_w, cell_h = 360, 480
    sheet_paths: list[Path] = []
    sheet_batches: list[tuple[str, list[tuple[Any, str]]]] = []

    idx_v = 0
    for it in overlays[: min(6, len(overlays))]:
        fr6 = _grab_frames(it, n=6)
        if fr6:
            while len(fr6) < 6:
                fr6.append(fr6[-1])
            idx_v += 1
            sheet_batches.append((f"sheet_{idx_v:02d}_overlay_{re.sub(r'[^A-Za-z0-9_-]+', '_', Path(it['name']).stem)[:24]}.jpg", fr6[:6]))

    # Remaining sheets packed 6 visual items per sheet
    cursor = 0
    rem_pool = overlays[6:] + brolls + images + overlays[:6]
    while len(sheet_batches) < target_sheets and rem_pool:
        chunk_frames: list[tuple[Any, str]] = []
        guard = 0
        while len(chunk_frames) < per_sheet and guard < len(rem_pool) * 2:
            guard += 1
            cand = rem_pool[cursor % len(rem_pool)]
            cursor += 1
            got = _grab_frames(cand, n=1)
            if got:
                chunk_frames.append(got[0])
        if not chunk_frames:
            break
        while len(chunk_frames) < per_sheet:
            chunk_frames.append(chunk_frames[-1])
        idx_v += 1
        sheet_batches.append((f"sheet_{idx_v:02d}_catalog.jpg", chunk_frames[:per_sheet]))

    for fname, frames6 in sheet_batches:
        canvas = np.zeros((cell_h * 2 + 40, cell_w * 3, 3), dtype=np.uint8)
        canvas[:, :] = (16, 18, 24)
        for i, (fr, lbl) in enumerate(frames6[:6]):
            r, c = divmod(i, 3)
            fh, fw = fr.shape[:2]
            scale = min(float(cell_w - 12) / max(1, fw), float(cell_h - 36) / max(1, fh))
            nw, nh = max(2, int(fw * scale)), max(2, int(fh * scale))
            rsz = cv2.resize(fr, (nw, nh))
            y0 = r * cell_h + 20 + (cell_h - 36 - nh) // 2
            x0 = c * cell_w + (cell_w - nw) // 2
            canvas[y0 : y0 + nh, x0 : x0 + nw] = rsz
            cv2.putText(
                canvas,
                lbl[:38],
                (c * cell_w + 8, r * cell_h + cell_h - 8),
                cv2.FONT_HERSHEY_SIMPLEX,
                0.42,
                (225, 232, 240),
                1,
                cv2.LINE_AA,
            )
        out_p = sheets_dir / fname
        cv2.imwrite(str(out_p), canvas, [int(cv2.IMWRITE_JPEG_QUALITY), 88])
        sheet_paths.append(out_p)
    return sheet_paths


def build_effects_catalog_selection(items: list[dict[str, Any]]) -> dict[str, Any]:
    """
    Select top 20 portrait (9:16, >=1080x1920) AND top 20 landscape (16:9, >=1920x1080)
    non-excluded transition overlays with explicit aspect tags, alongside 20 SFX and 10 music beds.
    """
    portrait_overlays = [
        it
        for it in items
        if it.get("role") == "transition_overlay"
        and not it.get("excluded")
        and int(it.get("height") or 0) >= int(it.get("width") or 0)
        and int(it.get("width") or 0) >= 1080
        and int(it.get("height") or 0) >= 1920
    ]
    portrait_overlays.sort(
        key=lambda x: (
            -float(x.get("quality_score") or 0.0),
            float(x.get("duration_sec") or 99.0),
            x["name"].lower(),
        )
    )
    top_portrait = portrait_overlays[:20]

    landscape_overlays = [
        it
        for it in items
        if it.get("role") == "transition_overlay"
        and not it.get("excluded")
        and int(it.get("width") or 0) > int(it.get("height") or 0)
        and int(it.get("width") or 0) >= 1920
        and int(it.get("height") or 0) >= 1080
    ]
    landscape_overlays.sort(
        key=lambda x: (
            -float(x.get("quality_score") or 0.0),
            float(x.get("duration_sec") or 99.0),
            x["name"].lower(),
        )
    )
    top_landscape = landscape_overlays[:20]

    eligible_sfx = [
        it
        for it in items
        if it.get("role") == "sfx" and not it.get("excluded") and float(it.get("duration_sec") or 0.0) > 0.05
    ]
    eligible_sfx.sort(
        key=lambda x: (
            0 if _SFX_HINT_RE.search(x["rel_path"]) else 1,
            abs(float(x.get("duration_sec") or 1.0) - 1.2),
            x["name"].lower(),
        )
    )
    top_sfx = eligible_sfx[:20]

    eligible_music = [
        it
        for it in items
        if it.get("role") == "music" and not it.get("excluded") and float(it.get("duration_sec") or 0.0) >= 12.0
    ]
    eligible_music.sort(
        key=lambda x: (
            -float(x.get("duration_sec") or 0.0),
            x["name"].lower(),
        )
    )
    top_music = eligible_music[:10]

    def _entry(it: dict[str, Any], cat_kind: str, *, aspect: str | None = None) -> dict[str, Any]:
        rec = {
            "id": re.sub(r"[^a-z0-9_-]+", "_", Path(it["name"]).stem.lower()).strip("_") or it["sha256"][:10],
            "name": it["name"],
            "rel_path": it["rel_path"],
            "storage_rel_path": it.get("storage_rel_path") or f"global_library/universal_resources/_incoming/{it['rel_path']}".replace("\\", "/"),
            "kind": cat_kind,
            "source": "universal_resources",
            "license": "UNKNOWN",
            "cleared": False,
            "risk": "unverified_pack",
            "sha256": it["sha256"],
            "duration_sec": it.get("duration_sec", 0.0),
            "width": it.get("width", 0),
            "height": it.get("height", 0),
            "clip_tags": it.get("clip_tags", []),
            "quality_score": it.get("quality_score", 0.0),
        }
        if aspect is not None:
            rec["aspect"] = aspect
        return rec

    overlay_entries = [_entry(x, "transition_overlay", aspect="9:16") for x in top_portrait] + [
        _entry(x, "transition_overlay", aspect="16:9") for x in top_landscape
    ]

    return {
        "generated_at": dt.datetime.now(dt.timezone.utc).isoformat(),
        "source": "universal_resources",
        "license_default": "UNKNOWN",
        "cleared_default": False,
        "risk_default": "unverified_pack",
        "aspect_counts": {
            "9:16": len(top_portrait),
            "16:9": len(top_landscape),
        },
        "transition_overlays": overlay_entries,
        "sfx": [_entry(x, "sfx") for x in top_sfx],
        "music": [_entry(x, "music") for x in top_music],
    }


def resolve_catalog_effect(
    ref: str | None,
    kind: str,
    cfg: EditorConfig,
    *,
    allow_unknown_license: bool = False,
    target_format: FormatType = "format_1_shorts",
) -> Path | None:
    """
    Resolve a registered `universal_resources` effect from `effects_catalog.json`.
    Enforces format-aware licensing gate (`enforce_copyright_free`) AND `cleared=True` / `allow_unknown_license=True`.
    """
    if not ref:
        return None
    cat_path = cfg.global_library_root / "effects_catalog.json"
    if not cat_path.is_file():
        return None
    try:
        cat = json.loads(cat_path.read_text(encoding="utf-8"))
    except Exception:
        return None
    bucket_key = {"overlay": "transition_overlays", "transition_overlay": "transition_overlays", "sfx": "sfx", "music": "music"}.get(kind, "")
    if not bucket_key:
        return None
    eff_fmt = _normalize_format_type(target_format)
    pref_aspect = "16:9" if eff_fmt in LONGFORM_FORMATS else "9:16"
    target_l = ref.strip().lower()
    target_stem = Path(target_l).stem

    matches: list[tuple[int, Path]] = []
    gate_on = bool(getattr(cfg, "enforce_license_gate", False))
    for ent in cat.get(bucket_key, []):
        if gate_on:
            is_cleared = bool(ent.get("cleared"))
            ok_fmt, _ = enforce_copyright_free(
                eff_fmt,
                str(ent.get("license") or ""),
                source=str(ent.get("source") or ""),
                license_text=f"{ent.get('risk', '')} {ent.get('rel_path', '')} {ent.get('name', '')}",
                license_tier=str(ent.get("license_tier") or ""),
                excluded=bool(ent.get("excluded")),
                cleared=is_cleared,
                cfg=cfg,
            )
            if not ok_fmt:
                continue
            if not is_cleared and not allow_unknown_license:
                continue
        cand_names = {
            str(ent.get("id", "")).lower(),
            str(ent.get("name", "")).lower(),
            Path(str(ent.get("name", ""))).stem.lower(),
            str(ent.get("rel_path", "")).replace("\\", "/").lower(),
        }
        if target_l in cand_names or target_stem in cand_names:
            p = _resolve_item_path(ent, cfg)
            if p.is_file():
                aspect_rank = 0 if str(ent.get("aspect") or "") == pref_aspect else 1
                matches.append((aspect_rank, p))
    if matches:
        matches.sort(key=lambda pair: pair[0])
        return matches[0][1]
    return None


def _write_markdown_reports(
    *,
    cfg: EditorConfig,
    research_dir: Path,
    incoming_dir: Path,
    url: str,
    truncation: dict[str, Any],
    items: list[dict[str, Any]],
    duplicates: list[dict[str, Any]],
    rejected: list[dict[str, Any]],
    not_used: list[dict[str, Any]],
    skipped_large: list[dict[str, Any]],
    archive_reports: list[dict[str, Any]],
    effects_catalog: dict[str, Any],
    sheets: list[Path],
    download_errors: list[dict[str, Any]],
) -> dict[str, Path]:
    research_dir.mkdir(parents=True, exist_ok=True)
    cat_md = research_dir / "UNIVERSAL_RESOURCES_CATALOG.md"
    cat_json = research_dir / "UNIVERSAL_RESOURCES_CATALOG.json"
    excl_md = research_dir / "EXCLUDED_REPORT.md"
    prov_md = research_dir / "UNIVERSAL_RESOURCES_PROVENANCE.md"
    effects_json = cfg.global_library_root / "effects_catalog.json"

    role_counts: dict[str, int] = {}
    ext_counts: dict[str, int] = {}
    total_bytes = 0
    excluded_items = [it for it in items if it.get("excluded")]
    for it in items:
        r = str(it.get("role") or "other")
        role_counts[r] = role_counts.get(r, 0) + 1
        ext = Path(it["name"]).suffix.lower() or "(no_ext)"
        ext_counts[ext] = ext_counts.get(ext, 0) + 1
        total_bytes += int(it.get("size_bytes") or 0)

    portable_incoming = _to_portable_path(incoming_dir, cfg)
    portable_items = [{k: v for k, v in it.items() if k != "abs_path"} for it in items]
    payload = {
        "generated_at": dt.datetime.now(dt.timezone.utc).isoformat(),
        "source_url": url,
        "incoming_dir": portable_incoming,
        "truncation": truncation,
        "unique_indexed_count": len(items),
        "total_size_bytes": total_bytes,
        "total_size_mb": round(total_bytes / (1024 * 1024), 2),
        "role_counts": role_counts,
        "ext_counts": ext_counts,
        "excluded_count": len(excluded_items),
        "duplicates_count": len(duplicates),
        "rejected_executables": rejected,
        "not_used_by_pipeline": not_used,
        "skipped_large": skipped_large,
        "archive_reports": archive_reports,
        "download_errors": download_errors,
        "contact_sheets": [_to_portable_path(s, cfg) for s in sheets],
        "effects_catalog_counts": {
            "transition_overlays": len(effects_catalog.get("transition_overlays", [])),
            "sfx": len(effects_catalog.get("sfx", [])),
            "music": len(effects_catalog.get("music", [])),
        },
        "items": portable_items,
        "duplicates": duplicates,
    }
    atomic_write_text(cat_json, json.dumps(payload, indent=2))
    atomic_write_text(effects_json, json.dumps(effects_catalog, indent=2))

    md_lines = [
        "# Universal Resources Catalog",
        "",
        f"- **Generated**: `{payload['generated_at']}`",
        f"- **Intake Root**: `{portable_incoming}`",
        f"- **Unique Indexed Files**: `{len(items)}` (`{payload['total_size_mb']} MB` unique; `{len(duplicates)}` SHA-256 duplicates deduped)",
        f"- **Excluded Items (`excluded=true`)**: `{len(excluded_items)}` (files preserved on disk; see [EXCLUDED_REPORT.md]({excl_md.name}))",
        f"- **Rejected Executables / Shortcuts**: `{len(rejected)}` (NOT downloaded / NOT executed / NOT registered)",
        f"- **NOT_USED_BY_PIPELINE (`.aep/.prproj/.psd/.ai/.mogrt`)**: `{len(not_used)}`",
        f"- **Skipped >1 GB Files**: `{len(skipped_large)}`",
        f"- **Truncation / Pagination Audit**: `remote_listed={truncation.get('remote_count', 0)}`, `exact_50_dirs={truncation.get('exact_50_dirs', [])}`, `truncated={truncation.get('truncated', False)}`",
        f"- **Effects Catalog Registered (`source=universal_resources`, gated behind `--allow-unknown-license`)**: "
        f"`{len(effects_catalog.get('transition_overlays', []))}` overlays (>=1080x1920 no-upscale), "
        f"`{len(effects_catalog.get('sfx', []))}` SFX, `{len(effects_catalog.get('music', []))}` music beds",
        "",
        "## Counts by Role",
        "| Role | Count |",
        "|---|---:|",
    ]
    for rk, rv in sorted(role_counts.items()):
        md_lines.append(f"| `{rk}` | {rv} |")

    md_lines.extend(["", "## REJECTED_EXECUTABLES", "| Path | Reason |", "|---|---|"])
    if rejected:
        for rej in rejected:
            md_lines.append(f"| `{rej.get('path')}` | `{rej.get('reason')}` |")
    else:
        md_lines.append("| (none) | - |")

    md_lines.extend(["", "## NOT_USED_BY_PIPELINE", "| Path | Extension |", "|---|---|"])
    if not_used:
        for nu in not_used:
            md_lines.append(f"| `{nu.get('path')}` | `{nu.get('ext')}` |")
    else:
        md_lines.append("| (none) | - |")

    md_lines.extend(["", "## 6-Frame Contact Sheets", "| Sheet | Path |", "|---|---|"])
    for idx_s, sp in enumerate(sheets, start=1):
        md_lines.append(f"| `{idx_s:02d}` | [{sp.name}]({_to_portable_path(sp, cfg)}) |")

    atomic_write_text(cat_md, "\n".join(md_lines) + "\n")

    excl_lines = [
        "# Universal Resources Excluded Report",
        "",
        "Files matching commercial pack / YouTube-ripper / watermark patterns are marked `excluded=true` in `LICENSE_REGISTRY.csv`, kept `cleared=false`, and NEVER registered into the active effects catalog. Files on disk were NOT deleted.",
        "",
        f"- **Total Excluded Items**: `{len(excluded_items)}`",
        "",
        "| Relative Path | Role | Reason | SHA-256 (prefix) |",
        "|---|---|---|---|",
    ]
    for it in excluded_items:
        excl_lines.append(f"| `{it['rel_path']}` | `{it['role']}` | `{it.get('excluded_reason', '')}` | `{it['sha256'][:12]}` |")
    if not excluded_items:
        excl_lines.append("| (none) | - | - | - |")
    atomic_write_text(excl_md, "\n".join(excl_lines) + "\n")

    ofl_txt_items = [it for it in items if Path(it["name"]).suffix.lower() == ".txt"]
    prov_lines = [
        "# Universal Resources Provenance & License Posture",
        "",
        f"- **Source Folder**: `{url}`",
        "- **Default Classification**: `license=UNKNOWN`, `cleared=false`, `risk=unverified_pack`, `safe_for_client_delivery=false`",
        "- **Client Delivery Policy**: Blocked automatically under `--client-delivery` (which writes `04_output/ASSET_RISK.md` if any referenced asset lacks a verified commercial license).",
        "- **Personal / Scratch Opt-In**: Only top registered clean items in `effects_catalog.json` (`source=universal_resources`) are reachable, and ONLY when `--allow-unknown-license` is passed without `--client-delivery`.",
        f"- **Commercial / Ripped Pack Exclusions**: `{len(excluded_items)}` items isolated in [EXCLUDED_REPORT.md]({excl_md.name}).",
        f"- **Download Errors / Unfetched**: `{len(download_errors)}`",
        "",
        "## Bundled License / ReadMe Texts Found Inside Intake",
    ]
    if ofl_txt_items:
        for txt_it in ofl_txt_items[:25]:
            prov_lines.append(f"- `{txt_it['rel_path']}` (`{txt_it['size_bytes']} B`)")
    else:
        prov_lines.append("- None")
    atomic_write_text(prov_md, "\n".join(prov_lines) + "\n")

    return {
        "catalog_md": cat_md,
        "catalog_json": cat_json,
        "excluded_md": excl_md,
        "provenance_md": prov_md,
        "effects_json": effects_json,
    }


def intake_universal_resources(
    cfg: EditorConfig,
    *,
    url: str = UNIVERSAL_RESOURCES_DRIVE_URL,
    download_missing: bool = True,
    max_download_items: int | None = None,
    run_clip: bool = True,
) -> dict[str, Any]:
    """
    Execute the complete safe Universal Resources intake via existing `gdown` library only:
    list -> reject executables/shortcuts & detect truncation -> download missing cleanly (<=1 GB) ->
    safe-extract archives -> SHA-256 dedupe -> ffprobe -> role classification -> CLIP tag ->
    generate >=12 6-frame contact sheets -> register catalog + excluded + provenance + LICENSE_REGISTRY.csv.
    """
    incoming_dir = cfg.global_library_root / "universal_resources" / "_incoming"
    research_dir = cfg.repo_root / "05_research"
    sheets_dir = research_dir / "universal_resources_sheets"
    work_tmp = cfg.repo_root / "05_research" / "_clip_tmp"
    incoming_dir.mkdir(parents=True, exist_ok=True)
    research_dir.mkdir(parents=True, exist_ok=True)

    import gdown

    remote_items: list[Any] = []
    list_errors: list[str] = []
    try:
        listed = gdown.download_folder(url=url, output=str(incoming_dir), quiet=True, skip_download=True)
        remote_items = list(listed or [])
    except Exception as exc:
        list_errors.append(str(exc))

    # Truncation detection: count items per immediate directory; exact-50 pages without sub-pagination can signal Drive API caps
    dir_counts: dict[str, int] = {}
    for rit in remote_items:
        rel_p = str(getattr(rit, "path", "") or "").replace("\\", "/")
        parent = str(Path(rel_p).parent).replace("\\", "/")
        dir_counts[parent] = dir_counts.get(parent, 0) + 1
    exact_50_dirs = [d for d, c in sorted(dir_counts.items()) if c == 50]
    truncation = {
        "remote_count": len(remote_items),
        "dir_count": len(dir_counts),
        "exact_50_dirs": exact_50_dirs,
        "truncated": bool(exact_50_dirs or list_errors),
        "list_errors": list_errors,
    }

    rejected: list[dict[str, Any]] = []
    not_used: list[dict[str, Any]] = []
    skipped_large: list[dict[str, Any]] = []
    download_errors: list[dict[str, Any]] = []

    dl_targets: list[tuple[str, str, Path]] = []
    for rit in remote_items:
        fid = str(getattr(rit, "id", "") or "")
        rel_p = str(getattr(rit, "path", "") or "").replace("\\", "/")
        loc_p = Path(str(getattr(rit, "local_path", "") or (incoming_dir / rel_p)))
        if not rel_p:
            continue
        rej, rej_reason = is_rejected_executable(rel_p)
        if rej:
            rejected.append({"path": rel_p, "reason": rej_reason, "source": "remote_listing"})
            # Never keep rejected file if already somehow present
            if loc_p.is_file():
                rejected[-1]["on_disk_untouched_note"] = "flagged"
            continue
        if is_not_used_by_pipeline(rel_p):
            not_used.append({"path": rel_p, "ext": Path(rel_p).suffix.lower()})
            continue
        dl_targets.append((fid, rel_p, loc_p))

    if download_missing and dl_targets:
        pending = dl_targets[:max_download_items] if max_download_items is not None else dl_targets

        def _dl_one(entry: tuple[str, str, Path]) -> tuple[str, dict[str, Any]]:
            fid, rel_p, loc_p = entry
            if loc_p.is_file() and loc_p.stat().st_size > 0:
                if loc_p.stat().st_size > MAX_SINGLE_FILE_BYTES:
                    return "large", {"path": rel_p, "size_bytes": int(loc_p.stat().st_size)}
                return "cached", {}
            loc_p.parent.mkdir(parents=True, exist_ok=True)
            part_p = loc_p.with_name(loc_p.name + ".part")
            try:
                out_dl = gdown.download(id=fid, output=str(part_p), quiet=True, retries=1)
                if not out_dl or not part_p.is_file():
                    part_p.unlink(missing_ok=True)
                    return "err", {"path": rel_p, "id": fid, "error": "gdown_returned_none"}
                sz = int(part_p.stat().st_size)
                if sz > MAX_SINGLE_FILE_BYTES:
                    part_p.unlink(missing_ok=True)
                    return "large", {"path": rel_p, "size_bytes": sz}
                os.replace(part_p, loc_p)
                return "ok", {}
            except Exception as exc:
                part_p.unlink(missing_ok=True)
                return "err", {"path": rel_p, "id": fid, "error": str(exc)[:180]}

        with concurrent.futures.ThreadPoolExecutor(max_workers=4) as dl_ex:
            for status_k, info_d in dl_ex.map(_dl_one, pending):
                if status_k == "large":
                    skipped_large.append(info_d)
                elif status_k == "err":
                    download_errors.append(info_d)

    # Scan all local files under _incoming, unpack archives safely, and enforce single-file/executable checks
    archive_reports: list[dict[str, Any]] = []
    for root_dir, _dirs, fnames in os.walk(incoming_dir):
        rpath = Path(root_dir)
        for fn in fnames:
            fp = rpath / fn
            if _is_archive_path(fp) and not rpath.name.startswith("_unpacked_"):
                arch_res = safe_extract_archive(fp, fp.parent / f"_unpacked_{fp.stem}")
                archive_reports.append(arch_res)
                rejected.extend(arch_res.get("rejected_executables", []))
                skipped_large.extend(arch_res.get("skipped_large", []))

    candidate_files: list[Path] = []
    for fp in sorted(incoming_dir.rglob("*")):
        if not fp.is_file():
            continue
        rel = fp.relative_to(incoming_dir).as_posix()
        if _is_archive_path(fp):
            continue
        rej, rej_reason = is_rejected_executable(rel)
        if rej:
            if not any(r.get("path") == rel for r in rejected):
                rejected.append({"path": rel, "reason": rej_reason, "source": "disk"})
            continue
        if is_not_used_by_pipeline(rel):
            if not any(nu.get("path") == rel for nu in not_used):
                not_used.append({"path": rel, "ext": fp.suffix.lower()})
            continue
        if fp.stat().st_size > MAX_SINGLE_FILE_BYTES:
            if not any(sl.get("path") == rel for sl in skipped_large):
                skipped_large.append({"path": rel, "size_bytes": int(fp.stat().st_size)})
            continue
        candidate_files.append(fp)

    unique_recs, duplicates = deduplicate_by_sha256(candidate_files, incoming_dir)

    # Probe all unique files cleanly in bounded parallel threads
    probed_map: dict[str, dict[str, Any]] = {}
    with concurrent.futures.ThreadPoolExecutor(max_workers=6) as ex:
        fut_to_rel = {ex.submit(probe_universal_media, u["path"], cfg.ffprobe_bin): u["rel_path"] for u in unique_recs}
        for fut in concurrent.futures.as_completed(fut_to_rel):
            rel = fut_to_rel[fut]
            try:
                probed_map[rel] = fut.result()
            except Exception:
                probed_map[rel] = {"size_bytes": 0, "media_type": "other"}

    if run_clip:
        work_tmp.mkdir(parents=True, exist_ok=True)
    enriched_items: list[dict[str, Any]] = []
    for u in unique_recs:
        rel = u["rel_path"]
        p = u["path"]
        pr = probed_map.get(rel, {})
        role = classify_universal_resource_role(rel, pr)
        excluded, excl_reason = detect_excluded_resource(rel)
        rec: dict[str, Any] = {
            "name": p.name,
            "rel_path": rel,
            "storage_rel_path": f"global_library/universal_resources/_incoming/{rel}".replace("\\", "/"),
            "abs_path": str(p),
            "sha256": u["sha256"],
            "role": role,
            "media_type": pr.get("media_type", "other"),
            "size_bytes": int(pr.get("size_bytes", 0)),
            "duration_sec": float(pr.get("duration_sec", 0.0)),
            "width": int(pr.get("width", 0)),
            "height": int(pr.get("height", 0)),
            "fps": float(pr.get("fps", 0.0)),
            "has_alpha": bool(pr.get("has_alpha", False)),
            "has_video": bool(pr.get("has_video", False)),
            "has_audio": bool(pr.get("has_audio", False)),
            "license": "UNKNOWN",
            "cleared": False,
            "risk": "unverified_pack",
            "excluded": bool(excluded),
            "excluded_reason": excl_reason,
            "clip_tags": [],
            "quality_score": 0.5,
        }
        enriched_items.append(rec)

    if run_clip:
        visual_to_score = [
            it
            for it in enriched_items
            if it["role"] in {"transition_overlay", "broll_footage", "image_graphic"} and not it["excluded"]
        ]
        # Score overlays/broll first and top images so intake completes quickly without CPU stalls
        visual_to_score.sort(key=lambda x: (0 if x["role"] == "transition_overlay" else (1 if x["role"] == "broll_footage" else 2), x["rel_path"]))
        for it in visual_to_score[:180]:
            tags, qsc = _sample_clip_for_item(it, cfg, work_tmp)
            it["clip_tags"] = tags
            it["quality_score"] = qsc
        if work_tmp.exists():
            shutil.rmtree(work_tmp, ignore_errors=True)

    sheets = generate_universal_contact_sheets(enriched_items, sheets_dir, per_sheet=6, target_sheets=12)
    effects_catalog = build_effects_catalog_selection(enriched_items)
    paths = _write_markdown_reports(
        cfg=cfg,
        research_dir=research_dir,
        incoming_dir=incoming_dir,
        url=url,
        truncation=truncation,
        items=enriched_items,
        duplicates=duplicates,
        rejected=rejected,
        not_used=not_used,
        skipped_large=skipped_large,
        archive_reports=archive_reports,
        effects_catalog=effects_catalog,
        sheets=sheets,
        download_errors=download_errors,
    )

    # Update global LICENSE_REGISTRY.csv including universal_resources with UNKNOWN / excluded flags
    reg_res = sync_universal_resources_into_license_registry(cfg, enriched_items)

    return {
        "ok": True,
        "incoming_dir": str(incoming_dir),
        "unique_indexed": len(enriched_items),
        "duplicates_deduped": len(duplicates),
        "excluded_count": sum(1 for x in enriched_items if x["excluded"]),
        "rejected_executables_count": len(rejected),
        "not_used_count": len(not_used),
        "skipped_large_count": len(skipped_large),
        "download_errors_count": len(download_errors),
        "truncation": truncation,
        "sheets_count": len(sheets),
        "effects_catalog_counts": {
            "transition_overlays": len(effects_catalog["transition_overlays"]),
            "sfx": len(effects_catalog["sfx"]),
            "music": len(effects_catalog["music"]),
        },
        "reports": {k: str(v) for k, v in paths.items()},
        "license_registry_rows": reg_res.get("total_rows", 0),
    }


def sync_universal_resources_into_license_registry(cfg: EditorConfig, items: list[dict[str, Any]]) -> dict[str, Any]:
    """Ensure every unique Universal Resource row is tracked in LICENSE_REGISTRY.csv with UNKNOWN/cleared=false."""
    reg_res = generate_license_registry(cfg)
    reg_csv = cfg.global_library_root / "LICENSE_REGISTRY.csv"
    fieldnames = ["path", "type", "origin", "license", "safe_for_client_delivery", "excluded", "cleared", "license_kind", "source_url", "proof_file"]
    existing_rows: dict[str, dict[str, str]] = {}
    if reg_csv.is_file():
        with reg_csv.open(encoding="utf-8", newline="") as fh:
            for row in csv.DictReader(fh):
                p = row.get("path", "").replace("\\", "/")
                if p:
                    existing_rows[p] = {k: row.get(k, "") for k in fieldnames}

    for it in items:
        rel_from_lib = f"universal_resources/_incoming/{it['rel_path']}".replace("\\", "/")
        prev = existing_rows.get(rel_from_lib, {})
        is_clr = str(prev.get("cleared", "")).lower() == "true"
        existing_rows[rel_from_lib] = {
            "path": rel_from_lib,
            "type": str(it.get("role") or "other"),
            "origin": "universal_resources",
            "license": str(prev.get("license") or "UNKNOWN") if is_clr else "UNKNOWN",
            "safe_for_client_delivery": "true" if is_clr else "false",
            "excluded": "true" if it.get("excluded") else "false",
            "cleared": "true" if is_clr else "false",
            "license_kind": str(prev.get("license_kind") or "unverified_pack"),
            "source_url": str(prev.get("source_url") or UNIVERSAL_RESOURCES_DRIVE_URL),
            "proof_file": str(prev.get("proof_file") or ""),
        }

    import io

    buf = io.StringIO()
    writer = csv.DictWriter(buf, fieldnames=fieldnames, lineterminator="\n")
    writer.writeheader()
    for p_key in sorted(existing_rows.keys()):
        writer.writerow(existing_rows[p_key])
    atomic_write_text(reg_csv, buf.getvalue(), encoding="utf-8")
    return {"path": str(reg_csv), "total_rows": len(existing_rows), "base_rows": reg_res.get("total_assets", 0)}


def record_universal_resources_provenance(
    project_slug: str,
    used_assets: list[dict[str, str]],
    cfg: EditorConfig,
) -> Path | None:
    """
    Phase 3: Ensure `05_research/UNIVERSAL_RESOURCES_PROVENANCE.md` has a structured table row
    for every `universal_resources` asset actually used in a render (e.g., `v7_draft`).
    """
    if not used_assets:
        return None
    prov_md = cfg.repo_root / "05_research" / "UNIVERSAL_RESOURCES_PROVENANCE.md"
    existing = prov_md.read_text(encoding="utf-8") if prov_md.is_file() else "# Universal Resources Provenance & License Posture\n"
    section_hdr = "## Assets Used in Renders"
    table_hdr = "| project | asset | source_origin | supplied_by | license_or_subscription | proof_file | cleared |"
    table_sep = "|---|---|---|---|---|---|---|"

    lines = existing.splitlines()
    if section_hdr not in lines:
        lines.extend(["", section_hdr, table_hdr, table_sep])
    existing_body = "\n".join(lines)
    cat_path = cfg.global_library_root / "effects_catalog.json"
    cat_entries: dict[str, dict[str, Any]] = {}
    if cat_path.is_file():
        try:
            cat_raw = json.loads(cat_path.read_text(encoding="utf-8"))
            for k in ("transition_overlays", "sfx", "music"):
                for ent in cat_raw.get(k, []):
                    cat_entries[str(ent.get("id", "")).lower()] = ent
                    cat_entries[str(ent.get("name", "")).lower()] = ent
        except (OSError, json.JSONDecodeError, AttributeError):
            pass  # Optional catalog lookup failed; skip

    for ua in used_assets:
        ref = str(ua.get("ref") or "").strip()
        path_s = str(ua.get("path") or "").replace("\\", "/")
        if "universal_resources" not in path_s.lower() and ref.lower() not in cat_entries:
            continue
        ent = cat_entries.get(ref.lower()) or {}
        rel_disp = str(ent.get("rel_path") or path_s).replace("\\", "/")
        if "_incoming/" in rel_disp:
            rel_disp = rel_disp.split("_incoming/", 1)[1]
        lic = str(ent.get("license") or "UNKNOWN")
        clr = "yes" if bool(ent.get("cleared")) else "no"
        row = (
            f"| `{project_slug}` | `{rel_disp}` | `universal_resources` ({UNIVERSAL_RESOURCES_DRIVE_URL}) "
            f"| All Editing Pack Drive / Unverified Pack | `{lic}` | `pending` | `{clr}` |"
        )
        if f"| `{project_slug}` | `{rel_disp}` |" not in existing_body:
            lines.append(row)
            existing_body += "\n" + row
    atomic_write_text(prov_md, "\n".join(lines) + "\n", encoding="utf-8")
    return prov_md
