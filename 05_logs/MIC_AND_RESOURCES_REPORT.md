# Mic-Aware Caption Lane Fix & Universal Resources Intake Report

## 1. Phase -1: Media-Source Hygiene & Secret Audit
- **Preflight Gate**: `python -m tools.video_editor.cli preflight` exited `0` (`331.64 GB free >= 5.0 GB`, CPU-only mode, 3-way `SKILL.md` parity verified).
- **Source Rules Enforced**:
  - `picsum`: disabled by default (`broll_sources.json` `enabled=false`, `load_broll_sources()` + `fetch_stock_broll()` gating).
  - `unsplash`: portrait orientation (`height > width`), `width >= 1080`, `parallax_25d` (`scale >= 1.10`) only, `40 req/hr` cap, `24h` cache, YuNet face + CLIP logo `needs_manual_clearance` flagging, and photographer attribution in `LICENSE_LEDGER.csv`.
  - `UNSPLASH_SECRET_KEY`: `0` runtime references across `tools/video_editor/*.py`.
- **Preserved Backup (`104012`) Secret-Bearing Files**: `.video_editor_storage/backups/media_sources_20261208_104012/` preserved untouched; secret-bearing files are `.env` and `mcp_config.json`.
- **Full Test Suite**:
  - Baseline pre-edits: `109 passed in 491.90s (0:08:11)` (`0` failed, `0` skipped).
  - Final post-edits (`pytest tests tools/video_editor/tests -v`): **`114 passed in 689.59s (0:11:29)`** (`0` failed, `0` skipped; includes `test_mic_and_resources.py` Phase 0 & Phase 1 tests).

---

## 2. Phase 0: Lav Mic Tracking, PiP Labels & Screen-Blend `glow_burst` (`trade-with-edge-v6`)
- **Backup**: `.video_editor_storage/backups/mic_resources_20261208_180313/` (`v1`–`v5`, `codehub-reel-v5`, and Arthenic untouched).
- **Baseline (`v5`) vs Fixed (`v6`)**:
  - `v5` `raw_001.mp4` 0.2s mic probe: `480/528` (`90.9%`) direct raw detections; across `163` speaker-visible caption frames in `v5/04_output/final_ready.mp4` (`117` un-occluded direct detections), `v5` had `32` raw mic touches and `42` `16px`-padded mic intersections (`8.6s -85.0px`, `13.0..14.0s -31..-44px`, `15.8..16.6s -1..-26px`, plus physical coverage at `0.43..2.94s`).
  - `v6` (`04_output/final_ready.mp4`, rendered with `--strict --client-delivery`, `38.167s`, `av_sync_delta_sec=0.0287`, `-14.0 LUFS`, `-1.0 dBFS`):
    - **0.2s Lav Mic Tracking**: `90.17%` direct template/blob raw sample coverage across `raw_001.mp4` (`100.0%` after `<=1.0s` linear interpolation & carry-forward).
    - **Render 5 fps Gate (`caption_5fps_audit`)**: `checked_frames=191`, `speaker_visible_caption_frames=163`, `face_cov=99.39%` (`1` carried, `0` missing), **`face_intersecting_frames=0`**, **`mic_cov=100.0%`**, **`mic_intersecting_frames=0`**, `min_mic_clearance_px=8.28px` (beyond `16px` padded mic box).
    - **`cli review --project trade-with-edge-v6 --local-only`**: **`SCRIPTED PASS` (`14/14` deterministic checks)**:
      - `text_face_overlap`: `face_cov=99.4%, min_face=1.0px, face_int=0, mic_cov=93.9%, min_mic=1.0px, mic_int=0`
      - `caption_occlusion`: `checked=190, fails=0, max_edge=2.28%, content_overlaps=0, face_inter=0`
      - `caption_fragmentation`: `events=41, fragments=0`
      - `ghost_all_transitions`: `checked=116, flagged=0`
      - `graphic_title_overlap`: `checked=6, failing=0`
      - `flash_white_recovery`: `checked=1, fails=0 (cut_7@18.22s, diff=0.33%)`
      - `glow_burst_halo`: `checked=1, fails=0 (cut_9@23.12s: edge_spike=0.0119, peak_edge_frac=0.0209, base_edge_frac=0.009, clip=0.0003, luma_lift=15.77)` via FFmpeg `gblur` + `blend=all_mode=screen` (`<= 0.20s`, no curves clipping)
      - `audio_boundaries`: `13/13 PASS`
    - **PiP `flow_diagram` (`stock_006`)**: updated to `"SMART MONEY"` / `"RETAIL"` (`min_text_px=142`, `min_text_px_at_final=58`).
    - **Deliverables**:
      - [final_ready.mp4](file:///C:/Users/Kutet/Downloads/Projects/Digital%20Supremacy/.video_editor_storage/projects/trade-with-edge-v6/04_output/final_ready.mp4)
      - [CAPTION_LANES.csv](file:///C:/Users/Kutet/Downloads/Projects/Digital%20Supremacy/.video_editor_storage/projects/trade-with-edge-v6/04_output/CAPTION_LANES.csv)
      - [caption_smallest_clearance_sheet.jpg](file:///C:/Users/Kutet/Downloads/Projects/Digital%20Supremacy/.video_editor_storage/projects/trade-with-edge-v6/05_research/caption_smallest_clearance_sheet.jpg)
      - [REVIEW.md](file:///C:/Users/Kutet/Downloads/Projects/Digital%20Supremacy/.video_editor_storage/projects/trade-with-edge-v6/04_output/REVIEW.md)

---

## 3. Phase 1: Universal Resources Intake & Catalog
- **Source Folder (`gdown` only)**: `https://drive.google.com/drive/folders/1hRPVbFSnMZCZP-z-0xTSnV-TYITWkL16?usp=sharing`
- **Local Intake Path**: `.video_editor_storage/global_library/universal_resources/_incoming/`
- **Truncation / Pagination Check**: `remote_listed=872` across `31` leaf directories (`exact_50_dirs=[]`, `truncated=False`).
- **Safety & Deduplication**:
  - `REJECTED_EXECUTABLES`: `1` (`Transition - pack - part 2/0ec25ce1c2c8057efe9e1dd40ff0a969.png - Shortcut.lnk`, NOT downloaded/executed/registered).
  - `NOT_USED_BY_PIPELINE`: `0` (`.aep/.prproj/.psd/.ai/.mogrt`); Skipped `>1 GB`: `0`; Download errors (upstream Drive 403/503): `4`.
  - Landed `867` files -> **`137` SHA-256 duplicates deduped** -> **`730` unique indexed files (`2118.05 MB`)**.
- **Unique Role Breakdown**:
  - `sfx`: `403`
  - `image_graphic`: `159`
  - `transition_overlay`: `109`
  - `font`: `22`
  - `broll_footage`: `20`
  - `other`: `11`
  - `music`: `6`
- **Exclusions & Licensing**:
  - **`16` items excluded (`excluded=true`)** for commercial/ripped patterns (`3` `ES_... SFX Producer`, `1` `y2mate.com`, `2` `—Pngtree—`, `10` `Free Download`); files preserved on disk.
  - All `730` items marked `license=UNKNOWN`, `cleared=false`, `risk=unverified_pack`, `safe_for_client_delivery=false` in `LICENSE_REGISTRY.csv` (`1083` total registry rows).
  - Registered into `effects_catalog.json` (`source="universal_resources"`, usable **only** with `--allow-unknown-license` when `--client-delivery` is off): **`20` transition overlays** (`>=1080x1920` no-upscale), **`20` SFX**, and **`6` music beds**.
- **Contact Sheets & Artifacts**:
  - `12` 6-frame contact sheets under `05_research/universal_resources_sheets/`.
  - [UNIVERSAL_RESOURCES_CATALOG.md](file:///C:/Users/Kutet/Downloads/Projects/Digital%20Supremacy/05_research/UNIVERSAL_RESOURCES_CATALOG.md)
  - [UNIVERSAL_RESOURCES_CATALOG.json](file:///C:/Users/Kutet/Downloads/Projects/Digital%20Supremacy/05_research/UNIVERSAL_RESOURCES_CATALOG.json)
  - [EXCLUDED_REPORT.md](file:///C:/Users/Kutet/Downloads/Projects/Digital%20Supremacy/05_research/EXCLUDED_REPORT.md)
  - [UNIVERSAL_RESOURCES_PROVENANCE.md](file:///C:/Users/Kutet/Downloads/Projects/Digital%20Supremacy/05_research/UNIVERSAL_RESOURCES_PROVENANCE.md)
