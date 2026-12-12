"""本地影片「同步完成」結果的持久化存放。

部分本地影片引擎在提交請求時就直接回傳成品（沒有可輪詢的任務）。提交完成後 GPU 租約即釋放，
之後的 poll/fetch 若再去問上游會得到 404，成品因而遺失。這裡把終態結果（成功含素材 URI、
失敗/取消含錯誤）以原子 JSON 寫入磁碟，使 poll 能在重啟後仍交付同一份結果。
"""
from __future__ import annotations

import hashlib
import json
import logging
import os
import time
import uuid
from pathlib import Path
from typing import Any

from app.services.provider_adapters import ProviderAsset, ProviderResult

# 終態結果保留時間：超過後於下次寫入時清理，避免無限累積。
RETENTION_SEC = 7 * 24 * 3600


def default_root() -> Path:
    """預設存放目錄，與 GPU Lease 狀態檔同屬 backend/static。"""
    return Path(__file__).resolve().parents[2] / "static" / ".local_video_results"


def _path(root: Path, task_id: str) -> Path:
    digest = hashlib.sha256(task_id.encode("utf-8")).hexdigest()[:48]
    return root / f"{digest}.json"


def save_terminal_result(task_id: str, result: ProviderResult, *, root: Path | None = None) -> None:
    """原子寫入終態結果；寫入失敗會直接拋出，由呼叫端決定如何處理。"""
    if result.status not in {"succeeded", "failed", "cancelled"}:
        raise ValueError("only terminal provider results can be persisted")
    base = root or default_root()
    base.mkdir(parents=True, exist_ok=True)
    payload: dict[str, Any] = {
        "task_id": task_id,
        "saved_at": time.time(),
        "status": result.status,
        "provider_task_id": result.provider_task_id,
        "assets": [
            {"uri": a.uri, "media_type": a.media_type, "role": a.role, "metadata": dict(a.metadata)}
            for a in result.assets
        ],
        "usage": dict(result.usage),
        "error_code": result.error_code,
        "error_message": result.error_message,
        "metadata": dict(result.metadata),
    }
    target = _path(base, task_id)
    tmp = target.with_suffix(f".{uuid.uuid4().hex}.tmp")
    tmp.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")
    os.replace(tmp, target)
    _prune(base)


def load_terminal_result(task_id: str, *, root: Path | None = None) -> ProviderResult | None:
    """讀取已持久化的終態結果；不存在或損毀時回傳 None（交由上游輪詢決定）。"""
    target = _path(root or default_root(), task_id)
    try:
        data = json.loads(target.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    if not isinstance(data, dict) or data.get("task_id") != task_id:
        return None
    try:
        return ProviderResult(
            status=data["status"],
            provider_task_id=str(data.get("provider_task_id") or ""),
            assets=tuple(
                ProviderAsset(
                    uri=str(a["uri"]),
                    media_type=str(a["media_type"]),
                    role=str(a.get("role") or "primary"),
                    metadata=dict(a.get("metadata") or {}),
                )
                for a in data.get("assets") or []
            ),
            usage=dict(data.get("usage") or {}),
            error_code=str(data.get("error_code") or ""),
            error_message=str(data.get("error_message") or ""),
            metadata=dict(data.get("metadata") or {}),
        )
    except (KeyError, TypeError, ValueError):
        return None


def _prune(base: Path, pattern: str = "*.json") -> None:
    cutoff = time.time() - RETENTION_SEC
    for item in base.glob(pattern):
        try:
            if item.stat().st_mtime < cutoff:
                item.unlink(missing_ok=True)
        except OSError:
            continue


def _media_root() -> Path:
    from app.services.private_media import PRIVATE_ROOT
    return PRIVATE_ROOT / "video_delivery"


def _asset_path(key: str, uri: str) -> Path:
    return _media_root() / (hashlib.sha256(f"{key}:{uri}".encode()).hexdigest() + ".media")


async def stage_terminal(task_id, result, delivery, download, lease_id):
    """Snapshot engine-dependent URLs before another model can replace the engine."""
    import asyncio
    from dataclasses import replace

    key = uuid.uuid4().hex
    paths = []
    missing_frame = False
    try:
        for role in ("primary", "last_frame"):
            asset = next((a for a in delivery.assets if a.role == role), None)
            if role == "primary" and not (asset and asset.uri):
                raise RuntimeError("Local video has no primary asset")
            if not asset or not asset.uri.lower().startswith(("http://", "https://")):
                continue
            path = _asset_path(key, asset.uri)
            if path in paths:
                continue
            path.parent.mkdir(parents=True, exist_ok=True)
            paths.append(path)
            try:
                await download(asset.uri, path)
                if not path.stat().st_size:
                    raise RuntimeError("Empty local video asset")
            except Exception:
                if role == "primary":
                    raise
                path.unlink(missing_ok=True)
                missing_frame = True
                logging.getLogger(__name__).warning("Optional local video frame unavailable for %s", task_id)
        terminal = replace(result, metadata={
            **result.metadata, "_delivery_key": key if paths else "",
            "_delivery_lease": lease_id, "_missing_frame": missing_frame,
        })
        save_terminal_result(task_id, terminal)
    except BaseException:
        for path in paths:
            path.unlink(missing_ok=True)
        raise
    if paths:
        await asyncio.to_thread(_prune, _media_root(), "*.media")
    return terminal


async def transfer(gateway, result, uri: str, dest: Path):
    """Preserve the existing QC and ownership checks at the final destination."""
    import asyncio
    import shutil

    key = getattr(result, "delivery_key", None)
    if not key or not uri.lower().startswith(("http://", "https://")):
        return await gateway.download_result_media(uri, dest)

    def copy():
        dest.parent.mkdir(parents=True, exist_ok=True)
        tmp = dest.with_name(f"{dest.name}.{uuid.uuid4().hex}.part")
        try:
            shutil.copyfile(_asset_path(key, uri), tmp)
            os.replace(tmp, dest)
        finally:
            tmp.unlink(missing_ok=True)

    await asyncio.to_thread(copy)
