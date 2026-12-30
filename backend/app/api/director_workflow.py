"""導演台工作流後端接線：每鏡出片請求規劃（dry-run）、tela 出片、逐鏡成果狀態、組裝配樂、局部重繪。

/plan 只算請求，不連引擎；/render、/inpaint 必須 confirm_gpu=true 且設了本機 FILMPRINT_TELA_BASE_URL
才會連 tela serve，否則 fail-closed。帶 project_id 的請求一律先過專案權限檢查。
"""
from __future__ import annotations

import os
import re
import shutil
import uuid
from pathlib import Path
from typing import Any, Callable, Literal
from urllib.parse import urlparse

from fastapi import APIRouter, Depends, File, HTTPException, Response, UploadFile
from fastapi.concurrency import run_in_threadpool
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.director_core import _require_drama_project_access as require_project_access
from app.database import get_db
from app.deps import get_current_user
from app.services import director_assemble as asm
from app.services import director_refs, director_state
from app.services import tela_serve_client as tela
from app.services.storage import STATIC_ROOT

router = APIRouter(prefix="/director-workflow", tags=["director-workflow"])


class RefModIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    name: str
    strength: float = 1.0


class ShotIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    shot_no: int
    prompt: str
    duration_s: float = 5
    refs: list[str] = Field(default_factory=list, max_length=200)
    character_refs: list[str] = Field(default_factory=list, max_length=200)
    # W4145：MiniMax-H3 多模態參考（音訊／影片）；上限 9/3/3、總計 12 由 build_shot_request 嚴格校驗。
    audio_refs: list[str] = Field(default_factory=list, max_length=200)
    video_refs: list[str] = Field(default_factory=list, max_length=200)
    size: str | None = None
    seed: int | None = None
    refmod: RefModIn | None = None


class PlanIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    mode: str
    ref_cap: int = tela.REF_DEFAULT
    models: list[str]
    allowed_models: list[str]
    shots: list[ShotIn] = Field(min_length=1, max_length=200)
    confirm_gpu: bool = False
    project_id: int | None = Field(default=None, gt=0)
    no_subtitles: bool = True  # W4140：預設鎖定無字幕（prompt 自動附加防字幕約束）


async def _authorize(user: Any, db: AsyncSession, project_id: int | None) -> None:
    if project_id is not None:
        await require_project_access(user, db, project_id)


def _plans(body: PlanIn) -> list[tela.ShotPlan]:
    root = STATIC_ROOT
    try:
        models = tela.resolve_models(body.models, body.allowed_models)
        out = []
        for s in body.shots:
            data = s.model_dump(exclude_none=True)
            data["refs"] = [director_refs.resolve_static_ref(r, root) for r in s.refs]
            data["character_refs"] = [director_refs.resolve_static_ref(r, root) for r in s.character_refs]
            data["audio_refs"] = [director_refs.resolve_static_ref(r, root) for r in s.audio_refs]
            data["video_refs"] = [director_refs.resolve_static_ref(r, root) for r in s.video_refs]
            out.append(tela.build_shot_request(data, mode=body.mode, ref_cap=body.ref_cap, models=models,
                                               no_subtitles=body.no_subtitles))
        return out
    except tela.TelaRequestError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


def _view(plan: tela.ShotPlan) -> dict[str, Any]:
    return {"shot_no": plan.shot_no, "duration_s": plan.duration_s, "dropped_refs": plan.dropped_refs, "body": plan.body}


def _client_factory() -> tela.Transport:
    # W4145：FILMPRINT_TELA_MODE=cli 時直接走本機 tela.exe（免另開臨時墊片）；未設時維持原本 HTTP 行為不變。
    mode = os.environ.get("FILMPRINT_TELA_MODE", "").strip().lower()
    if mode == "cli":
        return tela.CliTransport(
            os.environ.get("FILMPRINT_TELA_CLI_EXE", tela.CLI_DEFAULT_EXE),
            steps=int(os.environ.get("FILMPRINT_TELA_STEPS", str(tela.CLI_DEFAULT_STEPS))),
            models=os.environ.get("FILMPRINT_TELA_MODELS", tela.CLI_DEFAULT_MODELS),
            checkpoint=os.environ.get("FILMPRINT_TELA_CHECKPOINT", tela.CLI_DEFAULT_CHECKPOINT),
            tokenizer=os.environ.get("FILMPRINT_TELA_TOKENIZER", tela.CLI_DEFAULT_TOKENIZER),
        )
    base = os.environ.get("FILMPRINT_TELA_BASE_URL", "").strip()
    host = urlparse(base).hostname if base else None
    if host not in ("127.0.0.1", "localhost"):
        raise HTTPException(status_code=503, detail="未設定本機 tela 引擎（FILMPRINT_TELA_BASE_URL）")
    return tela.HttpTransport(base)


@router.post("/plan", summary="每鏡出片請求規劃（dry-run，不連引擎）")
async def plan(body: PlanIn, user: Any = Depends(get_current_user), db: AsyncSession = Depends(get_db)) -> dict[str, Any]:
    await _authorize(user, db, body.project_id)
    plans = _plans(body)
    return {"mode": body.mode, "music": plans[0].music, "models": plans[0].models, "shots": [_view(p) for p in plans]}


@router.post("/render", summary="逐鏡送 tela 出片（需 confirm_gpu）")
async def render(body: PlanIn, user: Any = Depends(get_current_user), db: AsyncSession = Depends(get_db)) -> dict[str, Any]:
    await _authorize(user, db, body.project_id)
    if not body.confirm_gpu:
        raise HTTPException(status_code=400, detail="出片會使用 GPU，必須明確 confirm_gpu=true")
    plans = sorted(_plans(body), key=lambda p: p.shot_no)
    if len({p.shot_no for p in plans}) != len(plans):
        raise HTTPException(status_code=400, detail="鏡頭序號重複")
    transport = _client_factory()
    root = STATIC_ROOT.resolve()
    results: list[dict[str, Any]] = []
    for p in plans:
        try:
            data = await run_in_threadpool(tela.render_shot, transport, p)
            if body.project_id is not None:
                url = director_state.save_shot(root, body.project_id, p.shot_no, data)
            else:
                name = f"{uuid.uuid4().hex}.mp4"
                director_state.write_atomic(root / "generated" / "director" / name, data)
                url = f"/static/generated/director/{name}"
        except (tela.TelaRenderError, OSError) as exc:
            raise HTTPException(status_code=502, detail=f"第 {p.shot_no} 鏡出片失敗：{exc}") from exc
        results.append({"shot_no": p.shot_no, "url": url})
    return {"mode": body.mode, "music": plans[0].music, "shots": results}


@router.get("/status/{project_id}", summary="逐鏡成果與組裝狀態（取自實際檔案）")
async def status(project_id: int, user: Any = Depends(get_current_user), db: AsyncSession = Depends(get_db)) -> dict[str, Any]:
    if project_id <= 0:
        raise HTTPException(status_code=404, detail="not found")
    await _authorize(user, db, project_id)
    return director_state.status(STATIC_ROOT.resolve(), project_id)


class AssembleIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    project_id: int = Field(gt=0)
    mode: str
    expected_shots: list[int] = Field(min_length=1, max_length=200)
    music_url: str | None = None
    # W4140：聲音模式與旁白（皆選填；未傳 audio_mode 時維持 mode 的原有配樂行為）。
    audio_mode: Literal["bed", "lead", "original", "mute"] | None = None
    voiceover_url: str | None = None


@router.post("/assemble", summary="依 shot_no 串接成片並依模式混入配樂")
async def assemble(body: AssembleIn, user: Any = Depends(get_current_user), db: AsyncSession = Depends(get_db)) -> dict[str, Any]:
    await _authorize(user, db, body.project_id)
    spec = tela.MODES.get(body.mode)
    if spec is None:
        raise HTTPException(status_code=400, detail=f"未知產出模式：{body.mode}")
    root = STATIC_ROOT.resolve()
    expected = sorted(set(body.expected_shots))
    have = set(director_state.status(root, body.project_id)["generated"])
    missing = [n for n in expected if n not in have]
    if missing:
        raise HTTPException(status_code=409, detail=f"尚未生成的鏡頭：{missing}")
    music = None
    if body.music_url:
        try:
            music = Path(director_refs.resolve_static_ref(body.music_url, root))
        except tela.TelaRequestError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
    voiceover = None
    if body.voiceover_url:
        try:
            voiceover = Path(director_refs.resolve_static_ref(body.voiceover_url, root))
        except tela.TelaRequestError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
    ffmpeg = shutil.which("ffmpeg")
    if not ffmpeg:
        raise HTTPException(status_code=503, detail="找不到 ffmpeg")
    clips = [(n, director_state.resolve_shot_path(root, body.project_id, n)) for n in expected]
    role = body.audio_mode if body.audio_mode in ("bed", "lead") else spec["music"]
    try:
        await run_in_threadpool(asm.assemble, clips, director_state.assembled_path(root, body.project_id),
                                music=music, role=role, ffmpeg=ffmpeg,
                                audio_mode=body.audio_mode, voiceover=voiceover)
    except asm.AssembleError as exc:
        raise HTTPException(status_code=502, detail=str(exc)) from exc
    return {"music": spec["music"], "url": director_state.status(root, body.project_id)["assembled_url"]}


class InpaintIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    project_id: int = Field(gt=0)
    canvas: str
    mask: str
    prompt: str
    denoise: float = 0.6
    facefix: bool = False
    confirm_gpu: bool = False


@router.post("/inpaint", summary="局部重繪（tela 同步生圖，需 confirm_gpu）")
async def inpaint(body: InpaintIn, user: Any = Depends(get_current_user), db: AsyncSession = Depends(get_db)) -> dict[str, Any]:
    await _authorize(user, db, body.project_id)
    if not body.confirm_gpu:
        raise HTTPException(status_code=400, detail="局部重繪會使用 GPU，必須明確 confirm_gpu=true")
    root = STATIC_ROOT.resolve()
    try:
        canvas = director_refs.resolve_static_ref(body.canvas, root)
        mask = director_refs.resolve_static_ref(body.mask, root)
        plan_ = tela.build_inpaint_request(canvas, mask, body.prompt, denoise=body.denoise, facefix=body.facefix)
    except tela.TelaRequestError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    transport = _client_factory()
    try:
        png = await run_in_threadpool(tela.render_inpaint, transport, plan_)
        name = f"inpaint_{uuid.uuid4().hex}.png"
        director_state.write_atomic(director_state.project_dir(root, body.project_id) / name, png)
    except (tela.TelaRenderError, OSError) as exc:
        raise HTTPException(status_code=502, detail=f"局部重繪失敗：{exc}") from exc
    return {"url": f"/static/generated/director/p{body.project_id}/{name}"}


# ---- W4150：本機素材上傳（圖片／音訊／影片白名單，原子寫入專案 uploads 目錄）----
MAX_UPLOAD_BYTES = 200 * 1024 * 1024
_UPLOAD_KINDS = {
    ".png": "image", ".jpg": "image", ".jpeg": "image", ".webp": "image",
    ".mp3": "audio", ".wav": "audio", ".m4a": "audio", ".ogg": "audio",
    ".mp4": "video", ".mov": "video", ".webm": "video",
}
_SAFE_NAME_RE = re.compile(r"[^A-Za-z0-9._-]+")


def _safe_upload_name(original: str) -> str:
    """安全檔名：去路徑組件、非安全字元換底線、限制長度；空字串退回 'file'。"""
    name = Path(original or "").name
    name = _SAFE_NAME_RE.sub("_", name).strip("._") or "file"
    return name[:120]


@router.post("/upload/{project_id}", summary="上傳本機素材（副檔名白名單；原子寫入 p{pid}/uploads/）")
async def upload_asset(project_id: int, user: Any = Depends(get_current_user),
                       db: AsyncSession = Depends(get_db), file: UploadFile = File(...)) -> dict[str, Any]:
    await _authorize(user, db, project_id)
    original = str(file.filename or "")
    kind = _UPLOAD_KINDS.get(Path(original).suffix.lower())
    if kind is None:
        raise HTTPException(status_code=400, detail=f"不支援的檔案類型：{Path(original).suffix or '(無副檔名)'}")
    data = bytearray()
    while chunk := await file.read(1024 * 1024):
        data.extend(chunk)
        if len(data) > MAX_UPLOAD_BYTES:
            raise HTTPException(status_code=413, detail="檔案超過 200MB 上限")
    if not data:
        raise HTTPException(status_code=400, detail="檔案是空的")
    root = STATIC_ROOT.resolve()
    up_dir = director_state.project_dir(root, project_id) / "uploads"
    up_dir.mkdir(parents=True, exist_ok=True)
    name = f"{uuid.uuid4().hex}_{_safe_upload_name(original)}"
    director_state.write_atomic(up_dir / name, bytes(data))
    return {"url": director_state.static_url(project_id, "uploads", name), "kind": kind, "name": original}


# ---- W4152：本機 Qwen3-TTS 試聽代理（極薄轉發；fail-closed，不噴 traceback）----
TTS_DEFAULT_BASE = "http://127.0.0.1:8190"
TTS_TIMEOUT_S = 120.0
TTS_VOICES = frozenset({"Vivian", "Serena", "Uncle_Fu", "Dylan", "Eric", "Ryan", "Aiden", "Ono_Anna", "Sohee"})
# 前端常用中文標籤 → Qwen3-TTS 支援音色（未知音色一律退回 Uncle_Fu）。
_TTS_VOICE_ALIASES = {
    "沉穩男聲": "Uncle_Fu", "冷靜旁白": "Uncle_Fu",
    "知性女聲": "Vivian", "溫柔女聲": "Serena",
    "北京男聲": "Dylan", "四川男聲": "Eric",
}


class TtsPreviewIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    text: str = Field(min_length=1, max_length=500)
    voice: str = "Uncle_Fu"
    language: str = "Chinese"


def _resolve_tts_voice(voice: str) -> str:
    """前端中文標籤／已知音色 ID（大小寫不敏感）→ Qwen3-TTS 音色；未知退回 Uncle_Fu。"""
    v = str(voice or "").strip()
    if v in TTS_VOICES:
        return v
    mapped = _TTS_VOICE_ALIASES.get(v)
    if mapped is not None:
        return mapped
    lowered = v.lower()
    for known in TTS_VOICES:
        if lowered == known.lower():
            return known
    return "Uncle_Fu"


def _tts_base_url() -> str:
    """LOCAL_QWEN3_TTS_BASE_URL（預設 127.0.0.1:8190）；僅允許本機，否則 503。"""
    base = os.environ.get("LOCAL_QWEN3_TTS_BASE_URL", "").strip() or TTS_DEFAULT_BASE
    if urlparse(base).hostname not in ("127.0.0.1", "localhost"):
        raise HTTPException(status_code=503, detail="LOCAL_QWEN3_TTS_BASE_URL 僅允許 127.0.0.1/localhost")
    return base.rstrip("/")


def _tts_http_post(base: str, payload: dict[str, Any]) -> bytes:
    """預設 HTTP 傳輸（測試可注入 _TTS_POST 取代）：POST /v1/audio/speech（response_format=wav）。"""
    import httpx

    r = httpx.post(base + "/v1/audio/speech", json=payload, timeout=TTS_TIMEOUT_S)
    r.raise_for_status()
    return r.content


_TTS_POST: Callable[[str, dict[str, Any]], bytes] = _tts_http_post


@router.post("/tts-preview", summary="本機 Qwen3-TTS 試聽（代理本機語音合成，fail-closed）")
async def tts_preview(body: TtsPreviewIn, user: Any = Depends(get_current_user)) -> Response:
    base = _tts_base_url()
    payload = {"model": "qwen3-tts", "input": body.text, "voice": _resolve_tts_voice(body.voice),
               "language": body.language, "response_format": "wav"}
    try:
        wav = _TTS_POST(base, payload)
    except HTTPException:
        raise
    except Exception:  # 逾時／連線拒絕／上游 4xx-5xx：fail-closed，不外洩堆疊
        raise HTTPException(status_code=502, detail="本機 TTS 合成失敗或逾時")
    if not wav:
        raise HTTPException(status_code=502, detail="本機 TTS 回傳空音訊")
    return Response(content=wav, media_type="audio/wav")


# ---- W4156：台詞語音生成存檔（複用 TTS 代理與音色映射；fail-closed）----
class DialogueAudioIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    shot_no: int = Field(gt=0)
    role_slot: int = Field(ge=1, le=3)
    text: str = Field(min_length=1, max_length=500)
    voice: str = "Uncle_Fu"
    language: str = "Chinese"


@router.post("/dialogue-audio/{project_id}", summary="台詞語音生成存檔（本機 Qwen3-TTS 合成 wav；fail-closed）")
async def dialogue_audio(project_id: int, body: DialogueAudioIn,
                         user: Any = Depends(get_current_user), db: AsyncSession = Depends(get_db)) -> dict[str, Any]:
    await _authorize(user, db, project_id)
    base = _tts_base_url()
    payload = {"model": "qwen3-tts", "input": body.text, "voice": _resolve_tts_voice(body.voice),
               "language": body.language, "response_format": "wav"}
    try:
        wav = _TTS_POST(base, payload)
    except HTTPException:
        raise
    except Exception:  # 逾時／連線拒絕／上游錯誤：fail-closed，不外洩堆疊
        raise HTTPException(status_code=502, detail="本機 TTS 合成失敗或逾時")
    if not wav:
        raise HTTPException(status_code=502, detail="本機 TTS 回傳空音訊")
    root = STATIC_ROOT.resolve()
    audio_dir = director_state.project_dir(root, project_id) / "audio"
    audio_dir.mkdir(parents=True, exist_ok=True)
    name = f"shot_{body.shot_no:03d}_role{body.role_slot}.wav"
    director_state.write_atomic(audio_dir / name, wav)
    return {"url": director_state.static_url(project_id, "audio", name),
            "role_slot": body.role_slot, "name": f"角色{body.role_slot}台詞.wav"}


# ---- W4156：MiniMax-H3 Skill 逐鏡提示詞格式化（純確定性規則；零 LLM、零 GPU）----
class H3ShotBinding(BaseModel):
    model_config = ConfigDict(extra="forbid")
    role_slot: int = Field(ge=1, le=3)
    name: str = Field(min_length=1, max_length=64)
    appearance: str = Field(min_length=1, max_length=200)


class H3FormatIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    description: str = Field(min_length=1, max_length=1000)
    shot_size: str = ""
    camera_angle: str = ""
    camera_movement: str = ""
    bindings: list[H3ShotBinding] = Field(default_factory=list, max_length=3)
    has_blockout_video: bool = False
    inherit_prev_frame: bool = False
    no_subtitles: bool = True  # 產品無字幕鎖定預設開啟（對齊 W4140）


def _format_h3_prompt(body: H3FormatIn) -> str:
    """確定性組裝：畫面描述＋鏡頭語言 → 角色綁定（外觀寫死＋Audio 防搶話）→ 三護欄。同輸入必同輸出。"""
    scene = body.description.strip()
    cam_bits = [x.strip() for x in (body.shot_size, body.camera_angle, body.camera_movement) if x.strip()]
    if cam_bits:
        scene = f"{scene}（{'、'.join(cam_bits)}）"
    parts = [scene]
    for b in sorted(body.bindings, key=lambda item: item.role_slot):
        parts.append(f"<Picture {b.role_slot}> 是{b.name}，{b.appearance}；"
                     f"{b.name}的台詞只從 <Audio {b.role_slot}> 發聲，其他角色不得搶話。")
    if body.has_blockout_video:
        parts.append("僅參考 <Video 1> 走位運鏡，完全忽略灰模材質，外觀嚴格取自參考圖片。")
    if body.inherit_prev_frame:
        parts.append("首幀承接前一鏡最後畫面，維持角色位置與光線連續。")
    if body.no_subtitles:
        parts.append(tela.NO_SUBTITLE_GUARD)
    return " ".join(parts)


@router.post("/h3-format-shot", summary="MiniMax-H3 逐鏡提示詞格式化（純確定性規則；零 LLM、零 GPU）")
async def h3_format_shot(body: H3FormatIn, user: Any = Depends(get_current_user)) -> dict[str, Any]:
    return {"prompt": _format_h3_prompt(body)}
