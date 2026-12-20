"""專案路徑歸屬檢查（FP-HARDEN-PATHS，#W787）。

檔案路徑與媒體 URL 常來自可被使用者寫入的 Canvas 文件（production.shots.*.previs、assets.*.media_url、
video.media_path 等）。凡要由伺服器讀檔、算雜湊、探測或轉送外部供應商者，一律先經此模組確認：
檔案必須是「目前專案」目錄內的一般檔案。

行為與 g1/lockface 的 ``_project_image_path`` 等價，但不依賴派發層，可供 pipeline／MCP／QC 共用：
  * 只認 ``static/generated/p{id}/`` 與 ``private_media/p{id}/``（以及呼叫端明示、非文件來源的 trusted roots）；
  * 路徑片段不得為空、``.``、``..``，不得含反斜線、冒號、百分號、NUL，不得以空白或句點結尾；
  * 從根目錄逐層 ``lstat``，任何符號連結／junction／reparse point 一律拒絕；
  * 最終必須是一般檔案，且 ``resolve(strict=True)`` 與候選路徑一致（擋大小寫／短檔名別名）；
  * 所有拒絕情形皆擲出訊息完全相同的 ``ProjectPathError``，不透露檔案是否存在。
"""
from __future__ import annotations

import stat
from collections.abc import Iterable
from pathlib import Path
from urllib.parse import unquote, urlsplit

PROJECT_FILE_REQUIRED_MESSAGE = "An existing file in the current project is required"
_FORBIDDEN_PART_CHARS = "\\:%\x00"


class ProjectPathError(ValueError):
    """路徑不屬於目前專案、含不安全片段、被重導或不存在（訊息一律相同）。"""

    def __init__(self) -> None:
        super().__init__(PROJECT_FILE_REQUIRED_MESSAGE)


def _bad_part(part: str) -> bool:
    return (
        part in {"", ".", ".."}
        or any(c in part for c in _FORBIDDEN_PART_CHARS)
        or part.endswith((" ", "."))
    )


def _walk_regular_file(root: Path, parts: list[str]) -> Path:
    if not parts or any(_bad_part(p) for p in parts):
        raise ValueError("invalid project file path")
    candidate = root
    info = None
    for part in parts:
        candidate = candidate / part
        info = candidate.lstat()
        if stat.S_ISLNK(info.st_mode) or getattr(info, "st_file_attributes", 0) & getattr(
            stat, "FILE_ATTRIBUTE_REPARSE_POINT", 0x400
        ):
            raise ValueError("redirected project file path")
    if info is None or not stat.S_ISREG(info.st_mode) or candidate.resolve(strict=True) != candidate:
        raise ValueError("invalid project file")
    return candidate


def _roots(project_id: int, extra_roots: Iterable[Path | str]) -> list[tuple[Path, tuple[str, ...]]]:
    from app.services import private_media, storage

    project = f"p{int(project_id)}"
    roots: list[tuple[Path, tuple[str, ...]]] = [
        (Path(storage.STATIC_ROOT).resolve(), ("generated", project)),
        (Path(private_media.PRIVATE_ROOT).resolve(), (project,)),
    ]
    roots.extend((Path(r).resolve(), ()) for r in extra_roots)
    return roots


def resolve_project_file(
    project_id: int,
    value: str,
    *,
    is_url: bool = False,
    extra_roots: Iterable[Path | str] = (),
) -> Path:
    """回傳目前專案內的一般檔案路徑；否則擲出 :class:`ProjectPathError`。

    ``is_url=True``：``value`` 必須是本機 ``/static/generated/p{id}/…`` 路徑 URL（可帶 query／fragment）。
    ``is_url=False``：``value`` 必須是檔案系統絕對路徑，位於專案目錄或 ``extra_roots`` 之下。
    ``extra_roots`` 只能由伺服器設定提供（例如 previs 輸出目錄），不得來自文件內容。
    """
    from app.services import private_media

    try:
        text = str(value)
        project = f"p{int(project_id)}"
        if is_url:
            parsed = urlsplit(text)
            route = unquote(parsed.path)
            prefix = f"/static/generated/{project}/"
            if parsed.scheme or parsed.netloc or not route.startswith(prefix):
                raise ValueError("expected a local project URL")
            parts = route.removeprefix(prefix).split("/")
            if private_media.is_private_url(route):
                (root, _prefix) = _roots(project_id, ())[1]
                return _walk_regular_file(root, [project, *parts])
            (root, _prefix) = _roots(project_id, ())[0]
            return _walk_regular_file(root, ["generated", project, *parts])

        path = Path(text)
        for root, prefix_parts in _roots(project_id, extra_roots):
            try:
                rel = list(path.relative_to(root).parts)
            except ValueError:
                continue
            if tuple(rel[: len(prefix_parts)]) != prefix_parts or len(rel) <= len(prefix_parts):
                continue
            return _walk_regular_file(root, rel)
        raise ValueError("expected a local project artifact")
    except (OSError, RuntimeError, ValueError, TypeError):
        raise ProjectPathError() from None


def ensure_project_dir_not_redirected(project_id: int) -> None:
    """正式佈局下，``static/generated`` 與 ``static/generated/p{id}`` 不得是符號連結／junction。

    與 :func:`resolve_project_file` 同一規則（從 STATIC_ROOT 逐層 lstat）；供「從專案目錄起算」的寫入型工具
    （例如 production_compose_video）在動工前先確認專案根目錄本身沒有被重導。層不存在則放行（尚未建立）。
    """
    from app.services import storage

    candidate = Path(storage.STATIC_ROOT).resolve()
    try:
        for part in ("generated", f"p{int(project_id)}"):
            candidate = candidate / part
            try:
                info = candidate.lstat()
            except FileNotFoundError:
                return
            if stat.S_ISLNK(info.st_mode) or getattr(info, "st_file_attributes", 0) & getattr(
                stat, "FILE_ATTRIBUTE_REPARSE_POINT", 0x400
            ):
                raise ValueError("redirected project directory")
            if not stat.S_ISDIR(info.st_mode):
                raise ValueError("project directory is not a directory")
    except (OSError, RuntimeError, ValueError, TypeError):
        raise ProjectPathError() from None


def resolve_project_reference(
    project_id: int,
    value: str,
    *,
    extra_roots: Iterable[Path | str] = (),
) -> Path | None:
    """解析「會被下游當作參考圖／素材讀取」的 URL 或路徑字串。

    * 下游（``storage.local_path_from_url``）會映射到本機檔案者 → 必須屬於目前專案，回傳該檔案路徑；
    * 真正的外部 http(s) URL（下游不讀本機檔）→ 回傳 ``None``（由呼叫端決定是否接受；本模組不抓取）；
    * ``file://``、專案目錄外的路徑、相對路徑、其他 scheme、本機但越界／缺檔 → 擲出 :class:`ProjectPathError`。
    """
    from app.services import storage

    text = str(value or "").strip()
    try:
        lowered = text.lower()
        if lowered.startswith(("http://", "https://")):
            try:
                local = storage.local_path_from_url(text)
            except Exception:  # noqa: BLE001 - 無法判定即視為不可信
                raise ValueError("unresolvable reference") from None
            if local is None:
                return None
            return resolve_project_file(project_id, str(local), extra_roots=extra_roots)
        if text.startswith("/static/"):
            try:
                return resolve_project_file(project_id, text, is_url=True)
            except ProjectPathError:
                if not extra_roots:
                    raise
                # 伺服器明示信任的額外根（例如該任務擁有者的生成輸出目錄）：以下游同一個映射函式取得本機路徑後，
                # 仍須位於信任根之下並通過逐層 lstat 檢查。
                local = storage.local_path_from_url(text)
                if local is None:
                    raise
                return resolve_project_file(project_id, str(local), extra_roots=extra_roots)
        # 其餘（含 file://、磁碟機路徑、相對路徑）一律走檔案系統路徑模式：只有位於專案目錄內的絕對路徑可過。
        return resolve_project_file(project_id, text, extra_roots=extra_roots)
    except ProjectPathError:
        raise
    except (OSError, RuntimeError, ValueError, TypeError):
        raise ProjectPathError() from None
