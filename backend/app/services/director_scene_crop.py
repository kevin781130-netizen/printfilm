"""W4225 T7：近景／特寫自動裁切場景局部背景（根治掉白底）。

當某鏡鏡別為近景或特寫且有場景定稿圖時，從主景中心偏上區域（線性尺寸 55%、
區域中心距頂 45%＝距底 55%）等比裁切並放大回原解析度，模擬近景長焦壓縮背景構圖；
原子寫入 p{pid}/scenes/closeup_{hash}.png。
fail-safe：檔不存在、讀不懂或寫入失敗一律回 None，呼叫端退回原場景圖，絕不阻斷出片。
"""
from __future__ import annotations

import hashlib
import os
import re
import tempfile
from pathlib import Path

# 近景族鏡別（前端中文鏡位詞＋後端列舉別名）；中景／全景／遠景等不屬於此族。
CLOSEUP_SIZES = frozenset({
    "特寫", "特写", "近景", "大特寫", "大特写", "中近景",
    "close_up", "closeup", "cu",
    "extreme_close_up", "extreme_closeup", "extreme_close", "ecu",
    "medium_close_up", "medium_closeup", "mcu",
})

_SCENE_FILE_RE = re.compile(r"^scene\d+_(main|reverse)\.png$", re.IGNORECASE)
_PROJECT_DIR_RE = re.compile(r"^p\d+$")

CROP_SCALE = 0.55       # 裁切區為原解析度線性尺寸的 55%（維持長寬比）
CROP_CENTER_Y = 0.45    # 區域中心偏上：距頂 45%（＝距底 55%）


def is_closeup_size(value: object) -> bool:
    """shot_size 是否屬近景族（近景／特寫／大特寫及其中英文別名）。"""
    normalized = str(value or "").strip().lower().replace("-", "_")
    return normalized in CLOSEUP_SIZES


def is_scene_file(path: object) -> bool:
    """解析後的路徑是否為場景定稿圖：p{pid}/scene{n}_{main|reverse}.png。"""
    p = Path(str(path))
    return bool(_SCENE_FILE_RE.match(p.name)) and bool(_PROJECT_DIR_RE.match(p.parent.name))


def closeup_dest_for(scene_path: Path) -> Path | None:
    """近景局部背景產出路徑：p{pid}/scenes/closeup_{hash}.png。

    hash 含來源檔 mtime 與 size：場景換檔時自動換新檔，不復用舊裁切。
    W4229：stat() 或任何 OSError／PermissionError 均捕獲並回 None——呼叫端退回原圖，絕不中斷出片。
    """
    scene_path = Path(scene_path)
    try:
        stat = scene_path.stat()
        digest = hashlib.sha256(f"{scene_path.resolve()}|{stat.st_mtime_ns}|{stat.st_size}".encode("utf-8")).hexdigest()[:12]
        return scene_path.parent / "scenes" / f"closeup_{digest}.png"
    except OSError:
        return None


def crop_closeup_scene_bg(scene_path: Path, dest_path: Path, *, root: Path | None = None) -> Path | None:
    """從主景中心偏上區域等比裁切並放大回原解析度，原子寫入 dest_path。

    成功回 Path；任何失敗（檔不存在、讀不懂、零位元組輸出、寫入失敗）一律回 None——
    呼叫端退回原場景圖，絕不阻斷出片。dest_path 已存在且非空時直接復用（同場景不重裁）。
    W4229：給定 root 時，寫入前驗證 dest_path.resolve() 含於 root.resolve()（防 symlink 或越出
    STATIC_ROOT）；不合法直接安全退回（None），絕不寫到外面。
    """
    scene_path = Path(scene_path)
    dest_path = Path(dest_path)
    try:
        if root is not None and not dest_path.resolve().is_relative_to(Path(root).resolve()):
            return None
        if dest_path.is_file() and dest_path.stat().st_size > 0:
            return dest_path
        from PIL import Image
        with Image.open(scene_path) as im:
            im.load()
            w, h = im.size
            if w < 2 or h < 2:
                return None
            cw = max(2, round(w * CROP_SCALE))
            ch = max(2, round(h * CROP_SCALE))
            cx, cy = w / 2, h * CROP_CENTER_Y
            left = int(min(max(0, cx - cw / 2), w - cw))
            top = int(min(max(0, cy - ch / 2), h - ch))
            region = im.crop((left, top, left + cw, top + ch))
            enlarged = region.resize((w, h), Image.LANCZOS)
            dest_path.parent.mkdir(parents=True, exist_ok=True)
            fd, tmp_name = tempfile.mkstemp(dir=dest_path.parent, suffix=".part.png")
            os.close(fd)
            tmp = Path(tmp_name)
            try:
                enlarged.save(tmp, format="PNG")
                if not tmp.is_file() or tmp.stat().st_size == 0:
                    raise OSError("empty crop output")
                os.replace(tmp, dest_path)
            finally:
                tmp.unlink(missing_ok=True)
        return dest_path
    except Exception:  # 絕對 fail-safe：絕不阻斷出片
        return None