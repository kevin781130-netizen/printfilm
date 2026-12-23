"""FP-INT-01：export_preview_board（圖片預覽 HTML 看板匯出）單元測試。

驗證範圍：
- collect_board_entries：assets（media_url）＋shots（previs/video）候選收集。
- build_preview_board：只嵌入真實存在的圖片檔；缺席/非圖片如實回報 missing_count；
  固定檔名 preview_board.html 覆寫（等冪）；不修改 doc。
- 穿越防護：media_url 帶上層參照時一律取純檔名、只解析進媒體根目錄。
- call_tool 整合：mutating → 無 write 權限 -32002；有權限回摘要且 tools/list 含本工具。
"""
from __future__ import annotations

from copy import deepcopy
from pathlib import Path
from typing import Any

import pytest

from app.printfilm_studio.mcp_server import (
    GENERATE_TOOLS,
    MCP_TOOLS,
    McpAuthContext,
    UniversalDirectorMcpServer,
)
from app.printfilm_studio.preview_board import (
    BOARD_FILENAME,
    build_preview_board,
    collect_board_entries,
)


def _sample_doc() -> dict[str, Any]:
    return {
        "version": 1,
        "production": {
            "assets": {
                "hero": {
                    "asset_id": "hero",
                    "kind": "character",
                    "name": "主角立繪",
                    "media_url": "hero.png",
                    "revision": 2,
                },
                "broken": {
                    "asset_id": "broken",
                    "kind": "scene",
                    "name": "缺席場景圖",
                    "media_url": "does_not_exist.png",
                },
            },
            "shots": {
                "S01": {
                    "shot_id": "S01",
                    "title": "開場",
                    "previs": {"sha256": "a" * 64, "artifact_path": "S01_previs.png"},
                    "video": {"media_url": "S01_final.mp4"},
                }
            },
        },
    }


class _InMemoryCanvas:
    def __init__(self, doc: dict[str, Any]) -> None:
        self.doc = deepcopy(doc)
        self.version = 1

    async def load(self) -> tuple[dict[str, Any], int]:
        return deepcopy(self.doc), self.version

    async def save(self, document: dict[str, Any]) -> int:
        self.doc = deepcopy(document)
        self.version += 1
        return self.version


def _make_server(tmp_path: Path, doc: dict[str, Any]):
    store = {101: _InMemoryCanvas(doc)}

    async def resolver(project_id: int):
        return store[project_id]

    return UniversalDirectorMcpServer(resolver, previs_output_dir=tmp_path), store[101]


async def _rpc(server, auth, req_id, method, params=None):
    payload: dict[str, Any] = {"jsonrpc": "2.0", "id": req_id, "method": method}
    if params is not None:
        payload["params"] = params
    return await server.handle_jsonrpc(auth, payload)


def test_collect_board_entries_from_assets_and_shots():
    entries = collect_board_entries(_sample_doc())
    by_label = {(e["label"], e["kind"]): e["media_file"] for e in entries}
    assert by_label[("hero", "asset/character")] == "hero.png"
    assert by_label[("broken", "asset/scene")] == "does_not_exist.png"
    assert by_label[("S01", "shot/previs")] == "S01_previs.png"
    assert by_label[("S01", "shot/video")] == "S01_final.mp4"


def test_collect_board_entries_ignores_empty_and_non_dict():
    assert collect_board_entries({}) == []
    assert collect_board_entries({"production": {}}) == []
    assert collect_board_entries({"production": {"assets": {"x": "not-a-dict"}, "shots": None}}) == []


def test_build_preview_board_embeds_real_images_and_reports_missing(tmp_path):
    (tmp_path / "hero.png").write_bytes(b"\x89PNG\r\n\x1a\nfake")
    (tmp_path / "S01_previs.png").write_bytes(b"\x89PNG\r\n\x1a\nfake")
    doc = _sample_doc()
    doc_before = deepcopy(doc)

    out, summary = build_preview_board(doc, project_id=101, media_root=tmp_path)

    assert out == tmp_path / BOARD_FILENAME
    assert out.is_file()
    assert summary["image_count"] == 2
    assert summary["missing_count"] == 2  # 缺席 png ＋ mp4 非圖片，如實回報
    assert summary["path"] == str(out)
    assert doc == doc_before  # 不改動 doc

    page = out.read_text(encoding="utf-8")
    assert "hero.png" in page and "S01_previs.png" in page
    assert "主角立繪" in page and "開場" in page
    assert (tmp_path / "hero.png").resolve().as_uri() in page
    assert "does_not_exist.png" not in page  # 缺席項不偽造 <img>
    assert "project_id: 101" in page


def test_build_preview_board_traversal_names_confined_to_media_root(tmp_path):
    evil_dir = tmp_path.parent / f"preview_board_evil_{id(tmp_path)}"
    evil_dir.mkdir(parents=True, exist_ok=True)
    (evil_dir / "secret.png").write_bytes(b"\x89PNG\r\n\x1a\nsecret")
    doc = {
        "production": {
            "assets": {"x": {"asset_id": "x", "kind": "character", "name": "n", "media_url": f"{evil_dir.name}/secret.png"}}
        }
    }
    try:
        out, summary = build_preview_board(doc, project_id=101, media_root=tmp_path)
        page = out.read_text(encoding="utf-8")
        # Path(...).name 只取 secret.png → 解析進 tmp_path（不存在）→ missing，絕不外連
        assert summary["missing_count"] == 1 and summary["image_count"] == 0
        assert "secret.png" not in page
        assert (evil_dir / "secret.png").read_bytes() == b"\x89PNG\r\n\x1a\nsecret"  # 原檔未被讀寫進看板
    finally:
        (evil_dir / "secret.png").unlink(missing_ok=True)
        evil_dir.rmdir()


def test_build_preview_board_is_idempotent_overwrite(tmp_path):
    (tmp_path / "hero.png").write_bytes(b"\x89PNG\r\n\x1a\nfake")
    (tmp_path / "S01_previs.png").write_bytes(b"\x89PNG\r\n\x1a\nfake")
    _, first = build_preview_board(_sample_doc(), project_id=101, media_root=tmp_path)
    _, second = build_preview_board(_sample_doc(), project_id=101, media_root=tmp_path)
    assert first["path"] == second["path"]
    page = (tmp_path / BOARD_FILENAME).read_text(encoding="utf-8")
    assert page.count("<figure>") == 2  # hero + S01 previs，缺席/非圖片不嵌入
    assert second["image_count"] == first["image_count"] == 2  # 覆寫不累積


async def test_export_preview_board_tool_requires_write_then_returns_summary(tmp_path):
    server, canvas = _make_server(tmp_path, _sample_doc())
    (tmp_path / "hero.png").write_bytes(b"\x89PNG\r\n\x1a\nfake")

    listed = await _rpc(server, McpAuthContext(principal_id="p", allowed_project_ids=frozenset({101})), 1, "tools/list")
    names = {t["name"] for t in listed["result"]["tools"]}
    assert "export_preview_board" in names
    assert len(names) == len(MCP_TOOLS) == 44  # 40 + G2 production_compose_video + G3 production_request_first_frame_approval + S2 preprod_plan + preprod_commit
    assert "export_preview_board" not in GENERATE_TOOLS

    read_auth = McpAuthContext(principal_id="p", allowed_project_ids=frozenset({101}), allow_write=False)
    denied = await _rpc(server, read_auth, 2, "tools/call", {"name": "export_preview_board", "arguments": {"project_id": 101}})
    # 本伺服器慣例：McpPermissionError（含 MCP_WRITE_FORBIDDEN）一律映射 -32003。
    assert denied["error"]["code"] == -32003
    assert denied["error"]["data"]["code"] == "MCP_WRITE_FORBIDDEN"

    write_auth = McpAuthContext(principal_id="p", allowed_project_ids=frozenset({101}), allow_write=True)
    ok = await _rpc(server, write_auth, 3, "tools/call", {"name": "export_preview_board", "arguments": {"project_id": 101}})
    result = ok["result"]
    summary = result.get("structuredContent") or result
    assert summary["image_count"] == 1
    assert Path(summary["path"]) == tmp_path / BOARD_FILENAME
    assert (tmp_path / BOARD_FILENAME).is_file()
    # 不經 canvas.save → 版本不變（不改 doc）
    assert canvas.version == 1
