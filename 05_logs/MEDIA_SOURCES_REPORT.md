# MEDIA SOURCES, API KEYS & GETTY MCP INTEGRATION REPORT (`tools/video_editor`)

- **Date:** 2026-12-08
- **Backup Snapshot:** `.video_editor_storage/backups/media_sources_20261208_104012/` (`.env`, `.env.example`, `C:\Users\Kutet\.gemini\antigravity\mcp_config.json`, `SYSTEM_CHANGES.md`, `tools/video_editor/`)
- **Secret-Leak Scan:** `0` matches across `tools/video_editor/` and `05_logs/`
- **Previous Pass Report:** [FRAGMENT_REPORT.md](file:///c:/Users/Kutet/Downloads/Projects/Digital%20Supremacy/05_logs/FRAGMENT_REPORT.md) (`trade-with-edge-v5` at [final_ready.mp4](file:///c:/Users/Kutet/Downloads/Projects/Digital%20Supremacy/.video_editor_storage/projects/trade-with-edge-v5/04_output/final_ready.mp4))

---

## 1. Environment & Credential Configuration

Stored provided credentials cleanly in [`.env`](file:///c:/Users/Kutet/Downloads/Projects/Digital%20Supremacy/.env) (never echoed or committed) and documented placeholders in [`.env.example`](file:///c:/Users/Kutet/Downloads/Projects/Digital%20Supremacy/.env.example):

- `GIPHY_API_KEY` (configured: `true`)
- `UNSPLASH_ACCESS_KEY` (configured: `true`)
- `UNSPLASH_SECRET_KEY` (configured: `true`)
- `IMGFLIP_API_KEY` (configured: `true`)

Updated config loading and secret scrubbing in [config.py](file:///c:/Users/Kutet/Downloads/Projects/Digital%20Supremacy/tools/video_editor/config.py) (`EditorConfig`, `load_config()`, `redact_secrets()`), key reporting in [broll_sourcing.py](file:///c:/Users/Kutet/Downloads/Projects/Digital%20Supremacy/tools/video_editor/broll_sourcing.py) (`STOCK_KEY_NAMES`, `check_stock_api_keys()`), and env key visibility in [llm_router.py](file:///c:/Users/Kutet/Downloads/Projects/Digital%20Supremacy/tools/video_editor/llm_router.py) (`inspect_env_key_names()`).

---

## 2. Media Adapters & Domain Allowlists

Updated `ALLOWED_DOWNLOAD_DOMAINS` in [config.py](file:///c:/Users/Kutet/Downloads/Projects/Digital%20Supremacy/tools/video_editor/config.py) (`api.unsplash.com`, `images.unsplash.com`, `picsum.photos`, `fastly.picsum.photos`, `api.imgflip.com`, `i.imgflip.com`), registered sources in [broll_sources.json](file:///c:/Users/Kutet/Downloads/Projects/Digital%20Supremacy/tools/video_editor/broll_sources.json), and implemented adapters in [stock_finder.py](file:///c:/Users/Kutet/Downloads/Projects/Digital%20Supremacy/tools/video_editor/stock_finder.py):

| Source | Endpoint / Mode | Live Probe Status | Integration Details | License / Risk Classification |
|---|---|---|---|---|
| **Unsplash** | `https://api.unsplash.com/search/photos` | `200 OK` (Demo tier: `50` req/hr) | `_search_unsplash_photos()` + `_trigger_unsplash_download()`; excludes Unsplash+ (`premium=True` / `plus.unsplash.com`), caches searches `24h`, records `hotlink_url`, preserves `"Photo by {photographer} on Unsplash"` + referral UTM links, triggers `links.download_location` with `Client-ID` upon download | `royalty_free` (`Unsplash License`, https://unsplash.com/license) |
| **GIPHY** | `https://api.giphy.com/v1/gifs/search` | `200 OK` | Existing `_search_giphy_gifs()` now active with `GIPHY_API_KEY`; registered in `broll_sources.json` | `editorial_meme` (`GIPHY Terms`, rights check needed for paid ads) |
| **Imgflip** | `https://api.imgflip.com/get_memes` | `200` (`/get_memes`, `100` memes); `/search_memes` gated to API Premium | `_search_imgflip_memes()` uses `24h`-cached `/get_memes` catalog + keyword token scoring (gated behind `include_imgflip=True` in `fetch_stock_broll()`) | `editorial_meme`, `risk=third_party_meme_unverified` (`https://imgflip.com/terms`) |
| **Lorem Picsum** | `https://picsum.photos/v2/list` | `200 OK` (`0` API keys required) | `_search_picsum_photos()` (`24h`-cached curated list; `1080x1920` portrait / `1920x1080` landscape URLs; opt-in via `include_picsum=True` because `/v2/list` has no keyword filter) | `royalty_free` (`Unsplash License (via Picsum)`, `https://picsum.photos/`) |
| **Getty Images MCP** | `https://mcp.gettyimages.com/v1` | `401 Unauthorized` (`403` on `.well-known`) | Registered `"getty-images"` (`serverUrl`) in [mcp_config.json](file:///C:/Users/Kutet/.gemini/antigravity/mcp_config.json) and `getty_images_mcp` (`enabled: false`) in `broll_sources.json` | `paid_enterprise_subscription` — requires Getty enterprise OAuth / API-key headers; watermarked comps forbidden |

---

## 3. Unsplash Production Application Status

In reference to Unsplash's **Apply for production** checklist:
- `stock_finder.py` now records `hotlink_url`, calls `links.download_location` on photo download, uses app identifier `digital_supremacy_video_editor` (distinct from "Unsplash"), and stores `"Photo by {photographer} on Unsplash"` referral attribution strings in `attributions.txt` and `LICENSE_LEDGER.csv`.
- Remaining user action if upgrading above `50 req/hr` Demo limits: submit the application form with app description and attribution screenshots/video, or rely on the built-in `24h` disk response cache under Demo limits.

---

## 4. Verification Results

- **Registry & Key Check (`load_config()`, `load_broll_sources()`):**
  - `check_stock_api_keys`: `GIPHY_API_KEY: True`, `UNSPLASH_ACCESS_KEY: True`, `IMGFLIP_API_KEY: True`, `PEXELS_API_KEY: False`, `PIXABAY_API_KEY: False`, `TENOR_API_KEY: False`.
  - `load_broll_sources`: `unsplash: True`, `picsum: True`, `giphy: True`, `imgflip: True`, `getty_images_mcp: False`, `coverr: False`.
- **Unit Test Suite (`pytest` after final edits):**
  - [test_media_sources_extra.py](file:///c:/Users/Kutet/Downloads/Projects/Digital%20Supremacy/tools/video_editor/tests/test_media_sources_extra.py), [test_quickfixes.py](file:///c:/Users/Kutet/Downloads/Projects/Digital%20Supremacy/tools/video_editor/tests/test_quickfixes.py), [test_supply_phase3.py](file:///c:/Users/Kutet/Downloads/Projects/Digital%20Supremacy/tools/video_editor/tests/test_supply_phase3.py), and [test_supply_phase3c.py](file:///c:/Users/Kutet/Downloads/Projects/Digital%20Supremacy/tools/video_editor/tests/test_supply_phase3c.py): **`14 passed in 28.86s`** (`0` failed, `0` skipped).
- **Previous Pass Reference (`trade-with-edge-v5`):**
  - Completed and verified prior to media-source additions in [FRAGMENT_REPORT.md](file:///c:/Users/Kutet/Downloads/Projects/Digital%20Supremacy/05_logs/FRAGMENT_REPORT.md) (`13/13 SCRIPTED PASS`, `0` fragments out of `31` caption events, `0` title overlaps across all 11 templates, `3 passed in 110.37s` in [test_fragment_fixes.py](file:///c:/Users/Kutet/Downloads/Projects/Digital%20Supremacy/tools/video_editor/tests/test_fragment_fixes.py), `106 passed` in the pre-media-additions full suite).

