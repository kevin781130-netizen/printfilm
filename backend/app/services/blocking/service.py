"""白模預演任務服務：專案隔離的輸出根目錄＋最新任務記錄（純 stdlib，runner 可注入以便測試）。

目錄結構：``<root>/<project_id>/<job_id>/``（job_id 由伺服器產生，絕不取自使用者輸入）；
``<root>/<project_id>/latest.json`` 記錄最新成功任務。runner 一律收到 ``allowed_root=<root>/<project_id>``。
"""
from __future__ import annotations

import json
import os
import re
import shutil
import tempfile
import time
import uuid
from pathlib import Path
from typing import Any, Callable

from .runner import BlockingRenderError, run_blocking_preview, VIDEO_NAME
from .schema import validate_spec

_JOB_RE = re.compile(r"^[0-9a-f]{32}\Z")
_PROJECT_RE = re.compile(r"^[0-9]{1,18}\Z")
_MAX_LATEST_BYTES = 256 * 1024

Runner = Callable[..., dict[str, Any]]


class BlockingServiceError(ValueError):
    def __init__(self, code: str, message: str) -> None:
        super().__init__(f"{code}: {message}")
        self.code = code


class BlockingJobService:
    def __init__(self, root: str | Path, runner: Runner = run_blocking_preview) -> None:
        self._root = Path(root)
        self._runner = runner

    def project_root(self, project_id: Any) -> Path:
        pid = str(project_id) if type(project_id) is int and project_id > 0 else None
        if pid is None or not _PROJECT_RE.match(pid):
            raise BlockingServiceError("PROJECT_ID_INVALID", "project id must be a positive int")
        return self._root / pid

    def create_preview(self, project_id: Any, spec: Any, *, timeout: float = 600) -> dict[str, Any]:
        validated = validate_spec(spec)  # 無效契約在建任何目錄前就拒絕（BlockingSpecError）
        proj = self.project_root(project_id)
        job_id = uuid.uuid4().hex
        out_dir = proj / job_id
        try:
            result = self._runner(validated, out_dir, allowed_root=proj, timeout=timeout)
        except BaseException:
            self._discard(proj, out_dir)  # 失敗不留半成品
            raise
        meta = {
            "job_id": job_id,
            "created_at": int(time.time()),
            "frame_count": int(result["frame_count"]),
            "duration_sec": float(result["duration_sec"]),
            "spec": validated,
        }
        self._write_latest(proj, meta)
        return meta

    def latest(self, project_id: Any) -> dict[str, Any] | None:
        proj = self.project_root(project_id)
        path = proj / "latest.json"
        if not path.is_file():
            return None
        try:
            if path.stat().st_size > _MAX_LATEST_BYTES:
                raise ValueError("too large")
            meta = json.loads(path.read_text(encoding="utf-8"))
            job_id = meta["job_id"]
            if not isinstance(job_id, str) or not _JOB_RE.match(job_id):
                raise ValueError("job id")
            validate_spec(meta["spec"])
        except (OSError, ValueError, KeyError, TypeError) as exc:
            raise BlockingServiceError("LATEST_CORRUPT", "latest.json is unreadable") from exc
        if not (proj / job_id / VIDEO_NAME).is_file():
            return None
        return meta

    def video_path(self, project_id: Any) -> Path | None:
        meta = self.latest(project_id)
        if meta is None:
            return None
        proj = self.project_root(project_id)
        path = (proj / meta["job_id"] / VIDEO_NAME).resolve()
        try:
            path.relative_to(proj.resolve())
        except ValueError:
            raise BlockingServiceError("LATEST_CORRUPT", "video path escapes project root") from None
        return path

    @staticmethod
    def _discard(proj: Path, out_dir: Path) -> None:
        try:
            out_dir.resolve().relative_to(proj.resolve())
            if out_dir.resolve() != proj.resolve() and out_dir.is_dir():
                shutil.rmtree(out_dir, ignore_errors=True)
        except (OSError, ValueError):
            pass

    @staticmethod
    def _write_latest(proj: Path, meta: dict[str, Any]) -> None:
        proj.mkdir(parents=True, exist_ok=True)
        fd, tmp = tempfile.mkstemp(dir=proj, suffix=".tmp")
        try:
            with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as fh:
                json.dump(meta, fh, ensure_ascii=False)
            os.replace(tmp, proj / "latest.json")
        except BaseException:
            Path(tmp).unlink(missing_ok=True)
            raise


__all__ = ["BlockingJobService", "BlockingServiceError", "BlockingRenderError"]
