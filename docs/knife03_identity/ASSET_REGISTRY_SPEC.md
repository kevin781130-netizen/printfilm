# ASSET_REGISTRY_SPEC.md｜KNIFE 03 切片 A（規格）

- 任務：FILMPRINT-K03-A-SPECS（R0/L1，純規格文件；base `460db7cc0ae6722ce3cc469e8965a4831a0b4765`）
- 依據：`K03_PLAN.md`（§1a 既有資產服務／§1c 統一 Asset Registry 缺口／§7 K03-D）、`FP_DONOR_KNIFE_BACKLOG_e00ff9e.md`、`ASSET_LICENSE_SCHEMA.md`（同目錄）
- 範圍：13 類資產的**統一收斂介面**與「引用資產不得被新生成覆寫」之 pin/不可變保證；**registry 為收斂層，不改既有存儲**（K03-D 建 `asset_registry.py`，本刀不改碼）。

## 1. 目標與原則

1. 13 類資產以同一介面（查/驗/引用/鎖定）收斂；類型差異由 adapter 承接。
2. 引用資產不可被新生成覆寫：pin 固定 `asset_id@version/digest`；生成/覆寫路徑試圖改寫 → 拒止。
3. 不複製/重複註冊素材（`REFERENCE_COMPILER_CONTRACT` §2-6 移植）。
4. 純 Python（hashlib/json）＋既有 PIL；無新依賴。

## 2. 13 類資產（收斂分類）

| # | 類型 | 典型素材 | 引用語彙 |
|---|---|---|---|
| 1 | character_ref | 角色正/側/背/45° 等槽圖 | `character_slot` |
| 2 | costume_ref | costume 正反/配件 | `costume_ref` |
| 3 | product_ref | 商品/品牌圖 | `product_ref` |
| 4 | previs | previs 圖/影 | `previs_ref` |
| 5 | storyboard | 分鏡圖 | `storyboard_ref` |
| 6 | frame_first | 首幀圖 | `first_frame_ref` |
| 7 | frame_video | 成片/片段 | `video_ref` |
| 8 | audio | 配音/音效 | `audio_ref` |
| 9 | voice | 聲音參考 | `voice_ref` |
| 10 | texture | 材質/紋理 | `texture_ref` |
| 11 | logo_brand | Logo/品牌 | `brand_ref` |
| 12 | reference_style | 風格/調色參考 | `style_ref` |
| 13 | doc_metadata | 說明/規範文件 | `doc_ref` |

- 每類 `asset_type` 固定字串；未列 → `ASSET_TYPE_UNKNOWN`（不得猜測）。
- 13 類為**收斂清單**，既有 drama asset 家族可經 adapter 對應；不要求既有存儲改名。

## 3. 統一介面（`asset_registry`）

| 操作 | 輸入 | 輸出/錯誤 |
|---|---|---|
| `register` | 資產記錄（project/version/digest/media_ref/kind） | 去重；同 content 同 id→不新增；衝突→`ASSET_CONFLICT` |
| `verify` | asset_id/version | 串流重算 SHA-256；缺檔/篡改→`ASSET_DIGEST_MISMATCH`/`ASSET_MISSING` |
| `resolve` | asset_id/version/pin | 解析 media_ref（PathGuard 通過）；失敗→`REFERENCE_ASSET_INVALID` |
| `pin` | asset_id/version/holder | 建立 pin（不可變）；已有不同 pin→`ASSET_PIN_CONFLICT` |
| `release_pin` | pin/holder | 僅持有者/授權可釋；否則 `PIN_FORBIDDEN` |
| `list` | project/type/filter | 列表（不含 bytes） |
| `snapshot` | project | 唯讀快照（供 bundle 編譯） |

- 記錄欄位：`asset_id`/`project_id`/`type`/`version`/`digest`(SHA-256 小寫)/`media_ref`/`kind`/`created_at`/`source`/`provenance`。
- `digest` 計算：逐檔 SHA-256；多檔/集合 → 集合 digest（`canonical_digest(sorted([file_digest]))`，契約口徑）。
- 不含圖片 bytes（契約 §1 `assets` 規定）。

## 4. pin／不可變保證（「引用資產不得被新生成覆寫」）

1. **pin 模型**：`pin = {asset_id, version, digest, holder, scope, created_at}`；pin 存在即該版本不可被生成/覆寫。
2. **覆寫判定**：任何寫入/覆寫路徑先查 pin：
   - 無 pin → 允許（舊行為）；
   - 有 pin 且目標為同一 `asset_id@version` 且 digest 相同 → 冪等（視為無變，記 no-op）；
   - 有 pin 且目標不同 digest/version → **拒止** `ASSET_PINNED_OVERRIDE`（K03-D 錯誤碼；舊碼 `PATH`/`IMMUTABLE` 保留）。
3. **bundle 引用**：bundle 的 `assets` 僅列 pin 版本（K03-C 驗收）；bundle 編譯時重算 digest，改動→`ASSET_DIGEST_MISMATCH`。
4. **新版本**：新增無關資產/版本不使既有 pin 失效（契約 §2-5）；相關 metadata/bytes 變更則 pin 失效（需重 pin 或重新編譯）。
5. **不可變鍵**：`asset_id`/`project_id`/`digest` 屬 IMMUTABLE（K01 `IMMUTABLE_KEYS` 延伸，另刀如需）。
6. **刪除**：僅限暫存；**不得刪已核准/pinned 產物/首幀/成片**（K03_PLAN/K02 回滾 SOP 一致）。

## 5. 驗收對應（K03_PLAN §5）

- L1：13 類型、register 去重/衝突、verify 串流 digest。
- L2：跨 shot 引用解析一致；bundle 編譯兩次一致。
- L3：換裝不影響資產 pin（costume 層 pin 更新、身份層不變）。
- L4：pinned 覆寫被拒（`ASSET_PINNED_OVERRIDE`）；snapshot/restore 後 pin/不可變鍵不變。
- L5：`ASSET_LICENSE_SCHEMA` 驗證；視覺一致性 GATED（NOT RUN）。

## 6. 未驗／待定

1. 13 類與既有 drama asset 家族的逐項對應表（K03-D 接口盤點，K03_PLAN §1c/§6 標）。
2. 集合 digest 的 canonical 細節（多檔/空集合）待 K03-D 定。
3. 與 `asset_metadata` 快照的勾稽（快照 vs registry）待 K03-D；本文件為規範。