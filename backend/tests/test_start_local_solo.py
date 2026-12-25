"""FP-5b: local Solo launcher must fail closed except on loopback, non-prod,
proxy-free environments. Pure stdlib; no backend imports, no GPU, no server start."""
import importlib.util
import os
import socket
import subprocess
import sys
from pathlib import Path

import pytest

_ROOT = Path(__file__).resolve().parents[2]
_SPEC = importlib.util.spec_from_file_location(
    "start_local_solo", _ROOT / "scripts" / "start_local_solo.py"
)
launcher = importlib.util.module_from_spec(_SPEC)
_SPEC.loader.exec_module(launcher)


def _free_port():
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return sock.getsockname()[1]


def _clean_env(**overrides):
    env = dict(os.environ)
    for key in ("ENV", "FILMPRINT_ENV", "APP_ENV", "ENVIRONMENT", *launcher._PROXY_ENV_KEYS):
        env.pop(key, None)
    env.update(overrides)
    return env


@pytest.mark.parametrize("host", [
    "0.0.0.0", "::", "192.168.1.10", "10.0.0.5", "172.16.0.1", "fe80::1",
    "localhost.evil.com", "evil.com", "example.com", "127.0.0.1.evil.com",
    "0.0.0.0:8000", "192.168.1.10:8000", "", "   ", "localhost:99999",
    "127.0.0.1:8000",  # conflicts with --port below (9000)
])
def test_non_loopback_and_bad_hosts_rejected(host):
    with pytest.raises(launcher.LauncherError):
        launcher.validate(host, 9000, _clean_env())


@pytest.mark.parametrize("host,port", [
    ("127.0.0.1", 8000), ("localhost", 8000), ("::1", 8000),
    ("127.0.0.2", 8000), ("127.0.0.1:8001", 8001), ("localhost:8002", 8002),
    ("[::1]:8003", 8003),
])
def test_loopback_hosts_accepted(host, port):
    hostname, resolved = launcher.validate(host, _free_port() if port == 8000 else port, _clean_env())
    assert hostname in ("127.0.0.1", "localhost", "::1", "127.0.0.2")
    assert resolved >= 1


@pytest.mark.parametrize("key,value", [
    ("ENV", "production"), ("ENV", "Production"), ("FILMPRINT_ENV", "prod"),
    ("APP_ENV", "production"), ("ENVIRONMENT", "prod"),
])
def test_production_environment_rejected(key, value):
    with pytest.raises(launcher.LauncherError):
        launcher.validate("127.0.0.1", _free_port(), _clean_env(**{key: value}))


@pytest.mark.parametrize("key", list(launcher._PROXY_ENV_KEYS))
def test_proxy_configuration_rejected(key):
    with pytest.raises(launcher.LauncherError):
        launcher.validate("127.0.0.1", _free_port(), _clean_env(**{key: "127.0.0.1"}))


def test_port_in_use_rejected():
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        port = sock.getsockname()[1]
        with pytest.raises(launcher.LauncherError):
            launcher.validate("127.0.0.1", port, _clean_env())


def test_build_env_sets_solo_and_safe_defaults():
    env = launcher.build_env(_clean_env(TASK_RUNTIME_ENABLED="true", FILMPRINT_LOCAL_SOLO_MODE="0"))
    assert env["FILMPRINT_LOCAL_SOLO_MODE"] == "1"
    assert env["TASK_RUNTIME_ENABLED"] == "false"


def test_build_env_db_path_parameterised():
    env = launcher.build_env(_clean_env(), db_path="relative/solo.db")
    assert env["DATABASE_URL"].startswith("sqlite+aiosqlite:///")
    assert "relative/solo.db" not in env["DATABASE_URL"] or "solo.db" in env["DATABASE_URL"]


def _run_check(args, env):
    return subprocess.run(
        [sys.executable, str(_ROOT / "scripts" / "start_local_solo.py"), "--check", *args],
        env=env, capture_output=True, text=True, timeout=60,
    )


def test_check_success_exit_zero_and_solo_env():
    result = _run_check(["--host", "127.0.0.1", "--port", str(_free_port())], _clean_env())
    assert result.returncode == 0, result.stderr
    assert "FILMPRINT_LOCAL_SOLO_MODE=1" in result.stdout
    assert "TASK_RUNTIME_ENABLED=false" in result.stdout


@pytest.mark.parametrize("args", [
    ["--host", "0.0.0.0"], ["--host", "::"], ["--host", "localhost.evil.com"],
    ["--host", "192.168.1.10"], ["--host", ""],
])
def test_check_rejects_bad_host_exit_nonzero(args):
    result = _run_check(args, _clean_env())
    assert result.returncode != 0
    assert "error:" in result.stderr


def test_check_rejects_production():
    result = _run_check(["--host", "127.0.0.1", "--port", str(_free_port())],
                        _clean_env(ENV="production"))
    assert result.returncode != 0


def test_check_output_has_no_machine_paths_or_username():
    result = _run_check(["--host", "127.0.0.1", "--port", str(_free_port())], _clean_env())
    assert result.returncode == 0
    for forbidden in ("Users", "C:", _ROOT.as_posix()):
        assert forbidden not in result.stdout + result.stderr
    username = os.environ.get("USERNAME") or os.environ.get("USER")
    if username:
        assert username not in result.stdout + result.stderr
