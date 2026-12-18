# P1 Plan Conformance Report (`fix/plan-conformance`)

**Branch**: `fix/plan-conformance` (branched from `main` at `5e67864`; not pushed)  
**Regression Fixture**: [raw_001_edit_baseline](tools/video_editor/tests/fixtures/raw_001_edit_baseline/) (`edit_blueprint.json`, `targets.json`, `storyboard.md`, `transcript.json`)  
**Offline Mode**: All planning, conformance, and test verification run with `--local-only` / no LLM required.

---

## 1. Changes by Phase & File

- **Phase 1 — Source Overlap & Duplicate Words**:
  - [planner.py](tools/video_editor/planner.py): Fixed `scaffold_draft_blueprint` clause-window builder (`windows` merge condition + post-loop overlap clamp) so consecutive cuts never replay source footage (`0` overlaps `> 0.00 s`); added `validate_no_source_overlap(..., max_overlap_sec=0.10)` wired into `validate_creative_gates`.
  - [review.py](tools/video_editor/review.py): Added `audit_duplicated_adjacent_words` and wired `checks["duplicated_adjacent_words"]` into `run_scripted_qa` to catch duplicated adjacent words like `"grow. grow."` or `"But But"`.
- **Phase 2 — Binding Targets Conformance**:
  - [planner.py](tools/video_editor/planner.py): Unified `benchmark_references` and `load_reference_targets` to `targets.json` (`card_cadence_sec=40.0`, `min_speaker_ratio=0.40`); switched `hydrated_cards` cadence check from per-template to global `card_cadence_sec`; added `enforce_target_conformance` (writes `03_blueprint/conformance.json` and auto-trims excess/colliding cards and effects).
  - [workflow_gates.py](tools/video_editor/workflow_gates.py): Updated `write_storyboard_md` to display live conformance status and real card headlines (removed hardcoded `FREE MASTERCLASS` / `CLICK BELOW TO JOIN`), and updated `check_storyboard_gate` to block if `conformance.json` has unresolved violations.
- **Phase 3 — Speech-Grounded Cards & `MotionCard.tsx`**:
  - [planner.py](tools/video_editor/planner.py): Added `is_trading_niche` (gates `_TRADING_CONCEPT_CLASSES` out of `visual_treatments.json` unless `brand.json` or transcript is trading) and `extract_speech_card_copy` (rejects fillers/stopwords/`<4`-char headlines like `LITERALLY`, `HELPS`, `ON`, `NEW`, `SO`, never uses `concept_class.title()` subtext).
  - [MotionCard.tsx](tools/video_editor/motion_remotion/src/MotionCard.tsx): Removed hardcoded `COMPOUNDING INDEX` `+0%` stat pill and enforced `headlineFontPx >= 5.0%` (`96px` @ 1920h) and `subtextFontPx >= 3.0%` (`58px` @ 1920h).
  - [workflow_gates.py](tools/video_editor/workflow_gates.py): Added `validate_card_typography_floor` wired into `validate_creative_gates`.
- **Phase 4 — Reasoned Effects & `apple_toggles`**:
  - [workflow_gates.py](tools/video_editor/workflow_gates.py): Added `_EFFECT_STOPWORDS` and `_is_meaningful_effect_anchor` (blocks `on`, `new`, `next`, `square`, etc.), removed unreasoned fallbacks (default = no effect), honored `beat_sheet.md` `Recommended Effects: none` unless a pivot/reveal is present, read `max_effects` from `targets.json`, and skipped unprompted `apple_toggles`.
  - [effects/catalog.json](tools/video_editor/effects/catalog.json) & [effects_engine.py](tools/video_editor/effects_engine.py): Removed hardcoded `["Hook Cut", "Auto Color", "Safe Captions"]` defaults; `apple_toggles` requires content-derived `labels` (or sourced `facts.json` labels in standalone benchmark calls).
- **Phase 5 — Concrete B-Roll Slots & Transition Mix**:
  - [planner.py](tools/video_editor/planner.py): Beats naming concrete subjects (`square foot`, `properties`, `setup`, etc.) with no literal stock/library match now emit explicit `needs_footage` slots (`03_blueprint/needs_footage.json`) instead of fabricating a card; applied supported non-crossfade transitions (`whip`, `flash_white`, `light_leak`) at topic shifts (`>= 5.0 s` gap); set `punch_in` on stressed/claim words.
  - [workflow_gates.py](tools/video_editor/workflow_gates.py): Rendered `NEEDS FOOTAGE:` slots directly in `storyboard.md`.
  - [render_ffmpeg.py](tools/video_editor/render_ffmpeg.py): Increased `punch_in` zoom scale from `1.14x` to `1.16x` (`>= 1.15x`).
- **Phase 6 — Real Creative Docs & Niche/Hook Accuracy**:
  - [planner.py](tools/video_editor/planner.py): Updated `scaffold_beat_sheet` to fill every row's visual treatment & rationale from actual `plans`/`blueprint` (zero `TODO`s), tightened `audit_beat_sheet_coverage` to fail on any remaining `TODO`, and updated `cold_open_hook` to keep the speaker's opening line unless a later clause scores strictly higher.
  - [trend_research.py](tools/video_editor/trend_research.py): Added `infer_niche_from_project` (detects `real estate & property development` for property speech instead of `"creator & business growth"`), and removed `"NOT AVAILABLE"` / `[KEYWORD]` placeholders from `HOOK_BANK.json`.
- **Phase 7 — Delivery Bitrate & License Naming**:
  - [render_ffmpeg.py](tools/video_editor/render_ffmpeg.py): Enforced `-ar 48000` (48 kHz AAC) and `-maxrate 10M -bufsize 20M` (`<= ~12 Mbps` for non-master shorts), and named renders with `ASSET_LICENSE_RISK` `draft_not_client_deliverable.mp4` (`delivery_status: "not_client_deliverable"`) instead of `final_ready.mp4`.

---

## 2. Before / After on `raw-001-edit`

| Dimension | Before (`raw_001_edit_baseline`) | After (`fix/plan-conformance`) |
| :--- | :--- | :--- |
| **Cuts & Overlaps** | 14 cuts; 6 overlaps (`0.82 s` at cut 9->10, `0.14 s` at cut 2->3, four `0.08 s` overlaps); `"But But"`, `"grow. grow."` duplicated | **8 cuts; 0 overlaps (`0.00 s`); 0 duplicated adjacent words** |
| **Cards (count, copy)** | 7 cards (`FASCINATED`, `LITERALLY`, `PROBLEMS`, `HELPS`, `PROPERTIES`, `SOLUTIONS`, `GROWTH`; `concept_class.title()` subtext) | **2 cards** (`FASCINATED` / `get fascinated by the` @ `0.48s`, `OPPORTUNITIES` / `growth opportunities tomorrow I` @ `42.68s`), spaced `42.20 s >= 40.0 s`, 0 trading cards |
| **Effects & Anchors** | 4 effects (`moody_grade@square`, `apple_toggles@on`, `light_leak@new`, `whip_pan_blur@next`) | **1 effect** (`glass_widgets` anchored on `setup.` @ `26.68s`); `text_behind_head@42.28s` auto-trimmed on card collision |
| **B-roll / Footage Slots** | 0 B-roll slots (`square foot properties` & `setup` turned into cards) | **2 `needs_footage` slots** (`square foot` @ `23.36–26.86s`, `setup` @ `28.90–31.26s`) in `needs_footage.json` & `storyboard.md` |
| **Transitions** | All 14 cuts `"cut"` | Varied at topic shifts: `cut` (4), `light_leak` (2), `flash_white` (2) |
| **Beat Sheet & Niche** | `<!-- TODO -->` placeholders on every row | **0 `TODO`s**; niche inferred as `real estate & property development` |
| **Targets vs Blueprint** | `card_cadence_sec=40.0` violated (7 cards in 50s) | `conformance.json`: **`passed: True`, `violations: []`** (`card_count=2`, `speaker_ratio=1.0 >= 0.40`, `effect_count=1 <= 8`) |

---

## 3. Verification Results

- **`compileall`**: `python -m compileall tools/video_editor -q` -> **PASS** (`COMPILEALL_OK`).
- **Full pytest suite (initial)**: `142 passed, 3 failed` in 431.57s (`test_phase4_tier_a_b_c_effects_benchmark_and_contact_sheets`, `test_phase3_phase5_and_phase6_gates_storyboard_safezone_facts_revise_and_cta`, `test_treatment_ladder_zero_manual_drops_no_flat_holds_and_variety`).
- **Targeted re-run after fixing all 3**: `pytest tools/video_editor/tests/test_effects_workflow_cta.py tools/video_editor/tests/test_supply_phase4.py tools/video_editor/tests/test_p1_plan_conformance.py -v` -> **12 passed in 95.28s** (including all 7 new `test_p1_plan_conformance.py` tests).
- **`test_repo_hygiene.py`**: Verified after writing `P1_REPORT.md`.
- **Note**: The full 145-test suite was not re-run in full after the final 3-test fix; the 12-test run above covers every previously failing test plus all 7 new conformance tests.
