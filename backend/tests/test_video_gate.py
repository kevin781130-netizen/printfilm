"""Unit tests for video_gate: single-card strict mutex.

Assertions:
- 單卡嚴格互斥（max_concurrency=1），佔用時第二個執行緒只能排隊
- acquire(timeout=...) 真的阻塞等待；釋放後取得回 True、逾時回 False（fail-closed）
- release() 零 AttributeError、喚醒排隊任務並更新 queue_depth
- 取消 / 例外時立即釋放門檻，不死鎖、不泄漏名額
- get_status() / get_video_gate_status() 狀態準確
"""

import threading
import time

import pytest

from app.services.video_gate import (
    AdaptiveGate,
    GateProfile,
    GateState,
    VideoGate,
    get_video_gate_status,
    video_gate,
)


def _make_gate(name: str = "test_gate") -> AdaptiveGate:
    """建立一個單卡嚴格互斥的測試用 gate（與 production 設定相同）。"""
    return AdaptiveGate(name, GateProfile(initial=1, maximum=1, minimum=1, grow_by=1, grow_every=1))


@pytest.fixture()
def gate():
    """每個測試獨享一顆 gate，結束時確保釋放，避免名額泄漏。"""
    instance = _make_gate()
    try:
        yield instance
    finally:
        instance.release()


def _wait_until(predicate, timeout: float = 3.0, interval: float = 0.01) -> bool:
    """等待條件成立（最多 timeout 秒），回傳是否成立。"""
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if predicate():
            return True
        time.sleep(interval)
    return bool(predicate())


# ── 1. 基本狀態與 acquire/release ─────────────────────────────────────────
class TestVideoGateBasic:
    def test_initial_state_is_idle(self, gate):
        """新建立的 gate 預設為 idle，active_task 為 None。"""
        status = gate.get_status()
        assert status["idle"] is True
        assert status["active_task"] is None
        assert status["current_task"] is None
        assert status["max_concurrency"] == 1
        assert status["queue_depth"] == 0
        assert status["queued_tasks"] == []

    def test_acquire_marks_busy_and_sets_active_task(self, gate):
        """acquire 後變非 idle，且 active_task 必須有值（供狀態列顯示）。"""
        assert gate.acquire(timeout=None) is True
        status = gate.get_status()
        assert status["idle"] is False
        assert status["active_task"] is not None
        assert status["current_task"] == status["active_task"]

        gate.release()
        status = gate.get_status()
        assert status["idle"] is True
        assert status["active_task"] is None
        assert status["current_task"] is None

    def test_acquire_with_explicit_task_label(self, gate):
        """acquire(task=...) 可指定任務名，狀態欄位需正確回傳。"""
        assert gate.acquire(timeout=None, task="video-42") is True
        status = gate.get_status()
        assert status["active_task"] == "video-42"
        assert status["current_task"] == "video-42"
        gate.release()

    def test_release_without_acquire_is_safe(self, gate):
        """未佔用時 release() 不得拋例外（冪等、fail-safe）。"""
        gate.release()
        gate.release()
        assert gate.get_status()["idle"] is True
        assert gate.get_status()["queue_depth"] == 0

    def test_gate_state_dataclass_contract(self, gate):
        """GateState 結構維持原樣（max_concurrency / idle / active_task / queue）。"""
        state = gate._state
        assert isinstance(state, GateState)
        assert state.max_concurrency == 1
        assert state.idle is True
        assert state.active_task is None
        assert list(state.queue) == []


# ── 2. 逾時 fail-closed 與阻塞等待 ─────────────────────────────────────────
class TestVideoGateTimeout:
    def test_timeout_zero_returns_false_when_busy(self, gate):
        """已被佔用時，timeout=0 必須立即回 False（不得重複取得）。"""
        assert gate.acquire(timeout=None) is True
        assert gate.acquire(timeout=0) is False
        gate.release()

    def test_timeout_expires_and_returns_false(self, gate):
        """逾時必須真的等待到期限才回 False（不是立即回 False 的假逾時）。"""
        assert gate.acquire(timeout=None) is True
        started = time.monotonic()
        result = gate.acquire(timeout=0.25)
        elapsed = time.monotonic() - started
        assert result is False
        assert elapsed >= 0.2, f"逾時等待過短：{elapsed:.3f}s"
        gate.release()

    def test_timeout_waits_then_acquires_after_release(self, gate):
        """被佔用時 acquire(timeout=N) 應阻塞等待，釋放後取得回 True。"""
        assert gate.acquire(timeout=None) is True

        def releaser():
            time.sleep(0.1)
            gate.release()

        thread = threading.Thread(target=releaser, daemon=True)
        thread.start()

        started = time.monotonic()
        acquired = gate.acquire(timeout=1.0)
        elapsed = time.monotonic() - started
        thread.join(timeout=2)

        assert acquired is True
        assert elapsed >= 0.05, f"未真正阻塞等待：{elapsed:.3f}s"
        status = gate.get_status()
        assert status["idle"] is False
        assert status["active_task"] is not None
        gate.release()


# ── 3. 多執行緒排隊與釋放喚醒 ─────────────────────────────────────────────
class TestVideoGateQueue:
    def test_waiters_are_queued_then_served_exclusively(self, gate):
        """多執行緒排隊：release() 喚醒佇列、逐一取得，絕不重複佔用。"""
        assert gate.acquire(timeout=None) is True

        results = []
        counter = {"active": 0, "max": 0}
        guard = threading.Lock()

        def worker(index: int) -> None:
            acquired = gate.acquire(timeout=5.0)
            with guard:
                results.append((index, acquired))
                if acquired:
                    counter["active"] += 1
                    counter["max"] = max(counter["max"], counter["active"])
            time.sleep(0.02)
            with guard:
                counter["active"] -= 1
            gate.release()

        threads = [threading.Thread(target=worker, args=(i,), daemon=True) for i in range(3)]
        for thread in threads:
            thread.start()

        assert _wait_until(lambda: gate.get_status()["queue_depth"] == 3), \
            f"排隊深度未更新：{gate.get_status()}"
        status = gate.get_status()
        assert len(status["queued_tasks"]) == 3

        gate.release()
        for thread in threads:
            thread.join(timeout=6)

        assert all(not thread.is_alive() for thread in threads), "排隊執行緒未完成"
        assert len(results) == 3
        assert all(acquired for _, acquired in results), f"排隊者未全部取得：{results}"
        assert counter["max"] == 1, f"出現重複佔用：{counter}"
        final = gate.get_status()
        assert final["idle"] is True
        assert final["queue_depth"] == 0
        assert final["queued_tasks"] == []

    def test_release_wakes_single_waiter(self, gate):
        """release() 應喚醒等待者，且 queue_depth 隨等待者进出更新。"""
        assert gate.acquire(timeout=None) is True
        acquired = []

        def waiter():
            acquired.append(gate.acquire(timeout=5.0))

        thread = threading.Thread(target=waiter, daemon=True)
        thread.start()
        assert _wait_until(lambda: gate.get_status()["queue_depth"] == 1)

        gate.release()
        thread.join(timeout=6)
        assert acquired == [True]
        assert gate.get_status()["queue_depth"] == 0
        gate.release()


# ── 4. 狀態結構 ────────────────────────────────────────────────────────────
class TestVideoGateStatus:
    def test_status_structure_and_types(self, gate):
        """status 必須含必要鍵且型別正確。"""
        status = gate.get_status()
        for key in ("name", "max_concurrency", "idle", "active_task", "current_task",
                    "queue_depth", "queued_tasks"):
            assert key in status, f"缺少欄位：{key}"
        assert isinstance(status["idle"], bool)
        assert isinstance(status["max_concurrency"], int)
        assert isinstance(status["queue_depth"], int)
        assert isinstance(status["queued_tasks"], list)
        assert status["max_concurrency"] == 1

    def test_global_status_matches_global_gate(self):
        """get_video_gate_status() 與 video_gate.get_status() 必須一致。"""
        assert get_video_gate_status() == video_gate.get_status()


# ── 5. slot() context manager ─────────────────────────────────────────────
class TestVideoGateSlot:
    def test_slot_acquires_and_releases(self, gate):
        """slot() 進場取得名額、離場釋放。"""
        with gate.slot():
            status = gate.get_status()
            assert status["idle"] is False
            assert status["active_task"] is not None
        status = gate.get_status()
        assert status["idle"] is True
        assert status["active_task"] is None

    def test_slot_releases_on_exception(self, gate):
        """slot() 內拋例外時必須釋放名額（不泄漏、不死鎖）。"""
        with pytest.raises(RuntimeError, match="boom"):
            with gate.slot():
                raise RuntimeError("boom")
        status = gate.get_status()
        assert status["idle"] is True
        assert status["active_task"] is None

    def test_slot_timeout_fails_closed(self, gate):
        """已被佔用時 slot(timeout=...) 必須 fail-closed 拋錯，且不影響原持有者。"""
        assert gate.acquire(timeout=None) is True
        with pytest.raises(RuntimeError, match="無法取得"):
            with gate.slot(timeout=0.2):
                pytest.fail("不應取得名額")
        assert gate.get_status()["idle"] is False
        gate.release()
        assert gate.get_status()["idle"] is True

    def test_slot_cancel_check_before_acquire(self, gate):
        """cancel_check 已為 True 時必須立刻取消，且不佔用名額。"""
        with pytest.raises(RuntimeError, match="任務已取消"):
            with gate.slot(cancel_check=lambda: True):
                pytest.fail("不應進入工作區")
        status = gate.get_status()
        assert status["idle"] is True
        assert status["active_task"] is None

    def test_slot_cancel_check_while_waiting(self, gate):
        """等待期間取消需立即中止等待，且不得釋放別人的名額。"""
        assert gate.acquire(timeout=None) is True
        cancelled = {"flag": False}
        errors = []

        def worker():
            try:
                with gate.slot(cancel_check=lambda: cancelled["flag"]):
                    pytest.fail("不應取得名額")
            except RuntimeError as exc:
                errors.append(str(exc))

        thread = threading.Thread(target=worker, daemon=True)
        thread.start()
        time.sleep(0.1)
        cancelled["flag"] = True
        thread.join(timeout=6)

        assert not thread.is_alive()
        assert errors and "任務已取消" in errors[0]
        assert gate.get_status()["idle"] is False, "取消不得釋放原持有者的名額"
        gate.release()
        assert gate.get_status()["idle"] is True


# ── 6. 單卡 VideoGate 與全域實例 ──────────────────────────────────────────
class TestVideoGateGlobal:
    def test_video_gate_subclass_is_single_card(self):
        """VideoGate 為單卡（max_concurrency=1）的 AdaptiveGate。"""
        instance = VideoGate("video_gate_test")
        assert isinstance(instance, AdaptiveGate)
        assert instance.get_status()["max_concurrency"] == 1
        assert instance.acquire(timeout=None) is True
        assert instance.acquire(timeout=0) is False
        instance.release()
        assert instance.get_status()["idle"] is True

    def test_global_gate_acquire_release(self):
        """全域 video_gate 必須可用於嚴格互斥。"""
        assert video_gate.acquire(timeout=2.0) is True
        status = get_video_gate_status()
        assert status["idle"] is False
        assert status["max_concurrency"] == 1
        assert status["active_task"] is not None
        video_gate.release()
        status = get_video_gate_status()
        assert status["idle"] is True
        assert status["active_task"] is None
