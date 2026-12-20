"""Frame-clock concatenation with one continuous audio encode for native H3 AV.

來源：E:\\ShuZhidaoyan\\app\\backend\\story_concat.py（用戶自有程式碼，唯讀搬入）。
依賴：numpy（經 story_audio_overlap）、系統 ffmpeg／ffprobe。

與來源的差異（FP-G2，皆為最小變更）：
  * 相對匯入改為套件內匯入；``ffprobe`` 可明示傳入（缺省仍由 ffmpeg 路徑推得）；
  * ``nb_frames`` 缺失（N/A）時明確失敗，不吞錯；``seam_samples`` 轉傳給音訊合成；
  * ffprobe 失敗改拋 RuntimeError（附 stderr），不洩漏原始 CalledProcessError 內容以外的資訊。
"""
from fractions import Fraction
import json
from pathlib import Path
import subprocess


def concat_native(parts, output, ffmpeg, *, audio_contexts=None, ffprobe=None, seam_samples=144):
    from .story_audio_overlap import compose_audio
    probe = Path(ffprobe) if ffprobe else Path(ffmpeg).with_name('ffprobe.exe' if str(ffmpeg).endswith('.exe') else 'ffprobe')
    inputs, filters, labels, timeline = [], [], [], []
    for index, part in enumerate(parts):
        try:
            result = subprocess.run([str(probe), '-v', 'error', '-show_streams', '-of', 'json', str(part)],
                capture_output=True, check=True, timeout=30,
                creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0))
        except subprocess.CalledProcessError as exc:
            raise RuntimeError(f'ffprobe 失败：{(exc.stderr or b"")[-500:].decode("utf-8", "replace")}') from exc
        streams = json.loads(result.stdout)['streams']
        video = next((s for s in streams if s['codec_type'] == 'video'), None)
        if video is None:
            raise ValueError(f'分段缺少视频流：{part}')
        fps = Fraction(video['r_frame_rate'])
        try:
            frames = int(video['nb_frames'])
        except (KeyError, ValueError, TypeError):
            raise ValueError(f'分段无法取得精确帧数（nb_frames）：{part}') from None
        inputs += ['-i', str(part)]
        filters.append(f'[{index}:v]setpts=N/({fps}*TB),setsar=1[v{index}]')
        labels.append(f'[v{index}]')
        timeline.append({'source': str(part), 'frames': frames, 'fps': str(fps),
                         'duration': float(frames/fps), 'audio_samples_48000': round(frames/fps*48000),
                         'has_audio': any(s['codec_type'] == 'audio' for s in streams)})
    filters.append(''.join(labels) + f'concat=n={len(parts)}:v=1:a=0[v]')
    temporary = Path(output).with_suffix('.joining.mp4')
    audio_file = Path(output).with_suffix('.joining.f32')
    try:
        compose_audio(parts, timeline, audio_contexts, audio_file, ffmpeg, seam_samples=seam_samples)
        result = subprocess.run([str(ffmpeg), '-y', '-v', 'error', *inputs,
            '-f', 'f32le', '-ar', '48000', '-ac', '2', '-i', str(audio_file),
            '-filter_complex', ';'.join(filters), '-map', '[v]', '-map', f'{len(parts)}:a:0',
            '-fps_mode', 'passthrough', '-c:v', 'libx264', '-crf', '16', '-preset', 'fast',
            '-pix_fmt', 'yuv420p', '-c:a', 'aac', '-b:a', '192k', '-movflags', '+faststart', str(temporary)],
            capture_output=True, text=True, encoding='utf-8', errors='replace', timeout=3600,
            creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0))
        if result.returncode:
            raise RuntimeError(f'长片音视频拼接失败：{result.stderr[-1000:]}')
        temporary.replace(output)
        Path(output).with_suffix('.timeline.json').write_text(json.dumps(timeline, indent=2), encoding='utf-8')
        return timeline
    finally:
        temporary.unlink(missing_ok=True)
        audio_file.unlink(missing_ok=True)
