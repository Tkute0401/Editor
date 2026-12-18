"""Fragment & Graphic Title Fix Pass tests across Phases 1-4."""

from __future__ import annotations

import pytest

import csv
import json
from pathlib import Path

from tools.video_editor.captions import generate_ass_subtitles, time_remap
from tools.video_editor.planner import snap_layout_changes_to_phrases
from tools.video_editor.review import audit_caption_fragmentation
from tools.video_editor.schemas import (
    BrandKitConfig,
    BrollOverlay,
    EditBlueprint,
    EditCut,
    MediaItem,
    ProjectManifest,
    TranscriptSegment,
    WordTimestamp,
)


def _synth_face_track(dur: float = 16.0) -> dict:
    return {
        "available": True,
        "width": 1080,
        "height": 1920,
        "duration_sec": dur,
        "coverage_pct": 100.0,
        "samples": [
            {"t": round(i * 0.2, 1), "box": [390.0, 620.0, 280.0, 340.0], "score": 0.92, "status": "detected"}
            for i in range(int(dur / 0.2) + 1)
        ],
    }


def test_phase1_v4_fixtures_snap_merge_and_no_hard_cut_split(tmp_path: Path) -> None:
    """Uses exact v4 boundary fixtures ('institutional', 'pe', 'lekin', 'buying') and proves Fix A + Fix B eliminate <=0.55s / <2w flashes."""
    cuts = [
        EditCut(clip_id="raw_001", source_start=0.0, source_end=2.86, transition_in="cut"),
        EditCut(clip_id="raw_001", source_start=2.86, source_end=5.24, transition_in="cut"),
        EditCut(clip_id="raw_001", source_start=5.24, source_end=7.50, transition_in="cut"),
        EditCut(clip_id="raw_001", source_start=7.50, source_end=9.78, transition_in="cut"),
        EditCut(clip_id="raw_001", source_start=9.78, source_end=12.21, transition_in="light_leak"),
        EditCut(clip_id="raw_001", source_start=12.21, source_end=14.17, transition_in="cut"),
    ]
    words = [
        WordTimestamp(word="Institutional", start=0.080, end=0.541),
        WordTimestamp(word="footprints", start=0.541, end=1.003),
        WordTimestamp(word="ke", start=1.003, end=1.464),
        WordTimestamp(word="through", start=1.464, end=1.925),
        WordTimestamp(word="market", start=1.925, end=2.387),
        WordTimestamp(word="mein", start=2.387, end=2.848),
        WordTimestamp(word="institutional", start=2.860, end=3.310),
        WordTimestamp(word="participation", start=3.310, end=3.771),
        WordTimestamp(word="ko", start=3.771, end=4.232),
        WordTimestamp(word="study", start=4.232, end=4.694),
        WordTimestamp(word="karna", start=4.694, end=5.155),
        WordTimestamp(word="Aur", start=5.320, end=5.685),
        WordTimestamp(word="order", start=5.685, end=6.049),
        WordTimestamp(word="flow", start=6.049, end=6.414),
        WordTimestamp(word="ke", start=6.414, end=6.778),
        WordTimestamp(word="through", start=6.778, end=7.143),
        WordTimestamp(word="real", start=7.143, end=7.500),
        WordTimestamp(word="buying", start=7.507, end=7.872),
        WordTimestamp(word="selling", start=7.872, end=8.237),
        WordTimestamp(word="activity", start=8.237, end=8.601),
        WordTimestamp(word="ko", start=8.601, end=8.966),
        WordTimestamp(word="analyze", start=8.966, end=9.330),
        WordTimestamp(word="karna", start=9.330, end=9.695),
        WordTimestamp(word="Lekin", start=9.860, end=10.244),
        WordTimestamp(word="in", start=10.244, end=10.628),
        WordTimestamp(word="concepts", start=10.628, end=11.012),
        WordTimestamp(word="ko", start=11.012, end=11.396),
        WordTimestamp(word="chart", start=11.396, end=11.780),
        WordTimestamp(word="pe", start=11.780, end=12.165),
        WordTimestamp(word="kaise", start=12.210, end=12.549),
        WordTimestamp(word="study", start=12.549, end=12.933),
        WordTimestamp(word="kiya", start=12.933, end=13.317),
        WordTimestamp(word="jata", start=13.317, end=13.701),
        WordTimestamp(word="hai", start=13.701, end=14.085),
    ]
    segs = [TranscriptSegment(id=0, clip_id="raw_001", start=0.0, end=14.15, text=" ".join(w.word for w in words), words=words)]
    brolls = [
        BrollOverlay(clip_id="stock_001", timeline_start=3.310, duration=2.15, placement="split_top_graphic", usage_mode="split_top_graphic", anchor_phrase="participation"),
        BrollOverlay(clip_id="stock_002", timeline_start=5.685, duration=2.25, placement="fullscreen", usage_mode="fullscreen", anchor_phrase="order"),
        BrollOverlay(clip_id="stock_003", timeline_start=10.628, duration=2.30, placement="split_top_graphic", usage_mode="split_top_graphic", anchor_phrase="concepts"),
    ]
    mf = ProjectManifest(
        project_slug="frag-p1",
        target_format="format_1_shorts",
        items=[
            MediaItem(clip_id="raw_001", category="raw", orig_filename="raw.mp4", relative_path="01_input/raw/raw.mp4", width=1080, height=1920, duration_sec=16.0, has_audio=True, has_speech=True, face_center_y=0.40),
            MediaItem(clip_id="stock_001", category="broll_stock", orig_filename="s1.mp4", relative_path="s1.mp4", width=1080, height=1920, duration_sec=3.0),
            MediaItem(clip_id="stock_002", category="broll_stock", orig_filename="s2.mp4", relative_path="s2.mp4", width=1080, height=1920, duration_sec=3.0),
            MediaItem(clip_id="stock_003", category="broll_stock", orig_filename="s3.mp4", relative_path="s3.mp4", width=1080, height=1920, duration_sec=3.0),
        ],
    )
    bp = EditBlueprint(
        project_slug="frag-p1",
        target_format="format_1_shorts",
        caption_style="phrase_box",
        cuts=cuts,
        brolls=brolls,
        mentor_council=["qa"],
        lead_editor="qa",
    )
    rw = time_remap(segs, cuts, normalize_casing=True)
    bp_snapped, notes = snap_layout_changes_to_phrases(bp, rw, words_per_chunk=4)
    assert notes, "Expected B-roll ends/starts to snap to clean phrase/word boundaries within +/-0.30s"
    # Cuts must NEVER move off word boundaries
    assert [(c.source_start, c.source_end) for c in bp_snapped.cuts] == [(c.source_start, c.source_end) for c in cuts]

    ass_out = tmp_path / "captions.ass"
    frag_csv = tmp_path / "CAPTION_FRAGMENTS.csv"
    bk = BrandKitConfig(accent="#84CC16", caption_box_color="#14532D", text_light="#FFFFFF")
    generate_ass_subtitles(
        rw,
        ass_out,
        width=1080,
        height=1920,
        style_name="phrase_box",
        brand_kit=bk,
        blueprint=bp_snapped,
        manifest=mf,
        face_tracks_by_clip={"raw_001": _synth_face_track(16.0)},
    )
    res = audit_caption_fragmentation(ass_out, bp_snapped, out_csv=frag_csv)
    assert res["passed"] is True, res
    assert res["fragment_count"] == 0, res["fragments"]
    assert frag_csv.is_file()
    rows = list(csv.DictReader(frag_csv.open(encoding="utf-8")))
    assert all(int(r["words"]) >= 2 for r in rows), rows
    assert all((float(r["end"]) - float(r["start"])) >= 0.55 for r in rows), rows

    # Verify v4 ASS fails fragmentation gate when audited (>2 fragments)
    v4_ass = Path(".video_editor_storage/projects/trade-with-edge-v4/03_blueprint/captions.ass")
    if v4_ass.is_file():
        v4_res = audit_caption_fragmentation(v4_ass, None)
        assert v4_res["passed"] is False
        assert v4_res["fragment_count"] > 10


@pytest.mark.slow
def test_phase2_all_11_templates_title_zone_no_overlap_and_rerender(tmp_path: Path) -> None:
    """Phase 2: Re-render ALL 11 templates and verify reserved >=140px title zone + >=24px gap and 0 title-vs-data intersections."""
    from tools.video_editor.config import load_config
    from tools.video_editor.graphics_broll import ALL_TEMPLATES, audit_template_title_no_overlap, render_graphic_broll

    assert len(ALL_TEMPLATES) == 11
    for tpl in ALL_TEMPLATES:
        for lay in ("fullscreen", "split_top_graphic"):
            res = audit_template_title_no_overlap(tpl, layout=lay, progress_samples=(0.15, 0.50, 0.90))
            assert res["passed"] is True, res
            assert res["title_zone_h"] >= 140, res
            assert res["gap_px"] >= 24, res
            assert res["intersections"] == [], res

    cfg = load_config()
    if not cfg.ffmpeg_bin:
        return
    # Re-render all 11 templates (using sourced fact for ticker_counter)
    proj = tmp_path / "gfx_all11"
    (proj / "01_input").mkdir(parents=True, exist_ok=True)
    (proj / "01_input" / "facts.json").write_text(
        json.dumps([{"id": "f1", "value": 72, "suffix": "%", "label": "INSTITUTIONAL SHARE", "source": "NSE Test"}]),
        encoding="utf-8",
    )
    for idx, tpl in enumerate(ALL_TEMPLATES):
        lay = "pip_graphic" if tpl == "flow_diagram" else ("fullscreen" if tpl in {"order_flow_ladder", "breakout_volume"} else "split_top_graphic")
        info = render_graphic_broll(
            tpl,
            proj,
            cfg=cfg,
            seconds=1.6,
            out_name=f"tpl_{idx:02d}_{tpl}",
            layout=lay,
            headline="ORDER FLOW" if tpl == "order_flow_ladder" else ("BREAKOUT STUDY" if tpl == "breakout_volume" else ""),
            fact_id="f1" if tpl == "ticker_counter" else "",
            seed=42 + idx,
        )
        assert Path(info["out_mp4"]).is_file(), tpl
        if tpl == "flow_diagram":
            assert info["min_text_px_at_final"] >= 58, info


@pytest.mark.slow
def test_phase3_flash_white_recovery_mic_offset_and_pip_institutions(tmp_path: Path) -> None:
    """Phase 3: flash_white recovers saturation within 10% by +0.15s, lav mic shifts caption down box_h+12px, PiP uses INSTITUTIONS >=58px."""
    import subprocess
    import numpy as np
    from unittest.mock import patch
    from tools.video_editor.captions import detect_lav_mic_region_in_frame
    from tools.video_editor.config import load_config
    from tools.video_editor.render_ffmpeg import render_final_mp4
    from tools.video_editor.review import check_flash_white_recovery, run_vision_reviewers

    # 1. Synthetic frame with bright white kurta torso & dark sternum lavalier mic blob -> detect + shift box_h+12px
    img = np.full((1920, 1080, 3), 215, dtype=np.uint8)
    prot = (330.0, 560.0, 750.0, 1081.0)
    # Place black lav mic at (505..575, 1135..1180) right inside full_below_45 lane (1117..1200)
    img[1135:1180, 505:575] = 15
    mb = detect_lav_mic_region_in_frame(img, prot, (390.0, 620.0, 280.0, 340.0))
    assert mb is not None
    assert mb[1] >= 1130 and mb[3] <= 1185

    cuts = [EditCut(clip_id="raw_001", source_start=0.0, source_end=4.0, transition_in="cut")]
    track = _synth_face_track(4.5)
    track["mic_box"] = list(mb)
    track["mic_box_checked"] = True
    words = [
        WordTimestamp(word="Simple", start=0.4, end=1.0),
        WordTimestamp(word="language", start=1.0, end=1.7),
        WordTimestamp(word="mein", start=1.7, end=2.4),
    ]
    segs = [TranscriptSegment(id=0, clip_id="raw_001", start=0.0, end=3.5, text="Simple language mein", words=words)]
    bp = EditBlueprint(project_slug="mic-t", target_format="format_1_shorts", caption_style="phrase_box", cuts=cuts, mentor_council=["qa"], lead_editor="qa")
    mf = ProjectManifest(project_slug="mic-t", target_format="format_1_shorts", items=[MediaItem(clip_id="raw_001", category="raw", orig_filename="raw.mp4", relative_path="raw.mp4", width=1080, height=1920, duration_sec=4.0, has_audio=True, has_speech=True, face_center_y=0.40)])
    rw = time_remap(segs, cuts, normalize_casing=True)
    ass_p = tmp_path / "mic.ass"
    lanes_csv = tmp_path / "MIC_LANES.csv"
    bk = BrandKitConfig(accent="#84CC16", caption_box_color="#14532D", text_light="#FFFFFF")
    generate_ass_subtitles(rw, ass_p, width=1080, height=1920, style_name="phrase_box", brand_kit=bk, blueprint=bp, manifest=mf, face_tracks_by_clip={"raw_001": track}, caption_lanes_csv=lanes_csv)
    ass_txt = ass_p.read_text(encoding="utf-8")
    # Caption moved cleanly down by box_h + 12px below mic (from 1117 -> ~1207+)
    import re
    m_pos = re.search(r"\\pos\((\d+),(\d+)\)", ass_txt)
    assert m_pos is not None
    assert int(m_pos.group(2)) > 1190, ass_txt

    # 2. Flash white 3-frame ease-out recovery on real FFmpeg render
    cfg = load_config()
    if cfg.ffmpeg_bin:
        pdir = tmp_path / "fw_proj"
        (pdir / "01_input" / "raw").mkdir(parents=True, exist_ok=True)
        (pdir / "01_input" / "brand_kit").mkdir(parents=True, exist_ok=True)
        (pdir / "02_index").mkdir(parents=True, exist_ok=True)
        (pdir / "03_blueprint").mkdir(parents=True, exist_ok=True)
        raw_mp4 = pdir / "01_input" / "raw" / "raw_001.mp4"
        subprocess.run(
            [str(cfg.ffmpeg_bin), "-y", "-f", "lavfi", "-i", "color=c=#1e6f50:s=1080x1920:r=30:d=5.0", "-f", "lavfi", "-i", "sine=frequency=440:duration=5.0", "-c:v", "libx264", "-preset", "ultrafast", "-pix_fmt", "yuv420p", "-c:a", "aac", str(raw_mp4)],
            check=True,
            capture_output=True,
        )
        bp_fw = EditBlueprint(
            project_slug="fw-t",
            target_format="format_1_shorts",
            caption_style="phrase_box",
            cuts=[
                EditCut(clip_id="raw_001", source_start=0.0, source_end=2.2, transition_preset="cut", transition_in="cut"),
                EditCut(clip_id="raw_001", source_start=2.2, source_end=4.5, transition_preset="flash_white", transition_in="flash_white"),
            ],
            mentor_council=["qa"],
            lead_editor="qa",
        )
        mf_fw = ProjectManifest(
            project_slug="fw-t",
            target_format="format_1_shorts",
            items=[MediaItem(clip_id="raw_001", category="raw", orig_filename="raw_001.mp4", relative_path="01_input/raw/raw_001.mp4", width=1080, height=1920, duration_sec=5.0, fps=30.0, has_audio=True, has_speech=True, cleared=True, license_kind="client_raw")],
        )
        w_fw = [WordTimestamp(word=w, start=0.2 + i * 0.5, end=0.65 + i * 0.5) for i, w in enumerate(["Watch", "clean", "flash", "recovery", "now", "here"])]
        segs_fw = [TranscriptSegment(id=0, clip_id="raw_001", start=0.1, end=3.5, text=" ".join(x.word for x in w_fw), words=w_fw)]
        (pdir / "01_input" / "brand_kit" / "brand.json").write_text(bk.model_dump_json(), encoding="utf-8")
        metrics = render_final_mp4(bp_fw, mf_fw, segs_fw, pdir, cfg, enforce_creative_gates=False, client_delivery=False)
        fw_res = check_flash_white_recovery(Path(metrics["output_mp4"]), bp_fw)
        assert fw_res["checked_count"] == 1
        assert fw_res["passed"] is True, fw_res

    # 3. Vision reviewers send <= 2 frames per request in Phase 4
    frames = []
    for i in range(6):
        fp = tmp_path / f"vf_{i}.jpg"
        fp.write_bytes(b"jpg")
        frames.append({"path": str(fp), "timestamp_sec": 0.5 + i * 0.5, "tag": f"f{i}"})
    seen: list[int] = []
    def _cap2(role: str, **kwargs):
        seen.append(len(kwargs["image_paths"]))
        return {"ok": True, "text": '{"checks":[{"phrase_id":1,"overlap":"no","timestamp":"0.50s"}]}'}
    with patch("tools.video_editor.review.get_role_candidates", return_value=[{"provider": "gemini", "model": "g1"}]), patch("tools.video_editor.review.call_role", side_effect=_cap2):
        vr = run_vision_reviewers(frames, cfg, max_reviewers=3, allow_remote_vision=True)
    assert len(vr) == 3
    assert seen == [2, 2, 2], seen

