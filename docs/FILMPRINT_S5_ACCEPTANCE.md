# FILMPRINT — S5 驗收（前端 Production 產線整合）

- 分支：`universal-director-resume`（PR #1 → `universal-director`；未動 `main`、未合併、未 force-push）
- 基準 HEAD：`870ed16`（S4）。下一階段 S6：工程封板；S7：RTX 5090 真實 I2V 驗收。
- 最終狀態：見文末。

## 1. 交付內容

| 項目 | 檔案 | 說明 |
|---|---|---|
| 模型層（純函式） | `frontend/src/features/printfilm-studio/production/productionModel.ts` | 後端狀態 → 顯示語意映射、四階段推導、按鈕資格、防回溯 `reconcileShotTask`、G9 節點保護 |
| API 客戶端 | `productionApi.ts`、`productionClient.ts` | 對應 `production_routes.py` 真實端點；錯誤保留 `detail.code`；請求不含 `billing_owner_id`／`operator_user_id` |
| 控制器 | `productionController.ts` | 載入／輪詢／派發／取消／重試／恢復；專案切換隔離；`client_request_id` 冪等；版本不退 |
| 介面 | `ProductionPanel.tsx`、`production.css` | 以 `WorkspaceDialog` 整合進既有工作台（更多選單「影片产线」），未另建工作台 |
| G9 修復 | `PrintfilmStudioPage.tsx`（2 處） | 舊任務輪詢跳過 Production 管理節點 |
| 後端（僅加法） | `production_routes.py` | `GET …/production/status` 新增 `assets` 與 Shot 展示欄位（標題、修訂、stale、Previs SHA256／URL）；去除 `media_path`／`artifact_path` 伺服器路徑 |
| 測試 | `frontend/tests/production-model.test.mjs`（13）、`production-controller.test.mjs`（14）、`backend/tests/test_uni10_production_ui_flow.py`（2×2） | 見第 4 節 |
| 契約快照 | `frontend/tests/fixtures/production-contract.json` | 由後端 E2E 以真實回應產生，後端欄位漂移會使後端測試失敗 |
| CI | `universal-director-validation.yml` | 加入 uni10 |

沿用既有 `WorkspaceDialog`、媒體模型目錄、`resolveToolMediaUrl`、`createJsonRequester`；未建第二套工作台、Scheduler 或影片引擎。

## 2. 四階段與狀態映射

| 階段 | 資料來源（後端） | 顯示語意判定 |
|---|---|---|
| 1 資產確認 | `assets[*].status/revision` 與 Shot `asset_ids/asset_revisions` | 缺少／版本過期→BLOCKED；未確認→READY；全確認→COMPLETED；無資產→NOT_STARTED |
| 2 分鏡 | `shots[*]` | stale→BLOCKED；存在→COMPLETED（顯示分鏡版本）；無→NOT_STARTED |
| 3 Previs | `shot.previs`（SHA256／storyboard_revision／stale） | 無→READY；stale 或修訂不符→BLOCKED；否則 COMPLETED |
| 4 影片 | `shot.video_task.status`、`shot.video`、`status.task` | pending/generating→RUNNING；`completed` **僅在** QC PASS 且成片屬於該任務（已回寫）才 COMPLETED，否則 BLOCKED；qc_failed/failed/cancelled→FAILED；stale、回寫放棄→BLOCKED |

階段 1–3 的**寫入**（確認資產、建立分鏡、生成 Previs）目前沒有 REST／前端入口，僅有導演 Agent／MCP 路徑；UI 只讀顯示並明示，不假裝可生成。

## 3. Stage 4 操作與 G9

- 生成：綁定（Previs SHA256、分鏡修訂）取自畫面上的後端視圖，過期由後端回 409；沿用既有 I2V 路徑（Previs 為首幀）。
- 取消：請求後顯示「取消中，等待上游確認」；只有後端確認終止、Shot 為 `cancelled` 後才顯示已取消。
- 重試／恢復：按鈕取決於後端 `retry.eligible`；`mode=recover_giveup` 顯示「恢復」。後端在回寫放棄時 Shot 仍是 `pending`，前端以 `status.task.writeback==='giveup'` 判斷（測試中發現並修正）。
- 冪等：同一意圖重送沿用同一 `client_request_id`（網路結果未知時），後端明確回應後換新 id；進行中重複點擊被忽略。
- 失敗詳情：失敗分類、可否重試、回寫放棄原因、上游任務與 GPU 租約狀態（API 有提供時）。
- **G9**：S2 回寫會寫出 `video:{shot}` 節點（`taskId: task-N`、`status: qc_blocked`）；舊輪詢只把 completed/succeeded/failed/cancelled 視為終態，會繼續輪詢並把它覆寫成 `completed`，且前端會存回。現改為 Production 管理節點（`video:`／`director3d:`／`shot:`／`asset:`、帶 `shotId`／`qcStatus`）不參與輪詢也不被覆寫。Production 控制器另以 `document_version` 與同任務終態規則拒絕晚到結果：qc_failed／cancelled／stale 不被 completed 或進行中覆蓋。

## 4. 測試證據

- 前端：`npm test` **374 passed / 0 failed**（含新增 27）；`tsc -b` 與 `npm run build` 成功；`oxlint` 無新增告警（既有檔案的舊 exhaustive-deps 警告未動）。Admin 未修改，未重跑。
- 前端新測涵蓋：四階段顯示、派發、派發冪等（重複點擊／結果未知重送／明確拒絕）、任務輪詢與終態停止、QC PASS、QC FAIL、Stale、取消（含晚到結果不復活）、重試（新 task_id）、恢復（giveup）、專案切換隔離（含晚到派發）、專案重開還原、G9 輪詢競爭、API 契約與錯誤碼。測試用真實後端回應快照而非手寫假資料。
- 後端 `test_uni10_production_ui_flow.py`（SQLite 2 + PostgreSQL 16 2，共 4 案例，PG 以 `engine.dialect.name` 斷言）：真實 `/api/auth/login` → 開啟專案（`/production/status`）→ 資產／分鏡／Previs 就緒 → 派發（含 `client_request_id` 回放；偽造 `billing_owner_id` 得 422）→ 任務查詢 → 上游完成 → S2 自動 QC → Canvas 回寫 → 重開專案成片 QC PASS 且檔案存在 → 未登入 401／非成員拒絕；另覆蓋取消→重試→新任務完成、失敗→eligibility、回寫放棄→恢復、QC 失敗（壞檔）。
- 後端 CI 清單 37 檔：**469 passed, 2 skipped, 0 failed**（skip 為既有：Windows kernel32、需實機 LM Studio）。未跑兩小時全量。

## 5. 已知限制（誠實揭露）

- **沒有瀏覽器驅動的 UI 自動化**：面板元件由 `tsc`／`vite build` 與模型、控制器測試保證，未在真實瀏覽器內逐步點擊驗證；使用者旅程的「API 面」以真實 PG E2E 證明。S6/S7 前建議在實機人工走一遍面板。
- 階段 1–3 無 REST／UI 寫入入口（見第 2 節），需由導演 Agent／MCP 完成。
- 取消僅支援本地影片 Provider；提交階段 5xx／429 後的重試需等 GPU 租約釋放（S4 已述）。
- 計費沿用 S3：任務掛在 Project Owner 名下，Operator 在既有「我的任務」看不到，需由本面板追蹤。
- 面板新增使用者可見文案為簡體中文（遵循倉庫約定）。
- CI 清單外既有的 11 個 billing／team 測試失敗仍未處理（與 S5 無關）。
- 本容器 `package-lock.json` 的下載來源為 npmmirror 會被代理拒絕，安裝時改以官方 registry（`--replace-registry-host=always`），未修改 lockfile。

## 6. 最終狀態

`S5_PASS`（commit SHA 見最終回報）
