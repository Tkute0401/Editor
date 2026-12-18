"""Supply Pass Phase 1 tests: CLIP ViT-B/32 ONNX scoring & Depth Anything V2 SMALL 2.5D parallax."""

from __future__ import annotations

import hashlib
from pathlib import Path

import numpy as np
import pytest
from PIL import Image

from tools.video_editor import broll_sourcing, local_vision
from tools.video_editor.config import EditorConfig, load_config
from tools.video_editor.schemas import MediaItem, ProjectManifest, TranscriptSegment, WordTimestamp


def _isolated_cfg(tmp_path: Path) -> EditorConfig:
    base = load_config()
    return EditorConfig(
        repo_root=base.repo_root,
        storage_root=tmp_path / "storage",
        projects_root=tmp_path / "projects",
        tools_cache_bin=base.tools_cache_bin,
        hf_home=tmp_path / "hf",
        temp_root=tmp_path / "tmp",
        remotion_cache=tmp_path / "remotion",
        pexels_api_key="",
        pixabay_api_key="",
        whisper_model_cpu="base",
        whisper_compute_cpu="int8",
        whisper_cpu_threads=4,
    )


@pytest.mark.requires_local_state
def test_models_registry_licenses_and_size_under_600mb() -> None:
    cfg = load_config()
    models_md = cfg.storage_root / "models" / "MODELS.md"
    if not models_md.is_file():
        pytest.skip("Requires local .video_editor_storage/models/MODELS.md (not present on clean clone).")
    txt = models_md.read_text(encoding="utf-8")
    assert "MIT" in txt
    assert "Apache-2.0" in txt
    assert "CC-BY-NC" not in txt or "rejected" in txt.lower()

    clip_vis = cfg.storage_root / "models" / "clip" / "vision_model_int8.onnx"
    clip_txt = cfg.storage_root / "models" / "clip" / "text_model_int8.onnx"
    clip_tok = cfg.storage_root / "models" / "clip" / "tokenizer.json"
    depth_p = cfg.storage_root / "models" / "depth" / "depth_anything_v2_small.onnx"
    for p in (clip_vis, clip_txt, clip_tok, depth_p):
        assert p.is_file(), f"Missing model file: {p}"
        h = hashlib.sha256(p.read_bytes()).hexdigest()
        assert h in txt

    total_mb = sum(p.stat().st_size for p in (clip_vis, clip_txt, clip_tok, depth_p)) / (1024 * 1024)
    assert total_mb <= 600.0


def test_broll_sourcing_runs_local_clip_first_and_only_finalists_to_vision(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    cfg = _isolated_cfg(tmp_path)
    proj = cfg.projects_root / "clip-gate-proj"
    (proj / "05_research" / "frames").mkdir(parents=True)

    items = []
    for i in range(5):
        cid = f"broll_00{i + 1}"
        fpaths = []
        for tag in ("start", "mid", "end"):
            p = proj / "05_research" / "frames" / f"{cid}_{tag}.jpg"
            Image.new("RGB", (64, 64), (20 + i * 30, 80, 120)).save(p)
            fpaths.append(p)
        items.append(
            MediaItem(
                clip_id=cid,
                orig_filename=f"{cid}.mp4",
                relative_path=f"01_input/broll_stock/{cid}.mp4",
                category="broll_stock",
                media_kind="video",
                width=1080,
                height=1920,
                duration_sec=4.0,
                motion_score=0.5,
                license="CC0-1.0",
                analyzed=True,
            )
        )

    manifest = ProjectManifest(project_slug="clip-gate-proj", target_format="format_1_shorts", items=items)
    segments = [
        TranscriptSegment(
            id=1,
            clip_id="raw_001",
            start=0.0,
            end=4.0,
            text="Order flow chart breakout analysis.",
            words=[WordTimestamp(word="Order", start=0.1, end=0.5)],
        )
    ]

    # broll_001 and broll_002 score high in CLIP; others score < 2.2 so they must NOT call vision LLM
    clip_map = {"broll_001": 4.4, "broll_002": 4.35, "broll_003": 1.6, "broll_004": 1.7, "broll_005": 1.5}

    def _fake_clip(beat_text, frame_paths, cfg_in, *, queries=None):
        cid = frame_paths[0].stem.rsplit("_", 1)[0]
        return {"score": clip_map[cid], "max_cosine": 0.25, "sec_per_image": 0.04}

    vision_calls: list[str] = []

    def _fake_call_role(role, **kwargs):
        if role == "text_fast":
            return {"ok": True, "text": '[{"type":"LITERAL","query":"order flow chart"}]'}
        if role == "vision":
            cid = Path(kwargs["image_paths"][0]).stem.rsplit("_", 1)[0]
            vision_calls.append(cid)
            return {
                "ok": True,
                "provider": "gemini",
                "model": "gemini-3.5-flash",
                "text": '{"relevance":5,"quality":4,"in_frame_motion":4,"brand_fit":4,"has_third_party_logo":false}',
            }
        return {"ok": False, "reason": "unused"}

    monkeypatch.setattr(broll_sourcing, "_try_local_clip_onnx_score", _fake_clip)
    monkeypatch.setattr(broll_sourcing, "call_role", _fake_call_role)
    monkeypatch.setattr(broll_sourcing, "is_role_healthy", lambda role, cfg_in: role == "vision")

    res = broll_sourcing.source_broll_for_beats(proj, manifest, segments, cfg, fetch_remote=False)
    assert res["beats_count"] == 1
    # Vision LLM was invoked ONLY on the top CLIP finalists/ties, never on the low-scoring 3
    assert set(vision_calls) == {"broll_001", "broll_002"}


@pytest.mark.slow
def test_parallax_25d_opencv_remap_requires_10pct_and_produces_video(tmp_path: Path) -> None:
    cfg = load_config()
    cfg = EditorConfig(
        repo_root=cfg.repo_root,
        storage_root=cfg.storage_root,
        projects_root=tmp_path / "projects",
        tools_cache_bin=cfg.tools_cache_bin,
        hf_home=tmp_path / "hf",
        temp_root=tmp_path / "tmp",
        remotion_cache=tmp_path / "remotion",
        pexels_api_key="",
        pixabay_api_key="",
        whisper_model_cpu="base",
        whisper_compute_cpu="int8",
        whisper_cpu_threads=4,
    )
    still = tmp_path / "fixture_still.png"
    arr = np.zeros((320, 180, 3), dtype=np.uint8)
    arr[40:280, 30:150] = (40, 200, 120)
    arr[100:220, 60:120] = (240, 80, 60)
    Image.fromarray(arr).save(still)

    out_mp4 = tmp_path / "parallax.mp4"
    # Camera move < 10% must be rejected
    with pytest.raises(ValueError, match=">= 10%"):
        local_vision.render_parallax_25d_opencv(
            still,
            out_mp4,
            duration_sec=1.0,
            width=180,
            height=320,
            fps=10,
            cfg=cfg,
            motion_scale=1.05,
            depth_map_override=np.linspace(0.0, 1.0, 320 * 180, dtype=np.float32).reshape(320, 180),
        )

    # Real Depth Anything V2 SMALL ONNX inference (or deterministic depth_map_override on clean clone) + OpenCV remap + FFmpeg pipe
    depth_onnx = cfg.storage_root / "models" / "depth" / "depth_anything_v2_small.onnx"
    d_override = None if depth_onnx.is_file() else np.linspace(0.0, 1.0, 320 * 180, dtype=np.float32).reshape(320, 180)
    res = local_vision.render_parallax_25d_opencv(
        still,
        out_mp4,
        duration_sec=1.0,
        width=180,
        height=320,
        fps=10,
        cfg=cfg,
        motion_scale=1.12,
        depth_map_override=d_override,
    )
    assert res["ok"] is True, res
    assert out_mp4.is_file() and out_mp4.stat().st_size > 2000
    assert res["motion_scale"] >= 1.10


def test_real_clip_scoring_benchmark() -> None:
    cfg = load_config()
    frame = cfg.storage_root / "projects" / "trade-with-edge" / "02_index" / "sheets" / "analysis" / "hook_0.5s.jpg"
    if not frame.is_file():
        pytest.skip("trade-with-edge frame not present")
    res = local_vision.score_frames_with_clip(["man talking on camera with microphone", "ocean waves"], [frame], cfg)
    assert res is not None
    assert res["sec_per_image"] < 2.0
    assert res["query_scores"]["man talking on camera with microphone"] > res["query_scores"]["ocean waves"]
