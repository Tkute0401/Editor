"""Universal global asset library resolver, search, and on-demand Google Drive puller."""

from __future__ import annotations

import csv
import json
import re
from pathlib import Path
from typing import Any

from .config import ASSETS_DEFAULT_DIR, EditorConfig, atomic_write_text, format_plain_error, load_config
from .ingest import SUPPORTED_AUDIO_EXTS, SUPPORTED_GIF_EXTS, SUPPORTED_IMAGE_EXTS, SUPPORTED_VIDEO_EXTS, ingest_local_path
from .schemas import FormatType, MediaCategory, MediaItem, ProjectManifest

LONGFORM_FORMATS: frozenset[str] = frozenset({"format_2_youtube", "format_3_podcast", "format_4_faceless"})
_SHORTFORM_ONLY_TOKENS: frozenset[str] = frozenset(
    {
        "giphy",
        "tenor",
        "imgflip",
        "myinstants",
        "cinepacks",
        "productioncrate",
        "playphrase",
        "remarc",
    }
)
_SHORTFORM_ONLY_PHRASES: tuple[str, ...] = (
    "bbc_remarc",
    "bbc-remarc",
    "bbc remarc",
    "bbc_sound_effects",
    "editorial_meme",
    "shortform_only",
    "third_party_meme_unverified",
    "webpage_screenshot",
)
_LONGFORM_BLOCKED_TOKENS: frozenset[str] = _SHORTFORM_ONLY_TOKENS | frozenset({"unknown", "nc", "nd", "proprietary"})
_LONGFORM_BLOCKED_PHRASES: tuple[str, ...] = _SHORTFORM_ONLY_PHRASES + (
    "noncommercial",
    "non-commercial",
    "noderiv",
    "no-deriv",
    "cc-by-nc",
    "cc_by_nc",
    "cc-nc",
    "cc_nc",
    "cc-by-nd",
    "cc_by_nd",
    "cc-nd",
    "cc_nd",
    "unverified_pack",
    "needs_manual_clearance",
    "fair use",
    "fair-use",
    "all rights reserved",
    "all-rights-reserved",
)


def _normalize_format_type(target_format: FormatType | str | None) -> str:
    raw = str(target_format or "format_1_shorts").strip().lower()
    if raw == "format_2_longform":
        return "format_2_youtube"
    return raw or "format_1_shorts"


def enforce_copyright_free(
    target_format: FormatType | str = "format_1_shorts",
    source_or_license: str = "",
    *,
    source: str = "",
    license_text: str = "",
    license_tier: str = "",
    excluded: bool = False,
    cleared: bool | None = None,
    cfg: EditorConfig | None = None,
    enforce_license_gate: bool | None = None,
) -> tuple[bool, str]:
    """
    Format-aware licensing gate (active only when `enforce_license_gate` is True).
    When `enforce_license_gate` is False (default), never blocks assets on license or source.
    """
    gate = (
        enforce_license_gate
        if enforce_license_gate is not None
        else (cfg.enforce_license_gate if cfg is not None else load_config().enforce_license_gate)
    )
    if not gate:
        return True, "LICENSE_GATE_DISABLED"
    if excluded:
        return False, "EXCLUDED_ASSET"

    parts = [source_or_license, source, license_text, license_tier]
    blob = re.sub(r"\s+", " ", " ".join(str(p or "").strip() for p in parts if str(p or "").strip()).lower())
    if "clip_cafe" in blob or "clip.cafe" in blob or "reference_only" in blob:
        return False, "CLIP_CAFE_BLOCKED"

    fmt = _normalize_format_type(target_format)
    if fmt not in LONGFORM_FORMATS:
        return True, "PERMITTED_SHORTFORM"

    if cleared is False:
        return False, "LONGFORM_UNCLEARED_ASSET"
    if not blob and cleared is not True:
        return False, "LONGFORM_MISSING_LICENSE"

    tokens = set(re.findall(r"[a-z0-9]+", blob))
    for tok in _LONGFORM_BLOCKED_TOKENS:
        if tok in tokens:
            return False, f"LONGFORM_LICENSE_REJECTED:{tok.upper()}"
    for phrase in _LONGFORM_BLOCKED_PHRASES:
        if phrase in blob:
            return False, f"LONGFORM_LICENSE_REJECTED:{phrase.upper()}"
    if (
        "copyrighted=false" not in blob
        and "copyrighted: false" not in blob
        and re.search(r"(?<!not\s)(?<!non-)(?<!un)\bcopyrighted\b", blob)
    ):
        return False, "LONGFORM_LICENSE_REJECTED:COPYRIGHTED"
    return True, "LONGFORM_COPYRIGHT_FREE_OK"

ALL_MEDIA_EXTS = SUPPORTED_VIDEO_EXTS | SUPPORTED_AUDIO_EXTS | SUPPORTED_IMAGE_EXTS | SUPPORTED_GIF_EXTS
UNIVERSAL_RESOURCES_DRIVE_URL = "https://drive.google.com/drive/folders/1hRPVbFSnMZCZP-z-0xTSnV-TYITWkL16?usp=sharing"

_SFX_ALIAS_MAP: dict[str, tuple[str, ...]] = {
    "whoosh": ("transitions/Woosh 1.wav", "transitions/Swish.wav"),
    "whoosh_alt": ("transitions/Woosh 2.wav",),
    "swish": ("transitions/Swish.wav",),
    "whip_lr": ("transitions/Left to Right.wav", "transitions/Swish.wav"),
    "whip_rl": ("transitions/Right to Left.wav", "transitions/Swish.wav"),
    "fire_whoosh": ("transitions/Fire Woosh 1.wav", "transitions/Fire Woosh 2.wav"),
    "riser": ("transitions/Riser 1.wav", "transitions/Riser 2.wav", "transitions/Riser 3.wav", "transitions/Riser 4.wav"),
    "riser_2": ("transitions/Riser 2.wav",),
    "riser_3": ("transitions/Riser 3.wav",),
    "riser_4": ("transitions/Riser 4.wav",),
    "sub_hit": ("transitions/Essential Hit 1.wav",),
    "bass_drop": ("transitions/Essential Hit 1.wav",),
}


def _safe_under_root(candidate: Path, root: Path) -> bool:
    try:
        candidate.resolve().relative_to(root.resolve())
        return True
    except ValueError:
        return False


def _load_drive_registry(lib_root: Path) -> dict[str, Any]:
    reg = lib_root / "drive_sources.json"
    if not reg.is_file():
        return {"files": [], "folders": []}
    try:
        return json.loads(reg.read_text(encoding="utf-8"))
    except Exception:
        return {"files": [], "folders": []}


def scan_global_library(cfg: EditorConfig) -> dict[str, Any]:
    """Enumerate all cached local assets and cataloged on-demand Drive items in global_library."""
    lib_root = cfg.global_library_root
    local_files: list[dict[str, Any]] = []
    if lib_root.exists():
        for p in sorted(lib_root.rglob("*")):
            if not p.is_file() or p.suffix.lower() not in ALL_MEDIA_EXTS:
                continue
            rel = p.relative_to(lib_root).as_posix()
            top = rel.split("/", 1)[0]
            local_files.append(
                {
                    "bucket": top,
                    "name": p.name,
                    "rel_path": rel,
                    "size_mb": round(p.stat().st_size / (1024 * 1024), 2),
                    "ext": p.suffix.lower(),
                }
            )

    reg = _load_drive_registry(lib_root)
    remote_items: list[dict[str, Any]] = []
    for folder in reg.get("folders", []):
        fname = str(folder.get("name", ""))
        safe_folder = re.sub(r"[^A-Za-z0-9_-]+", "_", fname).strip("_") or "pack"
        local_rel_base = folder.get("local_rel") or f"packs/{safe_folder}"
        for ent in folder.get("items", []):
            epath = str(ent.get("path", "")).replace("\\", "/")
            cached_path = lib_root / local_rel_base / epath
            remote_items.append(
                {
                    "folder": fname,
                    "drive_id": ent.get("id", ""),
                    "path": epath,
                    "cached": cached_path.is_file() and cached_path.stat().st_size > 0,
                    "local_rel": f"{local_rel_base}/{epath}".replace("\\", "/"),
                }
            )
    return {
        "root": str(lib_root),
        "local_files": local_files,
        "remote_catalog": remote_items,
    }


def search_global_library(
    query: str,
    cfg: EditorConfig,
    *,
    bucket: str | None = None,
    include_excluded: bool = False,
) -> dict[str, list[dict[str, Any]]]:
    """Case-insensitive keyword search across synced and on-demand global assets."""
    data = scan_global_library(cfg)
    reg_map = _load_license_registry_map(cfg, auto_create=False)
    tokens = [t.lower() for t in re.split(r"\s+", query.strip()) if t]

    def _matches(text: str) -> bool:
        low = text.lower()
        return all(tok in low for tok in tokens)

    def _entry_status(rel_path: str) -> tuple[bool, bool]:
        key = rel_path.replace("\\", "/").lstrip("/").lower()
        row = reg_map.get(key) or reg_map.get(f"[remote] {key}") or {}
        excluded = str(row.get("excluded") or "").lower() == "true" or (
            not row and bool(detect_suspicious_asset_name(key))
        )
        cleared = str(row.get("cleared") or "").lower() == "true"
        if cleared:
            excluded = False
        return excluded, cleared

    local_hits: list[dict[str, Any]] = []
    for f in data["local_files"]:
        if (not bucket or f["bucket"] == bucket) and _matches(f["rel_path"]):
            excluded, cleared = _entry_status(f["rel_path"])
            if excluded and not include_excluded:
                continue
            item = dict(f)
            item["excluded"] = excluded
            item["cleared"] = cleared
            local_hits.append(item)
    local_hits.sort(key=lambda x: (0 if x.get("cleared") else 1, str(x.get("rel_path", ""))))

    remote_hits: list[dict[str, Any]] = []
    for r in data["remote_catalog"]:
        if (not bucket or bucket.lower() in r["folder"].lower()) and _matches(f"{r['folder']} {r['path']}"):
            excluded, cleared = _entry_status(r["path"])
            if excluded and not include_excluded:
                continue
            item = dict(r)
            item["excluded"] = excluded
            item["cleared"] = cleared
            remote_hits.append(item)
    remote_hits.sort(key=lambda x: (0 if x.get("cleared") else 1, str(x.get("path", ""))))
    return {"local": local_hits, "remote": remote_hits}


def pull_global_asset(asset_ref: str, cfg: EditorConfig) -> Path:
    """
    Resolve a local global_library file or pull an exact Drive item/path on-demand
    from `drive_sources.json` into `global_library/packs/` cleanly.
    Skips assets marked excluded=true and prefers cleared=true assets.
    """
    lib_root = cfg.global_library_root
    reg_map = _load_license_registry_map(cfg, auto_create=False)
    cleaned = asset_ref.strip().replace("\\", "/").lstrip("/")
    direct = lib_root / cleaned
    if direct.is_file() and _safe_under_root(direct, lib_root) and not _is_excluded_lib_path(direct, cfg, reg_map):
        return direct

    # Substring/filename fallback across already-cached local files (prefer cleared=true, skip excluded=true)
    low = cleaned.lower()
    if lib_root.exists():
        matches: list[Path] = []
        for p in sorted(lib_root.rglob("*")):
            if p.is_file() and p.suffix.lower() in ALL_MEDIA_EXTS:
                rel = p.relative_to(lib_root).as_posix().lower()
                if rel == low or p.name.lower() == low or p.stem.lower() == low:
                    if not _is_excluded_lib_path(p, cfg, reg_map):
                        matches.append(p)
        if matches:
            matches.sort(key=lambda cand: (0 if _is_cleared_lib_path(cand, cfg, reg_map) else 1, str(cand)))
            return matches[0]

    # On-demand pull from remote Drive catalog (`drive_sources.json`)
    reg = _load_drive_registry(lib_root)
    match_folder: str = ""
    match_ent: dict[str, Any] | None = None
    match_rel_base: str = ""
    for folder in reg.get("folders", []):
        fname = str(folder.get("name", ""))
        safe_folder = re.sub(r"[^A-Za-z0-9_-]+", "_", fname).strip("_") or "pack"
        rel_base = str(folder.get("local_rel") or f"packs/{safe_folder}").strip("/")
        for ent in folder.get("items", []):
            eid = str(ent.get("id", ""))
            epath = str(ent.get("path", "")).replace("\\", "/")
            cand_rel = f"{rel_base}/{epath.lstrip('/')}".replace("\\", "/").lower()
            row = reg_map.get(cand_rel) or reg_map.get(f"[remote] {cand_rel}") or {}
            if str(row.get("excluded") or "").lower() == "true" or (
                not row and bool(detect_suspicious_asset_name(cand_rel))
            ):
                continue
            if eid == asset_ref.strip() or epath.lower() == low or Path(epath).name.lower() == low or low in epath.lower():
                match_folder = fname
                match_ent = ent
                match_rel_base = rel_base
                break
        if match_ent:
            break

    if not match_ent:
        raise FileNotFoundError(
            format_plain_error(
                "GLOBAL_ASSET_NOT_FOUND",
                f"Asset '{asset_ref}' not found in {lib_root} or drive_sources.json.",
                "Run `python -m tools.video_editor.cli library --list` to inspect available local and on-demand assets.",
            )
        )

    epath = str(match_ent["path"]).replace("\\", "/").lstrip("/")
    if epath.lower().endswith(".rar") or epath.lower().endswith(".zip"):
        raise RuntimeError(
            format_plain_error(
                "ARCHIVE_EXTRACTION_REQUIRED",
                f"'{epath}' inside '{match_folder}' is a multi-part archive and cannot be streamed directly.",
                "Download/extract the archive once into global_library/sfx/ manually if needed.",
            )
        )

    dest = lib_root / match_rel_base / epath
    if not _safe_under_root(dest, lib_root):
        raise ValueError(f"Unsafe path traversal blocked for '{epath}'.")
    if dest.is_file() and dest.stat().st_size > 0:
        return dest

    dest.parent.mkdir(parents=True, exist_ok=True)
    try:
        import gdown  # type: ignore
    except ImportError as exc:
        raise RuntimeError("`gdown` is required for on-demand Drive library pulls.") from exc

    tmp = dest.with_name(f"{dest.name}.tmp")
    out = gdown.download(id=str(match_ent["id"]), output=str(tmp), quiet=False)
    if not out or not tmp.exists() or tmp.stat().st_size == 0:
        tmp.unlink(missing_ok=True)
        raise RuntimeError(f"On-demand Drive pull failed for '{epath}' (id={match_ent['id']}).")
    tmp.replace(dest)
    return dest


def _is_excluded_lib_path(
    path: Path,
    cfg: EditorConfig,
    reg_map: dict[str, dict[str, str]],
) -> bool:
    """Return True if path lives under global_library and is excluded or un-cleared suspicious."""
    if not _safe_under_root(path, cfg.global_library_root):
        return False
    rel = path.relative_to(cfg.global_library_root).as_posix().lower()
    row = reg_map.get(rel, {})
    if str(row.get("cleared") or "").lower() == "true":
        return False
    if str(row.get("excluded") or "").lower() == "true":
        return True
    if not row and detect_suspicious_asset_name(rel):
        return True
    return False


def _is_cleared_lib_path(
    path: Path,
    cfg: EditorConfig,
    reg_map: dict[str, dict[str, str]],
) -> bool:
    if not _safe_under_root(path, cfg.global_library_root):
        return False
    rel = path.relative_to(cfg.global_library_root).as_posix().lower()
    row = reg_map.get(rel, {})
    return str(row.get("cleared") or "").lower() == "true"


def _passes_format_gate_for_lib_path(
    path: Path,
    cfg: EditorConfig,
    reg_map: dict[str, dict[str, str]],
    target_format: FormatType | str,
) -> bool:
    """Verify a global_library path passes format-aware licensing rules."""
    fmt = _normalize_format_type(target_format)
    rel = path.relative_to(cfg.global_library_root).as_posix().lower() if _safe_under_root(path, cfg.global_library_root) else path.name.lower()
    row = reg_map.get(rel, {})
    excluded = str(row.get("excluded") or "").lower() == "true" or (not row and bool(detect_suspicious_asset_name(rel)))
    cleared = str(row.get("cleared") or "").lower() == "true"
    if cleared:
        excluded = False
    ok_name, _ = enforce_copyright_free(fmt, rel, source=str(row.get("origin") or ""), excluded=excluded, cfg=cfg)
    if not ok_name:
        return False
    if fmt not in LONGFORM_FORMATS:
        return True
    lic = str(row.get("license") or "UNKNOWN")
    ok_lic, _ = enforce_copyright_free(
        fmt,
        lic,
        source=str(row.get("origin") or ""),
        license_text=str(row.get("license_kind") or ""),
        excluded=excluded,
        cleared=cleared,
        cfg=cfg,
    )
    return ok_lic


def _find_in_dir(
    base_dir: Path,
    ref: str,
    allowed_exts: set[str],
    *,
    cfg: EditorConfig | None = None,
    reg_map: dict[str, dict[str, str]] | None = None,
    target_format: FormatType | str = "format_1_shorts",
) -> Path | None:
    if not base_dir.exists() or not ref:
        return None
    gate_on = bool(cfg.enforce_license_gate) if cfg is not None else False
    norm_ref = ref.strip().replace("\\", "/").lstrip("/")
    cand = base_dir / norm_ref
    if cand.is_file() and _safe_under_root(cand, base_dir):
        if (
            not gate_on
            or cfg is None
            or reg_map is None
            or (
                not _is_excluded_lib_path(cand, cfg, reg_map)
                and _passes_format_gate_for_lib_path(cand, cfg, reg_map, target_format)
            )
        ):
            return cand
    low = norm_ref.lower()
    low_stem = Path(norm_ref).stem.lower()
    matches: list[Path] = []
    for p in sorted(base_dir.rglob("*")):
        if not p.is_file() or p.suffix.lower() not in allowed_exts:
            continue
        rel = p.relative_to(base_dir).as_posix().lower()
        if rel == low or p.name.lower() == low or p.stem.lower() == low_stem:
            if gate_on and cfg is not None and reg_map is not None:
                if _is_excluded_lib_path(p, cfg, reg_map):
                    continue
                if not _passes_format_gate_for_lib_path(p, cfg, reg_map, target_format):
                    continue
            matches.append(p)
    if not matches:
        return None
    if cfg is not None and reg_map is not None:
        matches.sort(
            key=lambda p: (
                0 if not _is_excluded_lib_path(p, cfg, reg_map) else 1,
                0 if _is_cleared_lib_path(p, cfg, reg_map) else 1,
                str(p),
            )
        )
    return matches[0]


def resolve_sfx_path(
    sfx_name: str,
    project_dir: Path,
    cfg: EditorConfig,
    *,
    allow_unknown_license: bool = False,
    target_format: FormatType = "format_1_shorts",
) -> Path | None:
    """Resolve an SFX trigger from project audio, real global_library WAVs, alias map, universal_resources (gated), or CC0 defaults."""
    name = sfx_name.strip()
    if not name:
        return None

    # 1. Project-local audio folder
    proj_audio = _find_in_dir(project_dir / "01_input" / "audio", name, SUPPORTED_AUDIO_EXTS)
    if proj_audio:
        ok_proj, _ = enforce_copyright_free(target_format, f"{name} {proj_audio.name}", source="project_audio", cleared=True, cfg=cfg)
        if ok_proj:
            return proj_audio

    # 2. Explicit global_library/sfx file match (skipping excluded, preferring cleared, enforcing format gate when enabled)
    reg_map = _load_license_registry_map(cfg, auto_create=False)
    lib_sfx_dir = cfg.global_library_root / "sfx"
    lib_match = _find_in_dir(
        lib_sfx_dir,
        name,
        SUPPORTED_AUDIO_EXTS,
        cfg=cfg,
        reg_map=reg_map,
        target_format=target_format,
    )
    if lib_match:
        return lib_match

    # 3. Prefer curated real Drive SFX over synthetic defaults for standard names
    alias_cands: list[Path] = []
    for alias_rel in _SFX_ALIAS_MAP.get(name.lower(), ()):
        cand = lib_sfx_dir / alias_rel
        if cand.is_file() and (
            not cfg.enforce_license_gate
            or (not _is_excluded_lib_path(cand, cfg, reg_map) and _passes_format_gate_for_lib_path(cand, cfg, reg_map, target_format))
        ):
            alias_cands.append(cand)
    if alias_cands:
        alias_cands.sort(key=lambda p: (0 if _is_cleared_lib_path(p, cfg, reg_map) else 1, str(p)))
        return alias_cands[0]

    # 3b. Opt-in Universal Resources catalog (blocked unless --allow-unknown-license or asset cleared, and gated by target_format)
    from .universal_resources import resolve_catalog_effect

    ur_sfx = resolve_catalog_effect(
        name,
        "sfx",
        cfg,
        allow_unknown_license=allow_unknown_license,
        target_format=target_format,
    )
    if ur_sfx is not None:
        return ur_sfx

    # 4. Synthetic CC0 fallback in assets_default/sfx/
    stem = Path(name).stem
    fallback = ASSETS_DEFAULT_DIR / "sfx" / f"{stem}.wav"
    return fallback if fallback.is_file() else None


def resolve_music_path(
    music_track: str | None,
    project_dir: Path,
    cfg: EditorConfig,
    *,
    allow_unknown_license: bool = False,
    target_format: FormatType = "format_1_shorts",
) -> Path | None:
    """Resolve music bed from project audio, direct local path, global_library/music, universal_resources, or assets_default/music."""
    if not music_track:
        return None
    name = music_track.strip()
    proj_match = _find_in_dir(project_dir / "01_input" / "audio", name, SUPPORTED_AUDIO_EXTS)
    if proj_match:
        ok_proj, _ = enforce_copyright_free(target_format, f"{name} {proj_match.name}", source="project_audio", cleared=True, cfg=cfg)
        if ok_proj:
            return proj_match
    direct = Path(name)
    if direct.is_file() and direct.suffix.lower() in SUPPORTED_AUDIO_EXTS:
        return direct

    reg_map = _load_license_registry_map(cfg, auto_create=False)
    lib_match = _find_in_dir(
        cfg.global_library_root / "music",
        name,
        SUPPORTED_AUDIO_EXTS,
        cfg=cfg,
        reg_map=reg_map,
        target_format=target_format,
    )
    if lib_match:
        return lib_match

    from .universal_resources import resolve_catalog_effect

    ur_mus = resolve_catalog_effect(
        name,
        "music",
        cfg,
        allow_unknown_license=allow_unknown_license,
        target_format=target_format,
    )
    if ur_mus is not None:
        return ur_mus

    stem = Path(name).stem
    fallback = ASSETS_DEFAULT_DIR / "music" / f"{stem}.wav"
    return fallback if fallback.is_file() else None


def resolve_ambient_path(
    ambient_track: str | None,
    project_dir: Path,
    cfg: EditorConfig,
    *,
    target_format: FormatType = "format_1_shorts",
) -> Path | None:
    """Resolve subtle background room-tone/ambience bed cleanly."""
    if not ambient_track:
        return None
    name = ambient_track.strip()
    proj_match = _find_in_dir(project_dir / "01_input" / "audio", name, SUPPORTED_AUDIO_EXTS)
    if proj_match:
        ok_proj, _ = enforce_copyright_free(target_format, f"{name} {proj_match.name}", source="project_audio", cleared=True, cfg=cfg)
        if ok_proj:
            return proj_match
    reg_map = _load_license_registry_map(cfg, auto_create=False)
    return _find_in_dir(
        cfg.global_library_root / "sfx" / "ambient",
        name,
        SUPPORTED_AUDIO_EXTS,
        cfg=cfg,
        reg_map=reg_map,
        target_format=target_format,
    )


def resolve_overlay_path(
    overlay_ref: str | None,
    project_dir: Path,
    cfg: EditorConfig,
    *,
    allow_unknown_license: bool = False,
    target_format: FormatType = "format_1_shorts",
) -> Path | None:
    """Resolve texture/film overlay .mov/.mp4 from project overlays, global_library, universal_resources (gated), or assets_default."""
    if not overlay_ref:
        return None
    name = overlay_ref.strip()
    proj_cand = project_dir / name.replace("\\", "/")
    if proj_cand.is_file() and _safe_under_root(proj_cand, project_dir):
        ok_proj, _ = enforce_copyright_free(target_format, f"{name} {proj_cand.name}", source="project_overlay", cleared=True, cfg=cfg)
        if ok_proj:
            return proj_cand
    reg_map = _load_license_registry_map(cfg, auto_create=False)
    matches: list[Path] = []
    for sub in ("overlays", "packs"):
        hit = _find_in_dir(
            cfg.global_library_root / sub,
            name,
            SUPPORTED_VIDEO_EXTS,
            cfg=cfg,
            reg_map=reg_map,
            target_format=target_format,
        )
        if hit:
            matches.append(hit)
    if matches:
        matches.sort(key=lambda p: (0 if _is_cleared_lib_path(p, cfg, reg_map) else 1, str(p)))
        return matches[0]
    from .universal_resources import resolve_catalog_effect

    ur_ov = resolve_catalog_effect(
        name,
        "transition_overlay",
        cfg,
        allow_unknown_license=allow_unknown_license,
        target_format=target_format,
    )
    if ur_ov is not None:
        return ur_ov
    fallback = ASSETS_DEFAULT_DIR / "overlays" / Path(name).name
    return fallback if fallback.is_file() else None


def stage_library_asset_to_project(
    asset_ref: str,
    project_dir: Path,
    manifest: ProjectManifest,
    cfg: EditorConfig,
    *,
    category: MediaCategory = "broll_drive",
) -> list[MediaItem]:
    """Fetch/locate an asset from global_library (on-demand if remote) and ingest into a project."""
    local_file = pull_global_asset(asset_ref, cfg)
    return ingest_local_path(local_file, project_dir, category, manifest)


def audit_overlay_safety(overlay_path: Path) -> dict[str, Any]:
    """
    Classify a video texture overlay as `loop_grain` (safe for continuous subtle blend) vs
    `transition_burst` (short or bright/colored film splice that washes out full-timeline frames).
    """
    import cv2
    import numpy as np

    if not overlay_path.is_file():
        return {"exists": False, "is_loop_safe": False, "role": "missing"}

    cap = cv2.VideoCapture(str(overlay_path))
    if not cap.isOpened():
        return {"exists": True, "is_loop_safe": False, "role": "unreadable"}
    fps = cap.get(cv2.CAP_PROP_FPS) or 25.0
    total = int(cap.get(cv2.CAP_PROP_FRAME_COUNT) or 0)
    dur = total / fps if total > 0 else 0.0

    lumas, sats = [], []
    for step_idx in range(0, max(1, total), max(1, total // 6)):
        cap.set(cv2.CAP_PROP_POS_FRAMES, step_idx)
        ok, frame = cap.read()
        if not ok:
            break
        small = cv2.resize(frame, (160, 90))
        hsv = cv2.cvtColor(small, cv2.COLOR_BGR2HSV)
        lumas.append(float(np.mean(hsv[..., 2])))
        sats.append(float(np.mean(hsv[..., 1])))
        if len(lumas) >= 6:
            break
    cap.release()

    mean_luma = round(float(np.mean(lumas)) if lumas else 0.0, 2)
    mean_sat = round(float(np.mean(sats)) if sats else 0.0, 2)
    is_loop_safe = dur >= 3.0 and mean_luma <= 30.0 and mean_sat <= 26.0
    return {
        "exists": True,
        "duration_sec": round(dur, 2),
        "mean_luma": mean_luma,
        "mean_sat": mean_sat,
        "role": "loop_grain" if is_loop_safe else "transition_burst",
        "is_loop_safe": is_loop_safe,
    }


_SUSPICIOUS_PACK_PATTERNS: tuple[tuple[str, str], ...] = (
    ("x2download", "ripped_youtube_downloader (X2Download)"),
    ("y2mate", "ripped_youtube_downloader (y2mate)"),
    ("savefrom", "ripped_youtube_downloader (savefrom)"),
    ("ssstik", "ripped_tiktok_downloader (ssstik)"),
    ("snaptik", "ripped_tiktok_downloader (snaptik)"),
    ("ytmp3", "ripped_downloader (ytmp3)"),
    ("boom_library", "commercial_sfx_pack (Boom Library)"),
    ("boom one", "commercial_sfx_pack (Boom One)"),
    ("-vip", "pirated_or_vip_pack (-ViP)"),
    ("cracked", "pirated_pack (cracked)"),
    ("shutterstock", "watermarked_or_commercial_stock (Shutterstock)"),
    ("getty", "commercial_stock (Getty)"),
    ("istock", "commercial_stock (iStock)"),
    ("epidemic", "commercial_music_pack (Epidemic)"),
    ("artlist", "commercial_music_pack (Artlist)"),
    ("envato", "commercial_pack (Envato)"),
    ("motionarray", "commercial_pack (MotionArray)"),
)


def detect_suspicious_asset_name(path_or_name: str) -> str | None:
    """Flag filenames that look like ripped downloads or commercial packs (report only)."""
    low = (path_or_name or "").lower()
    for token, label in _SUSPICIOUS_PACK_PATTERNS:
        if token in low:
            return label
    return None


def _classify_asset_type(rel_path: str) -> str:
    low = rel_path.lower()
    if low.startswith("music/"):
        return "music"
    if low.startswith("sfx/"):
        return "sfx"
    if low.startswith("overlays/"):
        return "overlay"
    if low.startswith("packs/"):
        return "pack_media"
    ext = Path(low).suffix
    if ext in SUPPORTED_AUDIO_EXTS:
        return "audio"
    if ext in SUPPORTED_VIDEO_EXTS:
        return "video"
    if ext in SUPPORTED_IMAGE_EXTS:
        return "image"
    if ext in SUPPORTED_GIF_EXTS:
        return "gif"
    if ext in {".rar", ".zip", ".7z"}:
        return "archive"
    return "other"


LICENSE_REGISTRY_FIELDS: tuple[str, ...] = (
    "path",
    "type",
    "origin",
    "license",
    "safe_for_client_delivery",
    "excluded",
    "cleared",
    "license_kind",
    "source_url",
    "proof_file",
)


def _read_existing_license_rows(csv_path: Path) -> dict[str, dict[str, str]]:
    existing: dict[str, dict[str, str]] = {}
    if not csv_path.is_file():
        return existing
    try:
        with csv_path.open("r", encoding="utf-8", newline="") as fh:
            for row in csv.DictReader(fh):
                p = str(row.get("path") or "").strip().lower()
                if p:
                    existing[p] = dict(row)
    except Exception:
        return {}
    return existing


def _write_license_registry_rows(csv_path: Path, rows: list[dict[str, str]]) -> None:
    import io

    csv_path.parent.mkdir(parents=True, exist_ok=True)
    buf = io.StringIO()
    writer = csv.DictWriter(buf, fieldnames=list(LICENSE_REGISTRY_FIELDS))
    writer.writeheader()
    for r in rows:
        writer.writerow({k: str(r.get(k, "")) for k in LICENSE_REGISTRY_FIELDS})
    atomic_write_text(csv_path, buf.getvalue())


def generate_license_registry(cfg: EditorConfig) -> dict[str, Any]:
    """
    Scan global_library and drive_sources.json; write global_library/LICENSE_REGISTRY.csv
    with columns: path, type, origin, license, safe_for_client_delivery, excluded, cleared,
    license_kind, source_url, proof_file.
    Sets excluded=true on suspicious/ripped filenames without deleting or moving files,
    and preserves previously cleared=true metadata across scans.
    """
    lib_root = cfg.global_library_root
    csv_path = lib_root / "LICENSE_REGISTRY.csv"
    prev_rows = _read_existing_license_rows(csv_path)
    reg = _load_drive_registry(lib_root)

    origin_by_rel: dict[str, tuple[str, str]] = {}
    for ent in reg.get("files", []):
        rel = str(ent.get("local_rel") or "").replace("\\", "/").lstrip("/")
        if rel:
            origin_by_rel[rel.lower()] = (
                str(ent.get("url") or ent.get("drive_id") or "drive_sources.json"),
                str(ent.get("license") or "").strip(),
            )
    for folder in reg.get("folders", []):
        fname = str(folder.get("name", ""))
        safe_folder = re.sub(r"[^A-Za-z0-9_-]+", "_", fname).strip("_") or "pack"
        local_rel_base = str(folder.get("local_rel") or f"packs/{safe_folder}").strip("/")
        folder_url = str(folder.get("folder_url") or folder.get("url") or f"drive_folder:{fname}")
        for ent in folder.get("items", []):
            epath = str(ent.get("path") or "").replace("\\", "/").lstrip("/")
            rel = f"{local_rel_base}/{epath}".replace("\\", "/")
            origin_by_rel[rel.lower()] = (
                str(ent.get("url") or (f"https://drive.google.com/open?id={ent.get('id')}" if ent.get("id") else folder_url)),
                str(ent.get("license") or folder.get("license") or "").strip(),
            )

    rows: list[dict[str, str]] = []
    seen_rels: set[str] = set()
    flagged: list[dict[str, str]] = []

    def _build_row(row_path: str, asset_type: str, origin: str, proven_lic: str, rel_for_flag: str) -> dict[str, str]:
        prev = prev_rows.get(row_path.lower(), {})
        was_cleared = str(prev.get("cleared") or "").lower() == "true"
        flag_reason = detect_suspicious_asset_name(rel_for_flag)
        if was_cleared:
            cleared = "true"
            excluded = "false"
            lic_kind = str(prev.get("license_kind") or prev.get("license") or proven_lic or "UNKNOWN")
            src_url = str(prev.get("source_url") or prev.get("origin") or origin)
            proof = str(prev.get("proof_file") or "")
            return {
                "path": row_path,
                "type": asset_type,
                "origin": src_url,
                "license": lic_kind,
                "safe_for_client_delivery": "yes",
                "excluded": excluded,
                "cleared": cleared,
                "license_kind": lic_kind,
                "source_url": src_url,
                "proof_file": proof,
            }
        lic = proven_lic if proven_lic else "UNKNOWN"
        excluded = "true" if flag_reason else "false"
        if flag_reason:
            safe = "no"
            flagged.append({"path": rel_for_flag, "origin": origin, "flag": flag_reason})
        elif lic != "UNKNOWN" and any(k in lic.lower() for k in ("cc0", "public domain", "cc-by", "mit", "apache", "royalty_free")):
            safe = "yes"
        else:
            safe = "unknown"
        return {
            "path": row_path,
            "type": asset_type,
            "origin": origin,
            "license": lic,
            "safe_for_client_delivery": safe,
            "excluded": excluded,
            "cleared": "false",
            "license_kind": lic if lic != "UNKNOWN" else "",
            "source_url": origin if origin != "local_unregistered" else "",
            "proof_file": "",
        }

    if lib_root.exists():
        for p in sorted(lib_root.rglob("*")):
            if not p.is_file():
                continue
            rel = p.relative_to(lib_root).as_posix()
            if rel in {"drive_sources.json", "LICENSE_REGISTRY.csv", "README.md", "lessons.md", "failure_log.jsonl"} or rel.startswith("golden_examples/"):
                continue
            seen_rels.add(rel.lower())
            origin, proven_lic = origin_by_rel.get(rel.lower(), ("local_unregistered", ""))
            rows.append(_build_row(rel, _classify_asset_type(rel), origin, proven_lic, rel))

    # Also include remote-cataloged items from drive_sources.json not yet downloaded locally
    for rel_low, (origin, proven_lic) in sorted(origin_by_rel.items()):
        if rel_low in seen_rels:
            continue
        rows.append(_build_row(f"[remote] {rel_low}", _classify_asset_type(rel_low), origin, proven_lic, rel_low))

    _write_license_registry_rows(csv_path, rows)

    return {
        "registry_path": str(csv_path),
        "total_entries": len(rows),
        "unknown_count": sum(1 for r in rows if r["license"] == "UNKNOWN"),
        "excluded_count": sum(1 for r in rows if r["excluded"] == "true"),
        "cleared_count": sum(1 for r in rows if r["cleared"] == "true"),
        "flagged_count": len(flagged),
        "flagged_files": flagged,
    }


def clear_global_library_asset(
    asset_ref: str,
    *,
    license_kind: str,
    source_url: str,
    proof_file: str,
    cfg: EditorConfig,
) -> dict[str, Any]:
    """
    Mark a local file inside global_library as cleared=true with provenance in LICENSE_REGISTRY.csv.
    Never modifies or deletes the underlying media file.
    """
    if not license_kind.strip() or not source_url.strip() or not proof_file.strip():
        raise ValueError("CLI_LIBRARY_CLEAR_MISSING_FIELDS: --license-kind, --source-url, and --proof are all required.")

    generate_license_registry(cfg)
    csv_path = cfg.global_library_root / "LICENSE_REGISTRY.csv"
    rows: list[dict[str, str]] = []
    with csv_path.open("r", encoding="utf-8", newline="") as fh:
        rows = [dict(r) for r in csv.DictReader(fh)]

    norm_ref = asset_ref.strip().replace("\\", "/").lstrip("/")
    if norm_ref.lower().startswith("global_library/"):
        norm_ref = norm_ref[len("global_library/"):]
    low = norm_ref.lower()

    matched_indices: list[int] = []
    for idx, row in enumerate(rows):
        p = str(row.get("path") or "").strip()
        if p.startswith("[remote] "):
            continue
        p_low = p.lower()
        if p_low == low:
            matched_indices = [idx]
            break
        if Path(p_low).name == low or Path(p_low).stem == Path(low).stem:
            matched_indices.append(idx)

    if not matched_indices:
        raise FileNotFoundError(f"GLOBAL_ASSET_NOT_FOUND: No local asset in global_library matches '{asset_ref}'.")
    if len(matched_indices) > 1:
        cands = ", ".join(rows[i]["path"] for i in matched_indices[:5])
        raise ValueError(f"AMBIGUOUS_ASSET_MATCH: '{asset_ref}' matched multiple files: {cands}. Pass the relative path under global_library/.")

    target_row = rows[matched_indices[0]]
    target_row["license"] = license_kind.strip()
    target_row["license_kind"] = license_kind.strip()
    target_row["origin"] = source_url.strip()
    target_row["source_url"] = source_url.strip()
    target_row["proof_file"] = proof_file.strip()
    target_row["safe_for_client_delivery"] = "yes"
    target_row["cleared"] = "true"
    target_row["excluded"] = "false"

    _write_license_registry_rows(csv_path, rows)
    return {
        "ok": True,
        "path": target_row["path"],
        "cleared": True,
        "excluded": False,
        "license_kind": target_row["license_kind"],
        "source_url": target_row["source_url"],
        "proof_file": target_row["proof_file"],
        "registry_path": str(csv_path),
    }


def _load_license_registry_map(cfg: EditorConfig, *, auto_create: bool = True) -> dict[str, dict[str, str]]:
    csv_path = cfg.global_library_root / "LICENSE_REGISTRY.csv"
    if auto_create and not csv_path.is_file():
        generate_license_registry(cfg)
    mapping: dict[str, dict[str, str]] = {}
    if csv_path.is_file():
        with csv_path.open("r", encoding="utf-8", newline="") as fh:
            for row in csv.DictReader(fh):
                p = str(row.get("path") or "").strip().lower()
                if p:
                    mapping[p] = dict(row)
    return mapping


def audit_used_assets_for_risk(
    blueprint: Any,
    manifest: ProjectManifest,
    project_dir: Path,
    cfg: EditorConfig,
    *,
    write_report: bool = True,
    client_delivery: bool = False,
    target_format: FormatType | None = None,
) -> dict[str, Any]:
    """
    Check every asset referenced by `blueprint` for UNKNOWN license, excluded=true, suspicious filename,
    or format-policy violations (long-form formats strictly require verified copyright-free/commercial assets).
    Cleared global_library assets (cleared=true & safe_for_client_delivery=yes) do not raise warnings when format-compliant.
    Writes `04_output/ASSET_RISK.md` and returns render-summary warnings. Never deletes anything.
    """
    eff_format = _normalize_format_type(target_format or getattr(blueprint, "target_format", None) or "format_1_shorts")
    if not getattr(cfg, "enforce_license_gate", False):
        risk_md = project_dir / "04_output" / "ASSET_RISK.md"
        if write_report:
            atomic_write_text(
                risk_md,
                f"# Asset Audit Report — `{manifest.project_slug}`\n\n"
                f"- **Target format:** `{eff_format}`\n"
                "- **License gate:** `disabled` (`enforce_license_gate=false`; direct social upload mode, 0 blocked assets).\n",
            )
        return {
            "unknown_assets": [],
            "warnings": [],
            "blocked": False,
            "report_path": str(risk_md),
            "target_format": eff_format,
        }
    is_longform = eff_format in LONGFORM_FORMATS
    reg_map = _load_license_registry_map(cfg)
    index = manifest.by_id()
    unknown_assets: list[dict[str, str]] = []
    seen_keys: set[str] = set()

    def _check_resolved_path(role: str, ref_name: str, resolved: Path | None) -> None:
        if not resolved or not resolved.is_file():
            ok_ref, ref_reason = enforce_copyright_free(eff_format, ref_name, cleared=True, cfg=cfg)
            if not ok_ref:
                key = f"{role}:{ref_name}"
                if key not in seen_keys:
                    seen_keys.add(key)
                    unknown_assets.append(
                        {
                            "role": role,
                            "ref": ref_name,
                            "path": ref_name,
                            "origin": "blueprint_ref",
                            "license": "DISALLOWED_LONGFORM" if is_longform else "DISALLOWED",
                            "safe_for_client_delivery": "no",
                            "excluded": "false",
                            "flag": ref_reason,
                        }
                    )
            return
        if _safe_under_root(resolved, ASSETS_DEFAULT_DIR):
            return  # Proven CC0 in tools/video_editor/assets_default/LICENSES.md
        if _safe_under_root(resolved, cfg.global_library_root):
            rel = resolved.relative_to(cfg.global_library_root).as_posix()
            row = reg_map.get(rel.lower(), {})
            cleared = str(row.get("cleared") or "").lower() == "true"
            excluded = str(row.get("excluded") or "").lower() == "true"
            lic = str(row.get("license") or "UNKNOWN")
            origin = str(row.get("origin") or "global_library")
            safe = str(row.get("safe_for_client_delivery") or "unknown")
            flag = detect_suspicious_asset_name(rel) or ""
            ok_fmt, fmt_reason = enforce_copyright_free(
                eff_format,
                lic,
                source=f"{origin} {rel}",
                license_text=str(row.get("license_kind") or ""),
                excluded=excluded,
                cleared=cleared,
                cfg=cfg,
            )
            if cleared and safe == "yes" and not excluded and lic.upper() != "UNKNOWN" and ok_fmt:
                return
            if lic.upper() == "UNKNOWN" or safe != "yes" or excluded or flag or not ok_fmt:
                key = f"{role}:{rel}"
                if key not in seen_keys:
                    seen_keys.add(key)
                    unknown_assets.append(
                        {
                            "role": role,
                            "ref": ref_name,
                            "path": f"global_library/{rel}",
                            "origin": origin,
                            "license": lic,
                            "safe_for_client_delivery": "no" if not ok_fmt else safe,
                            "excluded": "true" if excluded else "false",
                            "flag": flag or (fmt_reason if not ok_fmt else "") or ("excluded_from_library" if excluded else ""),
                        }
                    )
        else:
            flag = detect_suspicious_asset_name(resolved.name) or detect_suspicious_asset_name(ref_name) or ""
            ok_fmt, fmt_reason = enforce_copyright_free(
                eff_format,
                f"{ref_name} {resolved.name}",
                source=f"project_local {resolved.name}",
                cleared=True,
                cfg=cfg,
            )
            if flag or not ok_fmt:
                try:
                    rel_proj = resolved.resolve().relative_to(project_dir.resolve()).as_posix()
                except ValueError:
                    rel_proj = str(resolved)
                key = f"{role}:{rel_proj}"
                if key not in seen_keys:
                    seen_keys.add(key)
                    unknown_assets.append(
                        {
                            "role": role,
                            "ref": ref_name,
                            "path": rel_proj,
                            "origin": "project_local",
                            "license": "DISALLOWED_LONGFORM" if (not ok_fmt and is_longform) else "UNKNOWN",
                            "safe_for_client_delivery": "no",
                            "excluded": "false",
                            "flag": flag or fmt_reason,
                        }
                    )

    for br in getattr(blueprint, "brolls", []) or []:
        it = index.get(br.clip_id)
        if it is not None:
            lic = (it.license or "").strip() or "UNKNOWN"
            flag = detect_suspicious_asset_name(it.orig_filename) or ""
            manual_clr = "needs_manual_clearance" in (it.risk or "").lower()
            ok_fmt, fmt_reason = enforce_copyright_free(
                eff_format,
                lic,
                source=it.source_id or it.source or it.source_url or "",
                license_text=f"{it.license_kind} {it.risk} {it.scope_notes}",
                license_tier=it.license_tier or "",
                cfg=cfg,
            )
            is_unverified = lic.upper() == "UNKNOWN" or bool(flag) or manual_clr or not ok_fmt
            if is_unverified:
                key = f"broll:{it.clip_id}"
                if key not in seen_keys:
                    seen_keys.add(key)
                    unknown_assets.append(
                        {
                            "role": "broll",
                            "ref": f"{it.clip_id} ({it.orig_filename})",
                            "path": it.relative_path,
                            "origin": it.source_url or it.source or "project_manifest",
                            "license": lic,
                            "safe_for_client_delivery": "no" if (flag or manual_clr or not ok_fmt) else "unknown",
                            "excluded": "false",
                            "flag": flag or ("needs_manual_clearance" if manual_clr else (fmt_reason if not ok_fmt else "")),
                        }
                    )

    # Resolve with format_1_shorts + allow_unknown_license=True just to locate on-disk asset for inspection
    if getattr(blueprint, "music_track", None):
        _check_resolved_path("music", blueprint.music_track, resolve_music_path(blueprint.music_track, project_dir, cfg, allow_unknown_license=True, target_format="format_1_shorts"))
    if getattr(blueprint, "ambient_track", None):
        _check_resolved_path("ambient", blueprint.ambient_track, resolve_ambient_path(blueprint.ambient_track, project_dir, cfg, target_format="format_1_shorts"))
    for sx in getattr(blueprint, "sfx", []) or []:
        _check_resolved_path("sfx", sx.sfx_name, resolve_sfx_path(sx.sfx_name, project_dir, cfg, allow_unknown_license=True, target_format="format_1_shorts"))
    if getattr(blueprint, "texture_overlay", None):
        _check_resolved_path("texture_overlay", blueprint.texture_overlay, resolve_overlay_path(blueprint.texture_overlay, project_dir, cfg, allow_unknown_license=True, target_format="format_1_shorts"))
    for tr in getattr(blueprint, "transition_overlays", []) or []:
        _check_resolved_path("transition_overlay", tr.overlay_ref, resolve_overlay_path(tr.overlay_ref, project_dir, cfg, allow_unknown_license=True, target_format="format_1_shorts"))

    warnings: list[str] = []
    if unknown_assets:
        names = ", ".join(a["ref"] for a in unknown_assets[:5])
        extra = f" (+{len(unknown_assets) - 5} more)" if len(unknown_assets) > 5 else ""
        warnings.append(
            f"ASSET_LICENSE_RISK: {len(unknown_assets)} used asset(s) have UNKNOWN/unproven or format-incompatible license ({names}{extra}). See 04_output/ASSET_RISK.md."
        )

    risk_md = project_dir / "04_output" / "ASSET_RISK.md"
    if write_report:
        lines = [
            f"# Asset License Risk Report — `{manifest.project_slug}`",
            "",
            f"- **Target format:** `{eff_format}`",
            f"- **Client delivery strict mode:** {'enabled' if client_delivery else 'disabled (warning only)'}",
            f"- **Assets with UNKNOWN / unproven / format-restricted license:** {len(unknown_assets)}",
            "",
        ]
        if unknown_assets:
            lines.extend([
                "| Role | Asset | Path | Origin | License | Client-Safe | Flag |",
                "|---|---|---|---|---|---|---|",
            ])
            for a in unknown_assets:
                lines.append(
                    f"| `{a['role']}` | {a['ref']} | `{a['path']}` | {a['origin']} | `{a['license']}` | `{a['safe_for_client_delivery']}` | {a['flag'] or '-'} |"
                )
        else:
            lines.append("All used assets have proven format-compliant licenses (no UNKNOWN-license assets detected).")
        atomic_write_text(risk_md, "\n".join(lines) + "\n")

    return {
        "unknown_assets": unknown_assets,
        "warnings": warnings,
        "blocked": bool((client_delivery or is_longform) and unknown_assets),
        "report_path": str(risk_md),
        "target_format": eff_format,
    }
