# DIRECTOR_AI_SPEC — KNIFE 05 切片 C（DirectorProposal 三態流／冪等／locked_fields 保護）

- 文件：`<AI_ROOT>/tmp\k05_docs\DIRECTOR_AI_SPEC.md`（整合階段將入 `docs/universal-director/KNIFE_05/`）
- 撰寫：solar mini（R0 / L1，純規格文件；未改 git/程式碼、未 GPU、未安裝）
- 基準：`86a985c5e49954d6b8187c0dd87ed07e3b663852`（`k04/d-integrate`）
- 依據（唯讀）：`<AI_ROOT>/tmp\K05_PLAN.md`（C8、§4 Director AI 候選流、§7 K05-C、§9 L4、§10）、`K05_PLAN_QA.md`（#W966，2 項建議）、`K04_D_QA.md`（#W992）、`K09_PLAN_QA.md`（#W981：42 工具／camera 工具缺口／無 ADMIN／`-32003`）
- 性質：**規格書**，非實作；不啟動 GPU/LLM 服務；不自建 MCP 傳輸（K09 註冊）；不寫 Project Memory schema（KNIFE-15 deferred）。

## 0. 校正落實（K05_PLAN_QA 2 項，重點）

| # | 建議 | 本文件落實 |
|---|---|---|
| 1 | **重錨 `86a985c5`**（K04 3D 場景樹/多機位已落地） | 基準＝`86a985c5`；§2 載明目標鏡頭資料可來自 K04 `MultiCamRig`/`SceneStage`（`86a985c5` 落地），`DirectorProposal` 只**建議** CameraSpec 字段，不重做場景/運鏡資料 |
| 2 | **`DirectorProposal`（建議）≠ K09 `TaskRun`/`command_id`，Bot 嚴禁代用戶核准** | §2 模型分離；§5.2 明確：`DirectorProposal`＝建議（K05），`TaskRun`/`command_id`＝任務/指令（K09 `agent_workflow`）；**不得混用**；核准只由用戶/審批人 UI 端完成，**Bot/外部模型不得代核准**；K09 camera 工具不得含自動核准/自動豁免 |
| 附 | K04／K09 邊界（K04_D_QA／K09_PLAN_QA） | §5.3：K05 定義 schema/規則；K09 註冊工具（command_id 冪等＋expected_revision）；K11 消費 presets/驗收（單向） |

## 1. 目的／範圍／非目標

- 目的：定義 `DirectorProposal`（依劇本/場景建議 Shot/Camera/Lens/Light/Blocking/Transition/Notes）的**資料模型**、**三態流**、**冪等**、**不得覆蓋已核准鏡頭與 `locked_fields`** 的保護，以及與 K09 任務模型的邊界。
- 非目標：不實作 LLM/生成（L5）；不自建 MCP/傳輸；不碰 `production_*`/`mcp_server.py` 熱區；不改 `contract.py`（K05-A 另一刀，零衝突）；不跑 GPU。

## 2. 資料模型（`DirectorProposal`）

| 欄位 | 型別 | 規則 |
|---|---|---|
| `proposal_id` | string（穩定，建議 UUIDv7/協議） | **冪等鍵**；不得可推測敏感資訊；同 id＝同一提案 |
| `target_shot_id` | string | 目標鏡頭（Object ID，非名稱/座標） |
| `source` | object | `script`/`scene`/既有草稿引用（含版本/摘要，供可追溯） |
| `suggestions` | array\<{field, value, rationale, confidence}> | `field` 限 CameraSpec/Lens/Notes 等白名單；`confidence` 0–1；`rationale` 必填（可稽核） |
| `approval_state` | enum **`proposed`｜`approved`｜`rejected`** | 三態；`proposed` 初值 |
| `reviewer`｜`created_at`｜`decided_at`｜`decision_note` | 審批人/時間/決策備註（`approved/rejected` 時需 reviewer） |
| `schema_version`｜`base_revision` | 資料/schema 版本；`base_revision`＝建議時鏡頭 revision（供競態） |

- 語言/範圍：只建議**鏡頭層**欄位（攝影/運鏡/景別/構圖/燈光角色/過渡/備註）；**不**改 Scene Tree/燈光 rig/多機位排序（K04 範圍），不改生成任務（K07/K09）。
- `suggestions` 可多筆；同一 `field` 重複 → 最後或拒絕（配置；建議拒絕 `PROPOSAL_DUPLICATE_FIELD`）。

## 3. 三態流（`proposed` → `approved`｜`rejected`）

1. **proposed**：僅寫入**候選區**（不影響鏡頭實體/已核准狀態）。可多次修訂（同一 `proposal_id` 或新 id，依配置；建議同 id 修訂需新 `base_revision`）。
2. **approved**：由**用戶/審批人**（UI 端）明確操作；系統僅驗證條件後，將建議**應用到鏡頭**（受 §3.2 保護）並記 `decided_at`/`reviewer`。
3. **rejected**：終態（可關閉）；可另提新提案（新 `proposal_id`）；不得由 `proposed` 直接跳轉。
4. 狀態機：`proposed→approved`、`proposed→rejected`；`approved/rejected` 不可再改（僅追加決策紀錄）。未知轉移 → `PROPOSAL_STATE_INVALID`。

### 3.2 覆蓋保護（硬性）

- **不得覆蓋已核准鏡頭**：目標鏡頭如已 `approved`/鎖定，提案只能**提出新修訂**（需新 revision＋重新核准），不得直接寫入。
- **`locked_fields` 保護**：任何 `suggestions.field` 落在鏡頭 `locked_fields` → 拒絕 `LOCKED_FIELD_OVERRIDE`（不部分套用）。
- **Revision 競態**：`base_revision` 與當前不符 → `REVISION_CONFLICT`（fail-closed，不覆寫）。
- **原子性**：單一提案的多筆 suggestions 要么全部套用（通過保護/驗證），要么全部不套用；部分寫入禁止。
- 套用後：產生新 revision（K01 語意：新 revision/不改寫歷史），并記錄 `proposal_id`/決策至審計（可稽核）。

## 4. 冪等與重試

- 同一 `proposal_id` + **同 payload** 重送 → 回傳首次結果（`replayed=true`），不重副作用。
- 同一 `proposal_id` + **不同 payload** → `IDEMPOTENCY_KEY_REUSED`（409 族，沿用 K01/K09 語彙）。
- 失敗不建立/不推进狀態；重試以同一 `proposal_id` 進行；不得以新 id 繞過冪等（除非明確新提案）。
- 審計：append-only 記錄（create/approve/reject/replay/apply），含 `proposal_id`/`reviewer`/結果/碼；不可改寫。

## 5. 與 K09／K04／K11 邊界

### 5.1 K04（上游）
- K04 提供 Scene Tree/燈光/多機位/`export_previs_camera_dict`（`86a985c5` 已落地）；K05 只把**鏡頭層**建議映射到 CameraSpec，不重做場景/運鏡資料/燈光 rig。

### 5.2 K09（下游/任務）— 明確分離
- `DirectorProposal`（K05）＝**建議候選**；`TaskRun`/`command_id`（K09 `agent_workflow`）＝**任務/指令**（計畫/委派/狀態/稽核）。
- **不得混用**：`proposal_id` ≠ `command_id`；`DirectorProposal` 不是 `TaskRun`；K09 工具不得把「建議」直接當「已核准」執行。
- **Bot 嚴禁代用戶核准**：`approved` 僅由用戶/審批人明確操作；Bot/外部模型可**提出/建議/提醒**，不可批准/豁免/覆寫。K09 註冊 camera 工具時，工具不得含自動核准/自動 `crossing_exception` 能力。
- K09 負責 command_id 冪等＋`expected_revision` 的**命令層**；K05 負責提案狀態與**鏡頭層**保護；兩層都要通過（缺一不放行）。

### 5.3 K08／K11
- K08：消費檢查結果/違反碼（與 `CINEMATOGRAPHY_RULES` 共用）做汇总，不重做判定；K11：消費 `camera_presets`/規則作驗收（單向）。
- 均不持久化 gaze/eyeline 到 Project Memory（KNIFE-15 deferred；`models_project_memory.py:9-11`）。

## 6. 權限／安全／審計

- 權限：讀取（建議/查狀態）；寫入提案需 write；套用/核准需額外核准與權限（破壞性/覆蓋更高）；未授權 `-32003`（K09 語意）；**無 ADMIN 工具**（K09 現有僅 `production_cancel_video` DESTRUCTIVE）。
- 輸入不信任：`field`/`value` 限白名單與 schema；`source` 只引用既有物件（不接受任意路徑/URL/內容注入）；`rationale`/note 長度上限；不執行嵌入代碼/指令。
- 審計：誰/何時/對哪鏡頭/哪提案/哪些欄位/結果；憑證遮蔽；可稽核鏈（沿用 Evidence Ledger 僅 append，K10 消費）。
- 失敗封閉：任何保護/驗證未通過 → 不寫入、不改狀態（或回退至 proposed）。

## 7. 錯誤碼（建議，待 Chief 核准）

`PROPOSAL_INVALID`（欄位/值/白名單）、`PROPOSAL_DUPLICATE_FIELD`、`PROPOSAL_STATE_INVALID`（非法轉移/終態）、`PROPOSAL_REQUIRES_REVIEWER`、`TARGET_SHOT_NOT_FOUND`、`SHOT_LOCKED`、`LOCKED_FIELD_OVERRIDE`、`APPROVED_OVERRIDE_DENIED`（需新 revision/重新核准）、`REVISION_CONFLICT`、`IDEMPOTENCY_KEY_REUSED`、`PROPOSAL_WRITE_DENIED`（權限）、`APPROVAL_REQUIRED`（未審批），`PROPOSAL_NOT_FOUND`。

## 8. 測試分級（L1–L4 純 CPU；L5 GATED）

- **L1**：模型/欄位/白名單/狀態機（三態＋非法轉移）；`proposal_id` 冪等（同 payload replay／不同 payload 拒絕）；`base_revision` 競態。
- **L2**：`locked_fields`/`approved` 覆蓋保護（正/反：可申請新修訂 vs 禁止直接寫）；多 suggestions 原子性（全套用或全不）；審計事件齊全。
- **L3**：舊資料/舊 schema 讀取相容；與 K01 revision/locked_fields 回歸（K01 既有零退步，以實跑為準）；與 K09 命令層邊界（不混用 id 類型）。
- **L4**：以 stub LLM/建議來源（不 GPU/不實服務）端到端：提出→審查→（模擬審批人）核准→套用→稽核；權限/`-32003`；K09 工具契約（若啟用）；`crossing_exception` 不在 Bot 能力內（測試斷言無自動豁免）。
- **L5（GATED NOT RUN）**：真 LLM/生成/3D 預演/實機核准流程（需 GPU/實機＋用戶核准）；本文件不宣稱通過。

## 9. 邊界／未驗

- **不碰**：`production_*`/`mcp_server.py` 熱區（K07/K09/G3 占用）、`video_prompt_policy.py` 本體、`models_project_memory.py`（KNIFE-15）。
- **K04**：不重做場景/多機位；**K09**：不自建傳輸/核准（只註冊工具）；**K08**：消費檢查結果；**K11**：單向消費 presets/驗收。
- 未驗：`CAPABILITY_MATRIX.md`／`DEPENDENCY_GRAPH.md` 逐字；`services/drama/agents.py` 是否可復用 LLM 建議管線（未深入）；`DirectorEditor.tsx` 存檔/審批 UI 細節；K09 camera 工具最終清單/命名（待 K09-A/B）。
- 未跑測試／未 GPU／未安裝；本文件不構成開刀核准，實作須 Chief 另核准＋指定 worktree/commit。
