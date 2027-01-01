"""W4610 M2 摳圖接線：matting（RMBG-2.0）。

權重现状（W4610 盤點）：RMBG-2.0/model.safetensors 在 E:\\模型\\MinimaxH3-v260820 備份内、SHA256 吻合（W4587），
尚未复制進 D:\\AI 統一工具總部；rembg/onnxruntime 运行时未安装（三个 python 環境皆無）。
本模块只做接線与閘門：模型路徑解析（显式路徑 → models_root → 備份路徑，fail-closed）、
runner 注入契約（onnx 推論由呼叫端实现）、原子落檔与輸出驗證。Runtime 未就緒時抛 RUNTIME_MISSING，不擅自安装。
"""
from __future__ import annotations

import os
from pathlib import Path
from typing import Any, Callable

# W4587 盤點確認之備份位置（SHA256 吻合）；可被显式 path 或 models_root 覆盖。
# 注意：目錄名是磁盘上的简体原文，不可改寫為繁體（路徑解析用）。
RMBG_BACKUP_PATH = (
    Path("E:/模型/MinimaxH3-v260820（大幅优化生成质量，优化功能和使用体验，支持高清放大）")
    / "Qwen-Image-2.1-Pose/Qwen-Image-2.1/ComfyUI/models/RMBG/RMBG-2.0/model.safetensors"
)

Runner = Callable[[Path, Path, Path], None]  # (model_path, src_image, dst_part) -> 寫出 RGBA


class MattingError(ValueError):
    def __init__(self, code: str, message: str) -> None:
        super().__init__(f"{code}: {message}")
        self.code = code


def resolve_rmbg_model(
    *,
    explicit_path: str | Path | None = None,
    models_root: str | Path | None = None,
) -> dict[str, Any]:
    """解析 RMBG-2.0 權重路徑。顺序：显式路徑 → models_root/RMBG/RMBG-2.0 → W4587 備份路徑。

    全部不存在时抛 RMBG_MODEL_MISSING（含 searched 清单），不自行下載。
    """
    candidates: list[tuple[str, Path]] = []
    if explicit_path is not None:
        candidates.append(("explicit", Path(explicit_path)))
    if models_root is not None:
        candidates.append(("models_root", Path(models_root) / "RMBG" / "RMBG-2.0" / "model.safetensors"))
    candidates.append(("w4587_backup", RMBG_BACKUP_PATH))
    searched: list[str] = []
    for source, p in candidates:
        searched.append(f"{source}:{p}")
        if p.is_file() and p.stat().st_size > 0:
            return {"path": p, "source": source, "bytes": p.stat().st_size}
    raise MattingError("RMBG_MODEL_MISSING", "searched: " + " | ".join(searched))


def matting(
    src: str | Path,
    dst: str | Path,
    *,
    runner: Runner | None = None,
    explicit_path: str | Path | None = None,
    models_root: str | Path | None = None,
) -> dict[str, Any]:
    """摳圖 ``src`` → RGBA ``dst``。runner 未注入时抛 RUNTIME_MISSING（rembg/onnxruntime 未安装）。"""
    if runner is None or not callable(runner):
        raise MattingError("RUNTIME_MISSING", "rembg/onnxruntime runner not wired; install runtime or pass runner=")
    src_p, dst_p = Path(src), Path(dst)
    if not src_p.is_file() or src_p.stat().st_size <= 0:
        raise MattingError("SOURCE_MISSING", f"{src_p.name} is not a non-empty file")
    if dst_p.resolve() == src_p.resolve():
        raise MattingError("DST_IS_SOURCE", "dst must differ from src")
    if dst_p.exists():
        raise MattingError("DST_EXISTS", f"{dst_p.name} already exists; refusing to overwrite")
    if not dst_p.parent.is_dir():
        raise MattingError("DST_DIR_MISSING", dst_p.parent.name)
    model = resolve_rmbg_model(explicit_path=explicit_path, models_root=models_root)

    part = dst_p.with_name(dst_p.name + ".part")
    if part.exists():
        part.unlink()
    try:
        runner(model["path"], src_p, part)
    except Exception as exc:
        _discard(part)
        if isinstance(exc, MattingError):
            raise
        raise MattingError("RUNNER_FAILED", f"{type(exc).__name__}: {str(exc)[:120]}") from exc
    if not part.is_file() or part.stat().st_size <= 0:
        _discard(part)
        raise MattingError("EMPTY_OUTPUT", "runner produced no output")
    _assert_rgba(part)
    size = part.stat().st_size
    os.replace(part, dst_p)
    return {"dst": dst_p.name, "model_source": model["source"], "model_slot": "rmbg-2.0", "bytes": size}


def _assert_rgba(path: Path) -> None:
    """輸出须為可解碼且帶 alpha 的影像（4 通道）。cv2 不可用時仅做档級檢查。"""
    try:
        import cv2
        import numpy as np  # noqa: F401
    except ImportError:
        return
    img = cv2.imdecode(np.fromfile(str(path), dtype=np.uint8), cv2.IMREAD_UNCHANGED)
    if img is None:
        raise MattingError("OUTPUT_UNDECODABLE", f"{path.name} is not a decodable image")
    if img.ndim != 3 or img.shape[2] != 4:
        raise MattingError("OUTPUT_NOT_RGBA", f"expected 4 channels, got shape {img.shape}")


def _discard(path: Path) -> None:
    try:
        path.unlink()
    except OSError:
        pass
