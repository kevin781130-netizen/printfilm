# CHARACTER_IDENTITY_SPEC.md｜KNIFE 03 切片 A（規格）

- 任務：FILMPRINT-K03-A-SPECS（R0/L1，純規格文件；base `460db7cc0ae6722ce3cc469e8965a4831a0b4765`，分支 `k02/s3-routes-docs`）
- 依據：`<AI_ROOT>/tmp\K03_PLAN.md`（§1a 已具備／§1b 供體／§1c 缺口／§5 L1–L5／§7 切片）、`FP_DONOR_KNIFE_BACKLOG_e00ff9e.md`、`E:\ShuZhidaoyan\REFERENCE_COMPILER_CONTRACT.md`（`h3.reference_bundle.v1`）
- 範圍：僅規範**身份資料層**（槽位／欄位／digest／審批）。不搬 `reference_compiler.py`／`character_workshop.py` 本體（K03_PLAN §1b：ADAPT-rewrite／薄層適配）。
- 不構成開刀核准；實作由 K03-B 槽位＋digest、K03-C bundle 適配另行執行。

## 1. 目標與原則

1. 多視圖槽位：以**槽位（slot）**描述角色視覺素材，不以單一「參考圖」概括。
2. 身分欄位分離：Face／Hair／Body／Skin／Costume／Accessories／Makeup／Expression／Pose 為**獨立欄位**；Costume 屬「可換」層，其餘屬「身份不變量」。
3. **換裝身份不變量**：換裝只變 Costume 層 digest 與 costumed 槽 pins；Face/Hair/Body/Skin 層 digest 與槽 pins **必須不變**（L3 驗收）。
4. 審批流：PENDING→APPROVED→LOCKED；未 APPROVED 槽不得進 bundle；LOCKED 不得被生成覆寫。
5. 全部 pure Python（hashlib/json），無新依賴（K03_PLAN §4）。

## 2. 槽位模型（`character_slot_model`，K03-B 實作）

### 2.1 槽位清單（12 槽，缺項即 REQUIRED 除外註明）

| 槽 ID | 型別 | 必填 | 說明 |
|---|---|---|---|
| `front` | image | 是 | 正面 |
| `side` | image | 是 | 側面 |
| `back` | image | 是 | 背面 |
| `angle_45` | image | 否 | 45° 三視 |
| `full_body` | image | 否 | 全身 |
| `half_body` | image | 否 | 半身 |
| `face_closeup` | image | 否 | 臉部特寫 |
| `expression` | image[] | 否 | 表情（可多） |
| `pose` | image[] | 否 | 姿勢（可多） |
| `body_proportion` | spec | 否 | 身體比例（數值/描述） |
| `age` | spec | 否 | 年齡（驗證用，不覆寫既有） |
| `voice` | ref | 否 | 聲音參考（可選，不生成） |

- 每槽：`slot_id`／`kind`(image|spec|ref)／`required`／`status`(PENDING|APPROVED|LOCKED)／`asset_id`／`digest`／`bound_at`／`approved_by`／`locked_at`／`revision`。
- 槽 digest 規範：`canonical_digest({slot_id, asset_id, digest, bound_at, revision})`（契約 §3 的 canonical JSON/SHA-256 口徑；`digest` 欄位自身不納入）。

### 2.2 必須／可選

- 必填（L1）：`front`、`side`、`back`；缺任一→`REQUIRED_SLOT_EMPTY`（沿用供體語彙），bundle 拒絕 `LOCKED_CHARACTER_SLOT_REQUIRED`。
- 可選槽缺省：不形成 error，bundle 僅包含已綁定槽；`SLOT_REVIEW_INCOMPLETE` 僅在「必填槽未全部 APPROVED」或「review 尚未完成」時。

## 3. 身分欄位分離與不變量

### 3.1 欄位分層（`character_identity` 受保護元資料）

| 層 | 欄位 | 換裝影響 | 備註 |
|---|---|---|---|
| 身份不變 | `face`、`hair`、`body`、`skin`、`age`、`voice` | **不變** | digest 不可因 costume 改變 |
| 可換 | `costume`、`accessories`、`makeup`（造型可換） | 變 | costume digest 變；costumed 槽 pins 更新 |
| 表達 | `expression`、`pose` | 可換（情境） | 為槽位非身分核心 |

- `identity_digest` = `canonical_digest({face,hair,body,skin,age,voice 各欄位值/槽 digest})`；**不含** costume/accessories/makeup。
- `costume_digest` = `canonical_digest({costume/accessories/makeup 欄位＋costumed 槽 pins})`。
- 不變量斷言（L3）：`identity_digest` 前後相等；`costume_digest` 改變（除非衣物完全相同；完全相同視為 no-op 並記 `unchanged`）。

### 3.2 身分欄位寫入權限

- `character_identity.py` 為唯一寫入保護元資料的服務（P0 保護，K03_PLAN §1a）；K03 只新增欄位 schema，不改寫入權限。
- 任何生成/覆寫路徑不得寫入 `face/hair/body/skin/age/voice`；否則 → `IMMUTABLE_FIELD_WRITE`（K01 IMMUTABLE_KEYS 延伸，另刀如需）。

## 4. 槽位審批流（PENDING→APPROVED→LOCKED）

1. **PENDING**：槽已綁定 asset，尚未審批。
2. **APPROVED**：審批人（人工 or 經核准流程）核對槽內容；記 `approved_by`／`approved_at`。
3. **LOCKED**：進 bundle 前或驗收鎖定；LOCKED 槽不得被新生成覆寫（見 §5）。
- 轉移規則：PENDING→APPROVED 需審批；APPROVED→LOCKED 需 bundle 驗收/鎖定事件；**不得跳步**；LOCKED→PENDING 僅人工顯式 re-open（記 audit）。
- bundle 組裝前：所有必填槽須 APPROVED；缺 → `SLOT_REVIEW_INCOMPLETE` / `LOCKED_CHARACTER_SLOT_REQUIRED`。
- 審批不等於視覺驗收：L5 視覺一致性仍 GATED（K07/G3＋用戶核准 GPU）。

## 5. `h3.reference_bundle.v1` 整合（契約語彙移植）

- `characters` 固定角色 id/version/digest、`pack_asset_id`、`asset_set_digest`、`slots`、`front/side/back` 三視圖（＋K03 其餘槽）。
- 驗收（契約 §2 移植）：
  1. 資產屬本 project、合法版本、路徑通過 Film IR/PathGuard。
  2. 每次 compile 串流重算 SHA-256，缺檔/篡改→`REFERENCE_ASSET_INVALID`/`REFERENCE_ASSET_MISSING`/`ASSET_DIGEST_MISMATCH`。
  3. 角色須有 `04C APPROVED_LOCKED` Pack；所選槽 APPROVED；`concept/face/front/side/back` 不可缺。
  4. Pack 資產存在於固定角色版本（image kind/media_ref/Digest 相同），**不以 current_version 替換 pins**。
  5. 固定舊版本不因新增無關角色版本失效；相關 metadata/bytes 變更則失效。
  6. 不複製/重複註冊素材。
- 拒絕碼（移植）：`LOCKED_CHARACTER_PACK_REQUIRED`、`LOCKED_CHARACTER_SLOT_REQUIRED`、`PACK_ASSET_MISMATCH`、`REFERENCE_ASSET_INVALID`、`REFERENCE_ASSET_MISSING`、`ASSET_DIGEST_MISMATCH`、`MOTION_MANIFEST_INVALID`、`MOTION_CHARACTER_PIN_REQUIRED`；加 K03 本身：`REQUIRED_SLOT_EMPTY`、`SLOT_REVIEW_INCOMPLETE`、`IMMUTABLE_FIELD_WRITE`、`COSTUME_INVARIANT_VIOLATION`。
- Bundle 含 `digest` = canonical_digest(bundle excluding digest)；無 Provider/模型名/payload/執行權限（契約 §1）。

## 6. 驗收對應（K03_PLAN §5）

- L1：槽位模型單元（必填/空槽）、digest 規範化（同內容同 digest、位元組變則變）。
- L2：跨 shot 角色 digest/槽 pins 一致；bundle 兩次編譯一致；缺 APPROVED→拒絕。
- L3：換裝後 identity digest 不變、costume digest 變、face/hair/body 槽 pins 不變。
- L4：snapshot/restore 後 locked_fields/project_id 不可變；pinned 資產覆寫拒止。
- L5：審批流轉（PENDING→APPROVED→LOCKED）；未審批不進 bundle；`ASSET_LICENSE_SCHEMA` 驗證；**視覺一致性 GATED（NOT RUN，mock 不冒充）**。

## 7. 未驗／待定

1. `_payload`/digest 的 canonical JSON 細節（空白/鍵序）以契約與 K03-B 實作最終確定（本文件為規範，非實作）。
2. `age/voice` 之實體來源（既有 identity 欄位 vs 外部 ref）未核。
3. L5 視覺一致性需 K07/G3＋權重授權（Qwen-Edit/H3 未確認）→ GATED。
4. 供體 `character_workshop.py` 67.7KB 本體未逐行讀（僅 SLOT_SPECS/digest/issues 盤點）；本規格依 K03_PLAN §1b 薄層適配，不依賴其本體。