"""G5：>3 分鐘 assembly 縫隙補填（fill_gaps）＋ MCP assembly_render 181 秒閘門。

純 CPU 契約：只產生/驗證 ffmpeg 計畫，絕不執行 ffmpeg 真渲染（不呼叫
render_assembly_plan_with_ffmpeg 的實體；MCP 閘門測試一律 mock 該函式）。
"""
from __future__ import annotations

import math
from pathlib import Path
import pytest
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

from app.api.agent.mcp import _assembly_render_preprod_gate, _build_agent_mcp_server
from app.printfilm_studio.mcp_server import McpAuthContext
from app.services.ffmpeg_plan_compiler import (
    MAX_GAP_FILL_MS,
    FFmpegPlanInvalidError,
    compile_assembly_plan_to_ffmpeg,
)
from app.services.studio_assembly import AssemblyPlan


# ---------------------------------------------------------------------------
# helpers (mirrors tests/test_ffmpeg_plan_compiler.py)
# ---------------------------------------------------------------------------

def _seg(seq, kind, track, ref, si, so, ts, transition="cut", tms=0, **props):
    return {
        "seq": seq, "track_kind": kind, "track_index": track, "media_ref": ref,
        "shot_ref": "", "clip_ref": "", "source_version": "",
        "source_in_ms": si, "source_out_ms": so, "duration_ms": so - si,
        "timeline_start_ms": ts, "timeline_end_ms": ts + (so - si),
        "transition": transition, "transition_duration_ms": tms,
        "label": "", "properties": dict(props),
    }


def _plan(videos, audios=(), musics=(), subs=(), total_ms=2000):
    refs = sorted({s["media_ref"] for s in (*videos, *audios, *musics)})
    return AssemblyPlan(
        domain="studio", project_id=1, pin_id=None, pin_digest="0" * 64,
        cut_name="cut", cut_version=1, video_segments=tuple(videos),
        audio_segments=tuple(audios), music_segments=tuple(musics),
        subtitle_segments=tuple(subs), skipped_disabled=(),
        media_refs=tuple(refs), total_duration_ms=total_ms,
    )


def _media_map(tmp_path: Path, plan: AssemblyPlan) -> dict[str, Path]:
    files = {}
    for ref in plan.media_refs:
        p = tmp_path / Path(ref).name
        p.write_bytes(b"\x00\x01")
        files[ref] = p
    return files


def _fc(argv: list[str]) -> str:
    return argv[argv.index("-filter_complex") + 1]


def _gap_videos(gap_ms: int = 500):
    return [
        _seg(1, "video", 1, "media://a.mp4", 0, 1000, 0),
        _seg(2, "video", 1, "media://b.mp4", 0, 1000, 1000 + gap_ms),
    ]


# ---------------------------------------------------------------------------
# compiler：預設行為逐字不變
# ---------------------------------------------------------------------------

def test_default_fill_gaps_false_gap_still_rejected_verbatim(tmp_path):
    plan = _plan(_gap_videos(500), total_ms=2500)
    with pytest.raises(FFmpegPlanInvalidError) as caught:
        compile_assembly_plan_to_ffmpeg(plan, _media_map(tmp_path, plan), tmp_path / "o.mp4")
    assert caught.value.code == "FFMPEG_PLAN_INVALID"
    assert "unfilled gaps are not representable" in str(caught.value)


def test_fill_gaps_contiguous_plan_identical_to_default(tmp_path):
    videos = [_seg(1, "video", 1, "media://a.mp4", 0, 1000, 0),
               _seg(2, "video", 1, "media://b.mp4", 0, 1000, 1000)]
    plan = _plan(videos)
    m = _media_map(tmp_path, plan)
    assert compile_assembly_plan_to_ffmpeg(plan, m, tmp_path / "o.mp4", fill_gaps=True) == \
        compile_assembly_plan_to_ffmpeg(plan, m, tmp_path / "o.mp4")


# ---------------------------------------------------------------------------
# compiler：補縫
# ---------------------------------------------------------------------------

def test_fill_gaps_black_frame_exact_duration(tmp_path):
    plan = _plan(_gap_videos(500), total_ms=2500)
    argv = compile_assembly_plan_to_ffmpeg(
        plan, _media_map(tmp_path, plan), tmp_path / "o.mp4", fill_gaps=True)
    fc = _fc(argv)
    assert "-f" in argv and "lavfi" in argv
    assert "color=c=black:size=1920x1080:rate=30:duration=0.500000" in argv
    assert "[1:v]trim=start=0.000000:end=0.500000,setpts=PTS-STARTPTS" in fc
    assert "concat=n=3:v=1:a=0" in fc  # seg + filler + seg
    assert "gapf_v1" in fc


def test_fill_gaps_multiple_gaps_accumulate_exactly(tmp_path):
    videos = [
        _seg(1, "video", 1, "media://a.mp4", 0, 1000, 0),
        _seg(2, "video", 1, "media://b.mp4", 0, 1000, 1333),   # 333ms hole
        _seg(3, "video", 1, "media://a.mp4", 0, 1000, 2667),   # 334ms hole
    ]
    plan = _plan(videos, total_ms=3667)
    argv = compile_assembly_plan_to_ffmpeg(
        plan, _media_map(tmp_path, plan), tmp_path / "o.mp4", fill_gaps=True)
    fc = _fc(argv)
    assert any("duration=0.333000" in x for x in argv)
    assert any("duration=0.334000" in x for x in argv)
    assert "end=0.333000" in fc and "end=0.334000" in fc
    assert "concat=n=5:v=1:a=0" in fc  # 3 real + 2 fillers


def test_fill_gaps_tiny_one_ms_hole(tmp_path):
    plan = _plan(_gap_videos(1), total_ms=2001)
    fc = _fc(compile_assembly_plan_to_ffmpeg(
        plan, _media_map(tmp_path, plan), tmp_path / "o.mp4", fill_gaps=True))
    assert "end=0.001000" in fc and "concat=n=3:v=1:a=0" in fc


def test_fill_gaps_leading_hole(tmp_path):
    videos = [
        _seg(1, "video", 1, "media://a.mp4", 0, 1000, 500),
        _seg(2, "video", 1, "media://b.mp4", 0, 1000, 1500),
    ]
    plan = _plan(videos, total_ms=2500)
    argv = compile_assembly_plan_to_ffmpeg(
        plan, _media_map(tmp_path, plan), tmp_path / "o.mp4", fill_gaps=True)
    fc = _fc(argv)
    assert any("duration=0.500000" in x for x in argv) and "end=0.500000" in fc
    assert "concat=n=3:v=1:a=0" in fc


def test_fill_gaps_at_cap_accepted_over_cap_rejected(tmp_path):
    assert MAX_GAP_FILL_MS == 30_000  # 固定上限常數，不用相對值（突變 M1）
    plan = _plan(_gap_videos(30_000), total_ms=1000 + 30_000 + 1000)
    compile_assembly_plan_to_ffmpeg(
        plan, _media_map(tmp_path, plan), tmp_path / "o.mp4", fill_gaps=True)
    plan2 = _plan(_gap_videos(30_001), total_ms=1000 + 30_001 + 1000)
    with pytest.raises(FFmpegPlanInvalidError) as caught:
        compile_assembly_plan_to_ffmpeg(
            plan2, _media_map(tmp_path, plan2), tmp_path / "o.mp4", fill_gaps=True)
    assert "MAX_GAP_FILL_MS" in str(caught.value)


def test_fill_gaps_overlap_still_rejected(tmp_path):
    videos = [
        _seg(1, "video", 1, "media://a.mp4", 0, 1000, 0),
        _seg(2, "video", 1, "media://b.mp4", 0, 1000, 900),  # overlaps 100ms
    ]
    plan = _plan(videos, total_ms=1900)
    with pytest.raises(FFmpegPlanInvalidError) as caught:
        compile_assembly_plan_to_ffmpeg(
            plan, _media_map(tmp_path, plan), tmp_path / "o.mp4", fill_gaps=True)
    assert "overlap" in str(caught.value)


def test_fill_gaps_one_ms_overlap_still_rejected(tmp_path):
    videos = [
        _seg(1, "video", 1, "media://a.mp4", 0, 1000, 0),
        _seg(2, "video", 1, "media://b.mp4", 0, 1000, 999),  # overlaps 1ms
    ]
    plan = _plan(videos, total_ms=1999)
    with pytest.raises(FFmpegPlanInvalidError) as caught:
        compile_assembly_plan_to_ffmpeg(
            plan, _media_map(tmp_path, plan), tmp_path / "o.mp4", fill_gaps=True)
    assert "overlap" in str(caught.value)


def test_fill_gaps_negative_start_rejected(tmp_path):
    plan = _plan([_seg(1, "video", 1, "media://a.mp4", 0, 1000, -500)], total_ms=500)
    with pytest.raises(FFmpegPlanInvalidError):
        compile_assembly_plan_to_ffmpeg(
            plan, _media_map(tmp_path, plan), tmp_path / "o.mp4", fill_gaps=True)


def test_fill_gaps_nan_and_inf_rejected(tmp_path):
    nan_seg = _seg(1, "video", 1, "media://a.mp4", 0, 1000, 0)
    nan_seg["duration_ms"] = math.nan
    plan = _plan([nan_seg, _seg(2, "video", 1, "media://b.mp4", 0, 1000, 1000)])
    with pytest.raises(FFmpegPlanInvalidError):
        compile_assembly_plan_to_ffmpeg(
            plan, _media_map(tmp_path, plan), tmp_path / "o.mp4", fill_gaps=True)
    inf_seg = _seg(1, "video", 1, "media://a.mp4", 0, 1000, 0)
    inf_seg["timeline_start_ms"] = math.inf
    plan2 = _plan([inf_seg, _seg(2, "video", 1, "media://b.mp4", 0, 1000, 1000)])
    with pytest.raises(FFmpegPlanInvalidError):
        compile_assembly_plan_to_ffmpeg(
            plan2, _media_map(tmp_path, plan2), tmp_path / "o.mp4", fill_gaps=True)


def test_fill_gaps_audio_silence(tmp_path):
    audios = [
        _seg(3, "audio", 1, "media://a.mp4", 0, 1000, 0),
        _seg(4, "audio", 1, "media://b.mp4", 0, 1000, 1400),  # 400ms hole
    ]
    plan = _plan([
        _seg(1, "video", 1, "media://a.mp4", 0, 2000, 0),
        _seg(2, "video", 1, "media://b.mp4", 0, 1000, 2000),
    ], audios=audios, total_ms=3000)
    argv = compile_assembly_plan_to_ffmpeg(
        plan, _media_map(tmp_path, plan), tmp_path / "o.mp4", fill_gaps=True)
    fc = _fc(argv)
    assert "anullsrc=r=48000:cl=stereo" in argv
    assert "gapf_a1_1" in fc and "end=0.400000" in fc
    assert "volume=1.000000[gapf_a1_1]" in fc


def test_fill_gaps_music_silence(tmp_path):
    musics = [
        _seg(3, "music", 1, "media://a.mp4", 0, 1000, 0),
        _seg(4, "music", 1, "media://b.mp4", 0, 1000, 1250),  # 250ms hole
    ]
    plan = _plan([_seg(1, "video", 1, "media://a.mp4", 0, 2250, 0)],
                 musics=musics, total_ms=2250)
    fc = _fc(compile_assembly_plan_to_ffmpeg(
        plan, _media_map(tmp_path, plan), tmp_path / "o.mp4", fill_gaps=True))
    assert "gapf_m1_1" in fc and "end=0.250000" in fc


def test_fill_gaps_xfade_after_filler_offset_includes_gap(tmp_path):
    videos = [
        _seg(1, "video", 1, "media://a.mp4", 0, 1000, 0),
        _seg(2, "video", 1, "media://b.mp4", 0, 1000, 1500, transition="fade", tms=400),
    ]
    plan = _plan(videos, total_ms=2500)
    fc = _fc(compile_assembly_plan_to_ffmpeg(
        plan, _media_map(tmp_path, plan), tmp_path / "o.mp4", fill_gaps=True))
    assert "xfade=transition=fade:duration=0.400000:offset=1.100000" in fc


def test_fill_gaps_deterministic(tmp_path):
    plan = _plan(_gap_videos(500), total_ms=2500)
    m = _media_map(tmp_path, plan)
    assert compile_assembly_plan_to_ffmpeg(
        plan, m, tmp_path / "o.mp4", fill_gaps=True) == \
        compile_assembly_plan_to_ffmpeg(plan, m, tmp_path / "o.mp4", fill_gaps=True)


# ---------------------------------------------------------------------------
# MCP assembly_render 181 秒閘門（handler 層，render 一律 mock）
# ---------------------------------------------------------------------------

@pytest.fixture()
async def session_factory(tmp_path):
    engine = create_async_engine(
        f"sqlite+aiosqlite:///{(tmp_path / 'g5.db').as_posix()}", future=True)
    Session = async_sessionmaker(engine, expire_on_commit=False, class_=AsyncSession)
    yield Session
    await engine.dispose()


async def _rpc(Session, args, render_mock):
    auth = McpAuthContext(principal_id="g5", allowed_project_ids=frozenset({101}),
                          allow_write=True, allow_generate=None)
    db = Session()
    try:
        server = _build_agent_mcp_server(db, frozenset({101}), actor_id=7)
        return await server.handle_jsonrpc(
            auth, {"jsonrpc": "2.0", "id": 1, "method": "tools/call",
                   "params": {"name": "assembly_render", "arguments": args}})
    finally:
        await db.close()


def _args(**over):
    base = {"project_id": 101, "plan": {"video_segments": []}, "output_path": "out.mp4",
            "shots": [{"duration": 100}, {"duration": 90}, {"duration": 1}]}  # 191s
    base.update(over)
    return base


# 真簽名 mock：keyword-only 白名單即 render_assembly_plan_with_ffmpeg 的真實參數，
# 未知 kwargs（如 render_mp4）一律 TypeError——不讓 MagicMock 隱藏 kwargs 語意。
_RENDER_KWARGS = frozenset({
    "ffmpeg_binary", "timeout_sec", "target_width", "target_height",
    "target_fps", "burn_subtitles", "subtitle_path", "fill_gaps",
})


@pytest.fixture()
def render_mock(monkeypatch):
    calls: list[tuple] = []

    def _fake(plan, output_path, **kwargs):
        unknown = set(kwargs) - _RENDER_KWARGS
        if unknown:
            raise TypeError(
                f"render_assembly_plan_with_ffmpeg() got unexpected keyword "
                f"arguments {sorted(unknown)}")
        calls.append((plan, output_path, kwargs))
        return {"status": "rendered"}

    monkeypatch.setattr(
        "app.services.ffmpeg_plan_compiler.render_assembly_plan_with_ffmpeg", _fake)
    _fake.calls = calls  # type: ignore[attr-defined]
    return _fake


async def test_mcp_gate_below_181_rejected_render_not_called(session_factory, render_mock):
    resp = await _rpc(session_factory,
                      _args(shots=[{"duration": 100}, {"duration": 80}]), render_mock)
    assert "error" in resp and "PREPROD_TOTAL_LENGTH_INSUFFICIENT" in resp["error"]["message"]
    assert render_mock.calls == []


async def test_mcp_gate_exactly_181_passes(session_factory, render_mock):
    resp = await _rpc(session_factory,
                      _args(shots=[{"duration": 100}, {"duration": 81}]), render_mock)
    assert "error" not in resp, resp
    assert len(render_mock.calls) == 1


async def test_mcp_gate_derives_from_plan_video_segments(session_factory, render_mock):
    plan = {"video_segments": [{"duration_ms": 100_000}, {"duration_ms": 81_000}]}
    resp = await _rpc(session_factory, _args(plan=plan, shots=None), render_mock)
    assert "error" not in resp, resp
    resp2 = await _rpc(session_factory, _args(plan={"video_segments": [{"duration_ms": 100_000}]}, shots=None), render_mock)
    assert "PREPROD_TOTAL_LENGTH_INSUFFICIENT" in resp2["error"]["message"]


async def test_mcp_gate_missing_shots_fail_closed(session_factory, render_mock):
    resp = await _rpc(session_factory, _args(plan={}, shots=None), render_mock)
    assert "PREPROD_TOTAL_LENGTH_INVALID" in resp["error"]["message"]
    assert render_mock.calls == []


async def test_mcp_gate_nan_and_zero_duration_fail_closed(session_factory, render_mock):
    for bad in ([{"duration": float("nan")}], [{"duration": 0}], [{"duration": -5}]):
        resp = await _rpc(session_factory, _args(shots=bad), render_mock)
        assert "PREPROD_TOTAL_LENGTH_INVALID" in resp["error"]["message"], resp
    assert render_mock.calls == []


async def test_mcp_gate_kwargs_shots_and_render_mp4_false_bypass(session_factory, render_mock):
    # kwargs 內的 shots 仍可用來推導時長（10s < 181 拒），但 kwargs.render_mp4
    # 不得繞過閘門（P1：此前寫成 bypass 預期行為，現改斷言拒絕）。
    resp = await _rpc(session_factory, _args(shots=None, kwargs={"shots": [{"duration": 10}]}), render_mock)
    assert "PREPROD_TOTAL_LENGTH_INSUFFICIENT" in resp["error"]["message"]
    resp2 = await _rpc(session_factory,
                       _args(shots=[{"duration": 10}], kwargs={"render_mp4": False}), render_mock)
    assert "PREPROD_TOTAL_LENGTH_INSUFFICIENT" in resp2["error"]["message"], resp2
    assert render_mock.calls == []


@pytest.mark.parametrize("flag", [0, None, "false", False, 1, "true"])
async def test_mcp_gate_render_mp4_never_bypasses(session_factory, render_mock, flag):
    # 頂層與 kwargs 的 render_mp4 一律不影響閘門：10s 必拒，且 render 不被呼叫。
    for kwargs in (None, {"render_mp4": flag}):
        args = _args(shots=[{"duration": 10}], render_mp4=flag)
        if kwargs is not None:
            args["kwargs"] = kwargs
        resp = await _rpc(session_factory, args, render_mock)
        assert "PREPROD_TOTAL_LENGTH_INSUFFICIENT" in resp["error"]["message"], (flag, resp)
    assert render_mock.calls == []
    # ≥181 秒時旗標亦不干擾：正常通過。
    resp = await _rpc(session_factory, _args(shots=[{"duration": 181}], render_mp4=False), render_mock)
    assert "error" not in resp, resp
    assert len(render_mock.calls) == 1


def test_gate_helper_direct_codes():
    with pytest.raises(ValueError, match="PREPROD_TOTAL_LENGTH_INSUFFICIENT"):
        _assembly_render_preprod_gate({"shots": [{"duration": 180}]})
    with pytest.raises(ValueError, match="PREPROD_TOTAL_LENGTH_INVALID"):
        _assembly_render_preprod_gate({"shots": [{"duration": float("inf")}]})
    with pytest.raises(ValueError, match="PREPROD_TOTAL_LENGTH_INVALID"):
        _assembly_render_preprod_gate({})
    _assembly_render_preprod_gate({"shots": [{"duration": 181}]})  # no raise
    # render_mp4（頂層/kwargs，任意型別）不得繞過閘門。
    for flag in (0, None, "false", False, 1):
        with pytest.raises(ValueError, match="PREPROD_TOTAL_LENGTH_INSUFFICIENT"):
            _assembly_render_preprod_gate({"shots": [{"duration": 1}], "render_mp4": flag})
        with pytest.raises(ValueError, match="PREPROD_TOTAL_LENGTH_INSUFFICIENT"):
            _assembly_render_preprod_gate(
                {"shots": [{"duration": 1}], "kwargs": {"render_mp4": flag}})
