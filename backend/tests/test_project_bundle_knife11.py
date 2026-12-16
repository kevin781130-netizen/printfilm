"""KNIFE-11 專案封裝匯出／匯入核心測試（潔淨室）。

覆蓋：正常匯出/匯入、跨機 project_id 重映射、強制去敏（密鑰/連線字串/簽名 URL）、
SHA256 篡改拒絕、manifest checksum 篡改拒絕、Zip Slip（.. / 絕對路徑 / symlink /
反斜線）、單檔與總大小上限、schema 驗證、不覆寫既有檔案。
"""
from __future__ import annotations

import hashlib
import json
import zipfile
from pathlib import Path

import pytest

from app.services.project_bundle import (
    MANIFEST_NAME,
    ProjectBundleError,
    export_project_bundle,
    import_project_bundle,
    sanitize_for_export,
    validate_project_bundle,
)

_SECRET_API_KEY = "sk-live-FAKESECRETKEY0001"
_SECRET_DB = "postgresql://user:FAKEPW@db.internal:5432/printfilm"
_SECRET_PASSWORD = "FAKEPASSWORD42"
_SIGNED_URL = "https://cdn.example.com/a.png?X-Amz-Signature=FAKESIG&X-Amz-Expires=3600"


def _fake_project_files(tmp_path: Path) -> dict[str, Path]:
    """建立假專案素材：劇本、角色圖、二進位檔。"""
    src = tmp_path / "src"
    (src / "assets").mkdir(parents=True)
    script = src / "script" / "episode1.json"
    script.parent.mkdir(parents=True)
    script.write_text(json.dumps({"scenes": ["雨夜"]}, ensure_ascii=False), encoding="utf-8")
    hero = src / "assets" / "hero.png"
    hero.write_bytes(b"\x89PNG\r\n\x1a\nfake-png-bytes-" + b"H" * 256)
    clip = src / "assets" / "clip.bin"
    clip.write_bytes(bytes(range(256)) * 4)
    return {"script/episode1.json": script, "assets/hero.png": hero, "assets/clip.bin": clip}


def _dirty_meta() -> dict:
    return {
        "project_id": 12,
        "title": "雨夜短劇",
        "owner_email": "owner@example.com",
        "api_key": _SECRET_API_KEY,
        "database_url": _SECRET_DB,
        "nested": {"password": _SECRET_PASSWORD, "label": "keep-me"},
        "reference_url": _SIGNED_URL,
        "media": [{"url": "https://static.example.com/ok.png"}, {"url": _SIGNED_URL}],
        "token_count": 42,  # 鍵名含 token 片段但為一般計數欄位 -> 應被剝離（保守策略）
    }


def _export(tmp_path: Path, **kwargs) -> tuple[Path, dict]:
    files = _fake_project_files(tmp_path)
    out = tmp_path / "bundle.zip"
    manifest = export_project_bundle(project_meta=_dirty_meta(), files=files, out_path=out, **kwargs)
    return out, manifest


def test_export_produces_standard_manifest_with_checksums(tmp_path):
    out, manifest = _export(tmp_path)

    assert manifest["schema_version"] == 1
    assert manifest["exported_at"]  # ISO 字串存在
    assert manifest["project_meta"]["title"] == "雨夜短劇"
    assert len(manifest["checksum"]) == 64
    assert [a["path"] for a in manifest["assets"]] == ["assets/clip.bin", "assets/hero.png", "script/episode1.json"]

    for asset in manifest["assets"]:
        data = (tmp_path / "src" / asset["path"]).read_bytes()
        assert asset["size_bytes"] == len(data)
        assert asset["sha256"] == hashlib.sha256(data).hexdigest()

    with zipfile.ZipFile(out) as zf:
        assert set(zf.namelist()) == {MANIFEST_NAME, *(a["path"] for a in manifest["assets"])}

    # validate 回傳同一 manifest（checksum 已驗）。
    assert validate_project_bundle(out) == manifest


def test_export_sanitizes_secrets_and_signed_urls(tmp_path):
    out, manifest = _export(tmp_path)

    with zipfile.ZipFile(out) as zf:
        manifest_text = zf.read(MANIFEST_NAME).decode("utf-8")
    for secret in (_SECRET_API_KEY, _SECRET_DB, _SECRET_PASSWORD, "FAKESIG"):
        assert secret not in manifest_text
    for key_fragment in ("api_key", "database_url", "password"):
        assert key_fragment not in manifest_text

    meta = manifest["project_meta"]
    assert "api_key" not in meta and "database_url" not in meta
    assert meta["nested"] == {"label": "keep-me"}  # password 剝離、一般欄位保留
    assert meta["reference_url"] is None  # 簽名 URL 值清除
    assert meta["media"][0]["url"] == "https://static.example.com/ok.png"  # 非簽名 URL 保留
    assert meta["media"][1]["url"] is None


def test_sanitize_for_export_unit():
    cleaned = sanitize_for_export({"a": {"access_token": "x", "keep": 1}, "u": _SIGNED_URL})
    assert cleaned == {"a": {"keep": 1}, "u": None}


def test_import_roundtrip_and_cross_machine_remap(tmp_path):
    out, manifest = _export(tmp_path)
    meta_with_path = dict(manifest["project_meta"])
    assert meta_with_path["project_id"] == 12

    dest = tmp_path / "imported"
    result = import_project_bundle(out, dest, new_project_id=999)

    assert result["project_meta"]["project_id"] == 999
    assert result["files_written"] == [a["path"] for a in manifest["assets"]]
    for asset in manifest["assets"]:
        expected = (tmp_path / "src" / asset["path"]).read_bytes()
        assert (dest / asset["path"]).read_bytes() == expected

    imported_manifest = json.loads((dest / MANIFEST_NAME).read_text(encoding="utf-8"))
    assert imported_manifest["project_meta"]["project_id"] == 999


def test_import_remaps_p_prefixed_paths(tmp_path):
    files = _fake_project_files(tmp_path)
    out = tmp_path / "b.zip"
    meta = {"project_id": 12, "cover": "generated/p12/cover.png", "other": "generated/p120/x.png"}
    export_project_bundle(project_meta=meta, files=files, out_path=out)

    result = import_project_bundle(out, tmp_path / "dest", new_project_id=7)
    assert result["project_meta"]["cover"] == "generated/p7/cover.png"
    assert result["project_meta"]["other"] == "generated/p120/x.png"  # 不誤傷 p120


def test_import_refuses_to_overwrite_existing_files(tmp_path):
    out, _ = _export(tmp_path)
    dest = tmp_path / "dest"
    (dest / "assets").mkdir(parents=True)
    (dest / "assets" / "hero.png").write_bytes(b"pre-existing")

    with pytest.raises(ProjectBundleError, match="ASSET_CONFLICT"):
        import_project_bundle(out, dest)

    # 整批拒絕：其餘檔案不得被寫入，既有檔案不變。
    assert (dest / "assets" / "hero.png").read_bytes() == b"pre-existing"
    assert not (dest / "script" / "episode1.json").exists()


def _rewrite_zip(src_zip: Path, dst_zip: Path, mutate) -> Path:
    with zipfile.ZipFile(src_zip) as zf:
        entries = [(info.filename, zf.read(info.filename)) for info in zf.infolist()]
    entries = mutate(entries)
    with zipfile.ZipFile(dst_zip, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        for name, data in entries:
            zf.writestr(name, data)
    return dst_zip


def test_validate_rejects_tampered_file_sha256(tmp_path):
    out, _ = _export(tmp_path)

    def mutate(entries):
        return [(n, (b"TAMPERED" + d) if n == "assets/hero.png" else d) for n, d in entries]

    bad = _rewrite_zip(out, tmp_path / "tampered.zip", mutate)
    with pytest.raises(ProjectBundleError, match="SHA256_MISMATCH|SIZE_MISMATCH"):
        validate_project_bundle(bad)


def test_validate_rejects_tampered_manifest_checksum(tmp_path):
    out, _ = _export(tmp_path)

    def mutate(entries):
        out_entries = []
        for name, data in entries:
            if name == MANIFEST_NAME:
                manifest = json.loads(data.decode("utf-8"))
                manifest["project_meta"]["title"] = "被竄改標題"
                data = json.dumps(manifest, ensure_ascii=False).encode("utf-8")
            out_entries.append((name, data))
        return out_entries

    bad = _rewrite_zip(out, tmp_path / "tampered2.zip", mutate)
    with pytest.raises(ProjectBundleError, match="CHECKSUM_MISMATCH"):
        validate_project_bundle(bad)


def test_validate_rejects_secret_left_in_manifest(tmp_path):
    out, _ = _export(tmp_path)

    def mutate(entries):
        out_entries = []
        for name, data in entries:
            if name == MANIFEST_NAME:
                manifest = json.loads(data.decode("utf-8"))
                manifest["project_meta"]["api_key"] = _SECRET_API_KEY
                # 同步更新 checksum 以isolate「未去敏」檢查（非 checksum 問題）。
                from app.services.project_bundle import _manifest_checksum

                manifest["checksum"] = _manifest_checksum({k: v for k, v in manifest.items() if k != "checksum"})
                data = json.dumps(manifest, ensure_ascii=False).encode("utf-8")
            out_entries.append((name, data))
        return out_entries

    bad = _rewrite_zip(out, tmp_path / "dirty.zip", mutate)
    with pytest.raises(ProjectBundleError, match="BUNDLE_NOT_SANITIZED"):
        validate_project_bundle(bad)


def _craft_zip(path: Path, entries: list[tuple[str, bytes]], manifest_mutator=None) -> Path:
    manifest = {
        "schema_version": 1,
        "exported_at": "2026-12-16T00:00:00+00:00",
        "project_meta": {"project_id": 1, "title": "crafted"},
        "assets": [
            {
                "path": name,
                "sha256": hashlib.sha256(data).hexdigest(),
                "size_bytes": len(data),
            }
            for name, data in entries
        ],
    }
    if manifest_mutator:
        manifest_mutator(manifest)
    from app.services.project_bundle import _manifest_checksum

    manifest["checksum"] = _manifest_checksum({k: v for k, v in manifest.items() if k != "checksum"})
    with zipfile.ZipFile(path, "w") as zf:
        zf.writestr(MANIFEST_NAME, json.dumps(manifest))
        for name, data in entries:
            zf.writestr(name, data)
    return path


@pytest.mark.parametrize(
    "evil_name",
    ["../evil.txt", "assets/../../evil.txt", "/abs/evil.txt", "assets\\evil.txt", "C:/evil.txt"],
)
def test_validate_rejects_zip_slip_paths(tmp_path, evil_name):
    bad = _craft_zip(tmp_path / "evil.zip", [(evil_name, b"evil")])
    with pytest.raises(ProjectBundleError, match="PATH_TRAVERSAL"):
        validate_project_bundle(bad)
    with pytest.raises(ProjectBundleError):
        import_project_bundle(bad, tmp_path / "dest")
    assert not (tmp_path / "evil.txt").exists()


def test_validate_rejects_symlink_entry(tmp_path):
    good = tmp_path / "link-target.txt"
    good.write_bytes(b"target")
    bad_path = tmp_path / "symlink.zip"
    manifest = {
        "schema_version": 1,
        "exported_at": "2026-12-16T00:00:00+00:00",
        "project_meta": {"project_id": 1},
        "assets": [{"path": "link.txt", "sha256": hashlib.sha256(b"target").hexdigest(), "size_bytes": 6}],
    }
    from app.services.project_bundle import _manifest_checksum

    manifest["checksum"] = _manifest_checksum({k: v for k, v in manifest.items() if k != "checksum"})
    with zipfile.ZipFile(bad_path, "w") as zf:
        zf.writestr(MANIFEST_NAME, json.dumps(manifest))
        info = zipfile.ZipInfo("link.txt")
        info.external_attr = 0o120777 << 16  # symlink 檔案型別
        zf.writestr(info, "link-target.txt")
    with pytest.raises(ProjectBundleError, match="PATH_TRAVERSAL"):
        validate_project_bundle(bad_path)


def test_validate_rejects_oversized_file_and_total(tmp_path):
    out, _ = _export(tmp_path)
    with pytest.raises(ProjectBundleError, match="FILE_TOO_LARGE"):
        validate_project_bundle(out, max_file_bytes=64)
    with pytest.raises(ProjectBundleError, match="BUNDLE_TOO_LARGE"):
        validate_project_bundle(out, max_total_bytes=1024)


def test_export_rejects_oversized_and_traversal_inputs(tmp_path):
    files = _fake_project_files(tmp_path)
    with pytest.raises(ProjectBundleError, match="FILE_TOO_LARGE"):
        export_project_bundle(project_meta={}, files=files, out_path=tmp_path / "x.zip", max_file_bytes=16)
    with pytest.raises(ProjectBundleError, match="PATH_TRAVERSAL"):
        export_project_bundle(project_meta={}, files={"../escape.txt": b"x"}, out_path=tmp_path / "y.zip")
    with pytest.raises(ProjectBundleError, match="BUNDLE_TOO_LARGE"):
        export_project_bundle(project_meta={}, files=files, out_path=tmp_path / "z.zip", max_total_bytes=128)


def test_validate_rejects_wrong_schema_missing_manifest_and_extra_entry(tmp_path):
    wrong_schema = _craft_zip(
        tmp_path / "schema.zip",
        [("a.txt", b"a")],
        manifest_mutator=lambda m: m.__setitem__("schema_version", 999),
    )
    with pytest.raises(ProjectBundleError, match="UNSUPPORTED_SCHEMA"):
        validate_project_bundle(wrong_schema)

    no_manifest = tmp_path / "nomanifest.zip"
    with zipfile.ZipFile(no_manifest, "w") as zf:
        zf.writestr("a.txt", b"a")
    with pytest.raises(ProjectBundleError, match="MANIFEST_MISSING"):
        validate_project_bundle(no_manifest)

    out, _ = _export(tmp_path)
    extra = _rewrite_zip(out, tmp_path / "extra.zip", lambda e: e + [("unexpected.txt", b"x")])
    with pytest.raises(ProjectBundleError, match="MANIFEST_ENTRIES_MISMATCH"):
        validate_project_bundle(extra)


def test_import_never_writes_outside_dest_on_traversal(tmp_path):
    bad = _craft_zip(tmp_path / "evil2.zip", [("../escaped.txt", b"evil")])
    dest = tmp_path / "dest"
    with pytest.raises(ProjectBundleError):
        import_project_bundle(bad, dest)
    assert not (tmp_path / "escaped.txt").exists()
