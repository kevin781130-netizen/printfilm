"""S-c 管線儀表：H3 交付報告持久化（純 stdlib、fail-closed、零本機路徑）。

8 段報告由 :func:`app.services.h3_production_pipeline.run_h3_delivery` 回傳
（**僅成功交付**有報告；失敗 fail-closed 拋例外、不落報告）。本服務把「最近一次
報告」按專案持久化，供管線儀表查詢入口（``api/pipeline_status.py``）讀取；
日後的交付整合方在 run 完成後直接呼叫 :func:`record_report`（**不经 REST 暴露**，
避免任意偽造報告）。

淨化（sanitization）：只保留白名單欄位（stages/ok/burn_subtitles/pacing/motion/qc/dst）；
stages 必為正規 8 段子集（含 ``rife_skipped_already_24fps`` 變體）且非空；
pacing/motion/qc 若存在必為可 JSON 序列化的物件；dst 只收檔名（slug）；
整體大小上限 64KiB；另加伺服器端 ``recorded_at``。**回應與落盤皆不含本機路徑。**
"""
from __future__ import annotations

import json
import os
import re
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

# 正規 8 段（h3_production_pipeline.run_h3_delivery 的 stages 順序；rife 段在源片已為
# 24fps 時以 rife_skipped_already_24fps 變體呈現——儀表把兩者都映射到 rife 槽位）。
CANONICAL_PIPELINE_STAGES: tuple[str, ...] = (
    "pacing", "motion", "tts", "upscale", "rife", "post", "qc", "deliver",
)
RIFE_SKIP_VARIANT = "rife_skipped_already_24fps"
_ALLOWED_STAGES = frozenset(CANONICAL_PIPELINE_STAGES) | {RIFE_SKIP_VARIANT}
_ALLOWED_KEYS = frozenset({"stages", "ok", "burn_subtitles", "pacing", "motion", "qc", "dst", "recorded_at"})
_MAX_REPORT_BYTES = 65_536
_SLUG_RE = re.compile(r"\A[A-Za-z0-9][A-Za-z0-9_.\-]{0,254}\Z")


class PipelineReportError(ValueError):
    def __init__(self, code: str, message: str) -> None:
        super().__init__(f"{code}: {message}")
        self.code = code


def _reports_root() -> Path:
    env = os.environ.get("FILMPRINT_PIPELINE_REPORTS_DIR", "").strip()
    if env:
        return Path(env)
    return Path(os.environ.get("FILMPRINT_DATA_DIR", "data")) / "pipeline_reports"


def _project_dir(project_id: Any) -> Path:
    if type(project_id) is not int or project_id <= 0:
        raise PipelineReportError("PROJECT_ID_INVALID", "project_id must be a positive int")
    return _reports_root() / str(project_id)


def _sanitize(report: Any) -> dict[str, Any]:
    if not isinstance(report, dict):
        raise PipelineReportError("REPORT_INVALID", "report must be an object")
    stages = report.get("stages")
    if not isinstance(stages, list) or not stages:
        raise PipelineReportError("STAGES_INVALID", "report.stages must be a non-empty list")
    for stage in stages:
        if not isinstance(stage, str) or stage not in _ALLOWED_STAGES:
            raise PipelineReportError("STAGES_INVALID", f"unknown pipeline stage: {stage!r}")
    out: dict[str, Any] = {"stages": list(stages)}
    for key in ("ok", "burn_subtitles"):
        if key in report:
            if type(report[key]) is not bool:
                raise PipelineReportError("REPORT_INVALID", f"report.{key} must be a bool")
            out[key] = report[key]
    for key in ("pacing", "motion", "qc"):
        if key in report:
            value = report[key]
            if not isinstance(value, dict):
                raise PipelineReportError("REPORT_INVALID", f"report.{key} must be an object")
            out[key] = value
    if "dst" in report:
        dst = report["dst"]
        if not isinstance(dst, str) or not _SLUG_RE.match(dst):
            raise PipelineReportError("REPORT_INVALID", "report.dst must be a file name (no paths)")
        out["dst"] = dst
    if "recorded_at" in report:
        # 呼叫端可帶（讀取端再淨化時須放行）；record_report 一律以伺服器時間覆寫。
        value = report["recorded_at"]
        if not isinstance(value, str) or not value:
            raise PipelineReportError("REPORT_INVALID", "report.recorded_at must be a non-empty string")
        out["recorded_at"] = value
    unknown = sorted(set(report) - _ALLOWED_KEYS)
    if unknown:
        raise PipelineReportError("REPORT_INVALID", f"unknown report keys: {unknown}")
    try:
        size = len(json.dumps(out, ensure_ascii=False).encode("utf-8"))
    except (TypeError, ValueError):
        raise PipelineReportError("REPORT_INVALID", "report is not JSON-serializable") from None
    if size > _MAX_REPORT_BYTES:
        raise PipelineReportError("REPORT_TOO_LARGE", f"report exceeds {_MAX_REPORT_BYTES} bytes")
    return out


def record_report(project_id: Any, report: dict[str, Any]) -> Path:
    """淨化＋原子落盤最近一次報告（含伺服器端 recorded_at）；回傳落盤路徑（內部用）。"""
    clean = _sanitize(report)
    clean["recorded_at"] = datetime.now(timezone.utc).isoformat(timespec="seconds")
    directory = _project_dir(project_id)
    directory.mkdir(parents=True, exist_ok=True)
    target = directory / "latest.json"
    tmp = target.with_suffix(".json.tmp")
    with open(tmp, "w", encoding="utf-8", newline="\n") as fh:
        json.dump(clean, fh, ensure_ascii=False, indent=2)
    os.replace(tmp, target)
    return target


def latest_report(project_id: Any) -> dict[str, Any] | None:
    """讀取最近報告；無報告回 None。檔案損毀一律拋 stable code（不偽裝成無報告）。"""
    target = _project_dir(project_id) / "latest.json"
    try:
        raw = target.read_text(encoding="utf-8")
    except FileNotFoundError:
        return None
    except OSError as exc:
        raise PipelineReportError("REPORT_UNREADABLE", "report file cannot be read") from exc
    try:
        data = json.loads(raw)
    except ValueError:
        raise PipelineReportError("REPORT_CORRUPT", "report file is not valid JSON") from None
    if not isinstance(data, dict):
        raise PipelineReportError("REPORT_CORRUPT", "report file is not an object")
    # 讀取端再淨化一次（防御落盤後被外部篡改）。
    clean = _sanitize(data)
    recorded = data.get("recorded_at")
    if isinstance(recorded, str) and recorded:
        clean["recorded_at"] = recorded
    return clean