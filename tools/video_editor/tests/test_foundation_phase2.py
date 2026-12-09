"""Phase 2 tests: Hinglish transcription, Groq STT routing, aligner, never-overwrite raw, env fallback."""

from __future__ import annotations

import json
import sys
import types
from pathlib import Path

import pytest

from tools.video_editor import transcribe
from tools.video_editor.captions import generate_ass_subtitles, time_remap
from tools.video_editor.config import EditorConfig, load_config
from tools.video_editor.schemas import EditCut, MediaItem, ProjectManifest, TranscriptSegment, WordTimestamp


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
        whisper_model_cpu="medium",
        whisper_compute_cpu="int8",
        whisper_cpu_threads=6,
    )


def test_align_corrected_text_synthetic_and_captions(tmp_path: Path) -> None:
    whisper_words = [
        WordTimestamp(word="Aaj", start=0.20, end=0.45),
        WordTimestamp(word="umm", start=0.46, end=0.60),
        WordTimestamp(word="institushnal", start=0.80, end=1.40),
        WordTimestamp(word="flow", start=2.10, end=2.50),
        WordTimestamp(word="dekho", start=2.60, end=3.00),
    ]
    # Deletes 'umm', spelling-fixes 'institushnal' -> 'institutional', inserts 'order' between institutional and flow
    corrected = "Aaj institutional order flow dekho"
    aligned = transcribe.align_corrected_text(corrected, whisper_words)

    assert [w.word for w in aligned] == ["Aaj", "institutional", "order", "flow", "dekho"]
    assert aligned[0].timing_source == "whisper"
    assert aligned[0].start == 0.20 and aligned[0].end == 0.45

    assert aligned[1].timing_source == "whisper"
    assert aligned[1].start == 0.80 and aligned[1].end == 1.40

    assert aligned[2].timing_source == "interpolated"
    assert 1.40 <= aligned[2].start < aligned[2].end <= 2.10

    assert aligned[3].timing_source == "whisper"
    assert aligned[3].start == 2.10 and aligned[3].end == 2.50

    assert aligned[4].timing_source == "whisper"
    assert aligned[4].start == 2.60 and aligned[4].end == 3.00

    seg = TranscriptSegment(id=1, clip_id="raw_001", start=0.20, end=3.00, text=corrected, words=aligned)
    remapped = time_remap([seg], [EditCut(clip_id="raw_001", source_start=0.0, source_end=3.2)])
    assert [rw.word for rw in remapped] == ["Aaj", "institutional", "order", "flow", "dekho"]
    assert remapped[2].out_start == aligned[2].start
    ass_path = generate_ass_subtitles(remapped, tmp_path / "captions.ass")
    assert ass_path.exists()
    assert "ORDER" in ass_path.read_text(encoding="utf-8-sig")


def test_hinglish_prompt_includes_brand_terms(tmp_path: Path) -> None:
    proj = tmp_path / "proj"
    brand_dir = proj / "01_input" / "brand_kit"
    brand_dir.mkdir(parents=True)
    (brand_dir / "brand.json").write_text(
        json.dumps({"brand_name": "Trade With Edge", "brand_terms": ["Order Flow", "VWAP", "Footprint"]}),
        encoding="utf-8",
    )
    prompt = transcribe.build_hinglish_prompt(proj)
    assert "Roman-script Hinglish" in prompt
    assert "Trade With Edge" in prompt
    assert "VWAP" in prompt
    assert "Footprint" in prompt


def test_save_raw_transcript_never_overwrites(tmp_path: Path) -> None:
    proj = tmp_path / "proj"
    p1 = transcribe._save_raw_transcript_never_overwrite(proj, "groq", {"pass": 1})
    p2 = transcribe._save_raw_transcript_never_overwrite(proj, "groq", {"pass": 2})
    assert p1.name == "transcript_raw_groq.json"
    assert p2.name == "transcript_raw_groq_1.json"
    assert json.loads(p1.read_text(encoding="utf-8")) == {"pass": 1}
    assert json.loads(p2.read_text(encoding="utf-8")) == {"pass": 2}


def test_merge_chunked_segments_and_urdu_check() -> None:
    s1 = [
        TranscriptSegment(
            id=1,
            clip_id="raw_001",
            start=0.0,
            end=10.2,
            text="hello dosto kaise ho",
            words=[
                WordTimestamp(word="hello", start=0.1, end=0.5),
                WordTimestamp(word="dosto", start=9.2, end=9.6),
                WordTimestamp(word="kaise", start=9.7, end=10.0),
            ],
        )
    ]
    s2 = [
        TranscriptSegment(
            id=1,
            clip_id="raw_001",
            start=9.1,
            end=15.0,
            text="dosto kaise ho aap",
            words=[
                WordTimestamp(word="dosto", start=9.2, end=9.6),
                WordTimestamp(word="kaise", start=9.7, end=10.0),
                WordTimestamp(word="ho", start=10.1, end=10.4),
                WordTimestamp(word="aap", start=10.5, end=10.9),
            ],
        )
    ]
    merged = transcribe._merge_chunked_segments([(0.0, s1), (9.0, s2)])
    words = [w.word for seg in merged for w in seg.words]
    assert words == ["hello", "dosto", "kaise", "ho", "aap"]
    assert transcribe.contains_urdu_or_arabic("hello dosto") is False
    assert transcribe.contains_urdu_or_arabic("مارکیٹ میں") is True


def test_local_fallback_respects_env_and_small_only_on_memory_error(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    cfg = _isolated_cfg(tmp_path)
    proj = tmp_path / "proj"
    (proj / "01_input" / "raw").mkdir(parents=True)
    raw_file = proj / "01_input" / "raw" / "raw_001.mp4"
    raw_file.write_bytes(b"fake")

    manifest = ProjectManifest(
        project_slug="test",
        target_format="format_1_shorts",
        items=[
            MediaItem(
                clip_id="raw_001",
                orig_filename="raw.mp4",
                relative_path="01_input/raw/raw_001.mp4",
                category="raw",
                has_audio=True,
                has_speech=True,
            )
        ],
    )

    calls: list[tuple[str, str, int]] = []

    class FakeWord:
        def __init__(self, word: str, start: float, end: float) -> None:
            self.word = word
            self.start = start
            self.end = end

    class FakeSeg:
        start = 0.0
        end = 1.0
        text = "Namaste dosto"
        words = [FakeWord("Namaste", 0.1, 0.5), FakeWord("dosto", 0.55, 0.9)]

    class FakeModel:
        def __init__(self, model_size: str, device: str = "cpu", compute_type: str = "int8", cpu_threads: int = 4, **kw) -> None:
            calls.append((model_size, compute_type, cpu_threads))
            if model_size == "medium":
                raise MemoryError("Simulated RAM exhaustion loading medium")

        def transcribe(self, audio, **kwargs):
            assert kwargs.get("language") == "hi"
            assert "Roman-script Hinglish" in kwargs.get("initial_prompt", "")
            return iter([FakeSeg()]), None

    fake_mod = types.ModuleType("faster_whisper")
    fake_mod.WhisperModel = FakeModel  # type: ignore[attr-defined]
    monkeypatch.setitem(sys.modules, "faster_whisper", fake_mod)
    monkeypatch.setattr(transcribe, "has_nvidia_cuda", lambda: False)
    monkeypatch.setattr(transcribe, "_decode_audio_16k_mono", lambda *a, **kw: "fake.wav")

    segs, meta, _ = transcribe._transcribe_local_faster_whisper(
        manifest.items, proj, cfg, language="hi", prompt=transcribe.build_hinglish_prompt(proj)
    )
    assert calls == [("medium", "int8", 6), ("small", "int8", 6)]
    assert meta["model"] == "small"
    assert len(meta["notes"]) == 1
    assert segs[0].words[0].timing_source == "whisper"


def test_align_devanagari_whisper_words_to_roman_hinglish() -> None:
    whisper_words = [
        WordTimestamp(word="market", start=1.00, end=1.40),
        WordTimestamp(word="में", start=1.40, end=1.60),
        WordTimestamp(word="study", start=1.60, end=2.00),
        WordTimestamp(word="करना", start=2.00, end=2.45),
    ]
    aligned = transcribe.align_corrected_text("market mein study karna", whisper_words)
    assert [w.word for w in aligned] == ["market", "mein", "study", "karna"]
    assert all(w.timing_source == "whisper" for w in aligned)
    assert aligned[1].start == 1.40 and aligned[3].end == 2.45
