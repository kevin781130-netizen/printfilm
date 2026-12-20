"""K03 #W851：ref_images 尺寸保护模组单元测试（供体仅有 _selfcheck，无 pytest；本档补齐）。

覆盖：needs_shrink 边界、target_size 只缩不放＋ALIGN 对齐、prepare_reference_image
大图缩／小图直通＋输出可开启、passthrough、供体 _selfcheck。纯 CPU、不碰 GPU。
"""
from __future__ import annotations

from PIL import Image
import pytest

from app.services import ref_images
from app.services.ref_images import (
    ALIGN,
    MAX_EDGE,
    MAX_PIXELS,
    needs_shrink,
    passthrough,
    prepare_reference_image,
    target_size,
)


def _make_image(path, width, height):
    img = Image.new("RGB", (width, height))
    img.save(path)
    return path


# ---------------------------------------------------------------- needs_shrink 边界
@pytest.mark.parametrize("w,h,expected", [
    (4096, 4096, True),
    (4096, 2304, True),
    (2048, 2049, True),    # 长边刚超
    (2048, 2048, True),    # 长边恰等于上限但像素 4.19MP > 2.4MP → 像素兜底触发
    (1024, 1024, False),
    (2400, 1000, True),    # 长边 2400 > 2048（像素 2.4MP 恰等于上限，不 strictly greater）
    (2401, 1000, True),    # 长边＋像素均超
    (3000, 800, True),     # 长边超（像素未超）
    (2048, 1171, False),   # 2_398_208 ≤ 2.4MP 且长边恰等于上限 → 直通
    (2048, 1172, True),    # 2_400_256 > 2.4MP → 像素刚超
])
def test_needs_shrink_boundaries(w, h, expected):
    assert needs_shrink(w, h) is expected


def test_needs_shrink_custom_limits():
    assert needs_shrink(100, 100, max_edge=50, max_pixels=10_000) is True
    assert needs_shrink(100, 100, max_edge=200, max_pixels=100_000) is False


# ---------------------------------------------------------------- target_size
def test_target_size_no_upscale():
    assert target_size(1024, 1024) == (1024, 1024)
    assert target_size(777, 1234) == (777, 1234)   # 未超限：原样，不对齐不裁切
    assert target_size(2048, 1152) == (2048, 1152)  # 长边恰等于上限且像素未超 → 直通


@pytest.mark.parametrize("w,h", [(4096, 4096), (4000, 3000), (1200, 5000), (3000, 2999), (2048, 2049)])
def test_target_size_only_shrinks_and_aligns(w, h):
    tw, th = target_size(w, h)
    assert tw <= w and th <= h                      # 只缩不放
    assert max(tw, th) <= MAX_EDGE
    assert tw * th <= MAX_PIXELS + MAX_EDGE * ALIGN  # 对齐带来的容差（与供体 _selfcheck 同口径）
    if tw < w or th < h:                             # 有缩放时才对齐全 align
        assert tw % ALIGN == 0 and th % ALIGN == 0


def test_target_size_square_pixel_guard():
    # 长边 2048 的方图＝4.19MP > 2.4MP：长边未超但总像素兜底必须触发缩放
    tw, th = target_size(2048, 2048)
    assert tw == th                      # 方图缩后仍为方图
    assert tw < 2048                     # 确实缩了
    assert tw % ALIGN == 0 and th % ALIGN == 0
    assert tw * th <= MAX_PIXELS + MAX_EDGE * ALIGN
    assert tw * th < 2048 * 2048


# ---------------------------------------------------------------- prepare_reference_image
def test_prepare_large_image_shrinks(tmp_path):
    src = _make_image(tmp_path / "big.png", 3000, 2000)
    dest = tmp_path / "out" / "small.png"
    result = prepare_reference_image(src, dest)
    assert result["compressed"] is True
    assert result["original"] == (3000, 2000)
    fw, fh = result["final"]
    assert fw < 3000 and fh < 2000
    assert fw % ALIGN == 0 and fh % ALIGN == 0
    assert max(fw, fh) <= MAX_EDGE and fw * fh <= MAX_PIXELS + MAX_EDGE * ALIGN
    assert result["scale"] == round(fw / 3000, 4)
    assert dest.is_file()
    with Image.open(dest) as im:
        assert im.size == (fw, fh)
        assert im.mode == "RGB"


def test_prepare_small_image_passthrough(tmp_path):
    src = _make_image(tmp_path / "small.png", 800, 600)
    dest = tmp_path / "out" / "copy.png"
    result = prepare_reference_image(src, dest)
    assert result["compressed"] is False
    assert result["original"] == result["final"] == (800, 600)
    assert result["scale"] == 1.0
    with Image.open(dest) as im:
        assert im.size == (800, 600)


def test_prepare_creates_parent_dirs(tmp_path):
    src = _make_image(tmp_path / "x.png", 100, 100)
    dest = tmp_path / "a" / "b" / "c" / "out.png"
    prepare_reference_image(src, dest)
    assert dest.is_file()


# ---------------------------------------------------------------- passthrough
def test_passthrough_copies_without_scaling(tmp_path):
    src = _make_image(tmp_path / "big.png", 3000, 2000)
    dest = tmp_path / "out" / "copy.png"
    result = passthrough(src, dest)
    assert result["compressed"] is False
    assert result["original"] == result["final"] == (3000, 2000)
    with Image.open(dest) as im:
        assert im.size == (3000, 2000)


# ---------------------------------------------------------------- 供体 _selfcheck
def test_donor_selfcheck_passes():
    ref_images._selfcheck()  # 断言失败会抛 AssertionError；正常仅 print
