# Audit Fixes & Persona Council Report (`fix/audit-findings`)

Branch: `fix/audit-findings` (branched from `main`; not pushed, history not rewritten).

## Summary of Changes by Task

### Task 1 (`6e1a174`) — Storyboard Approval Gate
- Removed root-level `03_blueprint/storyboard.md` and `03_blueprint/storyboard.approved` via `git rm` and added `/03_blueprint/` to [.gitignore](.gitignore).
- Removed the `repo_root` fallback from `check_storyboard_gate` and `write_storyboard_md` in [tools/video_editor/workflow_gates.py](tools/video_editor/workflow_gates.py); only `<project>/03_blueprint/` counts.
- Added `approve_storyboard(project_dir)` storing the SHA-256 of `storyboard.md` in `storyboard.approved`, and enforced hash verification in `check_storyboard_gate`.
- Added `cli approve-storyboard --project <slug>` in [tools/video_editor/cli.py](tools/video_editor/cli.py), enforced the gate whenever a blueprint came from `plan`, and rejected `--skip-storyboard-gate` when `--client-delivery` is set.
- Updated [README.md](README.md) and [tools/video_editor/tests/test_effects_workflow_cta.py](tools/video_editor/tests/test_effects_workflow_cta.py).
- **Branch check (`fix/plan-conformance`):** Verified that `fix/plan-conformance` has the exact same `repo_root` fallback flaw in `workflow_gates.py:check_storyboard_gate`; left unmerged.

### Task 2 (`33666b7`) — Tri-State QA Checks
- Updated `check_flash_white_recovery`, `check_glow_burst_halo`, `check_layout_switch_face_framing`, `check_transition_ghosting`, and `run_scripted_qa` in [tools/video_editor/review.py](tools/video_editor/review.py) to return tri-state `status` (`passed` / `failed` / `skipped`) with a `reason` and `skipped_checks` list. Missing or unreadable MP4s fail; legitimately too-short/no-op checks skip.
- Updated `cmd_review` in [tools/video_editor/cli.py](tools/video_editor/cli.py) to print `[SKIP]` checks and blocked `cmd_render --client-delivery` when any QA check failed due to `missing_mp4` or `unreadable_mp4`.

### Task 3 (`bcd1930`) — Linter & Real Bug Fixes
- Added missing `import json` and narrowed `except OSError` around the `face_track` cache write in [tools/video_editor/captions.py](tools/video_editor/captions.py).
- Removed duplicate inner imports (`audit_used_assets_for_risk` in [tools/video_editor/render_ffmpeg.py](tools/video_editor/render_ffmpeg.py) and `MusicKeyframe` in [tests/test_video_editor_golden.py](tests/test_video_editor_golden.py)).
- Bound loop variables (`bg_alpha`, `alpha_mul`) as default lambda arguments in [tools/video_editor/motion_graphics.py](tools/video_editor/motion_graphics.py) (fixing `B023`).
- Annotated 58 bare `except ...: pass/continue` blocks across `tools/video_editor/` with `# Safe fallback:` comments and cleared all 86 `ruff check tools tests --select F,B` findings.

### Task 4 (`7f01428`) — Unified SSRF Guard
- Created [tools/video_editor/net_safety.py](tools/video_editor/net_safety.py) with `validate_public_url()` (blocks private, loopback, link-local, reserved, multicast, unspecified, IPv6 `[::1]`, IPv4-mapped IPv6 `::ffff:127.0.0.1`, and rejects DNS resolution failures) and `safe_http_get()` (manual redirect loop up to 5 hops, re-validating every hop).
- Wired into [tools/video_editor/ingest.py](tools/video_editor/ingest.py), [tools/video_editor/stock_finder.py](tools/video_editor/stock_finder.py), [tools/video_editor/brand_intel.py](tools/video_editor/brand_intel.py), and [tools/video_editor/ref_analysis.py](tools/video_editor/ref_analysis.py) (`funnel_url`).

### Task 5 (`3931228`) — Clean-Clone Test Isolation & Slow Markers
- Registered `requires_local_state` in [pytest.ini](pytest.ini) and isolated machine-dependent tests (`test_supply_phase1.py`, `test_pipeline_upgrades_p0_p3.py`, `test_polish_phase1_to_3.py`, `test_creative_phase1.py`).
- Marked video-rendering tests with `@pytest.mark.slow` so `pytest -m "not slow"` completes in under 60s on a clean clone.

### Task 6 (`6b4e2bb`) — Repo Hygiene
- Added [LICENSE](LICENSE) (MIT License, per user confirmation).
- Added [.github/workflows/ci.yml](.github/workflows/ci.yml) (Python 3.12, FFmpeg, `ruff check tools tests --select F,B`, `pytest -m "not slow"`).
- Updated [setup.ps1](setup.ps1) to resolve Python 3.12+ via `py -3.12`, `py -3`, or `python` instead of hardcoding `C:\Python314\python.exe`.
- Added `truststore>=0.10.0` and `certifi>=2024.12.14` to [tools/video_editor/requirements.txt](tools/video_editor/requirements.txt).
- **Tracked private/third-party files (left untouched, 57 files total):**
  - `docs/proposals/Once_In_A_Blue_Moon_Growth_Proposal_Digital_Supremacy.odt`
  - `docs/proposals/Once_In_A_Blue_Moon_Growth_Proposal_Digital_Supremacy.pdf`
  - 55 files under `01_input/reference/ig/*`

### Task 7 (`51b341b`) — Untrack Persona Skills (Disk Preserved)
- Untracked the 221 persona folders under `skills/` using `git rm -r --cached` and updated [.gitignore](.gitignore) to track only `skills/video-editor/` and `skills/video-editor-effects/`.
- **Vault `/MIR` note:** `Tkute0401/antigravity-skills-vault` mirrors this repository's `skills/` directory with one-way `robocopy /MIR`, so all 223 folders in `skills/` were left untouched on disk.
- Git history still contains the previously tracked persona files (history was not rewritten).
- Updated [README.md](README.md), [CLEANUP_REPORT.md](CLEANUP_REPORT.md), [SYSTEM_CHANGES.md](SYSTEM_CHANGES.md), [docs/video-editor-design.md](docs/video-editor-design.md), and [skills/video-editor/SKILL.md](skills/video-editor/SKILL.md).

### Task 8 (`f22d1b6`) — Persona Council Module & CLI
- Added [tools/video_editor/council.py](tools/video_editor/council.py):
  - `resolve_persona(slug)`: resolves `VIDEO_EDITOR_SKILLS_DIR` -> `~/.gemini/config/skills` -> repo `skills/`.
  - `check_default_roster_personas()`: wired into [tools/video_editor/preflight.py](tools/video_editor/preflight.py).
  - `select_council(project_dir)`: deterministic `<=12`-seat selection using `DEFAULT_ROSTER`, `SKILL.md` Section 3 swap rules (`format_2_youtube`, Hinglish/India), and [agency_mentors_directory.md](agency_mentors_directory.md) (parsed cleanly via `parse_mentors_directory`), writing `03_blueprint/council.json`. Wired into `scaffold_draft_blueprint` in [tools/video_editor/planner.py](tools/video_editor/planner.py).
  - `build_persona_brief(project_dir, slug)`: compact card (`<=4500` chars) with `<USER_TRANSCRIPT>` fencing.
  - `record_council_review(project_dir, slug, payload)`: validates scores (`1-5`), criteria completeness, issue timestamps, `skill_sha256`, and `lead_decision`, writing `04_output/council/<slug>.json`.
  - `verify_council(project_dir)`: requires `>= min(7, len(seats))` reviews, all criteria `>= 4`, lead decision recorded, and fresh `SKILL.md` SHA-256 hashes. Blocks `cmd_render --client-delivery` when unverified (`CLIENT_DELIVERY_COUNCIL_UNVERIFIED`).
  - `run_llm_council_reviews()`: opt-in `--llm-review` flag (default OFF) using `llm_router` `text_fast` sequentially.
- Added `cli council {select,brief,record,verify}` in [tools/video_editor/cli.py](tools/video_editor/cli.py) and updated [skills/video-editor/SKILL.md](skills/video-editor/SKILL.md).

### Task 9 (`aca18a8`) — Wire Decision Helpers & Remove Hardcoded Niche/Palette Assumptions
- Wired `score_broll_candidates` into `build_beat_treatment_plan` in [tools/video_editor/planner.py](tools/video_editor/planner.py) (replaces linear first-fit selection; skips irrelevant clips below threshold).
- Wired `load_taste_memory` into `scaffold_draft_blueprint` in [tools/video_editor/planner.py](tools/video_editor/planner.py) and `log_qa_failure` into `run_scripted_qa` in [tools/video_editor/review.py](tools/video_editor/review.py).
- Removed hardcoded finance queries and lime-green color checks from `_fallback_queries_for_beat`, `score_candidate_clip`, `validate_flux_prompt`, and `build_flux_beat_prompt` in [tools/video_editor/broll_sourcing.py](tools/video_editor/broll_sourcing.py).
- **Task 9.4 Verification of Remaining Audit Claims (report-only):**
  - `audio_beats.json` read by planner: **Verified missing** (0 references in `tools/video_editor/planner.py`).
  - `music_dropouts` populated by planner: **Verified missing** (0 references in `tools/video_editor/planner.py`).
  - Mechanical zoom cycle: **Verified** at `tools/video_editor/planner.py:582, 595` (`zoom_cycle = ("smooth_push", "punch_in", "handheld_drift", "punch_in")`, `zoom_cycle[idx % len(zoom_cycle)]`).
  - Mechanical SFX cycle: **Verified** at `tools/video_editor/planner.py:662` (`sfx_name=sfx_cycle[len(sfx_list) % len(sfx_cycle)]`).
  - Fixed music keyframes: **Verified** at `tools/video_editor/planner.py:694` (`music_keyframes=keyframes`).

---

## Verification Results

- `ruff check tools tests --select F,B`: **0 findings** (`All checks passed!`).
- Clean-clone fast suite (`pytest -m "not slow" -q` with isolated empty `VIDEO_EDITOR_STORAGE_ROOT` and `ffmpeg` on `PATH`): **`136 passed, 4 skipped, 27 deselected in 21.50s`**.
- Full test suite (`pytest tools/video_editor/tests tests -q`): **`167 passed in 554.67s (0:09:14)`** (0 failures).
- `git ls-files skills`: only `skills/video-editor-effects/SKILL.md` and `skills/video-editor/SKILL.md` (disk `skills/` directory count unchanged at `223`).
- `tools/video_editor/tests/test_audit_fixes.py`: 6 regression tests covering Tasks 1, 2, 3, 4, 8, and 9 (`6 passed`).

## Decisions & Follow-Ups for User
1. **Tracked private/third-party files (`docs/proposals/*` and `01_input/reference/ig/*`):** Left intact on `fix/audit-findings` per your instruction to keep the repo public and strip them from git history later.
2. **Untracked `skills/` history:** Git history still retains the old persona skill commits; let me know if/when you want a history rewrite.
3. **Optional `--llm-review`:** Implemented behind `--llm-review` (default OFF) on `cli council verify`.
