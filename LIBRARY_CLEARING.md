# Global Library Clearing Guide (`LIBRARY_CLEARING.md`)

This guide explains how to manually replace UNKNOWN-license or flagged audio/music/SFX assets in `.video_editor_storage/global_library/` with properly licensed tracks and mark them cleared for `--client-delivery` renders.

**Important:** This workflow NEVER downloads music or SFX automatically from third-party websites, NEVER scrapes sites, and NEVER deletes files from `global_library/` during triage (`excluded=true` simply hides flagged items from resolvers while keeping your existing files intact).

---

## 1. Current Exclusion Policy (`LICENSE_REGISTRY.csv`)

Run:

```powershell
.video_editor_storage\.venv\Scripts\python.exe -m tools.video_editor.cli library --audit-licenses
```

Every file in `.video_editor_storage/global_library/` is scanned into `LICENSE_REGISTRY.csv` with columns:
`path,type,origin,license,safe_for_client_delivery,excluded,cleared,license_kind,source_url,proof_file`

- Files matching suspicious or unverified commercial pack/rip names (e.g. `X2Download`, `y2mate`, `Boom Library`) are automatically marked `excluded=true` and `safe_for_client_delivery=no`.
- Resolvers (`resolve_sfx_path`, `resolve_music_path`, `resolve_ambient_path`, `resolve_overlay_path`, `pull_global_asset`, `search_global_library`) skip any `excluded=true` asset automatically and prefer `cleared=true` assets whenever multiple matches exist.

---

## 2. How to Manually Clear Replacement Audio / Overlays

1. **Choose a clean source** whose public license covers client/commercial video delivery (confirm the exact terms for each client delivery):
   - **YouTube Audio Library** (`https://studio.youtube.com` -> Audio Library): filter **Attribution not required** or **Attribution required (CC BY 4.0)**. Save a PDF print/screenshot of the track's license drawer.
   - **Pixabay Music / SFX** (`https://pixabay.com/music/` or `https://pixabay.com/sound-effects/`): download manually while logged out/normally in your browser, save the **Content License** certificate/download confirmation file (`pixabay_certificate_<id>.pdf`). Confirm no third-party Content ID or standalone distribution restrictions conflict with the client use.
   - **Incompetech / Kevin MacLeod** (`https://incompetech.com/music/`): CC BY 4.0 (include exact attribution text in project credits/ledger).
   - **Freesound CC0** (`https://freesound.org/`): filter strictly by **Creative Commons 0 (CC0)** — reject `CC-BY-NC` or `Sampling+`. Save a screenshot/page save of the sound's license badge.
   - **Paid / Subscription** (Artlist, Epidemic Sound, AudioJungle, Boom Library purchased direct): download with your account receipt/clearance certificate. Keep the receipt filename in `proof_file` (never store passwords or payment details).

2. **Place the clean audio/overlay file** in `.video_editor_storage/global_library/music/` (or `sfx/` or `overlays/`).
   - Store your receipt/screenshot/license PDF in `.video_editor_storage/global_library/proofs/` (or `licenses/`).

3. **Mark the asset cleared via CLI**:

```powershell
.video_editor_storage\.venv\Scripts\python.exe -m tools.video_editor.cli library `
  --clear "music/clean_dark_pulse.wav" `
  --license-kind "cc0" `
  --source-url "https://freesound.org/people/example/sounds/12345/" `
  --proof "proofs/freesound_12345_cc0.png"
```

This updates `LICENSE_REGISTRY.csv` with `cleared=true`, `excluded=false`, `safe_for_client_delivery=yes`, `license_kind`, `source_url`, and `proof_file`. Re-running `library --audit-licenses` preserves cleared rows.

---

## 3. Enforcing Clean Licenses on Client Delivery Renders

- **Standard draft render (`cli render --project <slug>`):** logs `[WARN] ASSET_LICENSE_RISK` and writes `04_output/ASSET_RISK.md` if an uncleared/`UNKNOWN` asset is used.
- **Client delivery render (`cli render --project <slug> --client-delivery`):** hard-blocks the render before FFmpeg starts if ANY used asset (B-roll, music, SFX, ambient, or overlay) has `UNKNOWN` license, `excluded=true`, or `safe_for_client_delivery != yes`.
