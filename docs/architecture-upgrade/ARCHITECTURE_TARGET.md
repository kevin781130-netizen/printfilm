# PHASE 00 — ARCHITECTURE_TARGET（目標系統架構）

日期：2026-12-16｜基準：e37a6d22。本文件定義升級目標拓撲；其中 MCP Phase 1 已於平行分支（`feat/filmprint-mcp-phase1-20261216`，自 424af36 分出）實作一部分，合併路徑見 DEPENDENCY_GRAPH。

## 1. 目標拓撲（控制面 → 執行面）

```
DS Bot（使用者入口／編排）
  └─ DSH MCP Client（streamable-http；serverName=filmprint；工具命名 mcp__filmprint__<tool>）
       └─ /api/agent/mcp（新增 Agent 專用入口：scoped service identity，非 Admin JWT）
            └─ Unified Production Tool Registry（單一註冊表：18 工具＋13 Resources＋嚴格權限分級）
                 └─ FILMPRINT Backend 五大權威（見 §2）
```

### 1.1 接入層（目標態）

- **DSH 0.3.0-rc.2 相容性**（W196 實查）：`transport: "streamable-http"`；工具命名 `mcp__${serverName}__${rawName}`；`maxInstructionBytes` 預設 32768；`toolCallTimeoutMs` 預設 60000 可調高（render/record 類建議 300000)；`toolLoading` 支援 eager/on-demand。FILMPRINT 端為無 session、恆回 JSON 的 tools-only 子集（`mcp_server.py:727,734,760`），協議層可直接註冊連通；**錯誤以 HTTP 200＋JSON-RPC body 承載**為穩固整合前提（現行路由以 HTTP 400/403/500 承載，見 RISK_REGISTER R-04)。
- **專用入口**：新增 `/api/agent/mcp`，採雜湊儲存的 Agent Service Identity（scopes：read/write/generate 三級、專案集合綁定、可吊銷、逐 token 限流），廢除現行以 query 自述的 `allow_write` 與 Admin JWT 直寫 profile 的過渡做法（安全設計源自 W194、相容判定源自 W196）。既有 `/api/admin/mcp` 保留給人工營運面（JWT＋role=admin），agent token 一律拒絕存取 admin 非 MCP 路由。
- **註冊表**：Unified Production Tool Registry 以 `mcp_server.py` 的 `MCP_TOOLS`（18 工具）為單一註冊源，Phase 1 已補標準 annotations（readOnlyHint/destructiveHint/idempotentHint/openWorldHint）、outputSchema、SERVER_INSTRUCTIONS 與 Generate Scope 閘門；Phase 2 再填 13 支真實 Resources（底層資料 11/13 已存在，`qc/policy` 與 `errors/catalog` 須先收斂常數，見 W194）。
- **權限分級**：read＝唯讀工具＋resources；write＝畫布 mutating（upsert/confirm/create_shot/record）；generate＝dispatch/retry/render_previs/retake（額外 scope＋預算檢查）。刪除類操作不開給 agent。

## 2. Backend 五大權威（權威歸屬見 COMPONENT_OWNERSHIP）

| # | 權威 | 唯一模組 | 對外契約 |
|---|---|---|---|
| 1 | 任務與排程 | TaskRun（`models_tasks.py`）＋Scheduler（`services/tasks/scheduler.py`） | 提交/輪詢/取消/重試同一狀態機（`production_lifecycle.py`） |
| 2 | GPU 與引擎 | GPU Lease（`services/gpu_lease.py`）＋Engine Controller（`services/engine_controller.py`）＋Runtime Drivers（`engines/runtimes.py`) | 串行持有、VRAM 遙測、卸載確認（§3） |
| 3 | 角色身份 | Character Identity Service（`services/drama/character_identity.py`）＋Reference Manifest（`reference_resolver.py`／`identity_reference_runtime.py`) | 三域共用解析；發送前覆核摘要 |
| 4 | 模型/引擎/工作流登錄 | Model Registry（`media_models/registry.py`＋`model_settings.py` RoutingSnapshot）、Engine Registry（`engines/registry.py`）、Workflow Registry（`comfyui/workflow_registry.py`，APPROVED＋hash 驗證） | 七態證據帳本（`services/model_state.py` CURRENT/STALE/UNCONFIRMED）為 freshness 骨幹 |
| 5 | 計費與稽核 | Billing（`services/billing/`）＋新增 `agent_audit_log`（目標態，append-only） | 費用歸專案擁有者；工具呼叫 allow/deny 全記錄 |

## 3. RTX 5090 32GB 串行調度原則

1. **單 GPU 單一大型模型常駐**：任一時刻僅一個重型 Runtime 持有 VRAM；切換必須先經 Engine Controller 卸載並以 nvidia-smi 覆核釋放（`engine_controller.py:456,484,897`「等待驅動回收」邏輯），未確認釋放不得啟動下一個。
2. **VRAM 閘門**：Manifest 宣告 `min_vram_gb/recommended_vram_gb`（`engines/manifest.py:168-169`；H3 FL2VA min 24/rec 32，`minimax-h3-fl2va.json:108-109`，註記「RTX 5090 32 GB 實測需開啟 --max-vram」），選型時回 `VRAM_UNKNOWN/VRAM_INSUFFICIENT`（`model_selection_policy.py:87-90`），不得硬啟。
3. **DAG 互斥編排**：LLM→Image→Video→Audio→Vision 依依賴串行推進（roadmap `:102`)，輕量視覺 QC 可 CPU 執行、重型模型互斥；每階段 checkpoint 可續跑，超時不得重複購買生成（先取回原成果，見 ARCREEL_GAP_MATRIX #3)。
4. **誠實能力揭露**：引擎不支援的能力（如 sd.cpp 無角色參考圖輸入，`identity_reference_runtime.py:44-45`)於建單時拒絕並回原因，禁止靜默降級。
5. **外部/Runtime 模式區分**：ComfyUI 受信任身分啟動前覆核 SHA256（`runtimes.py:188`）；External 模式僅健康檢查不啟停程序（`runtimes.py:190`)。LM Studio 無專屬驅動，僅走通用 OpenAI 相容路徑（目標態維持）。

## 4. 與現行基線的差距（合併目標）

| 差距 | 現行（e37a6d22） | 目標 |
|---|---|---|
| MCP 入口 | `/api/admin/mcp`＋Admin JWT＋query `allow_write` | `/api/agent/mcp`＋scoped identity 三級 scope |
| MCP 協議面 | tools-only、resources 回 -32601（`mcp_server.py:760`) | Phase 1 空列表＋instructions/annotations；Phase 2 真實 Resources |
| 視覺 QC | 無（僅契約 QC） | 獨立 visual verdict（PASS/FAIL/REVIEW_REQUIRED/NOT_RUN/BLOCKED，標模型/版本/信心） |
| Autopilot | 無（人工逐階段，agent runtime 明示等待） | 有界授權：專案/模型/最大費用/重試數/時間上限，pause/resume/cancel |
| 匯出 | 三域合成、studio 缺位、無釘選契約 | 統一 assembly/export＋釘選版本；專案封裝匯入驗證 |
