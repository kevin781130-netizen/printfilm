"""FL2VA route decision log (S4-3b): append-only JSONL, whitelisted fields, fail-closed reads.

One line per dispatch attempt: which manifest asked, which route/engine/channel was decided, SUBMITTED or REFUSED
(with stage/cause/retry_safe). Nothing from the request body, shot prompt, secrets or paths is ever written.
The same file can be passed as ``job["route_log"]`` (preflight only needs it to exist).
"""
from __future__ import annotations

import json
import os
import re
import threading
import time
from math import isfinite
from pathlib import Path
from typing import Any, Callable, Mapping

OUTCOMES = frozenset({"SUBMITTED", "REFUSED"})
MAX_FIELD = 128
MAX_LINE = 2048
_TOKEN = re.compile(r"^[^\x00-\x1f\x7f]{1,128}$")
_STR_FIELDS = ("manifest_id", "route_id", "engine", "channel_id", "basis", "data_source", "stage", "cause", "task_id")
_ALL = {"manifest_id", "outcome", "route_id", "engine", "channel_id", "est_cost", "basis", "data_source",
        "stage", "cause", "retry_safe", "task_id", "ts", "v"}


class RouteLogError(ValueError):
    """Malformed entry or log line; the log is never silently repaired."""


def _text(value: Any, name: str) -> str:
    if not isinstance(value, str) or not _TOKEN.fullmatch(value):
        raise RouteLogError(f"{name} must be a 1..{MAX_FIELD} char string without control characters")
    return value


def normalize(entry: Any, *, ts: str | None = None) -> dict[str, Any]:
    """Validate an entry against the whitelist and return the stored row."""
    if not isinstance(entry, Mapping):
        raise RouteLogError("entry must be a mapping")
    unknown = set(entry) - (_ALL - {"ts", "v"})
    if unknown:
        raise RouteLogError(f"unexpected fields: {', '.join(sorted(map(str, unknown)))}")
    row: dict[str, Any] = {"v": 1}
    if ts is not None:
        row["ts"] = _text(ts, "ts")
    row["manifest_id"] = _text(entry.get("manifest_id"), "manifest_id")
    if entry.get("outcome") not in OUTCOMES:
        raise RouteLogError("outcome must be SUBMITTED or REFUSED")
    row["outcome"] = entry["outcome"]
    for name in _STR_FIELDS[1:]:
        if entry.get(name) is not None:
            row[name] = _text(entry[name], name)
    cost = entry.get("est_cost")
    if cost is not None:
        if type(cost) not in (int, float) or not isfinite(cost) or cost < 0:
            raise RouteLogError("est_cost must be a finite non-negative number")
        row["est_cost"] = cost
    if entry.get("retry_safe") is not None:
        if type(entry["retry_safe"]) is not bool:
            raise RouteLogError("retry_safe must be a bool")
        row["retry_safe"] = entry["retry_safe"]
    if row["outcome"] == "SUBMITTED" and not all(row.get(k) for k in ("route_id", "engine", "channel_id")):
        raise RouteLogError("a SUBMITTED entry needs route_id, engine and channel_id")
    if row["outcome"] == "REFUSED" and not all(row.get(k) for k in ("stage", "cause")):
        raise RouteLogError("a REFUSED entry needs stage and cause")
    return row


_BINARY = getattr(os, "O_BINARY", 0)          # Windows: never translate LF to CRLF
_THREAD_LOCK = threading.Lock()


def _lock(fd: int) -> None:
    if os.name == "nt":
        import msvcrt
        os.lseek(fd, 0, os.SEEK_SET)
        msvcrt.locking(fd, msvcrt.LK_LOCK, 1)
    else:
        import fcntl
        fcntl.flock(fd, fcntl.LOCK_EX)


def _unlock(fd: int) -> None:
    if os.name == "nt":
        import msvcrt
        os.lseek(fd, 0, os.SEEK_SET)
        msvcrt.locking(fd, msvcrt.LK_UNLCK, 1)


def _now() -> str:
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())


class RouteLog:
    def __init__(self, path: str | os.PathLike, *, clock: Callable[[], str] = _now) -> None:
        if not isinstance(path, (str, os.PathLike)) or not str(path):
            raise RouteLogError("path must be a non-empty path")
        self.path, self._clock = Path(path), clock

    def ensure(self) -> Path:
        """Create the (empty) log file if missing so it can serve as job['route_log']; the parent must exist."""
        try:
            if not self.path.parent.is_dir():
                raise FileNotFoundError("parent directory does not exist")
            with open(self.path, "ab"):
                pass
        except OSError as exc:
            raise RouteLogError(f"cannot open route log ({type(exc).__name__})") from exc
        return self.path

    def append(self, entry: Any) -> dict[str, Any]:
        row = normalize(entry, ts=self._clock())
        data = (json.dumps(row, ensure_ascii=False, sort_keys=True, allow_nan=False) + "\n").encode("utf-8")
        if len(data) > MAX_LINE:
            raise RouteLogError("entry too large")
        try:
            with _THREAD_LOCK:               # threads in this process; the file lock covers other processes
                fd = os.open(self.path, os.O_RDWR | os.O_CREAT | _BINARY, 0o644)
                try:
                    _lock(fd)
                    try:
                        size = os.fstat(fd).st_size
                        if size:
                            os.lseek(fd, size - 1, os.SEEK_SET)
                            if os.read(fd, 1) != b"\n":
                                # W3714 P3-3: a torn tail (crash/partial write) must never be glued onto
                                raise RouteLogError("route log does not end with a newline; refusing to append")
                        os.lseek(fd, 0, os.SEEK_END)
                        os.write(fd, data)   # one write under the lock: lines never interleave
                        os.fsync(fd)
                    finally:
                        _unlock(fd)
                finally:
                    os.close(fd)
        except OSError as exc:
            raise RouteLogError(f"cannot append to route log ({type(exc).__name__})") from exc
        return row

    def read(self) -> list[dict[str, Any]]:
        try:
            raw = self.path.read_bytes()
        except OSError as exc:
            raise RouteLogError(f"cannot read route log ({type(exc).__name__})") from exc
        rows = []
        for number, line in enumerate(raw.split(b"\n"), 1):
            if not line:
                continue
            try:
                row = json.loads(line.decode("utf-8"), parse_constant=_reject_constant)
                if not isinstance(row, dict) or row.get("v") != 1 or not isinstance(row.get("ts"), str):
                    raise ValueError("not a v1 row")
                clean = normalize({k: v for k, v in row.items() if k not in ("v", "ts")}, ts=row["ts"])
                if clean != row:
                    raise ValueError("row does not round-trip")
            except (ValueError, UnicodeError, RouteLogError) as exc:
                raise RouteLogError(f"route log line {number} is malformed") from exc
            rows.append(row)
        return rows

    def query(self, *, manifest_id: str | None = None, engine: str | None = None, route_id: str | None = None,
              outcome: str | None = None, limit: int | None = None) -> list[dict[str, Any]]:
        if outcome is not None and outcome not in OUTCOMES:
            raise RouteLogError("outcome filter must be SUBMITTED or REFUSED")
        if limit is not None and (type(limit) is not int or limit < 1):
            raise RouteLogError("limit must be an int >= 1")
        want = {"manifest_id": manifest_id, "engine": engine, "route_id": route_id, "outcome": outcome}
        rows = [r for r in self.read() if all(v is None or r.get(k) == v for k, v in want.items())]
        return rows[-limit:] if limit else rows

    def engines(self, manifest_id: str | None = None) -> list[str]:
        """Distinct engines that actually received a SUBMITTED dispatch (provider switches show up here)."""
        return sorted({r["engine"] for r in self.query(manifest_id=manifest_id, outcome="SUBMITTED")})


def _reject_constant(name: str) -> Any:
    raise ValueError(f"non-finite constant {name}")


def entry_from_result(result: Mapping[str, Any]) -> dict[str, Any]:
    """Map a successful dispatch_fl2va result onto a SUBMITTED entry (explicit whitelist copy)."""
    return {"manifest_id": result.get("manifest_id"), "outcome": "SUBMITTED", "route_id": result.get("route_id"),
            "engine": result.get("engine"), "channel_id": result.get("channel_id"), "est_cost": result.get("est_cost"),
            "basis": result.get("basis"), "data_source": result.get("data_source"), "task_id": result.get("task_id")}


def entry_from_refusal(manifest_id: Any, stage: Any, cause: Any, retry_safe: Any) -> dict[str, Any]:
    return {"manifest_id": manifest_id, "outcome": "REFUSED", "stage": stage, "cause": cause, "retry_safe": retry_safe}
