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

FP180-A8-FIX1（QA1 M1–M5 修復）：
- **M1**：attach_previs_assets 逐檔驗證——必帶 ``allowed_root``，每個 asset 經既有
  ``scene3d_exchange.validate_3d_asset_file``（拒 ../、絕對路徑、UNC、symlink 逃逸、
  reparse point；存在、大小、標頭、實算 sha256），實算 sha256 必須等於 manifest
  宣告值；空 assets 拒絕；「改 asset sha256 並重算 manifest digest」因實檔比對仍拒。
- **M2**：duration_sec／fps／region 數值嚴格 int/float 非 bool 且 math.isfinite
  （拒 NaN/inf；10**400 之 OverflowError 統一轉 PrevisControlError）。
- **M3**：cameras 非 None 時必須為 ``scene3d_stage.MultiCamRig`` 實例，否則拒絕。
- **M4/M5**：重複 shot_id／同名或同 ref 角色／完全重疊 region／x+w>1／y+h>1／
  bool 與字串數字強轉／零寬字元／控制引用格式（拒 ../、絕對路徑、UNC）／
  MAX_SHOTS_PER_PLAN 上限，皆 fail-closed。

§不相容（FP180-06 H3 reference adapter，以 1e820bd adapters.py 為準；本模組不做轉接層）：
1. H3 為 flat media gallery（media_N/media_type_N＝image/audio/video），**無
   pose／depth／mask／region／camera/trajectory 輸入槽**——本契約之控制輸出不會被
   H3 消費，下游不得假設已生效。
2. ``ref_asset_id`` 為資產識別字串而非檔案路徑；H3 需要路徑，需 asset id→三視圖
   路徑解析層（character_turnaround_service 槽組）後才可餵入。
3. 預算：3 人×3 視圖＝9 圖＋1 尾幀＝10，逼近 H3 混合上限 12（MAX_TOTAL_MEDIA），
   再加音訊／視頻極易超限。
4. H3 僅 ``tail_first``＋單一 ``tail_frame``（上一段尾幀當首幀參考），**無本鏡
   last_frame 目標約束**；previous_latent 於 adapter 仍 fail-closed 拒用。
5. 首尾幀詞彙沿用既有 ``app/schemas_media_references.py`` ReferenceRole 之
   ``first_frame``／``last_frame``（tools/generation_inputs 之 role 契約）：本契約
   per-shot 輸出 ``reference_roles`` 欄（值＝媒體引用/sha256），欄位名與該 role 對齊，
   不另造詞彙；連戲驗證（first＝prev last）仍以同欄位字串相等為準。
"""
from __future__ import annotations

import math
import os
import re
from typing import Any, Iterable

MAX_CHARACTERS_PER_SHOT = 3
CONTROL_INPUT_KEYS = ("pose", "depth", "mask")
MAX_SHOTS_PER_PLAN = 200
MAX_FPS = 240.0

_ZERO_WIDTH_RE = re.compile(
    r"[\u00ad\u200b-\u200f\u2028\u2029\u202a-\u202e\u2060-\u206f\ufeff\ufff9-\ufffb]")
_REF_VALUE_RE = re.compile(r"^[A-Za-z0-9_][A-Za-z0-9_\-./ ]{0,255}$")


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


def _finite_number(value: Any) -> float | None:
    """M2：嚴格數值（拒 bool／字串／NaN／inf／巨數 OverflowError）；非法回 None。"""
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    try:
        number = float(value)
    except (OverflowError, ValueError):
        return None
    if not math.isfinite(number):
        return None
    return number


def _valid_control_ref(value: Any) -> bool:
    """M5：控制輸入須為合法引用格式（相對引用字串；拒 ../、絕對路徑、UNC、空）。"""
    if not isinstance(value, str) or not value.strip() or len(value) > 256:
        return False
    if _ZERO_WIDTH_RE.search(value):
        return False
    if value.startswith(("/", "\\")) or re.match(r"^[A-Za-z]:", value) or value.startswith("\\\\"):
        return False
    if ".." in value.replace("\\", "/").split("/"):
        return False
    return _REF_VALUE_RE.fullmatch(value) is not None


def _validate_region(region: Any, where: str, violations: list[dict[str, Any]]) -> dict[str, float] | None:
    if not isinstance(region, dict):
        violations.append({"where": where, "reason": "region 缺失或非 dict"})
        return None
    coords: list[float] = []
    for key in ("x", "y", "w", "h"):
        number = _finite_number(region.get(key))
        if number is None:
            violations.append({"where": where, "reason": f"region.{key} 須為有限數值（拒 bool／字串／NaN／inf／巨數）"})
            return None
        coords.append(number)
    x, y, w, h = coords
    if not all(0.0 <= v <= 1.0 for v in (x, y, w, h)) or w <= 0 or h <= 0:
        violations.append({"where": where, "reason": "region 須為 0..1 正規化且 w/h>0"})
        return None
    if x + w > 1.0 or y + h > 1.0:
        violations.append({"where": where, "reason": "region 超出畫面（x+w>1 或 y+h>1）"})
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
    from app.services.scene3d_stage import MultiCamRig, export_previs_camera_dict

    if not isinstance(shots, (list, tuple)) or not shots:
        raise PrevisControlError("PREVIS_INVALID", "shots 必為非空序列")
    if len(shots) > MAX_SHOTS_PER_PLAN:
        raise PrevisControlError("LIMIT_EXCEEDED", f"shots {len(shots)} 超過上限 {MAX_SHOTS_PER_PLAN}")
    fps_number = _finite_number(fps)
    if fps_number is None or fps_number <= 0 or fps_number > MAX_FPS:
        raise PrevisControlError("PREVIS_INVALID", f"fps 必為 >0 且 ≤{MAX_FPS:g} 的有限數值（拒 bool／字串／NaN／inf／巨數）")

    violations: list[dict[str, Any]] = []
    plan_shots: list[dict[str, Any]] = []
    cursor = 0.0
    seen_shot_ids: set[str] = set()
    for index, shot in enumerate(shots):
        shot_id = _shot_id(shot, index)
        if shot_id in seen_shot_ids:
            raise PrevisControlError("DUPLICATE_SHOT_ID", f"shot_id {shot_id!r} 重複")
        seen_shot_ids.add(shot_id)
        duration_number = _finite_number(_shot_field(shot, "duration_sec"))
        if duration_number is None or duration_number <= 0:
            violations.append({"shot_id": shot_id, "timecode": _timecode(cursor, cursor),
                               "reason": "duration_sec 缺失或非法（須 >0 有限數值）"})
            continue
        start, end = cursor, cursor + duration_number
        timecode = _timecode(start, end)

        raw_chars = _shot_field(shot, "characters")
        if not isinstance(raw_chars, list) or not (1 <= len(raw_chars) <= MAX_CHARACTERS_PER_SHOT):
            violations.append({"shot_id": shot_id, "timecode": timecode,
                               "reason": f"characters 須 1–{MAX_CHARACTERS_PER_SHOT} 人（實得 {len(raw_chars) if isinstance(raw_chars, list) else '非 list'}）"})
            chars_out = []
        else:
            chars_out = []
            seen_names: set[str] = set()
            seen_refs: set[str] = set()
            for ci, ch in enumerate(raw_chars):
                name = _shot_field(ch, "name") if not isinstance(ch, dict) else ch.get("name")
                ref = _shot_field(ch, "ref_asset_id") if not isinstance(ch, dict) else ch.get("ref_asset_id")
                region_raw = _shot_field(ch, "region") if not isinstance(ch, dict) else ch.get("region")
                if not isinstance(name, str) or not name.strip() or _ZERO_WIDTH_RE.search(name):
                    violations.append({"shot_id": shot_id, "timecode": timecode,
                                       "reason": f"characters[{ci}].name 缺失或含零寬／控制字元"})
                    continue
                if not isinstance(ref, str) or not ref.strip() or _ZERO_WIDTH_RE.search(ref):
                    violations.append({"shot_id": shot_id, "timecode": timecode,
                                       "reason": f"characters[{ci}]（{name}）ref_asset_id 缺失或含零寬／控制字元"})
                    continue
                if name.strip() in seen_names or ref.strip() in seen_refs:
                    violations.append({"shot_id": shot_id, "timecode": timecode,
                                       "reason": f"characters[{ci}]（{name}）與同鏡其他角色重複（同名或同 ref_asset_id）"})
                    continue
                seen_names.add(name.strip())
                seen_refs.add(ref.strip())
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
            elif not _valid_control_ref(value):
                violations.append({"shot_id": shot_id, "timecode": timecode,
                                   "reason": f"控制輸入 {key} 非法引用格式（拒 ../、絕對路徑、UNC、零寬、過長）"})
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
        if cameras is not None and not isinstance(cameras, MultiCamRig):
            raise PrevisControlError(
                "PREVIS_INVALID",
                f"cameras 須為 scene3d_stage.MultiCamRig 實例或 None（實得 {type(cameras).__name__}）")
        if isinstance(cameras, MultiCamRig):
            try:
                trajectory = {"camera_id": camera_id or cameras.active_camera_id,
                              **export_previs_camera_dict(cameras, camera_id)}
            except Exception as exc:  # noqa: BLE001 - 機位缺失轉為控制輸入違規
                violations.append({"shot_id": shot_id, "timecode": timecode,
                                   "reason": f"相機軌跡缺失：{exc}"})
        else:
            violations.append({"shot_id": shot_id, "timecode": timecode,
                               "reason": "相機軌跡缺失（未提供 MultiCamRig）"})

        # M4：完全重疊 region（同一鏡內兩角色區域完全相同）→ fail-closed
        if len(chars_out) > 1:
            regions = [c["region"] for c in chars_out if c["region"] is not None]
            for ri in range(len(regions)):
                for rj in range(ri + 1, len(regions)):
                    if regions[ri] == regions[rj]:
                        violations.append({"shot_id": shot_id, "timecode": timecode,
                                           "reason": "同鏡角色 region 完全重疊"})
                        break
                else:
                    continue
                break

        plan_shots.append({
            "shot_id": shot_id,
            "index": index,
            "start_sec": round(start, 3),
            "end_sec": round(end, 3),
            "fps": float(fps_number),
            "characters": chars_out,
            "camera_trajectory": trajectory,
            "control": control,
            "first_frame": first_frame,
            "last_frame": last_frame,
            # 首尾幀 role 詞彙對齊 schemas_media_references.ReferenceRole（first_frame/last_frame）
            "reference_roles": {"first_frame": first_frame, "last_frame": last_frame},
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
        if not isinstance(shot, dict):
            missing.append("shots 元素非 dict")
            continue
        shot_id = shot.get("shot_id")
        start = _finite_number(shot.get("start_sec")) or 0.0
        end = _finite_number(shot.get("end_sec")) or 0.0
        timecode = _timecode(start, end)
        control = shot.get("control") or {}
        for key in CONTROL_INPUT_KEYS:
            if not (control.get(key) if isinstance(control, dict) else None):
                missing.append(f"{shot_id}@{timecode}:{key}")
        for label in ("first_frame", "last_frame"):
            if not shot.get(label):
                missing.append(f"{shot_id}@{timecode}:{label}")
        if not shot.get("camera_trajectory"):
            missing.append(f"{shot_id}@{timecode}:camera_trajectory")
    return missing


def attach_previs_assets(plan: dict[str, Any], manifest: Any = None, *,
                         allowed_root: Any = None) -> dict[str, Any]:
    """對接既有白模預演資產（scene3d_exchange manifest；sha256 pin，不 render）。

    M1：``manifest`` 非 None 時必帶 ``allowed_root``；對每個 asset 逐檔呼叫既有
    ``validate_3d_asset_file``（路徑安全／存在／大小／標頭／實算 sha256），實算值
    必須等於 manifest 宣告 sha256；空 assets、缺檔、路徑逃逸、竄改一律
    PREVIS_ASSET_INVALID fail-closed。``manifest`` 為 None（缺 Blender）時誠實標
    ``blender_unavailable``，不失敗。回傳**複製**（不改寫呼叫端 plan）。
    """
    if not isinstance(plan, dict):
        raise PrevisControlError("PREVIS_INVALID", "plan 必為 dict")
    if manifest is None:
        return {**plan, "previs_assets": {"blender_unavailable": True}}
    from app.services.scene3d_exchange import (Scene3DExchangeError,
                                               validate_3d_asset_file,
                                               verify_blender_exchange_manifest)
    if not isinstance(manifest, dict) or not verify_blender_exchange_manifest(manifest):
        raise PrevisControlError("PREVIS_ASSET_INVALID", "白模預演資產 manifest 驗證失敗（schema/digest）")
    assets = manifest.get("assets")
    if not isinstance(assets, list) or not assets:
        raise PrevisControlError("PREVIS_ASSET_INVALID", "manifest.assets 不可為空（無白模資產可驗證）")
    if not isinstance(allowed_root, (str, os.PathLike)) or not str(allowed_root).strip():
        raise PrevisControlError("PREVIS_ASSET_INVALID", "allowed_root 必填（白模資產根目錄，防路徑逃逸）")
    verified_files: list[str] = []
    for index, asset in enumerate(assets):
        if not isinstance(asset, dict) or not isinstance(asset.get("path"), str) \
                or not isinstance(asset.get("sha256"), str) or not asset["sha256"].strip():
            raise PrevisControlError("PREVIS_ASSET_INVALID", f"assets[{index}] 需含 path 與 sha256 字串")
        try:
            result = validate_3d_asset_file(asset["path"], allowed_root=allowed_root)
        except Scene3DExchangeError as exc:
            raise PrevisControlError("PREVIS_ASSET_INVALID",
                                     f"assets[{index}] 逐檔驗證失敗：{exc}",
                                     details={"code": getattr(exc, "code", None)}) from None
        if result["sha256"].lower() != asset["sha256"].lower():
            raise PrevisControlError("PREVIS_ASSET_INVALID",
                                     f"assets[{index}] 實算 sha256 與 manifest 宣告不符（檔案竄改或 stale）")
        verified_files.append(result["path"])
    return {**plan, "previs_assets": {"manifest_verified": True,
                                      "asset_count": len(verified_files),
                                      "verified_files": verified_files}}


__all__ = ["PrevisControlError", "MAX_CHARACTERS_PER_SHOT", "CONTROL_INPUT_KEYS",
           "build_dynamic_model_control_plan", "validate_first_last_frame_continuity",
           "missing_control_inputs", "attach_previs_assets"]
