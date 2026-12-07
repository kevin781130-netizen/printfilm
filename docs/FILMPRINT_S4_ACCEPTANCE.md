# FILMPRINT — S4 驗收（取消／重試／失敗恢復）

- 分支：`universal-director-resume`（PR #1 → `universal-director`；未動 `main`、未合併、未 force-push）
- 基準 HEAD：`410ecf0`（S3）。範圍僅後端，未改前端。下一階段 S5：前端整合，之後 RTX 5090 實機驗收。
- 最終狀態：見文末。

## 1. 交付內容

| 項目 | 檔案 | 說明 |
|---|---|---|
| 生命週期服務（唯一入口） | `backend/app/printfilm_studio/production_lifecycle.py`（新） | `cancel_production_video`、`retry_production_video`、`get_task_status`、`get_retry_eligibility`、`classify_failure`；REST 與 MCP 共用，不提交交易 |
| 派發擴充 | `production_dispatch.py` | `client_request_id` 重送回放、`retry_of`／`attempt`；重試完全走 S3 派發（同一條程式路徑） |
| REST | `production_routes.py` | `POST …/shots/{shot_id}/cancel`、`POST …/shots/{shot_id}/retry`（202）、`GET …/shots/{shot_id}/task`、`GET …/shots/{shot_id}/retry-eligibility` |
| MCP | `mcp_server.py`、`api/admin/mcp.py` | `production_cancel_video`／`production_retry_video`／`production_get_task_status`；以注入的 `production_service` 與 REST 共用邏輯 |
| S2 加固 | `services/production_writeback.py` | 回寫失敗時保留 `writeback_error` 與 `writeback_attempts` |
| 缺陷修正 | `services/tasks/scheduler.py` | `_run_cancel_request`：已交棒 poller（`awaiting_poll`）的任務，殘留的 `lease_until` 不再讓取消空等（真實 scheduler 領取後才會出現，經測試發現） |
| 測試 | `tests/test_uni09_production_recovery.py`（新） | 24 函式／**47 案例**（SQLite 23 + PostgreSQL 16 24，含分類矩陣為純函式 1 案例） |
| CI | `universal-director-validation.yml` | 清單加入 uni09 |

未新增排程器、計費引擎或第二套取消／重試邏輯；沿用 TaskRuntime、`cancel_task_for_user`、`ark.cancel_video_task`、GPU Lease、S3 派發、S2 回寫。

## 2. 取消（S4-A）

- 只「請求」取消：TaskRun → `cancel_requested`，Shot 仍為進行中；由既有 scheduler 取消路徑轉發上游，**上游確認終止且 GPU Lease 釋放後**才 `cancelled`，S2 才寫 Shot `cancelled`。本地取消請求不被當成上游終止；上游取消失敗（503）時保持 `cancel_requested`、保留租約、禁止重派，待補償成功。
- 非本地 Provider（無法驗證上游終止）→ 409 `UPSTREAM_CANCEL_UNSUPPORTED`，不宣稱已取消。
- 重複取消冪等（`cancel_requested`→`already_requested`、終態→`already_terminal`，只送一次上游取消、只記一筆事件）。
- 晚到結果：已取消任務不被 poller 處理；即使強行重送回寫仍因 Shot 為 `cancelled` 被拒（`rejected_stale`），已產 Artifact 保留，Canvas 不變。
- 權限：專案成員／Owner；非成員與 Admin（非成員）403；`task_id` 與目前 Shot 任務不符 409 `STALE_VIDEO_TASK`。

## 3. 重試（S4-B）

- 資格（`GET …/retry-eligibility`，與 POST 同一判定）：Shot 為 failed／qc_failed／cancelled，或任務已終態且回寫 `giveup`；舊任務上游**已確認終止**；錯誤可重試；Previs SHA256／分鏡修訂與目前一致；專案權限；Project Owner 錢包（既有 `ensure_balance_for_task`，不足 402）；受既有預算限制。
- 一律建立**新** task_id（`attempt+1`、`retry_of`），舊任務與舊 Artifact 不被覆寫、舊任務不得覆蓋新任務（S2 以 task_id 綁定拒收）；舊任務進 `video_task_history`。`giveup` 恢復時舊任務先標 `WRITEBACK_GIVEUP` 失敗再重派。
- `client_request_id` 重送回放（`replayed: true`）：不重複建立任務、不重複預扣；同請求並行只會建立一個任務。
- 成功後沿用 S2 自動 QC 與 Canvas 回寫。

## 4. 失敗恢復（S4-C）

- `classify_failure` 分類：`provider_5xx`、`rate_limited`、`upstream_timeout`、`worker_lost`、`gpu_lease`、`transient`、`billing`、`qc_failed`（可重試）與 `permanent`（不可重試，需調整請求後重新派發，重試入口回 409 `NOT_RETRYABLE_ERROR`）。**`auto_retry` 恆為 false**：成本與計費歸屬原因，不自動重派，一律經正式入口人工觸發。
- **重要實況（測試發現並採保守處理）**：提交階段遇到 503／429 時，既有 GPU Lease 對「上游是否已接單」不明而保守保留（`MANUAL_RECOVERY_REQUIRED`）。此時重試被拒（`UPSTREAM_STILL_RUNNING`），待租約經既有機制釋放後才可重試。這比「直接允許重試」安全，代價是需要租約被釋放（系統驗證或人工恢復）後才能重試。
- 逾時失敗但上游仍在執行（租約仍在）：不重派。
- 服務重啟：進程內排程狀態丟棄、租約管理器由持久化檔重載；在途上游任務仍受保護（不重派）、完成後正常 QC 回寫；持久化的取消請求重啟後可完成。
- PostgreSQL 交易失敗：重試中途丟例外 → TaskRun／ToolRun／giveup 標記／Pending／文件更新整體回滾，之後仍可正常重試。
- Canvas CAS 409：計次並保留 `writeback_error`，補償後只寫入一次；超過上限 `giveup`，可由正式入口恢復；補償多次重跑不重複回寫。

## 5. 測試證據

- uni09：**47 passed**（PG 部分 24 案例單獨執行 24 passed，fixture 斷言 `engine.dialect.name`，`REQUIRE_E2E_INFRA=1` 缺 PG／ffmpeg 直接失敗）。涵蓋需求 1–18 全部情境，並額外涵蓋：真實 scheduler 領取後取消、上游取消失敗保留租約、非本地取消拒絕、權限、並行重複重試、分類矩陣、CAS 409、giveup 恢復、MCP 共用服務。
- 回歸：CI 清單 36 個後端測試檔（含 uni09）：**465 passed, 2 skipped, 0 failed**。2 個 skip 為既有且合理（Windows kernel32 語意、需實機 LM Studio），無新增 skip。
- 另跑 CI 清單外的 `test_studio_generation` 等與 billing／team 相關測試：228 passed、11 failed。**11 個失敗在 stash 掉本階段全部改動後的基準上完全相同**（`test_billing_integration`、`test_team_billing`、`test_team_tasks`、`test_team_tasks_api`），為既有問題，與 S4 無關，未在本階段處理，也不在 CI 清單內。
- 未跑兩小時全量；前端未改。

## 6. 已知限制（誠實揭露）

- 計費沿用 S3：任務 `requested_by` 為 Project Owner，Operator 在既有「我的任務」看不到該任務（以狀態 API 與審計事件追蹤）。
- 取消僅對本地影片 Provider（可驗證上游終止）；遠端 Provider 拒絕。
- 提交 5xx／429 後的重試依賴 GPU Lease 釋放，未新增「自動驗證未接單」機制。
- 未做真實 RTX 5090 實機驗證；本階段上游為受控 mock，GPU Lease 為真實管理器。
- 前端入口尚未提供（S5）。

## 7. 最終狀態

`S4_PASS`（commit SHA 見最終回報）
