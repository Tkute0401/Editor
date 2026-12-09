# REGRESSION FIX PASS REPORT (`tools/video_editor`)

- **Date:** 2026-12-07
- **Backup Snapshot:** `.video_editor_storage/backups/regression_20261208_000458/` (`57` files; `.env` in `.gitignore`; untouched prior projects: `trade-with-edge`, `trade-with-edge-v2`, `trade-with-edge-v2b`, `trade-with-edge-v3`, `codehub-reel-v5`, Arthenic)
- **Environment:** Python `3.12.10` (`.video_editor_storage\.venv\Scripts\python.exe`) | CPU-only limits | ZERO SPEND | No Remotion changes
- **Final Render Output:** `.video_editor_storage/projects/trade-with-edge-v4/04_output/final_ready.mp4` (`1080x1920`, `30.0 fps`, `is_vfr: false`, `38.167s`, `av_sync_delta_sec: 0.0287`, `-14.0 LUFS`, `-1.0 dBFS` true peak)

---

## 1. Phase Summary (Phases 1–5)

1. **Phase 1 — Graphic- & Card-Aware Caption Lanes + 5fps Pixel Occlusion Gate (`captions.py`, `render_ffmpeg.py`, `review.py`):**
   - Expanded `active_graphic_content_rects_at()` and added `_active_keyword_pop_reserved_rects_at()` so caption placement protects expanded YuNet face boxes (`>= 36px` preferred), full `split_top_graphic` upper chart panel `[0..half_h]`, fullscreen graphic panels, `pip` overlays, `motion_cards`, and active `keyword_pops` with `>= 24px` clearance.
   - Added `_collect_timeline_boundaries()` and `_split_grouped_at_boundaries()` (`50ms` outgoing / `20ms` incoming boundary guard) so phrases split cleanly across cuts, layout changes, card entries, and keyword pops; disallowed `broll_*` lane carryover outside `fullscreen`; and removed any inside-chart top lane in `split_top_graphic`.
   - Added single-pass exact-frame `select='not(mod(n,6))'` decimated `temp/captionless_540_5fps.mp4` extraction in `render_ffmpeg.py` and `verify_caption_occlusion_5fps()` in `review.py` (Canny `60/150` edge density in graphic/card/B-roll zones `<= 5%`, `0` protected face or content rect intersections), writing `04_output/CAPTION_OCCLUSION.csv`, saving 12-frame `05_research/caption_tightest_content_sheet.jpg`, and raising `RENDER_BLOCKED: CAPTION_CONTENT_OCCLUSION` on failure.

2. **Phase 2 — Hard-Cut Optical Overlays & All-Transition Ghosting Detector (`render_ffmpeg.py`, `review.py`):**
   - Configured `NO_CROSSFADE_OVERLAY_PRESETS = {"light_leak", "glow_burst", "flash_white"}` with `0.0s` video crossfade overlap (hard cut), restricted `xfade` strictly to B-roll cuts, aligned `light_leak_warm.mp4` (`0.833s` measured peak) directly onto the cut timestamp, and reinforced optical presets with brief peak flashes on `t_cut`.
   - Upgraded `check_transition_ghosting()` to scan ALL transitions (`cut`, `xfade`, `broll_in/out`, optical overlays) with `0.03s` burst sampling, sequential forward decode, half-contrast mid-frame Canny (`38/105` vs `60/150`), and YuNet multi-face / confidence-split detection — confirming detection of `v3`'s `cut_04_light_leak_p003` ghost at `9.81s`.

3. **Phase 3 & Phase 4 — `1:1` Legible PiP & Fullscreen Fill / `2.8s` Cap (`graphics_broll.py`, `planner.py`, `broll_sourcing.py`, `visual_treatments.json`):**
   - Added `TEMPLATE_METADATA` (`min_text_px`, `pip_ok`, `pip_min_text_px`), `PIP_MIN_FINAL_TEXT_PX = 58`, `FULLSCREEN_MAX_SEC = 2.8`, and `measure_black_area_pct()`.
   - Implemented `_render_pip_square_frame()` rendering `pip_graphic` (`flow_diagram`, `stock_006`) at `1080x1080` with `156px` `INST`/`RETAIL` labels (`64px >= 58px` at `442x442` composite scale).
   - Replaced black fullscreen letterbox areas in `graphics_broll.py` with a lit vertical slate gradient (`RGB (16, 23, 35)`) and enlarged panel bounds (`[56..1024, 165..1382]`), and enforced `FULLSCREEN_GRAPHIC_TOO_LONG` (`2.8s`), `PIP_TEMPLATE_NOT_ALLOWED` / `PIP_TEXT_TOO_SMALL`, and `FULLSCREEN_BLACK_AREA_EXCEEDED` (`>20%`).

4. **Phase 5 — Scripted QA & Batch Vision Reviewers (`review.py`):**
   - Added `caption_occlusion` and `ghost_all_transitions` checks to `run_scripted_qa()` (`10/10` deterministic checks).
   - Updated all 3 router vision reviewers in `run_vision_reviewers()` (`_parse_reviewer_json`) to send `<= 4` frames per request with JSON-only schema, single retry, and honest `NOT REVIEWED` fallback.

---

## 2. Before / After Measurements (`trade-with-edge-v3` vs `trade-with-edge-v4`)

*(Both measured directly on `.video_editor_storage/projects/trade-with-edge-v3/` and `.video_editor_storage/projects/trade-with-edge-v4/` in this session; `v3` was never modified.)*

| Metric | `trade-with-edge-v3` (Before) | `trade-with-edge-v4` (After) | Notes |
|---|---|---|---|
| **Caption vs Graphic / Card Rect Overlaps (`5fps` ASS vs active rects)** | **`62` overlapping frames** (`38` split-panel overlaps, `5` card overlaps out of `189` checked) | **`0` overlapping frames** (`0` split-panel, `0` card overlaps out of `173` checked) | `min_content_clearance_px >= 24.0px` in `CAPTION_LANES.csv` |
| **Pixel Caption-vs-Content Occlusion (`verify_caption_occlusion_5fps`)** | Chart/card Canny baseline: `10.18%` (`4s`), `8.40%` (`11s`), `13.26%` (`24.6s` card) | **`0` failing frames** (`176` checked, `0` content overlaps `>5%`, `0` face intersections, **`max_edge = 4.68%`**) | `04_output/CAPTION_OCCLUSION.csv` + 12-frame `05_research/caption_tightest_content_sheet.jpg` (`max=4.7%`, `fails=0`) |
| **Caption vs Protected Face (`5fps` YuNet scan)** | `0` intersections | **`0` intersections** (`191` checked, `151/151` visible speaker frames `100.0%` coverage, `min_clearance = 11.0px`) | `05_research/caption_smallest_clearance_sheet.jpg` (`min=11.0px`, `intersects=0`) |
| **All-Transition Ghosting (`check_transition_ghosting`)** | **`1` flagged** (`cut_04_light_leak_p003 @ 9.81s`, `double_edge=0.269`, `between_ratio=0.326` of `116` checks) | **`0` flagged** (`116/116` checked in `review`, `51/51` windows in `render`) | Hard cut + peak-aligned additive optical overlays |
| **PiP Minimum Text Size (`gfx_flow_diagram.mp4`, `stock_006`)** | `1080x1920` scaled `0.2302x` (~`6–10px` at composite scale; `47.56%` source near-black) | `1080x1080` `pip_graphic` scaled `0.4093x` to `442x442` (**`64px >= 58px`** from `156px` source labels; `0.06%` source black in ledger / `0.11%` measured) | `pip_ok=True` in `LICENSE_LEDGER.csv` |
| **Fullscreen Graphic Black Area (`s2 @ 6.5s`, `s5 @ 31.5s`)** | Source near-black: **`47.77%` / `47.98%`** (rendered `<24` luma: `86.05%` / `90.45%`, mean luma `19.1` / `14.0`) | Source near-black: **`0.02%` / `0.06%`** (`<= 20%`); rendered mean luma raised to **`35.4` / `25.6`** (`<16` luma `43.78%` / `45.53%`, `<20` `56.76%` / `61.89%`, `<24` `71.11%` / `78.24%` due to graded vignette over outer slate `(16,23,35)`) | Durations `2.25s` and `2.60s` (`<= 2.8s` limit) |
| **Audio Boundaries (`AUDIO_BOUNDARIES.csv`)** | `13/13` PASS | **`13/13` PASS** (`0` failing joins, `0` bursts, `0` internal pauses `>= 0.30s`) | Non-regression invariant preserved |
| **License Ledger (`LICENSE_LEDGER.csv`)** | `100%` cleared (`0` UNKNOWN) | **`100%` cleared** (`0` UNKNOWN, `music_track: null`, 2 CC-BY 4.0 Openverse SFX + 6 procedural graphics + `raw_001`) | `--client-delivery` gate verified |
| **Scripted QA & Live Router Review (`REVIEW.md`)** | `8/8 PASS` (prior checks) | **`10/10 PASS`** scripted checks; live router vision reviewers (`<=4` frames JSON): `Legibility = PASS` (`gemini:gemini-3.5-flash-lite`), `Face & Framing = NOT REVIEWED` (truncated JSON on `gemini:gemini-3.5-flash`), `Hook & Visual Quality = NOT REVIEWED` (empty response on `openrouter:nvidia/nemotron-3.5-super-vl:free`) -> Verdict `NOT REVIEWED` | No quota coercion; non-`--local-only` run executed cleanly |

---

## 3. Verification Commands & Evidence Paths

- **Strict Client-Delivery Render (`cli render --project trade-with-edge-v4 --strict --client-delivery`):** exited `0` (`verified=true`, `duration_sec=38.167`, `av_sync_delta_sec=0.0287`, `-14.0 LUFS`, `-1.0 dBFS`, `CAPTION_FACE_INTERSECTION=0`, `CAPTION_CONTENT_OCCLUSION=0 fails`, `TRANSITION_GHOSTING=0 flagged`, `AUDIO_BOUNDARIES=13/13 PASS`).
- **Live Creative Review (`cli review --project trade-with-edge-v4`):** exited `0` (`scripted.all_passed=true`, `10/10` checks `PASS`; overall verdict `NOT REVIEWED` due to 2 router model partial/empty responses).
- **Tightest Caption-vs-Content 12-Frame Sheet:** `.video_editor_storage/projects/trade-with-edge-v4/05_research/caption_tightest_content_sheet.jpg` (`max_edge=4.7% | fails=0`, visually inspected via `read_file`).
- **Smallest Caption-vs-Face 12-Frame Sheet:** `.video_editor_storage/projects/trade-with-edge-v4/05_research/caption_smallest_clearance_sheet.jpg` (`min=11.0px | intersects=0`, visually inspected via `read_file`).
- **Dense Storyboard Grid:** `.video_editor_storage/projects/trade-with-edge-v4/02_index/sheets/final_preview_dense_grid.jpg` (visually inspected via `read_file`).
- **Skill Parity (`cli preflight --sync-skills`):** `[INFO] 3-way video-editor SKILL.md SHA-256 parity verified.` (`no 2x supersampling` preserved verbatim in `tools/video_editor/WORKFLOW.md` and `skills/video-editor/SKILL.md`).
- **Full Repository Pytest Suite (`.video_editor_storage\.venv\Scripts\python.exe -m pytest tests tools/video_editor/tests -v`):** **`103 passed in 563.29s (0:09:23)`** (`0` failed, `0` skipped — including 5 new tests in `tools/video_editor/tests/test_regression_fixes.py`).
- **Secret Leak Scan:** `0` `.env` secret values found across `tools/video_editor/*.py`, `05_logs/*.md`, `SYSTEM_CHANGES.md`, `tools/video_editor/WORKFLOW.md`, and `skills/video-editor/SKILL.md`.
