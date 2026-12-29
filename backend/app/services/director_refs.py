"""導演台參考圖位址解析：前端傳 /static/... 位址，後端轉成 tela 可讀的本機絕對路徑。

只接受 STATIC_ROOT 之內且實際存在的檔案；任何其他形式（外部網址、磁碟路徑、穿越、缺檔）一律拒絕。
"""
from __future__ import annotations

from pathlib import Path
from urllib.parse import unquote

from app.services.tela_serve_client import TelaRequestError

_PREFIX = "/static/"


def resolve_static_ref(ref: str, root: Path) -> str:
    raw = str(ref or "").strip()
    if not raw.startswith(_PREFIX) or "\\" in raw:
        raise TelaRequestError(f"參考圖位址不合法：{raw[:80]}")
    rel = unquote(unquote(raw[len(_PREFIX):]))
    if not rel or "\\" in rel or ":" in rel or ".." in Path(rel).parts or rel.startswith("/"):
        raise TelaRequestError(f"參考圖位址不合法：{raw[:80]}")
    base = root.resolve()
    target = (base / rel).resolve()
    try:
        target.relative_to(base)
    except ValueError as exc:
        raise TelaRequestError(f"參考圖位址不合法：{raw[:80]}") from exc
    if not target.is_file():
        raise TelaRequestError(f"參考圖不存在：{raw[:80]}")
    return str(target)
