"""Effects Catalog loader, CPU cutout benchmark/inference (u2netp ONNX), and Tier A/B/C deterministic effect renderers."""

from __future__ import annotations

import ctypes
import datetime as dt
import json
import math
import os
import subprocess
import time
from ctypes import wintypes
from pathlib import Path
from typing import Any

from .config import TOOLS_DIR, EditorConfig, atomic_write_text

CATALOG_PATH = TOOLS_DIR / "effects" / "catalog.json"
_CUTOUT_SESSIONS: dict[str, Any] = {}


def load_effects_catalog(catalog_path: Path | None = None) -> dict[str, Any]:
    path = catalog_path or CATALOG_PATH
    if not path.is_file():
        raise FileNotFoundError(f"Missing effects catalog: {path}")
    return json.loads(path.read_text(encoding="utf-8"))


def catalog_effect_names(tier: str | None = None) -> list[str]:
    cat = load_effects_catalog()
    out: list[str] = []
    for eff in cat.get("effects", []):
        if tier is None or str(eff.get("tier")).upper() == tier.upper():
            out.append(str(eff["name"]))
    return out


def get_catalog_effect(name: str) -> dict[str, Any] | None:
    cat = load_effects_catalog()
    key = name.strip().lower()
    for eff in cat.get("effects", []):
        if str(eff.get("name", "")).lower() == key:
            return eff
    return None


def _process_memory_mb() -> tuple[float, float]:
    """Return `(current_rss_mb, peak_rss_mb)` on Windows using kernel32 + psapi."""
    if os.name == "nt":
        class PROCESS_MEMORY_COUNTERS(ctypes.Structure):
            _fields_ = [
                ("cb", wintypes.DWORD),
                ("PageFaultCount", wintypes.DWORD),
                ("PeakWorkingSetSize", ctypes.c_size_t),
                ("WorkingSetSize", ctypes.c_size_t),
                ("QuotaPeakPagedPoolUsage", ctypes.c_size_t),
                ("QuotaPagedPoolUsage", ctypes.c_size_t),
                ("QuotaPeakNonPagedPoolUsage", ctypes.c_size_t),
                ("QuotaNonPagedPoolUsage", ctypes.c_size_t),
                ("PagefileUsage", ctypes.c_size_t),
                ("PeakPagefileUsage", ctypes.c_size_t),
            ]

        kernel32 = ctypes.windll.kernel32
        psapi = ctypes.windll.psapi
        kernel32.GetCurrentProcess.restype = ctypes.c_void_p
        psapi.GetProcessMemoryInfo.argtypes = [ctypes.c_void_p, ctypes.POINTER(PROCESS_MEMORY_COUNTERS), wintypes.DWORD]
        psapi.GetProcessMemoryInfo.restype = wintypes.BOOL
        pmc = PROCESS_MEMORY_COUNTERS()
        pmc.cb = ctypes.sizeof(pmc)
        hproc = kernel32.GetCurrentProcess()
        if psapi.GetProcessMemoryInfo(hproc, ctypes.byref(pmc), pmc.cb):
            return round(pmc.WorkingSetSize / (1024 * 1024), 2), round(pmc.PeakWorkingSetSize / (1024 * 1024), 2)
    return 0.0, 0.0


def _get_cutout_session(cfg: EditorConfig):
    import onnxruntime as ort

    model_p = cfg.storage_root / "models" / "cutout" / "u2netp.onnx"
    if not model_p.is_file():
        return None, ""
    key = str(model_p)
    if key not in _CUTOUT_SESSIONS:
        so = ort.SessionOptions()
        so.intra_op_num_threads = 4
        sess = ort.InferenceSession(key, sess_options=so, providers=["CPUExecutionProvider"])
        _CUTOUT_SESSIONS[key] = (sess, sess.get_inputs()[0].name)
    return _CUTOUT_SESSIONS[key]


def extract_person_mask(frame_bgr: Any, cfg: EditorConfig, *, input_size: int = 320) -> Any:
    """Compute `[0..1]` float person cutout mask at `input_size x input_size` and upscale smoothly."""
    import cv2
    import numpy as np

    h, w = frame_bgr.shape[:2]
    sess_pair = _get_cutout_session(cfg)
    if sess_pair[0] is None:
        # Clean elliptical center-torso fallback mask if model file absent
        mask = np.zeros((h, w), dtype=np.float32)
        cv2.ellipse(mask, (w // 2, int(h * 0.56)), (int(w * 0.28), int(h * 0.34)), 0, 0, 360, 1.0, -1)
        return cv2.GaussianBlur(mask, (31, 31), 0)

    sess, in_name = sess_pair
    exp_shape = sess.get_inputs()[0].shape
    mh = int(exp_shape[2]) if len(exp_shape) >= 4 and isinstance(exp_shape[2], int) else input_size
    mw = int(exp_shape[3]) if len(exp_shape) >= 4 and isinstance(exp_shape[3], int) else input_size
    rgb_small = cv2.cvtColor(cv2.resize(frame_bgr, (mw, mh)), cv2.COLOR_BGR2RGB).astype(np.float32) / 255.0
    mean = np.array([0.485, 0.456, 0.406], dtype=np.float32)
    std = np.array([0.229, 0.224, 0.225], dtype=np.float32)
    norm = (rgb_small - mean) / std
    inp = np.transpose(norm, (2, 0, 1))[None, ...]
    pred = sess.run(None, {in_name: inp})[0][0, 0]
    p_min, p_max = float(pred.min()), float(pred.max())
    if p_max > p_min + 1e-6:
        pred = (pred - p_min) / (p_max - p_min)
    else:
        pred = np.clip(pred, 0.0, 1.0)
    mask_full = cv2.resize(pred.astype(np.float32), (w, h), interpolation=cv2.INTER_LINEAR)
    return cv2.GaussianBlur(mask_full, (9, 9), 0)


def benchmark_cpu_cutout(cfg: EditorConfig, *, num_frames: int = 12, input_size: int = 320) -> dict[str, Any]:
    """
    Benchmark real ONNX person cutout speed & peak RSS RAM on CPU (`input_size` upscaled to 1080x1920).
    Threshold: 10s @ 30fps (300 frames) < 600s -> practical_under_10min=True.
    """
    import numpy as np

    cur0, peak0 = _process_memory_mb()
    frame = np.random.randint(0, 255, (1920, 1080, 3), dtype=np.uint8)
    _ = extract_person_mask(frame, cfg, input_size=input_size)  # warmup
    times: list[float] = []
    for _ in range(num_frames):
        t0 = time.perf_counter()
        mask = extract_person_mask(frame, cfg, input_size=input_size)
        _ = (frame * mask[..., None]).astype(np.uint8)
        times.append(time.perf_counter() - t0)
    cur1, peak1 = _process_memory_mb()
    avg_s = sum(times) / max(1, len(times))
    est_10s = avg_s * 300.0
    model_ok = (cfg.storage_root / "models" / "cutout" / "u2netp.onnx").is_file()
    return {
        "model": "u2netp.onnx (onnxruntime CPU)" if model_ok else "synthetic_fallback",
        "model_exists": model_ok,
        "input_size": input_size,
        "target_resolution": "1080x1920",
        "avg_sec_per_frame": round(avg_s, 4),
        "est_10s_300frames_sec": round(est_10s, 2),
        "practical_under_10min": est_10s < 600.0,
        "rss_before_mb": cur0,
        "rss_after_mb": cur1,
        "peak_ram_mb": peak1,
        "peak_delta_mb": round(max(0.0, peak1 - peak0), 2),
    }


def _load_pil_font(size: int):
    from PIL import ImageFont

    candidates = [
        TOOLS_DIR / "assets_default" / "fonts" / "default_bold.ttf",
        Path("C:/Windows/Fonts/arialbd.ttf"),
        Path("C:/Windows/Fonts/segoeui.ttf"),
    ]
    for fp in candidates:
        if fp.is_file():
            try:
                return ImageFont.truetype(str(fp), size=size)
            except Exception:
                pass
    return ImageFont.load_default()


def validate_counter_facts(values: list[str] | dict[str, Any], facts_json: Path | None) -> None:
    """Enforce Phase 5 real-numbers gate cleanly for counter_card and stats."""
    if facts_json is None or not facts_json.is_file():
        raise ValueError("FACTS_GATE_BLOCKED: Missing 01_input/facts.json; cannot display unverified numbers.")
    raw = json.loads(facts_json.read_text(encoding="utf-8"))
    entries = raw if isinstance(raw, list) else raw.get("facts", [])
    if not isinstance(entries, list) or not entries:
        raise ValueError("FACTS_GATE_BLOCKED: 01_input/facts.json contains no verified facts entries.")
    sourced_blob = " ".join(
        f"{e.get('metric', '')} {e.get('value', '')} {e.get('label', '')}"
        for e in entries
        if isinstance(e, dict) and str(e.get("source") or "").strip()
    )
    if not sourced_blob.strip():
        raise ValueError("FACTS_GATE_BLOCKED: All entries in facts.json must carry a non-empty 'source'.")
    needed = [str(v).strip() for v in (values.values() if isinstance(values, dict) else values) if str(v).strip()]
    for val in needed:
        if val not in sourced_blob:
            raise ValueError(f"FACTS_GATE_BLOCKED: Number/stat '{val}' missing from sourced entries in {facts_json}.")


def _render_tier_b_overlay_frames(
    effect_name: str,
    width: int,
    height: int,
    fps: int,
    dur: float,
    params: dict[str, Any],
    frames_dir: Path,
) -> Path:
    """Render crisp RGBA overlay animation on canonical 1080x1920 inside IG 4:5 safe zone (x 60..960, y 285..1330), resizing cleanly if needed."""
    from PIL import Image, ImageDraw

    frames_dir.mkdir(parents=True, exist_ok=True)
    n_frames = max(2, int(round(dur * fps)))
    cw, ch = 1080, 1920
    sx0, sx1 = 60, 960
    card_x = sx0 + 20
    card_w = sx1 - sx0 - 40
    f_lg = _load_pil_font(46)
    f_md = _load_pil_font(34)
    f_sm = _load_pil_font(25)

    for fi in range(n_frames):
        prog = min(1.0, fi / max(1, n_frames - 1))
        img = Image.new("RGBA", (cw, ch), (0, 0, 0, 0))
        d = ImageDraw.Draw(img)

        if effect_name == "prompt_bar":
            y0, y1 = 310, 445
            d.rounded_rectangle([card_x, y0, card_x + card_w, y1], radius=26, fill=(28, 28, 30, 232), outline=(90, 95, 110, 200), width=3)
            full_txt = str(params.get("text") or "make this reel pop on the beat")
            n_chars = max(1, int(len(full_txt) * min(1.0, prog * 1.4)))
            cursor_ch = "|" if (fi // 6) % 2 == 0 else ""
            d.text((card_x + 32, y0 + 46), full_txt[:n_chars] + cursor_ch, font=f_md, fill=(248, 250, 252, 255))
            r_btn = 32
            bx = card_x + card_w - 44 - r_btn
            by = (y0 + y1) // 2
            d.ellipse([bx - r_btn, by - r_btn, bx + r_btn, by + r_btn], fill=(217, 119, 87, 255))
            d.text((bx - 10, by - 20), "^", font=f_md, fill=(255, 255, 255, 255))

        elif effect_name == "apple_toggles":
            labels = list(params.get("labels") or ["Hook Cut", "Auto Color", "Safe Captions"])[:3]
            y0, row_h = 315, 96
            tot_h = row_h * len(labels) + 32
            d.rounded_rectangle([card_x, y0, card_x + card_w, y0 + tot_h], radius=28, fill=(248, 250, 252, 242))
            for ri, lbl in enumerate(labels):
                ry = y0 + 18 + ri * row_h
                active = prog >= (0.20 + ri * 0.24)
                d.text((card_x + 32, ry + 26), lbl, font=f_md, fill=(15, 23, 42, 255))
                sw_w, sw_h = 98, 52
                sx, sy = card_x + card_w - sw_w - 32, ry + 18
                bg_c = (34, 197, 94, 255) if active else (203, 213, 225, 255)
                d.rounded_rectangle([sx, sy, sx + sw_w, sy + sw_h], radius=sw_h // 2, fill=bg_c)
                knob_d = sw_h - 8
                kx = (sx + sw_w - knob_d - 4) if active else (sx + 4)
                d.ellipse([kx, sy + 4, kx + knob_d, sy + 4 + knob_d], fill=(255, 255, 255, 255))

        elif effect_name == "checklist":
            items = list(params.get("items") or ["Audit audio", "Sync B-roll", "Check 4:5 crop"])[:4]
            y0, row_h = 315, 84
            tot_h = row_h * len(items) + 42
            d.rounded_rectangle([card_x, y0, card_x + card_w, y0 + tot_h], radius=26, fill=(15, 23, 42, 238), outline=(34, 197, 94, 200), width=3)
            for ri, item in enumerate(items):
                ry = y0 + 22 + ri * row_h
                done = prog >= (0.15 + ri * 0.22)
                box_c = (34, 197, 94, 255) if done else (71, 85, 105, 255)
                d.rounded_rectangle([card_x + 28, ry + 14, card_x + 74, ry + 60], radius=12, fill=box_c)
                if done:
                    d.text((card_x + 36, ry + 22), "OK", font=f_sm, fill=(15, 23, 42, 255))
                d.text((card_x + 98, ry + 18), item, font=f_md, fill=(248, 250, 252, 255))

        elif effect_name == "glass_widgets":
            widgets = list(params.get("widgets") or ["1080x1920", "30 FPS", "-14 LUFS"])[:3]
            y0, h_each = 305, 138
            w_each = (card_w - 32) // 3
            for wi, wtxt in enumerate(widgets):
                wx = card_x + wi * (w_each + 16)
                bob = int(math.sin(prog * 2 * math.pi + wi * 1.4) * 8)
                d.rounded_rectangle([wx, y0 + bob, wx + w_each, y0 + bob + h_each], radius=22, fill=(24, 30, 44, 222), outline=(148, 163, 184, 200), width=3)
                d.text((wx + 24, y0 + bob + 50), wtxt, font=f_md, fill=(248, 250, 252, 255))

        elif effect_name == "counter_card":
            y0, y1 = 315, 515
            d.rounded_rectangle([card_x, y0, card_x + card_w, y1], radius=26, fill=(15, 23, 42, 238), outline=(132, 204, 22, 225), width=3)
            label = str(params.get("label") or "VERIFIED METRIC")
            num_val = str(params.get("value") or "0")
            d.text((card_x + 34, y0 + 28), label, font=f_sm, fill=(148, 163, 184, 255))
            d.text((card_x + 34, y0 + 86), num_val, font=f_lg, fill=(132, 204, 22, 255))

        elif effect_name == "tools_card":
            title = str(params.get("title") or "ACTIVE STACK")
            items = list(params.get("items") or ["Instaloader", "Whisper", "FFmpeg"])[:3]
            y0, row_h = 315, 88
            tot_h = 84 + row_h * len(items)
            d.rounded_rectangle([card_x, y0, card_x + card_w, y0 + tot_h], radius=26, fill=(17, 24, 39, 240), outline=(217, 119, 87, 215), width=3)
            d.text((card_x + 32, y0 + 24), title, font=f_sm, fill=(217, 119, 87, 255))
            for ri, it in enumerate(items):
                ry = y0 + 74 + ri * row_h
                active = prog >= (ri * 0.25)
                fill_r = (38, 48, 66, 255) if active else (24, 30, 42, 230)
                d.rounded_rectangle([card_x + 24, ry, card_x + card_w - 24, ry + row_h - 14], radius=16, fill=fill_r)
                d.text((card_x + 44, ry + 18), f"> {it}", font=f_md, fill=(248, 250, 252, 255))

        elif effect_name == "dm_cta":
            kw = str(params.get("keyword") or "GROW").strip().upper()
            y0, y1 = 330, 468
            d.rounded_rectangle([card_x, y0, card_x + card_w, y1], radius=26, fill=(15, 23, 42, 244), outline=(132, 204, 22, 230), width=3)
            d.text((card_x + 36, y0 + 42), f"Comment {kw}", font=f_lg, fill=(248, 250, 252, 255))
            chips = [f"@user1: {kw}", f"@user2: {kw}!", f"@user3: {kw}"]
            for ci, ctext in enumerate(chips):
                if prog >= 0.15 + ci * 0.15:
                    cx0 = card_x + ci * int(card_w * 0.33)
                    cy0 = y1 + 24
                    d.rounded_rectangle([cx0, cy0, cx0 + int(card_w * 0.31), cy0 + 64], radius=32, fill=(30, 41, 59, 238), outline=(148, 163, 184, 200), width=2)
                    d.text((cx0 + 20, cy0 + 18), ctext, font=f_sm, fill=(132, 204, 22, 255))
            if prog >= 0.45:
                slide_t = min(1.0, (prog - 0.45) / 0.35)
                dm_y = int(y1 + 114 + (1.0 - slide_t) * -36)
                d.rounded_rectangle([card_x, dm_y, card_x + card_w, dm_y + 114], radius=24, fill=(248, 250, 252, 246))
                d.text((card_x + 30, dm_y + 20), f"DM SENT: Reply with {kw} -> Guide unlocked", font=f_sm, fill=(15, 23, 42, 255))
                d.text((card_x + 30, dm_y + 60), "Check your requests inbox", font=f_sm, fill=(71, 85, 105, 255))

        elif effect_name == "editorial_lower_third":
            kicker = str(params.get("kicker") or "EDITORIAL").upper()
            title = str(params.get("title") or "CREATIVE CRAFT")
            ease = min(1.0, prog / 0.28) if prog < 0.28 else (min(1.0, (1.0 - prog) / 0.20) if prog > 0.80 else 1.0)
            y0, h0 = 1120, 152
            bar_h = int(h0 * ease)
            d.rounded_rectangle([card_x, y0, card_x + card_w, y0 + h0], radius=18, fill=(10, 14, 23, int(232 * ease)))
            d.rounded_rectangle([card_x, y0, card_x + 12, y0 + max(12, bar_h)], radius=6, fill=(245, 158, 11, int(255 * ease)))
            if ease > 0.25:
                d.text((card_x + 34, y0 + 22), kicker, font=f_sm, fill=(245, 158, 11, int(255 * ease)))
                d.text((card_x + 34, y0 + 68), title, font=f_lg, fill=(248, 250, 252, int(255 * ease)))

        if (width, height) != (cw, ch):
            img = img.resize((width, height), Image.Resampling.LANCZOS)
        img.save(frames_dir / f"f_{fi:04d}.png", "PNG")
    return frames_dir


def render_catalog_effect(
    effect_name: str,
    input_mp4: Path,
    output_mp4: Path,
    cfg: EditorConfig,
    *,
    params: dict[str, Any] | None = None,
    facts_json: Path | None = None,
    width: int = 540,
    height: int = 960,
    fps: int = 30,
    duration_sec: float = 3.0,
) -> dict[str, Any]:
    """Deterministically render any Tier A/B/C catalog effect to `output_mp4` + extract a verification frame."""
    import cv2
    import numpy as np

    spec = get_catalog_effect(effect_name)
    if spec is None:
        raise ValueError(f"Effect '{effect_name}' is not registered in tools/video_editor/effects/catalog.json.")
    if spec.get("status") == "not_practical":
        raise ValueError(f"Effect '{effect_name}' is marked NOT PRACTICAL ON THIS MACHINE.")
    if not cfg.ffmpeg_bin:
        raise RuntimeError("FFmpeg missing.")

    merged_params = dict(spec.get("parameters") or {})
    if params:
        merged_params.update(params)

    if effect_name == "counter_card" or merged_params.get("requires_facts_json"):
        validate_counter_facts([str(merged_params.get("value") or "")], facts_json)

    tier = str(spec["tier"]).upper()
    output_mp4.parent.mkdir(parents=True, exist_ok=True)
    tmp_dir = output_mp4.parent / f"_fx_{effect_name}"
    if tmp_dir.exists():
        import shutil
        shutil.rmtree(tmp_dir, ignore_errors=True)
    tmp_dir.mkdir(parents=True, exist_ok=True)

    t0 = time.perf_counter()
    norm_vf = f"scale={width}:{height}:force_original_aspect_ratio=increase,crop={width}:{height},fps={fps},setsar=1,format=yuv420p"

    if tier == "A":
        if effect_name == "word_slam":
            ass_p = tmp_dir / "slam.ass"
            word = str(merged_params.get("word") or "BOOM!")
            sy = int(height * float(merged_params.get("y_pos", 460)) / 1920.0)
            sx = width // 2
            fsz = max(28, int(width * float(merged_params.get("font_size", 86)) / 1080.0))
            ass_body = (
                "[Script Info]\nScriptType: v4.00+\n"
                f"PlayResX: {width}\nPlayResY: {height}\n\n"
                "[V4+ Styles]\n"
                "Format: Name, Fontname, Fontsize, PrimaryColour, SecondaryColour, OutlineColour, BackColour, Bold, Italic, Underline, StrikeOut, ScaleX, ScaleY, Spacing, Angle, BorderStyle, Outline, Shadow, Alignment, MarginL, MarginR, MarginV, Encoding\n"
                f"Style: Default,Arial Black,{fsz},&H0000D6FF,&H0000D6FF,&H00120D08,&H00000000,1,0,0,0,100,100,0,0,1,4,2,5,40,40,40,1\n\n"
                "[Events]\nFormat: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text\n"
                f"Dialogue: 0,0:00:00.80,0:00:02.10,Default,,0,0,0,,{{\\pos({sx},{sy})\\fscx135\\fscy135\\t(0,110,\\fscx100\\fscy100)}}{word}\n"
            )
            atomic_write_text(ass_p, ass_body, encoding="utf-8")
            vf = f"{norm_vf},ass=slam.ass"
            cmd = [str(cfg.ffmpeg_bin), "-y", "-t", f"{duration_sec:.2f}", "-i", str(input_mp4.resolve()), "-vf", vf, "-c:v", "libx264", "-preset", "ultrafast", "-c:a", "copy", str(output_mp4.resolve())]
            subprocess.run(cmd, check=True, capture_output=True, cwd=str(tmp_dir))
            cmd = None
        elif effect_name == "golden_hour_slider":
            fc = (
                f"[0:v]{norm_vf},split=2[raw][w0];"
                "[w0]colortemperature=temperature=3600:mix=0.9,colorbalance=rm=0.06:bm=-0.04,eq=saturation=1.15[warm];"
                f"color=white@0.95:s=4x{height}:r={fps}:d={duration_sec:.2f}[bar];"
                "[raw][warm]overlay=x='if(lt(t,0.7),-W,if(lt(t,1.5),-W+(t-0.7)/0.8*W,0))':y=0[ov];"
                "[ov][bar]overlay=x='if(lt(t,0.7),-10,if(lt(t,1.5),(t-0.7)/0.8*W,W))':y=0[vout]"
            )
            cmd = [str(cfg.ffmpeg_bin), "-y", "-t", f"{duration_sec:.2f}", "-i", str(input_mp4), "-filter_complex", fc, "-map", "[vout]", "-c:v", "libx264", "-preset", "ultrafast", str(output_mp4)]
        elif effect_name == "moody_grade":
            vf = f"{norm_vf},curves=all='0/0.047 0.5/0.48 1/0.863',eq=saturation=0.85,vignette=angle=PI/5"
            cmd = [str(cfg.ffmpeg_bin), "-y", "-t", f"{duration_sec:.2f}", "-i", str(input_mp4), "-vf", vf, "-c:v", "libx264", "-preset", "ultrafast", str(output_mp4)]
        elif effect_name == "cinema_bars_grain":
            bh = max(20, int(height * 0.11))
            vf = f"{norm_vf},drawbox=x=0:y=0:w=iw:h={bh}:color=0x05070B:t=fill,drawbox=x=0:y=ih-{bh}:w=iw:h={bh}:color=0x05070B:t=fill,noise=alls=6:allf=t"
            cmd = [str(cfg.ffmpeg_bin), "-y", "-t", f"{duration_sec:.2f}", "-i", str(input_mp4), "-vf", vf, "-c:v", "libx264", "-preset", "ultrafast", str(output_mp4)]
        elif effect_name == "rgb_glitch":
            vf = f"{norm_vf},rgbashift=rh=-8:bh=8:enable='between(t,0.8,1.25)'"
            cmd = [str(cfg.ffmpeg_bin), "-y", "-t", f"{duration_sec:.2f}", "-i", str(input_mp4), "-vf", vf, "-c:v", "libx264", "-preset", "ultrafast", str(output_mp4)]
        elif effect_name == "bw_beat":
            vf = f"{norm_vf},hue=s=0:enable='between(t,0.8,1.5)',eq=contrast=1.15:enable='between(t,0.8,1.5)'"
            cmd = [str(cfg.ffmpeg_bin), "-y", "-t", f"{duration_sec:.2f}", "-i", str(input_mp4), "-vf", vf, "-c:v", "libx264", "-preset", "ultrafast", str(output_mp4)]
        elif effect_name == "punch_zoom":
            fc = (
                f"[0:v]{norm_vf},split=2[pz_base][pz_in];"
                f"[pz_in]crop=iw/1.15:ih/1.15:(iw-iw/1.15)/2:(ih-ih/1.15)/2,scale={width}:{height},setsar=1[pz_z];"
                "[pz_base][pz_z]overlay=0:0:enable='between(t,0.8,1.6)'[vout]"
            )
            cmd = [str(cfg.ffmpeg_bin), "-y", "-t", f"{duration_sec:.2f}", "-i", str(input_mp4), "-filter_complex", fc, "-map", "[vout]", "-c:v", "libx264", "-preset", "ultrafast", str(output_mp4)]
        elif effect_name == "whip_pan_blur":
            vf = f"{norm_vf},avgblur=sizeX=20:sizeY=1:enable='between(t,0.9,1.25)'"
            cmd = [str(cfg.ffmpeg_bin), "-y", "-t", f"{duration_sec:.2f}", "-i", str(input_mp4), "-vf", vf, "-c:v", "libx264", "-preset", "ultrafast", str(output_mp4)]
        elif effect_name == "light_leak":
            fc = (
                f"[0:v]{norm_vf},split=2[b][g0];"
                "[g0]gblur=sigma=24,colorchannelmixer=rr=0.90:gg=0.78:bb=0.45[gl];"
                "[b][gl]blend=all_mode=screen:all_opacity=0.40:enable='between(t,0.9,1.3)'[vout]"
            )
            cmd = [str(cfg.ffmpeg_bin), "-y", "-t", f"{duration_sec:.2f}", "-i", str(input_mp4), "-filter_complex", fc, "-map", "[vout]", "-c:v", "libx264", "-preset", "ultrafast", str(output_mp4)]
        elif effect_name == "spotlight":
            vf = f"{norm_vf},vignette=angle=PI/3.2"
            cmd = [str(cfg.ffmpeg_bin), "-y", "-t", f"{duration_sec:.2f}", "-i", str(input_mp4), "-vf", vf, "-c:v", "libx264", "-preset", "ultrafast", str(output_mp4)]
        elif effect_name == "speed_ramp":
            vf = (
                f"{norm_vf},setpts='if(lt(T,0.7),PTS,if(lt(T,1.5),0.7/TB+(PTS-0.7/TB)*0.55,PTS-0.36/TB))',"
                f"fps={fps}"
            )
            cmd = [str(cfg.ffmpeg_bin), "-y", "-t", f"{duration_sec:.2f}", "-i", str(input_mp4), "-vf", vf, "-c:v", "libx264", "-preset", "ultrafast", str(output_mp4)]
        elif effect_name == "camera_shake_impact":
            amp = int(merged_params.get("amplitude_px", 14))
            d_sec = float(merged_params.get("duration_sec", 0.30))
            cw = max(64, int(width * 0.92) // 2 * 2)
            ch = max(64, int(height * 0.92) // 2 * 2)
            x_e = f"(iw-{cw})/2+if(between(t,0.8,{0.8 + d_sec:.2f}),{amp}*exp(-6*(t-0.8))*sin(55*(t-0.8)),0)"
            y_e = f"(ih-{ch})/2+if(between(t,0.8,{0.8 + d_sec:.2f}),{int(amp * 0.7)}*exp(-6*(t-0.8))*cos(48*(t-0.8)),0)"
            vf = f"{norm_vf},crop={cw}:{ch}:'{x_e}':'{y_e}',scale={width}:{height},setsar=1"
            cmd = [str(cfg.ffmpeg_bin), "-y", "-t", f"{duration_sec:.2f}", "-i", str(input_mp4), "-vf", vf, "-c:v", "libx264", "-preset", "ultrafast", str(output_mp4)]
        elif effect_name == "film_burn_transition":
            op = float(merged_params.get("opacity", 0.45))
            d_sec = float(merged_params.get("duration_sec", 0.35))
            t_s, t_m, t_e = 0.85, 0.85 + d_sec * 0.5, 0.85 + d_sec
            fc = (
                f"[0:v]{norm_vf},format=gbrp,split=2[fb_base][fb_g];"
                f"[fb_g]gblur=sigma=32,colorchannelmixer=rr=1.0:gg=0.58:bb=0.22,"
                f"fade=t=in:st={t_s:.2f}:d={d_sec*0.5:.2f}:color=black,"
                f"fade=t=out:st={t_m:.2f}:d={d_sec*0.5:.2f}:color=black[fb_burn];"
                f"[fb_base][fb_burn]blend=all_mode=screen:all_opacity={op:.2f}:enable='between(t,{t_s:.2f},{t_e:.2f})',format=yuv420p[vout]"
            )
            cmd = [str(cfg.ffmpeg_bin), "-y", "-t", f"{duration_sec:.2f}", "-i", str(input_mp4), "-filter_complex", fc, "-map", "[vout]", "-c:v", "libx264", "-preset", "ultrafast", str(output_mp4)]
        else:  # before_after_slider
            fc = (
                f"[0:v]{norm_vf},split=2[raw][enh0];"
                "[enh0]eq=contrast=1.12:saturation=1.18[enh];"
                f"[raw][enh]overlay=x='if(lt(t,0.5),-W/2,if(lt(t,1.5),-W+(t-0.5)*W,0))':y=0[vout]"
            )
            cmd = [str(cfg.ffmpeg_bin), "-y", "-t", f"{duration_sec:.2f}", "-i", str(input_mp4), "-filter_complex", fc, "-map", "[vout]", "-c:v", "libx264", "-preset", "ultrafast", str(output_mp4)]
        if cmd is not None:
            subprocess.run(cmd, check=True, capture_output=True)

    elif tier == "B":
        ov_dir = _render_tier_b_overlay_frames(effect_name, width, height, fps, duration_sec, merged_params, tmp_dir / "ov")
        fc = f"[0:v]{norm_vf}[base];[1:v]fps={fps},format=rgba[ov];[base][ov]overlay=0:0:shortest=1,format=yuv420p[vout]"
        cmd = [
            str(cfg.ffmpeg_bin),
            "-y",
            "-t",
            f"{duration_sec:.2f}",
            "-i",
            str(input_mp4),
            "-framerate",
            str(fps),
            "-i",
            str(ov_dir / "f_%04d.png"),
            "-filter_complex",
            fc,
            "-map",
            "[vout]",
            "-c:v",
            "libx264",
            "-preset",
            "ultrafast",
            str(output_mp4),
        ]
        if cmd is not None:
            subprocess.run(cmd, check=True, capture_output=True)

    else:  # Tier C: u2netp ONNX person cutout compositing
        cap = cv2.VideoCapture(str(input_mp4))
        out_frames_dir = tmp_dir / "cut_frames"
        out_frames_dir.mkdir(parents=True, exist_ok=True)
        n_frames = max(2, int(round(duration_sec * fps)))
        for fi in range(n_frames):
            ok, fr = cap.read()
            if not ok or fr is None:
                cap.set(cv2.CAP_PROP_POS_FRAMES, 0)
                ok, fr = cap.read()
            fr_rsz = cv2.resize(fr, (width, height))
            mask = extract_person_mask(fr_rsz, cfg, input_size=int(merged_params.get("input_cutout_size", 256)))
            m3 = mask[..., None]
            prog = fi / max(1, n_frames - 1)
            bg = cv2.GaussianBlur(fr_rsz, (25, 25), 0)
            bg = (bg.astype(np.float32) * 0.45).astype(np.uint8)

            if effect_name == "text_behind_head":
                cv2.putText(bg, "EDGE", (int(width * 0.14), int(height * 0.44)), cv2.FONT_HERSHEY_DUPLEX, max(1.6, width / 260.0), (235, 240, 248), max(4, width // 90), cv2.LINE_AA)
                comp = (fr_rsz * m3 + bg * (1.0 - m3)).astype(np.uint8)
            elif effect_name == "face_bubble":
                comp = (fr_rsz * m3 + bg * (1.0 - m3)).astype(np.uint8)
                cv2.circle(comp, (width // 2, int(height * 0.45)), int(width * 0.34), (132, 204, 22), 4, cv2.LINE_AA)
            elif effect_name == "clones":
                fg_only = (fr_rsz * m3).astype(np.float32)
                comp_f = bg.astype(np.float32).copy()
                shift = int(width * 0.24)
                for dx in (-shift, shift):
                    M = np.float32([[1, 0, dx], [0, 1, 0]])
                    sh_fg = cv2.warpAffine(fg_only, M, (width, height))
                    sh_m = cv2.warpAffine(mask, M, (width, height))[..., None] * 0.75
                    comp_f = sh_fg * 0.75 + comp_f * (1.0 - sh_m)
                comp = np.clip(fr_rsz * m3 + comp_f * (1.0 - m3), 0, 255).astype(np.uint8)
            elif effect_name == "sticker_freeze":
                k = cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (17, 17))
                dil = cv2.dilate((mask > 0.45).astype(np.uint8), k).astype(np.float32)[..., None]
                sticker_bg = np.full_like(fr_rsz, (242, 238, 228))
                with_border = (sticker_bg * dil + bg * (1.0 - dil)).astype(np.uint8)
                comp = (fr_rsz * m3 + with_border * (1.0 - m3)).astype(np.uint8)
            elif effect_name == "3x3_wall":
                tile_w, tile_h = width // 3, height // 3
                tile = cv2.resize(fr_rsz, (tile_w, tile_h))
                wall = np.tile(tile, (3, 3, 1))
                wall = cv2.resize(wall, (width, height))
                comp = (fr_rsz * m3 + wall * (1.0 - m3)).astype(np.uint8)
            else:  # orbit_ring
                comp_f = bg.astype(np.float32).copy()
                for ci in range(6):
                    ang = prog * 2 * math.pi + ci * (2 * math.pi / 6.0)
                    ox = int(width * 0.5 + math.cos(ang) * width * 0.34)
                    oy = int(height * 0.46 + math.sin(ang) * height * 0.12)
                    cw, ch = max(48, width // 6), max(84, height // 6)
                    card = cv2.resize(fr_rsz, (cw, ch))
                    x0 = max(0, min(width - cw, ox - cw // 2))
                    y0 = max(0, min(height - ch, oy - ch // 2))
                    cv2.rectangle(card, (0, 0), (cw - 1, ch - 1), (212, 175, 55), 3)
                    comp_f[y0 : y0 + ch, x0 : x0 + cw] = card
                comp = np.clip(fr_rsz * m3 + comp_f * (1.0 - m3), 0, 255).astype(np.uint8)

            cv2.imwrite(str(out_frames_dir / f"c_{fi:04d}.jpg"), comp)
        cap.release()
        cmd = [
            str(cfg.ffmpeg_bin),
            "-y",
            "-framerate",
            str(fps),
            "-i",
            str(out_frames_dir / "c_%04d.jpg"),
            "-c:v",
            "libx264",
            "-preset",
            "ultrafast",
            "-pix_fmt",
            "yuv420p",
            str(output_mp4),
        ]
        if cmd is not None:
            subprocess.run(cmd, check=True, capture_output=True)

    render_sec = round(time.perf_counter() - t0, 3)

    # Save representative mid-frame JPG
    cap_o = cv2.VideoCapture(str(output_mp4))
    tot = max(1, int(cap_o.get(cv2.CAP_PROP_FRAME_COUNT) or 1))
    cap_o.set(cv2.CAP_PROP_POS_FRAMES, min(tot - 1, int(tot * 0.45)))
    ok_o, fr_o = cap_o.read()
    cap_o.release()
    frame_jpg = output_mp4.with_suffix(".jpg")
    if ok_o and fr_o is not None:
        cv2.imwrite(str(frame_jpg), fr_o)

    import shutil
    shutil.rmtree(tmp_dir, ignore_errors=True)
    return {
        "ok": output_mp4.is_file(),
        "effect": effect_name,
        "tier": tier,
        "implementation": spec["implementation"],
        "cost_class": spec["cost_class"],
        "render_sec": render_sec,
        "out_mp4": str(output_mp4),
        "frame_jpg": str(frame_jpg),
    }


def build_tier_contact_sheet(results: list[dict[str, Any]], out_jpg: Path, *, title: str) -> Path:
    """Assemble labeled verification frames for a tier into a compact contact sheet."""
    import cv2
    import numpy as np

    valid = [r for r in results if r.get("frame_jpg") and Path(str(r["frame_jpg"])).is_file()]
    if not valid:
        raise ValueError(f"No frames available to build contact sheet {out_jpg}")
    cols = min(4, len(valid))
    rows = (len(valid) + cols - 1) // cols
    tw, th = 270, 480
    hdr_h = 36
    canvas = np.zeros((hdr_h + rows * th, cols * tw, 3), dtype=np.uint8)
    canvas[:, :] = (14, 16, 22)
    cv2.putText(canvas, title[:70], (10, 24), cv2.FONT_HERSHEY_SIMPLEX, 0.6, (240, 244, 248), 2, cv2.LINE_AA)
    for idx, rec in enumerate(valid):
        r, c = divmod(idx, cols)
        im = cv2.imread(str(rec["frame_jpg"]))
        if im is None:
            continue
        rsz = cv2.resize(im, (tw, th))
        y0, x0 = hdr_h + r * th, c * tw
        canvas[y0 : y0 + th, x0 : x0 + tw] = rsz
        lbl = f"{rec['effect']} ({rec['render_sec']:.2f}s)"
        cv2.rectangle(canvas, (x0, y0), (x0 + tw, y0 + 24), (0, 0, 0), -1)
        cv2.putText(canvas, lbl[:34], (x0 + 6, y0 + 17), cv2.FONT_HERSHEY_SIMPLEX, 0.44, (132, 204, 22), 1, cv2.LINE_AA)
    out_jpg.parent.mkdir(parents=True, exist_ok=True)
    cv2.imwrite(str(out_jpg), canvas, [int(cv2.IMWRITE_JPEG_QUALITY), 88])
    return out_jpg
