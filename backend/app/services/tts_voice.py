"""Voice-line TTS entry (W3917): character line -> Qwen3-TTS ComfyUI workflow (TTS-Audio-Suite nodes).

Default: build and validate the ComfyUI API prompt only. A real submit happens only when
``FILMPRINT_TTS_REAL_SUBMIT`` is exactly "1"; it POSTs ``{"prompt": ...}`` to ``FILMPRINT_TTS_COMFYUI_URL``
(default the local video ComfyUI on 8189) and returns ComfyUI's prompt_id. GPU ordering is enforced by the
scheduler (``tasks/voice_priority.py``), not here.
"""
from __future__ import annotations

import os
import re
from typing import Any, Awaitable, Callable, Mapping

REAL_SUBMIT_ENV = "FILMPRINT_TTS_REAL_SUBMIT"
COMFYUI_URL_ENV = "FILMPRINT_TTS_COMFYUI_URL"
DEFAULT_COMFYUI_URL = "http://127.0.0.1:8189"
MODEL_VARIANT = "local:Qwen3-TTS-12Hz-1.7B-CustomVoice"   # local weights only: never auto-download at run time
VOICE_PRESETS = ("Vivian", "Serena", "Uncle_Fu", "Dylan", "Eric", "Ryan", "Aiden")
LANGUAGES = ("Auto", "Chinese", "English", "Japanese", "Korean", "German", "French", "Russian", "Portuguese",
             "Spanish", "Italian")
MAX_TEXT = 2000
_KEYS = {"text", "voice_preset", "language", "instruct", "seed", "line_id", "character"}
_SAFE_ID = re.compile(r"[A-Za-z0-9][A-Za-z0-9_-]{0,63}\Z")

Submitter = Callable[[dict[str, Any]], Awaitable[str]]


class TtsRequestError(ValueError):
    def __init__(self, code: str, message: str) -> None:
        super().__init__(f"{code}: {message}")
        self.code = code


def build_voice_line_prompt(payload: Any, *, project_ref: str) -> dict[str, Any]:
    if not isinstance(payload, Mapping) or not set(payload) <= _KEYS:
        raise TtsRequestError("TTS_PAYLOAD_INVALID", f"payload must be an object with keys from {sorted(_KEYS)}")
    text = payload.get("text")
    if not isinstance(text, str) or not text.strip() or len(text) > MAX_TEXT:
        raise TtsRequestError("TTS_TEXT_INVALID", f"text must be 1..{MAX_TEXT} characters")
    voice = payload.get("voice_preset")
    if voice not in VOICE_PRESETS:
        raise TtsRequestError("TTS_VOICE_INVALID", f"voice_preset must be one of {VOICE_PRESETS}")
    language = payload.get("language", "Auto")
    if language not in LANGUAGES:
        raise TtsRequestError("TTS_LANGUAGE_INVALID", f"language must be one of {LANGUAGES}")
    seed = payload.get("seed", 0)
    if type(seed) is not int or seed < 0:
        raise TtsRequestError("TTS_SEED_INVALID", "seed must be a non-negative int")
    instruct = payload.get("instruct", "")
    if not isinstance(instruct, str) or len(instruct) > 500:
        raise TtsRequestError("TTS_PAYLOAD_INVALID", "instruct must be a string of at most 500 characters")
    line_id = payload.get("line_id", "line")
    if not isinstance(line_id, str) or not _SAFE_ID.match(line_id):
        raise TtsRequestError("TTS_LINE_ID_INVALID", "line_id must be 1..64 of [A-Za-z0-9_-]")
    if not _SAFE_ID.match(project_ref):
        raise TtsRequestError("TTS_PAYLOAD_INVALID", "project reference is not filename-safe")
    return {
        "1": {"class_type": "Qwen3TTSEngineNode", "inputs": {
            "model_variant": MODEL_VARIANT, "device": "auto", "voice_preset": voice, "language": language,
            "instruct": instruct, "top_k": 50, "top_p": 1.0, "temperature": 0.9, "repetition_penalty": 1.05,
            "max_new_tokens": 2048}},
        "2": {"class_type": "UnifiedTTSTextNode", "inputs": {
            "TTS_engine": ["1", 0], "text": text, "narrator_voice": "none", "seed": seed}},
        "3": {"class_type": "SaveAudioMP3", "inputs": {
            "audio": ["2", 0], "filename_prefix": f"filmprint/tts/{project_ref}_{line_id}", "quality": "V0"}},
    }


def comfyui_submitter(*, transport: Any = None) -> Submitter:
    async def submit(prompt: dict[str, Any]) -> str:
        import httpx
        base = (os.environ.get(COMFYUI_URL_ENV) or DEFAULT_COMFYUI_URL).rstrip("/")
        async with httpx.AsyncClient(transport=transport, timeout=30) as client:
            resp = await client.post(f"{base}/prompt", json={"prompt": prompt})
            resp.raise_for_status()
            return str((resp.json() or {}).get("prompt_id") or "")
    return submit


async def run_voice_line(payload: Any, *, project_ref: str, submitter: Submitter | None = None) -> dict[str, Any]:
    prompt = build_voice_line_prompt(payload, project_ref=project_ref)
    if os.environ.get(REAL_SUBMIT_ENV) != "1":
        return {"ok": True, "submitted": False, "prompt": prompt}
    prompt_id = await (submitter or comfyui_submitter())(prompt)
    if not isinstance(prompt_id, str) or not prompt_id.strip():
        raise TtsRequestError("TTS_SUBMIT_NO_PROMPT_ID", "ComfyUI did not return a prompt_id")
    return {"ok": True, "submitted": True, "prompt_id": prompt_id, "prompt": prompt}
