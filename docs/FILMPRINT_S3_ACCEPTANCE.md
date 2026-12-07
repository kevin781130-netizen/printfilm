# FILMPRINT — S3 驗收（正式影片派發 + Project Owner 計費歸屬）

- 分支：`universal-director-resume`（PR #1 → `universal-director`；未動 `main`、未合併、未 force-push）
- 基準 HEAD：`e85cd37`（S1/S2）。範圍僅後端，未改前端。下一階段 S4：取消、重試、失敗恢復。
- 最終狀態：見文末。

## 1. 交付內容

| 項目 | 檔案 | 說明 |
|---|---|---|
| 派發服務（唯一入口） | `backend/app/printfilm_studio/production_dispatch.py`（新） | `dispatch_production_video()`：REST 與 MCP 共用；不提交交易（由呼叫端提交，錯誤整體回滾） |
| REST | `backend/app/printfilm_studio/production_routes.py`（新）、`app/main.py` | `POST /api/printfilm-studio/projects/{id}/production/shots/{shot_id}/video`（202）；`GET …/production/status`（重開專案取得影片與狀態）。請求 body `extra=forbid`，**不接受** `billing_owner_id`／`operator_user_id` |
| MCP | `backend/app/printfilm_studio/mcp_server.py`、`app/api/admin/mcp.py` | 新增 `production_dispatch_video`；宿主注入 dispatcher，Operator＝端點的已認證使用者。權限不足回 -32003（HTTP 403），其餘驗證失敗回 -32602 |
| S2 加固 | `backend/app/services/production_writeback.py` | `payload.production.task_id`／`billing_owner_id` 若存在須與 TaskRun 本身一致，否則標 `invalid_binding`（不寫入） |
| 測試 | `backend/tests/test_uni08_production_dispatch.py`（新） | 17 個測試函式 × SQLite／PostgreSQL 16 = 34 個案例 |
| CI | `.github/workflows/universal-director-validation.yml` | 清單加入 `test_uni08_production_dispatch.py` |

**沒有**第二套影片生成引擎、計費引擎或排程器；派發沿用既有 `enqueue_generation` → `create_task` → TaskRuntime → `execute_generation`／`poll_generation_video` → 本地影片 Provider。

## 2. 派發流程（單一交易）

1. 載入專案並以行鎖序列化同專案派發；驗證 Operator 專案權限（Owner 或畫布成員；**Admin 不自動取得**）。不存在 404、無權限 403。
2. 確認 Project Owner＝`DramaProject.user_id`；不存在或帳號已關閉（`closed_at`）→ 409 `BILLING_OWNER_UNRESOLVED`，拒絕派發。
3. 行鎖 Canvas 文件；Shot 不存在 404；同 Shot 已有進行中任務 409（S1 互斥）。
4. Previs 必須存在、未過期、檔案雜湊與登記一致且位於 static 根內；`expected_previs_sha256`／`expected_storyboard_revision` 與目前不符 → 409。
5. `prepare_video_generation`（模型能力檢查）→ 既有 `enqueue_generation`（I2V，Previs 為首幀）建立 TaskRun，`payload.production`＝`{project_id, shot_id, task_id, previs_sha256, storyboard_revision, billing_owner_id, operator_user_id}`（與 S2 讀取格式完全相同，無第二種格式）。
6. `mark_video_pending` → Canvas 文件 `document_version` CAS → 審計事件 `production.dispatched`。任何一步失敗，TaskRun／ToolRun／Pending／文件更新一併回滾。

## 3. 計費歸屬（決策：Billing Owner = Project Owner，Operator = 認證使用者，Admin = 管理角色）

- Owner 一律由伺服端自 `DramaProject.user_id` 推導；REST body 帶 `billing_owner_id`／`operator_user_id` 直接 422；MCP 忽略此類參數。
- **實際機制**：既有 Studio 計費以建立任務的使用者的個人錢包為準（預算檢查 `ensure_balance_for_task`、預扣、`settle_task`）。S3 以 Project Owner 作為建立任務的使用者，因此 `TaskRun.requested_by == TaskRun.billing_payer_user_id == Project Owner`，既有預扣／結算流程原樣扣 Owner 錢包。**未新增**任何計費邏輯。
- Operator 與 Billing Owner 同時留存於 `payload.production`、`production.dispatched` 事件（含 `billing_subject: "project_owner"`）。
- **取捨（須知）**：`requested_by` 是 Owner，故 Operator 在既有「我的任務」列表中看不到此任務（以 `status` API 與審計事件追蹤）；若要讓列表以 Operator 顯示，需擴充既有計費以支援非團隊任務的 payer ≠ requester，屬 S4 之後的議題。
- Admin：無專案存取則被拒（403）；為專案成員時僅作為 Operator，計費仍為 Project Owner。

## 4. 測試證據

- 新測試：17 函式／**34 案例全數通過**（SQLite 17 + PostgreSQL 16 17；fixture 斷言 `engine.dialect.name`）。
- 本機定向清單（CI 的 35 個後端測試檔 + `test_studio_generation`／`test_printfilm_studio_generation_scope`／`test_printfilm_studio_flow_regressions`）：**465 passed, 2 skipped, 0 failed**。2 個 skip 為既有且合理：Windows kernel32 語意、需實機 LM Studio。無新增 skip；`REQUIRE_E2E_INFRA=1` 時缺 ffmpeg／PG 直接失敗。未跑兩小時全量；前端未改。

| 要求項 | 測試 |
|---|---|
| 1–3 正常派發、TaskRun、`payload.production` 完整 | `test_dispatch_creates_task_with_complete_production_contract` |
| 4–5 Owner／Operator 歸屬 | 同上；`test_owner_can_dispatch_…`、`test_admin_member_operates_but_project_owner_is_billed`、`test_budget_check_uses_project_owner_wallet_not_operators`（Owner 餘額 0、Operator 充足 → 402；Owner 補款後 202） |
| 6 Pending 與任務原子性 | 同上（文件 `video_task.task_id` ＝ TaskRun，`document_version` +1） |
| 7–9 無權限／無專案／無 Shot | `test_rejections_leave_no_residue`（含 Admin 非成員 403、拒絕後零殘留） |
| 10 缺 Previs | `test_missing_previs_rejected`、`test_previs_file_tampered_rejected` |
| 11–12 過期 SHA／Revision | `test_rejections_leave_no_residue` |
| 13 同 Shot 重複派發 | `test_duplicate_dispatch_rejected_by_s1_mutex`、MCP 測試內跨通道重複 |
| 14–15 失敗不留幽靈 Pending、PG 交易回滾 | `test_failure_after_task_creation_rolls_back_everything[mark_pending／after_document_update]`（後者在 Canvas UPDATE 已執行後才失敗，驗證 PG 交易連文件更新一併回滾，且之後可正常派發） |
| 16–18 觸發 S2 QC、PASS 自動回寫、重開可取得影片 | `test_full_chain_dispatch_to_qc_writeback_and_project_reopen` |
| 補償／失敗／加固 | `test_chain_scheduler_compensation_when_notification_lost`、`test_chain_upstream_failure_marks_shot_failed_and_allows_redispatch`、`test_s2_rejects_tampered_billing_owner_binding` |
| MCP 共用服務／隔離／授權 | `test_mcp_dispatch_shares_service_isolation_and_authorization`（非 Admin 403、Admin 無專案權限 403、未開寫入 403、跨專案範圍 403、成員 Admin 成功且 Owner 計費） |
| Owner 無法確認 | `test_unconfirmable_project_owner_rejects_dispatch` |

### 完整鏈證據（`test_full_chain_…`，SQLite 與 PostgreSQL 16 皆通過）
Authenticated User（JWT）→ Production REST（202）→ TaskRun（studio/tool_video，帶 `payload.production`）→ 既有 TaskRuntime executor → 本地影片 Provider（可控上游，`POST /videos/generations` 實際發出；`provider_task_id` 為 `local-video:`）→ 上游完成 → 以 HTTP 下載**真實 ffmpeg 產生的 mp4** → `poll_generation_video` → `_complete_task` → S2 自動 QC（ffprobe／首幀解碼／SHA256／Previs SHA／修訂）PASS → Canvas `video:<shot>` 節點 `completed` → 以 Owner 與 Operator 重新請求 `GET …/production/status` 取得影片（本機檔存在；非成員 404）→ 再次派發（重拍）可行。

測試中**只有**上游引擎 HTTP 以 MockTransport 受控（既有 `ControlledUpstreamVideoServer`）與路由釘選接縫（`pin_route`／`restore_route`）被替換；派發、TaskRun、執行、輪詢、下載、QC、回寫、DB 交易均為正式程式碼，不以 Mock 冒充成功。

## 5. 已知邊界與剩餘阻塞（不宣稱整體工程完成）

1. **S4 未做**：取消、重試、失敗恢復的正式入口（目前失敗後僅能重新派發；`cancelable=False` 沿用既有 Studio 設定）。
2. **未經真實 RTX 5090 影片生成驗證**；上游為受控 HTTP，非真引擎。
3. 派發採 I2V（Previs 為首幀）；角色／場景參考圖已驗證綁定與修訂，但**未**轉為多參考生成輸入（`video_mode=omni_reference` 為後續）。
4. Operator 在既有「我的任務」列表不可見（見 §3 取捨）；專案屬團隊時沿用 Studio 現行規則（個人錢包，不走團隊預算）。
5. 派發直接寫 Canvas 文件（與 S2 回寫相同，繞過協作編輯鎖），並以版本 CAS 與專案行鎖保護。
6. 前端入口、G9 輪詢覆蓋問題未處理（依指示不改前端）；實機項目仍為 `EXTERNAL_BLOCKED / NOT_RUN`。

## 6. 最終狀態

`S3_PASS`（S3 範圍內工程驗收通過；整體仍待 S4 與實機驗收）
