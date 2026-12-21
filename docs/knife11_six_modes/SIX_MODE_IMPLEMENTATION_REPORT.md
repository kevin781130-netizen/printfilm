# KNIFE 11｜Six Modes 實作報告

重錨：`389cac9532533577578a3f2884f3dde95187f8a0`。舊錨過期。L5 `GATED NOT RUN`。

## 實作方針（精簡瘦身、零重造）
- **六模式共用同一核心管線**：`UniversalDirectorPipeline` 單一類別依 `mode_id` 載入 `ModeProfile`——**絕不複製六套引擎**。
- `profiles.py`（211 行）：`ModeProfile` 12 必填欄契約（frozen；缺欄／空值／非法型別 fail-closed）＋`ModeRegistry` 單一註冊表＋內建 6 模式。`music_video` 強制 `music_lock=True`、`commercial` 強制 `brand_lock=True`（契約層硬校验）；`social_short` 安全框 `9:16/1:1/16:9`。
- `orchestrator.py`（≤260 行）：10 步製作閉環唯一順序；**真正沿用共用核心**——K03 `AssetRegistry`（跨模式真共用：穩定 ID 不嵌 mode_id、冪等不膨脹、跨專案引用拒止）、K08 `ContinuityEngine.run()`（連戲警告真串接轉 QaFinding）、K10 `QaGate`／`EvidenceStore`（真實 QA 接入；未跑 QA→NOT_RUN 阻斷；commit_sha 呼叫端傳入 40-hex 嚴格驗證）。
- 安全守衛（單一 helper）：鎖定元素正規化（strip().lower()）＋changes 严格型別＋`approved is True`＋author_id 必填＋自核准拒止；QA P0→`EXPORT_BLOCKED_BY_QA` 絕不放行。
- 模式不相關欄位明確標 `N/A` 附理由（挂在步骤欄位，不另立步驟；必要步骤仍执行）。
- generation：L1–L4 dry-run/stub；**L5 誠實標 `GATED NOT RUN`（PARTIAL PASS），未偽造真影片**。

## 回滾方案
純新增切片：刪除 `director_modes/`＋測試＋文檔即回滾（`git revert`，不用 `reset --hard`）；K01–K10 零觸碰。
