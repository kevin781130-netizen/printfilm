"""relay_polish_service 單元測試：色彩校準收斂、接縫重疊 120ms 合併、
段首殘音偵測（A 類大聲前導 / B 類氣聲前導）、非法輸入 fail-closed。"""
from __future__ import annotations

from app.services.relay_polish_service import (
    HEAD_TAIL_MS,
    colour_gain_offset,
    detect_head_fragment,
    mix_context_tail,
)


def test_colour_identity_when_low_std():
    assert colour_gain_offset(gain_raw=1.2, offset_raw=0.5, x_std=1.0, x_endpoints=(0.0, 255.0)) == (1.0, 0.0)


def test_colour_out_of_range_returns_identity():
    assert colour_gain_offset(gain_raw=2.0, offset_raw=0.0, x_std=100.0, x_endpoints=(0.0, 255.0)) == (1.0, 0.0)


def test_colour_normal_clamp():
    g, o = colour_gain_offset(gain_raw=1.1, offset_raw=5.0, x_std=100.0, x_endpoints=(0.0, 255.0))
    assert 0.85 <= g <= 1.15
    assert abs(o) <= 30.0


def test_colour_story_wider_range():
    g, _ = colour_gain_offset(gain_raw=1.3, offset_raw=20.0, x_std=100.0, x_endpoints=(0.0, 255.0), strategy="story")
    assert 0.65 <= g <= 1.35


def test_mix_context_tail_simple():
    prev = [0.0] * 1000 + [1.0] * 1000
    ctx = [2.0] * 1000 + [0.0] * 1000
    out = mix_context_tail(prev, ctx)
    assert len(out) == 2000
    # 過渡區中間值應介於 0 與 1 之間（混合後），兩端保留原值
    assert out[0] == 0.0
    assert out[-1] == 0.0
    assert 0.0 < out[1400] < 1.0  # 過渡區中間介於 0 與 1 之間（混合）


def test_mix_context_tail_empty():
    assert mix_context_tail([], []) == []
    assert mix_context_tail([1.0], []) == [1.0]


def test_detect_head_fragment_none_when_illegal():
    assert detect_head_fragment([], 1.0) is None
    assert detect_head_fragment([0.1], 0.0) is None
    assert detect_head_fragment([0.1] * 5, 1.0) is None


def test_detect_head_fragment_voice_a():
    # 起音(>=LOUD) + 250ms靜音 + 後面有台詞
    env = [0.5] * 3 + [0.0] * 6 + [0.5] * 5
    r = detect_head_fragment(env, peak=1.0)
    assert r is not None
    assert r["kind"] == "voice"


def test_detect_head_fragment_no_residual():
    # 整段都很輕，沒殘音
    assert detect_head_fragment([0.01] * 20, peak=1.0) is None
