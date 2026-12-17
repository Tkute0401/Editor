# P0 Planner Wiring Report (`feat/p0-planner-wiring`)

**Branch**: `feat/p0-planner-wiring` (branched from `main` at `5e67864`; not pushed)  
**Scope**: The three P0 items from [DECISION_MAKING_OPTIMIZATION_AUDIT.md](05_research/DECISION_MAKING_OPTIMIZATION_AUDIT.md). All behavior is deterministic and `--local-only` compatible with zero new dependencies.

---

## 1. Changes by Phase & File

### Phase 0 — Baseline
- Captured baseline `scaffold_draft_blueprint` output on `p0-eval-sample` (non-destructive copy of `trade-with-edge-v7_client` under `.video_editor_storage/projects/p0-eval-sample`) to [p0_baseline_snapshot.json](tools/video_editor/tests/fixtures/p0_baseline_snapshot.json).

### Phase 1 — B-Roll Relevance Scoring & Anti-Repetition
- [config.py](tools/video_editor/config.py): Added `p0_broll_relevance`, `p0_audio_beat_timing`, `p0_effects_tracks` (all default `True`).
- [cli.py](tools/video_editor/cli.py): Added `--no-p0-broll-relevance`, `--no-p0-audio-beat-timing`, `--no-p0-effects-tracks` on `plan` and `--no-p0-effects-tracks` on `render`.
- [planner.py](tools/video_editor/planner.py):
  - Updated `score_broll_candidates` to accept `shortlist_scores` (`05_research/BROLL_SHORTLIST.md`), prevent zero-signal clips from clearing `min_score` via resolution/motion alone, and preserve the **literal B-roll rule** (`literal_match = overlap > 0` outranks non-literal/abstract matches).
  - Updated `build_beat_treatment_plan` to score eligible `stock_pool` candidates per beat via `score_broll_candidates` instead of linear `stock_pool` iteration; when `top_score < 0.25`, falls back to `speaker_variation` / Tier 2 `motion_card` instead of forcing irrelevant B-roll.
  - Added `last_concept_class` anti-repetition penalty (`-100.0`) so consecutive Tier 2 beats do not reuse the same `concept_class` or `template`.
- [stock_finder.py](tools/video_editor/stock_finder.py): Updated `fetch_stock_broll` to pre-rank API candidates via `hybrid_rank_candidates` on `title + tags + description + source` before spending `max_downloads`.

### Phase 2 — Audio-Beat Timing, `MusicDropout`, Keyframes & Event SFX
- [planner.py](tools/video_editor/planner.py):
  - Added `_load_audio_beats_for_clip` reading `02_index/audio_beats.json` (`beat_grid_sec`, `onset_times_sec`, `peak_energy_times`) with graceful `{}` fallback when absent.
  - Added `snap_time_to_beat` (`±120 ms` snapping that refuses targets inside spoken words `[word_start + 0.015, word_end - 0.015]`) for `punch_in` cut starts (never clipping speech) and `licensed_stock` B-roll entries.
  - Replaced `zoom_cycle[idx % 4]` with vocal-energy/stress-word selection (`punch_in` on `has_punch_cue`, `peak_energy_times`, or `_STRESS_OR_PIVOT_WORDS`/digits/`?`/`!`; `smooth_push` otherwise).
  - Added `_compute_event_anchored_music_keyframes` (hook end `-20 dB`, B-roll `-17 dB`, CTA start `-14 dB`, keeping default duck levels).
  - Added `_compute_music_dropouts` (up to 2 `MusicDropout` windows of `0.30–0.65 s` strictly inside non-speech pauses before contrarian/reveal pivots).
  - Added `_build_event_typed_sfx` (`word_slam -> sub_hit`, `keyword_pop/motion_card -> ui_click/pop`, `broll/whip/topic_change -> whoosh/swoosh_deep`, all existing in `tools/video_editor/assets_default/sfx/`, respecting `>= 2.0 s` cooldown).

### Phase 3 — Typed-Track Effects Scheduler
- [workflow_gates.py](tools/video_editor/workflow_gates.py):
  - Added `GRADE_ATMOSPHERE_EFFECTS`, `is_grade_atmosphere_effect`, and `schedule_effects_by_track` separating Grade/Atmosphere vs. Point-Accent tracks. Grades never swallow Point-Accents; two Point-Accents or a card/B-roll/keyword_pop + Point-Accent within `1.0 s` collapse/skip (excluding `dm_cta`).
  - Updated `select_catalog_effects_for_blueprint` to avoid windows occupied by `motion_cards`, `brolls`, or `keyword_pops`, and to pick the keyword occurrence nearest `peak_energy_times` instead of the median occurrence.
- [render_ffmpeg.py](tools/video_editor/render_ffmpeg.py): Updated `_splice_blueprint_effects` to run Pass 1 (Grade/Atmosphere track) -> Pass 2 (Point-Accent track) when `p0_effects_tracks=True`, preserving audio parity.

---

## 2. Config Flags & Defaults

| Flag (`EditorConfig`) | Default | Env Override | CLI Disable Switch |
| :--- | :--- | :--- | :--- |
| `p0_broll_relevance` | `True` | `VIDEO_EDITOR_P0_BROLL_RELEVANCE=0` | `plan --no-p0-broll-relevance` |
| `p0_audio_beat_timing` | `True` | `VIDEO_EDITOR_P0_AUDIO_BEAT_TIMING=0` | `plan --no-p0-audio-beat-timing` |
| `p0_effects_tracks` | `True` | `VIDEO_EDITOR_P0_EFFECTS_TRACKS=0` | `plan` / `render --no-p0-effects-tracks` |

---

## 3. Before / After Comparison (`p0-eval-sample`)

| Dimension | Before (`p0_baseline_snapshot.json`) | After (`feat/p0-planner-wiring`) |
| :--- | :--- | :--- |
| **B-roll selected** | `[]` (no stock items in sample) | `[]` (no forced placeholder B-roll) |
| **Motion cards** | 7 cards (`terminal_toast`, `growth_bars_scene`, `callout`, `numbered_card`, `kinetic_slate`, `stat_card`, `split_label`) | 5 cards (`terminal_toast`, `growth_bars_scene`, `callout`, `numbered_card`, `kinetic_slate`; consecutive repeats penalized) |
| **Zoom types** | `['smooth_push', 'punch_in', 'handheld_drift', 'punch_in', ...]` (`idx % 4`) | `['smooth_push', 'punch_in', 'punch_in', 'smooth_push', 'punch_in', 'punch_in', 'punch_in', 'punch_in', 'smooth_push', 'punch_in', 'punch_in']` (energy/stress driven) |
| **SFX types** | 7 triggers cycling `('swish', 'whoosh', 'whip_rl')` (`swish`/`whip_rl` missing from `assets_default/sfx/`) | 11 event-typed triggers (`ui_click`/`pop` on cards, `whoosh` on topic-change cuts; all exist in `assets_default/sfx/`) |
| **Music keyframes** | Fixed `[0.0s: -16.0, 8.0s: -20.0, 33.16s: -14.0]` | Event-anchored `[0.0s: -16.0, 5.15s (hook_end): -20.0, 34.41s (cta_start): -14.0]` |
| **Music dropouts** | `[]` | `[]` (no `>= 0.30s` non-speech pause remained before a pivot after `min_pause_trim_sec=0.35` splitting) |
| **Effects kept** | `punch_zoom@7.02s` (collided near `growth_bars_scene@7.38s`), `spotlight@16.79s`, `pov_carousel_spin@29.42s` | `spotlight@16.81s` (`grade` track), `punch_zoom@23.42s` (`accent` track, anchored on `"free"`, clear of cards) |
| **Fast-preview render** | — | `verified: true`, `visual_qa_passed: true`, `av_sync_delta_sec: 0.0633`, `integrated_lufs: -16.6` |

---

## 4. Verification Results

- **`compileall`**: `python -m compileall tools/video_editor -q` -> **PASS** (`COMPILEALL_OK`).
- **`preflight`**: `python -m tools.video_editor.cli preflight` -> **PASS** (FFmpeg OK, Remotion ready, 3-way `SKILL.md` parity verified).
- **`smoke`**: `python -m tools.video_editor.cli smoke --project p0-smoke-verify` -> **PASS** (`verified: true`, `visual_qa_passed: true`, `av_sync_delta_sec: 0.0547`, 50 frames checked, 0 caption-face/mic/occlusion/fragment/ghosting failures).
- **Sample render**: `python -m tools.video_editor.cli render --project p0-eval-sample --fast-preview --skip-storyboard-gate` -> **PASS** (`verified: true`, `spotlight` on `grade` track + `punch_zoom` on `accent` track both applied).
- **Full pytest suite (initial)**: `143 passed, 2 failed` in 520.10s (`NameError: name 'load_config' is not defined` in `workflow_gates.py` when `cfg=None`).
- **Targeted re-run after `load_config` fix**: `pytest tools/video_editor/tests/test_gate2_regressions.py tools/video_editor/tests/test_pipeline_upgrades_p0_p3.py tools/video_editor/tests/test_p0_planner_wiring.py -v` -> **26 passed in 42.91s** (all 7 new P0 tests + both previously failing tests passed).
- **Repo hygiene**: Verified with `test_repo_hygiene.py`.

---

## 5. Audit Discrepancies & Risks

- **Audit vs. Code Notes**:
  - `tools/video_editor/assets_default/sfx/` contains `sub_hit.wav`, `ui_click.wav`, `pop.wav`, `whoosh.wav`, `swoosh_deep.wav`, `riser.wav`, `glitch_zap.wav`, `bass_drop.wav`, `tape_stop.wav`, `tension_swell.wav`, `shutter.wav`, `paper_flip.wav` — the legacy `("swish", "whoosh", "whip_rl")` cycle in `planner.py` used two names (`swish`, `whip_rl`) not present in `assets_default/sfx/`.
  - `scaffold_draft_blueprint` splits pauses `> 0.35s` down to `~0.08s` cut joins, so `MusicDropout` windows (`>= 0.30s` inside non-speech pauses) only fire when a `0.30–0.34s` pause remains inside a cut (or `min_pause_trim_sec > 0.35`).
- **What Could Not Be Re-Run**: The full 145-test suite was not re-run in full after the 1-line `load_config` import fix in `workflow_gates.py`; instead, the 26-test subset covering both failing files and all P0 tests was run and passed.
- **Risks**:
  - `min_score = 0.25` in `score_broll_candidates` may skip valid stock clips if filenames/tags are generic (`clip_001.mp4` with empty `tags`).
  - `1.0 s` Point-Accent spacing in `schedule_effects_by_track` may drop closely spaced effects in fast-paced 15 s shorts.
