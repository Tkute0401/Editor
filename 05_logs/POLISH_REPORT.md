# POLISH PASS REPORT (`tools/video_editor`)

- **Date:** 2026-12-06
- **Backup Snapshot:** `.video_editor_storage/backups/polish_20261207_004951/` (`.env` verified in `.gitignore`, untouched prior projects: `trade-with-edge`, `trade-with-edge-eval`, `trade-with-edge-v2`, `trade-with-edge-v2b`, `codehub-reel-v5`)
- **Environment:** Python `3.12.10` (`.video_editor_storage\.venv\Scripts\python.exe`) | CPU-only limits | ZERO SPEND | No Remotion changes
- **Final Render Output:** `.video_editor_storage/projects/trade-with-edge-v3/04_output/final_ready.mp4` (`1080x1920`, `30.0 fps`, `is_vfr: false`, `38.233s`, `av_sync_delta_sec: 0.0093`, `-14.0 LUFS`, `-1.0 dBFS` true peak)

---

## 1. Phase Summary (Phases 1–8)

1. **Phase 1 — Face-Aware Caption Lanes (`face_detector.py`, `captions.py`, `review.py`, `render_ffmpeg.py`):**
   - Added `expand_protected_face_box()` (`+10% L/R`, `+8%` top, `+25%` bottom chin/neck expansion + `36px` margin) and `track_video_faces_yunet()` (`0.2s` step over speaker footage, linear interpolation, `<= 1.0s` carry-forward on gaps without treating missing detections as clear, reporting `coverage_pct`).
   - Updated `captions.py` with `box_edge_clearance()`, `estimate_caption_bbox()`, geometric lane selection (`full-frame` under protected box inside IG 4:5 `y <= 1330, x 60..960`; `split_top_graphic` above the divider bar in the top graphic panel or clear below chin; 2-word wrap fallback), `>= 36px` phrase-span clearance with lane hysteresis, and `04_output/CAPTION_LANES.csv`.
   - Added 5fps full-render YuNet scan `verify_caption_lanes_5fps()` blocking render on any visible caption intersecting the protected face box and writing 12-frame `05_research/caption_smallest_clearance_sheet.jpg`.

2. **Phase 2 — Caption Text Quality (`captions.py`, `render_ffmpeg.py`):**
   - Fixed `time_remap()` boundary-word overlap duplication across abutting sub-beat cuts (`mein mein`, `buying buying`, `kaise kaise`).
   - Added `normalize_caption_casing()` (sentence-start capitalization, whitelisted acronyms, mid-sentence lowercase Hinglish function words) and `validate_caption_transcript_alignment()` (`104/104` words aligned in `v3`, `0` duplicates, `0` dropped words).

3. **Phase 3 — Keyword Pops (`captions.py`):**
   - Redesigned `KeywordPopSmall` / `KeywordPopAccent` (`157px` `>= 8%` height on `1920h`, `BorderStyle=1` clean soft shadow, removing the opaque/translucent rectangular box).
   - Added `active_graphic_content_rects_at()` and enforced `>= 40px` clearance against both the protected face box and graphic bars/labels (skipping pops cleanly over fullscreen charts when no empty `>= 40px` region exists).

4. **Phase 4 — AI Asset Gate (`ingest.py`, `stock_finder.py`, `broll_sourcing.py`):**
   - Added `next_ai_clip_id()` (`ai_NNN`, never `stock_NNN`) and `source` / `ai_generated` columns to `04_output/LICENSE_LEDGER.csv`.
   - Added `validate_flux_prompt()`, `build_flux_beat_prompt()`, `check_and_autograde_palette()` (`+/- 20 deg` hue gate + auto-grade), `check_ai_relevance_gate()` (CLIP ONNX score `>= 3.0`), `768x1024` FLUX defaults, and `AI_FULLSCREEN_PRIMARY_BLOCKED` blocking `ai_generated` assets from non-`pip`/`overlay_texture` slots.
   - **Live `trade-with-edge-v3` Inspection Decision:** Generated 1 Cloudflare FLUX image (`ai_001`, `57.6` free-tier neurons; auto-graded hue diff `22.28 deg -> 7.08 deg`, CLIP score `5.0`, `prefer_generated_chart=True`). Visual inspection of `.video_editor_storage/projects/trade-with-edge-v3/05_research/frames/ai_001_mid.jpg` showed FLUX hallucinated garbled text `"Real buying seLLiNG"`; per Phase 4 rules (`prefer_generated_chart` + reject garbled/off-concept AI stills), `ai_001` was excluded from the `v3` blueprint and replaced cleanly with procedural `gfx_flow_diagram.mp4` (`stock_006`, `original_generated`).

5. **Phase 5 — Transitions & Ghosting Gate (`planner.py`, `review.py`, `render_ffmpeg.py`):**
   - Added `validate_no_same_angle_crossfade()` (`SAME_ANGLE_CROSSFADE`, blocking `dissolve`/`crossfade`/`blur_through` on same `clip_id` without B-roll boundary or `is_topic_change=True`).
   - Added `check_transition_ghosting()` using midpoint frame differencing & Canny double-edge intersection against `t - 0.25s` and `t + 0.25s` neighbors (`28` transitions/boundaries checked in `v3`, `0` flagged).

6. **Phase 6 — Chart Polish (`graphics_broll.py`, `visual_treatments.json`):**
   - Re-built candlestick templates (`candles_draw`, `liquidity_zone`, `breakout_volume`) with non-doji steps and minimum solid body heights `>= 12px`, `2px` wicks, left Y-axis ticks, pill sizing, and data-aligned range/liquidity boxes; added column/row ticks & density gradient legend to `heatmap_grid` (`polish_charts_sheet.jpg`).
   - Restricted `heatmap_grid` in `tools/video_editor/visual_treatments.json` exclusively to `heatmap_data` beats.

7. **Phase 7 — Batched Vision Review & Docs (`review.py`, `WORKFLOW.md`, `SKILL.md`, `SYSTEM_CHANGES.md`):**
   - Updated Face & Framing Reviewer in `run_vision_reviewers()` to send `<= 4` frames per request with `max_tokens=400`, strict JSON schema (`phrase_id`, `overlap`, `timestamp`), 1 retry on failure, and `NOT REVIEWED` fallback. Primary gate remains the 5fps YuNet check (`verify_caption_lanes_5fps`).
   - Updated `tools/video_editor/WORKFLOW.md`, `skills/video-editor/SKILL.md`, and `SYSTEM_CHANGES.md`; ran `cli preflight --sync-skills` verifying 3-way `SKILL.md` SHA-256 parity.

8. **Phase 8 — Speech Boundary Map & Pause Budget (`audio_boundaries.py`, `render_ffmpeg.py`):**
   - Added `build_speech_map()` (16kHz PCM RMS VAD + word timestamps + isolated `non_script_sounds` detection `> 12 dB` below median speech, `< 0.6s`, adj `>= 0.25s` silence) writing `02_index/speech_map.json`.
   - Added `snap_and_trim_cuts_to_speech_map()` (cut onset `-0.10s`, tail `+0.15s` / `+0.25s` dramatic, excludes flagged cues, trims internal pauses `> 0.35s` to `0.15s` with `cut` + `punch_in`, caps join pauses `<= 0.18s` preserving `~0.06s` room tone) and `audit_audio_boundaries()` writing `04_output/AUDIO_BOUNDARIES.csv` and failing strict renders on joins `> 0.30s` or flagged bursts.

---

## 2. Before / After Measurements (`trade-with-edge-v2` vs `trade-with-edge-v3`)

*(v2 measured read-only from `.video_editor_storage/projects/trade-with-edge-v2/`; v3 measured from `.video_editor_storage/projects/trade-with-edge-v3/`.)*

| Metric | `trade-with-edge-v2` (Before) | `trade-with-edge-v3` (After) | Notes |
|---|---|---|---|
| **Face Track Coverage (`raw_001`)** | `99.44%` (5fps on v2 MP4) | `100.0%` (`165/165` speaker caption frames, `0` carried, `0` missing) | Continuous `0.2s` YuNet tracking |
| **Caption Frames Touching Protected Face (`5fps` YuNet)** | **`35` intersections** (`min_clearance = -155.4px` over `207` checked frames) | **`0` intersections** (`min_clearance = 36.0px` across all 26 lanes in `CAPTION_LANES.csv`; `0` intersections over `192` frames; `12`-frame smallest-clearance sheet `caption_smallest_clearance_sheet.jpg` verified) | Chin/neck overlaps eliminated; `split_top_graphic` lanes placed cleanly above divider bar |
| **Duplicated Adjacent Words in Captions** | **`2` found** (`mein mein`, `buying buying` in ASS; `kaise kaise` in v2 SRT) | **`0` found / `0` fixed failures** (`104/104` words aligned, `0` drops) | Boundary midpoint dedup + Hinglish lowercase casing preserved |
| **Transitions Flagged for Ghosting** | `0` flagged (`25` checked), `cut[3]` used same-angle `blur_through` | **`0` flagged** (`28` boundaries checked; `0` same-angle crossfades) | Same-angle edits converted to hard `cut` + `punch_in`/`alt_112` |
| **Failing Audio Joins (`> 0.30s` or Non-Script Burst)** | **`8` failing joins** (max join pause `0.65s`; `cut_05->cut_06` `0.45s` + burst; `cut_08->cut_09` burst; `cut_09->cut_10` `0.625s`) | **`0` failing joins** (`13/13` joins `PASS` in `AUDIO_BOUNDARIES.csv`; pause range `0.00s`–`0.20s`, `0` bursts) | Director cue before `cut_09` (`70.20..70.725s` + `0.575s` silence) excluded cleanly (`source_start=71.22s`) |
| **Remaining Internal Pauses `>= 0.30s`** | **`1`** (`cut_09` timeline `24.125s..24.700s`, `0.575s`) | **`0` (`[]`)** | Measured across all `14` cuts |
| **Loudness & A/V Sync** | `-14.1 LUFS` | **`-14.0 LUFS`**, True Peak **`-1.0 dBFS`**, `av_sync_delta_sec = 0.0093s` | Broadcast compliant, CFR `30.0 fps` |
| **License Ledger (`LICENSE_LEDGER.csv`)** | Cleared (1 AI asset misnamed `stock_006` / `576x1024`) | **100% cleared (`0` UNKNOWN rows)**; `source` & `ai_generated` columns populated | `music_track: null`, 2 CC-BY 4.0 Openverse SFX + 6 procedural graphics |
| **Scripted QA (`REVIEW.md`)** | `8/8 PASS` (prior naive 16-frame face check) | **`8/8 PASS`** (strict 5fps YuNet + ghosting check) | Vision reviewers in latest `--local-only` `REVIEW.md`: `NOT REVIEWED`; earlier router run returned `Legibility: PASS`, `Hook: PASS`, `Face & Framing (4 frames JSON): NOT REVIEWED` (truncated response) |

---

## 3. Verification Commands & Test Results

- **Full Pytest Suite (`.video_editor_storage\.venv\Scripts\python.exe -m pytest tests tools/video_editor/tests -v`):**
  - Result: **`98 passed in 405.36s (0:06:45)`** (`0` failed, `0` skipped — covering golden E2E, unit, Foundation Phases 0–5, Supply Phases 0–5, QuickFixes, Creative Phases 1–5, and Polish Phases 1–8).
- **Skill Parity (`cli preflight --sync-skills`):**
  - `[INFO] 3-way video-editor SKILL.md SHA-256 parity verified.`
- **Secret Leak Scan (`audit_v3.py`):**
  - `SECRET_LEAK_SCAN_COUNT: 0` across `trade-with-edge-v3/`, `tools/video_editor/`, `skills/video-editor/`, and `SYSTEM_CHANGES.md`.
- **Visual Artifact Inspections (`read_file`):**
  - `.video_editor_storage/projects/graphics-bench/05_research/polish_charts_sheet.jpg`
  - `.video_editor_storage/projects/trade-with-edge-v3/05_research/frames/ai_001_mid.jpg` (led to Phase 4 exclusion)
  - `.video_editor_storage/projects/trade-with-edge-v3/05_research/caption_smallest_clearance_sheet.jpg`
  - `.video_editor_storage/projects/trade-with-edge-v3/02_index/sheets/final_preview_dense_grid.jpg`
