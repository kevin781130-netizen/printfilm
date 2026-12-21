# KNIFE 10｜Production Recovery 規格

重錨：`36f6c02d247bdd8dabea130757b9a9ffd76e092f`。舊錨過期。L5 真 GPU／實機 **GATED NOT RUN**。

## 五類快照
`project`／`timeline`／`generation`／`asset`／`database`。每筆快照含 `snapshot_id`＋SHA-256 `checksum`（canonical payload）。
- 建立時 `deepcopy` 隔离——建立後外部变更不影响快照。
- `verify()`／`rollback()` 先校驗：竄改（checksum 不符）→`RecoveryError("SNAPSHOT_CORRUPTED")`。
- **Rollback 精確還原原狀態**（回 copy，不回可變引用）。
- JSON 持久化：`to_json`／`from_json` 載入即重驗 checksum（篡改→`SNAPSHOT_CORRUPTED`）。

## Failed Job Resume＋故障注入
`JobRecoveryLedger`：
- 已 `succeeded` job 再执行→`ALREADY_SUCCEEDED`（**恢復時绝不重复执行**）。
- 故障注入（`fault_at`／`InjectedFault`）模擬中斷；失敗 job 在 `max_retries`（嚴格非負 int）内安全續跑；超限→`MAX_RETRIES_EXCEEDED` 停止。
- JSON 快照持久化重啟還原（`schema=filmptr.job_recovery.v1`；状態枚舉／attempts 型別嚴格驗證，非法→`INVALID_SNAPSHOT`）。

## 回滾方案
快照本身即回滾载体；ledger 快照可丢弃（重建帳本不影響已落地 production 狀態——本切片不寫 production）。
