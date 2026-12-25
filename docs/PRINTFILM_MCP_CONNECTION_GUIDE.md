# PRINTFILM MCP 接入指南（printfilm-universal-director）

本指南描述既有 MCP Server 的接入方式；不引入第二套任務系統。實作：`backend/app/printfilm_studio/mcp_server.py`、`backend/app/api/admin/mcp.py`。

## 1. 連線資訊

| 項目 | 值 |
|---|---|
| Transport | Streamable HTTP（單一 `POST`，JSON-RPC 2.0；通知回 202） |
| URL | `http(s)://<後端主機>:8000/api/admin/mcp`（生產經反向代理為 `https://<網域>/api/admin/mcp`） |
| Server Name / Version | `printfilm-universal-director` / `1.0.0` |
| Protocol | `2025-06-18`（亦接受 `2024-11-05`；未知版本回退為 `2025-06-18`） |

## 2. 認證與授權

- **認證**：`Authorization: Bearer <管理員登入 JWT>`。只有管理員帳號可用；無 Token／無效 Token → 401，非管理員 → 403。Token 請以環境變數或客戶端的密鑰機制提供，**不要寫入文件或版本庫**。
- **預設唯讀**：不帶 `allow_write` 時，所有寫入類工具回 `MCP_WRITE_FORBIDDEN`。
- **明確寫入**：URL 加 `?allow_write=true`。
- **專案範圍**：URL 加 `?project_id=<id>`；只有該專案可被工具存取，其他專案回 `MCP_PROJECT_FORBIDDEN`。
- **管理員不會自動取得專案權限**：Operator 即登入者本人，仍需是該專案成員／擁有者，否則 Not Found（跨用戶專案不可讀寫）。
- 回應與錯誤不包含 API Key、連線字串或堆疊。
- 錯誤以標準 JSON-RPC 信封回傳：`{"jsonrpc":"2.0","id":…,"error":{code,message,data?}}`（同時保留舊欄位 `detail`），HTTP 狀態：-32601/-32602 → 400，授權拒絕 -32003 → 403，內部錯誤 → 500。

範例（只讀、限定專案）：`http://127.0.0.1:8000/api/admin/mcp?project_id=123`；允許寫入：`…?project_id=123&allow_write=true`。

## 3. 工具清單（53 支註冊；下列為唯讀與核心寫入條目，完整清單以 `tools/list` 為準）

唯讀：`discover_models`、`check_model_adapter`、`get_provider_capabilities`、`get_gpu_lease_status`、`get_production_status`、`audit_continuity`、`evaluate_shot_qc`、`production_prepare_video`、`production_get_task_status`、`drama_get_turnaround_status`、`timeline_get_cut`、`timeline_list_cuts`、`get_phase_estimate`、`mv_audio_timeline_plan`（FP-2／W2473 S2 唯讀新增：三視圖狀態／時間軸 cut 讀取／時間軸列表／階段預算估算／MV 音訊節拍規劃）。
寫入（需 `allow_write=true` 與專案範圍）：`production_upsert_asset`、`production_confirm_asset`、`production_create_shot`、`production_render_previs_3d`、`production_dispatch_video`、`production_cancel_video`、`production_retry_video`、`production_record_video`、`production_targeted_retake`。

注意：`production_prepare_video` 的 `model_id` 使用 `discover_models` 回傳的 **`strategy_id`**（例如 `sd-cpp-local`），不是邏輯模型 ID（`local-video:sd-cpp-local`）。影片派發／取消／重試／狀態走與 REST 相同的 `production_lifecycle` / `dispatch_production_video`（共用 TaskRun、Canvas、GPU Lease、計費）。

## 4. 已驗證的客戶端

| 客戶端 | 狀態 |
|---|---|
| 官方 MCP Python SDK 2.3.0（Streamable HTTP） | **已驗證**：initialize、tools/list、ping、tools/call、錯誤內容可讀 |
| 原始 HTTP（JSON-RPC）協議測試 | 已驗證：版本協商、通知 202、未知方法 -32601、ping |
| Claude Code／Codex／VERA | **待驗證**（本輪未改動其設定）。理論上可用 HTTP MCP 設定並帶 `Authorization` 標頭；需自行以環境變數提供 Token |

Claude Code 範例（僅供參考，未於本輪驗證）：`claude mcp add --transport http printfilm "http://127.0.0.1:8000/api/admin/mcp?project_id=<id>" --header "Authorization: Bearer $PRINTFILM_TOKEN"`。

## 5. 本機部署限制與安全注意

- 僅限管理員 Token；Token 有效期依 `access_token_expire_minutes`，過期須重新登入。請勿把 Token 放進 URL。
- 預設只監聽本機；對外暴露須經 HTTPS 反向代理並限制來源。
- 寫入模式請限定單一專案，使用後改回唯讀。
- 影片派發會佔用單 GPU；H3 需約 49 GB 可用 RAM，資源不足時請勿派發（見驗收報告）。
- 本輪 MCP 實際工作流未派發真實 GPU 任務；派發／取消／重試的真實引擎驗證等待 H3 資源。
