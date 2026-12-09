"""Phase 7 benchmark: Compare HyperFrames vs Remotion (5s, 1080x1920, 30fps) for render time, peak RAM, and frame quality."""

from __future__ import annotations

import json
import os
import subprocess
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))

from tools.video_editor.config import load_config
from tools.video_editor.schemas import BrandKitConfig, EditBlueprint, EditCut, MotionOverlay


import ctypes
from ctypes import wintypes


class _PROCESSENTRY32W(ctypes.Structure):
    _fields_ = [
        ("dwSize", wintypes.DWORD),
        ("cntUsage", wintypes.DWORD),
        ("th32ProcessID", wintypes.DWORD),
        ("th32DefaultHeapID", ctypes.POINTER(ctypes.c_ulong)),
        ("th32ModuleID", wintypes.DWORD),
        ("cntThreads", wintypes.DWORD),
        ("th32ParentProcessID", wintypes.DWORD),
        ("pcPriClassBase", ctypes.c_long),
        ("dwFlags", wintypes.DWORD),
        ("szExeFile", wintypes.WCHAR * 260),
    ]


class _PROCESS_MEMORY_COUNTERS(ctypes.Structure):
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


def _ps_tree_mem_mb(root_pid: int) -> float:
    """Measure total working set MB of `root_pid` + descendants using native Win32 APIs (zero subprocess overhead)."""
    k32 = ctypes.windll.kernel32
    psapi = ctypes.windll.psapi
    snap = k32.CreateToolhelp32Snapshot(0x00000002, 0)
    if snap in (-1, 0):
        return 0.0
    children: dict[int, list[int]] = {}
    try:
        pe = _PROCESSENTRY32W()
        pe.dwSize = ctypes.sizeof(_PROCESSENTRY32W)
        ok = k32.Process32FirstW(snap, ctypes.byref(pe))
        while ok:
            children.setdefault(int(pe.th32ParentProcessID), []).append(int(pe.th32ProcessID))
            ok = k32.Process32NextW(snap, ctypes.byref(pe))
    finally:
        k32.CloseHandle(snap)
    tree = {root_pid}
    stack = [root_pid]
    while stack:
        cur = stack.pop()
        for ch in children.get(cur, ()):
            if ch not in tree:
                tree.add(ch)
                stack.append(ch)
    total = 0
    pmc = _PROCESS_MEMORY_COUNTERS()
    pmc.cb = ctypes.sizeof(_PROCESS_MEMORY_COUNTERS)
    for pid in tree:
        h = k32.OpenProcess(0x0400 | 0x0010, False, pid)
        if h:
            try:
                if psapi.GetProcessMemoryInfo(h, ctypes.byref(pmc), pmc.cb):
                    total += int(pmc.WorkingSetSize)
            finally:
                k32.CloseHandle(h)
    return round(total / (1024 * 1024), 2)


def _kill_proc_tree(pid: int) -> None:
    subprocess.run(["taskkill", "/F", "/T", "/PID", str(pid)], capture_output=True, check=False)


def _run_timed_with_peak_ram(cmd: list[str], cwd: Path, env: dict[str, str], log_prefix: Path, timeout_sec: float = 180.0) -> dict:
    out_path = Path(str(log_prefix) + ".stdout.log")
    err_path = Path(str(log_prefix) + ".stderr.log")
    t0 = time.perf_counter()
    timed_out = False
    with out_path.open("w", encoding="utf-8", errors="replace") as f_out, err_path.open("w", encoding="utf-8", errors="replace") as f_err:
        proc = subprocess.Popen(cmd, cwd=str(cwd), env=env, stdout=f_out, stderr=f_err, text=True)
        peak_mb = 0.0
        while proc.poll() is None:
            m = _ps_tree_mem_mb(proc.pid)
            if m > peak_mb:
                peak_mb = m
            if time.perf_counter() - t0 > timeout_sec:
                timed_out = True
                _kill_proc_tree(proc.pid)
                break
            time.sleep(0.5)
        try:
            proc.wait(timeout=10)
        except Exception:
            pass
    dt_sec = round(time.perf_counter() - t0, 2)
    out = out_path.read_text(encoding="utf-8", errors="replace") if out_path.is_file() else ""
    err = err_path.read_text(encoding="utf-8", errors="replace") if err_path.is_file() else ""
    return {
        "returncode": proc.returncode,
        "timed_out": timed_out,
        "render_sec": dt_sec,
        "peak_ram_mb": round(peak_mb, 2),
        "stdout": out[-1500:],
        "stderr": err[-1500:],
    }


def main() -> None:
    cfg = load_config()
    hf_dir = Path(__file__).resolve().parent
    ffmpeg_dir = str(cfg.ffmpeg_bin.parent) if cfg.ffmpeg_bin else ""
    env = os.environ.copy()
    if ffmpeg_dir:
        env["PATH"] = ffmpeg_dir + os.pathsep + env.get("PATH", "")
    chrome_p = Path("C:/Program Files/Google/Chrome/Application/chrome.exe")
    edge_p = Path("C:/Program Files (x86)/Microsoft/Edge/Application/msedge.exe")
    browser_p = str(chrome_p if chrome_p.is_file() else edge_p)
    env["HYPERFRAMES_BROWSER_PATH"] = browser_p
    env["PUPPETEER_EXECUTABLE_PATH"] = browser_p
    env["PRODUCER_LOW_MEMORY_MODE"] = "1"

    hf_out = hf_dir / "hf_apple_toggles.mp4"
    hf_cmd = [
        str(hf_dir / "node_modules" / ".bin" / "hyperframes.cmd"),
        "render",
        "-c",
        "index.html",
        "--resolution",
        "portrait",
        "--fps",
        "30",
        "--workers",
        "1",
        "--no-browser-gpu",
        "--frames-cache-dir",
        "off",
        "--output",
        str(hf_out),
    ]
    print("STEP 1: starting hyperframes render...", flush=True)
    hf_res = _run_timed_with_peak_ram(hf_cmd, hf_dir, env, hf_dir / "hf_run", timeout_sec=180.0)
    print(f"STEP 1 done: rc={hf_res['returncode']} sec={hf_res['render_sec']} ram={hf_res['peak_ram_mb']} timed_out={hf_res['timed_out']}", flush=True)
    hf_res["out_exists"] = hf_out.is_file()
    hf_res["size_bytes"] = hf_out.stat().st_size if hf_out.is_file() else 0

    # Save mid-frame JPG from HyperFrames render
    if hf_out.is_file() and cfg.ffmpeg_bin:
        subprocess.run(
            [str(cfg.ffmpeg_bin), "-y", "-ss", "2.5", "-i", str(hf_out), "-frames:v", "1", str(hf_dir / "hf_mid.jpg")],
            check=False,
            capture_output=True,
        )

    # Compare with Remotion render of a similar 5s 1080x1920 @ 30fps card via tools/video_editor/motion_remotion
    remotion_dir = ROOT / "tools" / "video_editor" / "motion_remotion"
    rem_props = hf_dir / "remotion_props.json"
    rem_out = hf_dir / "rem_card_5s.mp4"
    props = {
        "template": "title_card",
        "headline": "Hook Cut | Auto Color",
        "subtext": "Safe Captions · 5s 1080x1920 @ 30fps card",
        "accentColor": "#22C55E",
        "width": 1080,
        "height": 1920,
        "durationInFrames": 150,
        "fps": 30,
        "yAnchor": "top",
    }
    rem_props.write_text(json.dumps(props, indent=2), encoding="utf-8")
    import socket
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(("127.0.0.1", 0))
        rem_port = str(s.getsockname()[1])
    rem_cmd = [
        str(remotion_dir / "node_modules" / ".bin" / "remotion.cmd"),
        "render",
        "src/index.ts",
        "MotionCard",
        str(rem_out),
        "--props",
        str(rem_props),
        "--frames",
        "0-149",
        "--concurrency",
        "1",
        "--port",
        rem_port,
        "--browser-executable",
        browser_p,
    ]
    print("STEP 2: starting remotion render...", flush=True)
    rem_res = _run_timed_with_peak_ram(rem_cmd, remotion_dir, env, hf_dir / "rem_run", timeout_sec=180.0)
    print(f"STEP 2 done: rc={rem_res['returncode']} sec={rem_res['render_sec']} ram={rem_res['peak_ram_mb']} timed_out={rem_res['timed_out']}", flush=True)
    rem_res["out_exists"] = rem_out.is_file()
    rem_res["size_bytes"] = rem_out.stat().st_size if rem_out.is_file() else 0
    if rem_out.is_file() and cfg.ffmpeg_bin:
        subprocess.run(
            [str(cfg.ffmpeg_bin), "-y", "-ss", "2.5", "-i", str(rem_out), "-frames:v", "1", str(hf_dir / "rem_mid.jpg")],
            check=False,
            capture_output=True,
        )

    out_summary = {"browser_used": browser_p, "hyperframes": hf_res, "remotion": rem_res}
    (hf_dir / "benchmark_result.json").write_text(json.dumps(out_summary, indent=2), encoding="utf-8")
    print(json.dumps(out_summary, indent=2))


if __name__ == "__main__":
    main()
