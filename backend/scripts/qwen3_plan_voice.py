"""W4392：程式碼影片（code-video）用本機 Qwen3-TTS 產 narration.wav / narration.srt。

替代引擎 scripts/voice_sapi.py 的候選入口（SAPI 路徑不改）。時間碼契約與 voice_sapi.py 相同：
cursor = 鏡頭起點 + lead；每句獨立合成並量出實際長度；SRT 為 HH:MM:SS,mmm；句子超出鏡頭長度即失敗；cursor += d + gap。

用法：python scripts/qwen3_plan_voice.py <planDir> [--voice Serena] [--base http://127.0.0.1:8190] [--lead 0.3] [--gap 0.25] [--fit]
失敗（音色不在白名單、服務不可達、HTTP 非 200、回應不是 wav、超界）一律非 0 結束，且不寫出 narration.*。
"""
from __future__ import annotations

import argparse
import io
import json
import re
import shutil
import subprocess
import sys
import tempfile
import urllib.error
import urllib.request
import wave
from pathlib import Path

_BACKEND = Path(__file__).resolve().parents[1]
if str(_BACKEND) not in sys.path:
    sys.path.insert(0, str(_BACKEND))

from app.services.tts_provider import resolve_qwen3_speaker  # noqa: E402

DEFAULT_BASE = "http://127.0.0.1:8190"
SENTENCE_RE = re.compile(r"[^。！？]+[。！？]*")


class VoiceError(RuntimeError):
    pass


def _fmt(t: float) -> str:
    return f"{int(t // 3600):02d}:{int(t % 3600 // 60):02d}:{int(t % 60):02d},{int(round(t * 1000)) % 1000:03d}"


def synthesize(base: str, speaker: str, text: str, out: Path, timeout: float = 120.0) -> float:
    """POST 一句到 Qwen3-TTS，回傳 wav 秒數；任何異常拋 VoiceError。"""
    body = json.dumps({"text": text, "voice": speaker, "language": "Chinese", "response_format": "wav"}, ensure_ascii=False).encode("utf-8")
    req = urllib.request.Request(base.rstrip("/") + "/v1/audio/speech", data=body, headers={"Content-Type": "application/json"}, method="POST")
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            status, data = r.status, r.read()
    except urllib.error.HTTPError as e:
        raise VoiceError(f"Qwen3-TTS HTTP {e.code}: {text}") from e
    except (urllib.error.URLError, OSError, TimeoutError) as e:
        raise VoiceError(f"Qwen3-TTS 服務不可達（{base}）：{e}") from e
    if status != 200:
        raise VoiceError(f"Qwen3-TTS HTTP {status}: {text}")
    try:
        with wave.open(io.BytesIO(data)) as w:
            frames, rate = w.getnframes(), w.getframerate()
    except (wave.Error, EOFError) as e:
        raise VoiceError(f"Qwen3-TTS 回應不是可解析的 wav：{e}") from e
    if frames <= 0 or rate <= 0:
        raise VoiceError("Qwen3-TTS 回應的 wav 沒有音訊內容")
    out.write_bytes(data)
    return frames / rate


def run(plan_dir: Path, voice: str | None = None, base: str = DEFAULT_BASE, lead: float = 0.3, gap: float = 0.25, fit: bool = False) -> dict:
    try:
        speaker = resolve_qwen3_speaker(voice)
    except ValueError as e:
        raise VoiceError(str(e)) from e
    plan = json.loads((plan_dir / "plan.json").read_text(encoding="utf-8"))
    scenes = [json.loads((plan_dir / "shots" / f"{i}.json").read_text(encoding="utf-8")) for i in plan["order"]]
    tmp = Path(tempfile.mkdtemp(prefix="w4392-voice-"))
    try:
        srt, parts, at, n, fitted = [], [], 0.0, 0, []
        for sc in scenes:
            lines = SENTENCE_RE.findall(sc["narration"]) or [sc["narration"]]
            clips = []
            for line in lines:  # 每句只合成一次；--fit 與排時共用同一批音訊
                n += 1
                wav = tmp / f"{n:03d}.wav"
                clips.append((line, wav, synthesize(base, speaker, line.strip("。！？"), wav)))
            if fit:  # 與引擎 voice_sapi.py --fit 同一公式：lead + Σd + 句間 gap + 尾 0.4，封頂 60
                need = lead + sum(d + (gap if j < len(clips) - 1 else 0.4) for j, (_, _, d) in enumerate(clips))
                need = min(60.0, round(need + 0.049, 1))
                if need > sc["durationSec"]:
                    sc["durationSec"] = need
                    fitted.append(sc["id"])
            cursor, end = at + lead, at + sc["durationSec"]
            for line, wav, d in clips:
                if cursor + d > end + 1e-6:
                    raise VoiceError(f"scene {sc['id']}: voice line overruns scene ({cursor + d:.2f}s > {end:.2f}s): {line}")
                srt.append(f"{len(srt) + 1}\n{_fmt(cursor)} --> {_fmt(cursor + d)}\n{line}\n")
                parts.append((cursor, wav))
                cursor += d + gap
            at = end
        total = at
        inputs, filt = [], []
        for k, (t, wav) in enumerate(parts):
            inputs += ["-i", str(wav)]
            filt.append(f"[{k}:a]aresample=48000,adelay={int(t * 1000)}|{int(t * 1000)}[a{k}]")
        mix = "".join(f"[a{k}]" for k in range(len(parts)))
        filt.append(f"{mix}amix=inputs={len(parts)}:normalize=0,apad,atrim=0:{total}[out]")
        mixed = tmp / "narration.wav"
        proc = subprocess.run(["ffmpeg", "-v", "error", "-y", *inputs, "-filter_complex", ";".join(filt), "-map", "[out]", str(mixed)], capture_output=True)
        if proc.returncode != 0 or not mixed.exists():
            raise VoiceError(f"ffmpeg 混音失敗：{proc.stderr.decode('utf-8', 'replace')[:200]}")
        # 全部成功後才落檔：失敗路徑不留半成品、不改任何鏡頭長度
        for sc in scenes:
            if sc["id"] in fitted:
                (plan_dir / "shots" / f"{sc['id']}.json").write_text(json.dumps(sc, ensure_ascii=False, indent=2) + "\n", encoding="utf-8", newline="\n")
        shutil.copyfile(mixed, plan_dir / "narration.wav")
        (plan_dir / "narration.srt").write_text("\n".join(srt), encoding="utf-8")
    finally:
        shutil.rmtree(tmp, ignore_errors=True)
    return {"ok": True, "lines": n, "seconds": total, "fitted": fitted, "voice": speaker, "wav": str(plan_dir / "narration.wav"), "srt": str(plan_dir / "narration.srt")}


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser()
    p.add_argument("plan")
    p.add_argument("--voice", default=None)
    p.add_argument("--base", default=DEFAULT_BASE)
    p.add_argument("--lead", type=float, default=0.3)
    p.add_argument("--gap", type=float, default=0.25)
    p.add_argument("--fit", action="store_true", help="鏡頭放不下配音時，把該鏡 durationSec 延長到剛好放下（尾留 0.4 秒，封頂 60）")
    a = p.parse_args(argv)
    try:
        res = run(Path(a.plan), a.voice, a.base, a.lead, a.gap, a.fit)
    except VoiceError as e:
        print(f"qwen3_plan_voice: {e}", file=sys.stderr)
        return 1
    print(json.dumps(res, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    sys.exit(main())
