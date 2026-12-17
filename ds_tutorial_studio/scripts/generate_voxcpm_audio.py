import argparse
import gc
import json
import os
import re
import subprocess
import time
from pathlib import Path

STUDIO_ROOT = Path(__file__).resolve().parent.parent
STORAGE_ROOT = Path(
    os.environ.get("VIDEO_EDITOR_STORAGE_ROOT")
    or (STUDIO_ROOT.parent / ".video_editor_storage")
)
HF_HOME = STORAGE_ROOT / "hf_cache"
_EXE = ".exe" if os.name == "nt" else ""
FFMPEG_PATH = Path(
    os.environ.get(
        "FFMPEG_PATH",
        str(STORAGE_ROOT / "tools_cache" / "bin" / f"ffmpeg{_EXE}"),
    )
)
FFPROBE_PATH = Path(
    os.environ.get(
        "FFPROBE_PATH",
        str(STORAGE_ROOT / "tools_cache" / "bin" / f"ffprobe{_EXE}"),
    )
)

AUDIO_DIR = STUDIO_ROOT / "public" / "audio"
TMP_AUDIO_DIR = STUDIO_ROOT / ".tmp_audio"
MANIFEST_PATH = STUDIO_ROOT / "src" / "audio-manifest.json"
ANCHOR_WAV = TMP_AUDIO_DIR / "_calm_anchor.wav"
ANCHOR_TEXT = (
    "Welcome to Digital Supremacy Performance O S. "
    "Follow each step clearly and check your attendance every single day."
)

# Target steady studio narration pace (characters per second)
TARGET_CPS = 14.2
MIN_CPS = 13.0
MAX_CPS = 15.2

os.environ["HF_HUB_DISABLE_SYMLINKS"] = "1"
os.environ["HF_HOME"] = str(HF_HOME)

SCRIPTS = {
    "00_intro": (
        "Welcome to Digital Supremacy Performance O S. "
        "Every button click tracks real deliverables, attendance accountability, "
        "and your monthly salary working days. Let us walk through every rule step by step."
    ),
    # Chapter 01 Beats (Login, Themes, Settings)
    "01a_login": (
        "First, sign in with your work email and password, "
        "verify your password with the eye icon if needed, "
        "and click Sign In to Workspace."
    ),
    "01b_themes_settings": (
        "Inside the top bar, switch tabs across My Tasks, Client Deliverables, and Leave Applications. "
        "Pick your favorite theme between Lilac, Victorian, Gothic, and Digital, "
        "watch your streak flame, mute sounds, check notifications, "
        "and click your initials badge on the top right anytime to open Settings and Profile."
    ),
    # Chapter 02 Beats (Attendance POS, Cutoffs, Modals, History)
    "02a_attendance_rules": (
        "Pay close attention to the Attendance POS bar at the top of My Tasks, "
        "because every check in affects your monthly pay. "
        "Choose Office or Work From Home, allow GPS permission, and check in before ten thirty A M IST. "
        "Checking in after ten thirty automatically marks a Half Day, and you only get four paid half days per month. "
        "Past four late days causes unpaid deductions, and skipping check in on any working day excluding Sundays triggers an Auto-Leave."
    ),
    "02b_geofence_modal": (
        "If you select Office while more than five hundred meters away from headquarters, "
        "the Outside Office Geofence modal pops up immediately showing your exact distance, "
        "and requires a written reason before confirming check in."
    ),
    "02c_checkout_mismatch": (
        "Remember to always check out before ending your day, because forgetting yesterday's check out locks today's check in "
        "until you submit yesterday's checkout time and note. "
        "At check out, if your GPS location moved more than five hundred meters from where you checked in, "
        "this Location Changed modal asks whether you are at Office or Work From Home and logs your reason."
    ),
    "02d_my_history": (
        "Click My History anytime to review all of your monthly check ins, checkout distances, late half day flags, and notes."
    ),
    # Chapter 03 Beats (Tasks, Client Sync, Blockers, Manager Review)
    "03a_create_sync": (
        "To add a task, type your deliverable title inside the Quick Task Bar. "
        "Toggle P zero Urgent to pin top priority work, pick your due date, "
        "and open the Client dropdown whenever the task belongs to a retainer like Arthenic. "
        "Selecting a client immediately links Type as Reel or Graphic, workflow Stage, and Quantity. "
        "Click Create Deliverable to add it to both your list and Client Deliverables."
    ),
    "03b_start_asset_blocker": (
        "When you begin working on a task, click Start to mark it In Progress. "
        "Click Attach Asset to paste your Google Drive or Figma link and save. "
        "If a teammate or client delays your work, click Blocked, explain who is holding it up, "
        "send a polite nudge if needed, and resolve the blocker once cleared."
    ),
    "03c_submit_review": (
        "When your deliverable is ready, click Submit for Review. "
        "Select your assigned Manager reviewer from the list, confirm your asset link, "
        "and click Send to Review. Only that assigned manager can inspect, approve with Kudos, or request revisions."
    ),
    # Chapter 04 Beats (Client Deliverables Pipeline & Leave Applications)
    "04a_client_pipeline": (
        "Open Client Deliverables to track monthly retainer targets side by side for Reels and Graphic Posts, "
        "alongside the three workflow columns: Pre-Production for shoots, Production for editing, and Published for live socials. "
        "Click Add Task inside any stage or use the advance buttons so client quotas stay synced live."
    ),
    "04b_leave_math": (
        "Finally, open Leave Applications. Working days equal total days in the month minus Sundays. "
        "You get two Medical leaves, one Personal leave, and up to four paid late half days per month. "
        "Excess leaves, late arrivals past four, and auto-marked absent workdays create unpaid deductions. "
        "Click Apply for Leave, pick dates with Sundays automatically excluded, enter your reason, and submit."
    ),
    # Chapters 05-08 (Manager & Admin preserved in manifest)
    "05_manager_review_assign": (
        "Managers get every employee tool plus sign-off authority inside Team Board. Your Review Queue lists submitted tasks with aging alerts. "
        "Inspect the attached link, click Review and Sign-Off, and pick a Kudos badge like Pixel Perfect to approve, or request revisions "
        "with notes. Managers can assign team tasks and deadlines, while Admin tasks, team attendance logs, and leave approvals remain hidden."
    ),
    "06_admin_settings_gps": (
        "Admins control the whole workspace from Settings and Profile under your top-right initials badge. Search the Workforce Roster, "
        "click Edit to update employee roles, designations, phones, or passwords, Archive departing staff, or Delete accounts. "
        "Use Add User to onboard new staff anytime, and lock HQ coordinates under Office GPS to enforce the five hundred meter geofence."
    ),
    "07_admin_attendance_clients": (
        "Inside Team Board, Admins inspect all firm deliverables including private executive tasks, active blockers, and the exclusive Team "
        "Monthly Attendance Report showing late flags, geofence reasons, checkout mismatch logs, and one-click CSV export. "
        "In Client Deliverables, Admins also unlock Add Client, Edit Targets, and monthly retainer management."
    ),
    "08_admin_leaves_report": (
        "In Leave Applications, Admins approve or reject pending staff leave requests with notes. Directly below sits the Month-Wise Report "
        "of All Employees showing Working Days minus Sundays, attendance check-ins, auto-marked absent dates, Medical and Personal balances, "
        "late half days over the four-day cap, and Unpaid Deductions, plus instant payroll CSV export."
    ),
    "99_outro": (
        "Check in before ten thirty A M IST, check out every evening, sync your client stages, "
        "and submit deliverables with valid links to your assigned manager. "
        "Read the complete action guide inside d s docs TUTORIALS dot M D."
    ),
}

EMPLOYEE_ONLY_IDS = [
    "00_intro",
    "01a_login",
    "01b_themes_settings",
    "02a_attendance_rules",
    "02b_geofence_modal",
    "02c_checkout_mismatch",
    "02d_my_history",
    "03a_create_sync",
    "03b_start_asset_blocker",
    "03c_submit_review",
    "04a_client_pipeline",
    "04b_leave_math",
    "99_outro",
]


def chunk_text(text: str, max_chars: int = 240) -> list[str]:
    """Split along sentence boundaries into short steady beats so VoxCPM keeps consistent tempo."""
    cleaned = " ".join(text.strip().split())
    sentences = re.split(r"(?<=[.!?])\s+", cleaned)
    chunks: list[str] = []
    cur = ""
    for s in sentences:
        cand = f"{cur} {s}".strip()
        if len(cand) > max_chars and cur:
            chunks.append(cur)
            cur = s
        else:
            cur = cand
    if cur:
        chunks.append(cur)
    return chunks


def probe_duration(path: Path) -> float:
    out = subprocess.check_output(
        [
            str(FFPROBE_PATH),
            "-v",
            "quiet",
            "-print_format",
            "json",
            "-show_format",
            str(path),
        ],
        text=True,
    )
    data = json.loads(out)
    return float(data["format"]["duration"])


def write_manifest() -> None:
    manifest = []
    for key in SCRIPTS:
        wav_path = AUDIO_DIR / f"{key}.wav"
        if wav_path.exists():
            dur = probe_duration(wav_path)
            manifest.append(
                {
                    "id": key,
                    "file": f"audio/{key}.wav",
                    "durationSec": round(dur, 2),
                    "durationInFrames": max(30, round(dur * 30)),
                }
            )
    MANIFEST_PATH.write_text(json.dumps(manifest, indent=2), encoding="utf-8")
    print(f"[done] Audio manifest updated with {len(manifest)} tracks -> {MANIFEST_PATH}", flush=True)


def normalize_segment_rate(raw_wav: Path, out_wav: Path, text: str) -> None:
    """Trim silence edges, lock speaking pace into MIN_CPS..MAX_CPS, keep 16kHz PCM with soft breath pad."""
    trimmed = raw_wav.with_name(raw_wav.stem + "_trimmed.wav")
    subprocess.run(
        [
            str(FFMPEG_PATH),
            "-y",
            "-i",
            str(raw_wav),
            "-af",
            "silenceremove=start_periods=1:start_silence=0.08:start_threshold=-42dB,areverse,silenceremove=start_periods=1:start_silence=0.10:start_threshold=-42dB,areverse",
            "-ar",
            "16000",
            "-ac",
            "1",
            str(trimmed),
        ],
        check=True,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )

    dur = max(0.25, probe_duration(trimmed))
    alnum_chars = len(re.sub(r"\s+", " ", text.strip()))
    cps = alnum_chars / dur

    filters = ["afade=t=in:st=0:d=0.015"]
    if cps > MAX_CPS or cps < MIN_CPS:
        tempo = max(0.74, min(1.22, TARGET_CPS / cps))
        filters.append(f"atempo={tempo:.4f}")
    filters.append("apad=pad_dur=0.22")

    subprocess.run(
        [
            str(FFMPEG_PATH),
            "-y",
            "-i",
            str(trimmed),
            "-af",
            ",".join(filters),
            "-ar",
            "16000",
            "-ac",
            "1",
            str(out_wav),
        ],
        check=True,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )


def ensure_calm_anchor(model, sf, torch) -> None:
    if ANCHOR_WAV.exists():
        return
    raw_anchor = TMP_AUDIO_DIR / "_calm_anchor_raw.wav"
    clean_anchor = TMP_AUDIO_DIR / "_calm_anchor_clean.wav"
    if not raw_anchor.exists():
        torch.manual_seed(42)
        wav = model.generate(
            text=ANCHOR_TEXT,
            cfg_value=2.0,
            inference_timesteps=10,
            normalize=True,
            retry_badcase=True,
        )
        sr = int(model.tts_model.sample_rate)
        sf.write(str(raw_anchor), wav, sr)
    if getattr(model, "denoiser", None) is not None:
        model.denoiser.enhance(str(raw_anchor), output_path=str(clean_anchor), normalize_loudness=False)
    else:
        clean_anchor = raw_anchor

    # Keep anchor at native 16kHz PCM without loudnorm clipping, locked near 13.8 chars/sec
    dur = max(0.5, probe_duration(clean_anchor))
    cps = len(ANCHOR_TEXT) / dur
    tempo = max(0.74, min(1.15, 13.8 / cps))
    subprocess.run(
        [
            str(FFMPEG_PATH),
            "-y",
            "-i",
            str(clean_anchor),
            "-af",
            f"silenceremove=start_periods=1:start_silence=0.08:start_threshold=-42dB,areverse,silenceremove=start_periods=1:start_silence=0.10:start_threshold=-42dB,areverse,atempo={tempo:.4f},highpass=f=80,lowpass=f=7600",
            "-ar",
            "16000",
            "-ac",
            "1",
            "-c:a",
            "pcm_s16le",
            str(ANCHOR_WAV),
        ],
        check=True,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )
    print(f"[voxcpm] Created clean 16kHz calm anchor ({probe_duration(ANCHOR_WAV):.2f}s, tempo={tempo:.2f}x)", flush=True)


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--only", nargs="*", help="Only synthesize specific track IDs")
    parser.add_argument("--employee-beats", action="store_true", help="Re-generate calibrated Employee beats + intro/outro")
    parser.add_argument("--overwrite", action="store_true", help="Re-generate even if wav exists")
    parser.add_argument("--denoise-only", action="store_true", help="Internal Phase 2: run ZipEnhancer + FFmpeg normalize on generated raw parts")
    args = parser.parse_args()

    AUDIO_DIR.mkdir(parents=True, exist_ok=True)
    TMP_AUDIO_DIR.mkdir(parents=True, exist_ok=True)

    if args.employee_beats:
        targets = EMPLOYEE_ONLY_IDS
    elif args.only:
        targets = [k for k in SCRIPTS if k in args.only]
    else:
        targets = list(SCRIPTS.keys())

    pending = [k for k in targets if args.overwrite or args.employee_beats or not (AUDIO_DIR / f"{k}.wav").exists()]

    if pending and not args.denoise_only:
        import soundfile as sf
        import torch
        import torchaudio
        from voxcpm import VoxCPM

        def _sf_load(path, *args_l, **kwargs_l):
            data, sample_rate = sf.read(str(path), dtype="float32", always_2d=True)
            return torch.from_numpy(data.T), int(sample_rate)

        torchaudio.load = _sf_load
        torch.set_default_dtype(torch.bfloat16)

        t0 = time.time()
        print("[voxcpm] Phase 1: Loading openbmb/VoxCPM-0.5B alone (keeps 8GB RAM free from swapping)...", flush=True)
        model = VoxCPM.from_pretrained(
            "openbmb/VoxCPM-0.5B",
            load_denoiser=False,
            optimize=False,
            local_files_only=True,
        )
        gc.collect()
        sr = int(model.tts_model.sample_rate)
        print(f"[voxcpm] Model ready in {time.time() - t0:.1f}s (sample_rate={sr})", flush=True)

        ensure_calm_anchor(model, sf, torch)

        for key in pending:
            t_start = time.time()
            chunks = chunk_text(SCRIPTS[key], max_chars=240)
            for idx, chunk in enumerate(chunks, start=1):
                raw_part = TMP_AUDIO_DIR / f"{key}_p{idx:02d}_raw.wav"
                if raw_part.exists() and not args.overwrite:
                    continue
                print(f"[voxcpm] Synthesizing {key} part {idx}/{len(chunks)} ({len(chunk)} chars)...", flush=True)
                torch.manual_seed(100 + idx)
                wav = model.generate(
                    text=chunk,
                    prompt_wav_path=str(ANCHOR_WAV),
                    prompt_text=ANCHOR_TEXT,
                    cfg_value=2.0,
                    inference_timesteps=10,
                    normalize=True,
                    retry_badcase=True,
                )
                sf.write(str(raw_part), wav, sr)
            print(f"[voxcpm] Raw parts complete for {key} in {time.time() - t_start:.1f}s", flush=True)

        # Explicitly free VoxCPM before launching isolated ZipEnhancer pass
        del model
        gc.collect()

        import sys
        cmd = [sys.executable, str(Path(__file__).resolve()), "--denoise-only", "--only", *pending]
        if args.overwrite:
            cmd.append("--overwrite")
        subprocess.run(cmd, check=True)
        return

    if args.denoise_only and pending:
        import soundfile as sf
        import torch
        import torchaudio
        from voxcpm.zipenhancer import ZipEnhancer

        def _sf_load(path, *args_l, **kwargs_l):
            data, sample_rate = sf.read(str(path), dtype="float32", always_2d=True)
            return torch.from_numpy(data.T), int(sample_rate)

        torchaudio.load = _sf_load
        torch.set_default_dtype(torch.float32)
        print("[zipenhancer] Phase 2: Denoising & normalizing all generated chunks cleanly...", flush=True)
        denoiser = ZipEnhancer()

        for key in pending:
            chunks = chunk_text(SCRIPTS[key], max_chars=240)
            part_files: list[Path] = []
            for idx, chunk in enumerate(chunks, start=1):
                raw_part = TMP_AUDIO_DIR / f"{key}_p{idx:02d}_raw.wav"
                denoised_part = TMP_AUDIO_DIR / f"{key}_p{idx:02d}_clean.wav"
                norm_part = TMP_AUDIO_DIR / f"{key}_p{idx:02d}.wav"
                denoiser.enhance(str(raw_part), output_path=str(denoised_part), normalize_loudness=False)
                normalize_segment_rate(denoised_part, norm_part, chunk)
                part_files.append(norm_part)

            out_wav = AUDIO_DIR / f"{key}.wav"
            list_file = TMP_AUDIO_DIR / f"{key}_concat.txt"
            list_file.write_text(
                "\n".join(f"file '{p.as_posix()}'" for p in part_files),
                encoding="utf-8",
            )
            subprocess.run(
                [
                    str(FFMPEG_PATH),
                    "-y",
                    "-f",
                    "concat",
                    "-safe",
                    "0",
                    "-i",
                    str(list_file),
                    "-af",
                    "highpass=f=80,lowpass=f=7600,loudnorm=I=-16:TP=-3.0:LRA=7,aresample=48000",
                    "-ar",
                    "48000",
                    "-ac",
                    "1",
                    "-c:a",
                    "pcm_s16le",
                    str(out_wav),
                ],
                check=True,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
            )
            dur = probe_duration(out_wav)
            cps = len(" ".join(SCRIPTS[key].split())) / max(0.1, dur)
            print(f"[zipenhancer] Saved {out_wav.name} ({dur:.2f}s, {cps:.1f} cps)", flush=True)
            write_manifest()

    write_manifest()


if __name__ == "__main__":
    main()
