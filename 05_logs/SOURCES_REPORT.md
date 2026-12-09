# Video Editor Upgrade — SUPPLY PASS Report

**Generated:** 2026-12-06  
**Workspace:** `c:\Users\Kutet\Downloads\Projects\Digital Supremacy`  
**Backup Snapshot:** `.video_editor_storage/backups/supply_20261206_043419/` (`115` code & `global_library` small metadata files; existing projects `codehub-reel-v5` and `trade-with-edge` untouched)  
**Test Suite Result (post-final edit):** **70 passed, 0 failed** in `117.02s (0:01:57)`  
**Secret Leak Scan Result:** `SECRET_LEAK_SCAN_COUNT: 0 []` (`14` `.env` key/token values checked across code, docs, licenses, logs)  
**NOT AVAILABLE Count:** **10**

---

## Hard Rules & Environment Compliance

- **Zero Spend:** Verified. Only free-tier APIs/models used; billing never enabled; paid/stock sites never scraped or automated.
- **No Secrets Exposed:** `.gitignore` includes `.env`, `.venv/`, `.video_editor_storage/`, `projects/`, `tools_cache/`, `logs/`. All keys referenced strictly by variable NAME:
  - `VIDEO_EDITOR_STORAGE_ROOT`: configured (`True`)
  - `HF_HOME`: empty (`False`)
  - `HF_HUB_DISABLE_SYMLINKS`: configured (`True`)
  - `PEXELS_API_KEY`: empty in `.env` (`False`)
  - `PIXABAY_API_KEY`: empty in `.env` (`False`)
  - `WHISPER_MODEL_CPU`: `medium` (`True`)
  - `WHISPER_COMPUTE_CPU`: `int8` (`True`)
  - `WHISPER_CPU_THREADS`: `8` (`True`)
  - `GEMINI_API_KEY`: configured (`True`, 1 key)
  - `GEMINI_API_KEYS`: configured (`True`, 6 keys; rotation OFF by default, requires `KEY_ROTATION=1`)
  - `GROQ_API_KEYS`: configured (`True`, 4 keys; rotation OFF by default, requires `KEY_ROTATION=1`)
  - `OPENROUTER_API_KEY`: configured (`True`, 1 key)
  - `GIPHY_API_KEY`: absent (`False`)
  - `TENOR_API_KEY`: absent (`False`)
  - `COVERR_API_KEY`: configured (`True`, 1 key; `COVERR_TERMS_CONFIRMED=false` Demo tier gate active)
  - `CLOUDFLARE_API_TOKEN`: configured (`True`, 1 token)
  - `CLOUDFLARE_ACCOUNT_ID`: empty/absent (`False`)
- **Hardware Profile:** CPU-only laptop (`onnxruntime` `1.32.0`, `faster-whisper` `1.2.1`, no PyTorch, local models combined = `242.46 MB <= 600 MB`).
- **Remotion:** Untouched (no new Remotion features added).

---

## Phase 0 — Hygiene (`llm_router.py`, `transcribe`, `cli.py`)

### Key Changes
- **Key Rotation Default Off (`tools/video_editor/llm_router.py`):** `_pick_provider_key` uses `keys[0]` by default; multi-key rotation requires `KEY_ROTATION=1`. Documented notice that rotating keys across multiple accounts to bypass free-tier limits may violate provider Terms of Service.
- **`llm ping` Hygiene (`llm_router.py`, `cli.py`):** 24h health cache (`PING_CACHE_TTL_SEC = 86400`), OpenRouter pinged at most once per UTC day (`last_openrouter_ping_date`), and `paid_only` models skipped for 7 days (`PAID_ONLY_SKIP_SEC = 604800`, `skipped_reason: "paid_only_7d_cache"`).

### Local Whisper 30s Benchmark (`.video_editor_storage/temp/trade_30s.wav`)
- **Settings respected from `.env`:** `model=medium`, `compute=int8`, `threads=8`
- **Elapsed seconds:** `21.08s`
- **Peak RAM:** `1757.2 MB`
- **Script check:** `devanagari=False`, `urdu_arabic=False`, `language=hi (prob=1.0)`
- **Output excerpt:** `"Institutional footprints ke through market mein institutional participations ko study karna, aur order flow ke through buying and selling activity ko analyze karna. Aur order flow ke through real buying and selling activity ko analyze karna."`

### `llm usage` Output (Post Live Check)
```json
{
  "date": "2026-12-06",
  "caps": {
    "groq": 500,
    "gemini": 250,
    "openrouter": 40,
    "cloudflare": 120
  },
  "counts": {
    "groq": 0,
    "gemini": 0,
    "openrouter": 0,
    "cloudflare": 1
  },
  "success": {
    "groq": 0,
    "gemini": 0,
    "openrouter": 0,
    "cloudflare": 0
  },
  "failed": {
    "groq": 0,
    "gemini": 0,
    "openrouter": 0,
    "cloudflare": 1
  },
  "cache_hits": 0,
  "cloudflare_neurons_today": 57.6,
  "cloudflare_neuron_cap": 8000.0,
  "cloudflare_text_neurons_today": 0.0,
  "cloudflare_text_neuron_cap": 1500.0
}
```

### `llm ping` Summary (`model_health.json` after 24h/7d cache check on `2026-12-06T13:35:41Z`)
- **OK (cached 24h / verified):** `groq:whisper-large-v3`, `groq:whisper-large-v3-turbo`, `groq:openai/gpt-oss-20b`, `groq:openai/gpt-oss-120b`, `gemini:gemini-3.5-flash`, `gemini:gemini-3.5-flash-lite`, `openrouter:nvidia/nemotron-3.5-super-vl:free`
- **Paid-only skipped (7d cache):** `gemini:gemini-3.1-flash-image`, `gemini:gemini-3.1-flash-lite-image`, `gemini:gemini-2.5-flash-image` (`skipped_reason: "paid_only_7d_cache"`)
- **Transient / Unconfigured failures:** `gemini:gemini-3.8-flash` (`http_503`), `gemini:gemini-flash-latest` (`network_error: timed out`), `openrouter:google/gemma-4-31b-it:free` (`http_429` upstream), `cloudflare:*` (`missing_cloudflare_account_id`)

---

## Phase 1 — Small Local ONNX Models (`local_vision.py`, `broll_sourcing.py`, `render_ffmpeg.py`)

### Registered Models (`.video_editor_storage/models/MODELS.md`, Total `242.46 MB <= 600 MB`)
| Model | Files | License | Size | SHA-256 |
|---|---|---|---|---|
| `Xenova/clip-vit-base-patch32` | `clip/vision_model_int8.onnx` | MIT | `88,648,877` B (`84.54 MB`) | `0ab0c1b3ace708e539633af1744d5a95247fe4e14d3e08ff197ef82a6cb9bd93` |
| `Xenova/clip-vit-base-patch32` | `clip/text_model_int8.onnx` | MIT | `64,070,791` B (`61.10 MB`) | `18845f2ccc35223bb7fec403383a131154b11ac0918df25cf51986df5efd3a21` |
| `Xenova/clip-vit-base-patch32` | `clip/tokenizer.json`, `tokenizer_config.json` | MIT | `2,224,894` B (`2.12 MB`) | `f7f3b7af117d467b58374797691a6438d3e6b9e9cef800dfd5dced7f697a90cd` |
| `onnx-community/depth-anything-v2-small` | `depth/depth_anything_v2_small.onnx` | Apache-2.0 (SMALL only) | `99,060,839` B (`94.47 MB`) | `afb6a5c28f3b6bf1618c6e43f02073ef9dfdc70e937502d51603e57b0a1df10c` |
| `opencv/opencv_zoo` YuNet | `yunet/face_detection_yunet_2023mar.onnx` | MIT | `232,589` B (`0.22 MB`) | `8f2383e4dd3cfbb4553ea8718107fc0423210dc964f9f4280604804ed2552fa4` |

### CPU Inference Benchmarks (`hook_0.5s.jpg`)
- **CLIP ViT-B/32 ONNX:** `0.0401 s/image` (wired local-first in `broll_sourcing.py`; vision LLM called only for ties/finalists)
- **Depth Anything V2 SMALL ONNX + OpenCV `cv2.remap`:** `0.3641 s/still` (single depth pass + `>= 10%` camera displacement per still in `render_ffmpeg.py`)

---

## Phases 2, 3, 3b & 3c — Source Registry, Licenses, Framed Landscape & Optional Adapters

### Key Changes
- **Source Registry (`tools/video_editor/broll_sources.json`):** Registered `archive_org`, `nasa`, `wikimedia`, `openverse`, `pond5_public_domain` (`enabled: true`), `pond5_paid`, `storyblocks`, `artgrid`, `filmpac` (`enabled: false` until `licenses/<id>.md` contains `plan_name`, `account_owner`, `dates`, `scope`, `receipt_filename`), `clip_cafe` (`reference_only`, hard-blocked), `coverr` (`enabled: false`, `COVERR_TERMS_CONFIRMED=false`), `pixabay` (`enabled: true`, silent skip if key empty, 24h cache), `pexels` (`enabled: false`), and `cloudflare_flux` (`enabled: true`, `8,000` neuron/day image cap + separate `1,500` text/vision cap).
- **CLI & Ledger Gates (`stock_finder.py`, `cli.py`, `render_ffmpeg.py`):** Extended `sources.csv` schema (10 columns), added `cli sources assist` (`05_research/MANUAL_SOURCING_SHEET.md`), `cli sources verify`, `04_output/LICENSE_LEDGER.csv`, and `clip.cafe` hard blocker.
- **Open License & Framed Landscape Gates (`stock_finder.py`, `broll_sourcing.py`, `render_ffmpeg.py`):**
  - `classify_open_license` accepts PDM/CC0/CC-BY only; rejects NC/ND/SA/ARR/missing/3rd-party copyright.
  - `archive_org` accepted items flagged `risk="archive_unverified"`; `nasa` items append `nasa_id` and `"no implication of NASA endorsement"`.
  - `_ApiRunBudget`: sequential `>= 1.0s` delay, max `30` metadata fetches & `10` downloads per run, honest `User-Agent`.
  - `height < 1080` restricted to `overlay_texture` (`<= 40%` opacity) or `pip` (`<= 50%` width), never fullscreen; `framed_landscape` composites `>= 1280x1080` widescreen sources without upscaling (`fg_scale_factor <= 1.0`) inside `y 285-1330` with darkened blurred BG, rounded corners (`22px`), and `4px` brand border.
  - `render_quote_screenshot` & `capture_webpage_screenshot` populate provenance (`generated` / `webpage_screenshot`) cleanly so `verify_project_sources` + `LICENSE_LEDGER.csv` pass on golden renders.

### Official License Pages Read (All Verified `2026-12-06`, Summary `<= 10` Quoted Words per File)
- [licenses/archive_org.md](file:///C:/Users/Kutet/Downloads/Projects/Digital%20Supremacy/licenses/archive_org.md) — `https://archive.org/about/terms.php` (read `2026-12-06`)
- [licenses/nasa.md](file:///C:/Users/Kutet/Downloads/Projects/Digital%20Supremacy/licenses/nasa.md) — `https://www.nasa.gov/multimedia/guidelines/index.html` (read `2026-12-06`)
- [licenses/wikimedia.md](file:///C:/Users/Kutet/Downloads/Projects/Digital%20Supremacy/licenses/wikimedia.md) — `https://commons.wikimedia.org/wiki/Commons:Reusing_content_outside_Wikimedia` (read `2026-12-06`)
- [licenses/openverse.md](file:///C:/Users/Kutet/Downloads/Projects/Digital%20Supremacy/licenses/openverse.md) — `https://openverse.org/about` (read `2026-12-06`)
- [licenses/pond5_public_domain.md](file:///C:/Users/Kutet/Downloads/Projects/Digital%20Supremacy/licenses/pond5_public_domain.md) — `https://www.pond5.com/legal/license` (read `2026-12-06`)
- [licenses/pond5_paid.md](file:///C:/Users/Kutet/Downloads/Projects/Digital%20Supremacy/licenses/pond5_paid.md) — `https://www.pond5.com/legal/license` (read `2026-12-06`)
- [licenses/storyblocks.md](file:///C:/Users/Kutet/Downloads/Projects/Digital%20Supremacy/licenses/storyblocks.md) — `https://www.storyblocks.com/license` (read `2026-12-06`)
- [licenses/artgrid.md](file:///C:/Users/Kutet/Downloads/Projects/Digital%20Supremacy/licenses/artgrid.md) — `https://artgrid.io/legal/license` (read `2026-12-06`)
- [licenses/filmpac.md](file:///C:/Users/Kutet/Downloads/Projects/Digital%20Supremacy/licenses/filmpac.md) — `https://filmpac.com/license/` (read `2026-12-06`)
- [licenses/clip_cafe.md](file:///C:/Users/Kutet/Downloads/Projects/Digital%20Supremacy/licenses/clip_cafe.md) — `https://clip.cafe/terms` (read `2026-12-06`)
- [licenses/coverr.md](file:///C:/Users/Kutet/Downloads/Projects/Digital%20Supremacy/licenses/coverr.md) — `https://coverr.co/license` & `https://api.coverr.co/docs/` (read `2026-12-06`)
- [licenses/pixabay.md](file:///C:/Users/Kutet/Downloads/Projects/Digital%20Supremacy/licenses/pixabay.md) — `https://pixabay.com/service/license-summary/` (read `2026-12-06`)
- [licenses/pexels.md](file:///C:/Users/Kutet/Downloads/Projects/Digital%20Supremacy/licenses/pexels.md) — `https://www.pexels.com/license/` (read `2026-12-06`)
- [licenses/cloudflare_flux.md](file:///C:/Users/Kutet/Downloads/Projects/Digital%20Supremacy/licenses/cloudflare_flux.md) — `https://huggingface.co/black-forest-labs/FLUX.1-schnell` & `https://developers.cloudflare.com/workers-ai/platform/pricing/` (read `2026-12-06`)

### Phase 3c Live Check Results
- `COVERR_CHECK`: `{'ok': True, 'results': 1, 'first_title': 'coverr_2dBNwT4nlO', 'terms_confirmed': False}` (`stock_api_usage.json`: `coverr_requests_hour: 1` <= `40`)
- `PIXABAY_CHECK`: `{'skipped_silently': True}` (`PIXABAY_API_KEY` empty)
- `CLOUDFLARE_CHECK`: `{'ok': False, 'reason': 'missing_cloudflare_account_id', ...}` (`CLOUDFLARE_API_TOKEN` active via `/user/tokens/verify`, `GET /accounts` returned `0`, `CLOUDFLARE_ACCOUNT_ID` absent in `.env`)

---

## Phases 4 & 4b — Procedural Graphics B-Roll (`graphics_broll.py`, `visual_treatments.json`, `planner.py`)

### Important Chart Disclaimer & Fact Verification Notice
- **`chart_disclaimer_text` (`01_input/brand_kit/brand.json`):** Defaults to `""` (empty string) and is NEVER fabricated by the tool. **User Notice:** If you publish financial, trading, or market commentary videos using generated chart templates, you must supply your own jurisdiction-appropriate `chart_disclaimer_text` in `01_input/brand_kit/brand.json`.
- **`ticker_counter` Facts Gate:** Blocked unless a cited numeric entry is present in `01_input/facts.json` with a non-empty `source`. Never invents statistics.
- **Provenance:** Generated assets carry `source="generated"`, `license="original_generated"`, `illustrative=true`. Fix applied in `motion_analyzer.py` so procedural UI/charts are not misclassified as stock credit slates while still catching frozen frames (`diff < 0.7`).

### Benchmark Results — All 11 Procedural Templates (4.0s @ 1080x1920, Peak RAM, Optical Motion, 3 Frames, Hard Gates)
```text
TEMPLATE | RENDER_SEC | PEAK_RAM_MB | SIZE | DUR_S | MOTION | FRAMES | GATES
candles_draw | 14.219s | 258.4 MB | 1080x1920 | 4.0s | 1.870 | 3 | PASS
liquidity_zone | 14.964s | 262.4 MB | 1080x1920 | 4.0s | 2.080 | 3 | PASS
breakout_volume | 14.546s | 263.2 MB | 1080x1920 | 4.0s | 2.310 | 3 | PASS
order_flow_ladder | 12.652s | 263.3 MB | 1080x1920 | 4.0s | 2.560 | 3 | PASS
flow_diagram | 12.396s | 263.4 MB | 1080x1920 | 4.0s | 2.270 | 3 | PASS
ticker_counter | 12.167s | 263.5 MB | 1080x1920 | 4.0s | 1.690 | 3 | PASS
heatmap_grid | 12.412s | 263.7 MB | 1080x1920 | 4.0s | 5.170 | 3 | PASS
scanner_line | 13.273s | 264.0 MB | 1080x1920 | 4.0s | 5.670 | 3 | PASS
checklist_reveal | 12.093s | 264.0 MB | 1080x1920 | 4.0s | 2.690 | 3 | PASS
icon_pop | 11.68s | 264.0 MB | 1080x1920 | 4.0s | 1.580 | 3 | PASS
kinetic_text_bg | 11.845s | 264.0 MB | 1080x1920 | 4.0s | 1.820 | 3 | PASS
```

### Phase 4b Beat Treatment Ladder Output (`trade-with-edge-eval`)
```text
--- PHASE 4B TREATMENT LADDER ---
beats_count: 9 flat_holds_over_3s: 0
distinct_treatment_types: ['generated_chart', 'generated_diagram', 'generated_kinetic_card']
templates_used: ['breakout_volume', 'candles_draw', 'checklist_reveal', 'flow_diagram', 'heatmap_grid', 'icon_pop', 'kinetic_text_bg', 'order_flow_ladder', 'scanner_line']
  beat_01 (12.4s): generated_diagram / fullscreen / tpl=flow_diagram / anchor=Institutional -> Tier 2 catalog 'institutional' -> 'flow_diagram' (fullscreen) anchored to 'Institutional' (keyword_match).
  beat_02 (9.78s): generated_chart / split_top_graphic / tpl=order_flow_ladder / anchor=order flow -> Tier 2 catalog 'order_flow' -> 'order_flow_ladder' (split_top_graphic) anchored to 'order flow' (keyword_match).
  beat_03 (13.0s): generated_diagram / split_top_graphic / tpl=scanner_line / anchor=chart -> Tier 2 catalog 'study_charts' -> 'scanner_line' (split_top_graphic) anchored to 'chart' (keyword_match).
  beat_04 (8.46s): generated_diagram / fullscreen / tpl=heatmap_grid / anchor=behaviors -> Tier 2 catalog 'study_charts' -> 'heatmap_grid' (fullscreen) anchored to 'behaviors' (keyword_match).
  beat_05 (8.94s): generated_diagram / split_top_graphic / tpl=checklist_reveal / anchor=practical -> Tier 2 catalog 'list_items' -> 'checklist_reveal' (split_top_graphic) anchored to 'practical' (keyword_match).
  beat_06 (10.52s): generated_kinetic_card / fullscreen / tpl=kinetic_text_bg / anchor=master -> Tier 2 catalog 'cta_action' -> 'kinetic_text_bg' (fullscreen) anchored to 'master' (keyword_match).
  beat_07 (12.64s): generated_chart / split_top_graphic / tpl=candles_draw / anchor=chart -> Tier 2 catalog 'study_charts' -> 'candles_draw' (split_top_graphic) anchored to 'chart' (keyword_match).
  beat_08 (6.7s): generated_diagram / fullscreen / tpl=icon_pop / anchor=click -> Tier 2 catalog 'cta_action' -> 'icon_pop' (fullscreen) anchored to 'click' (keyword_match).
  beat_09 (7.2s): generated_chart / fullscreen / tpl=breakout_volume / anchor=hamare -> Tier 2 catalog 'order_flow' -> 'breakout_volume' (fullscreen) anchored to 'hamare' (catalog_variety).
```

---

## Phase 5 — Global Library Triage, `--client-delivery` & Docs Parity

### Key Changes
- **Extended `LICENSE_REGISTRY.csv` (`tools/video_editor/global_library.py`):** Added `excluded`, `cleared`, `license_kind`, `source_url`, `proof_file` columns (preserving first 5 columns backwards-compatibly and retaining `cleared=true` metadata across re-scans). Flagged files (`X2Download`, `Boom Library`) are automatically marked `excluded=true` without deleting or moving files.
- **Resolver Preference & Exclusion:** `_find_in_dir`, `resolve_sfx_path`, `resolve_music_path`, `resolve_ambient_path`, `resolve_overlay_path`, `pull_global_asset`, and `search_global_library` skip `excluded=true` assets and prefer `cleared=true` matches over uncleared candidates.
- **CLI & Render Gates (`cli.py`, `render_ffmpeg.py`):**
  - Added `cli library --clear <file> --license-kind <kind> --source-url <url> --proof <file>`.
  - Added `cli render --client-delivery` (blocks render if any used asset has `license=UNKNOWN` or unverified provenance; default non-flag render warns and writes `04_output/ASSET_RISK.md`).
- **Guide & Skill Parity (`LIBRARY_CLEARING.md`, `WORKFLOW.md`, `skills/video-editor/SKILL.md`, `agents/video-editor/SKILL.md`):**
  - Wrote [LIBRARY_CLEARING.md](file:///C:/Users/Kutet/Downloads/Projects/Digital%20Supremacy/LIBRARY_CLEARING.md).
  - Updated `WORKFLOW.md` and `skills/video-editor/SKILL.md`.
  - Ran `cli preflight --sync-skills`: `[INFO] 3-way video-editor SKILL.md SHA-256 parity verified.`

### `cli library --audit-licenses` Output Summary (`.video_editor_storage/global_library/LICENSE_REGISTRY.csv`)
- `total_entries`: `211`
- `unknown_count`: `211`
- `excluded_count`: `7` (5 `X2Download` MP4s + 2 `Boom Library` `.rar` archives; 0 files deleted)
- `cleared_count`: `0`

---

## Full Test Suite Verification (Post-Final Edit)

Command: `.video_editor_storage\.venv\Scripts\python.exe -m pytest -v`

```text
============================= test session starts =============================
platform win32 -- Python 3.12.10, pytest-9.2.0, pluggy-1.7.0 -- C:\Users\Kutet\Downloads\Projects\Digital Supremacy\.video_editor_storage\.venv\Scripts\python.exe
cachedir: .pytest_cache
rootdir: C:\Users\Kutet\Downloads\Projects\Digital Supremacy
configfile: pytest.ini
testpaths: tests, tools/video_editor/tests
plugins: anyio-4.16.0
collecting ... collected 70 items

tests/test_video_editor_golden.py::test_golden_e2e_synthetic_render_verification PASSED [  1%]
tests/test_video_editor_golden.py::test_golden_e2e_gif_quote_xfade_lightleak_render PASSED [  2%]
tests/test_video_editor_unit.py::test_blueprint_rejects_reference_clip_in_cuts_and_brolls PASSED [  4%]
tests/test_video_editor_unit.py::test_time_remap_handles_cuts_reordering_and_speed PASSED [  5%]
tests/test_video_editor_unit.py::test_escape_ass_text_and_write_subtitles PASSED [  7%]
tests/test_video_editor_unit.py::test_validate_public_url_allowlist PASSED [  8%]
tests/test_video_editor_unit.py::test_ingest_local_path_sanitizes_ids_and_preserves_display_label PASSED [ 10%]
tests/test_video_editor_unit.py::test_cache_key_changes_when_brief_or_media_changes PASSED [ 11%]
tests/test_video_editor_unit.py::test_voxcpm_confirmation_gate_and_chunking PASSED [ 12%]
tests/test_video_editor_unit.py::test_render_edit_summary_and_secret_redaction PASSED [ 14%]
tests/test_video_editor_unit.py::test_skill_parity_sync_helper PASSED    [ 15%]
tests/test_video_editor_unit.py::test_motion_analyzer_detects_cuts_and_rejects_slate PASSED [ 17%]
tests/test_video_editor_unit.py::test_track_burned_captions_and_gif_quote_ingest PASSED [ 18%]
tests/test_video_editor_unit.py::test_audio_beat_detection_and_snap PASSED [ 20%]
tests/test_video_editor_unit.py::test_brand_intel_quarantine_and_profile_extraction PASSED [ 21%]
tests/test_video_editor_unit.py::test_schemas_v2_scenes_and_keyframes PASSED [ 22%]
tests/test_video_editor_unit.py::test_v2_schemas_and_image_uri_resolver PASSED [ 24%]
tests/test_video_editor_unit.py::test_global_library_resolvers_and_search PASSED [ 25%]
tests/test_video_editor_unit.py::test_anchor_phrase_resolution_and_pre_spoken_warning PASSED [ 27%]
tests/test_video_editor_unit.py::test_planner_scaffolds_draft_and_timeline_words PASSED [ 28%]
tests/test_video_editor_unit.py::test_planner_surgical_word_trimming_cold_open_and_organic_sfx PASSED [ 30%]
tests/test_video_editor_unit.py::test_v4_visual_qa_overlay_safety_and_compact_toasts PASSED [ 31%]
tests/test_video_editor_unit.py::test_creative_gates_beat_sheet_srt_and_watermark_zones PASSED [ 32%]
tools/video_editor/tests/test_foundation_phase0.py::test_collect_runtime_versions PASSED [ 34%]
tools/video_editor/tests/test_foundation_phase0.py::test_smoke_project_renders_and_verifies PASSED [ 35%]
tools/video_editor/tests/test_foundation_phase1.py::test_disallowed_openrouter_and_unlisted_models_refused PASSED [ 37%]
tools/video_editor/tests/test_foundation_phase1.py::test_local_only_blocks_all_hosted_calls PASSED [ 38%]
tools/video_editor/tests/test_foundation_phase1.py::test_openrouter_cap_40_and_quota_exhaustion PASSED [ 40%]
tools/video_editor/tests/test_foundation_phase1.py::test_cache_hit_and_prompt_not_logged_by_default PASSED [ 41%]
tools/video_editor/tests/test_foundation_phase1.py::test_circuit_breaker_and_paid_only_exclusion PASSED [ 42%]
tools/video_editor/tests/test_foundation_phase2.py::test_align_corrected_text_synthetic_and_captions PASSED [ 44%]
tools/video_editor/tests/test_foundation_phase2.py::test_hinglish_prompt_includes_brand_terms PASSED [ 45%]
tools/video_editor/tests/test_foundation_phase2.py::test_save_raw_transcript_never_overwrites PASSED [ 47%]
tools/video_editor/tests/test_foundation_phase2.py::test_merge_chunked_segments_and_urdu_check PASSED [ 48%]
tools/video_editor/tests/test_foundation_phase2.py::test_local_fallback_respects_env_and_small_only_on_memory_error PASSED [ 50%]
tools/video_editor/tests/test_foundation_phase2.py::test_align_devanagari_whisper_words_to_roman_hinglish PASSED [ 51%]
tools/video_editor/tests/test_foundation_phase3.py::test_portrait_crop_rule_and_hard_rejects PASSED [ 52%]
tools/video_editor/tests/test_foundation_phase3.py::test_still_motion_gate_rejects_6pct_allows_10pct PASSED [ 54%]
tools/video_editor/tests/test_foundation_phase3.py::test_manual_drop_folder_reads_sources_csv_and_blocks_unknown PASSED [ 55%]
tools/video_editor/tests/test_foundation_phase3.py::test_render_blocker_refuses_trade_with_edge_broll_002 PASSED [ 57%]
tools/video_editor/tests/test_foundation_phase3.py::test_beat_sourcing_plan_and_shortlist PASSED [ 58%]
tools/video_editor/tests/test_foundation_phase4.py::test_generate_license_registry_and_flag_suspicious_names PASSED [ 60%]
tools/video_editor/tests/test_foundation_phase4.py::test_audit_used_assets_for_risk_writes_asset_risk_md PASSED [ 61%]
tools/video_editor/tests/test_foundation_phase5.py::test_review_blueprint_pacing_counts_parallax_screen_zoom_split_screen PASSED [ 62%]
tools/video_editor/tests/test_foundation_phase5.py::test_yunet_onnx_replaces_cascade_and_reports_unavailable_offline PASSED [ 64%]
tools/video_editor/tests/test_foundation_phase5.py::test_replace_with_retry_retries_winerror_5 PASSED [ 65%]
tools/video_editor/tests/test_foundation_phase5.py::test_https_urllib_context_uses_truststore_or_certifi PASSED [ 67%]
tools/video_editor/tests/test_foundation_phase5.py::test_workflow_and_both_skill_md_match_code PASSED [ 68%]
tools/video_editor/tests/test_foundation_phase5.py::test_skill_drift_normalizes_crlf_lf_and_trailing_whitespace PASSED [ 70%]
tools/video_editor/tests/test_supply_phase0.py::test_key_rotation_off_by_default_and_enabled_only_with_env PASSED [ 71%]
tools/video_editor/tests/test_supply_phase0.py::test_ping_caches_24h_limits_openrouter_once_per_day_and_skips_paid_only_7d PASSED [ 72%]
tools/video_editor/tests/test_supply_phase1.py::test_models_registry_licenses_and_size_under_600mb PASSED [ 74%]
tools/video_editor/tests/test_supply_phase1.py::test_broll_sourcing_runs_local_clip_first_and_only_finalists_to_vision PASSED [ 75%]
tools/video_editor/tests/test_supply_phase1.py::test_parallax_25d_opencv_remap_requires_10pct_and_produces_video PASSED [ 77%]
tools/video_editor/tests/test_supply_phase1.py::test_real_clip_scoring_benchmark PASSED [ 78%]
tools/video_editor/tests/test_supply_phase2.py::test_broll_sources_registry_and_licenses_md PASSED [ 80%]
tools/video_editor/tests/test_supply_phase2.py::test_sources_assist_verify_and_clip_cafe_blocker PASSED [ 81%]
tools/video_editor/tests/test_supply_phase3.py::test_open_license_accept_reject_rules_and_metadata_gates PASSED [ 82%]
tools/video_editor/tests/test_supply_phase3.py::test_low_res_forced_overlay_or_pip_and_rate_budget PASSED [ 84%]
tools/video_editor/tests/test_supply_phase3.py::test_framed_landscape_1920x1080_renders_1080x1920_no_upscale PASSED [ 85%]
tools/video_editor/tests/test_supply_phase3c.py::test_phase3c_sources_registered_and_coverr_terms_gate PASSED [ 87%]
tools/video_editor/tests/test_supply_phase3c.py::test_coverr_hourly_cap_and_portrait_filter PASSED [ 88%]
tools/video_editor/tests/test_supply_phase3c.py::test_pixabay_skips_silently_when_unset_and_caches_24h PASSED [ 90%]
tools/video_editor/tests/test_supply_phase3c.py::test_cloudflare_neurons_cap_paid_only_and_parallax_gate PASSED [ 91%]
tools/video_editor/tests/test_supply_phase4.py::test_ticker_counter_blocks_without_facts_json_and_passes_with_sourced_fact PASSED [ 92%]
tools/video_editor/tests/test_supply_phase4.py::test_graphic_brand_disclaimer_and_procedural_render PASSED [ 94%]
tools/video_editor/tests/test_supply_phase4.py::test_treatment_ladder_zero_manual_drops_no_flat_holds_and_variety PASSED [ 95%]
tools/video_editor/tests/test_supply_phase5.py::test_excluded_flag_set_and_resolvers_skip_excluded PASSED [ 97%]
tools/video_editor/tests/test_supply_phase5.py::test_library_clear_marks_cleared_and_resolver_prefers_cleared PASSED [ 98%]
tools/video_editor/tests/test_supply_phase5.py::test_client_delivery_blocks_unknown_license_while_default_warns PASSED [100%]

======================= 70 passed in 117.02s (0:01:57) ========================
```

---

## NOT AVAILABLE Items (Count: 10)

1. **`PEXELS_API_KEY` — NOT AVAILABLE:** Empty in `.env`; key issuance currently paused, so Pexels API stays disabled without scraping.
2. **`PIXABAY_API_KEY` — NOT AVAILABLE:** Empty in `.env`; Pixabay adapter skips silently without scraping `pixabay.com`.
3. **`GIPHY_API_KEY` — NOT AVAILABLE:** Not set in `.env`; live GIPHY GIF search unavailable.
4. **`TENOR_API_KEY` — NOT AVAILABLE:** Not set in `.env`; live Tenor GIF search unavailable.
5. **`CLOUDFLARE_ACCOUNT_ID` — NOT AVAILABLE:** Empty in `.env` and `GET /accounts` returned `0` accounts for `CLOUDFLARE_API_TOKEN`; Workers AI models (`@cf/black-forest-labs/flux-1-schnell`, `@cf/meta/llama-3.1-8b-instruct`, `@cf/meta/llama-3.2-11b-vision-instruct`) fail live calls with `missing_cloudflare_account_id`.
6. **Coverr Commercial API Production Tier (`COVERR_TERMS_CONFIRMED=false`) — NOT AVAILABLE:** Coverr Demo API search works (`1` result returned), but Coverr Demo tier restricts commercial apps per `api.coverr.co/docs/`, leaving `coverr` disabled until upgraded/confirmed.
7. **Gemini Free-Tier `image_gen` (`gemini-3.1-flash-image`, `gemini-3.1-flash-lite-image`, `gemini-2.5-flash-image`) — NOT AVAILABLE:** Excluded under 7-day `paid_only` cache after free-tier quota `0` responses.
8. **Live Uncached Bulk Stock Downloads (`archive_org`, `nasa`, `wikimedia`, `openverse`) — NOT AVAILABLE:** License classifiers, rate budgets, and portrait/framing gates were verified offline in unit/render tests rather than pulling bulk external media in this run.
9. **Paid Manual Stock Portals (`pond5_paid`, `storyblocks`, `artgrid`, `filmpac`) — NOT AVAILABLE:** Disabled (`enabled: false`) until plan/owner/dates/scope/receipt metadata is recorded in `licenses/<id>.md`.
10. **Cleared Non-Default Replacement Audio in `global_library` — NOT AVAILABLE:** `211` entries remain `UNKNOWN` (`cleared_count: 0`, `excluded_count: 7`); awaits user-downloaded replacements cleared via `cli library --clear` before `--client-delivery` renders using non-default music/SFX.

---

## Remaining Risks & Next Steps

1. **Client-Delivery Audio Hygiene:** Until clean CC0 / properly licensed music & SFX tracks are cleared via `LIBRARY_CLEARING.md`, pass `--client-delivery` only with `assets_default` or project-sourced proofed audio (existing uncleared tracks trigger `CLIENT_DELIVERY_UNKNOWN_LICENSE`).
2. **Optional Key Completion:** To activate optional Cloudflare FLUX.1-schnell / Pixabay B-roll, add `CLOUDFLARE_ACCOUNT_ID` and/or `PIXABAY_API_KEY` in `.env` (never enable paid billing).
3. **Financial/Trading Disclaimers:** Populate `chart_disclaimer_text` in `01_input/brand_kit/brand.json` and sourced metrics in `01_input/facts.json` when creating live market/trading videos.
