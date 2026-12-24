"""Universal Dynamic Director Gate (`02_analysis/director_bible.json`).

Codifies the 4 Director Calls (Camera, Light/Palette, Motion Easing, Sound) as
composable per-beat functions rather than static hardcoded rules.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from .config import atomic_write_text

STYLE_PROFILES: dict[str, dict[str, Any]] = {
    "talkinghead_pro": {
        "max_hold_sec": 3.0,
        "hook_cut_sec": 1.5,
        "target_lufs": -14.5,
        "lut": "cinema_warm.cube",
        "key_light": {"temp_k": 3600, "role": "warm_key"},
        "rim_light": {"color": "#38BDF8", "role": "cool_rim"},
        "camera_push_range": [1.0, 1.08],
        "j_cut_ms": 200,
        "whip_frames": 4,
    },
    "cinematic_editorial": {
        "max_hold_sec": 1.8,
        "hook_cut_sec": 0.45,
        "target_lufs": -15.0,
        "lut": "cinema_warm.cube",
        "key_light": {"temp_k": 3400, "role": "warm_key"},
        "rim_light": {"color": "#60A5FA", "role": "cool_rim"},
        "camera_push_range": [1.0, 1.06],
        "j_cut_ms": 250,
        "whip_frames": 4,
    },
    "beat_montage": {
        "max_hold_sec": 0.85,
        "hook_cut_sec": 0.5,
        "target_lufs": -14.1,
        "lut": "cinema_cool.cube",
        "key_light": {"temp_k": 4200, "role": "crisp_key"},
        "rim_light": {"color": "#F59E0B", "role": "amber_rim"},
        "camera_push_range": [1.0, 1.12],
        "j_cut_ms": 0,
        "whip_frames": 3,
    },
    "docu_3d": {
        "max_hold_sec": 4.0,
        "hook_cut_sec": 1.8,
        "target_lufs": -14.5,
        "lut": "cinema_cool.cube",
        "key_light": {"temp_k": 4000, "role": "studio_key"},
        "rim_light": {"color": "#38BDF8", "role": "cool_rim"},
        "camera_push_range": [1.0, 1.05],
        "j_cut_ms": 300,
        "whip_frames": 5,
    },
}

EASING_BY_ROLE: dict[str, dict[str, Any]] = {
    "entrance": {"curve": "cubic-bezier(0.16, 1, 0.3, 1)", "name": "ease_out", "stagger_frames": 4},
    "exit": {"curve": "cubic-bezier(0.7, 0, 0.84, 0)", "name": "ease_in", "stagger_frames": 0},
    "ui_card": {"type": "spring", "damping": 12, "stiffness": 165, "overshoot": True},
    "impact": {"type": "spring", "damping": 10, "stiffness": 220, "hit_stop_frames": 5},
}


def resolve_beat_direction(
    beat_idx: int,
    text: str,
    start_sec: float,
    end_sec: float,
    *,
    style: str = "talkinghead_pro",
    is_hook: bool = False,
    is_turn: bool = False,
    is_cta: bool = False,
) -> dict[str, Any]:
    """Dynamically compute Camera, Light, Motion, and Sound functions for one beat."""
    prof = STYLE_PROFILES.get(style, STYLE_PROFILES["talkinghead_pro"])
    dur = max(0.25, round(end_sec - start_sec, 3))

    if is_hook:
        motion = dict(EASING_BY_ROLE["impact"], entry="ease_out", anticipation_frames=3)
        sfx = "whoosh.wav"
    elif is_turn:
        motion = dict(EASING_BY_ROLE["ui_card"], entry="ease_out", anticipation_frames=4)
        sfx = "bass_drop.wav"
    elif is_cta:
        motion = dict(EASING_BY_ROLE["ui_card"], entry="ease_out", anticipation_frames=2)
        sfx = "pop.wav"
    else:
        motion = dict(EASING_BY_ROLE["entrance"], exit=EASING_BY_ROLE["exit"])
        sfx = "sub_hit.wav" if beat_idx % 2 == 0 else "ui_click.wav"

    return {
        "beat_index": beat_idx,
        "start_sec": round(start_sec, 3),
        "end_sec": round(end_sec, 3),
        "duration_sec": dur,
        "camera": {
            "mode": "slow_push_in",
            "scale_range": prof["camera_push_range"],
            "j_cut_ms": 0 if is_hook else prof["j_cut_ms"],
            "entry_whip_frames": 0 if is_hook else prof["whip_frames"],
        },
        "light_palette": {
            "key": prof["key_light"],
            "rim": prof["rim_light"],
            "lut": prof["lut"],
        },
        "motion": motion,
        "sound": {
            "sfx": sfx,
            "pre_beat_music_dropout_sec": 0.40 if is_turn else 0.0,
            "one_sound_per_action": True,
        },
        "avoid": ["linear_tween", "static_hold", "uniform_flat_lighting"],
    }


def build_director_bible(
    segments: list[dict[str, Any]],
    *,
    style: str = "talkinghead_pro",
    format_type: str = "format_1_shorts",
) -> dict[str, Any]:
    """Generate a complete `director_bible.json` from transcript/beat segments."""
    prof = STYLE_PROFILES.get(style, STYLE_PROFILES["talkinghead_pro"])
    beats: list[dict[str, Any]] = []
    n = len(segments)
    for idx, seg in enumerate(segments):
        txt = str(seg.get("text") or "")
        s0 = float(seg.get("start") or 0.0)
        s1 = float(seg.get("end") or (s0 + 2.0))
        low = txt.lower()
        is_hook = idx == 0
        is_cta = idx == n - 1 or any(k in low for k in ("comment", "link", "dm ", "follow"))
        is_turn = not is_hook and not is_cta and any(k in low for k in ("but ", "here is", "instead", "framework", "secret"))
        beats.append(
            resolve_beat_direction(
                idx,
                txt,
                s0,
                s1,
                style=style,
                is_hook=is_hook,
                is_turn=is_turn,
                is_cta=is_cta,
            )
        )
    return {
        "schema_version": 1,
        "style": style,
        "format_type": format_type,
        "target_lufs": prof["target_lufs"],
        "max_hold_sec": prof["max_hold_sec"],
        "hook_cut_sec": prof["hook_cut_sec"],
        "beats": beats,
    }


def write_director_bible(project_dir: Path, bible: dict[str, Any]) -> Path:
    out_p = project_dir / "02_analysis" / "director_bible.json"
    out_p.parent.mkdir(parents=True, exist_ok=True)
    atomic_write_text(out_p, json.dumps(bible, indent=2))
    return out_p
