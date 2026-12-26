# KNIFE 11｜Universal Director 使用指南（K11-LAST-3FIX 修訂版）

重錨：`389cac9532533577578a3f2884f3dde95187f8a0`。L5 `GATED NOT RUN`。

## 基本用法（現行必填參數）
```python
from app.services.director_modes import UniversalDirectorPipeline
from app.services.qa_recovery import QaFinding

pipe = UniversalDirectorPipeline("music_video")   # 六模式之一
manifest = pipe.run(
    {"scene_id": "scene_001", "title": "...", "clips": [...],
     "author_id": "author-1"},                    # 鎖定元素變更時必填
    commit_sha="a" * 40,                          # 必填：40-hex，fail-closed
    qa_findings=[],                               # 真實 QA 清單；未提供＝未跑 QA→NOT_RUN 阻斷匯出
)
```
- `commit_sha`／`qa_findings` 為必填_kwarg；**未跑 QA 時證據誠實記 `NOT_RUN` 並阻斷匯出（`QA_NOT_RUN`），绝不回 ok**。
- `qa_findings` 元素必為 `QaFinding`（型別嚴格）；P0→`EXPORT_BLOCKED_BY_QA`。
- brief `scene` 必為 `None` 或 `Mapping`（list/str 等→`INVALID_SCENE_PAYLOAD`，绝不静默略過 K08）。
- 六模式：`motion_comic`／`live_action_drama`／`music_video`／`social_short`／`talking_head`／`commercial`。
- `manifest["steps"]` 為 10 步閉環；`manifest["evidence_chain_ok"]` 為 K10 證據鏈驗證结果。

## 共用核心注入（可選）
`UniversalDirectorPipeline(mode_id, assets=AssetRegistry(), continuity=..., qa_gate=..., evidence=..., project_id="proj_k11", known_projects=())`——跨模式共用同一 K03 資產表時注入同一实例；共用資產 ID 為 `asset_{project_id}_{req}`（含專案、不含 mode_id；專案間不污染）。brief `asset_refs`（`asset_id`＋`version`）引用既有紀錄；跨專案引用→`CROSS_PROJECT_ASSET_FORBIDDEN`。

## 鎖定守衛（单一 helper）
- music_video：`pipe.change_locked_element("music_changes", "bpm", approval={"approved": True, "approver_role": "human", "approver_id": "dir-1"}, author_id="author-1")`。
- commercial：`pipe.change_locked_element("brand_changes", "logo", ...)`。
- brief 內 `music_changes`／`brand_changes`（限 list/tuple/set；元素 strip().lower() 正規化）＋`music_approval`／`brand_approval`＋`author_id` 走同一守衛；`approved is True` 嚴格；自核准→`SELF_APPROVAL_FORBIDDEN`；bot 角色→`HUMAN_APPROVAL_REQUIRED`；鎖定模式下未知元素→`LOCKED_ELEMENT_UNKNOWN`。

## 限制（如实）
`approver_role`／`author_id`／`approver_id` 為呼叫端自填字串（同進程防誤用，非身分驗證）；L5 真機生成 `GATED NOT RUN`；L1–L4 為 dry-run/stub。
