"""K10｜Evidence Store：12 欄證據＋SHA-256 雜湊鏈 append-only 防篡改（純 stdlib）。

重錨 ``36f6c02d247bdd8dabea130757b9a9ffd76e092f``。嚴格驗證：40-hex ``commit_sha``、
合法 ``verdict``（PASS/FAIL/BLOCKED/NOT_RUN）；**NOT_RUN 絕不可視作 PASS**；
**同一 commit_sha 若有 FAIL 紀錄，後續追加 PASS 絕不得蓋過**（head 信任失效）；
``verify_chain()`` 偵測任何篡改／斷鏈一律 fail-closed。支援檔案 JSONL 持久化與記憶體模式。
"""
from __future__ import annotations

import hashlib
import json
import re
import time
from dataclasses import dataclass
from typing import Any, Dict, List, Optional, Tuple

_SHA_RE = re.compile(r"^[0-9a-fA-F]{40}$")
VERDICTS: Tuple[str, ...] = ("PASS", "FAIL", "BLOCKED", "NOT_RUN")
REQUIRED_FIELDS: Tuple[str, ...] = (
    "test_id", "task_id", "commit_sha", "environment", "command",
    "expected_result", "actual_result", "screenshot", "log", "artifact",
    "verdict", "timestamp")


class EvidenceError(ValueError):
    """證據記錄／雜湊鏈失败；``code`` 為穩定拒絕碼。"""

    def __init__(self, code: str, message: str) -> None:
        self.code = code
        super().__init__(f"{code}: {message}")


def _require_str(value: Any, name: str) -> str:
    s = str(value or "").strip()
    if not s:
        raise EvidenceError("INVALID_EVIDENCE", f"{name} 必須是非空字串")
    return s


@dataclass(frozen=True)
class EvidenceRecord:
    """12 必備欄＋prev_record_sha256＋record_sha256（frozen；append-only 节点）。"""

    test_id: str
    task_id: str
    commit_sha: str
    environment: str
    command: str
    expected_result: str
    actual_result: str
    screenshot: str
    log: str
    artifact: str
    verdict: str
    timestamp: float
    prev_record_sha256: str = ""
    record_sha256: str = ""

    def __post_init__(self) -> None:
        # 核心欄位必非空；screenshot／log／artifact 為輔助证据欄（可空字串）。
        for name in REQUIRED_FIELDS:
            if name == "timestamp" or name in ("screenshot", "log", "artifact"):
                continue
            _require_str(getattr(self, name), name)
        for name in ("screenshot", "log", "artifact"):
            if not isinstance(getattr(self, name), str):
                raise EvidenceError("INVALID_EVIDENCE", f"{name} 必須是字串")
        if isinstance(self.timestamp, bool) or not isinstance(self.timestamp, (int, float)):
            raise EvidenceError("INVALID_EVIDENCE", f"timestamp 必須是數字：{self.timestamp!r}")
        if not _SHA_RE.match(str(self.commit_sha)):
            raise EvidenceError("INVALID_COMMIT_SHA",
                                f"commit_sha 必須是 40-hex：{self.commit_sha!r}")
        if self.verdict not in VERDICTS:
            raise EvidenceError("INVALID_VERDICT", f"verdict {self.verdict!r} 必須 ∈ {VERDICTS}")
        # 雜湊鏈：record_sha256 = SHA-256(canonical 内容＋prev)——构造时自動计算。
        object.__setattr__(self, "record_sha256", self._compute())

    def _canonical(self) -> str:
        body = {name: getattr(self, name) for name in REQUIRED_FIELDS}
        body["prev_record_sha256"] = self.prev_record_sha256
        return json.dumps(body, sort_keys=True, ensure_ascii=False,
                          separators=(",", ":"), default=str)

    def _compute(self) -> str:
        return hashlib.sha256((self._canonical()).encode("utf-8")).hexdigest()

    def to_dict(self) -> Dict[str, Any]:
        d = {name: getattr(self, name) for name in REQUIRED_FIELDS}
        d["prev_record_sha256"] = self.prev_record_sha256
        d["record_sha256"] = self.record_sha256
        return d

    @classmethod
    def from_dict(cls, data: Dict[str, Any]) -> "EvidenceRecord":
        if not isinstance(data, dict):
            raise EvidenceError("INVALID_EVIDENCE", "記錄必為 dict")
        missing = [f for f in (*REQUIRED_FIELDS, "prev_record_sha256") if f not in data]
        if missing:
            raise EvidenceError("INVALID_EVIDENCE", f"缺欄位：{missing}")
        try:
            rec = cls(test_id=str(data["test_id"]), task_id=str(data["task_id"]),
                      commit_sha=str(data["commit_sha"]),
                      environment=str(data["environment"]), command=str(data["command"]),
                      expected_result=str(data["expected_result"]),
                      actual_result=str(data["actual_result"]),
                      screenshot=str(data["screenshot"]), log=str(data["log"]),
                      artifact=str(data["artifact"]), verdict=str(data["verdict"]),
                      timestamp=float(data["timestamp"]),
                      prev_record_sha256=str(data["prev_record_sha256"]))
        except (TypeError, ValueError) as exc:
            raise EvidenceError("INVALID_EVIDENCE", f"還原失败：{exc}") from exc
        if str(data.get("record_sha256") or "") != rec.record_sha256:
            raise EvidenceError("CHAIN_BROKEN", "record_sha256 與内容不符（篡改）")
        return rec


class EvidenceStore:
    """append-only 證據帳本：雜湊鏈＋head 信任（FAIL taint）＋JSONL 持久化。"""

    def __init__(self, *, path: Optional[str] = None, clock=time.time) -> None:
        self._path = path
        self._clock = clock
        self._records: List[EvidenceRecord] = []

    # ---- 寫入 ----
    def append(self, *, test_id: str, task_id: str, commit_sha: str, environment: str,
               command: str, expected_result: str, actual_result: str, screenshot: str,
               log: str, artifact: str, verdict: str) -> EvidenceRecord:
        prev = self._records[-1].record_sha256 if self._records else ""
        rec = EvidenceRecord(test_id=test_id, task_id=task_id,
                             commit_sha=str(commit_sha).strip().lower(),
                             environment=environment, command=command,
                             expected_result=expected_result, actual_result=actual_result,
                             screenshot=screenshot, log=log, artifact=artifact,
                             verdict=verdict, timestamp=self._clock(),
                             prev_record_sha256=prev)
        self._records.append(rec)
        if self._path:
            with open(self._path, "a", encoding="utf-8") as fh:
                fh.write(json.dumps(rec.to_dict(), ensure_ascii=False,
                                    sort_keys=True, separators=(",", ":")) + "\n")
        return rec

    @property
    def records(self) -> Tuple[EvidenceRecord, ...]:
        return tuple(self._records)

    # ---- 讀取／信任 ----
    def verdicts_for(self, commit_sha: str) -> Tuple[str, ...]:
        sha = str(commit_sha or "").strip().lower()
        return tuple(r.verdict for r in self._records if r.commit_sha == sha)

    def is_head_trusted(self, commit_sha: str) -> bool:
        """同一 commit_sha 曾有任何 FAIL→绝不信任（後續 PASS 不可蓋過）；
        無證據或僅 NOT_RUN／BLOCKED→不信任（NOT_RUN 絕不当 PASS）。"""
        vs = self.verdicts_for(commit_sha)
        return bool(vs) and "FAIL" not in vs and "PASS" in vs

    def effective_verdict(self, commit_sha: str) -> str:
        """该 HEAD 的有效裁決：有 FAIL→FAIL；全 NOT_RUN→NOT_RUN；有 PASS 且無 FAIL→PASS；
        否則 BLOCKED。**NOT_RUN 絕不当 PASS**。"""
        vs = self.verdicts_for(commit_sha)
        if not vs:
            return "NOT_RUN"
        if "FAIL" in vs:
            return "FAIL"
        if "PASS" in vs:
            return "PASS"
        if "BLOCKED" in vs:
            return "BLOCKED"
        return "NOT_RUN"

    # ---- 鏈驗證（fail-closed）----
    def verify_chain(self) -> Tuple[bool, List[str]]:
        """回傳 (ok, anomalies)。任何内容篡改／斷鏈→False＋詳細异常（绝不静默）。"""
        anomalies: List[str] = []
        prev = ""
        for i, rec in enumerate(self._records):
            if rec.prev_record_sha256 != prev:
                anomalies.append(f"record[{i}] prev 斷鏈：{rec.prev_record_sha256!r} ≠ {prev!r}")
            if rec.record_sha256 != rec._compute():
                anomalies.append(f"record[{i}] 内容篡改：record_sha256 與内容不符")
            prev = rec.record_sha256
        return (not anomalies), anomalies

    # ---- 持久化 ----
    def save(self, path: Optional[str] = None) -> str:
        target = path or self._path
        if not target:
            raise EvidenceError("NO_PATH", "未配置持久化路徑")
        with open(target, "w", encoding="utf-8") as fh:
            for rec in self._records:
                fh.write(json.dumps(rec.to_dict(), ensure_ascii=False,
                                    sort_keys=True, separators=(",", ":")) + "\n")
        return target

    @classmethod
    def load(cls, path: str, *, clock=time.time) -> "EvidenceStore":
        store = cls(path=path, clock=clock)
        with open(path, "r", encoding="utf-8") as fh:
            lines = [ln for ln in (x.strip() for x in fh) if ln]
        for i, ln in enumerate(lines):
            try:
                data = json.loads(ln)
            except json.JSONDecodeError as exc:
                raise EvidenceError("CHAIN_BROKEN", f"行 {i} JSON 損毀：{exc}") from exc
            store._records.append(EvidenceRecord.from_dict(data))
        ok, anomalies = store.verify_chain()
        if not ok:
            raise EvidenceError("CHAIN_BROKEN", "載入後鏈驗證失败：" + "；".join(anomalies))
        return store


__all__ = ["VERDICTS", "REQUIRED_FIELDS", "EvidenceError", "EvidenceRecord", "EvidenceStore"]
