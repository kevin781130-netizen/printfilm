"""K07-C｜Generation Orchestrator 套件：Job 契約（job_model）＋排程器（orchestrator）。

base 重錨 f348d78e913ad95e9a4c1956d6fb28ce50d4559e。L1–L4 純 CPU＋注入Fake；
L5 真實 GPU（RTX 5090）GATED NOT RUN。零新增第三方依賴。
"""
from app.services.generation_orchestrator.job_model import (
    TERMINAL_STATUSES,
    GenerationJob,
    JobStatus,
)
from app.services.generation_orchestrator.orchestrator import (
    GenerationOrchestrator,
    OrchestratorError,
    build_gateway_executor,
)

__all__ = [
    "TERMINAL_STATUSES",
    "GenerationJob",
    "GenerationOrchestrator",
    "JobStatus",
    "OrchestratorError",
    "build_gateway_executor",
]