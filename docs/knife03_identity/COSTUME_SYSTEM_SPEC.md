# COSTUME_SYSTEM_SPEC.md｜KNIFE 03 切片 A（規格）

- 任務：FILMPRINT-K03-A-SPECS（R0/L1，純規格文件；base `460db7cc0ae6722ce3cc469e8965a4831a0b4765`）
- 依據：`K03_PLAN.md`（§1c 缺口「Costume ID 系統」「Product/Brand Identity」）、`FP_DONOR_KNIFE_BACKLOG_e00ff9e.md`、`CHARACTER_IDENTITY_SPEC.md`（同目錄，本檔其換裝層）
- 範圍：Costume／Product/Brand Identity 的**資料 schema 與不變量**；不實作生成、不改既有 asset 存儲（K03-D 擴充 `asset_metadata.py`，本刀不改碼）。

## 1. 目標

1. Costume 具獨立 ID、版本、可跨集重用；換裝只影響 costume 層，不改身份 digest（`CHARACTER_IDENTITY_SPEC.md` §3 不變量）。
2. 統一 Costume 欄位，便於 QC（`identity_qc_service.py` 妝＋服一致性）與註冊（Asset Registry）。

## 2. Costume ID 系統

### 2.1 Costume ID 格式

- `costume_id = <project>-<character>-<seq>`（`seq` 遞增；不可重用、不可覆寫）。
- 版本：`revision` 整數≥1；`costume_revision` 每次變更遞增；`costume_set_digest` 見 §2.4。
- Costume 屬「可換層」：`CHARACTER_IDENTITY_SPEC.md` §3.1 將 costume/accessories/makeup 列為可換，換裝後 `identity_digest` 必不變。

### 2.2 欄位（schema）

| 欄位 | 型別 | 必填 | 說明 |
|---|---|---|---|
| `costume_id` | string | 是 | §2.1 |
| `character_id` | string | 是 | 所屬角色 |
| `revision` | int≥1 | 是 | costume 版本 |
| `name` | string | 否 | 顯示名 |
| `material` | string[] | 否 | 材質（棉/紗/…，可多） |
| `colors` | string[] | 否 | 顏色（Hex 或名，可多） |
| `textures` | string[] | 否 | 紋理 |
| `cut` | string | 否 | 剪裁（版型描述） |
| `size` | string | 否 | 尺寸（服飾規格；不等於身體尺寸） |
| `accessories` | object[] | 否 | 配件（名/位置/素材） |
| `logo` | object | 否 | Logo（位置/形狀/素材/權屬） |
| `front_ref` / `back_ref` | asset_id | 否 | 正反參考圖（缺則 `false`/null） |
| `asset_ids` | string[] | 否 | 所屬素材（去重、排序） |
| `cross_episode` | bool | 是（預設 false） | 是否跨集重用 |
| `source_episodes` | string[] | 否 | 來源集 |
| `updated_at` / `updated_by` | string | 是 | 更新紀錄 |
| `provenance` | object | 否 | 來源/授權摘要（→`ASSET_LICENSE_SCHEMA`） |

- `additionalProperties`：未列欄位 → 422 類錯誤（`COSTUME_SCHEMA_INVALID`），不得靜默丟棄。
- 空值約定：未知＝null；空陣列 `[]` 與 null 不同（`[]`＝明確無該項）。

### 2.3 正／反參考與版本

- `front_ref`/`back_ref` 指向 Asset Registry 的已驗證素材；不存在/未驗證 → `COSTUME_REF_INVALID`。
- 版本：新 revision 不覆寫舊 revision（舊版仍可引用）；pin 固定 `costume_id@revision`。
- 覆寫規則：生成路徑不得改寫已 APPROVED/LOCKED costume 的 pins；否則 → `COSTUME_LOCKED_OVERRIDE`（L4）。

### 2.4 摘要

- `costume_digest` = `canonical_digest({costume_id, revision, material, colors, textures, cut, size, accessories, logo, front_ref, back_ref, asset_ids, cross_episode})`（不含 `updated_at/by`，以免任何紀錄改動即變 digest）。
- `costume_set_digest` = 角色全部 active costume 的 `canonical_digest(sorted([costume_digest…]))`（跨集重用時依規則選 active 集）。

## 3. 跨集重用

- `cross_episode=true` 需 `source_episodes` 齊全；跨集引用須指向同一 `costume_id@revision`（不可用 current_version 替換）。
- 重用檢查：若目標集已有同 costume_id 但 revision 不同 → `COSTUME_CROSS_EPISODE_CONFLICT`（不得自動升/降）。
- 重用不修改原始 costume 紀錄；僅在角色側建立引用（`character_id`＋`costume_id@revision`）。

## 4. Product / Brand Identity 規範

| 項 | 規範 |
|---|---|
| Product | 商品參考圖/規格/材質/尺寸/包裝/Logo；`product_id` 獨立；可對應角色 costume（`product_costume_id`）但不可互相覆寫 |
| Brand | 品牌色（Hex 固定）、Logo 形狀/位置/權屬、語言/標記；`brand_id`；品牌色不可被生成改寫 |
| 鎖定 | Brand/Product 的鎖定參考（`locked_refs`）LOCKED；生成覆寫 → `BRAND_LOCKED_OVERRIDE` |
| 一致性 | `identity_qc_service.py` 檢查妝＋服；Product/Brand 為其擴充（K03-D），不改既有閘門邏輯 |
| 錯誤 | `PRODUCT_SCHEMA_INVALID`、`BRAND_SCHEMA_INVALID`、`PRODUCT_REF_INVALID`、`BRAND_LOCKED_OVERRIDE` |

## 5. 驗收對應（K03_PLAN §5）

- L1：Costume 欄位 schema、空陣列/null 約定、digest 規範化。
- L3：換裝後 `identity_digest` 不變、`costume_digest` 變、costumed 槽 pins 更新；face/hair/body pins 不變。
- L4：`costume_id@revision` 固定；覆寫被拒（`COSTUME_LOCKED_OVERRIDE`）；snapshot/restore 後 locked 不可變。
- L5：`ASSET_LICENSE_SCHEMA` 驗證（來源/授權/再分發/商用）；視覺一致性 GATED（NOT RUN）。

## 6. 未驗／待定

1. `size` 語彙（服飾 vs 身體）未定義統一值表。
2. `logo` 權屬欄位（版權/商標）與 `ASSET_LICENSE_SCHEMA` 勾稽方式待 K03-D 定。
3. 視覺一致性（實際生成）需 K07/G3＋GPU 核准 → GATED；mock 不冒充。