"""Audio beat grid, spectral onset, and vocal emphasis peak detection without heavy external dependencies."""

from __future__ import annotations

import json
import math
import subprocess
from pathlib import Path
from typing import Any

import numpy as np

from .config import EditorConfig, atomic_write_text
from .schemas import ProjectManifest


def extract_pcm_mono(
    media_path: Path,
    cfg: EditorConfig,
    *,
    sr: int = 16000,
    max_sec: float = 90.0,
) -> tuple[np.ndarray, int]:
    """Decode audio track via FFmpeg directly into mono float32 samples in [-1, 1]."""
    ff = cfg.ffmpeg_bin
    if not ff or not media_path.exists():
        return np.zeros(0, dtype=np.float32), sr
    proc = subprocess.run(
        [
            str(ff),
            "-v",
            "error",
            "-i",
            str(media_path),
            "-vn",
            "-ac",
            "1",
            "-ar",
            str(sr),
            "-t",
            f"{max_sec:.1f}",
            "-f",
            "s16le",
            "pipe:1",
        ],
        capture_output=True,
        timeout=45,
        check=False,
    )
    if proc.returncode != 0 or not proc.stdout:
        return np.zeros(0, dtype=np.float32), sr
    raw = np.frombuffer(proc.stdout, dtype=np.int16).astype(np.float32) / 32768.0
    return raw, sr


def detect_audio_beats_and_onsets(
    media_path: Path,
    cfg: EditorConfig,
    *,
    max_sec: float = 90.0,
) -> dict[str, Any]:
    """
    Detect vocal/music onset peaks, estimate dominant tempo (BPM), and generate a beat_grid_sec
    for snapping cuts, SFX, and pop-ups cleanly on beat without heavy librosa requirements.
    """
    samples, sr = extract_pcm_mono(media_path, cfg, sr=16000, max_sec=max_sec)
    if samples.size < sr // 2:
        return {
            "duration_sec": 0.0,
            "estimated_bpm": 120.0,
            "beat_grid_sec": [],
            "onset_times_sec": [],
            "peak_energy_times": [],
        }

    dur = round(float(samples.size) / sr, 3)
    hop = int(0.020 * sr)  # 20ms frames -> 50 Hz envelope
    n_frames = len(samples) // hop
    if n_frames < 8:
        return {
            "duration_sec": dur,
            "estimated_bpm": 120.0,
            "beat_grid_sec": [],
            "onset_times_sec": [],
            "peak_energy_times": [],
        }

    frames = samples[: n_frames * hop].reshape(n_frames, hop)
    rms = np.sqrt(np.mean(frames * frames, axis=1) + 1e-10)

    # Positive energy flux (onset curve)
    flux = np.maximum(0.0, np.diff(rms, prepend=rms[0]))
    fps_env = sr / float(hop)  # 50.0

    # Adaptive local threshold across ~0.7s neighborhood
    win = 17
    onsets: list[float] = []
    min_gap = int(0.22 * fps_env)
    last_idx = -min_gap
    for i in range(1, n_frames - 1):
        lo = max(0, i - win)
        hi = min(n_frames, i + win + 1)
        nb = flux[lo:hi]
        thresh = float(np.median(nb) + 1.45 * np.std(nb) + 0.004)
        if flux[i] > thresh and flux[i] >= flux[i - 1] and flux[i] >= flux[i + 1]:
            if (i - last_idx) >= min_gap:
                onsets.append(round(i / fps_env, 3))
                last_idx = i

    # Dominant beat interval in [75, 175] BPM via normalized autocorrelation of flux
    f_norm = flux - np.mean(flux)
    bpm = 120.0
    if float(np.std(f_norm)) > 1e-6:
        ac = np.correlate(f_norm, f_norm, mode="full")[n_frames - 1 :]
        min_lag = max(1, int(round((60.0 / 175.0) * fps_env)))
        max_lag = min(len(ac) - 1, int(round((60.0 / 75.0) * fps_env)))
        if max_lag > min_lag:
            best_lag = min_lag + int(np.argmax(ac[min_lag : max_lag + 1]))
            period_sec = best_lag / fps_env
            bpm = round(60.0 / max(0.3, period_sec), 1)

    beat_step = 60.0 / max(60.0, bpm)
    phase_offset = onsets[0] % beat_step if onsets else 0.0
    beat_grid: list[float] = []
    t_cur = round(phase_offset, 3)
    while t_cur <= dur:
        beat_grid.append(round(t_cur, 3))
        t_cur += beat_step

    # Strongest speech/downbeat accent peaks (top RMS pulses separated by >= 1.2s)
    order = np.argsort(rms)[::-1]
    peaks: list[float] = []
    for idx in order:
        ts = round(float(idx) / fps_env, 3)
        if all(abs(ts - p) >= 1.2 for p in peaks):
            peaks.append(ts)
        if len(peaks) >= 12:
            break
    peaks.sort()

    return {
        "duration_sec": dur,
        "estimated_bpm": bpm,
        "beat_grid_sec": beat_grid,
        "onset_times_sec": onsets,
        "peak_energy_times": peaks,
    }


def snap_to_nearest_beat(t: float, beat_grid: list[float], *, max_shift: float = 0.14) -> float:
    """Snap timestamp `t` to the nearest beat grid point when within `max_shift` seconds."""
    if not beat_grid or max_shift <= 0:
        return round(t, 3)
    nearest = min(beat_grid, key=lambda b: abs(b - t))
    if abs(nearest - t) <= max_shift:
        return round(nearest, 3)
    return round(t, 3)


def analyze_project_audio_beats(
    manifest: ProjectManifest,
    project_dir: Path,
    cfg: EditorConfig,
) -> dict[str, Any]:
    """Compute beat & speech onset grids for all raw/audio items and save `02_index/audio_beats.json`."""
    results: dict[str, dict[str, Any]] = {}
    for item in manifest.items:
        if item.category in {"raw", "audio"} and item.has_audio:
            src = project_dir / item.relative_path
            if src.exists():
                results[item.clip_id] = detect_audio_beats_and_onsets(src, cfg)

    out_path = project_dir / "02_index" / "audio_beats.json"
    out_path.parent.mkdir(parents=True, exist_ok=True)
    atomic_write_text(out_path, json.dumps(results, indent=2))
    return results
