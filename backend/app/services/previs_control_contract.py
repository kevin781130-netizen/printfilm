"""FP180-A8｜白模預演 → 動態模型控制輸入之 CPU 合約（純 stdlib 薄模組）。

藍圖依據（FILMPRINT_LOCAL_DIRECTOR_BLUEPRINT.md）：
- L14-15：Blender 由外部工作步驟做白模，輸出角色與鏡頭軌跡／關鍵幀、FPS。
- L23：動畫以首尾幀和鏡頭銜接驗收。
- L27：三人同框＝各角色身份錨點＋場景一張＋白模／前鏡尾巴＋音軌。
- L32：可移植項「previs 相機／走位 manifest」。

設計要點（沿用既有，不重造）：
- 相機軌跡重用 ``scene3d_stage.CameraSpec/MultiCamRig/export_previs_camera_dict``。
- 角色身份錨點綁定 ``character_turnaround_service`` 之 turnaround 資產 id（三視圖槽）。
- 首尾幀連戲語意沿用 ``kepu_continuity``（後鏡首幀＝前鏡尾幀）與 H3 tail_first。
- Blender 僅對接外部白模預演資產（scene3d_exchange manifest，sha256 pin）；
  **不渲染**；缺 Blender／manifest 時誠實標 ``blender_unavailable``，不失敗。
- 缺控制輸入（pose/depth/mask/首尾幀/角色參考/區域）→ fail-closed，逐一回報
  鏡號與時間碼（start_sec–end_sec）。
"""
from __future__ import annotations

from typing import Any, Iterable

MAX_CHARACTERS_PER_SHOT = 3
CONTROL_INPUT_KEYS = ("pose", "depth", "mask")


class PrevisControlError(ValueError):
    """FP180-A8 fail-closed 違規；``code`` 為穩定拒絕碼，``details`` 帶鏡號＋時間碼。"""

    def __init__(self, code: str, message: str, *, details: Any = None) -> None:
        self.code = code
        self.details = details
        super().__init__(f"{code}: {message}")


def _shot_field(shot: Any, key: str) -> Any:
    """相容既有真實物件（kepu_continuity 之 getattr 慣例）與 dict。"""
    if isinstance(shot, dict):
        return shot.get(key)
    return getattr(shot, key, None)


def _shot_id(shot: Any, index: int) -> str:
    value = _shot_field(shot, "shot_id") or _shot_field(shot, "shot_no")
    return str(value) if value is not None else f"shot_{index + 1}"


def _timecode(start: float, end: float) -> str:
    return f"{start:.2f}s-{end:.2f}s"


def _validate_region(region: Any, where: str, violations: list[dict[str, Any]]) -> dict[str, float] | None:
    if not isinstance(region, dict):
        violations.append({"where": where, "reason": "region 缺失或非 dict"})
        return None
    try:
        x, y, w, h = (float(region["x"]), float(region["y"]),
                      float(region["w"]), float(region["h"]))
    except (KeyError, TypeError, ValueError):
        violations.append({"where": where, "reason": "region 需含 x/y/w/h 數值"})
        return None
    if not all(0.0 <= v <= 1.0 for v in (x, y, w, h)) or w <= 0 or h <= 0:
        violations.append({"where": where, "reason": "region 須為 0..1 正規化且 w/h>0"})
        return None
    return {"x": x, "y": y, "w": w, "h": h}


def build_dynamic_model_control_plan(
    shots: Iterable[Any], *,
    cameras: Any = None,
    fps: float = 24.0,
) -> dict[str, Any]:
    """逐鏡組出動態模型控制輸入合約；缺輸入 fail-closed（列鏡號＋時間碼）。

    ``shots``：既有預演資料（dict 或含屬性物件），每鏡至少
    duration_sec／characters[{name, ref_asset_id, region}]／control{pose,depth,mask}／
    first_frame／last_frame。
    ``cameras``：既有 ``scene3d_stage.MultiCamRig``（相機軌跡來源）或 None
    （None＝相機軌跡缺失，一併 fail-closed）。
    """
    from app.services.scene3d_stage import export_previs_camera_dict

    if not isinstance(shots, (list, tuple)) or not shots:
        raise PrevisControlError("PREVIS_INVALID", "shots 必為非空序列")
    if not isinstance(fps, (int, float)) or isinstance(fps, bool) or fps <= 0:
        raise PrevisControlError("PREVIS_INVALID", "fps 必為 >0 數值")

    violations: list[dict[str, Any]] = []
    plan_shots: list[dict[str, Any]] = []
    cursor = 0.0
    for index, shot in enumerate(shots):
        shot_id = _shot_id(shot, index)
        duration = _shot_field(shot, "duration_sec")
        if isinstance(duration, bool) or not isinstance(duration, (int, float)) or duration <= 0:
            violations.append({"shot_id": shot_id, "timecode": _timecode(cursor, cursor),
                               "reason": "duration_sec 缺失或非法"})
            continue
        start, end = cursor, cursor + float(duration)
        timecode = _timecode(start, end)

        raw_chars = _shot_field(shot, "characters")
        if not isinstance(raw_chars, list) or not (1 <= len(raw_chars) <= MAX_CHARACTERS_PER_SHOT):
            violations.append({"shot_id": shot_id, "timecode": timecode,
                               "reason": f"characters 須 1–{MAX_CHARACTERS_PER_SHOT} 人（實得 {len(raw_chars) if isinstance(raw_chars, list) else '非 list'}）"})
            chars_out = []
        else:
            chars_out = []
            for ci, ch in enumerate(raw_chars):
                name = _shot_field(ch, "name") if not isinstance(ch, dict) else ch.get("name")
                ref = _shot_field(ch, "ref_asset_id") if not isinstance(ch, dict) else ch.get("ref_asset_id")
                region_raw = _shot_field(ch, "region") if not isinstance(ch, dict) else ch.get("region")
                if not isinstance(name, str) or not name.strip():
                    violations.append({"shot_id": shot_id, "timecode": timecode,
                                       "reason": f"characters[{ci}].name 缺失"})
                    continue
                if not isinstance(ref, str) or not ref.strip():
                    violations.append({"shot_id": shot_id, "timecode": timecode,
                                       "reason": f"characters[{ci}]（{name}）未綁定 ref_asset_id（三視圖身份錨點）"})
                    continue
                region = _validate_region(region_raw, f"{shot_id}.characters[{ci}]（{name}）", violations)
                chars_out.append({
                    "name": name.strip(),
                    "ref_asset_id": ref.strip(),
                    "region": region,
                    "occlusion_tracking": "placeholder",  # 遮擋追蹤佔位（契約欄位先立，實作待後續工單）
                })

        control_raw = _shot_field(shot, "control") or {}
        control: dict[str, Any] = {}
        for key in CONTROL_INPUT_KEYS:
            value = control_raw.get(key) if isinstance(control_raw, dict) else None
            if value in (None, "", [], {}):
                violations.append({"shot_id": shot_id, "timecode": timecode,
                                   "reason": f"控制輸入 {key} 缺失"})
            else:
                control[key] = value

        first_frame = _shot_field(shot, "first_frame")
        last_frame = _shot_field(shot, "last_frame")
        for label, value in (("first_frame", first_frame), ("last_frame", last_frame)):
            if not isinstance(value, str) or not value.strip():
                violations.append({"shot_id": shot_id, "timecode": timecode,
                                   "reason": f"{label} 缺失（首尾幀連戲依據）"})

        camera_id = _shot_field(shot, "camera_id")
        trajectory: Any = None
        if cameras is not None and hasattr(cameras, "export_previs_camera_dict"):
            try:
                trajectory = {"camera_id": camera_id or cameras.active_camera_id,
                              **export_previs_camera_dict(cameras, camera_id)}
            except Exception as exc:  # noqa: BLE001 - 機位缺失轉為控制輸入違規
                violations.append({"shot_id": shot_id, "timecode": timecode,
                                   "reason": f"相機軌跡缺失：{exc}"})
        elif cameras is None:
            violations.append({"shot_id": shot_id, "timecode": timecode,
                               "reason": "相機軌跡缺失（未提供 MultiCamRig）"})

        plan_shots.append({
            "shot_id": shot_id,
            "index": index,
            "start_sec": round(start, 3),
            "end_sec": round(end, 3),
            "fps": float(fps),
            "characters": chars_out,
            "camera_trajectory": trajectory,
            "control": control,
            "first_frame": first_frame,
            "last_frame": last_frame,
        })
        cursor = end

    if violations:
        raise PrevisControlError("CONTROL_MISSING", "控制輸入缺失（fail-closed）",
                                 details={"violations": violations})
    return {"fps": float(fps), "total_sec": round(cursor, 3), "shots": plan_shots,
            "previs_assets": {"blender_unavailable": True}}


def validate_first_last_frame_continuity(plan: dict[str, Any]) -> None:
    """首尾幀連戲：上一鏡 last_frame ＝ 下一鏡 first_frame（fail-closed）。"""
    if not isinstance(plan, dict) or not isinstance(plan.get("shots"), list) or not plan["shots"]:
        raise PrevisControlError("PREVIS_INVALID", "plan 必為含 shots 之合約 dict")
    breaks: list[dict[str, Any]] = []
    prev = None
    for shot in plan["shots"]:
        if prev is not None:
            if shot.get("first_frame") != prev.get("last_frame"):
                breaks.append({
                    "prev_shot": prev["shot_id"], "next_shot": shot["shot_id"],
                    "timecode": f"{prev['end_sec']:.2f}s",
                    "reason": f"上一鏡尾幀 {prev.get('last_frame')!r} ≠ 下一鏡首幀 {shot.get('first_frame')!r}",
                })
        prev = shot
    if breaks:
        raise PrevisControlError("CONTINUITY_BREAK", "首尾幀連戲斷鏈（fail-closed）",
                                 details={"breaks": breaks})


def missing_control_inputs(plan: dict[str, Any]) -> list[str]:
    """列出缺漏之控制輸入（鏡號＋欄位）；供呼叫端於 fail-closed 前自檢。"""
    missing: list[str] = []
    if not isinstance(plan, dict) or not isinstance(plan.get("shots"), list):
        return ["plan 非 合約 dict"]
    for shot in plan["shots"]:
        shot_id = shot.get("shot_id")
        timecode = _timecode(float(shot.get("start_sec", 0.0)), float(shot.get("end_sec", 0.0)))
        for key in CONTROL_INPUT_KEYS:
            if not shot.get("control", {}).get(key):
                missing.append(f"{shot_id}@{timecode}:{key}")
        for label in ("first_frame", "last_frame"):
            if not shot.get(label):
                missing.append(f"{shot_id}@{timecode}:{label}")
        if not shot.get("camera_trajectory"):
            missing.append(f"{shot_id}@{timecode}:camera_trajectory")
    return missing


def attach_previs_assets(plan: dict[str, Any], manifest: Any = None) -> dict[str, Any]:
    """對接既有白模預演資產（scene3d_exchange manifest；sha256 pin）。

    ``manifest`` 為 None 或 Blender 未提供時：誠實標 ``blender_unavailable``，
    **不 render、不失敗**。提供時以既有 ``verify_blender_exchange_manifest`` 驗證，
    驗證失敗 fail-closed。
    """
    if not isinstance(plan, dict):
        raise PrevisControlError("PREVIS_INVALID", "plan 必為 dict")
    if manifest is None:
        plan["previs_assets"] = {"blender_unavailable": True}
        return plan
    from app.services.scene3d_exchange import verify_blender_exchange_manifest
    if not verify_blender_exchange_manifest(manifest):
        raise PrevisControlError("PREVIS_ASSET_INVALID", "白模預演資產 manifest 驗證失敗")
    plan["previs_assets"] = {"manifest_verified": True}
    return plan


__all__ = ["PrevisControlError", "MAX_CHARACTERS_PER_SHOT", "CONTROL_INPUT_KEYS",
           "build_dynamic_model_control_plan", "validate_first_last_frame_continuity",
           "missing_control_inputs", "attach_previs_assets"]
