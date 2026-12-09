# Digital Supremacy — Universal Video Editor & Agency Pipeline

Cross-machine editing, captioning, B-roll sourcing, compliance validation, effects rendering, and Instagram intake toolkit (`tools/video_editor`).

## Quick Setup (New Teammate)

### 1. Clone & Configure `.env`
```bash
git clone <YOUR_REPO_URL>
cd "Digital Supremacy"
```
Copy `.env.example` to `.env` (or ask a maintainer for the team `.env` keys over a private/encrypted channel).
- Leave `VIDEO_EDITOR_STORAGE_ROOT=` blank to automatically store `.venv`, caches, models, and project renders in `<repo>/.video_editor_storage` on Windows, macOS, or Linux.
- Never commit `.env` (it is ignored by `.gitignore`).

### 2. Install Dependencies

**Windows (PowerShell):**
```powershell
.\setup.ps1 -SkipRemotion
```
*(Omit `-SkipRemotion` if you want optional Remotion npm packages installed too.)*

**macOS / Linux:**
```bash
python3 -m venv .video_editor_storage/.venv
source .video_editor_storage/.venv/bin/activate
pip install --upgrade pip
pip install -r tools/video_editor/requirements.txt
python -m tools.video_editor.generate_assets
python -m tools.video_editor.cli preflight
```

### 3. Verify Installation
```powershell
.\.video_editor_storage\.venv\Scripts\python.exe -m tools.video_editor.cli preflight
.\.video_editor_storage\.venv\Scripts\python.exe -m pytest tools/video_editor/tests tests -v
```

## Key Workflows
- **Preflight & skill parity:** `python -m tools.video_editor.cli preflight --sync-skills`
- **Instagram intake (policy-enforced, anonymous):** `python -m tools.video_editor.cli ig post <url_or_shortcode> --purpose analysis`
- **Reference reel analysis:** `python -m tools.video_editor.cli ref-analyze <01_input/reference/ig/SHORTCODE>`
- **Effects catalog & benchmarks:** `python -m tools.video_editor.cli effects list` / `effects render-tiers`
- **Plan, storyboard gate & render:** `python -m tools.video_editor.cli plan --project <slug>` -> approve `03_blueprint/storyboard.approved` -> `render --project <slug>`
- **Plain-language revisions:** `python -m tools.video_editor.cli revise --project <slug> --notes "captions bigger"`
