"""配音引擎（edge / qwen3_local）：以 voice_id 前綴保存，既有資料表免遷移。

voice_id 編碼：預設引擎 edge 不加前綴（與舊資料相容）；本機 Qwen3-TTS 存成 ``qwen3_local:<音色>``。
"""
from __future__ import annotations

from typing import Any

EDGE = "edge"
QWEN3_LOCAL = "qwen3_local"
PROVIDER_IDS = (EDGE, QWEN3_LOCAL)
DEFAULT_QWEN3_VOICE = "Vivian"

# Qwen3-TTS-12Hz-1.7B-CustomVoice 內建音色（中文常用；白名單，其餘一律拒絕）
QWEN3_VOICES: list[dict[str, str]] = [
    {"id": "Vivian", "label": "Vivian（知性女聲）", "gender": "female", "speaker": "Vivian"},
    {"id": "Serena", "label": "Serena（溫柔女聲）", "gender": "female", "speaker": "Serena"},
    {"id": "Uncle_Fu", "label": "Uncle_Fu（沉穩男聲）", "gender": "male", "speaker": "Uncle_Fu"},
    {"id": "Dylan", "label": "Dylan（北京男聲）", "gender": "male", "speaker": "Dylan"},
    {"id": "Eric", "label": "Eric（四川男聲）", "gender": "male", "speaker": "Eric"},
]
QWEN3_SPEAKERS = frozenset(v["id"] for v in QWEN3_VOICES)

# 既有預設音色（豆包 speaker id）→ Qwen3 speaker：依性別與風格確定性對應
EDGE_TO_QWEN3_SPEAKER_MAP: dict[str, str] = {
    "zh_female_cancan_uranus_bigtts": "Vivian",          # 灿灿 · 女声旁白
    "zh_female_tianmeixiaoyuan_uranus_bigtts": "Serena",  # 甜美女声 · 故事
    "zh_female_shuangkuaisisi_uranus_bigtts": "Vivian",   # 爽快女声 · 都市
    "zh_female_vv_uranus_bigtts": "Serena",               # Vivi · 国风女声
    "zh_female_xiaohe_uranus_bigtts": "Vivian",           # 小何 · 通用女声
    "zh_male_shaonianzixin_uranus_bigtts": "Dylan",       # 少年梓辛
    "zh_male_m191_uranus_bigtts": "Uncle_Fu",             # 云舟 · 稳重男声
    "zh_male_taocheng_uranus_bigtts": "Dylan",            # 小天 · 年轻男声
    "zh_male_ruyayichen_uranus_bigtts": "Uncle_Fu",       # 儒雅逸辰
    "zh_male_baqiqingshu_uranus_bigtts": "Eric",          # 霸气青叔
    # Edge 神經語音名稱
    "zh-CN-XiaoxiaoNeural": "Vivian",
    "zh-CN-XiaoyiNeural": "Serena",
    "zh-CN-liaoning-XiaobeiNeural": "Vivian",
    "zh-CN-shaanxi-XiaoniNeural": "Serena",
    "zh-CN-YunxiNeural": "Dylan",
    "zh-CN-YunjianNeural": "Uncle_Fu",
    "zh-CN-YunyangNeural": "Uncle_Fu",
}


def resolve_qwen3_speaker(voice: str | None) -> str:
    """任一既有預設音色／模板別名／Qwen3 原生音色 → Qwen3 speaker；不在白名單就 ValueError（fail-closed）。"""
    from app.services.voices import VOICE_ALIASES

    raw = (voice or "").strip()
    if not raw:
        return DEFAULT_QWEN3_VOICE
    if raw in QWEN3_SPEAKERS:
        return raw
    raw = VOICE_ALIASES.get(raw, raw)
    mapped = EDGE_TO_QWEN3_SPEAKER_MAP.get(raw)
    if mapped:
        return mapped
    raise ValueError(f"本机 Qwen3-TTS 不支持音色「{raw}」；可用：{', '.join(sorted(QWEN3_SPEAKERS))}，或使用既有预设音色")


def validate_voice_id(voice_id: str | None) -> None:
    """API 保存前檢查：qwen3_local 的音色必須可解析，否則 400。edge 維持原本的透傳行為。"""
    from fastapi import HTTPException

    provider, voice = split_voice(voice_id)
    if provider != QWEN3_LOCAL:
        return
    try:
        resolve_qwen3_speaker(voice)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


def split_voice(voice_id: str | None) -> tuple[str, str]:
    """voice_id → (引擎, 音色)。無前綴一律視為 edge。"""
    raw = (voice_id or "").strip()
    for pid in PROVIDER_IDS:
        prefix = f"{pid}:"
        if raw.startswith(prefix):
            return pid, raw[len(prefix):]
    return EDGE, raw


def parse_explicit(voice: str | None) -> tuple[str | None, str]:
    """送進 ark.tts 的 voice：帶引擎前綴才回傳引擎，否則 (None, 原值) 走舊的雲端→edge 鏈。"""
    raw = (voice or "").strip()
    for pid in PROVIDER_IDS:
        prefix = f"{pid}:"
        if raw.startswith(prefix):
            return pid, raw[len(prefix):]
    return None, raw


def join_voice(provider: str | None, voice: str | None) -> str:
    voice = (voice or "").strip()
    if provider == QWEN3_LOCAL:
        return f"{QWEN3_LOCAL}:{voice}"
    return voice


def merge_voice_update(current: str | None, *, voice_id: str | None, provider: str | None) -> str:
    """更新時只給其中一半，另一半沿用目前值。"""
    cur_provider, cur_voice = split_voice(current)
    return join_voice(provider if provider is not None else cur_provider, voice_id if voice_id is not None else cur_voice)


def project_tts_voice(voice_id: str | None, *, template_preset: str | None = None) -> str:
    """產生送進 ark.tts 的 voice（一律帶明確引擎前綴）。"""
    from app.services.voices import resolve_speaker

    provider, voice = split_voice(voice_id)
    if provider == QWEN3_LOCAL:
        return f"{QWEN3_LOCAL}:{resolve_qwen3_speaker(voice)}"
    return f"{EDGE}:{resolve_speaker(voice, template_preset=template_preset)}"


def provider_catalog() -> list[dict[str, Any]]:
    from app.services.voices import list_voices

    return [
        {"id": EDGE, "label": "Edge 語音（快速免費）", "voices": list_voices()},
        {"id": QWEN3_LOCAL, "label": "Qwen3-TTS（本機 1.7B）", "voices": list(QWEN3_VOICES)},
    ]
