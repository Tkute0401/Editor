# `tools/video_editor` End-to-End Audit, Viral Research, Asset Libraries & Prioritized Implementation Plan

> **Approval Gate Status:** **PLAN ONLY — NO `tools/video_editor/` CODE MODIFIED.** Ready for user review and approval prior to implementation.
> **Baseline Test Run (Read-Only):** `106 passed, 1 failed` in `412.44s` (`tools/video_editor/tests/test_effects_workflow_cta.py:82` — `test_phase4_tier_a_b_c_effects_benchmark_and_contact_sheets` failed with `AssertionError: assert 14 == 11` because `effects/catalog.json` Tier A currently defines 14 effects while the test expects 11).

---

## Executive Summary

1. **R1 — Live Research & Verified Asset Libraries:** Completed live web research across 2025/2026 short-form (`Shorts/Reels/TikTok`) and long-form (`YouTube/Podcast`) editing trends alongside 7 external asset categories (**Music, Sound Effects, Overlays/LUTs, GIFs/Memes, Stock Videos, B-Rolls, All-in-One Packs**). Every recommended URL was live-verified via HTTP checks (`200 OK` or verified live auth API endpoints `400/401`), yielding **38 live libraries**: **29 verified copyright-free / commercial-safe sources** for Long-Form YouTube/Podcasts and **9 additional unrestricted meme/reaction/sample sources** allowed strictly for Short-Form. Dead/timed-out sources discovered during verification (`vashivisuals.com/free-film-grain-light-leaks/` `404`, `grainzilla.com` disconnect, `freshluts.com` timeout, `yahia-mostafa/G-MIC-Film-Luts-Collection` `404`) were excluded, and `BBC Sound Effects Archive` (RemArc Non-Commercial) is explicitly quarantined from monetized Long-Form.
2. **R2 — Universal Resources & Google Drive Registry:**
   - **`.video_editor_storage/global_library/drive_sources.json`** now contains **all 34/34 unique Drive URLs** (`1` primary Universal Resources folder + `33` additional user-provided links, preserving all `28` original `files` and `5` original `folders` with zero omissions). The previously missing 33rd link (`https://drive.google.com/open?id=17YkWyUqI65JL7GeHbSvG_aqt6hkei4uV&usp=drive_copy`) was probed live (`HTTP 200`, resolves to `.DS_Store`) and recorded cleanly under `files` with `bucket: "metadata_skip"` and `local_rel: null` so `global_library.py` never crashes or mistakes it for media. The primary `Universal Resources` folder (`1hRPVbFSnMZCZP-z-0xTSnV-TYITWkL16`) was probed at `872` remote items (`867` files already present locally in `universal_resources/_incoming`).
   - **Local Universal Resources External Catalogs Saved:** 4 synchronized files created in `.video_editor_storage/global_library/universal_resources/external_libraries/`:
     - `DISCOVERED_ASSET_LIBRARIES.json`
     - `DISCOVERED_ASSET_LIBRARIES.md`
     - `LONGFORM_COPYRIGHT_FREE_LIBRARIES.json`
     - `SHORTFORM_UNRESTRICTED_LIBRARIES.json`
   - **Google Drive Upload Sync Status:** **`BLOCKED_NEEDS_USER_OAUTH`**. No local Google Drive CLI (`rclone`/`gdrive`) or Drive Desktop mount exists, and Composio `googledrive` currently has `active_connections: 0` (OAuth connection `redirect_url` generated via `COMPOSIO_MANAGE_CONNECTIONS`: `[Connect googledrive](https://connect.composio.dev/link/lk_5oumEV5hphcG)` — note 10-minute expiry; a fresh auth link can be generated immediately when ready to upload).
3. **R3 — Critical Pipeline Architecture Findings (`tools/video_editor/`):**
   - **Disconnected Effects Engine:** `planner.py:648` populates `blueprint.effects` and `workflow_gates.py` validates up to 8 catalog effects, **but `render_ffmpeg.py` never references or renders `blueprint.effects`** — catalog Tier A/B/C effects are effectively orphaned during final timeline assembly!
   - **Short-Form Hardcoding & Single-Project Leaks:** Long-form formats (`format_2_youtube` vs CLI error `"format_2_longform"`, unimplemented `format_3_podcast` / `format_4_faceless`), `45s–90s` audio/motion/QA caps (`media_analyzer.py:105`, `audio_analysis.py:22`, `motion_analyzer.py:264,319`, `review.py:392`), portrait-only hardcoded `y0`/`SAFE_X` coords (`effects_engine.py:224-334`, `graphics_broll.py:40-43`), half-res `540x960` procedural overlays (`generate_assets.py:341-381`), hardcoded legacy project fallback `"codehub-reel-v5"` (`ig_style.py:195-287`, `planner.py:217-236`), Reel-specific OCR heuristics (`"claudedid"`, `"112k"`, `ref_analysis.py:277-291`), and trading-biased templates (`visual_treatments.json`, `transcribe.py:57-68`) block general creator/agency versatility.
   - **Offline Trend Research & Audio/Music Sourcing Gap:** `trend_research.py:97-287` executes zero live web search (hardcodes 4 hook templates and 3 audio strings). `broll_sources.json` omits `freesound`, `tenor`, and all music/overlay/SFX libraries despite `Jamendo`/`Mixkit` existing in `config.py` `ALLOWED_DOWNLOAD_DOMAINS`.
   - **Manual Blueprint Bottleneck & Partial Vision QA:** `build_beat_treatment_plan` (`planner.py:1211-1461`) writes `BROLL_SHORTLIST.md` without auto-hydrating `edit_blueprint.json`, `review.py:1700-1835` inspects only `frame_records[:2]` out of 10–16 frames, and `render_ffmpeg.py` uses single-pass `loudnorm` instead of 2-pass EBU R128.

---

## Part 1 (R1): Live Viral Trends & Editing Styles Synthesis

Grounded in live 2025/2026 web research plus Digital Supremacy creative frameworks (`jenny-hoyos`, `hayden-hillier-smith`, `ben-marriott`, `george-blackman`, `peter-mckinnon`, `rachel-karten`, `gary-simon`):

### 1.1 Short-Form Trends (`format_1_shorts`: Reels, YouTube Shorts, TikTok)
- **1-Second In-Media-Res Collision (`jenny-hoyos`):** Dead intros and housekeeping greetings kill retention. Frame 1 must combine kinetic motion/visual contrast, crisp 2–4 word hook text (`y` inside 9:16 safe lane), and a spoken curiosity gap or tactile constraint (`$1 vs $1,000`, `But / Therefore` turns).
- **2–4 Second Visual Reset Loop without "Editing Confetti" (`hayden-hillier-smith`):** Aggressive silence subtraction (cut breaths/stumbles cleanly without robotic clipping) paired with alternating pattern interrupts every 2–3s: micro punch-ins, split-screen cards, simulated UI/notification toasts (`glass_toast`, `terminal_toast`), literalized B-roll/meme flashes, and 1-frame snap endings that drive `>100%` replay loops.
- **Kinetic Typography + Contrast Restraint (`gary-simon`, `captions.py`):** Word-by-word active-word highlighting in high-contrast pills or clean drop-shadowed sans fonts (`WCAG >= 4.5:1`), strict face/mic lane collision avoidance, and zero simultaneous competing popups (`<= 2` active graphic focal zones).
- **Tactile Analog + Vector Motion Hybrid (`ben-marriott`):** Replace sterile linear slides with speed-graph easing (fast launch + cushioned settle + subtle overshoot), 12fps tactile grain/light-leak/paper overlays (`Screen`/`Add` blend modes), and object-wipe / match-cut transitions instead of overused generic whip pans.
- **Heightened Foley & Stem Choreography (`hayden-hillier-smith`):** Micro-SFX punctuation (`-24dB to -12dB` cloth/UI clicks, crisp risers, abrupt `0.3–0.5s` music dropouts right before punchlines/verdicts).

### 1.2 Long-Form Trends (`format_2_youtube`, `format_3_podcast`, `format_4_faceless`)
- **In-Medias-Res Cold Open + Title/Thumbnail Parity (`george-blackman`):** 15–30s peak tension cold open ("trailer" pull or Target-Transformation-Stakes hook confirming the click in 5s) before clean stylized title intro.
- **Payoffs-First 5–7 Modular Segments & Re-Hooks (`george-blackman`):** Each segment acts as a mini-movie (`Setup -> Tension -> Payoff -> End-of-Segment Re-Hook`). Static talking heads >8–12s lose viewers; alternate cleanly between wide multi-cam, tight punch-in, animated docuseries cards/charts, archival B-roll, and lower-third context UI.
- **Docuseries Hybrid & Depth Layering (`peter-mckinnon`):** Archival footage + animated annotations + 2.5D parallax stills + subtle diegetic room tone/ambience rather than flat looping lo-fi music beds across 30+ minutes.
- **Podcast Ecosystem Framing (`format_3_podcast`):** Dynamic active-speaker framing / 2-cam side-by-side (`16:9` dual framing with `9:16`-safe center margins so automated Shorts clipping never crops faces).
- **Strict Copyright-Free Clearance for Long-Form:** Unlike short-form, monetized YouTube/Podcast episodes MUST reject unverified meme audio, movie snippets (`clip.cafe`/`playphrase`/`getyarn`), and non-commercial RemArc/NC tracks (`BBC Sound Effects`, `CC-BY-NC`) to prevent Content ID claims and demonetization.

---

## Part 2 (R1 & R2): Verified External Asset Libraries & Universal Resources Status

### 2.1 Live-Verified Long-Form Safe Libraries (Copyright-Free / Commercial-Cleared, `29` Sources)

*(All URLs tested live via `verify_urls.py` / `verify_all_final.py` / `check_lic_snippets.py`)*

| Category | Library | Verified Endpoint / URL | HTTP | License Terms & Attribution |
|---|---|---|---|---|
| `music` | **FreePD** | https://freepd.com/ | `200` | **CC0 1.0 Public Domain** (No attribution) |
| `music` | **YouTube Audio Library** | https://studio.youtube.com/ ([terms](https://support.google.com/youtube/answer/3376882)) | `200` | YT Audio Library / per-track CC-BY (YT-safe) |
| `music` | **Incompetech (Kevin MacLeod)** | https://incompetech.com/music/royalty-free/music.html ([lic](https://incompetech.com/music/royalty-free/licenses/)) | `200` | **CC BY 4.0** (Attribution required on free tier) |
| `music` | **Mixkit Free Stock Music** | https://mixkit.co/free-stock-music/ ([lic](https://mixkit.co/license/)) | `200` | **Mixkit Free License** (No attribution; no Content ID) |
| `music` | **Openverse Audio API** | https://api.openverse.org/v1/audio/?q=whoosh | `200` | **CC0 / PDM / CC-BY** (Filter out NC/ND; REST API) |
| `music` | **dig.ccMixter Commercial** | https://dig.ccmixter.org/free ([terms](https://ccmixter.org/terms)) | `200` | **CC BY 3.0 / 4.0** (Attribution; strictly use `/free`) |
| `music` | **Free Music Archive (CC Filter)** | https://freemusicarchive.org/ ([guide](https://freemusicarchive.org/License_Guide)) | `200` | Per-track CC (Filter strictly CC0 / CC-BY) |
| `music` | **Jamendo Licensing** | https://licensing.jamendo.com/ ([lic](https://licensing.jamendo.com/en/royalty-free-music/licenses)) | `200` | Paid Commercial / CC-BY (Free catalog often CC-BY-NC) |
| `sound_effects` | **Freesound (CC0 / CC-BY API)** | https://freesound.org/ ([FAQ](https://freesound.org/help/faq/#licenses), API `401` auth live) | `200` | **CC0 / CC-BY** (Filter strictly CC0 for no-credit) |
| `sound_effects` | **Mixkit Free Sound Effects** | https://mixkit.co/free-sound-effects/ ([lic](https://mixkit.co/license/)) | `200` | **Mixkit Free License** (WAVs; no attribution) |
| `sound_effects` | **Kenney Audio Packs** | https://kenney.nl/assets/category:Audio ([lic](https://kenney.nl/support)) | `200` | **CC0 1.0 Public Domain** (No attribution) |
| `sound_effects` | **OpenGameArt Audio (CC0)** | https://opengameart.org/art-search-advanced?keys=&field_art_type_tid%5B%5D=13&field_art_licenses_tid%5B%5D=4 | `200` | **CC0 1.0 Public Domain** (`licenses_tid=4` filter) |
| `overlays` | **Overlayshelf** | https://overlayshelf.com/ ([lic](https://overlayshelf.com/license/)) | `200` | **Overlayshelf Commercial Free** (12s MP4 grain/leaks, no attr) |
| `overlays` | **Free Creative Stuff** | https://freecreativestuff.com/ ([lic](https://freecreativestuff.com/license/)) | `200` | **Free Commercial License** (4K light leaks/dust, no attr) |
| `overlays` | **Free Stock Footage Archive** | https://freestockfootagearchive.com/ ([lic](https://freestockfootagearchive.com/license/)) | `200` | **CC BY 4.0** (Attribution required on free tier) |
| `overlays` | **iNeedFx** | https://ineedfx.com/ ([lic](https://ineedfx.com/terms-and-conditions-license/)) | `200` | **CC BY 4.0** (Credit `iNeedFx.com`) |
| `overlays` | **slaycamera/luts (`.cube`)** | https://github.com/slaycamera/luts ([LICENSE](https://raw.githubusercontent.com/slaycamera/luts/main/LICENSE)) | `200` | **CC BY 4.0** (Commercial `.cube` LUTs w/ attr) |
| `overlays` | **Mixkit Video Templates** | https://mixkit.co/free-video-templates/ | `200` | **Mixkit Free License** (Transitions/lower-thirds) |
| `overlays` | **RocketStock Free AE Packs** | https://www.rocketstock.com/free-after-effects-templates/ | `200` | Pond5 / RocketStock Freebie License |
| `stock_videos` | **Coverr Free Stock Video** | https://coverr.co/ ([lic](https://coverr.co/license)) | `200` | **Coverr License** (Commercial, no attribution; API active) |
| `brolls` | **Mixkit Free Stock Video** | https://mixkit.co/free-stock-video/ | `200` | **Mixkit Video Free License** (4K/HD MP4, no attr) |
| `stock_videos` | **Pexels Video API** | https://api.pexels.com/videos/search?query=city | `401`* | **Pexels License** (API auth live; HTML behind CF `403`) |
| `stock_videos` | **Pixabay Video/Audio API** | https://pixabay.com/api/videos/?q=city | `400`* | **Pixabay License** (API live; HTML behind CF `403`; no Content ID) |
| `brolls` | **Unsplash Photo API** | https://api.unsplash.com/search/photos?query=office | `401`* | **Unsplash License** (API auth live; key configured in `.env`) |
| `brolls` | **Wikimedia Commons API** | https://commons.wikimedia.org/w/api.php?action=query&meta=siteinfo&format=json | `200` | Per-file **PD / CC0 / CC-BY** (API live w/ bot UA) |
| `brolls` | **Internet Archive / Prelinger** | https://archive.org/details/prelinger (API `200`) | `200` | **Public Domain / CC0 / CC-BY** (Verify per-item metadata) |
| `stock_videos` | **NASA Image & Video Library** | https://images.nasa.gov/ (API `200`) | `200` | **US Gov Public Domain** (No implied endorsement) |
| `brolls` | **Openverse Images API** | https://api.openverse.org/v1/images/?q=office | `200` | **CC0 / PDM / CC-BY** |
| `all_in_one` | **free-for-creators Directory** | https://github.com/skyzhao1223/free-for-creators | `200` | Curated directory (Verify per-target site license) |

*\*API endpoints returned live auth/missing-key challenge (`400`/`401`) proving active backend services; their HTML web pages use Cloudflare bot challenges (`403`).*

### 2.2 Short-Form Unrestricted Additions (Excluded from Long-Form, `9` Sources)

| Category | Library | Verified URL | HTTP | Policy Scope & Notes |
|---|---|---|---|---|
| `sound_effects` | **BBC Sound Effects Archive** | https://sound-effects.bbcrewind.co.uk/ ([lic](https://sound-effects.bbcrewind.co.uk/licensing)) | `200` | **RemArc Non-Commercial ONLY** -> Ban from monetized Long-Form unless licensed via Pro Sound Effects |
| `sound_effects` | **Myinstants** | https://www.myinstants.com/en/index/us/ | `200` | Viral meme soundboard (Vine boom, stingers) -> Short-form ONLY |
| `gifs_memes` | **GIPHY** | https://giphy.com/ | `200` | Reaction GIFs & stickers (API active in `.env`) -> Short-form ONLY |
| `gifs_memes` | **Tenor** | https://tenor.com/ ([terms](https://tenor.com/legal-terms)) | `200` | Reaction MP4s & GIFs (`_search_tenor_gifs` coded) -> Short-form ONLY |
| `gifs_memes` | **PlayPhrase.me** | https://www.playphrase.me/ | `200` | Movie dialogue snippets -> Short-form ONLY |
| `gifs_memes` | **Clip.Cafe** | https://clip.cafe/ | `200` | Film/TV reaction clips -> Short-form ONLY (blocked for commercial) |
| `gifs_memes` | **Imgflip** | https://imgflip.com/memetemplates ([terms](https://imgflip.com/terms)) | `200` | Meme templates (API active in `.env`) -> Short-form ONLY |
| `all_in_one` | **CinePacks Free Packs** | https://cinepacks.store/collections/free-packs ([terms](https://cinepacks.store/policies/terms-of-service)) | `200` | VHS/glow/transition freebies -> Short-form OK; check per-pack EULA for Long-Form |
| `all_in_one` | **ProductionCrate / FootageCrate** | https://www.productioncrate.com/vfx/motion-graphics/textures-overlay-filters/leaks-flares ([terms](https://www.productioncrate.com/terms.html)) | `200` | Free-tier VFX overlays -> Short-form OK; verify free-tier attribution for Long-Form |

### 2.3 Universal Resources & Google Drive Registry Verification (R2)
- **`drive_sources.json` Verification:** Verified `34 / 34` unique Google Drive URLs from `ORIGINAL_REQUEST.md` (`1` primary Universal Resources folder + `33` additional asset links) are present with **`0` missing**. Preserved all `28` existing `files` + added `17YkWyUqI65JL7GeHbSvG_aqt6hkei4uV` (`.DS_Store`, `metadata_skip`) = `29 files`; preserved all `5 folders` and enriched `Universal Resources` (`remote_item_count: 872`, `downloaded_count: 867`, `local_synced_dir: "universal_resources/_incoming"`, `local_external_catalog_dir: "universal_resources/external_libraries"`).
- **Local Catalog Artifacts Saved:** `.video_editor_storage/global_library/universal_resources/external_libraries/` (`DISCOVERED_ASSET_LIBRARIES.json`, `DISCOVERED_ASSET_LIBRARIES.md`, `LONGFORM_COPYRIGHT_FREE_LIBRARIES.json`, `SHORTFORM_UNRESTRICTED_LIBRARIES.json`).
- **Google Drive Sync Status (`BLOCKED_NEEDS_USER_OAUTH`):** Local machine lacks `rclone`/`gdrive`/Drive Desktop mount, and Composio `googledrive` reports `active_connections: 0`. Initiated auth link `[Connect googledrive](https://connect.composio.dev/link/lk_5oumEV5hphcG)` (10-min TTL) — once authenticated, upload the 4 files in `universal_resources/external_libraries/` plus `drive_sources.json` to folder `1hRPVbFSnMZCZP-z-0xTSnV-TYITWkL16` and verify item IDs.

---

## Part 3 (R3): End-to-End Pipeline Audit (`tools/video_editor`)

Audited equally across all 9 stages from raw input to final production delivery:

1. **Stage 0–1: Preflight, Configuration & Ingestion** (`preflight.py`, `config.py`, `ingest.py`, `schemas.py`)
   - **Format contract mismatch:** `cli.py:65-70` & `planner.py:470-474` reject formats in `{"format_3_podcast", "format_4_faceless"}` and instruct users `"Use format_1_shorts or format_2_longform"`, whereas `schemas.py:12-17` defines `FormatType` as `"format_2_youtube"` (mismatch breaks CLI usability, and Podcast/Faceless schemas remain unimplemented).
   - **Silent Drive folder truncation:** `ingest.py:187` slices Drive folder ingestion at `entries[:60]`, silently dropping remaining items in large shared asset packs.
   - **Domain allowlist vs implementation drift:** `config.py:49,79-80` whitelists `mixkit` and `jamendo` in `ALLOWED_DOWNLOAD_DOMAINS`, while `stock_finder.py` / `broll_sources.json` never implement them.

2. **Stage 2: Media, Speech, Face, Motion & Audio Analysis** (`media_analyzer.py`, `audio_analysis.py`, `audio_boundaries.py`, `face_detector.py`, `motion_analyzer.py`, `transcribe.py`, `local_vision.py`)
   - **Severe short-form duration caps break long-form:** `media_analyzer.py:105` `detect_non_silent_audio` probes only `-t 45`; `audio_analysis.py:22` caps `extract_pcm_mono` at `max_sec: float = 90.0` (`analyze_project_audio_beats` ignores beats beyond 90s); `motion_analyzer.py:264,319` caps `max_sec=60.0`/`45.0`. Long-form podcasts/YouTube videos lose silence, beat, and motion indexing after 45–90 seconds!
   - **Chunked STT & domain bias:** `transcribe.py:293-319,524` merges >24MB FLAC chunks by slicing around `offset + 0.5s` without word-level DTW/crossfade alignment, and `transcribe.py:57-68,735-766` only applies `hinglish_prompt` cleanup when `lang in {"hi","ur"}` with hardcoded trading terms (`"order flow"`, `"liquidity"`).

3. **Stage 3: Trend, Reference, IG Style & Brand Intelligence** (`trend_research.py`, `ig_fetch.py`, `ig_style.py`, `ref_analysis.py`, `brand_intel.py`, `llm_router.py`)
   - **Offline-only trend research:** `trend_research.py:97-287` (`generate_viral_trends_report`) performs ZERO live web searches; it only aggregates local `01_input/reference/ig` `metrics.csv`, makes an optional `text_heavy` LLM pass, and appends 4 hardcoded hook templates + 3 static audio strings (`115-130 BPM tech_pulse_bed.wav`, `70-90 BPM cinematic_tension_bed.wav`).
   - **Hardcoded single-project & Reel leaks:** `ig_style.py:195-287` & `planner.py:217-236` (`write_reference_targets`) fall back to a hardcoded sibling workspace project `"codehub-reel-v5"`. `ref_analysis.py:277-291` (`_match_catalog_effects`) checks Reel-specific OCR literals (`"claudedid"`, `"openai" and "whisper"`, `"112k"`, `"as shot"`, `"typethis below"`).

4. **Stage 4: Stock Sourcing, Universal Resources & Licensing** (`stock_finder.py`, `broll_sourcing.py`, `broll_sources.json`, `global_library.py`, `universal_resources.py`, `generate_assets.py`, `client_library.py`)
   - **Unwired music/SFX/long-form pipelines:** `broll_sources.json` covers 19 visual/meme sources and omits `freesound` & `tenor` (even though `_search_tenor_gifs` at `stock_finder.py:820` and `_search_freesound_audio` exist in code), plus has zero stock music, commercial overlay (`Overlayshelf`, `FreeCreativeStuff`), or LUT sources.
   - **Rigid Universal Resources selection & short/long-form license blindspot:** `universal_resources.py:668-744` (`build_effects_catalog_selection`) hard-caps `effects_catalog.json` to top 20 `>=1080x1920` **vertical-only** overlays (starving 16:9 long-form), 20 SFX, and 10 music tracks, marking all `_incoming` items `license="UNKNOWN"`/`cleared=false`. Meanwhile `global_library.py:307-409` skips unknown-license assets unless `allow_unknown_license=True`, lacking a format-aware policy gate (`format_1_shorts` = permissive; `format_2_youtube`/`format_3_podcast` = strictly verified copyright-free). Also `drive_sources.json` line 2 stores a stale `library_root` (`C:\Users\Lenovo\...`).
   - **Low-res procedural overlays:** `generate_assets.py:341-381` renders `light_leak_warm.mp4` and `film_grain_subtle.mp4` at `540x960` portrait (upscaled 2x on 1080x1920 and cropped/stretched on 16:9).

5. **Stage 5: Beat Sheet & Edit Blueprint Planning** (`planner.py`, `workflow_gates.py`)
   - **Disconnected Beat Treatment -> Blueprint hydration:** `planner.py:1211-1461` (`build_beat_treatment_plan`) produces `05_research/BROLL_SHORTLIST.md`, but `scaffold_draft_blueprint` (`planner.py:454-655`) still hardcodes `transition_in=("whip" if idx in {4, 6} else "cut")` (line 552), uses filler heuristics like `cur_txt.startswith("literally every")` (line 119), and requires manual authoring to populate `brolls`, `motion_cards`, and `keyword_pops`.
   - **Long-form visual-hold blindspot:** `validate_creative_gates` checks `VISUAL_HOLD_TOO_LONG` only when `is_shorts`, leaving long-form YouTube/Podcast timelines with zero pacing guardrails.
   - **Orphaned `blueprint.effects`:** `planner.py:648` populates `blueprint.effects` (validated by `workflow_gates.py`), yet no downstream renderer consumes it.

6. **Stage 6: Captions, Effects Engine & Procedural / Remotion Graphics** (`captions.py`, `effects_engine.py`, `effects/catalog.json`, `graphics_broll.py`, `visual_treatments.json`, `motion_graphics.py`, `motion_remotion/src/*`)
   - **`effects_engine.py` portrait/audio defects & unwired pipeline:** `_render_tier_b_overlay_frames` (`effects_engine.py:224-334`) hardcodes portrait pixel coordinates (`y0 = 310..1120`); Tier A (`effects_engine.py:401-476`) drops audio streams (`-map [vout]`, no `-c:a copy`) on almost all branches except `word_slam`; and `render_ffmpeg.py` never executes `blueprint.effects`.
   - **Domain-biased & portrait-locked graphics:** `graphics_broll.py:40-43,202-233` hardcodes 1080x1920 safe coordinates (`SAFE_X_MIN=60..960`, `SAFE_Y_MIN=285..1330`), while `visual_treatments.json` is biased toward finance/trading (`candles_draw`, `liquidity_zone`, `order_flow_ladder`). `AnimatedBroll.tsx` also contains project-specific Indian parliament presets (`constituency_grid`, `india_balance_map`) rather than reusable general templates.
   - **Captions strength + gap:** `captions.py:1301-1867` provides strong face/mic/content lane avoidance (`_choose_chunk_lane`, fragment rebalancing, Devanagari font switching, `keyword_pop` >=8% height). However, `format_2_youtube` / `format_3_podcast` often require selective emphasis captions + lower-third speaker/chapter cards rather than continuous `phrase_box`/`hormozi_pop` dialogue blocks.

7. **Stage 7: FFmpeg Assembly, Compositing & Audio Mastering** (`render_ffmpeg.py`, `audio_voxcpm.py`)
   - **Multi-pass re-encoding & filtergraph fragility:** `normalize_selected_subclips` re-encodes every cut, `base_timeline.mp4` re-encodes `xfade`/`concat`, and `render_final_mp4` builds one monolithic `render.fcs` filtergraph (lines `869,912,1138,1184,1368-1461`). Adding `blueprint.effects` directly into one filtergraph without intermediate pass composition risks FFmpeg filtergraph bloat.
   - **Audio mixing & loudness ceiling:** `render_ffmpeg.py:1583-1695` runs **single-pass** `loudnorm`, fixed `highpass=f=85`, fixed 6800Hz de-esser, and flat sidechain music ducking (`a_sc`) with no support for voice stem separation, long-form multi-track podcast leveling/LUFS targets (`-14 LUFS` YT/Spotify vs `-16 LUFS` podcast), or deliberate musical tension drop-outs before punchlines.
   - **Slow Remotion rendering & missing 16:9 split layouts:** `render_remotion_cards` runs sequentially with `--concurrency=1`; `broll.placement` lacks podcast dual-cam / speaker+slide (`16:9`) presets.

8. **Stage 8: Post-Render Scripted & Vision QA + Revision Loop** (`review.py`, `visual_qa.py`, `smoke.py`)
   - **Time-bounded QA checks:** `review.py:392` (`verify_caption_occlusion_5fps`) caps sampling at `max_samples=400` (80s @ 5fps) and `visual_qa.py:22,38` (`build_dense_storyboard`) caps at `max_frames=48` — meaning defects past 80s in long-form edits bypass automated occlusion/halo/framing checks.
   - **2-frame Vision QA blindspot:** `review.py:1700-1835` (`run_vision_reviewers`) feeds only `frame_records[:2]` out of 10–16 extracted frames to vision reviewers, missing mid- and late-timeline rendering defects.

9. **Stage 9: CLI Integration & Baseline Test Drift** (`cli.py`, `tests/test_effects_workflow_cta.py`)
   - **Broken baseline test:** `test_effects_workflow_cta.py:82` asserts `len(catalog_effect_names("A")) == 11` against the `14`-item `effects/catalog.json` Tier A list (`106 passed, 1 failed`).

---

## Part 4 (R3): Prioritized Implementation Roadmap (For User Approval)

| Priority | Workstream & Goal | Concrete File-Level Change Targets | Objective Acceptance Checks |
|---|---|---|---|
| **P0.1** | **Fix Baseline Test Drift & Format Contract Mismatch** | `tools/video_editor/tests/test_effects_workflow_cta.py` (`line 82`), `tools/video_editor/cli.py` (`lines 65-70`), `tools/video_editor/planner.py` (`lines 470-474`) | `pytest tools/video_editor/tests/test_effects_workflow_cta.py` passes (`0` failures); `_assert_phase_a_format` consistently cites `format_2_youtube` (until `format_3_podcast` / `format_4_faceless` are enabled in P2). |
| **P0.2** | **Wire `blueprint.effects` into `render_ffmpeg.py` & Preserve Audio + 16:9 Coords** | `tools/video_editor/render_ffmpeg.py`, `tools/video_editor/effects_engine.py` (`lines 224-334, 401-476`) | Every effect in `blueprint.effects` executes cleanly onto the timeline; Tier B/C overlay coordinates scale proportionally for `1080x1920` AND `1920x1080`; Tier A preserves audio streams; new integration test verifies visual pixel delta at `effect.timeline_at`. |
| **P0.3** | **Purge Hardcoded Legacy Project/OCR/Trading Leaks** | `tools/video_editor/ig_style.py` (`195-287`), `tools/video_editor/planner.py` (`119, 217-236, 552`), `tools/video_editor/ref_analysis.py` (`277-291`), `tools/video_editor/transcribe.py` (`57-68, 735-766`) | Remove `"codehub-reel-v5"`, `"claudedid"`, `"112k"`, `"literally every"`, and trading-only Hinglish vocab unless domain-configured; add unit tests asserting clean behavior on generic non-trading tech/creator transcripts. |
| **P1.1** | **Integrate Universal Resources External Libraries & Format-Aware Licensing Gate** | `tools/video_editor/broll_sources.json`, `tools/video_editor/stock_finder.py` (`820+`), `tools/video_editor/global_library.py` (`307-409`), `tools/video_editor/universal_resources.py` (`668-744`), `.video_editor_storage/global_library/drive_sources.json` | Register `freesound`, `tenor`, `mixkit`, `overlayshelf`, `freepd`, `kenney`, `incompetech` in `broll_sources.json`; add format-gated `enforce_copyright_free(format_type)` rejecting `bbc_remarc`/`giphy`/`tenor`/`clip_cafe`/`UNKNOWN` for `format_2_youtube`/`format_3_podcast` while permitting them for `format_1_shorts`; index both portrait & landscape overlays in `effects_catalog.json`. |
| **P1.2** | **Upgrade `trend_research.py` to Live Research + Mentor Hook Templates** | `tools/video_editor/trend_research.py` (`97-287`) | Inject live web/social research provider calls + format-specific (`Shorts` vs `YouTube/Podcast`) output schema (`1s Hook`, `TTS Hook`, `But/Therefore` arcs, music dropout cues) instead of 4 static strings. |
| **P1.3** | **Remove Short Duration Caps (`45s`/`90s`) Across Analysis & QA** | `tools/video_editor/ingest.py` (`187`), `tools/video_editor/media_analyzer.py` (`105`), `tools/video_editor/audio_analysis.py` (`22`), `tools/video_editor/motion_analyzer.py` (`264,319`), `tools/video_editor/review.py` (`392`), `tools/video_editor/visual_qa.py` (`22,38`) | Parameterize `max_sec`/`max_frames`/`entries` dynamically by clip duration (`None` or strided full-duration sampling for long-form); synthetic 3-minute test fixture verifies beats, silence, and occlusion checks pass beyond 150s. |
| **P2.1** | **Unlock `format_3_podcast` & `format_4_faceless` + Portrait/Landscape General Graphics** | `tools/video_editor/schemas.py`, `tools/video_editor/cli.py`, `tools/video_editor/planner.py`, `tools/video_editor/graphics_broll.py` (`40-43`), `tools/video_editor/visual_treatments.json`, `tools/video_editor/generate_assets.py` (`341-381`) | Implement 16:9 speaker+slide & dual-cam podcast layouts + chapter lower-thirds + selective YouTube caption mode; upgrade procedural `light_leak_warm` & `film_grain_subtle` to native `1080x1920` and `1920x1080`; add general SaaS/creator/docuseries templates to `visual_treatments.json`. |
| **P2.2** | **Auto-Hydrate Blueprints from `build_beat_treatment_plan`** | `tools/video_editor/planner.py` (`454-655, 1211-1461`) | Automatically convert `plans` from `build_beat_treatment_plan` into draft `brolls`, `motion_cards`, `keyword_pops`, SFX cues, and long-form pacing gates (`8–12s` visual hold check for YouTube/Podcast). |
| **P3.1** | **Audio Mastering Upgrade (2-Pass Loudnorm + Dynamic Music Dropouts) & LUT Support** | `tools/video_editor/render_ffmpeg.py` (`1583-1695`), `tools/video_editor/effects_engine.py`, `tools/video_editor/schemas.py` | Implement 2-pass `loudnorm` (`-14 LUFS` Shorts/YT, `-16 LUFS` Podcast), per-beat `music_dropouts` (`volume=0` pre-punchline tension cuts), and FFmpeg `lut3d` support using `.cube` LUTs (e.g., `slaycamera/luts`). |
| **P3.2** | **Full-Timeline Vision QA Sampling & Remotion Concurrency Optimization** | `tools/video_editor/review.py` (`1700-1835`), `tools/video_editor/render_ffmpeg.py` | Stratify Vision QA across start/mid/end timeline frames (up to 8 frames batched in 2–4 passes rather than `[:2]`); expose `remotion_concurrency` config and chunked STT crossfade boundary alignment (`transcribe.py:293-319`). |

---

## Verification & Modified Files Summary
- **Pipeline Code (`tools/video_editor/`):** `0` files modified (`git diff -- tools/video_editor` empty).
- **Updated Data / Catalog Files (Outside Pipeline Code):**
  - `.video_editor_storage/global_library/drive_sources.json` (`34/34` Drive links verified present; `files=29`, `folders=5`).
  - `.video_editor_storage/global_library/universal_resources/external_libraries/DISCOVERED_ASSET_LIBRARIES.json`
  - `.video_editor_storage/global_library/universal_resources/external_libraries/DISCOVERED_ASSET_LIBRARIES.md`
  - `.video_editor_storage/global_library/universal_resources/external_libraries/LONGFORM_COPYRIGHT_FREE_LIBRARIES.json`
  - `.video_editor_storage/global_library/universal_resources/external_libraries/SHORTFORM_UNRESTRICTED_LIBRARIES.json`
- **Plan Deliverable:** `PIPELINE_IMPROVEMENT_PLAN.md`
