"""Automated Google Drive staging manifest, capability probe, sha256 dedupe upload, and registry verification."""

from __future__ import annotations

import datetime as dt
import hashlib
import json
import mimetypes
import os
import uuid
from pathlib import Path
from typing import Any

import httpx

from .config import EditorConfig, atomic_write_text, build_https_ssl_context, redact_secrets

DEFAULT_UPSTREAM_PACK_ID = "1hRPVbFSnMZCZP-z-0xTSnV-TYITWkL16"
DEFAULT_SYNC_FOLDER_ID = "1isPj3JUlSLrYQXdJxVX98ig3mN-A-1N3"

DRIVE_API_FILES_URL = "https://www.googleapis.com/drive/v3/files"
DRIVE_UPLOAD_FILES_URL = "https://www.googleapis.com/upload/drive/v3/files"

_EXTERNAL_LIBRARY_FILENAMES: tuple[str, ...] = (
    "DISCOVERED_ASSET_LIBRARIES.json",
    "DISCOVERED_ASSET_LIBRARIES.md",
    "LONGFORM_COPYRIGHT_FREE_LIBRARIES.json",
    "SHORTFORM_UNRESTRICTED_LIBRARIES.json",
    "EFFECT_PROMPTS_LIBRARY.json",
    "EFFECT_PROMPTS_LIBRARY.md",
)


def _sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as fh:
        while True:
            chunk = fh.read(1024 * 1024)
            if not chunk:
                break
            h.update(chunk)
    return h.hexdigest()


def _drive_sources_content_sha256(path: Path) -> str:
    """Compute canonical SHA-256 of `drive_sources.json` excluding self-referential sync metadata."""
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
        if isinstance(raw, dict):
            cleaned = {k: v for k, v in raw.items() if k != "synced_artifacts"}
            if isinstance(cleaned.get("universal_resources_catalogs"), dict):
                cleaned["universal_resources_catalogs"] = {
                    k: v
                    for k, v in cleaned["universal_resources_catalogs"].items()
                    if k != "drive_upload_status"
                }
            canonical = json.dumps(cleaned, sort_keys=True, separators=(",", ":")).encode("utf-8")
            return hashlib.sha256(canonical).hexdigest()
    except (OSError, json.JSONDecodeError):
        pass  # Non-JSON skill file; fall back to raw file SHA-256
    return _sha256_file(path)


def _guess_mime_type(path: Path) -> str:
    suf = path.suffix.lower()
    if suf == ".json":
        return "application/json"
    if suf == ".md":
        return "text/markdown"
    if suf == ".csv":
        return "text/csv"
    guessed, _ = mimetypes.guess_type(path.name)
    return guessed or "application/octet-stream"


def collect_universal_resources_upload_manifest(global_lib_dir: Path) -> list[dict[str, Any]]:
    """
    Build a deterministic upload manifest with sha256, MIME type, size, and relative path
    for Universal Resources catalogs, prompt libraries, drive_sources.json, and effects_catalog.json.
    Supports both `universal_resources/external_libraries/...` and direct `external_libraries/...` layouts.
    """
    lib_dir = Path(global_lib_dir).resolve()
    candidates: list[Path] = []

    for root_file in ("drive_sources.json", "effects_catalog.json"):
        p = lib_dir / root_file
        if p.is_file():
            candidates.append(p)

    for fname in _EXTERNAL_LIBRARY_FILENAMES:
        nested = lib_dir / "universal_resources" / "external_libraries" / fname
        flat = lib_dir / "external_libraries" / fname
        if nested.is_file():
            candidates.append(nested)
        elif flat.is_file():
            candidates.append(flat)

    manifest: list[dict[str, Any]] = []
    seen_rels: set[str] = set()
    for p in candidates:
        rel_path = p.relative_to(lib_dir).as_posix()
        if rel_path in seen_rels:
            continue
        seen_rels.add(rel_path)
        size_bytes = int(p.stat().st_size)
        manifest.append(
            {
                "name": p.name,
                "rel_path": rel_path,
                "abs_path": str(p),
                "sha256": _sha256_file(p),
                "mime_type": _guess_mime_type(p),
                "size_bytes": size_bytes,
                "size": size_bytes,
            }
        )
    manifest.sort(key=lambda item: str(item["rel_path"]))
    return manifest


def _resolve_drive_access_token(cfg: EditorConfig) -> str:
    tok = (getattr(cfg, "google_drive_access_token", "") or os.environ.get("GOOGLE_DRIVE_ACCESS_TOKEN", "")).strip()
    if tok:
        return tok
    cred_raw = (getattr(cfg, "google_drive_credentials_path", "") or os.environ.get("GOOGLE_DRIVE_CREDENTIALS_PATH", "")).strip()
    if cred_raw:
        cred_path = Path(cred_raw)
        if cred_path.is_file():
            try:
                data = json.loads(cred_path.read_text(encoding="utf-8"))
                tok = str(data.get("access_token") or data.get("token") or "").strip()
                if tok:
                    return tok
            except (OSError, json.JSONDecodeError):
                pass  # Ignore unreadable OAuth token cache; try next location
    return ""


def _build_multipart_body(metadata: dict[str, Any], file_bytes: bytes, file_mime: str) -> tuple[bytes, str]:
    boundary = f"ds_sync_{uuid.uuid4().hex}"
    meta_part = (
        f"--{boundary}\r\n"
        f"Content-Type: application/json; charset=UTF-8\r\n\r\n"
        f"{json.dumps(metadata)}\r\n"
    ).encode("utf-8")
    media_header = (
        f"--{boundary}\r\n"
        f"Content-Type: {file_mime}\r\n\r\n"
    ).encode("utf-8")
    closing = f"\r\n--{boundary}--\r\n".encode("utf-8")
    return meta_part + media_header + file_bytes + closing, boundary


def _probe_folder_capabilities(client: httpx.Client, folder_id: str, headers: dict[str, str]) -> dict[str, Any]:
    resp = client.get(
        f"{DRIVE_API_FILES_URL}/{folder_id}",
        params={
            "fields": "id,name,mimeType,capabilities(canAddChildren),owners(emailAddress)",
            "supportsAllDrives": "true",
        },
        headers=headers,
    )
    if resp.status_code in {403, 404}:
        return {"ok": False, "status_code": resp.status_code, "can_add_children": False, "error": resp.text[:240]}
    resp.raise_for_status()
    data = resp.json()
    caps = data.get("capabilities") or {}
    return {
        "ok": True,
        "status_code": resp.status_code,
        "id": str(data.get("id") or folder_id),
        "name": str(data.get("name") or ""),
        "can_add_children": bool(caps.get("canAddChildren")),
        "owners": [str(o.get("emailAddress") or "") for o in (data.get("owners") or []) if o.get("emailAddress")],
    }


def _list_folder_children(client: httpx.Client, folder_id: str, headers: dict[str, str]) -> list[dict[str, Any]]:
    resp = client.get(
        DRIVE_API_FILES_URL,
        params={
            "q": f"'{folder_id}' in parents and trashed = false",
            "fields": "files(id,name,md5Checksum,sha256Checksum,size,mimeType,appProperties)",
            "pageSize": 1000,
            "supportsAllDrives": "true",
            "includeItemsFromAllDrives": "true",
        },
        headers=headers,
    )
    resp.raise_for_status()
    return list((resp.json() or {}).get("files") or [])


def record_uploaded_artifacts(drive_sources_path: Path, items: list[dict[str, Any]]) -> dict[str, Any]:
    """Persist verified Drive upload/dedupe artifact records into `drive_sources.json['synced_artifacts']`."""
    path = Path(drive_sources_path)
    data: dict[str, Any] = {}
    if path.is_file():
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except Exception:
            data = {}
    if not isinstance(data, dict):
        data = {}

    existing_list = data.get("synced_artifacts")
    if not isinstance(existing_list, list):
        existing_list = []

    merged: dict[tuple[str, str], dict[str, Any]] = {}
    for prev in existing_list:
        if not isinstance(prev, dict):
            continue
        key = (str(prev.get("folder_id") or ""), str(prev.get("name") or prev.get("rel_path") or ""))
        if key[1]:
            merged[key] = dict(prev)

    now_utc = dt.datetime.now(dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    for item in items:
        if not isinstance(item, dict):
            continue
        name = str(item.get("name") or Path(str(item.get("rel_path") or "")).name)
        folder_id = str(item.get("folder_id") or "")
        if not name:
            continue
        rec = {
            "name": name,
            "rel_path": str(item.get("rel_path") or name),
            "drive_id": str(item.get("drive_id") or item.get("id") or ""),
            "folder_id": folder_id,
            "sha256": str(item.get("sha256") or ""),
            "size_bytes": int(item.get("size_bytes") or item.get("size") or 0),
            "mime_type": str(item.get("mime_type") or _guess_mime_type(Path(name))),
            "status": str(item.get("status") or "uploaded"),
            "verified_at_utc": str(item.get("verified_at_utc") or now_utc),
        }
        if item.get("content_sha256"):
            rec["content_sha256"] = str(item["content_sha256"])
        elif name == "drive_sources.json" and path.is_file():
            rec["content_sha256"] = _drive_sources_content_sha256(path)
        merged[(folder_id, name)] = rec

    synced_sorted = sorted(merged.values(), key=lambda r: (str(r.get("folder_id") or ""), str(r.get("rel_path") or "")))
    data["synced_artifacts"] = synced_sorted
    cat_meta = data.get("universal_resources_catalogs")
    if isinstance(cat_meta, dict) and synced_sorted:
        cat_meta["drive_upload_status"] = f"SYNCED ({len(synced_sorted)} artifacts recorded)"

    atomic_write_text(path, json.dumps(data, indent=2) + "\n", encoding="utf-8")
    return {
        "ok": True,
        "drive_sources_path": str(path),
        "synced_count": len(synced_sorted),
        "synced_artifacts": synced_sorted,
    }


def verify_drive_sync(
    drive_sources_path: Path,
    *,
    global_lib_dir: Path | None = None,
) -> dict[str, Any]:
    """Audit `drive_sources.json['synced_artifacts']` against the local Universal Resources upload manifest."""
    path = Path(drive_sources_path)
    lib_dir = Path(global_lib_dir) if global_lib_dir is not None else path.parent
    manifest = collect_universal_resources_upload_manifest(lib_dir)

    if not path.is_file():
        return {
            "ok": False,
            "status": "MISSING_DRIVE_SOURCES",
            "manifest_count": len(manifest),
            "verified_count": 0,
            "missing_items": [m["rel_path"] for m in manifest],
            "stale_sha256_items": [],
            "synced_artifacts": [],
        }

    data = json.loads(path.read_text(encoding="utf-8"))
    synced = [s for s in (data.get("synced_artifacts") or []) if isinstance(s, dict)]
    by_name: dict[str, dict[str, Any]] = {}
    by_rel: dict[str, dict[str, Any]] = {}
    for rec in synced:
        if rec.get("name"):
            by_name[str(rec["name"])] = rec
        if rec.get("rel_path"):
            by_rel[str(rec["rel_path"])] = rec

    verified_items: list[dict[str, Any]] = []
    missing_items: list[str] = []
    stale_items: list[dict[str, str]] = []

    for m in manifest:
        rec = by_rel.get(m["rel_path"]) or by_name.get(m["name"])
        if not rec or not str(rec.get("drive_id") or "").strip():
            missing_items.append(m["rel_path"])
            continue
        sha_matches = (not rec.get("sha256")) or (rec["sha256"] == m["sha256"])
        if not sha_matches and m["name"] == "drive_sources.json" and rec.get("content_sha256"):
            sha_matches = rec["content_sha256"] == _drive_sources_content_sha256(path)
        if not sha_matches:
            stale_items.append(
                {
                    "rel_path": m["rel_path"],
                    "local_sha256": m["sha256"],
                    "recorded_sha256": str(rec.get("sha256") or ""),
                }
            )
            continue
        verified_items.append(rec)

    ok = len(manifest) > 0 and not missing_items and not stale_items
    return {
        "ok": ok,
        "status": "VERIFIED" if ok else ("STALE_SHA256" if stale_items else "INCOMPLETE"),
        "manifest_count": len(manifest),
        "verified_count": len(verified_items),
        "missing_items": missing_items,
        "stale_sha256_items": stale_items,
        "synced_artifacts": synced,
    }


verify_synced_manifest = verify_drive_sync


def sync_universal_resources(
    cfg: EditorConfig,
    *,
    target_folder_id: str | None = None,
    fallback_folder_id: str | None = None,
    dry_run: bool = False,
) -> dict[str, Any]:
    """
    Sync Universal Resources catalogs and `drive_sources.json` to Google Drive via API v3.
    - Probes `capabilities.canAddChildren` on target folder.
    - Returns clean `BLOCKED_NEEDS_OAUTH` when unauthenticated.
    - Falls back automatically to `fallback_folder_id` when target is read-only (`READ_ONLY_TARGET`).
    - Deduplicates by `sha256` (`appProperties.sha256` / `sha256Checksum`) and updates modified files.
    """
    lib_dir = cfg.global_library_root
    manifest = collect_universal_resources_upload_manifest(lib_dir)
    primary_target = (
        target_folder_id
        or getattr(cfg, "google_drive_target_folder_id", "")
        or DEFAULT_UPSTREAM_PACK_ID
    ).strip()
    fallback_target = (
        fallback_folder_id
        or getattr(cfg, "google_drive_mirror_folder_id", "")
        or DEFAULT_SYNC_FOLDER_ID
    ).strip()

    token = _resolve_drive_access_token(cfg)
    if not token:
        return {
            "ok": False,
            "status": "BLOCKED_NEEDS_OAUTH",
            "target_folder_id": primary_target,
            "fallback_folder_id": fallback_target,
            "dry_run": dry_run,
            "manifest_count": len(manifest),
            "manifest": manifest,
            "uploaded": [],
            "updated": [],
            "skipped_dedup": [],
            "errors": [
                "No Google Drive OAuth access token configured (set GOOGLE_DRIVE_ACCESS_TOKEN or authenticate Composio googledrive)."
            ],
        }

    headers = {"Authorization": f"Bearer {token}"}
    uploaded: list[dict[str, Any]] = []
    updated: list[dict[str, Any]] = []
    skipped_dedup: list[dict[str, Any]] = []
    errors: list[str] = []
    read_only_target = False
    fallback_used = False
    upload_folder_id = primary_target

    try:
        with httpx.Client(timeout=30.0, verify=build_https_ssl_context(), follow_redirects=True) as client:
            probe = _probe_folder_capabilities(client, primary_target, headers)
            if not probe.get("ok") or not probe.get("can_add_children"):
                read_only_target = True
                if fallback_target and fallback_target != primary_target:
                    fb_probe = _probe_folder_capabilities(client, fallback_target, headers)
                    if fb_probe.get("ok") and fb_probe.get("can_add_children"):
                        upload_folder_id = fallback_target
                        fallback_used = True
                    else:
                        return {
                            "ok": False,
                            "status": "READ_ONLY_TARGET",
                            "target_folder_id": primary_target,
                            "fallback_folder_id": fallback_target,
                            "read_only_target": True,
                            "fallback_used": False,
                            "dry_run": dry_run,
                            "manifest_count": len(manifest),
                            "manifest": manifest,
                            "errors": [
                                f"READ_ONLY_TARGET: primary '{primary_target}' and fallback '{fallback_target}' are not writable."
                            ],
                        }
                else:
                    return {
                        "ok": False,
                        "status": "READ_ONLY_TARGET",
                        "target_folder_id": primary_target,
                        "fallback_folder_id": fallback_target,
                        "read_only_target": True,
                        "fallback_used": False,
                        "dry_run": dry_run,
                        "manifest_count": len(manifest),
                        "manifest": manifest,
                        "errors": [f"READ_ONLY_TARGET: folder '{primary_target}' has canAddChildren=False."],
                    }

            existing_children = _list_folder_children(client, upload_folder_id, headers)
            by_name: dict[str, dict[str, Any]] = {str(c.get("name") or ""): c for c in existing_children if c.get("name")}
            by_sha: dict[str, dict[str, Any]] = {}
            for c in existing_children:
                sha_val = str(
                    (c.get("appProperties") or {}).get("sha256")
                    or c.get("sha256Checksum")
                    or ""
                ).strip().lower()
                if sha_val:
                    by_sha[sha_val] = c

            if dry_run:
                would_upload: list[str] = []
                would_update: list[str] = []
                would_skip: list[str] = []
                for m in manifest:
                    sha_hit = by_sha.get(m["sha256"].lower())
                    name_hit = by_name.get(m["name"])
                    if sha_hit:
                        would_skip.append(m["rel_path"])
                    elif name_hit:
                        name_sha = str(
                            (name_hit.get("appProperties") or {}).get("sha256")
                            or name_hit.get("sha256Checksum")
                            or ""
                        ).strip().lower()
                        if name_sha == m["sha256"].lower():
                            would_skip.append(m["rel_path"])
                        else:
                            would_update.append(m["rel_path"])
                    else:
                        would_upload.append(m["rel_path"])
                return {
                    "ok": True,
                    "status": "DRY_RUN",
                    "target_folder_id": primary_target,
                    "upload_folder_id": upload_folder_id,
                    "fallback_folder_id": fallback_target,
                    "read_only_target": read_only_target,
                    "fallback_used": fallback_used,
                    "dry_run": True,
                    "manifest_count": len(manifest),
                    "manifest": manifest,
                    "would_upload": would_upload,
                    "would_update": would_update,
                    "would_skip_dedup": would_skip,
                }

            synced_records: list[dict[str, Any]] = []
            for m in manifest:
                sha_l = m["sha256"].lower()
                existing_match = by_sha.get(sha_l) or by_name.get(m["name"])
                existing_sha = (
                    str(
                        (existing_match.get("appProperties") or {}).get("sha256")
                        or existing_match.get("sha256Checksum")
                        or ""
                    ).strip().lower()
                    if existing_match
                    else ""
                )

                if existing_match and existing_sha == sha_l:
                    rec = {
                        "name": m["name"],
                        "rel_path": m["rel_path"],
                        "drive_id": str(existing_match.get("id") or ""),
                        "folder_id": upload_folder_id,
                        "sha256": m["sha256"],
                        "size_bytes": m["size_bytes"],
                        "mime_type": m["mime_type"],
                        "status": "dedup_skipped",
                    }
                    skipped_dedup.append(rec)
                    synced_records.append(rec)
                    continue

                file_bytes = Path(m["abs_path"]).read_bytes()
                app_props = {"sha256": m["sha256"], "rel_path": m["rel_path"]}
                if existing_match and existing_match.get("id"):
                    file_id = str(existing_match["id"])
                    body, boundary = _build_multipart_body(
                        {"name": m["name"], "appProperties": app_props},
                        file_bytes,
                        m["mime_type"],
                    )
                    up_resp = client.patch(
                        f"{DRIVE_UPLOAD_FILES_URL}/{file_id}",
                        params={"uploadType": "multipart", "supportsAllDrives": "true", "fields": "id,name,sha256Checksum,size"},
                        headers={**headers, "Content-Type": f"multipart/related; boundary={boundary}"},
                        content=body,
                    )
                    up_resp.raise_for_status()
                    up_data = up_resp.json()
                    rec = {
                        "name": m["name"],
                        "rel_path": m["rel_path"],
                        "drive_id": str(up_data.get("id") or file_id),
                        "folder_id": upload_folder_id,
                        "sha256": m["sha256"],
                        "size_bytes": m["size_bytes"],
                        "mime_type": m["mime_type"],
                        "status": "updated",
                    }
                    updated.append(rec)
                    synced_records.append(rec)
                else:
                    body, boundary = _build_multipart_body(
                        {"name": m["name"], "parents": [upload_folder_id], "appProperties": app_props},
                        file_bytes,
                        m["mime_type"],
                    )
                    up_resp = client.post(
                        DRIVE_UPLOAD_FILES_URL,
                        params={"uploadType": "multipart", "supportsAllDrives": "true", "fields": "id,name,sha256Checksum,size"},
                        headers={**headers, "Content-Type": f"multipart/related; boundary={boundary}"},
                        content=body,
                    )
                    up_resp.raise_for_status()
                    up_data = up_resp.json()
                    rec = {
                        "name": m["name"],
                        "rel_path": m["rel_path"],
                        "drive_id": str(up_data.get("id") or ""),
                        "folder_id": upload_folder_id,
                        "sha256": m["sha256"],
                        "size_bytes": m["size_bytes"],
                        "mime_type": m["mime_type"],
                        "status": "uploaded",
                    }
                    uploaded.append(rec)
                    synced_records.append(rec)

        if synced_records and (lib_dir / "drive_sources.json").is_file():
            record_uploaded_artifacts(lib_dir / "drive_sources.json", synced_records)

        return {
            "ok": True,
            "status": "SYNCED_WITH_FALLBACK" if fallback_used else "SYNCED",
            "target_folder_id": primary_target,
            "upload_folder_id": upload_folder_id,
            "fallback_folder_id": fallback_target,
            "read_only_target": read_only_target,
            "fallback_used": fallback_used,
            "dry_run": False,
            "manifest_count": len(manifest),
            "manifest": manifest,
            "uploaded": uploaded,
            "updated": updated,
            "skipped_dedup": skipped_dedup,
            "synced_artifacts": synced_records,
            "errors": errors,
        }
    except Exception as exc:
        return {
            "ok": False,
            "status": "SYNC_ERROR",
            "target_folder_id": primary_target,
            "upload_folder_id": upload_folder_id,
            "fallback_folder_id": fallback_target,
            "read_only_target": read_only_target,
            "fallback_used": fallback_used,
            "dry_run": dry_run,
            "manifest_count": len(manifest),
            "manifest": manifest,
            "uploaded": uploaded,
            "updated": updated,
            "skipped_dedup": skipped_dedup,
            "errors": [redact_secrets(str(exc), cfg)],
        }
