"""E2E one shot: idea -> 1 shot -> preflight -> REAL route -> caller GpuAuthorization -> dispatch -> wait -> save."""
from __future__ import annotations

import json
import re
import time
from pathlib import Path
from typing import Any

from app.services import fl2va_real_route as real_routes
from app.services.comfyui_h3_video import MODEL_ID, ComfyUiVideoError
from app.services.fl2va_dispatch import Fl2vaDispatchError, GpuAuthorization, dispatch_fl2va
from app.services.fl2va_manifest import Fl2vaManifestRegistry

MANIFEST_ID = "e2e-5090-baseline"
ROUTE_ID = "real-5090-comfyui-h3-t2v"
ENGINE = "minimax-h3-fl2va-comfyui"


SUMMARY_MAX = 300
BODY_DUMP_MAX = 64 * 1024
# whitelist: only node id, class name, field name and a model *basename* are ever echoed
_SAFE_ID = re.compile(r"^[A-Za-z0-9_]{1,32}$")
_SAFE_CLASS = re.compile(r"^[A-Za-z][A-Za-z0-9_ .-]{0,63}$")
_FIELD = re.compile(r"^([a-z_][a-z0-9_]{0,63}): ")
_QUOTED = re.compile(r"'([^']*)'")
_SAFE_BASENAME = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.-]{0,127}$")
# blacklist masks, used only for the raw-body dump file (summary is whitelist-only). Over-masking is fail-safe.
# W3655/W3669: secret keys match inside JSON ("key": "value with spaces \" escapes") and as key=value / headers;
# paths may contain spaces in later segments (drive, UNC, POSIX).
# W3683 P3-1: key names are matched by a linear scan (no regex prefix/suffix windows), so any key length is masked
# without ReDoS exposure. A key is sensitive when its whole [\w-] run contains one of these fragments.
_SECRET_FRAGMENTS = ("pass", "pwd", "token", "secret", "apikey", "api_key", "api-key", "auth", "cookie", "session")
_SECRET_VAL = r"""(?:"(?:[^"\\]|\\.)*"|'(?:[^'\\]|\\.)*'|[^\s,}\]]+)"""
_PSEG = r"""(?:[^\s"',}\]]+|[ \t]+(?=[^\s"',}\]]))"""
_VAL_RE = re.compile(_SECRET_VAL)
_AUTH_REST = re.compile(r"[^\r\n]*")
_KEY_CH = re.compile(r"[\w-]")


def _mask_secret_kv(text: str) -> str:
    """Mask `key: value` / `key=value` / JSON `"key": "value"` pairs whose key names a secret (linear time).

    W3683 P2-2: for auth-like keys (Authorization, Proxy-Authorization, ...) an unquoted value is a whole header
    (`Basic <b64>`, `Digest a="b", ...`, `AWS4-HMAC-SHA256 Credential=..., Signature=...`) -> masked to end of line.
    """
    out, pos, n = [], 0, len(text)
    for m in re.finditer(r"[:=]", text):
        i = m.start()
        if i < pos:
            continue
        k = i
        while k > pos and text[k - 1] in " \t\r\n":
            k -= 1
        if k > pos and text[k - 1] in "\"'":
            k -= 1
        end_key = k
        while k > pos and _KEY_CH.match(text[k - 1]):
            k -= 1
        key = text[k:end_key].lower()
        if not key or not any(f in key for f in _SECRET_FRAGMENTS):
            continue
        start = k - 1 if k > pos and text[k - 1] in "\"'" else k
        v = i + 1
        while v < n and text[v] in " \t\r\n":
            v += 1
        if "auth" in key and v < n and text[v] not in "\"'":
            vm = _AUTH_REST.match(text, v)
        else:
            vm = _VAL_RE.match(text, v)
        if not vm or vm.end() == v:
            continue
        out.append(text[pos:start])
        out.append("[secret]")
        pos = vm.end()
    out.append(text[pos:])
    return "".join(out)


_DUMP_MASKS = (
    (re.compile(r"(?i)\bbearer\s+[A-Za-z0-9._~+/=-]+"), "[secret]"),
    (re.compile(r"\bsk-[A-Za-z0-9_-]+"), "[secret]"),
    (re.compile(r"""(?<![A-Za-z0-9+.-])[A-Za-z][A-Za-z0-9+.-]*://[^\s'",}\]]+"""), "[url]"),
    (re.compile(r"(?:\\\\){1,2}" + _PSEG + "+"), "[unc]"),
    (re.compile(r"\b[A-Za-z]:(?:\\\\|\\|/)" + _PSEG + "*"), "[path]"),
    (re.compile(r"""(?<![A-Za-z0-9])/(?:[^\s/'",}\]]+/)+""" + _PSEG + "*"), "[path]"),
    (re.compile(r"(?<![\w.+-])[\w.+-]+@[\w-]+(?:\.[\w-]+)+"), "[email]"),
    (re.compile(r"\b\d{1,3}(?:\.\d{1,3}){3}(?::\d+)?\b"), "[ip]"),
)


def _basename(value: str) -> str | None:
    base = re.split(r"[\\/]", value)[-1]
    return base if _SAFE_BASENAME.match(base) else None


def _summarize_node_errors(node_errors: dict) -> list[str]:
    parts = []
    for node_id, ne in sorted(node_errors.items(), key=lambda kv: str(kv[0])):
        if not isinstance(ne, dict):
            continue
        nid = str(node_id) if _SAFE_ID.match(str(node_id)) else "?"
        cls = ne.get("class_type")
        cls = cls if isinstance(cls, str) and _SAFE_CLASS.match(cls) else "?"
        errors = ne.get("errors")
        for err in errors if isinstance(errors, list) else []:
            details = err.get("details") if isinstance(err, dict) else None
            item = f"{nid} {cls}"
            if isinstance(details, str):
                field = _FIELD.match(details)
                if field:
                    item += f": {field.group(1)}"
                    quoted = _QUOTED.search(details[field.end():])
                    base = _basename(quoted.group(1)) if quoted else None
                    if base:
                        item += f" '{base}'"
            parts.append(item)
    return parts


def summarize_cause(exc: BaseException | None) -> str:
    """<=300 chars, whitelist-only: node id + class + field + model basename; otherwise the exception type name."""
    if exc is None:
        return ""
    try:
        body = getattr(exc, "body", None)
        ne = body.get("node_errors") if isinstance(body, dict) else None
        parts = _summarize_node_errors(ne) if isinstance(ne, dict) else []
    except Exception:  # never let a malformed body hide the refusal
        parts = []
    text = "; ".join(parts) if parts else type(exc).__name__
    return text if len(text) <= SUMMARY_MAX else text[:SUMMARY_MAX - 3] + "..."


def mask_body(raw: bytes) -> str:
    """Mask secrets/paths/urls/emails/IPs out of a raw HTTP body for the dump file.

    W3655 P3: the returned text encodes to at most BODY_DUMP_MAX (64 KiB) UTF-8
    bytes even when the input is larger or full of invalid UTF-8 (each invalid
    byte would otherwise expand to a 3-byte U+FFFD); truncation never splits a
    multi-byte character.
    """
    text = raw[:BODY_DUMP_MAX].decode("utf-8", "replace")
    text = _mask_secret_kv(text)
    for pat, rep in _DUMP_MASKS:
        text = pat.sub(rep, text)
    data = text.encode("utf-8")
    if len(data) > BODY_DUMP_MAX:
        data = data[:BODY_DUMP_MAX].decode("utf-8", "ignore").encode("utf-8")
    return data.decode("utf-8", "replace")


def idea_to_shot(idea: str, *, duration: int = 2) -> dict[str, Any]:
    text = idea.strip() if isinstance(idea, str) else ""
    if not text:
        raise ValueError("idea must be a non-empty sentence")
    return {"prompt": text, "duration": duration, "resolution": "480p", "aspect_ratio": "16:9", "model_id": MODEL_ID}


async def run_one_shot(idea: str, *, out_dir: str | Path, authorize_gpu: bool, adapter: Any, wait_timeout: float) -> dict[str, Any]:
    out = Path(out_dir)
    out.mkdir(parents=True, exist_ok=True)
    shot = idea_to_shot(idea)
    (out / "shot.json").write_text(json.dumps(shot, ensure_ascii=False, indent=1) + "\n", encoding="utf-8")
    registry = Fl2vaManifestRegistry()
    registry.register({"manifest_id": MANIFEST_ID, "lora_refs": []})
    log = out / "route.log"
    log.write_text(f"{time.strftime('%Y-%m-%dT%H:%M:%S')} route={ROUTE_ID} manifest={MANIFEST_ID}\n", encoding="utf-8")
    real_routes.register(real_routes.RealRoute(route_id=ROUTE_ID, engine=ENGINE, manifest_id=MANIFEST_ID, est_cost=1.0,
                                               adapter=adapter))
    authz = GpuAuthorization(granted_by="cli:--authorize-gpu") if authorize_gpu else None
    try:
        try:
            result = await dispatch_fl2va({"manifest_id": MANIFEST_ID, "lora_refs": [], "route_log": str(log)}, shot=shot,
                                          registry=registry, authorization=authz)
        except Fl2vaDispatchError as exc:
            res = {"status": "REFUSED", "stage": exc.stage, "cause": exc.cause, "retry_safe": exc.retry_safe,
                   "cause_summary": summarize_cause(exc.__cause__)}
            raw = getattr(exc.__cause__, "raw_body", None)
            if isinstance(raw, (bytes, bytearray)):
                dump = out / f"http_body_{time.strftime('%Y%m%dT%H%M%S')}.txt"
                # W3655 P3: mask_body caps at BODY_DUMP_MAX bytes; no trailing
                # newline is appended so the file itself stays <= 64 KiB.
                dump.write_bytes(mask_body(bytes(raw)).encode("utf-8"))   # bytes: no CRLF expansion past 64 KiB
                res["http_body"] = str(dump)
            return res
        try:
            name, data = await adapter.wait_for_video(result["task_id"], timeout=wait_timeout)
        except ComfyUiVideoError as exc:
            return {"status": exc.code, "dispatch": result}
        video = out / Path(name).name
        video.write_bytes(data)
        return {"status": "OK", "dispatch": result, "video": str(video), "bytes": len(data)}
    finally:
        real_routes.clear()
