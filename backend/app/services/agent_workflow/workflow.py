"""K09-B｜Agent 任務工作流：DAG 規劃＋原子認領（fencing token）＋執行日誌＋恢復＋人工核准邊界。

切片 FILMPRINT-K09-B-AGENT-WORKFLOW（base 重錨 `7e22d3d29ea2cf4ace5184033248f5b515f8b380`）。
純 stdlib、無 I/O、無 GPU（L5 真 DS Bot／GPU GATED NOT RUN）。

**對齊 K07 TaskRun 權威（不另造生成狀態機）**：本模組只管「任務編排」（註冊／依賴／認領／
日誌／恢復／核准邊界）；生成執行狀態機属 K07 generation_orchestrator（权威），不重做。

硬規則：
- DAG：循環依賴→`CYCLE_DETECTED`、缺失依賴→`MISSING_DEPENDENCY`，皆 fail-closed；
  僅當全部前置依賴 `succeeded` 才進入 `claimable`。
- 原子認領：單調遞增 `fencing_token`；有效 lease 内第二 worker 認領→`ALREADY_CLAIMED`
  （絕不重複生成）；過期 lease 可接手（token 遞增）；舊 token 提交→`STALE_FENCING_TOKEN`。
- 日誌與恢復：不可變狀態轉換日誌（ts/worker/token/from/to/error_code）；JSON 快照重啟恢復
  ——過期 running→`claimable`（安全重試），已完成任務不重跑。
- **人工核准硬邊界**：`requires_human_approval` 任務须 `approver_role=="human"` 且
  `approver_id != worker_id` 簽核才可放行；bot/agent 代核准→`BOT_APPROVAL_FORBIDDEN`。
"""
from __future__ import annotations

import math
import threading
import time
from dataclasses import dataclass, field
from typing import Any, Dict, List, Mapping, Optional, Sequence, Tuple

TASK_STATES: Tuple[str, ...] = ("pending", "claimable", "running", "succeeded", "failed")


class WorkflowError(Exception):
    """工作流操作失敗；``code`` 為穩定拒絕碼。"""

    def __init__(self, code: str, message: str) -> None:
        self.code = code
        super().__init__(f"{code}: {message}")


def _validate_max_retries(value: Any) -> int:
    """K09-CLAUDE-FIX F-06/F-07：max_retries 嚴格非負 int（拒 bool／float／NaN／inf／負數）。"""
    if isinstance(value, bool) or not isinstance(value, int) or value < 0:
        raise ValueError(f"max_retries 必須是非負 int（得到 {value!r}）")
    return int(value)


@dataclass
class Task:
    task_id: str
    dependencies: Tuple[str, ...] = ()
    requires_human_approval: bool = False
    max_retries: int = 2
    state: str = "pending"
    worker_id: str = ""
    fencing_token: int = 0
    lease_until: float = 0.0
    retry_count: int = 0
    approved: bool = False
    approver_id: str = ""
    approval_command_id: str = ""      # K09-CLAUDE-FIX：核准綁定 command_id（換命令即失效）
    approval_fingerprint: str = ""     # K09-FINAL-3FIX 條件 1（S1）：核准綁定完整命令指紋（防核准 A 刪 B）
    error_code: str = ""


class WorkflowEngine:
    """任務編排引擎（DAG＋原子認領＋日誌＋恢復＋人工核准邊界）。"""

    def __init__(self, *, clock=time.monotonic, default_max_retries: int = 2) -> None:
        # K09-CLAUDE-FIX 條件 2：所有狀態讀寫以 RLock 保護（强制交错多執行緒下原子）。
        self._lock = threading.RLock()
        self._tasks: Dict[str, Task] = {}
        self._log: List[Dict[str, Any]] = []
        self._clock = clock
        self._default_max_retries = int(default_max_retries)

    # ---- 註冊與 DAG ----
    def register_task(self, task_id: str, *, dependencies: Sequence[str] = (),
                      requires_human_approval: bool = False,
                      max_retries: Optional[int] = None) -> Task:
        with self._lock:                                    # 條件 2
            return self._register_task_inner(task_id, dependencies, requires_human_approval, max_retries)

    def _register_task_inner(self, task_id: str, dependencies: Sequence[str],
                             requires_human_approval: bool,
                             max_retries: Optional[int]) -> Task:
        tid = str(task_id or "").strip()
        if not tid:
            raise WorkflowError("INVALID_TASK_ID", "task_id 必須是非空字串")
        if tid in self._tasks:
            raise WorkflowError("DUPLICATE_TASK", f"task_id {tid!r} 已存在")
        deps = tuple(str(d).strip() for d in (dependencies or ()))
        for d in deps:
            if d not in self._tasks:
                raise WorkflowError("MISSING_DEPENDENCY", f"依賴 {d!r} 未註冊（fail-closed）")
        # K09-C QA F-1／K09-CLAUDE-FIX F-07：max_retries 嚴格 int——bool／float（含 1.5／2.0）／
        # NaN／inf／負數一律拒止（僅接受非負 int）；統一拋 WorkflowError（F-06）。
        if max_retries is not None:
            try:
                _validate_max_retries(max_retries)
            except ValueError as exc:
                raise WorkflowError("INVALID_MAX_RETRIES", str(exc)) from exc
        task = Task(task_id=tid, dependencies=deps,
                    requires_human_approval=bool(requires_human_approval),
                    max_retries=self._default_max_retries if max_retries is None else int(max_retries))
        self._tasks[tid] = task
        if not deps:
            self._transition(task, "claimable")
        return task

    def add_dependency(self, task_id: str, dependencies: Sequence[str]) -> Task:
        with self._lock:                                    # 條件 2
            return self._add_dependency_inner(task_id, dependencies)

    def _add_dependency_inner(self, task_id: str, dependencies: Sequence[str]) -> Task:
        task = self._require(task_id)
        new_deps = {str(d).strip() for d in (dependencies or ())}
        for d in new_deps:
            if d not in self._tasks:
                raise WorkflowError("MISSING_DEPENDENCY", f"依賴 {d!r} 未註冊（fail-closed）")
        old = task.dependencies
        task.dependencies = tuple(sorted(set(old) | new_deps))
        if self._creates_cycle(task.task_id):
            task.dependencies = old                      # 还原（fail-closed，不改圖）
            raise WorkflowError("CYCLE_DETECTED",
                                f"加入依賴 {sorted(new_deps)} 導致循環（task={task.task_id!r}）")
        if task.state == "pending" and not task.dependencies:
            self._transition(task, "claimable")
        return task

    def _creates_cycle(self, start: str) -> bool:
        seen = set()
        stack = list(self._tasks[start].dependencies)
        while stack:
            node = stack.pop()
            if node == start:
                return True
            if node in seen:
                continue
            seen.add(node)
            stack.extend(self._tasks[node].dependencies)
        return False

    def _require(self, task_id: Any) -> Task:
        task = self._tasks.get(str(task_id or ""))
        if task is None:
            raise WorkflowError("TASK_NOT_FOUND", f"task {task_id!r} 不存在")
        return task

    def get_task(self, task_id: Any) -> Optional[Task]:
        """唯讀访问（K09-C 整合层用：审批闸检查等）。"""
        return self._tasks.get(str(task_id or ""))

    def _transition(self, task: Task, new_state: str, *, worker_id: Optional[str] = None,
                    fencing_token: Optional[int] = None, error_code: str = "") -> None:
        """不可變日誌条目（append-only；其後绝不修改历史条目）。"""
        self._log.append({"ts": self._clock(), "task_id": task.task_id,
                          "worker_id": task.worker_id if worker_id is None else worker_id,
                          "fencing_token": task.fencing_token if fencing_token is None else fencing_token,
                          "from": task.state, "to": new_state, "error_code": error_code})
        task.state = new_state

    def _refresh(self) -> None:
        for task in self._tasks.values():
            if task.state == "pending" and \
                    all(self._tasks[d].state == "succeeded" for d in task.dependencies):
                self._transition(task, "claimable")

    # ---- 原子認領（fencing token）----
    def claim_task(self, task_id: str, worker_id: str, lease_sec: float) -> int:
        with self._lock:                                    # 條件 2：原子認領
            return self._claim_task_inner(task_id, worker_id, lease_sec)

    def _claim_task_inner(self, task_id: str, worker_id: str, lease_sec: float) -> int:
        task = self._require(task_id)
        wid = str(worker_id or "").strip()
        if not wid:
            raise WorkflowError("INVALID_WORKER_ID", "worker_id 必須是非空字串")
        # K09-CLAUDE-FIX 條件 1（F-01）：預先自核准挡——認領者不得是預先簽核者
        # （casefold 比對；核准先於認領也要挡）。
        if task.approved and task.approver_id.strip().casefold() == wid.casefold():
            raise WorkflowError("SELF_APPROVAL_FORBIDDEN",
                                f"認領者 {wid!r} 不得是預先簽核者 {task.approver_id!r}（大小寫不敏感）")
        # K09-C QA F-1：lease_sec 型別嚴格化——bool／NaN／inf／非數字／<=0 一律拒止。
        if isinstance(lease_sec, bool) or not isinstance(lease_sec, (int, float)) \
                or math.isnan(float(lease_sec)) or math.isinf(float(lease_sec)) \
                or float(lease_sec) <= 0:
            raise WorkflowError("INVALID_LEASE",
                                f"lease_sec 必須是有限正数（得到 {lease_sec!r}）；fail-closed")
        lease = float(lease_sec)
        expired_running = (task.state == "running" and task.lease_until <= self._clock())
        if task.state == "running" and not expired_running:
            raise WorkflowError("ALREADY_CLAIMED",
                                f"task 已由 {task.worker_id!r} 持有（有效 lease；絕不重複生成）")
        if task.state != "claimable" and not expired_running:
            raise WorkflowError("NOT_CLAIMABLE",
                                f"state {task.state!r}（依赖未全 succeeded 或已终态）")
        # 可認領：claimable，或過期 running 接手（下方 token 單調遞增）
        task.fencing_token += 1                          # 單調遞增
        task.worker_id = wid
        task.lease_until = self._clock() + lease
        task.error_code = ""
        self._transition(task, "running", fencing_token=task.fencing_token)
        return task.fencing_token

    def _require_running(self, task: Task, worker_id: Any, fencing_token: Any) -> None:
        if task.state != "running":
            raise WorkflowError("NOT_RUNNING", f"state {task.state!r} 非 running")
        # 工單語義：舊 token 提交一律 STALE_FENCING_TOKEN（token 检查优先于 worker）。
        if int(fencing_token) != task.fencing_token:
            raise WorkflowError("STALE_FENCING_TOKEN",
                                f"token {fencing_token!r} ≠ 当前 {task.fencing_token}（旧 token 提交被拒止）")
        if task.worker_id != str(worker_id or ""):
            raise WorkflowError("WORKER_MISMATCH", f"worker {worker_id!r} 非当前持有者 {task.worker_id!r}")

    def complete_task(self, task_id: str, worker_id: str, fencing_token: Any) -> Task:
        with self._lock:                                    # 條件 2
            return self._complete_task_inner(task_id, worker_id, fencing_token)

    def _complete_task_inner(self, task_id: str, worker_id: str, fencing_token: Any) -> Task:
        task = self._require(task_id)
        self._require_running(task, worker_id, fencing_token)
        if task.requires_human_approval and not task.approved:
            raise WorkflowError("APPROVAL_REQUIRED",
                                "requires_human_approval 任務须人類簽核後才可放行")
        self._transition(task, "succeeded", fencing_token=int(fencing_token))
        task.lease_until = 0.0
        self._refresh()
        return task

    def fail_task(self, task_id: str, worker_id: str, fencing_token: Any,
                  error_code: str = "TASK_FAILED") -> Task:
        with self._lock:                                    # 條件 2
            return self._fail_task_inner(task_id, worker_id, fencing_token, error_code)

    def _fail_task_inner(self, task_id: str, worker_id: str, fencing_token: Any,
                         error_code: str = "TASK_FAILED") -> Task:
        task = self._require(task_id)
        self._require_running(task, worker_id, fencing_token)
        task.retry_count += 1
        task.error_code = str(error_code)
        wid = task.worker_id                                # 日誌保留實際失敗 worker（其後才釋放）
        task.worker_id = ""
        task.lease_until = 0.0
        self._transition(task, "failed", worker_id=wid, error_code=error_code)   # 超限→failed／需人工介入
        return task

    def retry_task(self, task_id: str) -> Task:
        """安全重試：僅 failed 任務可手動重試；超過 max_retries→MAX_RETRIES_EXCEEDED（需人工）。"""
        with self._lock:                                    # 條件 2
            return self._retry_task_inner(task_id)

    def _retry_task_inner(self, task_id: str) -> Task:
        task = self._require(task_id)
        if task.state != "failed":
            raise WorkflowError("INVALID_STATE", f"僅 failed 任務可 retry（当前 {task.state!r}）")
        if task.retry_count > task.max_retries:
            task.error_code = "MAX_RETRIES_EXCEEDED"
            raise WorkflowError("MAX_RETRIES_EXCEEDED",
                                f"重試次數 {task.retry_count} > 上限 {task.max_retries}；需人工介入")
        self._transition(task, "claimable", error_code="")
        return task

    # ---- 人工核准硬邊界（Bot 不可代核准）----
    def approve_task(self, task_id: str, *, approver_role: str, approver_id: str,
                     command_id: str = "", approval_fingerprint: str = "") -> Task:
        with self._lock:                                    # 條件 2
            return self._approve_task_inner(task_id, approver_role, approver_id,
                                            command_id, approval_fingerprint)

    def _approve_task_inner(self, task_id: str, approver_role: str, approver_id: str,
                            command_id: str, approval_fingerprint: str) -> Task:
        task = self._require(task_id)
        role = str(approver_role or "").strip().lower()
        if role != "human":
            raise WorkflowError("BOT_APPROVAL_FORBIDDEN",
                                f"核准角色 {approver_role!r} 必須是 human（bot／agent 代核准 fail-closed 拒止）")
        aid = str(approver_id or "").strip()
        if not aid:
            raise WorkflowError("INVALID_APPROVER_ID", "approver_id 必須是非空字串")
        # K09-C QA O-2：自核准檢查採 strip().casefold()（防 W1 vs w1 大小寫繞過）。
        if task.worker_id and aid.strip().casefold() == task.worker_id.strip().casefold():
            raise WorkflowError("SELF_APPROVAL_FORBIDDEN",
                                f"核准者 {aid!r} 不得是 worker 本人（大小寫不敏感）")
        task.approved = True
        task.approver_id = aid
        # K09-CLAUDE-FIX 條件 1（C2）：核准綁定 command_id——換命令即失效。
        task.approval_command_id = str(command_id or "").strip()
        # K09-FINAL-3FIX 條件 1（S1）：核准綁定完整命令指紋（64-hex 或空；非法一律拒）。
        fp = str(approval_fingerprint or "").strip()
        if fp and not (len(fp) == 64
                       and all(c in "0123456789abcdef" for c in fp)):
            raise WorkflowError("INVALID_APPROVAL_RECORD",
                                "approval_fingerprint 必為 64-hex 命令指紋（或空）")
        task.approval_fingerprint = fp
        self._transition(task, task.state, error_code="APPROVED")   # 状态不变、日誌可稽核
        return task

    # ---- 快照／重啟恢復 ----
    def to_json(self) -> Dict[str, Any]:
        return {"schema": "filmptr.agent_workflow.v1",
                "tasks": [{"task_id": t.task_id, "dependencies": list(t.dependencies),
                           "requires_human_approval": t.requires_human_approval,
                           "max_retries": t.max_retries, "state": t.state,
                           "worker_id": t.worker_id, "fencing_token": t.fencing_token,
                           "lease_until": t.lease_until, "retry_count": t.retry_count,
                           "approved": t.approved, "approver_id": t.approver_id,
                           "approval_command_id": t.approval_command_id,
                           "approval_fingerprint": t.approval_fingerprint,
                           "error_code": t.error_code}
                          for t in self._tasks.values()],
                "log": [dict(e) for e in self._log]}

    @classmethod
    def from_json(cls, data: Mapping[str, Any], *, clock=time.time) -> "WorkflowEngine":
        engine = cls(clock=clock)
        # K09-C QA F-2：from_json 嚴格校驗——結構／狀態枚舉／依賴存在性／DAG 無循環／
        # fencing_token 合法／retries 非負；違法一律 WorkflowError fail-closed。
        raw_tasks = data.get("tasks", [])
        if not isinstance(raw_tasks, list):
            raise WorkflowError("INVALID_SNAPSHOT", "tasks 必須是 list")
        for d in raw_tasks:
            if not isinstance(d, Mapping):
                raise WorkflowError("INVALID_SNAPSHOT", "task 項目必須是 mapping")
            tid = str(d.get("task_id") or "").strip()
            if not tid:
                raise WorkflowError("INVALID_SNAPSHOT", "task_id 必須是非空字串")
            if tid in engine._tasks:                        # F-09：拒重複 task_id（不得 last-write-wins）
                raise WorkflowError("INVALID_SNAPSHOT", f"快照含重複 task_id：{tid!r}")
            state = str(d.get("state", "pending"))
            if state not in TASK_STATES:
                raise WorkflowError("INVALID_SNAPSHOT", f"task {tid!r} 狀態非法：{d.get('state')!r}")
            deps = d.get("dependencies", ())
            if not isinstance(deps, (list, tuple)):
                raise WorkflowError("INVALID_SNAPSHOT", f"task {tid!r} dependencies 必須是 list")
            ft = d.get("fencing_token", 0)
            if isinstance(ft, bool) or not isinstance(ft, int) or ft < 0:
                raise WorkflowError("INVALID_SNAPSHOT", f"task {tid!r} fencing_token 非法：{ft!r}")
            rc = d.get("retry_count", 0)
            if isinstance(rc, bool) or not isinstance(rc, int) or rc < 0:
                raise WorkflowError("INVALID_SNAPSHOT", f"task {tid!r} retry_count 非法：{rc!r}")
            lu = d.get("lease_until", 0.0)
            if isinstance(lu, bool) or not isinstance(lu, (int, float)) \
                    or math.isnan(float(lu)) or math.isinf(float(lu)):   # F-10：拒 NaN/inf（卡 running）
                raise WorkflowError("INVALID_SNAPSHOT", f"task {tid!r} lease_until 非法：{lu!r}")
            # F-04/F-05：approved／requires_human_approval 嚴格 JSON bool（拒 "false" 字串 coerce）
            for bool_field in ("requires_human_approval", "approved"):
                if bool_field in d and not isinstance(d[bool_field], bool):
                    raise WorkflowError(
                        "INVALID_SNAPSHOT",
                        f"task {tid!r} {bool_field} 必嚴格為 bool（得到 {d[bool_field]!r}）")
            # F-06/F-07：max_retries 嚴格 int（"abc"／1.5／bool 一律 INVALID_SNAPSHOT，非 ValueError）
            try:
                mr = _validate_max_retries(d.get("max_retries", 2))
            except ValueError as exc:
                raise WorkflowError("INVALID_SNAPSHOT", f"task {tid!r} max_retries 非法：{exc}") from exc
            wid = str(d.get("worker_id", ""))
            # F-10：running 須非空 worker（空白 worker 之 running 為异常狀態，不得載入）
            if state == "running" and not wid.strip():
                raise WorkflowError("INVALID_SNAPSHOT", f"task {tid!r} running 但 worker_id 為空")
            task = Task(task_id=tid, dependencies=tuple(str(x) for x in deps),
                        requires_human_approval=bool(d.get("requires_human_approval", False)),
                        max_retries=mr, state=state,
                        worker_id=wid, fencing_token=int(ft),
                        lease_until=float(lu), retry_count=int(rc),
                        approved=bool(d.get("approved", False)),
                        approver_id=str(d.get("approver_id", "")),
                        approval_command_id=str(d.get("approval_command_id", "")),
                        approval_fingerprint=str(d.get("approval_fingerprint", "")),
                        error_code=str(d.get("error_code", "")))
            engine._tasks[task.task_id] = task
        raw_log = data.get("log", [])
        if not isinstance(raw_log, list):
            raise WorkflowError("INVALID_SNAPSHOT", "log 必須是 list")
        for e in raw_log:
            if not isinstance(e, Mapping):
                raise WorkflowError("INVALID_SNAPSHOT", "log 項目必須是 mapping")
            engine._log.append(dict(e))
        # 依賴存在性＋DAG 無循環（全圖檢查）
        for task in engine._tasks.values():
            for dep in task.dependencies:
                if dep not in engine._tasks:
                    raise WorkflowError("INVALID_SNAPSHOT",
                                        f"task {task.task_id!r} 依賴 {dep!r} 不存在於快照")
        for task in engine._tasks.values():
            if engine._creates_cycle(task.task_id):
                raise WorkflowError("INVALID_SNAPSHOT",
                                    f"快照含循環依賴：task {task.task_id!r}")
        # 恢復规则：running 且 lease 已過期→claimable（安全重試）；已完成任務不重跑。
        # K09-C QA O-1：恢复时清掉 worker_id（回到未持有状态）＋lease 归零。
        now = clock()
        for task in engine._tasks.values():
            if task.state == "running" and task.lease_until <= now:
                task.worker_id = ""
                task.lease_until = 0.0
                engine._transition(task, "claimable", error_code="LEASE_EXPIRED_ON_RECOVERY")
        return engine


__all__ = ["TASK_STATES", "WorkflowError", "Task", "WorkflowEngine"]