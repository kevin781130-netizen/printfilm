"""K10｜Production Recovery：五類快照＋Rollback＋Failed Job Resume（純 stdlib）。

重錨 ``36f6c02d247bdd8dabea130757b9a9ffd76e092f``。K10-CLAUDE-FIX（W1159）加固：
``run_job`` 執行前即檢查重試上限與 running 重入；``from_json`` 拒重複 job_id 並正確
還原計數器；快照進出皆 ``copy.deepcopy`` 徹底隔离；checksum 涵蓋 ``snapshot_id``＋
``domain``＋payload；建立時先做 JSON 往返正規化（``allow_nan=False``、無 ``default=str``，
int key 等合法資料往返不炸）。覆盖 project／timeline／generation／asset／database
五類快照；竄改必拋 ``RecoveryError("SNAPSHOT_CORRUPTED")``；Rollback 精確還原。
"""
from __future__ import annotations

import copy
import hashlib
import json
import time
from dataclasses import dataclass
from typing import Any, Callable, Dict, List, Tuple

SNAPSHOT_DOMAINS: Tuple[str, ...] = ("project", "timeline", "generation", "asset", "database")
_VALID_JOB_STATES = ("pending", "running", "succeeded", "failed")


class RecoveryError(ValueError):
    """快照／Job 恢复失败；``code`` 為穩定拒絕碼。"""

    def __init__(self, code: str, message: str) -> None:
        self.code = code
        super().__init__(f"{code}: {message}")


def _canonical_json(payload: Any) -> str:
    """allow_nan=False、無 default=str——非法數值直接拒，合法資料確定性序列化。"""
    return json.dumps(payload, sort_keys=True, ensure_ascii=False,
                      separators=(",", ":"), allow_nan=False)


def _snapshot_checksum(snapshot_id: str, domain: str, payload: Any) -> str:
    """checksum 涵蓋 snapshot_id＋domain＋payload（改標 domain 即失效）。"""
    body = json.dumps({"snapshot_id": snapshot_id, "domain": domain, "payload": payload},
                      sort_keys=True, ensure_ascii=False, separators=(",", ":"),
                      allow_nan=False)
    return hashlib.sha256(body.encode("utf-8")).hexdigest()


def _normalize_payload(payload: Any) -> Any:
    """建立快照前先做 JSON 往返正規化（int key→str key 等确定化；NaN/inf 拒止）。"""
    return json.loads(_canonical_json(payload))


@dataclass(frozen=True)
class Snapshot:
    """不可变快照节点（frozen）。``checksum`` 涵蓋 id＋domain＋payload。"""

    snapshot_id: str
    domain: str
    checksum: str
    payload: Dict[str, Any]
    created_at: float

    def to_dict(self) -> Dict[str, Any]:
        return {"snapshot_id": self.snapshot_id, "domain": self.domain,
                "checksum": self.checksum, "payload": copy.deepcopy(self.payload),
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
                   checksum=str(data["checksum"]), payload=copy.deepcopy(dict(data["payload"])),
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
        stored = _normalize_payload(copy.deepcopy(payload))   # 正規化＋隔离
        snap = Snapshot(snapshot_id=f"snap_{d}_{self._counter}", domain=d,
                        checksum=_snapshot_checksum(f"snap_{d}_{self._counter}", d, stored),
                        payload=stored, created_at=self._clock())
        self._snapshots[snap.snapshot_id] = snap
        # 條件 2：回傳 deepcopy——修改回傳物件绝不污染内部快照／破坏 rollback。
        return copy.deepcopy(snap)

    def get(self, snapshot_id: str) -> Snapshot:
        snap = self._snapshots.get(str(snapshot_id or ""))
        if snap is None:
            raise RecoveryError("SNAPSHOT_NOT_FOUND", f"快照 {snapshot_id!r} 不存在")
        # 條件 2：回傳 deepcopy（同上）。
        return copy.deepcopy(snap)

    def verify(self, snapshot: Snapshot) -> bool:
        """校驗完整性：id／domain／payload 任一被篡改→抛 SNAPSHOT_CORRUPTED。"""
        if _snapshot_checksum(snapshot.snapshot_id, snapshot.domain,
                              snapshot.payload) != snapshot.checksum:
            raise RecoveryError("SNAPSHOT_CORRUPTED",
                                f"快照 {snapshot.snapshot_id!r} 校验和不符（竄改）")
        return True

    def rollback(self, snapshot: Snapshot) -> Dict[str, Any]:
        """Rollback：先校驗（竄改拒止），再回精確原狀態的 copy。"""
        self.verify(snapshot)
        return copy.deepcopy(snapshot.payload)

    def to_json(self) -> List[Dict[str, Any]]:
        return [copy.deepcopy(s.to_dict()) for s in self._snapshots.values()]

    @classmethod
    def from_json(cls, items: List[Dict[str, Any]], *, clock=time.time) -> "SnapshotManager":
        mgr = cls(clock=clock)
        seen: set = set()
        for item in items or ():
            snap = Snapshot.from_dict(copy.deepcopy(item))   # 輸入隔离
            if snap.snapshot_id in seen:
                raise RecoveryError("SNAPSHOT_CORRUPTED",
                                    f"快照 id {snap.snapshot_id!r} 重複")
            if _snapshot_checksum(snap.snapshot_id, snap.domain, snap.payload) != snap.checksum:
                raise RecoveryError("SNAPSHOT_CORRUPTED",
                                    f"快照 {snap.snapshot_id!r} 載入時校验不符")
            seen.add(snap.snapshot_id)
            mgr._snapshots[snap.snapshot_id] = snap
            # 還原計數器（S1：绝不对同 id 再產生新快照覆蓋旧的）。
            suffix = snap.snapshot_id.rsplit("_", 1)[-1]
            if suffix.isdigit():
                mgr._counter = max(mgr._counter, int(suffix))
        return mgr


# ---------------------------------------------------------------- Failed Job Resume
@dataclass
class JobState:
    job_id: str
    state: str = "pending"          # pending|running|succeeded|failed
    attempts: int = 0
    error_code: str = ""


class JobRecoveryLedger:
    """job 執行帳本：重試上限與 running 重入執行前即挡；已 succeeded 绝不重复执行；
    JSON 快照持久化重啟還原（拒重複 job_id）。"""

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

    def mark_interrupted(self, job_id: str) -> JobState:
        """重啟後对 running 殘留的明確復原呼叫（running→failed，可安全續跑）。"""
        job = self.get(job_id)
        if job.state != "running":
            raise RecoveryError("INVALID_STATE", f"僅 running 可標記中斷（当前 {job.state!r}）")
        job.state = "failed"
        job.error_code = "INTERRUPTED_ON_RESTART"
        return job

    def run_job(self, job_id: str, executor: Callable[[], Any]) -> Dict[str, Any]:
        """执行／续跑一个 job（故障注入：executor 自行抛例外即可測）。

        執行前硬检查：已 succeeded→``ALREADY_SUCCEEDED``；running→``JOB_RUNNING_REENTRY``；
        ``attempts > max_retries``→``MAX_RETRIES_EXCEEDED`` 立即拒跑（初始 1 次＋最多
        ``max_retries`` 次重試；``max_retries=0`` 跑 1 次、``=1`` 最多 2 次）。"""
        job = self.get(job_id)
        if job.state == "succeeded":
            raise RecoveryError("ALREADY_SUCCEEDED",
                                f"job {job_id!r} 已成功——恢复時绝不重复执行")
        if job.state == "running":
            raise RecoveryError("JOB_RUNNING_REENTRY",
                                f"job {job_id!r} 正在执行——禁止重入（重啟殘留先 mark_interrupted）")
        # 條件 3：允許初始執行 1 次＋最多 max_retries 次重試（attempts > max_retries 才阻斷）。
        if job.attempts > self._max_retries:
            job.state = "failed"
            job.error_code = "MAX_RETRIES_EXCEEDED"
            return {"status": "stopped", "error_code": "MAX_RETRIES_EXCEEDED",
                    "attempts": job.attempts}
        job.attempts += 1
        job.state = "running"
        try:
            executor()
        except Exception as exc:
            job.state = "failed"
            job.error_code = type(exc).__name__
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
        seen: set = set()
        for item in jobs:
            if not isinstance(item, dict):
                raise RecoveryError("INVALID_SNAPSHOT", "job 項目必為 dict")
            jid = str(item.get("job_id") or "").strip()
            if not jid:
                raise RecoveryError("INVALID_SNAPSHOT", "job_id 必為非空字串")
            if jid in seen:
                raise RecoveryError("INVALID_SNAPSHOT", f"重複 job_id {jid!r}")
            state = str(item.get("state") or "")
            attempts = item.get("attempts", 0)
            if state not in _VALID_JOB_STATES \
                    or isinstance(attempts, bool) or not isinstance(attempts, int) or attempts < 0:
                raise RecoveryError("INVALID_SNAPSHOT", f"job {jid!r} 欄位非法")
            seen.add(jid)
            ledger._jobs[jid] = JobState(job_id=jid, state=state, attempts=int(attempts),
                                         error_code=str(item.get("error_code") or ""))
        return ledger


__all__ = ["SNAPSHOT_DOMAINS", "RecoveryError", "Snapshot", "SnapshotManager",
           "JobRecoveryLedger", "JobState"]
