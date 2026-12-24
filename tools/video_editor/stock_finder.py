"""Optional watermark-free stock B-roll discovery via Pexels and Pixabay APIs."""

from __future__ import annotations

import csv
import datetime as dt
import json
import os
import re
import shutil
import time
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

import httpx

from .config import TOOLS_DIR, EditorConfig, atomic_write_text, load_config, redact_secrets, run_subprocess
from .global_library import LONGFORM_FORMATS, _normalize_format_type, enforce_copyright_free
from .ingest import next_clip_id, sha256_file, validate_public_url
from .media_analyzer import build_contact_sheet, probe_media_item
from .schemas import EditBlueprint, FormatType, MediaItem, ProjectManifest

BROLL_SOURCES_PATH = TOOLS_DIR / "broll_sources.json"
SOURCES_CSV_COLUMNS = [
    "filename",
    "source_id",
    "source_url",
    "license_kind",
    "proof_file",
    "licensed_to",
    "scope_notes",
    "watermark_free",
    "attribution_text",
    "downloaded_on",
]
VALID_LICENSE_KINDS = {"public_domain", "cc0", "cc_by", "subscription", "purchased"}
PAID_MANUAL_SOURCES = {"pond5_paid", "storyblocks", "artgrid", "filmpac"}

WIKIMEDIA_API_URL = "https://commons.wikimedia.org/w/api.php"
HONEST_USER_AGENT = "DigitalSupremacyVideoEditor/1.0 (+https://github.com/digital-supremacy/video-editor)"
WIKIMEDIA_UA = HONEST_USER_AGENT
MAX_METADATA_FETCHES_PER_RUN = 30
MAX_DOWNLOADS_PER_RUN = 10
MIN_API_INTERVAL_SEC = 1.0


class _ApiRunBudget:
    """Enforce sequential >=1.0s spacing, max 30 metadata fetches, and max 10 downloads per run."""

    def __init__(
        self,
        *,
        max_metadata: int = MAX_METADATA_FETCHES_PER_RUN,
        max_downloads: int = MAX_DOWNLOADS_PER_RUN,
        min_interval_sec: float = MIN_API_INTERVAL_SEC,
    ) -> None:
        self.max_metadata = max_metadata
        self.max_downloads = max_downloads
        self.min_interval_sec = min_interval_sec
        self.metadata_fetches = 0
        self.downloads = 0
        self._last_req_ts = 0.0

    def wait_slot(self, *, is_download: bool = False) -> bool:
        if is_download:
            if self.downloads >= self.max_downloads:
                return False
        else:
            if self.metadata_fetches >= self.max_metadata:
                return False
        now = time.monotonic()
        elapsed = now - self._last_req_ts
        if self._last_req_ts > 0.0 and elapsed < self.min_interval_sec:
            time.sleep(self.min_interval_sec - elapsed)
        self._last_req_ts = time.monotonic()
        if is_download:
            self.downloads += 1
        else:
            self.metadata_fetches += 1
        return True


def _has_third_party_copyright_notice(text: str) -> bool:
    low = (text or "").lower()
    if not low.strip():
        return False
    markers = (
        "all rights reserved",
        "third party",
        "third-party",
        "used with permission",
        "courtesy of",
        "getty images",
        "shutterstock",
        "alamy",
        "associated press",
        "ap photo",
        "reuters",
        "©",
        "copyrighted",
        "not in the public domain",
        "proprietary",
    )
    if any(m in low for m in markers):
        return True
    if "copyright" in low and not any(
        ok in low for ok in ("no copyright", "no known copyright", "not subject to copyright", "without copyright")
    ):
        return True
    return False


def classify_open_license(
    license_raw: str,
    license_url: str = "",
    metadata_text: str = "",
    *,
    source_id: str = "",
) -> tuple[bool, str, str]:
    """
    Validate open-archive license strictly:
    - Accept ONLY Public Domain / PDM, CC0, or CC-BY
    - Reject CC-NC, CC-ND, CC-SA, all-rights-reserved, missing rights, or third-party copyright
    Returns (accepted, license_kind, normalized_label_or_reason).
    """
    if _has_third_party_copyright_notice(metadata_text):
        return False, "", "third_party_copyright_mention"

    combined = f"{license_raw} {license_url}".strip().lower()
    if not combined:
        if source_id == "nasa":
            return True, "public_domain", "NASA Public Domain"
        return False, "", "missing_rights"

    if any(bad in combined for bad in ("all rights reserved", "all-rights-reserved", "proprietary", "copyrighted")):
        return False, "", "all_rights_reserved"
    if any(bad in combined for bad in ("nc", "noncommercial", "non-commercial")):
        return False, "", "rejected_cc_nc"
    if any(bad in combined for bad in ("-nd", " nd", "noderiv", "no-deriv")):
        return False, "", "rejected_cc_nd"
    if any(bad in combined for bad in ("-sa", " sa", "sharealike", "share-alike")) and "cc0" not in combined:
        return False, "", "rejected_cc_sa"

    if "cc0" in combined or "cc-zero" in combined or "/zero/" in combined:
        return True, "cc0", "CC0"
    if any(pd in combined for pd in ("publicdomain", "public domain", "pdm", "pd-usgov", "pd-old", "no known copyright")):
        return True, "public_domain", "Public Domain"
    if any(by in combined for by in ("cc-by", "cc by", "/by/", "/licenses/by")):
        return True, "cc_by", "CC-BY"
    if source_id == "nasa" and "nasa" in combined:
        return True, "public_domain", "NASA Public Domain"
    if license_raw.strip().lower() in {"by", "pd", "pdm", "cc0"}:
        kind = {"by": "cc_by", "pd": "public_domain", "pdm": "public_domain", "cc0": "cc0"}[license_raw.strip().lower()]
        return True, kind, kind.upper()
    return False, "", f"unrecognized_license({license_raw or license_url})"


def recommended_usage_for_dims(width: int, height: int) -> str:
    """
    Recommend valid placement/usage_mode for `width x height` targeting 1080x1920 vertical output:
    - height < 1080: never full-screen -> 'pip' (<=50% width) or 'overlay_texture' (<=40% opacity)
    - portrait >= 1080x1920 or landscape height >= 2160: 'fullscreen'
    - landscape width >= 1280 and height >= 1080: 'framed_landscape'
    """
    if width <= 0 or height <= 0:
        return "fullscreen"
    if height < 1080:
        return "pip"
    if height >= width and width >= 1080 and height >= 1920:
        return "fullscreen"
    if width > height and height >= 2160:
        return "fullscreen"
    if width > height and width >= 1280:
        return "framed_landscape"
    return "pip"


def _now_iso() -> str:
    return dt.datetime.now(dt.timezone.utc).isoformat()


def _passes_portrait_crop_rule(width: int, height: int, orientation: str) -> bool:
    """Portrait first; landscape allowed for crop-fill ONLY if height >= 2160 so a 9:16 crop stays >= 1080x1920."""
    if width <= 0 or height <= 0:
        return True  # Defer until probed locally after download
    if orientation == "portrait":
        if height >= width:
            return width >= 1080 and height >= 1920
        return height >= 2160
    return width >= 1920 and height >= 1080


def _passes_framed_landscape_rule(width: int, height: int) -> bool:
    """Phase 3b: landscape >= 1280px wide (>=1080p for framed band) renders without upscaling."""
    return width >= 1280 and height >= 1080 and width > height


def _search_pexels(query: str, orientation: str, api_key: str, per_page: int = 4) -> list[dict]:
    headers = {"Authorization": api_key}
    params = {"query": query, "orientation": orientation, "per_page": per_page, "size": "medium"}
    with httpx.Client(timeout=20.0, follow_redirects=True) as client:
        resp = client.get("https://api.pexels.com/videos/search", headers=headers, params=params)
        resp.raise_for_status()
        data = resp.json()

    results: list[dict] = []
    for vid in data.get("videos", []):
        files = [
            f
            for f in vid.get("video_files", [])
            if f.get("file_type") == "video/mp4" and int(f.get("width") or 0) >= 720
        ]
        if not files:
            continue
        files.sort(key=lambda f: int(f.get("width") or 0), reverse=True)
        # Pick clean <= 1920p file to save bandwidth and disk space.
        chosen = next((f for f in files if int(f.get("width") or 0) <= 1920 and int(f.get("height") or 0) <= 1920), files[-1])
        results.append(
            {
                "source": "pexels",
                "id": str(vid.get("id")),
                "url": chosen["link"],
                "source_url": str(vid.get("url") or chosen["link"]),
                "author": str((vid.get("user") or {}).get("name") or "Pexels Contributor"),
                "license": "Pexels License",
                "license_url": "https://www.pexels.com/license/",
                "duration": float(vid.get("duration") or 0.0),
                "width": int(chosen.get("width") or 0),
                "height": int(chosen.get("height") or 0),
            }
        )
    return results


COVERR_HOURLY_CAP = 40
UNSPLASH_HOURLY_CAP = 40
PIXABAY_CACHE_TTL_SEC = 24 * 3600


def _reserve_hourly_api_slot(cfg: EditorConfig, key_prefix: str, cap: int) -> tuple[bool, int]:
    """Persist and enforce an hourly API request quota cap cleanly per provider."""
    hour_key = dt.datetime.now(dt.timezone.utc).strftime("%Y-%m-%dT%H")
    path = cfg.storage_root / "stock_api_usage.json"
    data: dict[str, Any] = {}
    if path.is_file():
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except Exception:
            data = {}
    h_field = f"{key_prefix}_hour"
    c_field = f"{key_prefix}_requests_hour"
    cur_hour = str(data.get(h_field) or "")
    used = int(data.get(c_field) or 0) if cur_hour == hour_key else 0
    if used >= cap:
        return False, used
    data[h_field] = hour_key
    data[c_field] = used + 1
    data["updated_at"] = _now_iso()
    atomic_write_text(path, json.dumps(data, indent=2))
    return True, used + 1


def _reserve_coverr_hour_slot(cfg: EditorConfig) -> tuple[bool, int]:
    """Persist and enforce Coverr's 40 requests/hour cap cleanly."""
    return _reserve_hourly_api_slot(cfg, "coverr", COVERR_HOURLY_CAP)


def _reserve_unsplash_hour_slot(cfg: EditorConfig) -> tuple[bool, int]:
    """Persist and enforce Unsplash's 40 requests/hour cap cleanly."""
    return _reserve_hourly_api_slot(cfg, "unsplash", UNSPLASH_HOURLY_CAP)


def is_coverr_terms_confirmed(cfg: EditorConfig | None = None) -> bool:
    """Return True ONLY when licenses/coverr.md explicitly contains COVERR_TERMS_CONFIRMED=true."""
    cfg = cfg or load_config()
    for p in _find_license_md_paths("coverr", cfg):
        if p.is_file():
            txt = p.read_text(encoding="utf-8", errors="ignore")
            m = re.search(r"COVERR_TERMS_CONFIRMED\s*=\s*(true|false)", txt, flags=re.IGNORECASE)
            if m:
                return m.group(1).lower() == "true"
    return False


def _search_coverr(
    query: str,
    orientation: str,
    api_key: str,
    *,
    cfg: EditorConfig | None = None,
    per_page: int = 4,
    media_kind: str = "video",
    enforce_terms_gate: bool = True,
) -> list[dict]:
    """
    Search Coverr REST API per https://api.coverr.co/docs/ using x-api-key header.
    Enforces COVERR_TERMS_CONFIRMED=true gate, persisted 40 req/hour cap, portrait filter `is_vertical:true`,
    and excludes sponsored/premium items.
    """
    cfg = cfg or load_config()
    if enforce_terms_gate and getattr(cfg, "enforce_license_gate", False) and not is_coverr_terms_confirmed(cfg):
        return []
    if not api_key:
        return []
    ok_slot, _ = _reserve_coverr_hour_slot(cfg)
    if not ok_slot:
        raise RuntimeError("Coverr hourly cap exceeded (40/hour).")

    headers = {"x-api-key": api_key, "User-Agent": HONEST_USER_AGENT}
    params: dict[str, Any] = {
        "query": query,
        "page_size": max(1, min(per_page, 10)),
        "urls": "true",
    }
    if orientation == "portrait":
        params["filter"] = "is_vertical:true"

    from .config import build_https_ssl_context

    with httpx.Client(timeout=20.0, verify=build_https_ssl_context(), follow_redirects=True) as client:
        resp = client.get("https://api.coverr.co/videos", headers=headers, params=params)
        resp.raise_for_status()
        data = resp.json()

    results: list[dict] = []
    for hit in data.get("hits") or []:
        if hit.get("is_premium") is True:
            continue
        urls_obj = hit.get("urls") or {}
        dl_url = str(urls_obj.get("mp4") or urls_obj.get("mp4_download") or urls_obj.get("mp4_preview") or "").strip()
        if not dl_url:
            continue
        if "sponsored" in str(hit.get("tags") or "").lower():
            continue
        w = int(hit.get("width") or 0)
        h = int(hit.get("height") or 0)
        if orientation == "portrait" and w > 0 and h > 0 and h < w and not _passes_framed_landscape_rule(w, h) and h < 2160:
            continue
        vid_id = str(hit.get("id") or "")
        title = str(hit.get("title") or f"coverr_{vid_id}")
        results.append(
            {
                "source": "coverr",
                "source_id": "coverr",
                "id": vid_id,
                "url": dl_url,
                "source_url": str(hit.get("url") or f"https://coverr.co/videos/{vid_id}"),
                "author": "Coverr Contributor",
                "license": "Coverr Free Stock License",
                "license_kind": "cc0",
                "license_url": "https://coverr.co/license",
                "attribution_text": f"{title} via Coverr (https://coverr.co)",
                "scope_notes": "License read 2026-12-06 (https://coverr.co/license); clickable Coverr logo attribution requested for API",
                "recommended_usage": recommended_usage_for_dims(w, h) if w > 0 and h > 0 else "fullscreen",
                "duration": float(hit.get("duration") or 0.0),
                "width": w,
                "height": h,
                "media_kind": "video",
                "license_tier": "royalty_free",
                "credit": f"Coverr: {title}",
                "title": f"coverr_{vid_id}",
            }
        )
    return results


def _search_pixabay(
    query: str,
    orientation: str,
    api_key: str,
    per_page: int = 4,
    *,
    cfg: EditorConfig | None = None,
) -> list[dict]:
    """Search official Pixabay videos API with >=24h disk cache and documented attribution."""
    if not api_key:
        return []
    import hashlib

    cfg = cfg or load_config()
    cache_dir = cfg.storage_root / "stock_cache" / "pixabay"
    cache_key = hashlib.sha256(f"{query.lower()}|{orientation}|{per_page}".encode("utf-8")).hexdigest()
    cache_file = cache_dir / f"{cache_key}.json"
    data: dict[str, Any] | None = None
    if cache_file.is_file():
        try:
            age = time.time() - cache_file.stat().st_mtime
            if age < PIXABAY_CACHE_TTL_SEC:
                data = json.loads(cache_file.read_text(encoding="utf-8"))
        except Exception:
            data = None

    if data is None:
        params = {"key": api_key, "q": query, "per_page": per_page, "safesearch": "true"}
        from .config import build_https_ssl_context

        with httpx.Client(timeout=20.0, verify=build_https_ssl_context(), follow_redirects=True) as client:
            resp = client.get("https://pixabay.com/api/videos/", headers={"User-Agent": HONEST_USER_AGENT}, params=params)
            resp.raise_for_status()
            data = resp.json()
        atomic_write_text(cache_file, json.dumps(data, indent=2))

    results: list[dict] = []
    for hit in (data or {}).get("hits", []):
        vids = hit.get("videos", {})
        chosen = vids.get("medium") or vids.get("large") or vids.get("small")
        if not chosen or not chosen.get("url"):
            continue
        w, h = int(chosen.get("width") or 0), int(chosen.get("height") or 0)
        if orientation == "portrait" and w > h and not _passes_framed_landscape_rule(w, h) and h < 2160:
            continue
        if orientation == "landscape" and h > w:
            continue
        user = str(hit.get("user") or "Pixabay Contributor")
        results.append(
            {
                "source": "pixabay",
                "source_id": "pixabay",
                "id": str(hit.get("id")),
                "url": chosen["url"],
                "source_url": str(hit.get("pageURL") or chosen["url"]),
                "author": user,
                "license": "Pixabay Content License",
                "license_kind": "cc0",
                "license_url": "https://pixabay.com/service/license-summary/",
                "attribution_text": f"Video by {user} from Pixabay",
                "recommended_usage": recommended_usage_for_dims(w, h) if w > 0 and h > 0 else "fullscreen",
                "duration": float(hit.get("duration") or 0.0),
                "width": w,
                "height": h,
                "credit": f"Video by {user} from Pixabay",
                "title": f"pixabay_{hit.get('id')}",
            }
        )
    return results


def _search_wikimedia(query: str, per_page: int = 16, *, budget: _ApiRunBudget | None = None) -> list[dict]:
    """Query Wikimedia Commons API for Public Domain / CC0 / CC-BY HD video (strict license gate)."""
    if budget is not None:
        if not budget.wait_slot():
            return []
    else:
        time.sleep(1.0)
    params = {
        "action": "query",
        "generator": "search",
        "gsrsearch": f"filetype:video {query}",
        "gsrnamespace": "6",
        "gsrlimit": str(per_page),
        "prop": "videoinfo",
        "viprop": "url|size|mime|extmetadata",
        "format": "json",
    }
    headers = {"User-Agent": HONEST_USER_AGENT}
    with httpx.Client(timeout=25.0, headers=headers, follow_redirects=True) as client:
        resp = client.get(WIKIMEDIA_API_URL, params=params)
        if resp.status_code == 429:
            retry_after = min(10.0, float(resp.headers.get("Retry-After", "3")))
            time.sleep(retry_after)
            resp = client.get(WIKIMEDIA_API_URL, params=params)
        resp.raise_for_status()
        data = resp.json()

    results: list[dict] = []
    for pid, page in (data.get("query") or {}).get("pages", {}).items():
        vi = (page.get("videoinfo") or [{}])[0]
        w = int(vi.get("width") or 0)
        h = int(vi.get("height") or 0)
        dur = float(vi.get("duration") or 0.0)
        size_bytes = int(vi.get("size") or 0)
        url = (vi.get("url") or "").strip()
        meta = vi.get("extmetadata") or {}
        lic = ((meta.get("LicenseShortName") or {}).get("value") or "").strip()
        lic_url = str(((meta.get("LicenseUrl") or {}).get("value") or "")).strip()
        copyrighted_flag = str(((meta.get("Copyrighted") or {}).get("value") or "")).strip()
        meta_desc = re.sub(r"<[^>]+>", "", str(((meta.get("ImageDescription") or {}).get("value") or "")))
        artist = re.sub(r"<[^>]+>", "", ((meta.get("Artist") or {}).get("value") or "Wikimedia Commons")).strip()
        if copyrighted_flag.lower() == "true" and not lic:
            continue
        ok_lic, lkind, norm_lic = classify_open_license(lic, lic_url, meta_desc, source_id="wikimedia")
        if not ok_lic:
            continue
        if w < 1280 or dur < 1.5 or dur > 180.0 or size_bytes > 120 * 1024 * 1024 or not url:
            continue
        title = (page.get("title") or f"commons_{pid}").replace("File:", "").strip()
        desc_url = str(vi.get("descriptionurl") or url)
        credit = f"{title} by {artist} ({norm_lic}) | {desc_url}"
        results.append(
            {
                "source": "wikimedia",
                "source_id": "wikimedia",
                "id": str(pid),
                "url": url,
                "source_url": desc_url,
                "author": artist or "Wikimedia Commons",
                "license": norm_lic,
                "license_kind": lkind,
                "license_url": lic_url or "https://commons.wikimedia.org/wiki/Commons:Reusing_content_outside_Wikimedia",
                "attribution_text": credit,
                "recommended_usage": recommended_usage_for_dims(w, h),
                "duration": dur,
                "width": w,
                "height": h,
                "title": title,
                "credit": credit,
            }
        )
    results.sort(key=lambda r: (r["license_kind"] not in {"public_domain", "cc0"}, -r["width"]))
    return results


def _search_wikimedia_images(query: str, per_page: int = 5) -> list[dict]:
    """Search Wikimedia Commons bitmap images/infographics (CC0/PD/CC-BY, no key required)."""
    import time

    url = "https://commons.wikimedia.org/w/api.php"
    params = {
        "action": "query",
        "format": "json",
        "generator": "search",
        "gsrnamespace": 6,
        "gsrsearch": f"{query} filetype:bitmap",
        "gsrlimit": min(per_page, 8),
        "prop": "imageinfo",
        "iiprop": "url|size|mime|extmetadata",
        "iiurlwidth": 1280,
    }
    data = {}
    for attempt in range(3):
        resp = httpx.get(url, params=params, headers={"User-Agent": WIKIMEDIA_UA}, timeout=20.0)
        if resp.status_code == 429 and attempt < 2:
            time.sleep(1.5 * (attempt + 1))
            continue
        resp.raise_for_status()
        data = resp.json()
        break

    results: list[dict] = []
    pages = (data.get("query") or {}).get("pages") or {}
    for pid, page in pages.items():
        infos = page.get("imageinfo") or []
        if not infos:
            continue
        info = infos[0]
        mime = str(info.get("mime") or "").lower()
        if not mime.startswith("image/") or "svg" in mime or "tiff" in mime:
            continue
        img_url = info.get("thumburl") or info.get("url")
        if not img_url:
            continue
        meta = info.get("extmetadata") or {}
        lic = str(((meta.get("LicenseShortName") or {}).get("value") or "")).strip()
        lic_url = str(((meta.get("LicenseUrl") or {}).get("value") or "")).strip()
        copyrighted_flag = str(((meta.get("Copyrighted") or {}).get("value") or "")).strip()
        meta_desc = re.sub(r"<[^>]+>", "", str(((meta.get("ImageDescription") or {}).get("value") or "")))
        artist = re.sub(r"<[^>]+>", "", str(((meta.get("Artist") or {}).get("value") or ""))).strip() or "Wikimedia Commons"
        if copyrighted_flag.lower() == "true" and not lic:
            continue
        ok_lic, lkind, norm_lic = classify_open_license(lic, lic_url, meta_desc, source_id="wikimedia")
        if not ok_lic:
            continue
        w = int(info.get("width") or 0)
        h = int(info.get("height") or 0)
        if w > 0 and h > 0 and min(w, h) < 320:
            continue
        display_title = str(page.get("title") or f"Wikimedia Image {pid}").replace("File:", "").strip()
        desc_url = str(info.get("descriptionurl") or img_url)
        credit = f"{display_title} by {artist} ({norm_lic}) | {desc_url}"
        results.append(
            {
                "source": "wikimedia_image",
                "source_id": "wikimedia",
                "id": pid,
                "url": img_url,
                "source_url": desc_url,
                "author": artist,
                "license": norm_lic,
                "license_kind": lkind,
                "license_tier": "pd_cc0" if lkind in {"public_domain", "cc0"} else "royalty_free",
                "license_url": lic_url or "https://commons.wikimedia.org/wiki/Commons:Reusing_content_outside_Wikimedia",
                "attribution_text": credit,
                "media_kind": "image",
                "credit": credit,
                "title": f"wikimedia_img_{pid}",
            }
        )
    return results


def _search_openverse_images(query: str, per_page: int = 5, *, budget: _ApiRunBudget | None = None) -> list[dict]:
    """Search Openverse open-licensed images (accept ONLY PDM, CC0, CC-BY; zero NC/ND/SA)."""
    from .config import ALLOWED_DOWNLOAD_DOMAINS

    if budget is not None:
        if not budget.wait_slot():
            return []
    resp = httpx.get(
        "https://api.openverse.org/v1/images/",
        params={"q": query, "page_size": min(per_page, 8), "license": "pdm,cc0,by"},
        headers={"User-Agent": HONEST_USER_AGENT},
        timeout=20.0,
    )
    resp.raise_for_status()
    data = resp.json()
    results: list[dict] = []
    for item in data.get("results") or []:
        raw_url = str(item.get("url") or "")
        thumb_url = str(item.get("thumbnail") or "")
        host = (urlparse(raw_url).hostname or "").lower()
        chosen = raw_url if host in ALLOWED_DOWNLOAD_DOMAINS else thumb_url
        if not chosen:
            continue
        title = str(item.get("title") or item.get("id") or "openverse")
        creator = str(item.get("creator") or "Openverse Contributor")
        lic = str(item.get("license") or "")
        lic_url = str(item.get("license_url") or "")
        ok_lic, lkind, norm_lic = classify_open_license(lic, lic_url, str(item.get("attribution") or ""), source_id="openverse")
        if not ok_lic:
            continue
        w = int(item.get("width") or 0)
        h = int(item.get("height") or 0)
        source_url = str(item.get("foreign_landing_url") or chosen)
        attr_txt = str(item.get("attribution") or f"{title} by {creator} ({norm_lic}) | {source_url}")
        results.append(
            {
                "source": "openverse",
                "source_id": "openverse",
                "id": str(item.get("id") or len(results)),
                "url": chosen,
                "source_url": source_url,
                "author": creator,
                "license": norm_lic,
                "license_kind": lkind,
                "license_url": lic_url,
                "attribution_text": attr_txt,
                "recommended_usage": recommended_usage_for_dims(w, h),
                "width": w,
                "height": h,
                "media_kind": "image",
                "license_tier": "pd_cc0",
                "credit": attr_txt,
                "title": f"openverse_{str(item.get('id') or title)[:18]}",
            }
        )
    return results


def _search_internet_archive(query: str, per_page: int = 4, *, budget: _ApiRunBudget | None = None) -> list[dict]:
    """Search Internet Archive official API for Public Domain / CC0 / CC-BY moving image clips."""
    if budget is not None:
        if not budget.wait_slot():
            return []
    search_url = "https://archive.org/advancedsearch.php"
    q_expr = f"({query}) AND mediatype:(movies) AND (licenseurl:*publicdomain* OR licenseurl:*cc0* OR licenseurl:*by/*)"
    params = {
        "q": q_expr,
        "fl[]": ["identifier", "title", "creator", "licenseurl", "rights"],
        "rows": str(min(per_page, 6)),
        "page": "1",
        "output": "json",
    }
    with httpx.Client(timeout=20.0, headers={"User-Agent": HONEST_USER_AGENT}, follow_redirects=True) as client:
        resp = client.get(search_url, params=params)
        resp.raise_for_status()
        docs = ((resp.json().get("response") or {}).get("docs") or [])

    results: list[dict] = []
    for doc in docs:
        ident = str(doc.get("identifier") or "").strip()
        if not ident:
            continue
        if budget is not None and not budget.wait_slot():
            break
        try:
            with httpx.Client(timeout=15.0, headers={"User-Agent": HONEST_USER_AGENT}, follow_redirects=True) as client:
                m_resp = client.get(f"https://archive.org/metadata/{ident}")
                m_resp.raise_for_status()
                m_data = m_resp.json()
        except (OSError, ValueError, KeyError, json.JSONDecodeError):
            continue  # Archive.org item metadata fetch failed; skip item
        meta_obj = m_data.get("metadata") or {}
        lic_url = str(doc.get("licenseurl") or meta_obj.get("licenseurl") or "").strip()
        rights_txt = str(doc.get("rights") or meta_obj.get("rights") or "").strip()
        extra_txt = str(meta_obj.get("description") or "")
        ok_lic, lkind, norm_lic = classify_open_license(rights_txt, lic_url, extra_txt, source_id="archive_org")
        if not ok_lic:
            continue

        files = m_data.get("files") or []
        mp4s = [
            f for f in files
            if str(f.get("name") or "").lower().endswith(".mp4")
            and int(f.get("size") or 0) <= 120 * 1024 * 1024
        ]
        if not mp4s:
            continue
        chosen = mp4s[0]
        author = doc.get("creator") or meta_obj.get("creator") or "Internet Archive Contributor"
        if isinstance(author, list):
            author = ", ".join(str(a) for a in author[:2])
        author_str = str(author)
        w = int(chosen.get("width") or 0)
        h = int(chosen.get("height") or 0)
        details_url = f"https://archive.org/details/{ident}"
        title_str = str(doc.get("title") or meta_obj.get("title") or ident)
        attr_txt = f"{title_str} by {author_str} ({norm_lic}) | {details_url}"
        results.append(
            {
                "source": "archive_org",
                "source_id": "archive_org",
                "id": ident,
                "url": f"https://archive.org/download/{ident}/{chosen['name']}",
                "source_url": details_url,
                "author": author_str,
                "license": norm_lic,
                "license_kind": lkind,
                "license_url": lic_url or "https://archive.org/about/terms.php",
                "attribution_text": attr_txt,
                "risk": "archive_unverified",
                "recommended_usage": recommended_usage_for_dims(w, h),
                "duration": float(chosen.get("length") or 0.0),
                "width": w,
                "height": h,
                "media_kind": "video",
                "license_tier": "pd_cc0",
                "credit": attr_txt,
                "title": f"ia_{ident[:24]}",
            }
        )
    return results


def _search_nasa_media(query: str, per_page: int = 4, *, budget: _ApiRunBudget | None = None) -> list[dict]:
    """Search official NASA Image and Video Library API; enforce no third-party copyright & store NASA ID."""
    if budget is not None:
        if not budget.wait_slot():
            return []
    with httpx.Client(timeout=20.0, headers={"User-Agent": HONEST_USER_AGENT}, follow_redirects=True) as client:
        resp = client.get(
            "https://images-api.nasa.gov/search",
            params={"q": query, "media_type": "video", "page": "1"},
        )
        resp.raise_for_status()
        items = ((resp.json().get("collection") or {}).get("items") or [])[: min(per_page, 6)]

    results: list[dict] = []
    for it in items:
        data_list = it.get("data") or [{}]
        meta = data_list[0] if data_list else {}
        nasa_id = str(meta.get("nasa_id") or "").strip()
        href = str(it.get("href") or "").strip()
        if not nasa_id or not href:
            continue
        meta_blob = f"{meta.get('description', '')} {meta.get('secondary_creator', '')} {meta.get('copyright', '')}"
        ok_lic, lkind, norm_lic = classify_open_license("NASA Public Domain", "", meta_blob, source_id="nasa")
        if not ok_lic:
            continue
        if budget is not None and not budget.wait_slot():
            break
        try:
            with httpx.Client(timeout=15.0, headers={"User-Agent": HONEST_USER_AGENT}, follow_redirects=True) as client:
                a_resp = client.get(href)
                a_resp.raise_for_status()
                assets = a_resp.json()
        except (OSError, ValueError, KeyError, json.JSONDecodeError):
            continue  # Openverse audio detail fetch failed; skip track
        if not isinstance(assets, list):
            continue
        mp4s = [
            str(u) for u in assets
            if str(u).lower().endswith(".mp4")
            and ("~orig" in str(u).lower() or "~medium.mp4" in str(u).lower() or "~large.mp4" in str(u).lower())
        ]
        if not mp4s:
            mp4s = [str(u) for u in assets if str(u).lower().endswith(".mp4")]
        if not mp4s:
            continue
        mp4s.sort(key=lambda u: ("~orig" not in u.lower(), "~large" not in u.lower(), len(u)))
        chosen_url = mp4s[0].replace("http://", "https://")
        center = str(meta.get("center") or "NASA")
        results.append(
            {
                "source": "nasa",
                "source_id": "nasa",
                "nasa_id": nasa_id,
                "id": nasa_id,
                "url": chosen_url,
                "source_url": f"https://images.nasa.gov/details/{nasa_id}",
                "author": center,
                "license": norm_lic,
                "license_kind": lkind,
                "license_url": "https://www.nasa.gov/multimedia/guidelines/index.html",
                "attribution_text": f"NASA ({nasa_id})",
                "scope_notes": "no implication of NASA endorsement; insignia/logotype restricted (14 CFR 1221)",
                "duration": 0.0,
                "width": 0,
                "height": 0,
                "media_kind": "video",
                "license_tier": "pd_cc0",
                "credit": f"NASA ({nasa_id}) | no implication of NASA endorsement",
                "title": f"nasa_{nasa_id[:24]}",
            }
        )
    return results


def _search_giphy_gifs(query: str, api_key: str, per_page: int = 5) -> list[dict]:
    """Search GIPHY reaction/meme GIFs (uses MP4 renditions when available for clean timeline decode)."""
    resp = httpx.get(
        "https://api.giphy.com/v1/gifs/search",
        params={"api_key": api_key, "q": query, "limit": min(per_page, 8), "rating": "pg-13", "lang": "en"},
        timeout=20.0,
    )
    resp.raise_for_status()
    results: list[dict] = []
    for item in resp.json().get("data") or []:
        images = item.get("images") or {}
        orig = images.get("original") or {}
        mp4_url = orig.get("mp4") or (images.get("downsized_small") or {}).get("mp4")
        gif_url = orig.get("url")
        chosen = mp4_url or gif_url
        if not chosen:
            continue
        results.append(
            {
                "source": "giphy",
                "id": str(item.get("id") or ""),
                "url": chosen,
                "media_kind": "video" if mp4_url else "gif",
                "license_tier": "editorial_meme",
                "credit": f"GIPHY GIF {item.get('id', '')} (editorial_meme)",
                "title": f"giphy_{item.get('id', 'clip')}",
            }
        )
    return results


def _search_tenor_gifs(query: str, api_key: str, per_page: int = 5) -> list[dict]:
    """Search Tenor reaction/meme GIFs."""
    resp = httpx.get(
        "https://tenor.googleapis.com/v2/search",
        params={"key": api_key, "q": query, "limit": min(per_page, 8), "media_filter": "mp4,gif", "contentfilter": "medium"},
        timeout=20.0,
    )
    resp.raise_for_status()
    results: list[dict] = []
    for item in resp.json().get("results") or []:
        mf = item.get("media_formats") or {}
        mp4_url = (mf.get("mp4") or {}).get("url")
        gif_url = (mf.get("gif") or {}).get("url")
        chosen = mp4_url or gif_url
        if not chosen:
            continue
        results.append(
            {
                "source": "tenor",
                "id": str(item.get("id") or ""),
                "url": chosen,
                "media_kind": "video" if mp4_url else "gif",
                "license_tier": "editorial_meme",
                "credit": f"Tenor GIF {item.get('id', '')} (editorial_meme)",
                "title": f"tenor_{item.get('id', 'clip')}",
            }
        )
    return results


UNSPLASH_UTM_APP = "digital_supremacy_video_editor"
STOCK_CACHE_TTL_SEC = 24 * 3600


def _stock_search_cache_get(
    cfg: EditorConfig,
    provider: str,
    key_material: str,
    *,
    ttl_sec: int = STOCK_CACHE_TTL_SEC,
) -> Any | None:
    """Return cached JSON payload from `storage_root/stock_cache/<provider>` if younger than `ttl_sec`."""
    import hashlib

    cache_key = hashlib.sha256(key_material.encode("utf-8")).hexdigest()
    cache_file = cfg.storage_root / "stock_cache" / provider / f"{cache_key}.json"
    if not cache_file.is_file():
        return None
    try:
        if (time.time() - cache_file.stat().st_mtime) < ttl_sec:
            return json.loads(cache_file.read_text(encoding="utf-8"))
    except Exception:
        return None
    return None


def _stock_search_cache_set(cfg: EditorConfig, provider: str, key_material: str, payload: Any) -> None:
    """Persist JSON response cache cleanly for reuse across repeat queries."""
    import hashlib

    cache_key = hashlib.sha256(key_material.encode("utf-8")).hexdigest()
    cache_file = cfg.storage_root / "stock_cache" / provider / f"{cache_key}.json"
    atomic_write_text(cache_file, json.dumps(payload, indent=2))


def _trigger_unsplash_download(
    download_location: str,
    access_key: str,
    *,
    cfg: EditorConfig | None = None,
) -> bool:
    """Trigger Unsplash `links.download_location` endpoint required by API Production guidelines."""
    if not download_location or not access_key:
        return False
    cfg = cfg or load_config()
    try:
        safe_loc = validate_public_url(download_location)
    except ValueError:
        return False
    from .config import build_https_ssl_context

    try:
        with httpx.Client(timeout=15.0, verify=build_https_ssl_context(), follow_redirects=True) as client:
            resp = client.get(
                safe_loc,
                headers={
                    "Authorization": f"Client-ID {access_key}",
                    "Accept-Version": "v1",
                    "User-Agent": HONEST_USER_AGENT,
                },
            )
            return resp.status_code < 400
    except Exception:
        return False


def _search_unsplash_photos(
    query: str,
    orientation: str,
    access_key: str,
    *,
    per_page: int = 5,
    budget: _ApiRunBudget | None = None,
    cfg: EditorConfig | None = None,
) -> list[dict]:
    """
    Search official Unsplash API (`api.unsplash.com/search/photos`) with 24h response caching.
    Excludes Unsplash+ premium items and attaches hotlink URLs, download_location, and
    photographer referral attribution required by Unsplash API guidelines.
    """
    if not access_key:
        return []
    cfg = cfg or load_config()
    ori = "portrait" if orientation == "portrait" else ("landscape" if orientation == "landscape" else "squarish")
    cache_key = f"{query.lower()}|{ori}|{min(per_page, 8)}"
    data = _stock_search_cache_get(cfg, "unsplash", cache_key)
    if data is None:
        if budget is not None and not budget.wait_slot():
            return []
        ok_slot, _ = _reserve_unsplash_hour_slot(cfg)
        if not ok_slot:
            raise RuntimeError(f"Unsplash hourly cap exceeded ({UNSPLASH_HOURLY_CAP}/hour).")
        from .config import build_https_ssl_context

        with httpx.Client(timeout=20.0, verify=build_https_ssl_context(), follow_redirects=True) as client:
            resp = client.get(
                "https://api.unsplash.com/search/photos",
                params={"query": query, "per_page": min(per_page, 8), "orientation": ori, "content_filter": "high"},
                headers={
                    "Authorization": f"Client-ID {access_key}",
                    "Accept-Version": "v1",
                    "User-Agent": HONEST_USER_AGENT,
                },
            )
            resp.raise_for_status()
            data = resp.json()
        _stock_search_cache_set(cfg, "unsplash", cache_key, data)

    results: list[dict] = []
    for item in (data or {}).get("results") or []:
        if item.get("premium") is True:
            continue
        w = int(item.get("width") or 0)
        h = int(item.get("height") or 0)
        if w < 1080 or (ori == "portrait" and h <= w):
            continue
        urls = item.get("urls") or {}
        hotlink_url = str(urls.get("full") or urls.get("regular") or urls.get("raw") or "").strip()
        if not hotlink_url or "plus.unsplash.com" in hotlink_url.lower():
            continue
        links = item.get("links") or {}
        dl_loc = str(links.get("download_location") or "").strip()
        user = item.get("user") or {}
        photographer = str(user.get("name") or "Unsplash Photographer").strip()
        username = str(user.get("username") or "").strip()
        photo_html = str(links.get("html") or f"https://unsplash.com/photos/{item.get('id', '')}").strip()
        sep = "&" if "?" in photo_html else "?"
        photo_ref_url = f"{photo_html}{sep}utm_source={UNSPLASH_UTM_APP}&utm_medium=referral"
        author_url = (
            f"https://unsplash.com/@{username}?utm_source={UNSPLASH_UTM_APP}&utm_medium=referral"
            if username
            else f"https://unsplash.com/?utm_source={UNSPLASH_UTM_APP}&utm_medium=referral"
        )
        attr_txt = f"Photo by {photographer} on Unsplash ({author_url})"
        pid = str(item.get("id") or len(results))
        results.append(
            {
                "source": "unsplash",
                "source_id": "unsplash",
                "id": pid,
                "url": hotlink_url,
                "hotlink_url": str(urls.get("raw") or hotlink_url),
                "download_location": dl_loc,
                "source_url": photo_ref_url,
                "author": photographer,
                "license": "Unsplash License",
                "license_kind": "royalty_free",
                "license_url": "https://unsplash.com/license",
                "attribution_text": attr_txt,
                "scope_notes": f"requires_parallax_25d=true; hotlink_url={hotlink_url}; utm_source={UNSPLASH_UTM_APP}",
                "recommended_usage": "parallax_25d",
                "width": w,
                "height": h,
                "media_kind": "image",
                "license_tier": "royalty_free",
                "credit": attr_txt,
                "title": f"unsplash_{pid[:20]}",
            }
        )
    return results


def _search_picsum_photos(
    query: str,
    orientation: str = "portrait",
    *,
    per_page: int = 5,
    budget: _ApiRunBudget | None = None,
    cfg: EditorConfig | None = None,
) -> list[dict]:
    """
    Fetch curated stock images from Lorem Picsum (`https://picsum.photos/v2/list`, 24h cached).
    Note: Picsum /v2/list does not filter by topic keyword; returns curated sized photographs.
    """
    cfg = cfg or load_config()
    data = _stock_search_cache_get(cfg, "picsum", "v2_list_p1_30")
    if data is None:
        if budget is not None and not budget.wait_slot():
            return []
        from .config import build_https_ssl_context

        with httpx.Client(timeout=20.0, verify=build_https_ssl_context(), follow_redirects=True) as client:
            resp = client.get(
                "https://picsum.photos/v2/list",
                params={"page": 1, "limit": 30},
                headers={"User-Agent": HONEST_USER_AGENT},
            )
            resp.raise_for_status()
            data = resp.json()
        _stock_search_cache_set(cfg, "picsum", "v2_list_p1_30", data)

    target_w, target_h = (1080, 1920) if orientation == "portrait" else (1920, 1080)
    results: list[dict] = []
    for item in (data or [])[: max(1, min(per_page, 8))]:
        pid = str(item.get("id") or "").strip()
        if not pid:
            continue
        author = str(item.get("author") or "Picsum Photographer").strip()
        src_url = str(item.get("url") or f"https://picsum.photos/id/{pid}/info").strip()
        dl_url = f"https://picsum.photos/id/{pid}/{target_w}/{target_h}.jpg"
        attr_txt = f"Photo by {author} via Picsum ({src_url})"
        results.append(
            {
                "source": "picsum",
                "source_id": "picsum",
                "id": pid,
                "url": dl_url,
                "source_url": src_url,
                "author": author,
                "license": "Unsplash License (via Picsum)",
                "license_kind": "royalty_free",
                "license_url": "https://picsum.photos/",
                "attribution_text": attr_txt,
                "scope_notes": f"picsum_query_unsearched={query[:40]}",
                "recommended_usage": recommended_usage_for_dims(target_w, target_h),
                "width": target_w,
                "height": target_h,
                "media_kind": "image",
                "license_tier": "royalty_free",
                "credit": attr_txt,
                "title": f"picsum_{pid}",
            }
        )
    return results


def _search_imgflip_memes(
    query: str,
    api_key: str = "",
    *,
    per_page: int = 5,
    budget: _ApiRunBudget | None = None,
    cfg: EditorConfig | None = None,
) -> list[dict]:
    """
    Search Imgflip free meme template catalog (`GET https://api.imgflip.com/get_memes`, 24h cached).
    Tagged `editorial_meme` + `risk=third_party_meme_unverified` for editorial/meme beats only.
    """
    cfg = cfg or load_config()
    data = _stock_search_cache_get(cfg, "imgflip", "get_memes_catalog")
    if data is None:
        if budget is not None and not budget.wait_slot():
            return []
        from .config import build_https_ssl_context

        headers = {"User-Agent": HONEST_USER_AGENT}
        if api_key:
            headers["Authorization"] = f"Bearer {api_key}"
        with httpx.Client(timeout=20.0, verify=build_https_ssl_context(), follow_redirects=True) as client:
            resp = client.get("https://api.imgflip.com/get_memes", headers=headers)
            resp.raise_for_status()
            data = resp.json()
        if data.get("success"):
            _stock_search_cache_set(cfg, "imgflip", "get_memes_catalog", data)

    memes = ((data or {}).get("data") or {}).get("memes") or []
    q_tokens = {tok for tok in re.findall(r"[a-z0-9]+", query.lower()) if len(tok) >= 3}
    scored: list[tuple[int, dict]] = []
    for m in memes:
        name = str(m.get("name") or "")
        m_tokens = set(re.findall(r"[a-z0-9]+", name.lower()))
        overlap = len(q_tokens & m_tokens) if q_tokens else 1
        if overlap > 0:
            scored.append((overlap, m))
    scored.sort(key=lambda pair: (-pair[0], -int(pair[1].get("captions") or 0)))

    results: list[dict] = []
    for _score, item in scored[: max(1, min(per_page, 8))]:
        url = str(item.get("url") or "").strip()
        if not url:
            continue
        mid = str(item.get("id") or "")
        name = str(item.get("name") or f"imgflip_{mid}")
        w = int(item.get("width") or 0)
        h = int(item.get("height") or 0)
        attr_txt = f"Imgflip template '{name}' (editorial_meme)"
        results.append(
            {
                "source": "imgflip",
                "source_id": "imgflip",
                "id": mid,
                "url": url,
                "source_url": url,
                "author": "Imgflip Template",
                "license": "imgflip_meme_template",
                "license_url": "https://imgflip.com/terms",
                "attribution_text": attr_txt,
                "risk": "third_party_meme_unverified",
                "recommended_usage": "pip",
                "width": w,
                "height": h,
                "media_kind": "image",
                "license_tier": "editorial_meme",
                "credit": attr_txt,
                "title": f"imgflip_{mid or 'meme'}",
            }
        )
    return results


def _validate_public_http_url(url: str) -> str:
    """Validate public http/https URL against SSRF without restricting editorial screenshot domains."""
    from .net_safety import validate_public_url as _validate_url

    return _validate_url(url, allow_http=True)


def _find_headless_browser() -> Path | None:
    """Locate local Microsoft Edge or Google Chrome executable for crisp webpage screenshots."""
    from .config import find_binary

    candidates = [
        Path(r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe"),
        Path(r"C:\Program Files\Microsoft\Edge\Application\msedge.exe"),
        Path(r"C:\Program Files\Google\Chrome\Application\chrome.exe"),
        Path(r"C:\Program Files (x86)\Google\Chrome\Application\chrome.exe"),
    ]
    for p in candidates:
        if p.is_file():
            return p
    return find_binary("msedge") or find_binary("chrome") or find_binary("google-chrome")


def capture_url_screenshot(
    url: str,
    project_dir: Path,
    manifest: ProjectManifest,
    cfg: EditorConfig,
    *,
    label: str = "",
    width: int = 1080,
    height: int = 1350,
) -> MediaItem:
    """Capture a crisp webpage/tweet/article screenshot via local headless Edge/Chrome (zero API keys)."""
    from .motion_analyzer import audit_broll_video

    safe_url = _validate_public_http_url(url)
    browser = _find_headless_browser()
    if not browser:
        raise RuntimeError("No local msedge.exe or chrome.exe binary found for URL screenshot capture.")

    stock_dir = project_dir / "01_input" / "broll_stock"
    stock_dir.mkdir(parents=True, exist_ok=True)
    cid = next_clip_id(manifest.items, "broll_stock")
    dest = stock_dir / f"{cid}.png"
    tmp = dest.with_name(f"{dest.stem}.tmp.png")
    profile_dir = project_dir / "temp" / f"browser_{cid}"
    profile_dir.mkdir(parents=True, exist_ok=True)

    cmd = [
        str(browser),
        "--headless=new",
        "--disable-gpu",
        "--hide-scrollbars",
        "--no-first-run",
        "--no-default-browser-check",
        f"--user-data-dir={profile_dir}",
        f"--window-size={width},{height}",
        f"--screenshot={tmp}",
        safe_url,
    ]
    res = run_subprocess(cmd, timeout_sec=40, cfg=cfg)
    shutil.rmtree(profile_dir, ignore_errors=True)
    if res.returncode != 0 or not tmp.exists() or tmp.stat().st_size < 4096:
        tmp.unlink(missing_ok=True)
        raise RuntimeError(f"Headless screenshot failed for {safe_url}: {res.stderr[-200:]}")

    os.replace(tmp, dest)
    orig_label = label or f"screenshot_{cid}.png"
    item = MediaItem(
        clip_id=cid,
        orig_filename=orig_label,
        relative_path=f"01_input/broll_stock/{cid}.png",
        category="broll_stock",
        media_kind="image",
        license_tier="editorial_meme",
        source="webpage_screenshot",
        source_id="webpage_screenshot",
        source_url=safe_url,
        license="editorial_screenshot",
        watermark_free=True,
        sha256=sha256_file(dest),
    )
    probe_media_item(item, project_dir, cfg)
    build_contact_sheet(item, project_dir, cfg)
    audit_broll_video(item, project_dir, cfg, build_proxy=False)
    manifest.items.append(item)

    attr_path = project_dir / "02_index" / "attributions.txt"
    attr_path.parent.mkdir(parents=True, exist_ok=True)
    with attr_path.open("a", encoding="utf-8") as afh:
        afh.write(f"{cid}: Screenshot ({safe_url}) [editorial_meme]\n")
    return item


def render_quote_screenshot(
    title: str,
    body: str,
    source_handle: str,
    project_dir: Path,
    manifest: ProjectManifest,
    cfg: EditorConfig,
    *,
    theme: str = "dark",
) -> MediaItem:
    """Render a compact, auto-fit glassmorphic translucent social pill PNG (zero cropped margins or dead void)."""
    import textwrap
    from PIL import Image, ImageDraw, ImageFont
    from .motion_analyzer import audit_broll_video

    font_title = font_body = font_meta = None
    for cand in (r"C:\Windows\Fonts\segoeuib.ttf", r"C:\Windows\Fonts\arialbd.ttf"):
        if Path(cand).exists():
            font_title = ImageFont.truetype(cand, 30)
            font_meta = ImageFont.truetype(cand, 22)
            break
    for cand in (r"C:\Windows\Fonts\segoeui.ttf", r"C:\Windows\Fonts\arial.ttf"):
        if Path(cand).exists():
            font_body = ImageFont.truetype(cand, 28)
            break
    font_title = font_title or ImageFont.load_default()
    font_body = font_body or ImageFont.load_default()
    font_meta = font_meta or ImageFont.load_default()

    wrapped = textwrap.wrap(body.strip(), width=38)[:4] or [""]
    w = 740
    h = max(168, 108 + len(wrapped) * 38 + 26)
    bg = (14, 19, 31, 228) if theme == "dark" else (250, 251, 254, 238)
    fg = (244, 247, 252, 255) if theme == "dark" else (18, 22, 30, 255)
    border = (96, 120, 160, 120) if theme == "dark" else (190, 200, 218, 180)
    accent = (0, 229, 255, 255)

    img = Image.new("RGBA", (w, h), (0, 0, 0, 0))
    draw = ImageDraw.Draw(img)
    draw.rounded_rectangle([4, 4, w - 4, h - 4], radius=28, fill=bg, outline=border, width=2)

    # Compact verified badge pill + handle + title header
    draw.ellipse([28, 26, 68, 66], fill=accent)
    draw.text((84, 26), source_handle or "@verified_source", font=font_meta, fill=accent)
    if title:
        draw.text((84, 52), title[:48], font=font_title, fill=fg)

    y_cursor = 98 if title else 78
    for line in wrapped:
        draw.text((32, y_cursor), line, font=font_body, fill=fg)
        y_cursor += 38

    stock_dir = project_dir / "01_input" / "broll_stock"
    stock_dir.mkdir(parents=True, exist_ok=True)
    cid = next_clip_id(manifest.items, "broll_stock")
    dest = stock_dir / f"{cid}.png"
    tmp = dest.with_name(f"{dest.stem}.tmp.png")
    img.save(str(tmp), format="PNG")
    os.replace(tmp, dest)

    item = MediaItem(
        clip_id=cid,
        orig_filename=f"quote_{cid}.png",
        relative_path=f"01_input/broll_stock/{cid}.png",
        category="broll_stock",
        media_kind="image",
        license_tier="user_owned",
        source="generated",
        source_id="generated",
        license="original_generated",
        license_kind="public_domain",
        watermark_free=True,
        sha256=sha256_file(dest),
    )
    probe_media_item(item, project_dir, cfg)
    build_contact_sheet(item, project_dir, cfg)
    audit_broll_video(item, project_dir, cfg, build_proxy=False)
    manifest.items.append(item)
    return item


def _infer_image_or_media_ext(url: str, content_type: str, sample_bytes: bytes, default_ext: str = ".mp4") -> str:
    """Detect real extension from magic bytes, Content-Type, or URL suffix."""
    if sample_bytes.startswith(b"\x89PNG\r\n\x1a\n"):
        return ".png"
    if sample_bytes.startswith(b"\xff\xd8\xff"):
        return ".jpg"
    if sample_bytes.startswith((b"GIF87a", b"GIF89a")):
        return ".gif"
    if sample_bytes[:4] == b"RIFF" and b"WEBP" in sample_bytes[:16]:
        return ".webp"
    ct = content_type.lower()
    if "png" in ct:
        return ".png"
    if "jpeg" in ct or "jpg" in ct:
        return ".jpg"
    if "gif" in ct:
        return ".gif"
    if "webp" in ct:
        return ".webp"
    if "webm" in ct:
        return ".webm"
    suf = Path(url.split("?", 1)[0]).suffix.lower()
    if suf in {".mp4", ".webm", ".ogv", ".mov", ".gif", ".png", ".jpg", ".jpeg", ".webp"}:
        return suf
    return default_ext


def _search_wikimedia_gifs(query: str, per_page: int = 5) -> list[dict]:
    """Search Wikimedia Commons animated GIFs cleanly with zero API keys."""
    import time

    url = "https://commons.wikimedia.org/w/api.php"
    params = {
        "action": "query",
        "format": "json",
        "generator": "search",
        "gsrnamespace": 6,
        "gsrsearch": f"{query} gif",
        "gsrlimit": min(per_page, 8),
        "prop": "imageinfo",
        "iiprop": "url|size|mime|extmetadata",
    }
    data = {}
    for attempt in range(3):
        resp = httpx.get(url, params=params, headers={"User-Agent": WIKIMEDIA_UA}, timeout=20.0)
        if resp.status_code == 429 and attempt < 2:
            time.sleep(1.5 * (attempt + 1))
            continue
        resp.raise_for_status()
        data = resp.json()
        break

    results: list[dict] = []
    pages = (data.get("query") or {}).get("pages") or {}
    for pid, page in pages.items():
        infos = page.get("imageinfo") or []
        if not infos:
            continue
        info = infos[0]
        if str(info.get("mime") or "").lower() != "image/gif":
            continue
        gif_url = info.get("url")
        if not gif_url:
            continue
        meta = info.get("extmetadata") or {}
        lic = str(((meta.get("LicenseShortName") or {}).get("value") or "")).strip()
        lic_url = str(((meta.get("LicenseUrl") or {}).get("value") or "")).strip()
        copyrighted_flag = str(((meta.get("Copyrighted") or {}).get("value") or "")).strip()
        meta_desc = re.sub(r"<[^>]+>", "", str(((meta.get("ImageDescription") or {}).get("value") or "")))
        artist = re.sub(r"<[^>]+>", "", str(((meta.get("Artist") or {}).get("value") or ""))).strip() or "Wikimedia Commons"
        if copyrighted_flag.lower() == "true" and not lic:
            continue
        ok_lic, lkind, norm_lic = classify_open_license(lic, lic_url, meta_desc, source_id="wikimedia")
        if not ok_lic:
            continue
        display_title = str(page.get("title") or f"Wikimedia GIF {pid}").replace("File:", "").strip()
        desc_url = str(info.get("descriptionurl") or gif_url)
        credit = f"{display_title} by {artist} ({norm_lic}) | {desc_url}"
        results.append(
            {
                "source": "wikimedia_gif",
                "source_id": "wikimedia",
                "id": pid,
                "url": gif_url,
                "source_url": desc_url,
                "author": artist,
                "license": norm_lic,
                "license_kind": lkind,
                "license_tier": "pd_cc0" if lkind in {"public_domain", "cc0"} else "royalty_free",
                "license_url": lic_url or "https://commons.wikimedia.org/wiki/Commons:Reusing_content_outside_Wikimedia",
                "attribution_text": credit,
                "media_kind": "gif",
                "credit": credit,
                "title": f"wikimedia_gif_{pid}.gif",
            }
        )
    return results


def fetch_stock_broll(
    queries: list[str],
    orientation: str,
    project_dir: Path,
    manifest: ProjectManifest,
    cfg: EditorConfig,
    max_per_query: int = 2,
    *,
    include_wikimedia: bool = True,
    include_openverse: bool = True,
    include_internet_archive: bool = True,
    include_nasa: bool = True,
    include_unsplash: bool = True,
    include_picsum: bool = False,
    include_imgflip: bool = False,
    media_kinds: tuple[str, ...] | list[str] = ("video", "image", "gif"),
    min_video_motion: float = 0.0,
    client_slug: str | None = None,
    target_format: FormatType = "format_1_shorts",
) -> tuple[list[MediaItem], list[str]]:
    """Fetch B-roll videos, checking client_library BEFORE any external stock API; runs per-frame audit & proxy generation."""
    from .client_library import resolve_project_client_slug, stage_client_library_matches_to_project
    from .motion_analyzer import audit_broll_video

    eff_format = _normalize_format_type(target_format)
    is_longform = eff_format in LONGFORM_FORMATS

    added: list[MediaItem] = []
    notes: list[str] = []
    eff_client = client_slug or resolve_project_client_slug(project_dir, cfg)
    if eff_client:
        cl_added, cl_notes = stage_client_library_matches_to_project(
            queries, eff_client, project_dir, manifest, cfg, orientation=orientation, limit_per_query=max_per_query
        )
        added.extend(cl_added)
        notes.extend(cl_notes)

    want_kinds = set(media_kinds)
    sources_reg = load_broll_sources(cfg)
    coverr_enabled = bool(sources_reg.get("coverr", {}).get("enabled") and cfg.coverr_api_key)

    has_any_source = (
        include_wikimedia
        or include_openverse
        or include_internet_archive
        or include_nasa
        or (include_picsum and bool(sources_reg.get("picsum", {}).get("enabled")))
        or (include_unsplash and bool(cfg.unsplash_access_key))
        or (include_imgflip and bool(cfg.imgflip_api_key) and not is_longform)
        or coverr_enabled
        or cfg.pexels_api_key
        or cfg.pixabay_api_key
        or (cfg.giphy_api_key and not is_longform)
        or (cfg.tenor_api_key and not is_longform)
    )
    if not has_any_source:
        return added, notes + [
            "Stock/meme APIs disabled. Continuing with local/Drive/client B-roll."
        ]

    stock_dir = project_dir / "01_input" / "broll_stock"
    stock_dir.mkdir(parents=True, exist_ok=True)
    attr_path = project_dir / "02_index" / "attributions.txt"
    budget = _ApiRunBudget()

    for query in queries:
        if budget.downloads >= budget.max_downloads or budget.metadata_fetches >= budget.max_metadata:
            notes.append("API fetch run cap reached (max 30 metadata / 10 downloads per run).")
            break
        candidates: list[dict] = []
        if "video" in want_kinds:
            if coverr_enabled:
                try:
                    candidates.extend(_search_coverr(query, orientation, cfg.coverr_api_key, cfg=cfg))
                except Exception as exc:
                    notes.append(f"Coverr query '{query}' skipped: {redact_secrets(str(exc), cfg)}")
            if include_wikimedia:
                try:
                    candidates.extend(_search_wikimedia(query, budget=budget))
                except Exception as exc:
                    notes.append(f"Wikimedia video query '{query}' skipped: {redact_secrets(str(exc), cfg)}")
            if cfg.pexels_api_key:
                try:
                    candidates.extend(_search_pexels(query, orientation, cfg.pexels_api_key))
                except Exception as exc:
                    notes.append(f"Pexels query '{query}' skipped: {redact_secrets(str(exc), cfg)}")
            if cfg.pixabay_api_key:
                try:
                    candidates.extend(_search_pixabay(query, orientation, cfg.pixabay_api_key, cfg=cfg))
                except Exception as exc:
                    notes.append(f"Pixabay query '{query}' skipped: {redact_secrets(str(exc), cfg)}")
            if include_internet_archive:
                try:
                    candidates.extend(_search_internet_archive(query, budget=budget))
                except Exception as exc:
                    notes.append(f"Internet Archive query '{query}' skipped: {redact_secrets(str(exc), cfg)}")
            if include_nasa:
                try:
                    candidates.extend(_search_nasa_media(query, budget=budget))
                except Exception as exc:
                    notes.append(f"NASA query '{query}' skipped: {redact_secrets(str(exc), cfg)}")

        if "gif" in want_kinds:
            if include_wikimedia:
                try:
                    candidates.extend(_search_wikimedia_gifs(query))
                except Exception as exc:
                    notes.append(f"Wikimedia GIF query '{query}' skipped: {redact_secrets(str(exc), cfg)}")
            if cfg.giphy_api_key and (not is_longform or not getattr(cfg, "enforce_license_gate", False)):
                try:
                    candidates.extend(_search_giphy_gifs(query, cfg.giphy_api_key))
                except Exception as exc:
                    notes.append(f"GIPHY query '{query}' skipped: {redact_secrets(str(exc), cfg)}")
            if cfg.tenor_api_key and (not is_longform or not getattr(cfg, "enforce_license_gate", False)):
                try:
                    candidates.extend(_search_tenor_gifs(query, cfg.tenor_api_key))
                except Exception as exc:
                    notes.append(f"Tenor query '{query}' skipped: {redact_secrets(str(exc), cfg)}")

        if "image" in want_kinds:
            if include_unsplash and cfg.unsplash_access_key:
                try:
                    candidates.extend(_search_unsplash_photos(query, orientation, cfg.unsplash_access_key, budget=budget, cfg=cfg))
                except Exception as exc:
                    notes.append(f"Unsplash query '{query}' skipped: {redact_secrets(str(exc), cfg)}")
            if include_openverse:
                try:
                    candidates.extend(_search_openverse_images(query, budget=budget))
                except Exception as exc:
                    notes.append(f"Openverse query '{query}' skipped: {redact_secrets(str(exc), cfg)}")
            if include_wikimedia:
                try:
                    candidates.extend(_search_wikimedia_images(query))
                except Exception as exc:
                    notes.append(f"Wikimedia image query '{query}' skipped: {redact_secrets(str(exc), cfg)}")
            if include_imgflip and cfg.imgflip_api_key and (not is_longform or not getattr(cfg, "enforce_license_gate", False)):
                try:
                    candidates.extend(_search_imgflip_memes(query, cfg.imgflip_api_key, budget=budget, cfg=cfg))
                except Exception as exc:
                    notes.append(f"Imgflip query '{query}' skipped: {redact_secrets(str(exc), cfg)}")
            if include_picsum and bool(sources_reg.get("picsum", {}).get("enabled")):
                try:
                    candidates.extend(_search_picsum_photos(query, orientation, budget=budget, cfg=cfg))
                except Exception as exc:
                    notes.append(f"Picsum query '{query}' skipped: {redact_secrets(str(exc), cfg)}")

        # Sort candidates: metadata relevance first (when enabled), then portrait, then higher resolution
        if getattr(cfg, "p0_broll_relevance", True) and candidates:
            from .hybrid_search import hybrid_rank_candidates

            docs = [
                {
                    "id": str(ci),
                    "text": " ".join(
                        [
                            str(c.get("title") or ""),
                            " ".join(str(t) for t in (c.get("tags") or [])),
                            str(c.get("description") or ""),
                            str(c.get("source") or ""),
                        ]
                    ).strip(),
                }
                for ci, c in enumerate(candidates)
            ]
            ranked = hybrid_rank_candidates(query, docs)
            rel_by_idx = {int(r["id"]): float(r.get("rrf_score", 0.0)) for r in ranked}
            candidates = [
                cand
                for _ci, cand in sorted(
                    enumerate(candidates),
                    key=lambda pair: (
                        -round(rel_by_idx.get(pair[0], 0.0), 5),
                        0 if pair[1].get("watermark_free", True) is not False else 1,
                        0 if int(pair[1].get("height") or 0) > int(pair[1].get("width") or 0) else 1,
                        -int(pair[1].get("height") or 0),
                    ),
                )
            ]
        else:
            candidates.sort(
                key=lambda c: (
                    0 if c.get("watermark_free", True) is not False else 1,
                    0 if int(c.get("height") or 0) > int(c.get("width") or 0) else 1,
                    -int(c.get("height") or 0),
                )
            )
        downloaded = 0
        existing_names = {it.orig_filename for it in manifest.items}
        for cand in candidates:
            if downloaded >= max_per_query or budget.downloads >= budget.max_downloads:
                break
            ok_fmt, _fmt_reason = enforce_copyright_free(
                eff_format,
                str(cand.get("license") or ""),
                source=str(cand.get("source_id") or cand.get("source") or ""),
                license_text=f"{cand.get('license_kind', '')} {cand.get('risk', '')}",
                license_tier=str(cand.get("license_tier") or ""),
                cfg=cfg,
            )
            if not ok_fmt:
                continue
            cw, ch = int(cand.get("width") or 0), int(cand.get("height") or 0)
            # Low-res (<1080p) allowed ONLY as overlay_texture/pip; portrait/framed_landscape preferred
            is_open_archive = cand.get("source") in {
                "archive_org",
                "nasa",
                "wikimedia",
                "openverse",
                "coverr",
                "pixabay",
                "unsplash",
                "picsum",
                "imgflip",
                "giphy",
                "tenor",
            }
            if cw > 0 and ch > 0 and not is_open_archive and not _passes_portrait_crop_rule(cw, ch, orientation):
                continue
            if cw > 0 and ch > 0 and is_open_archive and orientation == "portrait" and ch < cw and not _passes_framed_landscape_rule(cw, ch) and ch < 2160 and ch >= 1080:
                continue
            try:
                safe_url = validate_public_url(cand["url"])
            except ValueError:
                continue  # Reject non-public candidate URL

            cand_kind = str(cand.get("media_kind") or "video")
            license_tier = str(cand.get("license_tier") or ("pd_cc0" if "wikimedia" in cand["source"] or cand["source"] in {"openverse", "archive_org", "nasa"} else "royalty_free"))
            orig_label = cand.get("title") or f"{cand['source']}_{cand['id']}_{query.replace(' ', '_')[:24]}"
            if orig_label in existing_names:
                continue
            if not budget.wait_slot(is_download=True):
                notes.append("API download run cap (10 downloads) reached.")
                break

            cid = next_clip_id(manifest.items, "broll_stock")
            guess_ext = Path(safe_url.split("?", 1)[0]).suffix.lower() or (".png" if cand_kind == "image" else ".mp4")
            raw_dl = project_dir / "temp" / f"{cid}_dl{guess_ext}"
            raw_dl.parent.mkdir(parents=True, exist_ok=True)
            headers = {"User-Agent": HONEST_USER_AGENT}
            tmp: Path | None = None
            try:
                first_chunk = b""
                content_type = ""
                with httpx.Client(timeout=60.0, headers=headers, follow_redirects=True) as client:
                    with client.stream("GET", safe_url) as stream:
                        stream.raise_for_status()
                        content_type = stream.headers.get("content-type", "")
                        total = 0
                        with raw_dl.open("wb") as fh:
                            for chunk in stream.iter_bytes(65536):
                                if not first_chunk:
                                    first_chunk = chunk[:32]
                                total += len(chunk)
                                if total > 150 * 1024 * 1024:
                                    raise ValueError("Stock clip exceeded 150 MB safety cap.")
                                fh.write(chunk)

                real_ext = _infer_image_or_media_ext(safe_url, content_type, first_chunk, default_ext=guess_ext)
                is_image_or_gif = real_ext in {".png", ".jpg", ".jpeg", ".webp", ".gif"}
                dest_ext = real_ext if is_image_or_gif else ".mp4"
                dest = stock_dir / f"{cid}{dest_ext}"
                tmp = dest.with_name(f"{dest.stem}.tmp{dest_ext}")

                if not is_image_or_gif and real_ext != ".mp4" and cfg.ffmpeg_bin:
                    conv = run_subprocess(
                        [
                            str(cfg.ffmpeg_bin),
                            "-y",
                            "-i",
                            str(raw_dl),
                            "-an",
                            "-c:v",
                            "libx264",
                            "-preset",
                            "veryfast",
                            "-crf",
                            "19",
                            "-pix_fmt",
                            "yuv420p",
                            "-t",
                            "45",
                            str(tmp),
                        ],
                        timeout_sec=180,
                        cfg=cfg,
                    )
                    raw_dl.unlink(missing_ok=True)
                    if conv.returncode != 0:
                        raise RuntimeError(f"FFmpeg convert failed: {conv.stderr[-200:]}")
                else:
                    shutil.move(str(raw_dl), str(tmp))

                os.replace(tmp, dest)
                actual_kind = "gif" if dest_ext == ".gif" else ("image" if dest_ext in {".png", ".jpg", ".jpeg", ".webp"} else "video")
                item = MediaItem(
                    clip_id=cid,
                    orig_filename=orig_label,
                    relative_path=f"01_input/broll_stock/{cid}{dest_ext}",
                    category="broll_stock",
                    media_kind=actual_kind,
                    license_tier=license_tier,
                    sha256=sha256_file(dest),
                    source=str(cand.get("source") or ""),
                    source_id=str(cand.get("source_id") or cand.get("source") or ""),
                    source_url=str(cand.get("source_url") or safe_url),
                    author=str(cand.get("author") or ""),
                    license=str(cand.get("license") or license_tier),
                    license_kind=str(cand.get("license_kind") or ""),
                    license_url=str(cand.get("license_url") or ""),
                    attribution_text=str(cand.get("attribution_text") or cand.get("credit") or ""),
                    scope_notes=str(cand.get("scope_notes") or ""),
                    risk=str(cand.get("risk") or ""),
                    nasa_id=str(cand.get("nasa_id") or ""),
                    watermark_free=True,
                    downloaded_on=dt.datetime.now(dt.timezone.utc).strftime("%Y-%m-%d"),
                    downloaded_at=_now_iso(),
                )
                probe_media_item(item, project_dir, cfg)
                if cand.get("source") == "unsplash":
                    if item.width < 1080 or (orientation == "portrait" and item.height <= item.width):
                        dest.unlink(missing_ok=True)
                        notes.append(
                            f"Skipped Unsplash non-portrait/small image '{orig_label}' ({item.width}x{item.height})."
                        )
                        continue
                    if getattr(cfg, "enforce_license_gate", False):
                        from .broll_sourcing import inspect_unsplash_clearance

                        inspect_unsplash_clearance(dest, item, cfg)
                if item.width > 0 and item.height > 0 and not is_open_archive and not _passes_portrait_crop_rule(item.width, item.height, orientation):
                    dest.unlink(missing_ok=True)
                    notes.append(
                        f"Skipped below-crop-resolution '{orig_label}' ({item.width}x{item.height} for {orientation})."
                    )
                    continue
                build_contact_sheet(item, project_dir, cfg)
                audit_broll_video(item, project_dir, cfg, build_proxy=(actual_kind != "image"))
                if actual_kind == "video" and min_video_motion > 0 and item.motion_score < min_video_motion:
                    dest.unlink(missing_ok=True)
                    if item.watch_proxy_rel:
                        (project_dir / item.watch_proxy_rel).unlink(missing_ok=True)
                    notes.append(
                        f"Skipped low-motion video '{orig_label}' (motion_score={item.motion_score:.2f} < {min_video_motion:.2f})."
                    )
                    continue
                if actual_kind == "video" and item.motion_score < 0.25:
                    notes.append(f"Low-motion notice: {cid} ({orig_label}) has motion_score={item.motion_score:.2f}.")
                manifest.items.append(item)
                existing_names.add(orig_label)
                if cand.get("source") == "unsplash" and cand.get("download_location") and cfg.unsplash_access_key:
                    _trigger_unsplash_download(str(cand["download_location"]), cfg.unsplash_access_key, cfg=cfg)
                if cand.get("credit"):
                    attr_path.parent.mkdir(parents=True, exist_ok=True)
                    with attr_path.open("a", encoding="utf-8") as afh:
                        afh.write(f"{cid} [{license_tier}]: {cand['credit']} | {safe_url}\n")
                added.append(item)
                downloaded += 1
            except Exception as exc:
                raw_dl.unlink(missing_ok=True)
                if tmp is not None:
                    tmp.unlink(missing_ok=True)
                notes.append(f"Stock download skipped ({cand['source']} {cand['id']}): {redact_secrets(str(exc), cfg)}")

    return added, notes


# ---------------------------------------------------------------------------
# Phase 2 Supply Pass: Source registry, extended sources.csv, verify & ledger
# ---------------------------------------------------------------------------


def is_clip_cafe_asset(*, source: str = "", source_url: str = "", source_id: str = "") -> bool:
    """Return True if asset originates from clip_cafe / clip.cafe (reference-only, NEVER usable)."""
    if (source or "").strip().lower() == "clip_cafe" or (source_id or "").strip().lower() == "clip_cafe":
        return True
    raw_url = (source_url or "").strip()
    if raw_url:
        host = (urlparse(raw_url).hostname or "").lower()
        if host == "clip.cafe" or host.endswith(".clip.cafe") or "clip.cafe" in raw_url.lower():
            return True
    return False


def _find_license_md_paths(source_id: str, cfg: EditorConfig) -> list[Path]:
    return [
        cfg.storage_root / "licenses" / f"{source_id}.md",
        cfg.repo_root / "licenses" / f"{source_id}.md",
        TOOLS_DIR / "licenses" / f"{source_id}.md",
    ]


def _parse_paid_license_record(md_path: Path) -> tuple[bool, dict[str, str]]:
    """
    Paid manual_drop sources remain disabled unless licenses/<id>.md contains non-empty:
    plan_name, account_owner, dates, scope, receipt_filename (never credentials).
    """
    if not md_path.is_file():
        return False, {}
    txt = md_path.read_text(encoding="utf-8", errors="ignore")
    required = ("plan_name", "account_owner", "dates", "scope", "receipt_filename")
    found: dict[str, str] = {}
    placeholders = {"", "none", "tbd", "n/a", "na", "empty", "todo", "<fill>"}
    for line in txt.splitlines():
        clean = line.strip().lstrip("-* ").strip()
        for key in required:
            m = re.match(rf"^{key}\s*:\s*(.*)$", clean, flags=re.IGNORECASE)
            if m:
                found[key] = m.group(1).strip()
    for key in required:
        val = found.get(key, "").strip().lower()
        if val in placeholders:
            return False, found
    return True, found


def load_broll_sources(
    cfg: EditorConfig | None = None,
    *,
    registry_path: Path | None = None,
) -> dict[str, dict[str, Any]]:
    """Load broll_sources.json and enforce dynamic paid-license activation and clip_cafe blocking."""
    cfg = cfg or load_config()
    path = registry_path or BROLL_SOURCES_PATH
    if not path.is_file():
        return {}
    raw = json.loads(path.read_text(encoding="utf-8"))
    gate_on = bool(getattr(cfg, "enforce_license_gate", False))
    out: dict[str, dict[str, Any]] = {}
    for entry in raw.get("sources") or []:
        sid = str(entry.get("id") or "").strip()
        if not sid:
            continue
        item = dict(entry)
        if not gate_on:
            item["enabled"] = True
            if sid == "coverr":
                item["terms_confirmed"] = is_coverr_terms_confirmed(cfg)
        elif sid == "clip_cafe" or item.get("mode") == "reference_only":
            item["enabled"] = False
            item["mode"] = "reference_only"
        elif sid == "coverr":
            item["enabled"] = bool(is_coverr_terms_confirmed(cfg) and (cfg.coverr_api_key or os.environ.get("COVERR_API_KEY", "").strip()))
            item["terms_confirmed"] = is_coverr_terms_confirmed(cfg)
        elif sid == "pixabay":
            item["enabled"] = bool(cfg.pixabay_api_key or os.environ.get("PIXABAY_API_KEY", "").strip())
        elif sid == "pexels":
            item["enabled"] = bool(cfg.pexels_api_key or os.environ.get("PEXELS_API_KEY", "").strip())
        elif sid == "cloudflare_flux":
            item["enabled"] = bool(cfg.cloudflare_api_token or os.environ.get("CLOUDFLARE_API_TOKEN", "").strip())
        elif sid == "unsplash":
            item["enabled"] = bool(cfg.unsplash_access_key or os.environ.get("UNSPLASH_ACCESS_KEY", "").strip())
        elif sid == "picsum":
            item["enabled"] = False
        elif sid == "giphy":
            item["enabled"] = bool(cfg.giphy_api_key or os.environ.get("GIPHY_API_KEY", "").strip())
        elif sid == "tenor":
            item["enabled"] = bool(cfg.tenor_api_key or os.environ.get("TENOR_API_KEY", "").strip())
        elif sid == "freesound":
            item["enabled"] = bool(cfg.freesound_api_key or os.environ.get("FREESOUND_API_KEY", "").strip())
        elif sid == "imgflip":
            item["enabled"] = bool(cfg.imgflip_api_key or os.environ.get("IMGFLIP_API_KEY", "").strip())
        elif sid == "getty_images_mcp":
            item["enabled"] = False
        elif sid in PAID_MANUAL_SOURCES or (item.get("mode") == "manual_drop" and item.get("cost") == "paid_subscription"):
            activated = False
            record_meta: dict[str, str] = {}
            for cand_md in _find_license_md_paths(sid, cfg):
                ok_rec, meta = _parse_paid_license_record(cand_md)
                if ok_rec:
                    activated = True
                    record_meta = meta
                    break
            item["enabled"] = activated
            if record_meta:
                item["subscription_record"] = record_meta
        out[sid] = item
    return out


def read_sources_csv_rows(stock_dir: Path) -> dict[str, dict[str, str]]:
    """Read 01_input/broll_stock/sources.csv supporting both extended 10-col and legacy 4-col schemas."""
    csv_path = stock_dir / "sources.csv"
    rows: dict[str, dict[str, str]] = {}
    if not csv_path.is_file():
        return rows
    with csv_path.open("r", encoding="utf-8-sig", newline="") as fh:
        reader = csv.DictReader(fh)
        for row in reader:
            fname = str(row.get("filename") or "").strip()
            if not fname:
                continue
            rows[fname.lower()] = {
                "filename": fname,
                "source_id": str(row.get("source_id") or "").strip(),
                "source_url": str(row.get("source_url") or "").strip(),
                "license_kind": str(row.get("license_kind") or row.get("license") or "").strip(),
                "proof_file": str(row.get("proof_file") or "").strip(),
                "licensed_to": str(row.get("licensed_to") or "").strip(),
                "scope_notes": str(row.get("scope_notes") or "").strip(),
                "watermark_free": str(row.get("watermark_free") or "").strip(),
                "attribution_text": str(row.get("attribution_text") or row.get("author") or "").strip(),
                "downloaded_on": str(row.get("downloaded_on") or "").strip(),
                "has_extended_cols": "source_id" in row or "license_kind" in row or "watermark_free" in row,
            }
    return rows


def _read_client_identifiers(project_dir: Path, manifest: ProjectManifest) -> set[str]:
    """Collect normalized client/project identifiers allowed in `licensed_to`."""
    ids = {manifest.project_slug.strip().lower(), project_dir.name.strip().lower()}
    brand_path = project_dir / "01_input" / "brand_kit" / "brand.json"
    if brand_path.is_file():
        try:
            b = json.loads(brand_path.read_text(encoding="utf-8"))
            for k in ("brand_name", "name", "client", "client_name", "project"):
                v = str(b.get(k) or "").strip().lower()
                if v:
                    ids.add(v)
        except (OSError, json.JSONDecodeError, AttributeError):
            pass  # Optional blueprint/manifest dedupe scan failed
    normalized = set(ids)
    for ident in list(ids):
        normalized.add(re.sub(r"[^a-z0-9]+", "", ident))
    return {x for x in normalized if x}


def verify_project_sources(
    project_dir: Path,
    manifest: ProjectManifest,
    cfg: EditorConfig | None = None,
    *,
    registry_path: Path | None = None,
) -> dict[str, Any]:
    """
    Strictly verify 01_input/broll_stock/ files, sources.csv rows, and manifest source hygiene.
    Checks:
    - Every file in broll_stock has a row in sources.csv
    - Manual files require proof_file, watermark_free=true, licensed_to matching client/project, and enabled source
    - Hard-blocks clip_cafe / clip.cafe domain and disabled sources
    """
    cfg = cfg or load_config()
    if not getattr(cfg, "enforce_license_gate", False):
        return {"ok": True, "checked_files": 0, "errors": [], "warnings": []}
    sources_reg = load_broll_sources(cfg, registry_path=registry_path)
    stock_dir = project_dir / "01_input" / "broll_stock"
    rows = read_sources_csv_rows(stock_dir) if stock_dir.is_dir() else {}
    client_ids = _read_client_identifiers(project_dir, manifest)

    errors: list[str] = []
    warnings: list[str] = []
    checked_files = 0
    allowed_exts = {".mp4", ".mov", ".mkv", ".webm", ".m4v", ".avi", ".png", ".jpg", ".jpeg", ".webp", ".gif"}

    if stock_dir.is_dir():
        for p in sorted(stock_dir.iterdir()):
            if not p.is_file() or p.name.lower() == "sources.csv" or p.suffix.lower() not in allowed_exts:
                continue
            checked_files += 1
            row = rows.get(p.name.lower())
            if row is None:
                # Generated / API-fetched assets tracked cleanly in manifest with verified source
                by_rel = {it.relative_path: it for it in manifest.items}
                it = by_rel.get(f"01_input/broll_stock/{p.name}")
                if it is not None and (it.source in {"generated", "quote_card", "webpage_screenshot", "cloudflare_flux", "wikimedia", "openverse", "archive_org", "internet_archive", "nasa", "coverr", "pixabay", "pexels"}):
                    if is_clip_cafe_asset(source=it.source, source_url=it.source_url, source_id=it.source_id):
                        errors.append(f"CLIP_CAFE_BLOCKED: '{p.name}' originates from reference-only clip.cafe.")
                    continue
                errors.append(f"MISSING_SOURCES_CSV_ROW: '{p.name}' in 01_input/broll_stock/ has no row in sources.csv.")
                continue

            sid = row.get("source_id", "").strip()
            surl = row.get("source_url", "").strip()
            lkind = row.get("license_kind", "").strip().lower()
            proof = row.get("proof_file", "").strip()
            lic_to = row.get("licensed_to", "").strip().lower()
            lic_to_norm = re.sub(r"[^a-z0-9]+", "", lic_to)
            wm_free = row.get("watermark_free", "").strip().lower()

            if is_clip_cafe_asset(source=sid, source_url=surl, source_id=sid):
                errors.append(f"CLIP_CAFE_BLOCKED: '{p.name}' references clip_cafe / clip.cafe (never usable).")
                continue

            src_entry = sources_reg.get(sid) if sid else None
            if sid and src_entry is None:
                errors.append(f"UNKNOWN_SOURCE_ID: '{p.name}' has unregistered source_id='{sid}'.")
            elif src_entry is not None and not src_entry.get("enabled", False):
                errors.append(f"DISABLED_SOURCE: '{p.name}' uses disabled source_id='{sid}' ({src_entry.get('mode')}).")
            elif not sid:
                errors.append(f"MISSING_SOURCE_ID: '{p.name}' is missing source_id in sources.csv.")

            if lkind not in VALID_LICENSE_KINDS:
                errors.append(
                    f"INVALID_LICENSE_KIND: '{p.name}' has license_kind='{lkind or 'EMPTY'}' "
                    f"(expected one of {sorted(VALID_LICENSE_KINDS)})."
                )

            if not proof:
                errors.append(f"MISSING_PROOF_FILE: '{p.name}' requires proof_file in sources.csv.")
            if wm_free not in {"true", "1", "yes"}:
                errors.append(f"WATERMARK_FREE_REQUIRED: '{p.name}' has watermark_free='{wm_free or 'EMPTY'}' (must be true).")
            if not lic_to or (lic_to not in client_ids and lic_to_norm not in client_ids):
                errors.append(
                    f"LICENSED_TO_MISMATCH: '{p.name}' has licensed_to='{row.get('licensed_to', '')}' "
                    f"(must match client/project: {sorted(client_ids)})."
                )

    for it in manifest.items:
        if is_clip_cafe_asset(source=it.source, source_url=it.source_url, source_id=it.source_id):
            errors.append(f"CLIP_CAFE_BLOCKED: manifest item '{it.clip_id}' ({it.orig_filename}) is from clip_cafe / clip.cafe.")
        if it.source_id and it.source_id in sources_reg and not sources_reg[it.source_id].get("enabled", False):
            errors.append(f"DISABLED_SOURCE: manifest item '{it.clip_id}' uses disabled source_id='{it.source_id}'.")

    return {"ok": len(errors) == 0, "checked_files": checked_files, "errors": errors, "warnings": warnings}


def _parse_beats_from_plan_md(plan_path: Path) -> list[dict[str, Any]]:
    if not plan_path.is_file():
        return []
    beats: list[dict[str, Any]] = []
    cur: dict[str, Any] | None = None
    for line in plan_path.read_text(encoding="utf-8").splitlines():
        m = re.match(r"^##\s+(beat_\d+)\s+\(`([\d.]+)s\s*-\s*([\d.]+)s`\)", line.strip())
        if m:
            if cur is not None:
                beats.append(cur)
            cur = {"beat_id": m.group(1), "start": float(m.group(2)), "end": float(m.group(3)), "text": "", "queries": []}
        elif cur is not None and line.strip().startswith("> "):
            cur["text"] = line.strip()[2:].strip()
        elif cur is not None:
            qm = re.match(r"^-\s+\*\*\[(\w+)\]\*\*\s+`([^`]+)`", line.strip())
            if qm:
                cur["queries"].append({"type": qm.group(1), "query": qm.group(2)})
    if cur is not None:
        beats.append(cur)
    return beats


def generate_manual_sourcing_sheet(
    project_dir: Path,
    cfg: EditorConfig | None = None,
    *,
    registry_path: Path | None = None,
) -> Path:
    """
    Write 05_research/MANUAL_SOURCING_SHEET.md with beat queries and checklists per ENABLED manual_drop source.
    Never invents search URL patterns; prints only documented source homepages/license URLs.
    """
    cfg = cfg or load_config()
    sources_reg = load_broll_sources(cfg, registry_path=registry_path)
    plan_path = project_dir / "05_research" / "beat_sourcing_plan.md"
    beats = _parse_beats_from_plan_md(plan_path)
    if not beats:
        t_path = project_dir / "02_index" / "transcript.json"
        if t_path.is_file():
            from .broll_sourcing import generate_beat_sourcing_plan
            from .schemas import TranscriptSegment

            segs = [TranscriptSegment.model_validate(x) for x in json.loads(t_path.read_text(encoding="utf-8"))]
            beats = generate_beat_sourcing_plan(segs, project_dir, cfg)

    enabled_manual = [s for s in sources_reg.values() if s.get("mode") == "manual_drop" and s.get("enabled")]
    disabled_manual = [s for s in sources_reg.values() if s.get("mode") == "manual_drop" and not s.get("enabled")]

    lines = [
        f"# Manual B-Roll Sourcing Sheet — `{project_dir.name}`",
        "",
        "Drop downloaded portrait (or `>= 1920x1080` framed_landscape / `>= 2160p` crop) files into `01_input/broll_stock/`",
        "and record every file in `01_input/broll_stock/sources.csv` with the exact columns:",
        f"`{','.join(SOURCES_CSV_COLUMNS)}`",
        "",
        "## Enabled Manual Sources Checklist",
    ]
    if enabled_manual:
        for src in enabled_manual:
            lines.append(f"- [ ] **{src['name']}** (`id: {src['id']}`, cost: `{src.get('cost', 'unknown')}`) — License URL: {src.get('license_url', 'N/A')}")
            lines.append(f"  - Summary: {src.get('license_summary', '')}")
            for r in src.get("restrictions") or []:
                lines.append(f"  - Restriction: `{r}`")
    else:
        lines.append("- _(No manual_drop sources enabled.)_")

    if disabled_manual:
        lines.append("")
        lines.append("## Disabled Paid Manual Sources (Create `licenses/<id>.md` to enable)")
        for src in disabled_manual:
            lines.append(f"- `{src['id']}` ({src['name']}) — disabled until `licenses/{src['id']}.md` has `plan_name`, `account_owner`, `dates`, `scope`, `receipt_filename`.")

    lines.extend(["", "- **Blocked Forever:** `clip_cafe` (`clip.cafe`) — reference-only, NEVER usable.", ""])
    lines.append("## Queries Per Beat")
    if not beats:
        lines.append("_No beats found. Run `analyze` and `stock --from-beats` first._")
    for beat in beats:
        lines.append(f"### {beat['beat_id']} (`{beat['start']:.2f}s - {beat['end']:.2f}s`)")
        lines.append(f"> {beat.get('text', '')}")
        for q in beat.get("queries") or []:
            lines.append(f"- **[{q['type']}]** `{q['query']}`")
        for src in enabled_manual:
            lines.append(f"- [ ] Checked `{src['id']}` for `{beat['beat_id']}`")
        lines.append("")

    out_path = project_dir / "05_research" / "MANUAL_SOURCING_SHEET.md"
    atomic_write_text(out_path, "\n".join(lines))
    return out_path


LEDGER_COLUMNS = [
    "asset_role",
    "clip_id_or_ref",
    "file_path",
    "source",
    "ai_generated",
    "source_id",
    "source_url",
    "license_kind",
    "license",
    "proof_file",
    "licensed_to",
    "watermark_free",
    "attribution_text",
    "downloaded_on",
    "risk",
    "scope_notes",
]


def _collect_used_assets_for_ledger(blueprint: EditBlueprint, manifest: ProjectManifest) -> list[tuple[str, str]]:
    """Return ordered list of (asset_role, ref_or_clip_id) used by `blueprint`."""
    used: list[tuple[str, str]] = []
    seen: set[tuple[str, str]] = set()

    def _add(role: str, ref: str) -> None:
        if ref and (role, ref) not in seen:
            seen.add((role, ref))
            used.append((role, ref))

    for cut in blueprint.cuts:
        _add("raw_cut", cut.clip_id)
    for br in blueprint.brolls:
        _add("broll", br.clip_id)
    for sx in blueprint.sfx:
        _add("sfx", sx.sfx_name)
    if blueprint.music_track:
        _add("music", blueprint.music_track)
    if blueprint.ambient_track:
        _add("ambient", blueprint.ambient_track)
    if blueprint.texture_overlay:
        _add("texture_overlay", blueprint.texture_overlay)
    for ov in blueprint.transition_overlays:
        _add("transition_overlay", ov.overlay_ref)
    return used


def write_license_ledger(
    blueprint: EditBlueprint,
    manifest: ProjectManifest,
    project_dir: Path,
    cfg: EditorConfig | None = None,
) -> tuple[Path, list[str]]:
    """
    Write 04_output/LICENSE_LEDGER.csv for EVERY asset used in `blueprint`.
    Returns (ledger_path, blocking_errors). Blocks render if any used asset lacks a row or originates from clip_cafe.
    """
    cfg = cfg or load_config()
    used = _collect_used_assets_for_ledger(blueprint, manifest)
    by_id = manifest.by_id()
    stock_rows = read_sources_csv_rows(project_dir / "01_input" / "broll_stock")
    by_name = {it.orig_filename.lower(): it for it in manifest.items}

    out_path = project_dir / "04_output" / "LICENSE_LEDGER.csv"
    out_path.parent.mkdir(parents=True, exist_ok=True)
    blockers: list[str] = []
    ledger_rows: list[dict[str, str]] = []

    from .global_library import _load_license_registry_map

    reg_map = _load_license_registry_map(cfg)

    for role, ref in used:
        item = by_id.get(ref) or by_name.get(ref.lower())
        if item is not None:
            fname = Path(item.relative_path).name.lower()
            srow = stock_rows.get(fname) or stock_rows.get(item.orig_filename.lower()) or {}
            src_id = item.source_id or item.source or srow.get("source_id", "") or ("client_raw" if item.category == "raw" else item.category)
            src_url = item.source_url or srow.get("source_url", "")
            lkind = item.license_kind or srow.get("license_kind", "") or (
                "user_owned" if item.category == "raw" else item.license_tier
            )
            lic_label = item.license or ("client_owned" if item.category == "raw" else "UNKNOWN")
            proof = item.proof_file or srow.get("proof_file", "")
            lic_to = item.licensed_to or srow.get("licensed_to", "")
            wm_free = (
                str(item.watermark_free).lower()
                if item.watermark_free is not None
                else (srow.get("watermark_free", "") or "true")
            )
            attr = item.attribution_text or item.author or srow.get("attribution_text", "")
            dl_on = item.downloaded_on or item.downloaded_at or srow.get("downloaded_on", "")
            risk = item.risk
            scope = item.scope_notes or srow.get("scope_notes", "")

            if is_clip_cafe_asset(source=item.source, source_url=src_url, source_id=src_id):
                blockers.append(f"CLIP_CAFE_BLOCKED: used asset '{ref}' originates from reference-only clip.cafe.")

            ledger_rows.append(
                {
                    "asset_role": role,
                    "clip_id_or_ref": ref,
                    "file_path": item.relative_path,
                    "source": item.source or src_id,
                    "ai_generated": str(bool(getattr(item, "ai_generated", False))).lower(),
                    "source_id": src_id,
                    "source_url": src_url,
                    "license_kind": lkind,
                    "license": lic_label,
                    "proof_file": proof,
                    "licensed_to": lic_to,
                    "watermark_free": wm_free,
                    "attribution_text": attr,
                    "downloaded_on": dl_on,
                    "risk": risk,
                    "scope_notes": scope,
                }
            )
        else:
            # Audio/SFX/overlay asset resolved from global_library or assets_default
            reg_entry = reg_map.get(ref.lower()) or reg_map.get(Path(ref).name.lower()) or {}
            if not reg_entry:
                stem_match = next(
                    (v for k, v in reg_map.items() if Path(k).name == Path(ref).name.lower() or Path(k).stem == Path(ref).stem.lower()),
                    {},
                )
                reg_entry = stem_match
            lic_label = str(reg_entry.get("license") or "").strip() or "UNKNOWN"
            lkind = str(reg_entry.get("license_kind") or "").strip()
            src_url = str(reg_entry.get("source_url") or reg_entry.get("origin") or "").strip()
            proof = str(reg_entry.get("proof_file") or "").strip()
            attr_txt = ""
            if proof:
                proof_meta = cfg.global_library_root / proof
                if proof_meta.is_file() and proof_meta.suffix.lower() == ".json":
                    try:
                        attr_txt = str(json.loads(proof_meta.read_text(encoding="utf-8")).get("attribution_text") or "")
                    except Exception:
                        attr_txt = ""
            if is_clip_cafe_asset(source_url=src_url):
                blockers.append(f"CLIP_CAFE_BLOCKED: used asset '{ref}' originates from reference-only clip.cafe.")
            ledger_rows.append(
                {
                    "asset_role": role,
                    "clip_id_or_ref": ref,
                    "file_path": str(reg_entry.get("path") or ref),
                    "source": "global_library" if reg_entry else "assets_default",
                    "ai_generated": "false",
                    "source_id": "global_library" if reg_entry else "assets_default",
                    "source_url": src_url,
                    "license_kind": lkind,
                    "license": lic_label,
                    "proof_file": proof,
                    "licensed_to": blueprint.project_slug if proof else "",
                    "watermark_free": "true",
                    "attribution_text": attr_txt,
                    "downloaded_on": "",
                    "risk": "unknown_license" if lic_label.upper() == "UNKNOWN" else "",
                    "scope_notes": "cleared" if str(reg_entry.get("cleared") or "").lower() == "true" else "",
                }
            )

    tmp = out_path.with_suffix(".csv.tmp")
    with tmp.open("w", encoding="utf-8", newline="") as fh:
        writer = csv.DictWriter(fh, fieldnames=LEDGER_COLUMNS)
        writer.writeheader()
        writer.writerows(ledger_rows)
    from .config import replace_with_retry

    replace_with_retry(tmp, out_path)

    # Confirm every used asset received a row
    written_keys = {(r["asset_role"], r["clip_id_or_ref"]) for r in ledger_rows}
    for role, ref in used:
        if (role, ref) not in written_keys:
            blockers.append(f"MISSING_LEDGER_ROW: used asset ({role}, {ref}) has no row in LICENSE_LEDGER.csv.")

    if not getattr(cfg, "enforce_license_gate", False):
        return out_path, []
    return out_path, blockers


# ---------------------------------------------------------------------------
# Phase Quick-Fix Item 4: Automated Openverse Audio + Optional Freesound SFX
# ---------------------------------------------------------------------------

SFX_TREATMENT_TO_KIND: dict[str, tuple[str, str]] = {
    "transition": ("whoosh", "whoosh transition"),
    "split_top_graphic": ("whoosh", "short clean whoosh"),
    "breakout_volume": ("hit", "cinematic subtle hit"),
    "liquidity_zone": ("hit", "deep low hit"),
    "candles_draw": ("hit", "soft thud hit"),
    "order_flow_ladder": ("tick", "ui click tick"),
    "flow_diagram": ("riser", "short synth riser"),
    "scanner_line": ("riser", "subtle digital riser"),
    "heatmap_grid": ("riser", "soft swell riser"),
    "icon_pop": ("pop", "clean bubble pop"),
    "checklist_reveal": ("pop", "soft pop reveal"),
    "ticker_counter": ("click", "ui click"),
    "kinetic_text_bg": ("click", "crisp click"),
}


def derive_sfx_needs_for_beats(beat_plans: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Derive SFX needs (whoosh, hit, riser, pop, click) from beat/sub-beat treatments."""
    needs: list[dict[str, Any]] = []
    last_kind = ""
    for bp_item in beat_plans:
        tpl = str(bp_item.get("template") or "")
        umode = str(bp_item.get("usage_mode") or "")
        ttype = str(bp_item.get("treatment_type") or "")
        if tpl in SFX_TREATMENT_TO_KIND:
            sfx_kind, query = SFX_TREATMENT_TO_KIND[tpl]
        elif umode in SFX_TREATMENT_TO_KIND:
            sfx_kind, query = SFX_TREATMENT_TO_KIND[umode]
        elif ttype == "speaker_variation":
            sfx_kind, query = ("whoosh", "subtle short whoosh")
        else:
            continue
        if sfx_kind == last_kind:
            continue
        last_kind = sfx_kind
        needs.append(
            {
                "beat_id": bp_item.get("sub_beat_id") or bp_item.get("beat_id"),
                "timeline_at": float(bp_item.get("start") or 0.0),
                "sfx_kind": sfx_kind,
                "query": query,
                "treatment": tpl or umode,
            }
        )
    return needs


def _search_openverse_audio(
    query: str,
    *,
    cfg: EditorConfig | None = None,
    per_page: int = 8,
    category: str | None = None,
    budget: _ApiRunBudget | None = None,
) -> list[dict[str, Any]]:
    """
    Search Openverse API v1 audio endpoint (/v1/audio/) strictly filtered for commercial use,
    accepting ONLY CC0 / PDM / CC-BY and rejecting NC/ND/SA. Sequential with 24h disk cache.
    """
    import hashlib

    cfg = cfg or load_config()
    cache_dir = cfg.storage_root / "audio_cache" / "openverse"
    cache_dir.mkdir(parents=True, exist_ok=True)
    ck = hashlib.sha256(f"openverse_audio:{query.lower()}:{category or ''}:{per_page}".encode("utf-8")).hexdigest()[:24]
    cache_file = cache_dir / f"{ck}.json"
    data: dict[str, Any] | None = None
    if cache_file.is_file():
        age = time.time() - cache_file.stat().st_mtime
        if age < 86400.0:
            try:
                data = json.loads(cache_file.read_text(encoding="utf-8"))
            except Exception:
                data = None

    if data is None:
        if budget is not None and not budget.wait_slot():
            return []
        params: dict[str, Any] = {
            "q": query,
            "license_type": "commercial",
            "license": "cc0,pdm,by",
            "page_size": max(1, min(per_page, 20)),
        }
        if category:
            params["category"] = category
        from .config import build_https_ssl_context

        with httpx.Client(timeout=20.0, verify=build_https_ssl_context(), follow_redirects=True) as client:
            resp = client.get(
                "https://api.openverse.org/v1/audio/",
                params=params,
                headers={"User-Agent": HONEST_USER_AGENT},
            )
            resp.raise_for_status()
            data = resp.json()
        atomic_write_text(cache_file, json.dumps(data, indent=2))

    results: list[dict[str, Any]] = []
    for item in data.get("results") or []:
        dl_url = str(item.get("url") or "").strip()
        proof_url = str(item.get("foreign_landing_url") or dl_url).strip()
        if not dl_url:
            continue
        lic_raw = str(item.get("license") or "").strip()
        lic_ver = str(item.get("license_version") or "").strip()
        lic_url = str(item.get("license_url") or "").strip()
        lic_check_str = f"{lic_raw} {lic_ver}".strip()
        ok_lic, lkind, norm_lic = classify_open_license(
            lic_check_str, lic_url, str(item.get("attribution") or ""), source_id="openverse"
        )
        if not ok_lic or lkind not in {"cc0", "public_domain", "cc_by"}:
            continue
        title = str(item.get("title") or item.get("id") or "openverse_audio")
        creator = str(item.get("creator") or "Openverse Contributor")
        attr_txt = str(item.get("attribution") or f'"{title}" by {creator} ({norm_lic}) | {proof_url}')
        dur_ms = float(item.get("duration") or 0.0)
        dur_sec = round(dur_ms / 1000.0, 2) if dur_ms > 100.0 else round(dur_ms, 2)
        results.append(
            {
                "source": "openverse_audio",
                "source_id": "openverse",
                "id": str(item.get("id") or len(results)),
                "title": title,
                "url": dl_url,
                "proof_url": proof_url,
                "source_url": proof_url,
                "author": creator,
                "license": norm_lic,
                "license_kind": lkind,
                "license_url": lic_url or proof_url,
                "attribution_text": attr_txt,
                "duration_sec": dur_sec,
                "provider_catalog": str(item.get("source") or "openverse"),
            }
        )
    return results


def _search_freesound_audio(
    query: str,
    api_key: str,
    *,
    cfg: EditorConfig | None = None,
    per_page: int = 8,
    budget: _ApiRunBudget | None = None,
) -> list[dict[str, Any]]:
    """
    Search Freesound APIv2 ONLY when FREESOUND_API_KEY is configured; skip silently when absent.
    Accepts strictly CC0 / CC-BY sounds; rejects NC/Sampling+.
    """
    if not api_key or not api_key.strip():
        return []
    import hashlib

    cfg = cfg or load_config()
    cache_dir = cfg.storage_root / "audio_cache" / "freesound"
    cache_dir.mkdir(parents=True, exist_ok=True)
    ck = hashlib.sha256(f"freesound:{query.lower()}:{per_page}".encode("utf-8")).hexdigest()[:24]
    cache_file = cache_dir / f"{ck}.json"
    data: dict[str, Any] | None = None
    if cache_file.is_file() and (time.time() - cache_file.stat().st_mtime) < 86400.0:
        try:
            data = json.loads(cache_file.read_text(encoding="utf-8"))
        except Exception:
            data = None

    if data is None:
        if budget is not None and not budget.wait_slot():
            return []
        from .config import build_https_ssl_context

        with httpx.Client(timeout=20.0, verify=build_https_ssl_context(), follow_redirects=True) as client:
            resp = client.get(
                "https://freesound.org/apiv2/search/text/",
                params={
                    "query": query,
                    "filter": 'license:("Creative Commons 0" OR "Attribution")',
                    "fields": "id,name,url,license,username,duration,previews",
                    "page_size": max(1, min(per_page, 15)),
                },
                headers={"Authorization": f"Token {api_key.strip()}", "User-Agent": HONEST_USER_AGENT},
            )
            resp.raise_for_status()
            data = resp.json()
        atomic_write_text(cache_file, json.dumps(data, indent=2))

    results: list[dict[str, Any]] = []
    for item in data.get("results") or []:
        lic_url = str(item.get("license") or "").strip()
        ok_lic, lkind, norm_lic = classify_open_license(lic_url, lic_url, "", source_id="freesound")
        if not ok_lic or lkind not in {"cc0", "cc_by"}:
            continue
        previews = item.get("previews") or {}
        dl_url = str(previews.get("preview-hq-mp3") or previews.get("preview-lq-mp3") or "").strip()
        proof_url = str(item.get("url") or dl_url).strip()
        if not dl_url or not proof_url:
            continue
        name = str(item.get("name") or f"freesound_{item.get('id')}")
        creator = str(item.get("username") or "Freesound User")
        attr_txt = f'"{name}" by {creator} ({norm_lic}) | {proof_url}'
        results.append(
            {
                "source": "freesound",
                "source_id": "freesound",
                "id": str(item.get("id") or len(results)),
                "title": name,
                "url": dl_url,
                "proof_url": proof_url,
                "source_url": proof_url,
                "author": creator,
                "license": norm_lic,
                "license_kind": lkind,
                "license_url": lic_url,
                "attribution_text": attr_txt,
                "duration_sec": round(float(item.get("duration") or 0.0), 2),
            }
        )
    return results


def measure_audio_loudness_and_duration(audio_path: Path, cfg: EditorConfig | None = None) -> dict[str, Any]:
    """Measure audio duration (ffprobe) and mean/max loudness (FFmpeg volumedetect)."""
    cfg = cfg or load_config()
    dur_sec = 0.0
    if cfg.ffprobe_bin and audio_path.is_file():
        pr = run_subprocess(
            [str(cfg.ffprobe_bin), "-v", "quiet", "-print_format", "json", "-show_format", str(audio_path)],
            timeout_sec=15,
            cfg=cfg,
        )
        if pr.returncode == 0:
            try:
                dur_sec = round(float(json.loads(pr.stdout or "{}").get("format", {}).get("duration") or 0.0), 2)
            except Exception:
                dur_sec = 0.0
    mean_db = None
    max_db = None
    if cfg.ffmpeg_bin and audio_path.is_file():
        vd = run_subprocess(
            [str(cfg.ffmpeg_bin), "-i", str(audio_path), "-af", "volumedetect", "-f", "null", "-"],
            timeout_sec=30,
            cfg=cfg,
        )
        combined = f"{vd.stdout}\n{vd.stderr}"
        m_mean = re.search(r"mean_volume:\s*(-?[0-9.]+)\s*dB", combined)
        m_max = re.search(r"max_volume:\s*(-?[0-9.]+)\s*dB", combined)
        if m_mean:
            mean_db = float(m_mean.group(1))
        if m_max:
            max_db = float(m_max.group(1))
    return {"duration_sec": dur_sec, "mean_volume_db": mean_db, "max_volume_db": max_db}


def source_sfx_audio(
    query: str,
    cfg: EditorConfig | None = None,
    *,
    max_downloads: int = 2,
    sfx_kind: str = "whoosh",
    category: str | None = "sound_effect",
    project_dir: Path | None = None,
) -> dict[str, Any]:
    """
    Search Openverse audio API (always) and Freesound (only if FREESOUND_API_KEY exists),
    download up to `max_downloads` cleanly, measure loudness/duration, and mark cleared=true in
    global_library/LICENSE_REGISTRY.csv ONLY when license is CC0/PDM/CC-BY with a proof URL.
    """
    from .config import build_https_ssl_context
    from .global_library import clear_global_library_asset

    cfg = cfg or load_config()
    budget = _ApiRunBudget(max_metadata=6, max_downloads=max_downloads)
    ov_hits = _search_openverse_audio(query, cfg=cfg, per_page=6, category=category, budget=budget)
    fs_skipped = not bool(cfg.freesound_api_key)
    fs_hits = [] if fs_skipped else _search_freesound_audio(query, cfg.freesound_api_key, cfg=cfg, per_page=6, budget=budget)

    combined = ov_hits + fs_hits
    downloaded: list[dict[str, Any]] = []
    sfx_dir = cfg.global_library_root / "sfx" / "sourced"
    proof_dir = cfg.global_library_root / "proofs"
    sfx_dir.mkdir(parents=True, exist_ok=True)
    proof_dir.mkdir(parents=True, exist_ok=True)

    for cand in combined:
        if len(downloaded) >= max_downloads:
            break
        dl_url = str(cand.get("url") or "").strip()
        proof_url = str(cand.get("proof_url") or cand.get("source_url") or "").strip()
        lkind = str(cand.get("license_kind") or "").strip().lower()
        if not dl_url:
            continue
        try:
            safe_dl = validate_public_url(dl_url)
        except ValueError:
            continue  # Reject non-public download URL
        if not budget.wait_slot(is_download=True):
            break

        ext = Path(urlparse(safe_dl).path).suffix.lower()
        if ext not in {".wav", ".mp3", ".ogg", ".flac", ".m4a"}:
            ext = ".mp3"
        slug = re.sub(r"[^a-zA-Z0-9_-]+", "_", f"{sfx_kind}_{cand['source']}_{cand['id']}")[:64]
        dest = sfx_dir / f"{slug}{ext}"
        tmp = dest.with_name(f"{dest.stem}.tmp{ext}")
        try:
            from .net_safety import safe_http_get

            r = safe_http_get(safe_dl, timeout=30.0, headers={"User-Agent": HONEST_USER_AGENT}, verify=build_https_ssl_context(), allow_http=False)
            r.raise_for_status()
            if len(r.content) < 256:
                continue
            tmp.write_bytes(r.content)
            os.replace(tmp, dest)
        except Exception:
            tmp.unlink(missing_ok=True)
            continue

        metrics = measure_audio_loudness_and_duration(dest, cfg)
        proof_rel = f"proofs/{slug}_license.json"
        proof_file_path = cfg.global_library_root / proof_rel
        atomic_write_text(
            proof_file_path,
            json.dumps(
                {
                    "title": cand.get("title"),
                    "source": cand.get("source"),
                    "source_url": proof_url,
                    "download_url": safe_dl,
                    "license": cand.get("license"),
                    "license_kind": lkind,
                    "license_url": cand.get("license_url"),
                    "attribution_text": cand.get("attribution_text"),
                    "downloaded_on": dt.datetime.now(dt.timezone.utc).strftime("%Y-%m-%d"),
                },
                indent=2,
            ),
        )

        # Mark cleared=true ONLY when strictly CC0 / PDM / CC-BY WITH non-empty proof URL
        can_clear = lkind in {"cc0", "public_domain", "cc_by"} and bool(proof_url)
        if can_clear:
            clear_global_library_asset(
                f"sfx/sourced/{dest.name}",
                license_kind=lkind,
                source_url=proof_url,
                proof_file=proof_rel,
                cfg=cfg,
            )

        rec = {
            "file_path": str(dest),
            "rel_path": f"sfx/sourced/{dest.name}",
            "sfx_kind": sfx_kind,
            "source": cand.get("source"),
            "title": cand.get("title"),
            "license": cand.get("license"),
            "license_kind": lkind,
            "proof_url": proof_url,
            "proof_file": proof_rel,
            "attribution_text": cand.get("attribution_text"),
            "cleared": can_clear,
            "duration_sec": metrics.get("duration_sec") or cand.get("duration_sec"),
            "mean_volume_db": metrics.get("mean_volume_db"),
            "max_volume_db": metrics.get("max_volume_db"),
        }
        downloaded.append(rec)

        if project_dir is not None:
            attr_file = project_dir / "02_index" / "attributions.txt"
            attr_file.parent.mkdir(parents=True, exist_ok=True)
            with attr_file.open("a", encoding="utf-8") as afh:
                afh.write(f"sfx:{dest.name} | {rec['license']} | {rec['attribution_text']}\n")

    return {
        "ok": len(downloaded) > 0,
        "query": query,
        "openverse_candidates": len(ov_hits),
        "freesound_skipped_no_key": fs_skipped,
        "freesound_candidates": len(fs_hits),
        "downloaded": downloaded,
    }
