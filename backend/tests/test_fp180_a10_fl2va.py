# -*- coding: utf-8 -*-
"""FP180-A10 FL2VA 契約測試（Orca lease L-FP180-A10-a1-f8-b8kv5p70）。

涵蓋（工單 #W1529／Chief 三決策）：
- D1：fl2va_length_frames 邊界（1/15 通過；0/16/-1/bool 拒；>362 訓練範圍拒）
- D2：build_h3_fl2va_workflow 拒參考媒體（FL2VA_REFERENCE_MEDIA_REJECTED）；
      build_h3_ref2va_workflow 拒 first/last（FL2VA_NOT_ALLOWED_IN_REF2VA）
- D5：minimax-h3-ref2va-comfyui.json（1.0.0）與 .1.1.0.json（1.1.0）載入/共存
      （Chief 決策 a：A10 保留 1.1.0，切片 B 之後改發 1.2.0，不得同名覆蓋）
- D6：prompt 驗證收緊——拒非 str/空/空白（既有）＋NUL＋零寬字元
      U+200B/200C/200D/2060/FEFF＋>4000 字元（Chief 決策 b），FL2VA 與 Ref2VA 雙路徑
- allowed_root：預設 None＝不設根、行為不變；有設定時根外路徑拒
      FL2VA_UNSAFE_PATH（Chief 決策 c，文件化見 build_h3_fl2va_workflow docstring）

純 CPU 契約層：不啟動 ComfyUI、不碰 GPU。
"""
from __future__ import annotations

import json
from pathlib import Path

import pytest

import app.services.engines.adapters as _ad
from app.services.engines.adapters import (
    build_h3_fl2va_workflow,
    build_h3_ref2va_workflow,
    fl2va_length_frames,
)
from app.services.engines.manifest import load_manifests

MANIFEST_DIR = (Path(__file__).resolve().parents[1] / "app" / "services"
                / "engines" / "manifests")
PNG_MAGIC = b"\x89PNG\r\n\x1a\n"


def _png(directory: Path, name: str = "f.png") -> str:
    """真 PNG 魔數幀檔（D6 魔術位元組驗證通過）。"""
    p = directory / name
    p.write_bytes(PNG_MAGIC + b"\x00" * 16)
    return str(p)


# ==================== D1：fl2va_length_frames ====================

def test_d1_boundary_values_pass():
    # 1s：raw=max(5,24)=24；24%17=7；(5-7)%17=15；24+15=39
    assert fl2va_length_frames(1) == 39
    # 工单例：6s → 158（非旧 25fps 假设的 150）
    assert fl2va_length_frames(6) == 158
    # 15s：raw=360；360%17=3；(5-3)%17=2；362＝FL2VA_MAX_TRAIN_FRAMES 邊界（不超過→通過）
    assert fl2va_length_frames(15) == 362
    assert _ad.FL2VA_MAX_TRAIN_FRAMES == 362


def test_d1_alignment_invariant_all_valid_seconds():
    # 1–15 全值：對齊結果必 ≡5 (mod 17)、≥raw、≤362（節點 134 運算式不变量）
    for sec in range(1, 16):
        raw = max(5, round(sec * 24))
        aligned = fl2va_length_frames(sec)
        assert aligned % 17 == 5
        assert aligned >= raw
        assert aligned <= 362


def test_d1_invalid_seconds_rejected():
    # 0/16/-1（範圍）與 True/False（bool）、1.5/「6」/None（非嚴格 int）全拒
    for bad in (0, 16, -1, True, False, 1.5, "6", None):
        with pytest.raises(ValueError):
            fl2va_length_frames(bad)


def test_d1_beyond_train_range_rejected(monkeypatch):
    # >362 防御分支：默认 1–15 秒下 aligned 最大恰为 362（不可达），
    # 以 monkeypatch 收縮訓練上限实证 BEYOND_TRAIN_RANGE 分支存在且 fail-closed。
    monkeypatch.setattr(_ad, "FL2VA_MAX_TRAIN_FRAMES", 100)
    with pytest.raises(ValueError) as ctx:
        fl2va_length_frames(15)  # aligned=362 > 100
    assert "FL2VA_LENGTH_BEYOND_TRAIN_RANGE" in str(ctx.value)
    # monkeypatch 於測試後自動還原；默认 362 邊界通過已由 test_d1_boundary_values_pass 钉住


def test_d1_length_rejection_precedes_frame_validation(tmp_path):
    # 非法 length 先於幀檔案驗證（旧 test_a10_length_bounds 同語意，函式層钉住）
    with pytest.raises(ValueError) as ctx:
        build_h3_fl2va_workflow(prompt="p", first_frame="x.png", length_sec=16)
    assert "FL2VA_LENGTH_RANGE" in str(ctx.value)


# ==================== D2：參考媒體／first-last 拒止 ====================

def test_d2_fl2va_rejects_all_reference_media(tmp_path):
    f = _png(tmp_path)
    cases = (
        {"reference_images": ["i1.png"]},
        {"reference_audios": ["a1.wav"]},
        {"reference_videos": ["v1.mp4"]},
        {"audio": "drive.wav"},
    )
    for kw in cases:
        with pytest.raises(ValueError) as ctx:
            build_h3_fl2va_workflow(prompt="p", first_frame=f, **kw)
        assert "FL2VA_REFERENCE_MEDIA_REJECTED" in str(ctx.value)


def test_d2_ref2va_rejects_first_last(tmp_path):
    f = _png(tmp_path)
    for kw in ({"first_frame": f}, {"last_frame": f},
               {"first_frame": f, "last_frame": f}):
        with pytest.raises(ValueError) as ctx:
            build_h3_ref2va_workflow(prompt="p", **kw)
        assert "FL2VA_NOT_ALLOWED_IN_REF2VA" in str(ctx.value)


# ==================== D5：1.0.0／1.1.0 manifest 共存 ====================

def test_d5_manifests_coexist():
    # 注意：BUILTIN_MANIFEST_DIR 即本目錄——傳 [MANIFEST_DIR] 會双掃产生假性
    # 「重複，已忽略」issue；用 [] 讓 load_manifests 只掃 BUILTIN 一次。
    manifests, issues = load_manifests([])
    by_version = {
        m.manifest_version: m
        for m in manifests
        if m.manifest_id == "minimax-h3-ref2va-comfyui"
    }
    # 两个版本同时载入（key=manifest_id@manifest_version 唯一，无冲突覆盖）
    assert set(by_version) == {"1.0.0", "1.1.0"}
    # 两档均无载入 issue（含 key 冲突）
    related_issues = [
        i for i in issues
        if "minimax-h3-ref2va-comfyui" in str(getattr(i, "source", ""))
    ]
    assert related_issues == []


def test_d5_manifest_files_distinct_and_versioned():
    # Chief 决策 a：A10 保留 1.1.0（FL2VA 能力）；切片 B 之後改發 1.2.0——
    # 同名檔案不得互相覆蓋，故 1.1.0 為独立檔名（.1.1.0.json）。
    p10 = MANIFEST_DIR / "minimax-h3-ref2va-comfyui.json"
    p11 = MANIFEST_DIR / "minimax-h3-ref2va-comfyui.1.1.0.json"
    assert p10.is_file() and p11.is_file()
    raw10 = json.loads(p10.read_text(encoding="utf-8"))
    raw11 = json.loads(p11.read_text(encoding="utf-8"))
    assert raw10["manifest_id"] == raw11["manifest_id"] == "minimax-h3-ref2va-comfyui"
    assert raw10["manifest_version"] == "1.0.0"
    assert raw11["manifest_version"] == "1.1.0"
    # 1.1.0 带 FL2VA 扩展栏位；1.0.0 无（版本差异实证，非同名覆盖）
    assert "fl2va_media_semantics" not in raw10
    assert "fl2va_media_semantics" in raw11


# ==================== D6：prompt 驗證收緊（Chief 决策 b） ====================

_PROMPT_BAD_CASES = [
    None, 123, "", "   ", "\t\n",          # 非 str／空／純空白（既有行為保留）
    "a\x00b",                               # NUL
    "a\u200bb", "a\u200cb", "a\u200db",    # 零寬字元
    "a\u2060b", "a\ufeffb",                 # 零寬相空格／BOM
    "x" * 4001,                             # >4000 字元
]


@pytest.mark.parametrize("bad", _PROMPT_BAD_CASES)
def test_d6_prompt_rejected_fl2va(tmp_path, bad):
    with pytest.raises(ValueError):
        build_h3_fl2va_workflow(prompt=bad, first_frame=_png(tmp_path))


@pytest.mark.parametrize("bad", _PROMPT_BAD_CASES)
def test_d6_prompt_rejected_ref2va(bad):
    with pytest.raises(ValueError):
        build_h3_ref2va_workflow(prompt=bad)


def test_d6_prompt_error_codes_and_boundaries(tmp_path):
    f = _png(tmp_path)
    # 空/非 str → 既有訊息保留（零弱化）
    with pytest.raises(ValueError) as ctx:
        build_h3_fl2va_workflow(prompt="", first_frame=f)
    assert "prompt 不可為空" in str(ctx.value)
    # NUL／零寬 → 专用错误码（FL2VA 與 Ref2VA 各钉一支）
    with pytest.raises(ValueError) as ctx:
        build_h3_fl2va_workflow(prompt="a\x00b", first_frame=f)
    assert "PROMPT_FORBIDDEN_CHAR_REJECTED" in str(ctx.value)
    with pytest.raises(ValueError) as ctx:
        build_h3_ref2va_workflow(prompt="a\u200bb")
    assert "PROMPT_FORBIDDEN_CHAR_REJECTED" in str(ctx.value)
    # >4000 → PROMPT_TOO_LONG（雙路徑）
    with pytest.raises(ValueError) as ctx:
        build_h3_fl2va_workflow(prompt="x" * 4001, first_frame=f)
    assert "PROMPT_TOO_LONG" in str(ctx.value)
    with pytest.raises(ValueError) as ctx:
        build_h3_ref2va_workflow(prompt="x" * 4001)
    assert "PROMPT_TOO_LONG" in str(ctx.value)
    # 4000 邊界通過＋strip 行為保留
    assert _ad.FL2VA_PROMPT_MAX_CHARS == 4000
    g = build_h3_fl2va_workflow(prompt="x" * 4000, first_frame=f)
    assert g["nodes"]["133"]["inputs"]["prompt"] == "x" * 4000
    assert build_h3_ref2va_workflow(prompt="x" * 4000) is not None
    g2 = build_h3_fl2va_workflow(prompt="  hello  ", first_frame=f)
    assert g2["nodes"]["133"]["inputs"]["prompt"] == "hello"


# ==================== allowed_root（Chief 决策 c） ====================

def test_allowed_root_default_none_behavior_unchanged(tmp_path_factory):
    # 預設 None＝不設根：任何既有目錄的合法幀檔皆接受（行為不變，不新增拒絕）
    root = tmp_path_factory.mktemp("noroot")
    f = _png(root)
    g = build_h3_fl2va_workflow(prompt="p", first_frame=f)
    assert g["mode"] == "first_frame"


def test_allowed_root_rejects_outside_paths(tmp_path_factory):
    # 有設定時：根內通過；根外（first／last 各一）拒 FL2VA_UNSAFE_PATH
    root = tmp_path_factory.mktemp("inside")
    outside = tmp_path_factory.mktemp("outside")
    f_in = _png(root)
    f_out = _png(outside)
    g = build_h3_fl2va_workflow(prompt="p", first_frame=f_in,
                                allowed_root=str(root))
    assert g["mode"] == "first_frame"
    with pytest.raises(ValueError) as ctx:
        build_h3_fl2va_workflow(prompt="p", first_frame=f_out,
                                allowed_root=str(root))
    assert "FL2VA_UNSAFE_PATH" in str(ctx.value)
    with pytest.raises(ValueError) as ctx:
        build_h3_fl2va_workflow(prompt="p", last_frame=f_out,
                                allowed_root=str(root))
    assert "FL2VA_UNSAFE_PATH" in str(ctx.value)


def test_allowed_root_rejects_traversal(tmp_path_factory):
    # 路徑穿越（..）亦拒（复用 A8 _validate_safe_path 語意）。
    # 注意驗證順序：exists 先於 allowed_root——穿越目標须真实存在才会走到根检查。
    root = tmp_path_factory.mktemp("root2")
    escape = root.parent / "escape.png"
    escape.write_bytes(PNG_MAGIC + b"\x00" * 16)  # 存在但位於 root 外
    traversal = str(root) + "/../escape.png"
    try:
        with pytest.raises(ValueError) as ctx:
            build_h3_fl2va_workflow(prompt="p", first_frame=traversal,
                                    allowed_root=str(root))
        assert "FL2VA_UNSAFE_PATH" in str(ctx.value)
    finally:
        escape.unlink(missing_ok=True)