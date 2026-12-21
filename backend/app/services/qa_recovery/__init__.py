"""K10｜QA Gate、Evidence Store 與 Production Recovery（KNIFE 10）。

重錨 ``36f6c02d247bdd8dabea130757b9a9ffd76e092f``（KNIFE 09 結案 HEAD）。
L1–L4 純 CPU 實證；L5 真 GPU／實機 ``GATED NOT RUN``。
"""
from app.services.qa_recovery.qa_gate import (
    QA_DOMAINS,
    REWORK_CATEGORIES,
    REWORK_STATES,
    SEVERITIES,
    AutoReworkEngine,
    GateResult,
    QaError,
    QaFinding,
    QaGate,
    classify_failure,
)
from app.services.qa_recovery.evidence_store import (
    REQUIRED_FIELDS,
    VERDICTS,
    EvidenceError,
    EvidenceRecord,
    EvidenceStore,
)
from app.services.qa_recovery.recovery import (
    SNAPSHOT_DOMAINS,
    InjectedFault,
    JobRecoveryLedger,
    JobState,
    RecoveryError,
    Snapshot,
    SnapshotManager,
)

__all__ = [
    "QA_DOMAINS", "REWORK_CATEGORIES", "REWORK_STATES", "SEVERITIES",
    "AutoReworkEngine", "GateResult", "QaError", "QaFinding", "QaGate", "classify_failure",
    "REQUIRED_FIELDS", "VERDICTS", "EvidenceError", "EvidenceRecord", "EvidenceStore",
    "SNAPSHOT_DOMAINS", "InjectedFault", "JobRecoveryLedger", "JobState",
    "RecoveryError", "Snapshot", "SnapshotManager",
]
