# Default Bundled Assets & Licenses (`tools/video_editor/assets_default/`)

All starter assets bundled in or generated into `tools/video_editor/assets_default/` strictly follow commercial-safe open licenses:

| Asset Folder | Contents & Origin | License | Commercial Use |
| :--- | :--- | :--- | :--- |
| `sfx/` | Procedurally synthesized editorial SFX hits (`whoosh.wav`, `riser.wav`, `pop.wav`, `bass_drop.wav`) generated cleanly via local Python/FFmpeg DSP math (`generate_assets.py`) | **CC0 / Public Domain** (Original local synthesis) | Yes — unrestricted |
| `music/` | Procedurally synthesized subtle ambient underscore pulse (`ambient_bed.wav`) generated via local Python DSP (`generate_assets.py`) | **CC0 / Public Domain** (Original local synthesis) | Yes — unrestricted |
| `fonts/` | Uses verified Windows/open fonts copied locally into project render dirs or user-supplied `.ttf`/`.otf` fonts inside `brand_kit/fonts/` | System / **SIL OFL 1.1** (user-supplied fonts retain their respective licenses) | Verify client font license for bespoke brand kits |

> Note: External watermark-free B-roll fetched via `stock_finder.py` is sourced exclusively from official `Pexels` and `Pixabay` APIs under Pexels License / Pixabay Content License (no attribution required, zero watermark scraping). Reference Reels in `00_reference/` are strictly quarantined and never included in exported renders.
