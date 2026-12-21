"""K10｜Production Recovery：五類快照＋Rollback＋Failed Job Resume（故障注入实证）。

重錨 ``36f6c02d247bdd8dabea130757b9a9ffd76e092f``。覆盖 project／timeline／generation／
asset／database 五類快照（SHA-256 校驗和＋snapshot_id）；竄改必拋
``RecoveryError("SNAPSHOT_CORRUPTED")``；Rollback 精確還原原狀態。
``JobRecoveryLedger``：已 succeeded job 恢復時绝不重复执行（``ALREADY_SUCCEEDED``）；
失敗 job 在 max_retries 内安全续跑；支援 JSON 快照持久化重啟還原與故障注入。
"""
from __future__ import annotations

import copy
import hashlib
import json
import time
from dataclasses import dataclass, field
from typing import Any, Callable, Dict, List, Optional, Tuple

SNAPSHOT_DOMAINS: Tuple[str, ...] = ("project", "timeline", "generation", "asset", "database")


class RecoveryError(ValueError):
    """快照／Job 恢复失败；``code`` 為穩定拒絕碼。"""

    def __init__(self, code: str, message: str) -> None:
        self.code = code
        super().__init__(f"{code}: {message}")


def _digest(payload: Any) -> str:
    return hashlib.sha256(json.dumps(payload, sort_keys=True, ensure_ascii=False,
                                     separators=(",", ":"), default=str)
                          .encode("utf-8")).hexdigest()


@dataclass(frozen=True)
class Snapshot:
    """不可变快照节点（frozen）。``checksum`` = SHA-256(canonical payload)。"""

    snapshot_id: str
    domain: str
    checksum: str
    payload: Dict[str, Any]
    created_at: float

    def to_dict(self) -> Dict[str, Any]:
        return {"snapshot_id": self.snapshot_id, "domain": self.domain,
                "checksum": self.checksum, "payload": self.payload,
                "created_at": self.created_at}

    @classmethod
    def from_dict(cls, data: Dict[str, Any]) -> "Snapshot":
        if not isinstance(data, dict):
            raise RecoveryError("SNAPSHOT_CORRUPTED", "快照必為 dict")
        missing = [f for f in ("snapshot_id", "domain", "checksum", "payload", "created_at")
                   if f not in data]
        if missing:
            raise RecoveryError("SNAPSHOT_CORRUPTED", f"快照缺欄位：{missing}")
        if data["domain"] not in SNAPSHOT_DOMAINS:
            raise RecoveryError("SNAPSHOT_CORRUPTED",
                                f"domain {data['domain']!r} 必須 ∈ {SNAPSHOT_DOMAINS}")
        return cls(snapshot_id=str(data["snapshot_id"]), domain=str(data["domain"]),
                   checksum=str(data["checksum"]), payload=dict(data["payload"]),
                   created_at=float(data["created_at"]))


class SnapshotManager:
    """五類快照：建立／校驗（竄改抛 SNAPSHOT_CORRUPTED）／Rollback 精確還原。"""

    def __init__(self, *, clock=time.time) -> None:
        self._clock = clock
        self._snapshots: Dict[str, Snapshot] = {}
        self._counter = 0

    def create_snapshot(self, domain: str, payload: Dict[str, Any]) -> Snapshot:
        d = str(domain or "").strip()
        if d not in SNAPSHOT_DOMAINS:
            raise RecoveryError("INVALID_DOMAIN", f"domain {domain!r} 必須 ∈ {SNAPSHOT_DOMAINS}")
        if not isinstance(payload, dict):
            raise RecoveryError("INVALID_PAYLOAD", "payload 必為 dict")
        self._counter += 1
        stored = copy.deepcopy(payload)                 # 快照与外部变更隔离
        snap = Snapshot(snapshot_id=f"snap_{d}_{self._counter}", domain=d,
                        checksum=_digest(stored), payload=stored,
                        created_at=self._clock())
        self._snapshots[snap.snapshot_id] = snap
        return snap

    def get(self, snapshot_id: str) -> Snapshot:
        snap = self._snapshots.get(str(snapshot_id or ""))
        if snap is None:
            raise RecoveryError("SNAPSHOT_NOT_FOUND", f"快照 {snapshot_id!r} 不存在")
        return snap

    def verify(self, snapshot: Snapshot) -> bool:
        """校驗完整性：payload 被篡改（checksum 不符）→抛 SNAPSHOT_CORRUPTED。"""
        if _digest(snapshot.payload) != snapshot.checksum:
            raise RecoveryError("SNAPSHOT_CORRUPTED",
                                f"快照 {snapshot.snapshot_id!r} 校验和不符（竄改）")
        return True

    def rollback(self, snapshot: Snapshot) -> Dict[str, Any]:
        """Rollback：先校驗（竄改拒止），再回精確原狀態的 copy。"""
        self.verify(snapshot)
        return copy.deepcopy(snapshot.payload)

    def to_json(self) -> List[Dict[str, Any]]:
        return [s.to_dict() for s in self._snapshots.values()]

    @classmethod
    def from_json(cls, items: List[Dict[str, Any]], *, clock=time.time) -> "SnapshotManager":
        mgr = cls(clock=clock)
        for item in items or ():
            snap = Snapshot.from_dict(item)
            if _digest(snap.payload) != snap.checksum:
                raise RecoveryError("SNAPSHOT_CORRUPTED",
                                    f"快照 {snap.snapshot_id!r} 載入時校验不符")
            mgr._snapshots[snap.snapshot_id] = snap
        return mgr


# ---------------------------------------------------------------- Failed Job Resume
class InjectedFault(Exception):
    """故障注入探针异常（測試用）。"""


@dataclass
class JobState:
    job_id: str
    state: str = "pending"          # pending|running|succeeded|failed
    attempts: int = 0
    error_code: str = ""


class JobRecoveryLedger:
    """job 執行帳本：已成功集合恢复時绝不重复执行；max_retries 内安全续跑；
    JSON 快照持久化重啟還原；故障注入实证。"""

    def __init__(self, *, max_retries: int = 2, clock=time.time) -> None:
        if isinstance(max_retries, bool) or not isinstance(max_retries, int) or max_retries < 0:
            raise RecoveryError("INVALID_MAX_RETRIES",
                                f"max_retries 必須是非負 int（得到 {max_retries!r}）")
        self._max_retries = int(max_retries)
        self._clock = clock
        self._jobs: Dict[str, JobState] = {}

    def register(self, job_id: str) -> JobState:
        jid = str(job_id or "").strip()
        if not jid:
            raise RecoveryError("INVALID_JOB_ID", "job_id 必須是非空字串")
        if jid in self._jobs:
            raise RecoveryError("DUPLICATE_JOB", f"job {jid!r} 已存在")
        job = JobState(job_id=jid)
        self._jobs[jid] = job
        return job

    def get(self, job_id: str) -> JobState:
        job = self._jobs.get(str(job_id or ""))
        if job is None:
            raise RecoveryError("JOB_NOT_FOUND", f"job {job_id!r} 不存在")
        return job

    def run_job(self, job_id: str, executor: Callable[[], Any],
                fault_at: Optional[int] = None) -> Dict[str, Any]:
        """执行／续跑一个 job。``fault_at``：第 N 次尝试时注入故障（模擬中斷）。

        已 succeeded→``ALREADY_SUCCEEDED``（绝不重复执行）；注入故障或 executor 抛错→
        attempts+1 记 failed；超限→``MAX_RETRIES_EXCEEDED`` 停止。"""
        job = self.get(job_id)
        if job.state == "succeeded":
            raise RecoveryError("ALREADY_SUCCEEDED",
                                f"job {job_id!r} 已成功——恢复時绝不重复执行")
        job.attempts += 1
        job.state = "running"
        try:
            if fault_at is not None and job.attempts == int(fault_at):
                raise InjectedFault(f"fault injected at attempt {job.attempts}")
            executor()
        except Exception as exc:                          # 含 InjectedFault
            job.state = "failed"
            job.error_code = type(exc).__name__
            if job.attempts > self._max_retries:
                job.error_code = "MAX_RETRIES_EXCEEDED"
                return {"status": "stopped", "error_code": "MAX_RETRIES_EXCEEDED",
                        "attempts": job.attempts}
            return {"status": "failed", "error_code": job.error_code,
                    "attempts": job.attempts}
        job.state = "succeeded"
        job.error_code = ""
        return {"status": "succeeded", "attempts": job.attempts}

    @property
    def succeeded_ids(self) -> Tuple[str, ...]:
        return tuple(j.job_id for j in self._jobs.values() if j.state == "succeeded")

    # ---- JSON 快照持久化 ----
    def to_json(self) -> Dict[str, Any]:
        return {"schema": "filmptr.job_recovery.v1",
                "max_retries": self._max_retries,
                "jobs": [{"job_id": j.job_id, "state": j.state, "attempts": j.attempts,
                          "error_code": j.error_code} for j in self._jobs.values()]}

    @classmethod
    def from_json(cls, data: Dict[str, Any], *, clock=time.time) -> "JobRecoveryLedger":
        if not isinstance(data, dict) or data.get("schema") != "filmptr.job_recovery.v1":
            raise RecoveryError("INVALID_SNAPSHOT", "job 快照結構非法")
        ledger = cls(max_retries=data.get("max_retries", 2), clock=clock)
        jobs = data.get("jobs")
        if not isinstance(jobs, list):
            raise RecoveryError("INVALID_SNAPSHOT", "jobs 必為 list")
        for item in jobs:
            if not isinstance(item, dict):
                raise RecoveryError("INVALID_SNAPSHOT", "job 項目必為 dict")
            jid = str(item.get("job_id") or "").strip()
            state = str(item.get("state") or "")
            attempts = item.get("attempts", 0)
            if state not in ("pending", "running", "succeeded", "failed") \
                    or isinstance(attempts, bool) or not isinstance(attempts, int) or attempts < 0:
                raise RecoveryError("INVALID_SNAPSHOT", f"job {jid!r} 欄位非法")
            ledger._jobs[jid] = JobState(job_id=jid, state=state, attempts=int(attempts),
                                         error_code=str(item.get("error_code") or ""))
        return ledger


__all__ = ["SNAPSHOT_DOMAINS", "RecoveryError", "Snapshot", "SnapshotManager",
           "JobRecoveryLedger", "JobState", "InjectedFault"]
