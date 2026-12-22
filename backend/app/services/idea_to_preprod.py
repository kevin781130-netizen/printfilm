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
- FP180-A5-FIX1（與 A4 整合）：
  - **單一來源**：MIN_TOTAL_SEC 改自 A4 ``app.services.preprod_budget`` import
    （刪除本地常數重定義；門檻 181 不變）。
  - **F1 輸入／輸出上限**：MAX_SHOTS／MAX_SHOT_DURATION_SEC／MAX_SCENES／
    MAX_CHARACTERS／MAX_STRING_LEN／MAX_JSON_DEPTH 常數上限，超限
    ``LIMIT_EXCEEDED`` fail-closed。
  - **F2 寫入重驗**：write_plan_to_project 寫入前以 A4
    ``check_preprod_total_length`` 重驗總長（<181 → PLAN_NOT_READY）、
    格式白名單／畫幅鎖重驗、shots order 重複拒（不靜默重編）、gap plan 拒寫。
  - **F4 冪等**：同 project 已有前製規劃 → PREPROD_PLAN_ALREADY_EXISTS
    （明確回已存在、不安全覆寫——覆寫須級聯刪 script/episode/fragment，風險高）。
  - **F5**：真實 DB session 寫入時 project.id 為 None → PLAN_REQUIRES_PERSISTED_PROJECT
    （fail-closed；fake session 之 CPU 測試不經 DB，不受影響）。
"""
from __future__ import annotations

import json
import re
from typing import Any, Callable, Optional

from app.services.preprod_budget import (MIN_TOTAL_SHOT_LENGTH_SEC,
                                         check_preprod_total_length)

# 單一來源：與 A4 preprod_budget 同值（保留舊名做別名，既有測試/呼叫端不破壞）
MIN_TOTAL_SEC = MIN_TOTAL_SHOT_LENGTH_SEC

# F1 明確常數上限（超限一律 LIMIT_EXCEEDED fail-closed）
MAX_SHOTS = 500
MAX_SHOT_DURATION_SEC = 3600
MAX_SCENES = 500
MAX_CHARACTERS = 200
MAX_STRING_LEN = 100_000
MAX_JSON_DEPTH = 6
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
    if len(value) > MAX_STRING_LEN:
        raise IdeaToPreprodError("LIMIT_EXCEEDED",
                                 f"{name} 長度 {len(value)} 超過上限 {MAX_STRING_LEN}")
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
    if len(value) > MAX_STRING_LEN:
        raise IdeaToPreprodError("LIMIT_EXCEEDED",
                                 f"{name} 長度 {len(value)} 超過上限 {MAX_STRING_LEN}")
    return value


def _check_json_depth(raw: Any, *, name: str = "payload",
                      _depth: int = 0) -> None:
    """F1：巢狀深度上限（遞迴；MAX_JSON_DEPTH 超限 fail-closed）。"""
    if _depth > MAX_JSON_DEPTH:
        raise IdeaToPreprodError("LIMIT_EXCEEDED",
                                 f"{name} 巢狀深度超過上限 {MAX_JSON_DEPTH}")
    if isinstance(raw, dict):
        for key, value in raw.items():
            _check_json_depth(value, name=f"{name}.{key}", _depth=_depth + 1)
    elif isinstance(raw, (list, tuple)):
        for index, value in enumerate(raw):
            _check_json_depth(value, name=f"{name}[{index}]", _depth=_depth + 1)


def _validate_plan_payload(raw: Any, *, fmt: str,
                           preset: dict[str, Any]) -> dict[str, Any]:
    """LLM 输出之 JSON schema 严格验证（fail-closed；绝不静默修正）。"""
    if not isinstance(raw, dict):
        raise IdeaToPreprodError("LLM_INVALID_OUTPUT",
                                 f"LLM 输出必为 dict（实得 {type(raw).__name__}）")
    _check_json_depth(raw, name="plan")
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
    if len(characters_raw) > MAX_CHARACTERS:
        raise IdeaToPreprodError("LIMIT_EXCEEDED",
                                 f"characters {len(characters_raw)} 超過上限 {MAX_CHARACTERS}")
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
    if len(scenes_raw) > MAX_SCENES:
        raise IdeaToPreprodError("LIMIT_EXCEEDED",
                                 f"scenes {len(scenes_raw)} 超過上限 {MAX_SCENES}")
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
    if len(shots_raw) > MAX_SHOTS:
        raise IdeaToPreprodError("LIMIT_EXCEEDED",
                                 f"shots {len(shots_raw)} 超過上限 {MAX_SHOTS}")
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
        if duration > MAX_SHOT_DURATION_SEC:
            raise IdeaToPreprodError("LIMIT_EXCEEDED",
                                     f"shots[{i}].duration_sec {duration} 超過單鏡上限 {MAX_SHOT_DURATION_SEC}")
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

    # F5：真實 DB session 寫入時，project 必為已持久化（DramaEpisode.project_id NOT NULL；
    # fake session 之 CPU 測試不經 DB，不受影響）。
    if callable(getattr(session, "execute", None)) and getattr(project, "id", None) is None:
        raise IdeaToPreprodError("PLAN_REQUIRES_PERSISTED_PROJECT",
                                 "project 必為已持久化（id 不可為 None）再寫入規劃")

    # F4 冪等：同 project 已有前製規劃 → 明確回已存在（fail-closed，不安全覆寫：
    # 覆寫需級聯刪 script/episode/fragment 與既有生成資料，風險高）。
    if callable(getattr(session, "execute", None)):
        from sqlalchemy import select
        row = session.execute(select(DramaScript).where(DramaScript.project_id == project.id))
        if row.scalar_one_or_none() is not None:
            raise IdeaToPreprodError("PREPROD_PLAN_ALREADY_EXISTS",
                                     f"project {project.id} 已有前製規劃；不覆寫，如需重寫請先刪除既有規劃")
    else:
        for pending in getattr(session, "added", []) or []:
            if isinstance(pending, DramaScript) and getattr(pending, "project", None) is project:
                raise IdeaToPreprodError("PREPROD_PLAN_ALREADY_EXISTS",
                                         "同專案第二次寫入：已有前製規劃（明確回已存在，不覆寫）")

    # F2 寫入前重驗（單一來源＝A4 preprod_budget；呼叫端忽略 status 也不得寫入缺口計畫）。
    _check_json_depth(plan, name="plan")
    fmt = plan.get("format")
    if not isinstance(fmt, str) or fmt not in FORMATS:
        raise IdeaToPreprodError("INVALID_PLAN", f"plan.format {fmt!r} 非白名單：{FORMATS}")
    preset = FORMAT_PRESETS[fmt]
    if plan.get("aspect_ratio") != preset["aspect_ratio"]:
        raise IdeaToPreprodError("INVALID_PLAN",
                                 f"plan.aspect_ratio {plan.get('aspect_ratio')!r} 與格式 {fmt} 鎖定畫幅 {preset['aspect_ratio']} 不符")
    seen_orders: set[int] = set()
    for i, shot in enumerate(shots):
        if not isinstance(shot, dict) or "duration_sec" not in shot:
            raise IdeaToPreprodError("INVALID_PLAN", f"shots[{i}] 必為含 duration_sec 之 dict")
        duration = shot["duration_sec"]
        if isinstance(duration, bool) or not isinstance(duration, int) or duration <= 0:
            raise IdeaToPreprodError("INVALID_PLAN", f"shots[{i}].duration_sec 必為 >0 之 int")
        if duration > MAX_SHOT_DURATION_SEC:
            raise IdeaToPreprodError("LIMIT_EXCEEDED", f"shots[{i}].duration_sec {duration} 超過單鏡上限 {MAX_SHOT_DURATION_SEC}")
        order = shot.get("order")
        if isinstance(order, bool) or not isinstance(order, int) or order < 1:
            raise IdeaToPreprodError("INVALID_PLAN", f"shots[{i}].order 必為 >=1 之 int")
        if order in seen_orders:
            raise IdeaToPreprodError("DUPLICATE_SHOT_ORDER", f"shots[{i}].order {order} 重複（不得靜默重編）")
        seen_orders.add(order)
        aspect = shot.get("aspect_ratio")
        if aspect is not None and aspect != preset["aspect_ratio"] and preset["locked"]:
            raise IdeaToPreprodError("ASPECT_LOCKED",
                                     f"shots[{i}].aspect_ratio {aspect!r} 違反 {fmt} 鎖定畫幅 {preset['aspect_ratio']}")
    if not check_preprod_total_length(shots):
        total_sec = sum(s["duration_sec"] for s in shots)
        raise IdeaToPreprodError("PLAN_NOT_READY",
                                 f"成片總鏡長 {total_sec} 秒 < 門檻 {MIN_TOTAL_SEC} 秒，尚缺 {MIN_TOTAL_SEC - total_sec} 秒；補足後再寫入")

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
            # F3：asset_type 是媒體種類（DramaAssetCreate 預設 "image"（schemas_drama:213-220）、
            # seed.py:526-533 角色資產同為 asset_type="image"）；type 才是角色標記。
            asset_type="image",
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