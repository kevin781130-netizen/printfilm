"""導演台組裝：依 shot_no 串接各鏡影片，並依產出模式混入配樂。

短劇（bed）：配樂墊底，音量 0.25；MV（lead）：音樂主導，音量 1.0。
各鏡自帶音軌不混入（避免雙聲）；沒有配樂則輸出無音軌成片。任何缺檔／重複序號／ffmpeg 失敗都 fail-closed。

W4140 聲音模式（audio_mode，向後相容：未傳時維持 role 舊行為）：
bed／lead 同上；original 保留各鏡原聲（無音軌的鏡以靜音安全補齊，不崩潰）；mute 輸出無音軌。
voiceover（旁白）與背景（配樂或原聲）以 amix 混音，背景壓低至 VOICEOVER_BG_GAIN。

W4225 輕量去閃爍（deflicker，向後相容：預設 False 完全不改動）：
開啟時在串接後的視訊濾鏡加入 deflicker=mode=pm:size=5（power mean、5 幀窗口）
平滑跨幀亮度微閃；重編碼為 yuv420p H.264，片長維持不變。

W4235 MV 卡點鎖原曲（music_only，向後相容：預設 None 完全不改動）：
audio_mode="music_only" 且附 music 時，各鏡視訊依 shot_durations 逐毫秒精準裁切再串接，
最後 100% 貼上完整原曲主音軌（對齊總畫面長度、不混入各鏡模型雜音、絕不音畫漂移）。

W4239 卡點精準化返修（向後相容）：
累計幀界（round(累計秒×fps) 差值）計算每鏡精準幀數，消除 20 鏡累積漂移；
來源鏡短於目標時 tpad=stop_mode=clone 補齊至目標（不縮水）；
music_only 徹底忽略 narration 旁白，原曲為唯一音源。
"""
from __future__ import annotations

import math
import os
import re
import subprocess
import tempfile
from pathlib import Path
from typing import Sequence

MUSIC_GAIN = {"bed": 0.25, "lead": 1.0}
AUDIO_MODES = {"bed", "lead", "original", "mute", "music_only"}
VOICEOVER_BG_GAIN = 0.15  # 有旁白時背景（配樂／原聲）壓低至此時音量
FPS = 24


class AssembleError(RuntimeError):
    pass


def music_gain(role: str) -> float:
    if role not in MUSIC_GAIN:
        raise ValueError(f"未知配樂角色：{role}")
    return MUSIC_GAIN[role]


def _has_audio(ffmpeg: str, path: Path) -> bool:
    r = subprocess.run([ffmpeg, "-hide_banner", "-i", str(path)], capture_output=True, text=True, timeout=60)
    return "Audio:" in r.stderr


def _audio_seconds(ffmpeg: str, path: Path) -> float:
    """音軌時長（秒）；讀不到回 -1（用於偵測修剪後的異常空檔）。"""
    exe = Path(ffmpeg)
    ffprobe = exe.with_name("ffprobe" + exe.suffix)
    try:
        r = subprocess.run([str(ffprobe), "-v", "error", "-select_streams", "a:0",
                            "-show_entries", "stream=duration", "-of", "csv=p=0", str(path)],
                           capture_output=True, text=True, check=True, timeout=60)
        return float(r.stdout.strip())
    except (OSError, subprocess.SubprocessError, ValueError):
        return -1.0


# W4377：引擎片段實際開口時間——引擎拿台詞 wav 當 audio_ref，會把同一句放在片段裡某個時間點；
# 以 20ms RMS 包絡做正規化互相關找出位置（失敗再退回「第一段非靜音」），組裝時把台詞延後到那裡。
ENV_RATE = 50  # 每秒包絡點數（20ms）
SPEECH_RMS = 0.02  # ≈ -34 dBFS
LOCATE_MIN_SCORE = 0.6
MAX_LIP_LEAD_MS = 15000


def _envelope(ffmpeg: str, path: Path, sr: int = 8000) -> list[float]:
    try:
        r = subprocess.run([ffmpeg, "-v", "error", "-i", str(path), "-vn", "-ac", "1", "-ar", str(sr),
                            "-f", "s16le", "-"], capture_output=True, timeout=120)
    except (OSError, subprocess.SubprocessError):
        return []
    raw = r.stdout
    n = len(raw) // 2
    hop = sr // ENV_RATE
    vals = memoryview(raw).cast("h")[:n] if n else []
    env = []
    for i in range(0, n - hop + 1, hop):
        chunk = vals[i:i + hop]
        env.append((sum(v * v for v in chunk) / hop) ** 0.5 / 32768.0)
    return env


def _speech_bounds(env: list[float]) -> tuple[int, int] | None:
    on = [i for i, v in enumerate(env) if v > SPEECH_RMS]
    return (on[0], on[-1] + 1) if on else None


def locate_dialogue(clip_env: list[float], wav_env: list[float]) -> tuple[int, float]:
    """在 clip 包絡裡找 wav 包絡的位置：回 (lag 點數, 正規化相關分數 0..1)。"""
    m = len(wav_env)
    if m == 0 or len(clip_env) < m:
        return 0, 0.0
    wm = sum(wav_env) / m
    w = [v - wm for v in wav_env]
    wn = sum(v * v for v in w) ** 0.5
    if wn == 0:
        return 0, 0.0
    best, best_lag = -1.0, 0
    for lag in range(len(clip_env) - m + 1):
        seg = clip_env[lag:lag + m]
        sm = sum(seg) / m
        c = [v - sm for v in seg]
        cn = sum(v * v for v in c) ** 0.5
        if cn == 0:
            continue
        score = sum(a * b for a, b in zip(c, w)) / (cn * wn)
        if score > best:
            best, best_lag = score, lag
    return best_lag, max(0.0, best)


def engine_dialogue_onset_ms(ffmpeg: str, clip: Path, wav: Path) -> int:
    """引擎片段裡台詞實際開口時間（毫秒）；片段沒音軌或聽不到人聲回 0（維持從鏡頭開頭放）。"""
    if not _has_audio(ffmpeg, Path(clip)):
        return 0
    clip_env = _envelope(ffmpeg, Path(clip))
    wav_env = _envelope(ffmpeg, Path(wav))
    wb = _speech_bounds(wav_env)
    if not clip_env or wb is None:
        return 0
    lag, score = locate_dialogue(clip_env, wav_env[wb[0]:wb[1]])
    if score < LOCATE_MIN_SCORE:
        cb = _speech_bounds(clip_env)
        if cb is None:
            return 0
        lag = cb[0]
    return min(MAX_LIP_LEAD_MS, int(round(lag * 1000 / ENV_RATE)))


# W4195／W4203／W4207：台詞 wav 前處理——修剪只修「最開頭＋最尾端」，絕不砍句中停頓
# （silenceremove 修頭→反轉→silenceremove 修原尾→反轉回来）；一律處理到暫存複本，絕不覆寫原 wav；
# fail-closed：修剪後異常空檔自動回退原 wav（因此同一支 wav 反復組裝時偏移絕不累積）。
SILENCE_TRIM_FILTER = ("silenceremove=start_periods=1:start_silence=0.05:start_threshold=-45dB,"
                       "areverse,"
                       "silenceremove=start_periods=1:start_silence=0.05:start_threshold=-45dB,"
                       "areverse")
MAX_AUDIO_OFFSET_MS = 500


def prepare_dialogue_wav(ffmpeg: str, wav: Path, *, audio_offset_ms: int = 0, trim_dialogue_silence: bool = True,
                         dest: Path | None = None, workdir: Path | None = None, lip_lead_ms: int = 0) -> Path:
    """修剪首尾死靜音並做音畫微調，產出到暫存複本；原 wav 完全不變（偏移絕不累積）。

    - `audio_offset_ms > 0`：`adelay` 延後台詞對齊嘴型；`< 0`：`atrim=start` 提前台詞。
    - `trim_dialogue_silence`：以 silenceremove 修剪首尾死靜音（各保留 0.05s 安全尾音）。
    - 輸出位置：`dest` 优先；否则 `workdir/<stem>.processed.wav`；再否则原檔旁 `<stem>.processed.wav`。
      任何情況都不原地覆寫 `wav`。
    - 修剪後異常空檔（無音軌／過小／過短）自動回退原 wav（不留輸出檔）。
    - 兩項皆預設不觸發（offset=0 且 trim=False）時直接回傳原 wav，完全不動檔。
    """
    wav = Path(wav)
    # W4207：dest==src 一律拒絕（ValueError），絕不原地覆寫或刪除原檔。
    if dest is not None and Path(dest).resolve() == wav.resolve():
        raise ValueError("prepare_dialogue_wav：dest 與原 wav 相同，絕不原地覆寫或刪除原檔")
    if audio_offset_ms == 0 and not trim_dialogue_silence and lip_lead_ms == 0:
        return wav
    if not -MAX_AUDIO_OFFSET_MS <= audio_offset_ms <= MAX_AUDIO_OFFSET_MS:
        raise AssembleError(f"audio_offset_ms 需在 ±{MAX_AUDIO_OFFSET_MS}")
    if not 0 <= lip_lead_ms <= MAX_LIP_LEAD_MS:
        raise AssembleError(f"lip_lead_ms 需在 0–{MAX_LIP_LEAD_MS}")
    # W4377：對嘴延後（引擎開口時間，可達數秒）＋使用者微調（±500）合併成一個位移。
    total_ms = lip_lead_ms + audio_offset_ms
    if dest is not None:
        target = Path(dest)
    elif workdir is not None:
        target = Path(workdir) / f"{wav.stem}.processed.wav"
    else:
        target = wav.parent / f"{wav.stem}.processed.wav"
    target.parent.mkdir(parents=True, exist_ok=True)
    filters: list[str] = []
    if trim_dialogue_silence:
        filters.append(SILENCE_TRIM_FILTER)
    if total_ms > 0:
        filters.append(f"adelay={total_ms}|{total_ms}")
    elif total_ms < 0:
        filters.append(f"atrim=start={abs(total_ms) / 1000:.3f}")
    if not filters:
        return wav
    cmd = [ffmpeg, "-hide_banner", "-y", "-i", str(wav), "-af", ",".join(filters),
           "-c:a", "pcm_s16le", str(target)]
    try:
        r = subprocess.run(cmd, capture_output=True, text=True, timeout=120)
    except (OSError, subprocess.SubprocessError):
        target.unlink(missing_ok=True)
        return wav
    if r.returncode != 0 or not target.is_file() or target.stat().st_size <= 44 or not _has_audio(ffmpeg, target):
        target.unlink(missing_ok=True)
        return wav
    if _audio_seconds(ffmpeg, target) <= 0.01:
        target.unlink(missing_ok=True)
        return wav
    return target


def polish_dialogue_wav(ffmpeg: str, source: Path, dest: Path, *, trim: bool = True) -> Path:
    """Normalize each line separately, with a short edge fade before shot alignment."""
    use = prepare_dialogue_wav(ffmpeg, source, trim_dialogue_silence=trim, workdir=dest.parent) if trim else source
    seconds = _audio_seconds(ffmpeg, use)
    if seconds <= 0:
        raise AssembleError("Unable to measure dialogue WAV")
    fade = min(0.04, seconds / 2)
    filters = (f"loudnorm=I=-20:TP=-2:LRA=7,afade=t=in:d={fade:.6f},"
               f"afade=t=out:st={seconds-fade:.6f}:d={fade:.6f}")
    result = subprocess.run([ffmpeg, "-v", "error", "-y", "-i", str(use), "-af", filters,
                             "-ac", "1", "-ar", "44100", "-c:a", "pcm_s16le", str(dest)],
                            capture_output=True, timeout=120)
    if result.returncode or not dest.is_file() or dest.stat().st_size <= 44:
        raise AssembleError("Unable to normalize dialogue WAV")
    return dest


def concat_dialogue_wavs(ffmpeg: str, wavs: Sequence[Path], dest: Path) -> Path:
    """W4207：多角色台詞先串接成單檔（統一取樣率／聲道）；之後統一套一次偏移，不重複累加。"""
    dest = Path(dest)
    dest.parent.mkdir(parents=True, exist_ok=True)
    cmd = [ffmpeg, "-hide_banner", "-y"]
    for w in wavs:
        cmd += ["-i", str(w)]
    chains = [
        f"[{i}:a]aformat=sample_fmts=fltp:sample_rates=44100:channel_layouts=stereo[a{i}]"
        for i in range(len(wavs))
    ]
    chains.append("".join(f"[a{i}]" for i in range(len(wavs))) + f"concat=n={len(wavs)}:v=0:a=1[out]")
    cmd += ["-filter_complex", ";".join(chains), "-map", "[out]", "-c:a", "pcm_s16le", str(dest)]
    try:
        r = subprocess.run(cmd, capture_output=True, text=True, timeout=120)
    except (OSError, subprocess.SubprocessError) as exc:
        dest.unlink(missing_ok=True)
        raise AssembleError("多角色台詞串接失敗") from exc
    if r.returncode != 0 or not dest.is_file() or dest.stat().st_size <= 44:
        dest.unlink(missing_ok=True)
        raise AssembleError("多角色台詞串接失敗")
    return dest


def _video_duration(ffmpeg: str, path: Path) -> float:
    exe = Path(ffmpeg)
    ffprobe = exe.with_name("ffprobe" + exe.suffix)
    try:
        result = subprocess.run(
            [str(ffprobe), "-v", "error", "-select_streams", "v:0",
             "-show_entries", "stream=duration", "-of", "csv=p=0", str(path)],
            capture_output=True, text=True, check=True, timeout=60,
        )
        duration = float(result.stdout.strip())
        if not math.isfinite(duration) or duration <= 0:
            raise ValueError("invalid video duration")
        return duration
    except (OSError, subprocess.SubprocessError, ValueError) as exc:
        raise AssembleError(f"Cannot read video stream duration: {path.name}") from exc


def _canvas(ffmpeg: str, clip: Path) -> tuple[int, int]:
    r = subprocess.run([ffmpeg, "-hide_banner", "-i", str(clip)], capture_output=True, text=True, timeout=60)
    m = re.search(r"Video:.*?,\s*(\d{2,5})x(\d{2,5})", r.stderr)
    if not m:
        raise AssembleError(f"讀不到影片尺寸：{clip.name}")
    w, h = int(m[1]) // 2 * 2, int(m[2]) // 2 * 2
    return w, h


def assemble(clips: Sequence[tuple[int, Path]], out: Path, *, music: Path | None, role: str, ffmpeg: str,
             timeout: int = 900, audio_mode: str | None = None, voiceover: Path | None = None,
             audio_offset_ms: int = 0, trim_dialogue_silence: bool = True, deflicker: bool = False,
             shot_durations: Sequence[float] | None = None) -> Path:
    if audio_mode is not None and audio_mode not in AUDIO_MODES:
        raise AssembleError(f"未知聲音模式：{audio_mode}")
    if not -MAX_AUDIO_OFFSET_MS <= audio_offset_ms <= MAX_AUDIO_OFFSET_MS:
        raise AssembleError(f"audio_offset_ms 需在 ±{MAX_AUDIO_OFFSET_MS}")
    if voiceover is not None and not Path(voiceover).is_file():
        raise AssembleError("旁白檔不存在")
    gain = music_gain(role)
    if not clips:
        raise AssembleError("沒有可組裝的鏡頭")
    nos = [n for n, _ in clips]
    if len(set(nos)) != len(nos):
        raise AssembleError("鏡頭序號重複")
    ordered = sorted(clips, key=lambda c: c[0])
    for n, p in ordered:
        if not Path(p).is_file():
            raise AssembleError(f"第 {n} 鏡影片不存在")
    if music is not None and not Path(music).is_file():
        raise AssembleError("配樂檔不存在")
    # W4235：shot_durations 僅用於 music_only 鎖原曲組裝；長度必與鏡頭數相符、元素 0.5–15.0 秒。
    if shot_durations is not None:
        if audio_mode != "music_only" or music is None:
            raise AssembleError("shot_durations 僅用於 music_only 且附 music 的 MV 鎖原曲組裝")
        if len(shot_durations) != len(ordered):
            raise AssembleError(f"shot_durations 長度（{len(shot_durations)}）與鏡頭數（{len(ordered)}）不符")
        for d in shot_durations:
            if not 0.5 <= float(d) <= 15.0:
                raise AssembleError("shot_durations 每項需在 0.5–15.0 秒")
    w, h = _canvas(ffmpeg, Path(ordered[0][1]))

    # ---- 輸入配置：配樂（若有）→ 旁白（若有）→ 各鏡 →（original 模式的靜音補齊）----
    cmd = [ffmpeg, "-hide_banner", "-y"]
    idx = 0
    music_idx = None
    if music is not None:
        # W4235：music_only 鎖原曲——完整原曲不循環；其餘模式維持循環墊底。
        if audio_mode == "music_only":
            cmd += ["-i", str(music)]
        else:
            cmd += ["-stream_loop", "-1", "-i", str(music)]
        music_idx = idx
        idx += 1
    vo_idx = None
    # W4239：music_only 徹底忽略 narration（旁白）——原曲為唯一音源，旁白連輸入都不掛。
    if voiceover is not None and audio_mode != "music_only":
        cmd += ["-i", str(voiceover)]
        vo_idx = idx
        idx += 1
    clip_idx = []
    for _, p in ordered:
        cmd += ["-i", str(p)]
        clip_idx.append(idx)
        idx += 1
    original_audio_inputs: list[list[int]] = []
    video_durations: list[float] = []
    dialogue_tmp = None
    if audio_mode == "original":
        dialogue_dir = Path(out).parent / "audio"
        dialogue_tmp = tempfile.TemporaryDirectory(prefix="director_dialogue_")
        for i, (shot_no, p) in enumerate(ordered):
            dur = max(1, round(_video_duration(ffmpeg, Path(p)) * FPS)) / FPS
            video_durations.append(dur)
            dialogue = [dialogue_dir / f"shot_{shot_no:03d}_role{role_slot}.wav"
                        for role_slot in (1, 2, 3)]
            existing = [Path(w) for w in dialogue if w.is_file()]
            if existing:
                workdir = Path(dialogue_tmp.name)
                if len(existing) == 1:
                    reference = existing[0]
                else:
                    reference = concat_dialogue_wavs(ffmpeg, existing, workdir / f"shot_{shot_no:03d}_reference.wav")
                lead = engine_dialogue_onset_ms(ffmpeg, Path(p), reference)
                polished = [
                    polish_dialogue_wav(ffmpeg, wav, workdir / f"{wav.stem}_polished.wav",
                                        trim=trim_dialogue_silence)
                    for wav in existing
                ]
                use = polished[0] if len(polished) == 1 else concat_dialogue_wavs(
                    ffmpeg, polished, workdir / f"shot_{shot_no:03d}_joined.wav")
                if lead:
                    line_ms = int(_audio_seconds(ffmpeg, use) * 1000)
                    lead = max(0, min(lead, int(dur * 1000) - line_ms - 100))
                use = prepare_dialogue_wav(ffmpeg, use, audio_offset_ms=audio_offset_ms,
                                          workdir=workdir, lip_lead_ms=lead,
                                          trim_dialogue_silence=trim_dialogue_silence)
                cmd += ["-i", str(use)]
                original_audio_inputs.append([idx])
                idx += 1
            else:
                # W4377：無台詞鏡一律靜音，不保留引擎自己生出的人聲（例：紙鶴空鏡冒出含糊人聲）。
                cmd += ["-f", "lavfi", "-t", f"{dur:.3f}", "-i", "anullsrc=channel_layout=stereo:sample_rate=44100"]
                original_audio_inputs.append([idx])
                idx += 1

    # ---- 影片：逐鏡正規化後串接 ----
    # W4235：music_only 附 shot_durations 時，每鏡先依對應秒數精準裁切（trim）再進正規化鏈。
    mv_cut = audio_mode == "music_only" and shot_durations is not None
    # W4239：累計幀界——每鏡幀數 = round(累計秒×fps) − 前一累計幀數，消除逐鏡捨入漂移
    # （20 鏡總幀數必精準等于 round(sum×fps)）；來源鏡短於目標時以 tpad=stop_mode=clone 補齊（不縮水）。
    frame_targets: list[int] = []
    if mv_cut:
        cum = 0.0
        prev_frame = 0
        for d in shot_durations:
            cum += float(d)
            target = round(cum * FPS)
            frame_targets.append(target - prev_frame)
            prev_frame = target
    parts: list[str] = []
    for i in range(len(ordered)):
        head = f"[{clip_idx[i]}:v]"
        if mv_cut:
            src_frames = int(_video_duration(ffmpeg, Path(ordered[i][1])) * FPS + 1e-6)
            need = max(0, frame_targets[i] - src_frames)
            pad = f",tpad=stop_mode=clone:stop_duration={need / FPS:.6f}" if need > 0 else ""
            head += f"trim=end_frame={frame_targets[i]},setpts=PTS-STARTPTS{pad},"
        parts.append(
            f"{head}scale={w}:{h}:force_original_aspect_ratio=decrease,pad={w}:{h}:(ow-iw)/2:(oh-ih)/2,setsar=1,fps={FPS}[v{i}]")
    if audio_mode == "original":
        audio_format = "aformat=sample_fmts=fltp:sample_rates=44100:channel_layouts=stereo"
        for i, inputs in enumerate(original_audio_inputs):
            if len(inputs) == 1:
                source = f"[{inputs[0]}:a:0]"
                filters = f"{audio_format},"
            else:
                streams = []
                for role_index, input_index in enumerate(inputs):
                    label = f"[dialogue{i}_{role_index}]"
                    parts.append(f"[{input_index}:a:0]{audio_format},asetpts=PTS-STARTPTS{label}")
                    streams.append(label)
                source = f"[dialogue{i}]"
                parts.append(f"{''.join(streams)}concat=n={len(streams)}:v=0:a=1{source}")
                filters = ""
            seconds = video_durations[i]
            parts.append(f"{source}{filters}apad,atrim=duration={seconds:.9f}[dry{i}]")
            parts.append(f"anoisesrc=color=pink:amplitude=0.017:r=44100:d={seconds:.9f}:seed={i+10},"
                         f"{audio_format}[room{i}]")
            parts.append(f"[dry{i}][room{i}]amix=inputs=2:duration=first:normalize=0[a{i}]")
        seq = "".join(f"[v{i}][a{i}]" for i in range(len(ordered)))
        # W4225：deflicker 開啟時串接輸出先給中間標籤，稍後過 deflicker 再產 [v]。
        v_label = "[vcat]" if deflicker else "[v]"
        parts.append(f"{seq}concat=n={len(ordered)}:v=1:a=1{v_label}[oa]")
    else:
        v_label = "[vcat]" if deflicker else "[v]"
        parts.append("".join(f"[v{i}]" for i in range(len(ordered))) + f"concat=n={len(ordered)}:v=1:a=0{v_label}")
    # W4225：選配輕量去閃爍——power mean、5 幀窗口平滑跨幀亮度微閃（片長不變）。
    if deflicker:
        parts.append("[vcat]deflicker=mode=pm:size=5[v]")

    # ---- 音訊：背景（配樂或原聲）＋旁白 amix（背景壓低）----
    has_music_bg = music_idx is not None and audio_mode in (None, "bed", "lead")
    bg = None
    if audio_mode == "music_only" and music_idx is not None:
        # W4235：100% 鎖原曲主音軌——完整原曲（不循環、無淡入）對齊總畫面長度，
        # apad 補齊至影長（-shortest 收斂），各鏡模型雜音完全不混入；旁白徹底忽略（原曲唯一音源）。
        # W4239：總長取累計幀界精準值（round(sum×fps)/fps），與畫面幀數完全對齊、零音畫漂移。
        if shot_durations is not None:
            total = round(sum(float(d) for d in shot_durations) * FPS) / FPS
        else:
            total = sum(_video_duration(ffmpeg, Path(p)) for _, p in ordered)
        parts.append(f"[{music_idx}:a]asetpts=PTS-STARTPTS,atrim=duration={total:.6f},apad[song]")
        bg = "[song]"
    elif has_music_bg:
        base = MUSIC_GAIN[audio_mode] if audio_mode in ("bed", "lead") else gain
        g = VOICEOVER_BG_GAIN if vo_idx is not None else base
        parts.append(f"[{music_idx}:a]volume={g},afade=t=in:d=0.5[mus]")
        bg = "[mus]"
    if audio_mode == "original":
        bg = "[oa]"
    vo = None
    if vo_idx is not None:
        parts.append(f"[{vo_idx}:a]volume=1.0[voa]")
        vo = "[voa]"
    final_audio = None
    if bg is not None and vo is not None:
        src = bg
        if audio_mode == "original":
            parts.append(f"[oa]volume={VOICEOVER_BG_GAIN}[oad]")
            src = "[oad]"
        parts.append(f"{src}[voa]amix=inputs=2:duration=longest:normalize=0[a]")
        final_audio = "[a]"
    elif bg is not None:
        final_audio = bg
    elif vo is not None:
        final_audio = vo

    if audio_mode == "original":
        parts.append(f"{final_audio}atrim=duration={sum(video_durations):.9f}[original_audio]")
        final_audio = "[original_audio]"

    out = Path(out)
    out.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(dir=out.parent, suffix=".part.mp4")
    os.close(fd)
    tmp = Path(tmp_name)
    cmd += ["-filter_complex", ";".join(parts), "-map", "[v]"]
    if final_audio is not None:
        cmd += ["-map", final_audio, "-c:a", "aac"]
        if audio_mode != "original":
            cmd.append("-shortest")
    cmd += ["-c:v", "libx264", "-pix_fmt", "yuv420p", "-movflags", "+faststart", str(tmp)]
    try:
        r = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout)
        if r.returncode != 0 or not tmp.is_file() or tmp.stat().st_size < 512:
            raise AssembleError("ffmpeg 組裝失敗")
        tmp.replace(out)
    except subprocess.TimeoutExpired as exc:
        raise AssembleError("ffmpeg 組裝逾時") from exc
    finally:
        tmp.unlink(missing_ok=True)
        if dialogue_tmp is not None:
            dialogue_tmp.cleanup()
    return out
