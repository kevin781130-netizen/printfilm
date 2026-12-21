"""K08-B｜Scene 連戲規則：同場景連續鏡頭間「未聲明突變」檢查（純 stdlib、無 I/O、無 GPU）。

切片 FILMPRINT-K08-B-SCENE-STORY-RULES（base 重錨 `617729c8e9795558485d9a4feafa800e17192e4c`）。
**不重做 K05 攝影規則**（180°軸線／正反打／視線檢查属 `director_core/cinematography_rules.py`，
本模組僅消費其「鏡頭對」語彙概念，檢查範疇完全不同：場景狀態連續性）。

檢查欄位（六類未聲明突變）：location／time_of_day／weather／lighting／props_present／
spatial_relation。合法跳轉：相鄰鏡对中「後鏡」带 `time_skip=True` 或 `scene_transition=True`
→ 跳過該對（不誤報）。

輸入契約（scene dict）：
    {"scene_id": 非空字串, "episode_id": 選填,
     "shots": [{"shot_id": 非空字串, "time_skip": bool, "scene_transition": bool,
                "state": {欄位: 值}}, ...]  （list 順序＝敘事順序）}

輸出：warning dict list——`rule_id`（`scene_*_mutation`）、`layer="scene"`、`severity`、
`confidence`（**1.0＝事實確定性（突變確實發生），非模型分數，≠生成品質**）、`evidence`
（含前後鏡 shot_id／值／差異）、`shot_ids`（前後鏡二元組）、`scene_id`。
fail-closed：scene_id／shot_id 空、shots 非 list → ValueError（不靜默放行）。
"""
from __future__ import annotations

import json
from typing import Any, Dict, List, Mapping, Optional, Sequence, Tuple

SCENE_MUTATION_FIELDS: Tuple[str, ...] = (
    "location", "time_of_day", "weather", "lighting", "props_present", "spatial_relation",
)
FIELD_SEVERITY: Dict[str, str] = {
    "location": "P0", "time_of_day": "P0",
    "weather": "P1", "props_present": "P1", "spatial_relation": "P1",
    "lighting": "P2",
}
_CONFIDENCE_DETERMINISTIC = 1.0   #  Deterministic rule: fact certainty, not a model score


def _require_id(value: Any, name: str) -> str:
    s = str(value or "").strip()
    if not s:
        raise ValueError(f"{name} 必須是非空字串")
    return s


def _normalize(field: str, value: Any) -> Any:
    """確定性正規化：None＝未聲明；props_present 之 list/set/tuple → frozenset[str]；
    dict → canonical JSON；其餘 → str。同內容同正規化值（順序／空白不影響）。"""
    if value is None:
        return None
    if field == "props_present":
        if isinstance(value, Mapping):
            return json.dumps(value, sort_keys=True, ensure_ascii=False, separators=(",", ":"))
        if isinstance(value, (list, set, frozenset, tuple)):
            return frozenset(str(v) for v in value)
        return str(value)
    if isinstance(value, Mapping):
        return json.dumps(value, sort_keys=True, ensure_ascii=False, separators=(",", ":"))
    return str(value)


def _describe_change(field: str, prev: Any, cur: Any) -> Dict[str, Any]:
    if field == "props_present" and isinstance(prev, frozenset) and isinstance(cur, frozenset):
        return {"added": sorted(cur - prev), "removed": sorted(prev - cur)}
    return {"from": prev, "to": cur}


def check_scene_continuity(scene: Mapping[str, Any]) -> List[Dict[str, Any]]:
    """回傳同場景連續鏡頭未聲明突變之 warning dict list（順序＝敘事順序）。"""
    scene_id = _require_id(scene.get("scene_id"), "scene_id")
    episode_id = str(scene.get("episode_id") or "")
    shots = scene.get("shots")
    if not isinstance(shots, (list, tuple)):
        raise ValueError("shots 必須是 list/tuple")
    normalized_shots: List[Dict[str, Any]] = []
    for i, shot in enumerate(shots):
        if not isinstance(shot, Mapping):
            raise ValueError(f"shots[{i}] 必須是 mapping")
        # K08-C F1：time_skip／scene_transition 若存在必為 bool——非 bool（"false"／1／None）
        # 一律 fail-closed，絕不靜默 bool() 放行（bool("false") 為 truthy→会誤跳檢查）。
        for flag_name in ("time_skip", "scene_transition"):
            if flag_name in shot and not isinstance(shot[flag_name], bool):
                raise ValueError(f"shots[{i}].{flag_name} 必須是 bool（得到 {shot[flag_name]!r}）；fail-closed")
        normalized_shots.append({
            "shot_id": _require_id(shot.get("shot_id"), f"shots[{i}].shot_id"),
            "time_skip": bool(shot.get("time_skip")),
            "scene_transition": bool(shot.get("scene_transition")),
            "state": dict(shot.get("state") or {}),
        })
    warnings: List[Dict[str, Any]] = []
    for prev, cur in zip(normalized_shots, normalized_shots[1:]):
        # 合法跳轉：後鏡显式 time_skip／scene_transition → 不誤報。
        if cur["time_skip"] or cur["scene_transition"]:
            continue
        for field in SCENE_MUTATION_FIELDS:
            pv = _normalize(field, prev["state"].get(field))
            cv = _normalize(field, cur["state"].get(field))
            if pv == cv:
                continue
            evidence = {
                "field": field,
                "previous_shot_id": prev["shot_id"],
                "previous_value": sorted(pv) if isinstance(pv, frozenset) else pv,
                "current_shot_id": cur["shot_id"],
                "current_value": sorted(cv) if isinstance(cv, frozenset) else cv,
                "change": _describe_change(field, pv, cv),
            }
            warnings.append({
                "rule_id": f"scene_{field}_mutation",
                "layer": "scene",
                "severity": FIELD_SEVERITY[field],
                "confidence": _CONFIDENCE_DETERMINISTIC,
                "evidence": evidence,
                "shot_ids": (prev["shot_id"], cur["shot_id"]),
                "scene_id": scene_id,
                "episode_id": episode_id,
            })
    return warnings


__all__ = ["SCENE_MUTATION_FIELDS", "FIELD_SEVERITY", "check_scene_continuity"]