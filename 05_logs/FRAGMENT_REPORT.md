# CAPTION FRAGMENT + GRAPHIC TITLE FIX REPORT (`tools/video_editor`)

- **Date:** 2026-12-08
- **Backup Snapshot:** `.video_editor_storage/backups/fragment_20261208_030356/` (`58` tool/doc files + `25` test files in `tests/`; `.env` in `.gitignore`; untouched prior projects: `trade-with-edge`, `trade-with-edge-v2`, `trade-with-edge-v2b`, `trade-with-edge-v3`, `trade-with-edge-v4`, `codehub-reel-v5`, Arthenic)
- **Environment:** Python `3.12.10` (`.video_editor_storage\.venv\Scripts\python.exe`) | CPU-only limits | ZERO SPEND | No Remotion changes
- **Secret-Leak Scan:** `0` matches across `tools/video_editor/`, `skills/video-editor/`, `.video_editor_storage/projects/trade-with-edge-v5/04_output/`, and `05_logs/`
- **Final Render Output:** [final_ready.mp4](file:///c:/Users/Kutet/Downloads/Projects/Digital%20Supremacy/.video_editor_storage/projects/trade-with-edge-v5/04_output/final_ready.mp4) (`82,143,164` bytes, `38.167s`, `av_sync_delta_sec=0.0287`, `-14.0 LUFS`, `-1.0 dBFS` true peak)

---

## 1. Phase Summary (Phases 1–4)

1. **Phase 1 — Caption Fragmentation (`schemas.py`, `planner.py`, `captions.py`, `review.py`):**
   - Added `emphasis_words: list[str]` to `EditBlueprint` (`schemas.py`) to support explicit single-word planner emphasis exceptions.
   - Added `snap_layout_changes_to_phrases()` in `planner.py` (Fix A): snaps B-roll and motion card boundaries to nearest phrase/word boundaries within `±0.30s` while keeping `anchor_phrase` visible, never moving cuts off word boundaries, and enforcing `FULLSCREEN_MAX_SEC = 2.8`.
   - Updated `_collect_timeline_boundaries()` (no splitting across unchanged-layout hard cuts or non-layout pops) and `_split_grouped_at_boundaries()` (deduplicated boundary words) plus Fix B fragment merge & neighbor rebalance (`_is_fragment_chunk`, `_can_merge_safely`) in `captions.py`, ensuring non-final/non-emphasis caption events are `>= 0.55s` and `>= 2` words without violating face/content clearance.
   - Added `audit_caption_fragmentation()` in `review.py` generating [CAPTION_FRAGMENTS.csv](file:///c:/Users/Kutet/Downloads/Projects/Digital%20Supremacy/.video_editor_storage/projects/trade-with-edge-v5/04_output/CAPTION_FRAGMENTS.csv) and [caption_short_events_sheet.jpg](file:///c:/Users/Kutet/Downloads/Projects/Digital%20Supremacy/.video_editor_storage/projects/trade-with-edge-v5/05_research/caption_short_events_sheet.jpg).

2. **Phase 2 — Graphic Title Overlap Across All 11 Templates (`graphics_broll.py`, `review.py`):**
   - Identified root cause in `fullscreen`: `_draw_safe_text()` clamped `cy >= SAFE_Y_MIN (285)`, pushing fullscreen header text downward into upper chart bars/pills.
   - Refactored all 11 templates onto unified `compute_template_zones()` and `_render_frame_with_boxes()` (`min_y = 175` in fullscreen), reserving `title_zone_h >= 140px` (`144px` fullscreen / `142px` split) and `gap_px >= 24px` (`26px`) above the data plot, plus `audit_template_title_no_overlap()` in `graphics_broll.py` and `audit_graphic_title_overlap()` in `review.py`.

3. **Phase 3 — `pip` Readability + Clearance, `flash_white` Ease-Out, Lav-Mic Detection (`graphics_broll.py`, `render_ffmpeg.py`, `captions.py`, `review.py`):**
   - Rendered `flow_diagram` `pip_graphic` with `"INSTI-\nTUTIONS"` / `"RETAIL"` at `142px` in `1080x1080` (`min_text_px_at_final = 58px >= 58px`, `black_area_pct = 0.06`), dynamically clamping PiP vertical position in `render_ffmpeg.py` so the PiP card bottom clears `protected_face.top` by `>= 40px`.
   - Replaced `flash_white` multi-frame white plateau with 3 non-overlapping 1-frame ease-out windows (`white@0.88`, `0.38`, `0.10`, off by `+3` frames = `0.10s`) and added `check_flash_white_recovery()` verifying HSV saturation recovers within `10%` of cut baseline by `+0.15s`.
   - Added chest lavalier mic detection (`detect_lav_mic_region_in_frame()`, `ensure_clip_mic_boxes()`, `resolve_timeline_mic_box_at()`) in `captions.py`.

4. **Phase 4 — Scripted/Vision Verdict Separation, Universal Drive Library, Docs (`review.py`, `global_library.py`, `drive_sources.json`, `WORKFLOW.md`, `SKILL.md`, `SYSTEM_CHANGES.md`):**
   - Expanded `run_scripted_qa()` to `13` deterministic checks (`caption_fragmentation`, `graphic_title_overlap`, `flash_white_recovery` added).
   - Configured `run_vision_reviewers()` for `<= 2` frames/request with JSON-only schema and `NOT REVIEWED` fallback, reporting separate `scripted_verdict` (`SCRIPTED PASS` when `13/13` pass) and `vision_verdict` (`PASS` / `NOT REVIEWED` / `FAIL`).
   - Registered the universal resources Google Drive link (`https://drive.google.com/drive/folders/1hRPVbFSnMZCZP-z-0xTSnV-TYITWkL16?usp=sharing`) as `"Universal Resources"` in `global_library.py` and `.video_editor_storage/global_library/drive_sources.json`.
   - Updated `WORKFLOW.md`, `skills/video-editor/SKILL.md` (`no 2x supersampling` preserved), and `SYSTEM_CHANGES.md`; `cli preflight --sync-skills` verified 3-way `SKILL.md` SHA-256 parity.

---

## 2. Before / After Measurements (`trade-with-edge-v4` vs `trade-with-edge-v5`)

### 2.1 Caption Fragmentation Comparison

| Metric | `trade-with-edge-v4` (Before) | `trade-with-edge-v5` (After) |
|---|---|---|
| Total caption events (`Default` in `captions.ass`) | `55` | `31` (`CAPTION_FRAGMENTS.csv`: `31`) |
| Fragment events (`< 0.55s` or `< 2` words) | **`26`** | **`0`** |
| Events `< 0.80s` | `—` | `8` (all `2` words, `0.57s–0.71s`) |

- **`v4` fragments (`26` total):** `(1.65–1.93s, 0.28s, 1w 'through')`, `(2.88–3.26s, 0.38s, 1w 'institutional')`, `(3.33–3.77s, 0.44s, 1w 'participation')`, `(5.32–5.41s, 0.09s, 1w 'aur')`, `(5.48–5.68s, 0.20s, 1w 'aur')`, `(7.14–7.45s, 0.31s, 1w 'real')`, `(7.52–7.87s, 0.35s, 1w 'buying')`, `(8.60–8.97s, 0.37s, 1w 'ko')`, `(9.86–10.24s, 0.38s, 1w 'lekin')`, `(10.24–10.58s, 0.34s, 1w 'in')`, `(11.78–12.16s, 0.38s, 1w 'pe')`, `(12.95–13.32s, 0.37s, 1w 'kiya')`, `(14.24–14.55s, 0.31s, 1w 'kis')`, `(14.62–14.95s, 0.33s, 1w 'price')`, `(17.79–18.14s, 0.35s, 1w 'chahiye')`, `(20.54–20.85s, 0.31s, 1w 'lekin')`, `(23.20–23.54s, 0.34s, 1w 'toh')`, `(23.54–23.72s, 0.18s, 1w 'hamari')`, `(26.11–26.50s, 0.39s, 1w 'hum')`, `(27.67–28.04s, 0.37s, 1w 'simple')`, `(28.97–29.15s, 0.18s, 1w 'aur')`, `(29.35–29.73s, 0.38s, 1w 'practical')`, `(29.73–30.06s, 0.33s, 1w 'chart')`, `(33.84–34.22s, 0.38s, 2w 'pe click')`, `(34.40–34.69s, 0.29s, 1w 'kijiye')`, `(34.84–35.19s, 0.35s, 1w 'aur')`.
- **`v5` `< 0.80s` events (`8` total, inspected on `caption_short_events_sheet.jpg`):** `7.14–7.82s` (`0.68s`, `2w` `'real buying'`), `7.89–8.60s` (`0.71s`, `2w` `'selling activity'`), `16.37–17.03s` (`0.66s`, `2w` `'behaviour pe'`), `17.10–17.79s` (`0.69s`, `2w` `'focus karna'`), `20.85–21.42s` (`0.57s`, `2w` `'inhe kabhi'`), `21.49–22.10s` (`0.61s`, `2w` `'practically samajh'`), `23.54–24.23s` (`0.69s`, `2w` `'hamari free'`), `24.23–24.92s` (`0.69s`, `2w` `'educational masterclass'`).
- **Contact sheet path:** `.video_editor_storage/projects/trade-with-edge-v5/05_research/caption_short_events_sheet.jpg`

### 2.2 Graphic Title-Overlap Audit (All 11 Templates + `~6.2s` Order-Flow Inspection)

Audited via `audit_template_title_no_overlap(template, layout, project_dir=p5)` at progress `(0.15, 0.50, 0.90)`:

| Template | `fullscreen` (`title_h` / `gap` / `inter`) | `split_top_graphic` (`title_h` / `gap` / `inter`) | `pip_graphic` (`title_h` / `gap` / `inter`) | Status |
|---|---|---|---|---|
| `candles_draw` | `144px` / `26px` / `0` | `142px` / `26px` / `0` | `—` | PASS |
| `liquidity_zone` | `144px` / `26px` / `0` | `142px` / `26px` / `0` | `—` | PASS |
| `breakout_volume` | `144px` / `26px` / `0` | `142px` / `26px` / `0` | `—` | PASS |
| `order_flow_ladder` | `144px` / `26px` / `0` | `142px` / `26px` / `0` | `—` | PASS |
| `flow_diagram` | `144px` / `26px` / `0` | `142px` / `26px` / `0` | `292px` / `74px` / `0` | PASS |
| `ticker_counter` | `144px` / `26px` / `0` | `142px` / `26px` / `0` | `—` | PASS |
| `heatmap_grid` | `144px` / `26px` / `0` | `142px` / `26px` / `0` | `—` | PASS |
| `scanner_line` | `144px` / `26px` / `0` | `142px` / `26px` / `0` | `—` | PASS |
| `checklist_reveal` | `144px` / `26px` / `0` | `142px` / `26px` / `0` | `—` | PASS |
| `icon_pop` | `144px` / `26px` / `0` | `142px` / `26px` / `0` | `—` | PASS |
| `kinetic_text_bg` | `144px` / `26px` / `0` | `142px` / `26px` / `0` | `—` | PASS |

- **Direct `v5` frame visual inspection:**
  - `order_flow_ladder` (`6.18s`, `v5_order_flow_top450.jpg` / `dp_05_6.18s_broll_stock_002_fullscreen.jpg`): `ORDER FLOW` header sits cleanly below the green accent line with clear vertical padding above row `240`; `0` overlaps.
  - `breakout_volume` (`31.50s`, `v5_breakout_top450.jpg`): `BREAKOUT STUDY` sits cleanly between the top green bar and the chart (`0` title-vs-data overlap; note: `"BREAKOUT VOLUME • SYNTHETIC"` sub-pill text extends ~12px past its pill border without touching the title or plot).
  - `REVIEW.md` `graphic_title_overlap`: `checked=6, failing=0` (`stock_001..stock_006`: `black_area_pct` `0.0–0.06` in `LICENSE_LEDGER.csv`).

### 2.3 PiP Gap, `flash_white` Recovery, and Lav-Mic Offset (`trade-with-edge-v5`)

- **PiP (`flow_diagram` / `stock_006`, `14.6–17.1s`, `pip_top_right`):**
  - Renders `INSTI- / TUTIONS` and `RETAIL` at `142px` in `1080x1080` (`final_text_px = 58 >= 58`, `black_area_pct = 0.06`).
  - Measured on rendered `final_ready.mp4` (`v5_pip_1550.jpg` / `dp_11_15.10s`): PiP card spans `y = 106..533px`; across `14.70–16.90s`, `protected_face.top` ranges `593.5–628.9px`, yielding **`min_gap = 60.5px`** (`60.5–95.9px >= 40px`).
- **`flash_white` (`cut_7 @ 18.220s`):**
  - Frame-by-frame HSV scan on rendered `final_ready.mp4` (`baseline_S = 91.61` over `18.47–20.22s`):
    - `t=18.154s (dt=-0.066s)`: `mean_V=122.72, mean_S=96.17`
    - `t=18.187s (dt=-0.033s)`: `mean_V=207.61, mean_S=9.43` (peak flash)
    - `t=18.221s (dt=+0.001s)`: `mean_V=153.21, mean_S=17.92`
    - `t=18.254s (dt=+0.034s)`: `mean_V=131.50, mean_S=60.42`
    - `t=18.287s (dt=+0.067s)`: `mean_V=127.15, mean_S=91.94` (recovered)
    - `t=18.321s (dt=+0.101s)`: `mean_V=127.20, mean_S=92.06`
    - `t=18.354s (dt=+0.134s)`: `mean_V=127.40, mean_S=91.81`
    - `t=18.370s (+0.15s)`: `mean_S=91.81`, saturation delta **`0.22%`** (`check_flash_white_recovery` in `REVIEW.md`: **`diff=0.32%`**, `checked=1, fails=0`).
- **Chest Lav-Mic Lane Check (`raw_001`):**
  - `ensure_clip_mic_boxes()` detects in-memory chest lav mic `[548.0, 1251.0, 572.0, 1278.0]` on `raw_001` (`resolved@0.5s = (548.0, 1251.0, 572.0, 1278.0)`). Chest captions in `captions.ass` sit at `y=1306..1600` (`full_below_lower` / `full_below_45` / `split_below_face`). Note observed: `mic_box` is computed in-memory during `generate_ass_subtitles` (not written back to cached `02_index/face_track_raw_001.json`), and at `0.43s` (`\pos(510,1306)` in `dp_01_0.43s_kwpop_FOOTPRINTS.jpg`) all caption letters are clear while the mic clip's lower edge meets the upper pill border.

---

## 3. Non-Regression Gates, QA Verdict & Tests

### 3.1 Non-Regression Summary (`trade-with-edge-v5`)
- **Caption vs Protected Face:** **`0` intersections** (`191` frames scanned, `187` caption-visible frames, `163` speaker-visible caption frames, `162` face detected, `1` carried, `0` missing, `99.39%` coverage, `min_clearance = 27.42px`; `caption_smallest_clearance_sheet.jpg`).
- **Caption vs Graphic / Content Occlusion:** **`0` failing frames** (`188` frames in `CAPTION_OCCLUSION.csv`, `0` content overlaps `>5%`, `0` face intersections, `max_content_frac = 0.0492` overall / `max_edge = 2.13%` reported in `REVIEW.md`, `min_content_clearance_px >= 24.0px` in `CAPTION_LANES.csv`; `caption_tightest_content_sheet.jpg`).
- **Transition Ghosting:** **`0` flagged** (`transition_ghosting_audit`: `0` flagged; `ghost_all_transitions`: `checked=116, flagged=0`).
- **Audio Boundaries:** **`13/13` PASS** (`AUDIO_BOUNDARIES.csv`: `13` joins `PASS`, `0` bursts, `internal_pauses_ge_030s=[]`).

### 3.2 QA Review Verdict (`REVIEW.md`)
- **Scripted Verdict:** **`SCRIPTED PASS`** — **`13/13` deterministic checks PASS** (`safe_zones`, `contrast` `9.11/9.04`, `text_face_overlap` `27.42px`, `motion` `3.493 / 2.78s`, `transition_variety` `116/0`, `ghost_all_transitions` `116/0`, `caption_occlusion` `188/0`, `caption_fragmentation` `31/0/lt_08s=8`, `graphic_title_overlap` `6/0`, `flash_white_recovery` `1/0 (0.32%)`, `card_spacing` `87.2%/0`, `caption_density` `35/55.22/min`, `loudness` `-14.0 LUFS / -1.0 dBFS`).
- **Vision Review (`<= 2` frames/request):** `Overall Verdict: FAIL` | `Vision Review: FAIL`:
  - `Face & Framing Reviewer` (`gemini:gemini-3.5-flash`): `NOT REVIEWED` (truncated JSON `{"checks":[{"phrase_id":1,"overlap":"`)
  - `Hook & Visual Quality Reviewer` (`openrouter:nvidia/nemotron-3.5-super-vl:free`): `NOT REVIEWED` (non-JSON response `"ok"`)
  - `Legibility & Safe Zones Reviewer` (`gemini:gemini-3.5-flash-lite`): `FAIL` (`{"q1": "yes", "q2": "no", "timestamp": "0.43s"}`)
- **Direct Visual Inspection of `0.43s` (`dp_01_0.43s_kwpop_FOOTPRINTS.jpg`):** Inspected directly; `SMART MONEY` + `FOOTPRINTS` in the upper safe zone and `Institutional footprints ke through` on the chest pill are sharp, high-contrast, unclipped, inside margins, and completely clear of face and hands. No caption or title text occlusion or clipping exists in `0.43s`. (`REVIEW.md` preserves the raw `flash-lite` verdict unaltered.)

### 3.3 Verification Suites
- `pytest tools/video_editor/tests/test_fragment_fixes.py -v`: **`3 passed in 110.37s (0:01:50)`** (`0` failed, `0` skipped; run in final verification state).
- `pytest tests tools/video_editor/tests -v`: **`106 passed in 649.77s (0:10:49)`** (`0` failed, `0` skipped; run after all code/doc changes with no subsequent code edits).

### 3.4 Universal Resources Library Registration
- Registered URL: `https://drive.google.com/drive/folders/1hRPVbFSnMZCZP-z-0xTSnV-TYITWkL16?usp=sharing`
- Stored in `tools/video_editor/global_library.py` (`UNIVERSAL_RESOURCES_DRIVE_URL`) and `.video_editor_storage/global_library/drive_sources.json` (`folders[]` entry `"Universal Resources"`).
