"""FP-HARDEN-PATHS（#W787）：專案路徑歸屬強化回歸測試（涵蓋路徑變體、junction/symlink、Dispatch/Pipeline/MCP/QC 入口）。"""
from __future__ import annotations

import asyncio
import hashlib
import os
import subprocess
import sys
from pathlib import Path

import pytest

from app.printfilm_studio.mcp_server import McpAuthContext, UniversalDirectorMcpServer
from app.printfilm_studio.production_dispatch import (
    ProductionDispatchError,
    _verified_previs_file,
    resolve_character_references,
)
from app.printfilm_studio.production_pipeline import (
    ProductionPipelineError,
    confirm_asset,
    create_storyboard_shot,
    prepare_video_generation,
    record_video_output,
    render_previs_3d,
    upsert_asset,
)
from app.services import storage

PNG_1X1 = bytes.fromhex(
    "89504e470d0a1a0a0000000d49484452000000010000000108020000009077"
    "53de0000000c4944415408d763f8ffff3f03000000070482f13e00000000454e44ae426082"
)


@pytest.fixture()
def isolated_static(tmp_path, monkeypatch):
    """將 storage.STATIC_ROOT 導向臨時目錄並建立 p1、p2、p10 測試檔案。"""
    static_root = tmp_path / "static"
    for name in ("p1", "p2", "p10"):
        d = static_root / "generated" / name
        d.mkdir(parents=True, exist_ok=True)
        (d / "sample.png").write_bytes(PNG_1X1)
    monkeypatch.setattr(storage, "STATIC_ROOT", static_root)
    monkeypatch.setattr(storage, "GENERATED_ROOT", static_root / "generated")
    return static_root


def _sha(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


# ------------------------------------------------------------------ 1. 獨立模組 project_paths 變體測試


@pytest.mark.parametrize(
    "bad_url",
    [
        "/static/generated/p2/sample.png",
        "/static/generated/p1/../p2/sample.png",
        "/static/generated/p1/%2e%2e/p2/sample.png",
        "/static/generated/p1/%252e%252e/p2/sample.png",
        "/static/generated/p1/..%5cp2%5csample.png",
        "/static/generated/p1/sub\\sample.png",
        "C:/Windows/win.ini",
        "file:///C:/Windows/win.ini",
        "/static/generated/P2/sample.png",
        "/static/generated/P1/sample.png",
        "/static/generated/p10/sample.png",
        "/static/generated/p1/sample.png%00.jpg",
        "/static/generated/p1/sample.png\x00.jpg",
        "//evil.local/share/sample.png",
    ],
)
def test_project_paths_rejects_url_variants_uniformly(isolated_static, bad_url):
    from app.printfilm_studio.project_paths import ProjectPathError, resolve_project_file

    with pytest.raises(ProjectPathError) as exc_bad:
        resolve_project_file(1, bad_url, is_url=True)
    with pytest.raises(ProjectPathError) as exc_missing:
        resolve_project_file(1, "/static/generated/p1/does_not_exist.png", is_url=True)
    assert str(exc_bad.value) == str(exc_missing.value)


@pytest.mark.parametrize("kind", ["other_project", "prefix_similar", "dotdot", "backslash", "file_uri", "null_byte", "encoded", "outside_root", "wrong_case"])
def test_project_paths_rejects_filesystem_variants_uniformly(isolated_static, tmp_path, kind):
    from app.printfilm_studio.project_paths import ProjectPathError, resolve_project_file

    outside = tmp_path / "outside.png"
    outside.write_bytes(PNG_1X1)
    p1_dir = isolated_static / "generated" / "p1"
    p2_file = isolated_static / "generated" / "p2" / "sample.png"
    p10_file = isolated_static / "generated" / "p10" / "sample.png"

    variants = {
        "other_project": str(p2_file),
        "prefix_similar": str(p10_file),
        "dotdot": str(p1_dir / ".." / "p2" / "sample.png"),
        "backslash": str(p1_dir) + "/..\\p2\\sample.png",
        "file_uri": p2_file.as_uri(),
        "null_byte": str(p1_dir / "sample.png") + "\x00.png",
        "encoded": str(p1_dir) + "/%2e%2e/p2/sample.png",
        "outside_root": str(outside),
        "wrong_case": str(isolated_static / "generated" / "P1" / "sample.png"),
    }
    with pytest.raises(ProjectPathError) as exc_bad:
        resolve_project_file(1, variants[kind], is_url=False)
    with pytest.raises(ProjectPathError) as exc_missing:
        resolve_project_file(1, str(p1_dir / "nonexistent.png"), is_url=False)
    assert str(exc_bad.value) == str(exc_missing.value)


def test_project_paths_accepts_valid_current_project_file(isolated_static):
    from app.printfilm_studio.project_paths import resolve_project_file

    expected = (isolated_static / "generated" / "p1" / "sample.png").resolve()
    assert resolve_project_file(1, str(expected), is_url=False) == expected
    assert resolve_project_file(1, "/static/generated/p1/sample.png", is_url=True) == expected


def test_project_paths_rejects_junction_and_symlink(isolated_static):
    from app.printfilm_studio.project_paths import ProjectPathError, resolve_project_file

    link_dir = isolated_static / "generated" / "p1" / "linked_p2"
    target_dir = isolated_static / "generated" / "p2"
    created = False
    try:
        if sys.platform == "win32":
            proc = subprocess.run(
                ["cmd", "/c", "mklink", "/J", str(link_dir), str(target_dir)],
                capture_output=True, text=True, check=False,
            )
            created = proc.returncode == 0
        else:
            os.symlink(target_dir, link_dir, target_is_directory=True)
            created = True
        if not created:
            pytest.skip("unable to create junction/symlink in current environment")

        with pytest.raises(ProjectPathError):
            resolve_project_file(1, str(link_dir / "sample.png"), is_url=False)
        with pytest.raises(ProjectPathError):
            resolve_project_file(1, "/static/generated/p1/linked_p2/sample.png", is_url=True)
    finally:
        if link_dir.exists() or link_dir.is_symlink():
            if sys.platform == "win32":
                subprocess.run(["cmd", "/c", "rmdir", str(link_dir)], capture_output=True, check=False)
            else:
                link_dir.unlink(missing_ok=True)


# ------------------------------------------------------------------ 2. K01 Dispatch 入口回歸（未修必 RED）


def test_verified_previs_file_rejects_cross_project_path(isolated_static):
    p2_file = isolated_static / "generated" / "p2" / "sample.png"
    shot = {
        "previs": {
            "artifact_path": str(p2_file),
            "sha256": _sha(PNG_1X1),
            "stale": False,
        }
    }
    with pytest.raises(ProductionDispatchError) as exc_info:
        _verified_previs_file(shot, "S01", project_id=1)
    assert exc_info.value.code == "MISSING_LOCKFACE_IMAGE"
    assert exc_info.value.status == 422


@pytest.mark.parametrize(
    "bad_ref",
    [
        "/static/generated/p2/sample.png",
        "/static/generated/p1/%2e%2e/p2/sample.png",
        "file:///C:/Windows/win.ini",
        "/static/generated/p10/sample.png",
    ],
)
def test_resolve_character_references_rejects_cross_project_local_url(isolated_static, bad_ref):
    doc = {
        "production": {
            "project_id": 1,
            "assets": {
                "char_1": {
                    "asset_id": "char_1",
                    "kind": "character",
                    "name": "Hero",
                    "media_url": bad_ref,
                }
            },
        }
    }
    shot = {"asset_revisions": {"char_1": 1}, "requires_character_consistency": True}
    with pytest.raises(ProductionDispatchError) as exc_info:
        resolve_character_references(doc, shot, {"parameters": {}}, "seedance-2.0", project_id=1)
    assert exc_info.value.code == "MISSING_LOCKFACE_IMAGE"


# ------------------------------------------------------------------ 3. Pipeline 入口回歸（prepare + record strict）


def _doc_with_forged_previs(isolated_static, target_path: Path) -> tuple[dict, str]:
    doc: dict = {}
    doc, _, _ = upsert_asset(
        doc, project_id=1, asset_id="char_1", kind="character", name="Hero",
        media_url="/static/generated/p1/sample.png",
    )
    doc, _ = confirm_asset(doc, project_id=1, asset_id="char_1")
    doc, _ = create_storyboard_shot(
        doc, project_id=1, shot_id="S01", order=1, title="Shot 1",
        prompt="Hero walks in Taipei", asset_ids=["char_1"],
    )
    doc, previs = render_previs_3d(
        doc, project_id=1, shot_id="S01", output_dir=isolated_static / "generated" / "p1"
    )
    # 模擬 Canvas PUT 竄改 previs.artifact_path 指向他專案檔案
    forged_sha = _sha(target_path.read_bytes())
    doc["production"]["shots"]["S01"]["previs"]["artifact_path"] = str(target_path)
    doc["production"]["shots"]["S01"]["previs"]["sha256"] = forged_sha
    return doc, forged_sha


def test_prepare_video_generation_rejects_cross_project_previs_uniformly(isolated_static):
    p2_file = isolated_static / "generated" / "p2" / "sample.png"
    doc_cross, _ = _doc_with_forged_previs(isolated_static, p2_file)
    doc_missing, _ = _doc_with_forged_previs(isolated_static, p2_file)
    doc_missing["production"]["shots"]["S01"]["previs"]["artifact_path"] = str(
        isolated_static / "generated" / "p1" / "missing.png"
    )

    with pytest.raises(ProductionPipelineError) as exc_cross:
        prepare_video_generation(doc_cross, project_id=1, shot_id="S01", model_id="seedance-2.0")
    with pytest.raises(ProductionPipelineError) as exc_missing:
        prepare_video_generation(doc_missing, project_id=1, shot_id="S01", model_id="seedance-2.0")
    assert exc_cross.value.code == "MISSING_PREVIS_ARTIFACT"
    assert str(exc_cross.value) == str(exc_missing.value)


def test_record_video_output_strict_rejects_cross_project_previs(isolated_static):
    p2_file = isolated_static / "generated" / "p2" / "sample.png"
    doc, forged_sha = _doc_with_forged_previs(isolated_static, p2_file)
    doc["production"]["shots"]["S01"]["video_task"] = {
        "task_id": "task-1",
        "status": "queued",
        "previs_sha256": forged_sha,
        "storyboard_revision": 1,
    }
    p1_video = isolated_static / "generated" / "p1" / "out.mp4"
    p1_video.write_bytes(b"fake")

    with pytest.raises(ProductionPipelineError) as exc_info:
        record_video_output(
            doc,
            project_id=1,
            shot_id="S01",
            task_id="task-1",
            output_url="/static/generated/p1/out.mp4",
            model_id="seedance-2.0",
            media_path=p1_video,
            expected_previs_sha256=forged_sha,
            expected_storyboard_revision=1,
            strict=True,
        )
    assert exc_info.value.code == "PREVIS_ARTIFACT_MISMATCH"


# ------------------------------------------------------------------ 4. MCP 工具入口回歸（evaluate_shot_qc + production_prepare_video）


class _InMemoryCanvasStore:
    def __init__(self, doc: dict) -> None:
        self.doc = doc
        self.version = 1

    async def load(self) -> tuple[dict, int]:
        return self.doc, self.version

    async def save(self, document: dict) -> int:
        self.doc = document
        self.version += 1
        return self.version


def _mcp(doc: dict):
    store = _InMemoryCanvasStore(doc)

    async def resolver(project_id: int):
        return store

    server = UniversalDirectorMcpServer(resolver)
    auth = McpAuthContext(principal_id="test-agent", allowed_project_ids=frozenset({1}), allow_write=True)
    return server, auth


async def _qc_error(server, auth, kind: str) -> str:
    with pytest.raises(ValueError, match="INVALID_PROJECT_FILE") as exc:
        await server.call_tool(auth, "evaluate_shot_qc", {"project_id": 1, "shot_id": "S01", "expected_kind": kind})
    return str(exc.value)


async def test_mcp_evaluate_shot_qc_rejects_cross_project_and_missing_uniformly(isolated_static):
    p2_file = isolated_static / "generated" / "p2" / "sample.png"
    doc, _ = _doc_with_forged_previs(isolated_static, p2_file)
    shot = doc["production"]["shots"]["S01"]
    shot["video"] = {"task_id": "t1", "media_path": str(p2_file), "output_url": "/static/generated/p2/sample.png"}
    server, auth = _mcp(doc)

    foreign_image = await _qc_error(server, auth, "image")  # previs.artifact_path -> 他專案
    foreign_video = await _qc_error(server, auth, "video")  # video.media_path -> 他專案

    shot["previs"]["artifact_path"] = str(isolated_static / "generated" / "p1" / "missing.png")
    shot["video"]["media_path"] = str(isolated_static / "generated" / "p1" / "missing.mp4")
    missing_image = await _qc_error(server, auth, "image")
    missing_video = await _qc_error(server, auth, "video")
    assert foreign_image == foreign_video == missing_image == missing_video


async def test_mcp_evaluate_shot_qc_accepts_current_project_previs(isolated_static):
    own = isolated_static / "generated" / "p1" / "sample.png"
    doc, _ = _doc_with_forged_previs(isolated_static, own)
    server, auth = _mcp(doc)
    result = await server.call_tool(auth, "evaluate_shot_qc", {"project_id": 1, "shot_id": "S01", "expected_kind": "image"})
    assert result["shot_id"] == "S01"  # 通過路徑歸屬檢查後才進入 QC 探測


async def test_mcp_production_prepare_video_rejects_cross_project_previs(isolated_static):
    p2_file = isolated_static / "generated" / "p2" / "sample.png"
    doc, _ = _doc_with_forged_previs(isolated_static, p2_file)
    server, auth = _mcp(doc)
    with pytest.raises(ProductionPipelineError) as exc_prep:
        await server.call_tool(auth, "production_prepare_video", {"project_id": 1, "shot_id": "S01", "model_id": "seedance-2.0"})
    assert exc_prep.value.code == "MISSING_PREVIS_ARTIFACT"


async def test_mcp_trusted_previs_output_dir_is_honoured_but_foreign_still_rejected(isolated_static, tmp_path):
    """伺服器設定的 previs_output_dir 是明示信任根；文件內容指向它之外仍被拒。"""
    out = tmp_path / "configured_previs"
    out.mkdir()
    (out / "ok.png").write_bytes(PNG_1X1)
    doc, _ = _doc_with_forged_previs(isolated_static, isolated_static / "generated" / "p1" / "sample.png")
    shot = doc["production"]["shots"]["S01"]
    store = _InMemoryCanvasStore(doc)

    async def resolver(project_id: int):
        return store

    server = UniversalDirectorMcpServer(resolver, previs_output_dir=out)
    auth = McpAuthContext(principal_id="t", allowed_project_ids=frozenset({1}), allow_write=True)
    shot["previs"]["artifact_path"] = str(out / "ok.png")
    result = await server.call_tool(auth, "evaluate_shot_qc", {"project_id": 1, "shot_id": "S01", "expected_kind": "image"})
    assert result["shot_id"] == "S01"
    shot["previs"]["artifact_path"] = str(tmp_path / "elsewhere.png")
    (tmp_path / "elsewhere.png").write_bytes(PNG_1X1)
    await _qc_error(server, auth, "image")
