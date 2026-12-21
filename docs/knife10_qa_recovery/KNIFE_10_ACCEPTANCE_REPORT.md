# KNIFE 10｜驗收矩陣（KNIFE_10_ACCEPTANCE_REPORT）

重錨：`36f6c02d247bdd8dabea130757b9a9ffd76e092f`。舊錨過期。
L1–L4 純 CPU 實證；L5 真 GPU／實機 **GATED NOT RUN**。

## 驗收條件矩陣
| # | 條件 | 实证 | 状态 |
|---|---|---|---|
| 1 | P0 立即阻斷不返工 | `P0_STOP`、attempts=0、history 無 regenerate | ✓ |
| 2 | 禁止自動放寬 QA | 無 `relax_gate`／`skip_p0` 参数（TypeError＋簽章探針） | ✓ |
| 3 | 鎖定資產不可自動修改 | `LOCKED_ASSET_MUTATION_FORBIDDEN`（gate＋返工路徑） | ✓ |
| 4 | 返工上限硬閘門 | `MAX_RETRIES_EXCEEDED`／`COST_LIMIT_EXCEEDED`；bool/NaN/inf/負全拒 | ✓ |
| 5 | Bot 不可代核准 | `BOT_APPROVAL_FORBIDDEN`（闸在循环前） | ✓ |
| 6 | 12 欄證據＋雜湊鏈 | 缺欄拒止；篡改／斷鏈→verify_chain False；JSONL 檔案篡改→CHAIN_BROKEN | ✓ |
| 7 | 同 HEAD 先 FAIL 後 PASS 不可蓋過 | `is_head_trusted=False`、`effective_verdict=FAIL` | ✓ |
| 8 | NOT_RUN 不当 PASS | 不信任、effective_verdict=NOT_RUN | ✓ |
| 9 | 五類快照＋竄改拒止＋精確 Rollback | 五域建立；SNAPSHOT_CORRUPTED；rollback 精確還原 | ✓ |
| 10 | 故障注入＋重啟恢復不重复执行 | InjectedFault→安全續跑；ALREADY_SUCCEEDED；JSON 往返 | ✓ |
| 11 | 参数全 fail-closed | bool/NaN/inf/負數／非法枚舉全拒 | ✓ |
| 12 | K01–K09 零触、11 檔全新增 | `git diff --name-status` 全 `A`、0 deletions | ✓ |

## 交付物
`backend/app/services/qa_recovery/{__init__,qa_gate,evidence_store,recovery}.py`＋
`backend/tests/test_k10_qa_evidence_recovery.py`＋本目錄 6 份文檔。

## 未驗證（如实）
L5 真 GPU／實機／production 接线 `GATED NOT RUN`；跨行程併發與突變測試未跑。交 Solar QA 復驗＋Claude 终審，不自宣放行。
