# Decision-Making Optimization Audit (`tools/video_editor`)

**Scope**: End-to-end code audit of `tools/video_editor` on `main` covering B-roll sourcing, prompting & LLM routing, transitions, effects/graphics, music & SFX, and style/trends/QA feedback loops.  
**Goal**: Identify every gap where the pipeline makes rigid, hardcoded, disconnected, or blind decisions — and specify concrete upgrades to make every creative and technical choice optimal.

---

## Executive Summary: The Core Architectural Bottleneck

The codebase already contains several strong building blocks (`hybrid_search.py`, `audio_analysis.py`, `ig_style.py`, `trend_research.py`, `effects/catalog.json`, `MusicDropout`), **but they operate as disconnected islands**:

1. **Dead / Unwired Intelligence Helpers**:
   - [`score_broll_candidates`](tools/video_editor/planner.py#L1162-L1205) (which calls [`hybrid_rank_candidates`](tools/video_editor/hybrid_search.py#L89-L100)) is defined in `planner.py`, yet **never called** by [`build_beat_treatment_plan`](tools/video_editor/planner.py#L1443-L1585) or `scaffold_draft_blueprint`.
   - [`load_taste_memory`](tools/video_editor/planner.py#L1112-L1119) (`global_library/lessons.md` + `golden_examples/`) and [`log_qa_failure`](tools/video_editor/planner.py#L1122-L1129) (`failure_log.jsonl`) are **never called** anywhere in `planner.py`, `cli.py`, or `review.py`.
   - [`analyze_project_audio_beats`](tools/video_editor/audio_analysis.py#L208-L223) writes `02_index/audio_beats.json` (`estimated_bpm`, `beat_grid_sec`, `onset_times_sec`, `peak_energy_times`) during `analyze`, yet **no planner or renderer module ever reads `audio_beats.json`**.
   - `blueprint.music_dropouts` ([`schemas.py`](tools/video_editor/schemas.py#L437), [`render_ffmpeg.py`](tools/video_editor/render_ffmpeg.py#L2194-L2198)) is fully supported in the FFmpeg audio graph, yet **never populated** by `planner.py`.

2. **Mechanical Cycles Instead of Multi-Signal Scoring**:
   - Camera zooms cycle blindly (`zoom_cycle[idx % len(zoom_cycle)]`), SFX cycle blindly (`("swish", "whoosh", "whip_rl")` every `>= 3.2s` at `-13.0 dB`), music keyframes sit at 3 fixed timestamps (`0.0s`, `min(dur*0.25, 8.0)s`, `dur-4.0s`), and stock B-roll is assigned linearly (`stock_pool` first unused item) regardless of beat text.

3. **Hardcoded Domain & Palette Assumptions**:
   - Trading/finance keywords and `#84CC16` / `"lime-green"` palette checks are hardcoded directly inside [`broll_sourcing.py`](tools/video_editor/broll_sourcing.py#L274-L285), breaking generalization for non-finance clients and non-green brand kits.

---

## 1. B-Roll Sourcing & Retrieval

### Current Gaps (Observed)
1. **Sourcing vs. Planning Disconnect** ([`broll_sourcing.py`](tools/video_editor/broll_sourcing.py#L757-L875) vs. [`planner.py`](tools/video_editor/planner.py#L1509)):
   - `source_broll_for_beats` runs CLIP/Vision scoring and writes `05_research/BROLL_SHORTLIST.md`, but `build_beat_treatment_plan` iterates `stock_pool` linearly and grabs the first unused clip that fits dimensions — ignoring beat relevance scores completely.
2. **Hardcoded Finance/Trading Queries** ([`_fallback_queries_for_beat`](tools/video_editor/broll_sourcing.py#L274-L285)):
   - Hardcodes `"stock market chart"`, `"counting cash money"`, and `"city financial district timelapse"` regardless of client niche.
3. **Offline Scoring Blindness** ([`score_candidate_clip`](tools/video_editor/broll_sourcing.py#L453-L560)):
   - When Vision LLM is unavailable/local-only, fallback assigns constant dummy scores (`quality=4.0`, `brand_fit=4.0`, `has_third_party_logo=False`).
   - Meanwhile, [`check_ai_relevance_gate`](tools/video_editor/broll_sourcing.py#L1096-L1119) returns `passed=True` if ONNX CLIP is missing, contradicting `score_candidate_clip` returning `qualifies=False`.
4. **Incomplete Source Coverage in `source_broll_for_beats`** ([`broll_sourcing.py`](tools/video_editor/broll_sourcing.py#L757-L875)):
   - Restricts `fetch_stock_broll` to `media_kinds=("video",)` (missing high-impact parallax stills/GIFs), searches `client_library` once globally (`all_beat_q`) instead of per beat, and never queries `global_library` (`universal_resources` / `drive_sources`) for B-roll footage.
5. **Naive Stock Candidate Pre-Sort** ([`fetch_stock_broll`](tools/video_editor/stock_finder.py#L1607-L1613)):
   - Sorts API results solely by `(is_portrait, -height)` before downloading, with no metadata/title relevance filter (`hybrid_rank_candidates` on title/tags/description) before spending download budget (`max_downloads=10`).

### Recommended Optimizations
- **Wire `score_broll_candidates` into `build_beat_treatment_plan`**: Replace linear `stock_pool` iteration with per-beat [`score_broll_candidates`](tools/video_editor/planner.py#L1162) + `BROLL_SHORTLIST` scores, falling back to `NO_BROLL_STAY_ON_SPEAKER` or `motion_card` when `top_score < min_score` instead of forcing irrelevant stock.
- **Pre-Download Metadata Ranking**: Run `hybrid_rank_candidates` on `cand["title"] + cand["tags"]` inside `fetch_stock_broll` *before* downloading, so the 10-download budget isn't wasted on high-res off-topic clips.
- **Deterministic CV Fallback in `score_candidate_clip`**: Replace `4.0` constants with cheap OpenCV metrics: Laplacian variance (sharpness), HSV hue distance to `brand.json` accent, exposure clipping %, and RapidOCR text-density check (to reject watermarked/text-heavy stock).
- **Niche-Driven Fallback Queries**: Derive `_fallback_queries_for_beat` from `brand_voice_profile.json` / `brand.json` niche & visual themes instead of hardcoded finance strings.
- **Unify Relevance Gate + Source Tiers**: Search `client_library` per beat, include `global_library`/`universal_resources` B-roll, allow `"image"` for `parallax_25d` on abstract beats, and align `check_ai_relevance_gate` failure behavior with `score_candidate_clip`.

---

## 2. Prompting & LLM Routing

### Current Gaps (Observed)
1. **Raw Spoken Text Passed to FLUX** ([`build_flux_beat_prompt`](tools/video_editor/broll_sourcing.py#L1087-L1093)):
   - Embeds raw transcript `beat_text` directly into the FLUX prompt and hardcodes `"lime-green"` / `#84CC16`. Hinglish/Hindi spoken lines or abstract verbs (`"lekin yahan log galti karte hain"`) produce poor/literal AI imagery because no visual-metaphor translation step exists.
2. **Hardcoded Green Palette Validation** ([`validate_flux_prompt`](tools/video_editor/broll_sourcing.py#L1067-L1084)):
   - Requires `("lime", "green", "emerald", "brand")` or hex in the prompt, rejecting valid prompts for non-green brands (`#FF3366`, `#3B82F6`, etc.).
3. **Hardcoded Finance Aesthetic in Vision Scorer** ([`score_candidate_clip`](tools/video_editor/broll_sourcing.py#L494)):
   - Vision prompt asks models to judge `"clean editorial/finance/creator aesthetic"` regardless of client industry.
4. **`cli revise` Context Starvation** ([`revise_project_from_notes`](tools/video_editor/workflow_gates.py#L739-L755)):
   - The `text_fast` prompt only shows 5 scalar fields (`caption_style`, `unified_grade`, `film_grain_pct`, `use_light_leak`, `music_duck_db`). It cannot see `cuts`, `effects`, `brolls`, `motion_cards`, or `music_track`, so plain-language notes like `"swap the B-roll at 12s"` or `"remove the zoom on cut 3"` fail or fall back to `_deterministic_note_patch` ([`workflow_gates.py`](tools/video_editor/workflow_gates.py#L706-L711), which only shifts `bp.effects[0]` even when another effect is named).
5. **No JSON Schema / Structured Output Enforcement in `call_role`** ([`llm_router.py`](tools/video_editor/llm_router.py#L1069-L1145)):
   - Callers rely on regex `re.search(r"\{.*\}", ...)` over free-text responses (`workflow_gates.py:747`, `review.py:1724`), causing avoidable parse failures and `NOT REVIEWED` fallbacks.

### Recommended Optimizations
- **2-Stage Visual Concept Prompting for FLUX**: Use `text_fast` (or a bilingual visual-metaphor dictionary fallback when `local_only=True`) to translate Hinglish/abstract spoken beats into concrete English visual nouns + composition + lighting + `brand.json` accent hex/color family before `build_flux_beat_prompt`.
- **Dynamic Palette Validation**: Validate `validate_flux_prompt` against `brand.json` accent color name/hex (derived from HSV hue) rather than hardcoded `"lime"/"green"/"emerald"`.
- **Context-Rich `revise` Prompt + Named Effect Patching**: Pass a compact indexed summary of `cuts`, `effects`, `motion_cards`, `brolls`, and `music_track` to `text_fast` in `revise_project_from_notes`, and fix `_deterministic_note_patch` to match the named effect (`m_later.group(1)`) instead of `new_fx[0]`.
- **Schema-Enforced `call_role` Mode**: Add an optional `response_schema` / `json_mode=True` parameter to `call_role` (using provider JSON mode where supported + 1 automatic repair retry) to eliminate regex JSON extraction failures.

---

## 3. Transitions & Pacing

### Current Gaps (Observed)
1. **Hardcoded `"cut"` & Naive Topic-Shift Threshold** ([`scaffold_draft_blueprint`](tools/video_editor/planner.py#L582-L600)):
   - Every cut gets `transition_in="cut"`. `is_topic_change` only triggers if raw source silence gap `>= 1.8s` (`(st - prev_en) >= 1.8`), missing semantic topic pivots, hook-to-body transitions, and CTA transitions where the speaker doesn't pause for 1.8s.
   - `zoom_cycle = ("smooth_push", "punch_in", "handheld_drift", "punch_in")` rotates purely by cut index `idx % 4`, ignoring vocal energy or emphasis.
2. **English-Only Cold-Open Hook Scorer** ([`planner.py`](tools/video_editor/planner.py#L542-L560)):
   - `cold_open_hook` scores clauses using 6 English tokens (`"?"`, `"wonder"`, `"capable"`, `"problem"`, `"never"`, `"secret"`), missing Hinglish hook markers (`kyun`, `galti`, `sach`, `dekhna`, `paisa`, `free`, numbers/contrasts).
3. **Rigid Transition Boundary Grouping** ([`render_ffmpeg.py`](tools/video_editor/render_ffmpeg.py#L1389-L1475)):
   - `xfade` / `acrossfade` only run when `cut_overlaps[idx] >= 0.10`, and transition presets are only read if manually set on `EditCut.transition_preset` / `transition_in`.

### Recommended Optimizations
- **Multi-Signal Transition & Zoom Selector**:
  - Use **punch_in / scale jump** on same-angle speaker jump cuts (preventing ghosting while hiding cut seams) and **vocal peak / stressed-word cuts** (`audio_beats.json` `peak_energy_times`).
  - Reserve **B-roll / graphic / light_leak / whip** transitions for true semantic topic changes (detected via `text_fast` or clause-level lexical shift + `is_topic_change`) and hook-to-body / pre-CTA boundaries.
- **Audio-Beat Cut Snapping**: Snap B-roll entries and `punch_in` zoom transitions within `±120 ms` to the nearest `beat_grid_sec` or `onset_times_sec` from `02_index/audio_beats.json` (respecting word-boundary rules so speech is never clipped).
- **Bilingual Hook Scorer**: Unify `cold_open_hook` and [`generate_hook_variants`](tools/video_editor/planner.py#L1132-L1159) with Hinglish + numeric + contrast patterns and `trend_research.py` hook formulas.

---

## 4. Effects, Graphics & Motion Cards

### Current Gaps (Observed)
1. **Keyword-Count Effect Selection** ([`select_catalog_effects_for_blueprint`](tools/video_editor/workflow_gates.py#L206-L288)):
   - Ranks the 45-effect catalog by raw token intersection count (`len(matched_words)`) and picks the *median* timestamp (`matched_words[len(matched_words)//2]`) without checking:
     - whether a `motion_card`, `broll`, or `keyword_pop` already occupies that window;
     - whether the speaker's vocal energy (`audio_beats.json`) or pacing justifies an effect there;
     - whether the effect's `cost_class` / `tier` matches `target_format` pacing targets (`style_targets.json`).
2. **Strict Non-Overlapping Effect Splicer** ([`_splice_blueprint_effects`](tools/video_editor/render_ffmpeg.py#L191-L200)):
   - Enforces `t0 = max(prev_end, ...)` across ALL `blueprint.effects`. A 2–4s color/atmosphere effect (`moody_grade`, `cinema_bars_grain`) silently pushes or drops any `punch_zoom` or `word_slam` inside its window.
3. **Raw Truncated Motion Card Copy** ([`planner.py`](tools/video_editor/planner.py#L784-L785)):
   - `headline` uses raw truncated `anchor.upper()` and `subtext` uses `concept_class.replace("_", " ").title()` instead of punchy, legible 2–4 word headlines + factual subtext.
4. **Substring-Only Visual Treatment Scoring** ([`build_beat_treatment_plan`](tools/video_editor/planner.py#L1567)):
   - Scores `visual_treatments.json` classes solely by `sum(1 for k in kws if k in low)` rather than semantic/BM25 similarity or visual diversity across consecutive beats.

### Recommended Optimizations
- **Collision-Aware Effect & Overlay Scheduler**: Treat the timeline as typed tracks (**Grade/Atmosphere track** vs. **Point Accent/Zoom track** vs. **B-Roll/Card track**). Allow 1 reel-wide or scene-wide grade to layer cleanly *under* point accents (`punch_zoom`, `word_slam`), while forbidding two point accents or card+effect collisions within `< 1.0s`.
- **Vocal-Energy Anchoring**: When `select_catalog_effects_for_blueprint` has multiple candidate timestamps for a keyword, pick the occurrence closest to a `peak_energy_times` peak in `audio_beats.json` rather than the median occurrence.
- **Anti-Repetition & Variety Penalty**: In `build_beat_treatment_plan`, penalize repeating the same `concept_class` or `template` within 2 consecutive beats so visual rhythm stays dynamic.
- **Concise Card Copy Distillation**: Generate `motion_cards` `headline` (max 3–4 words) and `subtext` via `text_fast` (validated against `facts.json` for numbers) instead of raw `concept_class.title()`.

---

## 5. Music, SFX & Audio Mixing

### Current Gaps (Observed)
1. **Folder-Name Substring Music Selection** ([`_pick_default_music`](tools/video_editor/planner.py#L141-L165) & [`planner.py`](tools/video_editor/planner.py#L618-L630)):
   - Picks music mainly by matching `brand_profile["tone_traits"]` against 5 hardcoded folder names (`"Talking Head"`, `"Educational"`, `"Mini Vlog"`, `"Cinematic"`, `"Relatable_ funny"`), with a narrow fallback to `ambient_bed` -> `tech_pulse_bed` / `cinematic_tension_bed` only when `music_track == "ambient_bed"`.
   - Never compares candidate track BPM (`audio_beats.json` / catalog metadata) against `style_targets.json` `median_bpm` or speaker cadence, and `universal_resources` music beds are only used if named explicitly.
2. **Static 3-Point Music Volume Curve** ([`planner.py`](tools/video_editor/planner.py#L632-L635)):
   - Hardcodes 3 `MusicKeyframe` points (`0.0s: -16 dB`, `min(dur*0.25, 8.0)s: -20 dB`, `dur-4.0s: -14 dB`) regardless of where the hook ends, where B-roll plays, or where the CTA begins.
3. **Unused `MusicDropout` Capability** ([`schemas.py`](tools/video_editor/schemas.py#L437), [`render_ffmpeg.py`](tools/video_editor/render_ffmpeg.py#L2194-L2198)):
   - The renderer already implements frame-accurate music dropouts (`_build_music_dropout_expr`), and [`trend_research.py`](tools/video_editor/trend_research.py#L223) explicitly recommends music dropouts — yet `planner.py` creates **zero** `MusicDropout` windows.
4. **Mechanical SFX Cycling & Hardcoded Cooldown** ([`planner.py`](tools/video_editor/planner.py#L653-L669), [`render_ffmpeg.py`](tools/video_editor/render_ffmpeg.py#L2117-L2158)):
   - `planner.py` cycles `("swish", "whoosh", "whip_rl")` on fixed `>= 3.2s` intervals at `-13.0 dB` instead of tying SFX type to visual event type (e.g. `pop`/`click` for `keyword_pop`/`apple_toggles`, `riser` before hook/reveal, `sub_hit` on `word_slam`, `whoosh` on `whip`/B-roll).

### Recommended Optimizations
- **BPM & Energy-Matched Music Scoring**: Index BPM, spectral brightness, and copyright-free status for all music beds (`global_library/music`, `universal_resources`, `assets_default/music`) and score candidates against `(target_format, style_targets.median_bpm, primary_intent)`.
- **Dynamic Music Keyframes + Automatic `MusicDropout`**:
  - Anchor `MusicKeyframe` swells to actual timeline events: hook (`0.0s` to first body cut), B-roll/montage lifts (`+3 dB` when speech pauses), and CTA build (`cta_start`).
  - Auto-insert 1–2 `MusicDropout` windows (`0.35–0.65s` cut to `0.05` gain) right before a contrarian hook twist or high-stakes reveal pause.
- **Event-Typed SFX Mapping**: Map SFX strictly to visual/structural events (`word_slam` -> `sub_hit`, `motion_card`/`keyword_pop` -> `ui_click`/`pop`, `broll`/`whip` -> `whoosh`/`swish`, `light_leak` -> `shimmer_swell`) with loudness matched to speech RMS rather than fixed `-13.0 dB`.

---

## 6. Style, Trends & Self-Correcting QA Loop

### Current Gaps (Observed)
1. **Reference & Trend Insights Under-Utilized in Planning**:
   - [`ig_style.py`](tools/video_editor/ig_style.py#L122-L137) classifies `primary_intent` and extracts color/BPM/pacing into `style_targets.json`, and [`trend_research.py`](tools/video_editor/trend_research.py#L222-L270) builds structured hook banks, yet `scaffold_draft_blueprint` only reads `recommended_grade`, `median_bpm`, and `primary_intent` (for 2 fallback music beds) — ignoring shot-length distribution, caption style, and hook structure.
2. **One-Way QA (`review.py` Does Not Feed Back into `revise` or `taste_memory`)**:
   - `review.py` runs thorough scripted checks (`verify_caption_lanes_5fps`, `av_sync_drift`, `static_motion_guard`, `audio_boundaries`, `caption_fragmentation`, etc.) and stratified vision QA ([`run_vision_reviewers`](tools/video_editor/review.py#L1774-L1855)), **but** failures only write `REVIEW.md` and exit. Neither `log_qa_failure` nor an automatic `revise` pass is triggered.
3. **Unwired `taste_memory` (`lessons.md` / `golden_examples/`)**:
   - `revise_project_from_notes` appends entries to `global_library/lessons.md`, while [`load_taste_memory`](tools/video_editor/planner.py#L1112) is never called before planning — so past human corrections never inform new drafts.

### Recommended Optimizations
- **Wire `load_taste_memory` into `scaffold_draft_blueprint`**: Load project/niche-relevant rules from `lessons.md` and `golden_examples/` into planning defaults (preferred grade, caption style, max B-roll duration, pacing) before generating `edit_blueprint.draft.json`.
- **Auto-Log QA Failures + Bounded Auto-Remediation Loop**:
  - When `run_scripted_qa` fails on deterministic fixable issues (`static_motion_guard` > 2.8s, `caption_fragmentation`, `av_sync_drift`), call [`log_qa_failure`](tools/video_editor/planner.py#L1122) and optionally run 1 bounded auto-repair pass (e.g., insert `punch_zoom` or `B-roll` on static >2.8s windows, merge short caption fragments) before failing.
- **Full `style_targets.json` Consumption**: Drive `min_pause_trim_sec`, target cut cadence (median shot length), and hook-window duration directly from `style_targets.json` so `format_1_shorts` vs `format_2_youtube` vs `format_3_podcast` adopt distinct, data-backed pacing.

---

## Prioritized Implementation Roadmap

| Priority | Change | Modules | Expected Impact |
| :--- | :--- | :--- | :--- |
| **P0** | Wire `score_broll_candidates` (`hybrid_search`) into `build_beat_treatment_plan` & pre-rank `fetch_stock_broll` metadata before downloading | `planner.py`, `stock_finder.py` | Eliminates off-topic B-roll assignments & wasted API download quota |
| **P0** | Wire `audio_beats.json` into cut/B-roll/effect snapping + auto-generate `MusicDropout` & event-anchored `MusicKeyframe` | `planner.py`, `audio_analysis.py` | Tighter rhythmic pacing, cleaner reveals, zero dead audio-beat analysis |
| **P0** | Separate Grade vs. Point-Accent effect tracks in `_splice_blueprint_effects` so grades don't block zooms/slams | `render_ffmpeg.py`, `workflow_gates.py` | Prevents silent dropping/shifting of catalog effects |
| **P1** | Replace hardcoded trading/lime-green strings in `broll_sourcing.py` with `brand.json`-driven niche & palette + 2-stage LLM/bilingual FLUX prompting | `broll_sourcing.py` | Works cleanly for any client niche/brand color & Hinglish speech |
| **P1** | Replace `4.0` dummy fallback in `score_candidate_clip` with deterministic CV sharpness/hue/OCR checks & align `check_ai_relevance_gate` | `broll_sourcing.py` | Reliable quality gating even in `--local-only` mode |
| **P1** | Event-typed SFX mapping + BPM/intent-scored music selection across `global_library` & `universal_resources` | `planner.py`, `global_library.py` | Replaces repetitive 3.2s `swish/whoosh/whip` cycle with purposeful sound design |
| **P2** | Give `revise_project_from_notes` full blueprint context + JSON-schema mode in `llm_router.py` + wire `load_taste_memory` & `log_qa_failure` | `workflow_gates.py`, `llm_router.py`, `review.py`, `planner.py` | Enables real multi-turn revisions and cross-project learning |
