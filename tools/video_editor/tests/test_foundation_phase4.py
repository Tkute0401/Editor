"""Phase 4 tests: global_library LICENSE_REGISTRY.csv, suspicious name flagging, and ASSET_RISK.md."""

from __future__ import annotations

import csv
import json
from pathlib import Path

from tools.video_editor.config import EditorConfig, load_config
from tools.video_editor.global_library import audit_used_assets_for_risk, detect_suspicious_asset_name, generate_license_registry
from tools.video_editor.schemas import EditBlueprint, EditCut, ProjectManifest, SfxTrigger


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


def test_generate_license_registry_and_flag_suspicious_names(tmp_path: Path) -> None:
    cfg = _isolated_cfg(tmp_path)
    lib = cfg.global_library_root
    (lib / "music").mkdir(parents=True)
    (lib / "sfx" / "transitions").mkdir(parents=True)

    normal_mp3 = lib / "music" / "curious_mind.mp3"
    ripped_mp3 = lib / "music" / "X2Download.app - epic beat.mp3"
    woosh_wav = lib / "sfx" / "transitions" / "Woosh 1.wav"
    normal_mp3.write_bytes(b"mp3")
    ripped_mp3.write_bytes(b"mp3")
    woosh_wav.write_bytes(b"wav")

    drive_sources = {
        "files": [
            {
                "drive_id": "abc123",
                "url": "https://drive.google.com/open?id=abc123",
                "local_rel": "sfx/transitions/Woosh 1.wav",
            }
        ],
        "folders": [
            {
                "name": "Sfx P1",
                "local_rel": "packs/Sfx_P1",
                "items": [
                    {"id": "boom1", "path": "Boom_Library_BOOM_ONE_Update_24-12_WAV-ViP.part1.rar"}
                ],
            }
        ],
    }
    (lib / "drive_sources.json").write_text(json.dumps(drive_sources), encoding="utf-8")

    res = generate_license_registry(cfg)
    csv_path = Path(res["registry_path"])
    assert csv_path.is_file()
    assert res["total_entries"] == 4
    assert res["unknown_count"] == 4
    assert res["flagged_count"] == 2

    flagged_paths = {f["path"] for f in res["flagged_files"]}
    assert any("X2Download" in p for p in flagged_paths)
    assert any("boom_library" in p.lower() for p in flagged_paths)
    # Must never delete anything
    assert ripped_mp3.exists()

    with csv_path.open("r", encoding="utf-8", newline="") as fh:
        rows = list(csv.DictReader(fh))
    assert list(rows[0].keys())[:5] == ["path", "type", "origin", "license", "safe_for_client_delivery"]
    assert "excluded" in rows[0] and "cleared" in rows[0]
    by_path = {r["path"]: r for r in rows}
    assert by_path["sfx/transitions/Woosh 1.wav"]["origin"] == "https://drive.google.com/open?id=abc123"
    assert by_path["sfx/transitions/Woosh 1.wav"]["license"] == "UNKNOWN"
    assert by_path["sfx/transitions/Woosh 1.wav"]["safe_for_client_delivery"] == "unknown"
    assert by_path["music/X2Download.app - epic beat.mp3"]["safe_for_client_delivery"] == "no"
    assert detect_suspicious_asset_name("Boom_Library_test.wav") is not None


def test_audit_used_assets_for_risk_writes_asset_risk_md(tmp_path: Path) -> None:
    cfg = _isolated_cfg(tmp_path)
    lib = cfg.global_library_root
    (lib / "music").mkdir(parents=True)
    (lib / "sfx" / "transitions").mkdir(parents=True)
    (lib / "music" / "curious mind.mp3").write_bytes(b"mp3")
    (lib / "sfx" / "transitions" / "Woosh 1.wav").write_bytes(b"wav")
    (lib / "drive_sources.json").write_text(json.dumps({"files": [], "folders": []}), encoding="utf-8")
    generate_license_registry(cfg)

    proj = cfg.projects_root / "risk-proj"
    proj.mkdir(parents=True)
    manifest = ProjectManifest(project_slug="risk-proj", target_format="format_1_shorts")
    bp = EditBlueprint(
        project_slug="risk-proj",
        target_format="format_1_shorts",
        cuts=[EditCut(clip_id="raw_001", source_start=0.0, source_end=5.0)],
        sfx=[SfxTrigger(sfx_name="whoosh", timeline_at=1.0)],
        music_track="curious mind.mp3",
        mentor_council=["hayden-hillier-smith"],
        lead_editor="hayden-hillier-smith",
    )

    # Flag off by default: zero blocking or license warnings
    audit_off = audit_used_assets_for_risk(bp, manifest, proj, cfg, write_report=True, client_delivery=True)
    assert audit_off["blocked"] is False
    assert audit_off["warnings"] == []

    # Flag on: flags UNKNOWN assets and writes ASSET_RISK.md
    from dataclasses import replace

    cfg_on = replace(cfg, enforce_license_gate=True)
    audit = audit_used_assets_for_risk(bp, manifest, proj, cfg_on, write_report=True)
    assert len(audit["warnings"]) == 1
    assert "ASSET_LICENSE_RISK" in audit["warnings"][0]
    risk_md = Path(audit["report_path"])
    assert risk_md.is_file()
    txt = risk_md.read_text(encoding="utf-8")
    assert "curious mind.mp3" in txt
    assert "Woosh 1.wav" in txt
    assert "UNKNOWN" in txt
