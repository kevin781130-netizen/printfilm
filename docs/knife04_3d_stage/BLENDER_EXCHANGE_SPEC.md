# BLENDER_EXCHANGE_SPEC — KNIFE 04 切片 A（GLB/GLTF/FBX/OBJ 安全匯入驗證＋AssetRegistry pin 對接＋blender-mcp-runner 橋接）

- 文件：`<AI_ROOT>/tmp\k04_docs\BLENDER_EXCHANGE_SPEC.md`（整合階段將入 `docs/knife04_3d_stage/`）
- 撰寫：solar mini（R0/L1，唯讀規劃文件；未改碼、未 git 寫入、未 GPU/Blender、未安裝）
- 基準：`47f051a374bbbadbfb8839f82b9546767353275d`（`k03/d-registry-integrate`，`<FP_ROOT>/.work\wt-k03-d`，實測 HEAD 一致／工作樹乾淨）
- 依據（唯讀）：`<AI_ROOT>/tmp\K04_PLAN.md`（T3/T4/U2）、`K04_PLAN_QA.md`（#W962）、`K03_D_QA.md`（13 類/pin 語彙/授權）、`K05_PLAN_QA.md`（#W966）
- 性質：**規格書**，非實作；不啟動 Blender/Blender MCP；不寫入產品碼；L5 一律 GATED NOT RUN。

## 0. 校正落實（對應 K04_PLAN_QA）

| # | 校正 | 本文件落實 |
|---|---|---|
| 1 | 重錨 `47f051a3`/`wt-k03-d` | 首段基準；K04 計畫本身仍需 Chief 重錨（本文件不改 K04_PLAN） |
| 2 | `scene3d.ts`/`DirectorEditor.tsx` 存在 | §2 明確前端檔案存在；本文件只處理匯入/交換，不重做前端 |
| 3 | K04＝交換契約；K05＝`shot_size`/`movement`/攝影參數/軸線 | §8 邊界：本文件不定義攝影語意/軸線；GLB 匯入只產生場景/資產資料 |
| 4 | 零新第三方 | §9：驗證/解析用標準庫＋既有 pydantic；blender-mcp-runner 為既有外部工具（`<AI_ROOT>/blender-mcp-runner`），不新增套件、不進主代碼 |
| 5 | L1–L4 純 CPU；L5 真 3D/Blender 實機 **GATED NOT RUN** | §7/§9；L5 需用戶核准＋GPU 互斥，未跑 |
| 6 | 引用 13 類註冊表/pin 防覆寫 | §5/§6 完整對接（`ASSET_PINNED_OVERRIDE`/`ASSET_CONFLICT`/`PIN_FORBIDDEN`/`ASSET_DIGEST_MISMATCH`/`ASSET_TYPE_UNKNOWN`/`REFERENCE_ASSET_INVALID`） |
| 7 | `CAPABILITY_MATRIX.md`/`DEPENDENCY_GRAPH.md` 狀態 | §9 未驗：仍未定位/未讀，不作依據 |

## 1. 目的／範圍

- 目的：定義**產品端**的匯入安全驗證契約與**外部 Blender 交換**的橋接介面（blender-mcp-runner），使匯入可機械驗證、可稽核、不可覆寫 pinned 資產。
- 非目標：不是 Blender 插件/載入器內容；不執行匯入；不改 `<AI_ROOT>/blender-mcp-runner`；不把 Blender 路徑/埠硬編進主代碼；不跑真實 Blender/ GPU。

## 2. 既有基礎（唯讀）

- `blender-mcp-runner` 為**獨立工具**（`<AI_ROOT>/blender-mcp-runner`），本地 MCP（配置：`localhost:9876`；Blender `<AI_ROOT>/Blender\blender-5.2.5-windows-x64\blender.exe`；`UV_CACHE_DIR=<AI_ROOT>/uv-cache`），**未整合進主代碼**（K04 T3/T4 描述正確）。團隊限制：僅一位 Bot 寫入同一 Blender 實例/場景（寫入鎖）、禁止多重重型 GPU 渲染同時、埠不得暴露公網、未確認不得關閉使用者原開 Blender。
- K03-D 註冊表：`asset_registry.py`（`ASSET_TYPES` 13 類 L20、`ASSET_PINNED_OVERRIDE` L105）；`asset_metadata.py`（`validate_license_spec`/`validate_costume_spec`/`compute_costume_digest`）。
- `production_pipeline.py` 含 `render_previs_3d`（單鏡頭 PNG；`:623` 未逐行核）。
- 前端 `canvas/scene3d.ts`、`DirectorEditor.tsx` **存在**（`wt-k03-d`）。

## 3. 支援格式與檔案安全驗證（產品端，純 CPU）

### 3.1 允許／拒絕
- 允許副檔名（不分大小寫）：`.glb`、`.gltf`、`.fbx`、`.obj`；**拒絕**其餘（含 `.blend`、`.exe`、`.zip`、脚本/宏檔）→ `UNSUPPORTED_FORMAT`。
- 雙副檔名（`model.obj.exe`）、空白/控制字元、超長路徑 → 拒絕 `INVALID_FILENAME`。
- 入口：僅接受**已核准的匯入根**（Chief 核准的目錄/沙盒），不接受呼叫端任意絕對路徑；解析後須落在根內（`Path.resolve` + `is_relative_to`），否則 `PATH_TRAVERSAL`。

### 3.2 路徑穿越／壓縮／符號連結
- 壓縮容器（GLB 是自包含；GLTF 的 `.bin`/texture 須在根內）：**禁止絕對路徑/`..`/絕對 URI/`file:`/`http(s):`**；解壓時逐項檢查（zip slip），絕對路徑或穿越 → `ARCHIVE_PATH_TRAVERSAL`。
- 禁用/拒絕**符號連結與硬連結**參照（含 `/proc/self/fd`、Windows 裝置路徑 `\\.\`、ADS `file.txt:stream`）→ `SYMLINK_OR_DEVICE_REF`。
- 解壓/解析前先算**壓縮後上限**：GLB JSON chunk 與 BIN 總長、GLTF 參照檔總和、FBX/OBJ 文字檔大小；超過 → `SIZE_LIMIT_EXCEEDED`（解壓炸彈防護：逐流讀取上限，不一次 `read()` 全檔）。

### 3.3 大小／雜湊
- 單檔上限（預設，Chief 可核准）：例如 512 MB（可配置，**不得低於既有工作流**）；超限 `SIZE_LIMIT_EXCEEDED`。
- 計算 **SHA-256（原始檔）**、逐塊讀取（記憶體上限）；記錄 `sha256`、`bytes`、`format`、`sha256_` 抽出二進位（如 GLB BIN/GLTF 參照檔）。
- 匯入前後**兩次**雜湊（原始/提取後）比對；不符 → `INTEGRITY_MISMATCH`（fail-closed）。

### 3.4 磁碟／簽章（magic bytes）與結構
- **GLB**：magic `0x46546C67`（「glTF」）、version（支援 2）、總長＝chunk 總和；JSON chunk（UTF-8、可含空白/NaN 政策）、BIN chunk；`buffers[].uri` 必須為內嵌（或根內相對）；JSON 解析失敗 → `INVALID_GLB`。
- **GLTF (.gltf)**：JSON；`buffers[].uri` 僅允許根內相對/內嵌 data URI（**data URI 規模上限**）；`images[].uri` 同規則；非法 URI → `INVALID_GLTF_URI`。
- **FBX**：二進位 magic `Kaydara FBX Binary  \x00`（含版本）或 ASCII 頭 `FBX`；解析失敗 → `INVALID_FBX`；**不執行** FBX 內任何腳本/外部參照（FBX 不應含可執行腳本；若偵測可疑外來參照 → `SUSPICIOUS_REFERENCE`）。
- **OBJ**：純文字；接受 `v/vt/vn/f/l/g/s/usemtl/usemat/o/group` 常見行；**不**支持外部圖片取得（`mtl` 內圖片路徑只允許根內相對，否則 `UNRESOLVED_TEXTURE_REF`）；不正數/巨大面數 → `INVALID_OBJ`/`GEOMETRY_LIMIT`。
- 幾何上限（預設，Chief 核准）：頂点/面/節點/材質/贴图數上限；超限 → `GEOMETRY_LIMIT`（可降級匯入須 Chief 核准，否則拒絕）。
- 權限/副作用：**不**執行外部轉換器（除經 §4 橋接且允許）、**不**網路抓取（texture/model 只讀本地）、**不**寫入匯入根以外路徑、**不**改系統環境/注册表。

### 3.5 驗證順序（fail-closed）
1. 入口/路徑 → 2. 副檔名/檔名 → 3. 大小/雜湊（原始） → 4. 容器/穿越/壓縮上限 → 5. magic/結構解析 → 6. 幾何/資源上限 → 7. 提取/複製到沙盒（隨機名） → 8. 抽出二進位/圖片雜湊 → 9. 註冊/（可選）pin → 10. 結果回寫。
任何步驟失敗 → **整筆拒絕**（不產生部分註冊），錯誤碼含步驟與原因；既有資產/場景**不受影響**。

## 4. blender-mcp-runner 橋接介面（外掛式，非硬編）

- 原則：主代碼**不** import runner、不硬編 Blender 執行檔/埠；只透過**adapter 介面**（可 plug）；runner 為外部工具，本機（`localhost:9876` 為既有配置），**埠不得暴露公網**。
- Adapter 契約（建議 Python Protocol，具體實作待 Chief/實作刀）：
  ```
  BlenderExchangeAdapter:
    capabilities() -> {formats, max_bytes, units, up_axis, export_formats, versions}
    import_exchange(req: ImportRequest) -> ImportResult
    cancel(exchange_id) -> bool
  ImportRequest {
    schema_version, source: {path, sha256, bytes, format},
    scene_profile: {units, up_axis, scale_to_m},
    output: {format: "glb", include_textures: bool, resolve_options},
    timeout_s, exchange_id (client 生成, 冪等)
  }
  ImportResult {
    ok, exchange_id, output: {path, sha256, bytes},
    stats: {nodes, meshes, materials, textures, polygons?},
    warnings[], error_code?, log_ref (紅acted)
  }
  ```
- 規則：(a) `exchange_id` 冪等——同一 request（含 sha256）重送回首結果或拒絕（`IDEMPOTENCY_KEY_REUSED` 族），不重跑昂貴匯入；(b) 超時/崩漿/非 0 退出 → **fail-closed**，保留既有 previs PNG/資產，部分結果不註冊；(c) **單寫入鎖**：同一 Blender 實例/場景僅一位寫入者；多重重型 GPU 渲染不得同時；(d) 不得從主代碼/測試**啟動** Blender（測試用 `FakeAdapter`，確定性、無 Blender）；(e) 真實執行須用戶核准＋`gpu_mutex`（RTX 5090 上限 1）＋L5 GATED；(f) 日誌/結果**遮蔽**憑證/敏感路徑（依環境），不寫入產品碼庫；(g) 失敗不改系統 ACL/排程/簽章；(h) 不暴露本地埠到公網/不開無認証端點。
- 橋接輸出只交給 §3 驗證/註冊流程（不是直接進場景）；runner 回傳的檔案須**重新**做 SHA/大小/格式（信邊界：外部工具輸出不可信）。

## 5. AssetRegistry（13 類）pin 防覆寫對接

- 註冊：`asset_id`（穩定，來自 producer/manifest；匯入端生成須唯一/可稽核）、`version`（建議 `major.minor.patch` 或內容短戳）、`digest`（SHA-256 裸 hex，K03 斷言去 `sha256:` 前綴比對）、`type`（13 類之一，`ASSET_TYPE_UNKNOWN` 若否）、`provenance`（含 license/來源；`validate_license_spec`）。
- 授權：`require_verified_license` 路徑 → 無 provenance/`status≠confirmed` → `LICENSE_UNVERIFIED`；prohibited+commercial/redistribute/modification → `LICENSE_CONFLICT`（K03-D 語彙）。匯入**不**自動取得授權；狀態記錄，不宣稱 VERIFIED。
- Pin 不可變（K03-D 雙證）：pinned `(asset_id, version)` 同 digest → 冪等 no-op；**不同 digest → `ASSET_PINNED_OVERRIDE`**（拒絕覆寫）；未 pin 同版本不同 digest → `ASSET_CONFLICT`；**新版本 v2 註冊不觸 v1 pin**（pin 鍵含 version）；非持有者釋放 → `PIN_FORBIDDEN`；持有者釋放成功；verify digest 不符 → `ASSET_DIGEST_MISMATCH`；未登錄 resolve → `REFERENCE_ASSET_INVALID`。
- 場景/交換整合：匯入完成後**以新版本註冊**（不覆寫 pinned 同版本）；場景引用須 resolve 成功；**不得**以匯入覆寫 pinned 檔案或改 pinned 版本內容；清理/釋放須持有者＋`PIN_FORBIDDEN` 檢查；跨集（若適用）沿用 `COSTUME_CROSS_EPISODE_CONFLICT` 等既有語彙（K03-D）。
- 檔案存放：版本化/不可變儲存（或等效），匯入寫入新目錄/新檔；原子化（先寫 tmp → 驗 → 登錄/搬移）；失敗清理 tmp（不留孤兒）。

## 6. 錯誤碼（建議，待 Chief 核准）

`UNSUPPORTED_FORMAT`、`INVALID_FILENAME`、`PATH_TRAVERSAL`、`ARCHIVE_PATH_TRAVERSAL`、`SYMLINK_OR_DEVICE_REF`、`SIZE_LIMIT_EXCEEDED`、`INTEGRITY_MISMATCH`、`INVALID_GLB`/`INVALID_GLTF_URI`/`INVALID_FBX`/`INVALID_OBJ`/`GEOMETRY_LIMIT`、`UNRESOLVED_TEXTURE_REF`、`SUSPICIOUS_REFERENCE`、`ASSET_TYPE_UNKNOWN`、`ASSET_CONFLICT`、`ASSET_PINNED_OVERRIDE`、`PIN_FORBIDDEN`、`ASSET_DIGEST_MISMATCH`、`REFERENCE_ASSET_INVALID`、`LICENSE_UNVERIFIED`/`LICENSE_CONFLICT`、`BRIDGE_UNAVAILABLE`/`BRIDGE_TIMEOUT`/`BRIDGE_FAILED`、`IDEMPOTENCY_KEY_REUSED`、`WRITE_LOCK_TIMEOUT`。

## 7. 測試分級（L1–L4 純 CPU；L5 GATED）

- **L1（單元）**：副檔名/檔名/路徑穿越/ADS/符號連結/壓縮穿越/解壓炸彈/大小上限/雜湊雙比對/每格式 magic 與結構（正/反/邊界）；`FakeAdapter` 成功/失敗/超時/重送冪等；鎖（單寫/超時）。
- **L2（功能）**：完整驗證流程各步失敗隔離（不部分註冊）；GLB→場景資料對應（transform 單位/up axis/縮放）；圖片/資源解析；註冊 13 類/未知類型；授權四態（verified/pending/conflict/prohibited）；pin 冪等/override/新版本不動舊 pin/非持有者釋放。
- **L3（相容/回溯）**：舊版檔/缺省欄位；GLB 版本 2/JSON 填充；FBX ASCII vs 二進位；OBJ 常見子集；註冊表升版/遷移（相容擴充＋可回滾）；既有資產零回退（`test_roundtrip` 等既有測試以實跑為準，本文件不主張數字）。
- **L4（transport/端到端 CPU）**：adapter 介面契約測（FakeAdapter）、錯誤映射、冪等/重試、寫入鎖、manifest/稽核（append-only）、與 K10 證據線串接（K10 只消費/對帳）；不 GPU/不 Blender。
- **L5（GATED NOT RUN）**：真 Blender 匯入/真 3D 渲染（RTX 5090）— 用戶核准＋`gpu_mutex`＋實機；本文件/計畫不宣稱通過。
- **零新第三方**：標準庫（json/zipfile/hashlib/struct/pathlib/tempfile）＋既有 pydantic；blender-mcp-runner 為既有外部工具，不新增套件；新依賴須 Chief 核准。

## 8. 邊界（K04 vs K05/K09/K11）

| 項目 | 本文件（K04） | K05 | K09 | K11 |
|---|---|---|---|---|
| 檔案格式/安全/雜湊/解壓 | **定義/驗證** | — | — | 消費 |
| AssetRegistry 註冊/pin/授權 | **對接**（K03-D 實作） | — | — | 驗收消費 |
| Blender 執行/匯入 | **橋接規格**（執行 GATED NOT RUN） | — | MCP 命令（若以 exchange 為命令，command_id 冪等＋expected_revision） | L4 E2E |
| `shot_size`/`movement`/攝影參數/軸線 | **不定義** | **定義** | 消費 CameraSpec | 整合 |

## 9. 未驗／邊界聲明

- `CAPABILITY_MATRIX.md`/`DEPENDENCY_GRAPH.md` — **未定位/未讀**，不作依據。
- `render_previs_3d` 參數/輸出（`:623` 未逐行核）；`asset_registry.py` 13 類**逐類名**（commit/QA 稱 13，未逐一列舉）— 未逐項核。
- runner 實際 API/埠/版本 — **未連線/未測**（依既有團隊配置記載；不得當實測）。
- 匯出/匯入的**重現性/雜湊穩定性** — **未實測**（L5 NOT RUN）。
- 未跑測試／未開 Blender/GPU／未安裝；本文件不構成開刀核准；實作須 Chief 核准＋指定 worktree/commit，且不得 `-Apply`/提權/改系統 ACL/排程/簽章。
