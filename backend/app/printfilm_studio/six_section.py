"""H3-2：H3 派發 prompt 六段模板——純函式、fail-closed、零 I/O。

規格來源（grounded）：MINIMAX_H3_FUSION_PLAN.md §1／S-d2、MINIMAX_H3_DIRECTOR_WORKFLOW_RESEARCH.md
（官方 skill 六段：subject_definitions → summary → retention_analysis → detailed_description →
overall_soundscape → non_diegetic_music）。**欄位名與順序有依據；各段字數上限、純文字渲染格式為最小假設**
（官方逐字格式未取得），已於報告標記供裁決。

* 六段恰為上述六鍵：缺段／多段／非字串／空白／控制字元／超長一律拒收（穩定錯誤碼），絕不補空字串。
* 未存＝未建（status=not_built），不假裝完成；已存但損壞＝invalid。
* 渲染為純文字（不吃 JSON），且須通過 H3-1 的「可回溯」閘（鏡位三維齊全＋綁定現行節拍）才可出 prompt。
"""
from __future__ import annotations

from typing import Any

from app.printfilm_studio.shot_grammar import shot_traceable

SECTION_KEYS = (
    "subject_definitions",
    "summary",
    "retention_analysis",
    "detailed_description",
    "overall_soundscape",
    "non_diegetic_music",
)
SECTION_LABELS = {
    "subject_definitions": "主體定義", "summary": "摘要", "retention_analysis": "留存分析",
    "detailed_description": "逐鏡描述", "overall_soundscape": "整體聲景", "non_diegetic_music": "非劇情配樂",
}
MAX_SECTION_CHARS = 2000  # 最小假設：單段上限


class SixSectionError(ValueError):
    def __init__(self, code: str, message: str) -> None:
        super().__init__(f"{code}: {message}")
        self.code = code
        self.message = message


def _printable_text(value: str) -> bool:
    return all(c.isprintable() or c in "\n\t" for c in value)


def coerce_six_section(value: Any) -> dict[str, str]:
    """驗證並正規化六段；回傳依固定順序的新 dict（段落文字 strip）。"""
    if type(value) is not dict:
        raise SixSectionError("SIX_SECTION_INVALID", "six_section must be an object with exactly six sections")
    missing = [k for k in SECTION_KEYS if k not in value]
    if missing:
        raise SixSectionError("SIX_SECTION_MISSING", f"missing sections: {missing}")
    extra = sorted(str(k) for k in value if k not in SECTION_KEYS)
    if extra:
        raise SixSectionError("SIX_SECTION_EXTRA", f"unexpected sections: {extra}")
    out: dict[str, str] = {}
    for key in SECTION_KEYS:
        text = value[key]
        if type(text) is not str or not text.strip() or len(text) > MAX_SECTION_CHARS or not _printable_text(text):
            raise SixSectionError(
                "SIX_SECTION_FIELD_INVALID", f"{key} must be 1–{MAX_SECTION_CHARS} printable characters (non-blank)")
        out[key] = text.strip()
    return out


def six_section_view(shot: dict[str, Any]) -> dict[str, Any]:
    raw = shot.get("six_section") if isinstance(shot, dict) else None
    if raw is None:
        return {"status": "not_built", "sections": None}
    try:
        return {"status": "ready", "sections": coerce_six_section(raw)}
    except SixSectionError:
        return {"status": "invalid", "sections": None}


def render_h3_prompt(shot: dict[str, Any], beat_ids: set[str]) -> str:
    """渲染純文字六段 prompt。六段未建／損壞 → SIX_SECTION_NOT_BUILT；鏡頭不可回溯 → SHOT_NOT_TRACEABLE。"""
    view = six_section_view(shot)
    if view["status"] != "ready":
        raise SixSectionError("SIX_SECTION_NOT_BUILT", f"six-section prompt is {view['status']}; fill all six sections first")
    if not shot_traceable(shot, beat_ids):
        raise SixSectionError(
            "SHOT_NOT_TRACEABLE", "shot needs size/angle/movement and a beat in the current beat table before H3 prompt")
    sections = view["sections"]
    return "\n\n".join(f"## {key}\n{sections[key]}" for key in SECTION_KEYS) + "\n"
