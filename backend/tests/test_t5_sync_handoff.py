"""T5 音畫微調與首尾靜音修剪＋母帶末幀（W4199）：真 FFmpeg、零 GPU、fail-closed。"""
from __future__ import annotations

import re
import shutil
import subprocess
from pathlib import Path

import pytest

from app.services import director_assemble as asm

FFMPEG = shutil.which("ffmpeg")
need_ffmpeg = pytest.mark.skipif(FFMPEG is None, reason="ffmpeg missing")


def _dur(path: Path) -> float:
    r = subprocess.run([FFMPEG, "-i", str(path)], capture_output=True, text=True)
    m = re.search(r"Duration: (\d+):(\d+):([\d.]+)", r.stderr)
    assert m, f"no duration for {path}: {r.stderr[-200:]}"
    return int(m[1]) * 3600 + int(m[2]) * 60 + float(m[3])


def _has_audio(path: Path) -> bool:
    return "Audio:" in subprocess.run([FFMPEG, "-i", str(path)], capture_output=True, text=True).stderr


def _silence_then_tone(path: Path, silence=0.5, tone=0.5):
    subprocess.run([FFMPEG, "-y", "-f", "lavfi", "-i", "anullsrc=r=44100:cl=mono",
                    "-f", "lavfi", "-i", "sine=frequency=440:r=44100",
                    "-filter_complex",
                    f"[0:a]atrim=0:{silence}[s];[1:a]atrim=0:{tone}[t];[s][t]concat=n=2:v=0:a=1[out]",
                    "-map", "[out]", "-c:a", "pcm_s16le", str(path)], check=True, capture_output=True)


def _pure_silence(path: Path, secs=1.0):
    subprocess.run([FFMPEG, "-y", "-f", "lavfi", "-i", f"anullsrc=r=44100:cl=mono:d={secs}",
                    "-c:a", "pcm_s16le", str(path)], check=True, capture_output=True)


def _center_pixel_rgb(png: Path):
    """讀取 PNG 中心像素（32x32 取 16,16）的 rgb24 三通道值。"""
    r = subprocess.run([FFMPEG, "-i", str(png), "-vf", "crop=1:1:16:16",
                        "-f", "rawvideo", "-pix_fmt", "rgb24", "-"], capture_output=True)
    assert len(r.stdout) >= 3, f"cannot read center pixel: {r.stderr[-150:]}"
    return r.stdout[0], r.stdout[1], r.stdout[2]


@need_ffmpeg
def test_prepare_dialogue_wav_trims_leading_silence(tmp_path):
    wav = tmp_path / "dlg.wav"
    _silence_then_tone(wav, silence=0.5, tone=0.5)
    assert abs(_dur(wav) - 1.0) < 0.15
    out = tmp_path / "dlg_trim.wav"
    result = asm.prepare_dialogue_wav(FFMPEG, wav, audio_offset_ms=0, trim_dialogue_silence=True, dest=out)
    assert result == out and out.is_file() and _has_audio(out)
    assert _dur(out) < 0.8, f"leading silence not trimmed: {_dur(out)}"


@need_ffmpeg
def test_prepare_dialogue_wav_offset_positive_and_negative(tmp_path):
    wav = tmp_path / "dlg.wav"
    _silence_then_tone(wav, silence=0.0, tone=1.0)
    pos = tmp_path / "pos.wav"
    asm.prepare_dialogue_wav(FFMPEG, wav, audio_offset_ms=100, trim_dialogue_silence=False, dest=pos)
    assert pos.is_file() and _has_audio(pos)
    neg = tmp_path / "neg.wav"
    asm.prepare_dialogue_wav(FFMPEG, wav, audio_offset_ms=-100, trim_dialogue_silence=False, dest=neg)
    assert neg.is_file() and _has_audio(neg)


@need_ffmpeg
def test_prepare_dialogue_wav_noop_when_no_processing(tmp_path):
    wav = tmp_path / "dlg.wav"
    _silence_then_tone(wav, silence=0.5, tone=0.5)
    result = asm.prepare_dialogue_wav(FFMPEG, wav, audio_offset_ms=0, trim_dialogue_silence=False)
    assert result == wav, "no processing requested returns original wav unchanged"


@need_ffmpeg
def test_prepare_dialogue_wav_falls_back_on_empty_trim(tmp_path):
    wav = tmp_path / "sil.wav"
    _pure_silence(wav, 1.0)
    out = tmp_path / "out.wav"
    result = asm.prepare_dialogue_wav(FFMPEG, wav, audio_offset_ms=0, trim_dialogue_silence=True, dest=out)
    assert result == wav, "all-silence trim yields empty; must fall back to original"


@need_ffmpeg
def test_prepare_dialogue_wav_never_overwrites_original(tmp_path):
    """W4203：處理到複本，原 wav 完全不變（不原地覆寫）。"""
    wav = tmp_path / "dlg.wav"
    _silence_then_tone(wav, silence=0.5, tone=0.5)
    before = wav.read_bytes()
    result = asm.prepare_dialogue_wav(FFMPEG, wav, audio_offset_ms=0, trim_dialogue_silence=True)
    assert result != wav, "returns a processed copy, not the original"
    assert result.is_file() and _has_audio(result)
    assert _dur(result) < 0.8, "copy trimmed"
    assert wav.read_bytes() == before, "original wav untouched"


@need_ffmpeg
def test_prepare_dialogue_wav_trims_leading_and_trailing_silence(tmp_path):
    """W4203 首尾修剪：開頭與結尾死靜音都被修掉。"""
    wav = tmp_path / "both.wav"
    subprocess.run([FFMPEG, "-y", "-f", "lavfi", "-i", "anullsrc=r=44100:cl=mono:d=0.3",
                    "-f", "lavfi", "-i", "sine=frequency=440:r=44100:d=0.5",
                    "-f", "lavfi", "-i", "anullsrc=r=44100:cl=mono:d=0.3",
                    "-filter_complex", "[0:a][1:a][2:a]concat=n=3:v=0:a=1[out]",
                    "-map", "[out]", "-c:a", "pcm_s16le", str(wav)], check=True, capture_output=True)
    assert abs(_dur(wav) - 1.1) < 0.15
    out = tmp_path / "both_trim.wav"
    asm.prepare_dialogue_wav(FFMPEG, wav, audio_offset_ms=0, trim_dialogue_silence=True, dest=out)
    assert _dur(out) < 0.8, f"leading+trailing silence not trimmed: {_dur(out)}"


@need_ffmpeg
def test_prepare_dialogue_wav_multi_role_offsets(tmp_path):
    """W4203 多角色偏移：每個角色各自套偏移，原檔皆不變。"""
    audio_dir = tmp_path / "audio"
    audio_dir.mkdir()
    originals = {}
    for role in (1, 2, 3):
        wav = audio_dir / f"shot_001_role{role}.wav"
        _silence_then_tone(wav, silence=0.0, tone=1.0)
        originals[role] = wav.read_bytes()
    workdir = tmp_path / "work"
    workdir.mkdir()
    for role, offset in ((1, 100), (2, -100), (3, 100)):
        result = asm.prepare_dialogue_wav(FFMPEG, audio_dir / f"shot_001_role{role}.wav",
                                          audio_offset_ms=offset, trim_dialogue_silence=False, workdir=workdir)
        assert result.is_file() and _has_audio(result)
        assert result != audio_dir / f"shot_001_role{role}.wav"
        assert (audio_dir / f"shot_001_role{role}.wav").read_bytes() == originals[role], "original untouched"


@need_ffmpeg
def test_prepare_dialogue_wav_preserves_mid_speech_pause(tmp_path):
    """W4207：修剪只修最開頭＋最尾端；句中 400ms 停頓必須保留，絕不砍句中。"""
    wav = tmp_path / "mid.wav"
    subprocess.run([FFMPEG, "-y",
                    "-f", "lavfi", "-i", "anullsrc=r=44100:cl=mono:d=0.4",
                    "-f", "lavfi", "-i", "sine=frequency=440:r=44100:d=0.5",
                    "-f", "lavfi", "-i", "anullsrc=r=44100:cl=mono:d=0.4",
                    "-f", "lavfi", "-i", "sine=frequency=660:r=44100:d=0.5",
                    "-f", "lavfi", "-i", "anullsrc=r=44100:cl=mono:d=0.4",
                    "-filter_complex", "[0:a][1:a][2:a][3:a][4:a]concat=n=5:v=0:a=1[out]",
                    "-map", "[out]", "-c:a", "pcm_s16le", str(wav)], check=True, capture_output=True)
    assert abs(_dur(wav) - 2.2) < 0.15
    out = tmp_path / "mid_trim.wav"
    asm.prepare_dialogue_wav(FFMPEG, wav, audio_offset_ms=0, trim_dialogue_silence=True, dest=out)
    # 首尾各修掉約 0.35s（保留 0.05s 安全尾音）→ 總長約 1.5s；若砍句中則會更短或停頓消失。
    assert 1.2 < _dur(out) < 1.7, f"head/tail trim wrong: {_dur(out)}"
    r = subprocess.run([FFMPEG, "-i", str(out), "-af", "silencedetect=noise=-45dB:d=0.3",
                        "-f", "null", "-"], capture_output=True, text=True)
    starts = [float(m) for m in re.findall(r"silence_start: ([\d.]+)", r.stderr)]
    ends = [float(m) for m in re.findall(r"silence_end: ([\d.]+)", r.stderr)]
    dur = _dur(out)
    mids = [(s, e) for s, e in zip(starts, ends) if s > 0.02 and e < dur - 0.02]
    assert mids, f"mid-speech 400ms pause was cut: {r.stderr[-200:]}"
    assert any(e - s >= 0.3 for s, e in mids), f"mid pause too short: {mids}"


@need_ffmpeg
def test_multi_role_concat_then_single_offset_not_doubled(tmp_path):
    """W4207：多角色台詞先串接再統一套一次偏移；+300ms 只套一次（雙倍會多出 0.3s）。"""
    audio_dir = tmp_path / "audio"
    audio_dir.mkdir()
    r1 = audio_dir / "shot_001_role1.wav"
    r2 = audio_dir / "shot_001_role2.wav"
    _silence_then_tone(r1, silence=0.0, tone=1.0)
    _silence_then_tone(r2, silence=0.0, tone=1.0)
    joined = tmp_path / "joined.wav"
    asm.concat_dialogue_wavs(FFMPEG, [r1, r2], joined)
    assert abs(_dur(joined) - 2.0) < 0.2, f"concat duration wrong: {_dur(joined)}"
    once = asm.prepare_dialogue_wav(FFMPEG, joined, audio_offset_ms=300,
                                    trim_dialogue_silence=False, dest=tmp_path / "once.wav")
    assert once.is_file() and _has_audio(once)
    assert abs(_dur(once) - 2.3) < 0.15, f"offset must apply exactly once: {_dur(once)}"


@need_ffmpeg
def test_prepare_dialogue_wav_dest_equal_src_raises_and_keeps_original(tmp_path):
    """W4207：dest==src 拒絕（ValueError），原檔絕不刪除或覆寫。"""
    wav = tmp_path / "same.wav"
    _silence_then_tone(wav, silence=0.5, tone=0.5)
    before = wav.read_bytes()
    with pytest.raises(ValueError):
        asm.prepare_dialogue_wav(FFMPEG, wav, audio_offset_ms=0, trim_dialogue_silence=True, dest=wav)
    assert wav.is_file(), "original must not be deleted"
    assert wav.read_bytes() == before, "original must not be overwritten"


def test_assemble_in_accepts_new_fields():
    from app.api.director_workflow import AssembleIn
    body = AssembleIn(project_id=1, mode="short_drama", expected_shots=[1],
                      audio_offset_ms=100, trim_dialogue_silence=True)
    assert body.audio_offset_ms == 100 and body.trim_dialogue_silence is True
    defaults = AssembleIn(project_id=1, mode="short_drama", expected_shots=[1])
    assert defaults.audio_offset_ms == 0 and defaults.trim_dialogue_silence is True


def test_assemble_in_rejects_out_of_range_offset():
    from app.api.director_workflow import AssembleIn
    with pytest.raises(Exception):
        AssembleIn(project_id=1, mode="short_drama", expected_shots=[1], audio_offset_ms=501)
    with pytest.raises(Exception):
        AssembleIn(project_id=1, mode="short_drama", expected_shots=[1], audio_offset_ms=-501)


@need_ffmpeg
def test_export_master_produces_end_frame(tmp_path):
    from app.services import director_state as state
    from app.services import director_absorb_media as absorb_media
    folder = state.project_dir(tmp_path, 2)
    folder.mkdir(parents=True)
    shot = folder / "shot_001.mp4"
    subprocess.run([FFMPEG, "-v", "error", "-f", "lavfi", "-i", "color=s=32x32:r=24:d=1",
                    "-c:v", "libx264", str(shot)], check=True, capture_output=True)
    shutil.copyfile(shot, folder / "assembled.mp4")
    state.save_workspace(tmp_path, 2, {"no_subtitles": True,
                                      "shots": [{"shot_no": 1, "dialogues": [{"role_slot": 1, "text": "Hi"}]}]})
    result = absorb_media.export_master(tmp_path, 2)
    assert result["end_frame_url"].endswith("/master/episode_end_frame.png")
    assert result["master_video_url"].endswith("/assembled.mp4")
    assert result["handoff_url"].endswith("/master/cutpilot_handoff.json")
    assert result["shot_count"] == 1
    png = folder / "master" / "episode_end_frame.png"
    assert png.is_file() and png.stat().st_size > 0
    assert png.read_bytes()[:8] == b"\x89PNG\r\n\x1a\n", "end frame is a valid PNG"


@need_ffmpeg
def test_export_master_end_frame_is_real_last_frame(tmp_path):
    """W4203：前紅後藍影片，抽出的末幀像素真的是藍色（select=eq(n,last_idx) 精確末幀）。"""
    from app.services import director_state as state
    from app.services import director_absorb_media as absorb_media
    folder = state.project_dir(tmp_path, 2)
    folder.mkdir(parents=True)
    shot = folder / "shot_001.mp4"
    subprocess.run([FFMPEG, "-y", "-f", "lavfi", "-i", "color=c=red:s=32x32:r=24:d=0.5",
                    "-f", "lavfi", "-i", "color=c=blue:s=32x32:r=24:d=0.5",
                    "-filter_complex", "[0:v][1:v]concat=n=2:v=1:a=0[v]", "-map", "[v]",
                    "-c:v", "libx264", "-pix_fmt", "yuv420p", str(shot)], check=True, capture_output=True)
    shutil.copyfile(shot, folder / "assembled.mp4")
    state.save_workspace(tmp_path, 2, {"no_subtitles": True,
                                      "shots": [{"shot_no": 1, "dialogues": [{"role_slot": 1, "text": "Hi"}]}]})
    absorb_media.export_master(tmp_path, 2)
    png = folder / "master" / "episode_end_frame.png"
    assert png.is_file()
    r, g, b = _center_pixel_rgb(png)
    assert b > r and b > g, f"last frame should be blue, got RGB=({r},{g},{b})"


@need_ffmpeg
def test_export_master_frame_failure_keeps_old_handoff(tmp_path, monkeypatch):
    """W4203：抽幀失敗時不留下半套新產物——舊 handoff 與舊末幀都不被覆寫。"""
    from app.services import director_state as state
    from app.services import director_absorb_media as absorb_media
    from app.services import cutpilot_handoff as handoff_mod
    folder = state.project_dir(tmp_path, 2)
    folder.mkdir(parents=True)
    shot = folder / "shot_001.mp4"
    subprocess.run([FFMPEG, "-v", "error", "-f", "lavfi", "-i", "color=s=32x32:r=24:d=1",
                    "-c:v", "libx264", str(shot)], check=True, capture_output=True)
    shutil.copyfile(shot, folder / "assembled.mp4")
    state.save_workspace(tmp_path, 2, {"no_subtitles": True,
                                      "shots": [{"shot_no": 1, "dialogues": [{"role_slot": 1, "text": "Hi"}]}]})
    absorb_media.export_master(tmp_path, 2)  # 第一次成功
    handoff = folder / "master" / handoff_mod.HANDOFF_NAME
    old_handoff = handoff.read_bytes()
    old_end = (folder / "master" / "episode_end_frame.png").read_bytes()

    def boom(master, staging, frame_count):
        raise absorb_media.MediaUnavailable("simulated frame failure")

    monkeypatch.setattr(absorb_media, "_extract_end_frame", boom)
    with pytest.raises(absorb_media.MediaUnavailable):
        absorb_media.export_master(tmp_path, 2)  # 第二次抽幀失敗
    assert handoff.read_bytes() == old_handoff, "old handoff preserved on frame failure"
    assert (folder / "master" / "episode_end_frame.png").read_bytes() == old_end, "old end frame preserved"


@need_ffmpeg
def test_export_master_publish_failure_rolls_back_all(tmp_path, monkeypatch):
    """W4207：末幀替換失敗時完整回滾——舊母帶與舊 handoff 完好保留，不留半套、不留備份殘檔。"""
    from app.services import director_state as state
    from app.services import director_absorb_media as absorb_media
    from app.services import cutpilot_handoff as handoff_mod
    folder = state.project_dir(tmp_path, 2)
    folder.mkdir(parents=True)
    shot = folder / "shot_001.mp4"
    subprocess.run([FFMPEG, "-v", "error", "-f", "lavfi", "-i", "color=c=black:s=32x32:r=24:d=1",
                    "-c:v", "libx264", str(shot)], check=True, capture_output=True)
    shutil.copyfile(shot, folder / "assembled.mp4")
    state.save_workspace(tmp_path, 2, {"no_subtitles": True,
                                      "shots": [{"shot_no": 1, "dialogues": [{"role_slot": 1, "text": "Hi"}]}]})
    absorb_media.export_master(tmp_path, 2)  # 第一次成功：舊母帶／舊 handoff／舊末幀既存
    master_dir = folder / "master"
    old_master = (master_dir / "assembled.mp4").read_bytes()
    old_handoff = (master_dir / handoff_mod.HANDOFF_NAME).read_bytes()
    old_end = (master_dir / "episode_end_frame.png").read_bytes()
    # 換掉母帶來源（藍色），第二次發布若只成功兩檔就会留下半套。
    subprocess.run([FFMPEG, "-y", "-f", "lavfi", "-i", "color=c=blue:s=32x32:r=24:d=1",
                    "-c:v", "libx264", str(folder / "assembled.mp4")], check=True, capture_output=True)

    real = absorb_media._replace_published

    def failing(source, target):
        if target.name == "episode_end_frame.png":
            raise OSError("simulated publish failure")
        real(source, target)

    monkeypatch.setattr(absorb_media, "_replace_published", failing)
    with pytest.raises(absorb_media.MediaUnavailable):
        absorb_media.export_master(tmp_path, 2)
    assert (master_dir / "assembled.mp4").read_bytes() == old_master, "old master restored after rollback"
    assert (master_dir / handoff_mod.HANDOFF_NAME).read_bytes() == old_handoff, "old handoff restored after rollback"
    assert (master_dir / "episode_end_frame.png").read_bytes() == old_end, "old end frame intact"
    assert not list(master_dir.glob("*.bak")), "no backup leftovers"


@need_ffmpeg
def test_export_master_second_backup_failure_replaces_nothing(tmp_path, monkeypatch):
    """W4211：階段一第 2 檔備份失敗 → 立刻清理已建 .bak 並拋 MediaUnavailable，
    絕不進入階段二：三個舊檔均未被替換、無 .bak 殘檔。"""
    from app.services import director_state as state
    from app.services import director_absorb_media as absorb_media
    from app.services import cutpilot_handoff as handoff_mod
    folder = state.project_dir(tmp_path, 2)
    folder.mkdir(parents=True)
    shot = folder / "shot_001.mp4"
    subprocess.run([FFMPEG, "-v", "error", "-f", "lavfi", "-i", "color=c=black:s=32x32:r=24:d=1",
                    "-c:v", "libx264", str(shot)], check=True, capture_output=True)
    shutil.copyfile(shot, folder / "assembled.mp4")
    state.save_workspace(tmp_path, 2, {"no_subtitles": True,
                                      "shots": [{"shot_no": 1, "dialogues": [{"role_slot": 1, "text": "Hi"}]}]})
    absorb_media.export_master(tmp_path, 2)  # 第一次成功：三個舊檔既存
    master_dir = folder / "master"
    old_master = (master_dir / "assembled.mp4").read_bytes()
    old_handoff = (master_dir / handoff_mod.HANDOFF_NAME).read_bytes()
    old_end = (master_dir / "episode_end_frame.png").read_bytes()
    # 換掉母帶來源（藍色）：若誤入階段二替換，母帶會變藍。
    subprocess.run([FFMPEG, "-y", "-f", "lavfi", "-i", "color=c=blue:s=32x32:r=24:d=1",
                    "-c:v", "libx264", str(folder / "assembled.mp4")], check=True, capture_output=True)

    real = absorb_media._backup_target
    calls = []

    def failing_backup(target):
        calls.append(target)
        if len(calls) == 2:  # 第 2 檔（handoff）備份失敗
            raise OSError("simulated backup failure on second file")
        return real(target)

    monkeypatch.setattr(absorb_media, "_backup_target", failing_backup)
    with pytest.raises(absorb_media.MediaUnavailable):
        absorb_media.export_master(tmp_path, 2)
    assert len(calls) == 2, f"must stop at second backup, got {len(calls)}"
    assert (master_dir / "assembled.mp4").read_bytes() == old_master, "no replacement: old master intact"
    assert (master_dir / handoff_mod.HANDOFF_NAME).read_bytes() == old_handoff, "no replacement: old handoff intact"
    assert (master_dir / "episode_end_frame.png").read_bytes() == old_end, "no replacement: old end frame intact"
    assert not list(master_dir.glob("*.bak")), "first backup's .bak cleaned up"


@need_ffmpeg
def test_export_master_partial_backup_failure_leaves_no_bak(tmp_path, monkeypatch):
    """W4215：第 2 檔備份寫到一半失敗（寫出部分 .bak 後拋錯）→ 三個舊檔完整保留且絕無任何 .bak 半成品殘留。"""
    from app.services import director_state as state
    from app.services import director_absorb_media as absorb_media
    from app.services import cutpilot_handoff as handoff_mod
    folder = state.project_dir(tmp_path, 2)
    folder.mkdir(parents=True)
    shot = folder / "shot_001.mp4"
    subprocess.run([FFMPEG, "-v", "error", "-f", "lavfi", "-i", "color=c=black:s=32x32:r=24:d=1",
                    "-c:v", "libx264", str(shot)], check=True, capture_output=True)
    shutil.copyfile(shot, folder / "assembled.mp4")
    state.save_workspace(tmp_path, 2, {"no_subtitles": True,
                                      "shots": [{"shot_no": 1, "dialogues": [{"role_slot": 1, "text": "Hi"}]}]})
    absorb_media.export_master(tmp_path, 2)  # 第一次成功：三個舊檔既存
    master_dir = folder / "master"
    old_master = (master_dir / "assembled.mp4").read_bytes()
    old_handoff = (master_dir / handoff_mod.HANDOFF_NAME).read_bytes()
    old_end = (master_dir / "episode_end_frame.png").read_bytes()
    # 換掉母帶來源（藍色）：若誤入階段二替換，母帶會變藍。
    subprocess.run([FFMPEG, "-y", "-f", "lavfi", "-i", "color=c=blue:s=32x32:r=24:d=1",
                    "-c:v", "libx264", str(folder / "assembled.mp4")], check=True, capture_output=True)

    real_copy = absorb_media.shutil.copyfile
    partial_bak = handoff_mod.HANDOFF_NAME + ".bak"

    def fake_copy(src, dst, *args, **kwargs):
        dst_path = Path(dst)
        if dst_path.name == partial_bak:  # 第 2 檔備份：寫到一半才失敗
            data = Path(src).read_bytes()
            dst_path.write_bytes(data[: max(1, len(data) // 2)])
            raise OSError("simulated partial backup failure on second file")
        return real_copy(src, dst, *args, **kwargs)

    monkeypatch.setattr(absorb_media.shutil, "copyfile", fake_copy)
    with pytest.raises(absorb_media.MediaUnavailable):
        absorb_media.export_master(tmp_path, 2)
    assert (master_dir / "assembled.mp4").read_bytes() == old_master, "old master intact"
    assert (master_dir / handoff_mod.HANDOFF_NAME).read_bytes() == old_handoff, "old handoff intact"
    assert (master_dir / "episode_end_frame.png").read_bytes() == old_end, "old end frame intact"
    assert not list(master_dir.glob("*.bak")), "no half-written .bak leftover"


@need_ffmpeg
def test_assemble_original_offset_and_trim_never_shorten_video(tmp_path):
    """original 模式：台詞 wav 有開頭死靜音＋偏移，組裝後總片長不截短（apad 對齊），原 wav 不變。"""
    clip = tmp_path / "a.mp4"
    subprocess.run([FFMPEG, "-y", "-f", "lavfi", "-i", "color=c=red:s=320x240:d=2:r=24",
                    "-f", "lavfi", "-i", "sine=frequency=440:d=2",
                    "-c:v", "libx264", "-pix_fmt", "yuv420p", "-c:a", "aac", "-shortest", str(clip)],
                   check=True, capture_output=True)
    audio_dir = tmp_path / "audio"
    audio_dir.mkdir()
    dlg = audio_dir / "shot_001_role1.wav"
    _silence_then_tone(dlg, silence=0.5, tone=1.0)
    before = dlg.read_bytes()
    out = tmp_path / "o.mp4"
    asm.assemble([(1, clip)], out, music=None, role="bed", ffmpeg=FFMPEG,
                 audio_mode="original", audio_offset_ms=100, trim_dialogue_silence=True)
    assert out.is_file()
    assert "Audio:" in subprocess.run([FFMPEG, "-i", str(out)], capture_output=True, text=True).stderr
    assert _dur(out) >= 1.9, f"video shortened by offset/trim: {_dur(out)}"
    assert dlg.read_bytes() == before, "original dialogue wav untouched after assemble"


@need_ffmpeg
def test_assemble_twice_does_not_accumulate_offset(tmp_path):
    """W4203 核心：同一支 wav 連續組裝兩次 +500ms，原檔完全不變、偏移絕不累積。"""
    clip = tmp_path / "a.mp4"
    subprocess.run([FFMPEG, "-y", "-f", "lavfi", "-i", "color=c=red:s=320x240:d=2:r=24",
                    "-f", "lavfi", "-i", "sine=frequency=440:d=2",
                    "-c:v", "libx264", "-pix_fmt", "yuv420p", "-c:a", "aac", "-shortest", str(clip)],
                   check=True, capture_output=True)
    audio_dir = tmp_path / "audio"
    audio_dir.mkdir()
    dlg = audio_dir / "shot_001_role1.wav"
    _silence_then_tone(dlg, silence=0.2, tone=1.0)
    before = dlg.read_bytes()
    for i in (1, 2):
        out = tmp_path / f"o{i}.mp4"
        asm.assemble([(1, clip)], out, music=None, role="bed", ffmpeg=FFMPEG,
                     audio_mode="original", audio_offset_ms=500, trim_dialogue_silence=True)
        assert out.is_file()
        assert _dur(out) >= 1.9, f"run {i} shortened: {_dur(out)}"
        assert dlg.read_bytes() == before, f"original wav changed after run {i} (offset accumulating)"
