"""K10｜Evidence Store：12 欄證據＋SHA-256 雜湊鏈 append-only 防篡改（純 stdlib）。

重錨 ``36f6c02d247bdd8dabea130757b9a9ffd76e092f``。K10-CLAUDE-FIX（W1159）加固：
開啟既有 JSONL 帳本檔時**構造即自動載入並 verify_chain()**（绝不忽略舊 FAIL 或覆蓋
損毀鏈）；``verify_chain(expected_head=...)`` 偵測尾端截斷刪行；``is_head_trusted``
嚴格要求該 HEAD 全數 PASS（零 FAIL／NOT_RUN／BLOCKED，每個 test_id 皆有 PASS）；
``append`` 嚴格要求字串型別。**NOT_RUN 絕不可視作 PASS**；同一 commit_sha 有 FAIL
→後續 PASS 绝不蓋過。支援檔案 JSONL 持久化與記憶體模式。
"""
from __future__ import annotations

import hashlib
import json
import os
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
# 核心欄位必非空字串；screenshot／log／artifact 為輔助证据欄（可空字串）。
_NON_EMPTY_FIELDS = ("test_id", "task_id", "commit_sha", "environment", "command",
                     "expected_result", "actual_result", "verdict")
_OPTIONAL_STR_FIELDS = ("screenshot", "log", "artifact")


class EvidenceError(ValueError):
    """證據記錄／雜湊鏈失败；``code`` 為穩定拒絕碼。"""

    def __init__(self, code: str, message: str) -> None:
        self.code = code
        super().__init__(f"{code}: {message}")


def _serialize(rec: "EvidenceRecord") -> str:
    """唯一序列化 helper（append／save 共用；瘦身）。"""
    return json.dumps(rec.to_dict(), ensure_ascii=False, sort_keys=True,
                      separators=(",", ":"))


def _require_str(value: Any, name: str) -> str:
    if not isinstance(value, str):
        raise EvidenceError("INVALID_EVIDENCE", f"{name} 必為 str（得到 {type(value).__name__}）")
    if not value.strip():
        raise EvidenceError("INVALID_EVIDENCE", f"{name} 必須是非空字串")
    return value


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
        for name in _NON_EMPTY_FIELDS:
            _require_str(getattr(self, name), name)
        for name in _OPTIONAL_STR_FIELDS:
            if not isinstance(getattr(self, name), str):
                raise EvidenceError("INVALID_EVIDENCE", f"{name} 必為 str")
        if isinstance(self.timestamp, bool) or not isinstance(self.timestamp, (int, float)):
            raise EvidenceError("INVALID_EVIDENCE", f"timestamp 必須是數字：{self.timestamp!r}")
        if not _SHA_RE.match(str(self.commit_sha)):
            raise EvidenceError("INVALID_COMMIT_SHA",
                                f"commit_sha 必須是 40-hex：{self.commit_sha!r}")
        if self.verdict not in VERDICTS:
            raise EvidenceError("INVALID_VERDICT", f"verdict {self.verdict!r} 必須 ∈ {VERDICTS}")
        object.__setattr__(self, "record_sha256", self._compute())

    def _canonical(self) -> str:
        body = {name: getattr(self, name) for name in REQUIRED_FIELDS}
        body["prev_record_sha256"] = self.prev_record_sha256
        return json.dumps(body, sort_keys=True, ensure_ascii=False,
                          separators=(",", ":"), default=str)

    def _compute(self) -> str:
        return hashlib.sha256(self._canonical().encode("utf-8")).hexdigest()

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
    """append-only 證據帳本：雜湊鏈＋head 信任（FAIL taint）＋JSONL 持久化。

    **開啟既有檔案時構造即自動載入並驗鏈**——绝不忽略舊 FAIL 或覆蓋損毀鏈。"""

    def __init__(self, *, path: Optional[str] = None, clock=time.time) -> None:
        self._path = path
        self._clock = clock
        self._records: List[EvidenceRecord] = []
        if path and os.path.exists(path):
            self._load_existing(path)

    def _load_existing(self, path: str) -> None:
        with open(path, "r", encoding="utf-8") as fh:
            lines = [ln for ln in (x.strip() for x in fh) if ln]
        for i, ln in enumerate(lines):
            try:
                data = json.loads(ln)
            except json.JSONDecodeError as exc:
                raise EvidenceError("CHAIN_BROKEN", f"行 {i} JSON 損毀：{exc}") from exc
            self._records.append(EvidenceRecord.from_dict(data))
        ok, anomalies = self.verify_chain()
        if not ok:
            raise EvidenceError("CHAIN_BROKEN", "既有帳本鏈驗證失败：" + "；".join(anomalies))

    # ---- 寫入 ----
    def append(self, *, test_id: str, task_id: str, commit_sha: str, environment: str,
               command: str, expected_result: str, actual_result: str, screenshot: str,
               log: str, artifact: str, verdict: str) -> EvidenceRecord:
        # E4：嚴格要求字串型別——拒非 str 寫壞帳本（構造前即挡）。
        for name, value in (("test_id", test_id), ("task_id", task_id),
                            ("commit_sha", commit_sha), ("environment", environment),
                            ("command", command), ("expected_result", expected_result),
                            ("actual_result", actual_result), ("screenshot", screenshot),
                            ("log", log), ("artifact", artifact), ("verdict", verdict)):
            if not isinstance(value, str):
                raise EvidenceError("INVALID_EVIDENCE",
                                    f"{name} 必為 str（得到 {type(value).__name__}）")
        prev = self._records[-1].record_sha256 if self._records else ""
        rec = EvidenceRecord(test_id=test_id, task_id=task_id,
                             commit_sha=commit_sha.strip().lower(),
                             environment=environment, command=command,
                             expected_result=expected_result, actual_result=actual_result,
                             screenshot=screenshot, log=log, artifact=artifact,
                             verdict=verdict, timestamp=self._clock(),
                             prev_record_sha256=prev)
        self._records.append(rec)
        if self._path:
            with open(self._path, "a", encoding="utf-8") as fh:
                fh.write(_serialize(rec) + "\n")
        return rec

    @property
    def records(self) -> Tuple[EvidenceRecord, ...]:
        return tuple(self._records)

    # ---- 信任判定（is_head_trusted 與 effective_verdict 共用同一判定；瘦身）----
    def _head_state(self, commit_sha: str) -> Tuple[str, bool]:
        """回傳 (worst_verdict, trusted)。trusted：非空且**全數 PASS**——
        任一 FAIL／NOT_RUN／BLOCKED→不信任（NOT_RUN 絕不当 PASS）。"""
        sha = str(commit_sha or "").strip().lower()
        vs = [r.verdict for r in self._records if r.commit_sha == sha]
        if not vs:
            return "NOT_RUN", False
        trusted = all(v == "PASS" for v in vs)
        if "FAIL" in vs:
            return "FAIL", trusted
        if "NOT_RUN" in vs:
            return "NOT_RUN", trusted
        if "BLOCKED" in vs:
            return "BLOCKED", trusted
        return "PASS", trusted

    def is_head_trusted(self, commit_sha: str) -> bool:
        return self._head_state(commit_sha)[1]

    def effective_verdict(self, commit_sha: str) -> str:
        return self._head_state(commit_sha)[0]

    # ---- 鏈驗證（fail-closed）----
    def verify_chain(self, expected_head: Optional[str] = None) -> Tuple[bool, List[str]]:
        """回傳 (ok, anomalies)。任何内容篡改／斷鏈→False＋詳細异常（绝不静默）。
        ``expected_head``：外部保存的最後 record hash——偵測尾端截斷刪行；
        無外部錨點時尾端刪行偵測不到（文件已明寫）。"""
        anomalies: List[str] = []
        prev = ""
        for i, rec in enumerate(self._records):
            if rec.prev_record_sha256 != prev:
                anomalies.append(f"record[{i}] prev 斷鏈：{rec.prev_record_sha256!r} ≠ {prev!r}")
            if rec.record_sha256 != rec._compute():
                anomalies.append(f"record[{i}] 内容篡改：record_sha256 與内容不符")
            prev = rec.record_sha256
        if expected_head is not None:
            want = str(expected_head).strip().lower()
            if not self._records or prev != want:
                anomalies.append(
                    f"尾端截斷：實際 head {prev!r} ≠ 外部 expected_head {want!r}")
        return (not anomalies), anomalies

    # ---- 持久化 ----
    def save(self, path: Optional[str] = None) -> str:
        target = path or self._path
        if not target:
            raise EvidenceError("NO_PATH", "未配置持久化路徑")
        with open(target, "w", encoding="utf-8") as fh:
            for rec in self._records:
                fh.write(_serialize(rec) + "\n")
        return target

    @classmethod
    def load(cls, path: str, *, clock=time.time) -> "EvidenceStore":
        """載入並驗鏈（篡改→CHAIN_BROKEN）。"""
        store = cls(path=None, clock=clock)          # 路徑延後給定，避免構造双重載入
        store._path = path
        store._load_existing(path)
        return store


__all__ = ["VERDICTS", "REQUIRED_FIELDS", "EvidenceError", "EvidenceRecord", "EvidenceStore"]
