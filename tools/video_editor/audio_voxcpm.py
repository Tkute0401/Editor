"""Audio gap check, 1-time prompt helper, and bounded CPU-safe OpenBMB/VoxCPM synthesis."""

from __future__ import annotations

import os
import re
from pathlib import Path

from .config import (
    EditorConfig,
    format_plain_error,
    free_disk_gb,
    has_nvidia_cuda,
    run_subprocess,
)
from .ingest import next_clip_id, sha256_file
from .media_analyzer import probe_media_item
from .schemas import MediaItem, ProjectManifest

MAX_CPU_CHUNK_CHARS = 800
MAX_CPU_TOTAL_CHARS = 2400
VOXCPM_PASS_TIMEOUT_SEC = 300


def needs_voiceover(manifest: ProjectManifest) -> bool:
    """Return True only if zero usable speech audio exists across raw footage or standalone audio."""
    return not any(
        (it.category == "audio" and it.duration_sec > 0.2)
        or (it.category == "raw" and it.has_speech)
        for it in manifest.items
    )


def chunk_voiceover_script(text: str, max_chars: int = MAX_CPU_CHUNK_CHARS) -> list[str]:
    """Split script cleanly along sentence boundaries within CPU per-pass safety caps."""
    cleaned = " ".join(text.strip().split())
    if not cleaned:
        return []
    sentences = re.split(r"(?<=[.!?])\s+", cleaned)
    chunks: list[str] = []
    current = ""
    for sent in sentences:
        if len(sent) > max_chars:
            # Force word split on overly long unpunctuated runs
            words = sent.split()
            for w in words:
                cand = f"{current} {w}".strip()
                if len(cand) > max_chars and current:
                    chunks.append(current)
                    current = w
                else:
                    current = cand
        elif len(f"{current} {sent}".strip()) > max_chars and current:
            chunks.append(current)
            current = sent
        else:
            current = f"{current} {sent}".strip()
    if current:
        chunks.append(current)
    return chunks


def generate_voxcpm_voiceover(
    script_text: str,
    project_dir: Path,
    manifest: ProjectManifest,
    cfg: EditorConfig,
    *,
    confirmed: bool = False,
) -> MediaItem:
    """
    Generate neutral non-cloning voiceover locally via OpenBMB/VoxCPM2.
    Requires explicit `confirmed=True` after the 1-time prompt and enforces CPU character/disk limits.
    """
    if not confirmed:
        raise PermissionError(
            format_plain_error(
                "VO_CONFIRM_REQUIRED",
                "No spoken audio track found. Editor must be asked once for a voiceover file and explicitly confirm VoxCPM generation.",
                "Drop recorded .wav/.mp3 into 01_input/audio/ or confirm VoxCPM voiceover generation.",
            )
        )

    free_gb = free_disk_gb(cfg.hf_home)
    if free_gb < 15.0 and not (cfg.hf_home / "hub").exists():
        raise RuntimeError(
            format_plain_error(
                "LOW_DISK_VOXCPM",
                f"VoxCPM2 weights (~4.96 GB) require >=15.0 GB free on {cfg.hf_home} (currently {free_gb:.2f} GB).",
                "Free disk space or provide a pre-recorded .wav/.mp3 voiceover file.",
            )
        )

    cuda_ok = has_nvidia_cuda()
    cleaned_len = len(" ".join(script_text.strip().split()))
    if not cuda_ok and cleaned_len > MAX_CPU_TOTAL_CHARS:
        raise ValueError(
            format_plain_error(
                "VOXCPM_CPU_CAP",
                f"Script ({cleaned_len} chars) exceeds CPU-only VoxCPM cap ({MAX_CPU_TOTAL_CHARS} chars across 3 passes).",
                "Shorten the VO script, tighten to <=800 chars, or have your editor record the audio.",
            )
        )

    os.environ["HF_HUB_DISABLE_SYMLINKS"] = "1"
    os.environ["HF_HOME"] = str(cfg.hf_home)

    try:
        import soundfile as sf  # type: ignore
        from voxcpm import VoxCPM  # type: ignore
    except ImportError as exc:
        raise RuntimeError(
            format_plain_error(
                "VOXCPM_NOT_INSTALLED",
                "Optional VoxCPM TTS dependencies are not yet installed.",
                "Run .\\setup.ps1 -WithVoxCPM (or pip install -r tools/video_editor/requirements-tts.txt).",
            )
        ) from exc

    chunks = chunk_voiceover_script(script_text, MAX_CPU_CHUNK_CHARS)
    if not chunks:
        raise ValueError("Voiceover script text is empty.")

    # Neutral default synthesis ONLY (no reference audio prompt cloning permitted).
    model = VoxCPM.from_pretrained("openbmb/VoxCPM2", load_denoiser=False, optimize=False)

    part_paths: list[Path] = []
    tmp_dir = cfg.temp_root / f"voxcpm_{manifest.project_slug}"
    tmp_dir.mkdir(parents=True, exist_ok=True)
    for idx, chunk in enumerate(chunks, start=1):
        wav = model.generate(text=chunk, cfg_value=2.0, inference_timesteps=10)
        part = tmp_dir / f"part_{idx:02d}.wav"
        sf.write(str(part), wav, model.tts_model.sample_rate)
        part_paths.append(part)

    audio_dir = project_dir / "01_input" / "audio"
    audio_dir.mkdir(parents=True, exist_ok=True)
    cid = next_clip_id(manifest.items, "audio")
    out_wav = audio_dir / f"{cid}.wav"
    tmp_wav = out_wav.with_suffix(".wav.tmp")

    ff = cfg.ffmpeg_bin
    if len(part_paths) == 1 or not ff:
        part_paths[0].replace(tmp_wav)
    else:
        concat_list = tmp_dir / "parts.txt"
        concat_list.write_text(
            "\n".join(f"file '{p.as_posix()}'" for p in part_paths),
            encoding="utf-8",
        )
        cmd = [
            str(ff),
            "-y",
            "-protocol_whitelist",
            "file,pipe",
            "-f",
            "concat",
            "-safe",
            "0",
            "-i",
            str(concat_list),
            "-af",
            "loudnorm=I=-14:TP=-1.0:LRA=7",
            str(tmp_wav),
        ]
        res = run_subprocess(cmd, timeout_sec=VOXCPM_PASS_TIMEOUT_SEC, cfg=cfg)
        if res.returncode != 0:
            raise RuntimeError(f"FFmpeg audio stitch failed: {res.stderr[:200]}")

    os.replace(tmp_wav, out_wav)
    item = MediaItem(
        clip_id=cid,
        orig_filename=f"voxcpm_generated_{cid}.wav",
        relative_path=f"01_input/audio/{cid}.wav",
        category="audio",
        has_audio=True,
        has_speech=True,
        sha256=sha256_file(out_wav),
    )
    probe_media_item(item, project_dir, cfg)
    manifest.items.append(item)
    return item


def generate_voxcpm_space_voiceover(
    script_text: str,
    project_dir: Path,
    manifest: ProjectManifest,
    cfg: EditorConfig,
    *,
    control_instruction: str = "Deep, resonant, authoritative male baritone, calm cinematic studio narrator, crisp diction",
    cfg_value: float = 2.0,
    space_id: str = "openbmb/VoxCPM-Demo",
) -> MediaItem:
    """
    Generate studio-grade voiceover via the hosted `openbmb/VoxCPM-Demo` Space (`gradio_client`),
    using Voice Design `control_instruction` without loading ~5 GB local weights into RAM.
    """
    try:
        from gradio_client import Client  # type: ignore
    except ImportError as exc:
        raise RuntimeError(
            format_plain_error(
                "GRADIO_CLIENT_MISSING",
                "gradio_client is not installed in the active venv.",
                "Run pip install gradio_client.",
            )
        ) from exc

    chunks = chunk_voiceover_script(script_text, MAX_CPU_CHUNK_CHARS)
    if not chunks:
        raise ValueError("Voiceover script text is empty.")

    client = Client(space_id)
    tmp_dir = cfg.temp_root / f"voxcpm_space_{manifest.project_slug}"
    tmp_dir.mkdir(parents=True, exist_ok=True)

    part_paths: list[Path] = []
    for idx, chunk in enumerate(chunks, start=1):
        out_audio = client.predict(
            text_input=chunk,
            control_instruction=control_instruction,
            reference_wav_path_input=None,
            use_prompt_text=False,
            prompt_text_input="",
            cfg_value_input=float(cfg_value),
            do_normalize=True,
            denoise=True,
            api_name="/generate",
        )
        src_p = Path(str(out_audio))
        if not src_p.is_file():
            raise RuntimeError(f"VoxCPM Space returned missing audio path: {out_audio}")
        part = tmp_dir / f"space_part_{idx:02d}{src_p.suffix or '.wav'}"
        part.write_bytes(src_p.read_bytes())
        part_paths.append(part)

    audio_dir = project_dir / "01_input" / "audio"
    audio_dir.mkdir(parents=True, exist_ok=True)
    cid = next_clip_id(manifest.items, "audio")
    out_wav = audio_dir / f"{cid}.wav"
    tmp_wav = out_wav.with_suffix(".wav.tmp")

    ff = cfg.ffmpeg_bin
    if ff:
        if len(part_paths) == 1:
            cmd = [
                str(ff), "-y", "-i", str(part_paths[0]),
                "-ar", "48000", "-ac", "1",
                "-af", "loudnorm=I=-14.5:TP=-1.5:LRA=9",
                str(tmp_wav),
            ]
        else:
            concat_list = tmp_dir / "parts.txt"
            concat_list.write_text(
                "\n".join(f"file '{p.as_posix()}'" for p in part_paths),
                encoding="utf-8",
            )
            cmd = [
                str(ff), "-y", "-f", "concat", "-safe", "0", "-i", str(concat_list),
                "-ar", "48000", "-ac", "1",
                "-af", "loudnorm=I=-14.5:TP=-1.5:LRA=9",
                str(tmp_wav),
            ]
        res = run_subprocess(cmd, timeout_sec=VOXCPM_PASS_TIMEOUT_SEC, cfg=cfg)
        if res.returncode != 0:
            raise RuntimeError(f"FFmpeg Space audio normalize failed: {res.stderr[:200]}")
        os.replace(tmp_wav, out_wav)
    else:
        out_wav.write_bytes(part_paths[0].read_bytes())

    item = MediaItem(
        clip_id=cid,
        orig_filename=f"voxcpm_space_{cid}.wav",
        relative_path=f"01_input/audio/{cid}.wav",
        category="audio",
        has_audio=True,
        has_speech=True,
        sha256=sha256_file(out_wav),
    )
    probe_media_item(item, project_dir, cfg)
    manifest.items.append(item)
    return item
