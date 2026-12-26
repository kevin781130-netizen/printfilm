# CAMERA_ENGINE_SPEC — KNIFE 05 切片 D（Camera/Lens Schema、FOV/DOF 純 Python、交接契約）

- 文件：`<AI_ROOT>/tmp\k05_docs\CAMERA_ENGINE_SPEC.md`（整合階段將入 `docs/universal-director/KNIFE_05/`）
- 撰寫：solar mini（R0 / L1，純規格文件；未改 git/程式碼、未 GPU、未安裝）
- 基準：`86a985c5e49954d6b8187c0dd87ed07e3b663852`（`k04/d-integrate`；含 K04-B `scene3d_stage.py` 718 行＋K04-C 交換驗證＋整合測試 145 passed）
- 依據（唯讀）：`<AI_ROOT>/tmp\K05_PLAN.md`、`K05_PLAN_QA.md`（#W966，2 項建議）、`K04_D_QA.md`（#W992）、`K09_PLAN_QA.md`（#W981）
- 性質：**規格書**，非實作；不定義 K04 場景引擎／K09 MCP 傳輸／K08 持久化；L5 一律 GATED NOT RUN。

## 0. 校正落實（K05_PLAN_QA 2 項）

| # | 建議 | 本文件落實 |
|---|---|---|
| 1 | **重錨至 `86a985c5`**，註明 K04 3D 場景樹／多機位已落地 | 本檔基準＝`86a985c5`；§2 載明 K04-B `scene3d_stage.py`（SceneStage/LightingRig/MultiCamRig/Transform3D/compute_world_transform/export_previs_camera_dict/compute_scene_digest）與 K04-C 交換驗證＋整合測試已於 `86a985c5` 落地（7 檔全新增/0 刪除、145 passed）；K05 只消費 `{yaw,pitch,distance,fov}` 與相機/燈光資料，**不重做場景樹** |
| 2 | **`DirectorProposal`（建議候選）≠ K09 `TaskRun`/`command_id`，Bot 嚴禁代用戶核准** | §8.3 明確：K05 定義 `DirectorProposal`（建議）與 K09 `TaskRun`/`command_id`（任務）分屬不同模型；核准只由用戶/審批人 UI 端完成，**Bot/外部模型不得代核准**；K09 負責註冊 camera 工具（command_id 冪等＋expected_revision），不執行核准 |
| 附 | K04／K09 邊界（K04_PLAN_QA／K09_PLAN_QA） | §7／§8：多機位/燈光＝K04；`shot_size`/`movement`/攝影參數/軸線檢查＝K05；K09 註冊工具；K11 消費 camera_presets |

## 1. 目的／範圍／非目標

- 目的：定義 `CameraSpec`/`LensSpec`（補齊 `director_core/contract.py` 的空殼 Camera/Lens）、舊字串相容、純 Python 的 FOV/DOF 計算，以及與 K04（MultiCamRig）／K09（Camera Control MCP）的**交接契約**。
- 非目標：不實作 3D 渲染/預演（L5）；不重做 K04 場景樹/燈光/多機位；不自建 MCP 傳輸（K09 註冊）；不動 `production_*`/`mcp_server.py` 既有熱區/`video_prompt_policy.py` 本體/`models_project_memory.py`（KNIFE-15 deferred 邊界）。

## 2. 基準與既有（唯讀）

- `director_core/contract.py`（115 行）：`ShotContract` L44；`continuity_constraints` L74；Camera/Lens/Lighting/Performance 為 L28-41 空殼 `extra="allow"`（欄位待 K05-A 補齊）。
- `production_pipeline.py`：previs camera dict `{yaw,pitch,distance,fov}`（`:570-574`，fov clamp 20–110），`render_previs_3d` 產 PNG（`:639-724`），`INCOMPLETE_BINDING` 綁 `expected_previs_sha256`+`storyboard_revision`（`:870-872`）。
- `frontend/.../canvas/DirectorEditor.tsx` 既有（拖曳機位/distance/fov/targetY/關鍵影格/匯出）。
- **K04 已落地（`86a985c5`）**：`scene3d_stage.py`（`SceneStage`/`LightingRig`/`MultiCamRig`/`Transform3D`/`compute_world_transform`/`export_previs_camera_dict`/`compute_scene_digest`）＋`scene3d_exchange.py`＋整合測試；`MultiCamRig` 提供相機位址/排序/帧，`export_previs_camera_dict` 輸出 4 欄 dict。
- K09：`mcp_server.py` 42 工具（`MCP_TOOLS` L182；`GENERATE_TOOLS` L1024；`-32003` 生成閘門 L146）；**camera 專用工具缺口**（K09 §10 #5）→ 由 K09-A/B 註冊（需在 `mcp_server.py` 增量新增/修改，與 K09 §4「熱區」決斷一致）。

## 3. CameraSchema（補齊 Camera 空殼，`extra="allow"` 向下相容）

| 欄位 | 型別/值 | 說明 |
|---|---|---|
| `shot_size` | enum **11**：`EXTREME_WIDE`/`WIDE`/`FULL`/`MEDIUM_WIDE`/`MEDIUM`/`MEDIUM_CLOSE_UP`/`CLOSE_UP`/`EXTREME_CLOSE_UP`/`INSERT`/`POV`/`OTS` | 景別；預設字串 `medium_shot` 映射 |
| `movement` | enum **14 類（K05-B `CameraMovement` 以 15 值完整覆蓋：`dolly_in`/`dolly_out` 拆分，含 `rack_focus` 與 `follow_focus`）**｜`None`：`PAN`/`TILT`/`DOLLY_IN`/`DOLLY_OUT`/`TRUCK`/`TRACKING`/`ORBIT`/`CRANE`/`JIB`/`ZOOM`/`HANDHELD`/`STEADICAM`/`WHIP_PAN`/`RACK_FOCUS`/`FOLLOW_FOCUS` | 運鏡；None=靜態 |
| `params` | object（全 Optional） | `focal_mm`、`aperture`、`shutter`、`iso`、`fov_deg`、`focus_distance`、`dof`、`composition`、`exposure`、`camera_height`、`camera_angle`（K05_PLAN 列 10 項，`camera_angle` 併高/角） |
| `axis` | object | `line_of_action_deg`、`screen_direction`（`LEFT_TO_RIGHT`/`RIGHT_TO_LEFT`/`UNKNOWN`）、`crossing_exception`（`bool`＋`reason`） |
| `previs_ref` | object | 3D 呈現引用：`{yaw,pitch,distance,fov}`（沿用 K04/K02）＋`scene_id`/`shot_id`/`camera_node_id`（可選） |
| `camera_path` | string/list（Optional） | 相機路徑/關鍵影格引用（K04 資料引用，不重做軌道演算） |

- 規則：`shot_size`/`movement` 必須在 enum 內（否則錯誤碼，§9）；`movement=None` 時 `movement_params` 忽略；`previs_ref.fov` 與 `params.fov_deg` 衝突 → 以 `previs_ref` 為 3D 呈現依據並記警告（不靜默覆寫）。
- 向後相容：舊 `shot.camera` 為**字串**（預設 `medium_shot`）→ 讀取時映射到 `shot_size`（§5）；寫入仍接受字串（薄層），不 breaking K01 契約。

## 4. LensSchema（補齊 Lens 空殼）

- `focal_length_mm`（number>0）、`max_aperture`（number>0，可選）、`lens_notes`（string，可選，**僅語意收納、不綁硬體/型號**）。
- 不推斷物理鏡片/鋁製/鏡頭族；不輸出硬體清單。

## 5. 舊字串相容（薄層，非 breaking）

- 映射表（建議，完整清單待 Chief 核准）：`medium_shot`→`MEDIUM`；`wide`→`WIDE`；`close_up`→`CLOSE_UP`；`ecu`/`extreme_close_up`→`EXTREME_CLOSE_UP`；`insert`→`INSERT`；`pov`→`POV`；`ots`→`OTS`；未知字串 → `CAMERA_LEGACY_UNKNOWN`（**保留原字串**＋警告，不猜測）。
- 行為：讀取舊文件 → 產生 `CameraSpec`（`shot_size` 映射、`movement=None`、`params` 空）；寫回時仍接受字串（兼容舊 consumer）；`expected` 哈希/revision 競態沿用 K01（`REVISION_CONFLICT`）。
- 不得因映射改變 `locked_fields`；不得將字串視為結構化值而略過 schema（舊資料讀取仍走驗證）。

## 6. FOV／DOF 純 Python 計算（零新第三方）

- FOV：`fov_deg = 2 * atan(sensor_width_mm / (2 * focal_mm)) * 180/pi`（水平；縱向/對角以對應尺寸）。`production_pipeline` 的 fov clamp 20–110 沿用（3D 預演）。
- 焦距↔FOV 互推、`fov`→`focal`（固定 sensor/裁切）皆純 Python；輸出**固定精度**（例如 6 位）以保證 digest 穩定。
- DOF 近似（經典薄透鏡，非物理精確）：`H = f^2/(N*c) + f`（H=超焦距，c=許多清晰度暫存孔徑，預設 0.03 mm）；`near = H*(s-f)/(H + s - 2*f)`、`far = H*(s-f)/(H - s)`（s ≥ H 時 far=∞，明確處理）；`dof_total = far - near`（∞ 時標示）。**所有輸入驗證**（f>0、N>0、c>0、s>0；極端/非有限值 → 錯誤碼）。
- 聲明：DOF 為**近似**（不含厚透鏡/場景深/感光元件行程），文件與 API 響須標 `approx:true`；不用於臨床/測量。
- 決定性：同一輸入→同一輸出（float 固定格式）；可測（L1/L2）。

## 7. 與 K04 `MultiCamRig` 交接

- K04（上游，已落地）：`MultiCamRig` 提供相機節點（Transform/位址）、排序、`frame_start/end`、`active_camera_id`、`export_previs_camera_dict`（`{yaw,pitch,distance,fov}`）。
- K05（本文件）消費：以 `camera_node_id`↔`CameraSpec` 建立對應；`shot_size`/`movement`/params 為**K05 語意**；多機位切換資料（排序/帧）**不重做**（K04）。
- 邊界：K04 不定義 `shot_size`/`movement` enum；K05 不定義軌道/擺位/燈光。K11 `camera_presets` 消費 K05 enum 作為候選值（K05→K11 單向）。
- 一致性：`previs_ref` 與 K04 輸出 4 欄需可對應；缺 `camera_node_id` → `CAMERA_LINK_UNRESOLVED`（不猜測）。

## 8. 與 K09 Camera Control MCP 交接

- K05：定義 **CameraSpec/LensSchema** 與規則/錯誤語彙（本文件＋`CINEMATOGRAPHY_RULES.md`）。
- K09（下游）：在 K09-A/B 以既有 42 工具風格**註冊 camera 專用工具**（`camera_*`：get/list/update/propose 等），`command_id` 冪等＋`expected_revision`；**K05 不自建 MCP 傳輸**。
- 權限/閘門：讀取 scope；寫入需 write；生成/破壞性需額外核准；未授權 `-32003`（沿用 K09 L146 語意）。**無 ADMIN 工具**（K09 現有僅 `production_cancel_video` 為 DESTRUCTIVE）。
- 註冊需改 `mcp_server.py`（增量新增/修改 handler）→ 與 K09 §4「熱區」決斷一致；不得與 K07 同檔衝突；K05 文件不改 `mcp_server.py`。

### 8.3 `DirectorProposal`（K05）與 K09 `TaskRun`/`command_id` 的分工

- `DirectorProposal`＝**建議候選**（K05 `director_ai.py`）：`proposal_id`／`target_shot_id`／`source`／`suggestions[]`／`approval_state`（proposed/approved/rejected）／`reviewer`／`created_at`。
- `TaskRun`/`command_id`＝**任務/指令**（K09 `agent_workflow`）：計畫/委派/狀態/稽核。
- **不得混用**：`DirectorProposal` 不是任務；`command_id` 不是建議 ID。K09 執行 camera 工具時，工具本身**不**代表核准；核准只由用戶/審批人 UI 端（或經核准流程）產生，**Bot/外部模型嚴禁代用戶核准**（K09 亦同）。
- `approved` 僅作「建議已核准」狀態；寫入鏡頭仍走 `approval_state`＋`locked_fields`＋revision（K01）與 K09 命令權限。

## 9. 錯誤碼（建議，待 Chief 核准）

`CAMERA_SHOT_SIZE_INVALID`、`CAMERA_MOVEMENT_INVALID`、`CAMERA_PARAM_INVALID`（非正/範圍/型別）、`CAMERA_FOV_OUT_OF_RANGE`、`CAMERA_DOF_INVALID_INPUT`、`CAMERA_LEGACY_UNKNOWN`、`CAMERA_LINK_UNRESOLVED`、`CAMERA_PREVIS_CONFLICT`、`REVISION_CONFLICT`、`CAMERA_WRITE_DENIED`（權限）。

## 10. 測試分級（L1–L4 純 CPU；L5 GATED）

- **L1**：11/14 enum 合法/非法（正反）；Camera/Lens schema 必填/可選；舊字串映射（已知/未知/空）；`locked_fields` 校驗回歸（K01 既有）。
- **L2**：FOV/DOF 計算（已知輸入→已知輸出、邊界/無窮/錯誤）；固定精度重現性；`previs_ref` 與 params 衝突警告；K04 `export_previs_camera_dict` 對接（4 欄）。
- **L3**：舊 canvas/舊 ShotContract（無 camera 欄位）讀寫不破壞；revision 競態；schema 升版相容；既有測試零退步（以實跑為準，本文件不主張數字）。
- **L4**：以 stub 3D/previs 替換（不 GPU），驗證 K09 camera 工具契約（若啟用）/命令權限/`-32003`/稽核；`DirectorProposal` 流（見 DIRECTOR_AI_SPEC）。
- **L5（GATED NOT RUN）**：實際建立鏡頭→套用 3D Camera→`render_previs_3d`/DirectorEditor 實機預演與景深——需 RTX 5090（`gpu_mutex`）＋用戶核准；本文件/計畫不宣稱通過。

## 11. 邊界／未驗

- **K04**：不重做場景樹/燈光/多機位資料；**K09**：不自建傳輸；**K08**：軸線/eyeline 語彙共用但持久化屬 KNIFE-15 deferred（`models_project_memory.py:9-11`，不動 schema）；**K11**：僅消費 `camera_presets`。
- 未驗：`CAPABILITY_MATRIX.md` 位置／`DEPENDENCY_GRAPH.md` §4 逐字；`DirectorEditor.tsx` 存檔/後端對接細節；`agents.py` 可復用性；`video_prompt_policy.py` 是否需程式化接入（Chief 決策）。
- 未跑測試／未 GPU／未安裝；本文件不構成開刀核准，實作須 Chief 另核准＋指定 worktree/commit。
