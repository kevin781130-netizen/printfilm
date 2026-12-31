"""W4377 回歸：trim_dialogue_silence=False 時，組裝最後一次 prepare_dialogue_wav 不得再修剪靜音。"""
from __future__ import annotations

from test_w4377_lip_align import FFMPEG, _burst_pattern, _clip_with_audio

from app.services import director_assemble as asm


def test_final_prepare_call_receives_trim_false(tmp_path, monkeypatch):
    p3 = tmp_path / "p3"
    (p3 / "audio").mkdir(parents=True)
    _burst_pattern(p3 / "audio" / "shot_001_role1.wav", pre=0.1, total=1.5)
    engine_audio = tmp_path / "engine.wav"
    _burst_pattern(engine_audio, pre=3.0, total=6.0)
    clip = tmp_path / "shot_001.mp4"
    _clip_with_audio(clip, engine_audio, 6.0)

    calls: list[bool] = []
    original = asm.prepare_dialogue_wav

    def spy(*args, **kwargs):
        calls.append(kwargs.get("trim_dialogue_silence", True))
        return original(*args, **kwargs)

    monkeypatch.setattr(asm, "prepare_dialogue_wav", spy)
    asm.assemble([(1, clip)], p3 / "assembled.mp4", music=None, role="bed", ffmpeg=FFMPEG,
                 audio_mode="original", trim_dialogue_silence=False)
    assert calls, "prepare_dialogue_wav was never called"
    assert calls[-1] is False
