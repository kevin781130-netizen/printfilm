# CHARACTER_CONTINUITY_RULES｜角色連貫性規則（對應 K03 語彙；不重做 K03 本體）

- 切片：FILMPRINT-K08-A-CONTRACT-OVERRIDES。base 重錨 `617729c8…`；舊錨 `e00ff9e2…` 過期。
- **明確不重做 K03 本體**：槽位模型／digest 演算法／資產收斂層全部沿用（見 CONTINUITY_ENGINE_SPEC §2）。本文件只定義「角色連貫性規則如何消費這些語彙」。

## 1. 角色 9 槽與 revision 鎖（沿用 K03-B/C 語彙）

- 角色資產以**槽位（slot）**組織（K03-B `character_slot_model`：槽狀態機 PENDING→APPROVED→LOCKED；candidate 審批 PENDING/APPROVED/REJECTED）。9 槽規格為項目端既有慣例（SLOT_SPECS 語彙）；本切片不 redefine，僅以 `rule_id` 參照。
- **identity digest 只吃 CORE_IDENTITY_FIELDS**（K03-B 契約）：换装（costume）不改 identity digest——連貫性規則「身份一致性」比對以 `identity_digest` 為準；造型變化屬 costume/asset_set digest 範疇，不得誤報為身份中斷。
- **revision 鎖**：character pack 须 `APPROVED_LOCKED`／`LOCKED`（K03-C `APPROVED_PACK_STATUSES`）方可被 production 引用；未鎖定→`LOCKED_CHARACTER_PACK_REQUIRED`（K03 拒絕碼，沿用）。

## 2. digest 比對規則（沿用 K03-C/D）

| 規則 id（示例） | layer | 比對 | 拒絕碼語彙 |
|---|---|---|---|
| `rule-identity-digest` | character | 跨 shot 的 `identity_digest` 一致 | 不一致→警告（P0）；**不得**自動改寫 |
| `rule-asset-set-digest` | character | `asset_set_digest`（K03-C `compute_asset_set_digest`）與 reference bundle 一致 | 不一致→`ASSET_DIGEST_MISMATCH` 語彙警告 |
| `rule-pack-locked` | character | pack 狀態 ∈ APPROVED_LOCKED/LOCKED | 未鎖→`LOCKED_CHARACTER_PACK_REQUIRED` 警告 |
| `rule-asset-revision` | visual/scene | 引用資產 (asset_id, version, digest) 未被新生成覆寫 | 覆寫不同 digest→`ASSET_PINNED_OVERRIDE` 語彙警告 |

## 3. 鎖定不可自動改寫（硬性）

- 任何 continuity 建議／自動修補**企圖改寫鎖定資產**（`locked=True`、status ∈ {LOCKED, APPROVED_LOCKED}、或受保護 digest 不同）→`LockedAssetMutationError("LOCKED_ASSET_MUTATION_FORBIDDEN")`，fail-closed；原物件 100% 不改寫（測試实证）。
- 正確路徑：警告→导演白名單豁免（保留警告＋`whitelist_id`）或誤報標記（需 reason）或**人工**開新 revision（K03-D `release_pin` 語彙，属 production wiring）。

## 4. 警告契約（承接 CONTINUITY_ENGINE_SPEC §3）

- 規則產出 `ContinuityWarning`（evidence 必含來源 shot/digest/對比參照；模型 confidence 僅供排序——**模型分數 ≠ 真實品質**）。
- `dedup_key` 去重（rule_id＋scene_id＋排序 shot_ids＋成因鍵）；同鍵合併保留最高嚴重度。
- L5 真視覺比對（跨幀身份一致性之像素級驗證）：`GATED NOT RUN`——本切片僅契約與守衛，視覺引擎属后续。