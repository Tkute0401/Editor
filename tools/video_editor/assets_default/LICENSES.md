# Default Bundled Assets & Licenses (`tools/video_editor/assets_default/`)

All starter assets bundled in or generated into `tools/video_editor/assets_default/` strictly follow commercial-safe open licenses:

| Asset Folder | Contents & Origin | License | Commercial Use |
| :--- | :--- | :--- | :--- |
| `sfx/` | Procedurally synthesized editorial SFX hits (`whoosh.wav`, `riser.wav`, `pop.wav`, `bass_drop.wav`, `sub_hit.wav`, `paper_flip.wav`, `shutter.wav`, `ui_click.wav`, `tape_stop.wav`, `glitch_zap.wav`, `swoosh_deep.wav`, `tension_swell.wav`, `.organic_v2` marker) generated cleanly via local Python/FFmpeg DSP math (`generate_assets.py`) | **CC0 / Public Domain** (Original local synthesis) | Yes — unrestricted |
| `music/` | Procedurally synthesized ambient underscore beds (`ambient_bed.wav`, `cinematic_tension_bed.wav`, `tech_pulse_bed.wav`) generated via local Python DSP (`generate_assets.py`) | **CC0 / Public Domain** (Original local synthesis) | Yes — unrestricted |
| `overlays/` | Procedurally generated optical overlays (`light_leak_warm.mp4`, `light_leak_warm_16x9.mp4`, `film_grain_subtle.mp4`, `film_grain_subtle_16x9.mp4`) rendered via local FFmpeg/PIL (`generate_assets.py`; `film_grain_subtle*.mp4` gitignored & regenerated at setup) | **CC0 / Public Domain** (Original local render) | Yes — unrestricted |
| `luts/` | Procedural 3D color LUTs (`cinema_cool.cube`, `cinema_warm.cube`) generated for local FFmpeg `lut3d` color grading | **CC0 / Public Domain** (Original local LUT math) | Yes — unrestricted |
| `fonts/` | `default_bold.ttf` (copied from host system fallback or replaced by user-supplied `.ttf`/`.otf` in `brand_kit/fonts/` / `.video_editor_storage/fonts/`) | System fallback / **SIL OFL 1.1** (use SIL OFL fonts for commercial delivery) | Verify client/host font license for commercial delivery |

> Note: External watermark-free B-roll fetched via `stock_finder.py` is sourced exclusively from official `Pexels` and `Pixabay` APIs under Pexels License / Pixabay Content License (no attribution required, zero watermark scraping). Reference Reels in `00_reference/` are strictly quarantined and never included in exported renders.
