"""王牌③ local TTS/ASR 接頭測試：SRT/JSON 時間軸、MV 歌詞對齊、
Windows FFmpeg 濾鏡跳脫、video_gate 單卡互斥與取消安全終止。"""

from __future__ import annotations

import json
import os
import subprocess
import threading

import pytest

from app.services import local_tts_asr as mod
from app.services.local_tts_asr import (
    AsrError,
    LocalAsrAdapter,
    LocalTtsAdapter,
    SubtitleCue,
    TtsCancelled,
    build_mv_lyric_timeline,
    build_short_video_subtitle_filter,
    build_tts_command,
    cues_to_ass,
    cues_to_srt,
    gate_is_idle,
    parse_asr_payload,
    parse_dialogue_markup,
    parse_srt,
    safe_gate_release,
    select_asr_provider,
)
from app.services.video_gate import AdaptiveGate, GateProfile, video_gate

CUES = [
    SubtitleCue(0, 1200, "第一句台詞", "zh"),
    SubtitleCue(1200, 2600, "第二句台詞"),
    SubtitleCue(2600, 4200, "第三句台詞"),
]


def _fresh_gate():
    return AdaptiveGate("test_gate", GateProfile(initial=1, maximum=1, minimum=1, grow_by=1, grow_every=1))


# ---------------------------------------------------------------- SRT / ASS


def test_srt_formatting_and_ordering():
    srt = cues_to_srt(list(reversed(CUES[:2])) + [CUES[2]])
    assert srt.startswith("1\n00:00:00,000 --> 00:00:01,200\n第一句台詞")
    assert "\n2\n00:00:01,200 --> 00:00:02,600\n第二句台詞\n" in srt
    assert "00:00:04,200\n第三句台詞" in srt
    blocks = srt.strip().split("\n\n")
    assert len(blocks) == 3


def test_srt_timestamp_conversion_units():
    cue = SubtitleCue(3_723_456, 3_726_789, "長篇")
    line = cues_to_srt([cue]).splitlines()[1]
    assert line == "01:02:03,456 --> 01:02:06,789"


def test_srt_round_trip_parse():
    cues = [SubtitleCue(500, 1500, "往返測試\n第二行")]
    reparsed = parse_srt(cues_to_srt(cues))
    assert reparsed == cues


def test_cue_rejects_invalid_ranges():
    with pytest.raises(ValueError):
        SubtitleCue(2000, 1000, "反了")
    with pytest.raises(ValueError):
        SubtitleCue(-1, 100, "負值")
    with pytest.raises(TypeError):
        SubtitleCue(0.5, 100, "浮點")


def test_ass_output_shape():
    ass = cues_to_ass([CUES[0]])
    assert "[V4+ Styles]" in ass and "PlayResX: 1920" in ass
    assert "Dialogue: 0,0:00:00.00,0:00:01.20,Default,,0,0,0,,第一句台詞" in ass
    assert cues_to_ass([SubtitleCue(0, 1000, "a\nb")]).count(r"\N") == 1


# ---------------------------------------------------------------- dialogue markup


@pytest.mark.parametrize("raw,lang,text", [
    ("<d>[zh] 台詞</d>", "zh", "台詞"),
    ("<d>[en] hello</d>", "en", "hello"),
    ("<d>無語言標記</d>", None, "無語言標記"),
    ("plain text", None, "plain text"),
])
def test_dialogue_markup(raw, lang, text):
    assert parse_dialogue_markup(raw) == (lang, text)
    assert SubtitleCue.from_dict({"start": 0, "end": 1, "text": raw}).text == text


# ---------------------------------------------------------------- ASR payload


def test_parse_asr_payload_variants():
    seconds = [{"start": 0.0, "end": 1.2, "text": "a"}, {"start": 1.2, "end": 3.0, "text": "b"}]
    assert parse_asr_payload(seconds) == [SubtitleCue(0, 1200, "a"), SubtitleCue(1200, 3000, "b")]
    assert parse_asr_payload({"segments": seconds})[1].text == "b"
    assert parse_asr_payload({"cues": [{"start_ms": 10, "end_ms": 20, "text": "x"}]})[0].text == "x"
    assert parse_asr_payload(json.dumps({"segments": seconds}))[0].end_ms == 1200
    srt_payload = "1\n00:00:00,000 --> 00:00:01,000\nhi\n"
    assert parse_asr_payload(srt_payload) == [SubtitleCue(0, 1000, "hi")]
    with pytest.raises(AsrError):
        parse_asr_payload({"nope": 1})
    with pytest.raises(AsrError):
        parse_asr_payload({"segments": [{"text": "缺時間"}]})


# ---------------------------------------------------------------- MV lyrics


def test_mv_lyric_timeline_pairs_and_groups():
    timeline = build_mv_lyric_timeline(CUES, ["第一行", "第二行", "第三行"])
    assert [e["text"] for e in timeline] == ["第一行", "第二行", "第三行"]
    assert timeline[0] == {"start_ms": 0, "end_ms": 1200, "text": "第一行", "kind": "lyric", "cue_count": 1}

    grouped = build_mv_lyric_timeline(CUES, ["整段", "收尾"])
    assert grouped[0]["cue_count"] == 2 and grouped[0]["end_ms"] == 2600
    assert grouped[1]["start_ms"] == 2600 and grouped[1]["end_ms"] == 4200
    assert [e["text"] for e in grouped] == ["整段", "收尾"]

    # 歌詞多於 cue：多出來的行沿用最後一個 cue 視窗。
    extra = build_mv_lyric_timeline(CUES, ["A", "B", "C", "D"])
    assert len(extra) == 4 and extra[-1]["cue_count"] == 1 and extra[-1]["end_ms"] == 4200

    empty = build_mv_lyric_timeline(CUES)
    assert len(empty) == 3 and empty[0]["kind"] == "cue"

    # JSON 可序列化（供前端/Audio-Driven Timing 直接消費）。
    assert json.loads(json.dumps(grouped))[0]["cue_count"] == 2
    with pytest.raises(ValueError):
        build_mv_lyric_timeline(CUES, ["ok", ""])


# ---------------------------------------------------------------- ffmpeg filter


def test_windows_subtitle_filter_escaping():
    assert build_short_video_subtitle_filter(r"C:\mv\sub 1.srt") == "subtitles='C\\:/mv/sub 1.srt'"
    assert build_short_video_subtitle_filter("D:\\a'b.srt") == "subtitles='D\\:/a\\'b.srt'"
    assert build_short_video_subtitle_filter("/tmp/plain.srt") == "subtitles='/tmp/plain.srt'"
    assert "fontsdir='C\\:/fonts'" in build_short_video_subtitle_filter(r"C:\mv\s.srt", fonts_dir=r"C:\fonts")
    with pytest.raises(ValueError):
        build_short_video_subtitle_filter("   ")


# ---------------------------------------------------------------- provider selection


def test_select_asr_provider(tmp_path):
    assert select_asr_provider("whisper", qwen_ready=True) == "whisper"
    assert select_asr_provider("qwen", qwen_ready=False) == "qwen"
    assert select_asr_provider("auto", qwen_ready=False) == "whisper"
    assert select_asr_provider("auto", qwen_ready=True) == "qwen"
    with pytest.raises(ValueError):
        select_asr_provider("gpt")


def test_asr_command_paths(tmp_path):
    whisper = LocalAsrAdapter(whisper_model="large-v3", prompt="繁中")
    argv = whisper.command(r"C:\a.wav", r"C:\out.srt")
    assert argv[0] == __import__("sys").executable and argv[1:4] == ["-X", "utf8", whisper.worker]
    assert argv[4] == "asr"
    assert "--src" in argv and r"C:\a.wav" in argv and "--prompt" in argv

    empty = tmp_path / "empty"
    empty.mkdir()
    qwen_not_ready = LocalAsrAdapter(qwen_model=str(empty), whisper_model="large-v3")
    assert qwen_not_ready.resolve_provider() == "whisper"

    (empty / "model.safetensors").write_bytes(b"x")
    qwen = LocalAsrAdapter(qwen_model=str(empty), aligner="aln")
    argv = qwen.command("in.wav", "out.srt", lang="ja")
    assert argv[0] == qwen.python_exe and "--aligner" in argv and "--lang" in argv
    with pytest.raises(AsrError):
        LocalAsrAdapter(provider="qwen").command("in.wav", "out.srt")
    with pytest.raises(AsrError):
        LocalAsrAdapter(provider="whisper").command("in.wav", "out.srt")


def test_asr_transcribe_reads_output(tmp_path):
    out = tmp_path / "timeline.json"
    out.write_text(json.dumps({"segments": [{"start": 0.5, "end": 2.5, "text": "<d>[zh] 台詞</d>"}]}),
                   encoding="utf-8")
    adapter = LocalAsrAdapter(whisper_model="m", execute=lambda argv: subprocess.CompletedProcess(argv, 0, b"", b""))
    cues = adapter.transcribe("in.wav", str(out))
    assert cues == [SubtitleCue(500, 2500, "台詞", "zh")]

    boom = LocalAsrAdapter(whisper_model="m", execute=lambda argv: subprocess.CompletedProcess(argv, 3, b"", b"err"))
    with pytest.raises(AsrError):
        boom.transcribe("in.wav", str(out))


# ---------------------------------------------------------------- TTS


def _recording_execute(records):
    def _execute(argv):
        records.append(argv)
        return subprocess.CompletedProcess(argv, 0, b"ok", b"")
    return _execute


def test_tts_input_validation_and_success(tmp_path):
    records = []
    adapter = LocalTtsAdapter(str(tmp_path), gate=_fresh_gate(), execute=_recording_execute(records))
    results = adapter.submit([
        {"text": "你好", "voice_id": "voice_01", "lang": "zh", "speed": 1.0},
        {"text": "hi", "voice_id": "voice_02", "lang": "en", "emo": {"mode": "voice", "alpha": 0.6}},
    ])
    assert [r["status"] for r in results] == ["done", "done"]
    assert all(os.path.isabs(r["out"]) and r["out"].endswith(".wav") for r in results)
    assert all(r["progress"] == 100 for r in results)
    assert all(r["gen_s"] >= 0 for r in results)
    assert len(records) == 2
    assert records[0][1] == "tts" and "--voice" in records[0] and "voice_01" in records[0]
    assert "--emo" in records[1]


def test_tts_invalid_input_fails_closed(tmp_path):
    adapter = LocalTtsAdapter(str(tmp_path), gate=_fresh_gate(), execute=_recording_execute([]))
    results = adapter.submit([
        {},
        {"text": "x", "voice_id": "v", "lang": "fr"},
        {"text": "x", "voice_id": "v", "speed": 9.0},
        {"text": "x", "voice_id": "v", "emo": "bad"},
    ])
    assert [r["status"] for r in results] == ["error"] * 4
    assert all(r["error"].startswith("TTS_INPUT_INVALID") for r in results)
    assert gate_is_idle(adapter._gate) is True


def test_tts_edge_fallback_on_failure(tmp_path):
    calls = []

    def _execute(argv):
        calls.append(argv)
        if argv[0] != __import__("sys").executable:
            return subprocess.CompletedProcess(argv, 1, b"", b"boom")
        return subprocess.CompletedProcess(argv, 0, b"ok", b"")

    adapter = LocalTtsAdapter(str(tmp_path), gate=_fresh_gate(), execute=_execute)
    results = adapter.submit([{"text": "後備", "voice_id": "voice_03"}])
    assert results[0]["status"] == "done"
    assert calls[-1][2] == "edge_tts" and "--write-media" in calls[-1]

    hard = LocalTtsAdapter(str(tmp_path), gate=_fresh_gate(), fallback_to_edge=False,
                           execute=lambda argv: subprocess.CompletedProcess(argv, 1, b"", b"boom"))
    assert hard.submit([{"text": "失敗", "voice_id": "v"}])[0]["error"].startswith("TTS_FAILED")


def test_tts_gate_released_after_finish(tmp_path):
    gate = _fresh_gate()
    adapter = LocalTtsAdapter(str(tmp_path), gate=gate, execute=_recording_execute([]))
    adapter.submit([{"text": "單卡", "voice_id": "v"}])
    assert gate_is_idle(gate) is True
    assert gate._state.active_task is None


def test_tts_gate_mutual_exclusion_and_queue(tmp_path):
    """模擬 TTS 執行期間已有 GPU 任務佔用閘門：第二件必須排隊（acquire 逾時），
    前者釋放後才執行；驗證單卡互斥與順序。"""
    gate = _fresh_gate()
    assert gate.acquire() is True  # 其他 GPU 任務先佔卡
    assert gate_is_idle(gate) is False

    adapter = LocalTtsAdapter(str(tmp_path), gate=gate, execute=_recording_execute([]))
    result = {}

    def work():
        result["status"] = [r["status"] for r in adapter.submit([{"text": "排隊", "voice_id": "v"}])]

    def release_later():
        import time as _t
        _t.sleep(0.3)
        safe_gate_release(gate)

    threading.Thread(target=release_later, daemon=True).start()
    threading.Thread(target=work, daemon=True).start()
    for _ in range(200):
        if result.get("status"):
            break
        import time as _t
        _t.sleep(0.05)
    assert result.get("status") == ["done"]
    assert gate_is_idle(gate) is True


def test_tts_cancel_terminates_subprocess_and_releases_gate(tmp_path):
    gate = _fresh_gate()
    terminated = []

    class FakeProc:
        def __init__(self):
            self._poll = 0

        def poll(self):
            self._poll += 1
            return None  # 永遠存活

        def communicate(self):
            return b"", b""

        def terminate(self):
            terminated.append("terminate")

        def kill(self):
            terminated.append("kill")

    cancelled = {"flag": False}

    def cancel_check():
        return cancelled["flag"]

    adapter = LocalTtsAdapter(str(tmp_path), gate=gate)
    # 注入自訂 Popen 的簡易執行器：以採樣方式完成前先取消。
    real_run = adapter._run

    def fake_run(argv, check):
        cancelled["flag"] = True
        return real_run(argv, check)

    with pytest.MonkeyPatch.context() as monkey:
        monkey.setattr(subprocess, "Popen", lambda argv, **kw: FakeProc())
        adapter._run = fake_run
        with pytest.raises(TtsCancelled):
            adapter.submit([{"text": "取消", "voice_id": "v"}], cancel_check=cancel_check)
    assert terminated == ["terminate"]
    assert gate_is_idle(gate) is True


def test_tts_cancel_while_waiting_for_gate(tmp_path):
    gate = _fresh_gate()
    assert gate.acquire() is True  # 佔卡

    adapter = LocalTtsAdapter(str(tmp_path), gate=gate, execute=_recording_execute([]))
    state = {"flag": False}

    def flip():
        import time as _t
        _t.sleep(0.3)
        state["flag"] = True
        safe_gate_release(gate)  # 釋放後 acquire 成功但 cancel_check 已翻轉 → 仍應取消

    threading.Thread(target=flip, daemon=True).start()
    with pytest.raises(TtsCancelled):
        adapter.submit([{"text": "等閘門取消", "voice_id": "v"}], cancel_check=lambda: state["flag"])


def test_build_tts_command_shapes():
    argv = build_tts_command("worker.py", "文字", "voice_01", "zh", 1.25, {"mode": "voice"}, "out.wav")
    assert argv[0] == "worker.py" and argv[1] == "tts" and "--speed" in argv and "1.25" in argv
    edge = build_tts_command("w", "t", "zh", "zh", 1.0, None, "o.wav", use_edge_fallback=True)
    assert edge[1] == "-m" and edge[2] == "edge_tts" and "--write-media" in edge


def test_module_exports_expected_symbols():
    for name in mod.__all__:
        assert hasattr(mod, name), name