---
name: video-editor-effects
description: Deterministic catalog of FFmpeg, ASS, and CPU-safe ONNX cutout effects for 9:16 Reels and 16:9 videos. Enforces platform 4:5 safe-zone bounds, Whisper word anchors, and real-number fact gates.
category: creative-production
risk: safe
source: custom
---

# `video-editor-effects` — Effects Catalog & Selection Rules

Every visual effect chosen during blueprint planning MUST come from `tools/video_editor/effects/catalog.json` and obey all safe-zone, anchor, and CPU cost constraints.

## Mandatory Placement & Anchor Rules
1. **Catalog-Only Selection**: Never invent ad-hoc effects outside `tools/video_editor/effects/catalog.json`. Log every chosen effect name, tier, anchor word, timestamp, and reason to `03_blueprint/effect_log.json` and `EditBlueprint.effects`.
2. **Word Timing Anchors**: Effects with `"anchor_type": "word"` MUST specify `anchor_word` matched directly against `02_index/transcript.json` word timings.
3. **Instagram 4:5 Feed Safe Zone**: On `1080x1920`, keep every overlaid UI card, kinetic title, and text element inside `x 60..960, y 285..1330` (`platform_safe_zone`). Never collide with speaker face or chest mic protected boxes.
4. **Verified Numbers Only**: `counter_card` and numerical graphics require `01_input/facts.json` with a non-empty `source` per number. Unverified financial return or profit claims are blocked.

## Effect Tiers
- **Tier A (FFmpeg / ASS — `cheap`)**: `golden_hour_slider`, `moody_grade`, `cinema_bars_grain`, `rgb_glitch`, `bw_beat`, `punch_zoom`, `whip_pan_blur`, `light_leak`, `spotlight`, `word_slam`, `before_after_slider`.
- **Tier B (PNG Overlay / Vector UI Cards — `medium`)**: `prompt_bar`, `apple_toggles`, `checklist`, `glass_widgets`, `counter_card`, `tools_card`, `dm_cta`.
- **Tier C (ONNX Person Cutout — `heavy`)**: `text_behind_head`, `face_bubble`, `clones`, `sticker_freeze`, `3x3_wall`, `orbit_ring` (CPU cutout via `u2netp.onnx` at small input upscaled smoothly).
