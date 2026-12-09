# Video Editor Upgrade — FOUNDATION PASS Report

**Generated:** 2026-12-06  
**Workspace:** `c:\Users\Kutet\Downloads\Projects\Digital Supremacy`  
**Backup Snapshot:** `.video_editor_storage/backups/20261206_000033/` (56 code & small `global_library` files; existing projects `codehub-reel-v5` and `trade-with-edge` untouched)  
**Test Suite Result (post-final edit):** **49 passed, 0 failed** in `72.89s`  
**NOT AVAILABLE Count:** **7**

---

## Hard Rules & Environment Security Check

- **Zero Spend:** Verified. Free-tier keys only; all `image_gen` models returning free-tier `limit: 0` / billing errors (`gemini-3.1-flash-image`, `gemini-3.1-flash-lite-image`, `gemini-2.5-flash-image`) were automatically flagged `paid_only: true` and excluded. No billing enabled; no scraping of `pexels.com` or `pixabay.com`.
- **`.gitignore` Verification:** `.env`, `.venv/`, `.video_editor_storage/`, `logs/`, `projects/`, `tools_cache/` are present in `.gitignore`.
- **`.env` Variable Names (values NEVER printed or logged):**
  - `VIDEO_EDITOR_STORAGE_ROOT`: set (`True`)
  - `HF_HOME`: set (`False`, empty)
  - `HF_HUB_DISABLE_SYMLINKS`: set (`True`)
  - `PEXELS_API_KEY`: set (`False`, empty)
  - `PIXABAY_API_KEY`: set (`False`, empty)
  - `WHISPER_MODEL_CPU`: set (`True`, `medium`)
  - `WHISPER_COMPUTE_CPU`: set (`True`, `int8`)
  - `WHISPER_CPU_THREADS`: set (`True`, `8`)
  - `GEMINI_API_KEY`: set (`True`, 1 key)
  - `GEMINI_API_KEYS`: set (`True`, 6 keys)
  - `GROQ_API_KEYS`: set (`True`, 4 keys)
  - `OPENROUTER_API_KEY`: set (`True`, 1 key)
  - `GIPHY_API_KEY`: absent (`False`)
  - `TENOR_API_KEY`: absent (`False`)
- **Hardware Profile:** CPU-only laptop (Intel iGPU, no CUDA). No PyTorch installed; ONNX inference runs via `onnxruntime` (`1.32.0`) with permissive MIT YuNet ONNX (`232,589` bytes).
- **Remotion:** Untouched (no new Remotion features added).

---

## Phase 0 — Baseline

### Changes
- Added `tools/video_editor/smoke.py` (`collect_runtime_versions`, `run_smoke_project`) generating a 10-second synthetic 1080x1920 @ 30fps smoke clip + CC0-1.0 synthetic B-roll, running `analyze`, `render_final_mp4(..., enforce_broll_gates=True)`, and `verify_rendered_output`.
- Added `smoke` subcommand to `tools/video_editor/cli.py`.
- Updated `pytest.ini` (`testpaths = tests tools/video_editor/tests`).
- Added `tools/video_editor/tests/test_foundation_phase0.py`.

### Recorded Versions & Timings
- **Python:** `3.12.10` (`.video_editor_storage\.venv\Scripts\python.exe`)
- **Node.js:** `v26.14.0`
- **FFmpeg:** `ffmpeg version 9.1-essentials_build-www.gyan.dev Copyright (c) 2000-2026 the FFmpeg developers`

### Acceptance Output (`python -m tools.video_editor.cli preflight` & `smoke`, run post-final edit)

```text
[INFO] Storage OK: C:\Users\Kutet\Downloads\Projects\Digital Supremacy\.video_editor_storage (327.99 GB free >= 5.0 GB gate).
[INFO] Hardware: CPU-only mode active (Whisper=medium/int8, threads=8; VoxCPM capped <=800 chars/pass).
[INFO] FFmpeg OK: C:\Users\Kutet\Downloads\Projects\Digital Supremacy\.video_editor_storage\tools_cache\bin\ffmpeg.exe
[INFO] Stock APIs: PEXELS_API_KEY and PIXABAY_API_KEY not set (optional). Stage 2 council will use Drive/local B-roll + motion cards.
[INFO] Remotion ready (@remotion/cli 4.0.242, browser=msedge.exe) under Node.
[INFO] 3-way video-editor SKILL.md SHA-256 parity verified.
```

```json
{
  "project_slug": "smoke-baseline",
  "project_dir": "C:\\Users\\Kutet\\Downloads\\Projects\\Digital Supremacy\\.video_editor_storage\\projects\\smoke-baseline",
  "versions": {
    "python": "3.12.10",
    "node": "v26.14.0",
    "ffmpeg": "ffmpeg version 9.1-essentials_build-www.gyan.dev Copyright (c) 2000-2026 the FFmpeg developers"
  },
  "timings_sec": {
    "synthetic_gen": 0.59,
    "analyze": 3.796,
    "render_and_verify": 21.727,
    "total": 26.188
  },
  "metrics": {
    "verified": true,
    "width": 1080,
    "height": 1920,
    "fps": 30.0,
    "is_vfr": false,
    "duration_sec": 10.033,
    "av_sync_delta_sec": 0.0253,
    "integrated_lufs": -14.0,
    "true_peak_db": -4.7,
    "visual_qa_passed": true,
    "visual_warnings": [],
    "asset_risk_warnings": [
      "ASSET_LICENSE_RISK: 1 used asset(s) have UNKNOWN/unproven license (whoosh). See 04_output/ASSET_RISK.md."
    ]
  }
}
```

---

## Phase 1 — Free-Tier LLM Router

### Changes
- Created `tools/video_editor/model_allowlist.json` defining ordered free-tier candidates by role (`stt`, `text_fast`, `text_heavy`, `vision`, `image_gen`).
- Created `tools/video_editor/llm_router.py`:
  - Strict allowlist check; OpenRouter IDs MUST end in `:free`; `openrouter/free` explicitly refused.
  - One in-flight request lock per provider, exponential backoff with jitter, `Retry-After` honoring, max 3 retries, 10-minute circuit breaker after repeated 429/5xx.
  - Persisted daily quota counters in `.video_editor_storage/llm_usage.json` (`openrouter` cap `40/day`); quota exhaustion returns `{"ok": False, "reason": "quota"}`.
  - Prompt+image+model SHA-256 disk cache in `.video_editor_storage/llm_cache/`.
  - `LOCAL_ONLY=1` gate returning `{"ok": False, "reason": "local_only"}`.
  - Telemetry logs in `.video_editor_storage/logs/llm_calls.jsonl` (prompts omitted unless `LOG_PROMPTS=1`).
  - Automatic `paid_only` detection/exclusion on free-tier quota-0 / billing responses.
  - Added CLI subcommands `llm ping` and `llm usage`.
- Updated `redact_secrets` in `tools/video_editor/config.py` to scrub Groq, Gemini, OpenRouter, stock keys, and Bearer tokens.
- Added `tools/video_editor/tests/test_foundation_phase1.py`.

### Acceptance Output (`model_health.json` summary & `llm usage`)

Live `python -m tools.video_editor.cli llm ping` results saved to `.video_editor_storage/model_health.json`:
- `stt`: `groq:whisper-large-v3` **OK** (`569.41 ms`), `groq:whisper-large-v3-turbo` **OK** (`309.34 ms`)
- `text_fast`: `groq:openai/gpt-oss-20b` **OK** (`19.87 ms`)
- `text_heavy`: `groq:openai/gpt-oss-120b` **OK** (`17.83 ms`), `gemini:gemini-3.5-flash-lite` **OK** (`865 ms`), `gemini:gemini-3.8-flash` timed out (`>45s`)
- `vision`: `gemini:gemini-3.5-flash-lite` **OK** (`1481.6 ms`), `gemini:gemini-3.5-flash` **OK** (`3126.25 ms`), `openrouter:nvidia/nemotron-3.5-super-vl:free` **OK** (`2932.58 ms`), `openrouter:google/gemma-4-31b-it:free` failed HTTP 429 upstream, `gemini:gemini-3.8-flash` & `gemini:gemini-flash-latest` timed out (`>45s`)
- `image_gen`: `gemini:gemini-3.1-flash-image`, `gemini:gemini-3.1-flash-lite-image`, `gemini:gemini-2.5-flash-image` -> **all 3 marked `paid_only: true` and excluded** (`ordered_candidates: []`)

Current `python -m tools.video_editor.cli llm usage` output:
```json
{
  "date": "2026-12-05",
  "caps": { "groq": 500, "gemini": 250, "openrouter": 40 },
  "counts": { "groq": 31, "gemini": 20, "openrouter": 10 },
  "success": { "groq": 25, "gemini": 3, "openrouter": 1 },
  "failed": { "groq": 3, "gemini": 14, "openrouter": 3 },
  "cache_hits": 3
}
```

---

## Phase 2 — Hinglish Transcription

### Changes
- Updated `WordTimestamp` in `tools/video_editor/schemas.py` with `timing_source: Literal["whisper", "interpolated"] = "whisper"`.
- Upgraded `tools/video_editor/transcribe.py`:
  - Audio extracted once as mono 16 kHz FLAC; chunked at 24 MB with 1-second overlap and timestamp-merged when larger than Groq's free-tier 25 MB cap.
  - Passes `language="hi"`, Roman-script Hinglish prompt + `01_input/brand_kit/brand.json` terms, `response_format="verbose_json"`, and both `word` + `segment` timestamp granularities.
  - Routes Groq STT through `llm_router.py`; local fallback reads `WHISPER_MODEL_CPU`, `WHISPER_COMPUTE_CPU`, and `WHISPER_CPU_THREADS` from `.env` as-is, falling back to `small`/`int8` only if `medium` fails to load due to memory.
  - Saves immutable `02_index/transcript_raw_<engine>.json` (auto-suffixes `_1`, `_2`... never overwrites).
  - Implemented `align_corrected_text(corrected_text, whisper_words)` with deterministic Devanagari-to-Latin phonetic normalization and SequenceMatcher DP alignment, interpolating timings only inside unmatched gaps.
  - Optional `text_heavy` cleanup preserves both `02_index/transcript_original.json` and `02_index/transcript_edited.json`.
- Updated `tools/video_editor/captions.py` & `cli.py` to support aligned Hinglish timings & `--cleanup-hinglish`.
- Added `tools/video_editor/tests/test_foundation_phase2.py`.

### Acceptance Output (`trade-with-edge-eval` non-destructive evaluation)
- **Segments:** `12` | **Words:** `100` | **`timing_source="whisper"`:** `98 / 100` (**`98.0%`**; 2 interpolated: `focus`, `Hum`)
- **Urdu/Arabic script detected:** `False` (`0` characters)
- **Raw transcripts preserved:** `transcript_raw_groq.json` (25,456 B), `transcript_raw_groq_1.json` (25,456 B), `transcript_original.json` (15,707 B), `transcript_edited.json` (18,433 B), `transcript.json` (15,051 B)
- **10 Sample Lines from `02_index/transcript.json`:**
  1. `[0.00-12.40]` Institutional footprints ke tu market mein Institutional participation ko study karna
  2. `[22.50-32.28]` order flow ke through buying selling activity ko analyze karna
  3. `[32.78-45.78]` lekin in concepts ko chart pe kaise study kiya jata hai kin price levels
  4. `[45.78-54.24]` aur market behaviors par focus karna chahiye?
  5. `[54.46-63.40]` Agar aapne in terms ke baare mein suna hai, lekin inhen practical samajhna chahte
  6. `[63.40-66.36]` hain,
  7. `[67.00-73.92]` to hamari free educational master class aapke liye
  8. `[75.58-75.82]` hai.
  9. `[75.82-88.22]` Hum in concepts ko simple language mein aur practical chart example ke through explore
  10. `[88.22-89.08]` karenge.

---

## Phase 3 — Real B-Roll Sourcing with Hard Gates

### Changes
- Updated `tools/video_editor/config.py`, `ingest.py`, `schemas.py`, `media_analyzer.py`, and `stock_finder.py`:
  - Checked stock key availability (`PEXELS_API_KEY`, `PIXABAY_API_KEY`, `GIPHY_API_KEY`, `TENOR_API_KEY` — names only); added Internet Archive and NASA Image & Video Library official APIs alongside Wikimedia Commons and Openverse (plus allowed download domains).
  - Enforced portrait-first dimensions; landscape clips allowed only if `height >= 2160` so 9:16 crop preserves >= 1080x1920.
  - Added manifest provenance fields: `source`, `source_url`, `author`, `license`, `license_url`, `downloaded_at`, `analyzed`, `still_motion_scale`.
- Created `tools/video_editor/broll_sourcing.py`:
  - Manual drop folder `01_input/broll_stock/` with `sources.csv` (`filename, source_url, license, author`); files missing a row receive `license="UNKNOWN"` and are blocked from render.
  - Beat planner using `text_fast` to write 5 LITERAL + METAPHOR queries per beat -> `05_research/beat_sourcing_plan.md`.
  - Runs `analyze`, `motion_analyzer.audit_broll_video`, extracts 3 frames (`start`/`mid`/`end`) into `05_research/frames/`, runs local CLIP check -> `vision` role scoring (1–5 on relevance, quality, in-frame motion, brand fit; requires `relevance >= 4` and rest `>= 3`, max 8 finalists/beat).
  - Hard rejects zero/missing dimensions or duration, missing analysis, below-output crop resolution, near-zero motion, duration `< 1.5s`, third-party logos/readable brands, missing/editorial license, duplicate clip reuse, or stills with `<= 6%` pan (`parallax_25d` requires `>= 10%` layered camera move or Depth Anything V2 SMALL ONNX; updated `render_ffmpeg.py` `parallax_25d` zoom range from `1.06` to `1.12`).
  - Generates `05_research/BROLL_SHORTLIST.md` (`NO B-ROLL: stay on speaker` when nothing passes).
  - Wired `validate_broll_render_gates` in `cli.py` `render` command (non-zero exit).
- Added `tools/video_editor/tests/test_foundation_phase3.py`.

### Acceptance Output (`trade-with-edge-eval` shortlist & `trade-with-edge` render blocker)
- **Beat Plan & Shortlist (`trade-with-edge-eval`):** Generated 9 beats in `05_research/beat_sourcing_plan.md` via `groq:openai/gpt-oss-20b` (`LITERAL` + `METAPHOR` queries). `05_research/BROLL_SHORTLIST.md` recorded `NO B-ROLL: stay on speaker` across all 9 beats because free non-keyed APIs had no qualifying `>=1080x1920` portrait or `>=2160p` landscape clips and `image_gen` fallback is `NOT AVAILABLE` on free tier.
- **Render Blocker Verification (`python -m tools.video_editor.cli render --project trade-with-edge --fast-preview` -> Exit Code 1):**

```text
[ERROR] RENDER_BLOCKED: MISSING_ANALYSIS: 'broll_002' (broll_order_flow.mp4) lacks valid probed dimensions (0x0).
[ERROR] RENDER_BLOCKED: MISSING_DURATION: 'broll_002' (broll_order_flow.mp4) has duration_sec=0.0.
[ERROR] RENDER_BLOCKED: ZERO_MOTION_BROLL: 'broll_002' (broll_order_flow.mp4) has motion_score=0.000 (frozen/still video blocked).
[ERROR] RENDER_BLOCKED: MISSING_OR_UNKNOWN_LICENSE: 'broll_002' (broll_order_flow.mp4) has license='EMPTY' (fill sources.csv or metadata before render).
[ERROR] RENDER_BLOCKED: MISSING_ANALYSIS: 'broll_003' (broll_price_levels.mp4) lacks valid probed dimensions (0x0).
[ERROR] RENDER_BLOCKED: MISSING_DURATION: 'broll_003' (broll_price_levels.mp4) has duration_sec=0.0.
[ERROR] RENDER_BLOCKED: ZERO_MOTION_BROLL: 'broll_003' (broll_price_levels.mp4) has motion_score=0.000 (frozen/still video blocked).
[ERROR] RENDER_BLOCKED: MISSING_OR_UNKNOWN_LICENSE: 'broll_003' (broll_price_levels.mp4) has license='EMPTY' (fill sources.csv or metadata before render).
[ERROR] RENDER_BLOCKED: REUSED_BROLL: 'broll_002' is used multiple times in blueprint.brolls (broll #3).
[ERROR] RENDER_BLOCKED: STILL_MOTION_INSUFFICIENT: 'broll_001' is a still image with scale=0.00 (<=6% pan rejected; requires >=1.10 with separate layers or Depth Anything V2 SMALL ONNX).
[ERROR] RENDER_BLOCKED: MISSING_OR_UNKNOWN_LICENSE: 'broll_001' (twe_logo.jpg) has license='EMPTY' (fill sources.csv or metadata before render).
```

---

## Phase 4 — Library License Hygiene

### Changes
- Updated `tools/video_editor/global_library.py` with `detect_suspicious_asset_name`, `generate_license_registry` (writes `global_library/LICENSE_REGISTRY.csv` with `path`, `type`, `origin`, `license`, `safe_for_client_delivery`), and `audit_used_assets_for_risk` (writes `04_output/ASSET_RISK.md` and render warnings without deleting files).
- Wired `library --audit-licenses` CLI flag in `cli.py` and automatic `ASSET_RISK.md` emission in `render_ffmpeg.py` / `schemas.py` (`edit_summary.md`).
- Added `tools/video_editor/tests/test_foundation_phase4.py`.

### Acceptance Output (`python -m tools.video_editor.cli library --audit-licenses`)
- **Registry Written:** `.video_editor_storage/global_library/LICENSE_REGISTRY.csv`
- **Total Assets Audited:** `211` (`license=UNKNOWN`: `211`; `safe_for_client_delivery=unknown`: `204`, `no`: `7`; nothing deleted)
- **Flagged Filenames (7):**
  1. `packs/Motion_Background/motion graphics/X2Download.app-Abstract Colorful Motion Background, 4K Blue Looping - Free Stock Footage-(1080p).mp4` (`ripped_youtube_downloader (X2Download)`)
  2. `packs/motion_background/motion graphics/x2download.app-abstract colorful motion background, 4k purple looping - free stock footage-(1080p).mp4` (`ripped_youtube_downloader (X2Download)`)
  3. `packs/motion_background/motion graphics/x2download.app-abstract frame video background, border motion background, pink background _ free stock footage-(1080p).mp4` (`ripped_youtube_downloader (X2Download)`)
  4. `packs/motion_background/motion graphics/x2download.app-abstract modern liquid ui trend aurora gradient motion moving background animation screensaver vfx-(1080p).mp4` (`ripped_youtube_downloader (X2Download)`)
  5. `packs/motion_background/motion graphics/x2download.app-neon frame background, red blue color border motion background loop _ free stock footage-(1080p).mp4` (`ripped_youtube_downloader (X2Download)`)
  6. `packs/sfx_p1/boom_library_boom_one_update_24-12_wav-vip.part1.rar` (`commercial_sfx_pack (Boom Library)`)
  7. `packs/sfx_p1/boom_library_boom_one_update_24-12_wav-vip.part2-001.rar` (`commercial_sfx_pack (Boom Library)`)

---

## Phase 5 — Known Bugs & Documentation Sync

### Changes
- **`planner.py` (`review_blueprint_pacing`):** Now counts `parallax_25d`, `screen_zoom`, `split_screen`, and `fullscreen` as B-roll screen coverage.
- **YuNet ONNX Face Detector (`tools/video_editor/face_detector.py`, `visual_qa.py`, `motion_analyzer.py`):** Removed `cv2.CascadeClassifier`; replaced with MIT-licensed `face_detection_yunet_2023mar.onnx` (`232,589` bytes, cached in `.video_editor_storage/models/yunet/`) executed via `onnxruntime`, returning `"unavailable"` cleanly if absent and offline.
  - Verified on `trade-with-edge/01_input/raw/raw_001.mp4` (`t=2.0s`): `{'detected': True, 'status': 'ok', 'score': 0.9236, 'eyeline_y': 0.41, 'headroom_pct': 0.347, 'passed': True}`.
- **WinError 5 Retry (`config.py`, `render_ffmpeg.py`):** Added `replace_with_retry(src, dst, retries=3, delay_sec=1.0)` handling `PermissionError` (`winerror == 5`) and applied to `atomic_write_text`, final MP4 rename, and `sync_video_editor_skills`.
- **HTTPS SSL Context (`config.py`, `ingest.py`, `stock_finder.py`):** Added `build_https_ssl_context()` (`truststore` preferred, `certifi` fallback), `install_urllib_https_opener()` invoked in `load_config()`, and `urlopen_https()`.
- **Doc & Label Alignment (`tools/video_editor/WORKFLOW.md`, `skills/video-editor/SKILL.md`, `agents/video-editor/SKILL.md`, `C:\Users\Kutet\.gemini\config\skills\video-editor\SKILL.md`, `schemas.py`):** Updated native 1x resolution claims (no 2x supersampling), `format_1_shorts`, `Mentor Council (<=12, default 8 specialists)`, and synced all 3 `SKILL.md` copies via `preflight --sync-skills`.
- **`SKILL_DRIFT` Normalization (`preflight.py`):** `_normalized_skill_sha256` normalizes CRLF/LF line endings and strips trailing line whitespace before SHA-256 comparison; `sync_video_editor_skills` writes canonical normalized LF output to all 3 locations.
- Added `tools/video_editor/tests/test_foundation_phase5.py`.

---

## Full Test Suite Output (Post-Final Edit)

Command: `.video_editor_storage\.venv\Scripts\python.exe -m pytest -v`

```text
============================= test session starts =============================
platform win32 -- Python 3.12.10, pytest-9.2.0, pluggy-1.7.0 -- C:\Users\Kutet\Downloads\Projects\Digital Supremacy\.video_editor_storage\.venv\Scripts\python.exe
cachedir: .pytest_cache
rootdir: C:\Users\Kutet\Downloads\Projects\Digital Supremacy
configfile: pytest.ini
testpaths: tests, tools/video_editor/tests
plugins: anyio-4.16.0
collecting ... collected 49 items

tests/test_video_editor_golden.py::test_golden_e2e_synthetic_render_verification PASSED [  2%]
tests/test_video_editor_golden.py::test_golden_e2e_gif_quote_xfade_lightleak_render PASSED [  4%]
tests/test_video_editor_unit.py::test_blueprint_rejects_reference_clip_in_cuts_and_brolls PASSED [  6%]
tests/test_video_editor_unit.py::test_time_remap_handles_cuts_reordering_and_speed PASSED [  8%]
tests/test_video_editor_unit.py::test_escape_ass_text_and_write_subtitles PASSED [ 10%]
tests/test_video_editor_unit.py::test_validate_public_url_allowlist PASSED [ 12%]
tests/test_video_editor_unit.py::test_ingest_local_path_sanitizes_ids_and_preserves_display_label PASSED [ 14%]
tests/test_video_editor_unit.py::test_cache_key_changes_when_brief_or_media_changes PASSED [ 16%]
tests/test_video_editor_unit.py::test_voxcpm_confirmation_gate_and_chunking PASSED [ 18%]
tests/test_video_editor_unit.py::test_render_edit_summary_and_secret_redaction PASSED [ 20%]
tests/test_video_editor_unit.py::test_skill_parity_sync_helper PASSED    [ 22%]
tests/test_video_editor_unit.py::test_motion_analyzer_detects_cuts_and_rejects_slate PASSED [ 24%]
tests/test_video_editor_unit.py::test_track_burned_captions_and_gif_quote_ingest PASSED [ 26%]
tests/test_video_editor_unit.py::test_audio_beat_detection_and_snap PASSED [ 28%]
tests/test_video_editor_unit.py::test_brand_intel_quarantine_and_profile_extraction PASSED [ 30%]
tests/test_video_editor_unit.py::test_schemas_v2_scenes_and_keyframes PASSED [ 32%]
tests/test_video_editor_unit.py::test_v2_schemas_and_image_uri_resolver PASSED [ 34%]
tests/test_video_editor_unit.py::test_global_library_resolvers_and_search PASSED [ 36%]
tests/test_video_editor_unit.py::test_anchor_phrase_resolution_and_pre_spoken_warning PASSED [ 38%]
tests/test_video_editor_unit.py::test_planner_scaffolds_draft_and_timeline_words PASSED [ 40%]
tests/test_video_editor_unit.py::test_planner_surgical_word_trimming_cold_open_and_organic_sfx PASSED [ 42%]
tests/test_video_editor_unit.py::test_v4_visual_qa_overlay_safety_and_compact_toasts PASSED [ 44%]
tests/test_video_editor_unit.py::test_creative_gates_beat_sheet_srt_and_watermark_zones PASSED [ 46%]
tools/video_editor/tests/test_foundation_phase0.py::test_collect_runtime_versions PASSED [ 48%]
tools/video_editor/tests/test_foundation_phase0.py::test_smoke_project_renders_and_verifies PASSED [ 51%]
tools/video_editor/tests/test_foundation_phase1.py::test_disallowed_openrouter_and_unlisted_models_refused PASSED [ 53%]
tools/video_editor/tests/test_foundation_phase1.py::test_local_only_blocks_all_hosted_calls PASSED [ 55%]
tools/video_editor/tests/test_foundation_phase1.py::test_openrouter_cap_40_and_quota_exhaustion PASSED [ 57%]
tools/video_editor/tests/test_foundation_phase1.py::test_cache_hit_and_prompt_not_logged_by_default PASSED [ 59%]
tools/video_editor/tests/test_foundation_phase1.py::test_circuit_breaker_and_paid_only_exclusion PASSED [ 61%]
tools/video_editor/tests/test_foundation_phase2.py::test_align_corrected_text_synthetic_and_captions PASSED [ 63%]
tools/video_editor/tests/test_foundation_phase2.py::test_hinglish_prompt_includes_brand_terms PASSED [ 65%]
tools/video_editor/tests/test_foundation_phase2.py::test_save_raw_transcript_never_overwrites PASSED [ 67%]
tools/video_editor/tests/test_foundation_phase2.py::test_merge_chunked_segments_and_urdu_check PASSED [ 69%]
tools/video_editor/tests/test_foundation_phase2.py::test_local_fallback_respects_env_and_small_only_on_memory_error PASSED [ 71%]
tools/video_editor/tests/test_foundation_phase2.py::test_align_devanagari_whisper_words_to_roman_hinglish PASSED [ 73%]
tools/video_editor/tests/test_foundation_phase3.py::test_portrait_crop_rule_and_hard_rejects PASSED [ 75%]
tools/video_editor/tests/test_foundation_phase3.py::test_still_motion_gate_rejects_6pct_allows_10pct PASSED [ 77%]
tools/video_editor/tests/test_foundation_phase3.py::test_manual_drop_folder_reads_sources_csv_and_blocks_unknown PASSED [ 79%]
tools/video_editor/tests/test_foundation_phase3.py::test_render_blocker_refuses_trade_with_edge_broll_002 PASSED [ 81%]
tools/video_editor/tests/test_foundation_phase3.py::test_beat_sourcing_plan_and_shortlist PASSED [ 83%]
tools/video_editor/tests/test_foundation_phase4.py::test_generate_license_registry_and_flag_suspicious_names PASSED [ 85%]
tools/video_editor/tests/test_foundation_phase4.py::test_audit_used_assets_for_risk_writes_asset_risk_md PASSED [ 87%]
tools/video_editor/tests/test_foundation_phase5.py::test_review_blueprint_pacing_counts_parallax_screen_zoom_split_screen PASSED [ 89%]
tools/video_editor/tests/test_foundation_phase5.py::test_yunet_onnx_replaces_cascade_and_reports_unavailable_offline PASSED [ 91%]
tools/video_editor/tests/test_foundation_phase5.py::test_replace_with_retry_retries_winerror_5 PASSED [ 93%]
tools/video_editor/tests/test_foundation_phase5.py::test_https_urllib_context_uses_truststore_or_certifi PASSED [ 95%]
tools/video_editor/tests/test_foundation_phase5.py::test_workflow_and_both_skill_md_match_code PASSED [ 97%]
tools/video_editor/tests/test_foundation_phase5.py::test_skill_drift_normalizes_crlf_lf_and_trailing_whitespace PASSED [100%]

======================== 49 passed in 72.89s (0:01:12) ========================

```

---

## Files Changed & Created

### Created
- `tools/video_editor/smoke.py`
- `tools/video_editor/model_allowlist.json`
- `tools/video_editor/llm_router.py`
- `tools/video_editor/broll_sourcing.py`
- `tools/video_editor/face_detector.py`
- `tools/video_editor/tests/test_foundation_phase0.py`
- `tools/video_editor/tests/test_foundation_phase1.py`
- `tools/video_editor/tests/test_foundation_phase2.py`
- `tools/video_editor/tests/test_foundation_phase3.py`
- `tools/video_editor/tests/test_foundation_phase4.py`
- `tools/video_editor/tests/test_foundation_phase5.py`
- `.video_editor_storage/global_library/LICENSE_REGISTRY.csv`
- `.video_editor_storage/model_health.json`
- `.video_editor_storage/llm_usage.json`
- `.video_editor_storage/models/yunet/face_detection_yunet_2023mar.onnx` (MIT, 232,589 B)
- `05_logs/FOUNDATION_REPORT.md`

### Modified
- `pytest.ini`
- `tools/video_editor/cli.py`
- `tools/video_editor/config.py`
- `tools/video_editor/schemas.py`
- `tools/video_editor/transcribe.py`
- `tools/video_editor/captions.py`
- `tools/video_editor/ingest.py`
- `tools/video_editor/media_analyzer.py`
- `tools/video_editor/stock_finder.py`
- `tools/video_editor/render_ffmpeg.py`
- `tools/video_editor/global_library.py`
- `tools/video_editor/planner.py`
- `tools/video_editor/visual_qa.py`
- `tools/video_editor/motion_analyzer.py`
- `tools/video_editor/preflight.py`
- `tools/video_editor/WORKFLOW.md`
- `skills/video-editor/SKILL.md`
- `agents/video-editor/SKILL.md`
- `C:\Users\Kutet\.gemini\config\skills\video-editor\SKILL.md` (synced copy)

---

## NOT AVAILABLE Items (Count: 7)

1. **Stock Video API Keys (`PEXELS_API_KEY`, `PIXABAY_API_KEY`, `GIPHY_API_KEY`, `TENOR_API_KEY`):** `NOT AVAILABLE` — `PEXELS_API_KEY` and `PIXABAY_API_KEY` are blank in `.env` (Pexels key issuance paused / Pixabay rate-limited); `GIPHY_API_KEY` and `TENOR_API_KEY` are absent. Replaced by Wikimedia Commons, Openverse, Internet Archive, NASA Image & Video Library, and `01_input/broll_stock/` + `sources.csv` manual drops.
2. **Free-Tier AI Image Generation (`image_gen`: `gemini-3.1-flash-image`, `gemini-3.1-flash-lite-image`, `gemini-2.5-flash-image`):** `NOT AVAILABLE` — All 3 candidates returned free-tier quota `limit: 0` / billing required during `llm ping`, so all 3 were marked `paid_only: true` and excluded.
3. **Local CLIP ViT-B/32 ONNX Model (`.video_editor_storage/models/clip/`):** `NOT AVAILABLE` — Model weights are not cached locally on disk and no automatic large weight download is forced; semantic scoring gracefully routes via the cached `vision` LLM role.
4. **`gemini:gemini-3.8-flash` & `gemini:gemini-flash-latest`:** `NOT AVAILABLE` during live health ping — Both exceeded the 45s timeout in `llm ping`; healthy alternatives `gemini:gemini-3.5-flash-lite` and `gemini:gemini-3.5-flash` are ordered ahead of them in `model_health.json`.
5. **`openrouter:google/gemma-4-31b-it:free`:** `NOT AVAILABLE` during live health ping — Returned transient upstream HTTP 429; `openrouter:nvidia/nemotron-3.5-super-vl:free` passed health ping (`2932.58 ms`).
6. **Local Depth Anything V2 SMALL ONNX (`.video_editor_storage/models/depth/`):** `NOT AVAILABLE` — Not cached locally on disk; still-image `parallax_25d` falls back cleanly to a `>= 10%` layered camera scale move (`1.06 -> 1.12`).
7. **Live `faster-whisper` `medium`/`small` Run on `trade-with-edge` Raw Clip:** `NOT AVAILABLE` (unneeded in live run) — Groq `whisper-large-v3` succeeded directly, so local fallback was not invoked on live footage; `.env` fallback configuration (`WHISPER_MODEL_CPU=medium`, `WHISPER_COMPUTE_CPU=int8`, `WHISPER_CPU_THREADS=8`) and memory-error fallback to `small`/`int8` are verified in unit tests.

---

## Remaining Risks

1. **Global Library License Hygiene:** All 211 entries in `.video_editor_storage/global_library/LICENSE_REGISTRY.csv` remain `license=UNKNOWN`, including 5 `X2Download.app-*` rips and 2 `boom_library_*` archive files flagged `safe_for_client_delivery=no`. Rendering continues to emit `ASSET_LICENSE_RISK` warnings until provenance is documented or assets are replaced.
2. **Free Stock Portrait B-Roll Scarcity:** Without `PEXELS_API_KEY` or `PIXABAY_API_KEY`, public-domain archives rarely return `>=1080x1920` portrait or `>=2160p` landscape clips for niche trading metaphors, causing beats to fall back to `NO B-ROLL: stay on speaker`.
3. **Free-Tier LLM Volatility & Caps:** OpenRouter is hard-capped at `40 calls/day`, and several free vision candidates intermittently 429 or time out; heavy multi-project vision batching could exhaust daily quotas.
4. **Legacy Project `trade-with-edge` Blueprint:** Its existing `edit_blueprint.json` still references legacy `broll_001` (`twe_logo.jpg` still without parallax), frozen `broll_002`/`broll_003` with `0.0` motion, and duplicate `broll_002`, so `render` intentionally blocks it with exit code `1`.

---

## Next Steps

1. Supply curated portrait B-roll drops in `.video_editor_storage/projects/<slug>/01_input/broll_stock/` with matching `sources.csv` (`filename, source_url, license, author`) rows, or add free-tier `PEXELS_API_KEY` / `PIXABAY_API_KEY` once issuance resumes.
2. Replace or document licenses for flagged files in `.video_editor_storage/global_library/LICENSE_REGISTRY.csv` (especially `X2Download` and `Boom_Library` entries) before client delivery.
3. Re-source B-roll and update `edit_blueprint.json` for `trade-with-edge` using the Phase 2 Hinglish transcript + `05_research/BROLL_SHORTLIST.md` before re-rendering.
