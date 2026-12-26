# CINEMATOGRAPHY_RULES — KNIFE 05 切片 C（軸線/Screen Direction/Eyeline/正反打/Match on Action＋crossing_exception）

- 文件：`<AI_ROOT>/tmp\k05_docs\CINEMATOGRAPHY_RULES.md`（整合階段將入 `docs/universal-director/KNIFE_05/`）
- 撰寫：solar mini（R0 / L1，純規格文件；未改 git/程式碼、未 GPU、未安裝）
- 基準：`86a985c5e49954d6b8187c0dd87ed07e3b663852`（`k04/d-integrate`；K04 場景樹/多機位已落地）
- 依據（唯讀）：`<AI_ROOT>/tmp\K05_PLAN.md`（C7、§4 檢查器契約、§10 風險④、§11）、`K05_PLAN_QA.md`（#W966）、`K04_D_QA.md`（#W992）、`K09_PLAN_QA.md`（#W981）
- 性質：**規格書**，非實作；檢查器為純 CPU 純函式；不寫 Project Memory（KNIFE-15 deferred）；不動 `video_prompt_policy.py` 本體。

## 0. 校正落實（K05_PLAN_QA 2 項＋計畫風險④）

| # | 建議/風險 | 本文件落實 |
|---|---|---|
| 1 | **重錨 `86a985c5`**，K04 3D 場景樹/多機位已落地 | 基準＝`86a985c5`；§2 載明 K04-B `scene3d_stage.py`（`SceneStage`/`MultiCamRig`/`Transform3D`）與整合測試 145 passed 已落地；本文件只在「鏡頭層」記錄/檢查，不動場景資料或持久化 |
| 2 | **`DirectorProposal` ≠ K09 `TaskRun`/`command_id`，Bot 嚴禁代用戶核准** | §5.3：本文件只定義**檢查結果/違反**，不產生核准；建議/核准流交 `DIRECTOR_AI_SPEC.md`（`DirectorProposal`）與 K09 任務模型分離；**Bot/外部模型不得代核准**，例外（`crossing_exception`）亦需審批人確認，非 Bot 自行通過 |
| 3 | 風險④：`video_prompt_policy.py` 文字規則與結構化規則雙軌 → 明確分工 | §5 專節：文字=提示詞指導（13 行），結構=本檢查器；文字**不得**作為 PASS/FAIL 依據；需程式化接入以新檔包裝，不改本體 |
| 4 | KNIFE-15 deferred（`models_project_memory.py:9-11`） | §8：gaze/eyeline 持久化/場景座標 schema 不動；本檢查器只在記憶體內的鏡頭物件上運算 |

## 1. 目的／範圍／非目標

- 目的：定義 K05 攝影連戲檢查的**規則表**、違反碼、`crossing_exception`（導演創作例外）規範與檢查器契約，供 K05-B 實作／K08 汇总／K09 工具使用。
- 非目標：不實作 3D/預演（L5）；不改 K04 場景樹/燈光/多機位；不寫 `models_project_memory.py`/Project Memory schema；不動 `production_*`/`mcp_server.py` 熱區；不跑 GPU。

## 2. 規則表（同場相鄰鏡為基本配對；可配置容忍度）

輸入：`shot_a`、`shot_b`（同一 scene/劇本順序相鄰，支援可設定的跨鏡組），每鏡含 `axis.line_of_action_deg`、`axis.screen_direction`、`axis.eyeline`（視線目標/方向）、`axis.crossing_exception`、`params.camera_height`/`camera_angle`、`movement`、`shot_size`。全部**可注入**（測試可覆寫容忍度）。

| # | 規則 | 判斷（摘要） | 碼 | 嚴重度 |
|---|---|---|---|---|
| R1 | **180° 軸線** | 兩鏡 `line_of_action` 差 ≈180°（容忍度可配，如 ±45° 窗）且無 `crossing_exception` → 跨軸 | `AXIS_180` | error |
| R2 | **Screen Direction** | 角色移動/視線方向在鏡間反轉（依 `line_of_action`/`screen_direction` 推斷）且無例外 → 方向翻轉 | `SCREEN_DIRECTION` | error |
| R3 | **Eyeline Match** | 一鏡視線指向另鏡對象（或反向）時，視線方向應成對齊/相反；不符（或缺失無法推斷但標記 `eyeline: unknown`）→ 視線不符 | `EYELINE` | warning/error（可配） |
| R4 | **正反打** | 切到軸線另一側（R1 觸發）且無例外 → 正反打未處理 | `REVERSE_ANGLE`（併出 `AXIS_180` 依配置） | error |
| R5 | **Match on Action** | 相同動作動機/相位在兩鏡；相位/時序差超過容忍度 → 動作未接續 | `MATCH_ON_ACTION` | warning/error（可配） |
| R6 | **空間連續** | 角色/道具相對位置或高度在無過渡說明下跳變超過閾值 → 空間跳變 | `SPATIAL_JUMP` | warning |
| R7 | **人物-攝影機位置** | 攝影機相对角色位置在跨軸後未說明翻轉（與 R1/R2 互斥/補強） | `CAMERA_POSITION_JUMP` | warning |

- 判定方式：純函式；每條獨立可測；**只對可推斷項判斷**，資訊不足時回 `UNKNOWN`（不當 error），並在 evidence 說明缺項（避免誤報）。
- 嚴重度策略：error 阻擋「自動收煉/核准建議」；warning 進清單供審查；`UNKNOWN` 不阻擋但需人工標記（可後補）。
- 容忍度/閾值集中於配置（非散落常數），可測；默认值文件化。

## 3. `crossing_exception`（導演創作例外）規範

- 結構：`{enabled: bool, reason: string（≥N 字，文件化）, impacted_shot_ids: [..], scope: "pair"|"shot", approved_by: string, approved_at, id}`。
- 規則：
  1. **必須逐對/逐鏡顯式**；不得用全局/預設自動豁免。
  2. `reason` 必填且不可空/過短；無理由 → 視為無例外（仍報錯）。
  3. 例外**不**覆蓋 `locked_fields`／已核准鏡頭的不可變性（見 `DIRECTOR_AI_SPEC`）；如對象已核准/鎖定，例外只能「記錄」，仍需人工核准，不可自動寫入。
  4. 例外須標入 manifest/稽核（可稽核），並在檢查結果中以 `exception_id` 引用。
  5. 例外類型白名單（如 `creative_intent`/`stylized`/`coverage`）；未白名單 → 忽略（不豁免）。
  6. Bot/外部模型**不得**代為設置/核准例外（用戶/審批人端）。
- 效果：有有效例外時，R1/R4（及依配置的 R2/R5）不產生 error（可產 `INFO_EXEMPTED` 紀錄），但仍需審查清單可見。

## 4. 檢查器契約（K05-B）

- `check_axis(shot_a, shot_b, *, context, config) -> list[Violation]`（或等效）
  - `Violation = {code, rule_id, severity, evidence: {...}, exception_id?, message}`
  - 純函式、決定性（同輸入→同輸出順序/內容）、無 I/O、無 GPU、无全域狀態。
- 配對：同一 `scene_id` 且順序相鄰（可配組）；不相鄰/跨場景 → 不配對或 `SCENE_MISMATCH`（依配置）。
- 輸出：穩定排序（依 rule_id/碼）；錯誤碼集合固定（§6）；`UNKNOWN` 情況明確。
- 與 K08：語彙/碼共用，K05 產出、K08 汇总（不重做判定）；K09 工具可回傳同一結構（不自建邏輯）。

## 5. 与 `video_prompt_policy.py` 分工（雙軌，防漂移）

- **文字層（既有）**：`VIDEO_PROMPT_RULES`（13 行）：明確景別/機位/一種主導運鏡；固定 vs 推進/環繞互斥；同場相鄰鏡沿用站位/視線軸線/道具/光線。→ **僅提示詞指導**，非結構化、不可作 PASS/FAIL。
- **結構層（K05，本文件）**：11/14 enum、攝影參數、軸線/方向/視線/動作/空間檢查、例外。→ **作為核准/自動收煉的依據**。
- 規則：
  1. 文字規則不得被用作測試通過條件；結構檢查不得僅靠文字。
  2. 單一事實來源＝`CINEMATOGRAPHY_RULES.md`（本文件）；`video_prompt_policy.py` 如需程式化接入，**以新檔包裝/對應表**，不改本體（Chief 裁決是否需改）。
  3. 雙軌一致性測試：文字規則與結構規則對同一情境的**意圖**一致（不要求輸出同），差異須文件化；定期比對（L3）。
  4. 任何文字規則升級＝同步更新本文件/對應表（防漂移）。

### 5.3 與 K09／DirectorAI 的邊界（重申）

- 本文件只產**檢查結果/違反**；不產生 `DirectorProposal`（見 `DIRECTOR_AI_SPEC`），不執行 `TaskRun`/`command_id`（K09）。
- `crossing_exception` 的設定/核准：用戶/審批人端；**Bot 嚴禁代用戶核准**。K09 註冊 camera 工具時，工具不得含「自動豁免/自動核准」能力。

## 6. 違反碼表（建議，待 Chief 核准）

`AXIS_180`、`SCREEN_DIRECTION`、`EYELINE`、`REVERSE_ANGLE`、`MATCH_ON_ACTION`、`SPATIAL_JUMP`、`CAMERA_POSITION_JUMP`、`SCENE_MISMATCH`（配對）、`EXCEPTION_INVALID`（理由/白名單/作用域）、`EXCEPTION_BLOCKED_LOCKED`（命中 locked/已核准）、`RULE_UNKNOWN`（配置引用未知規則）、`INPUT_INCOMPLETE`（推斷所需欄位缺，回 UNKNOWN）。

## 7. 測試分級（L1–L4 純 CPU；L5 GATED）

- **L1**：每條規則的正/負/邊界/UNKNOWN（含資訊不足）；容忍度可配；輸出穩定排序；例外解析（缺 reason/非白名單/作用域錯）。
- **L2**：180° 雙向（正/負）、Screen Direction 推斷（有/無 line_of_action）、Eyeline 對/錯/缺、Match on Action 相位、R6/R7 閾值；有效例外 → `INFO_EXEMPTED` 且不 error；無效例外 → 仍報錯。
- **L3**：舊資料（無 axis/eyeline）讀取不破壞；配對/場景邊界；與 K08 碼表一致；`video_prompt_policy` 文字規則不影響斷言（回歸）。
- **L4**：以 stub 鏡頭/容器（不 GPU）端到端：檢查→結果→（如啟用）K09 工具回傳；權限/`-32003`；稽核/清單；`DirectorProposal` 流（見另一文件）。
- **L5（GATED NOT RUN）**：實際 3D 預演/運鏡視覺核對（需 GPU/實機＋用戶核准）；本文件不宣稱通過。

## 8. 邊界／未驗

- **不動**：`models_project_memory.py`（KNIFE-15 deferred：gaze/eyeline/場景座標持久化）、`video_prompt_policy.py` 本體（只讀/新檔包裝）、`production_*`/`mcp_server.py` 熱區。
- **K04**：不重做場景/多機位；**K09**：不自建傳输/核准；**K08**：消費/汇总同一碼表；**K11**：可消費規則作為 presets/驗收（單向）。
- 未驗：`CAPABILITY_MATRIX.md`／`DEPENDENCY_GRAPH.md` §4 逐字；`video_prompt_policy.py` 13 行全文逐行對（僅知 13 行）；`agents.py` 可復用性；K04 具體鏡頭資料格式（以 K04 實作為準）。
- 未跑測試／未 GPU／未安裝；本文件不構成開刀核准，實作須 Chief 另核准＋指定 worktree/commit。
