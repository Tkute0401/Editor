# Intake & Effects Pass Report (`tools/video_editor`)

**Generated:** `2026-12-08`  
**Status:** Phases 1, 3, 4, 5, 6, 7 implemented, live-tested/benchmarked, and verified across all 119 automated tests (`0` failures, `0` skipped); Phase 2 tooling & search priority verified on synthetic tests, with live Arthenic folder ingestion `NOT AVAILABLE` on local disks pending `<ARTHENIC_FOLDER_PATH>`.

---

## 1. Files Changed & Created

### Core Code & Config
- [tools/video_editor/requirements.txt](file:///c:/Users/Kutet/Downloads/Projects/Digital%20Supremacy/tools/video_editor/requirements.txt) — pinned `instaloader>=4.16.1` (`instaloader==4.16.1` installed into `.video_editor_storage\.venv`).
- [tools/video_editor/ig_policy.json](file:///c:/Users/Kutet/Downloads/Projects/Digital%20Supremacy/tools/video_editor/ig_policy.json) — Instagram intake policy rules (`no_login`, `no_cookies`, `no_proxy_or_vpn`, `no_user_agent_override`, `sequential_only`, `max_posts=12`, `profile_cooldown_hours=24`, `client_own` `RIGHTS.md` gate + `--fast-update`).
- [tools/video_editor/ig_fetch.py](file:///c:/Users/Kutet/Downloads/Projects/Digital%20Supremacy/tools/video_editor/ig_fetch.py) — anonymous `instaloader` single-post (`-- -<shortcode>`) & profile fetchers, sequential `_DOWNLOAD_LOCK`, cooldown/rights/rate-limit enforcement (logs to `.video_editor_storage/logs/ig_blocked.log`), `metrics.csv` parser, and `import-existing` importer.
- [tools/video_editor/client_library.py](file:///c:/Users/Kutet/Downloads/Projects/Digital%20Supremacy/tools/video_editor/client_library.py) — `clients/<slug>/client_library.json` indexer (`ffprobe` + OpenCV `motion_score` + 3 representative frames + cached `vision` call honoring `LOCAL_ONLY`/daily caps), keyword search (`search_client_library`, `stage_client_library_matches_to_project`), and `brand_voice.md` builder with `<= 10` word quote cap (`enforce_max_quote_words`).
- [tools/video_editor/ref_analysis.py](file:///c:/Users/Kutet/Downloads/Projects/Digital%20Supremacy/tools/video_editor/ref_analysis.py) — reference reel analyzer (`ffprobe`, FFmpeg `scene > 0.28`, `2 fps` first 5s / `1 fps` after, `groq` `stt` `language="hi"`, `ebur128`, router `vision` OCR with `reasoning` fallback, catalog effect matching, `REFERENCE_ANALYSIS.md` + `05_research/FUNNEL_NOTES.md`).
- [tools/video_editor/effects/catalog.json](file:///c:/Users/Kutet/Downloads/Projects/Digital%20Supremacy/tools/video_editor/effects/catalog.json) — 24 named effects across Tier A (`11`), Tier B (`7`), and Tier C (`6`).
- [tools/video_editor/effects_engine.py](file:///c:/Users/Kutet/Downloads/Projects/Digital%20Supremacy/tools/video_editor/effects_engine.py) — CPU cutout via `u2netp.onnx` (`onnxruntime`), native FFmpeg + PIL implementations for all 24 Tier A/B/C effects, 3s test renders, and labeled tier contact sheets.
- [tools/video_editor/workflow_gates.py](file:///c:/Users/Kutet/Downloads/Projects/Digital%20Supremacy/tools/video_editor/workflow_gates.py) — catalog effect selection with `anchor_word` & rationale, `03_blueprint/storyboard.md` -> `storyboard.approved` gate, Instagram `platform_safe_zone` (`x 60-960, y 285-1330`) & `disclaimer_full_frame` warning, `facts.json`/trading-claims guard, ending `dm_cta` / `cta_keyword` validation, and `revise_project_from_notes`.
- [tools/video_editor/schemas.py](file:///c:/Users/Kutet/Downloads/Projects/Digital%20Supremacy/tools/video_editor/schemas.py) — added `MediaItem` ownership/rights fields, `PlatformSafeZone`, `EffectChoice`, `BrandKitConfig` safe-zone/CTA/disclaimer/client fields, `EditBlueprint` `analysis_only` blocker & non-blocking `rights_confirmed=false` summary warning.
- [tools/video_editor/planner.py](file:///c:/Users/Kutet/Downloads/Projects/Digital%20Supremacy/tools/video_editor/planner.py) — integrated catalog effect selection (`scaffold_draft_blueprint`) and Phase 5–6 gates (`validate_creative_gates`).
- [tools/video_editor/broll_sourcing.py](file:///c:/Users/Kutet/Downloads/Projects/Digital%20Supremacy/tools/video_editor/broll_sourcing.py) & [tools/video_editor/stock_finder.py](file:///c:/Users/Kutet/Downloads/Projects/Digital%20Supremacy/tools/video_editor/stock_finder.py) — checked `clients/<slug>/client_library.json` BEFORE external stock APIs (`stage_client_library_matches_to_project`).
- [tools/video_editor/cli.py](file:///c:/Users/Kutet/Downloads/Projects/Digital%20Supremacy/tools/video_editor/cli.py) — added `ig {post,profile,import-existing}`, `client {index,voice,search}`, `ref-analyze`, `effects {benchmark,render-tiers,list}`, `revise`, and render-time `storyboard.approved` enforcement.

### Skills, Research & Evaluation Artifacts
- [skills/video-editor-effects/SKILL.md](file:///c:/Users/Kutet/Downloads/Projects/Digital%20Supremacy/skills/video-editor-effects/SKILL.md) (synced copies in `agents/video-editor-effects/SKILL.md`, `C:\Users\Kutet\.agents\skills\video-editor-effects\SKILL.md`, and `C:\Users\Kutet\.gemini\config\skills\video-editor-effects\SKILL.md`).
- [01_input/reference/ig/DgkglznSK1M/REFERENCE_ANALYSIS.md](file:///c:/Users/Kutet/Downloads/Projects/Digital%20Supremacy/01_input/reference/ig/DgkglznSK1M/REFERENCE_ANALYSIS.md), [01_input/reference/ig/DgkglznSK1M/metrics.csv](file:///c:/Users/Kutet/Downloads/Projects/Digital%20Supremacy/01_input/reference/ig/DgkglznSK1M/metrics.csv), and [05_research/FUNNEL_NOTES.md](file:///c:/Users/Kutet/Downloads/Projects/Digital%20Supremacy/05_research/FUNNEL_NOTES.md).
- [05_research/effects_eval/effects_benchmark.json](file:///c:/Users/Kutet/Downloads/Projects/Digital%20Supremacy/05_research/effects_eval/effects_benchmark.json), `tier_A_sheet.jpg`, `tier_B_sheet.jpg`, `tier_C_sheet.jpg`, and `.video_editor_storage/models/cutout/u2netp.onnx` (`4,574,861` bytes).
- Isolated Phase 7 evaluation sandbox (`tools/hyperframes_eval/`): `package.json`, `package-lock.json`, `index.html`, `run_bench.py`, `remotion_props.json`, `hf_apple_toggles.mp4`, `hf_mid.jpg`, `rem_card_5s.mp4`, `rem_mid.jpg`, `benchmark_result.json`.

### Tests Added
- [tools/video_editor/tests/test_intake_phase1.py](file:///c:/Users/Kutet/Downloads/Projects/Digital%20Supremacy/tools/video_editor/tests/test_intake_phase1.py) (`2` tests)
- [tools/video_editor/tests/test_intake_phase2.py](file:///c:/Users/Kutet/Downloads/Projects/Digital%20Supremacy/tools/video_editor/tests/test_intake_phase2.py) (`1` test)
- [tools/video_editor/tests/test_effects_workflow_cta.py](file:///c:/Users/Kutet/Downloads/Projects/Digital%20Supremacy/tools/video_editor/tests/test_effects_workflow_cta.py) (`2` tests)

---

## 2. Automated Verification (`pytest`)

Full suite run after all final code edits (`.\.video_editor_storage\.venv\Scripts\python.exe -m pytest tools/video_editor/tests tests -v`):
```text
============================= test session starts =============================
platform win32 -- Python 3.12.10, pytest-9.2.0, pluggy-1.7.0 -- C:\Users\Kutet\Downloads\Projects\Digital Supremacy\.video_editor_storage\.venv\Scripts\python.exe
cachedir: .pytest_cache
rootdir: C:\Users\Kutet\Downloads\Projects\Digital Supremacy
configfile: pytest.ini
plugins: anyio-4.16.0
collecting ... collected 119 items

...
tools/video_editor/tests/test_effects_workflow_cta.py::test_phase4_tier_a_b_c_effects_benchmark_and_contact_sheets PASSED [ 29%]
tools/video_editor/tests/test_effects_workflow_cta.py::test_phase3_phase5_and_phase6_gates_storyboard_safezone_facts_revise_and_cta PASSED [ 30%]
...
tools/video_editor/tests/test_intake_phase1.py::test_phase1_policy_refuses_login_cookies_proxy_ua_parallel_overlimit_and_cooldown PASSED [ 55%]
tools/video_editor/tests/test_intake_phase1.py::test_phase1_blueprint_blocks_analysis_only_and_parses_metadata PASSED [ 56%]
tools/video_editor/tests/test_intake_phase2.py::test_phase2_client_library_indexing_vision_cache_search_and_priority PASSED [ 57%]
...
======================= 119 passed in 485.84s (0:08:05) =======================
```

- Secret scan across `tools/video_editor`, `skills/video-editor-effects`, `01_input/reference/ig/DgkglznSK1M`, and `05_research`: `0` real secrets found (`1` dummy test fixture string `imgflip_sk_test_abcdef123456` in `tools/video_editor/tests/test_media_sources_extra.py:23`).

---

## 3. Effects Implemented & Benchmarked (`05_research/effects_eval/`)

### CPU Cutout Benchmark (`u2netp.onnx` via `onnxruntime 1.32.0`, 320x320 -> 1080x1920)
- `avg_sec_per_frame`: `0.3137s`
- `est_10s_300frames_sec`: `94.12s` (`< 600s` limit -> `practical_under_10min: true`)
- `rss_before_mb`: `37.89 MB` -> `rss_after_mb`: `569.84 MB` | `peak_ram_mb`: `595.62 MB` (`peak_delta_mb`: `557.73 MB`)

### Per-Tier 3s Test Renders (Measured Wall Time)
- **Tier A (`11/11` implemented)**:
  - `golden_hour_slider` (`0.255s`), `moody_grade` (`0.229s`), `cinema_bars_grain` (`0.151s`), `rgb_glitch` (`0.168s`), `bw_beat` (`0.128s`), `punch_zoom` (`0.146s`), `whip_pan_blur` (`0.161s`), `light_leak` (`0.160s`), `spotlight` (`0.129s`), `word_slam` (`0.118s`, ASS), `before_after_slider` (`0.128s`).
- **Tier B (`7/7` implemented)**:
  - `prompt_bar` (`2.036s`), `apple_toggles` (`1.761s`), `checklist` (`2.281s`), `glass_widgets` (`2.253s`), `counter_card` (`1.727s`), `tools_card` (`2.095s`), `dm_cta` (`2.373s`).
- **Tier C (`6/6` implemented)**:
  - `text_behind_head` (`3.816s`), `face_bubble` (`3.856s`), `clones` (`3.968s`), `sticker_freeze` (`4.078s`), `3x3_wall` (`3.897s`), `orbit_ring` (`3.968s`).
- Visually inspected `tier_A_sheet.jpg`, `tier_B_sheet.jpg`, and `tier_C_sheet.jpg`.

---

## 4. Phase 7: HyperFrames Isolated Trial, License Audit & Comparison

### Decision: **DO NOT ADOPT / DO NOT INTEGRATE HyperFrames**
1. **License Restriction / Unclear Commercial Dependency Terms**: Although `hyperframes@0.10.25` declares `Apache-2.0`, it bundles **proprietary GreenSock (`gsap@3.14.2` & `gsap@3.15.0`)** under `dist/vendor/npm/` whose verbatim header states:
   > `* GSAP 3.14.2 / https://gsap.com / @license Copyright 2025, GreenSock. All rights reserved. / Subject to the terms at https://gsap.com/standard-license.`  
   In addition, `@img/sharp-wasm32` (`0.35.6`) carries `Apache-2.0 AND LGPL-3.0-or-later AND MIT`, `@img/sharp-win32-x64` (`0.35.6`) carries `Apache-2.0 AND LGPL-3.0-or-later`, and 8 nested npm subpath entries (`hono/dist/*`, `nanoid/*`, `tslib/modules`, `zod/*`) show `UNSPECIFIED` in `package.json` metadata.
2. **Performance & Resource Overhead vs Native Engine**:
   - **Test Card (`apple_toggles`, 5s, 1080x1920 @ 30fps, single worker, software GPU, `C:\Program Files\Google\Chrome\Application\chrome.exe`)**:
     - **HyperFrames (`hyperframes@0.10.25`)**: `render_sec = 12.32s` (with `static-dedup` reusing `100/150` static frames; `returncode = 0`), `peak_ram_mb = 1498.77 MB` (`~1.50 GB`), `size_bytes = 299242` (`292.2 KB`).
     - **Remotion (`tools/video_editor/motion_remotion` `MotionCard`, dynamic port)**: `render_sec = 15.36s` (`returncode = 0`), `peak_ram_mb = 1608.04 MB` (`~1.61 GB`), `size_bytes = 329029` (`329 KB`). Note: both Chrome-based HTML renderers consume ~`1.5–1.6 GB` peak RAM (heavy on this laptop when ~`2.5 GB` RAM is free), and Windows stdout pipe buffering (`4–64 KB`) deadlocked `Popen` until switched to file logs.
     - **Native FFmpeg (`effects_engine.py` `apple_toggles`, 3s @ 30fps)**: `render_sec = 1.761s`, `0` browser processes, `100%` Apache/MIT/BSD Python/FFmpeg stack.
   - Both `hf_mid.jpg` and `rem_mid.jpg` rendered crisply within the 4:5 safe zone, confirming no visual gap that justifies adopting GSAP-licensed HyperFrames.

### Verbatim Dependency License Summary (`tools/hyperframes_eval/node_modules`, `90` scanned npm package descriptors)

| Package / Component | Version | Declared License String (Verbatim) | License File |
|---|---|---|---|
| `hyperframes` | `0.10.25` | `Apache-2.0` | `none in pkg root` |
| `gsap` (vendored in `dist/vendor/npm/gsap@3.14.2` & `gsap@3.15.0`) | `3.14.2`, `3.15.0` | `Subject to the terms at https://gsap.com/standard-license.` | `dist/gsap.min.js` header |
| `@img/sharp-win32-x64` | `0.35.6` | `Apache-2.0 AND LGPL-3.0-or-later` | `LICENSE` |
| `@img/sharp-wasm32` | `0.35.6` | `Apache-2.0 AND LGPL-3.0-or-later AND MIT` | `LICENSE` |
| `sharp` | `0.35.6` | `Apache-2.0` | `LICENSE` |
| `@puppeteer/browsers` | `3.3.1` | `Apache-2.0` | — |
| `puppeteer-core` | `25.19.0` | `Apache-2.0` | — |
| `chromium-bidi` | `157.0.8090-0` | `Apache-2.0` | `LICENSE` |
| `webdriver-bidi-protocol` | `1.0.2` | `Apache-2.0` | `LICENSE` |
| `detect-libc`, `@swc/helpers` | `2.1.2`, `0.5.24` | `Apache-2.0` | `LICENSE` |
| `devtools-protocol`, `source-map-js` | `0.0.1724436`, `1.3.0` | `BSD-3-Clause` | `LICENSE` |
| `cliui`, `get-caller-file`, `picocolors`, `semver`, `y18n`, `yargs-parser` | various | `ISC` | `LICENSE*` |
| `mdn-data` | `2.27.1` | `CC0-1.0` | `LICENSE` |
| `tslib` | `2.9.1` | `0BSD` | `LICENSE.txt` |
| Remaining 60 packages (`esbuild`, `hono`, `zod`, `acorn`, `ws`, `undici`, `css-tree`, `fontkit`, `postcss`, etc.) | various | `MIT` | `LICENSE*` |
| Nested subpath manifests (`hono/dist/*`, `nanoid/*`, `tslib/modules`, `zod/*`) | `—` | `UNSPECIFIED` | — |

---

## 5. Calls Used per Provider (Current Session `2026-12-08/09`)

From `.video_editor_storage/logs/llm_calls.jsonl` (`28` logged calls in this pass; zero spend):
- **Groq (`stt`, `whisper-large-v3`)**: `2` records (`1` live call + `1` cache hit; `success=True`).
- **Gemini (`vision`, `gemini-3.5-flash`)**: `14` calls (`13` `success=True`, `1` `success=False`, `0` cache hits).
- **OpenRouter (`vision`, `nvidia/nemotron-3.5-super-vl:free`)**: `12` calls (`12` `success=True`, `0` cache hits; within `<= 40/day` cap).
- **Instagram (`instaloader 4.16.1`, anonymous single-post fetch)**: `1` request for `DgkglznSK1M` (`vic.aigrowth`, `200 OK`, `0` rate-limit blocks in `.video_editor_storage/logs/ig_blocked.log`).

---

## 6. NOT PRACTICAL / NOT AVAILABLE Items & Remaining Risks

- **NOT AVAILABLE — Client Instagram Archive (`arthenic.luxe`, `arthenic.handlooms`)**: Scanned `C:\`, `C:\Users\Kutet`, `D:\`, `Downloads\clients\Arthenic`, and `Downloads\Projects\arthenic`; no pre-downloaded IG asset folder exists on disk. `ig import-existing` and `client index|voice|search` are implemented, unit-tested in `test_intake_phase2.py`, and ready to execute immediately once `<ARTHENIC_FOLDER_PATH>` is provided.
- **NOT AVAILABLE — Phase 3 Optional Funnel Page & Remaining OCR Frames**: No external funnel URL was supplied (`05_research/FUNNEL_NOTES.md` documents the `GROW` comment-to-DM workflow observed directly in `DgkglznSK1M`). In `REFERENCE_ANALYSIS.md`, `12` key frames were OCR'd via the free vision router; the remaining extracted frames list `NOT AVAILABLE` per budget rules. Also `metrics.csv` has `likes=25`, while `comments` and `views` were omitted by Instagram's anonymous JSON (`NOT AVAILABLE`).
- **Remaining Risks**:
  - Anonymous `instaloader` profile/post scraping may be rate-limited (`429`/`401`/login challenge) by Instagram at any time; `ig_fetch.py` intentionally aborts immediately on block without workarounds.
  - CPU memory pressure when running headless Chrome renderers (Remotion ~`1.61 GB`, HyperFrames ~`1.50 GB`) on a laptop with ~`2.5 GB` available RAM; keep `--concurrency 1` / `PRODUCER_LOW_MEMORY_MODE=1`.
  - Free thinking vision models (`nvidia/nemotron-3.5-super-vl:free`) require sufficient `max_tokens` (`800`) + `reasoning` fallback so thinking tokens do not truncate empty `content`.
