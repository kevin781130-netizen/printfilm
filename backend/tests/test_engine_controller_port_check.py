"""Runtime 監聽埠預檢（Round 02 H3 根因：Windows 保留連接埠範圍使 sd-server bind 失敗卻以 exit 0 結束）。"""
from __future__ import annotations

import socket

from app.services.engine_controller import check_listen_port_bindable


def _free_port() -> int:
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        return probe.getsockname()[1]


def test_free_port_is_bindable():
    port = _free_port()
    assert check_listen_port_bindable(["sd-server.exe", "--listen-port", str(port)], f"http://127.0.0.1:{port}/v1/models") is None


def test_port_in_use_is_reported_with_a_specific_code():
    with socket.socket() as holder:
        holder.bind(("127.0.0.1", 0))
        holder.listen(1)
        port = holder.getsockname()[1]
        message = check_listen_port_bindable(["sd-server.exe", "--listen-port", str(port)], f"http://127.0.0.1:{port}/v1/models")
    assert message and message.startswith("ENGINE_PORT_IN_USE")


def test_access_denied_bind_is_reported_as_unbindable_reserved_range(monkeypatch):
    class Denied(OSError):
        winerror = 10013

    def deny(self, address):
        raise Denied(10013, "access denied")
    monkeypatch.setattr(socket.socket, "bind", deny)
    message = check_listen_port_bindable(["sd-server.exe", "--listen-port", "8090"], "http://127.0.0.1:8090/v1/models")
    assert message and message.startswith("ENGINE_PORT_UNBINDABLE") and "excludedportrange" in message


def test_check_is_skipped_when_port_is_not_in_the_command_or_host_is_remote():
    assert check_listen_port_bindable(["engine.exe"], "http://127.0.0.1:8090/health") is None
    assert check_listen_port_bindable(["engine.exe", "8090"], "http://example.com:8090/health") is None
    assert check_listen_port_bindable(["engine.exe", "--port", "1"], "not a url") is None
