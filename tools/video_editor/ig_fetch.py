"""Policy-enforced Instagram intake (Instaloader anonymous sequential only) & existing-folder importer."""

from __future__ import annotations

import csv
import datetime as dt
import hashlib
import io
import itertools
import json
import lzma
import os
import re
import shutil
import threading
from pathlib import Path
from typing import Any

from .config import TOOLS_DIR, EditorConfig, atomic_write_text
from .schemas import MediaItem

IG_POLICY_PATH = TOOLS_DIR / "ig_policy.json"
_DOWNLOAD_LOCK = threading.Lock()


class PolicyViolationError(ValueError):
    """Raised when an Instagram intake request violates ig_policy.json rules."""


def load_ig_policy(policy_path: Path | None = None) -> dict[str, Any]:
    path = policy_path or IG_POLICY_PATH
    if not path.is_file():
        raise FileNotFoundError(f"Missing IG policy file: {path}")
    return json.loads(path.read_text(encoding="utf-8"))


def parse_shortcode(url_or_shortcode: str) -> str:
    """Extract clean Instagram shortcode from a /reel/<sc>/, /p/<sc>/, /tv/<sc>/ URL or bare shortcode."""
    raw = (url_or_shortcode or "").strip()
    if not raw:
        raise ValueError("Empty URL or shortcode.")
    m = re.search(r"instagram\.com/(?:[^/]+/)?(?:reel|reels|p|tv)/([A-Za-z0-9_-]{5,32})", raw, re.I)
    sc = m.group(1) if m else raw.strip("/")
    if not re.fullmatch(r"[A-Za-z0-9_-]{5,32}", sc):
        raise ValueError(f"Invalid Instagram URL or shortcode: {url_or_shortcode!r}")
    return sc


def client_rights_confirmed(repo_root: Path, slug: str) -> bool:
    """Return True iff clients/<slug>/RIGHTS.md exists and explicitly contains `rights_confirmed: true`."""
    rights_md = repo_root / "clients" / slug / "RIGHTS.md"
    if not rights_md.is_file():
        return False
    txt = rights_md.read_text(encoding="utf-8", errors="ignore")
    return bool(re.search(r"(?im)^\s*rights_confirmed\s*:\s*true\b", txt))


def ensure_client_rights_template(repo_root: Path, slug: str) -> Path:
    """Create clients/<slug>/RIGHTS.md with `rights_confirmed: false` if absent; never overwrites user edits."""
    rights_md = repo_root / "clients" / slug / "RIGHTS.md"
    rights_md.parent.mkdir(parents=True, exist_ok=True)
    if not rights_md.is_file():
        content = (
            f"# Client Content Rights — `{slug}`\n\n"
            f"rights_confirmed: false\n\n"
            "Set `rights_confirmed: true` only after written permission/ownership of the client's assets is confirmed.\n"
        )
        atomic_write_text(rights_md, content, encoding="utf-8")
    return rights_md


def _record_blocked_and_stop(target: str, message: str, cfg: EditorConfig) -> dict[str, Any]:
    log_dir = cfg.storage_root / "logs"
    log_dir.mkdir(parents=True, exist_ok=True)
    log_path = log_dir / "ig_blocked.log"
    ts = dt.datetime.now(dt.timezone.utc).isoformat()
    line = f"[{ts}] target={target} blocked: {message.strip()}\n"
    with log_path.open("a", encoding="utf-8") as fh:
        fh.write(line)
    return {
        "ok": False,
        "blocked": True,
        "target": target,
        "error": message.strip(),
        "log_path": str(log_path),
    }


def is_block_message(message: str, policy: dict[str, Any] | None = None) -> bool:
    pol = policy or load_ig_policy()
    low = (message or "").lower()
    patterns = [str(p).lower() for p in pol.get("block_patterns", [])]
    return any(p in low for p in patterns)


def _cooldown_state_path(cfg: EditorConfig) -> Path:
    return cfg.storage_root / "logs" / "ig_handle_runs.json"


def _check_and_update_handle_cooldown(
    handle: str,
    cfg: EditorConfig,
    *,
    cooldown_hours: float = 24.0,
    record_only: bool = False,
    now: dt.datetime | None = None,
) -> None:
    path = _cooldown_state_path(cfg)
    path.parent.mkdir(parents=True, exist_ok=True)
    state: dict[str, str] = {}
    if path.is_file():
        try:
            state = json.loads(path.read_text(encoding="utf-8"))
        except Exception:
            state = {}
    cur_t = now or dt.datetime.now(dt.timezone.utc)
    key = handle.strip().lstrip("@").lower()
    if record_only:
        state[key] = cur_t.isoformat()
        atomic_write_text(path, json.dumps(state, indent=2), encoding="utf-8")
        return
    prev_iso = state.get(key)
    if prev_iso:
        try:
            prev_t = dt.datetime.fromisoformat(prev_iso)
            if prev_t.tzinfo is None:
                prev_t = prev_t.replace(tzinfo=dt.timezone.utc)
            elapsed_h = (cur_t - prev_t).total_seconds() / 3600.0
            if elapsed_h < cooldown_hours:
                rem = round(cooldown_hours - elapsed_h, 2)
                raise PolicyViolationError(
                    f"COOLDOWN_ACTIVE: Handle '@{key}' was sampled within the last {cooldown_hours:.0f}h "
                    f"(wait {rem}h before next analysis_sample)."
                )
        except PolicyViolationError:
            raise
        except Exception:
            import logging
            logging.getLogger(__name__).warning('Instaloader version/metadata probe failed', exc_info=True)


def assert_policy_allows_request(
    *,
    mode: str,
    purpose: str,
    targets: list[str],
    cfg: EditorConfig,
    max_posts: int | None = None,
    client_slug: str | None = None,
    login: str | None = None,
    cookies: str | None = None,
    proxy: str | None = None,
    user_agent: str | None = None,
    parallel: bool = False,
    policy: dict[str, Any] | None = None,
    now: dt.datetime | None = None,
) -> dict[str, Any]:
    """Validate every IG policy invariant before any network or Instaloader call."""
    pol = policy or load_ig_policy()
    if login and not pol.get("allow_login", False):
        raise PolicyViolationError("POLICY_FORBIDDEN: Instagram login is strictly disabled (no --login allowed).")
    if cookies and not pol.get("allow_cookies", False):
        raise PolicyViolationError("POLICY_FORBIDDEN: Browser cookies / session files are strictly disabled.")
    env_proxy = os.environ.get("HTTP_PROXY") or os.environ.get("HTTPS_PROXY") or os.environ.get("ALL_PROXY")
    if (proxy or env_proxy) and not pol.get("allow_proxies", False):
        raise PolicyViolationError("POLICY_FORBIDDEN: Proxies/VPN overrides are disabled by ig_policy.json.")
    if user_agent and not pol.get("allow_custom_user_agent", False):
        raise PolicyViolationError("POLICY_FORBIDDEN: Custom user-agent strings are disabled by ig_policy.json.")
    if parallel and not pol.get("allow_parallel_downloads", False):
        raise PolicyViolationError("POLICY_FORBIDDEN: Parallel Instagram downloads are prohibited (sequential only).")

    if mode == "profile":
        cleaned_targets = [t.strip().lstrip("@") for t in targets if t.strip()]
        max_prof = int((pol.get("analysis_sample") or {}).get("max_profiles_per_run", 1))
        if len(cleaned_targets) > max_prof:
            raise PolicyViolationError(f"POLICY_LIMIT: Only {max_prof} profile allowed per run (got {len(cleaned_targets)}).")
        if purpose == "analysis_sample":
            lim = int((pol.get("analysis_sample") or {}).get("max_posts_per_profile", 12))
            req_n = lim if max_posts is None else int(max_posts)
            if req_n <= 0 or req_n > lim:
                raise PolicyViolationError(
                    f"POLICY_LIMIT: analysis_sample allows 1..{lim} posts per profile (requested {req_n})."
                )
            cd_h = float((pol.get("analysis_sample") or {}).get("cooldown_hours_per_handle", 24))
            for h in cleaned_targets:
                _check_and_update_handle_cooldown(h, cfg, cooldown_hours=cd_h, record_only=False, now=now)
        elif purpose == "client_own":
            slug = (client_slug or "").strip()
            if not slug or not client_rights_confirmed(cfg.repo_root, slug):
                raise PolicyViolationError(
                    f"RIGHTS_UNCONFIRMED: client_own requires clients/{slug or '<slug>'}/RIGHTS.md with 'rights_confirmed: true'."
                )
    elif mode == "post" and purpose == "client_own":
        slug = (client_slug or "").strip()
        if not slug or not client_rights_confirmed(cfg.repo_root, slug):
            raise PolicyViolationError(
                f"RIGHTS_UNCONFIRMED: client_own requires clients/{slug or '<slug>'}/RIGHTS.md with 'rights_confirmed: true'."
            )
    return pol


def _make_instaloader(dirname_pattern: str, *, fast_update: bool = False):
    import instaloader

    # Strictly anonymous, sequential, built-in sleep=True, metadata kept, never retry inside rate-limit window
    kwargs: dict[str, Any] = {
        "sleep": True,
        "quiet": True,
        "user_agent": None,
        "dirname_pattern": dirname_pattern,
        "filename_pattern": "{date_utc}_UTC",
        "download_pictures": True,
        "download_videos": True,
        "download_video_thumbnails": True,
        "download_geotags": False,
        "download_comments": False,
        "save_metadata": True,
        "compress_json": False,
        "max_connection_attempts": 1,
        "fatal_status_codes": [401, 403, 429],
        "sanitize_paths": True,
    }
    loader = instaloader.Instaloader(**kwargs)
    return loader


def _extract_hashtags(caption: str) -> list[str]:
    return re.findall(r"#([A-Za-z0-9_]+)", caption or "")


def parse_metadata_to_metrics_csv(target_dir: Path) -> Path:
    """Parse Instaloader *.json / *.json.xz metadata files in `target_dir` into `metrics.csv`."""
    rows: list[dict[str, Any]] = []
    json_files = sorted(list(target_dir.glob("*.json")) + list(target_dir.glob("*.json.xz")))
    seen_sc: set[str] = set()
    for jf in json_files:
        if jf.name in {"ig_manifest.json", "client_library.json"}:
            continue
        try:
            if jf.name.endswith(".xz"):
                with lzma.open(jf, "rt", encoding="utf-8") as fh:
                    raw = json.load(fh)
            else:
                raw = json.loads(jf.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError, ValueError):
            continue  # Skip unreadable or corrupted Instaloader metadata file
        node = raw.get("node", raw) if isinstance(raw, dict) else {}
        if not isinstance(node, dict) or not node.get("shortcode"):
            continue
        sc = str(node.get("shortcode"))
        if sc in seen_sc:
            continue
        seen_sc.add(sc)
        ts = node.get("taken_at_timestamp")
        date_str = (
            dt.datetime.fromtimestamp(int(ts), dt.timezone.utc).isoformat()
            if isinstance(ts, (int, float))
            else str(jf.stem).split("_UTC")[0]
        )
        is_vid = bool(node.get("is_video"))
        typename = str(node.get("__typename") or "")
        if "Sidecar" in typename:
            ptype = "sidecar"
        elif is_vid:
            ptype = "video"
        else:
            ptype = "image"
        likes = (node.get("edge_liked_by") or node.get("edge_media_preview_like") or {}).get("count", "")
        comments = (node.get("edge_media_to_comment") or node.get("edge_media_preview_comment") or {}).get("count", "")
        views = node.get("video_view_count", "") if is_vid else ""
        edges = ((node.get("edge_media_to_caption") or {}).get("edges")) or []
        caption = str((edges[0].get("node") or {}).get("text") or "") if edges else ""
        tags = " ".join(f"#{t}" for t in _extract_hashtags(caption))
        rows.append(
            {
                "shortcode": sc,
                "date": date_str,
                "type": ptype,
                "likes": likes,
                "comments": comments,
                "video_view_count": views,
                "caption": caption.replace("\r\n", "\n").replace("\n", " "),
                "hashtags": tags,
                "url": f"https://www.instagram.com/p/{sc}/",
            }
        )

    out_csv = target_dir / "metrics.csv"
    fieldnames = ["shortcode", "date", "type", "likes", "comments", "video_view_count", "caption", "hashtags", "url"]
    buf = io.StringIO()
    writer = csv.DictWriter(buf, fieldnames=fieldnames, lineterminator="\n")
    writer.writeheader()
    for r in rows:
        writer.writerow(r)
    atomic_write_text(out_csv, buf.getvalue(), encoding="utf-8")
    return out_csv


def _sha256_short(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as fh:
        while True:
            blk = fh.read(1024 * 1024)
            if not blk:
                break
            h.update(blk)
    return h.hexdigest()


def _build_ig_manifest_items(
    dest_dir: Path,
    *,
    repo_root: Path,
    owner: str,
    usage: str,
    handle: str,
    source_url: str,
    rights_confirmed: bool,
) -> list[dict[str, Any]]:
    now_iso = dt.datetime.now(dt.timezone.utc).isoformat()
    items: list[dict[str, Any]] = []
    media_exts = {".mp4", ".mov", ".jpg", ".jpeg", ".png", ".webp"}
    for fp in sorted(dest_dir.glob("*")):
        if not fp.is_file() or fp.suffix.lower() not in media_exts:
            continue
        stem = fp.stem
        cid = re.sub(r"[^a-z0-9]+", "_", f"{handle}_{stem}".lower()).strip("_")[:64] or "ig_item"
        m_kind = "video" if fp.suffix.lower() in {".mp4", ".mov"} else "image"
        try:
            rel = fp.relative_to(repo_root).as_posix()
        except ValueError:
            rel = fp.name
        item = MediaItem(
            clip_id=cid,
            orig_filename=fp.name,
            relative_path=rel,
            category="reference" if usage == "analysis_only" else "broll_drive",
            media_kind=m_kind,  # type: ignore[arg-type]
            license_tier="user_owned" if owner == "client" else "editorial_meme",
            sha256=_sha256_short(fp),
            source="instagram",
            source_url=source_url,
            downloaded_at=now_iso,
            owner=owner,  # type: ignore[arg-type]
            usage=usage,  # type: ignore[arg-type]
            handle=handle,
            rights_confirmed=bool(rights_confirmed),
        )
        items.append(item.model_dump())
    atomic_write_text(dest_dir / "ig_manifest.json", json.dumps(items, indent=2), encoding="utf-8")
    return items


def fetch_ig_post(
    url_or_shortcode: str,
    *,
    purpose: str,
    cfg: EditorConfig,
    client_slug: str | None = None,
    login: str | None = None,
    cookies: str | None = None,
    proxy: str | None = None,
    user_agent: str | None = None,
    parallel: bool = False,
) -> dict[str, Any]:
    """Fetch a single public Instagram post/reel anonymously and sequentially per ig_policy.json."""
    sc = parse_shortcode(url_or_shortcode)
    pol = assert_policy_allows_request(
        mode="post",
        purpose=purpose,
        targets=[sc],
        cfg=cfg,
        client_slug=client_slug,
        login=login,
        cookies=cookies,
        proxy=proxy,
        user_agent=user_agent,
        parallel=parallel,
    )
    if not _DOWNLOAD_LOCK.acquire(blocking=False):
        raise PolicyViolationError("POLICY_FORBIDDEN: Concurrent Instagram download blocked (sequential only).")
    try:
        import instaloader

        if purpose == "client_own":
            dest_dir = cfg.repo_root / "clients" / str(client_slug) / "library" / sc
            owner, usage, rights_ok = "client", "usable", True
        else:
            dest_dir = cfg.repo_root / "01_input" / "reference" / "ig" / sc
            owner, usage, rights_ok = "third_party", "analysis_only", False
        dest_dir.mkdir(parents=True, exist_ok=True)
        loader = _make_instaloader(str(dest_dir))
        try:
            post = instaloader.Post.from_shortcode(loader.context, sc)
            handle = str(getattr(post, "owner_username", "") or sc)
            loader.download_post(post, target=dest_dir)
        except Exception as exc:
            msg = str(exc)
            if is_block_message(msg, pol) or isinstance(
                exc,
                (
                    instaloader.exceptions.TooManyRequestsException,
                    instaloader.exceptions.LoginRequiredException,
                    instaloader.exceptions.ConnectionException,
                    instaloader.exceptions.AbortDownloadException,
                ),
            ):
                return _record_blocked_and_stop(url_or_shortcode, msg, cfg)
            return _record_blocked_and_stop(url_or_shortcode, f"instaloader_error:{msg}", cfg)

        metrics_csv = parse_metadata_to_metrics_csv(dest_dir)
        manifest_items = _build_ig_manifest_items(
            dest_dir,
            repo_root=cfg.repo_root,
            owner=owner,
            usage=usage,
            handle=handle,
            source_url=f"https://www.instagram.com/reel/{sc}/",
            rights_confirmed=rights_ok,
        )
        return {
            "ok": True,
            "blocked": False,
            "shortcode": sc,
            "handle": handle,
            "purpose": purpose,
            "owner": owner,
            "usage": usage,
            "dest_dir": str(dest_dir),
            "metrics_csv": str(metrics_csv),
            "items_count": len(manifest_items),
        }
    finally:
        _DOWNLOAD_LOCK.release()


def fetch_ig_profile(
    handle: str,
    *,
    purpose: str,
    cfg: EditorConfig,
    max_posts: int | None = None,
    client_slug: str | None = None,
    login: str | None = None,
    cookies: str | None = None,
    proxy: str | None = None,
    user_agent: str | None = None,
    parallel: bool = False,
) -> dict[str, Any]:
    """Fetch profile posts sequentially respecting max_posts<=12 (analysis_sample) or fast-update (client_own)."""
    clean_handle = handle.strip().lstrip("@")
    pol = assert_policy_allows_request(
        mode="profile",
        purpose=purpose,
        targets=[clean_handle],
        cfg=cfg,
        max_posts=max_posts,
        client_slug=client_slug,
        login=login,
        cookies=cookies,
        proxy=proxy,
        user_agent=user_agent,
        parallel=parallel,
    )
    if not _DOWNLOAD_LOCK.acquire(blocking=False):
        raise PolicyViolationError("POLICY_FORBIDDEN: Concurrent Instagram download blocked (sequential only).")
    try:
        import instaloader

        limit = int((pol.get("analysis_sample") or {}).get("max_posts_per_profile", 12)) if purpose == "analysis_sample" else (max_posts or 50)
        if purpose == "client_own":
            dest_dir = cfg.repo_root / "clients" / str(client_slug) / "library" / clean_handle
            owner, usage, rights_ok = "client", "usable", True
            fast_upd = bool((pol.get("client_own") or {}).get("use_fast_update", True))
        else:
            dest_dir = cfg.repo_root / "01_input" / "reference" / "ig" / clean_handle
            owner, usage, rights_ok = "third_party", "analysis_only", False
            fast_upd = False

        dest_dir.mkdir(parents=True, exist_ok=True)
        loader = _make_instaloader(str(dest_dir), fast_update=fast_upd)
        if purpose == "analysis_sample":
            cd_h = float((pol.get("analysis_sample") or {}).get("cooldown_hours_per_handle", 24))
            _check_and_update_handle_cooldown(clean_handle, cfg, cooldown_hours=cd_h, record_only=True)

        fetched = 0
        try:
            profile = instaloader.Profile.from_username(loader.context, clean_handle)
            posts_iter = itertools.islice(profile.get_posts(), limit)
            for post in posts_iter:
                loader.download_post(post, target=dest_dir)
                fetched += 1
        except Exception as exc:
            msg = str(exc)
            if is_block_message(msg, pol) or isinstance(
                exc,
                (
                    instaloader.exceptions.TooManyRequestsException,
                    instaloader.exceptions.LoginRequiredException,
                    instaloader.exceptions.ConnectionException,
                    instaloader.exceptions.AbortDownloadException,
                ),
            ):
                return _record_blocked_and_stop(clean_handle, msg, cfg)
            return _record_blocked_and_stop(clean_handle, f"instaloader_error:{msg}", cfg)

        metrics_csv = parse_metadata_to_metrics_csv(dest_dir)
        manifest_items = _build_ig_manifest_items(
            dest_dir,
            repo_root=cfg.repo_root,
            owner=owner,
            usage=usage,
            handle=clean_handle,
            source_url=f"https://www.instagram.com/{clean_handle}/",
            rights_confirmed=rights_ok,
        )
        return {
            "ok": True,
            "blocked": False,
            "handle": clean_handle,
            "purpose": purpose,
            "fast_update": fast_upd,
            "posts_downloaded": fetched,
            "dest_dir": str(dest_dir),
            "metrics_csv": str(metrics_csv),
            "items_count": len(manifest_items),
        }
    finally:
        _DOWNLOAD_LOCK.release()


def import_existing_ig_folder(
    source_folder: Path,
    *,
    client_slug: str,
    owner: str,
    cfg: EditorConfig,
) -> dict[str, Any]:
    """
    Copy existing Instaloader-downloaded folder(s) (`arthenic.luxe`, `arthenic.handlooms`, or timestamp-named files + `.txt` captions + `id`)
    without modifying the source folder.
    """
    src = Path(source_folder).resolve()
    if not src.is_dir():
        raise FileNotFoundError(f"Source folder does not exist: {source_folder}")
    if owner not in {"client", "third_party"}:
        raise ValueError(f"owner must be 'client' or 'third_party', got {owner!r}")

    if owner == "client":
        ensure_client_rights_template(cfg.repo_root, client_slug)
        rights_ok = client_rights_confirmed(cfg.repo_root, client_slug)
        dest_root = cfg.repo_root / "clients" / client_slug / "library"
        usage = "usable"
    else:
        rights_ok = False
        dest_root = cfg.repo_root / "01_input" / "reference" / "ig" / client_slug
        usage = "analysis_only"
    dest_root.mkdir(parents=True, exist_ok=True)

    # Detect single profile folder vs parent folder containing profile subfolders (e.g. arthenic.luxe, arthenic.handlooms)
    subdirs = [d for d in sorted(src.iterdir()) if d.is_dir() and ((d / "id").is_file() or any(d.glob("*.mp4")) or any(d.glob("*.txt")))]
    profile_dirs = subdirs if subdirs else [src]

    copied_videos: list[dict[str, Any]] = []
    copied_images: list[dict[str, Any]] = []
    copied_texts: list[dict[str, Any]] = []
    copied_meta: list[str] = []
    handle_ids: dict[str, str] = {}
    all_items: list[dict[str, Any]] = []

    for pdir in profile_dirs:
        handle = pdir.name
        out_dir = dest_root / handle
        out_dir.mkdir(parents=True, exist_ok=True)
        id_file = pdir / "id"
        if id_file.is_file():
            handle_ids[handle] = id_file.read_text(encoding="utf-8", errors="ignore").strip()
            shutil.copy2(id_file, out_dir / "id")

        for fp in sorted(pdir.iterdir()):
            if not fp.is_file() or fp.name == "id":
                continue
            dst_fp = out_dir / fp.name
            if not dst_fp.exists() or dst_fp.stat().st_size != fp.stat().st_size:
                shutil.copy2(fp, dst_fp)
            suf = fp.suffix.lower()
            if suf in {".mp4", ".mov"}:
                copied_videos.append({"handle": handle, "src": str(fp), "dst": str(dst_fp)})
            elif suf in {".jpg", ".jpeg", ".png", ".webp"}:
                copied_images.append({"handle": handle, "src": str(fp), "dst": str(dst_fp)})
            elif suf == ".txt":
                copied_texts.append({"handle": handle, "src": str(fp), "dst": str(dst_fp)})
            elif suf in {".json", ".xz"}:
                copied_meta.append(str(dst_fp))

        parse_metadata_to_metrics_csv(out_dir)
        items = _build_ig_manifest_items(
            out_dir,
            repo_root=cfg.repo_root,
            owner=owner,
            usage=usage,
            handle=handle,
            source_url=f"https://www.instagram.com/{handle}/",
            rights_confirmed=rights_ok,
        )
        all_items.extend(items)

    return {
        "ok": True,
        "source_folder": str(src),
        "client_slug": client_slug,
        "owner": owner,
        "usage": usage,
        "rights_confirmed": rights_ok,
        "rights_warning": "" if rights_ok else f"WARNING: rights_confirmed=false in clients/{client_slug}/RIGHTS.md",
        "handles": [d.name for d in profile_dirs],
        "handle_ids": handle_ids,
        "videos_copied": len(copied_videos),
        "images_copied": len(copied_images),
        "captions_copied": len(copied_texts),
        "metadata_copied": len(copied_meta),
        "dest_root": str(dest_root),
        "manifest_items": all_items,
    }
