"""Join native audio using the model's discarded, time-aligned context head.

來源：E:\\ShuZhidaoyan\\app\\backend\\story_audio_overlap.py（用戶自有程式碼，唯讀搬入）。
依賴：numpy（見 backend/requirements.txt）、系統 ffmpeg。

與來源的差異（FP-G2，皆為最小變更）：
  * numpy 改為函式內延遲匯入，未安裝時以明確錯誤失敗（不影響其餘模組載入）；
  * ``compose_audio`` 新增 ``seam_samples``：無模型 context 時的接縫修補視窗（來源固定 144＝3ms）；
  * 無接縫修補視窗（available == 0）時略過修補，避免對空陣列取值。
注意：120ms smoothstep 交叉淡化只在提供 ``audio_contexts``（模型捨棄的對齊前導音訊）時才會發生；
MCP 工具目前不提供 context，故走「只修補爆音」的舊版相容路徑。
"""
import subprocess
from pathlib import Path


def _np():
    try:
        import numpy as np
    except ImportError as exc:  # pragma: no cover - 取決於部署環境
        raise RuntimeError("NUMPY_REQUIRED: video composition requires numpy (see backend/requirements.txt)") from exc
    return np


def decode_audio(path, ffmpeg):
    np = _np()
    result = subprocess.run([str(ffmpeg), '-v', 'error', '-i', str(path), '-vn',
        '-ac', '2', '-ar', '48000', '-f', 'f32le', '-'], capture_output=True,
        check=True, timeout=180, creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0))
    return np.frombuffer(result.stdout, dtype='<f4').reshape(-1, 2).copy()


def mix_context_tail(previous, context):
    """Both buffers represent the SAME time before the seam; no timeline shift."""
    np = _np()
    count = min(len(previous), len(context), 5760)  # 120ms, entirely before seam
    t = np.linspace(0, 1, count, dtype=np.float32)[:, None]
    weight = t*t*(3-2*t)
    return previous[-count:]*(1-weight) + context[-count:]*weight


def compose_audio(parts, timeline, contexts, destination, ffmpeg, *, seam_samples=144):
    np = _np()
    with Path(destination).open('w+b') as stream:
        for index, (part, entry) in enumerate(zip(parts, timeline)):
            count = entry['audio_samples_48000']
            context = contexts[index] if contexts and index < len(contexts) else None
            head = None
            if context and not Path(context['path']).is_file():
                raise ValueError('长片重叠音频文件丢失，请恢复项目文件或重新生成该段')
            if context and Path(context['path']).is_file():
                full = decode_audio(context['path'], ffmpeg)
                cut = round(float(context['trim_seconds'])*48000)
                if cut < 1 or len(full) < cut+count-480:
                    raise ValueError('长片重叠音频与分段长度不匹配，请重新生成该段')
                head, audio = full[:cut], full[cut:cut+count]
                entry['audio_join'] = 'model_context_overlap_120ms'
            else:
                audio = decode_audio(part, ffmpeg) if entry['has_audio'] else np.zeros((count, 2), np.float32)
                audio = audio[:count]
                entry['audio_join'] = 'endpoint_only_no_context' if index else 'original'
            if len(audio) < count:
                audio = np.pad(audio, ((0, count-len(audio)), (0, 0)))
            if index:
                end = stream.tell()
                available = min(end//8, 5760 if head is not None else seam_samples, len(audio))
                if available > 0:
                    stream.seek(end-available*8)
                    previous = np.frombuffer(stream.read(available*8), '<f4').reshape(-1, 2).copy()
                    if head is not None:
                        previous = mix_context_tail(previous, head)
                    else:
                        # Compatibility for legacy clips: repair only a click. Do
                        # not loop speech or pretend absent overlap was available.
                        delta = (audio[0]-previous[-1])/2
                        t = np.linspace(0, 1, available, dtype=np.float32)[:, None]
                        ramp = t*t*(3-2*t)
                        previous += delta*ramp
                        audio[:available] -= delta*(1-ramp)
                    stream.seek(end-len(previous)*8)
                    stream.write(np.clip(previous, -1, 1).astype('<f4').tobytes())
                    stream.seek(end)
            stream.write(np.clip(audio, -1, 1).astype('<f4').tobytes())
