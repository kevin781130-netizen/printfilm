# PrintFilm Universal Director — 開發企劃與待修清單（備份）

> 最後整理：2026-12-05（Asia/Taipei）
> Repository：\`kevin781130-netizen/printfilm\`
> 開發分支：\`universal-director\`
> 備份時分支 HEAD：\`8e7fc2cfac51e553b10356ceaee4bb347926e4e8\`
> 備份時 upstream main HEAD：\`82a8539fdc6db1dc27075f959d33e16158c0b4c2\`
> 本文件是跨階段的產品企劃與待辦備份；具體實作契約仍以本目錄各 UNI 文件及程式碼為準。

## 1. 產品目標

以 PrintFilm Fork 為通用導演台的產品底座，最大化沿用原有成熟能力，避免重新開發已存在的功能。主線創作流程固定為：

**生圖 → 分鏡 → 3D 預演 → 影片生成**

目標是讓文字 Agent 可以透過受控工具鏈操作整個創作流程，讓本地模型、雲端 API、原生生成引擎及未來新模型都能接入同一套導演台。

目前以 **MiniMax H3** 作為優先開發與驗收參考模型；H3 是當前第一個目標，不是永久架構鎖定。未來 MiniMax H4 或其他模型推出時，應優先透過模型包替換或新增受信任 Adapter 接入，不應重做導演台 UI、專案系統或 Agent 核心。

## 2. 已確認的架構原則

1. **Fork 優先、最大化復用**：PrintFilm 現有專案/資產儲存、畫布、Agent 工具註冊、分鏡、模型路由、任務執行、生成歷史及媒體交付能沿用就沿用，只做必要微調。
2. **模型與引擎解耦**：模型權重、模型家族、推理引擎、API 協定、產品 UI 分層；模型包是資料，不是可執行外掛。
3. **ComfyUI 非必要底座**：保留 ComfyUI 作為可選 Workflow Adapter；同時允許原生本地引擎、官方 SDK、OpenAI-compatible API 及其他受信任 Provider Adapter。不能要求使用者為了換模型而操作複雜 ComfyUI 介面。
4. **本地優先、雲端保留**：支援 LM Studio 等本地 OpenAI-compatible 文字模型；保留明確設定的雲端 API 能力。不得把系統綁死在私人 TokenFree 帳號或單一供應商，也不得在本地失敗時暗中改走雲端。
5. **H3 優先但不綁死 H3**：先以 H3 完成第一個端到端生成與驗收；H4 或其他模型以模型包、能力描述及必要 Adapter 擴充。
6. **單一責任來源**：不另建第二套 Scheduler、Agent Engine、Canvas、Logical Model Router、Task Runtime、GPU Owner 或資產資料庫。
7. **Agent 受權限約束**：文字模型只可呼叫已註冊、已授權、經參數驗證的工具；不執行模型包提供的任意程式碼。
8. **可驗收而非只看介面**：Mock 測試、API 可連線、模型實際推理、GPU 實機生成、檔案交付是不同驗收層級，不能互相冒充。
9. **保護上游同步能力**：在 Fork 開發分支實作；先同步 upstream main，再在開發分支整合與驗收。禁止 force push，不直接改 upstream main。

## 3. 主工作流規格

| 階段 | 主要工作 | 必須保留的資料與驗收 |
|---|---|---|
| 1. 生圖 | 文字/參考圖生成角色、場景、道具及視覺素材 | 模型包、提示詞、參考素材、生成參數、版本及輸出檔案 |
| 2. 分鏡 | 把故事與資產組成鏡頭、場景、角色及連續性設定 | Shot ID、角色/場景/資產引用、順序、時長、提示詞及版本 |
| 3. 3D 預演 | 以場景、角色/道具、鏡頭、動作及攝影機建立可檢視的預演 | 可重開的 3D 場景/預演產物、鏡頭參數、資產映射及版本 |
| 4. 影片 | 將分鏡及預演資料送到選定的影片生成 Provider | 任務 ID、模型/Adapter 版本、輸入引用、輸出影片、媒體驗證及重試紀錄 |

- 依使用者指定的主流程串接，不把 3D 預演當成孤立展示頁。
- 每個階段都要保存可追溯的輸入、輸出及版本；上游資產變更時，標記下游結果過期，不能假裝仍然有效。
- 允許單鏡重生成、續跑及重新開啟專案；不得因單鏡失敗而無條件重跑整個專案。
- 先沿用 PrintFilm 現有畫布、Shot/Asset 工具及 scene3d 能力；只有實際缺口才增加 3D 功能。
- 3D 軟體或渲染器採可替換整合，不讓單一 Blender、Godot、Three.js 或其他工具成為整個產品的硬依賴。

## 4. 模型資料夾與模型包規格

模型按能力分類，沿用既有 Model Pack Discovery，不讓使用者每次換模型都重新設定複雜介面。

建議的模型根目錄分類：

~~~text
models/
├── LLM/
├── Image/
├── Video/
├── 3D/
├── Audio/
├── Vision/
├── Components/
│   ├── LoRA/
│   ├── VAE/
│   ├── TextEncoders/
│   ├── ControlNet/
│   ├── Tokenizers/
│   ├── Embeddings/
│   └── Adapters/
├── Upscale/
└── Interpolation/
~~~

- 模型根目錄必須可設定；可直接引用既有模型磁碟路徑，不複製大型權重。
- 每個模型包以 \`modelpack.json\` 描述 schema version、model ID/revision、family、architecture、capabilities、元件相對路徑、必要性、相依關係及檔案 hash。
- LoRA、VAE、Text Encoder、ControlNet 等是元件，不應錯誤地當成可獨立推理的完整底模。
- 同架構且 Adapter 相容時，換模型包/權重及設定即可；遇到新架構或新協定時，只增加受信任 Adapter，不重做 UI 或主工作流。**不能保證所有新模型都只換單一權重檔就能運行**，必要元件與推理引擎仍須符合模型規格。
- 模型包不得載入或執行任意 Python/JS 程式碼；不自動下載大型權重、不自動信任遠端程式碼。
- 狀態至少區分：DISCOVERED、ADAPTER_REQUIRED、MISSING_COMPONENTS、UNSAFE_PATH、INCOMPATIBLE、NOT_VERIFIED、READY。只有完成能力專屬實機 Smoke Test 才可標記 READY。

詳細規格：[\`UNIVERSAL_DIRECTOR_MODEL_PACKS.md\`](./UNIVERSAL_DIRECTOR_MODEL_PACKS.md)。

## 5. Provider / 推理引擎接入策略

使用統一 Provider Adapter 邊界，依精確的 \`protocol + api_format + capability\` 選擇實作。

| Provider 類型 | 定位 | 狀態 |
|---|---|---|
| LM Studio / OpenAI-compatible 本地文字模型 | 本地 Agent 文字推理 | Adapter 已接入；實機推理待驗收 |
| 雲端 OpenAI-compatible 文字 API | 保留雲端模型選擇能力 | Adapter 已接入；真實 API 驗收待完成 |
| MiniMax H3 | 第一個優先生成/整合目標 | 現有策略/契約可沿用；本地或 API 實際生成路徑仍須逐項驗證 |
| MiniMax H4 / 未來模型 | 後續模型替換目標 | 尚未接入；依相容架構換包，否則新增 Adapter |
| 本地 Image / Video 引擎 | 不經 ComfyUI 的直接生成路徑 | Adapter 尚待開發及實機驗收 |
| ComfyUI | 可選 Workflow Adapter，不是產品必要底座 | 保留相容接入，不綁定主架構 |
| 其他雲端 Provider | 依能力新增 Adapter | 尚待逐項接入 |

Adapter 只負責供應商協定、能力描述、提交/查詢/取消及結果正規化；既有 PrintFilm Task Runtime、排程、計費、GPU Lease、專案/資產身份及交付流程仍是唯一權威。

詳細規格：[\`UNIVERSAL_DIRECTOR_PROVIDER_PROTOCOL.md\`](./UNIVERSAL_DIRECTOR_PROVIDER_PROTOCOL.md) 及 [\`UNIVERSAL_DIRECTOR_OPENAI_TEXT_ADAPTER.md\`](./UNIVERSAL_DIRECTOR_OPENAI_TEXT_ADAPTER.md)。

## 6. Agent 與 MCP 控制規格

- 優先沿用 PrintFilm 現有 Agent Runtime、Tool Registry、權限檢查、參數驗證及多輪工具執行流程。
- 預期循環：文字模型輸出工具呼叫 → PrintFilm 驗證權限與參數 → 執行既有工具 → 回傳工具結果 → 模型繼續推理 → 完成任務。
- LM Studio 本地文字模型及雲端文字模型應共用同一套工具執行權限與任務生命週期。
- MCP 作為可選的外部工具接入/暴露協定：預設唯讀，寫入操作必須明確授權並限制在專案範圍；內部 Agent 與 MCP Client 共用相同服務及權限來源。
- 不因 MCP 再建第二套 Agent、Task Runtime 或權限系統。
- 目前 Provider Adapter + Agent 多輪 Mock SSE 整合測試已通過；真實 LM Studio 驅動工具操作及 MCP 外部 Client 驗收仍未完成。

## 7. 分階段開發與待修清單

狀態：`DONE` 已完成程式/測試；`CI_PASS` CI 通過但不代表實機；`LIVE_PASS` 已完成實機驗收；`EXTERNAL_BLOCKED` 缺外部服務/硬體/金鑰條件，不得偽裝完成。

| ID | 項目 | 狀態 | 待辦/驗收 |
|---|---|---|---|
| P0 | Model Library 整合收斂 | DONE / LIVE_PARTIAL | 動態多模型 Catalog、大小寫衝突與 1 MiB 拒絕、saved default 重啟持久化及本機 `lms ls --json` 掃描（9 模型）已驗證；全新 GGUF 放入 Inbox 實機匯入待補 (`EXTERNAL_BLOCKED`) |
| UNI-01 | 本地文字模型與雲端文字路由解耦 | LIVE_PASS (Local) / EXTERNAL_BLOCKED (Cloud) | RTX 5090 本機 LM Studio (`qwen4-35b-a3b-uncensored`) 實機探測、非串流、SSE 與 Agent 工具循環已通過 (`1 passed in 48.18s`)；雲端 API 實機待提供金鑰 |
| UNI-02A | Model Pack Discovery | DONE | 保持 manifest、安全路徑、元件檢查與 hash 驗證 |
| UNI-02B | Trusted Strategy / Architecture Adapter Registry | DONE | 已註冊 `LocalAIImageModelAdapter` 與 `LocalVideoModelAdapter`；未知架構 Fail-Closed 回報 `ADAPTER_REQUIRED` |
| UNI-02C | Provider Adapter Protocol | DONE | 維持精確匹配、Fail Closed、憑證隔離及既有 Task Runtime 權責 |
| UNI-02D | OpenAI-compatible 文字 Provider | LIVE_PASS (Local) | 已於 RTX 5090 本機 LM Studio 實機通過非串流與 SSE 串流驗證 |
| UNI-02E-A | Agent ↔ Provider 多輪工具循環 | LIVE_PASS (Local) | 已於 RTX 5090 本機 LM Studio (`test_live_local_agent_acceptance.py`) 實機通過 `add_canvas_node` 多輪工具循環 |
| UNI-03A | LocalAI 本地 Image Adapter | DONE (PRE_REAL_MACHINE_READY) / REAL_MACHINE_ONLY (Live Image) | OpenAI Images API、正式路徑預設強制 `/models` 預檢 (`verify_readiness=True` 失敗回報 `MODEL_NOT_READY` 並釋放 Lease)、取消轉發與逾時 Fail-Closed 保留 GPU Lease (`MANUAL_RECOVERY_REQUIRED`)、Artifact PNG/解碼/SHA-256 驗證已完成；實機 RTX 5090 FLUX 生圖保留為實機驗收 |
| UNI-03B | 本地 Video Adapter | DONE (PRE_REAL_MACHINE_READY) / REAL_MACHINE_ONLY (Live Video) | **同步完成回應**（提交即回傳成品）終態結果經 `local_video_sync_results.py` 原子持久化，後續 poll／fetch 與重啟後均可交付同一份成品，不再 404；持久化失敗即釋放 Lease 並拒絕；`OpenAICompatibleVideoAdapter`、`SdCppVideoAdapter`（`sdcpp` 協議持久還原與 Schema 支援）、模糊狀態 (`error`/`timeout`/`timed_out`) 嚴格映射為 `unknown`、正式提交路徑強制 Model Readiness 預檢與落盤 ffprobe (`nb_frames`/`format_name`) + Frame Decode 驗證已完成；實機 RTX 5090 出片保留為實機驗收 |
| UNI-03C | GPU Residency / Engine Handoff & P2-01B-C / P2-05A | DONE (PRE_REAL_MACHINE_READY) / REAL_MACHINE_ONLY (VRAM Handoff) | `GpuLeaseManager` 完成跨進程原子鎖、Two-Phase WAL、單調 `state_revision`、存活 Peer Multi-Worker Recovery Barrier、嚴格 HTTP Hook 契約 (`ok===true` + `LOADED`/`UNLOADED`/`RELEASED` + ID 核對)、重啟 Residency 降級 `UNKNOWN` 與 `/status` 核實、`docs/ENGINE_CONTROLLER_PROTOCOL.md`、最小真實子進程 `LocalEngineController`（零平行 Scheduler/Lease）、Admin 顯式錯誤呈現與安全解除介面 |
| UNI-04A–D | 四階段短劇製作工作流 | DONE | `production_pipeline.py` + `director3d` 畫布節點與軟體 3D 預演渲染器已完成；**Final Convergence 修復**：`shot_id` 白名單 + resolve 後目錄邊界檢查（封堵 Previs 路徑越界）、Previs SHA256 變更使舊影片 stale 並存入 `previs_history`、`resume_production` 以 previs SHA256／分鏡修訂比對、`record_video_output(expected_previs_sha256/expected_storyboard_revision)` 拒收晚到舊版輸出；Stage 4 以 MCP `production_prepare_video`／`production_record_video` 正式接入 HTTP 端點（媒體檔限專案目錄內純檔名、強制 ffprobe QC）；`record_video_output` 已正式接入 `evaluate_shot_qc`（壞檔拒收 `VIDEO_QC_FAILED`、未探測標 `NOT_RUN`、`resume_production` 區分 `qc_complete`） |
| UNI-05 | 角色/場景一致性、QC、重拍 | DONE | `continuity_qc.py` 全部預設值改為 `NOT_RUN`、`evaluate_shot_qc` 預設 `require_media_probe=True`、補齊 `nb_frames`/`format_name` ffprobe 檢查與首幀解碼，正式接線至 `record_video_output`、`save_video_assets_from_result` 與 MCP `evaluate_shot_qc` |
| UNI-06A | MCP Server/Client 整合 | DONE | `mcp_server.py` 與 `POST /api/admin/mcp` 完成必填參數統一驗證（回 `-32602` 不爆 `KeyError`）、`tools/call` 僅輸出標準 `text` 內容區塊 + `structuredContent`（移除非規範 `type:json`）、`initialize` 協議版本協商（2025-06-18／2024-11-05）、`ping`、`notifications/*` 通知回 202、暴露 `evaluate_shot_qc` 工具、預設唯讀與顯式 `project_id` 隔離；Frontend 接入 `/api/capabilities/runtime-status` 權威狀態模組並納入 GitHub Actions CI |
| UNI-06B | 未來模型與上游同步 | DONE | 已驗證新增第二個相容 Video Architecture Adapter 無須重寫畫布或核心工作流；保留獨立開發分支未動 `main` |
| UNI-07 S1 | Production State Layer | DONE (Engineering) | `production_pipeline.py` 新增 Shot 級影片任務狀態 pending/generating/completed/qc_failed/failed/cancelled/stale：`mark_video_pending`（無 Previs 不得派發、同 Shot 同時僅一個進行中任務、相同 task_id 冪等）、`mark_video_generating`、`mark_video_failed`（終態不降級）、`record_video_output(strict=True)`（缺綁定即 fail-closed、須為已登記進行中任務、Previs/修訂綁定一致、QC 必須 PASS）；資產／Previs／分鏡修訂變更會把進行中任務標為 `stale` 並拒收晚到輸出；`resume_production` 回報 `in_flight_shots`/`qc_failed_shots`/`failed_shots` |
| UNI-07 S2 | 自動 QC 與 Canvas 回寫 | DONE (Engineering) / S3 pending | `services/production_writeback.py`（薄層，沿用 TaskRuntime/TaskRun/ProductionPipeline/evaluate_shot_qc/Canvas Codec，無新排程器或 QC 引擎）：executor `_complete_task`/`_fail_task`/`_fail_task_before_start`/`_mark_cancelled` 通知掛點（背景處理、例外隔離、不阻塞收尾與計費）+ `scheduler._tick` 週期補償；回寫在單一 PG 交易內完成文件 CAS（`document_version`）與 TaskRun 處理標記，失敗整體回滾並累計嘗試次數（上限 20 後 `giveup`）；`FOR UPDATE SKIP LOCKED` 防同任務雙 Worker；SQLite + 真實 PostgreSQL 16 驗證 15 項情境 |
| UNI-08 S3 | 正式影片派發 + Project Owner 計費歸屬 | DONE (Engineering) / S4 done | `printfilm_studio/production_dispatch.py`（REST 與 MCP 共用唯一服務）+ `production_routes.py`（`POST …/production/shots/{shot_id}/video` 202、`GET …/production/status`）+ MCP `production_dispatch_video`：專案權限（Admin 不自動取得）→ 確認 Project Owner（`DramaProject.user_id`，不存在或已關閉即拒絕）→ 行鎖 Canvas → 驗證 Shot／Previs SHA256 與檔案／分鏡修訂 → `prepare_video_generation` → 既有 `enqueue_generation`（I2V，Previs 為首幀）建立 TaskRun（`payload.production` = project_id/shot_id/task_id/previs_sha256/storyboard_revision/billing_owner_id/operator_user_id）→ `mark_video_pending` → 文件 CAS → 審計事件；同一交易，失敗整體回滾。計費沿用既有個人錢包流程，以 Project Owner 為主體（`requested_by`＝`billing_payer_user_id`＝Owner），Operator 另存於 payload 與 `production.dispatched` 事件；S2 回寫另驗證 `task_id`／`billing_owner_id` 與 TaskRun 一致。SQLite + 真實 PostgreSQL 16 完整鏈驗證 |
| UNI-09 S4 | 取消／重試／失敗恢復 | DONE (Engineering) / S5 done | `printfilm_studio/production_lifecycle.py`（REST 與 MCP 共用唯一服務）：`POST …/shots/{shot_id}/cancel`、`POST …/shots/{shot_id}/retry`（202）、`GET …/shots/{shot_id}/task`、`GET …/shots/{shot_id}/retry-eligibility`；MCP `production_cancel_video`／`production_retry_video`／`production_get_task_status`。**取消**沿用 `cancel_task_for_user` → scheduler `_claim_cancel_requests` → `ark.cancel_video_task`：僅「請求」取消，上游（GPU Lease 持有者）確認終止後才釋放租約、Shot 才 `cancelled`；非本地 Provider 無法確認上游終止 → 409 `UPSTREAM_CANCEL_UNSUPPORTED`；重複取消冪等；晚到結果不寫 Canvas；已產 Artifact 保留。**重試**（failed／qc_failed／cancelled／writeback giveup）：確認舊任務上游已終止（含「提交階段 5xx／429 但 GPU Lease 仍被保守保留」的情況→拒絕）、專案權限、Project Owner 錢包、Previs SHA256／分鏡修訂，建立**新** task_id（`attempt+1`、`retry_of`），沿用 S3 派發與 S2 自動 QC 回寫；`client_request_id` 重送回放不重複建立／計費。**失敗分類**（`classify_failure`）區分可／不可重試，`auto_retry` 恆為 False（成本與計費歸屬不自動重派）；回寫錯誤與嘗試次數保留（`writeback_error`／`writeback_attempts`）。修正 scheduler 取消路徑：已交棒 poller（`awaiting_poll`）的任務不再被殘留租約拖延取消。SQLite + 真實 PostgreSQL 16 驗證（47 案例） |
| UNI-10 S5 | 前端 Production 產線整合 | DONE (Engineering) / S6 pending | `frontend/src/features/printfilm-studio/production/`：`ProductionPanel`（工作台「更多」選單 →「影片产线」）顯示四階段（資產確認／分鏡／Director3D 預演／影片），顯示語意 NOT_STARTED/READY/RUNNING/COMPLETED/FAILED/BLOCKED 由 `productionModel.ts` 自後端真實狀態映射；Stage 4 接 S3+S4 正式 API（派發、任務狀態、QC、成片預覽、取消、重試、恢復、失敗詳情、上游／GPU 狀態），按鈕可用性取決於後端 `retry.eligible`／`retry.mode`；`productionController.ts` 負責輪詢、專案切換隔離、`client_request_id` 冪等與防回溯。**G9 修復**：`PrintfilmStudioPage` 舊 `/tasks/query` 輪詢不再處理 Production 管理節點（`video:`／`director3d:`／`shot:`／`asset:`、帶 `shotId`／`qcStatus`），避免 `qc_blocked` 被覆寫為 `completed` 並存回後端。後端僅加法：`GET …/production/status` 增加 `assets` 與 Shot 展示欄位（去除伺服器路徑）。階段 1–3 的寫入（確認資產、建立分鏡、生成 Previs）目前仍只有導演 Agent／MCP 路徑，UI 為唯讀顯示並明示。frontend 374 測試全過；後端使用者旅程 E2E（真實登入→派發→QC→回寫→重開→取消／重試／恢復）SQLite + PostgreSQL 16 |
| UAT-01 | Windows RTX 5090 實機驗收 | LIVE_PARTIAL | LM Studio + Agent 工具循環 + Model Library CLI 已實機通過；Local Video（`sd-server.exe` `:8090`）已於 FIX 03 經正式 Adapter 鏈實機出片並 QC PASS；LocalAI Image（`:8080`）實機與正式平台全鏈（Production 面板派發 → Canvas 回寫）出片待 S7 |
| UAT-02 | macOS 遠端控制/前端 | EXTERNAL_BLOCKED | 當前僅有 Windows 執行環境，無 macOS 測試機 |
| UAT-03 | 無 ComfyUI 主流程驗收 | DONE (Engineering) / EXTERNAL_BLOCKED (Live Media) | 核心工程已完全不依賴 ComfyUI；實機媒體生成待啟動 LocalAI / Local Video 服務 |
| UAT-04 | 新模型替換驗收 | DONE (Adapter Contract) | 已在 UNI-06 測試驗證第二個相容架構無須修改核心即可註冊並切換 |
| FIX 01–05 | RTX 5090 本地影片實機修復 | DONE / LIVE_PASS (sd-server Adapter 鏈) | Windows 檔名相容、`SdCppVideoAdapter` 真實引擎契約（`generating`、`result.b64_json`）、Provider task ID 以 SHA-256 命名 + ownership sidecar、依內容判定容器（MP4／WebM，VP8+PCM remux WebM+Opus）與前端下載副檔名；RTX 5090 + `sd-server.exe` 正式 Adapter 鏈實機出片、QC、Chrome 播放、GPU 釋放 PASS。見 `FILMPRINT_POST_FIX_AUDIT_REPAIR.md` |
| POST-FIX-AUDIT | 十項既有測試失敗根因修復 | DONE | 1 項產品缺陷（科普 Seedance 內建口播改旁白後沿用舊影片 → 寫回生成腳本並作廢該鏡影片，`backend/app/api/projects.py`）、9 項過時測試／Fixture；本機 PostgreSQL 16.16 回歸全綠。見 `FILMPRINT_POST_FIX_AUDIT_REPAIR.md` |
| FINAL-CONVERGENCE | 最終收斂與推送（2026-12-08） | DONE (Engineering) / S7 pending | 工作區全部已提交並推送；PostgreSQL 16.16 定向回歸（FIX 82、UNI-08–10 85、studio_tools 158、poller／hooks／QC 30、CI 37 檔 477／1 既有 skip）與 Frontend 394、`tsc -b`、build 全綠；憑證掃描 0 命中。待 S7：即時引擎任務的 VP8+PCM remux 與 ownership sidecar、PG 正式派發全鏈、真實 ProductionPanel 操作；Safari／iOS `EXTERNAL_BLOCKED`。見 `FILMPRINT_FINAL_ACCEPTANCE.md` §14 |

### Final Convergence（2026-12）已知設計邊界

- **GPU Lease TTL**：非 upstream-tracked 租約（如本地圖片）於 TTL 到期且 owner 存活時仍會被 `reconcile` 回收（防止 hung worker 永久佔用 GPU）；upstream-tracked 影片租約則一律保留直到上游終態確認。`GpuLeaseManager` 以 `_active_leases` 為唯一所有權來源，無獨立 `asyncio.Lock`，不存在「記錄移除但鎖未釋放」的狀態。
- **Stage 4 派發 → 自動 QC → Canvas 回寫（S1/S2/S3/S4/S5 已實作，S6 待做）**：正式派發入口為 `POST /api/printfilm-studio/projects/{id}/production/shots/{shot_id}/video` 與 MCP `production_dispatch_video`（共用 `production_dispatch.py`）；任務完成後由 `production_writeback.py` 自動 ffprobe／首幀解碼／SHA256／Previs SHA／分鏡修訂／Shot QC，PASS 才以文件版本 CAS 與 TaskRun 標記同交易回寫。取消／重試／失敗恢復的正式入口已由 S4 提供（`production_lifecycle.py`）。前端入口已由 S5 提供。**尚未涵蓋**：階段 1–3 的 REST／UI 寫入入口、真實 RTX 5090 影片生成驗證。MCP `production_record_video` 手動路徑維持原行為（非 strict）。
- `resume_production.complete` 表示產線階段齊備，`qc_complete` 才表示全部影片通過 ffprobe/解碼 QC；正式 MCP 寫入路徑不接受僅有 URL 的影片。

### UNI-03A 技術選型與接線

- 第一個本地圖片執行服務採用 **LocalAI**，PrintFilm 只接它的 OpenAI-compatible `/v1/images/generations` API；不把 ComfyUI、Docker 或 TokenFree 設成必要依賴。
- LocalAI 官方文件列出 Stable Diffusion.cpp（`stablediffusion-ggml`）與 Diffusers 兩種圖片後端；參考圖欄位 `ref_images` 依模型能力而定，Flux Kontext 是官方示例之一。
- PrintFilm 專用路由：channel ID `localai-image`、protocol/api_format `openai/openai`、capability `image`。必須由管理員明確建立，沒有本地失敗轉雲端的隱式 fallback。
- Model Pack 受信任架構 ID：`localai.stablediffusion-ggml`、`localai.diffusers`；僅建立策略，不載入權重、不執行模型包程式碼。
- CI/Mock 通過不代表本地引擎可載入模型。Runtime compatibility 維持 `NOT_VERIFIED`，直到最後 RTX 5090 實機測試。

官方技術文件：[LocalAI Image Generation](https://localai.io/docs/models/capabilities/vision/image-generation/)；[LocalAI Diffusers / Image Generation](https://localai.io/docs/features/image-generation/)。

## 8. 目前已知驗收證據

- 開發分支：\`universal-director\`。
- 備份時 HEAD：\`8e7fc2cfac51e553b10356ceaee4bb347926e4e8\`。
- 上游 main：\`82a8539fdc6db1dc27075f959d33e16158c0b4c2\`；本次只會新增文件，不修改 main。
- UNI-02E-A 的相容性修復已恢復 \`MAX_RESPONSE_CHARS\` 匯出，避免 Agent streaming 匯入失敗。
- GitHub Actions：[run 47387990167](https://github.com/kevin781130-netizen/printfilm/actions/runs/47387990167) 通過：Backend focused regression **125 passed**；Admin tests **PASS**；Production build **PASS**。
- 這是 Mock/CI 驗證，不等於真實模型推理、RTX 5090 生圖/影片或 MCP 實機驗收。
- UNI-03A LocalAI Image Adapter：commit `580b0f85950ba3318109a054ae70fa9717943518`，修正 commit `28d84ddee2cf56bc69c3af1e908f78df1e77aeda`；GitHub Actions [run 47563662920](https://github.com/kevin781130-netizen/printfilm/actions/runs/47563662920) 通過：Backend **136 passed, 1 skipped**；Admin tests 與 production build **PASS**。唯一 skip 為真實 LM Studio/本地推理驗收，依使用者要求延後至全部工程完成後。

## 9. 開發執行順序

1. 完成 UNI-03A LocalAI Image Adapter 的 CI 與既有資產/畫布交付整合。
2. 實作本地 Video Adapter，完成 durable task submit/poll/cancel/resume、媒體 Probe 與失敗清理。
3. 完成單一 GPU Owner、GPU Lease、模型載入/釋放與 Image/Video handoff。
4. 串接既有資產/分鏡到 3D 預演，再到影片生成，確保資料及版本可追溯。
5. 完成角色/場景一致性、QC、定向重拍。
6. 接入 MCP，讓外部 Client 與內部 Agent 共用同一套權限及工具執行鏈。
7. 用第二個不同模型/版本做替換驗收，證明新模型可透過模型包/Adapter 擴充。
8. **最後統一執行實機 UAT**：LM Studio、LocalAI Image、Local Video、GPU handoff、Windows RTX 5090、macOS 遠端控制、無 ComfyUI 與第二模型替換。

## 10. 明確不做

- 不重寫 PrintFilm 已成熟的專案、畫布、Agent、任務、資產及計費系統。
- 不強制安裝或使用 ComfyUI。
- 不把 MiniMax H3 寫死成唯一模型，不假設 H4 可直接以同一權重格式載入。
- 不為每個新模型重做 UI、專案流程或 Agent。
- 不建立第二套 Scheduler、Agent Engine、Router、Task Runtime 或 GPU Manager。
- 不提交模型權重、API Key、私人 Token、私有程式碼、個人機器路徑或未授權第三方資產。
- 不把 Mock 測試、CI 通過或 API Probe 宣稱為實機生成成功。

## 狀態更新（2026-12-09，本機 AI 引擎收斂）

以下為新增狀態，不修改上方既有結論。詳見 [FILMPRINT_AI_ENGINE_FINAL_ACCEPTANCE.md](./FILMPRINT_AI_ENGINE_FINAL_ACCEPTANCE.md)。

| 項目 | 狀態 | 說明 |
|---|---|---|
| ComfyUI 可選 Workflow Adapter | PASS（Controller 層實機） | Managed／External Driver、ProviderAdapter、Workflow Registry；ComfyUI 仍是可選底座，不是必要依賴 |
| LoRA 推論注入 | PASS（ComfyUI，單一 LoRA 實機） | 能力閘門取代全域拒絕；其他引擎（含 H3 sd.cpp）仍明確拒絕 |
| Neko Workflow 匯入 | PASS（fail-closed 包裝與測試） | 管理端匯入 UI 尚未實作 |
| TaskRun 層級 ComfyUI／S7 | BLOCKED | 需管理員建立 `localai-image`（protocol=comfyui）渠道 |
| H3 sd.cpp 常駐 | BLOCKED | 本日可用 RAM 不足（需約 40.9 GB） |
| ComfyUI 影片 | BLOCKED | 無相容權重 |

## Round 02 更新（2026-12-09）

| 項目 | 狀態 |
|---|---|
| ComfyUI 參考圖 SSRF、輸出隔離、冪等與租約安全 | 完成（SEC-01～03） |
| Workflow 節點信任（雲端 API 節點拒絕、自訂節點白名單） | 完成（SEC-04） |
| 管理端 Workflow 匯入／審核／版本／啟用、任務建立時鎖定版本 | 完成（工程；瀏覽器未走過） |
| 模型庫狀態機（證據帳本）與可配置／可派發分離 | 完成（ComfyUI 路徑） |
| 多 LoRA 前端（順序、強度、停用、相容性、還原） | 完成 |
| H3 常駐根因（Windows 保留連接埠）與 Controller 預檢 | 完成；H3 改用 18090 |
| **仍待辦** | sd.cpp 引擎的 Model State 收集器、影片 INFERENCE_VERIFIED、TaskRun／S7 實機（需管理員）、ComfyUI 影片（需權重）、WebSocket 進度、LM Studio 納入 GPU Lease、ComfyUI 輸出下載大小上限 |

詳見 [FILMPRINT_FINAL_CONVERGENCE_ROUND_02.md](./FILMPRINT_FINAL_CONVERGENCE_ROUND_02.md)。
