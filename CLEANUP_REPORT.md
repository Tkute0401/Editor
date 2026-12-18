# Repository Cleanup Report (`chore/repo-cleanup`)

- **Branch**: `chore/repo-cleanup` (filtered history via `git-filter-repo` after user approval; ready to force-push to `origin`)
- **Date**: `2026-12-17`
- **Guardrails**: `AGENTS.md` respected throughout; zero permanent file deletions (all local copies of `ds_tutorial_studio/public/*`, `.tmp_audio/`, `out/`, and `film_grain_subtle*.mp4` preserved on disk under `.gitignore` and indexed in [ds_tutorial_studio/MEDIA_MANIFEST.json](ds_tutorial_studio/MEDIA_MANIFEST.json)); Arthenic (`clients/arthenic`, HOLD) completely untouched (`0` tracked Arthenic files).

---

## 1. Before / After Repository Size

Measured across the workspace root before Phase 1 vs after approved `git-filter-repo` history cleanup:

| Scope | Before (`dab0945`) | After (`git-filter-repo`) | Notes |
|---|---:|---:|---|
| `.git` directory | `1199.06 MB` (`1,257,307,080` bytes) | **`12.09 MB`** (`12,679,786` bytes) | **-99.0%** (`1,186.97 MB` freed by stripping heavy media from history) |
| Working tree (excl. `.git`, incl. `.video_editor_storage`) | `11877.68 MB` (`12,454,648,801` bytes) | `11882.71 MB` (`12,459,927,961` bytes) | All local files preserved on disk under `.gitignore` |
| Total `.` | `13076.74 MB` (`13,711,955,881` bytes) | `11894.80 MB` (`12,472,607,747` bytes) | — |

---

## 2. Summary of Changes by Phase & File List

### Phase 1 — Remove Hardcoded Machine Paths
- [ds_tutorial_studio/package.json](ds_tutorial_studio/package.json): Replaced hardcoded Windows `python.exe` path in `"audio"` with cross-platform Node launcher resolving `VIDEO_EDITOR_STORAGE_ROOT` / `../.video_editor_storage/.venv` on Windows, macOS, and Linux.
- [ds_tutorial_studio/scripts/generate_voxcpm_audio.py](ds_tutorial_studio/scripts/generate_voxcpm_audio.py), [record_employee_beats.mjs](ds_tutorial_studio/scripts/record_employee_beats.mjs), [record_tutorials.mjs](ds_tutorial_studio/scripts/record_tutorials.mjs), [render_all_clean.mjs](ds_tutorial_studio/scripts/render_all_clean.mjs), [sync_footage_to_audio.mjs](ds_tutorial_studio/scripts/sync_footage_to_audio.mjs), [ds_tutorial_studio/README.md](ds_tutorial_studio/README.md): Replaced hardcoded user-home paths with repo-relative / `VIDEO_EDITOR_STORAGE_ROOT` / `DS_APP_DIR` resolution.
- [skills/agency-orchestrator/SKILL.md](skills/agency-orchestrator/SKILL.md): Replaced absolute paths with repo-relative `skills/<slug>/SKILL.md` and `$VIDEO_EDITOR_SKILLS_DIR/<slug>/SKILL.md`.
- [tools/video_editor/universal_resources.py](tools/video_editor/universal_resources.py): Added `_to_portable_path()` and `_resolve_item_path()` so `UNIVERSAL_RESOURCES_CATALOG.json`, `UNIVERSAL_RESOURCES_CATALOG.md`, and `effects_catalog.json` store relative `storage_rel_path` / repo-relative paths instead of `abs_path`.
- Migrated [05_research/UNIVERSAL_RESOURCES_CATALOG.json](05_research/UNIVERSAL_RESOURCES_CATALOG.json), [05_research/UNIVERSAL_RESOURCES_CATALOG.md](05_research/UNIVERSAL_RESOURCES_CATALOG.md), [05_research/UNIVERSAL_RESOURCES_PROVENANCE.md](05_research/UNIVERSAL_RESOURCES_PROVENANCE.md), [05_research/FUNNEL_NOTES.md](05_research/FUNNEL_NOTES.md), [PIPELINE_IMPROVEMENT_PLAN.md](PIPELINE_IMPROVEMENT_PLAN.md), [tools/hyperframes_eval/benchmark_result.json](tools/hyperframes_eval/benchmark_result.json), and `01_input/reference/ig/*/{REFERENCE_ANALYSIS.md,STYLE_PROFILE.json}` to relative paths.
- Added [tools/video_editor/tests/test_repo_hygiene.py](tools/video_editor/tests/test_repo_hygiene.py) (`test_no_hardcoded_machine_paths_in_tracked_files`, `test_universal_resources_catalog_uses_relative_paths`), sanitized `9` `05_logs/*.md` files, and wired `checks["av_sync_drift"]` + `checks["static_motion_guard"]` in [tools/video_editor/review.py](tools/video_editor/review.py).

### Phase 2 — Doc / Code Drift
- [SYSTEM_CHANGES.md](SYSTEM_CHANGES.md): Updated `ingest_analyze.py` -> `ingest.py`, `media_analyzer.py`, `transcribe.py`; `parallax_25d.py` -> `broll_sourcing.py` (`apply_25d_parallax()`); `models/MODELS.md` -> `.video_editor_storage/models/MODELS.md`.
- [tools/video_editor/WORKFLOW.md](tools/video_editor/WORKFLOW.md): Updated non-existent `--preview` flag to `--fast-preview` matching `cli.py render`.
- [docs/video-editor-design.md](docs/video-editor-design.md): Updated `run.py --brief ...` reference to `python -m tools.video_editor.cli ingest|analyze|plan|render ...`.
- **Documented but not implemented**:
  - `ingest_analyze.py` (split into `ingest.py`, `media_analyzer.py`, `transcribe.py`)
  - `parallax_25d.py` (implemented as `apply_25d_parallax()` inside `broll_sourcing.py`)
  - `run.py` (superseded by `tools/video_editor/cli.py`)

### Phase 3 — Stop Tracking Heavy Media (Local Copies Preserved)
- Updated [.gitignore](.gitignore) to ignore `ds_tutorial_studio/.tmp_audio/`, `ds_tutorial_studio/.tmp_render/`, `ds_tutorial_studio/.tmp_recordings/`, `ds_tutorial_studio/.tmp_beat_recordings/`, and `ds_tutorial_studio/out/`.
- Untracked `ds_tutorial_studio/.tmp_audio/` (`87` files) and `ds_tutorial_studio/out/` (`4` files, `67.28 MB`) via `git rm -r --cached` (local copies preserved on disk).

### Phase 4 — One Source of Truth for Skills
- Verified all `9` overlapping skills in `agents/` and `skills/` (`april-dunford`, `cameron-herold`, `chaaya-baradhwaaj`, `gray-mackenzie`, `harshil-karia`, `jason-swenk`, `karl-sakas`, `video-editor`, `video-editor-effects`) were identical (`diff` / SHA-256).
- Removed all `9` duplicate `agents/*/SKILL.md` files via `git rm -r agents`, keeping `skills/` as the single canonical source.
- Updated [tools/video_editor/preflight.py](tools/video_editor/preflight.py), [tools/video_editor/cli.py](tools/video_editor/cli.py), [skills/video-editor/SKILL.md](skills/video-editor/SKILL.md), [docs/video-editor-design.md](docs/video-editor-design.md), [tools/video_editor/tests/test_foundation_phase5.py](tools/video_editor/tests/test_foundation_phase5.py), and [tests/test_video_editor_unit.py](tests/test_video_editor_unit.py) so `preflight --sync-skills` syncs `skills/` -> `$VIDEO_EDITOR_SKILLS_DIR` (or `~/.gemini/config/skills/`) and `SKILL_DRIFT` passes.
- *(Follow-up, audit Task 7)*: Untracked the ~221 persona folders from `skills/` while keeping only `skills/video-editor/` and `skills/video-editor-effects/` in git; persona skills resolve from `$VIDEO_EDITOR_SKILLS_DIR` / `~/.gemini/config/skills/` (restored on new devices from `Tkute0401/antigravity-skills-vault`).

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
4. **`tools/video_editor/assets_default/LICENSES.md`**: All `18` previously unlisted entries (`default_bold.ttf`, `luts/*.cube`, `music/*.wav`, `overlays/*.mp4`, `sfx/*`) are now documented in [LICENSES.md](tools/video_editor/assets_default/LICENSES.md).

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
| `test_mastery_upgrades.py` + `test_creative_phase5.py` + `test_repo_hygiene.py` (post `av_sync_drift` + `05_logs/` fixes) | **PASS** | **`14 passed in 74.54s`** (`0` failed, `0` skipped; `05_logs/` included in hygiene scan) |
| Full Suite (`pytest tests tools/video_editor/tests -q --tb=short`, prior to `av_sync_drift` fix) | **160 passed, 1 failed** (`716.52s`) | Sole failure was `test_mastery_upgrades.py:245`, now resolved and verified above |

### Could Not Verify
- Running `.\setup.ps1` / full `pip install` + FFmpeg download inside the fresh temp clone (skipped to avoid duplicating ~5 GB of venv/Chromium/FFmpeg caches during cleanup).

---

## 7. Remaining Items Needing Your Action / Decision

1. **Back up `ds_tutorial_studio/public/*` (`1.13 GB`, `48` files)**: Currently stored **only on local disk** (`MEDIA_MANIFEST.json` holds checksums only, no Drive link yet). Upload to Google Drive / external storage and add the folder link to [MEDIA_MANIFEST.json](ds_tutorial_studio/MEDIA_MANIFEST.json).
2. **Private-Repo Split (Phase 5 — partially resolved)**: `01_input/reference/ig/*` (`55` tracked files) and `docs/proposals/*` (`2` files) were subsequently purged from repo/history and moved locally under `<VIDEO_EDITOR_STORAGE_ROOT>/reference/ig/` and `clients/proposals/`. Still tracked: `05_logs/*` (`11` files), `05_research/*` (`45` files), and `agency_mentors_directory.md`.
3. **Remotion Commercial License**: Still unresolved; confirm commercial eligibility before using Remotion in client delivery renders.
4. **Re-clone Old Copies**: Any older clone on another machine must be **re-cloned** (never `git pull` or merge against the pre-rewrite history).
