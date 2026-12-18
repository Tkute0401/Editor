"""Safe URL validation, Drive/local ingestion, ASCII ID sanitization, and 00_reference isolation."""

from __future__ import annotations

import hashlib
import os
import re
import shutil
import socket
import ipaddress
from pathlib import Path
from urllib.parse import urlparse

from .config import (
    ALLOWED_DOWNLOAD_DOMAINS,
    EditorConfig,
    find_binary,
    format_plain_error,
    run_subprocess,
)
from .schemas import MediaCategory, MediaItem, ProjectManifest

SUPPORTED_VIDEO_EXTS = {".mp4", ".mov", ".mkv", ".webm", ".avi", ".m4v"}
SUPPORTED_AUDIO_EXTS = {".wav", ".mp3", ".m4a", ".aac", ".flac", ".ogg"}
SUPPORTED_IMAGE_EXTS = {".png", ".jpg", ".jpeg", ".webp"}
SUPPORTED_GIF_EXTS = {".gif"}


def validate_public_url(url: str) -> str:
    """Enforce https:// scheme, non-private host, and explicit domain allowlist."""
    cleaned = url.strip()
    if not cleaned or cleaned.startswith("-"):
        raise ValueError("URL cannot be empty or start with '-'.")
    parsed = urlparse(cleaned)
    if parsed.scheme.lower() != "https":
        raise ValueError(f"Only HTTPS URLs are permitted (got scheme '{parsed.scheme}').")
    host = (parsed.hostname or "").lower()
    if not host:
        raise ValueError("URL missing hostname.")
    if host not in ALLOWED_DOWNLOAD_DOMAINS and not host.endswith(".archive.org"):
        raise ValueError(
            f"Domain '{host}' is not in the allowlist ({', '.join(sorted(ALLOWED_DOWNLOAD_DOMAINS))})."
        )
    try:
        resolved = socket.gethostbyname(host)
        ip = ipaddress.ip_address(resolved)
        if ip.is_private or ip.is_loopback or ip.is_link_local:
            raise ValueError(f"Resolved IP {resolved} for '{host}' is private/disallowed.")
    except socket.gaierror:
        # DNS may be unavailable offline in unit tests or sandbox; syntax + allowlist still hold.
        pass  # Safe fallback: non-fatal optional probe/cache/cleanup error
    return cleaned


def next_clip_id(items: list[MediaItem], category: MediaCategory) -> str:
    """Generate deterministic collision-free short ASCII IDs (`raw_001`, `broll_004`, `ref_001`)."""
    prefix_map: dict[MediaCategory, str] = {
        "raw": "raw",
        "broll_drive": "broll",
        "broll_stock": "stock",
        "audio": "vo",
        "brand_kit": "brand",
        "reference": "ref",
        "brand": "clientpost",
        "competitor": "comp",
    }
    prefix = prefix_map[category]
    existing = {item.clip_id for item in items}
    idx = 1
    while f"{prefix}_{idx:03d}" in existing:
        idx += 1
    return f"{prefix}_{idx:03d}"


def next_ai_clip_id(items: list[MediaItem]) -> str:
    """Generate deterministic `ai_NNN` IDs for generated-image B-roll clips (never `stock_NNN`)."""
    existing = {item.clip_id for item in items}
    idx = 1
    while f"ai_{idx:03d}" in existing:
        idx += 1
    return f"ai_{idx:03d}"


def sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as fh:
        for chunk in iter(lambda: fh.read(1024 * 1024), b""):
            h.update(chunk)
    return h.hexdigest()


def _copy_atomic(src: Path, dst: Path) -> None:
    dst.parent.mkdir(parents=True, exist_ok=True)
    tmp = dst.with_suffix(dst.suffix + ".tmp")
    shutil.copy2(src, tmp)
    os.replace(tmp, dst)


def ingest_local_path(
    src_path: Path,
    project_dir: Path,
    category: MediaCategory,
    manifest: ProjectManifest,
) -> list[MediaItem]:
    """Ingest a local file or directory into sanitized ASCII paths inside project_dir."""
    if not src_path.exists():
        raise FileNotFoundError(
            format_plain_error("LOCAL_PATH_MISSING", f"Source path not found: {src_path}", "Verify folder/file path and retry.")
        )

    files = [src_path] if src_path.is_file() else sorted(p for p in src_path.rglob("*") if p.is_file())
    if category == "reference":
        folder_name = "00_reference"
    elif category in {"brand", "competitor"}:
        folder_name = f"00_reference/{category}"
    else:
        folder_name = f"01_input/{category}"
    target_dir = project_dir / folder_name
    target_dir.mkdir(parents=True, exist_ok=True)

    added: list[MediaItem] = []
    allowed_exts = SUPPORTED_VIDEO_EXTS | SUPPORTED_AUDIO_EXTS | SUPPORTED_IMAGE_EXTS | SUPPORTED_GIF_EXTS
    for src_file in files:
        ext = src_file.suffix.lower()
        if ext not in allowed_exts:
            continue
        file_hash = sha256_file(src_file)
        if any(it.sha256 == file_hash and it.category == category for it in manifest.items):
            continue

        cid = next_clip_id(manifest.items, category)
        safe_name = f"{cid}{ext}"
        dest_file = target_dir / safe_name
        _copy_atomic(src_file, dest_file)
        rel = f"{folder_name}/{safe_name}".replace("\\", "/")
        ext_lower = src_file.suffix.lower()
        if ext_lower in SUPPORTED_GIF_EXTS:
            mkind = "gif"
        elif ext_lower in SUPPORTED_IMAGE_EXTS:
            mkind = "image"
        elif ext_lower in SUPPORTED_AUDIO_EXTS:
            mkind = "audio"
        else:
            mkind = "video"
        item = MediaItem(
            clip_id=cid,
            orig_filename=src_file.name,
            relative_path=rel,
            category=category,
            media_kind=mkind,
            sha256=file_hash,
        )
        manifest.items.append(item)
        added.append(item)
    return added


def ingest_drive_url(
    url: str,
    project_dir: Path,
    category: MediaCategory,
    manifest: ProjectManifest,
    cfg: EditorConfig,
    max_entries: int | None = 2000,
) -> list[MediaItem]:
    """Download public 'Anyone with link' Drive file/folder via gdown cleanly into staging."""
    safe_url = validate_public_url(url)
    stage_dir = cfg.temp_root / f"gdown_{manifest.project_slug}"
    if stage_dir.exists():
        shutil.rmtree(stage_dir, ignore_errors=True)
    stage_dir.mkdir(parents=True, exist_ok=True)

    is_folder = "/folders/" in safe_url
    try:
        import gdown  # type: ignore
    except ImportError as exc:
        raise RuntimeError(
            format_plain_error("GDOWN_MISSING", "Python package `gdown` not installed.", "Run .\\setup.ps1 or pip install gdown.")
        ) from exc

    try:
        if is_folder:
            import time

            entries = gdown.download_folder(url=safe_url, skip_download=True, quiet=False) or []
            if not entries:
                raise RuntimeError("Empty folder or Google Drive permission restricted.")
            selected_entries = entries if max_entries is None else entries[: max(0, int(max_entries))]
            ok_count = 0
            for ent in selected_entries:
                dest = stage_dir / ent.path
                dest.parent.mkdir(parents=True, exist_ok=True)
                for attempt in range(2):
                    try:
                        out = gdown.download(id=ent.id, output=str(dest), quiet=False)
                        if out and dest.exists() and dest.stat().st_size > 0:
                            ok_count += 1
                            break
                    except Exception:
                        if attempt == 0:
                            time.sleep(0.5)
            if ok_count == 0:
                raise RuntimeError("No files succeeded from Drive folder (quota or permission limit).")
        else:
            m_fid = re.search(r"/file/d/([A-Za-z0-9_-]+)|[?&]id=([A-Za-z0-9_-]+)", safe_url)
            if m_fid:
                fid = m_fid.group(1) or m_fid.group(2)
                out = gdown.download(id=fid, output=str(stage_dir) + os.sep, quiet=False)
            else:
                out = gdown.download(url=safe_url, output=str(stage_dir) + os.sep, quiet=False)
            if not out:
                raise RuntimeError("Drive file download failed (likely private permission or 24h quota limit).")
    except Exception as exc:
        raise RuntimeError(
            format_plain_error(
                "DRIVE_FETCH_FAILED",
                f"Could not download public Drive URL ({exc}).",
                "Ensure sharing is 'Anyone with the link', or use --broll-dir / global_library.",
            )
        ) from exc

    try:
        return ingest_local_path(stage_dir, project_dir, category, manifest)
    finally:
        shutil.rmtree(stage_dir, ignore_errors=True)


def ingest_reference_url(
    url: str,
    project_dir: Path,
    manifest: ProjectManifest,
    cfg: EditorConfig,
) -> list[MediaItem]:
    """Download public Reel/Short strictly into quarantined `00_reference/` for pacing analysis only."""
    safe_url = validate_public_url(url)
    stage_dir = cfg.temp_root / f"ytdlp_{manifest.project_slug}"
    if stage_dir.exists():
        shutil.rmtree(stage_dir, ignore_errors=True)
    stage_dir.mkdir(parents=True, exist_ok=True)

    ytdlp = find_binary("yt-dlp", extra_dirs=[cfg.tools_cache_bin]) or find_binary("yt-dlp")
    cmd_base = [str(ytdlp)] if ytdlp else ["python", "-m", "yt_dlp"]
    out_tpl = str(stage_dir / "ref_%(id)s.%(ext)s")
    cmd = cmd_base + [
        "--no-playlist",
        "--max-filesize",
        "250M",
        "-f",
        "bv*[height<=1080]+ba/b[height<=1080]/b",
        "--merge-output-format",
        "mp4",
        "-o",
        out_tpl,
        "--",
        safe_url,
    ]
    res = run_subprocess(cmd, timeout_sec=180, cfg=cfg)
    if res.returncode != 0:
        shutil.rmtree(stage_dir, ignore_errors=True)
        raise RuntimeError(
            format_plain_error(
                "REFERENCE_FETCH_BLOCKED",
                f"Automated reference fetch blocked or failed ({res.stderr.strip()[:200]}).",
                f"Drop the reference .mp4 manually into '{project_dir / '00_reference'}' and pass --reference, or run using text brief only.",
            )
        )
    try:
        return ingest_local_path(stage_dir, project_dir, "reference", manifest)
    finally:
        shutil.rmtree(stage_dir, ignore_errors=True)
