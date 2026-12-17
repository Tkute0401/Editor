"""Acoustic multicam synchronization via FFT cross-correlation of 8kHz mono PCM audio."""

from __future__ import annotations

import json
import subprocess
from pathlib import Path
from typing import Any

import numpy as np

from .config import EditorConfig, atomic_write_text


def _extract_pcm_8k(media_path: Path, ffmpeg_bin: Path, max_sec: float = 120.0) -> np.ndarray:
    cmd = [
        str(ffmpeg_bin),
        "-y",
        "-t",
        f"{max_sec:.2f}",
        "-i",
        str(media_path),
        "-vn",
        "-ac",
        "1",
        "-ar",
        "8000",
        "-f",
        "f32le",
        "pipe:1",
    ]
    res = subprocess.run(cmd, check=True, capture_output=True)
    return np.frombuffer(res.stdout, dtype=np.float32)


def compute_audio_offset_sec(
    ref_audio: np.ndarray,
    target_audio: np.ndarray,
    *,
    sample_rate: int = 8000,
    envelope_hop: int = 80,
) -> dict[str, Any]:
    """
    Compute the time offset (in seconds) to align `target_audio` onto `ref_audio` using
    energy-envelope FFT cross-correlation + confidence z-score.
    Positive offset means `target_audio` starts later than `ref_audio`.
    """
    if len(ref_audio) < envelope_hop * 4 or len(target_audio) < envelope_hop * 4:
        return {"offset_sec": 0.0, "confidence_z": 0.0, "method": "insufficient_audio"}

    def _env(sig: np.ndarray) -> np.ndarray:
        n = (len(sig) // envelope_hop) * envelope_hop
        if n <= 0:
            return np.zeros(1, dtype=np.float64)
        frames = np.abs(sig[:n]).reshape(-1, envelope_hop).mean(axis=1).astype(np.float64)
        std = float(frames.std())
        return (frames - frames.mean()) / std if std > 1e-9 else np.zeros_like(frames)

    e_ref = _env(ref_audio)
    e_tgt = _env(target_audio)
    n_fft = 1 << int(np.ceil(np.log2(len(e_ref) + len(e_tgt))))
    corr = np.fft.irfft(np.fft.rfft(e_ref, n=n_fft) * np.conj(np.fft.rfft(e_tgt, n=n_fft)), n=n_fft)

    # Shift zero-lag to center
    half = n_fft // 2
    corr_shifted = np.concatenate([corr[half:], corr[:half]])
    lags = np.arange(-half, half)

    peak_idx = int(np.argmax(corr_shifted))
    peak_lag = int(lags[peak_idx])
    peak_val = float(corr_shifted[peak_idx])
    corr_std = float(corr_shifted.std())
    z_score = (peak_val - float(corr_shifted.mean())) / corr_std if corr_std > 1e-9 else 0.0
    offset_sec = round(peak_lag * (envelope_hop / float(sample_rate)), 4)

    return {
        "offset_sec": offset_sec,
        "confidence_z": round(z_score, 2),
        "method": "fft_envelope_xcorr",
    }


def sync_multicam_clips(
    ref_path: Path,
    cam_paths: list[Path],
    cfg: EditorConfig,
    *,
    out_json: Path | None = None,
    max_sec: float = 120.0,
) -> dict[str, Any]:
    """Align 1+ camera/audio files against `ref_path` and optionally write `multicam_sync.json`."""
    if not cfg.ffmpeg_bin:
        raise RuntimeError("FFmpeg binary is required for multicam audio sync.")
    ref_pcm = _extract_pcm_8k(ref_path, cfg.ffmpeg_bin, max_sec=max_sec)
    tracks: list[dict[str, Any]] = []
    for cp in cam_paths:
        tgt_pcm = _extract_pcm_8k(cp, cfg.ffmpeg_bin, max_sec=max_sec)
        res = compute_audio_offset_sec(ref_pcm, tgt_pcm)
        tracks.append({"file": cp.name, "path": str(cp), **res})

    payload = {"reference": ref_path.name, "tracks": tracks}
    if out_json is not None:
        atomic_write_text(out_json, json.dumps(payload, indent=2) + "\n")
    return payload
