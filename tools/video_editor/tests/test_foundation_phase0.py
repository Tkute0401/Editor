"""Phase 0 baseline tests: smoke CLI and runtime version collection."""

from __future__ import annotations

from pathlib import Path

import pytest

from tools.video_editor.config import EditorConfig, load_config
from tools.video_editor.smoke import collect_runtime_versions, run_smoke_project


def test_collect_runtime_versions() -> None:
    cfg = load_config()
    versions = collect_runtime_versions(cfg)
    assert versions["python"]
    assert "ffmpeg" in versions
    assert "node" in versions


@pytest.mark.slow
def test_smoke_project_renders_and_verifies(tmp_path: Path) -> None:
    cfg = load_config()
    isolated_cfg = EditorConfig(
        repo_root=cfg.repo_root,
        storage_root=tmp_path / "storage",
        projects_root=tmp_path / "projects",
        tools_cache_bin=cfg.tools_cache_bin,
        hf_home=tmp_path / "hf",
        temp_root=tmp_path / "tmp_work",
        remotion_cache=tmp_path / "remotion",
        pexels_api_key="",
        pixabay_api_key="",
        whisper_model_cpu="base",
        whisper_compute_cpu="int8",
        whisper_cpu_threads=4,
    )
    res = run_smoke_project(isolated_cfg, project_slug="smoke-unit")
    metrics = res["metrics"]
    assert metrics["verified"] is True
    assert abs(metrics["duration_sec"] - 10.0) <= 0.6
    assert Path(metrics["output_mp4"]).exists()
    assert res["timings_sec"]["total"] > 0
