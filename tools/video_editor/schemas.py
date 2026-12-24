"""Pydantic schemas and manifest/blueprint validators for the video editor pipeline."""

from __future__ import annotations

import hashlib
import json
from pathlib import Path
from typing import Any, Literal

from pydantic import BaseModel, Field, field_validator, model_validator

FormatType = Literal[
    "format_1_shorts",   # 9:16 Reels / Shorts / Paid Ads
    "format_2_youtube",  # 16:9 Talking-Head / Essays
    "format_3_podcast",  # 16:9 Dual-Cam / Speaker+Slide Podcast
    "format_4_faceless", # 16:9 / 9:16 Docuseries / Faceless Essay
]


def normalize_format_type(val: Any) -> Any:
    """Normalize legacy format aliases (e.g. 'format_2_longform' -> 'format_2_youtube')."""
    if isinstance(val, str):
        cleaned = val.strip()
        if cleaned.lower() == "format_2_longform":
            return "format_2_youtube"
        return cleaned
    return val

MediaCategory = Literal["raw", "broll_drive", "broll_stock", "audio", "brand_kit", "reference", "brand", "competitor"]


class MediaItem(BaseModel):
    clip_id: str = Field(..., pattern=r"^[a-z0-9_]+$", max_length=64)
    orig_filename: str
    relative_path: str
    category: MediaCategory
    media_kind: Literal["video", "image", "gif", "audio"] = "video"
    license_tier: Literal["pd_cc0", "royalty_free", "editorial_meme", "user_owned"] = "user_owned"
    width: int = 0
    height: int = 0
    fps: float = 30.0
    duration_sec: float = 0.0
    has_audio: bool = False
    has_speech: bool = False
    has_burned_captions: bool = False
    is_hdr: bool = False
    is_vfr: bool = False
    motion_score: float = 0.0
    clean_windows: list[list[float]] = Field(default_factory=list)
    face_center_x: float = 0.5
    face_center_y: float = 0.4
    sha256: str = ""
    contact_sheet_rel: str | None = None
    watch_proxy_rel: str | None = None
    source: str = ""
    source_id: str = ""
    source_url: str = ""
    author: str = ""
    license: str = ""
    license_kind: str = ""
    license_url: str = ""
    proof_file: str = ""
    licensed_to: str = ""
    scope_notes: str = ""
    watermark_free: bool | None = None
    attribution_text: str = ""
    downloaded_on: str = ""
    downloaded_at: str = ""
    risk: str = ""
    nasa_id: str = ""
    ai_generated: bool = False
    illustrative: bool = False
    analyzed: bool = False
    still_motion_scale: float = 0.0
    owner: Literal["client", "third_party", ""] = ""
    usage: Literal["usable", "analysis_only", ""] = ""
    handle: str = ""
    rights_confirmed: bool = False

    def display_label(self) -> str:
        return f"{self.clip_id} ({self.relative_path.split('/')[-1]}, orig: {self.orig_filename})"


class ProjectManifest(BaseModel):
    project_slug: str
    target_format: FormatType
    items: list[MediaItem] = Field(default_factory=list)

    @field_validator("target_format", mode="before")
    @classmethod
    def _normalize_target_format(cls, val: Any) -> Any:
        return normalize_format_type(val)

    def by_id(self) -> dict[str, MediaItem]:
        return {item.clip_id: item for item in self.items}


class CacheKey(BaseModel):
    brief_sha256: str
    target_format: FormatType
    media_sha256s: dict[str, str]

    @field_validator("target_format", mode="before")
    @classmethod
    def _normalize_target_format(cls, val: Any) -> Any:
        return normalize_format_type(val)

    @classmethod
    def compute(cls, brief_text: str, target_format: FormatType, items: list[MediaItem]) -> "CacheKey":
        brief_hash = hashlib.sha256(brief_text.encode("utf-8")).hexdigest()
        media_map = {item.clip_id: item.sha256 for item in sorted(items, key=lambda x: x.clip_id)}
        return cls(brief_sha256=brief_hash, target_format=target_format, media_sha256s=media_map)


class WordTimestamp(BaseModel):
    word: str
    start: float = Field(..., ge=0.0)
    end: float = Field(..., ge=0.0)
    timing_source: Literal["whisper", "interpolated"] = "whisper"


class TranscriptSegment(BaseModel):
    id: int
    clip_id: str
    start: float = Field(..., ge=0.0)
    end: float = Field(..., ge=0.0)
    text: str
    words: list[WordTimestamp] = Field(default_factory=list)


class BrandFonts(BaseModel):
    headline: str = "Montserrat"
    devanagari: str = "Noto Sans Devanagari"
    accent: str = "Anton"
    body: str = "Inter"


class PlatformSafeZone(BaseModel):
    x_min: int = 60
    x_max: int = 960
    y_min: int = 285
    y_max: int = 1330


class BrandKitConfig(BaseModel):
    brand_name: str = "DefaultBrand"
    accent: str = Field("#F59E0B", pattern=r"^#[0-9A-Fa-f]{6}$")
    accent_secondary: str = Field("#14532D", pattern=r"^#[0-9A-Fa-f]{6}$")
    caption_box_color: str = Field("#14532D", pattern=r"^#[0-9A-Fa-f]{6}$")
    text_light: str = Field("#F8FAFC", pattern=r"^#[0-9A-Fa-f]{6}$")
    text_dark: str = Field("#0F172A", pattern=r"^#[0-9A-Fa-f]{6}$")
    fonts: BrandFonts = Field(default_factory=BrandFonts)
    caption_style: Literal["hormozi_pop", "clean_minimal", "editorial_box", "phrase_box", "selective_emphasis"] = "phrase_box"
    disclaimer_text: str = ""
    disclaimer_enabled: bool = False
    disclaimer_full_frame: bool = False
    platform_safe_zone: PlatformSafeZone = Field(default_factory=PlatformSafeZone)
    cta_style: Literal["comment_keyword", "link_in_bio", "dm_keyword", "click_below", "none"] = "none"
    cta_keyword: str = ""
    draft_watermark: bool = False
    draft_watermark_text: str = "DRAFT - UNCLEARED ASSETS"
    client_slug: str = ""
    is_trading_client: bool = False
    card_phrase_mappings: list[dict[str, str]] = Field(
        default_factory=lambda: [
            {"anchor_contains": "free educational masterclass", "headline": "FREE MASTERCLASS", "subtext": "Live Chart Framework", "role": "mid"},
            {"anchor_contains": "click", "headline": "CLICK BELOW TO JOIN", "subtext": "Free Educational Masterclass", "role": "cta"},
        ]
    )
    watermark_zones: list[str] = Field(default_factory=list)
    # Backwards-compatibility aliases with graphics_broll.py Supply Pass
    accent_color: str | None = Field(None, pattern=r"^#[0-9A-Fa-f]{6}$")
    chart_disclaimer_text: str = ""

    @model_validator(mode="after")
    def _sync_aliases(self) -> "BrandKitConfig":
        if self.accent_color and self.accent == "#F59E0B":
            self.accent = self.accent_color
        self.accent_color = self.accent
        if self.chart_disclaimer_text and not self.disclaimer_text:
            self.disclaimer_text = self.chart_disclaimer_text
        return self


def wcag_contrast_ratio(fg_hex: str, bg_hex: str) -> float:
    """Compute WCAG 2.1 contrast ratio between two #RRGGBB hex colors (range 1.0..21.0)."""
    def _rel_lum(hex_str: str) -> float:
        h = hex_str.lstrip("#")
        rgb = [int(h[i : i + 2], 16) / 255.0 for i in (0, 2, 4)]
        lin = [c / 12.92 if c <= 0.03928 else ((c + 0.055) / 1.055) ** 2.4 for c in rgb]
        return 0.2126 * lin[0] + 0.7152 * lin[1] + 0.0722 * lin[2]

    l1 = _rel_lum(fg_hex)
    l2 = _rel_lum(bg_hex)
    hi, lo = max(l1, l2), min(l1, l2)
    return round((hi + 0.05) / (lo + 0.05), 3)


def load_brand_kit(project_dir: Path, design_system_path: Path | None = None) -> BrandKitConfig:
    """Load 01_input/brand_kit/brand.json overriding tools/video_editor/design_system.json defaults."""
    ds_path = design_system_path or (Path(__file__).resolve().parent / "design_system.json")
    base_data: dict[str, Any] = {}
    if ds_path.is_file():
        try:
            ds = json.loads(ds_path.read_text(encoding="utf-8"))
            pal = ds.get("palette") or {}
            typo = ds.get("typography") or {}
            base_data = {
                "accent": pal.get("accent_primary", "#F59E0B"),
                "accent_secondary": pal.get("accent_secondary", "#2563EB"),
                "caption_box_color": pal.get("accent_secondary", "#14532D"),
                "text_light": pal.get("neutral_light", "#F8FAFC"),
                "text_dark": pal.get("neutral_dark", "#0F172A"),
                "fonts": {
                    "headline": str(typo.get("headline_font", "Inter")).split(",")[0].strip(),
                    "devanagari": "Noto Sans Devanagari",
                    "accent": "Anton",
                    "body": str(typo.get("headline_font", "Inter")).split(",")[0].strip(),
                },
            }
        except Exception:
            base_data = {}

    brand_file = project_dir / "01_input" / "brand_kit" / "brand.json"
    if brand_file.is_file():
        raw = json.loads(brand_file.read_text(encoding="utf-8"))
        # Support flat partial overrides cleanly
        if "fonts" in raw and isinstance(raw["fonts"], dict):
            merged_fonts = dict(base_data.get("fonts") or {})
            merged_fonts.update(raw["fonts"])
            raw = {**base_data, **raw, "fonts": merged_fonts}
        else:
            raw = {**base_data, **raw}
        return BrandKitConfig.model_validate(raw)
    return BrandKitConfig.model_validate(base_data)


class EditCut(BaseModel):
    clip_id: str = Field(..., pattern=r"^[a-z0-9_]+$")
    source_start: float = Field(..., ge=0.0)
    source_end: float = Field(..., gt=0.0)
    speed: float = Field(1.0, ge=0.5, le=4.0)
    crop_mode: Literal["center_fill", "fit_blur_pad", "face_focus"] = "center_fill"
    zoom_punch: Literal["none", "punch_in", "smooth_push", "pull_back", "handheld_drift", "screen_zoom"] = "none"
    zoom_cx: int | None = Field(None, ge=0)
    zoom_cy: int | None = Field(None, ge=0)
    transition_in: Literal[
        "cut",
        "whip",
        "glitch",
        "crossfade",
        "light_leak",
        "blur_through",
        "flash_white",
        "zoom_in",
        "dissolve",
        "wipe_clean",
        "glow_burst",
    ] = "cut"
    transition_preset: Literal[
        "cut",
        "blur_through",
        "flash_white",
        "zoom_in",
        "dissolve",
        "wipe_clean",
        "glow_burst",
        "light_leak",
        "glitch",
        "whip",
        "crossfade",
    ] | None = None
    wipe_dir: Literal["left", "right"] = "left"
    is_topic_change: bool = False
    is_punchline: bool = False
    cam_grade: Literal["none", "clean_creator", "moody_contrast", "warm_film", "cool_editorial", "desaturated_film"] = "none"
    audio_lead_sec: float = Field(0.0, ge=-1.0, le=1.0)
    cut_on: Literal["silence", "emphasis", "motion", "beat"] = "silence"
    jump_zoom: Literal["auto", "none", "alt_112"] = "auto"

    @model_validator(mode="after")
    def _check_bounds(self) -> "EditCut":
        if self.source_end <= self.source_start:
            raise ValueError(f"source_end ({self.source_end}) must exceed source_start ({self.source_start})")
        if self.transition_preset is not None and self.transition_in == "cut":
            self.transition_in = self.transition_preset
        elif self.transition_preset is None:
            self.transition_preset = self.transition_in
        return self


class BrollOverlay(BaseModel):
    clip_id: str = Field(..., pattern=r"^[a-z0-9_]+$")
    timeline_start: float = Field(0.0, ge=0.0)
    duration: float = Field(..., gt=0.1, le=600.0)
    source_start: float = Field(0.0, ge=0.0)
    speed: float = Field(1.0, ge=0.5, le=4.0)
    placement: Literal[
        "fullscreen",
        "framed_landscape",
        "overlay_texture",
        "pip",
        "pip_top",
        "pip_top_left",
        "pip_top_right",
        "split_screen",
        "split_left",
        "split_right",
        "split_top_graphic",
        "pip_graphic",
        "parallax_25d",
        "screen_zoom",
        "speaker_slide",
        "podcast_dual_cam",
        "dual_cam",
    ] = "fullscreen"
    usage_mode: Literal[
        "auto",
        "fullscreen",
        "framed_landscape",
        "overlay_texture",
        "pip",
        "split_top_graphic",
        "pip_graphic",
        "speaker_slide",
        "podcast_dual_cam",
        "dual_cam",
    ] = "auto"
    max_opacity: float = Field(1.0, ge=0.05, le=1.0)
    tilt_deg: float = Field(0.0, ge=-15.0, le=15.0)
    anchor_phrase: str | None = Field(None, max_length=120)
    key_phrase: str | None = Field(None, max_length=120)
    anchor_offset_sec: float = Field(0.0, ge=-5.0, le=5.0)


class MotionOverlay(BaseModel):
    template: Literal[
        "title_card",
        "stat_card",
        "callout",
        "split_label",
        "glow_statement",
        "numbered_card",
        "kinetic_slate",
        "borderless_glow",
        "sunburst_collage",
        "growth_bars_scene",
        "carousel_cards",
        "crt_monitor_frame",
        "hook_collage_opener",
        "glass_toast",
        "terminal_toast",
        "kinetic_callout_svg",
        "code_diff_scene",
    ] = "title_card"
    timeline_start: float = Field(0.0, ge=0.0)
    duration: float = Field(..., gt=0.2, le=15.0)
    headline: str = Field(..., max_length=90)
    subtext: str = Field("", max_length=140)
    accent_color: str = Field("#FFD600", pattern=r"^#[0-9A-Fa-f]{6}$")
    y_anchor: Literal["top", "middle", "bottom", "chest_glow", "fullscreen"] = "top"
    badge_text: str = Field("", max_length=16)
    word_timings: list[WordTimestamp] = Field(default_factory=list)
    image_paths: list[str] = Field(default_factory=list)
    tilt_deg: float = Field(0.0, ge=-15.0, le=15.0)
    anchor_phrase: str | None = Field(None, max_length=120)
    key_phrase: str | None = Field(None, max_length=120)
    anchor_offset_sec: float = Field(0.0, ge=-5.0, le=5.0)


class MusicKeyframe(BaseModel):
    timeline_at: float = Field(..., ge=0.0)
    volume_db: float = Field(-18.0, ge=-48.0, le=-3.0)


class MusicDropout(BaseModel):
    timeline_at: float = Field(..., ge=0.0)
    duration: float = Field(..., gt=0.0, le=10.0)
    attenuation_db: float = Field(-36.0, ge=-60.0, le=0.0)
    ramp_sec: float = Field(0.03, ge=0.0, le=0.5)


class SfxTrigger(BaseModel):
    sfx_name: str = Field(..., min_length=1, max_length=120)
    timeline_at: float = Field(0.0, ge=0.0)
    volume_db: float = Field(-11.0, ge=-30.0, le=0.0)
    anchor_phrase: str | None = Field(None, max_length=120)
    key_phrase: str | None = Field(None, max_length=120)
    anchor_offset_sec: float = Field(0.0, ge=-5.0, le=5.0)


class KeywordPopOverlay(BaseModel):
    """Two-tier ASS text overlay: small white line above large brand-accent line."""
    small_line: str = Field(..., min_length=1, max_length=60)
    accent_line: str = Field(..., min_length=1, max_length=40)
    timeline_start: float = Field(0.0, ge=0.0)
    duration: float = Field(1.6, gt=0.3, le=6.0)
    anchor_phrase: str | None = Field(None, max_length=120)
    key_phrase: str | None = Field(None, max_length=120)
    anchor_offset_sec: float = Field(0.0, ge=-5.0, le=5.0)
    accent_color: str | None = Field(None, pattern=r"^#[0-9A-Fa-f]{6}$")
    y_pct: float = Field(0.24, ge=0.14, le=0.68)


class TransitionOverlay(BaseModel):
    overlay_ref: str = Field(..., min_length=1, max_length=120)
    timeline_at: float = Field(0.0, ge=0.0)
    duration: float = Field(0.55, gt=0.15, le=1.6)
    opacity: float = Field(0.55, ge=0.1, le=0.95)


class EffectChoice(BaseModel):
    effect_name: str = Field(..., min_length=1, max_length=80)
    anchor_word: str = ""
    key_phrase: str | None = Field(None, max_length=120)
    timeline_at: float = Field(0.0, ge=0.0)
    duration: float = Field(1.0, gt=0.05, le=120.0)
    rationale: str = ""
    parameters: dict[str, Any] = Field(default_factory=dict)


class EditBlueprint(BaseModel):
    project_slug: str
    target_format: FormatType
    width: int = 1080
    height: int = 1920
    fps: Literal[30, 60] = 30
    cuts: list[EditCut] = Field(..., min_length=1)
    brolls: list[BrollOverlay] = Field(default_factory=list)
    motion_cards: list[MotionOverlay] = Field(default_factory=list)
    keyword_pops: list[KeywordPopOverlay] = Field(default_factory=list)
    transition_overlays: list[TransitionOverlay] = Field(default_factory=list)
    effects: list[EffectChoice] = Field(default_factory=list)
    cta_style: Literal["comment_keyword", "link_in_bio", "dm_keyword", "click_below", "none"] = "none"
    cta_keyword: str = ""
    draft_watermark: bool = False
    draft_watermark_text: str = "DRAFT - UNCLEARED ASSETS"
    sfx: list[SfxTrigger] = Field(default_factory=list)
    music_track: str | None = "ambient_bed"
    audio_mode: Literal["bake", "in_app", "both"] = "bake"
    music_duck_db: float = Field(-18.0, ge=-36.0, le=-6.0)
    music_keyframes: list[MusicKeyframe] = Field(default_factory=list)
    music_dropouts: list[MusicDropout] = Field(default_factory=list)
    ambient_track: str | None = None
    ambient_volume_db: float = Field(-32.0, ge=-48.0, le=-15.0)
    texture_overlay: str | None = None
    texture_overlay_opacity: float = Field(0.08, ge=0.0, le=0.75)
    caption_style: Literal["hormozi_pop", "clean_minimal", "editorial_box", "phrase_box", "selective_emphasis"] = "hormozi_pop"
    captions_on_broll_only: bool = False
    cover_burned_captions: bool | Literal["auto"] = "auto"
    use_grain_overlay: bool = False
    use_light_leak: bool = False
    beat_snap: bool = True
    watermark_zones: list[str] = Field(default_factory=list)
    unified_grade: Literal["none", "clean_creator", "moody_contrast", "warm_film", "cool_editorial", "desaturated_film"] = "clean_creator"
    film_grain_pct: float = Field(4.0, ge=0.0, le=10.0)
    master_10bit: bool = False
    hook_variant: str = "A"
    emphasis_words: list[str] = Field(default_factory=list)
    mentor_council: list[str] = Field(..., min_length=1, max_length=12)
    lead_editor: str
    creative_rationale: str = ""
    sensitive_client: bool = False

    @field_validator("target_format", mode="before")
    @classmethod
    def _validate_resolution_note(cls, val: Any) -> Any:
        return normalize_format_type(val)

    def validate_against_manifest(self, manifest: ProjectManifest) -> None:
        """Enforce strict asset existence, duration bounds, and 00_reference quarantine."""
        index = manifest.by_id()
        for cut in self.cuts:
            if cut.clip_id not in index:
                raise ValueError(f"Unknown cut clip_id '{cut.clip_id}' not found in manifest.")
            item = index[cut.clip_id]
            if item.category in {"reference", "brand", "competitor"} or item.relative_path.startswith("00_reference"):
                raise ValueError(
                    f"COPYRIGHT GUARD: Reference/client/competitor asset '{item.display_label()}' from 00_reference/ is strictly forbidden in rendered cuts."
                )
            if item.usage == "analysis_only":
                raise ValueError(
                    f"ANALYSIS_ONLY BLOCKED: Third-party / analysis_only asset '{item.display_label()}' is strictly forbidden in rendered cuts."
                )
            if item.duration_sec > 0 and cut.source_end > item.duration_sec + 0.15:
                raise ValueError(
                    f"Cut end {cut.source_end:.2f}s exceeds source duration {item.duration_sec:.2f}s for {item.display_label()}."
                )

        for broll in self.brolls:
            if broll.clip_id not in index:
                raise ValueError(f"Unknown broll clip_id '{broll.clip_id}' not found in manifest.")
            item = index[broll.clip_id]
            if item.category in {"reference", "brand", "competitor"} or item.relative_path.startswith("00_reference"):
                raise ValueError(
                    f"COPYRIGHT GUARD: Reference/client/competitor asset '{item.display_label()}' from 00_reference/ is strictly forbidden in B-roll overlays."
                )
            if item.usage == "analysis_only":
                raise ValueError(
                    f"ANALYSIS_ONLY BLOCKED: Third-party / analysis_only asset '{item.display_label()}' is strictly forbidden in B-roll overlays."
                )


def render_edit_summary(blueprint: EditBlueprint, manifest: ProjectManifest) -> str:
    """Create a human-readable edit summary translating internal IDs to original filenames."""
    index = manifest.by_id()
    unconfirmed_clients = sorted(
        {
            item.handle or item.clip_id
            for item in manifest.items
            if item.owner == "client" and not item.rights_confirmed
        }
    )
    lines = [
        f"# Edit Blueprint Summary: `{blueprint.project_slug}`",
        f"- **Format:** `{blueprint.target_format}` ({blueprint.width}x{blueprint.height} @ {blueprint.fps}fps)",
        f"- **Mentor Council (`<=12`, default 8 specialists):** {', '.join(blueprint.mentor_council)} (Lead Tie-Breaker: `{blueprint.lead_editor}`)",
        f"- **Caption Style:** `{blueprint.caption_style}` | **Music Bed:** `{blueprint.music_track or 'None'}` ({blueprint.music_duck_db} dB duck)",
    ]
    if unconfirmed_clients:
        lines.append(
            f"- **WARNING (Client Rights Unconfirmed):** Asset(s) `{', '.join(unconfirmed_clients)}` have `rights_confirmed: false`. Confirm in `clients/<slug>/RIGHTS.md` before final client delivery."
        )
    lines.extend([
        "",
        "## Primary Cuts",
    ])
    cursor = 0.0
    for idx, cut in enumerate(blueprint.cuts, start=1):
        label = index[cut.clip_id].display_label() if cut.clip_id in index else cut.clip_id
        out_dur = (cut.source_end - cut.source_start) / cut.speed
        lines.append(
            f"{idx}. `[{cursor:.2f}s - {cursor + out_dur:.2f}s]` **{label}** | src `{cut.source_start:.2f}s->{cut.source_end:.2f}s` "
            f"| speed `{cut.speed}x` | zoom `{cut.zoom_punch}` | trans `{cut.transition_in}`"
        )
        cursor += out_dur

    if blueprint.brolls:
        lines.append("\n## B-Roll Overlays")
        for idx, broll in enumerate(blueprint.brolls, start=1):
            label = index[broll.clip_id].display_label() if broll.clip_id in index else broll.clip_id
            lines.append(
                f"{idx}. `@ {broll.timeline_start:.2f}s ({broll.duration:.2f}s)` **{label}** | `{broll.placement}` | speed `{broll.speed}x`"
            )

    if blueprint.motion_cards:
        lines.append("\n## Motion Cards")
        for idx, card in enumerate(blueprint.motion_cards, start=1):
            lines.append(
                f"{idx}. `@ {card.timeline_start:.2f}s ({card.duration:.2f}s)` `{card.template}`: **{card.headline}** ({card.subtext})"
            )

    if blueprint.creative_rationale:
        lines.extend(["", "## Creative Rationale", blueprint.creative_rationale])
    return "\n".join(lines) + "\n"


def load_json_model(path: Path, model_cls: type[BaseModel]):
    return model_cls.model_validate(json.loads(path.read_text(encoding="utf-8")))
