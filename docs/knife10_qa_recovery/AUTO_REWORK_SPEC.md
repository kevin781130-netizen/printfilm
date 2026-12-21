# KNIFE 10｜Auto-Rework 受控返工規格

重錨：`36f6c02d247bdd8dabea130757b9a9ffd76e092f`。舊錨過期。L5 真 GPU／實機 **GATED NOT RUN**。

## 狀態機
`Generate → Validate → Detect → Classify → Suggest → Approval → Regenerate → Revalidate → Accept`。
初次 Validate 在循环之前；`Accept` 僅當 Gate 裁決 `PASS`。

## 硬閘門（fail-closed）
- `max_retries`：嚴格非負 `int`（`bool`／float／字串→`INVALID_MAX_RETRIES`）。
- `max_cost_usd`：嚴格有限正數（`bool`／`NaN`／`inf`／≤0→`INVALID_MAX_COST`）；`cost_so_far` 負數→拒。
- **P0 立即停止不返工**（`P0_STOP`，`attempts=0`，history 無 `regenerate`）。
- 超重試上限→`MAX_RETRIES_EXCEEDED`；超費用上限→`COST_LIMIT_EXCEEDED`。
- 返工中触碰鎖定資產→`LOCKED_ASSET_MUTATION_FORBIDDEN`（K08 語彙）。

## 人工核准邊界
`requires_human_approval=True` 時核准闸在循环**之前**：`approver_role` 必為 `human`（bot／agent／空→`BOT_APPROVAL_FORBIDDEN`）、`approver_id` 必非空，且正規化後不得等於受信任作者欄 `author_id`（→`SELF_APPROVAL_FORBIDDEN`）。**Bot 不可代核准**。
**身分擔保声明**：`author_id`／`approver_id` 为呼叫端传入字串，本進程不驗證其真實身分——**身分由呼叫端擔保**（跨進程信任边界属 production wiring 后续）。

## 加固（K10-CLAUDE-FIX）
- 鎖定資產缺陷→直接停止，**绝不呼叫 `regenerate`**；`locked_asset_ids` 拒收裸字串（必為集合序列且元素非空字串）。
- `cost_so_far`／`max_cost_usd`／`unit_cost` 全嚴格有限非負數（bool/NaN/inf/負拒止）；**呼叫前檢查 `cost + unit_cost > max_cost` 即停** `COST_LIMIT_EXCEEDED`（绝不超 spends）。
- `validate` 回傳必為明確缺陷集合（`None`／非序列／含非 `QaFinding`→`INVALID_VALIDATION_RESULT` fail-closed，絕不視作無缺陷）。

## 失敗分類
`identity`／`asset`／`audio`／`timeline`／`model`／`integrity`／`security`（`classify_failure` 确定性映射；未知→`model`）。

## 回滾方案
返工引擎不寫持久狀態；回滾＝丢弃 `ReworkOutcome.history`（僅日誌语义）。
