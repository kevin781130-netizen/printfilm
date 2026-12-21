"""K09-C｜AgentCommandRunner：DAG 認領→安全閘門派發→人工核准閘門→完成/失敗日誌 端到端整合。

串接 `agent_workflow.WorkflowEngine`（atomic claim＋fencing token＋不可變日誌＋恢復）与
`mcp_command.CommandSecurityGateway`（6 級權限／穩定 ID／樂觀鎖／冪等／路徑白名單／憑證脱敏）。
**精簡整合层、無平行包裝**——両引擎原語零重做；L5 真 DS Bot／GPU GATED NOT RUN。
"""
from __future__ import annotations

import time
from typing import Any, Dict, List, Optional

from app.services.agent_workflow.workflow import WorkflowEngine, WorkflowError
from app.services.mcp_command.contract import CommandSecurityGateway, DirectorCommand


class AgentCommandRunner:
    """端到端命令執行器：認領→派發→核准闸→收尾（append-only 日誌）。"""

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
        """回傳 {"status": succeeded|rejected|pending_approval, "code"?, "replayed", "audit"?}。

        WorkflowError（ALREADY_CLAIMED／NOT_CLAIMABLE 等）向上抛——呼叫端（调度层）处理竞争。
        """
        token = self._wf.claim_task(task_id, worker_id, self._lease_sec)   # atomic claim＋fencing
        self._journal_event("claimed", task_id=task_id, worker_id=worker_id, fencing_token=token)
        result = self._gateway.submit(command)                             # 安全閘門派發
        replayed = bool(result.get("replayed"))
        if not result.get("ok"):
            self._wf.fail_task(task_id, worker_id, token,
                               error_code=str(result.get("code") or "COMMAND_REJECTED"))
            self._journal_event("command_rejected", task_id=task_id, worker_id=worker_id,
                                fencing_token=token, code=result.get("code"), replayed=replayed)
            return {"status": "rejected", "code": result.get("code"), "replayed": replayed}
        # 人工核准閘門（workflow 層 requires_human_approval；bot 代核准已由 workflow 拒止）
        task = self._wf.get_task(task_id)
        if task is not None and task.requires_human_approval and not task.approved:
            self._journal_event("awaiting_approval", task_id=task_id, worker_id=worker_id,
                                fencing_token=token)
            # 回傳 token：核准後呼叫端以 wf.complete_task 收尾（lease 内）。
            return {"status": "pending_approval", "replayed": replayed, "fencing_token": token}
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