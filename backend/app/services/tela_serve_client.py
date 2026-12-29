"""tela serve（MiniMax-H3 推理引擎）出片客戶端：導演台每鏡請求建構與非同步輪詢。

接點取自 dsAI-Q/h3-tela-Studio（MIT）對 tela serve 的 HTTP 用法：
POST /v1/videos {prompt,size,refs[],frames,steps,seed,...} -> {id}；GET /v1/videos/{id}；
GET /v1/videos/{id}/content 取 mp4。本模組只做請求建構與輪詢，傳輸層可注入（測試零 GPU）；
任何失敗一律 fail-closed 拋錯，不回傳半成品。
"""
from __future__ import annotations

import time
from dataclasses import dataclass, field
from typing import Any, Callable, Mapping, Protocol, Sequence

REF_DEFAULT = 12
REF_MAX = 15
FPS = 24
MIN_VIDEO_BYTES = 1024

# 與前端 directorWorkflow.ts 的 OUTPUT_MODES 對齊：短劇 5–15s、配樂墊底；MV 5–8s、音樂主導。
MODES: dict[str, dict[str, Any]] = {
    "short_drama": {"min_s": 5, "max_s": 15, "music": "bed"},
    "mv": {"min_s": 5, "max_s": 8, "music": "lead"},
}


class TelaRequestError(ValueError):
    """請求不合法（模式／模型／提示詞）。"""


class TelaRenderError(RuntimeError):
    """tela 出片失敗或逾時。"""


@dataclass
class ShotPlan:
    shot_no: int
    duration_s: int
    music: str
    body: dict[str, Any]
    dropped_refs: int = 0
    models: list[str] = field(default_factory=list)


def clamp_ref_cap(cap: Any) -> int:
    try:
        value = int(cap)
    except (TypeError, ValueError):
        return REF_DEFAULT
    return max(1, min(REF_MAX, value))


def resolve_models(selected: Sequence[str], allowed: Sequence[str]) -> list[str]:
    """模型複選：去重保序（首個為主模型）；任何不在可用清單的 id 一律拒絕。"""
    ordered = list(dict.fromkeys(str(m) for m in selected))
    if not ordered:
        raise TelaRequestError("至少要選一個模型")
    bad = [m for m in ordered if m not in set(allowed)]
    if bad:
        raise TelaRequestError(f"模型不在可用清單：{', '.join(bad)}")
    return ordered


def build_shot_request(shot: Mapping[str, Any], *, mode: str, ref_cap: Any = REF_DEFAULT, models: Sequence[str] = ()) -> ShotPlan:
    spec = MODES.get(mode)
    if spec is None:
        raise TelaRequestError(f"未知產出模式：{mode}")
    prompt = str(shot.get("prompt") or "").strip()
    if not prompt:
        raise TelaRequestError("鏡頭提示詞不可為空")
    limit = clamp_ref_cap(ref_cap)
    chars = list(dict.fromkeys(str(r) for r in shot.get("character_refs") or []))
    extras = [r for r in dict.fromkeys(str(r) for r in shot.get("refs") or []) if r not in chars]
    refs_all = chars + extras
    refs = refs_all[:limit]
    try:
        raw = float(shot.get("duration_s", spec["min_s"]))
    except (TypeError, ValueError):
        raw = float(spec["min_s"])
    seconds = int(max(spec["min_s"], min(spec["max_s"], round(raw))))
    body: dict[str, Any] = {"prompt": prompt, "frames": seconds * FPS}
    if refs:
        body["refs"] = refs
    if shot.get("size"):
        body["size"] = str(shot["size"])
    if shot.get("seed") is not None:
        body["seed"] = int(shot["seed"])
    return ShotPlan(int(shot.get("shot_no", 0)), seconds, spec["music"], body, max(0, len(refs_all) - limit), list(models))


class Transport(Protocol):
    def post(self, path: str, body: Mapping[str, Any]) -> Mapping[str, Any]: ...
    def get_json(self, path: str) -> Mapping[str, Any]: ...
    def get_bytes(self, path: str) -> bytes: ...


def render_shot(transport: Transport, plan: ShotPlan, *, sleep: Callable[[float], None] = time.sleep, max_polls: int = 1800, interval_s: float = 2.0) -> bytes:
    started = transport.post("/v1/videos", plan.body)
    job_id = str(started.get("id") or "")
    if not job_id:
        raise TelaRenderError("tela 沒有回傳任務 id")
    for _ in range(max_polls):
        state = transport.get_json(f"/v1/videos/{job_id}")
        status = str(state.get("status") or "")
        if status == "completed":
            data = transport.get_bytes(f"/v1/videos/{job_id}/content")
            if not data or len(data) < MIN_VIDEO_BYTES:
                raise TelaRenderError("tela 回傳的影片檔不完整")
            return data
        if status == "failed" or state.get("error"):
            raise TelaRenderError(f"tela 出片失敗：{state.get('error') or status}")
        sleep(interval_s)
    raise TelaRenderError("等待 tela 出片逾時")


class HttpTransport:
    """httpx 實作；僅允許本機 tela serve（預設 127.0.0.1:8765）。"""

    def __init__(self, base_url: str, timeout: float = 120.0) -> None:
        import httpx

        self._base = base_url.rstrip("/")
        self._http = httpx.Client(timeout=timeout, trust_env=False)

    def post(self, path: str, body: Mapping[str, Any]) -> Mapping[str, Any]:
        r = self._http.post(self._base + path, json=dict(body))
        r.raise_for_status()
        return r.json()

    def get_json(self, path: str) -> Mapping[str, Any]:
        r = self._http.get(self._base + path)
        r.raise_for_status()
        return r.json()

    def get_bytes(self, path: str) -> bytes:
        r = self._http.get(self._base + path)
        r.raise_for_status()
        return r.content
