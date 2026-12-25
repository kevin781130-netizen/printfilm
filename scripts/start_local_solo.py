#!/usr/bin/env python3
"""Local single-user (Solo) launcher for FILMPRINT.

Single entry point for the local-only, password-free director console:

- Sets ``FILMPRINT_LOCAL_SOLO_MODE=1`` for the backend, so unauthenticated
  loopback requests resolve to the local single owner (see
  ``backend/app/deps.py``). The program defaults are *not* changed: without
  this launcher the backend still requires login.
- Forces a loopback bind (``127.0.0.1`` by default). Any non-loopback
  host, ``0.0.0.0`` or ``::`` is refused with a clear error, exit code 2.
- Refuses production environments and any trusted-proxy / reverse-proxy
  header configuration, because Solo must never be reachable remotely.
- Keeps safe defaults: ``TASK_RUNTIME_ENABLED=false`` (no model loading,
  no GPU work), and an optional isolated SQLite database path via ``--db``.

Frontend: the frontend Solo switch defaults ON unless built with
``VITE_LOCAL_SOLO_MODE=false``. When building/serving the frontend for
local Solo use, either leave that variable unset or set it explicitly to
``true``; the backend variable set by this launcher is the single source
of truth for whether the API actually accepts password-free requests.
MCP ``generate`` still goes through its existing approval gates; this
launcher does not relax any of them.

Usage:
    python scripts/start_local_solo.py --check          # validate only
    python scripts/start_local_solo.py                  # start backend
    python scripts/start_local_solo.py --host ::1 --port 8001

Note: ``localhost`` is accepted by name only; if the machine's hosts file
maps it to a non-loopback address, the server would bind there despite
this launcher. Prefer an explicit ``127.0.0.1`` (the default) or ``::1``.
"""
import argparse
import ipaddress
import os
import socket
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
BACKEND_DIR = ROOT / "backend"

_LOOPBACK_NAMES = {"localhost"}
_PRODUCTION_VALUES = {"production", "prod"}
_PROXY_ENV_KEYS = (
    "TRUSTED_PROXY",
    "TRUSTED_PROXIES",
    "FILMPRINT_TRUSTED_PROXY",
    "FORWARDED_HOST",
    "USE_X_FORWARDED_HOST",
    "PROXY_HEADERS",
    "FORWARDED_ALLOW_IPS",
)


class LauncherError(ValueError):
    """Fail-closed validation error; main() reports it and exits 2."""


def _normalize_hostname(hostname):
    """Canonical form handed to uvicorn: stripped, brackets removed, names
    lower-cased, IP literals rendered canonically (``::1``, ``127.0.0.1``)."""
    name = (hostname or "").strip()
    if name.lower() == "localhost":
        return "localhost"
    try:
        return str(ipaddress.ip_address(name))
    except ValueError:
        return name


def parse_host_arg(raw):
    """Split ``host[:port]`` / ``[ipv6][:port]``; return (normalized hostname, port|None)."""
    text = (raw or "").strip()
    if not text:
        raise LauncherError("host must not be empty")
    if text.startswith("["):
        end = text.find("]")
        if end == -1:
            raise LauncherError(f"invalid host: {raw!r}")
        hostname = text[1:end]
        rest = text[end + 1:]
        if rest:
            if not rest.startswith(":") or not rest[1:].isdigit():
                raise LauncherError(f"invalid host/port: {raw!r}")
            return _normalize_hostname(hostname), int(rest[1:])
        return _normalize_hostname(hostname), None
    if text.count(":") > 1:
        # Bare IPv6 literal, e.g. ::1 or fe80::1.
        return _normalize_hostname(text), None
    if ":" in text:
        hostname, _, port_text = text.rpartition(":")
        if not hostname or not port_text.isdigit():
            raise LauncherError(f"invalid host/port: {raw!r}")
        return _normalize_hostname(hostname), int(port_text)
    return _normalize_hostname(text), None


def is_loopback_host(hostname):
    """True only for localhost / 127.0.0.0/8 / ::1 (exact, case-insensitive)."""
    name = (hostname or "").strip().lower()
    if name in _LOOPBACK_NAMES:
        return True
    try:
        return ipaddress.ip_address(name).is_loopback
    except ValueError:
        return False


def _port_is_free(port):
    try:
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
            sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 0)
            sock.bind(("127.0.0.1", port))
    except OSError:
        return False
    return True


def validate(host, port, env):
    """Fail-closed pre-flight checks. Returns None or raises LauncherError."""
    hostname, embedded_port = parse_host_arg(host)
    if embedded_port is not None and port is not None and embedded_port != port:
        raise LauncherError("host port and --port disagree")
    if embedded_port is not None:
        port = embedded_port
    if port is None:
        port = 8000
    if not isinstance(port, int) or not 1 <= port <= 65535:
        raise LauncherError(f"invalid port: {port!r}")
    if not is_loopback_host(hostname):
        raise LauncherError(
            f"refusing non-loopback bind host {hostname!r}: "
            "Solo mode may only bind 127.0.0.1, localhost or ::1"
        )
    for key in ("ENV", "FILMPRINT_ENV", "APP_ENV", "ENVIRONMENT"):
        value = env.get(key, "").strip().lower()
        if value in _PRODUCTION_VALUES:
            raise LauncherError(f"refusing to run Solo in production ({key}={value!r})")
    for key in _PROXY_ENV_KEYS:
        if env.get(key, "").strip():
            raise LauncherError(
                f"refusing to run Solo with proxy configuration ({key} is set): "
                "reverse-proxy headers must not be trusted in Solo mode"
            )
    if not _port_is_free(port):
        raise LauncherError(f"port {port} is already in use on 127.0.0.1")
    return hostname, port


def build_env(base_env, db_path=None):
    """Return a copy of base_env with Solo + safe defaults applied."""
    env = dict(base_env)
    env["FILMPRINT_LOCAL_SOLO_MODE"] = "1"
    env["TASK_RUNTIME_ENABLED"] = "false"
    if db_path:
        env["DATABASE_URL"] = "sqlite+aiosqlite:///" + Path(db_path).expanduser().resolve().as_posix()
    return env


def main(argv=None):
    parser = argparse.ArgumentParser(
        description="Start FILMPRINT backend in local Solo mode (loopback only).",
    )
    parser.add_argument("--host", default="127.0.0.1",
                        help="Bind host; must be loopback (default: 127.0.0.1). "
                             "0.0.0.0 and other addresses are refused.")
    parser.add_argument("--port", type=int, default=None,
                        help="Bind port (default: 8000, or the port embedded in --host).")
    parser.add_argument("--db", default=None,
                        help="Optional isolated SQLite database path "
                             "(sets DATABASE_URL for this process only).")
    parser.add_argument("--check", action="store_true",
                        help="Validate host/port/environment only, do not start the server.")
    args = parser.parse_args(argv)
    try:
        hostname, port = validate(args.host, args.port, os.environ)
    except LauncherError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2
    env = build_env(os.environ, db_path=args.db)
    if args.check:
        print(f"OK: loopback host {hostname}:{port}")
        print("OK: FILMPRINT_LOCAL_SOLO_MODE=1, TASK_RUNTIME_ENABLED=false")
        return 0
    print(f"Starting Solo backend on http://{hostname}:{port} (loopback only)")
    try:
        return subprocess.call(
            [sys.executable, "-m", "uvicorn", "app.main:app",
             "--host", hostname, "--port", str(port)],
            cwd=str(BACKEND_DIR), env=env,
        )
    except OSError as exc:
        print(f"error: failed to start uvicorn: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
