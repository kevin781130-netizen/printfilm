# ADR-002：統一 ID 規範與 Revision 儲存（KNIFE 01-C）

狀態：Proposed（待整合者／用戶核准）｜Base `107808b1`

## 決定
1. **新物件 ID** = `<type>_<32 位小寫 hex>`（`uuid4().hex`）。type 固定 10 種：project、series、episode、scene、sequence、shot、character、asset、job、revision。API：`new_id`、`is_valid(value, expected_type=None)`、`wrap_legacy`、`parse`。
2. **舊 int 主鍵**不改寫，包成 `legacy:<table>:<int>`（int 為正規十進位，無前導零；`0` 合法）。`wrap_legacy`／`parse` 可無損往返；格式與 K01-B `adapters.legacy_id` 相同。
3. **既有 character_id**（32-hex，`character_identity.py` 產生）原樣視為合法（`kind="legacy_hex"`），不加前綴。
4. **production 自訂 shot_id**（`^[A-Za-z0-9][A-Za-z0-9_-]{0,63}$`）不在 `is_valid` 範圍內；`RevisionManager` 對 object_id 只要求非空字串，是否嚴格驗證由呼叫端決定。
5. 驗證用 `\Z` 結尾（不接受尾隨換行）；legacy 數字拒絕前導零，確保 `parse(wrap(x)) == x` 唯一。
6. **物件 ID 不隨更新改變**：`RevisionManager` 拒絕改動 id 欄位（409 `FIELD_LOCKED`）；restore 亦不還原 ID 與 locked_fields 設定。

## Revision 儲存（沿用 KNIFE_01_PLAN ADR-001 方向）
- 狀態存於一份 dict 文件的 `document["director_core"] = {objects, dependencies}`，全為 JSON 型別；不新增資料表、不 ALTER。
- 每個物件：`state`（含 `revision`、`locked_fields`）、`history`（append-only：create/change/lock/unlock/restore/snapshot_dropped/dependency_added；含 actor、時間、逐欄 before/after）、`snapshots`（上限 50，超過丟最舊並寫入 `dropped_snapshots` 與 history）。
- 每次**實際**變更 revision +1；值完全相同的變更為 no-op（不遞增、不寫歷史）。restore 另算新 revision，歷史不改寫。
- 衝突語意：`RevisionConflict.code="REVISION_CONFLICT"`、`LockedFieldError.code="FIELD_LOCKED"`（K01-D 轉 409）。

## 後果與風險
- 文件體積會隨 history 成長（snapshot 有上限，history 沒有）；量大時需另開一刀改獨立表或加壓縮（PLAN §8 P1）。
- 目前為單程序、進程內鎖；多程序寫同一份 canvas document 仍需文件層級的樂觀鎖（document_version）配合，本刀未做。
- 既有各自為政的 revision（Shot.version、CharacterBible.version…）不被取代，僅 production Shot 路線使用本 manager。
