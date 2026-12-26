# SCENE_3D_CONTRACT — KNIFE 04 切片 A（3D 虛擬製片：Scene Tree / LightingRig / MultiCamRig / previs 橋接）

- 文件：`<AI_ROOT>/tmp\k04_docs\SCENE_3D_CONTRACT.md`（整合階段將入 `docs/knife04_3d_stage/`）
- 撰寫：solar mini（R0/L1，唯讀規劃文件；未改碼、未 git 寫入、未 GPU/Blender、未安裝）
- 基準：`47f051a374bbbadbfb8839f82b9546767353275d`（`k03/d-registry-integrate`，`<FP_ROOT>/.work\wt-k03-d`，實測 HEAD 一致／工作樹乾淨）
- 依據（唯讀）：`<AI_ROOT>/tmp\K04_PLAN.md`、`K04_PLAN_QA.md`（#W962，7 項校正）、`K05_PLAN_QA.md`（#W966）、`K03_D_QA.md`（13 類註冊表/pin 語彙）
- 性質：**規格書**，非實作；不定義 K05 範圍（§8 邊界）；不啟動 Blender/Godot/GPU。

## 0. 校正落實（對應 K04_PLAN_QA 7 項）

| # | K04_PLAN_QA 校正 | 本文件落實 |
|---|---|---|
| 1 | 重錨 `47f051a3`（非 `e00ff9e2`/`wt-k01-final`） | 本檔與 `BLENDER_EXCHANGE_SPEC.md` 均以 `47f051a3`／`wt-k03-d` 為基準；K04 計畫本身仍需 Chief 重錨（本文件不改 K04_PLAN） |
| 2 | `scene3d.ts`／`DirectorEditor.tsx` **存在**（非「不存在」） | §2 明確：前端 `frontend/src/features/printfilm-studio/canvas/scene3d.ts` 與 `DirectorEditor.tsx` 均存在於 `wt-k03-d`，為既有顯示／資料入口；本文件只定義後端契約，不重做前端 |
| 3 | K04＝Scene Tree／多機位／燈光／交換契約；K05＝`shot_size`/`movement`/攝影參數/軸線檢查器 | §8 邊界表；本文件**不**定義 `shot_size`/`movement` enum、軸線（180/AXIS_180/eyeline）檢查、`movement` 曲線 |
| 4 | 零新第三方依賴 | §9：純 Python 標準庫（json/zipfile/hashlib/struct/pathlib）＋既有 pydantic；blender-mcp-runner 為既有外部工具，**不新增套件、不進主代碼**；若需新依賴須 Chief 核准 |
| 5 | L1–L4 純 CPU；L5 真 3D／Blender 實機渲染 **GATED NOT RUN** | §7 測試分級；L5 標 GATED NOT RUN（需 GPU/實機＋用戶核准） |
| 6 | 引用 47f051a3 的 13 類註冊表做「引用資產不可覆寫」 | §6（`AssetRegistry` pin 語彙：13 類、`(asset_id, version)` pin、`ASSET_PINNED_OVERRIDE`） |
| 7 | UNVERIFIED 補 `CAPABILITY_MATRIX.md`/`DEPENDENCY_GRAPH.md` 狀態 | §9 未驗：兩檔本輪仍未定位／未讀，記為未驗，不作依據 |

## 1. 目的與範圍

- 目的：定義 K04 所需的**場景資料模型**（Scene Tree）、**燈光協定**（LightingRig）、**多機位資料**（MultiCamRig）與既有 `render_previs_3d` 的**輸入橋接**，使後續 S3（3D 場景樹/多機位/燈光）可機械實作與測試。
- 非目標：不實作 3D 渲染器；不替 K05 做攝影語言/檢查器；不整合 Blender 執行（見 `BLENDER_EXCHANGE_SPEC.md`）；不跑真 3D/Blender。

## 2. 既有基礎（已存在，僅讀取）

- 前端：`frontend/src/features/printfilm-studio/canvas/scene3d.ts`、`DirectorEditor.tsx` **存在**（`wt-k03-d`）；本文件不要求改動前端。
- 後端既有：`production_pipeline.py` 含 `render_previs_3d`（單鏡頭 PNG 預演；K04 引用 `:623` **未逐行核**，本文件以函式存在為準，行號待實作前再核）。
- `continuity_qc.py` 已具備 `audit_project_continuity`(L397)/`probe_media_file`(L259)/`lock_character_revision`(L120)/`configure_character_nine_slots`(L89)/`MAX_TARGETED_RETAKES=5`(L40)/`execute_targeted_retake`(L565) —— K04 場景/道具連戲（T6）可消費其輸出，**不重做**。
- `director_core/contract.py`（115 行）：`ShotContract` L44，`continuity_constraints` L74；Camera/Lens/Lighting/Performance 為空殼 `extra="allow"`（L28-41）→ 結構化攝影欄位由 K05 補，K04 只提供場景資料。

## 3. Scene Tree 資料模型

### 3.1 節點
- `node_id`：**穩定字串 ID**（建議 `uuid5`/協議產生），**不得以名稱定位**（KNIFE 09 不信任名稱/座標）。改名只改 `name`，不改 `node_id`。
- 欄位：`node_id`、`type`（`ROOT`/`EMPTY`/`MESH_REF`/`LIGHT`/`CAMERA`/`CONSTRAINT`）、`parent_id`（ROOT 為 null）、`children`（派生）、`name`（顯示，非唯一性非硬需求但路徑需唯一）、`asset_ref`（MESH_REF 指向 `AssetRegistry` asset_id+version，§6）、`meta`（限定鍵，非任意 JSON）。
- 層級限制（預設，Chief 可核准）：`max_nodes=20000`、`max_depth=64`、`max_children=256`；超限 → 對應錯誤碼（§5）且**整體拒絕**（fail-closed，不部分寫入）。

### 3.2 Transform
- 欄位：`translation` (x,y,z)、`rotation_quaternion` (x,y,z,w，**必須歸一化**)、`scale` (x,y,z)。
- 約定：**Y-up、右手系、公制米**（與 glTF/GLB 一致；GLB 匯入須轉換/斷言，見交換規格）；TRS 套用順序 **T · R · S**（S 在最内）；euler **不**作為權威（僅匯入/顯示補助）。
- 世界矩陣：自根逐層 `world = parent.world @ local`；浮點為 float64 計算、序列化用固定精度（建議 6 位）以保證雜湊穩定；`world` 僅快取、不得被外部改寫。
- 限制：`scale` 任分量 < 0 → **鏡像警告**（非錯誤，須標註；可能影響法線/正面判定，K05 軸線檢查可見）；scale 為 0 → 錯誤（不可採的矩陣）。
- 不得在 `RESTORE`/匯入時改 `node_id`；restore 產新 revision（K01 `revisions.py` 既有語意：新 revision、不改寫歷史、locked_fields 保留）。

### 3.3 層級防環與一致性
- 建樹/更新前**必檢**：(a) 無自指；(b) 祖先迴圈（沿 parent 走訪或 Kahn 拓撲）；(c) 深度/節点/子节点上限；(d) 唯一 `node_id`。
- 任何一項失敗 → 整份場景**拒絕**（不寫入、不產生部分場景），錯誤碼含首個違反位置。
- 序列化：`scene.json`（或等效）含 `schema_version`、`scene_id`、`revision`、`nodes`、`units`、`up_axis`、`created_by`；`revision` 走 K01 RevisionManager（expected_revision 競態 → `REVISION_CONFLICT`）。
- 快照/restore：K01 `revisions.py` 已具（`MAX_SNAPSHOTS=50`、restore 產新 revision、不改寫歷史、`locked_fields` 保護）→ K04 **直接使用**，不重建。

## 4. LightingRig

- 燈光節點：`type`（`DIRECTIONAL`/`POINT`/`SPOT`/`AREA`）、`color`/`color_temp_k`、`intensity`（單位須在 `meta.units` 聲明）、`range`/`angle`（適用型態）、`decay`、`exposure`、`enabled`、`rig_role`（`KEY`/`FILL`/`RIM`/自定義）。
- Rig 結構：`LightingRig{ rig_id, name, lights[node_id...], profile, notes }`；燈光節點須屬於同一 scene 且 `type=LIGHT`；rig 不可跨 scene。
- 限制/假設：**不聲明物理正確**（不做輻射求解）；intensity 單位/量綱須文件化（避免與渲染器預設混用）；每燈最多 `max_lights_per_rig`（預設 64）；過多/過少→警告或依 Chief 核准擴張。
- 驗證：燈光數/型態/參數合理性（intensity > 0、range > 0、spot angle 在 (0,π]）；失敗 → `LIGHT_INVALID`。
- 與渲染：K04 只產資料；實機渲染（L5）由 GPU/Blender/render 端執行，**本契約不包**。

## 5. MultiCamRig

- 定義：`MultiCamRig{ rig_id, cameras[{camera_node_id, shot_id, order, frame_start, frame_end, label}], transition_policy }`。
- **K04 範圍**：相機節點的**位址/朝向/roll**（Transform）、相機與鏡頭的對應、鏡頭**排序/鏡次/帧範圍**、切換的**資料**（cut/assist 標記）。
- **K05 範圍（本文件不定義）**：`shot_size`/`movement` enum、結構化攝影參數（焦距/運鏡/相機路徑語意）、軸線檢查（180/AXIS_180/eyeline/screen direction）、`movement` 曲線。K05 定義 `CameraSpec`，K04 提供節點/Transform 資料；K09 註冊 MCP 工具（command_id 冪等＋expected_revision）。
- 驗證：`camera_node_id` 存在且 `type=CAMERA`；`shot_id` 唯一（在 rig 內）；帧範圍有效（start<end、與 timeline 單元對得上；不對齊 → 錯誤/警告依 Chief 核准）；至少 1 鏡頭（否則 `MULTICAM_EMPTY`）。
- 輸出：`multicam.json`（schema_version, rig_id, scene_revision, cameras[]）；**不**產生影像。

## 6. 与 AssetRegistry（K03-D，13 類）對接 — 引用資產不可覆寫

- `MESH_REF.asset_ref` = `{asset_id, version}`（**pin 鍵**），不得以檔案路徑/名稱引用。
- 註冊表語彙（K03-D 實作，K04 只消費）：`ASSET_TYPES` 恰 13 類（`asset_registry.py` L20）；pin 鍵 `(asset_id, version)`；同 digest 重註冊 → 冪等 no-op；**不同 digest 覆寫 pinned → `ASSET_PINNED_OVERRIDE`**；未 pin 同版本不同 digest → `ASSET_CONFLICT`；非持有者釋放 → `PIN_FORBIDDEN`；驗證 digest 不符 → `ASSET_DIGEST_MISMATCH`；未知類型 → `ASSET_TYPE_UNKNOWN`。
- 場景引用規則：`asset_ref` 須已註冊且可 resolve（`REFERENCE_ASSET_INVALID` 若未登錄）；**場景寫入不得改寫 pinned 檔案**（只讀引用/新版本）；新版本註冊不得影響既有 pin。
- 授權：引用資產的 license 狀態須可查（`LICENSE_UNVERIFIED`/`LICENSE_CONFLICT` 語彙沿用）；場景資料可記 `license_status`，**不**因引用而自動改授權。
- 交換（GLB/GLTF/FBX/OBJ）註冊/驗證細節 → `BLENDER_EXCHANGE_SPEC.md` §5–6。

## 7. 与 `render_previs_3d` 橋接（既有單鏡頭 PNG）

- 既有：`production_pipeline.py` 的 `render_previs_3d` 產出**單鏡頭 PNG**（非真 3D）；K04 不重做渲染器。
- 橋接契約（每鏡頭一筆，**順序 deterministic**）：
  ```
  PrevisCameraRequest {
    schema_version: "k04.previs.camera.v1",
    scene_id, scene_revision, shot_id, camera_node_id,
    yaw, pitch, distance, fov,          // 既有 4 欄（度/單位須文件化；fov 垂直/水平須註明）
    clip_near, clip_far,                // 可選；缺省用渲染器預設
    output: { dir, ext: "png" },
    seed?                              // 若渲染器需要
  }
  PrevisCameraResult {
    ok, png_path, sha256, width, height, bytes,
    warnings[], error_code?
  }
  ```
- 約束：(a) 只傳遞 `yaw/pitch/distance/fov` 與必要定位（camera_node_id 供追蹤），**不**把 K05 的 `shot_size`/`movement` 語意塞入；(b) 多機位 = 多次呼叫**依 `order` 序**、非並行 GPU（GPU 互斥上限 1，`gpu_mutex`）；(c) 每次輸出固定路徑/臨時檔，完成後驗證 SHA/尺寸/非空，失敗 → 該鏡頭 `FAIL` 且**不**宣告整場成功；(d) `render_previs_3d` 行為/預設以實碼為準，**行號與參數名待實作前再核**（K04 `:623` 未逐行核）。
- 輸出檔案：`previs/<scene_id>/<rev>/<shot_id>__<camera_node_id>.png` + `manifest.jsonl`（append-only，含 sha256/尺寸/耗時/錯誤碼）。manifest 供 K10 證據帳本線條（K10 只消費/對帳，不改閘門邏輯）。
- 穩定性：同一輸入（scene_revision + camera 參數 + renderer 版本）應得到**可重現**輸出；若渲染器含隨機/時間要素，manifest 須記錄 `renderer_version` 與 `deterministic=false` 旗標；**實測重現性未驗**（L5 範圍，NOT RUN）。

## 8. 邊界（K04 vs K05/K09/K11）

| 項目 | K04（本文件） | K05 | K09 | K11 |
|---|---|---|---|---|
| Scene Tree/Transform/層級/環 | **定義/驗證** | — | — | 消費 |
| LightingRig 資料 | **定義/驗證** | — | — | 消費 |
| MultiCamRig 相機位址/排序/帧 | **定義/驗證** | — | 註冊工具（command_id 冪等） | 作為 presets 候選 |
| `shot_size`/`movement` enum、攝影參數語意、軸線/eyeline 檢查 | **不定義** | **定義**（K05-A~E） | 消費 CameraSpec | 整合 |
| GLB/GLTF/FBX/OBJ 匯入驗證/pin | **交換規格**（另一文件） | — | — | — |
| Blender 實機渲染/匯入執行 | **GATED NOT RUN**（L5） | — | — | L4 E2E 消費 |

- K04 實作**不得**做 `shot_size`/`movement` enum／軸線檢查（會與 K05-A 打架）；K05 **不得**重做場景樹/燈光/多機位資料。

## 9. 測試分級（L1–L4 純 CPU；L5 GATED）

- **L1（單元，純 CPU）**：節點 CRUD/ID 穩定/改名不改 ID；層級迴圈/自指/深度/節点上限/子节点上限（每項正反）；TRS 順序/四元數歸一/負 scale 警告/scale=0 錯誤；`world` 矩陣遞移一致；JSON 序列化固定精度重讀相等；snapshot/restore 走 K01（restore 產新 revision/不改寫歷史/locked_fields 保護）。
- **L2（功能）**：LightingRig 參數驗證（正/反/邊界）；rig 不能跨 scene；燈光節點型態錯誤；MultiCamRig 缺鏡頭/重複 shot_id/帧範圍無效；`previs` 橋接的 request/result 欄位與錯誤碼；多鏡頭**順序**確定（不並行）。
- **L3（相容/回溯）**：舊場景檔（無新欄）讀取 + 補預設；schema_version 升版向後相容；revisions/`expected_revision` 競態；manifest append-only 不改舊行；與 `render_previs_3d` 既有測試（`test_uni04_production_pipeline.py` 等）零回退（**現有測試數以實跑為準，本文件不主張**）。
- **L4（transport/端到端 CPU）**：以 stub renderer 替換 `render_previs_3d`（不 GPU），驗證多鏡頭依序呼叫、失敗隔離、manifest 完整、SHA 驗證；任意 K09 MCP 命令路徑（若啟用）以 fake adapter。
- **L5（GATED NOT RUN）**：真 3D/Blender 實機渲染、真 GLB 匯入、RTX 5090 實跑 —— 需用戶一次性核准＋GPU 互斥；本文件/本計畫**不**宣稱通過。
- **零新第三方**：全部驗證/序列化用標準庫＋既有 pydantic；blender-mcp-runner 為既有外部工具，不新增套件；若導入新依賴 → 須 Chief 核准並回寫計畫。

## 10. 錯誤碼（建議，待 Chief 核准）

`SCENE_CYCLE`、`SCENE_DEPTH_EXCEEDED`、`SCENE_NODE_LIMIT`、`SCENE_CHILD_LIMIT`、`NODE_NOT_FOUND`、`NODE_DUPLICATE_ID`、`TRANSFORM_INVALID`（非有限/四元數未歸一/scale=0）、`ASSET_REF_UNRESOLVED`、`ASSET_PINNED_OVERRIDE`（引用/覆寫 pinned）、`LIGHT_INVALID`、`LIGHT_RIG_CROSS_SCENE`、`MULTICAM_EMPTY`、`MULTICAM_DUPLICATE_SHOT`、`MULTICAM_FRAME_INVALID`、`CAMERA_NODE_INVALID`、`PREVIS_CALL_FAILED`、`PREVIS_OUTPUT_INVALID`（SHA/尺寸/空檔）、`REVISION_CONFLICT`。

## 11. 未驗／邊界聲明

- `production_pipeline.py:623` 行號、`render_previs_3d` 精確參數/預設/解析度/輸出名 — **未逐行核**（以函式存在為準）。
- `CAPABILITY_MATRIX.md`/`DEPENDENCY_GRAPH.md` — **未定位/未讀**，不作依據。
- 渲染重現性/輸出雜湊穩定性 — **未實測**（L5 NOT RUN）。
- 未跑測試／未開 Blender/GPU／未安裝；本文件不構成開刀核准，實作須 Chief 另核准＋指定 worktree/commit。
