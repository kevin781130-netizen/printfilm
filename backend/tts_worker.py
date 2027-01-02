"""最小 TTS worker（W4611）：供 LocalTtsAdapter（app/services/local_tts_asr.py）呼叫。

契約（與 build_tts_command 一致）：
    tts_worker.py tts --text <t> --voice <v> --lang <l> --speed <s> --out <wav> [--emo <json>] [--engine indextts2|qwen3tts|selftest] [--device auto|cuda|cpu]

- 輸出：--out 指定的 WAV；結束印一行 JSON {status, out, audio_s, gen_s, rtf, device, vram_mb}（rc=0 成功、非 0 失敗）。
- 引擎：indextts2（預設，h3_production_pipeline.py:149 僅准 indextts2）；qwen3tts 備援（預留替換接口）；
  selftest 純 CPU 檢查模型檔在位與大小（不載入模型、不下載）。
- IndexTTS-2 模型目錄：環境變數 INDEX_TTS_MODEL_DIR，預設 E:/FILMPRINT/models/tts/indextts2。
- 音色參考：環境變數 INDEX_TTS_SPK_REF（指一個短音檔作 spk_audio_prompt）；未設時產生 1 秒低幅正弦
  作佔位參考（僅冒煙用，音色非真實——如實記錄）。
- 套件：indextts（pip install index-tts）延遲載入；未安裝時 selftest 仍可用、合成報 ENGINE_MISSING。
"""
from __future__ import annotations

import argparse
import json
import os
import sys
import time
import wave

MODEL_DIR = os.environ.get("INDEX_TTS_MODEL_DIR", "E:/FILMPRINT/models/tts/indextts2")
REQUIRED_FILES = {
    "config.yaml": None,
    "gpt.pth": 3484663079,
    "s2mel.pth": 1202198223,
    "bpe.model": None,
    "campplus_cn_common.bin": 28036335,
    "semantic_codec/model.safetensors": 177183712,
    "w2v-bert-2.0/model.safetensors": 2322063736,
    "qwen0.6bemo4-merge/model.safetensors": 1192135096,
}


def _emit(payload: dict, rc: int = 0) -> None:
    print(json.dumps(payload, ensure_ascii=False))
    sys.exit(rc)


def cmd_selftest() -> None:
    missing, bad = [], []
    for rel, want in REQUIRED_FILES.items():
        path = os.path.join(MODEL_DIR, rel)
        if not os.path.isfile(path):
            missing.append(rel)
            continue
        if want is not None:
            got = os.path.getsize(path)
            if got != want:
                bad.append({"file": rel, "size": got, "want": want})
    payload = {"status": "ok" if not missing and not bad else "degraded",
               "model_dir": MODEL_DIR, "missing": missing, "size_mismatch": bad,
               "device": "cpu", "note": "selftest only; model files presence + size"}
    _emit(payload, rc=0 if payload["status"] == "ok" else 1)


def _placeholder_ref(tmpdir: str) -> str:
    import numpy as np
    import scipy.io.wavfile as wav
    sr = 24000
    t = np.linspace(0, 1.0, sr, endpoint=False)
    tone = (np.sin(2 * np.pi * 220.0 * t) * 3000).astype(np.int16)
    path = os.path.join(tmpdir, "placeholder_spk.wav")
    wav.write(path, sr, tone)
    return path


def cmd_tts(args: argparse.Namespace) -> None:
    started = time.perf_counter()
    device = args.device
    if device == "auto":
        try:
            import torch
            device = "cuda:0" if torch.cuda.is_available() else "cpu"
        except ImportError:
            device = "cpu"
    if args.engine == "qwen3tts":
        _emit({"status": "error", "error": "ENGINE_MISSING: qwen3tts backup not wired (reserved interface)", "device": device}, rc=2)
    try:
        from indextts.infer_v2 import IndexTTS2
    except ImportError:
        _emit({"status": "error", "error": "ENGINE_MISSING: pip install index-tts (py312: E:/FILMPRINT/ComfyUI/py312)",
               "device": device}, rc=2)
        return
    import tempfile
    try:
        with tempfile.TemporaryDirectory(prefix="tts_worker_") as tmpdir:
            spk_ref = os.environ.get("INDEX_TTS_SPK_REF", "").strip() or _placeholder_ref(tmpdir)
            use_fp16 = device.startswith("cuda")
            tts = IndexTTS2(cfg_path=os.path.join(MODEL_DIR, "config.yaml"),
                            model_dir=MODEL_DIR, use_fp16=use_fp16, device=device)
            kwargs = {}
            if args.emo:
                try:
                    emo = json.loads(args.emo)
                    if isinstance(emo, dict) and emo.get("text"):
                        kwargs["use_emo_text"] = True
                        kwargs["emo_text"] = str(emo["text"])
                    elif isinstance(emo, dict) and emo.get("vector"):
                        kwargs["emo_vector"] = emo["vector"]
                except json.JSONDecodeError:
                    pass
            tts.infer(spk_audio_prompt=spk_ref, text=args.text, output_path=args.out,
                      use_random=False, verbose=False, **kwargs)
    except Exception as exc:
        _emit({"status": "error", "error": f"SYNTH_FAIL: {type(exc).__name__}: {exc}",
               "device": device, "gen_s": round(time.perf_counter() - started, 2)}, rc=3)
    gen_s = time.perf_counter() - started
    audio_s = 0.0
    try:
        with wave.open(args.out, "rb") as w:
            audio_s = w.getnframes() / float(w.getframerate() or 1)
    except (OSError, wave.Error):
        audio_s = 0.0
    vram_mb = 0.0
    if device.startswith("cuda"):
        try:
            import torch
            vram_mb = round(torch.cuda.memory_allocated() / (1024 * 1024), 1)
        except Exception:
            pass
    ok = os.path.isfile(args.out) and os.path.getsize(args.out) > 4096 and audio_s > 0.05
    _emit({"status": "ok" if ok else "error", "out": args.out, "voice": args.voice,
           "lang": args.lang, "speed": args.speed, "audio_s": round(audio_s, 3),
           "gen_s": round(gen_s, 2), "rtf": round(gen_s / max(audio_s, 1e-6), 2),
           "device": device, "vram_mb": vram_mb,
           "note": "placeholder speaker" if not os.environ.get("INDEX_TTS_SPK_REF", "").strip() else ""},
          rc=0 if ok else 1)


def main() -> None:
    parser = argparse.ArgumentParser(prog="tts_worker.py")
    sub = parser.add_subparsers(dest="cmd", required=True)
    st = sub.add_parser("selftest")
    st.set_defaults(func=lambda a: cmd_selftest())
    tt = sub.add_parser("tts")
    tt.add_argument("--text", required=True)
    tt.add_argument("--voice", default="default")
    tt.add_argument("--lang", default="zh")
    tt.add_argument("--speed", default="1.00")
    tt.add_argument("--out", required=True)
    tt.add_argument("--emo", default=None)
    tt.add_argument("--engine", default="indextts2")
    tt.add_argument("--device", default="auto")
    tt.set_defaults(func=cmd_tts)
    args = parser.parse_args()
    args.func(args)


if __name__ == "__main__":
    main()
