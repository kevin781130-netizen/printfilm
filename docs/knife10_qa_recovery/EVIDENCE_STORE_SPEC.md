# KNIFE 10｜Evidence Store 規格

重錨：`36f6c02d247bdd8dabea130757b9a9ffd76e092f`。舊錨過期。L5 真 GPU／實機 **GATED NOT RUN**。

## 記錄契約（12 必備欄＋雜湊鏈）
`test_id`／`task_id`／`commit_sha`／`environment`／`command`／`expected_result`／`actual_result`／`screenshot`／`log`／`artifact`／`verdict`／`timestamp`，外加 `prev_record_sha256` 與 `record_sha256`。
- 核心欄位必非空字串；`screenshot`／`log`／`artifact` 為輔助证据欄（可空）。
- `commit_sha` 必 40-hex（正規化小寫）；`verdict` ∈ `PASS`／`FAIL`／`BLOCKED`／`NOT_RUN`。
- `record_sha256` = SHA-256(canonical 内容＋prev)——构造时自動计算，append-only。

## 防篡改與 head 信任
- `verify_chain()`：逐筆重算內容雜湊＋prev 链——任何篡改／斷鏈→`False`＋詳細异常（fail-closed，绝不静默）。
- **同一 `commit_sha` 曾有任何 `FAIL`→`is_head_trusted=False`，後續追加 `PASS` 绝不蓋過**（`effective_verdict` 回 `FAIL`）。
- **`NOT_RUN` 絕不当 `PASS`**：僅 `NOT_RUN`／`BLOCKED`／無證據→不信任。

## 持久化
檔案模式＝JSONL append（每行一筆 canonical JSON）；`load()` 還原即重驗鏈（篡改档案→`CHAIN_BROKEN`）。記憶體模式供測試。

## 回滾方案
純 append-only 帳本，無覆寫路径；回滾＝歸檔档案（不修改既有行）。
