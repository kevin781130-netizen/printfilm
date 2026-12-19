"""長篇劇情接力＋9 圖角色一致性單元測試（接力、斷鏈 fail-closed、9 圖上限與
超限拒絕、slot 映射、task_type 切換、video_gate 防禦包裝）。"""

from __future__ import annotations

import os

import pytest

from app.services.longstory_pipeline import (
    RelayChainError,
    SegmentRecord,
    build_chain_graph,
    build_ref_slots,
    build_tail_frame_command,
    context_slot,
    gate_acquire,
    gate_is_busy,
    gate_release,
    plan_reference_inputs,
    prompt_has_dialogue,
    require_previous_context,
    resolve_segment_mode,
    select_task_type,
    strip_audio_refs,
)
from app.services.media_ref_limits import MAX_REFERENCE_IMAGES


# ---------------------------------------------------------------- context slot


def test_context_slot_path_contract():
    assert context_slot("proj1", 1) == "h3_context/longstory/proj1/clip_00001.safetensors"
    assert context_slot("A_b-C9", 42) == "h3_context/longstory/A_b-C9/clip_00042.safetensors"


@pytest.mark.parametrize("bad", ["", "a/b", "a\\b", "a b", "a.b", None, 5])
def test_context_slot_rejects_bad_project_id(bad):
    with pytest.raises(ValueError):
        context_slot(bad, 1)


@pytest.mark.parametrize("bad", [0, -1, None, 1.5, True, "1"])
def test_context_slot_rejects_bad_index(bad):
    with pytest.raises(ValueError):
        context_slot("proj1", bad)


# ---------------------------------------------------------------- segment mode


def test_resolve_segment_mode():
    assert resolve_segment_mode(index=1, has_previous=False) == "multi_reference"
    assert resolve_segment_mode(index=2, has_previous=True) == "chain"
    assert resolve_segment_mode(index=3, has_previous=True, tail_first=True) == "tail_first"
    with pytest.raises(ValueError):
        resolve_segment_mode(index=0, has_previous=False)


# ---------------------------------------------------------------- chain relay


def _project_with_segment(index, *, video=None, context_path=None, context_mtime_ns=None):
    return {"id": "proj1", "segments": [
        {"index": index, "mode": "chain", "video_path": video,
         "context_path": context_path, "context_mtime_ns": context_mtime_ns}
    ]}


def test_require_previous_context_passes_when_cache_matches(tmp_path):
    slot = context_slot("proj1", 1)
    full = tmp_path / slot
    full.parent.mkdir(parents=True)
    full.write_bytes(b"latent")
    mtime = os.stat(full).st_mtime_ns
    project = _project_with_segment(1, video="seg1.mp4", context_path=slot, context_mtime_ns=mtime)
    assert require_previous_context(project, 2, str(tmp_path)) == slot


def test_require_previous_context_fails_closed_when_mtime_drifts(tmp_path):
    slot = context_slot("proj1", 1)
    full = tmp_path / slot
    full.parent.mkdir(parents=True)
    full.write_bytes(b"latent")
    project = _project_with_segment(1, video="seg1.mp4", context_path=slot, context_mtime_ns=1)
    with pytest.raises(RelayChainError, match="接龙缓存和当前视频对不上了"):
        require_previous_context(project, 2, str(tmp_path))


def test_require_previous_context_fails_closed_when_missing(tmp_path):
    project = _project_with_segment(1, video=None)
    with pytest.raises(RelayChainError, match="第 0 段还没有可用的成片".replace("0", "1")):
        require_previous_context(project, 2, str(tmp_path))


def test_require_previous_context_first_segment_needs_no_gate():
    project = {"id": "proj1", "segments": []}
    # index<2（首段）不適用接力檢查。
    with pytest.raises(ValueError):
        require_previous_context(project, 1, "/tmp")
    with pytest.raises(ValueError):
        require_previous_context({"id": "bad id"}, 2, "/tmp")


def test_require_previous_context_accepts_explicit_previous_record(tmp_path):
    slot = context_slot("proj1", 1)
    full = tmp_path / slot
    full.parent.mkdir(parents=True)
    full.write_bytes(b"latent")
    record = SegmentRecord(index=1, mode="chain", video_path="seg1.mp4", context_path=slot,
                           context_mtime_ns=os.stat(full).st_mtime_ns)
    assert require_previous_context({"id": "proj1"}, 2, str(tmp_path), previous=record) == slot


def test_chain_graph_wiring_contract():
    graph = build_chain_graph("proj1", index=3, mode="chain")
    nodes = graph["nodes"]
    assert graph["previous_context_slot"] == "h3_context/longstory/proj1/clip_00002.safetensors"
    assert graph["context_slot"] == "h3_context/longstory/proj1/clip_00003.safetensors"
    load = nodes["200"]
    assert load["latent_path"] == graph["previous_context_slot"] and load["clip_index"] == 2
    motion = nodes["201"]
    assert motion["context_latent"] == ["200", 0]
    assert motion["context_length"] == "22" and motion["audio_context_length"] == 24
    trim = nodes["202"]
    assert trim["trim_frames"] == ["201", 1] and trim["match_tail"] is True
    assert nodes["203"]["clip_index"] == 3
    assert graph["audio_save"]["node"] == "910"
    assert graph["audio_save"]["filename_prefix"] == "h3_context/longstory/proj1/audio_003"
    assert graph["tail_frame_node"] is None


def test_tail_first_and_multi_reference_graph():
    tail = build_chain_graph("proj1", index=2, mode="tail_first",
                             previous=SegmentRecord(index=1, mode="chain", video_path="seg1.mp4"))
    assert tail["tail_frame_node"]["node"] == "939" and tail["tail_frame_node"]["image"] == "seg1.mp4"
    assert tail["nodes"] == {} and tail["audio_save"] is None
    assert tail["context_slot"].endswith("clip_00002.safetensors")

    solo = build_chain_graph("proj1", index=1, mode="multi_reference")
    assert solo["previous_context_slot"] is None and solo["nodes"] == {}
    with pytest.raises(RelayChainError):
        build_chain_graph("proj1", index=1, mode="nope")


# ---------------------------------------------------------------- 9 圖鎖定


def _ref(path, slot, kind="image"):
    return {"kind": kind, "slot": slot, "label": f"ref{slot}", "path": path, "name": os.path.basename(path)}


def test_ref_slots_within_limit_and_ordered():
    refs = [_ref(f"/tmp/r{i}.png", i) for i in range(MAX_REFERENCE_IMAGES)]
    slots = build_ref_slots(refs)
    assert [s["slot"] for s in slots if s["kind"] == "image"] == list(range(9))
    assert [s["name"] for s in slots][0] == "r0.png"


def test_ref_slots_reject_over_limit():
    refs = [_ref(f"/tmp/r{i}.png", i) for i in range(MAX_REFERENCE_IMAGES + 1)]
    with pytest.raises(ValueError, match="參考图最多 9 张"):
        build_ref_slots(refs)


def test_ref_slots_reject_bad_ext_and_duplicate_slot():
    with pytest.raises(ValueError, match="不支援的參考圖副檔名"):
        build_ref_slots([_ref("/tmp/a.gif", 0)])
    with pytest.raises(ValueError, match="不支援的音色副檔名"):
        build_ref_slots([{"kind": "audio", "slot": 0, "path": "/tmp/a.txt"}])
    with pytest.raises(ValueError, match="重複"):
        build_ref_slots([_ref("/tmp/a.png", 0), _ref("/tmp/b.png", 0)])
    with pytest.raises(ValueError, match="slot 非法"):
        build_ref_slots([_ref("/tmp/a.png", -1)])
    with pytest.raises(TypeError):
        build_ref_slots(["not-a-dict"])


def test_plan_reference_inputs_slot_mapping():
    images = [_ref(f"/tmp/r{i}.png", i) for i in range(5)]
    audios = [_ref(f"/tmp/v{i}.wav", i, kind="audio") for i in range(2)]
    plan = plan_reference_inputs(images + audios, prompt="<d>[zh] 台詞</d>")
    # slot 0-2 → nodes 137/142/143；position 3,4 → 自建 LoadImage 893/894。
    assert plan["nodes"]["137"]["image"] == "/tmp/r0.png"
    assert plan["nodes"]["142"]["image"] == "/tmp/r1.png"
    assert plan["nodes"]["143"]["image"] == "/tmp/r2.png"
    assert plan["nodes"]["893"]["image"] == "/tmp/r3.png"
    assert plan["nodes"]["894"]["image"] == "/tmp/r4.png"
    assert plan["nodes"]["880"]["audio"] == "/tmp/v0.wav"
    assert plan["nodes"]["881"]["audio"] == "/tmp/v1.wav"
    assert plan["task_type"] == "Ref2VA"
    assert plan["ref_images"]["ref_images.ref_image_4"] == "/tmp/r4.png"
    assert plan["dropped_nodes"] == []
    assert plan["first_frame"] is None


def test_plan_reference_inputs_drops_unused_fixed_slots():
    plan = plan_reference_inputs([_ref("/tmp/only.png", 0)], prompt="無台詞")
    assert plan["task_type"] == "Ref2VA"
    assert plan["dropped_nodes"] == [142, 143]
    assert "880" not in plan["nodes"] and plan["ref_audios"] == {}


def test_plan_reference_inputs_t2va_without_refs():
    plan = plan_reference_inputs([], prompt="純文字")
    assert plan["task_type"] == "T2VA" and plan["ref_images"] == {} and plan["nodes"] == {}


def test_plan_reference_inputs_tail_first_clears_everything():
    refs = [_ref("/tmp/r0.png", 0), _ref("/tmp/v0.wav", 0, kind="audio")]
    plan = plan_reference_inputs(refs, prompt="<d>[zh] 台詞</d>", tail_first=True)
    assert plan["task_type"] == "I2VA"
    assert plan["ref_images"] == {} and plan["ref_audios"] == {} and plan["nodes"] == {}
    assert plan["first_frame"] == ["939", 0]


def test_task_type_and_dialogue_helpers():
    assert select_task_type(has_images=False, has_audios=False) == "T2VA"
    assert select_task_type(has_images=True, has_audios=False) == "Ref2VA"
    assert select_task_type(has_images=False, has_audios=True) == "Ref2VA"
    assert prompt_has_dialogue("<d>[zh] 嗨</d>") is True
    assert prompt_has_dialogue("沒有台詞") is False
    assert strip_audio_refs("前<audio_ref id=1/>後") == "前後"
    assert strip_audio_refs("a<audio_ref>x</audio_ref>b") == "ab"


def test_tail_frame_command_contract():
    argv = build_tail_frame_command("in.mp4", "out.png")
    assert argv[:6] == ["ffmpeg", "-y", "-v", "error", "-sseof", "-0.20"]
    assert "-frames:v" in argv and argv[-3:] == ["-q:v", "2", "out.png"]
    with pytest.raises(ValueError):
        build_tail_frame_command("", "out.png")


# ---------------------------------------------------------------- gate 包裝


class _GoodGate:
    def __init__(self):
        self.idle = True
        self.acquired = 0
        self.released = 0

    def acquire(self, timeout=None):
        if not self.idle:
            return False
        self.idle = False
        self.acquired += 1
        return True

    def release(self):
        self.idle = True
        self.released += 1


class _BrokenGate(_GoodGate):
    """模擬正被修復中的 video_gate：release 參照缺欄位。"""

    def release(self):
        raise AttributeError("_queue")


def test_gate_wrappers_with_healthy_gate():
    gate = _GoodGate()
    assert gate_acquire(gate) is True
    assert gate_is_busy(gate) is True
    assert gate_acquire(gate) is False  # 單卡互斥
    gate_release(gate)
    assert gate_is_busy(gate) is False and gate.released == 1


def test_gate_wrappers_with_broken_gate_do_not_leak():
    gate = _BrokenGate()
    assert gate_acquire(gate) is True
    state = gate.__dict__
    # 手動補上被參照的狀態槽，驗證包裝仍可安全重置（不拋例外、不留忙線）。
    gate._state = type("S", (), {"idle": False, "active_task": "x", "queue": []})()
    gate_release(gate)
    assert gate_is_busy(gate) is False


def test_gate_acquire_fails_closed_on_defect():
    class _Exploding:
        def acquire(self, timeout=None):
            raise RuntimeError("acquire broken")

        def release(self):
            raise RuntimeError("release broken")

    exploding = _Exploding()
    assert gate_acquire(exploding) is False
    gate_release(exploding)  # 不得拋例外
    assert gate_is_busy(exploding) is False