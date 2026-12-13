import pytest

from start_local_uat import environment


@pytest.mark.parametrize("configured,expected", [(None, "300"), ("", "300"), ("420", "420")])
def test_hook_timeout_and_paused_queue(monkeypatch, configured, expected):
    key = "FILMPRINT_ENGINE_HOOK_TIMEOUT_SEC"
    if configured is None:
        monkeypatch.delenv(key, raising=False)
    else:
        monkeypatch.setenv(key, configured)
    env = environment()
    assert env[key] == expected
    assert env["TASK_RUNTIME_ENABLED"] == "false"
