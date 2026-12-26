# ASSET_LICENSE_SCHEMA.md｜KNIFE 03 切片 A（規格）

- 任務：FILMPRINT-K03-A-SPECS（R0/L1，純規格文件；base `460db7cc0ae6722ce3cc469e8965a4831a0b4765`）
- 依據：`K03_PLAN.md`（§1d 授權待確認／§1c 授權追蹤缺口／§7 K03-D）、`FP_DONOR_KNIFE_BACKLOG_e00ff9e.md`、`ASSET_REGISTRY_SPEC.md`（同目錄）
- 範圍：資產來源、授權條款、再分發／商用旗標、血緣註記的 **schema 與校驗**；不替代法律判斷，僅資料契約。

## 1. 目標

1. 每個資產（或資產集）可查：來源、授權、可否再分發/商用、版本、血緣。
2. 未確認授權不得當「可自由使用」；缺項→校驗失敗（fail-closed 於 bundle/生成）。
3. 血緣註記：供體移植（ShuZhidaoyan）標明原檔/契約/測試與其授權狀態；K03 只移植契約語彙，不搬本體。

## 2. 資產授權 schema（`license` object）

| 欄位 | 型別 | 必填 | 說明 |
|---|---|---|---|
| `license_id` | string | 是 | 授權/條款識別（自定義/內建） |
| `source` | object | 是 | `{type, name, url?, path?, retrieved_at, attribution}`；type：`user_supplied`/`generated`/`donor_code`/`third_party`/`public_domain`/`unknown` |
| `terms` | string | 是 | 條款摘要（不存全文；需全文時 `terms_ref`） |
| `terms_ref` | string | 否 | 條款文件/URL（若有） |
| `commercial` | bool | 是 | 可否商用 |
| `redistribute` | bool | 是 | 可否再分發 |
| `modification` | bool | 是 | 可否修改/再生成 |
| `share_alike` | bool | 否 | 傳染性（若有） |
| `attribution` | string[] | 否 | 署名要求 |
| `restrictions` | string[] | 否 | 限制清單 |
| `provenance_chain` | object[] | 否 | 血緣（上游 asset/license 遞迴） |
| `authorization_status` | enum | 是 | `confirmed`/`pending`/`unknown`/`prohibited` |
| `verified_by` / `verified_at` | string | 否 | 確認人/時間 |
| `notes` | string | 否 | 備註 |

- `additionalProperties`：未列欄位 → `LICENSE_SCHEMA_INVALID`（不得靜默丟棄）。
- `authorization_status` 與旗標一致性：
  - `prohibited` 且 `commercial`/`redistribute`/`modification` 任 true → `LICENSE_INCONSISTENT`。
  - `unknown`/`pending` → 既有產品/輸出不得標「自由使用」；bundle/生成 gate 拒絕（`LICENSE_UNVERIFIED`，除非 Chief 明確放行）。
  - `confirmed` 但旗標缺 → `LICENSE_SCHEMA_INVALID`（bool 必填）。

## 3. 血緣註記（provenance）

- `provenance_chain[]`：每項 `{asset_id/version, license_id, source_type, relation}`；遞迴至 `source.type`。
- 供體程式碼（`reference_compiler.py`／`character_workshop.py` 等）：根層無 LICENSE → 沿用**血緣註記慣例**（既有 5 項移植先例），檔頭標記「供體/契約/測試，授權待 Chief 核准」；不聲明無版權。
- 契約文件（`REFERENCE_COMPILER_CONTRACT.md`）本身無授權標記 → 以設計文件處理；移植實作以血緣註記。
- 模型權重：**Qwen-Edit（鎖臉修圖）／H3 ref2va 授權未確認**；K03 身份層不依賴生成，但 L5 視覺一致性驗收 gated（K07/G3＋權重授權確認）。不得以 mock 冒充 IMPLEMENTED。

## 4. 校驗與拒絕碼

- `LICENSE_SCHEMA_INVALID`：欄位型/必填/枚舉錯誤。
- `LICENSE_INCONSISTENT`：prohibited 與旗標衝突。
- `LICENSE_UNVERIFIED`：unknown/pending 且嘗試再分發/商用/生成引用。
- `PROVENANCE_CHAIN_BROKEN`：血緣鏈斷/上游未知。
- 既有錯誤保留：`ASSET_DIGEST_MISMATCH`、`REFERENCE_ASSET_MISSING`、`ASSET_MISSING`。
- 校驗時機：register/verify、bundle 編譯（K03-C）、生成前 gate（K03-D/後續）。

## 5. 跨集／重用

- `cross_episode` 重用（`COSTUME_SYSTEM_SPEC` §3）須授權涵蓋目標集；否則 `LICENSE_UNVERIFIED`。
- 授權不可「隨版本擴張」：新用途（商用/再分發）需新的 `authorization_status=confirmed` 與 `verified_by`。

## 6. 驗收對應（K03_PLAN §5）

- L1：schema/枚舉/必填/一致性。
- L2：bundle 編譯含 license 校驗；不授權不進 bundle（除 Chief 放行）。
- L4：snapshot/restore 後 license/血緣不可變。
- L5：驗證授權欄位齊全；**視覺一致性 GATED（NOT RUN）**；Qwen-Edit/H3 權重授權未確認。

## 7. 未驗／待定

1. 內建 license 語彙（license_id 清單）未定義；待 Chief/法務（本文件不提供法律判定）。
2. 條款全文存放位置（terms_ref 指向）未定。
3. 模型權重授權（Qwen-Edit/H3）未確認→L5 視覺 GATED；K03 身份層不依賴。
4. 血緣註記慣例的具體 5 項先例逐條對照待整合階段（K03-D）。