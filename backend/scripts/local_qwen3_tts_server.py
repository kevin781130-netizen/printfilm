"""本機 Qwen3-TTS 獨立 HTTP 服務（只綁 127.0.0.1:8190）。

  GET  /health
  POST /v1/audio/speech   JSON {text, voice, language?, response_format?: "mp3"|"wav", instruct?}

環境變數：
  QWEN3_TTS_MODEL_DIR   模型目錄，預設 E:\\FILMPRINT\\models\\tts\\qwen3_tts\\Qwen3-TTS-12Hz-1.7B-CustomVoice
  QWEN3_TTS_DEVICE      auto | cuda | cpu（預設 auto：有 CUDA 用 CUDA）
  QWEN3_TTS_IDLE_SEC    閒置多久自動釋放顯存（預設 120 秒；0 = 不釋放）
  QWEN3_TTS_PORT        預設 8190（host 固定 127.0.0.1，不可改）

模型在第一次請求時才載入（不會一啟動就佔顯存），閒置逾時後釋放，避免與 ComfyUI 搶顯存。
需要 `qwen-tts` 套件（pip install qwen-tts）；未安裝時 /health 回報 model_ready=false，語音請求回 503。
"""
from __future__ import annotations

import io
import os
import random
import shutil
import subprocess
import threading
import time
import zlib
from pathlib import Path
from typing import Any, Protocol

from fastapi import FastAPI, HTTPException
from pydantic import BaseModel, Field

HOST = "127.0.0.1"
DEFAULT_MODEL_DIR = r"E:\FILMPRINT\models\tts\qwen3_tts\Qwen3-TTS-12Hz-1.7B-CustomVoice"
VOICES = ("Vivian", "Serena", "Uncle_Fu", "Dylan", "Eric", "Ryan", "Aiden", "Ono_Anna", "Sohee")
# 中文常用音色的聲線說明（既有預設音色由後端映射到這 5 個；其餘未知音色一律 400）
VOICE_LABELS = {
    "Vivian": "知性女聲", "Serena": "溫柔女聲", "Uncle_Fu": "沉穩男聲", "Dylan": "北京男聲", "Eric": "四川男聲",
}


class Engine(Protocol):
    def ready(self) -> bool: ...
    def loaded(self) -> bool: ...
    def synthesize(self, text: str, voice: str, language: str, instruct: str | None = None) -> tuple[Any, int]: ...
    def release_if_idle(self) -> None: ...


def _seed_speaker(voice: str) -> None:
    import torch

    seed = zlib.crc32(voice.encode("utf-8")) & 0x7FFFFFFF
    random.seed(seed)
    torch.manual_seed(seed)
    if torch.cuda.is_available():
        torch.cuda.manual_seed_all(seed)


class QwenEngine:
    """延遲載入 + 閒置釋放的 Qwen3-TTS CustomVoice 引擎。"""

    def __init__(self, model_dir: str, device: str = "auto", idle_sec: float = 120.0) -> None:
        self.model_dir = model_dir
        self.device_pref = (device or "auto").lower()
        self.idle_sec = float(idle_sec)
        self._model: Any = None
        self._last_used = 0.0
        self._lock = threading.Lock()

    def _device(self) -> str:
        import torch

        if self.device_pref in {"cuda", "cpu"}:
            return self.device_pref
        return "cuda" if torch.cuda.is_available() else "cpu"

    def ready(self) -> bool:
        try:
            import qwen_tts  # noqa: F401
        except ImportError:
            return False
        return Path(self.model_dir).is_dir()

    def loaded(self) -> bool:
        return self._model is not None

    def _load(self) -> Any:
        import torch
        from qwen_tts import Qwen3TTSModel

        device = self._device()
        dtype = torch.bfloat16 if device == "cuda" else torch.float32
        return Qwen3TTSModel.from_pretrained(self.model_dir, device_map=device, dtype=dtype)

    def synthesize(self, text: str, voice: str, language: str, instruct: str | None = None) -> tuple[Any, int]:
        """instruct（情緒語氣指示）非空時先帶入；舊版 qwen-tts 不支援該 kwarg（TypeError）時安全 fallback 不帶。"""
        with self._lock:
            if self._model is None:
                self._model = self._load()
            self._last_used = time.monotonic()
            kwargs: dict[str, Any] = {"text": text, "language": language, "speaker": voice}
            instruct_arg = str(instruct).strip() if instruct else ""
            _seed_speaker(voice)
            if instruct_arg:
                try:
                    wavs, sr = self._model.generate_custom_voice(instruct=instruct_arg, **kwargs)
                except TypeError:
                    _seed_speaker(voice)
                    wavs, sr = self._model.generate_custom_voice(**kwargs)
            else:
                wavs, sr = self._model.generate_custom_voice(**kwargs)
            self._last_used = time.monotonic()
            return wavs[0], int(sr)

    def release_if_idle(self) -> None:
        with self._lock:
            if self._model is None or self.idle_sec <= 0:
                return
            if time.monotonic() - self._last_used < self.idle_sec:
                return
            self._model = None
        try:
            import gc

            import torch

            gc.collect()
            if torch.cuda.is_available():
                torch.cuda.empty_cache()
        except Exception:  # noqa: BLE001
            pass


class SpeechRequest(BaseModel):
    text: str = Field(min_length=1, max_length=4000)
    voice: str = Field(default="Vivian", max_length=64)
    language: str = Field(default="Chinese", max_length=32)
    response_format: str = Field(default="mp3", pattern="^(mp3|wav)$")
    instruct: str | None = Field(default=None, max_length=500)  # W4162：情緒語氣指示（選填）


def _encode(wave: Any, sample_rate: int, fmt: str) -> tuple[bytes, str]:
    import numpy as np
    import soundfile as sf

    buf = io.BytesIO()
    sf.write(buf, np.asarray(wave, dtype="float32"), sample_rate, format="WAV", subtype="PCM_16")
    wav = buf.getvalue()
    if fmt == "wav":
        return wav, "audio/wav"
    ffmpeg = shutil.which("ffmpeg")
    if not ffmpeg:
        return wav, "audio/wav"
    proc = subprocess.run(
        [ffmpeg, "-nostdin", "-loglevel", "error", "-f", "wav", "-i", "pipe:0", "-q:a", "4", "-f", "mp3", "pipe:1"],
        input=wav, capture_output=True, check=False,
    )
    if proc.returncode != 0 or not proc.stdout:
        return wav, "audio/wav"
    return proc.stdout, "audio/mpeg"


def create_app(engine: Engine, *, encoder=_encode) -> FastAPI:
    from fastapi.responses import Response

    app = FastAPI(title="Local Qwen3-TTS", docs_url=None, redoc_url=None)

    @app.get("/health")
    def health() -> dict[str, Any]:
        return {"status": "ok", "model_ready": engine.ready(), "model_loaded": engine.loaded(), "voices": list(VOICES), "voice_labels": VOICE_LABELS}

    @app.post("/v1/audio/speech")
    def speech(body: SpeechRequest) -> Response:
        if body.voice not in VOICES:
            raise HTTPException(status_code=400, detail=f"不支援的音色 {body.voice}，可用：{', '.join(VOICES)}")
        if not engine.ready():
            raise HTTPException(status_code=503, detail="Qwen3-TTS 模型或 qwen-tts 套件不可用（pip install qwen-tts，並確認 QWEN3_TTS_MODEL_DIR）")
        try:
            wave, sr = engine.synthesize(body.text, body.voice, body.language, body.instruct)
        except Exception as exc:  # noqa: BLE001
            raise HTTPException(status_code=500, detail=f"Qwen3-TTS 合成失敗：{type(exc).__name__}: {exc}") from exc
        data, mime = encoder(wave, sr, body.response_format)
        return Response(content=data, media_type=mime)

    return app


def _idle_loop(engine: Engine) -> None:
    while True:
        time.sleep(15)
        engine.release_if_idle()


def main() -> None:
    import uvicorn

    engine = QwenEngine(
        os.environ.get("QWEN3_TTS_MODEL_DIR", DEFAULT_MODEL_DIR),
        os.environ.get("QWEN3_TTS_DEVICE", "auto"),
        float(os.environ.get("QWEN3_TTS_IDLE_SEC", "120")),
    )
    threading.Thread(target=_idle_loop, args=(engine,), daemon=True).start()
    uvicorn.run(create_app(engine), host=HOST, port=int(os.environ.get("QWEN3_TTS_PORT", "8190")), log_level="info")


if __name__ == "__main__":
    main()
