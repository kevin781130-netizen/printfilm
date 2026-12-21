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
- 執行前硬检查：`attempts >= max_retries`→`MAX_RETRIES_EXCEEDED` 立即拒跑（不再超額执行）；`state == "running"`→`JOB_RUNNING_REENTRY` 禁止重入（重啟殘留 running 需明確 `mark_interrupted()` 復原呼叫）。
- 故障注入＝executor 自行抛例外（产品碼無測試鉤子）；失敗 job 在 `max_retries`（嚴格非負 int）内安全續跑。
- JSON 快照持久化重啟還原（`schema=filmptr.job_recovery.v1`；**拒重複／空 job_id**；状態枚舉／attempts 型別嚴格驗證，非法→`INVALID_SNAPSHOT`）。

## 快照加固（K10-CLAUDE-FIX）
- checksum 涵蓋 `snapshot_id`＋`domain`＋payload（改標 domain 即失效）。
- 建立時先做 JSON 往返正規化（`allow_nan=False`、無 `default=str`）——int key 等合法資料往返不炸。
- 建立／`to_json()`／`from_json` 皆 `copy.deepcopy` 徹底隔离；`from_json` 還原計數器並拒重複 id（不覆蓋舊快照）。

## 回滾方案
快照本身即回滾载体；ledger 快照可丢弃（重建帳本不影響已落地 production 狀態——本切片不寫 production）。
