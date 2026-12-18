# Digital Supremacy — Universal Video Editor & Agency Pipeline

Cross-machine editing, captioning, B-roll sourcing, compliance validation, effects rendering, and Instagram intake toolkit (`tools/video_editor`).

---

## Prerequisites

- **Git** installed
- **Python 3.12+** (with `pip` and `venv`)
- **FFmpeg & FFprobe** on `PATH` (or placed under `<storage_root>/tools_cache/bin/` or `tools/bin/`; on Windows: `winget install Gyan.FFmpeg`)
- **At least 5 GB free disk space** (`15 GB` only if installing optional `--with-voxcpm`)
- *(Optional)* **Node.js 22+** only if rendering Remotion cards (skip with `-SkipRemotion` to use the faster native FFmpeg/PIL pipeline)

---

## Step 1 — Clone the Repository

```bash
git clone https://github.com/Tkute0401/Editor.git
cd Editor
```

---

## Step 2 — Configure `.env` (Never Commit Secrets)

1. Copy `.env.example` to `.env` in the repo root (or paste the `.env` shared privately by a teammate):
   ```powershell
   # Windows PowerShell
   Copy-Item .env.example .env
   ```
   ```bash
   # macOS / Linux
   cp .env.example .env
   ```
2. Open `.env`:
   - Leave `VIDEO_EDITOR_STORAGE_ROOT=` **blank** so caches, `.venv`, models, and project renders store automatically inside `<repo>/.video_editor_storage` on any Windows, macOS, or Linux machine (or set a custom drive path if `C:` is low on space).
   - Add your API keys (`GEMINI_API_KEY`, `GEMINI_API_KEYS`, `GROQ_API_KEYS`, `OPENROUTER_API_KEY`, `CLOUDFLARE_ACCOUNT_ID`, `CLOUDFLARE_API_TOKEN`, `GIPHY_API_KEY`, `UNSPLASH_ACCESS_KEY`, `UNSPLASH_SECRET_KEY`, `COVERR_API_KEY`, `IMGFLIP_API_KEY`, etc.).
   - Keep `HF_HUB_DISABLE_SYMLINKS=1` on Windows to avoid HuggingFace symlink permission errors.
   - **Never stage or commit `.env`** (blocked automatically by `.gitignore`).

---

## Step 3 — Install Dependencies

### Windows (PowerShell)
```powershell
.\setup.ps1 -SkipRemotion
```
*(Omit `-SkipRemotion` if you also want optional Remotion npm packages installed inside `tools/video_editor/motion_remotion`.)*

If PowerShell blocks script execution, run once:
```powershell
Set-ExecutionPolicy -Scope Process -ExecutionPolicy Bypass
.\setup.ps1 -SkipRemotion
```

### macOS / Linux
```bash
python3 -m venv .video_editor_storage/.venv
source .video_editor_storage/.venv/bin/activate
pip install --upgrade pip
pip install -r tools/video_editor/requirements.txt
python -m tools.video_editor.generate_assets
python -m tools.video_editor.cli preflight
```

---

## Step 4 — Verify Installation

```powershell
# 1. Check disk, FFmpeg, Whisper, and skill parity
.\.video_editor_storage\.venv\Scripts\python.exe -m tools.video_editor.cli preflight

# 2. Check free-tier LLM/STT router connectivity
.\.video_editor_storage\.venv\Scripts\python.exe -m tools.video_editor.cli llm

# 3. Run the 10-second synthetic end-to-end smoke render
.\.video_editor_storage\.venv\Scripts\python.exe -m tools.video_editor.cli smoke

# 4. Run targeted verification (~45s) or the full test suite
.\.video_editor_storage\.venv\Scripts\python.exe -m pytest tools/video_editor/tests/test_foundation_phase0.py tools/video_editor/tests/test_intake_phase1.py -v
.\.video_editor_storage\.venv\Scripts\python.exe -m pytest tools/video_editor/tests tests -v
```

*(On macOS/Linux with the venv activated, replace `.\.video_editor_storage\.venv\Scripts\python.exe` with `python`.)*

---

## Step 5 — Run a Video Edit End-to-End

Set a convenience variable in PowerShell:
```powershell
$py = ".\.video_editor_storage\.venv\Scripts\python.exe"
```

1. **Ingest raw clips (local folder or Drive):**
   ```powershell
   & $py -m tools.video_editor.cli ingest --project my-reel --raw-dir "C:\path\to\raw_clips"
   ```
   *(Optional B-roll or reference reel: `--broll-dir "C:\path\to\broll"` `--ref-url "https://www.instagram.com/reel/SHORTCODE/"`)*

2. **Analyze footage & generate word-level transcript:**
   ```powershell
   & $py -m tools.video_editor.cli analyze --project my-reel --language hi --cleanup-hinglish
   ```

3. **Scaffold blueprint & run pacing/density check:**
   ```powershell
   & $py -m tools.video_editor.cli plan --project my-reel --write --review
   ```
   Review `.video_editor_storage/projects/my-reel/03_blueprint/storyboard.md`. Approve the storyboard gate before rendering:
   ```powershell
   & $py -m tools.video_editor.cli approve-storyboard --project my-reel
   ```
   *(Pass `--skip-storyboard-gate` on `render` during early drafts if needed; blocked under `--client-delivery`.)*

4. **Render preview or client-delivery MP4:**
   ```powershell
   # Fast low-res draft preview (540x960 @ 15fps):
   & $py -m tools.video_editor.cli render --project my-reel --fast-preview

   # Full 1080x1920 client render (blocks UNKNOWN/unverified licenses):
   & $py -m tools.video_editor.cli render --project my-reel --client-delivery
   ```

5. **Run scripted QA + AI vision reviewers:**
   ```powershell
   & $py -m tools.video_editor.cli review --project my-reel
   # Offline scripted checks only:
   & $py -m tools.video_editor.cli review --project my-reel --local-only
   ```

6. **Revise using plain English (updates blueprint, re-renders affected segments, logs lessons):**
   ```powershell
   & $py -m tools.video_editor.cli revise --project my-reel --notes "make captions slightly bigger and tighten pause after hook"
   ```

---

## Step 6 — Other Built-In Workflows

- **Effects catalog, CPU cutout benchmark & test renders (`Tier A / B / C`):**
  ```powershell
  & $py -m tools.video_editor.cli effects list
  & $py -m tools.video_editor.cli effects benchmark
  & $py -m tools.video_editor.cli effects render --name apple_toggles
  ```
- **Reference reel teardown (anonymous public Instagram post + structured analysis):**
  ```powershell
  & $py -m tools.video_editor.cli ig post "https://www.instagram.com/reel/SHORTCODE/" --purpose analysis
  & $py -m tools.video_editor.cli ref-analyze --folder ".video_editor_storage/reference/ig/SHORTCODE"
  ```
- **Client footage library & brand voice extraction:**
  ```powershell
  & $py -m tools.video_editor.cli ig import-existing "C:\path\to\ig_downloads" --client myclient --owner client
  & $py -m tools.video_editor.cli client index --client myclient
  & $py -m tools.video_editor.cli client voice --client myclient
  ```
  *(Client clips warn in render summaries while `rights_confirmed: false`; set `rights_confirmed: true` in `clients/<slug>/RIGHTS.md` once cleared.)*

---

## Step 7 — Team Collaboration Workflow (Git)

1. **Pull latest changes & create a feature branch before editing:**
   ```powershell
   git checkout main
   git pull origin main
   git checkout -b feature/<short-description>
   ```
2. **Keep heavy footage and project renders inside `.video_editor_storage/projects/`** (gitignored cleanly).
3. **Sync skills if editing `skills/video-editor/SKILL.md` or `skills/video-editor-effects/SKILL.md`:**
   ```powershell
   & $py -m tools.video_editor.cli preflight --sync-skills
   ```
   *(Only `skills/video-editor/` and `skills/video-editor-effects/` are tracked in this repo. Persona skills resolve from `$VIDEO_EDITOR_SKILLS_DIR` or `~/.gemini/config/skills/`; on a new device, restore them from the private `Tkute0401/antigravity-skills-vault` repo. Note: The council gate attests that the review process was followed; anyone with local file access can write or edit the JSON files by hand.)*
4. **Verify tests & status before committing/pushing:**
   ```powershell
   & $py -m pytest tools/video_editor/tests/test_foundation_phase0.py tools/video_editor/tests/test_intake_phase1.py -v
   git status
   git add <files>
   git commit -m "Describe your change"
   git push -u origin feature/<short-description>
   ```
