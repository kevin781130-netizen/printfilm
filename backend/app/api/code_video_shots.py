"""W4371：程式碼影片逐鏡 API——建方案、看單鏡靜幀、改旁白時間點／相機、只重算單鏡、配音自動對時、重新串接。

全部轉呼叫 remotion-science 的 scripts/shots.mjs（與 voice_sapi.py），引擎根由
FILMPRINT_REMOTION_PROJECT_ROOT 指定；方案目錄固定在 STATIC_ROOT/generated/code_video_shots/<plan_id>，
回應只給 /static URL，不回傳本機路徑或 runner 原始輸出。CPU 渲染（swangle），不碰 GPU。
"""
from __future__ import annotations

import json
import logging
import os
import subprocess
import sys
import tempfile
import threading
import uuid
import importlib.util
from pathlib import Path
from typing import Annotated, Any, Literal
from urllib.parse import urlparse

from fastapi import APIRouter, Depends, HTTPException
from fastapi import Path as PathParam
from fastapi.concurrency import run_in_threadpool
from pydantic import BaseModel, ConfigDict, Field

from app.deps import get_current_user
from app.services.storage import STATIC_ROOT

logger = logging.getLogger(__name__)
shots_router = APIRouter(prefix="/shots", tags=["code-video-shots"])
router = APIRouter(prefix="/engine-selector")

ROOT_ENV = "FILMPRINT_REMOTION_PROJECT_ROOT"
PLAN_ID = r"^[0-9a-f]{32}$"
SHOT_ID = r"^[a-z0-9][a-z0-9-]{0,63}$"
PlanId = Annotated[str, PathParam(pattern=PLAN_ID)]
ShotId = Annotated[str, PathParam(pattern=SHOT_ID)]
_locks: dict[str, threading.Lock] = {}
_locks_guard = threading.Lock()


class EngineError(Exception):
    def __init__(self, code: str, detail: str | None = None):
        super().__init__(code)
        self.code, self.detail = code, detail


class Segment(BaseModel):
    model_config = ConfigDict(extra="forbid")
    title: str = Field(min_length=1, max_length=100)
    seconds: float = Field(ge=1, le=60)
    narration: str = Field(min_length=1, max_length=500)
    visual: str = Field(default="orbits", pattern=r"^(accretion-disk|orbits|layers|aureole-lamp|prism-light|pulse-grid)$")


class CreatePlan(BaseModel):
    model_config = ConfigDict(extra="forbid")
    topic: str = Field(min_length=1, max_length=100)
    segments: list[Segment] = Field(min_length=1, max_length=8)


class ShotPatch(BaseModel):
    model_config = ConfigDict(extra="forbid")
    cues: list[dict[str, Any]] | None = None
    camera: dict[str, Any] | None = None


class StillRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    at: float = Field(default=1.0, ge=0, le=60)


class VoiceRequest(BaseModel):
    """engine 預設 windows_sapi（舊行為不變）；qwen3_local 的 voice 只收 tts_provider 白名單內的音色。"""
    model_config = ConfigDict(extra="forbid")
    engine: Literal["windows_sapi", "qwen3_local"] = "windows_sapi"
    voice: str | None = Field(default=None, max_length=40)


class RenderRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    only: str | None = Field(default=None, pattern=SHOT_ID)


def _timeout(default: float) -> float:
    try:
        return max(1.0, float(os.environ.get("FILMPRINT_ENGINE_TIMEOUT_SEC", "").strip() or default))
    except ValueError:
        return default


def _engine_root() -> Path:
    raw = os.environ.get(ROOT_ENV, "").strip()
    root = Path(raw) if raw else None
    if root is None or not (root / "scripts" / "shots.mjs").is_file():
        raise EngineError("ENGINE_UNAVAILABLE")
    return root.resolve()


def _plans_root() -> Path:
    return (Path(STATIC_ROOT) / "generated" / "code_video_shots").resolve()


def _plan_dir(plan_id: str) -> Path:
    d = _plans_root() / plan_id
    if not (d / "plan.json").is_file():
        raise HTTPException(status_code=404, detail="plan not found")
    return d


def _url(path: Path, version: str | None = None) -> str:
    rel = path.resolve().relative_to(Path(STATIC_ROOT).resolve()).as_posix()
    v = version or str(path.stat().st_mtime_ns)
    return f"/static/{rel}?v={v}"


def _run_json(argv: list[str], cwd: Path, timeout: float) -> dict:
    """執行引擎子命令並解析最後一行 JSON；失敗時只回穩定錯誤碼與引擎的一行訊息。"""
    try:
        proc = subprocess.run(argv, cwd=str(cwd), capture_output=True, text=True, encoding="utf-8",
                              errors="replace", timeout=timeout)
    except subprocess.TimeoutExpired as exc:
        raise EngineError("ENGINE_TIMEOUT") from exc
    if proc.returncode != 0:
        line = (proc.stderr.strip().splitlines() or ["engine failed"])[-1][:300]
        raise EngineError("INPUT_INVALID" if proc.returncode == 3 else "ENGINE_FAILED", line)
    lines = [ln for ln in proc.stdout.strip().splitlines() if ln.startswith("{")]
    if not lines:
        raise EngineError("ENGINE_FAILED", "no result")
    return json.loads(lines[-1])


def _node(root: Path, *args: str, timeout: float = 600) -> dict:
    return _run_json(["node", "scripts/shots.mjs", *args], root, _timeout(timeout))


def _lock(plan_id: str) -> threading.Lock:
    with _locks_guard:
        return _locks.setdefault(plan_id, threading.Lock())


def _view(root: Path, plan_dir: Path) -> dict:
    shown = _node(root, "show", str(plan_dir))
    shots = []
    for s in shown["shots"]:
        video = plan_dir / "out" / f"{s['id']}.mp4"
        rendered = s.get("rendered") or {}
        shots.append({**s, "video_url": _url(video, rendered.get("sha256", "")[:12] or None) if video.is_file() else None})
    full = plan_dir / "out" / "full.mp4"
    voice = plan_dir / "narration.wav"
    return {"ok": True, "plan_id": plan_dir.name, "topic": shown.get("topic"), "shots": shots,
            "full_url": _url(full) if full.is_file() else None,
            "audio_url": _url(voice) if voice.is_file() else None}


def _guard(fn):
    async def wrapper(*args, **kwargs):
        try:
            return await run_in_threadpool(fn, *args, **kwargs)
        except EngineError as exc:
            logger.warning("code video shots: %s %s", exc.code, exc.detail)
            return {"ok": False, "code": exc.code, "detail": exc.detail}
    wrapper.__name__ = fn.__name__
    wrapper.__doc__ = fn.__doc__
    return wrapper


def _create(body: CreatePlan) -> dict:
    root = _engine_root()
    plan_id = uuid.uuid4().hex
    plan_dir = _plans_root() / plan_id
    plan_dir.parent.mkdir(parents=True, exist_ok=True)
    script = {"topic": body.topic, "scenes": [
        {"id": f"shot-{i + 1}", "title": s.title, "narration": s.narration,
         "durationSec": int(s.seconds) if float(s.seconds).is_integer() else s.seconds, "visual": s.visual}
        for i, s in enumerate(body.segments)]}
    with tempfile.TemporaryDirectory() as tmp:
        src = Path(tmp) / "script.json"
        src.write_text(json.dumps(script, ensure_ascii=False), encoding="utf-8")
        _node(root, "split", str(src), str(plan_dir))
    return _view(root, plan_dir)


@shots_router.post("/plans", summary="一句指令的段落 → 逐鏡方案（每鏡一檔）")
async def create_plan(body: CreatePlan, _user=Depends(get_current_user)) -> dict:
    return await _guard(_create)(body)


@shots_router.get("/plans/{plan_id}", summary="讀逐鏡方案、每鏡是否過期與輸出 URL")
async def get_plan(plan_id: PlanId, _user=Depends(get_current_user)) -> dict:
    plan_dir = _plan_dir(plan_id)
    return await _guard(lambda: _view(_engine_root(), plan_dir))()


def _save(plan_dir: Path, shot_id: str, body: ShotPatch) -> dict:
    root = _engine_root()
    patch = body.model_dump(exclude_unset=True)
    with _lock(plan_dir.name), tempfile.TemporaryDirectory() as tmp:
        f = Path(tmp) / "patch.json"
        f.write_text(json.dumps(patch, ensure_ascii=False), encoding="utf-8")
        out = _node(root, "save", str(plan_dir), shot_id, str(f))
    return {"ok": True, "scene": out["scene"]}


@shots_router.put("/plans/{plan_id}/shots/{shot_id}", summary="改單鏡旁白時間點（cues）或相機（camera）")
async def save_shot(plan_id: PlanId, shot_id: ShotId, body: ShotPatch, _user=Depends(get_current_user)) -> dict:
    plan_dir = _plan_dir(plan_id)
    return await _guard(_save)(plan_dir, shot_id, body)


def _still(plan_dir: Path, shot_id: str, at: float) -> dict:
    root = _engine_root()
    out = plan_dir / "stills" / f"{shot_id}-{uuid.uuid4().hex[:8]}.png"
    res = _node(root, "still", str(plan_dir), shot_id, str(out), "--at", str(at), timeout=180)
    return {"ok": True, "frame": res.get("frame"), "url": _url(out)}


@shots_router.post("/plans/{plan_id}/shots/{shot_id}/still", summary="單鏡靜幀預覽（renderStill）")
async def shot_still(plan_id: PlanId, shot_id: ShotId, body: StillRequest, _user=Depends(get_current_user)) -> dict:
    plan_dir = _plan_dir(plan_id)
    return await _guard(_still)(plan_dir, shot_id, body.at)


def _qwen3_module():
    path = Path(__file__).resolve().parents[2] / "scripts" / "qwen3_plan_voice.py"
    spec = importlib.util.spec_from_file_location("qwen3_plan_voice", path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def _qwen3_base() -> str:
    base = os.environ.get("LOCAL_QWEN3_TTS_BASE_URL", "").strip() or "http://127.0.0.1:8190"
    if urlparse(base).hostname not in ("127.0.0.1", "localhost"):
        raise EngineError("INPUT_INVALID", "LOCAL_QWEN3_TTS_BASE_URL 僅允許 127.0.0.1/localhost")
    return base.rstrip("/")


def _voice(plan_dir: Path, body: VoiceRequest) -> dict:
    root = _engine_root()
    with _lock(plan_dir.name):
        if body.engine == "qwen3_local":
            mod = _qwen3_module()
            try:
                v = mod.run(plan_dir, body.voice, _qwen3_base(), fit=True)
            except mod.VoiceError as exc:
                raise EngineError("VOICE_FAILED", str(exc)[:300]) from exc
        else:
            v = _run_json([sys.executable, "-B", "scripts/voice_sapi.py", str(plan_dir), "--fit"], root, _timeout(600))
        cues = _node(root, "cues", str(plan_dir), "--srt", str(plan_dir / "narration.srt"))
    view = _view(root, plan_dir)
    return {**view, "voice_seconds": v.get("seconds"), "fitted": v.get("fitted", []), "cues_changed": cues.get("changed", []),
            "lines": v.get("lines"), "seconds": v.get("seconds"), "engine": body.engine}


@shots_router.post("/plans/{plan_id}/voice", summary="本機配音（Windows SAPI 或 Qwen3 本機）並依字幕時間碼自動寫入旁白時間點")
async def voice_and_cues(plan_id: PlanId, body: VoiceRequest | None = None, _user=Depends(get_current_user)) -> dict:
    plan_dir = _plan_dir(plan_id)
    return await _guard(_voice)(plan_dir, body or VoiceRequest())


def _render(plan_dir: Path, only: str | None) -> dict:
    root = _engine_root()
    args = ["render", str(plan_dir)] + (["--only", only] if only else [])
    with _lock(plan_dir.name):
        res = _node(root, *args, timeout=1800)
    view = _view(root, plan_dir)
    return {**view, "rendered": res.get("rendered", []), "skipped": res.get("skipped", [])}


@shots_router.post("/plans/{plan_id}/render", summary="只重算過期（或指定）的鏡頭，再串成整支")
async def render_plan(plan_id: PlanId, body: RenderRequest, _user=Depends(get_current_user)) -> dict:
    plan_dir = _plan_dir(plan_id)
    return await _guard(_render)(plan_dir, body.only)


router.include_router(shots_router)
