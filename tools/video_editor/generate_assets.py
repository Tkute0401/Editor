"""Generate CC0 procedural audio SFX & subtle background stem in assets_default/."""

from __future__ import annotations

import math
import os
import random
import shutil
import struct
import urllib.request
import wave
from pathlib import Path

ASSETS_DIR = Path(__file__).resolve().parent / "assets_default"
SAMPLE_RATE = 44100

OFL_FONTS: tuple[tuple[str, str, str], ...] = (
    (
        "Inter[opsz,wght].ttf",
        "Inter",
        "https://raw.githubusercontent.com/google/fonts/main/ofl/inter/Inter%5Bopsz%2Cwght%5D.ttf",
    ),
    (
        "Montserrat[wght].ttf",
        "Montserrat",
        "https://raw.githubusercontent.com/google/fonts/main/ofl/montserrat/Montserrat%5Bwght%5D.ttf",
    ),
    (
        "Anton-Regular.ttf",
        "Anton",
        "https://raw.githubusercontent.com/google/fonts/main/ofl/anton/Anton-Regular.ttf",
    ),
    (
        "NotoSansDevanagari[wdth,wght].ttf",
        "Noto Sans Devanagari",
        "https://raw.githubusercontent.com/google/fonts/main/ofl/notosansdevanagari/NotoSansDevanagari%5Bwdth%2Cwght%5D.ttf",
    ),
)


def ensure_ofl_fonts(fonts_dir: Path | None = None) -> dict[str, Path]:
    """Download official SIL OFL-1.1 fonts into `<storage_root>/fonts` and write `FONTS.md`."""
    if fonts_dir is None:
        from .config import load_config

        fonts_dir = load_config().storage_root / "fonts"
    fonts_dir.mkdir(parents=True, exist_ok=True)
    out: dict[str, Path] = {}
    lines = [
        "# Official SIL Open Font License (OFL-1.1) Fonts",
        "",
        "| File | Family | License | Source |",
        "|---|---|---|---|",
    ]
    for fname, family, url in OFL_FONTS:
        dst = fonts_dir / fname
        if not dst.is_file() or dst.stat().st_size < 10_000:
            tmp = dst.with_suffix(".ttf.tmp")
            try:
                req = urllib.request.Request(url, headers={"User-Agent": "DigitalSupremacySetup/1.0"})
                with urllib.request.urlopen(req, timeout=30) as resp:
                    tmp.write_bytes(resp.read())
                tmp.replace(dst)
            except Exception:
                tmp.unlink(missing_ok=True)
        if dst.is_file():
            out[fname] = dst
        lines.append(f"| `{fname}` | {family} | `OFL-1.1` | {url} |")
    md_path = fonts_dir / "FONTS.md"
    md_path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    out["FONTS.md"] = md_path
    return out


def _write_wav(path: Path, samples: list[float]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp_path = path.with_suffix(".wav.tmp")
    with wave.open(str(tmp_path), "wb") as wf:
        wf.setnchannels(1)
        wf.setsampwidth(2)
        wf.setframerate(SAMPLE_RATE)
        frames = bytearray()
        for s in samples:
            clamped = max(-0.98, min(0.98, s))
            frames.extend(struct.pack("<h", int(clamped * 32767)))
        wf.writeframes(bytes(frames))
    tmp_path.replace(path)


def _synth_whoosh(duration: float = 0.36) -> list[float]:
    """Soft filtered brown/pink-noise air rush (organic swoosh, no harsh sine sweep)."""
    n = int(SAMPLE_RATE * duration)
    out: list[float] = []
    rng = random.Random(11)
    brown = 0.0
    prev = 0.0
    for i in range(n):
        frac = i / max(1, n)
        w = rng.uniform(-1.0, 1.0)
        brown = max(-1.0, min(1.0, brown * 0.96 + w * 0.14))
        env = math.sin(math.pi * frac) ** 1.8
        alpha = 0.18 + 0.55 * env
        lp = prev + alpha * (brown - prev)
        hp = brown - lp * 0.65
        prev = lp
        out.append(hp * env * 0.42)
    return out


def _synth_riser(duration: float = 1.0) -> list[float]:
    """Subtle breathy noise swell + soft warm sub resonance."""
    n = int(SAMPLE_RATE * duration)
    out: list[float] = []
    rng = random.Random(22)
    lp = 0.0
    phase = 0.0
    for i in range(n):
        frac = i / max(1, n)
        w = rng.uniform(-1.0, 1.0)
        lp = lp + (0.04 + 0.35 * (frac ** 2)) * (w - lp)
        freq = 68.0 + 95.0 * (frac ** 1.6)
        phase += 2 * math.pi * freq / SAMPLE_RATE
        env = (frac ** 2.4) * (1.0 - max(0.0, (frac - 0.90) / 0.10))
        out.append((0.72 * lp + 0.28 * math.sin(phase)) * env * 0.48)
    return out


def _synth_pop(duration: float = 0.09) -> list[float]:
    """Warm muffled muted-bubble thump without piercing chirp."""
    n = int(SAMPLE_RATE * duration)
    out: list[float] = []
    phase = 0.0
    for i in range(n):
        frac = i / max(1, n)
        freq = 320.0 - 180.0 * frac
        phase += 2 * math.pi * freq / SAMPLE_RATE
        env = math.exp(-26.0 * frac) * math.sin(math.pi * min(1.0, frac * 10.0))
        out.append(math.sin(phase) * env * 0.42)
    return out


def _synth_bass_drop(duration: float = 0.65) -> list[float]:
    n = int(SAMPLE_RATE * duration)
    out: list[float] = []
    phase = 0.0
    for i in range(n):
        frac = i / n
        freq = 110.0 * math.exp(-2.1 * frac) + 36.0
        phase += 2 * math.pi * freq / SAMPLE_RATE
        env = math.exp(-4.2 * frac) * min(1.0, frac * 40.0)
        out.append(math.sin(phase) * env * 0.75)
    return out


def _synth_ambient_bed(duration: float = 12.0) -> list[float]:
    n = int(SAMPLE_RATE * duration)
    out: list[float] = []
    roots = (130.81, 164.81, 196.00, 246.94)  # Cmaj7 pad
    for i in range(n):
        t = i / SAMPLE_RATE
        pulse = 0.72 + 0.28 * math.sin(2 * math.pi * 2.0 * t)
        fade_in = min(1.0, t / 0.8)
        fade_out = min(1.0, (duration - t) / 0.8)
        chord = sum(math.sin(2 * math.pi * f * t) for f in roots) / len(roots)
        out.append(chord * pulse * fade_in * fade_out * 0.22)
    return out


def _synth_shutter(duration: float = 0.12) -> list[float]:
    """Crisp dual-blade mechanical camera shutter transient."""
    n = int(SAMPLE_RATE * duration)
    out = [0.0] * n
    rng = random.Random(101)
    for pulse_start in (0.002, 0.036):
        p_idx = int(pulse_start * SAMPLE_RATE)
        p_len = int(0.018 * SAMPLE_RATE)
        for j in range(p_len):
            if p_idx + j < n:
                env = math.exp(-j / (0.004 * SAMPLE_RATE))
                click = math.sin(2 * math.pi * 2400.0 * (j / SAMPLE_RATE)) * 0.35 + rng.uniform(-0.65, 0.65)
                out[p_idx + j] += click * env * 0.72
    return out


def _synth_sub_hit(duration: float = 0.45) -> list[float]:
    """Punchy cinematic sub-bass impact with subtle initial tick."""
    n = int(SAMPLE_RATE * duration)
    out: list[float] = []
    phase = 0.0
    rng = random.Random(202)
    for i in range(n):
        frac = i / n
        freq = 135.0 * math.exp(-3.4 * frac) + 38.0
        phase += 2 * math.pi * freq / SAMPLE_RATE
        body = math.tanh(math.sin(phase) * 1.6) * math.exp(-5.0 * frac) * min(1.0, frac * 60.0)
        tick = rng.uniform(-0.25, 0.25) * math.exp(-70.0 * frac)
        out.append((body * 0.82) + tick)
    return out


def _synth_paper_flip(duration: float = 0.19) -> list[float]:
    """Soft tactile paper/cutout card slide & flutter."""
    n = int(SAMPLE_RATE * duration)
    out: list[float] = []
    rng = random.Random(303)
    prev = 0.0
    for i in range(n):
        frac = i / n
        w = rng.uniform(-1.0, 1.0)
        # Simple high-pass-ish + low-pass band feel via difference + smoothing
        lp = 0.65 * prev + 0.35 * w
        hp = w - lp
        prev = lp
        env = math.sin(math.pi * frac) ** 1.3 * (0.65 + 0.35 * math.sin(2 * math.pi * 16.0 * (i / SAMPLE_RATE)))
        out.append(hp * env * 0.62)
    return out


def _synth_ui_click(duration: float = 0.055) -> list[float]:
    """Soft muted mechanical tap without piercing high treble ring."""
    n = int(SAMPLE_RATE * duration)
    out: list[float] = []
    rng = random.Random(404)
    lp = 0.0
    for i in range(n):
        frac = i / max(1, n)
        t = i / SAMPLE_RATE
        lp = 0.72 * lp + 0.28 * rng.uniform(-1.0, 1.0)
        tone = 0.55 * math.sin(2 * math.pi * 640.0 * t) + 0.45 * lp
        env = math.exp(-52.0 * frac) * min(1.0, frac * 70.0)
        out.append(tone * env * 0.38)
    return out


def _synth_tape_stop(duration: float = 0.45) -> list[float]:
    """Analog tape-stop pitch drop with warm low-pass roll-off."""
    n = int(SAMPLE_RATE * duration)
    out: list[float] = []
    phase = 0.0
    for i in range(n):
        frac = i / max(1, n)
        freq = 320.0 * ((1.0 - frac * 0.88) ** 2.2)
        phase += 2.0 * math.pi * freq / SAMPLE_RATE
        env = math.sin(math.pi * min(1.0, frac * 1.1)) * (1.0 - frac * 0.65)
        out.append((0.65 * math.sin(phase) + 0.25 * math.sin(phase * 0.5)) * env * 0.42)
    return out


def _synth_glitch_zap(duration: float = 0.22) -> list[float]:
    """Crisp micro-digital FM zap for RGB glitch / tech transitions."""
    n = int(SAMPLE_RATE * duration)
    out: list[float] = []
    for i in range(n):
        frac = i / max(1, n)
        t = i / SAMPLE_RATE
        mod = math.sin(2.0 * math.pi * 95.0 * t) * 420.0 * (1.0 - frac)
        sig = math.sin(2.0 * math.pi * (820.0 - 520.0 * frac) * t + mod * 0.015)
        env = math.exp(-14.0 * frac) * min(1.0, frac * 40.0)
        out.append(sig * env * 0.40)
    return out


def _synth_tension_swell(duration: float = 1.6) -> list[float]:
    """Warm sub-harmonic tension swell leading into a topic reveal."""
    n = int(SAMPLE_RATE * duration)
    out: list[float] = []
    for i in range(n):
        frac = i / max(1, n)
        t = i / SAMPLE_RATE
        env = (frac ** 2.1) * math.exp(-8.0 * max(0.0, frac - 0.88))
        s = (
            0.55 * math.sin(2.0 * math.pi * 65.41 * t)
            + 0.30 * math.sin(2.0 * math.pi * 98.0 * t)
            + 0.15 * math.sin(2.0 * math.pi * 130.81 * t)
        )
        out.append(s * env * 0.44)
    return out


def _synth_swoosh_deep(duration: float = 0.38) -> list[float]:
    """Deep chest-warm air swoosh for whip pans & camera moves."""
    n = int(SAMPLE_RATE * duration)
    out: list[float] = []
    rng = random.Random(707)
    lp = 0.0
    for i in range(n):
        frac = i / max(1, n)
        t = i / SAMPLE_RATE
        lp = 0.88 * lp + 0.12 * rng.uniform(-1.0, 1.0)
        sub = math.sin(2.0 * math.pi * (140.0 - 75.0 * frac) * t)
        env = math.sin(math.pi * frac) ** 1.25
        out.append((0.65 * lp + 0.35 * sub) * env * 0.48)
    return out


def _synth_tech_pulse_bed(duration: float = 12.0) -> list[float]:
    """Subtle 120-BPM muted tech pulse bed for fast-paced Reels."""
    n = int(SAMPLE_RATE * duration)
    out: list[float] = []
    beat_sec = 0.5
    for i in range(n):
        t = i / SAMPLE_RATE
        b_pos = (t % beat_sec) / beat_sec
        pulse = math.exp(-10.0 * b_pos) * 0.38
        pad = 0.50 * math.sin(2.0 * math.pi * 110.0 * t) + 0.25 * math.sin(2.0 * math.pi * 164.81 * t)
        fade = min(1.0, t / 0.4, max(0.0, (duration - t) / 0.4))
        out.append((pad * (0.45 + pulse)) * fade * 0.16)
    return out


def _synth_cinematic_tension_bed(duration: float = 12.0) -> list[float]:
    """Low-key dark cinematic drone bed for storytelling & finance hooks."""
    n = int(SAMPLE_RATE * duration)
    out: list[float] = []
    for i in range(n):
        t = i / SAMPLE_RATE
        lfo = 0.5 + 0.5 * math.sin(2.0 * math.pi * 0.25 * t)
        drone = (
            0.55 * math.sin(2.0 * math.pi * 73.42 * t)
            + 0.30 * math.sin(2.0 * math.pi * 110.0 * t)
            + 0.15 * math.sin(2.0 * math.pi * 146.83 * t) * lfo
        )
        fade = min(1.0, t / 0.5, max(0.0, (duration - t) / 0.5))
        out.append(drone * fade * 0.16)
    return out


def _overlay_dims_match(path: Path, expected_w: int, expected_h: int) -> bool:
    """Return True if `path` exists, opens cleanly via OpenCV, and matches exact `(expected_w, expected_h)`."""
    if not path.is_file() or path.stat().st_size < 1024:
        return False
    try:
        import cv2

        cap = cv2.VideoCapture(str(path))
        if not cap.isOpened():
            return False
        w = int(round(cap.get(cv2.CAP_PROP_FRAME_WIDTH) or 0))
        h = int(round(cap.get(cv2.CAP_PROP_FRAME_HEIGHT) or 0))
        n = int(round(cap.get(cv2.CAP_PROP_FRAME_COUNT) or 0))
        cap.release()
        return (w == expected_w) and (h == expected_h) and (n >= 24)
    except Exception:
        return False


def _render_light_leak_mp4(out_path: Path, w: int, h: int) -> None:
    import cv2
    import numpy as np

    fps, n_frames = 30, 54
    tmp = out_path.with_name(f"{out_path.stem}.tmp.mp4")
    writer = cv2.VideoWriter(str(tmp), cv2.VideoWriter_fourcc(*"mp4v"), fps, (w, h))
    yy, xx = np.mgrid[0:h, 0:w].astype(np.float32)
    xn = xx / float(w)
    yn = yy / float(h)
    for idx in range(n_frames):
        t = idx / float(max(1, n_frames - 1))
        bell = math.sin(math.pi * t) ** 1.4
        cx = 0.15 + 0.78 * t
        cy = 0.35 + 0.25 * math.sin(2 * math.pi * t)
        d1 = np.exp(-(((xn - cx) ** 2) / 0.14 + ((yn - cy) ** 2) / 0.22))
        d2 = np.exp(-(((xn - (1.0 - cx * 0.7)) ** 2) / 0.18 + ((yn - 0.72) ** 2) / 0.20))
        glow = np.clip((d1 * 0.95 + d2 * 0.55) * bell, 0.0, 1.0)
        frame = np.zeros((h, w, 3), dtype=np.uint8)
        frame[..., 2] = np.clip(glow * 255.0, 0, 255).astype(np.uint8)
        frame[..., 1] = np.clip(glow * 145.0, 0, 255).astype(np.uint8)
        frame[..., 0] = np.clip(glow * 48.0, 0, 255).astype(np.uint8)
        writer.write(frame)
    writer.release()
    if tmp.exists():
        os.replace(tmp, out_path)


def _render_film_grain_mp4(out_path: Path, w: int, h: int) -> None:
    import cv2
    import numpy as np

    fps, n_frames = 24, 48
    tmp = out_path.with_name(f"{out_path.stem}.tmp.mp4")
    writer = cv2.VideoWriter(str(tmp), cv2.VideoWriter_fourcc(*"mp4v"), fps, (w, h))
    rng = np.random.default_rng(77)
    for _ in range(n_frames):
        noise = rng.normal(128.0, 14.0, size=(h, w)).clip(0, 255).astype(np.uint8)
        frame = np.repeat(noise[..., None], 3, axis=2)
        writer.write(frame)
    writer.release()
    if tmp.exists():
        os.replace(tmp, out_path)


def _build_overlay_videos(overlays_dir: Path) -> dict[str, Path]:
    """Create procedural native 1080x1920 & 1920x1080 light-leak & 35mm film grain overlay MP4s."""
    overlays_dir.mkdir(parents=True, exist_ok=True)
    results: dict[str, Path] = {}

    try:
        import cv2  # noqa: F401
        import numpy as np  # noqa: F401
    except ImportError:
        return results

    specs = (
        ("light_leak_warm", overlays_dir / "light_leak_warm.mp4", 1080, 1920, _render_light_leak_mp4),
        ("light_leak_warm_16x9", overlays_dir / "light_leak_warm_16x9.mp4", 1920, 1080, _render_light_leak_mp4),
        ("film_grain_subtle", overlays_dir / "film_grain_subtle.mp4", 1080, 1920, _render_film_grain_mp4),
        ("film_grain_subtle_16x9", overlays_dir / "film_grain_subtle_16x9.mp4", 1920, 1080, _render_film_grain_mp4),
    )
    for key, out_p, tw, th, fn in specs:
        if not _overlay_dims_match(out_p, tw, th):
            fn(out_p, tw, th)
        if out_p.exists():
            results[key] = out_p
    return results


def ensure_default_assets() -> dict[str, Path]:
    """Create CC0 procedural SFX/music WAVs and ensure a usable fallback font exists."""
    sfx_dir = ASSETS_DIR / "sfx"
    music_dir = ASSETS_DIR / "music"
    fonts_dir = ASSETS_DIR / "fonts"
    fonts_dir.mkdir(parents=True, exist_ok=True)

    targets = {
        "whoosh": (sfx_dir / "whoosh.wav", _synth_whoosh),
        "riser": (sfx_dir / "riser.wav", _synth_riser),
        "pop": (sfx_dir / "pop.wav", _synth_pop),
        "bass_drop": (sfx_dir / "bass_drop.wav", _synth_bass_drop),
        "shutter": (sfx_dir / "shutter.wav", _synth_shutter),
        "sub_hit": (sfx_dir / "sub_hit.wav", _synth_sub_hit),
        "paper_flip": (sfx_dir / "paper_flip.wav", _synth_paper_flip),
        "ui_click": (sfx_dir / "ui_click.wav", _synth_ui_click),
        "tape_stop": (sfx_dir / "tape_stop.wav", _synth_tape_stop),
        "glitch_zap": (sfx_dir / "glitch_zap.wav", _synth_glitch_zap),
        "tension_swell": (sfx_dir / "tension_swell.wav", _synth_tension_swell),
        "swoosh_deep": (sfx_dir / "swoosh_deep.wav", _synth_swoosh_deep),
        "ambient_bed": (music_dir / "ambient_bed.wav", _synth_ambient_bed),
        "tech_pulse_bed": (music_dir / "tech_pulse_bed.wav", _synth_tech_pulse_bed),
        "cinematic_tension_bed": (music_dir / "cinematic_tension_bed.wav", _synth_cinematic_tension_bed),
    }
    created: dict[str, Path] = {}
    sfx_v2_marker = sfx_dir / ".organic_v2"
    refresh_sfx = not sfx_v2_marker.exists()
    sfx_dir.mkdir(parents=True, exist_ok=True)
    for key, (path, synth_fn) in targets.items():
        if not path.exists() or (refresh_sfx and path.parent == sfx_dir):
            _write_wav(path, synth_fn())
        created[key] = path
    if refresh_sfx:
        sfx_v2_marker.write_text("v2-organic-sfx", encoding="utf-8")
    created.update(_build_overlay_videos(ASSETS_DIR / "overlays"))

    # Copy a crisp bold Windows system sans font locally for predictable relative fontsdir=
    win_fonts = Path("C:/Windows/Fonts")
    fallback_font = fonts_dir / "default_bold.ttf"
    if not fallback_font.exists() and win_fonts.exists():
        for candidate in ("arialbd.ttf", "segoeuib.ttf", "calibrib.ttf", "arial.ttf"):
            src = win_fonts / candidate
            if src.exists():
                shutil.copy2(src, fallback_font)
                break
    if fallback_font.exists():
        created["default_font"] = fallback_font
    try:
        ofl = ensure_ofl_fonts()
        created.update({f"ofl_{k}": v for k, v in ofl.items()})
    except Exception:
        import logging
        logging.getLogger(__name__).warning('Optional OFL font provisioning failed', exc_info=True)
    return created


if __name__ == "__main__":
    result = ensure_default_assets()
    for name, path in result.items():
        print(f"{name}: {path}")
