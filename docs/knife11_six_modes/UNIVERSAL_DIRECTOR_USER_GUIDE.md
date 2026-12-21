# KNIFE 11｜Universal Director 使用指南

重錨：`389cac9532533577578a3f2884f3dde95187f8a0`。L5 `GATED NOT RUN`。

## 基本用法
```python
from app.services.director_modes import UniversalDirectorPipeline

pipe = UniversalDirectorPipeline("music_video")   # 六模式之一
manifest = pipe.run({"scene_id": "scene_001", "title": "...", "clips": [...]})
```
- 六模式：`motion_comic`／`live_action_drama`／`music_video`／`social_short`／`talking_head`／`commercial`。
- `manifest["steps"]` 為 10 步閉環（project→script_or_brief→scene→assets→shot→camera→generation→timeline_audio→qa_gate→export_manifest），每步含 status／artifacts；`manifest["evidence_chain_ok"]` 為 K10 證據鏈驗證结果。

## 共用核心注入（可選）
`UniversalDirectorPipeline(mode_id, assets=AssetRegistry(), continuity=..., qa_gate=..., evidence=...)`——跨模式共用同一 K03 資產表時，**注入同一实例**即可实证资产重用。

## 鎖定守衛
- music_video：`pipe.change_music_element("bpm", approved=True, approver_role="human", approver_id="...")`；未核准→`MUSIC_LOCK_VIOLATION`。
- commercial：`pipe.change_brand_element("logo", ...)`；未核准→`BRAND_LOCK_VIOLATION`。
- brief 內 `music_changes`／`brand_changes`＋`music_approval`／`brand_approval` 走同一守衛。

## 限制（如实）
`approver_role` 為呼叫端自填字串（同進程防誤用，非身分驗證）；L5 真機生成 `GATED NOT RUN`；L1–L4 為 dry-run/stub。
