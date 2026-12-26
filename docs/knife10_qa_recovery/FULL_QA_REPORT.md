# KNIFE 10｜全域 QA 實測報告（FULL_QA_REPORT）

重錨：`36f6c02d247bdd8dabea130757b9a9ffd76e092f`（KNIFE 09 結案 HEAD）。舊錨過期。
L1–L4 純 CPU 實證；L5 真 GPU／實機 **GATED NOT RUN**。

## 實測項目（test_k10_qa_evidence_recovery.py，31 tests）
| 域 | 实测 | 结果 |
|---|---|---|
| QA Gate 硬阻斷 | P0→`P0_STOP` 零返工；未達標→`QA_BELOW_THRESHOLD`；零缺陷→PASS | ✓ |
| 禁止自動放寬 | `QaGate(relax_gate=)`／`QaGate(skip_p0=)`→TypeError；簽章無繞過参数 | ✓ |
| 鎖定資產 | gate 缺陷阻断＋返工触碰→`LOCKED_ASSET_MUTATION_FORBIDDEN`（K08 語彙） | ✓ |
| Auto-Rework | 次数上限／費用上限／accept 路径；`max_retries`／`max_cost_usd` bool/NaN/inf/負/字串全 fail-closed | ✓ |
| 人工核准 | bot／agent／空角色→`BOT_APPROVAL_FORBIDDEN`；human 放行 | ✓ |
| Evidence 12 欄 | 核心欄缺漏／非法值→拒；`commit_sha` 40-hex；`verdict` 枚舉 | ✓ |
| 雜湊鏈 | 內容篡改／prev 斷鏈→`verify_chain()` False＋詳細异常；JSONL 档案篡改→載入 `CHAIN_BROKEN` | ✓ |
| head 信任 | 同 HEAD 先 FAIL 後 PASS→不信任（`effective_verdict=FAIL`）；乾淨 PASS→信任 | ✓ |
| NOT_RUN | 絕不当 PASS（不信任、effective_verdict=NOT_RUN） | ✓ |
| 五類快照 | 建立／校验／竄改→`SNAPSHOT_CORRUPTED`；Rollback 精確還原；deepcopy 隔离；JSON 往返＋篡改拒止 | ✓ |
| Job Resume | 故障注入→安全續跑；已 succeeded→`ALREADY_SUCCEEDED`；JSON 重啟恢復不重复执行；超限停止 | ✓ |

## 回归
初版：K10 31 tests＋K09 105＝136 passed。**K10-CLAUDE-FIX（W1159）後：K10 46 tests＋K09 105＝151 passed／exit 0**（12 條結案條件負向实证全数補齐；详见 `<AI_ROOT>/tmp\K10_REPORT.md` CLAUDE-FIX 章节）。

## 未驗證（如实）
L5 真 GPU／實機／實網／production 接线：`GATED NOT RUN`。突變測試未跑。跨行程併發未覆盖。
