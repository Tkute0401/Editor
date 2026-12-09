# Video Editor — QUICK FIXES + REVIEW SHEET Report

**Generated:** 2026-12-06  
**Workspace:** `c:\Users\Kutet\Downloads\Projects\Digital Supremacy`  
**Backup Snapshot:** `.video_editor_storage/backups/quickfix_20261206_191659/` (`76` files; existing projects `codehub-reel-v5`, `trade-with-edge`, `trade-with-edge-eval` preserved non-destructively)  
**Test Suite Result (post-final edit):** **74 passed, 0 failed** in `123.29s (0:02:03)`  
**Preflight Check:** `[INFO] 3-way video-editor SKILL.md SHA-256 parity verified.`  
**Secret Leak Scan:** `SECRET_LEAK_SCAN_COUNT: 0 []` (never printing values; `CLOUDFLARE_ACCOUNT_ID` and `CLOUDFLARE_API_TOKEN` referenced strictly by variable name)  
**Graphics Review Folder:** [05_research/GRAPHICS_REVIEW/](file:///C:/Users/Kutet/Downloads/Projects/Digital%20Supremacy/05_research/GRAPHICS_REVIEW/)

---

## 1. Cloudflare FLUX.1-schnell Live Check, Counter Fix & Depth Parallax 2.5D

### Schema & Counter Bug Fix (`tools/video_editor/llm_router.py`, `tools/video_editor/broll_sourcing.py`)
- **Live Schema Verified (0 neurons):** Queried `/ai/models/schema?model=@cf/black-forest-labs/flux-1-schnell` (`HTTP 200`):
  - `required: ["prompt"]`, `properties: {"prompt": {minLength:1, maxLength:2048}, "steps": {integer, max:8}}`, `additionalProperties: false`.
  - **Max Portrait Size Accepted:** `@cf/black-forest-labs/flux-1-schnell` on Cloudflare Workers AI rejects explicit `width` / `height` keys (`additionalProperties: false`) and generates natively at `1024x1024`. Our router strips `width`/`height` for `flux-1-schnell`, sends `steps=4`, and `generate_cloudflare_flux_broll` cover-crops the `1024x1024` still through Depth Anything V2 SMALL + OpenCV `cv2.remap` (`motion_scale=1.12`) into a `576x1024` (`9:16`) portrait clip.
- **Neuron Counter Bug Fixed:** Previously `_reserve_quota` incremented `cloudflare_neurons_today` BEFORE resolving `CLOUDFLARE_ACCOUNT_ID` or receiving API acceptance. Now:
  1. Account ID resolution and headroom checks run read-only first (`_has_quota_headroom`).
  2. `cloudflare_neurons_today` / `cloudflare_text_neurons_today` and `counts["cloudflare"]` increment strictly **after** a Cloudflare HTTP request is sent and accepted (`2xx` with valid result); `missing_cloudflare_account_id`, local validation failures, and `4xx`/`5xx` errors charge `0.0` neurons.

### Single Live Run Result (1 Image Used Today, Limit <= 3)
- **Model:** `@cf/black-forest-labs/flux-1-schnell` (`steps=4`)
- **API Native Image Size:** `1024x1024` -> **Parallax 2.5D Output Size:** `576x1024` (`3.0s`, `30fps`, `still_motion_scale=1.12`, `motion_score=2.13`)
- **Measured Neurons:** `neurons_before: 0.0` -> `neurons_after: 57.6` (`neurons_used: 57.6`)
- **Saved Still Image:** `.video_editor_storage/projects/trade-with-edge-eval/temp/stock_001_flux.jpg`
- **Saved 3s Parallax Clip:** `.video_editor_storage/projects/trade-with-edge-eval/01_input/broll_stock/stock_001.mp4`
- **Saved 3 Frames (also copied into `GRAPHICS_REVIEW/flux_parallax_frames/`):**
  - `.video_editor_storage/projects/trade-with-edge-eval/05_research/frames/stock_001_start.jpg`
  - `.video_editor_storage/projects/trade-with-edge-eval/05_research/frames/stock_001_mid.jpg`
  - `.video_editor_storage/projects/trade-with-edge-eval/05_research/frames/stock_001_end.jpg`

---

## 2. Coverr Disabled Lock

- `licenses/coverr.md` remains `COVERR_TERMS_CONFIRMED=false` and `tools/video_editor/broll_sources.json` keeps `"id": "coverr", "enabled": false`.
- Added defensive `enforce_terms_gate=True` inside `stock_finder._search_coverr` so direct calls also return `[]` while `COVERR_TERMS_CONFIRMED=false`.
- `tools/video_editor/tests/test_quickfixes.py::test_coverr_never_called_while_terms_confirmed_false` PASSED — proves neither `_search_coverr`, nor `fetch_stock_broll`, nor `source_broll_for_beats` makes any HTTP call to `coverr.co` even when `COVERR_API_KEY` is configured.

---

## 3. Live Open Stock Smoke (`archive_org`, `nasa`, `wikimedia`)

- **Query Tested (from `trade-with-edge` beat 2):** `"stock market trading"` (`max 3` metadata fetches, `max 2` downloads cap per source, sequential).
- **Plain Summary:** Nothing useful was usable for portrait `9:16` client delivery from this live financial query across the 3 free open archives (`0` accepted clips downloaded; `0` frames extracted for external downloads because every candidate was blocked by missing rights, non-commercial/SA license, `0` NASA results, or multi-hundred-MB oversized raw video).

| Source | Candidate ID / Title | License Classification | Resolution / Size | Usage Mode | Accepted? | Reason |
|---|---|---|---|---|---|---|
| `archive_org` | `youtube-D_wAtaBXbMs` ("DANGER! Bitcoin Heading To New Lows...") | `missing_rights` | unknown (not downloaded) | `N/A` | **Rejected** | Missing `licenseurl` / rights tag + YouTube mirror |
| `archive_org` | `youtube-No9yQwfrWho` ("Common Law Versus Conquest") | `missing_rights` | unknown (not downloaded) | `N/A` | **Rejected** | Missing `licenseurl` / rights tag + YouTube mirror |
| `archive_org` | `youtube-CyR3IaAkfPA` ("WE'RE IN DANGER...") | `missing_rights` | unknown (not downloaded) | `N/A` | **Rejected** | Missing `licenseurl` / rights tag + YouTube mirror |
| `nasa` | *(none)* | `N/A` | `N/A` | `N/A` | **Rejected** | `0` video hits from `images-api.nasa.gov` for `"stock market trading"` |
| `wikimedia` | `167023012` ("File:Commerce Secretary Testifies on Trump's 2026 Budget Req") | `Public domain -> Public Domain` | `1024x576` (`1064.82 MB`) | `pip` | **Rejected** | `1064.82 MB > 50 MB` smoke download cap (plus low-res landscape C-SPAN hearing) |
| `wikimedia` | `176341385` ("File:Hu Chenfeng recalling his early experience...") | `Public domain -> Public Domain` | `1280x720` (`162.89 MB`) | `pip` | **Rejected** | `162.89 MB > 50 MB` smoke download cap & talking head |
| `wikimedia` | `124543990` ("File:Wie funktionieren ETFs? Gut zu wissen - Tagesschau.webm") | `CC BY-SA 4.0 -> rejected_cc_sa` | `1280x720` (`3.92 MB`) | `pip` | **Rejected** | `REJECTED_LICENSE: CC BY-SA 4.0` (ShareAlike disallowed) |

---

## 4. Automated Audio Sourcing (`Openverse Audio API` + Optional `Freesound`)

### Changes (`tools/video_editor/stock_finder.py`, `tools/video_editor/config.py`)
- **Openverse Audio (`_search_openverse_audio`):** Queries `https://api.openverse.org/v1/audio/` with `license_type=commercial` and `license=cc0,pdm,by`, enforces `classify_open_license` locally (strictly `cc0`, `public_domain`, `cc_by`; rejects `nc`/`nd`/`sa`), sequential pacing, and 24h cache in `.video_editor_storage/audio_cache/openverse/`.
- **Freesound (`_search_freesound_audio`):** Checks `FREESOUND_API_KEY` (`NOT AVAILABLE` in `.env` — skips silently without error); accepts CC0/CC-BY only when set.
- **Beat SFX Needs (`derive_sfx_needs_for_beats`):** Mapped beat treatments (`flow_diagram -> riser`, `order_flow_ladder -> tick`, `breakout_volume/candles_draw/liquidity_zone -> hit`, `scanner_line -> riser`, `icon_pop/checklist_reveal -> pop`, `kinetic_text_bg -> click`).
- **Auto-Clearing & Ledger (`source_sfx_audio`, `write_license_ledger`):** Measures `duration_sec` and `mean_volume_db`/`max_volume_db` via FFmpeg `volumedetect`, saves license proof JSON in `.video_editor_storage/global_library/proofs/`, marks `cleared=true` in `LICENSE_REGISTRY.csv` ONLY when license is `cc0`/`public_domain`/`cc_by` AND proof URL exists, and populates `attribution_text` in `04_output/LICENSE_LEDGER.csv`.

### Live Audio Smoke Result (`openverse_audio`: 1 Search, 2 Downloads; `freesound`: Skipped Silently)
- **`freesound_skipped_no_key`:** `true` (`FREESOUND_API_KEY` absent from `.env`, `0` candidates, no errors)
- **`openverse_candidates`:** `6` filtered candidates returned for `"whoosh transition"` (`license_type=commercial`)
- **Downloaded File 1:** `sfx/sourced/whoosh_openverse_audio_6c330539-3b12-49e2-bea6-d358469aa150.mp3`
  - **Duration:** `8.67s` | **Loudness (`volumedetect`):** `mean=-17.8 dB`, `max=-0.3 dB`
  - **License:** `CC-BY` (`cc_by`), `cleared=true`
  - **Proof URL:** `https://freesound.org/people/tyops/sounds/275145`
  - **Attribution:** `"Suspense Whoosh/Transition 01" by tyops is licensed under CC BY 4.0. To view a copy of this license, visit https://creativecommons.org/licenses/by/4.0/.`
- **Downloaded File 2:** `sfx/sourced/whoosh_openverse_audio_9b44ac74-39cd-4fbe-b294-14a0141a4212.mp3`
  - **Duration:** `2.0s` | **Loudness (`volumedetect`):** `mean=-14.4 dB`, `max=-0.5 dB`
  - **License:** `CC-BY` (`cc_by`), `cleared=true`
  - **Proof URL:** `https://freesound.org/people/tyops/sounds/275143`
  - **Attribution:** `"Suspense Whoosh/Transition" by tyops is licensed under CC BY 4.0. To view a copy of this license, visit https://creativecommons.org/licenses/by/4.0/.`
- **Ledger Verified:** Written cleanly to `.video_editor_storage/projects/trade-with-edge-eval/04_output/LICENSE_LEDGER.csv` (`ledger_blockers: []`).

---

## 5. Planner Fixes (`tools/video_editor/planner.py`, `tools/video_editor/visual_treatments.json`)

- **Sub-beat Segmentation (`_subsegment_beat`):** Splits every beat `> 4.0s` into `2.0–4.0s` visual units snapped near word boundaries (`fullscreen` capped strictly `<= 4.0s`; alternates `split_top_graphic`, `pip_graphic`, `punch_in`/`alternate_crop`, `kinetic_text_bg`, and templates).
- **Speaker Visibility Gate (`>= 40%`):** Tracks running non-fullscreen duration (`speaker_visible_sec / total_duration_sec`) and auto-adjusts fullscreen slots when needed.
- **English + Hinglish Content-Word Anchor Stoplist:** Excludes English & Hinglish function words (`hamare, ke, mein, hai, aur, ko, se, ka, ki, the, and, ...`) and picks domain keywords, numbers, nouns, or verbs. *(Note surfaced from eval output: `beat_05_03` matched `"abhi"` from `cta_action` catalog keywords in `visual_treatments.json` — valid catalog CTA cue `"now"`, not in function-word stoplist.)*
- **"No Flat Hold" Metric (`measure_no_flat_hold`):** Evaluates 1-second bins across the planned timeline and fails if any `3s` window lacks visual change.

### Re-Run on `trade-with-edge-eval` (`05_research/BROLL_SHORTLIST.md`)
- **`raw_beats_count`:** `9` -> **Sub-beats (`beats_count`):** `16` (each `2.20s–4.00s`)
- **Speaker Visible:** **`28.02s / 48.45s = 57.83%`** (`speaker_gate_passed: true`, threshold `>= 40.0%`)
- **No Flat Hold (`>= 3s`):** **`flat_holds_over_3s: 0` (`no_flat_hold_passed: true`)**
- **Treatment Types (`4`):** `['generated_chart', 'generated_diagram', 'generated_kinetic_card', 'licensed_stock']`

```text
  beat_01_01 (17.05s-19.83s, 2.78s): licensed_stock | mode=pip | spk_vis=True | tpl=None | anchor=Institutional
  beat_01_02 (19.83s-22.15s, 2.32s): generated_diagram | mode=split_top_graphic | spk_vis=True | tpl=flow_diagram | anchor=institutional
  beat_02_01 (26.90s-29.38s, 2.48s): generated_chart | mode=fullscreen | spk_vis=False | tpl=order_flow_ladder | anchor=order flow
  beat_02_02 (29.38s-31.85s, 2.47s): generated_chart | mode=split_top_graphic | spk_vis=True | tpl=breakout_volume | anchor=buying
  beat_03_01 (39.15s-41.35s, 2.20s): generated_diagram | mode=fullscreen | spk_vis=False | tpl=scanner_line | anchor=chart
  beat_03_02 (41.35s-44.00s, 2.65s): generated_diagram | mode=split_top_graphic | spk_vis=True | tpl=heatmap_grid | anchor=study
  beat_04_01 (49.25s-53.15s, 3.90s): generated_chart | mode=fullscreen | spk_vis=False | tpl=candles_draw | anchor=price
  beat_05_01 (57.70s-60.15s, 2.45s): generated_diagram | mode=pip_graphic | spk_vis=True | tpl=checklist_reveal | anchor=terms
  beat_05_02 (60.15s-64.00s, 3.85s): generated_kinetic_card | mode=split_top_graphic | spk_vis=True | tpl=kinetic_text_bg | anchor=chart
  beat_05_03 (64.00s-66.45s, 2.45s): generated_diagram | mode=fullscreen | spk_vis=False | tpl=icon_pop | anchor=abhi
  beat_06_01 (70.65s-74.20s, 3.55s): generated_chart | mode=pip_graphic | spk_vis=True | tpl=liquidity_zone | anchor=educational
  beat_07_01 (78.35s-81.60s, 3.25s): generated_diagram | mode=fullscreen | spk_vis=False | tpl=scanner_line | anchor=concept
  beat_08_01 (85.25s-89.20s, 3.95s): generated_diagram | mode=split_top_graphic | spk_vis=True | tpl=heatmap_grid | anchor=chart
  beat_09_01 (92.40s-95.15s, 2.75s): generated_kinetic_card | mode=fullscreen | spk_vis=False | tpl=kinetic_text_bg | anchor=click
  beat_09_02 (95.15s-99.15s, 4.00s): generated_diagram | mode=split_top_graphic | spk_vis=True | tpl=icon_pop | anchor=chart
  beat_09_03 (99.15s-102.55s, 3.40s): generated_kinetic_card | mode=fullscreen | spk_vis=False | tpl=kinetic_text_bg | anchor=join
```

---

## 6. Review Sheets (`05_research/GRAPHICS_REVIEW/`)

All review assets verified on disk and visually inspected:
- **(a) Per-template 3-frame contact sheets (`360px` wide per frame, labeled with template name + timestamps `t=0.40s / 2.00s / 3.60s`):** 11 sheets (`candles_draw_sheet.jpg`, `liquidity_zone_sheet.jpg`, `breakout_volume_sheet.jpg`, `order_flow_ladder_sheet.jpg`, `flow_diagram_sheet.jpg`, `ticker_counter_sheet.jpg`, `heatmap_grid_sheet.jpg`, `scanner_line_sheet.jpg`, `checklist_reveal_sheet.jpg`, `icon_pop_sheet.jpg`, `kinetic_text_bg_sheet.jpg`).
- **(b) Master sheet combining all 11 templates:** [MASTER_SHEET.jpg](file:///C:/Users/Kutet/Downloads/Projects/Digital%20Supremacy/05_research/GRAPHICS_REVIEW/MASTER_SHEET.jpg) (`878,249` bytes).
- **(c) Full-resolution `1080x1920` mid-frames (`t=2.00s`):** 11 JPEGs (`<template>_mid_1080x1920.jpg`).
- **(d) FLUX parallax frames & sheet:** [flux_parallax_sheet.jpg](file:///C:/Users/Kutet/Downloads/Projects/Digital%20Supremacy/05_research/GRAPHICS_REVIEW/flux_parallax_sheet.jpg) + `flux_parallax_frames/` (`stock_001_start.jpg`, `stock_001_mid.jpg`, `stock_001_end.jpg`).
- **Visual Observation:** `flux_parallax_sheet.jpg` shows clean emerald wave depth parallax across all 3 timestamps; `MASTER_SHEET.jpg` confirms crisp motion/progression across all 11 templates. Minor UI polish note noticed on visual inspection: the `"PRICE STRUCTURE • SYNTHETIC"` sub-chip border slightly narrows around the trailing `"SYNTHETIC"` letters in `candles_draw_sheet.jpg`.

---

## 7. Preflight & Full Test Suite Output (Post-Final Edit)

### Preflight
```text
[INFO] Storage OK: C:\Users\Kutet\Downloads\Projects\Digital Supremacy\.video_editor_storage (343.09 GB free >= 5.0 GB gate).
[INFO] Hardware: CPU-only mode active (Whisper=medium/int8, threads=8; VoxCPM capped <=800 chars/pass).
[INFO] FFmpeg OK: C:\Users\Kutet\Downloads\Projects\Digital Supremacy\.video_editor_storage\tools_cache\bin\ffmpeg.exe
[INFO] Stock APIs: PEXELS_API_KEY and PIXABAY_API_KEY not set (optional). Stage 2 council will use Drive/local B-roll + motion cards.
[INFO] Remotion ready (@remotion/cli 4.0.242, browser=msedge.exe) under Node.
[INFO] 3-way video-editor SKILL.md SHA-256 parity verified.
```

### Full Test Suite (`.video_editor_storage\.venv\Scripts\python.exe -m pytest -v`)
```text
============================= test session starts =============================
platform win32 -- Python 3.12.10, pytest-9.2.0, pluggy-1.7.0 -- C:\Users\Kutet\Downloads\Projects\Digital Supremacy\.video_editor_storage\.venv\Scripts\python.exe
cachedir: .pytest_cache
rootdir: C:\Users\Kutet\Downloads\Projects\Digital Supremacy
configfile: pytest.ini
testpaths: tests, tools/video_editor/tests
plugins: anyio-4.16.0
collecting ... collected 74 items

tests/test_video_editor_golden.py::test_golden_e2e_synthetic_render_verification PASSED [  1%]
tests/test_video_editor_golden.py::test_golden_e2e_gif_quote_xfade_lightleak_render PASSED [  2%]
tests/test_video_editor_unit.py::test_blueprint_rejects_reference_clip_in_cuts_and_brolls PASSED [  4%]
tests/test_video_editor_unit.py::test_time_remap_handles_cuts_reordering_and_speed PASSED [  5%]
tests/test_video_editor_unit.py::test_escape_ass_text_and_write_subtitles PASSED [  6%]
tests/test_video_editor_unit.py::test_validate_public_url_allowlist PASSED [  8%]
tests/test_video_editor_unit.py::test_ingest_local_path_sanitizes_ids_and_preserves_display_label PASSED [  9%]
tests/test_video_editor_unit.py::test_cache_key_changes_when_brief_or_media_changes PASSED [ 10%]
tests/test_video_editor_unit.py::test_voxcpm_confirmation_gate_and_chunking PASSED [ 12%]
tests/test_video_editor_unit.py::test_render_edit_summary_and_secret_redaction PASSED [ 13%]
tests/test_video_editor_unit.py::test_skill_parity_sync_helper PASSED    [ 14%]
tests/test_video_editor_unit.py::test_motion_analyzer_detects_cuts_and_rejects_slate PASSED [ 16%]
tests/test_video_editor_unit.py::test_track_burned_captions_and_gif_quote_ingest PASSED [ 17%]
tests/test_video_editor_unit.py::test_audio_beat_detection_and_snap PASSED [ 18%]
tests/test_video_editor_unit.py::test_brand_intel_quarantine_and_profile_extraction PASSED [ 20%]
tests/test_video_editor_unit.py::test_schemas_v2_scenes_and_keyframes PASSED [ 21%]
tests/test_video_editor_unit.py::test_v2_schemas_and_image_uri_resolver PASSED [ 22%]
tests/test_video_editor_unit.py::test_global_library_resolvers_and_search PASSED [ 24%]
tests/test_video_editor_unit.py::test_anchor_phrase_resolution_and_pre_spoken_warning PASSED [ 25%]
tests/test_video_editor_unit.py::test_planner_scaffolds_draft_and_timeline_words PASSED [ 27%]
tests/test_video_editor_unit.py::test_planner_surgical_word_trimming_cold_open_and_organic_sfx PASSED [ 28%]
tests/test_video_editor_unit.py::test_v4_visual_qa_overlay_safety_and_compact_toasts PASSED [ 29%]
tests/test_video_editor_unit.py::test_creative_gates_beat_sheet_srt_and_watermark_zones PASSED [ 31%]
tools/video_editor/tests/test_foundation_phase0.py::test_collect_runtime_versions PASSED [ 32%]
tools/video_editor/tests/test_foundation_phase0.py::test_smoke_project_renders_and_verifies PASSED [ 33%]
tools/video_editor/tests/test_foundation_phase1.py::test_disallowed_openrouter_and_unlisted_models_refused PASSED [ 35%]
tools/video_editor/tests/test_foundation_phase1.py::test_local_only_blocks_all_hosted_calls PASSED [ 36%]
tools/video_editor/tests/test_foundation_phase1.py::test_openrouter_cap_40_and_quota_exhaustion PASSED [ 37%]
tools/video_editor/tests/test_foundation_phase1.py::test_cache_hit_and_prompt_not_logged_by_default PASSED [ 39%]
tools/video_editor/tests/test_foundation_phase1.py::test_circuit_breaker_and_paid_only_exclusion PASSED [ 40%]
tools/video_editor/tests/test_foundation_phase2.py::test_align_corrected_text_synthetic_and_captions PASSED [ 41%]
tools/video_editor/tests/test_foundation_phase2.py::test_hinglish_prompt_includes_brand_terms PASSED [ 43%]
tools/video_editor/tests/test_foundation_phase2.py::test_save_raw_transcript_never_overwrites PASSED [ 44%]
tools/video_editor/tests/test_foundation_phase2.py::test_merge_chunked_segments_and_urdu_check PASSED [ 45%]
tools/video_editor/tests/test_foundation_phase2.py::test_local_fallback_respects_env_and_small_only_on_memory_error PASSED [ 47%]
tools/video_editor/tests/test_foundation_phase2.py::test_align_devanagari_whisper_words_to_roman_hinglish PASSED [ 48%]
tools/video_editor/tests/test_foundation_phase3.py::test_portrait_crop_rule_and_hard_rejects PASSED [ 50%]
tools/video_editor/tests/test_foundation_phase3.py::test_still_motion_gate_rejects_6pct_allows_10pct PASSED [ 51%]
tools/video_editor/tests/test_foundation_phase3.py::test_manual_drop_folder_reads_sources_csv_and_blocks_unknown PASSED [ 52%]
tools/video_editor/tests/test_foundation_phase3.py::test_render_blocker_refuses_trade_with_edge_broll_002 PASSED [ 54%]
tools/video_editor/tests/test_foundation_phase3.py::test_beat_sourcing_plan_and_shortlist PASSED [ 55%]
tools/video_editor/tests/test_foundation_phase4.py::test_generate_license_registry_and_flag_suspicious_names PASSED [ 56%]
tools/video_editor/tests/test_foundation_phase4.py::test_audit_used_assets_for_risk_writes_asset_risk_md PASSED [ 58%]
tools/video_editor/tests/test_foundation_phase5.py::test_review_blueprint_pacing_counts_parallax_screen_zoom_split_screen PASSED [ 59%]
tools/video_editor/tests/test_foundation_phase5.py::test_yunet_onnx_replaces_cascade_and_reports_unavailable_offline PASSED [ 60%]
tools/video_editor/tests/test_foundation_phase5.py::test_replace_with_retry_retries_winerror_5 PASSED [ 62%]
tools/video_editor/tests/test_foundation_phase5.py::test_https_urllib_context_uses_truststore_or_certifi PASSED [ 63%]
tools/video_editor/tests/test_foundation_phase5.py::test_workflow_and_both_skill_md_match_code PASSED [ 64%]
tools/video_editor/tests/test_foundation_phase5.py::test_skill_drift_normalizes_crlf_lf_and_trailing_whitespace PASSED [ 66%]
tools/video_editor/tests/test_quickfixes.py::test_cloudflare_neurons_only_counted_when_sent_and_accepted PASSED [ 67%]
tools/video_editor/tests/test_quickfixes.py::test_coverr_never_called_while_terms_confirmed_false PASSED [ 68%]
tools/video_editor/tests/test_quickfixes.py::test_openverse_audio_and_freesound_gating_plus_clearing PASSED [ 70%]
tools/video_editor/tests/test_quickfixes.py::test_planner_subbeats_speaker_40pct_hinglish_anchors_and_flat_hold PASSED [ 71%]
tools/video_editor/tests/test_supply_phase0.py::test_key_rotation_off_by_default_and_enabled_only_with_env PASSED [ 72%]
tools/video_editor/tests/test_supply_phase0.py::test_ping_caches_24h_limits_openrouter_once_per_day_and_skips_paid_only_7d PASSED [ 74%]
tools/video_editor/tests/test_supply_phase1.py::test_models_registry_licenses_and_size_under_600mb PASSED [ 75%]
tools/video_editor/tests/test_supply_phase1.py::test_broll_sourcing_runs_local_clip_first_and_only_finalists_to_vision PASSED [ 77%]
tools/video_editor/tests/test_supply_phase1.py::test_parallax_25d_opencv_remap_requires_10pct_and_produces_video PASSED [ 78%]
tools/video_editor/tests/test_supply_phase1.py::test_real_clip_scoring_benchmark PASSED [ 79%]
tools/video_editor/tests/test_supply_phase2.py::test_broll_sources_registry_and_licenses_md PASSED [ 81%]
tools/video_editor/tests/test_supply_phase2.py::test_sources_assist_verify_and_clip_cafe_blocker PASSED [ 82%]
tools/video_editor/tests/test_supply_phase3.py::test_open_license_accept_reject_rules_and_metadata_gates PASSED [ 83%]
tools/video_editor/tests/test_supply_phase3.py::test_low_res_forced_overlay_or_pip_and_rate_budget PASSED [ 85%]
tools/video_editor/tests/test_supply_phase3.py::test_framed_landscape_1920x1080_renders_1080x1920_no_upscale PASSED [ 86%]
tools/video_editor/tests/test_supply_phase3c.py::test_phase3c_sources_registered_and_coverr_terms_gate PASSED [ 87%]
tools/video_editor/tests/test_supply_phase3c.py::test_coverr_hourly_cap_and_portrait_filter PASSED [ 89%]
tools/video_editor/tests/test_supply_phase3c.py::test_pixabay_skips_silently_when_unset_and_caches_24h PASSED [ 90%]
tools/video_editor/tests/test_supply_phase3c.py::test_cloudflare_neurons_cap_paid_only_and_parallax_gate PASSED [ 91%]
tools/video_editor/tests/test_supply_phase4.py::test_ticker_counter_blocks_without_facts_json_and_passes_with_sourced_fact PASSED [ 93%]
tools/video_editor/tests/test_supply_phase4.py::test_graphic_brand_disclaimer_and_procedural_render PASSED [ 94%]
tools/video_editor/tests/test_supply_phase4.py::test_treatment_ladder_zero_manual_drops_no_flat_holds_and_variety PASSED [ 95%]
tools/video_editor/tests/test_supply_phase5.py::test_excluded_flag_set_and_resolvers_skip_excluded PASSED [ 97%]
tools/video_editor/tests/test_supply_phase5.py::test_library_clear_marks_cleared_and_resolver_prefers_cleared PASSED [ 98%]
tools/video_editor/tests/test_supply_phase5.py::test_client_delivery_blocks_unknown_license_while_default_warns PASSED [100%]

======================= 74 passed in 123.29s (0:02:03) ========================
```
