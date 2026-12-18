# Design Specification: `video-editor` Multi-Agent Production System

**Status:** Rev 5 — Revised Post Arbiter Audit (`multi-agent-brainstorming` Phase 3 Final Verification)  
**Verified Host Baseline:** Windows | Python `3.12.7` | Node `v24.11.0` | `8` logical CPU cores | `nvidia-smi` absent (CPU-only fallback active) | **`C:\` currently ~`1.87 GB` free**  
**Canonical Skill Source & Sync:**  
- **Single Source of Truth (Markdown Only):** `skills/video-editor/SKILL.md` and `skills/video-editor-effects/SKILL.md` (the only skill folders tracked in this repo)  
- **Copy-Synced External Mirror (`HF_HUB_DISABLE_SYMLINKS=1`, SHA-256 parity + `--sync-skills`):** `$VIDEO_EDITOR_SKILLS_DIR` (defaults to `~/.gemini/config/skills/`) synced from canonical `skills/`. Persona `SKILL.md` files resolve from `$VIDEO_EDITOR_SKILLS_DIR` / `~/.gemini/config/skills/` (restored on new devices from `Tkute0401/antigravity-skills-vault`).  
- **Lightweight Source Scripts & Assets (Inside Repo):** `tools/video_editor/` (tiny source code, `requirements.txt`, optional `requirements-tts.txt`, `package-lock.json`, and `assets_default/` + `LICENSES.md`)  
- **Heavy Runtime & Project Storage (`VIDEO_EDITOR_STORAGE_ROOT`):** External/selected drive storing `.venv/`, `tools_cache/bin/` (portable `ffmpeg`/`ffprobe`), `hf_cache/` (`HF_HOME`), Chromium/Remotion browser cache, `temp/`, and `projects/<slug>/`

---

## 1. Understanding Summary & Phased Rollout

- **What Is Being Built:** A dual-saved `video-editor` skill paired with a modular local Python (`3.12`) + `FFmpeg` + `faster-whisper` + selective `Remotion` (`Node v24.11`) + optional lazily installed `OpenBMB/VoxCPM` pipeline.
- **Why It Exists:** Lets a human video editor submit a brief, idea, or reference Reel/Short URL alongside raw footage and public Google Drive links (`Anyone with link`) or local folders—convenes a bounded creative mentor pod (`Dept 6/7/8`) to inspect all raw & B-roll contact sheets, fills missing visual gaps with optional watermark-free stock (`Pexels`/`Pixabay`), and renders a ready-to-post `.mp4`.
- **Phased Target Formats (`UX-06` Guarded Intake):**
  - **Phase A (v1 Core Ship):** **Format 1 (`9:16` Reels/Shorts/UGC Ads)** + **Format 2 (`16:9` Talking-Head/YouTube)**.
  - **Phase B (v1.1 Extension):** **Format 3 (`16:9 → 9:16` Multi-Speaker Podcast Repurposing)** + **Format 4 (Faceless `Remotion`-Primary Script Explainers)**. If an editor submits a Phase B brief in v1, intake upfront explains Phase A limits cleanly and asks whether to proceed with a Format 1/2 single-subject approximation or defer until Phase B.
- **Explicit Non-Goals:** Zero paid cloud rendering APIs, zero proprietary NLE headless plugins, zero scraping of watermarked stock previews, zero unauthorized voice cloning, and zero eager full-corpus transcoding.

---

## 2. Operator Experience & First-Run Onboarding Contract (`UX-01`–`UX-12`)

- **Pre-Install Disk Gate & Storage-Root Bootstrap (`UX-01`, `UX-07`, `CG-01`):** `setup.ps1` / `preflight.py --setup` scans all mounted Windows drives (`C:\`, `D:\`, etc.) **before** downloading or installing `.venv`, `node_modules`/Chromium, portable `FFmpeg`, or model weights:
  - If **no mounted drive** has `>=5 GB` free (base Phase A) — or `>=15 GB` free if optional `VoxCPM` is requested — setup aborts immediately before writing anything and tells the operator plainly how much space to free or to attach/mount a drive (`D:\`/`E:\`).
  - Once a valid drive is selected as `VIDEO_EDITOR_STORAGE_ROOT`, `.env` is generated cleanly from `.env.example` routing **ALL heavy artifacts** (`hf_cache`, `.venv` / pip cache, Remotion/Chromium browser cache, static `ffmpeg`/`ffprobe` binaries, `TEMP` scratch, and `projects/<slug>/`) off `C:\` onto `VIDEO_EDITOR_STORAGE_ROOT`. `HF_HOME` derives automatically if unset, and `HF_HUB_DISABLE_SYMLINKS=1` is auto-exported inside every Python entrypoint.
  - Heavy `OpenBMB/VoxCPM` + PyTorch dependencies (`requirements-tts.txt`) install **lazily and optionally** *only* when an operator confirms local VO generation and passes the `>=15 GB` drive check—keeping base Phase A lean.
- **First-Class Local + Public URL Inputs (`UX-05`, `UX-06`):** Invoked via chat (`/video-editor` brief) or CLI (`python -m tools.video_editor.cli ingest|analyze|plan|render --project <slug> --format format_1_shorts|format_2_youtube ...`). Local folders work identically to public Drive URLs; Instagram/TikTok `yt-dlp` `429`/login blocks prompt plain-English recovery (*"Drop reference .mp4 into `projects/<slug>/00_reference/` or continue using text brief only"*).
- **Original Filename Traceability (`UX-08`):** Short internal ASCII IDs (`raw_001.mp4`, `broll_004.mp4`) protect `FFmpeg`/`libass`, while **all** human previews, contact sheets, and errors display `raw_001.mp4 (orig: Hook_Take2.mp4)` via `manifest.json`.
- **Optional Stock Keys (`UX-11`):** `PEXELS_API_KEY` / `PIXABAY_API_KEY` in `.env` are strictly optional; if unset, `preflight.py` prints an informational notice and tells Stage 2 council to plan exclusively from Drive/local B-roll + motion cards.
- **Explicit Preview & Fast `--rerender-from-blueprint` Loop (`UX-02`):** Outputs `03_blueprint/edit_summary.md` + optional low-res preview before/alongside initial render; **`--rerender-from-blueprint`** (short alias: **`--tweak`**) applies caption styling, B-roll swaps, or volume edits in seconds without re-running Whisper or the 4-mentor council.
- **Plain-English Errors, Progress & Cleanup (`UX-04`, `UX-09`, `UX-10`, `UX-12`):** Clear `[Stage X/4]` banners + upfront CPU ETA notice; catches known failures (`--sync-skills`, `<5/15 GB` disk, missing filter, Remotion unavailable with upfront `[Y/n]` prompt, CPU timeout) with 1-line recovery commands while saving tracebacks to `logs/run.log`. `cleanup --keep-final` removes normalized clips and `%TEMP%` / scratch dirs while preserving `manifest.json`, `edit_blueprint.json`, `captions.ass`, and `04_output/final_ready.mp4` (`--purge-models` clears `hf_cache` separately).

---

## 3. Hard Non-Functional Constraints, Atomicity & Security Guardrails (`OBJ-11`, `CG-01`–`CG-13`)

- **Content-Hashed Caching & Atomic Staging (`OBJ-11`, `CG-05`, `CG-09`):**
  - `02_index/cache_key.json` hashes `{brief, target_format, source_file_sha256s}` so changing footage, Drive inputs, brief, or format automatically invalidates stale transcripts, contact sheets, and `edit_blueprint.json` cleanly without silent stale cache reuse.
  - Every network download, `.wav`, subclip, `.ass`, and `.mp4` writes strictly to `<target>.tmp` and promotes atomically via `os.replace()`, preventing partial corrupt files from matching `cache_key.json`.
  - All `FFmpeg`, `gdown`, `yt-dlp`, `Remotion`, and `VoxCPM` subprocesses enforce explicit wall-clock timeouts and terminate full Windows process trees (`taskkill /T /F`) cleanly on timeout/interrupt (`EBUSY`/`EPERM` prevention).
- **Lazy Subclip Normalization & CPU Sequential Bounds (`CG-02`, `CG-03`, `UX-03`):**
  - Stage 1 performs `ffprobe` + lightweight `1280px` JPEG contact sheets **without transcoding full raw/Drive corpora**. Only selected `edit_blueprint.json` `in/out` intervals normalize (`<=1080p`, CFR `30/60`, SDR `bt709`) in Stage 3.
  - On CPU-only hosts, `faster-whisper` locks to `small/base` (`int8`, `cpu_threads<=4`), stages execute strictly sequentially, and the **1-time VO prompt** (*"No spoken speech found: supply `.wav/.mp3` now or generate locally with VoxCPM?"*) checks brief length **before** Stage 2 council (`<=800` chars/pass on CPU, `<=2,400` chars max across chunked sentences with `300s/pass` timeout and upfront confirmation; strictly neutral default voice, zero reference cloning).
- **Bounded Council (`OBJ-01`, `CG-10`):** `<=4` mentors per project (`Lead Editor` tie-breaker); transcript chunks `<=15m`; `<=2` Pydantic blueprint repair retries.
- **FFmpeg Contract & Security Hygiene (`CG-04`, `CG-06`–`CG-09`, `CG-12`):**
  - `preflight.py` checks `ass`, `libvpx-vp9`, `zscale`/`tonemap` (`colorspace` fallback), `ebur128`, `libx264`. `render_ffmpeg.py` executes `-filter_complex_script` from `projects/<slug>/` `cwd` using relative forward-slash paths, `-c:v libvpx-vp9` alpha overlays (`<=15s`), and `-protocol_whitelist file,pipe`.
  - `ingest.py` validates `https://` + allowlist domains (`drive.google.com`, `docs.google.com`, `youtube.com`, `youtu.be`, `instagram.com`, `tiktok.com`, `pexels.com`, `pixabay.com`) with `--` arg separation and byte/timeout caps; `.ass` strings are escaped; untrusted transcripts/metadata wrap inside `<UNTRUSTED_MEDIA_DATA>`; `.env` keys never log to manifests; `00_reference/` files are strictly banned in both Pydantic validation and `render_ffmpeg.py`; `assets_default/` carries `LICENSES.md`.

---

## 4. Complete Decision Log (`Brainstorming` + `Multi-Agent Review`)

| # | Decision | Alternatives Considered | Objections Addressed | Final Resolution & Rationale |
| :---: | :--- | :--- | :--- | :--- |
| 1 | `skills/video-editor/` MD-only truth + copy-sync + `<=4`-mentor Council | Unbounded 14-agent quorum; triple unverified copies | `OBJ-01`, `OBJ-13`, `CG-10`–`12` | Accepted: `assets_default/` in `tools/video_editor/`; `preflight.py` verifies parity (`--sync-skills`); `<=4` mentors + `<=2` Pydantic retries |
| 2 | Phased Formats (`Phase A: 1 & 2` → `Phase B: 3 & 4`) with upfront intake check | Simultaneous 4-format v1 launch | `OBJ-02`, `OBJ-06`, `UX-06` | Accepted: Prevents v1 filter/tracking overreach; Phase B requests get clear upfront choice at intake |
| 3 | Pre-install Disk Gate (`>=5 GB` / `>=15 GB`) + `setup.ps1` routing ALL heavy artifacts to `VIDEO_EDITOR_STORAGE_ROOT` + lazy `VoxCPM` | Installing heavy `.venv`/Chromium/`tools/bin/` onto full `C:\` (`1.87 GB` free) | `OBJ-05`, `CG-01`, `CG-04`, `CG-08`, `UX-01`, `UX-07` | Accepted: Aborts cleanly if no drive clears disk gate; keeps `C:\` repo `<20 MB`; auto-sets `HF_HOME` & `HF_HUB_DISABLE_SYMLINKS=1`; verifies FFmpeg/Node24 |
| 4 | Public Drive + `yt-dlp` + First-Class Local Paths (`00_reference/` banned; ASCII IDs + orig names in UI) | URL-only ingestion; opaque `raw_001` logs | `OBJ-04`, `OBJ-14`, `CG-06`, `CG-07`, `UX-05`, `UX-08` | Accepted: ASCII IDs protect `libass`/`MAX_PATH`; UI displays `<id> (orig: name)`; blocked links offer local drop; `00_reference/` render-blocked |
| 5 | Embedded-speech detection → upfront 1-time VO prompt → lazy `VoxCPM` (`<=800`-char CPU chunk budget, non-cloning) | Unbounded CPU TTS; late mid-run failure | `OBJ-10`, `CG-02`, `CG-07`, `UX-03` | Accepted: Validates VO length before Stage 2 council; splits chunks safely or takes recorded audio; strictly neutral voice |
| 6 | Lazy subclip normalization (`<=1080p`), `libvpx-vp9` alpha (`[Y/n]` fallback notice), `time_remap()` `.ass` + `--rerender-from-blueprint` (`--tweak`) | Eager 100% transcoding; silent Remotion downgrade | `OBJ-03`, `OBJ-07`, `OBJ-08`, `CG-03`, `CG-09`, `UX-02`, `UX-04` | Accepted: Saves 80%+ disk/CPU; upfront fallback transparency; fast blueprint re-renders without re-transcribing |
| 7 | Content-hashed `cache_key.json` + atomic `.tmp` promotion + `taskkill /T /F` timeouts + `cleanup --keep-final` / `--purge-models` | Unhashed stale cache reuse; partial downloads corrupting IDs | **`OBJ-11`**, **`CG-05`**, `CG-13`, `UX-12` | Accepted: Re-hashes inputs to auto-invalidate stale artifacts; atomic `.tmp -> os.replace()`; clean Windows process-tree teardown; safe cleanup flags |
| 8 | Optional `.env` watermark-free stock fallback (`Pexels`/`Pixabay`) + Remotion/FFmpeg cards | Mandatory paid keys; silent quota crash | `OBJ-12`, `CG-12`, `UX-11` | Accepted: Graceful optional stock expansion; council plans strictly from Drive/local/cards when disabled |
| 9 | Fast unit `pytest` + `@pytest.mark.slow` Golden HDR/VFR test + plain-English errors + ETA banners | Heavy renders in every `pytest`; cryptic tracebacks | `OBJ-09`, `CG-12`, `UX-09`, `UX-10` | Accepted: Fast unit checks + full E2E `-14 LUFS`/`0.04s` sync check + clear `[Stage X/4]` progress & recovery guidance |

---

## 5. Final Verification Suite

1. **Fast Unit Suite (`pytest -m "not slow"`):** Blueprint Pydantic validation (including `00_reference/` rejection & `<=2` repair bounds), `time_remap()` subtitle sync, ASCII slug mapping, relative path escaping, `--rerender-from-blueprint` flag alias check, and `cache_key.json` invalidation.
2. **Preflight Smoke Checks (`preflight.py`):** Pre-install free-disk gate (`>=5 GB`/`15 GB`), `VIDEO_EDITOR_STORAGE_ROOT` path resolution, FFmpeg filter/encoder probe, CPU/CUDA Whisper tier lock, Node `v24.11` 1-frame Remotion Chromium test, and 3-way `SKILL.md` parity.
3. **Slow Golden E2E (`pytest -m slow`):** Synthetic VFR + HDR/SDR mixed clips → full blueprint → selective subclip normalize → Remotion `libvpx-vp9` overlay → FFmpeg render asserting exit `0`, CFR/`bt709`, A/V drift `<= 0.04s`, `-14 LUFS ±1.5`, `<= -1.0 dBTP`, plus `--rerender-from-blueprint` speed check and multi-beat visual contact-sheet review (`read_file`).
