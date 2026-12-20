"""G3 S1 L1 首幀生成器測試——全程假 executor／假 gate／假 gpu_lock，不觸碰 RTX 5090/ComfyUI。"""
from __future__ import annotations

import contextlib
import hashlib
import struct
import zlib
from pathlib import Path

import pytest
from PIL import Image

from app.services.first_frame_generator import (
    MAX_IMAGE_BYTES, FirstFrameAdapter, FirstFrameError, build_workflow, detect_image_format)


def _png(w=64, h=36) -> bytes:
    def chunk(t, d):
        c = struct.pack(">I", len(d)) + t + d
        return c + struct.pack(">I", zlib.crc32(t + d) & 0xFFFFFFFF)
    raw = b"".join(b"\x00" + b"\x10\x20\x30" * w for _ in range(h))
    return (b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack(">IIBBBBB", w, h, 8, 2, 0, 0, 0))
            + chunk(b"IDAT", zlib.compress(raw)) + chunk(b"IEND", b""))


READY = {"image_edit_model": "qwen/m.safetensors", "image_edit_encoder": "qwen/e.safetensors",
         "image_edit_vae": "qwen/v.safetensors", "image_edit_family": "qwen_edit_plus"}


class FakeExecutor:
    def __init__(self, image=None, status=None, history_calls_before_done=0):
        self.image = _png() if image is None else image
        self.status = status or {"completed": True, "status_str": "success"}
        self.calls = []
        self.graphs = []
        self.pending = history_calls_before_done

    def upload_image(self, data, filename):
        self.calls.append("upload"); return "up_" + filename

    def submit_prompt(self, graph, client_id):
        self.calls.append("submit"); self.graphs.append(graph); return "pid1"

    def get_history(self, pid):
        self.calls.append("history")
        if self.pending > 0:
            self.pending -= 1
            return {}
        return {"status": self.status, "outputs": {"9": {"images": [{"filename": "a.png"}]}}}

    def get_image(self, info):
        self.calls.append("get_image"); return self.image

    def interrupt(self, pid): self.calls.append("interrupt")
    def delete_queue(self, pid): self.calls.append("delete_queue")
    def free_memory(self): self.calls.append("free_memory")


class FakeGate:
    def __init__(self, refuse=None):
        self.refuse, self.entered, self.exited = refuse, 0, 0

    @contextlib.contextmanager
    def slot(self, cancel_check=None, task=None, timeout=None):
        if self.refuse:
            raise RuntimeError(self.refuse)
        self.entered += 1
        try:
            yield
        finally:
            self.exited += 1


class FakeLock:
    def __init__(self): self.events = []; self.ttls = []
    def acquire(self, task, ttl): self.events.append(("acquire", task)); self.ttls.append(ttl)
    def release(self, task): self.events.append(("release", task))


@pytest.fixture
def env(tmp_path):
    ref = tmp_path / "ref.png"
    Image.new("RGB", (32, 32), (1, 2, 3)).save(ref)
    return tmp_path, ref


def make(tmp_path, executor=None, gate=None, lock=None, settings=None):
    a = FirstFrameAdapter(gate=gate or FakeGate(), executor=executor or FakeExecutor(),
                          settings=READY if settings is None else settings,
                          gpu_lock=lock or FakeLock(), static_root=tmp_path / "static")
    a.poll_interval = 0
    return a


def gen(a, ref, **kw):
    args = dict(project_id=7, shot_id="s1", prompt="a cat", reference_paths=[ref], aspect_ratio="16:9",
                seed=5, client_request_id="req1")
    args.update(kw)
    return a.generate(**args)


def test_generate_writes_confined_png_with_correct_sha_and_size(env):
    tmp, ref = env
    data = _png(64, 36)
    out = gen(make(tmp, FakeExecutor(image=data)), ref)
    p = Path(out["png_path"])
    assert p.read_bytes() == data
    assert out["sha256"] == hashlib.sha256(data).hexdigest()
    assert (out["width"], out["height"]) == (64, 36)
    assert (tmp / "static" / "generated" / "p7" / "first_frames" / "s1") in p.parents
    assert out["generated_at"] > 0


def test_workflow_is_qwen_only_denoise_one_with_reference(env):
    tmp, ref = env
    ex = FakeExecutor()
    gen(make(tmp, ex), ref)
    g = ex.graphs[0]
    assert g["sample"]["inputs"]["denoise"] == 1.0
    assert g["reference_0"]["class_type"] == "LoadImage"
    assert g["condition"]["class_type"] == "TextEncodeQwenImageEditPlus"
    with pytest.raises(FirstFrameError) as e:
        build_workflow({**READY, "image_edit_family": "local_moss"}, "p", [], "16:9", 1)
    assert e.value.code == "UNKNOWN_EDIT_FAMILY"


def test_oversize_and_bad_magic_rejected_and_nothing_written(env):
    tmp, ref = env
    big = _png() + b"\0" * (MAX_IMAGE_BYTES + 1)
    with pytest.raises(FirstFrameError) as e:
        gen(make(tmp, FakeExecutor(image=big)), ref)
    assert (e.value.code, e.value.status) == ("IMAGE_TOO_LARGE", 422)
    with pytest.raises(FirstFrameError) as e:
        gen(make(tmp, FakeExecutor(image=b"NOTANIMAGE" * 10)), ref)
    assert (e.value.code, e.value.status) == ("UNSUPPORTED_IMAGE_FORMAT", 422)
    assert not list((tmp / "static").rglob("*.png"))
    assert detect_image_format(b"\xff\xd8\xff" + b"\0" * 20) == ("jpg", "image/jpeg")


def test_jpeg_bytes_rejected_since_output_is_png(env):
    tmp, ref = env
    with pytest.raises(FirstFrameError) as e:
        gen(make(tmp, FakeExecutor(image=b"\xff\xd8\xff" + b"\0" * 40)), ref)
    assert e.value.code == "UNSUPPORTED_IMAGE_FORMAT"


def test_gate_refused_means_no_execution_and_no_gpu_lock(env):
    tmp, ref = env
    ex, lock = FakeExecutor(), FakeLock()
    with pytest.raises(FirstFrameError) as e:
        gen(make(tmp, ex, FakeGate(refuse="無法取得 video_gate 名額"), lock), ref)
    assert (e.value.code, e.value.status) == ("FIRST_FRAME_IN_FLIGHT", 409)
    assert ex.calls == [] and lock.events == []


def test_cancel_releases_gate_and_lock_and_interrupts(env):
    tmp, ref = env
    ex = FakeExecutor(history_calls_before_done=5)
    gate, lock = FakeGate(), FakeLock()
    flag = {"n": 0}

    def cancel():
        flag["n"] += 1
        return ex.calls.count("history") >= 1

    with pytest.raises(FirstFrameError) as e:
        gen(make(tmp, ex, gate, lock), ref, cancel_check=cancel)
    assert e.value.code == "FIRST_FRAME_CANCELLED"
    assert gate.entered == gate.exited == 1
    assert [x[0] for x in lock.events] == ["acquire", "release"]
    assert "interrupt" in ex.calls and "free_memory" in ex.calls
    assert not list((tmp / "static").rglob("*.png"))


def test_gate_cancel_runtimeerror_maps_to_cancelled(env):
    tmp, ref = env
    with pytest.raises(FirstFrameError) as e:
        gen(make(tmp, gate=FakeGate(refuse="任務已取消")), ref)
    assert e.value.code == "FIRST_FRAME_CANCELLED"


def test_same_client_request_id_is_idempotent(env):
    tmp, ref = env
    ex, lock = FakeExecutor(), FakeLock()
    a = make(tmp, ex, None, lock)
    first = gen(a, ref)
    n_calls, n_lock = len(ex.calls), len(lock.events)
    second = gen(a, ref)
    assert second["sha256"] == first["sha256"] and second["png_path"] == first["png_path"]
    assert len(ex.calls) == n_calls and len(lock.events) == n_lock  # 無第二次 GPU 執行


def test_model_not_configured_is_503_and_no_execution(env):
    tmp, ref = env
    ex = FakeExecutor()
    with pytest.raises(FirstFrameError) as e:
        gen(make(tmp, ex, settings={"image_edit_model": "m"}), ref)
    assert (e.value.code, e.value.status) == ("FIRST_FRAME_MODEL_NOT_READY", 503)
    assert ex.calls == []


@pytest.mark.parametrize("status", [{"completed": False, "status_str": "success"},
                                     {"completed": True, "status_str": "weird"},
                                     {"completed": True}])
def test_missing_terminal_proof_rejected(env, status):
    tmp, ref = env
    with pytest.raises(FirstFrameError) as e:
        gen(make(tmp, FakeExecutor(status=status)), ref)
    assert e.value.code == "EXECUTION_TERMINATION_UNCONFIRMED"
    assert not list((tmp / "static").rglob("*.png"))


def test_timeout_is_504_and_lock_released(env):
    tmp, ref = env
    lock = FakeLock()
    with pytest.raises(FirstFrameError) as e:
        gen(make(tmp, FakeExecutor(history_calls_before_done=10 ** 9), None, lock), ref, deadline_seconds=0)
    assert (e.value.code, e.value.status) == ("FIRST_FRAME_TIMEOUT", 504)
    assert [x[0] for x in lock.events] == ["acquire", "release"]


def test_missing_reference_fails_closed_before_gpu(env):
    tmp, ref = env
    ex = FakeExecutor()
    with pytest.raises(FirstFrameError):
        gen(make(tmp, ex), ref, reference_paths=[ref, tmp / "gone.png"])
    assert ex.calls == []


def test_reference_limit(env):
    tmp, ref = env
    with pytest.raises(FirstFrameError) as e:
        gen(make(tmp, settings={**READY, "image_reference_limit": 1}), ref, reference_paths=[ref, ref])
    assert e.value.code == "REFERENCE_LIMIT_EXCEEDED"


@pytest.mark.parametrize("bad", ["../x", "a/b", "..", "a\\b", ""])
def test_path_traversal_ids_rejected(env, bad):
    tmp, ref = env
    with pytest.raises(FirstFrameError) as e:
        gen(make(tmp), ref, shot_id=bad)
    assert e.value.code == "PATH_OUTSIDE_PROJECT"
    with pytest.raises(FirstFrameError):
        gen(make(tmp), ref, client_request_id=bad or "..")


def test_lock_release_failure_surfaces_when_otherwise_ok(env):
    tmp, ref = env

    class BadRelease(FakeLock):
        def release(self, task):
            raise FirstFrameError("GPU_LOCK_RELEASE_FAILED", "x")
    with pytest.raises(FirstFrameError) as e:
        gen(make(tmp, lock=BadRelease()), ref)
    assert e.value.code == "GPU_LOCK_RELEASE_FAILED"


class MutexModel:
    """模擬 gpu_mutex 語意：單鎖；同 task 重入＝續約；他 task 持有＝GPU_LOCK_BUSY；release 須 task 相符。"""
    def __init__(self): self.holder = None; self.events = []; self.renewals = 0
    def acquire(self, task, ttl):
        if self.holder is not None and self.holder != task:
            raise FirstFrameError("GPU_LOCK_BUSY", "held")
        if self.holder == task:
            self.renewals += 1
        self.holder = task; self.events.append(("acquire", task))
    def release(self, task):
        if self.holder != task:
            raise FirstFrameError("GPU_LOCK_RELEASE_FAILED", "not holder")
        self.holder = None; self.events.append(("release", task))


def test_task_label_includes_client_request_id_and_ttl_is_deadline_plus_60(env):
    tmp, ref = env
    lock = FakeLock()
    gen(make(tmp, lock=lock), ref, client_request_id="reqA", deadline_seconds=123)
    assert lock.events[0] == ("acquire", "first-frame:s1:reqA")
    assert lock.events[1] == ("release", "first-frame:s1:reqA")
    assert lock.ttls == [183]


def test_different_request_ids_same_shot_do_not_renew_each_other_and_release_only_own(env):
    tmp, ref = env
    mutex = MutexModel()
    gate = FakeGate()
    inner = {}

    class ReentrantExec(FakeExecutor):
        def submit_prompt(self, graph, client_id):
            # request A 執行中，同 shot 另一 request B 進場（gate 為非阻塞假物件，模擬多 worker）
            if "err" not in inner and "done" not in inner:
                inner["done"] = True
                try:
                    gen(make(tmp, FakeExecutor(), gate, mutex), ref, client_request_id="reqB")
                except FirstFrameError as e:
                    inner["err"] = e.code
            return super().submit_prompt(graph, client_id)

    gen(make(tmp, ReentrantExec(), gate, mutex), ref, client_request_id="reqA")
    assert inner["err"] == "GPU_LOCK_BUSY"          # B 不可重入/續約 A 的鎖
    assert mutex.renewals == 0
    assert mutex.events == [("acquire", "first-frame:s1:reqA"), ("release", "first-frame:s1:reqA")]
    assert mutex.holder is None                     # A 釋放自己的鎖；B 失敗未釋放任何鎖
    assert not (tmp / "static" / "generated" / "p7" / "first_frames" / "s1" / "reqB.png").exists()
