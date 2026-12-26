"""K09-C｜AgentCommandRunner：DAG 認領→核准閘門→安全閘門派發→完成/失敗日誌 端到端整合。

K09-CLAUDE-FIX（W1137）加固：
- **條件 1（C1/C2／F-01）核准必在執行之前**：凡 `task.requires_human_approval` 或
  `command.operation` 屬 DELETE/ADMIN 級破壞性操作，皆強制要求任務已核准且核准綁定
  `task_id`＋`command_id`（workflow `approval_command_id`）；未核准直接停在
  `pending_approval`，**絕不先執行命令或寫入帳本**。認領者不得是預先簽核者
  （claim_task 已强制 SELF_APPROVAL_FORBIDDEN）。
- **條件 6（C8／F-02/F-03）**：開頭斷言 `command.task_id == task_id`（否則
  `TASK_COMMAND_MISMATCH`）；submit／任何例外→`fail_task` 收斂狀態（絕不卡 running）再重拋。
"""
from __future__ import annotations

import time
from typing import Any, Dict, List

from app.services.agent_workflow.workflow import WorkflowEngine, WorkflowError
from app.services.mcp_command.contract import (
    DESTRUCTIVE_PERMISSIONS,
    CommandSecurityGateway,
    DirectorCommand,
)


class AgentCommandRunner:
    """端到端命令執行器：認領→核准闸→派發→收尾（append-only 日誌）。"""

    def __init__(self, *, workflow: WorkflowEngine, gateway: CommandSecurityGateway,
                 clock=time.monotonic, lease_sec: float = 30.0) -> None:
        self._wf = workflow
        self._gateway = gateway
        self._clock = clock
        self._lease_sec = float(lease_sec)
        self._journal: List[Dict[str, Any]] = []

    # ---- 不可變日誌（append-only；读取回 copy）----
    def _journal_event(self, event: str, **fields: Any) -> None:
        self._journal.append({"ts": self._clock(), "event": event, **fields})

    @property
    def journal(self) -> tuple:
        return tuple(dict(e) for e in self._journal)

    # ---- 端到端执行 ----
    def run_task(self, task_id: str, worker_id: str, command: DirectorCommand) -> Dict[str, Any]:
        """回傳 {"status": succeeded|rejected|pending_approval, "code"?, "replayed", "audit"?, "fencing_token"?}。

        WorkflowError（TASK_COMMAND_MISMATCH／ALREADY_CLAIMED／NOT_CLAIMABLE／SELF_APPROVAL_FORBIDDEN
        等）向上抛——呼叫端（调度层）处理竞争与绑定错误。
        """
        # 條件 6（F-02/F-03）：command.task_id 必須與 task_id 一致（杜絕以 a 之命令完成 b）。
        if str(command.task_id).strip() != str(task_id).strip():
            raise WorkflowError(
                "TASK_COMMAND_MISMATCH",
                f"command.task_id {command.task_id!r} ≠ task_id {task_id!r}")
        token = self._wf.claim_task(task_id, worker_id, self._lease_sec)   # atomic claim＋fencing
        self._journal_event("claimed", task_id=task_id, worker_id=worker_id, fencing_token=token)
        try:
            # 條件 1（C1／F-01）：核准閘門在派發**之前**——未核准绝无任何副作用或帳本紀錄。
            task = self._wf.get_task(task_id)
            destructive = command.required_permission in DESTRUCTIVE_PERMISSIONS
            needs_approval = destructive or (task is not None and task.requires_human_approval)
            if needs_approval:
                # K09-FINAL-3FIX 條件 1（S1）：核准須綁 command_id **＋完整命令指紋**——
                # 核准 A 改刪 B（換 target／revision／parameters）即指紋不符，停在
                # pending_approval（fail-closed、零副作用）。
                approved_bound = (task is not None and task.approved
                                  and task.approval_command_id == str(command.command_id).strip()
                                  and task.approval_fingerprint == command.approval_fingerprint
                                  and task.approval_fingerprint != "")
                if not approved_bound:
                    self._journal_event("awaiting_approval", task_id=task_id, worker_id=worker_id,
                                        fencing_token=token, command_id=command.command_id)
                    return {"status": "pending_approval", "replayed": False, "fencing_token": token}
            # K09-FINAL-3FIX 條件 2（S2）：actor_id 由受信任呼叫端（runner）明確傳入 worker_id，
            # gateway 絕不採信命令內自填 actor_id。
            result = self._gateway.submit(command, actor_id=worker_id)     # 安全閘門派發
        except BaseException:
            # 條件 6（C8）：任何例外→fail_task 收斂（絕不卡 running），再重新抛出。
            try:
                self._wf.fail_task(task_id, worker_id, token, error_code="RUNTIME_ERROR")
            except WorkflowError:
                pass                                                       # 状态已收敛（如已取消）
            raise
        replayed = bool(result.get("replayed"))
        if not result.get("ok"):
            self._wf.fail_task(task_id, worker_id, token,
                               error_code=str(result.get("code") or "COMMAND_REJECTED"))
            self._journal_event("command_rejected", task_id=task_id, worker_id=worker_id,
                                fencing_token=token, code=result.get("code"), replayed=replayed)
            return {"status": "rejected", "code": result.get("code"), "replayed": replayed}
        self._wf.complete_task(task_id, worker_id, token)                  # 標記完成（不可變日誌）
        self._journal_event("succeeded", task_id=task_id, worker_id=worker_id,
                            fencing_token=token, replayed=replayed)
        return {"status": "succeeded", "replayed": replayed, "audit": result.get("audit")}

    def mark_failed(self, task_id: str, worker_id: str, fencing_token: Any,
                    error_code: str = "EXECUTOR_FAILED") -> Dict[str, Any]:
        """執行侧失败收尾（重試上限由 workflow 层强制）。"""
        self._wf.fail_task(task_id, worker_id, fencing_token, error_code=error_code)
        self._journal_event("failed", task_id=task_id, worker_id=worker_id,
                            fencing_token=fencing_token, error_code=error_code)
        return {"status": "failed", "error_code": error_code}


__all__ = ["AgentCommandRunner"]