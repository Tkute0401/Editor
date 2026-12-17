# Digital Supremacy — Video Editing Guardrails

1. **Speaker-vs-Director Separation (Mandatory)**: Never select raw cuts from Whisper text alone. Measure per-segment RMS dBFS (`extract_pcm_mono` / `filter_director_takes`) and exclude quiet off-camera director prompts (`>6 dB` below median lav-mic speech) while preserving complete speaker sentences and the full closing CTA.
2. **Literal B-Roll & Visual Inspection**: Inspect every stock/generated frame (`read_file`) before placing it in `edit_blueprint.json`. Reject unrelated icons (e.g., lightning bolts or trading checklists on real-estate/lifestyle ads). Prefer edge-to-edge smooth-motion `split_top_graphic` renders over tiny PiP cards.
3. **Subtle Transparent Brand Logo**: When a client logo has a white/solid background, key it to transparent RGBA (`01_input/brand_kit/logo.png`) and place it subtly in the upper-left corner (`~16%` width, `eof_action=repeat` — never `-loop 1` PNGs).
4. **Roman-Hinglish Purity & Zero Occlusion**: Transliterate stray Devanagari characters out of Hinglish captions before ASS generation, and keep lower-third/overlay cards clear of active caption lanes (`0` face/caption/content intersections).
5. **Stateful Revisions**: Iterate on existing `03_blueprint/edit_blueprint.json` and `04_output/REVIEW.md` state rather than discarding verified cuts or assets.
