"""W4235 AI MV V2 後端：拍點自動切鏡＋對唱原曲音段切片＋卡點鎖原曲組裝。

零 GPU；切片與組裝一律用真 FFmpeg。三項規格：
① POST /mv-auto-shots：依 BPM 與 slow/normal/fast 三檔密度切出對齊小節拍點的分鏡清單。
② POST /mv-slice-vocal/{pid}：FFmpeg 精準裁切原曲音段成 24kHz 單聲道 PCM WAV。
③ assemble music_only＋shot_durations：每鏡精準裁切再串接，100% 鎖原曲主音軌不漂移。
"""
from __future__ import annotations

import shutil
import subprocess
import wave
from pathlib import Path

import pytest
from fastapi import FastAPI, HTTPException
from fastapi.testclient import TestClient

from app.api import director_workflow as dw
from app.services import director_assemble as asm
from app.services import director_state as state

FFMPEG = shutil.which("ffmpeg")
need_ffmpeg = pytest.mark.skipif(FFMPEG is None, reason="ffmpeg missing")


def _client():
    app = FastAPI()
    app.include_router(dw.router, prefix="/api")
    app.dependency_overrides[dw.get_current_user] = lambda: object()
    app.dependency_overrides[dw.get_db] = lambda: None
    return TestClient(app)


def _clip(path: Path, color: str = "red", secs: int = 5, size: str = "320x240") -> None:
    subprocess.run([FFMPEG, "-y", "-f", "lavfi", "-i", f"color=c={color}:s={size}:d={secs}:r=24",
                    "-c:v", "libx264", "-pix_fmt", "yuv420p", str(path)], check=True, capture_output=True)


def _song(path: Path, secs: float = 10.0) -> None:
    subprocess.run([FFMPEG, "-y", "-f", "lavfi", "-i", f"sine=frequency=440:duration={secs}",
                    "-ar", "44100", "-ac", "2", str(path)], check=True, capture_output=True)


# ---- ① mv-auto-shots ----

# 固定分析結果（bpm 120 → 小節長 2.0 秒）；段落切點皆為小節整數倍，便于斷言。
_ANALYSIS = {"duration_s": 32.0, "bpm": 120.0, "bpm_source": "hint",
             "intro_s": 0.0, "verse_s": 8.0, "chorus_s": 24.0, "outro_s": 28.0}
_CLAMP = {"slow": (3.0, 8.0), "normal": (2.0, 6.0), "fast": (1.5, 4.0)}
_ENERGY = {"intro": "low", "verse": "medium", "chorus": "high", "outro": "low"}


def _fake_analyze(path, bpm_hint):
    return dict(_ANALYSIS)


def _assert_timeline(data, density, analysis):
    """共用不变量：連續不重疊、覆蓋完整時長、section/energy/shot_type/prompt_hint 規則、密度夾限。"""
    shots = data["shots"]
    assert shots, "分鏡清單不得為空"
    for i, s in enumerate(shots):
        assert s["shot_no"] == i + 1
        assert s["section"] in ("intro", "verse", "chorus", "outro")
        assert s["duration_s"] > 0
        assert abs((s["end_s"] - s["start_s"]) - s["duration_s"]) < 1e-6
        assert s["energy"] == _ENERGY[s["section"]]
        assert s["prompt_hint"].strip()
        if i > 0:
            assert abs(s["start_s"] - shots[i - 1]["end_s"]) < 1e-6, "時間軸必須連續不重疊"
    assert abs(shots[0]["start_s"]) < 1e-6
    assert abs(shots[-1]["end_s"] - analysis["duration_s"]) < 1e-3, "必須覆蓋至結尾"
    # section 歸屬與時間軸一致
    for s in shots:
        t = s["start_s"]
        if s["section"] == "intro":
            assert t < analysis["verse_s"] + 1e-6
        elif s["section"] == "verse":
            assert analysis["verse_s"] - 1e-6 <= t < analysis["chorus_s"] + 1e-6
        elif s["section"] == "chorus":
            assert analysis["chorus_s"] - 1e-6 <= t < analysis["outro_s"] + 1e-6
        else:
            assert analysis["outro_s"] - 1e-6 <= t
    # shot_type：intro/outro 必 broll；verse/chorus 交替 singing/broll（起於 singing）
    groups: dict[str, list] = {}
    for s in shots:
        groups.setdefault(s["section"], []).append(s)
        if s["section"] in ("intro", "outro"):
            assert s["shot_type"] == "broll"
        else:
            assert s["shot_type"] in ("singing", "broll")
    for name, group in groups.items():
        if name in ("verse", "chorus"):
            for i, s in enumerate(group):
                assert s["shot_type"] == ("singing" if i % 2 == 0 else "broll")
    # 密度夾限：各 section 非末端鏡必在夾限內；末端鏡（邊界截斷）>0 且不超上限
    lo, hi = _CLAMP[density]
    for group in groups.values():
        for s in group[:-1]:
            assert lo - 1e-6 <= s["duration_s"] <= hi + 1e-6
        assert 0 < group[-1]["duration_s"] <= hi + 1e-6


def _post_auto_shots(client, monkeypatch, tmp_path, **overrides):
    monkeypatch.setattr(dw, "STATIC_ROOT", tmp_path)
    (tmp_path / "song.wav").write_bytes(b"RIFF" + b"\x00" * 100)  # resolve_static_ref 只需檔存在；分析已 mock
    monkeypatch.setattr(dw.absorb, "analyze_audio", _fake_analyze)
    payload = {"audio_url": "/static/song.wav"}
    payload.update(overrides)
    return client.post("/api/director-workflow/mv-auto-shots", json=payload)


def test_mv_auto_shots_slow_density(monkeypatch, tmp_path):
    r = _post_auto_shots(_client(), monkeypatch, tmp_path, density="slow")
    assert r.status_code == 200, r.text
    data = r.json()
    assert data["bpm"] == 120.0 and data["bpm_source"] == "hint"
    assert data["duration_s"] == 32.0
    assert data["sections"] == {"intro_s": 0.0, "verse_s": 8.0, "chorus_s": 24.0, "outro_s": 28.0}
    _assert_timeline(data, "slow", _ANALYSIS)


def test_mv_auto_shots_normal_density(monkeypatch, tmp_path):
    r = _post_auto_shots(_client(), monkeypatch, tmp_path, density="normal")
    assert r.status_code == 200, r.text
    _assert_timeline(r.json(), "normal", _ANALYSIS)


def test_mv_auto_shots_fast_density(monkeypatch, tmp_path):
    r = _post_auto_shots(_client(), monkeypatch, tmp_path, density="fast")
    assert r.status_code == 200, r.text
    _assert_timeline(r.json(), "fast", _ANALYSIS)


def test_mv_auto_shots_max_shots_cap(monkeypatch, tmp_path):
    r = _post_auto_shots(_client(), monkeypatch, tmp_path, max_shots=3)
    assert r.status_code == 200, r.text
    shots = r.json()["shots"]
    assert len(shots) == 3
    for i, s in enumerate(shots):
        assert s["shot_no"] == i + 1
        assert s["duration_s"] > 0
        if i > 0:
            assert abs(s["start_s"] - shots[i - 1]["end_s"]) < 1e-6
    assert shots[-1]["end_s"] <= 32.0


def test_mv_auto_shots_bad_params(monkeypatch, tmp_path):
    client = _client()
    monkeypatch.setattr(dw, "STATIC_ROOT", tmp_path)
    (tmp_path / "song.wav").write_bytes(b"RIFF" + b"\x00" * 100)
    monkeypatch.setattr(dw.absorb, "analyze_audio", _fake_analyze)
    assert client.post("/api/director-workflow/mv-auto-shots",
                       json={"audio_url": "/static/song.wav", "density": "x"}).status_code == 422
    assert client.post("/api/director-workflow/mv-auto-shots",
                       json={"audio_url": "/static/song.wav", "bpm_hint": 400.0}).status_code == 422
    assert client.post("/api/director-workflow/mv-auto-shots",
                       json={"audio_url": "/static/song.wav", "max_shots": 1}).status_code == 422
    assert client.post("/api/director-workflow/mv-auto-shots",
                       json={"audio_url": "/static/song.wav", "junk": 1}).status_code == 422


def test_mv_auto_shots_missing_audio_400(monkeypatch, tmp_path):
    client = _client()
    monkeypatch.setattr(dw, "STATIC_ROOT", tmp_path)
    monkeypatch.setattr(dw.absorb, "analyze_audio", _fake_analyze)
    assert client.post("/api/director-workflow/mv-auto-shots",
                       json={"audio_url": "/static/nope.wav"}).status_code == 400
    assert client.post("/api/director-workflow/mv-auto-shots",
                       json={"audio_url": "http://x/y.wav"}).status_code == 400


@need_ffmpeg
def test_mv_auto_shots_real_audio_file(monkeypatch, tmp_path):
    """真 ffprobe 整合：32 秒正弦 wav＋bpm_hint → 結構、來源與連續性。"""
    monkeypatch.setattr(dw, "STATIC_ROOT", tmp_path)
    song = tmp_path / "song.wav"
    _song(song, 32.0)
    r = _client().post("/api/director-workflow/mv-auto-shots",
                       json={"audio_url": "/static/song.wav", "bpm_hint": 120.0})
    assert r.status_code == 200, r.text
    data = r.json()
    assert data["bpm"] == 120.0 and data["bpm_source"] == "hint"
    assert abs(data["duration_s"] - 32.0) < 0.25
    sections = data["sections"]
    assert sections["intro_s"] == 0.0
    assert 0 < sections["verse_s"] < sections["chorus_s"] < sections["outro_s"] < data["duration_s"]
    _assert_timeline(data, "normal", {**sections, "duration_s": data["duration_s"]})


# ---- ② mv-slice-vocal ----

async def _fake_access_ok(user, db, pid):
    return None


def test_mv_slice_vocal_real_ffmpeg_24k_mono(monkeypatch, tmp_path):
    monkeypatch.setattr(dw, "STATIC_ROOT", tmp_path)
    monkeypatch.setattr(dw, "require_project_access", _fake_access_ok)
    song = tmp_path / "song.wav"
    _song(song, 10.0)
    r = _client().post("/api/director-workflow/mv-slice-vocal/1", json={
        "audio_url": "/static/song.wav", "shot_no": 2, "start_s": 2.0, "end_s": 5.0})
    assert r.status_code == 200, r.text
    body = r.json()
    assert body == {"url": "/static/generated/director/p1/audio/mv_shot_002.wav",
                    "shot_no": 2, "duration_s": 3.0}
    dest = tmp_path / "generated" / "director" / "p1" / "audio" / "mv_shot_002.wav"
    assert dest.is_file()
    with wave.open(str(dest), "rb") as w:
        assert w.getnchannels() == 1
        assert w.getframerate() == 24000
        assert abs(w.getnframes() / w.getframerate() - 3.0) <= 0.2
    # 同 shot_no 再切 → 原子覆寫，仍是合法 24kHz 單聲道
    r2 = _client().post("/api/director-workflow/mv-slice-vocal/1", json={
        "audio_url": "/static/song.wav", "shot_no": 2, "start_s": 1.0, "end_s": 2.5})
    assert r2.status_code == 200, r2.text
    assert r2.json()["duration_s"] == 1.5
    with wave.open(str(dest), "rb") as w:
        assert w.getnchannels() == 1 and w.getframerate() == 24000


def test_mv_slice_vocal_span_over_15s_400(monkeypatch, tmp_path):
    monkeypatch.setattr(dw, "STATIC_ROOT", tmp_path)
    monkeypatch.setattr(dw, "require_project_access", _fake_access_ok)
    song = tmp_path / "song.wav"
    _song(song, 20.0)
    r = _client().post("/api/director-workflow/mv-slice-vocal/1", json={
        "audio_url": "/static/song.wav", "shot_no": 1, "start_s": 0.0, "end_s": 16.0})
    assert r.status_code == 400


def test_mv_slice_vocal_bad_params(monkeypatch, tmp_path):
    monkeypatch.setattr(dw, "STATIC_ROOT", tmp_path)
    monkeypatch.setattr(dw, "require_project_access", _fake_access_ok)
    song = tmp_path / "song.wav"
    _song(song, 10.0)
    client = _client()
    assert client.post("/api/director-workflow/mv-slice-vocal/1", json={
        "audio_url": "/static/song.wav", "shot_no": 1, "start_s": 3.0, "end_s": 3.0}).status_code == 400
    assert client.post("/api/director-workflow/mv-slice-vocal/1", json={
        "audio_url": "/static/song.wav", "shot_no": 0, "start_s": 0.0, "end_s": 2.0}).status_code == 422
    assert client.post("/api/director-workflow/mv-slice-vocal/1", json={
        "audio_url": "/static/song.wav", "shot_no": 1, "start_s": -1.0, "end_s": 2.0}).status_code == 422
    assert client.post("/api/director-workflow/mv-slice-vocal/1", json={
        "audio_url": "/static/nope.wav", "shot_no": 1, "start_s": 0.0, "end_s": 2.0}).status_code == 400


def test_mv_slice_vocal_no_access_404(monkeypatch, tmp_path):
    monkeypatch.setattr(dw, "STATIC_ROOT", tmp_path)

    async def denied(user, db, pid):
        raise HTTPException(status_code=404, detail="專案不存在或無權限")

    monkeypatch.setattr(dw, "require_project_access", denied)
    song = tmp_path / "song.wav"
    _song(song, 10.0)
    r = _client().post("/api/director-workflow/mv-slice-vocal/1", json={
        "audio_url": "/static/song.wav", "shot_no": 1, "start_s": 0.0, "end_s": 2.0})
    assert r.status_code == 404


# ---- ③ assemble music_only＋shot_durations（真 FFmpeg）----

@need_ffmpeg
def test_assemble_music_only_shot_durations_trims_and_locks_song(tmp_path):
    """兩鏡各 5 秒、shot_durations [2,3] → 成片 5 秒；10 秒原曲裁至 5 秒锁定、音畫不漂移。"""
    a = tmp_path / "a.mp4"; _clip(a, "red", 5)
    b = tmp_path / "b.mp4"; _clip(b, "blue", 5)
    song = tmp_path / "song.wav"; _song(song, 10.0)
    out = tmp_path / "o.mp4"
    asm.assemble([(1, a), (2, b)], out, music=song, role="lead", ffmpeg=FFMPEG,
                 audio_mode="music_only", shot_durations=[2.0, 3.0])
    assert out.is_file() and out.stat().st_size > 512
    vdur = asm._video_duration(FFMPEG, out)
    assert abs(vdur - 5.0) <= 0.25, f"成片總長必等于鏡時長和：{vdur}"
    adur = asm._audio_seconds(FFMPEG, out)
    assert adur > 0, "必帶原曲音軌"
    assert abs(adur - vdur) <= 0.25, "音畫不得漂移"
    assert abs(adur - 5.0) <= 0.25, "原曲 10 秒必裁至鏡長和（非完整 10 秒、非混入模型雜音）"


@need_ffmpeg
def test_assemble_music_only_without_shot_durations_locks_song(tmp_path):
    """music_only 未附 shot_durations → 照鏡原長串接＋原曲對齊總長（向後相容）。"""
    a = tmp_path / "a.mp4"; _clip(a, "red", 5)
    b = tmp_path / "b.mp4"; _clip(b, "blue", 5)
    song = tmp_path / "song.wav"; _song(song, 10.0)
    out = tmp_path / "o.mp4"
    asm.assemble([(1, a), (2, b)], out, music=song, role="lead", ffmpeg=FFMPEG,
                 audio_mode="music_only")
    assert out.is_file() and out.stat().st_size > 512
    vdur = asm._video_duration(FFMPEG, out)
    assert abs(vdur - 10.0) <= 0.25
    adur = asm._audio_seconds(FFMPEG, out)
    assert adur > 0 and abs(adur - vdur) <= 0.25


@need_ffmpeg
def test_assemble_shot_durations_validation(tmp_path):
    a = tmp_path / "a.mp4"; _clip(a, "red", 5)
    b = tmp_path / "b.mp4"; _clip(b, "blue", 5)
    song = tmp_path / "song.wav"; _song(song, 10.0)
    out = tmp_path / "o.mp4"
    kw = dict(music=song, role="lead", ffmpeg=FFMPEG, audio_mode="music_only")
    with pytest.raises(asm.AssembleError):
        asm.assemble([(1, a), (2, b)], out, shot_durations=[2.0], **kw)  # 長度不符
    with pytest.raises(asm.AssembleError):
        asm.assemble([(1, a), (2, b)], out, shot_durations=[0.2, 3.0], **kw)  # 低于 0.5
    with pytest.raises(asm.AssembleError):
        asm.assemble([(1, a), (2, b)], out, shot_durations=[2.0, 20.0], **kw)  # 超过 15
    with pytest.raises(asm.AssembleError):
        asm.assemble([(1, a)], out, music=None, role="lead", ffmpeg=FFMPEG,
                     audio_mode="music_only", shot_durations=[2.0])  # music_only 但無 music
    with pytest.raises(asm.AssembleError):
        asm.assemble([(1, a)], out, music=song, role="lead", ffmpeg=FFMPEG,
                     shot_durations=[2.0])  # 非 music_only 附 shot_durations


def test_assemble_endpoint_music_only_passes_shot_durations(monkeypatch, tmp_path):
    monkeypatch.setattr(dw, "STATIC_ROOT", tmp_path)
    monkeypatch.setattr(dw, "require_project_access", _fake_access_ok)
    _song(tmp_path / "song.wav", 10.0)
    state.save_shot(tmp_path, 1, 1, b"x" * 10)
    state.save_shot(tmp_path, 1, 2, b"x" * 10)
    seen: dict = {}

    def fake_assemble(clips, out, **kw):
        seen.update(kw)
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_bytes(b"z" * 600)
        return out

    monkeypatch.setattr(dw.asm, "assemble", fake_assemble)
    r = _client().post("/api/director-workflow/assemble", json={
        "project_id": 1, "mode": "mv", "expected_shots": [1, 2],
        "audio_mode": "music_only", "music_url": "/static/song.wav",
        "shot_durations": [2.0, 3.0]})
    assert r.status_code == 200, r.text
    assert seen.get("audio_mode") == "music_only"
    assert seen.get("shot_durations") == [2.0, 3.0]


def test_assemble_endpoint_shot_durations_guard(monkeypatch, tmp_path):
    monkeypatch.setattr(dw, "STATIC_ROOT", tmp_path)
    monkeypatch.setattr(dw, "require_project_access", _fake_access_ok)
    _song(tmp_path / "song.wav", 10.0)
    state.save_shot(tmp_path, 1, 1, b"x" * 10)
    state.save_shot(tmp_path, 1, 2, b"x" * 10)

    def fake_assemble(clips, out, **kw):
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_bytes(b"z" * 600)
        return out

    monkeypatch.setattr(dw.asm, "assemble", fake_assemble)
    client = _client()
    base = {"project_id": 1, "mode": "mv", "expected_shots": [1, 2], "music_url": "/static/song.wav"}
    # 非 music_only 附 shot_durations → 400
    assert client.post("/api/director-workflow/assemble", json={
        **base, "shot_durations": [2.0, 3.0]}).status_code == 400
    # music_only 但無 music_url → 400
    assert client.post("/api/director-workflow/assemble", json={
        "project_id": 1, "mode": "mv", "expected_shots": [1, 2],
        "audio_mode": "music_only", "shot_durations": [2.0, 3.0]}).status_code == 400
    # 長度與鏡頭數不符 → 400
    assert client.post("/api/director-workflow/assemble", json={
        **base, "audio_mode": "music_only", "shot_durations": [2.0]}).status_code == 400
    # 元素超出 0.5–15.0 → 422
    assert client.post("/api/director-workflow/assemble", json={
        **base, "audio_mode": "music_only", "shot_durations": [0.2, 3.0]}).status_code == 422


# ---- W4239 返修：3 個真 bug 反例 ----

def test_mv_auto_shots_tail_merge_no_zero_length(monkeypatch, tmp_path):
    """W4239 ①：16.000292s fast 密度——尾段在 3 位小數精度下剩餘 ≤0.05s 必併入上一鏡，
    絕不產生 duration_s=0 的零長度鏡頭；每鏡 >0、start<end、時間軸連續、覆蓋至結尾。"""
    analysis = {"duration_s": 16.000292, "bpm": 120.0, "bpm_source": "hint",
                "intro_s": 0.0, "verse_s": 4.0, "chorus_s": 8.0, "outro_s": 16.0}
    monkeypatch.setattr(dw, "STATIC_ROOT", tmp_path)
    (tmp_path / "song.wav").write_bytes(b"RIFF" + b"\x00" * 100)
    monkeypatch.setattr(dw.absorb, "analyze_audio", lambda path, bpm_hint: dict(analysis))
    r = _client().post("/api/director-workflow/mv-auto-shots",
                       json={"audio_url": "/static/song.wav", "density": "fast"})
    assert r.status_code == 200, r.text
    data = r.json()
    shots = data["shots"]
    assert shots
    for s in shots:
        assert s["duration_s"] > 0, f"零長度鏡頭：{s}"
        assert s["start_s"] < s["end_s"], f"start 不早於 end：{s}"
    for i in range(1, len(shots)):
        assert abs(shots[i]["start_s"] - shots[i - 1]["end_s"]) < 1e-6, "時間軸必須連續"
    assert abs(shots[0]["start_s"]) < 1e-6
    assert abs(shots[-1]["end_s"] - data["duration_s"]) < 1e-3, "必須覆蓋至結尾"


def test_mv_slice_vocal_start_beyond_source_400(monkeypatch, tmp_path):
    """W4239 ②：1s 音檔切 2.0–2.1s——start_s 超過來源音長直接 400，絕不發布 0-frame 空 WAV。"""
    monkeypatch.setattr(dw, "STATIC_ROOT", tmp_path)
    monkeypatch.setattr(dw, "require_project_access", _fake_access_ok)
    song = tmp_path / "song.wav"
    _song(song, 1.0)
    r = _client().post("/api/director-workflow/mv-slice-vocal/1", json={
        "audio_url": "/static/song.wav", "shot_no": 1, "start_s": 2.0, "end_s": 2.1})
    assert r.status_code == 400, r.text
    dest = tmp_path / "generated" / "director" / "p1" / "audio" / "mv_shot_001.wav"
    assert not dest.is_file(), "400 時絕不留切片成品"


@need_ffmpeg
def test_assemble_music_only_cumulative_frames_no_drift(tmp_path):
    """W4239 ③：20 鏡累計幀邊界——總幀數必為 round(sum×fps)，消除逐鏡捨入漂移。"""
    clips = []
    for n in range(1, 21):
        p = tmp_path / f"c{n:02d}.mp4"
        _clip(p, "red", 2.5)  # 60 幀（24fps），長於目標
        clips.append((n, p))
    song = tmp_path / "song.wav"
    _song(song, 25.0)
    out = tmp_path / "o.mp4"
    asm.assemble(clips, out, music=song, role="lead", ffmpeg=FFMPEG,
                 audio_mode="music_only", shot_durations=[1.0333] * 20)
    vdur = asm._video_duration(FFMPEG, out)
    expected = round(20 * 1.0333 * 24) / 24  # 496 幀 = 20.6667s
    assert abs(vdur - expected) <= 0.042, f"累計幀界必精準：{vdur} vs {expected}"
    adur = asm._audio_seconds(FFMPEG, out)
    assert adur > 0 and abs(adur - vdur) <= 0.25, "原曲鎖定、音畫不漂移"


@need_ffmpeg
def test_assemble_music_only_tpad_clone_short_source(tmp_path):
    """W4239 ③：來源鏡短於目標時長——tpad=stop_mode=clone 補齊至目標，不縮水。"""
    a = tmp_path / "a.mp4"
    _clip(a, "red", 1.0)  # 24 幀，目標 48 幀（2.0s）
    song = tmp_path / "song.wav"
    _song(song, 5.0)
    out = tmp_path / "o.mp4"
    asm.assemble([(1, a)], out, music=song, role="lead", ffmpeg=FFMPEG,
                 audio_mode="music_only", shot_durations=[2.0])
    vdur = asm._video_duration(FFMPEG, out)
    assert abs(vdur - 2.0) <= 0.042, f"短來源必補齊不縮水：{vdur}"
    adur = asm._audio_seconds(FFMPEG, out)
    assert adur > 0 and abs(adur - vdur) <= 0.25


@need_ffmpeg
def test_assemble_music_only_ignores_voiceover(tmp_path):
    """W4239 ③：music_only 徹底忽略 narration——有無旁白輸出位元組完全相同（原曲唯一音源）。"""
    a = tmp_path / "a.mp4"
    _clip(a, "red", 5)
    b = tmp_path / "b.mp4"
    _clip(b, "blue", 5)
    song = tmp_path / "song.wav"
    _song(song, 10.0)
    vo = tmp_path / "vo.wav"
    _song(vo, 4.0)
    kw = dict(music=song, role="lead", ffmpeg=FFMPEG,
              audio_mode="music_only", shot_durations=[2.0, 3.0])
    out1 = tmp_path / "o1.mp4"
    asm.assemble([(1, a), (2, b)], out1, voiceover=vo, **kw)
    out2 = tmp_path / "o2.mp4"
    asm.assemble([(1, a), (2, b)], out2, **kw)
    assert out1.read_bytes() == out2.read_bytes(), "music_only 必徹底忽略旁白，原曲為唯一音源"


# ---- W4247 M1：下界一致性（尾段併回門檻 <0.5s、短曲單鏡、music_only 400）----

def test_mv_cut_shots_random_min_duration_and_coverage():
    """W4247 M1：隨機 BPM／長度 3000 組直探 _mv_cut_shots——
    每鏡 duration_s ≥0.5（與 AssembleIn.shot_durations ge=0.5、director_assemble 0.5–15.0 一致）、
    區間連續、首鏡自 0 起、末鏡覆蓋至結尾、總長等於音長；全曲短於 0.5s 只出一鏡。"""
    import random
    rng = random.Random(20261230)
    for i in range(3000):
        duration = rng.uniform(0.2, 300.0)
        bpm = rng.uniform(50.0, 220.0)
        bar = 4 * 60 / bpm
        targets = [duration * f for f in (0.17, 0.45, 0.83)]
        boundaries = [round(x / bar) * bar for x in targets]
        if not 0 < boundaries[0] < boundaries[1] < boundaries[2] < duration:
            boundaries = targets
        analysis = {"duration_s": duration, "bpm": round(bpm, 2), "bpm_source": "default",
                    "intro_s": 0.0, "verse_s": boundaries[0], "chorus_s": boundaries[1],
                    "outro_s": boundaries[2]}
        density = rng.choice(("slow", "normal", "fast"))
        shots = dw._mv_cut_shots(analysis, density, 400)
        short = round(duration, 3) < 0.5
        if short:
            assert len(shots) == 1, f"短曲（{duration:.6f}s）必只出一鏡：{shots}"
            assert shots[0]["start_s"] == 0.0 and shots[0]["end_s"] == round(duration, 3)
            continue
        assert shots, f"空清單：{analysis}"
        for s in shots:
            assert s["duration_s"] >= 0.5, f"第 {i} 組鏡時長低於 0.5：{s}（{analysis}，{density}）"
            assert s["start_s"] < s["end_s"], f"start 不早於 end：{s}"
        assert abs(shots[0]["start_s"]) < 1e-9, f"首鏡必自 0 起：{shots[0]}"
        for prev, nxt in zip(shots, shots[1:]):
            assert prev["end_s"] == nxt["start_s"], f"區間不連續：{prev} → {nxt}"
        assert shots[-1]["end_s"] == round(duration, 3), f"末鏡未覆蓋至結尾：{shots[-1]}"
        total = sum(s["duration_s"] for s in shots)
        assert abs(total - round(duration, 3)) <= 0.001 * len(shots) + 1e-9, f"總長不等於音長：{total} vs {duration}"


def test_mv_auto_shots_short_song_single_shot(monkeypatch, tmp_path):
    """W4247 M1：全曲短於 0.5s → 只出一鏡覆蓋全曲（不會因尾段規則丢失覆蓋）。"""
    analysis = {"duration_s": 0.3, "bpm": 120.0, "bpm_source": "hint",
                "intro_s": 0.0, "verse_s": 0.1, "chorus_s": 0.2, "outro_s": 0.25}
    monkeypatch.setattr(dw, "STATIC_ROOT", tmp_path)
    (tmp_path / "song.wav").write_bytes(b"RIFF" + b"\x00" * 100)
    monkeypatch.setattr(dw.absorb, "analyze_audio", lambda path, bpm_hint: dict(analysis))
    r = _client().post("/api/director-workflow/mv-auto-shots",
                       json={"audio_url": "/static/song.wav", "density": "fast"})
    assert r.status_code == 200, r.text
    shots = r.json()["shots"]
    assert len(shots) == 1
    assert shots[0]["start_s"] == 0.0
    assert shots[0]["end_s"] == 0.3
    assert shots[0]["duration_s"] == 0.3


def test_assemble_endpoint_music_only_requires_music_url_and_durations(monkeypatch, tmp_path):
    """W4247 N2：music_only 缺 music_url 或缺 shot_durations → 400（不得產出無聲片）。"""
    monkeypatch.setattr(dw, "STATIC_ROOT", tmp_path)
    monkeypatch.setattr(dw, "require_project_access", _fake_access_ok)
    _song(tmp_path / "song.wav", 10.0)
    state.save_shot(tmp_path, 1, 1, b"x" * 10)
    state.save_shot(tmp_path, 1, 2, b"x" * 10)

    def fake_assemble(clips, out, **kw):
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_bytes(b"z" * 600)
        return out

    monkeypatch.setattr(dw.asm, "assemble", fake_assemble)
    client = _client()
    base = {"project_id": 1, "mode": "mv", "expected_shots": [1, 2]}
    # music_only 缺 music_url → 400
    assert client.post("/api/director-workflow/assemble", json={
        **base, "audio_mode": "music_only", "shot_durations": [2.0, 3.0]}).status_code == 400
    # music_only 缺 shot_durations → 400（不得產出無聲片）
    assert client.post("/api/director-workflow/assemble", json={
        **base, "audio_mode": "music_only", "music_url": "/static/song.wav"}).status_code == 400


def test_mv_hint_all_english_w4467():
    """W4467 終審必修：_MV_HINT 六句全英文，CJK 數為 0（最終提示詞不得含中文）。"""
    import re
    cjk = re.compile(r"[\u3400-\u9fff]")
    assert len(dw._MV_HINT) == 6, "六句 key 組合必須保留"
    expected_keys = {("intro", "broll"), ("outro", "broll"), ("verse", "singing"),
                     ("verse", "broll"), ("chorus", "singing"), ("chorus", "broll")}
    assert set(dw._MV_HINT.keys()) == expected_keys, "key 組合不變"
    for key, hint in dw._MV_HINT.items():
        assert hint.strip(), f"{key} 不可空"
        assert cjk.search(hint) is None, f"{key} 含中文：{hint}"