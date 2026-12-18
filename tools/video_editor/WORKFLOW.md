# Digital Supremacy — End-to-End Video Editing & QA Workflow

This document defines the complete creative and technical workflow for turning raw footage into a pro-grade, client-ready video using `tools/video_editor`.

---

## 1. Project Folder Structure

Every project lives under `.video_editor_storage/projects/<project-slug>/`:

```text
.video_editor_storage/projects/<project-slug>/
├── 01_input/
│   ├── raw/            # Camera / already-cut raw footage (raw_001, raw_002...)
│   ├── broll_drive/    # Client-supplied B-roll, Drive assets, or custom Remotion B-rolls
│   ├── broll_stock/    # Downloaded stock clips/GIFs
│   └── reference/      # Reference reels / YouTube edits for pacing & style targets
├── 02_index/
│   ├── manifest.json   # Master media inventory (clip_id, fps, size, has_audio, etc.)
│   ├── transcript.json # Whisper word/segment timestamps
│   ├── proxies/        # Low-res watch proxies for full-runtime listening
│   └── sheets/         # Contact sheets, dense grids, and full-res spot frames
├── 03_blueprint/
│   ├── beat_sheet.md        # Sentence-by-sentence edit intent & visual plan
│   ├── edit_blueprint.json  # Validated EditBlueprint (cuts, brolls, motion_cards, sfx, music)
│   ├── edit_summary.md      # Auto-generated human-readable timeline breakdown
│   └── captions.ass         # Optional ASS subtitle file
├── 04_output/
│   ├── draft_preview.mp4    # Fast preview render
│   ├── final_ready.mp4      # Full-resolution, loudness-normalized master
│   └── captions.srt         # Subtitle export
├── temp/
│   ├── norm/           # Signature-cached normalized segments (cut_*, broll_*, seg_*)
│   ├── cards/          # Rendered transparent Remotion MotionCard .webm/.mov overlays
│   ├── base_timeline.mp4
│   ├── xfade.fcs       # FFmpeg chapter/transition filtergraph
│   └── render.fcs      # FFmpeg composite + audio ducking + loudnorm filtergraph
└── logs/
    └── run.log
```

Universal reusable assets (music beds, SFX, optical transition overlays like `Vintage Flicker.mov` / `Retro Melt.mov`) live in `.video_editor_storage/global_library/` and are staged via `library` (universal Drive resources folder: `https://drive.google.com/drive/folders/1hRPVbFSnMZCZP-z-0xTSnV-TYITWkL16?usp=sharing`).

---

## 2. Step-by-Step Pipeline

### Step 1: Preflight Check
Verify FFmpeg, FFprobe, Python venv, Remotion, disk space, and skill parity:

```powershell
.video_editor_storage\.venv\Scripts\python.exe -m tools.video_editor.cli preflight
```

### Step 2: Create Project & Ingest Raw Footage, References, and B-Roll
Register raw footage, Drive links, local B-roll folders, and reference edits into `02_index/manifest.json`:

```powershell
.video_editor_storage\.venv\Scripts\python.exe -m tools.video_editor.cli ingest `
  --project <project-slug> `
  --format format_2_youtube `
  --raw-dir "path/to/raw_or_file.mp4" `
  --broll-dir "path/to/broll_folder" `
  --drive-broll "https://drive.google.com/..." `
  --reference "path/to/reference_edits"
```

- **Formats:** e.g. `format_2_youtube` (`1920x1080` 16:9) or `format_1_shorts` (`1080x1920` 9:16).
- **Audio sanity check:** Verify `02_index/manifest.json` has `has_audio: true` for every raw clip containing speech. If `has_audio` is `false`, `render_ffmpeg.py` substitutes an `anullsrc` silent track.

### Step 3: Analyze Raw Input, Optional IG Profile/Reel Style & Intent, and Viral Trends
Run `analyze` to probe streams, generate contact sheets, transcribe speech, optionally analyze an Instagram profile/reel's editing style & post intent (`--ig-target`), and generate `05_research/VIRAL_TRENDS_REPORT.md` + `05_research/HOOK_BANK.json` grounded in the raw video + reference style:

```powershell
.video_editor_storage\.venv\Scripts\python.exe -m tools.video_editor.cli analyze `
  --project <project-slug> `
  --ig-target "https://www.instagram.com/<handle>/" `
  --niche "<topic/niche>"
```

- **Raw Analysis first:** Probes streams, builds contact sheets, and transcribes speech (`02_index/transcript.json`).
- **IG Style & Post Intent (when `--ig-target` or `<VIDEO_EDITOR_STORAGE_ROOT>/reference/ig/` / project `01_input/reference/ig/` is present):** Extracts shot-length median, cuts/min, 0–3s hook cuts, color grade, BPM/audio attribution, catalog effects, and post intent (`lead_magnet_dm_cta`, `educational_breakdown`, `contrarian_hook`, `authority_proof`, `storytelling_case_study`, `product_offer`) into `02_index/STYLE_PROFILE.md` and `02_index/style_targets.json`.
- **Viral Trends & Hook Bank (`05_research/VIRAL_TRENDS_REPORT.md`, `05_research/HOOK_BANK.json`):** Synthesizes the current raw video's opening hook and the analyzed IG profile/reel benchmarks into ready-to-shoot hook formulas and pacing targets (automatically consumed by `plan`).

Before making any creative choices, **extract numeric targets from `<VIDEO_EDITOR_STORAGE_ROOT>/reference/ig/` (or project `01_input/reference/` / `00_reference/`)**:
- **Average Shot Length (ASL):** How many seconds between visual changes (cuts, punch-ins, B-roll)?
- **MotionCard Cadence:** Average seconds between on-screen cards/callouts.
- **B-Roll vs. Speaker Ratio:** Percentage of runtime on talking head vs. B-roll/graphics.
- **Transition Mix:** Ratio of plain hard `cut` vs. `whip`/`crossfade`/optical bursts.

Record these targets at the top of `03_blueprint/beat_sheet.md` so the new edit matches the reference rhythm instead of guessing.

### Step 4: Audit Raw Footage & Candidate B-Roll
1. **Raw Footage & Safe-Zone Audit:**
   - Watch/listen to the full raw runtime via `02_index/proxies/` and check audio levels (`ffmpeg -af volumedetect`).
   - Decide whether footage is **already cut** (preserve 100% of dialogue with zero trims, splitting only on natural breath pauses) or **uncut** (remove retakes, director cues, dead air, and false starts).
   - Note any burned-in UI/watermarks (e.g., top-right `TSL` badge) and define strict safe zones.
2. **B-Roll Rejection & Selection Rules:**
   - Visual QA agents (`Rachel Karten`, `Ben Marriott`) inspect contact sheets and clips to **reject** low-res/dithered GIFs (e.g., `360px`–`600px` assets scaled to 1080p), off-brand stock, or excluded shots.
   - **Selection rule:** A B-roll is only eligible if it **literally depicts the noun, mechanism, or idea being spoken** at that exact timestamp—never as generic wallpaper.
3. **Bespoke Animated B-Rolls (when needed):**
   - Generate high-detail 16:9 editorial illustrations and composite them with zero-shake SVG/motion animations in `tools/video_editor/motion_remotion/src/AnimatedBroll.tsx`, verified at full `1920x1080 @ 30fps` before registering as `broll_001..00N`.

### Step 5: Audio Sourcing, Stock Sources & License Clearing (`sources`, `library`)
Stage universal assets cleanly and never deliver uncleared/ripped stock:

```powershell
.video_editor_storage\.venv\Scripts\python.exe -m tools.video_editor.cli sources assist --project <project-slug>
.video_editor_storage\.venv\Scripts\python.exe -m tools.video_editor.cli sources verify --project <project-slug>
.video_editor_storage\.venv\Scripts\python.exe -m tools.video_editor.cli library --audit-licenses
```

- **Global Library Triage (`LICENSE_REGISTRY.csv`):** Suspicious/ripped filenames (`X2Download`, `Boom Library`) are automatically marked `excluded=true` (never deleted) and skipped by all resolvers. See `LIBRARY_CLEARING.md` for clearing replacement tracks with `cli library --clear <path> --license-kind <kind> --source-url <url> --proof <file>`.
- **Source Registry (`broll_sources.json`) & Ledger (`LICENSE_LEDGER.csv`):** Manual drop files in `01_input/broll_stock/` require valid `sources.csv` provenance (`filename,source_id,source_url,license_kind,proof_file,licensed_to,scope_notes,watermark_free,attribution_text,downloaded_on`). `clip.cafe` (`reference_only`) and watermarked/unproven manual assets hard-block rendering.
- **Music & SFX:** Ducked beneath speech (`-24.5 dB` + `sidechaincompress`). Driven by **idea or energy shifts**, not mechanical timestamps. Default to a clean `cut` with no SFX; reserve clean cleared hits (`-11` to `-14 dB`) and `Vintage Flicker.mov` / `Retro Melt.mov` (`~0.30` opacity) for genuine chapter or emotional pivots.

### Step 6: Write the Beat Sheet (`03_blueprint/beat_sheet.md`)
**Do not write `edit_blueprint.json` directly from available assets.** First, map the transcript sentence-by-sentence into a Beat Sheet that anchors every visual decision to what is being said:

| Time | What's said | Purpose (`hook` / `claim` / `proof` / `transition` / `CTA`) | Visual treatment (`talking_head` / `punch_in` / `broll` / `motion_card` / `full_graphic`) | Why |
|---|---|---|---|---|
| `00:00–00:04` | "In 1971 India's population was 55 Cr..." | `hook` | `full_graphic` (`sunburst_collage`) | Establishes massive scale gap in first 4s |
| `00:04–00:12` | "...and Lok Sabha seats were 518." | `claim` | `talking_head` | Let speaker deliver core premise directly |

#### Hard Density & Pacing Rules
- **Max visual hold:** Never go longer than **3–5s** (Reels) or **6–10s** (YouTube) without a visual change (`punch_in`, `broll`, or `motion_card`), unless intentionally holding on an emotional/key claim.
- **Speaker presence:** Keep **at least 30–40%** of runtime on the speaker's face; **no cutaways** during emotional peaks or key thesis claims.
- **MotionCard cooldown:** Max **1 MotionCard per ~10 seconds**, and **never two overlapping**.
- **Transition discipline:** Default to a plain **`cut`**. Use `whip` or `crossfade` only at real topic/chapter changes.
- **Justification rule:** Every `broll` or `motion_card` row must have a concrete reason in the `Why` column and literally depict the spoken concept.

#### MotionCard Template Decision Table

| Spoken Content / Moment | Template | Usage Limit |
|---|---|---|
| Spoken number, percentage, year, or range | `stat_card` | As needed for key data (min 10s apart) |
| Key quote, thesis, or punchline | `glow_statement` | Max 2–3 per video |
| Enumerated rule or list item (`01 / 02`) | `numbered_card` | Only when speaker explicitly lists items |
| New chapter or major topic shift | `title_card` | **Max 1 per chapter** |
| Quick context tag or definition | `glass_toast` | Supporting callouts only |
| Opening hook / major contrast reveal | `sunburst_collage` | Max 1–2 per video (intro / mid-video reset) |

### Step 7: Build Blueprint & Pass Pre-Render "Edit Review" Gate
Generate `03_blueprint/edit_blueprint.json` **from `beat_sheet.md`**, validate with `EditBlueprint.model_validate(...)`, and run a mandatory **Pre-Render Edit Review** before touching FFmpeg:

1. Check `edit_summary.md` + `beat_sheet.md` against:
   - Reference edit numeric targets (ASL, card cadence, speaker %, transition mix)
   - Hard density/pacing rules (no >10s dead stretches on YouTube, >=30–40% speaker face, 10s card spacing)
   - Template decision table limits (no `title_card` spam, numbers mapped to `stat_card`)
2. Fix any pacing gaps or unmotivated overlays **in the blueprint now**—never wait for a full render to discover structural issues.
3. **Pro Craft & Finishing Defaults:** Use `audio_lead_sec` (6–12 frame J/L-cuts), `cut_on` (`emphasis`/`motion`/`beat`), alternating `jump_zoom` (`100%`/`112%`), `unified_grade` + subtle `film_grain_pct` (`4%`), `generate_hook_variants()` A/B hooks (`--hook-only`), `check_headroom_and_eyeline()`, `compare_against_golden_frames()`, and `log_qa_failure()` (`failure_log.jsonl`).
4. **Creative Pass & Polish Pass Controls (`brand.json`, `targets.json`, Face-Aware Lanes, AI Gate, Audio Boundaries):**
   - Load per-client `01_input/brand_kit/brand.json` overriding `design_system.json` (brand colors, SIL OFL `.video_editor_storage/fonts/`, optional compliance `disclaimer_text` / `disclaimer_enabled`). **Never invent disclaimer wording** — keep `disclaimer_text: ""` until supplied by client; setting `disclaimer_enabled: true` with empty text blocks render (`DISCLAIMER_TEXT_EMPTY`).
   - Run `plan --review` to write `03_blueprint/targets.json` from `<VIDEO_EDITOR_STORAGE_ROOT>/reference/ig/` (or project `01_input/reference/` / `00_reference/` fallback) and enforce blocking gates: `PRE_SPOKEN_VISUAL` (plus required `anchor_phrase` on B-roll/cards/`keyword_pops`/SFX), 40s template cooldown, 3–5s reel visual cadence, and motion+text within 1.0s at hook.
   - **Face-Aware Captions, Fragment Prevention, Content Occlusion & Mic Avoidance (`captions.py`, `planner.py`, `CAPTION_LANES.csv`, `CAPTION_OCCLUSION.csv`, `CAPTION_FRAGMENTS.csv`):** Snap layout changes (B-roll/card boundaries) to nearest phrase/word boundaries within `+/-0.30s` via `snap_layout_changes_to_phrases()` keeping `anchor_phrase` visible without moving cuts off word boundaries; do NOT split phrases across same-layout hard cuts; merge/carry fragments `< 2` words or `< 0.55s` into neighbors (unless marked `emphasis_words` or sentence-final, never orphaned adjacent); shift chest captions touching a detected lavalier mic down `box_h + 12px`; run 0.2s YuNet face tracking + 5fps pixel occlusion (`<=5%` graphic/card edge overlap) and render clean two-tier `keyword_pops[]`.
   - **AI Asset Gate, Chart Polish, Title Reservation, PiP & Fullscreen Limits (`broll_sourcing.py`, `graphics_broll.py`, `render_ffmpeg.py`):** Cloudflare FLUX assets are named `ai_NNN` (`ai_generated=true`), beat- and palette-checked (`+/-20 deg` auto-grade + CLIP relevance >=3.0), passed through `parallax_25d`, and strictly restricted to `pip` or `overlay_texture` (`AI_FULLSCREEN_PRIMARY_BLOCKED`). Procedural templates reserve `>=140px` title zones above plot areas with `>=24px` gaps across all 11 templates (`audit_template_title_no_overlap`); `pip flow_diagram` renders `INSTITUTIONS` at `>=58px` final scale (`>=40px` above protected face top); `flash_white` eases out in 3 frames (saturation recovering within 10% by `+0.15s`, zero plateau); fullscreen graphics remain capped at `<=2.8s` (`<=20%` near-black).
   - **Speech Boundary Map & Pauses (`audio_boundaries.py`, `AUDIO_BOUNDARIES.csv`):** Build `speech_map.json` (PCM RMS VAD + words + non-script sound detection `>12dB` below speaker, `<0.6s`, adj `>=0.25s` silence), snap cut starts/ends (`-0.10s`/`+0.15s`), trim internal pauses `>0.35s` down to `0.15s` with `punch_in`, enforce join pause `<=0.18s` (`<=0.30s` dramatic pause), and block renders on joins `>0.30s` or flagged bursts.
   - **Transitions & Ghosting Gate:** Prohibit `dissolve`/`blur_through`/`crossfade` across same-angle takes (`SAME_ANGLE_CROSSFADE`, use `cut`/`punch_in`), render optical presets (`light_leak`, `flash_white`, `glow_burst`) as hard video cuts with peak-aligned optical overlays (`0` crossfade overlap), verify ALL transitions (`cut`, `xfade`, `broll_in/out`, optical overlays) via `check_transition_ghosting()`, and batch ALL 3 vision reviewers to `<=2` frames/request (`max_tokens=400/600`, JSON retry-once -> `NOT REVIEWED`; verdict outputs `SCRIPTED PASS` plus separate vision status `PASS`/`NOT REVIEWED`).

### Step 8: Render Draft Preview & Full Master (`render`)
Render a fast preview (`--fast-preview`) or full 1080p master:

- **Render & Procedural Graphics (`render`, `graphic`):**

```powershell
.video_editor_storage\.venv\Scripts\python.exe -u -m tools.video_editor.cli graphic --project <project-slug> --template candles_draw --headline "Price Structure"
.video_editor_storage\.venv\Scripts\python.exe -u -m tools.video_editor.cli render --project <project-slug> --client-delivery
```

`visual_treatments.json` + `graphics_broll.py` generate crisp 1080x1920 procedural charts/diagrams (`original_generated`) safely inside mobile zones (`x 60-960`, `y 285-1330`), avoiding Remotion licensing dependencies. `render --client-delivery` blocks rendering if ANY used asset has `UNKNOWN` license or unverified provenance, and every render writes `04_output/LICENSE_LEDGER.csv`.

```powershell
.video_editor_storage\.venv\Scripts\python.exe -u -m tools.video_editor.cli render --project <project-slug>
```

`render_ffmpeg.py` executes:
1. **Normalize (`temp/norm/`):** Target resolution, 30 fps CFR, Rec.709, 48 kHz AAC, with signature-based `.json` caching (including `has_audio`).
2. **Base Timeline (`temp/base_timeline.mp4`):** Stream-copy concat for hard cuts + `xfade`/`acrossfade` transitions (`temp/xfade.fcs`).
3. **Motion Cards (`temp/cards/`):** Transparent `.webm` overlays (`--concurrency=2`) when Remotion is enabled, or native `1x` canvas-resolution (`width x height`) Pillow/FFmpeg cards (no 2x supersampling).
4. **Final Composite (`04_output/final_ready.mp4`):** Overlays B-rolls, MotionCards, optical bursts; mixes speech + SFX + sidechain-ducked music; normalizes to EBU R128 (`-14 LUFS`, `-1.0 TP`), and writes `04_output/ASSET_RISK.md` if any `UNKNOWN`-license assets are used.

### Step 9: Post-Render Technical Verification & Full-Res Frame Sampling
1. **Automated Metrics (`verify_rendered_output`):**
   - Stream specs (`width`, `height`, `fps`, `is_vfr: false`, `duration_sec`)
   - A-V sync delta (`av_sync_delta_sec`)
   - Loudness (`integrated_lufs` near `-14.0`, `true_peak_db <= -0.9 dBFS`)
   - Frame QA (`visual_qa_passed: true`, `visual_warnings: []`)
   - `volumedetect` check on `base_timeline.mp4` and `final_ready.mp4` to confirm speech sits cleanly above the music bed.
2. **Full-Resolution Targeted Frame Inspection (No Proxy Guessing):**
   - Do **not** rely solely on `640x360` proxies or dense grids to judge typography, motion edges, or face/watermark clearance.
   - Extract **full-resolution (`1920x1080`) frames** at the **start, middle, and end** of every B-roll and MotionCard and inspect them directly via `read_file`.

### Step 10: Rubric-Based 8-Agent QA Panel (Mentor Council `<=12`, default 8)
Each reviewer scores their assigned criteria **1–5** and **must cite exact timestamps** (and full-res frame checks where visual). **A reviewer cannot issue `PASS` without timestamped evidence, and overall `PASS` requires every criterion >= 4/5:**

1. **Hayden Hillier-Smith (Edit & Pacing):** (a) Zero clipped words/bleed, (b) ASL matches reference target, (c) Transitions motivated by idea shifts, (d) >=30–40% speaker presence.
2. **Jenny Hoyos (Retention & Hook):** (a) First 5s curiosity gap, (b) No unmotivated >10s visual holds, (c) Mid-video re-hooks, (d) Payoff/CTA clarity.
3. **Ben Marriott (Motion & B-Roll):** (a) Zero-shake B-rolls, (b) Smooth Remotion easing, (c) B-roll literally matches spoken concept, (d) Clean cutaway pacing.
4. **Rachel Karten (Brand & Accuracy):** (a) Channel brand fit, (b) Factual/map/blueprint accuracy, (c) Zero watermark/UI collisions, (d) Zero off-brand stock.
5. **Peter McKinnon (Color & Audio Mix):** (a) Skin tone & grade consistency, (b) Speech front-and-center (`volumedetect`), (c) Smooth music ducking (`curious mind`), (d) Clean SFX headroom (`-14 LUFS`).
6. **Gary Simon (UI & Hierarchy):** (a) Headline/subtitle contrast, (b) Clear visual hierarchy, (c) Card spacing (>=10s, zero overlaps), (d) Safe-zone framing.
7. **Saptarshi Prakash (Mobile & UX Legibility):** (a) Headline >=5% frame height, (b) Subtitle/pill >=3% frame height on mobile, (c) Zero face collision, (d) Scannability within card duration.
8. **Harry Dry (Copy & Clarity):** (a) Zero placeholder/dev text, (b) Punchy, active phrasing, (c) Spoken-to-card stat accuracy, (d) Template choice matches content rule.

If any criterion scores `< 4`, fix the exact timestamped issue, clear only the affected cache (`temp/cards/*` or `temp/norm/cut_*`), re-render, re-sample full-res frames, and re-run the affected reviewer(s) until **8/8 score >= 4/5 across all criteria**.

### Step 10B: Quota-Safe Automated Creative QA (`review`)
Run all zero-quota deterministic checks (`safe_zones`, `contrast`, `text_face_overlap`, `motion`, `transition_variety`, `ghost_all_transitions`, `caption_occlusion`, `caption_fragmentation`, `graphic_title_overlap`, `flash_white_recovery`, `card_spacing`, `caption_density`, `loudness`) on decision-point frames and 5fps full-render scans plus up to 3 sequential router vision reviewers (`<=2` frames/req JSON-only, one retry; reports `SCRIPTED PASS` plus separate vision status `PASS` / `NOT REVIEWED`):

```powershell
.video_editor_storage\.venv\Scripts\python.exe -u -m tools.video_editor.cli review --project <project-slug>
```

### Step 11: Optional Cleanup
Remove intermediate `temp/` files while preserving `manifest.json`, `beat_sheet.md`, `edit_blueprint.json`, and `final_ready.mp4`:

```powershell
.video_editor_storage\.venv\Scripts\python.exe -m tools.video_editor.cli cleanup --project <project-slug>
```
