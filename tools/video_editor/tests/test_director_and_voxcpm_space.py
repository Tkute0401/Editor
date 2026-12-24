import json
import sys
import types
from pathlib import Path

from tools.video_editor.audio_voxcpm import generate_voxcpm_space_voiceover
from tools.video_editor.config import load_config
from tools.video_editor.director import build_director_bible, resolve_beat_direction, write_director_bible
from tools.video_editor.schemas import ProjectManifest


def test_director_bible_dynamic_calls(tmp_path: Path) -> None:
    segs = [
        {"text": "Ninety percent of ads burn money.", "start": 0.0, "end": 3.0},
        {"text": "Here is the framework top agencies use.", "start": 3.0, "end": 6.5},
        {"text": "Comment SCALE for the playbook.", "start": 6.5, "end": 9.5},
    ]
    bible = build_director_bible(segs, style="talkinghead_pro", format_type="format_1_shorts")
    assert bible["target_lufs"] == -14.5
    assert len(bible["beats"]) == 3
    assert bible["beats"][0]["sound"]["sfx"] == "whoosh.wav"
    assert bible["beats"][1]["sound"]["pre_beat_music_dropout_sec"] == 0.40
    assert bible["beats"][2]["sound"]["sfx"] == "pop.wav"
    for b in bible["beats"]:
        assert "linear_tween" in b["avoid"]
        assert b["camera"]["mode"] == "slow_push_in"
    out_p = write_director_bible(tmp_path, bible)
    assert out_p.is_file()
    loaded = json.loads(out_p.read_text(encoding="utf-8"))
    assert loaded["style"] == "talkinghead_pro"


def test_voxcpm_space_voiceover_mocked(tmp_path: Path, monkeypatch) -> None:
    src_wav = tmp_path / "space_out.wav"
    src_wav.write_bytes(b"RIFF" + b"\x00" * 40)

    class FakeClient:
        def __init__(self, space_id: str) -> None:
            self.space_id = space_id

        def predict(self, **kwargs):
            assert kwargs["api_name"] == "/generate"
            assert "Deep" in kwargs["control_instruction"]
            return str(src_wav)

    fake_mod = types.ModuleType("gradio_client")
    fake_mod.Client = FakeClient
    monkeypatch.setitem(sys.modules, "gradio_client", fake_mod)

    cfg = load_config()
    monkeypatch.setattr(type(cfg), "ffmpeg_bin", property(lambda self: None))
    monkeypatch.setattr(type(cfg), "ffprobe_bin", property(lambda self: None))
    manifest = ProjectManifest(project_slug="test-space", target_format="format_1_shorts")
    item = generate_voxcpm_space_voiceover("Hello world.", tmp_path, manifest, cfg)
    assert item.category == "audio"
    assert (tmp_path / item.relative_path).is_file()
