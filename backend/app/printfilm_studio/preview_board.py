"""Preview board export：把專案內可預覽的圖片素材匯出成單一 HTML 看板。

FP-INT-01：供 DS Bot Canvas 視窗審核（資產／分鏡 previs 圖片一覽）。
設計原則：
- 只讀取專案 doc 與媒體根目錄內「真實存在」的圖片檔；不做任何生成、不改動 doc。
- 輸出固定檔名 preview_board.html（重複匯出覆寫，等冪）。
- 所有輸出文字經 html.escape；圖檔以 Path.as_uri() 產生 file:// 連結。
- 媒體檔名一律取 Path(...).name（純檔名），杜絕路徑穿越；只接受圖片副檔名。
"""
from __future__ import annotations

import html
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

BOARD_FILENAME = "preview_board.html"
_IMAGE_SUFFIXES = {".png", ".jpg", ".jpeg", ".webp", ".gif"}


def collect_board_entries(document: dict[str, Any]) -> list[dict[str, str]]:
    """從 doc 收集（label, title, kind, media_file）候選；media_file 為純檔名。"""
    production = document.get("production") if isinstance(document, dict) else None
    entries: list[dict[str, str]] = []
    if not isinstance(production, dict):
        return entries
    for record in (production.get("assets") or {}).values():
        if not isinstance(record, dict):
            continue
        url = str(record.get("media_url") or "").strip()
        if not url:
            continue
        entries.append(
            {
                "label": str(record.get("asset_id") or ""),
                "title": str(record.get("name") or ""),
                "kind": f"asset/{record.get('kind') or 'unknown'}",
                "media_file": Path(url).name,
            }
        )
    for record in (production.get("shots") or {}).values():
        if not isinstance(record, dict):
            continue
        for key, tag in (("previs", "shot/previs"), ("video", "shot/video")):
            block = record.get(key)
            if not isinstance(block, dict):
                continue
            for field in ("artifact_path", "artifact", "media_url", "media_file", "output_path"):
                value = str(block.get(field) or "").strip()
                if value:
                    entries.append(
                        {
                            "label": str(record.get("shot_id") or ""),
                            "title": str(record.get("title") or ""),
                            "kind": tag,
                            "media_file": Path(value).name,
                        }
                    )
                    break
    return entries


def build_preview_board(
    document: dict[str, Any],
    *,
    project_id: int,
    media_root: Path,
) -> tuple[Path, dict[str, Any]]:
    """組出 HTML 看板並寫入 media_root/preview_board.html；回傳（路徑, 摘要）。

    摘要含 image_count（已嵌入的真實圖片數）、missing_count（缺席或非圖片的引用數）；
    缺席項一律如實回報，不偽造預覽。
    """
    root = Path(media_root).resolve()
    seen: set[str] = set()
    images: list[dict[str, str]] = []
    missing: list[dict[str, str]] = []
    for entry in collect_board_entries(document):
        name = entry["media_file"]
        if not name or name in seen:
            continue
        seen.add(name)
        path = root / name
        if path.suffix.lower() not in _IMAGE_SUFFIXES or not path.is_file():
            missing.append(entry)
            continue
        images.append({**entry, "src": path.as_uri()})

    generated_at = datetime.now(timezone.utc).isoformat(timespec="seconds")
    rows: list[str] = []
    for img in images:
        alt = html.escape(img["title"] or img["label"])
        rows.append(
            "<figure>"
            f'<img src="{html.escape(img["src"], quote=True)}" alt="{alt}">'
            f"<figcaption><b>{html.escape(img['label'])}</b>"
            f" · {html.escape(img['kind'])}"
            + (f" · {html.escape(img['title'])}" if img["title"] else "")
            + "</figcaption></figure>"
        )
    board_body = "\n".join(rows) or "<p class='empty'>本專案目前沒有可預覽的圖片媒體。</p>"
    pid = int(project_id)
    page = (
        "<!doctype html>\n"
        '<html lang="zh-Hant">\n'
        "<head>\n"
        '<meta charset="utf-8">\n'
        f"<title>FILMPRINT Preview Board · project {pid}</title>\n"
        "<style>\n"
        "body{font-family:system-ui,-apple-system,'Microsoft JhengHei',sans-serif;margin:24px;background:#111;color:#eee;}\n"
        "h1{font-size:20px;margin:0 0 4px;} .meta{color:#9ab;font-size:13px;margin-bottom:20px;}\n"
        ".grid{display:grid;grid-template-columns:repeat(auto-fill,minmax(260px,1fr));gap:16px;}\n"
        "figure{margin:0;background:#1c1c1f;border:1px solid #333;border-radius:10px;padding:10px;}\n"
        "img{width:100%;height:200px;object-fit:contain;background:#000;border-radius:6px;}\n"
        "figcaption{font-size:12px;color:#bcd;margin-top:8px;word-break:break-all;}\n"
        ".empty{color:#889;}\n"
        "</style>\n"
        "</head>\n"
        "<body>\n"
        "<h1>FILMPRINT Preview Board</h1>\n"
        f'<p class="meta">project_id: {pid} · generated_at: {generated_at} · '
        f"images: {len(images)} · missing/non-image: {len(missing)}</p>\n"
        '<section class="grid">\n'
        f"{board_body}\n"
        "</section>\n"
        "</body>\n"
        "</html>\n"
    )
    out = root / BOARD_FILENAME
    out.write_text(page, encoding="utf-8")
    summary = {
        "project_id": pid,
        "board": BOARD_FILENAME,
        "path": str(out),
        "image_count": len(images),
        "missing_count": len(missing),
        "generated_at": generated_at,
    }
    return out, summary
