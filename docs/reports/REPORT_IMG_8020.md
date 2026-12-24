# Project Post-Mortem & Iteration Report: `img_8020` (Open Interest & Price Action Reel)

## 1. Final Verified Output
- **Deliverable:** `.video_editor_storage/projects/img_8020/04_output/final_ready.mp4`
- **Format:** `1080x1920` (9:16), `30.0 fps`, `55.033s`
- **Audio & Sync:** `-14.0 LUFS` integrated, `-1.9 dB` true peak, `0.0133s` A/V sync delta, `12/12` audio boundary joins `PASS`
- **Caption & Visual QA:** `0` face intersections (`171` speaker-visible caption frames), `visual_qa_passed: true`, `client_deliverable: true`
- **Verified Section Contact Sheets (5x5):** `v14_sec1.jpg`, `v14_sec2.jpg`, `v10_sec3.jpg`, `v14_sec4.jpg`

---

## 2. Why `img_8020` Required 14 Iterations (`v1` -> `v14`)

Rather than a single flaw, the 14 iterations uncovered **seven distinct pipeline failure modes** across captioning, transcription, caching, B-roll framing, audio matching, and motion-card rendering:

### A. Pipeline & Visual QA False Positives (`v1`–`v4`)
1. **False-positive burned-caption blur band:** Printed text on the speaker's shirt triggered `has_burned_captions: true` in `manifest.json`, causing `render_ffmpeg.py` to draw a horizontal blur band across the chest. Clearing `cover_burned_captions: false` eliminated the artifact.
2. **B-roll clipping & stale `temp/norm/` cache:** `46%` split-top crops and `1.14x` Ken Burns zooms clipped B-roll headers, and re-rendering reused cached normalized clips in `temp/norm/broll_*` until the norm cache was explicitly purged.
3. **Missing `captions_on_broll_only: false` & `approve-storyboard` draft promotion:** Captions were suppressed over fullscreen B-roll until `captions_on_broll_only` was disabled; `cli.py` also required auto-promoting `edit_blueprint.draft.json` -> `edit_blueprint.json`.

### B. Reference Alignment & Section-by-Section Inspection (`v5`–`v7`)
4. **Low-resolution 5x5 full-video contact sheets hid micro-defects:** Switching from a single 5x5 sheet for a 55s video to **four 5x5 section-by-section sheets** (`~13.7s` per sheet) exposed subtle clipping, Devanagari leakage, and hold durations.
5. **Reference playbook extraction (`ref_1`–`ref_3`):** Inspected `ref_1.mp4` (`68.73s`), `ref_2.mp4` (`43.98s`), and `ref_3.mp4` (`61.21s`) section-by-section and built matching bespoke B-rolls (`broll_ref_hook_notepad.mp4`, `broll_ref_grid_chart.mp4`, `broll_ref_terminal_stack.mp4`, `broll_fs_oi_dashboard.mp4`, `broll_fs_price_oi_flow.mp4`).

### C. Typography, ASS Rendering & Audio Spectral Matching (`v8`)
6. **Variable font & weak karaoke contrast:** `Inter[opsz,wght].ttf` rendered at regular weight (`84px`) with low-contrast white-on-grey `\kf` sweeps. Downloaded static **Plus Jakarta Sans** (`Bold`/`ExtraBold`) and **Montserrat** (`Bold`/`ExtraBold`) into `.video_editor_storage/fonts/`, added `brand_kit.json`, and introduced per-word active-color highlights (warm gold `#FBBF24` + electric cyan `#38BDF8` on emphasis words).
7. **Music bed mismatch:** Spectral analysis showed `ref_1.mp4` carried a warm sub/bass-driven groove (`63.6%` sub, `26.2%` bass, `p10 = -28.0 dB`), whereas `11.11.mp3` (`42.5s`) looped with thin gaps. Switched to `Background Music/Talking Head/chill lofi .mp3` (`61.4s`, `63.0%` sub, `29.0%` bass — zero loop seam) with keyframed ducking and `+1.5 dB` SFX.

### D. Transcription & Cut-Point Failures (`v9`–`v10`)
8. **14.4-second collapsed word + mid-sentence cut at `39s` (`v9`):** Original Whisper output collapsed `41.58s–55.98s` into a single `"aap"` token, causing blind mid-sentence cuts around `39s` and missing captions for 14 seconds. Re-transcribing recovered `"agar aap seekhna chahte ho..."` through `"free educational webinar"`, allowing sentence-boundary cuts (`41.10–45.70`, `46.05–52.22`, `52.55–56.65`, `57.02–60.50`), anchoring `broll_021` to `"combine"`, and adding `broll_webinar_register.mp4`.
9. **Whisper English auto-translation bug in `0–26s` (`v10`):** The opening `0–26s` had been transcribed as broken English translation (`"OI what you can tell..."`) instead of exact spoken Hinglish. Re-transcribing the full clip via Groq `whisper-large-v3` (`language="hi"`) restored exact word-for-word Roman-Hinglish (`"OI aapko kya batata hai?..."`).
10. **`BorderStyle=3` per-word black seam bars (`v10`):** Inline `\1c` color tags inside ASS `BorderStyle=3` caused `libass` to draw separate overlapping opaque boxes per word, creating vertical black bars between words. Switching `clean_minimal` in `captions.py` to `BorderStyle=1` (`4px` stroke, `3px` shadow, `\blur0.7`, ease-out pop-in) eliminated the black bars completely.

### E. Silent Motion-Card Fallback Bug (`v11`–`v14`)
11. **Why `v11`–`v13` cards looked unchanged:** Even after redesigning `_render_card_sprite` and adding continuous animation in `motion_graphics.py`, `render_pillow_motion_cards` hit a `NameError: name 'math' is not defined` (and `_load_font` only checked `C:/Windows/Fonts`). `render_ffmpeg.py` caught the failure silently and fell back to plain `drawbox`/`drawtext` rectangles, leaving a 489-byte `card_000.tmp.webm`.
12. **Resolution (`v14`):** Added `import math`, fixed `_load_font` to resolve local `.video_editor_storage/fonts/*.ttf` paths first, verified all 3 `.webm` cards (`235 KB`, `284 KB`, `388 KB`) directly, and rendered `v14` with prominent warm-ivory editorial cards (`OPEN INTEREST`, `MARKET SENTIMENT`, `REGISTER FOR WEBINAR`).

---

## 3. Pipeline Improvements Locked In
- **Captions (`tools/video_editor/captions.py`):** `BorderStyle=1` clean outline/shadow for active-word highlights (zero `BorderStyle=3` word-box seams) + static bold Google Fonts.
- **Motion Cards (`tools/video_editor/motion_graphics.py`):** Prominent dimensional ivory cards with animated 5-bar chart, sweeping sheen, progress bar, spring entrance, local font resolution, and `math` import fixed.
- **Verification Discipline:** Always inspect `temp/cards/*.webm` sizes and section-by-section `5x5` contact sheets (`read_file`) after every render.
