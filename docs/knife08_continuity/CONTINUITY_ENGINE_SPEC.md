# CONTINUITY_ENGINE_SPEC｜KNIFE 08 第一切片：Continuity Engine 契約層

- 切片：FILMPRINT-K08-A-CONTRACT-OVERRIDES（#W1092）。
- **base 重錨**：`617729c8e9795558485d9a4feafa800e17192e4c`（KNIFE 07 結案 HEAD，branch `k07/d-integrate` 最終）。
- **舊規劃錨點已過期（如實）**：`e00ff9e2a08f1874a2617f3a2cf6c8f6073eafa6` 與 `47f051a3` 不再作為本切片基準。
- **分層測試**：L1–L4＝純 CPU（本切片已實跑全綠）；**L5 真 GPU／視覺比對一律 `GATED NOT RUN`**（需用戶核准＋實機環境）。
- 零新增第三方依賴（純 stdlib）。

## 1. 範圍與非範圍

- **範圍**：警告契約（`ContinuityWarning`）、導演例外白名單（`WhitelistEntry`／`OverrideStore`）、誤報紀錄、警告去重、鎖定資產不可自動改寫守衛（`LockedAssetMutationGuard`）。
- **非範圍**：角色槽位模型本體（K03-B `character_slot_model`）、reference bundle 本體（K03-C）、資產收斂層本體（K03-D）、視覺比對／GPU 推論（L5 GATED）、production wiring／排程器。

## 2. 沿用既有模組清單（唯讀、未修改、不重造）

| 模組 | 沿用語彙 |
|---|---|
| `character_slot_model.py`（K03-B） | `SLOT_STATUSES`（PENDING/APPROVED/LOCKED）、identity/costume digest 確定性演算法語彙 |
| `reference_bundle.py`（K03-C） | `LOCKED_CHARACTER_PACK_REQUIRED`、`APPROVED_PACK_STATUSES`（APPROVED_LOCKED/LOCKED）、`asset_set_digest`／`canonical_digest` 概念 |
| `asset_registry.py`（K03-D） | `ASSET_PINNED_OVERRIDE`、`ASSET_DIGEST_MISMATCH`、`AssetRegistry.register/resolve`（守衛可注入消费） |
| `engines/h3_context_ir.py` | 存在確認（compose/compile_shot_prompt 語彙；本切片未依賴） |

## 3. 契約要點（fail-closed）

1. **模型分數 ≠ 真實品質**：`confidence ∈ [0,1]` 是模型給分，僅供排序／分流；不得當作「已驗證正確」。驗收權在用戶／導演。
2. `ContinuityWarning`：`warning_id`／`rule_id`／`scene_id` 非空；`layer ∈ {character,scene,shot,story,visual}`；`severity ∈ {P0,P1,P2,P3}`（P0 最嚴重，精確比對不寬容大小寫）；`evidence` 非空 dict/list（含來源／digest／對比參照）；`shot_ids` 非空；`approved` 必帶 `whitelist_id`；`false_positive` 必帶 `false_positive_reason`。任一違反→`ContinuityError`（穩定拒絕碼）。
3. `dedup_key`：SHA-256(rule_id＋scene_id＋排序 shot_ids＋成因鍵)——確定性、順序不影響；`deduplicate_warnings` 同鍵合併證據（先見值優先）、保留最高嚴重度、shot_ids 聯集排序。
4. **白名單豁免不吞警告**：命中→保留原警告、`approval_state='approved'`＋`whitelist_id`（可追溯）；scope 空＝萬用；重複 whitelist_id 拒止。
5. **誤報**：`mark_false_positive` 無 reason／reviewer→fail-closed 拒止；可列出供規則調整。
6. **鎖定資產不可自動改寫**：`locked=True` 或 status ∈ {LOCKED, APPROVED_LOCKED}（K03 語彙）或受保護 digest 與提議不同→`LockedAssetMutationError("LOCKED_ASSET_MUTATION_FORBIDDEN")`；注入 `AssetRegistry` 時已註冊資產提議覆寫不同 digest 亦拒止（ASSET_PINNED_OVERRIDE 語彙）；**原物件絕不改寫**。
7. `OverrideStore`：純記憶體＋JSON 可序列化（`to_json`/`from_json`，schema `filmptr.continuity_overrides.v1`）——對接 project_memory 結構，**不另建平行 DB**。

## 4. 未驗證（如實）

1. L5 真 GPU／視覺比對／真實模型推論：`GATED NOT RUN`。
2. production wiring（警告產生器、project_memory 落盤、UI 審批流）属后续切片。
3. 变异测试未跑；本切片僅契約＋守衛＋測試，不含實際連貫性規則引擎（CHARACTER_CONTINUITY_RULES.md 為規則規格）。