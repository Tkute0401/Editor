"""Polish Pass Phase 8 tests: Speech boundary map, non-script burst flagging, cut snapping & internal pause trimming."""

from __future__ import annotations

import csv
import wave
from pathlib import Path

import numpy as np

from tools.video_editor.audio_boundaries import (
    audit_audio_boundaries,
    build_speech_map,
    snap_and_trim_cuts_to_speech_map,
)
from tools.video_editor.config import load_config
from tools.video_editor.schemas import (
    EditBlueprint,
    EditCut,
    MediaItem,
    ProjectManifest,
    TranscriptSegment,
    WordTimestamp,
)


def _write_synthetic_speech_wav(path: Path) -> None:
    sr = 16000
    dur = 7.0
    t = np.arange(int(sr * dur)) / float(sr)
    rng = np.random.default_rng(7)
    sig = rng.normal(0.0, 0.0005, size=t.shape)  # -66 dBFS noise floor

    def _add_tone(t0: float, t1: float, amp: float) -> None:
        m = (t >= t0) & (t < t1)
        sig[m] += amp * np.sin(2.0 * np.pi * 220.0 * t[m]) + (amp * 0.3) * np.sin(2.0 * np.pi * 440.0 * t[m])

    # [0.40..0.65] soft non-script burst (-18 dB relative to 0.35 amp speaker!) + 0.50s silence after
    _add_tone(0.40, 0.65, 0.045)
    # Loud active speech 1 [1.15..2.50], internal pause [2.50..3.15] (0.65s), loud active speech 2 [3.15..4.50]
    _add_tone(1.15, 2.50, 0.35)
    _add_tone(3.15, 4.50, 0.35)
    # Gap [4.50..5.20] (0.70s silence) before speech 3 [5.20..6.50]
    _add_tone(5.20, 6.50, 0.35)

    pcm16 = np.clip(sig, -0.99, 0.99)
    pcm16 = (pcm16 * 32767.0).astype(np.int16)
    with wave.open(str(path), "wb") as wf:
        wf.setnchannels(1)
        wf.setsampwidth(2)
        wf.setframerate(sr)
        wf.writeframes(pcm16.tobytes())


def test_speech_map_snap_internal_pause_and_boundaries_csv(tmp_path: Path) -> None:
    cfg = load_config()
    wav_path = tmp_path / "raw_001.wav"
    _write_synthetic_speech_wav(wav_path)

    segs = [
        TranscriptSegment(
            id=0,
            clip_id="raw_001",
            start=1.15,
            end=4.50,
            text="First clause second clause",
            words=[
                WordTimestamp(word="First", start=1.15, end=1.80),
                WordTimestamp(word="clause", start=1.80, end=2.50),
                WordTimestamp(word="second", start=3.15, end=3.80),
                WordTimestamp(word="clause", start=3.80, end=4.50),
            ],
        ),
        TranscriptSegment(
            id=1,
            clip_id="raw_001",
            start=5.20,
            end=6.50,
            text="Third phrase",
            words=[
                WordTimestamp(word="Third", start=5.20, end=5.80),
                WordTimestamp(word="phrase", start=5.80, end=6.50),
            ],
        ),
    ]

    smap_out = tmp_path / "speech_map.json"
    smap = build_speech_map(wav_path, segs, cfg, clip_id="raw_001", out_path=smap_out)
    assert smap_out.is_file()
    assert len(smap["speech_regions"]) >= 3
    bursts = smap["non_script_sounds"]
    assert len(bursts) >= 1
    assert any(0.35 <= b["start"] <= 0.45 and b["duration_sec"] < 0.60 and b["rel_to_median_db"] <= -12.0 for b in bursts)

    manifest = ProjectManifest(
        project_slug="phase8-test",
        target_format="format_1_shorts",
        items=[
            MediaItem(
                clip_id="raw_001",
                category="raw",
                orig_filename="raw_001.wav",
                relative_path="raw_001.wav",
                duration_sec=7.0,
                has_audio=True,
                has_speech=True,
            )
        ],
    )

    # Sloppy un-trimmed blueprint: includes head burst/silence, 0.65s internal pause, and 0.70s join silence
    bp_sloppy = EditBlueprint(
        project_slug="phase8-test",
        target_format="format_1_shorts",
        mentor_council=["qa"],
        lead_editor="qa",
        cuts=[
            EditCut(clip_id="raw_001", source_start=0.20, source_end=4.95),
            EditCut(clip_id="raw_001", source_start=4.85, source_end=6.75),
        ],
    )
    bad_audit = audit_audio_boundaries(None, bp_sloppy, {"raw_001": smap}, cfg)
    assert bad_audit["passed"] is False
    assert len(bad_audit["internal_pauses_ge_030s"]) >= 1

    # Snap + trim cuts cleanly
    bp_clean = snap_and_trim_cuts_to_speech_map(bp_sloppy, manifest, {"raw_001": smap})
    # Internal 0.65s pause splits cut[0] into 2 cuts -> total 3 cuts; second piece has cut + punch_in
    assert len(bp_clean.cuts) == 3
    assert bp_clean.cuts[0].source_start >= 1.00  # non-script cue [0.40..0.65] excluded!
    assert bp_clean.cuts[1].transition_preset == "cut"
    assert bp_clean.cuts[1].zoom_punch == "punch_in"
    assert bp_clean.cuts[1].jump_zoom == "alt_112"

    csv_path = tmp_path / "AUDIO_BOUNDARIES.csv"
    clean_audit = audit_audio_boundaries(None, bp_clean, {"raw_001": smap}, cfg, out_csv=csv_path)
    assert csv_path.is_file()
    assert clean_audit["passed"] is True
    assert clean_audit["internal_pauses_ge_030s"] == []
    rows = list(csv.DictReader(csv_path.open(encoding="utf-8")))
    assert len(rows) == 2
    for r in rows:
        assert float(r["total_pause_sec"]) <= 0.30
        assert int(r["non_script_bursts"]) == 0
        assert r["status"] == "PASS"
