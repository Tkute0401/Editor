"""Supply Pass Phase 2 tests: broll_sources.json, licenses/*.md, extended sources.csv, assist/verify, ledger & clip_cafe block."""

from __future__ import annotations

import csv
import re
from dataclasses import replace
from pathlib import Path

import pytest

from tools.video_editor import cli
from tools.video_editor.config import EditorConfig, load_config
from tools.video_editor.schemas import BrollOverlay, EditBlueprint, EditCut, MediaItem, ProjectManifest
from tools.video_editor.stock_finder import (
    SOURCES_CSV_COLUMNS,
    generate_manual_sourcing_sheet,
    is_clip_cafe_asset,
    load_broll_sources,
    verify_project_sources,
    write_license_ledger,
)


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


def test_broll_sources_registry_and_licenses_md(tmp_path: Path) -> None:
    cfg = load_config()
    reg = load_broll_sources(cfg)
    expected = {
        "archive_org",
        "nasa",
        "wikimedia",
        "openverse",
        "pond5_public_domain",
        "pond5_paid",
        "storyblocks",
        "artgrid",
        "filmpac",
        "clip_cafe",
    }
    assert expected.issubset(reg.keys())
    cfg_gate = replace(load_config(), enforce_license_gate=True)
    reg = load_broll_sources(cfg_gate)
    for sid in ("archive_org", "nasa", "wikimedia", "openverse", "pond5_public_domain"):
        assert reg[sid]["enabled"] is True
    for paid_id in ("pond5_paid", "storyblocks", "artgrid", "filmpac"):
        assert reg[paid_id]["enabled"] is False
    assert reg["clip_cafe"]["mode"] == "reference_only"
    assert reg["clip_cafe"]["enabled"] is False

    reg_off = load_broll_sources(replace(cfg_gate, enforce_license_gate=False))
    assert reg_off["clip_cafe"]["enabled"] is True
    assert reg_off["storyblocks"]["enabled"] is True

    # Check every licenses/<id>.md exists, has date + verify per client, and max 10 quoted words
    for sid in expected:
        md = cfg.repo_root / "licenses" / f"{sid}.md"
        assert md.is_file(), f"Missing license doc: {md}"
        txt = md.read_text(encoding="utf-8")
        assert "2026-12-06" in txt
        quoted_chunks = re.findall(r'"([^"]+)"', txt)
        quoted_words = sum(len(q.split()) for q in quoted_chunks)
        assert quoted_words <= 10, f"{sid}.md exceeded 10 quoted words ({quoted_words})"

    # Filling licenses/storyblocks.md in storage_root enables storyblocks dynamically
    iso_cfg = _isolated_cfg(tmp_path)
    (iso_cfg.storage_root / "licenses").mkdir(parents=True)
    (iso_cfg.storage_root / "licenses" / "storyblocks.md").write_text(
        "- plan_name: Pro Unlimited\n"
        "- account_owner: Studio Owner\n"
        "- dates: 2026-01-01 to 2026-12-31\n"
        "- scope: Agency commercial videos\n"
        "- receipt_filename: inv_sb_2026.pdf\n",
        encoding="utf-8",
    )
    reg2 = load_broll_sources(iso_cfg)
    assert reg2["storyblocks"]["enabled"] is True


def test_sources_assist_verify_and_clip_cafe_blocker(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    cfg = _isolated_cfg(tmp_path)
    proj = cfg.projects_root / "client-alpha"
    (proj / "05_research").mkdir(parents=True)
    (proj / "02_index").mkdir(parents=True)
    (proj / "01_input" / "broll_stock").mkdir(parents=True)
    (proj / "01_input" / "raw").mkdir(parents=True)
    (proj / "01_input" / "raw" / "raw_001.mp4").write_bytes(b"raw")

    (proj / "05_research" / "beat_sourcing_plan.md").write_text(
        "# Beat B-Roll Sourcing Plan\n\n"
        "## beat_01 (`0.00s - 4.00s`)\n"
        "> Market liquidity order flow\n\n"
        "- **[LITERAL]** `stock ticker screen`\n"
        "- **[METAPHOR]** `counting cash`\n",
        encoding="utf-8",
    )
    sheet = generate_manual_sourcing_sheet(proj, cfg)
    assert sheet.is_file()
    stext = sheet.read_text(encoding="utf-8")
    assert "Pond5 Public Domain Project" in stext
    assert "stock ticker screen" in stext
    assert "storyblocks" in stext

    # Drop a file with valid 10-col sources.csv
    clip_file = proj / "01_input" / "broll_stock" / "pd_clip.mp4"
    clip_file.write_bytes(b"video_bytes")
    csv_p = proj / "01_input" / "broll_stock" / "sources.csv"
    with csv_p.open("w", encoding="utf-8", newline="") as fh:
        w = csv.DictWriter(fh, fieldnames=SOURCES_CSV_COLUMNS)
        w.writeheader()
        w.writerow(
            {
                "filename": "pd_clip.mp4",
                "source_id": "pond5_public_domain",
                "source_url": "https://www.pond5.com/item/12345",
                "license_kind": "public_domain",
                "proof_file": "pond5_pd_page.pdf",
                "licensed_to": "client-alpha",
                "scope_notes": "Public domain collection only",
                "watermark_free": "true",
                "attribution_text": "Public Domain Archive",
                "downloaded_on": "2026-12-06",
            }
        )

    manifest = ProjectManifest(
        project_slug="client-alpha",
        target_format="format_1_shorts",
        items=[
            MediaItem(clip_id="raw_001", orig_filename="raw.mp4", relative_path="01_input/raw/raw_001.mp4", category="raw", duration_sec=6.0),
            MediaItem(
                clip_id="broll_stock_001",
                orig_filename="pd_clip.mp4",
                relative_path="01_input/broll_stock/pd_clip.mp4",
                category="broll_stock",
                source_id="pond5_public_domain",
                source_url="https://www.pond5.com/item/12345",
                license_kind="public_domain",
                license="public_domain",
                proof_file="pond5_pd_page.pdf",
                licensed_to="client-alpha",
                watermark_free=True,
                width=1080,
                height=1920,
                duration_sec=3.0,
                motion_score=0.4,
                analyzed=True,
            ),
        ],
    )
    ok_res = verify_project_sources(proj, manifest, cfg)
    assert ok_res["ok"] is True, ok_res

    # Now mutate row to wrong licensed_to & disabled source -> must fail verification
    with csv_p.open("w", encoding="utf-8", newline="") as fh:
        w = csv.DictWriter(fh, fieldnames=SOURCES_CSV_COLUMNS)
        w.writeheader()
        w.writerow(
            {
                "filename": "pd_clip.mp4",
                "source_id": "storyblocks",
                "source_url": "https://clip.cafe/movie/quote",
                "license_kind": "subscription",
                "proof_file": "",
                "licensed_to": "wrong-client",
                "scope_notes": "",
                "watermark_free": "false",
                "attribution_text": "",
                "downloaded_on": "2026-12-06",
            }
        )
    # Flag off by default: clip_cafe / disabled source do NOT block
    assert verify_project_sources(proj, manifest, cfg)["ok"] is True

    # Flag ON: wrong licensed_to & disabled source must fail verification
    cfg_on = cfg.__class__(**{**cfg.__dict__, "enforce_license_gate": True})
    bad_res = verify_project_sources(proj, manifest, cfg_on)
    assert bad_res["ok"] is False
    assert any("CLIP_CAFE_BLOCKED" in e for e in bad_res["errors"])

    # Test ledger writer + clip_cafe blocker under flag on vs flag off
    assert is_clip_cafe_asset(source="clip_cafe") is True
    assert is_clip_cafe_asset(source_url="https://clip.cafe/watch/123") is True
    bp = EditBlueprint(
        project_slug="client-alpha",
        target_format="format_1_shorts",
        cuts=[EditCut(clip_id="raw_001", source_start=0.0, source_end=4.0)],
        brolls=[BrollOverlay(clip_id="broll_stock_001", timeline_start=0.5, duration=2.0)],
        mentor_council=["hayden-hillier-smith"],
        lead_editor="hayden-hillier-smith",
    )
    manifest.items[1].source_url = "https://clip.cafe/abc"
    ledger_p, ledger_blockers_off = write_license_ledger(bp, manifest, proj, cfg)
    assert ledger_p.is_file()
    assert ledger_blockers_off == []
    _, ledger_blockers = write_license_ledger(bp, manifest, proj, cfg_on)
    assert any("CLIP_CAFE_BLOCKED" in b for b in ledger_blockers)

    # Render CLI under flag on refuses clip_cafe with non-zero exit
    (proj / "02_index" / "manifest.json").write_text(manifest.model_dump_json(indent=2), encoding="utf-8")
    (proj / "03_blueprint").mkdir(parents=True)
    (proj / "03_blueprint" / "edit_blueprint.json").write_text(bp.model_dump_json(indent=2), encoding="utf-8")
    monkeypatch.setattr(cli, "load_config", lambda: cfg_on)
    assert cli.main(["render", "--project", "client-alpha"]) != 0
