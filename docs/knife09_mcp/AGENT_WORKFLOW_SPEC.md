# AGENT_WORKFLOW_SPEC｜KNIFE 09-B Agent 任務工作流

- 切片：FILMPRINT-K09-B-AGENT-WORKFLOW（W1125）。
- **base 重錨**：`7e22d3d29ea2cf4ace5184033248f5b515f8b380`（KNIFE 08 結案 HEAD）。
- **舊規劃錨點已過期（如實）**：`e00ff9e2a08f1874a2617f3a2cf6c8f6073eafa6` 不再作為本切片基準。
- **分層測試**：L1–L4＝純 CPU（本切片已實跑全綠）；**L5 真 DS Bot／GPU 一律 `GATED NOT RUN`**。
- 零新增第三方依賴（純 stdlib）。**與 K09-A 零衝突**（獨立目錄 `backend/app/services/agent_workflow/`；`mcp_command/` 歸 K09-A，本切片未建）。

## 1. 範圍與權威對齊（不另造生成狀態機）

- **範圍**：任務編排——註冊與 DAG 依賴、原子認領（fencing token）、不可變執行日誌、JSON 快照重啟恢復、人工核准硬邊界。
- **K07 TaskRun 權威**：生成執行狀態機属 `generation_orchestrator`（K07-C/D，权威）——本切片**不重做**生成狀態；任務 `succeeded` 僅表「編排層完成」，生成語意由 K07 承載。

## 2. DAG（fail-closed）

- `register_task(task_id, dependencies=…)`：依賴未註冊→`MISSING_DEPENDENCY`；重複 id→`DUPLICATE_TASK`。
- `add_dependency`：DFS 循環偵測→`CYCLE_DETECTED`（還原、圖不被污染）。
- 狀態機：`pending`→（全部前置 `succeeded`）→`claimable`→`running`→`succeeded`／`failed`。

## 3. 原子認領與 Fencing Token

- `claim_task(task_id, worker_id, lease_sec)`→單調遞增 `fencing_token`（每任務獨立計數）。
- 有效 lease 内第二 worker 認領→`ALREADY_CLAIMED`（**絕不重複生成**）；僅 `claimable` 可認領（`NOT_CLAIMABLE`）。
- 過期 lease 可接手（token 遞增）；舊 token 提交→`STALE_FENCING_TOKEN`；worker 不符→`WORKER_MISMATCH`。

## 4. 日誌與恢復

- 不可變轉換日誌（append-only）：`ts`／`task_id`／`worker_id`／`fencing_token`／`from`／`to`／`error_code`。
- `fail_task`→`failed`（retry_count 遞增）；`retry_task` 限 `max_retries`，超限→`MAX_RETRIES_EXCEEDED`（需人工介入）。
- `to_json`／`from_json`（schema `filmptr.agent_workflow.v1`）：重啟恢復——**running 且 lease 過期→`claimable`（安全重試）；已完成任務不重跑**；有效 lease 之 running 保持原 worker＋原 token 可完成。

## 5. 人工核准硬邊界（Bot 不可代核准）

- `requires_human_approval=True` 任務：`complete_task` 前须 `approve_task`。
- `approve_task` 强制 `approver_role == "human"`（bot／agent／空→`BOT_APPROVAL_FORBIDDEN`）且 `approver_id != worker_id`（→`SELF_APPROVAL_FORBIDDEN`）；未核准放行→`APPROVAL_REQUIRED`。

## 6. 未驗證（如實）

1. L5 真 DS Bot／GPU 派發：`GATED NOT RUN`。
2. 與 K09-A command security 層、K07 orchestrator 的 production wiring：属后续切片（本切片為獨立編排原語）。
3. 分散式鎖（本切片為單行程記憶體引擎；跨行程原子性属 production wiring）。