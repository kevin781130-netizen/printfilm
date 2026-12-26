"""KNIFE 01-B 舊資料 Adapter：三套舊 Shot → ShotContract（dict 形式）。

- production Shot（canvas JSON，``printfilm_studio/production_pipeline.py:449-541``）：**雙向**，往返完全相同。
- 舊 ``shots`` 表（``models.py:155-181``）：**唯讀**；ID 包成 ``legacy:shots:<id>``。
- ``drama_episode_fragments``（``models_drama.py:161-183``）：**唯讀**。

設計原則
- 不依賴 K01-A 的 pydantic 類別（輸出為符合 KNIFE_01_PLAN 33 欄命名的 plain dict），也不碰 DB、不 ALTER。
- 來源裡沒有 contract 對應欄位的值**一律保留在 ``extensions``**，不得默默丟棄。
  - production：``extensions.production`` 保存未映射欄位 + ``extensions.source_keys``，可無損還原。
  - 唯讀 Adapter：這類欄位標為 LOSSY（只存在 extensions、無 contract 型別欄位，且無法還原回來源表）；
    清單見 ``LEGACY_SHOT_LOSSY`` / ``FRAGMENT_LOSSY``，並寫入每筆結果的 ``extensions.lossy``。
- 轉換時型別被改寫但資訊仍在 contract 欄位內者，記在 ``*_COERCED``。
"""
from __future__ import annotations

import re
from copy import deepcopy
from datetime import datetime
from typing import Any, Iterable, Optional

CONTRACT_VERSION = "1.0"
DEFAULT_MODE_PRODUCTION = "motion_comic"
DEFAULT_MODE_LEGACY_SHOT = "social_short"   # 舊 shots 表＝短影音/科普管線
DEFAULT_MODE_FRAGMENT = "motion_comic"      # drama 分鏡 beat＝漫劇

_LEGACY_RE = re.compile(r"^legacy:([A-Za-z0-9_]+):([0-9]+)$")


class AdapterError(ValueError):
    pass


# ------------------------------------------------------------------ id helpers
def legacy_id(table: str, pk: int) -> str:
    """舊 int 主鍵包裝（格式與 K01-C ids.py 的 ``legacy:<table>:<id>`` 一致；整合時可改用 C 的實作）。"""
    if isinstance(pk, bool) or not isinstance(pk, int) or pk < 0:
        raise AdapterError(f"legacy pk must be a non-negative int, got {pk!r}")
    if not re.fullmatch(r"[A-Za-z0-9_]+", table):
        raise AdapterError(f"bad table name {table!r}")
    return f"legacy:{table}:{pk}"


def parse_legacy_id(value: str) -> tuple[str, int]:
    m = _LEGACY_RE.match(value or "")
    if not m:
        raise AdapterError(f"not a legacy id: {value!r}")
    return m.group(1), int(m.group(2))


# ------------------------------------------------------------------ small helpers
def _get(row: Any, name: str, default: Any = None) -> Any:
    if isinstance(row, dict):
        return row.get(name, default)
    return getattr(row, name, default)


def _iso(value: Any) -> Any:
    return value.isoformat() if isinstance(value, datetime) else value


def _require_int(value: Any, what: str) -> int:
    if isinstance(value, bool) or not isinstance(value, int):
        raise AdapterError(f"{what} must be int, got {value!r}")
    return value


# =================================================================== production
PRODUCTION_DIRECT = ("shot_id", "project_id", "revision")
PRODUCTION_MAPPED_KEYS = frozenset(
    {*PRODUCTION_DIRECT, "target_duration_sec", "camera", "approval_status", "execution_mode"}
)
_CONTRACT_HANDLED = frozenset(
    {"contract_version", "shot_id", "project_id", "director_mode", "revision", "duration",
     "camera", "approval_state", "generation_profile", "extensions"}
)
PRODUCTION_LOSSY: dict[str, str] = {}  # 雙向無損：無 LOSSY 欄位（測試鎖定）

DIRECTOR_CORE_KEY = "director_core"  # production shot 內存放 contract-only 欄位的區段（純加法，JSON 無 schema）

# KNIFE 01-E P1-1：ShotContract.model_dump(mode="json") 會補出 30 餘個 None/[] 預設欄位；
# contract_to_production 只能寫回「非預設值」，否則 B→A→B 往返會把空欄位灌進 director_core。
_CONTRACT_FIELD_DEFAULTS: Optional[dict[str, Any]] = None


def _contract_field_defaults() -> dict[str, Any]:
    """ShotContract 各欄位預設值（exclude_defaults 語意過濾的依據）。

    惰性載入 K01-A 的 ShotContract；import 失敗時回 {}（過濾失效、退回原行為，
    保持本模組不強依賴 pydantic 類別）。
    """
    global _CONTRACT_FIELD_DEFAULTS
    if _CONTRACT_FIELD_DEFAULTS is None:
        defaults: dict[str, Any] = {}
        try:
            from pydantic.fields import PydanticUndefined

            from app.director_core.contract import ShotContract

            for name, f in ShotContract.model_fields.items():
                if f.is_required():
                    continue
                if f.default is not PydanticUndefined:
                    defaults[name] = f.default
                elif f.default_factory is not None:
                    defaults[name] = f.default_factory()
        except Exception:
            defaults = {}
        _CONTRACT_FIELD_DEFAULTS = defaults
    return _CONTRACT_FIELD_DEFAULTS


def production_to_contract(shot: dict[str, Any], *, director_mode: Optional[str] = None) -> dict[str, Any]:
    """production shot dict → contract dict（純函式，不改輸入）。"""
    if not isinstance(shot, dict):
        raise AdapterError("production shot must be a dict")
    for key in ("shot_id", "project_id", "revision"):
        if key not in shot:
            raise AdapterError(f"production shot missing {key!r}")
    src = deepcopy(shot)
    extra_core: dict[str, Any] = src.pop(DIRECTOR_CORE_KEY, None) or {}

    out: dict[str, Any] = {
        "contract_version": CONTRACT_VERSION,
        "shot_id": src["shot_id"],
        "project_id": _require_int(src["project_id"], "project_id"),
        "revision": _require_int(src["revision"], "revision"),
    }
    if "target_duration_sec" in src:
        out["duration"] = src["target_duration_sec"]
    if "approval_status" in src:
        out["approval_state"] = src["approval_status"]
    gp: dict[str, Any] = {}
    if "execution_mode" in src:
        gp["execution_mode"] = src["execution_mode"]
    cam: dict[str, Any] = {}
    if "camera" in src:
        cam["legacy_label"] = src["camera"]

    core = deepcopy(extra_core)  # contract-only 欄位（先前由 contract_to_production 存入）
    gp.update(core.pop("generation_profile", None) or {})
    cam.update(core.pop("camera", None) or {})
    mode = core.pop("director_mode", None)
    version = core.pop("contract_version", None)
    for k, v in core.items():
        out[k] = v
    if gp:
        out["generation_profile"] = gp
    if cam:
        out["camera"] = cam
    if version:
        out["contract_version"] = version

    defaulted = mode is None and director_mode is None
    out["director_mode"] = mode or director_mode or DEFAULT_MODE_PRODUCTION

    out["extensions"] = {
        "source": "production_shot",
        "source_keys": sorted(src.keys()),
        "production": {k: v for k, v in src.items() if k not in PRODUCTION_MAPPED_KEYS},
        "director_mode_defaulted": defaulted,
        "lossy": [],
    }
    return out


def contract_to_production(contract: dict[str, Any]) -> dict[str, Any]:
    """contract dict → production shot dict。``production_to_contract`` 的反函式（往返完全相同）。

    KNIFE 01-E P1-1：輸入可能來自 ``ShotContract.model_validate(...).model_dump(mode="json")``，
    會補出預設欄位（None/[]/"" 等）。本函式採 exclude_defaults 語意：等於欄位預設值的
    contract 欄位不寫回 production（含 target_duration_sec/approval_status 的 None）。
    """
    if not isinstance(contract, dict):
        raise AdapterError("contract must be a dict")
    for key in ("shot_id", "project_id", "revision"):
        if key not in contract:
            raise AdapterError(f"contract missing {key!r}")
    c = deepcopy(contract)
    ext = c.get("extensions") or {}
    shot: dict[str, Any] = deepcopy(ext.get("production") or {})
    shot["shot_id"] = c["shot_id"]
    shot["project_id"] = _require_int(c["project_id"], "project_id")
    shot["revision"] = _require_int(c["revision"], "revision")
    if c.get("duration") is not None:
        shot["target_duration_sec"] = c["duration"]
    if c.get("approval_state") is not None:
        shot["approval_status"] = c["approval_state"]

    core: dict[str, Any] = {}
    gp = dict(c.get("generation_profile") or {})
    if "execution_mode" in gp:
        shot["execution_mode"] = gp.pop("execution_mode")
    if gp:
        core["generation_profile"] = gp
    cam = dict(c.get("camera") or {})
    if "legacy_label" in cam:
        shot["camera"] = cam.pop("legacy_label")
    if cam:
        core["camera"] = cam
    if not ext.get("director_mode_defaulted", False) and c.get("director_mode") is not None:
        core["director_mode"] = c["director_mode"]
    if c.get("contract_version") not in (None, CONTRACT_VERSION):
        core["contract_version"] = c["contract_version"]
    defaults = _contract_field_defaults()
    for k, v in c.items():
        if k not in _CONTRACT_HANDLED:
            if k in defaults and v == defaults[k]:
                continue  # P1-1：model_dump 補出的預設欄位不得寫回 director_core
            core[k] = v
    if core:
        shot[DIRECTOR_CORE_KEY] = core
    return shot


# =================================================================== legacy `shots`
# 依據：backend/app/models.py:155-181（class Shot）。
LEGACY_SHOT_COLUMNS = (
    "id", "project_id", "shot_no", "duration", "narration", "overlay_title", "overlay_subtitle",
    "img_prompt", "video_prompt", "segment_script", "camera", "bgm_mood", "image_url", "image_ark_url",
    "video_url", "last_frame_url", "audio_url", "video_skip_reason", "status", "version",
)
LEGACY_SHOT_MAPPED = {
    "id": "shot_id (legacy:shots:<id>)", "project_id": "project_id", "version": "revision",
    "duration": "duration", "camera": "camera.legacy_label", "narration": "dialogue",
    "image_url": "start_frame_ref", "last_frame_url": "end_frame_ref", "audio_url": "audio_refs[0]",
}
LEGACY_SHOT_COERCED = {
    "id": "int → 'legacy:shots:<id>' 字串（可由 parse_legacy_id 還原）",
    "version": "Shot.version（管線版本）→ revision（語意近似，非同一計數器）",
    "narration": "TTS 旁白 → dialogue（語意近似；原值亦保留於 extensions）",
    "camera": "String(64) 運鏡標籤 → camera 物件 {legacy_label}",
    "audio_url": "單一 URL → audio_refs 單元素 list",
}
LEGACY_SHOT_LOSSY = {
    "shot_no": "鏡頭序號；contract 無 order 欄",
    "overlay_title": "圖文頂部大標題；contract 無對應",
    "overlay_subtitle": "圖文副標題；contract 無對應",
    "img_prompt": "圖片提示詞；contract 無 prompt 欄（需 A 補欄位）",
    "video_prompt": "影片提示詞；contract 無 prompt 欄（需 A 補欄位）",
    "segment_script": "Manju 風格分段腳本；contract 無對應",
    "bgm_mood": "BGM 情緒標籤；contract 無對應",
    "image_ark_url": "Ark 影像備援 URL；與 image_url 同屬起始幀，只取 image_url",
    "video_url": "成品影片 URL；contract 無輸出欄",
    "video_skip_reason": "跳過影片原因（privacy）；contract 無對應",
    "status": "管線狀態（pending/image_ready…）；與 approval_state 語意不同，不映射",
}


def legacy_shot_to_contract(row: Any, *, director_mode: str = DEFAULT_MODE_LEGACY_SHOT) -> dict[str, Any]:
    """舊 ``shots`` 列（ORM 物件或 dict）→ contract dict。唯讀，不改輸入。"""
    pk = _get(row, "id")
    pid = _get(row, "project_id")
    if pk is None or pid is None:
        raise AdapterError("legacy shot needs id and project_id")
    out: dict[str, Any] = {
        "contract_version": CONTRACT_VERSION,
        "shot_id": legacy_id("shots", _require_int(pk, "id")),
        "project_id": _require_int(pid, "project_id"),
        "director_mode": director_mode,
        "revision": _require_int(_get(row, "version", 1) or 1, "version"),
    }
    if _get(row, "duration") is not None:
        out["duration"] = float(_get(row, "duration"))
    if _get(row, "camera") is not None:
        out["camera"] = {"legacy_label": _get(row, "camera")}
    if _get(row, "narration"):
        out["dialogue"] = _get(row, "narration")
    if _get(row, "image_url"):
        out["start_frame_ref"] = _get(row, "image_url")
    if _get(row, "last_frame_url"):
        out["end_frame_ref"] = _get(row, "last_frame_url")
    if _get(row, "audio_url"):
        out["audio_refs"] = [_get(row, "audio_url")]

    lossy_present = [f for f in LEGACY_SHOT_LOSSY if _get(row, f) is not None]
    out["extensions"] = {
        "source": "legacy_shots",
        "narration": _get(row, "narration"),
        "legacy_shot": {f: deepcopy(_get(row, f)) for f in lossy_present},
        "lossy": lossy_present,
    }
    return out


# =================================================================== drama fragment
# 依據：backend/app/models_drama.py:161-183（DramaEpisodeFragment）、:186-200（DramaFragmentAssetRef）。
FRAGMENT_COLUMNS = (
    "id", "episode_id", "sort_order", "content", "cover", "video", "duration_sec", "params",
    "created_at", "updated_at",
)
FRAGMENT_MAPPED = {
    "id": "shot_id (legacy:drama_episode_fragments:<id>)", "episode_id": "episode_id",
    "duration_sec": "duration", "asset_references": "character_refs / prop_refs / scene_ref",
}
FRAGMENT_COERCED = {
    "id": "int → 'legacy:drama_episode_fragments:<id>'（可還原）",
    "duration_sec": "int|None → float duration（None 時不輸出該欄）",
    "asset_references": "asset_id → 'legacy:drama_assets:<id>'；依 asset type 分流；同類多個 scene 只取第一個為 scene_ref，其餘進 extensions",
}
FRAGMENT_LOSSY = {
    "sort_order": "排序；contract 無 order 欄",
    "content": "分鏡 beat 文字；contract 無 description/prompt 欄（需 A 補欄位）",
    "cover": "封面圖 URL；語意是否等於 start_frame_ref 未確認，不映射",
    "video": "成品影片 URL；contract 無輸出欄",
    "params": "任意 JSON 參數；鍵集合未定義，無法映射",
    "created_at": "datetime；contract 無時間戳欄，僅存 ISO 字串",
    "updated_at": "datetime；contract 無時間戳欄，僅存 ISO 字串",
}
_ASSET_BUCKET = {"character": "character_refs", "prop": "prop_refs", "scene": "scene_ref"}


def fragment_to_contract(
    row: Any,
    *,
    project_id: int,
    asset_ids: Optional[Iterable[int]] = None,
    asset_types: Optional[dict[int, str]] = None,
    director_mode: str = DEFAULT_MODE_FRAGMENT,
) -> dict[str, Any]:
    """``drama_episode_fragments`` 列 → contract dict。唯讀。

    - ``project_id``：fragment 只有 episode_id，project 需由呼叫端（drama_episodes.project_id）提供。
    - ``asset_ids``：省略時讀 ``row.asset_references[*].asset_id``（呼叫端須已 eager-load，否則請明確傳入）。
    - ``asset_types``：asset_id → 'character'|'prop'|'scene'|…（DramaAsset.type）；不在表內者列入
      ``extensions.unclassified_asset_ids``，不猜類型。
    - fragment 無版本欄：revision 合成為 0（``extensions.revision_synthesized=True``）。
    """
    pk = _get(row, "id")
    if pk is None:
        raise AdapterError("fragment needs id")
    out: dict[str, Any] = {
        "contract_version": CONTRACT_VERSION,
        "shot_id": legacy_id("drama_episode_fragments", _require_int(pk, "id")),
        "project_id": _require_int(project_id, "project_id"),
        "director_mode": director_mode,
        "revision": 0,
    }
    if _get(row, "episode_id") is not None:
        out["episode_id"] = _require_int(_get(row, "episode_id"), "episode_id")
    if _get(row, "duration_sec") is not None:
        out["duration"] = float(_get(row, "duration_sec"))

    if asset_ids is None:
        asset_ids = [_get(r, "asset_id") for r in (_get(row, "asset_references") or [])]
    types = asset_types or {}
    buckets: dict[str, list[str]] = {"character_refs": [], "prop_refs": [], "scene_ref": []}
    unclassified: list[int] = []
    for aid in asset_ids:
        bucket = _ASSET_BUCKET.get(types.get(aid, ""))
        if bucket is None:
            unclassified.append(aid)
        else:
            buckets[bucket].append(legacy_id("drama_assets", aid))
    if buckets["character_refs"]:
        out["character_refs"] = buckets["character_refs"]
    if buckets["prop_refs"]:
        out["prop_refs"] = buckets["prop_refs"]
    extra_scenes: list[str] = []
    if buckets["scene_ref"]:
        out["scene_ref"] = buckets["scene_ref"][0]
        extra_scenes = buckets["scene_ref"][1:]

    lossy_present = [f for f in FRAGMENT_LOSSY if _get(row, f) is not None]
    out["extensions"] = {
        "source": "drama_episode_fragment",
        "revision_synthesized": True,
        "drama_fragment": {f: _iso(deepcopy(_get(row, f))) for f in lossy_present},
        "unclassified_asset_ids": unclassified,
        "extra_scene_refs": extra_scenes,
        "lossy": lossy_present,
    }
    return out
