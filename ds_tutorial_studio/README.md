# Digital Supremacy — Performance OS Tutorial Video Studio

Automated **Playwright** screen capture + **Remotion** tutorial renderer for all three user roles (`Employee`, `Manager`, `Admin`) in `c:\Users\Lenovo\Documents\ds`.

## Prerequisites (Already Installed on This Machine)
- Chrome Browser: `C:\Program Files\Google\Chrome\Application\chrome.exe`
- FFmpeg: `C:\Users\Lenovo\Documents\Digital Supremacy\.video_editor_storage\tools_cache\bin\ffmpeg.exe`
- App repo: `c:\Users\Lenovo\Documents\ds` (starts automatically in isolated `InMemoryDB` mode via `DATABASE_URL=" "` during capture so live Neon DB is never modified).

## Quick Commands
```powershell
cd "C:\Users\Lenovo\Documents\Digital Supremacy\ds_tutorial_studio"
npm run record          # Launches isolated ds app, logs in as each role, records scenes & transcodes MP4s
npm run studio          # Opens interactive Remotion Studio preview
npm run render:complete # Renders full multi-role master tutorial -> out/complete-tutorial.mp4
npm run render:employee # Renders Employee tutorial -> out/employee-tutorial.mp4
npm run render:manager  # Renders Manager tutorial -> out/manager-tutorial.mp4
npm run render:admin    # Renders Admin tutorial -> out/admin-tutorial.mp4
```

You can override target URL or credentials anytime via env vars:
- `DS_APP_DIR` (default `c:\Users\Lenovo\Documents\ds`)
- `DS_BASE_URL` (set to record against an already-running instance; leave unset to auto-launch isolated local server)
- `CHROME_PATH` (auto-detects Chrome / Edge)
- `FFMPEG_PATH` / `FFPROBE_PATH` (auto-detects `.video_editor_storage\tools_cache\bin`)
