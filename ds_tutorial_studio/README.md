# Digital Supremacy — Performance OS Tutorial Video Studio

Automated **Playwright** screen capture + **Remotion** tutorial renderer for all three user roles (`Employee`, `Manager`, `Admin`) in `../ds` (`DS_APP_DIR`).

## Prerequisites
- Chrome or Edge Browser (auto-detected, or override via `CHROME_PATH`)
- FFmpeg: `$VIDEO_EDITOR_STORAGE_ROOT/tools_cache/bin` (defaults to `../.video_editor_storage/tools_cache/bin`)
- App repo: `../ds` (`DS_APP_DIR`, starts automatically in isolated `InMemoryDB` mode via `DATABASE_URL=" "` during capture so live Neon DB is never modified).

## Quick Commands
```powershell
cd ds_tutorial_studio
npm run record          # Launches isolated ds app, logs in as each role, records scenes & transcodes MP4s
npm run studio          # Opens interactive Remotion Studio preview
npm run render:complete # Renders full multi-role master tutorial -> out/complete-tutorial.mp4
npm run render:employee # Renders Employee tutorial -> out/employee-tutorial.mp4
npm run render:manager  # Renders Manager tutorial -> out/manager-tutorial.mp4
npm run render:admin    # Renders Admin tutorial -> out/admin-tutorial.mp4
```

You can override target URL or credentials anytime via env vars:
- `DS_APP_DIR` (default `../ds`)
- `VIDEO_EDITOR_STORAGE_ROOT` (default `../.video_editor_storage`)
- `DS_BASE_URL` (set to record against an already-running instance; leave unset to auto-launch isolated local server)
- `CHROME_PATH` (auto-detects Chrome / Edge)
- `FFMPEG_PATH` / `FFPROBE_PATH` (auto-detects `.video_editor_storage\tools_cache\bin`)
