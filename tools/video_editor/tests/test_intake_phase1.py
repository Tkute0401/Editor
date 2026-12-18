"""Unit tests for Phase 1: Instagram intake policy rules, metadata parser, import-existing, and blueprint validator."""

from __future__ import annotations

import csv
import datetime as dt
import json
from dataclasses import replace
from pathlib import Path

import pytest

from tools.video_editor.config import load_config
from tools.video_editor.ig_fetch import (
    PolicyViolationError,
    assert_policy_allows_request,
    import_existing_ig_folder,
    is_block_message,
    load_ig_policy,
    parse_metadata_to_metrics_csv,
    parse_shortcode,
)
from tools.video_editor.schemas import EditBlueprint, EditCut, MediaItem, ProjectManifest


def _temp_cfg(tmp_path: Path):
    storage = tmp_path / "storage"
    (storage / "logs").mkdir(parents=True, exist_ok=True)
    (tmp_path / "clients").mkdir(parents=True, exist_ok=True)
    return replace(load_config(), repo_root=tmp_path, storage_root=storage, projects_root=storage / "projects")


def test_phase1_policy_refuses_login_cookies_proxy_ua_parallel_overlimit_and_cooldown(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    for var in ("HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY", "http_proxy", "https_proxy", "all_proxy"):
        monkeypatch.delenv(var, raising=False)
    cfg = _temp_cfg(tmp_path)
    pol = load_ig_policy()
    assert pol["allow_login"] is False
    assert pol["sequential_only"] is True
    assert pol["analysis_sample"]["max_posts_per_profile"] == 12

    # 1. Login refused
    with pytest.raises(PolicyViolationError, match="login"):
        assert_policy_allows_request(mode="post", purpose="analysis", targets=["DgkglznSK1M"], cfg=cfg, login="myuser")

    # 2. Cookies refused
    with pytest.raises(PolicyViolationError, match="cookies"):
        assert_policy_allows_request(mode="post", purpose="analysis", targets=["DgkglznSK1M"], cfg=cfg, cookies="chrome")

    # 3. Explicit & env Proxy refused
    with pytest.raises(PolicyViolationError, match="Proxies"):
        assert_policy_allows_request(mode="post", purpose="analysis", targets=["DgkglznSK1M"], cfg=cfg, proxy="http://127.0.0.1:8080")
    monkeypatch.setenv("HTTP_PROXY", "http://127.0.0.1:8080")
    with pytest.raises(PolicyViolationError, match="Proxies"):
        assert_policy_allows_request(mode="post", purpose="analysis", targets=["DgkglznSK1M"], cfg=cfg)
    monkeypatch.delenv("HTTP_PROXY", raising=False)

    # 4. Custom User-Agent refused
    with pytest.raises(PolicyViolationError, match="user-agent"):
        assert_policy_allows_request(mode="post", purpose="analysis", targets=["DgkglznSK1M"], cfg=cfg, user_agent="CustomUA/1.0")

    # 5. Parallel download refused
    with pytest.raises(PolicyViolationError, match="Parallel"):
        assert_policy_allows_request(mode="profile", purpose="analysis_sample", targets=["some_creator"], cfg=cfg, max_posts=5, parallel=True)

    # 6. Over-limit analysis_sample refused (>12) & multi-profile refused
    with pytest.raises(PolicyViolationError, match="12"):
        assert_policy_allows_request(mode="profile", purpose="analysis_sample", targets=["some_creator"], cfg=cfg, max_posts=13)
    with pytest.raises(PolicyViolationError, match="1 profile"):
        assert_policy_allows_request(mode="profile", purpose="analysis_sample", targets=["a", "b"], cfg=cfg, max_posts=5)

    # 7. Cooldown (<24h) refused on second run for same handle
    from tools.video_editor.ig_fetch import _check_and_update_handle_cooldown

    t0 = dt.datetime(2026, 12, 9, 1, 0, tzinfo=dt.timezone.utc)
    _check_and_update_handle_cooldown("creator_x", cfg, cooldown_hours=24.0, record_only=True, now=t0)
    with pytest.raises(PolicyViolationError, match="COOLDOWN_ACTIVE"):
        assert_policy_allows_request(
            mode="profile", purpose="analysis_sample", targets=["creator_x"], cfg=cfg, max_posts=6, now=t0 + dt.timedelta(hours=3)
        )
    # After 25h it succeeds
    assert_policy_allows_request(
        mode="profile", purpose="analysis_sample", targets=["creator_x"], cfg=cfg, max_posts=6, now=t0 + dt.timedelta(hours=25)
    )

    # 8. client_own refused without RIGHTS.md rights_confirmed: true
    with pytest.raises(PolicyViolationError, match="RIGHTS_UNCONFIRMED"):
        assert_policy_allows_request(mode="profile", purpose="client_own", targets=["arthenic"], cfg=cfg, client_slug="arthenic")
    rights_file = tmp_path / "clients" / "arthenic" / "RIGHTS.md"
    rights_file.parent.mkdir(parents=True, exist_ok=True)
    rights_file.write_text("rights_confirmed: true\n", encoding="utf-8")
    assert_policy_allows_request(mode="profile", purpose="client_own", targets=["arthenic"], cfg=cfg, client_slug="arthenic")


def test_phase1_blueprint_blocks_analysis_only_and_parses_metadata(tmp_path: Path) -> None:
    cfg = _temp_cfg(tmp_path)
    assert parse_shortcode("https://www.instagram.com/reel/DgkglznSK1M/?igsh=abc") == "DgkglznSK1M"
    assert is_block_message("HTTP Error 429: Too Many Requests") is True
    assert is_block_message("LoginRequiredException: Redirected to login") is True

    # Blueprint MUST reject usage='analysis_only' even if category were accidentally non-reference
    item_bad = MediaItem(
        clip_id="ig_third_01",
        orig_filename="reel.mp4",
        relative_path="01_input/broll_drive/reel.mp4",
        category="broll_drive",
        duration_sec=10.0,
        owner="third_party",
        usage="analysis_only",
        rights_confirmed=False,
    )
    item_raw = MediaItem(
        clip_id="raw_001",
        orig_filename="raw.mp4",
        relative_path="01_input/raw/raw.mp4",
        category="raw",
        duration_sec=10.0,
        owner="client",
        usage="usable",
        rights_confirmed=True,
    )
    mf = ProjectManifest(project_slug="p1-test", target_format="format_1_shorts", items=[item_raw, item_bad])
    bp_cut_bad = EditBlueprint(
        project_slug="p1-test",
        target_format="format_1_shorts",
        cuts=[EditCut(clip_id="ig_third_01", source_start=0.0, source_end=2.0)],
        mentor_council=["qa"],
        lead_editor="qa",
    )
    with pytest.raises(ValueError, match="ANALYSIS_ONLY BLOCKED"):
        bp_cut_bad.validate_against_manifest(mf)

    # Metadata JSON -> metrics.csv
    ref_dir = tmp_path / "01_input" / "reference" / "ig" / "DgkglznSK1M"
    ref_dir.mkdir(parents=True, exist_ok=True)
    meta = {
        "node": {
            "shortcode": "DgkglznSK1M",
            "taken_at_timestamp": 1740000000,
            "is_video": True,
            "__typename": "GraphVideo",
            "edge_liked_by": {"count": 1250},
            "edge_media_to_comment": {"count": 88},
            "video_view_count": 45000,
            "edge_media_to_caption": {"edges": [{"node": {"text": "Comment EDGE for link #trading #nifty"}}]},
        }
    }
    (ref_dir / "2025-02-20_00-00-00_UTC.json").write_text(json.dumps(meta), encoding="utf-8")
    csv_path = parse_metadata_to_metrics_csv(ref_dir)
    with csv_path.open(encoding="utf-8") as fh:
        rows = list(csv.DictReader(fh))
    assert len(rows) == 1
    assert rows[0]["shortcode"] == "DgkglznSK1M"
    assert rows[0]["likes"] == "1250"
    assert rows[0]["video_view_count"] == "45000"
    assert "#trading" in rows[0]["hashtags"]

    # Import-existing test (copies without modifying source, keeps rights_confirmed=false)
    src_pack = tmp_path / "ext_dl"
    (src_pack / "arthenic.luxe").mkdir(parents=True, exist_ok=True)
    (src_pack / "arthenic.luxe" / "id").write_text("99887766", encoding="utf-8")
    (src_pack / "arthenic.luxe" / "2026-01-01_10-00-00_UTC.mp4").write_bytes(b"FAKE_MP4")
    (src_pack / "arthenic.luxe" / "2026-01-01_10-00-00_UTC.txt").write_text("Handwoven Kanjeevaram silk #arthenic", encoding="utf-8")
    imp = import_existing_ig_folder(src_pack, client_slug="arthenic", owner="client", cfg=cfg)
    assert imp["rights_confirmed"] is False
    assert imp["videos_copied"] == 1
    assert imp["captions_copied"] == 1
    assert (tmp_path / "clients" / "arthenic" / "RIGHTS.md").is_file()
    assert (src_pack / "arthenic.luxe" / "2026-01-01_10-00-00_UTC.mp4").is_file()
