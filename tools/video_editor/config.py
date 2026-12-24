"""Configuration, storage routing, secret redaction, atomic writes, and safe subprocesses."""

from __future__ import annotations

import os
import re
import shutil
import ssl
import subprocess
import time
import urllib.request
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Sequence

from dotenv import load_dotenv

# Ensure Windows HuggingFace downloads never crash with WinError 1314 symlink errors.
os.environ.setdefault("HF_HUB_DISABLE_SYMLINKS", "1")

REPO_ROOT = Path(__file__).resolve().parents[2]
TOOLS_DIR = Path(__file__).resolve().parent
ASSETS_DEFAULT_DIR = TOOLS_DIR / "assets_default"
REMOTION_DIR = TOOLS_DIR / "motion_remotion"

ALLOWED_DOWNLOAD_DOMAINS = frozenset(
    {
        "drive.google.com",
        "docs.google.com",
        "drive.usercontent.google.com",
        "youtube.com",
        "www.youtube.com",
        "m.youtube.com",
        "youtu.be",
        "instagram.com",
        "www.instagram.com",
        "tiktok.com",
        "www.tiktok.com",
        "pexels.com",
        "www.pexels.com",
        "api.pexels.com",
        "videos.pexels.com",
        "pixabay.com",
        "www.pixabay.com",
        "cdn.pixabay.com",
        "commons.wikimedia.org",
        "upload.wikimedia.org",
        "assets.mixkit.co",
        "api.openverse.org",
        "api.giphy.com",
        "media.giphy.com",
        "media0.giphy.com",
        "media1.giphy.com",
        "media2.giphy.com",
        "media3.giphy.com",
        "media4.giphy.com",
        "tenor.com",
        "g.tenor.com",
        "media.tenor.com",
        "api.unsplash.com",
        "images.unsplash.com",
        "picsum.photos",
        "fastly.picsum.photos",
        "api.imgflip.com",
        "i.imgflip.com",
        "res.cloudinary.com",
        "archive.org",
        "www.archive.org",
        "images-api.nasa.gov",
        "images-assets.nasa.gov",
        "api.coverr.co",
        "cdn.coverr.co",
        "storage.coverr.co",
        "coverr.co",
        "freesound.org",
        "cdn.freesound.org",
        "api.freesound.org",
        "jamendo.com",
        "prod-1.storage.jamendo.com",
        "overlayshelf.com",
        "www.overlayshelf.com",
        "freecreativestuff.com",
        "www.freecreativestuff.com",
        "freepd.com",
        "www.freepd.com",
        "kenney.nl",
        "www.kenney.nl",
        "incompetech.com",
        "www.incompetech.com",
        "opengameart.org",
        "www.opengameart.org",
        "freestockfootagearchive.com",
        "www.freestockfootagearchive.com",
        "ineedfx.com",
        "www.ineedfx.com",
        "mixkit.co",
        "www.mixkit.co",
        "tenor.googleapis.com",
        "sound-effects.bbcrewind.co.uk",
        "myinstants.com",
        "www.myinstants.com",
        "cinepacks.store",
        "www.cinepacks.store",
        "productioncrate.com",
        "www.productioncrate.com",
        "footagecrate.com",
        "www.footagecrate.com",
        "raw.githubusercontent.com",
        "github.com",
        "dig.ccmixter.org",
        "freemusicarchive.org",
        "files.freemusicarchive.org",
    }
)


@dataclass(frozen=True)
class EditorConfig:
    repo_root: Path
    storage_root: Path
    projects_root: Path
    tools_cache_bin: Path
    hf_home: Path
    temp_root: Path
    remotion_cache: Path
    pexels_api_key: str
    pixabay_api_key: str
    whisper_model_cpu: str
    whisper_compute_cpu: str
    whisper_cpu_threads: int
    giphy_api_key: str = ""
    tenor_api_key: str = ""
    coverr_api_key: str = ""
    cloudflare_api_token: str = ""
    cloudflare_account_id: str = ""
    freesound_api_key: str = ""
    unsplash_access_key: str = ""
    imgflip_api_key: str = ""
    google_drive_access_token: str = ""
    google_drive_credentials_path: str = ""
    google_drive_target_folder_id: str = "1hRPVbFSnMZCZP-z-0xTSnV-TYITWkL16"
    google_drive_mirror_folder_id: str = "1isPj3JUlSLrYQXdJxVX98ig3mN-A-1N3"
    remotion_concurrency: int = 2
    p0_broll_relevance: bool = True
    p0_audio_beat_timing: bool = True
    p0_effects_tracks: bool = True
    enforce_license_gate: bool = False
    broll_quality_p90_min: float = 18.0
    broll_quality_luma_max: float = 235.0
    broll_quality_contrast_min: float = 12.0
    broll_quality_rg_vs_b_max: float = 48.0
    broll_quality_sat_hi_max: float = 55.0
    broll_quality_imbalance_max: float = 85.0

    @property
    def ffmpeg_bin(self) -> Path | None:
        return find_binary("ffmpeg", extra_dirs=[self.tools_cache_bin, self.repo_root / "tools" / "bin"])

    @property
    def ffprobe_bin(self) -> Path | None:
        return find_binary("ffprobe", extra_dirs=[self.tools_cache_bin, self.repo_root / "tools" / "bin"])

    @property
    def global_library_root(self) -> Path:
        return self.storage_root / "global_library"

    @property
    def reference_ig_root(self) -> Path:
        return self.storage_root / "reference" / "ig"

    def resolve_reference_ig_read_dir(self, project_dir: Path | None = None) -> Path:
        """Prefer project-level 01_input/reference/ig, then storage_root/reference/ig, then deprecated repo fallback."""
        if project_dir is not None:
            proj_ig = project_dir / "01_input" / "reference" / "ig"
            if proj_ig.exists():
                return proj_ig
        if self.reference_ig_root.exists():
            return self.reference_ig_root
        legacy = self.repo_root / "01_input" / "reference" / "ig"
        if legacy.exists():
            print(
                "[WARN] Deprecated repo-level 01_input/reference/ig detected (read-only fallback); "
                f"move reference reels to {self.reference_ig_root}."
            )
            return legacy
        return self.reference_ig_root


def find_binary(name: str, extra_dirs: Sequence[Path] = ()) -> Path | None:
    """Resolve an executable from extra tool directories or system PATH."""
    exe_names = [f"{name}.exe", name] if os.name == "nt" else [name]
    for folder in extra_dirs:
        if not folder.exists():
            continue
        for exe in exe_names:
            candidate = folder / exe
            if candidate.is_file():
                return candidate
    found = shutil.which(name)
    return Path(found) if found else None


def load_config(env_path: Path | None = None) -> EditorConfig:
    """Load environment config cleanly with safe dynamic defaults."""
    install_urllib_https_opener()
    load_dotenv(env_path or (REPO_ROOT / ".env"), override=False)

    raw_storage = os.environ.get("VIDEO_EDITOR_STORAGE_ROOT", "").strip()
    storage_root = Path(raw_storage) if raw_storage else (REPO_ROOT / ".video_editor_storage")
    storage_root = storage_root.resolve()

    raw_hf = os.environ.get("HF_HOME", "").strip()
    hf_home = Path(raw_hf).resolve() if raw_hf else (storage_root / "hf_cache")
    os.environ.setdefault("HF_HOME", str(hf_home))

    temp_root = storage_root / "temp"
    remotion_cache = storage_root / "remotion_cache"

    raw_remotion_conc = os.environ.get("VIDEO_EDITOR_REMOTION_CONCURRENCY", "2").strip()
    try:
        remotion_conc = max(1, int(raw_remotion_conc or "2"))
    except ValueError:
        remotion_conc = 2

    return EditorConfig(
        repo_root=REPO_ROOT,
        storage_root=storage_root,
        projects_root=storage_root / "projects",
        tools_cache_bin=storage_root / "tools_cache" / "bin",
        hf_home=hf_home,
        temp_root=temp_root,
        remotion_cache=remotion_cache,
        pexels_api_key=os.environ.get("PEXELS_API_KEY", "").strip(),
        pixabay_api_key=os.environ.get("PIXABAY_API_KEY", "").strip(),
        whisper_model_cpu=os.environ.get("WHISPER_MODEL_CPU", "base").strip() or "base",
        whisper_compute_cpu=os.environ.get("WHISPER_COMPUTE_CPU", "int8").strip() or "int8",
        whisper_cpu_threads=max(1, min(8, int(os.environ.get("WHISPER_CPU_THREADS", "4")))),
        giphy_api_key=os.environ.get("GIPHY_API_KEY", "").strip(),
        tenor_api_key=os.environ.get("TENOR_API_KEY", "").strip(),
        coverr_api_key=os.environ.get("COVERR_API_KEY", "").strip(),
        cloudflare_api_token=os.environ.get("CLOUDFLARE_API_TOKEN", "").strip(),
        cloudflare_account_id=os.environ.get("CLOUDFLARE_ACCOUNT_ID", "").strip(),
        freesound_api_key=os.environ.get("FREESOUND_API_KEY", "").strip(),
        unsplash_access_key=os.environ.get("UNSPLASH_ACCESS_KEY", "").strip(),
        imgflip_api_key=os.environ.get("IMGFLIP_API_KEY", "").strip(),
        google_drive_access_token=os.environ.get("GOOGLE_DRIVE_ACCESS_TOKEN", "").strip(),
        google_drive_credentials_path=os.environ.get("GOOGLE_DRIVE_CREDENTIALS_PATH", "").strip(),
        google_drive_target_folder_id=(
            os.environ.get("GOOGLE_DRIVE_TARGET_FOLDER_ID", "").strip() or "1hRPVbFSnMZCZP-z-0xTSnV-TYITWkL16"
        ),
        google_drive_mirror_folder_id=(
            os.environ.get("GOOGLE_DRIVE_MIRROR_FOLDER_ID", "").strip() or "1isPj3JUlSLrYQXdJxVX98ig3mN-A-1N3"
        ),
        remotion_concurrency=remotion_conc,
        p0_broll_relevance=os.environ.get("VIDEO_EDITOR_P0_BROLL_RELEVANCE", "1").strip().lower() not in {"0", "false", "no", "off"},
        p0_audio_beat_timing=os.environ.get("VIDEO_EDITOR_P0_AUDIO_BEAT_TIMING", "1").strip().lower() not in {"0", "false", "no", "off"},
        p0_effects_tracks=os.environ.get("VIDEO_EDITOR_P0_EFFECTS_TRACKS", "1").strip().lower() not in {"0", "false", "no", "off"},
        enforce_license_gate=os.environ.get("VIDEO_EDITOR_ENFORCE_LICENSE_GATE", "0").strip().lower() in {"1", "true", "yes", "on"},
    )


def free_disk_gb(path: Path) -> float:
    """Return free disk space in GB for the nearest existing ancestor of `path`."""
    probe = path
    while not probe.exists() and probe.parent != probe:
        probe = probe.parent
    usage = shutil.disk_usage(str(probe))
    return round(usage.free / (1024 ** 3), 2)


def redact_secrets(text: str, cfg: EditorConfig | None = None) -> str:
    """Scrub API keys and HuggingFace tokens from any text destined for logs/manifests."""
    out = text
    secrets: list[str] = []
    if cfg:
        secrets.extend(
            [
                cfg.pexels_api_key,
                cfg.pixabay_api_key,
                cfg.giphy_api_key,
                cfg.tenor_api_key,
                cfg.coverr_api_key,
                cfg.cloudflare_api_token,
                cfg.freesound_api_key,
                cfg.unsplash_access_key,
                cfg.imgflip_api_key,
                cfg.google_drive_access_token,
            ]
        )
    for env_key in (
        "PEXELS_API_KEY",
        "PIXABAY_API_KEY",
        "GIPHY_API_KEY",
        "TENOR_API_KEY",
        "COVERR_API_KEY",
        "CLOUDFLARE_API_TOKEN",
        "FREESOUND_API_KEY",
        "UNSPLASH_ACCESS_KEY",
        "IMGFLIP_API_KEY",
        "GOOGLE_DRIVE_ACCESS_TOKEN",
        "GOOGLE_DRIVE_OAUTH_TOKEN",
        "GOOGLE_DRIVE_REFRESH_TOKEN",
        "GOOGLE_DRIVE_CLIENT_SECRET",
        "HF_TOKEN",
        "HUGGINGFACE_HUB_TOKEN",
        "GEMINI_API_KEY",
        "GEMINI_API_KEYS",
        "GOOGLE_API_KEY",
        "GROQ_API_KEY",
        "GROQ_API_KEYS",
        "OPENROUTER_API_KEY",
        "OPENROUTER_API_KEYS",
        "NVIDIA_API_KEY",
        "NVIDIA_NIM_API_KEY",
        "MISTRAL_API_KEY",
    ):
        val = os.environ.get(env_key, "").strip()
        if val:
            for part in val.split(","):
                tok = part.strip()
                if tok:
                    secrets.append(tok)
    for secret in secrets:
        if len(secret) >= 6:
            out = out.replace(secret, "***REDACTED***")
    out = re.sub(r"([?&](?:key|api_key|token|access_token)=)[^&\s]+", r"\1***REDACTED***", out, flags=re.IGNORECASE)
    out = re.sub(r"(Bearer\s+)[A-Za-z0-9._\-]+", r"\1***REDACTED***", out, flags=re.IGNORECASE)
    out = re.sub(r"nvapi-[A-Za-z0-9._\-]+", "***REDACTED***", out)
    return out


def build_https_ssl_context() -> ssl.SSLContext:
    """Create a verified HTTPS SSLContext using truststore when available, else certifi."""
    try:
        import truststore  # type: ignore

        return truststore.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
    except Exception:
        try:
            import certifi  # type: ignore

            return ssl.create_default_context(cafile=certifi.where())
        except Exception:
            return ssl.create_default_context()


def install_urllib_https_opener() -> None:
    """Install a default urllib opener using truststore/certifi so every urllib HTTPS call works."""
    ctx = build_https_ssl_context()
    opener = urllib.request.build_opener(urllib.request.HTTPSHandler(context=ctx))
    urllib.request.install_opener(opener)


def urlopen_https(url_or_req: str | urllib.request.Request, *, timeout: float = 30.0) -> Any:
    """Execute urllib.request.urlopen with verified truststore/certifi SSL context."""
    ctx = build_https_ssl_context()
    return urllib.request.urlopen(url_or_req, context=ctx, timeout=timeout)


def replace_with_retry(
    src: Path,
    dst: Path,
    *,
    retries: int = 3,
    delay_sec: float = 1.0,
) -> Path:
    """Atomically replace `dst` with `src`, retrying on Windows WinError 5 (Access Denied / file lock)."""
    last_exc: OSError | None = None
    attempts = max(1, int(retries))
    for attempt in range(attempts):
        try:
            os.replace(src, dst)
            return dst
        except OSError as exc:
            is_win_err5 = isinstance(exc, PermissionError) or getattr(exc, "winerror", None) == 5
            if not is_win_err5 or attempt >= attempts - 1:
                raise
            last_exc = exc
            time.sleep(delay_sec)
    if last_exc is not None:
        raise last_exc
    return dst


def atomic_write_text(target: Path, content: str, encoding: str = "utf-8") -> Path:
    """Write text atomically using a .tmp neighbor followed by replace_with_retry()."""
    target.parent.mkdir(parents=True, exist_ok=True)
    tmp_path = target.with_suffix(target.suffix + ".tmp")
    tmp_path.write_text(content, encoding=encoding)
    return replace_with_retry(tmp_path, target)


def kill_process_tree(pid: int) -> None:
    """Terminate a hung subprocess and all child processes safely on Windows or POSIX."""
    if os.name == "nt":
        subprocess.run(
            ["taskkill", "/PID", str(pid), "/T", "/F"],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            check=False,
        )


def run_subprocess(
    cmd: Sequence[str],
    *,
    cwd: Path | None = None,
    timeout_sec: int = 300,
    env: dict[str, str] | None = None,
    cfg: EditorConfig | None = None,
) -> subprocess.CompletedProcess[str]:
    """Run subprocess with hard timeout and Windows process-tree teardown on hang."""
    merged_env = os.environ.copy()
    merged_env["HF_HUB_DISABLE_SYMLINKS"] = "1"
    if env:
        merged_env.update(env)

    proc = subprocess.Popen(
        list(cmd),
        cwd=str(cwd) if cwd else None,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        encoding="utf-8",
        errors="replace",
        env=merged_env,
    )
    try:
        stdout, stderr = proc.communicate(timeout=timeout_sec)
    except subprocess.TimeoutExpired as exc:
        kill_process_tree(proc.pid)
        proc.kill()
        proc.communicate()
        cmd_safe = redact_secrets(" ".join(cmd), cfg)
        raise TimeoutError(f"Command timed out after {timeout_sec}s: {cmd_safe}") from exc

    return subprocess.CompletedProcess(
        args=list(cmd),
        returncode=proc.returncode,
        stdout=stdout,
        stderr=stderr,
    )


def has_nvidia_cuda() -> bool:
    """Return True only when nvidia-smi or torch CUDA actually reports a working GPU."""
    if find_binary("nvidia-smi"):
        try:
            res = subprocess.run(["nvidia-smi"], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=5)
            if res.returncode == 0:
                return True
        except (OSError, subprocess.SubprocessError):
            pass  # nvidia-smi absent on CPU-only hosts
    try:
        import torch  # type: ignore

        return bool(torch.cuda.is_available())
    except Exception:
        return False


def format_plain_error(code: str, message: str, fix: str) -> str:
    """Consistent plain-English operator error line without stack trace noise."""
    return f"[{code}] {message}\n  -> Fix: {fix}"
