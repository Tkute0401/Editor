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
- Real clean `git clone` fast suite (`git clone --branch fix/audit-followup` to a temp dir with no `.env` and no `.video_editor_storage/`, offline DNS mocked, `ffmpeg` on `PATH`):
  ```text
  136 passed, 4 skipped, 27 deselected in 27.47s
  ```
- Full test suite on `fix/audit-followup` (`pytest tools/video_editor/tests tests -q`): **`171 passed in 594.05s (0:09:54)`** (0 failures).
- `git ls-files skills`: only `skills/video-editor-effects/SKILL.md` and `skills/video-editor/SKILL.md` (disk `skills/` directory count unchanged at `223`).
- `tools/video_editor/tests/test_audit_fixes.py`: 9 regression tests covering Tasks 1–4, 8–9, and B–D (`9 passed`).

---

## Follow-Up Pass (`fix/audit-followup`)

### Task A (`5ff5371`) — Offline Clean-Clone Test Fixes
- Mocked `socket.getaddrinfo` in [tests/test_video_editor_unit.py](tests/test_video_editor_unit.py) (`test_validate_public_url_allowlist`) so it needs no live DNS, plus added an explicit mocked `socket.gaierror` rejection check.
- Added a self-contained synthetic Hinglish `TranscriptSegment` fallback in `_v2_segments_fixture()` in [tools/video_editor/tests/test_polish_phase1_to_3.py](tools/video_editor/tests/test_polish_phase1_to_3.py) when `.video_editor_storage/projects/trade-with-edge-v2/02_index/transcript.json` is absent.
- Verified on a real `git clone` in a temp directory (`136 passed, 4 skipped, 27 deselected in 27.47s`).

### Task B (`d0397e9`) — Hardened Council Gate & Slug Validation
- Added `validate_slug()` (`^[a-z0-9][a-z0-9-]{0,63}$`) and `Path.resolve().is_relative_to(...)` bounds checks in [tools/video_editor/council.py](tools/video_editor/council.py) and `cmd_council` in [tools/video_editor/cli.py](tools/video_editor/cli.py).
- `record_council_review` now rejects non-seat slugs and stores `blueprint_sha256` (`03_blueprint/edit_blueprint.json`) and `council_sha256` (`03_blueprint/council.json`).
- `verify_council` ignores outsider JSONs (reporting `ignored_outsiders`), fails on stale blueprint/council/SKILL.md hashes, fails on missing required criteria, and handles non-numeric/out-of-range hand-edited scores as failed reviews without raising.
- Added an honest attestation note in [skills/video-editor/SKILL.md](skills/video-editor/SKILL.md) and [README.md](README.md).

### Task C (`3a8afab`) — Render Gate Wiring
- Updated `cmd_render` in [tools/video_editor/cli.py](tools/video_editor/cli.py) so `--client-delivery` always runs `check_storyboard_gate(project_dir)` regardless of `--blueprint` path, catching `ValueError` and exiting `1` with `[ERROR] RENDER_BLOCKED: ...`.

### Task D (`4667ecb`) — Active Taste Memory, Golden Benchmarks & QA Patterns
- Included capped `lessons.md` rules in `revise_project_from_notes` ([tools/video_editor/workflow_gates.py](tools/video_editor/workflow_gates.py)) and `build_persona_brief` ([tools/video_editor/council.py](tools/video_editor/council.py)).
- Updated `benchmark_references()` in [tools/video_editor/planner.py](tools/video_editor/planner.py) to load numeric targets from `global_library/golden_examples/*.json` when no project reference clip or `style_targets.json` is present.
- Added `load_failure_patterns(cfg)` in [tools/video_editor/planner.py](tools/video_editor/planner.py); categories recurring in `>= 3` projects emit `[WARN] RECURRING_QA_FAILURE` during planning and mark matching checks `required_by_history=True` in [tools/video_editor/review.py](tools/video_editor/review.py).
- Removed the stray unused `" ".join(...)` expression in [tools/video_editor/planner.py](tools/video_editor/planner.py).

### Task E (`d19576e`) — Narrowed `except` Blocks & Zero Boilerplate
- Narrowed all 55 boilerplate `except` blocks across 26 files to specific exception types (`OSError`, `json.JSONDecodeError`, `ValueError`, `subprocess.SubprocessError`, etc.) or `logging.getLogger(__name__).warning(..., exc_info=True)` with specific one-line comments.
- Added `test_no_boilerplate_except_comments` in [tools/video_editor/tests/test_repo_hygiene.py](tools/video_editor/tests/test_repo_hygiene.py).
- Re-ran the full suite (`171 passed in 594.05s`).

### Task F — Integration Merge Trial (`integration/try`, unpushed)
- Merged in order: `fix/audit-followup` -> `feat/p0-planner-wiring` -> `fix/plan-conformance`.
- **Conflicts resolved:**
  1. `feat/p0-planner-wiring` -> [tools/video_editor/planner.py](tools/video_editor/planner.py) (`build_beat_treatment_plan` Tier 1 relevance scoring): kept `feat/p0-planner-wiring`'s `use_relevance` / `shortlist_scores` path with `"score"` field preserved.
  2. `fix/plan-conformance` -> [tools/video_editor/planner.py](tools/video_editor/planner.py) (beat snapping + topic-shift transitions + `enforce_target_conformance`): merged both beat-snapping/dropouts/SFX and target conformance.
  3. `fix/plan-conformance` -> [tools/video_editor/review.py](tools/video_editor/review.py) (`duplicated_adjacent_words` vs tri-state/failure-pattern loop): kept `duplicated_adjacent_words` before the tri-state normalization & telemetry loop.
  4. `fix/plan-conformance` -> [tools/video_editor/workflow_gates.py](tools/video_editor/workflow_gates.py) (track scheduler + stopword/pivot anchor filter + `validate_card_typography_floor`): kept both sides and confirmed `check_storyboard_gate` retains SHA-256 verification + `conformance.json` blocking with zero `repo_root` fallback.
- **Verification on `integration/try`:** `ruff check tools tests --select F,B` passed (0 findings) and `pytest -m "not slow" -q` passed (**`160 passed, 27 deselected in 29.09s`**); slow suite (`test_effects_workflow_cta.py` + `test_creative_phase5.py`) passed (**`5 passed in 188.73s`**).

---

## History Purge & Private-Path Cleanup (`chore/purge-private-content`)

### Step 2 — Local History Rewrite (`git filter-repo`)
- Backed up full mirror (`..\Editor-backup-20261218.git`) and private files (`..\Editor-private-backup\docs\proposals\` = `2` files, `..\Editor-private-backup\01_input\reference\ig\` = `131` files, SHA-256 verified).
- Purged `docs/proposals`, `01_input/reference/ig`, and the `221` untracked persona skill folders under `skills/` from all git history while keeping `skills/video-editor/` and `skills/video-editor-effects/` tracked and restoring all `223` skill directories on disk.
- Restored private files untracked into `clients/proposals/` and `.video_editor_storage/reference/ig/`.
- **Before -> After `.git` size:** `14.88 MB` (`425` loose + `984` packed) -> `8.95 MB` (`0` loose + `865` packed).
- **Verification output:**
  ```text
  > git log --all --oneline -- docs/proposals 01_input/reference/ig
  (empty)
  > git rev-list --all --objects | Select-String "Blue_Moon|DgkglznSK1M|DgKjouiQl07|DZ7s1nYI9Ue|DR7IyEGDI8v|DXB-_QLCAEs|DeyegA0I0MR"
  (empty)
  > git fsck --full
  (clean)
  ```

### Step 3 & Step 4 (`c117c69`, `db71efd`)
- Added `cfg.reference_ig_root` (`<storage_root>/reference/ig`) and `cfg.resolve_reference_ig_read_dir()` in [tools/video_editor/config.py](tools/video_editor/config.py) and updated [tools/video_editor/ig_fetch.py](tools/video_editor/ig_fetch.py) and [tools/video_editor/cli.py](tools/video_editor/cli.py).
- Added `/01_input/reference/` and `/docs/proposals/` to [.gitignore](.gitignore), updated dead links in reports/docs, and added `test_no_private_reference_or_proposal_paths_tracked` + `test_reference_ig_root_defaults_under_storage_root` in [tools/video_editor/tests/test_repo_hygiene.py](tools/video_editor/tests/test_repo_hygiene.py).
- Marked `test_effects_workflow_cta.py::test_phase4_tier_a_b_c_effects_benchmark_and_contact_sheets` as `requires_local_state` (skips cleanly when cutout model returns `avg_sec_per_frame == 0.0`) and added a manual/nightly `slow-tests` CI job in [.github/workflows/ci.yml](.github/workflows/ci.yml).

---

## Final Merge & Pre-Push Verification (`merge/everything`)

- **Merged work into `merge/everything` (off `origin/main` `e486d07`):**
  - `origin/main` (`e486d07`, merged PR #1 from `chore/purge-private-content` `8247cf9`)
  - `integration/try` (`66f094c`), preserving real merge history for `feat/p0-planner-wiring` (`197e97b`, 5 commits) and `fix/plan-conformance` (`ba20c0e`, 8 commits) + `chore/purge-private-content` (`8247cf9`)
  - `30a9de6`: isolated `HTTP_PROXY`/`HTTPS_PROXY`/`ALL_PROXY` env vars in [tools/video_editor/tests/test_intake_phase1.py](tools/video_editor/tests/test_intake_phase1.py) so `custom user-agent` and policy tests are deterministic even inside proxy-injected sandboxes (while still explicitly testing `HTTP_PROXY` blocking).
- **Retained conflict resolutions:**
  - [tools/video_editor/planner.py](tools/video_editor/planner.py): single coherent B-roll scoring path via `use_relevance` + `score_broll_candidates(..., shortlist_scores=shortlist_scores)` (verified by `test_phase1_broll_relevance_picks_matching_clip_and_disable_restores_linear`), plus audio beat snapping, `MusicDropout`, event-typed SFX, and `enforce_target_conformance`.
  - [tools/video_editor/review.py](tools/video_editor/review.py): preserved tri-state QA checks (`passed`/`failed`/`skipped`), `required_by_history` / `log_qa_failure`, and `audit_duplicated_adjacent_words`.
  - [tools/video_editor/workflow_gates.py](tools/video_editor/workflow_gates.py) & [tools/video_editor/council.py](tools/video_editor/council.py) & [tools/video_editor/net_safety.py](tools/video_editor/net_safety.py): preserved SHA-256 `check_storyboard_gate` (no `repo_root` fallback) + `conformance.json` blocking, seat-only `verify_council` with slug validation and blueprint/council hashes, SSRF redirect guard, `schedule_effects_by_track`, stopword/pivot anchor filter, and `validate_card_typography_floor`.
  - Kept [P0_REPORT.md](P0_REPORT.md), [P1_REPORT.md](P1_REPORT.md), [.gitignore](.gitignore) private-path rules (`/01_input/reference/`, `/docs/proposals/`), [AGENTS.md](AGENTS.md), and [README.md](README.md).
- **Test & verification results:**
  - `ruff check tools tests --select F,B`: **0 findings** (`All checks passed!`)
  - `pytest -m "not slow" --timeout=120 -rs -q`: **`159 passed, 1 skipped, 27 deselected in 30.14s`** (`test_supply_phase1.py:196` skipped cleanly when `trade-with-edge` frame is absent)
  - Slow & feature-branch verification (`test_effects_workflow_cta.py`, `test_creative_phase5.py`, `test_p0_planner_wiring.py`, `test_p1_plan_conformance.py`, `tests/test_video_editor_unit.py`, `test_intake_phase1.py` with `--timeout=600`): **`42 passed in 158.89s (0:02:38)`** (slowest calls: `test_phase4_tier_a_b_c_effects_benchmark_and_contact_sheets` `59.65s`, `test_phase5_scripted_qa_8_checks_and_frame_extraction` `36.19s`, `test_phase3_phase5_and_phase6_gates_storyboard_safezone_facts_revise_and_cta` `21.24s`, `test_phase5_vision_reviewers_sequential_and_not_reviewed_policy` `20.09s`, `test_phase5_cli_review_local_only` `10.35s`)
  - **Clean clone (`git clone --branch merge/everything`, no `.env`, no `.video_editor_storage`, `ffmpeg` on `PATH`):**
    ```text
    > git clone --branch merge/everything . C:\Users\Kutet\AppData\Local\Temp\editor-clean-verify
    > Test-Path .env -> False | Test-Path .video_editor_storage -> False
    > ruff check tools tests --select F,B
    All checks passed!
    > pytest -m "not slow" --timeout=120 -rs -q
    156 passed, 4 skipped, 27 deselected in 32.36s
    ```
    (4 skips: missing local OFL fonts, `drive_sources.json`, `MODELS.md`, and `trade-with-edge` frame).
  - **Exploit checks (all 6 blocked):**
    - `council record --slug ../../evil` -> exit `1` (`Invalid persona slug '../../evil': must match ^[a-z0-9][a-z0-9-]{0,63}$`)
    - `council verify` with 7 outsider JSONs -> exit `1` (`passed=False`, `ignored_outsiders=7`, `Only 0/7 required seat reviews recorded`)
    - Edit `edit_blueprint.json` after valid council reviews -> exit `1` (`passed=False`, `Stale edit_blueprint.json hash ...`)
    - `render --client-delivery` without `storyboard.approved` -> exit `1` (`RENDER_BLOCKED: STORYBOARD_GATE_BLOCKED`)
    - `render --client-delivery --skip-storyboard-gate` -> exit `1` (`RENDER_BLOCKED: --skip-storyboard-gate cannot be used with --client-delivery`)
    - `safe_http_get("https://example.com/start")` redirecting (`302`) to `http://169.254.169.254/latest/meta-data/` -> raised `ValueError("Non-public IP blocked (169.254.169.254) for host '169.254.169.254'.")`
- **Repo integrity checks (command output):**
  ```text
  > git ls-files | Select-String "^01_input/reference|^docs/proposals"
  (empty)

  > git ls-files skills
  skills/video-editor-effects/SKILL.md
  skills/video-editor/SKILL.md

  > git rev-list merge/everything --objects | Select-String "Blue_Moon|reference/ig|docs/proposals"
  (empty)

  > git fsck --full
  dangling tree 73fa06bb6f599f8648531e0244784e21295c95a5
  dangling tree 7d0c16891f89f25b7995705e359ca288b5cf4b45

  > git count-objects -vH
  count: 75
  size: 354.06 KiB
  in-pack: 865
  packs: 1
  size-pack: 8.89 MiB
  prune-packable: 0
  garbage: 0
  size-garbage: 0 bytes
  ```

## Decisions & Follow-Ups for User
1. **Push status & manual follow-ups:** `chore/purge-private-content` was merged into `origin/main` (`e486d07`); `merge/everything` brings `feat/p0-planner-wiring`, `fix/plan-conformance`, and verification updates ready for normal fast-forward push to `main`. Remaining owner actions: switch repo visibility to private and ask GitHub Support to GC the old exposed commit SHAs (`5e67864`, `6572915`, `4a4c4b1`, `d27fde0`), notify the affected client, and re-clone on other devices.
2. **Optional `--llm-review`:** Implemented behind `--llm-review` (default OFF) on `cli council verify`.
