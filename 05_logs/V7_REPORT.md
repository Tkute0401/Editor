# Video Editor v7 Pass Report

- **Date**: `2026-12-09`
- **Backup**: `.video_editor_storage/backups/v7_pass_20261209_222619` (`tools/video_editor` + `skills/video-editor-effects`; `trade-with-edge-v6` and Arthenic untouched)
- **Preflight**: `python -m tools.video_editor.cli preflight` exited `0` (`310.21 GB free >= 5.0 GB`, CPU-only mode, Remotion `4.0.242`, 3-way `SKILL.md` SHA-256 parity verified)
- **Full Pytest Suite**: `python -m pytest tests tools/video_editor/tests -v` -> **`126 passed in 462.04s (0:07:42)`** (`0` failed, `0` skipped; includes `7 passed` in [test_v7_regressions.py](file:///C:/Users/Kutet/Downloads/Projects/Digital%20Supremacy/tools/video_editor/tests/test_v7_regressions.py))

---

## 1. Deliverables

- **v7 Client Delivery Render** (`--client-delivery --strict --yes-ffmpeg-cards`, cleared assets only):
  [trade-with-edge-v7_client/04_output/final_ready.mp4](file:///C:/Users/Kutet/Downloads/Projects/Digital%20Supremacy/.video_editor_storage/projects/trade-with-edge-v7_client/04_output/final_ready.mp4) (`1080x1920`, `30.0 fps`, `38.167 s`, `av_sync_delta = 0.0287 s`, `-14.0 LUFS`, `-1.0 dBFS`)
- **v7 Draft Render** (`--allow-unknown-license --strict --yes-ffmpeg-cards`, `6` `universal_resources` assets + `DRAFT - UNCLEARED ASSETS` burn-in):
  [trade-with-edge-v7_draft/04_output/final_ready.mp4](file:///C:/Users/Kutet/Downloads/Projects/Digital%20Supremacy/.video_editor_storage/projects/trade-with-edge-v7_draft/04_output/final_ready.mp4) (`1080x1920`, `30.0 fps`, `38.167 s`, `av_sync_delta = 0.0287 s`, `-14.0 LUFS`, `-1.0 dBFS`)
- **Approved Storyboard**: [storyboard.md](file:///C:/Users/Kutet/Downloads/Projects/Digital%20Supremacy/03_blueprint/storyboard.md) (approved via `03_blueprint/storyboard.approved`)
- **Reference Analysis (`DgkglznSK1M`)**: [REFERENCE_ANALYSIS.md](file:///C:/Users/Kutet/Downloads/Projects/Digital%20Supremacy/01_input/reference/ig/DgkglznSK1M/REFERENCE_ANALYSIS.md)
- **Universal Resources Provenance**: [UNIVERSAL_RESOURCES_PROVENANCE.md](file:///C:/Users/Kutet/Downloads/Projects/Digital%20Supremacy/05_research/UNIVERSAL_RESOURCES_PROVENANCE.md)

---

## 2. Before vs After Numbers (`v6` -> `v7_client` / `v7_draft`)

| Metric | Before (`v6`) | After (`v7_client`) | After (`v7_draft`) |
|---|---:|---:|---:|
| **Phase 1(a) `glow_burst` at `23.12 s`** | YUV `blend=all_mode=screen` caused purple/magenta tint (`23.10–23.20 s`) | RGB24 warm-white + accent `#84CC16` blend; `hue_shift_outside_accent_deg = 13.21°` (`< 25°`), `halo_edge_spike = 0.0023`, `clip = 0.0002` | `hue_shift_outside_accent_deg = 13.96°` (`< 25°`), `halo_edge_spike = 0.0026`, `clip = 0.0002` |
| **Phase 1(b) Mid & End CTA Cards** | `"JOIN NOW"` only `0.90 s` at `37.256 s`; no card during `34.0–37.2 s` spoken CTA | `FREE MASTERCLASS` (`23.89 s`, `2.15 s`, `'free'`) + `CLICK BELOW TO JOIN` (`34.12 s`, `3.30 s`, `'click'`, ends `0.75 s` before end) | `FREE MASTERCLASS` (`23.89 s`, `2.15 s`, `'free'`) + `CLICK BELOW TO JOIN` (`34.12 s`, `3.30 s`, `'click'`, ends `0.75 s` before end) |
| **Phase 1(c) `split_top_graphic` Caption Lanes** | `5/7` `split_below_divider`; `2/7` in `split_below_face` (`y > 1581` Reels UI); min face clearance `32.79 px` | **`8/8` (`100%`) `split_below_divider`** (`half_h + 24.0 px`); **`0` in `split_below_face` / Reels UI**; min face clearance `48.61 px` | **`8/8` (`100%`) `split_below_divider`** (`half_h + 24.0 px`); **`0` in `split_below_face` / Reels UI**; min face clearance `48.61 px` |
| **Phase 1(d) Layout Switch Headroom (`~23.5 s`)** | Forehead cropped on `split -> full-frame` boundary | `layout_switch_framing`: **`63` / `69` frames checked, `0` failures** | `layout_switch_framing`: **`69` frames checked, `0` failures** |
| **Phase 2 Ref STT Language (`DgkglznSK1M`)** | Forced `hi` caused Devanagari in English sentences | Auto-detect `english`, `hinglish_prompt=False`, `contains_devanagari=False` | (shared) |
| **Phase 2 Ref Local OCR (`DgkglznSK1M`)** | Vision quota calls needed | `rapidocr-onnxruntime==1.4.4` (`Apache-2.0`, `14.22 MB` local `.whl` / `14.9 MB` PyPI); **`74/74` frames in `145.79 s`, `0` vision calls**; `9` catalog effect matches | (shared) |
| **Phase 3 Storyboard Restraint** | `0` catalog effects | `6/8` max catalog effects, single grade (`moody_grade`), `2` `punch_zoom`s, `0` repeats | `6/8` max + `2` paper tears, `3` SFX, `1` music bed (`universal_resources`, `cleared=no`) |

---

## 3. Non-Regression Gates Confirmation

All non-regression gates remained clean across **both** final renders (`cli review --local-only` -> **`SCRIPTED PASS` (`15/15` deterministic checks PASS)** on both `v7_client` and `v7_draft`; vision reviewers `NOT REVIEWED` under `--local-only` deterministic verification):

| Gate | Requirement | `v6` Baseline | `v7_client` (Final) | `v7_draft` (Final) | Status |
|---|---|---|---|---|---|
| `caption_fragmentation` | `fragments == 0` | `0` (`41` events) | **`0`** (`41` events, `lt_08s=22`) | **`0`** (`41` events, `lt_08s=22`) | **NO REGRESSION** |
| `caption_5fps` (Face) | `0` intersecting frames | `0` (`99.4%`–`100%` cov) | **`0`** (`163/163`, `100.0%` cov) | **`0`** (`163/163`, `100.0%` cov) | **NO REGRESSION** |
| `caption_5fps` (Lav Mic) | `0` intersecting frames | `0` (`93.9%`–`100%` cov, `min=8.28 px`) | **`0`** (`163/163`, `100.0%` render / `96.3%` review cov, `min=8.28 px`) | **`0`** (`163/163`, `100.0%` render / `95.7%` review cov, `min=8.28 px`) | **NO REGRESSION** |
| `caption_occlusion` | `fails == 0` (`<= 5%` overlap) | `0` (`max_edge=2.28%`) | **`0`** (`190` frames, `max_edge=1.93%`) | **`0`** (`190` frames, `max_edge=1.95%`) | **NO REGRESSION** |
| `ghost_all_transitions` | `flagged == 0` | `0` (`116` checks) | **`0`** (`50` render / `116` review checks) | **`0`** (`50` render / `116` review checks) | **NO REGRESSION** |
| `audio_boundaries` | `13/13 PASS`, `0` bursts | `13/13 PASS` (`0` pauses `>= 0.30s`) | **`13/13 PASS`** (`0` pauses `>= 0.30s`) | **`13/13 PASS`** (`0` pauses `>= 0.30s`) | **NO REGRESSION** |
| `av_sync_delta_sec` | `< 40 ms` | `0.0287 s` (`28.7 ms`) | **`0.0287 s` (`28.7 ms`)** | **`0.0287 s` (`28.7 ms`)** | **NO REGRESSION** |
| `loudness` | `-14 LUFS`, `<= -1 dBFS` | `-14.0 LUFS`, `-1.0 dBFS` | **`-14.0 LUFS`, `-1.0 dBFS`** | **`-14.0 LUFS`, `-1.0 dBFS`** | **NO REGRESSION** |

Review summaries:
- [v7_client REVIEW.md](file:///C:/Users/Kutet/Downloads/Projects/Digital%20Supremacy/.video_editor_storage/projects/trade-with-edge-v7_client/04_output/REVIEW.md)
- [v7_draft REVIEW.md](file:///C:/Users/Kutet/Downloads/Projects/Digital%20Supremacy/.video_editor_storage/projects/trade-with-edge-v7_draft/04_output/REVIEW.md)
- [v7_client ASSET_RISK.md](file:///C:/Users/Kutet/Downloads/Projects/Digital%20Supremacy/.video_editor_storage/projects/trade-with-edge-v7_client/04_output/ASSET_RISK.md) (`0` unknown-license assets)
- [v7_draft ASSET_RISK.md](file:///C:/Users/Kutet/Downloads/Projects/Digital%20Supremacy/.video_editor_storage/projects/trade-with-edge-v7_draft/04_output/ASSET_RISK.md) (`6` `universal_resources` assets flagged for non-client draft use)

---

## 4. Per-Effect Contact Sheets & Measured Render Times

Benchmarked on this CPU (`1080x1920`, `30 fps`, `3.0 s` sample via `render_catalog_effect` and FFmpeg `-preset ultrafast`):

| Effect | Timeline Window / Role | Tier / Impl | Cost Class | 3.0s Render Time | Contact Sheet |
|---|---|---|---|---:|---|
| `word_slam` | `0.08 s` (`Institutional`, Tier A/hook) | Tier A / `ass` | `cheap` | **`0.603 s`** | [word_slam_sheet.jpg](file:///C:/Users/Kutet/Downloads/Projects/Digital%20Supremacy/05_research/v7_effect_sheets/word_slam_sheet.jpg) |
| `moody_grade` | `0.00 s`–`38.17 s` (`market`, reel-wide grade) | Tier A / `ffmpeg` | `cheap` | **`1.952 s`** | [moody_grade_sheet.jpg](file:///C:/Users/Kutet/Downloads/Projects/Digital%20Supremacy/05_research/v7_effect_sheets/moody_grade_sheet.jpg) |
| `punch_zoom` | `7.51 s` (`buying`), `17.08 s` (`focus`) | Tier A / `ffmpeg` | `cheap` | **`0.599 s`** | [punch_zoom_sheet.jpg](file:///C:/Users/Kutet/Downloads/Projects/Digital%20Supremacy/05_research/v7_effect_sheets/punch_zoom_sheet.jpg) |
| `light_leak` | `10.58 s` (`concepts`, topic switch) | Tier A / `ffmpeg` | `cheap` | **`0.999 s`** | [light_leak_sheet.jpg](file:///C:/Users/Kutet/Downloads/Projects/Digital%20Supremacy/05_research/v7_effect_sheets/light_leak_sheet.jpg) |
| `flash_white` | `18.22 s` (`Agar`, cut transition) | Tier A / `ffmpeg` | `cheap` | **`1.157 s`** | [flash_white_sheet.jpg](file:///C:/Users/Kutet/Downloads/Projects/Digital%20Supremacy/05_research/v7_effect_sheets/flash_white_sheet.jpg) |
| `glow_burst` | `23.12 s` (`Toh`, RGB24 accent screen blend) | Tier A / `ffmpeg` | `medium` | **`1.293 s`** | [glow_burst_sheet.jpg](file:///C:/Users/Kutet/Downloads/Projects/Digital%20Supremacy/05_research/v7_effect_sheets/glow_burst_sheet.jpg) |
| `dm_cta` | `34.12 s` (`click`, CTA glass overlay) | Tier B / `ffmpeg` | `medium` | **`3.592 s`** | [dm_cta_sheet.jpg](file:///C:/Users/Kutet/Downloads/Projects/Digital%20Supremacy/05_research/v7_effect_sheets/dm_cta_sheet.jpg) |
| `paper_tear_universal` | `5.68 s` & `30.11 s` (`v7_draft` B-roll overlays) | `universal_resources` / `ffmpeg` | `cheap` | **`0.783 s`** | [paper_tear_universal_sheet.jpg](file:///C:/Users/Kutet/Downloads/Projects/Digital%20Supremacy/05_research/v7_effect_sheets/paper_tear_universal_sheet.jpg) |

Additional verification sheets:
- [v7_client caption_smallest_clearance_sheet.jpg](file:///C:/Users/Kutet/Downloads/Projects/Digital%20Supremacy/.video_editor_storage/projects/trade-with-edge-v7_client/05_research/caption_smallest_clearance_sheet.jpg)
- [v7_client caption_tightest_content_sheet.jpg](file:///C:/Users/Kutet/Downloads/Projects/Digital%20Supremacy/.video_editor_storage/projects/trade-with-edge-v7_client/05_research/caption_tightest_content_sheet.jpg)
- [v7_draft caption_smallest_clearance_sheet.jpg](file:///C:/Users/Kutet/Downloads/Projects/Digital%20Supremacy/.video_editor_storage/projects/trade-with-edge-v7_draft/05_research/caption_smallest_clearance_sheet.jpg)

---

## 5. `universal_resources` Assets Used in `trade-with-edge-v7_draft`

Recorded automatically in [UNIVERSAL_RESOURCES_PROVENANCE.md](file:///C:/Users/Kutet/Downloads/Projects/Digital%20Supremacy/05_research/UNIVERSAL_RESOURCES_PROVENANCE.md) (all `cleared = no`, blocked under `--client-delivery`):
- `All Editing Pack/Paper Bg/Paper Animation/Paper Tear Overlays/Paper Tear Overlays/Paper Tear 14.mp4` (`transition_overlay`)
- `All Editing Pack/Paper Bg/Paper Animation/Paper Tear Overlays/Paper Tear Overlays/Paper Tear 15.mp4` (`transition_overlay`)
- `new sound effect/mixkit-in-and-out-zoom-sound-2622.wav` (`sfx`)
- `All Editing Pack/Editing SFX/fast-whoosh 2.mp3` (`sfx`)
- `new sound effect/mixkit-hard-pop-click-2364.wav` (`sfx`)
- `new sound effect/Podcast Background Music While Talking Interview - Free Music to use, No Copyright - TALK#1.mp3` (`music`)
