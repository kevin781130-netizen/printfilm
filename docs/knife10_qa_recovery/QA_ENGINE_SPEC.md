# KNIFE 10｜QA Engine 規格（QA_GATE_SPEC）

重錨：`36f6c02d247bdd8dabea130757b9a9ffd76e092f`（KNIFE 09 結案 HEAD）。舊錨（K01–K09 各 base）一律標過期。
L1–L4 純 CPU 實證；L5 真 GPU／實機 **GATED NOT RUN**。

## 分級與域
- 嚴重度：`P0`（阻斷級）＞`P1`＞`P2`＞`P3`。
- 11 QA 域：`character`／`costume`／`scene`／`camera`／`continuity`／`audio`／`timeline`／`render`／`model_output`／`project_integrity`／`product_brand`。
- 連戲判定沿用 K08 `ContinuityWarning`／`ContinuityError` 語彙（含 `LOCKED_ASSET_MUTATION_FORBIDDEN`），**不重造連戲規則**。

## 硬阻斷（不可放寬）
- 任何 `P0` 缺陷→`P0_STOP` 立即阻斷。
- 任何未達標輸出（P1–P3 存在）→`QA_BELOW_THRESHOLD` 阻斷；零缺陷→`QA_PASSED`。
- 鎖定資產缺陷→`LOCKED_ASSET_MUTATION_FORBIDDEN`（不自動修改鎖定資產）。
- **禁止自動放寬**：`QaGate` 構造器刻意只有唯讀設定，不存在 `relax_gate`／`skip_p0`／門檻繞過參數（測試以 TypeError＋簽章探針实证）。

## 回滾方案
本切片不寫任何 production 狀態——QA Gate 為純裁決層；回滾＝停用呼叫端接线（無資料遷移）。
