# KNIFE 11｜效能報告

重錨：`389cac9532533577578a3f2884f3dde95187f8a0`。

## 純 CPU 管線實測延遲（test_pipeline_latency_benchmark）
- 6 模式全數 E2E（各含 K03 资产登记＋**真呼叫 K08 `ContinuityEngine.run()`**＋K10 QA Gate＋證據 append＋verify_chain）：**總延遲 < 5.0 s 断言通過**（實測约百毫秒級；单模式 10 步含證據鏈驗證）。
- 全套回归 **221 tests（K11 66＋K10 50＋K09 105）：2.44 s／exit 0**。
- 瓶颈如实：每模式 run 各建一個 `EvidenceStore`（記憶體模式）＋`QaGate`；共用核心注入時開銷更低。

## GPU 效能
**GATED NOT RUN**——L5 真 GPU 生成（可播放影片）未執行；本切片 L1–L4 為 dry-run/stub，無 GPU 用量，绝不偽造 GPU 數據。
