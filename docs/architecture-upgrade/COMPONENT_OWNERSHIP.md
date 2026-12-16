# PHASE 00 — COMPONENT_OWNERSHIP（單一真相來源與唯一權威表）

日期：2026-12-16｜原則：每項權威僅一個寫入邊界；其餘模組只能引用、不得複製真相。總綱：路線圖 `docs/FILMPRINT_CHARACTER_IDENTITY_AND_PRODUCTION_ROADMAP.md:10`「不可另起第二套 Canvas、Asset DB、Agent Runtime、Scheduler、TaskRun、GPU Owner、Model Router 或計費系統」。

## 1. 權威歸屬表

| 權威 | 唯一持有模組（真實路徑） | 寫入邊界與鐵律 |
|---|---|---|
| TaskRun | `backend/app/models_tasks.py`；派發聚合 `backend/app/printfilm_studio/production_dispatch.py` | 所有渲染/生成任務的狀態唯一真相；`task_id` 與 previs_sha256/storyboard_revision 綁定驗證（`production_dispatch.py:180-194`） |
| Scheduler | `backend/app/services/tasks/scheduler.py` | 全域排程唯一入口；電影/漫劇/短片三域共用，不另建佇列 |
| GPU Lease | `backend/app/services/gpu_lease.py`；聚合點 `backend/app/services/engines/service.py:6` | 單 GPU 持有權唯一；引擎切換須經 Lease 卸載確認 |
| Engine Controller | `backend/app/services/engine_controller.py` | 程序生命週期與 VRAM 遙測唯一來源（nvidia-smi `:192`、卸載升級 `:456,484`）；Runtime Driver：`backend/app/services/engines/runtimes.py`（sd.cpp `:105`、OpenAI 相容 `:138`、ComfyUI `:184`） |
| Character Identity | `backend/app/services/drama/character_identity.py:1`（docstring 明示 Only this service writes protected metadata） | 角色／Look／綁定唯一寫入；儲存於 DramaAsset params（IDENTITY_KEY），Canvas 僅存綁定與快照（roadmap `:45`），禁止雙寫 |
| Reference Manifest（任務級） | `backend/app/services/drama/reference_resolver.py`（attach `:193-203`／verify `:169-190`）；發送層 `backend/app/services/identity_reference_runtime.py` | 三域（studio/drama/kepu）共用解析（`reference_resolver.py:66-99`）；短效簽名 URL 不落庫 |
| MCP Server | `backend/app/printfilm_studio/mcp_server.py`（工具定義 `:95-386`、initialize `:727`）；路由 `backend/app/api/admin/mcp.py` | 18 工具單一註冊表；Phase 1 強化於平行分支進行中，合併後仍單一註冊表（見 ARCHITECTURE_TARGET） |
| Billing | `backend/app/services/billing/`（wallet/ledger/estimates） | 逐次記帳唯一來源；`billing_owner_id` 恆為專案擁有者（`production_dispatch.py:254`） |
| Canvas 文件 | `backend/app/printfilm_studio/canvas/service.py`（document_version CAS) | 畫布編輯唯一真相；Agent 工具呼叫不得繞過版本檢查 |

## 2. 須收斂項（已識別，不新增第三套）

### 2.1 雙鎖定機制（角色版本鎖有兩套並行實作）

| 機制 | 位置 | 鎖定對象 | 狀態 |
|---|---|---|---|
| A. 母版 SHA256 鎖 | `services/drama/character_identity.py`（`_digest:157`、`canonical_sheet:176`、Lock `:369-372`） | 三視圖母版檔案 SHA256＋Look revision | 權威（KNIFE 02–04 已完成） |
| B. 製片 revision 鎖 | `printfilm_studio/continuity_qc.py:118-134`（`lock_character_revision`) | Canvas production asset 數字 revision | QC 稽核用；與 A 並行存在 |

收斂原則：A 為身份唯一真相；B 降級為 QC 視圖（只讀引用 A 的鎖定結果），禁止 B 寫入第二份角色真相。視覺 QC（KNIFE 05）落地時一併收斂，見 DEPENDENCY_GRAPH。

### 2.2 三域合成入口（成片合成有三條路徑，且 studio 缺位）

| 入口 | 位置 | 域 |
|---|---|---|
| 通用 ffmpeg 合成 | `backend/app/services/ffmpeg_compose.py:1098 compose_project` | 通用 pipeline |
| 漫劇分集合成 | `backend/app/services/drama/episode_compose.py:102 compose_episode_video`（入口 `api/drama/episodes.py:944`) | drama |
| Studio 成片合成 | **不存在**（`printfilm_studio` 內無 compose/assembly/export 服務） | studio |

收斂原則：維持三域入口共用同一 ffmpeg 底層能力；KNIFE 14 補 studio assembly 並統一匯出釘選契約（對照 ARCREEL_GAP_MATRIX #14)，不另造第四條管線。

### 2.3 雙 Adapter 命名（Engine vs Model Pack，維持區隔）

- Engine Adapter（執行協定）＋Runtime Driver：`backend/app/services/engines/adapters.py:264,290,302,319,345`、`runtimes.py:105,138,184`。
- Model Pack Adapter（pack→strategy）：`backend/app/services/media_models/registry.py`。
- 鐵律：知識層與文件必須分開命名（Engine Adapter ≠ Model Pack Adapter），不得混稱「adapter」導致授權/責任錯置。

## 3. 單一真相檢查表（每次升級 PR 必查）

1. 是否新增第二個 TaskRun 以外任務真相？→ 禁止。
2. 是否繞過 GPU Lease 直接啟停引擎？→ 禁止（必經 Engine Controller）。
3. 是否在 Identity 服務外寫入角色身份元數據？→ 禁止（只允許 bindings 快照）。
4. 是否複製工具註冊表（第二份 MCP tools)?→ 禁止（單一 `MCP_TOOLS`）。
5. 是否以操作者/Admin 身份記帳？→ 禁止（恆為專案擁有者）。
