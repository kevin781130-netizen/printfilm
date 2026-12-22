"""FP180-A5｜idea_to_preprod：一句構想 → 前製資料之薄規劃服務（純 stdlib＋既有 ORM 模型）。

設計要點（沿用既有，不另建）：
- **可注入 LLM 介面**：``llm(payload) -> dict``；測試用假 LLM，不呼叫外部服務。
- **JSON schema 严格验证**（纯 stdlib）：characters／scenes／shots 三區塊；
  缺欄位、型別錯、bool 冒充 int、多餘頂層欄位一律 ``IdeaToPreprodError`` fail-closed。
- **總長缺口 fail-closed**：Σduration_sec < target_total_sec → 回
  ``{"status": "gap", "gap_sec": N}``——**不靜默截斷、不寫入**。
- **既有資料模型寫入同一專案**：``write_plan_to_project`` 以
  ``DramaScript``／``DramaEpisode``／``DramaEpisodeFragment``（duration_sec）／
  ``DramaAsset``（type=character）落檔（``app.models_drama``），不建重複模型。
- 格式白名單：short_drama／manga_drama／animation／mv／vertical_ad（直式广告 locked 9:16）。
- 不碰 adapters.py／video_resume.py／preprod_budget.py；MIN_TOTAL_SEC=181 为本地常数
  （與 A4 preprod_budget 同值；不 import 該檔，避免跨分支依賴）。
"""
from __future__ import annotations

import json
import re
from typing import Any, Callable, Optional

MIN_TOTAL_SEC = 181
FORMATS: tuple[str, ...] = ("short_drama", "manga_drama", "animation", "mv",
                            "vertical_ad")
FORMAT_PRESETS: dict[str, dict[str, Any]] = {
    "short_drama": {"label": "短劇", "aspect_ratio": "16:9", "locked": False},
    "manga_drama": {"label": "漫劇", "aspect_ratio": "16:9", "locked": False},
    "animation": {"label": "動畫", "aspect_ratio": "16:9", "locked": False},
    "mv": {"label": "MV", "aspect_ratio": "16:9", "locked": False},
    "vertical_ad": {"label": "直式廣告", "aspect_ratio": "9:16", "locked": True},
}
VALID_ASPECTS: tuple[str, ...] = ("16:9", "9:16", "1:1", "4:3", "3:4", "21:9")
_TOP_LEVEL_KEYS = {"characters", "scenes", "shots", "title"}
_SHOT_KEYS = {"order", "duration_sec", "dialogue", "audio_requirement",
              "aspect_ratio"}
_CHARACTER_KEYS = {"name", "role", "voice_requirement"}
_SCENE_KEYS = {"name", "description"}

_ID_BAD_RE = re.compile(r"[\u00ad\u200b-\u200f\u2028\u2029\u202a-\u202e"
                        r"\u2060-\u206f\ufeff\ufff9-\ufffb]")


class IdeaToPreprodError(ValueError):
    """FP180-A5 fail-closed 違規；``code`` 為穩定拒絕碼。"""

    def __init__(self, code: str, message: str) -> None:
        self.code = code
        super().__init__(f"{code}: {message}")


def _require_text(value: Any, name: str) -> str:
    if not isinstance(value, str):
        raise IdeaToPreprodError("INVALID_FIELD", f"{name} 必為字串")
    if _ID_BAD_RE.search(value) or any(
            0x7f <= ord(ch) <= 0x9f or ord(ch) in (0x200b, 0x200e, 0x200f)
            or 0x202a <= ord(ch) <= 0x202e or 0x2060 <= ord(ch) <= 0x2064
            or ord(ch) == 0xfeff for ch in value):
        raise IdeaToPreprodError("INVALID_FIELD", f"{name} 含零寬／控制／双向字元")
    stripped = value.strip()
    if not stripped:
        raise IdeaToPreprodError("INVALID_FIELD", f"{name} 不可為空白")
    return stripped


def _strict_int(value: Any, name: str) -> int:
    if isinstance(value, bool) or not isinstance(value, int):
        raise IdeaToPreprodError("INVALID_INT", f"{name} 必為嚴格 int（拒 bool）")
    return value


def _optional_str(value: Any, name: str, *, default: str = "") -> str:
    if value is None:
        return default
    if not isinstance(value, str):
        raise IdeaToPreprodError("INVALID_FIELD", f"{name} 必為字串或 null")
    return value


def _validate_plan_payload(raw: Any, *, fmt: str,
                           preset: dict[str, Any]) -> dict[str, Any]:
    """LLM 输出之 JSON schema 严格验证（fail-closed；绝不静默修正）。"""
    if not isinstance(raw, dict):
        raise IdeaToPreprodError("LLM_INVALID_OUTPUT",
                                 f"LLM 输出必为 dict（实得 {type(raw).__name__}）")
    extra = set(raw) - _TOP_LEVEL_KEYS
    if extra:
        raise IdeaToPreprodError("SCHEMA_EXTRA_KEYS",
                                 f"多餘頂層欄位：{sorted(extra)}")
    for required in ("characters", "scenes", "shots"):
        if required not in raw:
            raise IdeaToPreprodError("SCHEMA_MISSING_KEY", f"缺少 {required}")

    characters_raw = raw["characters"]
    if not isinstance(characters_raw, list):
        raise IdeaToPreprodError("SCHEMA_TYPE", "characters 必為 list")
    characters: list[dict[str, Any]] = []
    for i, ch in enumerate(characters_raw):
        if not isinstance(ch, dict):
            raise IdeaToPreprodError("SCHEMA_TYPE", f"characters[{i}] 必為 object")
        c_extra = set(ch) - _CHARACTER_KEYS
        if c_extra:
            raise IdeaToPreprodError("SCHEMA_EXTRA_KEYS",
                                     f"characters[{i}] 多餘欄位：{sorted(c_extra)}")
        name = _require_text(ch.get("name"), f"characters[{i}].name")
        characters.append({
            "name": name,
            "role": _optional_str(ch.get("role"), f"characters[{i}].role"),
            "voice_requirement": _optional_str(
                ch.get("voice_requirement"), f"characters[{i}].voice_requirement"),
        })

    scenes_raw = raw["scenes"]
    if not isinstance(scenes_raw, list):
        raise IdeaToPreprodError("SCHEMA_TYPE", "scenes 必為 list")
    scenes: list[dict[str, Any]] = []
    for i, sc in enumerate(scenes_raw):
        if not isinstance(sc, dict):
            raise IdeaToPreprodError("SCHEMA_TYPE", f"scenes[{i}] 必為 object")
        s_extra = set(sc) - _SCENE_KEYS
        if s_extra:
            raise IdeaToPreprodError("SCHEMA_EXTRA_KEYS",
                                     f"scenes[{i}] 多餘欄位：{sorted(s_extra)}")
        scenes.append({
            "name": _require_text(sc.get("name"), f"scenes[{i}].name"),
            "description": _optional_str(sc.get("description"),
                                         f"scenes[{i}].description"),
        })

    shots_raw = raw["shots"]
    if not isinstance(shots_raw, list):
        raise IdeaToPreprodError("SCHEMA_TYPE", "shots 必為 list")
    shots: list[dict[str, Any]] = []
    seen_orders: set[int] = set()
    for i, sh in enumerate(shots_raw):
        if not isinstance(sh, dict):
            raise IdeaToPreprodError("SCHEMA_TYPE", f"shots[{i}] 必為 object")
        h_extra = set(sh) - _SHOT_KEYS
        if h_extra:
            raise IdeaToPreprodError("SCHEMA_EXTRA_KEYS",
                                     f"shots[{i}] 多餘欄位：{sorted(h_extra)}")
        order = _strict_int(sh.get("order"), f"shots[{i}].order")
        if order < 1:
            raise IdeaToPreprodError("INVALID_FIELD",
                                     f"shots[{i}].order 必 >= 1")
        if order in seen_orders:
            raise IdeaToPreprodError("DUPLICATE_SHOT_ORDER",
                                     f"shot order {order} 重複")
        seen_orders.add(order)
        duration = _strict_int(sh.get("duration_sec"), f"shots[{i}].duration_sec")
        if duration <= 0:
            raise IdeaToPreprodError("INVALID_FIELD",
                                     f"shots[{i}].duration_sec 必 > 0")
        aspect = sh.get("aspect_ratio")
        if aspect is not None:
            if not isinstance(aspect, str) or aspect not in VALID_ASPECTS:
                raise IdeaToPreprodError("INVALID_ASPECT",
                                         f"shots[{i}].aspect_ratio 非法：{aspect!r}")
            if preset["locked"] and aspect != preset["aspect_ratio"]:
                raise IdeaToPreprodError("ASPECT_LOCKED",
                                         f"{fmt} 锁定画幅 {preset['aspect_ratio']}")
        shots.append({
            "order": order,
            "duration_sec": duration,
            "dialogue": _optional_str(sh.get("dialogue"), f"shots[{i}].dialogue"),
            "audio_requirement": _optional_str(
                sh.get("audio_requirement"), f"shots[{i}].audio_requirement"),
            "aspect_ratio": aspect if aspect is not None else preset["aspect_ratio"],
        })
    shots.sort(key=lambda s: s["order"])

    title = _optional_str(raw.get("title"), "title", default="")
    return {
        "format": fmt,
        "format_label": preset["label"],
        "aspect_ratio": preset["aspect_ratio"],
        "title": title,
        "characters": characters,
        "scenes": scenes,
        "shots": shots,
    }


def plan_from_idea(*, idea: str, format: str,
                   target_total_sec: int = MIN_TOTAL_SEC,
                   llm: Callable[[dict[str, Any]], Any]) -> dict[str, Any]:
    """一句構想 → 結構化前製資料（角色／場次／分鏡）；fail-closed。

    回傳：``{"status": "ok"|"gap", ...}``。``gap`` 時含 ``gap_sec``（缺口秒數）
    ——**不靜默截斷、不寫入**；呼叫端僅在 ``ok`` 時呼叫
    ``write_plan_to_project``。
    """
    idea_text = _require_text(idea, "idea")
    if not isinstance(format, str) or format not in FORMATS:
        raise IdeaToPreprodError(
            "FORMAT_UNSUPPORTED",
            f"format {format!r} 必 ∈ {FORMATS}")
    target = _strict_int(target_total_sec, "target_total_sec")
    if target < MIN_TOTAL_SEC:
        raise IdeaToPreprodError(
            "TARGET_BELOW_MIN",
            f"target_total_sec 必 >= {MIN_TOTAL_SEC}（實得 {target}）")
    if not callable(llm):
        raise IdeaToPreprodError("LLM_REQUIRED", "llm 必為可呼叫物件（可注入介面）")
    preset = FORMAT_PRESETS[format]
    payload = {
        "idea": idea_text,
        "format": format,
        "target_total_sec": target,
        "aspect_ratio": preset["aspect_ratio"],
        "aspect_locked": preset["locked"],
        "expected_schema": {
            "title": "str（可空）",
            "characters": [{"name": "str（必填）", "role": "str?",
                            "voice_requirement": "str?"}],
            "scenes": [{"name": "str（必填）", "description": "str?"}],
            "shots": [{"order": "int>=1（唯一）", "duration_sec": "int>0",
                       "dialogue": "str?", "audio_requirement": "str?",
                       "aspect_ratio": f"str ∈ {VALID_ASPECTS}"}],
        },
    }
    raw = llm(payload)
    plan = _validate_plan_payload(raw, fmt=format, preset=preset)
    total = sum(s["duration_sec"] for s in plan["shots"])
    if total < target:
        return {
            "status": "gap",
            "gap_sec": target - total,
            "target_total_sec": target,
            "total_sec": total,
            "plan": plan,
        }
    return {
        "status": "ok",
        "total_sec": total,
        "target_total_sec": target,
        "plan": plan,
    }


def write_plan_to_project(project: Any, plan: dict[str, Any], *,
                          session: Any, episode_name: str = "第 1 集",
                          source: str = "") -> dict[str, Any]:
    """以**既有模型**寫入同一專案（不建重複模型）。

    - ``DramaScript``：episode_content=plan JSON（↔ MCP ``drama_update_script``）
    - ``DramaEpisode``：name=episode_name
    - ``DramaEpisodeFragment``：sort_order 连号、content=shot JSON、
      **duration_sec** 落档（↔ MCP ``production_create_shot.duration``，统一来源）
    - ``DramaAsset``：type=character（↔ MCP ``production_upsert_asset``）
    ``session`` 需具 ``add(obj)``（測試用 fake session，免 DB）。
    """
    from app.models_drama import (DramaAsset, DramaEpisode,
                                  DramaEpisodeFragment, DramaScript)

    if not isinstance(plan, dict) or "shots" not in plan or "format" not in plan:
        raise IdeaToPreprodError("INVALID_PLAN", "plan 必為已验证之规划 dict")
    shots = plan["shots"]
    if not shots:
        raise IdeaToPreprodError("INVALID_PLAN", "plan 无 shots，拒绝写入")

    script = DramaScript(
        name="構想前製規劃",
        source=source or None,
        summary={"format": plan.get("format"),
                 "aspect_ratio": plan.get("aspect_ratio"),
                 "title": plan.get("title", "")},
        episode_content=plan,
        params={"fp180_a5": True},
    )
    script.project = project
    session.add(script)

    episode = DramaEpisode(name=episode_name,
                           params={"fp180_a5": True},
                           project_id=project.id if project.id is not None else None)
    episode.project = project
    session.add(episode)

    fragments = []
    for i, shot in enumerate(shots):
        fragment = DramaEpisodeFragment(
            sort_order=i,
            content=json.dumps(shot, ensure_ascii=False, sort_keys=True),
            duration_sec=shot["duration_sec"],
            params={"dialogue": shot.get("dialogue", ""),
                    "audio_requirement": shot.get("audio_requirement", ""),
                    "aspect_ratio": shot.get("aspect_ratio")},
        )
        fragment.episode = episode
        session.add(fragment)
        fragments.append(fragment)

    assets = []
    for ch in plan.get("characters", []):
        asset = DramaAsset(
            type="character",
            asset_type="character",
            name=ch.get("name"),
            params={"role": ch.get("role", ""),
                    "voice_requirement": ch.get("voice_requirement", ""),
                    "fp180_a5": True},
        )
        asset.project = project
        session.add(asset)
        assets.append(asset)

    return {
        "script": script,
        "episode": episode,
        "fragments": fragments,
        "assets": assets,
        "total_sec": sum(s["duration_sec"] for s in shots),
    }


__all__ = ["IdeaToPreprodError", "plan_from_idea", "write_plan_to_project",
           "FORMATS", "FORMAT_PRESETS", "VALID_ASPECTS", "MIN_TOTAL_SEC"]