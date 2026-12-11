# FILMPRINT 最終非生成 UAT 收尾報告

- 日期：2026-12-12
- 分支：`feat/model-library-bootstrap-20261207`；起始 HEAD `fe99d119935d8b9495a7fd9410459b023be908e8`（與遠端一致）
- 本輪性質：**只做非生成驗收收尾**。未載入／卸載模型、未啟動 Scheduler／Poller、未執行任何生成、Agent、Verify／Apply。

## 最終判定：`NON_GENERATION_UAT_INCOMPLETE`

本收尾輪的 KNIFE 01／02 全部以實際資料取得 PASS，#596 合成匯出證據齊全；但完整產品審計（`docs/FILMPRINT_FULL_PRODUCT_UAT_AUDIT.md`）仍留有 BLOCKED／NOT RUN／FAIL 項（見第 8 節），不能宣稱「全部非生成驗收通過」。**實際生成驗收尚未完成（見第 9 節）。**

## 1. 本輪完成項目

- #596 合成與匯出（歷史 H3 影片作輸入，CPU FFmpeg 合成），QC、SHA256、真實 5173 播放、私有下載、Canvas 重載、Studio JSON 匯出。
- PostgreSQL 補測、前端下載／編排／產線測試。
- KNIFE 01：MCP 唯讀狀態查詢。
- KNIFE 02：六筆舊任務對照（資料庫唯讀事務 + 正式 API GET）。

## 2. 已通過測試（沿用原始證據，本輪未重跑）

| 項目 | 結果 | 證據 |
|---|---|---|
| PostgreSQL 補測（取消／結算契約） | 15 passed，4 warnings | `.work/real-machine/final-real-acceptance/logs/backend-pg-contracts.log` |
| 前端下載／編排／產線 | 38 pass / 0 fail / 0 cancelled / 0 skipped | `.../logs/frontend-remaining.log` |
| 後端其餘（無 PG 環境的第一次跑） | 109 passed，43 deselected，**4 errors**（`test_finalizing_cancel_race.py`，需 PostgreSQL） | `.../logs/backend-remaining.log`；這 4 項由上方 15 項 PG 補測在可用資料庫上通過取代 |

## 3. MCP 驗收結果（KNIFE 01，只讀）

實測於 2026-12-12 01:08（+08），`http://127.0.0.1:8000/api/admin/mcp`。證據：`.work/real-machine/final-nongen-closeout/mcp_final_status.json`、`mcp_scoped_readonly.json`、`mcp_status.py`。

| 項目 | 結果 |
|---|---|
| Server／initialize | PASS：200，協議 2025-06-18，`printfilm-universal-director` 1.0.0，capabilities.tools.listChanged=false |
| `notifications/initialized` | PASS：202 |
| tools/list | PASS：18 個工具，全部有 inputSchema；9 個 readOnly 工具；另 9 個寫工具 `writePermitted=false`（預設唯讀） |
| ping | PASS：200，`result:{}` |
| Status／Health 查詢 | PASS：`get_gpu_lease_status` 200（active_leases 空、`gpu:0` residency UNLOADED、hooks 已註冊 local-video／localai-image）；`/api/health` ok，task_runtime enabled=false，scheduler／poller／watchdog 皆 disabled |
| 專案 scope | PASS：`?project_id=593` 查 593 → 200；scope 593 查 592 → 403 `MCP_PROJECT_FORBIDDEN`；scope 596 查 596 → 200 |
| 匿名 | PASS：401 |
| 普通使用者（uat_user_a） | PASS：403 |
| 未知方法 | PASS：400，JSON-RPC -32601 |
| 工具註冊完整性 | PASS：18 個工具名稱與先前審計 `mcp_tools.json` 完全相同，且與 `mcp_server.py` 中 18 個 `name=` 註冊數相同，無缺漏 |
| 連線異常 | 無 |

說明：
- 未帶 `?project_id=` scope 時查 593 會回 403（預設空 scope，屬設計行為），我第一次探測因此看到 403，改帶 scope 後為 200；不是缺陷。
- #593／#596 的 `get_production_status` 回傳空的產線狀態（`project_id:null`，無分鏡），原因是這兩個為非產線 Canvas 專案；此項驗證的是權限與通道，不代表產線狀態有內容。
- 未呼叫任何寫工具，也未呼叫 `evaluate_shot_qc`／`production_*`。寫入預設拒絕未用實際呼叫驗證（避免違反本輪禁止項），僅以 tools/list 的 `writePermitted=false` 為證。
- 管理端無專用 MCP 設定頁（審計已記錄），不列為本項缺陷。

## 4. 六筆舊任務對照（KNIFE 02）

資料來源：UAT PostgreSQL（`default_transaction_read_only=on` 唯讀事務）＋ `GET /api/tasks/{id}`（以任務所有者帳號）。原始快照 `final-real-acceptance/evidence/old-tasks-before.json`（2026-12-12 00:05 +08），本輪證據 `final-nongen-closeout/old_six_api_readonly.json`。

| Task ID | 原始建立時間（UTC） | 原始狀態 | 現在狀態（DB＝API） | Provider／Engine | 輸入／輸出關聯 | 重複執行 | 覆蓋／遺失 | 判定 |
|---|---|---|---|---|---|---|---|---|
| 324 | 2026-12-09 17:18:14 | awaiting_poll | awaiting_poll（provider_status unknown） | local-video；`local-video:job_1a25bd01f68_00000000` | studio/tool_video，owner 709，無專案／分鏡；無 targets、無 result_payload | 否（created/started/submitted 各 1） | 否 | PASS |
| 325 | 2026-12-09 17:20:57 | awaiting_poll | awaiting_poll | local-video；`..._1a25bd29d66_00000000` | 同上，owner 709 | 否 | 否 | PASS |
| 471 | 2026-12-09 21:06:17 | cancel_requested | cancel_requested（cancel_requested=true） | local-video／sd-cpp-local；`..._1a25ca0e4e7_00000001` | owner 708；production project 590／shot_3；drama_project 590 | 否；取消事件 2 筆（`production.cancel_requested`、`task.cancel_requested`）各 1 次 | 否 | PASS |
| 473 | 2026-12-09 21:23:31 | awaiting_poll | awaiting_poll | local-video／sd-cpp-local；`..._1a25cb0ad3f_00000001` | owner 708；project 590／shot_4 | 否 | 否 | PASS |
| 475 | 2026-12-09 21:27:24 | awaiting_poll | awaiting_poll | local-video／sd-cpp-local；`..._1a25cb43a65_00000001` | owner 708；project 590／shot_5 | 否 | 否 | PASS |
| 477 | 2026-12-09 21:30:54 | pending | pending | 無（尚未派發）；無 provider_task_id | studio/tool_video，owner 709；僅 `task.created` 1 筆事件 | 否 | 否 | PASS |

交叉核對結果：
- 6 筆全部 `finished_at` 為空，`billing_charged_fen=0`，`result_payload` 皆為 null；無輸出資產被關聯到任何一筆。
- 5 個 `provider_task_id` 全站唯一，沒有重複 job；六筆任務在 2026-12-09 21:51 UTC 之後 **無任何新事件**，`updated_at` 也未變（最後更新 21:50:16–17）。
- 與先前審計 `db_final_readonly.json`（2026-12-10）及 `old-tasks-before.json`（2026-12-12 00:05）的狀態逐筆一致；本輪未取消、重試、重排或恢復。
- API 邊界：匿名 401、其他使用者（uat_user_b）查他人任務 404。
- 事件數量大（324：1222、325：1168 筆，其中 `upstream.request.failed` 605／578 筆）來自 `awaiting_poll` 期間的輪詢嘗試，`task.submitted` 僅一次，因此不是重新提交。這是對事件序列的解讀，不是對上游日誌的直接證實。

需註記的既有現象（非本輪造成，未修改）：
- 五筆已派發任務的 `task_steps.status` 仍是 `submitting`、step 的 `provider_task_id` 為空，而 TaskRun 已是 `awaiting_poll`／有 provider_task_id；step 的 `updated_at` 停在當時，表示是當時 Scheduler 停止前的狀態不一致，並非被覆蓋。
- 六筆任務**不是**在上游已確認完成或失敗的狀態；它們仍是未結案的歷史任務，上游 job 實際狀態無法在不啟動 Poller 的前提下確認。

另外觀察（與六筆任務無關）：`task_runs` 總數由先前審計基線 63（max 478）變為 **65（max 480）**。新增兩筆都是使用者 707 的文字任務，不屬本收尾輪、也不是我建立：
- 479：drama/script_summary，lmstudio-local，failed，2026-12-11 10:17 UTC。
- 480：kepu/content_expand，lmstudio-local，succeeded，2026-12-11 16:52 UTC。
來源（使用者自行操作或其他工作階段）本輪無法確認，標為 **UNATTRIBUTED**；這兩筆不影響六筆對照結論。

## 5. #596 合成與匯出證據

專案 #596（Studio 獨立 UAT 專案；不在 `projects` 表，本輪未另外追查其資料表）。證據：`final-real-acceptance/evidence/non-generation-state.json`、`canvas-596.json`、`ui-results.json`、`checkpoint.json`。

- 輸入（**歷史 H3 影片，非本輪生成**）：task 465 → asset 36（VP8/Opus，832×480，3.049 s，8,690,050 B，SHA256 `09470f17…56e00a`）；task 467 → asset 37（3.049 s，9,478,202 B，SHA256 `365acfde…de98f`）。
- 合成：正式平台 API，CPU libx264／AAC、兩執行緒，沒有 AI。成片 asset 38 `拼接成片.mp4`。
- 注意：首次 compose 回 `媒体处理服务缺少 FFmpeg/FFprobe`；僅透過既有 admin API 修正 UAT 的 FFmpeg／FFprobe 可執行檔路徑（`ENV-02`），未改 Provider、帳號、錢包或其他設定；之後 compose 成功。
- 輸出：h264／aac，832×480，**6.098 s**（QC 量測 6.083 s，146 frames，24 fps，frame_decoded=true），1,664,296 B。
- QC：`qc_status=PASS`，valid=true。
- Canvas：v2 儲存並重載，document SHA256 `4cb40515…1d3c80`；重載未觸發隱性生成（UI-04）。
- Studio JSON 匯出 SHA256：`b1ac42ee0f7ca9d27c57f822f2660b83eb6cdd30382ba7d326f635edb0e7c853`（Studio 匯出為 JSON，不是 ZIP）。
- 既有 kepu ZIP 路由完整性（取自既有完成專案 2，不是新 H3 ZIP）：430b9e5f428db9f227b1296d211300f7174c006713c06fd0884dc57ab0911509。

## 6. SHA256

| 物件 | SHA256 |
|---|---|
| #596 成片 `拼接成片.mp4`（asset 38） | `8b74b2ca991fef5b515f748ee0c7dabec10a80b08193941d663f84accf6da8af` |
| 5173 私有下載後（UI-02） | `8b74b2ca991fef5b515f748ee0c7dabec10a80b08193941d663f84accf6da8af`（與成片一致） |
| Studio JSON 匯出 | `b1ac42ee0f7ca9d27c57f822f2660b83eb6cdd30382ba7d326f635edb0e7c853` |
| 歷史輸入 task 465 | `09470f178f3fd436916617a9863c9819d4c9d8ac283a2c0837de8c7d1f56e00a` |
| 歷史輸入 task 467 | `365acfde1859821e422e14451994eb22476df6255fec5fa40ad836cd3e3de98f` |
| UAT 備份（PRE-02） | `88919e616f276cf3f8bb8099542075daf31b058029081e2bf15f5d32e0e6781c` |

## 7. 真實前端播放及私有下載

- UI-01 PASS：真實 5173 以 `HTMLVideoElement` 播放 CPU 合成成片，播放時間推進（輸入為明確標記的歷史 H3 檔）。
- UI-02 PASS：經 5173 私有下載，檔案 SHA256 與成片一致。
- UI-03 PASS：Studio JSON 匯出。
- UI-04 PASS：重載後 Canvas 完整，無隱性生成。
- 截圖：`final-real-acceptance/evidence/canvas-after-reload.png`。

## 8. 尚未完成項目

`docs/FILMPRINT_FULL_PRODUCT_UAT_AUDIT.md` 中仍存在：
- **BLOCKED**：Marketplace 全部入口（服務端能力停用，未改開關）、原專案 #377／#592 owner 重現、帳號／密碼／調帳／支付、Provider／運算來源實際切換、Workflow 新建審核。
- **NOT RUN**：音色綁定、圖片估價、Studio 文本正文富文字、Studio 生成歷史抽屜、批次 ZIP 與其他匯出變體、`/studio/sessions/:id`、外站「程式碼生影片」、團隊詳情與財務逐筆。
- **審計時記錄為 FAIL**：協作即時連線（WebSocket 1013）、#594 全域設定 pending 狀態顯示、模型來源 default 同步；BUG-006（Studio 私有媒體預覽）：#596 的真實 5173 播放／私有下載已通過，但其修復是否由 `2baf2a1` 引入本輪未追查；其餘 FAIL 項未在本收尾輪重新驗證。
- 後端「無 PG 環境」那次的 4 個 error 由 PG 補測取代，但未在同一次全量執行中合併重跑（依指示不重跑大型套件）。
- 六筆舊任務仍是未結案狀態；是否清理需使用者決定。
- 工作樹有一處未提交的測試修改 `frontend/tests/printfilmStudioComposer.test.mjs`（mock 補 `default_model`），本輪未納入提交，需另行決定。

## 9. 實際生成尚未驗收（明確聲明）

**本輪沒有任何新模型生成。** #596 成片是 CPU FFmpeg 把兩段 **2026-12-10 的歷史 H3 影片**拼接而成，只驗證合成、QC、播放、下載、匯出與 Canvas，**不代表 H3／ComfyUI／LM Studio 本輪生成能力已通過**。圖片、影片、音訊、Agent、Previs、產線派發／重試、GPU 壓力均為 DEFERRED_GENERATION。

## 10. 最終 Git 狀態

見提交後的交付摘要（本報告為唯一納入提交的檔案）。未提交的既有項目：`frontend/tests/printfilmStudioComposer.test.mjs`（modified）、`backend/static/mock/audio_47c0627d.mp3`、`docs/FILMPRINT_FULL_PRODUCT_UAT_AUDIT.md`、`docs/FILMPRINT_ROUND_03_FINAL_ACCEPTANCE.md`、`docs/FILMPRINT_ROUND_03_FREEZE_DIAGNOSTICS.md`（untracked，保持原樣）。

## 證據索引（本機，gitignored）

- `.work/real-machine/final-nongen-closeout/`：`mcp_status.py`、`mcp_final_status.json`、`mcp_scoped_readonly.json`、`old_six_api_readonly.json`
- `.work/real-machine/final-real-acceptance/`：`checkpoint.json`、`evidence/`、`logs/`
