# Repository Cleanup Report (`chore/repo-cleanup`)

- **Branch**: `chore/repo-cleanup` (branched from `main` at `dab0945`; **not pushed**, **no history rewrite performed**)
- **Date**: `2026-12-17`
- **Guardrails**: `AGENTS.md` respected throughout; zero permanent file deletions (`git rm --cached` kept local generated audio/video on disk; `git rm` removed only the 9 byte-identical duplicate `agents/` `SKILL.md` mirrors); Arthenic (`clients/arthenic`, HOLD) completely untouched (`0` tracked Arthenic files).

---

## 1. Before / After Repository Size

Measured across the workspace root before Phase 1 vs after Phase 7 (`CLEANUP_REPORT.md` excluded):

| Scope | Before (`dab0945`) | After (`477baea`) | Notes |
|---|---:|---:|---|
| `.git` directory | `1199.06 MB` (`1,257,307,080` bytes) | `1199.34 MB` (`1,257,594,816` bytes) | `+0.28 MB` expected while history rewrite (`git filter-repo` / `git lfs`) awaits approval |
| Working tree (excl. `.git`, incl. `.video_editor_storage`) | `11877.68 MB` (`12,454,648,801` bytes) | `11882.71 MB` (`12,459,927,961` bytes) | Local files preserved on disk (`git rm --cached` kept `ds_tutorial_studio/.tmp_audio/` & `out/`) |
| Total `.` | `13076.74 MB` (`13,711,955,881` bytes) | `13082.05 MB` (`13,717,522,777` bytes) | — |

---

## 2. Summary of Changes by Phase & File List

### Phase 1 — Remove Hardcoded Machine Paths
- [ds_tutorial_studio/package.json](file:///C:/Users/Kutet/Downloads/Projects/Digital%20Supremacy/ds_tutorial_studio/package.json): Replaced hardcoded Windows `python.exe` path in `"audio"` with cross-platform Node launcher resolving `VIDEO_EDITOR_STORAGE_ROOT` / `../.video_editor_storage/.venv` on Windows, macOS, and Linux.
- [ds_tutorial_studio/scripts/generate_voxcpm_audio.py](file:///C:/Users/Kutet/Downloads/Projects/Digital%20Supremacy/ds_tutorial_studio/scripts/generate_voxcpm_audio.py), [record_employee_beats.mjs](file:///C:/Users/Kutet/Downloads/Projects/Digital%20Supremacy/ds_tutorial_studio/scripts/record_employee_beats.mjs), [record_tutorials.mjs](file:///C:/Users/Kutet/Downloads/Projects/Digital%20Supremacy/ds_tutorial_studio/scripts/record_tutorials.mjs), [render_all_clean.mjs](file:///C:/Users/Kutet/Downloads/Projects/Digital%20Supremacy/ds_tutorial_studio/scripts/render_all_clean.mjs), [sync_footage_to_audio.mjs](file:///C:/Users/Kutet/Downloads/Projects/Digital%20Supremacy/ds_tutorial_studio/scripts/sync_footage_to_audio.mjs), [ds_tutorial_studio/README.md](file:///C:/Users/Kutet/Downloads/Projects/Digital%20Supremacy/ds_tutorial_studio/README.md): Replaced hardcoded user-home paths with repo-relative / `VIDEO_EDITOR_STORAGE_ROOT` / `DS_APP_DIR` resolution.
- [skills/agency-orchestrator/SKILL.md](file:///C:/Users/Kutet/Downloads/Projects/Digital%20Supremacy/skills/agency-orchestrator/SKILL.md): Replaced absolute paths with repo-relative `skills/<slug>/SKILL.md` and `$VIDEO_EDITOR_SKILLS_DIR/<slug>/SKILL.md`.
- [tools/video_editor/universal_resources.py](file:///C:/Users/Kutet/Downloads/Projects/Digital%20Supremacy/tools/video_editor/universal_resources.py): Added `_to_portable_path()` and `_resolve_item_path()` so `UNIVERSAL_RESOURCES_CATALOG.json`, `UNIVERSAL_RESOURCES_CATALOG.md`, and `effects_catalog.json` store relative `storage_rel_path` / repo-relative paths instead of `abs_path`.
- Migrated [05_research/UNIVERSAL_RESOURCES_CATALOG.json](file:///C:/Users/Kutet/Downloads/Projects/Digital%20Supremacy/05_research/UNIVERSAL_RESOURCES_CATALOG.json), [05_research/UNIVERSAL_RESOURCES_CATALOG.md](file:///C:/Users/Kutet/Downloads/Projects/Digital%20Supremacy/05_research/UNIVERSAL_RESOURCES_CATALOG.md), [05_research/UNIVERSAL_RESOURCES_PROVENANCE.md](file:///C:/Users/Kutet/Downloads/Projects/Digital%20Supremacy/05_research/UNIVERSAL_RESOURCES_PROVENANCE.md), [05_research/FUNNEL_NOTES.md](file:///C:/Users/Kutet/Downloads/Projects/Digital%20Supremacy/05_research/FUNNEL_NOTES.md), [PIPELINE_IMPROVEMENT_PLAN.md](file:///C:/Users/Kutet/Downloads/Projects/Digital%20Supremacy/PIPELINE_IMPROVEMENT_PLAN.md), [tools/hyperframes_eval/benchmark_result.json](file:///C:/Users/Kutet/Downloads/Projects/Digital%20Supremacy/tools/hyperframes_eval/benchmark_result.json), and `01_input/reference/ig/*/{REFERENCE_ANALYSIS.md,STYLE_PROFILE.json}` to relative paths.
- Added [tools/video_editor/tests/test_repo_hygiene.py](file:///C:/Users/Kutet/Downloads/Projects/Digital%20Supremacy/tools/video_editor/tests/test_repo_hygiene.py) (`test_no_hardcoded_machine_paths_in_tracked_files`, `test_universal_resources_catalog_uses_relative_paths`).

### Phase 2 — Doc / Code Drift
- [SYSTEM_CHANGES.md](file:///C:/Users/Kutet/Downloads/Projects/Digital%20Supremacy/SYSTEM_CHANGES.md): Updated `ingest_analyze.py` -> `ingest.py`, `media_analyzer.py`, `transcribe.py`; `parallax_25d.py` -> `broll_sourcing.py` (`apply_25d_parallax()`); `models/MODELS.md` -> `.video_editor_storage/models/MODELS.md`.
- [tools/video_editor/WORKFLOW.md](file:///C:/Users/Kutet/Downloads/Projects/Digital%20Supremacy/tools/video_editor/WORKFLOW.md): Updated non-existent `--preview` flag to `--fast-preview` matching `cli.py render`.
- [docs/video-editor-design.md](file:///C:/Users/Kutet/Downloads/Projects/Digital%20Supremacy/docs/video-editor-design.md): Updated `run.py --brief ...` reference to `python -m tools.video_editor.cli ingest|analyze|plan|render ...`.
- **Documented but not implemented**:
  - `ingest_analyze.py` (split into `ingest.py`, `media_analyzer.py`, `transcribe.py`)
  - `parallax_25d.py` (implemented as `apply_25d_parallax()` inside `broll_sourcing.py`)
  - `run.py` (superseded by `tools/video_editor/cli.py`)

### Phase 3 — Stop Tracking Heavy Media (Local Copies Preserved)
- Updated [.gitignore](file:///C:/Users/Kutet/Downloads/Projects/Digital%20Supremacy/.gitignore) to ignore `ds_tutorial_studio/.tmp_audio/`, `ds_tutorial_studio/.tmp_render/`, `ds_tutorial_studio/.tmp_recordings/`, `ds_tutorial_studio/.tmp_beat_recordings/`, and `ds_tutorial_studio/out/`.
- Untracked `ds_tutorial_studio/.tmp_audio/` (`87` files) and `ds_tutorial_studio/out/` (`4` files, `67.28 MB`) via `git rm -r --cached` (local copies preserved on disk).

### Phase 4 — One Source of Truth for Skills
- Verified all `9` overlapping skills in `agents/` and `skills/` (`april-dunford`, `cameron-herold`, `chaaya-baradhwaaj`, `gray-mackenzie`, `harshil-karia`, `jason-swenk`, `karl-sakas`, `video-editor`, `video-editor-effects`) were identical (`diff` / SHA-256).
- Removed all `9` duplicate `agents/*/SKILL.md` files via `git rm -r agents`, keeping `skills/` as the single canonical source.
- Updated [tools/video_editor/preflight.py](file:///C:/Users/Kutet/Downloads/Projects/Digital%20Supremacy/tools/video_editor/preflight.py), [tools/video_editor/cli.py](file:///C:/Users/Kutet/Downloads/Projects/Digital%20Supremacy/tools/video_editor/cli.py), [skills/video-editor/SKILL.md](file:///C:/Users/Kutet/Downloads/Projects/Digital%20Supremacy/skills/video-editor/SKILL.md), [docs/video-editor-design.md](file:///C:/Users/Kutet/Downloads/Projects/Digital%20Supremacy/docs/video-editor-design.md), [tools/video_editor/tests/test_foundation_phase5.py](file:///C:/Users/Kutet/Downloads/Projects/Digital%20Supremacy/tools/video_editor/tests/test_foundation_phase5.py), and [tests/test_video_editor_unit.py](file:///C:/Users/Kutet/Downloads/Projects/Digital%20Supremacy/tests/test_video_editor_unit.py) so `preflight --sync-skills` syncs `skills/` -> `$VIDEO_EDITOR_SKILLS_DIR` (or `~/.gemini/config/skills/`) and `SKILL_DRIFT` passes.

---

## 3. Heavy Media Audit & Split Proposal (Phase 3)

Tracked `.mp4`/`.wav`/`.mp3`/`.mov` or `>5 MB` files observed prior to untracking `.tmp_audio/` & `out/` totaled `1288.06 MB`:

| Folder | Files | Size (MB) | Proposed Disposition |
|---|---:|---:|---|
| `ds_tutorial_studio/.tmp_audio/` | `87` | `~28.0` | **Untracked (`git rm --cached`) & gitignored** (generated intermediates) |
| `ds_tutorial_studio/out/` | `4` | `67.28` | **Untracked (`git rm --cached`) & gitignored** (rendered final tutorials) |
| `ds_tutorial_studio/public/audio/` | `21` | `103.77` | **(c) Move to Drive / external storage** + checksum manifest & fetch script |
| `ds_tutorial_studio/public/footage/` | `8` | `8.67` | **(c) Move to Drive / external storage** + checksum manifest & fetch script |
| `ds_tutorial_studio/public/footage_beats/` | `11` | `564.41` | **(c) Move to Drive / external storage** + checksum manifest & fetch script |
| `ds_tutorial_studio/public/footage_synced/` | `8` | `455.21` | **(c) Move to Drive / external storage** + checksum manifest & fetch script |
| `tools/video_editor/assets_default/` (`film_grain_subtle*.mp4`) | `2` | `55.95` | **(b) Git LFS or regenerate via `generate_assets.py`** |
| `tools/video_editor/assets_default/` (SFX, music beds, `light_leak_warm*.mp4`) | `17` | `5.01` | **(a) Keep in Git** (small default assets used directly by tests/smoke) |
| `05_research/` (contact sheets & catalogs) | `45` | `5.08` | Move client/project sheets to private storage (`05_research/` stays local) |

### Exact Commands (Not Executed — Requires Explicit User Approval)

**Option A — Track remaining heavy binaries with Git LFS (rewrites history for past commits):**
```bash
git lfs install
git lfs track "ds_tutorial_studio/public/**/*.mp4" "ds_tutorial_studio/public/**/*.wav" "tools/video_editor/assets_default/overlays/film_grain_subtle*.mp4"
git add .gitattributes
# History rewrite (requires --force push after review):
git lfs migrate import --everything --include="ds_tutorial_studio/public/**/*.mp4,ds_tutorial_studio/public/**/*.wav,ds_tutorial_studio/out/**,ds_tutorial_studio/.tmp_audio/**,tools/video_editor/assets_default/overlays/film_grain_subtle*.mp4"
```

**Option B — Strip heavy media from Git history with `git filter-repo` (moves `ds_tutorial_studio/public/*` to Drive/storage manifest):**
```bash
# Run on a fresh backup clone first!
pip install git-filter-repo
git filter-repo --invert-paths \
  --path ds_tutorial_studio/.tmp_audio \
  --path ds_tutorial_studio/out \
  --path ds_tutorial_studio/public/footage \
  --path ds_tutorial_studio/public/footage_beats \
  --path ds_tutorial_studio/public/footage_synced \
  --path ds_tutorial_studio/public/audio \
  --path tools/video_editor/assets_default/overlays/film_grain_subtle.mp4 \
  --path tools/video_editor/assets_default/overlays/film_grain_subtle_16x9.mp4
```

---

## 4. Private / Client Material Inventory & Proposal (Phase 5)

| Path | Tracked Files | Size | Proposed Disposition |
|---|---:|---:|---|
| `01_input/reference/ig/*` | `55` | `1.53 MB` | Move to private `clients/` (gitignored) or separate private repo; keep only minimal anonymised test fixtures |
| `docs/proposals/*` | `2` | `1.68 MB` | Move to private agency repo / Drive (`clients/` or private docs repo) |
| `agency_mentors_directory.md` | `1` | `0.05 MB` | Keep in private agency docs if proprietary, or leave in repo if shared team index |
| `03_blueprint/storyboard.*` | `2` | `<0.01 MB` | Move project-specific `storyboard.*` to `.video_editor_storage/projects/<slug>/03_blueprint/` |
| `05_logs/*` | `11` | `0.16 MB` | Archive pass reports in private repo / Drive; gitignore `05_logs/` for future runs |
| `05_research/*` | `45` | `5.08 MB` | Keep template schemas/docs if needed; move client sheets & intake catalogs to `.video_editor_storage/` or private repo |
| Arthenic (`clients/arthenic`) | `0` | `0.00 MB` | **Untouched** (`HOLD` respected) |

---

## 5. `LICENSING_TODO` & Secret Scan (Phase 6)

### `LICENSING_TODO`
1. **Remotion commercial license**: Still **unresolved** (`SYSTEM_CHANGES.md` notes Remotion quarantined behind `--yes-ffmpeg-cards` / optional `-SkipRemotion`); confirm Remotion company-size license eligibility before commercial production use of Remotion renders.
2. **Coverr**: Disabled by default (`COVERR_TERMS_CONFIRMED=false` in `broll_sources.json`); keep disabled unless commercial terms are explicitly confirmed.
3. **`clip.cafe`**: Marked `reference_only` (`never` eligible for render/client delivery).
4. **`tools/video_editor/assets_default/LICENSES.md` gaps (`18` tracked files missing entries)**:
   - `tools/video_editor/assets_default/fonts/default_bold.ttf`
   - `tools/video_editor/assets_default/luts/cinema_cool.cube`, `cinema_warm.cube`
   - `tools/video_editor/assets_default/music/cinematic_tension_bed.wav`, `tech_pulse_bed.wav`
   - `tools/video_editor/assets_default/overlays/film_grain_subtle.mp4`, `film_grain_subtle_16x9.mp4`, `light_leak_warm.mp4`, `light_leak_warm_16x9.mp4`
   - `tools/video_editor/assets_default/sfx/.organic_v2`, `glitch_zap.wav`, `paper_flip.wav`, `shutter.wav`, `sub_hit.wav`, `swoosh_deep.wav`, `tape_stop.wav`, `tension_swell.wav`, `ui_click.wav`

### Secret Scan (Tracked Files)
- **Tracked `.env` files**: Only `.env.example` (`.env` is gitignored and untracked).
- **API key / token regex scan across `git ls-files`**: **`0` matches** (`AIza*`, `gsk_*`, `sk-or-v1-*`, `sk-*`, `ghp_*`, `gho_*`, `imgflip_sk_*`).

---

## 6. Verification Results (Phase 7)

| Check | Result | Details |
|---|---|---|
| `python -m compileall -q tools/video_editor tests` | **PASS** | Exit `0` |
| Fast & Hygiene Tests (`test_foundation_phase0`, `test_intake_phase1`, `test_repo_hygiene`, `test_foundation_phase5`) | **PASS** | `12 passed in 42.73s` |
| `python -m tools.video_editor.cli preflight` | **PASS** | Exit `0`; `309.54 GB` free, FFmpeg OK, Remotion ready, 2-skill parity verified |
| `python -m tools.video_editor.cli smoke` | **PASS** | Exit `0`; `verified: true`, `10.021 s`, `-13.9 LUFS`, `-6.8 dBFS` |
| Fresh Clone Verification (`git clone` to temp dir, Steps 1–4) | **PARTIAL (expected)** | `Copy-Item .env.example .env` + `preflight --sync-skills` synced cleanly; `preflight` stopped at `[FFMPEG_MISSING]` as expected when Step 3 (`setup.ps1`) is not run in the temp clone; caught & fixed `VIDEO_EDITOR_SKILLS_DIR` env leak in `test_foundation_phase5.py` & `test_video_editor_unit.py` |
| Full Suite (`pytest tests tools/video_editor/tests -q --tb=short`) | **160 passed, 1 failed** (`716.52s`) | Pre-existing failure from `dab0945`: `tools/video_editor/tests/test_mastery_upgrades.py:245` (`test_cli_grid_and_review_wires_sync_and_static_guards` expects `checks["av_sync_drift"]` in `review.py`, untouched by cleanup) |

### Could Not Verify
- Running `.\setup.ps1` / full `pip install` + FFmpeg download inside the fresh temp clone (skipped to avoid duplicating ~5 GB of venv/Chromium/FFmpeg caches during cleanup).

---

## 7. Items Needing Your Decision

1. **LFS vs External Storage**: Should `ds_tutorial_studio/public/*` (`1132.06 MB`) and `film_grain_subtle*.mp4` (`55.95 MB`) be moved to **Git LFS** or **external Drive/storage** with a checksum download script?
2. **History Rewrite**: Approve running `git filter-repo` or `git lfs migrate` (and force-pushing) to shrink `.git` from `1199.34 MB` down to `<50 MB`?
3. **Private-Repo Split**: Approve moving `01_input/reference/ig/*`, `docs/proposals/*`, `03_blueprint/storyboard.*`, `05_logs/*`, and `05_research/*` to `clients/` (gitignored) or a separate private repository?
4. **Remotion Commercial License & `LICENSES.md`**: Confirm Remotion commercial licensing status and add provenance entries for the `18` `assets_default/` files listed above.
5. **Pre-existing `test_mastery_upgrades.py:245` Failure & Push**: Confirm if you want `av_sync_drift` wired in `review.py` separately, and approve pushing `chore/repo-cleanup` when ready.
