# Project Post-Mortem & Iteration Report: `squarefooot` (Marathi Real-Estate Reel)

## 1. Final Verified Output
- **Deliverable:** `.video_editor_storage/projects/squarefooot/04_output/final_ready.mp4`
- **Format:** `1080x1920` (9:16), `30.0 fps`, `35.333s`
- **Audio & Sync:** `-14.1 LUFS` integrated, `-1.7 dB` true peak, `0.004s` A/V sync delta, `5/5` audio boundary joins `PASS`
- **Caption & Visual QA:** `0` face intersections (`105` speaker-visible caption frames), `visual_qa_passed: true`, `client_deliverable: true`
- **Verified Section Contact Sheets (5x5):** `sq_v3_sec1.jpg`, `sq_v3_sec2.jpg`, `sq_v9_sec3.jpg`

---

## 2. Reference Styles & Assets Integrated
- **Client Brand Kit:** Keyed solid-orange Square Fooot logo (including flood-fill background + enclosed letter holes inside `Q`, `A`, `R`, `O`, `O`, `O` while preserving the inner orange house-`S`) into transparent RGBA `01_input/brand_kit/logo.png` (`714x242`), placed at upper-left (`~16%` width). Brand palette: `#E8540A` orange, `#0F172A` slate, `#FFFDF7` warm paper.
- **Bespoke Real-Estate B-Rolls:**
  - `broll_sq_hook_behind.mp4` (`2.6s`): `1 YEAR UNSOLD / READY PROJECT / SALES STUCK` kinetic typography + tower bars (`style-behind` reference).
  - `broll_sq_takeover_paper.mp4` (`3.2s`): Warm cream textured paper turnaround (`3–4 MONTHS AGO / PROJECT TAKEN OVER / RIGHT ADVERTISING STRATEGY`, `style-paper` reference).
  - `broll_sq_soldout_stamp.mp4` (`2.6s`): Animated `SOLD OUT` stamp slam (`ig_ref_2` reference).
  - `broll_sq_nashik_cta.mp4` (`3.2s`): `NASHIK REAL ESTATE / BUILDERS & DEVELOPERS / PARTNER WITH SQUARE FOOOT` (`ig_ref_1` reference).

---

## 3. Why `squarefooot` Required 9 Iterations (`v1` -> `v9`)

Each iteration resolved a specific visual, linguistic, timing, or layout detail caught during inspection:

1. **`v1` -> `v2` (Logo-to-Card Clearance & Audio Join Pauses):**
   - `sq_sec1.jpg` and `sq_sec3.jpg` showed top motion cards at `y = 7.5%` (`144px`) sitting too close to the upper-left Square Fooot logo, and `AUDIO_BOUNDARIES` flagged `0.35s–0.65s` silent pauses at joins 2, 3, and 5.
   - Lowered top cards to `y = 11.5%` (`220px`) in `motion_graphics.py` and trimmed the 3 boundary pauses so all `5/5` joins passed.

2. **`v2` -> `v3` (Devanagari Legibility & Duplicate Narrator Take):**
   - At `60px`, `Noto Sans Devanagari` appeared too small on mobile. Bumped `clean_minimal` base size to `72px` and Devanagari phrases to `\fs84` with `5px` dark outline in `captions.py`.
   - Audio envelope inspection (`29.6s–34.4s`) revealed a stumbled duplicate first take of `"तर नक्कीच खाली दिलेल्या बटणावर..."` (`29.80s–31.95s`) followed by `-67.7 dBFS` silence and a clean second take at `32.35s`. Cut `29.80s–32.32s` cleanly and aligned `transcript.json` segment `9` to `32.35s–34.25s`.

3. **`v3` -> `v4` -> `v5` -> `v6` (Adding Phone Numbers Under Pointing Hand):**
   - User requested adding `96894 73686` & `96897 72874` when the speaker points down (`"स्क्रीनवर नंबर असतील"`).
   - `v4` placed them in the top CTA card; `v5` attempted `y_anchor: "chest_glow"`, but `sq_v5_sec3.jpg` revealed `motion_graphics.py` lacked a `chest_glow` branch (falling back to `11%` top). Added `chest_glow` (`0.59`) in `motion_graphics.py` and verified in `sq_v6_sec3.jpg` that the overlay moved directly beneath his pointing hand.

4. **`v6` -> `v7` (Sleek Pill + Preserving Top CTA Card):**
   - Replaced the heavy `236px` chart card under his hand with a compact `CTA_PILL` (`96894 73686  |  96897 72874`) while keeping the `CALL OR CLICK LINK` editorial card at the top (`y = 11.5%`).

5. **`v7` -> `v8` -> `v9` (Pill Proportions, Vertical Fine-Tuning & Handset Icon):**
   - Lowered `chest_glow` from `59%` -> `63%` (`v8`) -> `65%` (`v9`, `y = 1248px`, `123px` clear above captions).
   - Reduced pill width from `84%` (`907px`) to `66%` (`712px`).
   - Replaced the broken Pillow arc (`start=210, end=30`) with an upright white phone handset icon inside the orange badge, verified on `pill_preview.png` and `sq_v9_sec3.jpg` before final delivery.
