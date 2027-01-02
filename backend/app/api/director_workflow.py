"""導演台工作流後端接線：每鏡出片請求規劃（dry-run）、tela 出片、逐鏡成果狀態、組裝配樂、局部重繪。

/plan 只算請求，不連引擎；/render、/inpaint 必須 confirm_gpu=true 且設了本機 FILMPRINT_TELA_BASE_URL
才會連 tela serve，否則 fail-closed。帶 project_id 的請求一律先過專案權限檢查。
"""
from __future__ import annotations

import asyncio
import io
import hashlib
import json
import os
import re
import shutil
import subprocess
import tempfile
import uuid
import wave
from pathlib import Path
from typing import Annotated, Any, Callable, Literal
from urllib.parse import urlparse

from fastapi import APIRouter, Depends, File, HTTPException, Response, UploadFile
from fastapi.concurrency import run_in_threadpool
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.director_core import _require_drama_project_access as require_project_access
from app.database import get_db
from app.deps import get_current_user
from app.services import director_assemble as asm
from app.services import director_absorb_media as absorb
from app.services import director_refs, director_scene_crop as scene_crop, director_skill, director_state
from app.services import tela_serve_client as tela
from app.services.storage import STATIC_ROOT

router = APIRouter(prefix="/director-workflow", tags=["director-workflow"])


class RefModIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    name: str
    strength: float = 1.0


class LoraItem(BaseModel):
    model_config = ConfigDict(extra="forbid")
    name: str = Field(min_length=1, max_length=128)
    weight: float = Field(default=1.0, ge=0.0, le=2.0)


class ShotIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    shot_no: int
    prompt: str
    duration_s: float = 5
    refs: list[str] = Field(default_factory=list, max_length=200)
    character_refs: list[str] = Field(default_factory=list, max_length=200)
    loras: list[LoraItem] = Field(default_factory=list)  # W4158：LoRA 參數（weight 0–2）
    # W4145：MiniMax-H3 多模態參考（音訊／影片）；上限 9/3/3、總計 12 由 build_shot_request 嚴格校驗。
    audio_refs: list[str] = Field(default_factory=list, max_length=200)
    video_refs: list[str] = Field(default_factory=list, max_length=200)
    size: str | None = None
    seed: int | None = None
    refmod: RefModIn | None = None
    # W4162：鏡位與情緒語氣（選填；build_shot_request 保底併入 prompt）
    shot_size: str = ""
    camera_angle: str = ""
    camera_move: str = ""
    emotions: list[str] = Field(default_factory=list, max_length=10)
    # W4201：明確場景標記——有場景定稿圖時前端送 true；build_shot_request 據此加防白底護欄。
    has_scene_ref: bool = False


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


def _apply_closeup_scene_crop(data: dict[str, Any], shot: ShotIn, ref_cap: int, root: Path) -> None:
    """W4225＋W4229＋W4231：近景／特寫且只有一張場景定稿圖時，以裁切放大局部背景替換原廣角場景圖。

    條件：has_scene_ref、鏡別屬近景族、恰有一張場景圖（無手動加反打角），且共用 tela 的實際圖片
    保留邏輯（kept_image_refs）——「character_refs＋image_refs」實際送進引擎的最後一張（kept[-1]）
    仍是該場景圖時才裁切。混合影音圖片上限 min(ref_cap,9)、純圖 min(ref_cap,15)；尾端場景圖會被裁掉
    即絕不裁切。檔不存在、stat 失敗、dest 越出 STATIC_ROOT 或裁切失敗保留原圖（fail-safe，絕不阻斷出片）。
    """
    refs = data["refs"]
    if not shot.has_scene_ref or not scene_crop.is_closeup_size(shot.shot_size):
        return
    scene_idxs = [i for i, r in enumerate(refs) if scene_crop.is_scene_file(r)]
    if len(scene_idxs) != 1:
        return
    scene_path = refs[scene_idxs[0]]
    # W4231：共用 tela 實際圖片保留邏輯——最後一張實際送進引擎的圖仍是該場景圖才裁切。
    kept = tela.kept_image_refs(character_refs=data["character_refs"], refs=refs,
                                audio_refs=data["audio_refs"], video_refs=data["video_refs"], ref_cap=ref_cap)
    if not kept or kept[-1] != scene_path:
        return
    src = Path(scene_path)
    dest = scene_crop.closeup_dest_for(src)
    if dest is None:
        return  # W4229：stat 失敗 → 保留原圖
    cropped = scene_crop.crop_closeup_scene_bg(src, dest, root=root)
    if cropped is not None:
        refs[scene_idxs[0]] = str(cropped)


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
            # W4225：近景／特寫有場景圖→裁切放大局部背景替換原廣角場景圖（plan 與 render 共用）。
            _apply_closeup_scene_crop(data, s, body.ref_cap, root)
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
    # W4235：music_only＝MV 鎖原曲模式（完整原曲主音軌 100% 鎖定，不混模型雜音）。
    audio_mode: Literal["bed", "lead", "original", "mute", "music_only"] | None = None
    voiceover_url: str | None = None
    # W4195：音畫微調與首尾靜音修剪（皆選填；預設完全向後相容）。
    audio_offset_ms: int = Field(default=0, ge=-500, le=500)
    trim_dialogue_silence: bool = True
    # W4225：選配輕量去閃爍（預設 False 完全向後相容）；開啟時組裝視訊濾鏡加入 deflicker=mode=pm:size=5。
    deflicker: bool = False
    # W4235：MV 卡點組裝——每鏡精準裁切的影片秒數（0.5–15.0）；僅 music_only＋music_url 時可用，
    # 長度必與鏡頭數相符；未傳時維持原行為。
    shot_durations: list[Annotated[float, Field(ge=0.5, le=15.0)]] | None = None


def _verify_dialogue_receipts(root: Path, project_id: int, expected: list[int]) -> None:
    workspace = director_state.load_workspace(root, project_id)
    if not workspace:
        return
    by_shot = {shot["shot_no"]: shot["id"] for shot in workspace.get("shots", [])
               if isinstance(shot, dict) and "shot_no" in shot and "id" in shot}
    dialogues = workspace.get("dialogues", {})
    audio = director_state.project_dir(root, project_id) / "audio"
    for number in expected:
        shot_id = by_shot.get(number)
        if shot_id is None:
            continue
        for role in (1, 2, 3):
            wav = audio / f"shot_{number:03d}_role{role}.wav"
            receipt = audio / (wav.name + ".receipt.json")
            if not receipt.is_file():
                continue
            lines = [line["text"].strip() for line in dialogues.get(shot_id, [])
                     if line.get("roleSlot") == role and isinstance(line.get("text"), str)
                     and line["text"].strip()]
            try:
                saved = json.loads(receipt.read_text(encoding="utf-8"))
                matched = (len(lines) == 1 and wav.is_file()
                           and saved["input_sha256"] == hashlib.sha256(lines[0].encode("utf-8")).hexdigest()
                           and saved["wav_sha256"] == hashlib.sha256(wav.read_bytes()).hexdigest())
            except (KeyError, OSError, ValueError, TypeError):
                matched = False
            if not matched:
                raise HTTPException(status_code=409, detail=f"Shot {number}, role {role}: dialogue audio does not match the saved script. Regenerate the line.")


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
    # W4235：shot_durations 僅用於 music_only＋music_url 的 MV 鎖原曲組裝，長度必與鏡頭數相符。
    # W4247：music_only 必附 music_url 與 shot_durations，缺一即 400，絕不產出無聲片。
    if body.audio_mode == "music_only":
        if music is None:
            raise HTTPException(status_code=400, detail="music_only 必須附 music_url")
        if body.shot_durations is None:
            raise HTTPException(status_code=400, detail="music_only 必須附 shot_durations")
    if body.shot_durations is not None:
        if body.audio_mode != "music_only" or music is None:
            raise HTTPException(status_code=400,
                                detail="shot_durations 僅用於 music_only 且附 music_url 的 MV 鎖原曲組裝")
        if len(body.shot_durations) != len(expected):
            raise HTTPException(status_code=400,
                                detail=f"shot_durations 長度（{len(body.shot_durations)}）與鏡頭數（{len(expected)}）不符")
    ffmpeg = shutil.which("ffmpeg")
    if not ffmpeg:
        raise HTTPException(status_code=503, detail="找不到 ffmpeg")
    clips = [(n, director_state.resolve_shot_path(root, body.project_id, n)) for n in expected]
    if body.audio_mode == "original":
        await run_in_threadpool(_verify_dialogue_receipts, root, body.project_id, expected)
    role = body.audio_mode if body.audio_mode in ("bed", "lead") else spec["music"]
    try:
        await run_in_threadpool(asm.assemble, clips, director_state.assembled_path(root, body.project_id),
                                music=music, role=role, ffmpeg=ffmpeg,
                                audio_mode=body.audio_mode, voiceover=voiceover,
                                audio_offset_ms=body.audio_offset_ms, trim_dialogue_silence=body.trim_dialogue_silence,
                                deflicker=body.deflicker, shot_durations=body.shot_durations)
    except asm.AssembleError as exc:
        raise HTTPException(status_code=502, detail=str(exc)) from exc
    return {"music": spec["music"], "url": director_state.status(root, body.project_id)["assembled_url"]}


# ---- W4235：AI MV V2——拍點自動切鏡＋對唱原曲音段切片 ----

class MvAutoShotsIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    audio_url: str
    bpm_hint: float | None = Field(default=None, ge=30, le=300)
    density: Literal["slow", "normal", "fast"] = "normal"
    max_shots: int = Field(default=24, ge=2, le=60)


# 各密度每鏡目標小節數（×小節長 4*60/bpm）與夾限（秒）；None＝verse 交錯 2/1 小節。
_MV_TARGET_BARS = {
    "slow": {"intro": 2.0, "verse": 2.0, "chorus": 2.0, "outro": 2.0},
    "normal": {"intro": 2.0, "verse": None, "chorus": 1.0, "outro": 2.0},
    "fast": {"intro": 1.0, "verse": 1.0, "chorus": 0.5, "outro": 1.0},
}
_MV_CLAMP = {"slow": (3.0, 8.0), "normal": (2.0, 6.0), "fast": (1.5, 4.0)}
_MV_ENERGY = {"intro": "low", "verse": "medium", "chorus": "high", "outro": "low"}
# W4467：六句改英文（終審必修：最終提示詞不得含中文）；key 組合與語意不變。
_MV_HINT = {
    ("intro", "broll"): "Intro ambience empty shot, slow push establishing the main visual tone",
    ("outro", "broll"): "Outro closing empty shot, fading out the main visual",
    ("verse", "singing"): "Verse singer duet perspective, matching the lyric emotion",
    ("verse", "broll"): "Verse pure-visual empty shot, extending the scene narrative",
    ("chorus", "singing"): "Chorus high-energy duet, tight rhythm locked to the beat",
    ("chorus", "broll"): "Chorus high-energy visual flash, cuts locked to the beat",
}


def _mv_cut_shots(analysis: dict[str, Any], density: str, max_shots: int) -> list[dict[str, Any]]:
    """依 BPM 小節長切出連續不重疊、覆蓋整曲的分鏡清單（純確定性規則，零 GPU）。

    intro/outro 一律 broll；verse/chorus 交替 singing/broll（起於 singing）。
    段落邊界截斷的最後一鏡可能短於夾限下限（邊界所致），但必大於 0 且不超上限。
    W4239：輸出精度（3 位小數）下剩餘尾端過短時直接併入上一鏡尾端，
    確保每鏡 duration_s > 0、start_s < end_s、時間軸連續無零長度鏡頭。
    W4247：併回門檻由 ≤0.05s 改為 <0.5s，與 AssembleIn.shot_durations（ge=0.5）及
    director_assemble.py（每項 0.5–15.0）的下界一致，確保每鏡 duration_s ≥0.5；
    全曲短於 0.5s 時只出一鏡覆蓋全曲；首段過短未出鏡時首鏡起點回補至 0。
    """
    duration = float(analysis["duration_s"])
    bpm = float(analysis["bpm"])
    bar = 4 * 60 / bpm
    lo, hi = _MV_CLAMP[density]
    # W4247：全曲短於 0.5s 下界 → 只出一鏡覆蓋全曲。
    if round(duration, 3) < 0.5:
        return [{"shot_no": 1, "start_s": 0.0, "end_s": round(duration, 3),
                 "duration_s": round(duration, 3), "section": "intro",
                 "energy": _MV_ENERGY["intro"], "shot_type": "broll",
                 "prompt_hint": _MV_HINT[("intro", "broll")]}]
    spans = [("intro", 0.0, float(analysis["verse_s"])),
             ("verse", float(analysis["verse_s"]), float(analysis["chorus_s"])),
             ("chorus", float(analysis["chorus_s"]), float(analysis["outro_s"])),
             ("outro", float(analysis["outro_s"]), duration)]
    shots: list[dict[str, Any]] = []
    carry: float | None = None  # W4247：前段過短未出鏡時，把其起點延入下一段首鏡
    for name, a, b in spans:
        if b - a <= 1e-6 or len(shots) >= max_shots:
            continue
        idx = 0
        t = carry if carry is not None else a
        carry = None
        while t < b - 1e-6 and len(shots) < max_shots:
            # W4247：剩餘尾端 <0.5 秒 → 併入上一鏡尾端，確保每鏡不低於組裝下界 0.5s。
            if b - t < 0.5:
                if shots:
                    prev = shots[-1]
                    prev["end_s"] = round(b, 3)
                    prev["duration_s"] = round(prev["end_s"] - prev["start_s"], 3)
                elif carry is None:
                    carry = t  # 尚無任何鏡：延後由下一段首鏡起點覆蓋
                t = b
                break
            if name == "verse" and density == "normal":
                bars = 2.0 if idx % 2 == 0 else 1.0
            else:
                bars = _MV_TARGET_BARS[density][name]
            target = min(max(bars * bar, lo), hi)
            end = min(t + target, b)
            if name in ("intro", "outro"):
                shot_type = "broll"
            else:
                shot_type = "singing" if idx % 2 == 0 else "broll"
            shots.append({"shot_no": len(shots) + 1,
                          "start_s": round(t, 3), "end_s": round(end, 3),
                          "duration_s": round(end - t, 3), "section": name,
                          "energy": _MV_ENERGY[name], "shot_type": shot_type,
                          "prompt_hint": _MV_HINT[(name, shot_type)]})
            t = end
            idx += 1
    # W4247：首段過短（<0.5s）未出鏡時，首鏡起點回補至 0，確保覆蓋自曲首起。
    if shots and shots[0]["start_s"] > 1e-6:
        shots[0]["start_s"] = 0.0
        shots[0]["duration_s"] = round(shots[0]["end_s"], 3)
    return shots


@router.post("/mv-auto-shots", summary="MV 拍點自動切鏡（依 BPM 與密度切出對齊小節拍點的分鏡清單）")
async def mv_auto_shots(body: MvAutoShotsIn, user: Any = Depends(get_current_user)) -> dict[str, Any]:
    root = STATIC_ROOT.resolve()
    try:
        audio = Path(director_refs.resolve_static_ref(body.audio_url, root))
    except tela.TelaRequestError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    analysis = await run_in_threadpool(absorb.analyze_audio, audio, body.bpm_hint)
    shots = _mv_cut_shots(analysis, body.density, body.max_shots)
    return {"duration_s": analysis["duration_s"], "bpm": analysis["bpm"],
            "bpm_source": analysis["bpm_source"],
            "sections": {"intro_s": analysis["intro_s"], "verse_s": analysis["verse_s"],
                         "chorus_s": analysis["chorus_s"], "outro_s": analysis["outro_s"]},
            "shots": shots}


def _wav_slice_ok(path: Path, expected_s: float) -> bool:
    """切片成品必為 24kHz 單聲道 PCM WAV、實際音框數 >0 且時長吻合（誤差 ≤0.2 秒）。

    W4239：0-frame 空 WAV 一律視為無效，絕不發布或回 200。
    """
    try:
        with wave.open(str(path), "rb") as w:
            if w.getnchannels() != 1 or w.getframerate() != 24000:
                return False
            if w.getnframes() <= 0:
                return False
            return abs(w.getnframes() / w.getframerate() - expected_s) <= 0.2
    except (OSError, wave.Error):
        return False


class MvSliceVocalIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    audio_url: str
    shot_no: int = Field(gt=0)
    start_s: float = Field(ge=0)
    end_s: float = Field(ge=0)


@router.post("/mv-slice-vocal/{project_id}", summary="歌手對唱：FFmpeg 精準切片原曲音段（24kHz 單聲道 WAV）")
async def mv_slice_vocal(project_id: int, body: MvSliceVocalIn,
                         user: Any = Depends(get_current_user), db: AsyncSession = Depends(get_db)) -> dict[str, Any]:
    await _authorize(user, db, project_id)
    span = body.end_s - body.start_s
    if span <= 0:
        raise HTTPException(status_code=400, detail="end_s 必須大於 start_s")
    if span > 15.0:
        raise HTTPException(status_code=400, detail="單段切片不得超過 15 秒")
    root = STATIC_ROOT.resolve()
    try:
        src = Path(director_refs.resolve_static_ref(body.audio_url, root))
    except tela.TelaRequestError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    ffmpeg = shutil.which("ffmpeg")
    if not ffmpeg:
        raise HTTPException(status_code=503, detail="找不到 ffmpeg")
    # W4239：切前先用 ffprobe 檢查來源音長——start_s 達或超過來源音長直接 400，絕不切出空段。
    src_dur = asm._audio_seconds(ffmpeg, src)
    if src_dur <= 0:
        raise HTTPException(status_code=400, detail="來源音長讀取失敗")
    if body.start_s >= src_dur:
        raise HTTPException(status_code=400, detail=f"start_s 超過來源音長（{src_dur:.3f}s）")
    audio_dir = director_state.project_dir(root, project_id) / "audio"
    audio_dir.mkdir(parents=True, exist_ok=True)
    name = f"mv_shot_{body.shot_no:03d}.wav"
    dest = audio_dir / name
    if not dest.resolve().is_relative_to(root):
        raise HTTPException(status_code=400, detail="切片輸出越出 STATIC_ROOT")
    fd, tmp_name = tempfile.mkstemp(dir=audio_dir, suffix=".part.wav")
    os.close(fd)
    tmp = Path(tmp_name)
    cmd = [ffmpeg, "-hide_banner", "-y", "-ss", f"{body.start_s:.6f}", "-i", str(src),
           "-t", f"{span:.6f}", "-ar", "24000", "-ac", "1", "-c:a", "pcm_s16le", str(tmp)]
    try:
        r = subprocess.run(cmd, capture_output=True, text=True, timeout=120)
    except (OSError, subprocess.SubprocessError) as exc:
        tmp.unlink(missing_ok=True)
        raise HTTPException(status_code=502, detail="切片失敗") from exc
    if r.returncode != 0 or not tmp.is_file() or tmp.stat().st_size <= 44 or not _wav_slice_ok(tmp, span):
        tmp.unlink(missing_ok=True)
        raise HTTPException(status_code=502, detail="切片輸出無效")
    tmp.replace(dest)  # 原子替換；同 shot_no 再切直接覆寫
    return {"url": director_state.static_url(project_id, "audio", name),
            "shot_no": body.shot_no, "duration_s": round(span, 3)}


class WorkspaceIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    workspace: dict[str, Any]


class ProjectLorasIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    imageLoras: list[LoraItem] | None = Field(default=None, max_length=64)
    videoLoras: list[LoraItem] | None = Field(default=None, max_length=64)
    textModel: str | None = Field(default=None, max_length=256)
    aspectRatio: Literal["9:16", "16:9", "1:1"] | None = None
    resolution: Literal["480p", "720p", "768p", "1080p"] | None = None


@router.get("/lora-settings/{project_id}")
async def get_project_loras(project_id: int, user: Any = Depends(get_current_user),
                            db: AsyncSession = Depends(get_db)) -> dict[str, Any]:
    await _authorize(user, db, project_id)
    path = director_state.project_dir(STATIC_ROOT, project_id) / "lora_settings.json"
    try:
        return {"settings": json.loads(path.read_text(encoding="utf-8"))}
    except FileNotFoundError:
        return {"settings": None}


@router.put("/lora-settings/{project_id}")
async def put_project_loras(project_id: int, body: ProjectLorasIn, user: Any = Depends(get_current_user),
                            db: AsyncSession = Depends(get_db)) -> dict[str, Any]:
    await _authorize(user, db, project_id)
    path = director_state.project_dir(STATIC_ROOT, project_id) / "lora_settings.json"
    try:
        previous = json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        previous = {}
    updated = {**previous, **body.model_dump(exclude_none=True)}
    director_state.write_atomic(path, json.dumps(updated, ensure_ascii=False).encode("utf-8"))
    return {"ok": True}


@router.get("/workspace/{project_id}")
async def get_workspace(project_id: int, user: Any = Depends(get_current_user),
                        db: AsyncSession = Depends(get_db)) -> dict[str, Any]:
    await _authorize(user, db, project_id)
    try:
        workspace = await run_in_threadpool(director_state.load_workspace, STATIC_ROOT.resolve(), project_id)
    except (OSError, ValueError) as exc:
        raise HTTPException(status_code=500, detail="Unable to read workspace") from exc
    return {"workspace": workspace}


@router.put("/workspace/{project_id}")
async def put_workspace(project_id: int, body: WorkspaceIn, user: Any = Depends(get_current_user),
                        db: AsyncSession = Depends(get_db)) -> dict[str, Any]:
    await _authorize(user, db, project_id)
    try:
        workspace = await run_in_threadpool(
            director_state.save_workspace, STATIC_ROOT.resolve(), project_id, body.workspace,
        )
    except director_state.WorkspaceTooLarge as exc:
        raise HTTPException(status_code=413, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status_code=400, detail="Invalid workspace JSON") from exc
    except OSError as exc:
        raise HTTPException(status_code=500, detail="Unable to save workspace") from exc
    return {"ok": True, "workspace": workspace}


class GenerateCharacterIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    role_slot: int = Field(ge=1, le=3)
    name: str = Field(min_length=1, max_length=64)
    description: str = Field(min_length=1, max_length=1000)
    confirm_gpu: bool = False
    ref_image_url: str | None = None


from app.services.comfy_still import ComfyStillError  # noqa: E402


def _project_image_model(project_id: int) -> str | None:
    """專案目前選的影像模型 id（單值或複選清單的主模型）；讀不到回 None（沿用 tela 預設）。"""
    try:
        from app.api.model_options import get_store
        value = get_store().get(project_id)["selection"].get("image")
    except Exception:  # noqa: BLE001
        return None
    if isinstance(value, (list, tuple)):
        value = value[0] if value else None
    return value if isinstance(value, str) else None


def _still_renderer_for(model_id: str | None):
    from app.services import comfy_still
    return comfy_still.make_still_renderer(model_id) if model_id in comfy_still.COMFY_STILL_MODELS else None


@router.post("/generate-character/{project_id}")
async def generate_character(project_id: int, body: GenerateCharacterIn,
                             user: Any = Depends(get_current_user),
                             db: AsyncSession = Depends(get_db)) -> dict[str, Any]:
    await _authorize(user, db, project_id)
    if not body.confirm_gpu:
        raise HTTPException(status_code=400, detail="Character generation requires confirm_gpu=true")
    root = STATIC_ROOT.resolve()
    ref_image_path = None
    if body.ref_image_url and body.ref_image_url.strip():
        try:
            ref_image_path = director_refs.resolve_static_ref(body.ref_image_url, root)
        except (tela.TelaRequestError, ValueError, OSError, RuntimeError) as exc:
            raise HTTPException(status_code=400, detail="Invalid or missing character reference image") from exc
    generation_mode = "i2i" if ref_image_path else "t2i"
    directory = director_state.project_dir(root, project_id)
    try:
        await run_in_threadpool(
            tela.render_character, directory, body.role_slot, body.name, body.description,
            ref_image_path=ref_image_path,
            still_renderer=_still_renderer_for(_project_image_model(project_id)),
        )
    except (OSError, SyntaxError, tela.TelaRenderError, ComfyStillError) as exc:
        raise HTTPException(status_code=502, detail="Character generation failed") from exc
    prefix = f"/static/generated/director/p{project_id}/role{body.role_slot}"
    return {"role_slot": body.role_slot, "name": body.name, "mode": generation_mode,
            "head_url": f"{prefix}_head.png", "sheet_url": f"{prefix}_sheet.png"}


class GenerateSceneIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    scene_slot: int = Field(ge=1, le=3)
    name: str = Field(min_length=1, max_length=64)
    description: str = Field(min_length=1, max_length=1000)
    lighting: str = Field(default="自然光", max_length=64)
    angle: Literal["main", "reverse"] = "main"
    ref_image_url: str | None = None
    confirm_gpu: bool = False


@router.post("/generate-scene/{project_id}")
async def generate_scene(project_id: int, body: GenerateSceneIn,
                         user: Any = Depends(get_current_user),
                         db: AsyncSession = Depends(get_db)) -> dict[str, Any]:
    await _authorize(user, db, project_id)
    if not body.confirm_gpu:
        raise HTTPException(status_code=400, detail="Scene generation requires confirm_gpu=true")
    root = STATIC_ROOT.resolve()
    ref_image_path = None
    if body.ref_image_url and body.ref_image_url.strip():
        try:
            ref_image_path = director_refs.resolve_static_ref(body.ref_image_url, root)
        except (tela.TelaRequestError, ValueError, OSError, RuntimeError) as exc:
            raise HTTPException(status_code=400, detail="Invalid or missing scene reference image") from exc
    filename = f"scene{body.scene_slot}_{body.angle}.png"
    path = director_state.project_dir(root, project_id) / filename
    try:
        await run_in_threadpool(
            tela.render_scene, path, body.name, body.description, body.lighting, body.angle,
            ref_image_path=ref_image_path,
            still_renderer=_still_renderer_for(_project_image_model(project_id)),
        )
    except (OSError, SyntaxError, tela.TelaRenderError, ComfyStillError) as exc:
        raise HTTPException(status_code=502, detail="Scene generation failed") from exc
    return {"scene_slot": body.scene_slot, "name": body.name, "angle": body.angle,
            "lighting": body.lighting, "mode": "i2i" if ref_image_path else "t2i",
            "url": director_state.static_url(project_id, filename)}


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
# W4162：情緒 → Qwen3-TTS instruct 中文語氣映射（未知情緒安全退回平靜）。
EMOTION_DEFAULT = "平靜"
_EMOTION_INSTRUCT = {
    "平靜": "以平穩沉靜的語氣朗讀，語速均勻平緩。",
    "開心": "以開心雀躍的語氣朗讀，語調上揚、節奏輕快。",
    "生氣": "以生氣不滿的語氣朗讀，語氣加重、語速略快。",
    "悲傷": "以悲傷低沉的語氣朗讀，語速放慢、帶嘆息感。",
    "緊張低語": "以緊張壓低的聲音耳語般朗讀，語速偏快、帶喘息。",
    "驚訝": "以驚訝的語氣朗讀，語調突然上揚後短暫停頓。",
}


def _emotion_instruct(emotion: str) -> str:
    key = str(emotion or "").strip()
    return _EMOTION_INSTRUCT.get(key) or _EMOTION_INSTRUCT[EMOTION_DEFAULT]
TTS_VOICES = frozenset({"Vivian", "Serena", "Uncle_Fu", "Dylan", "Eric", "Ryan", "Aiden", "Ono_Anna", "Sohee"})
# 前端常用中文標籤 → Qwen3-TTS 支援音色（未知音色一律退回 Uncle_Fu）。
_TTS_VOICE_ALIASES = {
    "沉穩男聲": "Uncle_Fu", "冷靜旁白": "Uncle_Fu",
    "知性女聲": "Vivian", "溫柔女聲": "Serena",
    "北京男聲": "Dylan", "四川男聲": "Eric",
}


_TTS_VOICE_CATALOGS = {
    "qwen3-tts": {
        "Vivian": "知性女聲（Vivian）",
        "Serena": "溫柔女聲（Serena）",
        "Uncle_Fu": "沉穩男聲（Uncle_Fu）",
        "Dylan": "北京男聲（Dylan）",
        "Eric": "四川男聲（Eric）",
        "Ryan": "磁性男聲（Ryan）",
        "Aiden": "陽光男聲（Aiden）",
    },
    "edge-tts": {
        "zh-CN-XiaoxiaoNeural": "曉曉・溫柔女聲（Edge）",
        "zh-CN-XiaoyiNeural": "曉伊・活潑女聲（Edge）",
        "zh-TW-HsiaoChenNeural": "曉臻・台灣女聲（Edge）",
        "zh-CN-YunxiNeural": "雲希・陽光男聲（Edge）",
        "zh-CN-YunjianNeural": "雲健・沉穩男聲（Edge）",
        "zh-CN-YunyangNeural": "雲揚・專業男聲（Edge）",
        "zh-TW-YunJheNeural": "雲哲・台灣男聲（Edge）",
    },
    "indextts2": {
        "female_warm": "溫暖女聲（IndexTTS-2）",
        "female_bright": "明亮女聲（IndexTTS-2）",
        "male_calm": "沉穩男聲（IndexTTS-2）",
        "male_young": "年輕男聲（IndexTTS-2）",
    },
}
_EDGE_BY_LEGACY_VOICE = {
    "Vivian": "zh-CN-XiaoyiNeural",
    "Serena": "zh-CN-XiaoxiaoNeural",
    "Uncle_Fu": "zh-CN-YunjianNeural",
    "Dylan": "zh-CN-YunxiNeural",
    "Eric": "zh-CN-YunyangNeural",
}

_QWEN_BY_EDGE_VOICE = {
    **{edge.lower(): qwen for qwen, edge in _EDGE_BY_LEGACY_VOICE.items()},
    "zh-tw-hsiaochenneural": "Vivian",
    "zh-tw-yunjheneural": "Uncle_Fu",
}


@router.get("/tts-voices")
async def tts_voices(engine: str | None = None, user: Any = Depends(get_current_user)) -> dict[str, Any]:
    engine_id = "qwen3-tts" if engine is None else engine
    catalog = _TTS_VOICE_CATALOGS.get(engine_id)
    if catalog is None:
        raise HTTPException(status_code=400, detail="Unsupported TTS engine")
    available = await _tts_local_available(engine_id)
    return {"engine": engine_id, "available": available,
            "voices": [{"id": voice_id, "label": label} for voice_id, label in catalog.items()]}


class TtsPreviewIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    text: str = Field(min_length=1, max_length=500)
    voice: str = "Uncle_Fu"
    language: str = "Chinese"
    emotion: str = EMOTION_DEFAULT
    tts_engine: str | None = None


def _resolve_tts_voice(voice: str) -> str:
    v = str(voice or "").strip()
    if not v:
        return "Uncle_Fu"
    aliases = {**_TTS_VOICE_ALIASES, "male_young": "Uncle_Fu", "female_warm": "Vivian"}
    mapped = aliases.get(v, aliases.get(v.lower()))
    if mapped is not None:
        return mapped
    for known in TTS_VOICES:
        if v.lower() == known.lower():
            return known
    raise HTTPException(status_code=400, detail="Unsupported Qwen3-TTS voice")


def _tts_base_url() -> str:
    """LOCAL_QWEN3_TTS_BASE_URL（預設 127.0.0.1:8190）；僅允許本機，否則 503。"""
    base = os.environ.get("LOCAL_QWEN3_TTS_BASE_URL", "").strip() or TTS_DEFAULT_BASE
    if urlparse(base).hostname not in ("127.0.0.1", "localhost"):
        raise HTTPException(status_code=503, detail="LOCAL_QWEN3_TTS_BASE_URL 僅允許 127.0.0.1/localhost")
    return base.rstrip("/")


TTS_PROBE_TIMEOUT_S = 1.5


async def _tts_probe(host: str, port: int) -> bool:
    """TCP connect 探測本機 TTS 端點；失敗或逾時回 False（測試可 monkeypatch）。"""
    try:
        _, writer = await asyncio.wait_for(asyncio.open_connection(host, port), timeout=TTS_PROBE_TIMEOUT_S)
        writer.close()
        return True
    except (OSError, asyncio.TimeoutError):
        return False


def _tts_engine_endpoint(engine_id: str) -> tuple[str, int] | None:
    """引擎的本機端點(host, port)；edge-tts 為雲端（None＝免探測）；未設定或非本機回 None。"""
    if engine_id == "edge-tts":
        return None
    if engine_id == "indextts2":
        base = os.environ.get("LOCAL_INDEXTTS2_BASE_URL", "").strip().rstrip("/")
        if not base:
            return None
        endpoint = urlparse(base)
        if endpoint.scheme not in ("http", "https") or endpoint.hostname not in ("127.0.0.1", "localhost", "::1"):
            return None
        return endpoint.hostname, endpoint.port or (443 if endpoint.scheme == "https" else 80)
    base = os.environ.get("LOCAL_QWEN3_TTS_BASE_URL", "").strip() or TTS_DEFAULT_BASE
    endpoint = urlparse(base)
    if endpoint.scheme not in ("http", "https") or endpoint.hostname not in ("127.0.0.1", "localhost", "::1"):
        return None
    return endpoint.hostname, endpoint.port or 80


async def _tts_local_available(engine_id: str) -> bool:
    """W4285：誠實回報 TTS 可用性——本機引擎探測端點；雲端引擎（edge-tts）免探測。"""
    endpoint = _tts_engine_endpoint(engine_id)
    if endpoint is None:
        return engine_id == "edge-tts"
    return await _tts_probe(*endpoint)


def _tts_http_post(base: str, payload: dict[str, Any]) -> bytes:
    """預設 HTTP 傳輸（測試可注入 _TTS_POST 取代）：POST /v1/audio/speech（response_format=wav）。"""
    import httpx

    r = httpx.post(base + "/v1/audio/speech", json=payload, timeout=TTS_TIMEOUT_S)
    r.raise_for_status()
    return r.content


_TTS_POST: Callable[[str, dict[str, Any]], bytes] = _tts_http_post


@router.post("/tts-preview")
async def tts_preview(body: TtsPreviewIn, user: Any = Depends(get_current_user)) -> Response:
    wav = await run_in_threadpool(_synthesize_director_tts, body)
    return Response(content=wav, media_type="audio/wav")


class DialogueAudioIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    shot_no: int = Field(gt=0)
    role_slot: int = Field(ge=1, le=3)
    text: str = Field(min_length=1, max_length=500)
    voice: str = "Uncle_Fu"
    language: str = "Chinese"
    emotion: str = EMOTION_DEFAULT
    tts_engine: str | None = None


def _valid_pcm_wav(data: bytes) -> bool:
    try:
        with wave.open(io.BytesIO(data), "rb") as stream:
            expected = stream.getnframes() * stream.getnchannels() * stream.getsampwidth()
            return expected > 0 and expected <= len(data) and len(stream.readframes(stream.getnframes())) == expected
    except (EOFError, ValueError, wave.Error):
        return False


def _edge_tts_synth(text: str, voice: str, emotion: str) -> bytes:
    import edge_tts

    from app.services.voices import edge_tts_voice_for_speaker

    ffmpeg = shutil.which("ffmpeg")
    if not ffmpeg:
        raise RuntimeError("ffmpeg unavailable")
    speaker = voice.strip()
    if not re.fullmatch(r"[a-z]{2,3}-[A-Z]{2}(?:-[A-Za-z0-9]+)+Neural", speaker):
        legacy = _TTS_VOICE_ALIASES.get(speaker, speaker)
        speaker = _EDGE_BY_LEGACY_VOICE.get(legacy) or edge_tts_voice_for_speaker(speaker)
    with tempfile.TemporaryDirectory(prefix="director_edge_tts_") as temp:
        mp3 = Path(temp) / "speech.mp3"
        wav = Path(temp) / "speech.wav"
        communicate = edge_tts.Communicate(text, speaker, connect_timeout=30, receive_timeout=90)
        asyncio.run(communicate.save(str(mp3)))
        subprocess.run(
            [ffmpeg, "-v", "error", "-i", str(mp3), "-ar", "24000", "-ac", "1",
             "-c:a", "pcm_s16le", str(wav)],
            capture_output=True, check=True, timeout=30,
        )
        return wav.read_bytes()


_EDGE_TTS_SYNTH: Callable[[str, str, str], bytes] = _edge_tts_synth


def _synthesize_director_tts(body: TtsPreviewIn | DialogueAudioIn) -> bytes:
    import aiohttp
    import httpx

    from app.services.tts_production_gate import TtsGateError, assert_no_sapi

    engine = body.tts_engine or "qwen3-tts"
    if engine not in _TTS_VOICE_CATALOGS:
        raise HTTPException(status_code=400, detail="Unsupported TTS engine")
    try:
        assert_no_sapi(body.voice)
    except TtsGateError as exc:
        raise HTTPException(status_code=400, detail="Unsupported TTS voice") from exc

    requested_voice = body.voice
    if engine == "edge-tts":
        try:
            wav = _EDGE_TTS_SYNTH(body.text, body.voice, body.emotion)
            if not wav:
                raise ValueError("Edge-TTS returned empty audio")
            return wav
        except (aiohttp.ClientResponseError, httpx.HTTPStatusError) as exc:
            status = exc.status if isinstance(exc, aiohttp.ClientResponseError) else exc.response.status_code
            if status != 429:
                raise HTTPException(status_code=502, detail="Edge-TTS synthesis failed") from exc
        except (aiohttp.ClientConnectionError, httpx.TransportError, ConnectionError, TimeoutError):
            pass  # Retry on the local Qwen service below.
        except Exception as exc:
            raise HTTPException(status_code=502, detail="Edge-TTS synthesis failed") from exc
        engine = "qwen3-tts"
        requested_voice = _QWEN_BY_EDGE_VOICE.get(body.voice.strip().lower(), body.voice)
        try:
            requested_voice = _resolve_tts_voice(requested_voice)
        except HTTPException:
            # Edge also accepts native voices outside the director catalog.
            requested_voice = "Uncle_Fu"

    if engine == "indextts2":
        base = os.environ.get("LOCAL_INDEXTTS2_BASE_URL", "").strip().rstrip("/")
        if not base:
            raise HTTPException(status_code=503, detail="尚未設定本機 IndexTTS-2 服務")
        endpoint = urlparse(base)
        if endpoint.scheme not in ("http", "https") or endpoint.hostname not in ("127.0.0.1", "localhost", "::1"):
            raise HTTPException(status_code=503, detail="LOCAL_INDEXTTS2_BASE_URL must use a loopback HTTP URL")
        voice = body.voice
    else:
        base = _tts_base_url()
        voice = _resolve_tts_voice(requested_voice)

    payload = {"model": engine, "input": body.text, "text": body.text, "voice": voice,
               "language": body.language, "response_format": "wav", "instruct": _emotion_instruct(body.emotion)}
    try:
        wav = _TTS_POST(base, payload)
    except HTTPException:
        raise
    except Exception as exc:
        raise HTTPException(status_code=502, detail="本機 TTS 合成失敗或逾時") from exc
    if not wav:
        raise HTTPException(status_code=502, detail="本機 TTS 回傳空音訊")
    if engine == "qwen3-tts" and len(body.text) <= 30 and len(wav) > 380_000:
        try:
            retry = _TTS_POST(base, payload)
        except Exception:
            retry = b""
        candidates = [data for data in (wav, retry) if data and _valid_pcm_wav(data)]
        if not candidates:
            raise HTTPException(status_code=502, detail="TTS returned no valid WAV")
        wav = min(candidates, key=len)
    return wav


@router.post("/dialogue-audio/{project_id}", summary="Generate and save dialogue audio")
async def dialogue_audio(project_id: int, body: DialogueAudioIn,
                         user: Any = Depends(get_current_user), db: AsyncSession = Depends(get_db)) -> dict[str, Any]:
    await _authorize(user, db, project_id)
    wav = await run_in_threadpool(_synthesize_director_tts, body)
    root = STATIC_ROOT.resolve()
    audio_dir = director_state.project_dir(root, project_id) / "audio"
    audio_dir.mkdir(parents=True, exist_ok=True)
    name = f"shot_{body.shot_no:03d}_role{body.role_slot}.wav"
    director_state.write_atomic(audio_dir / name, wav)
    # Tie the receipt to the returned bytes: legacy WAVs have no provenance receipt.
    receipt = {"input_sha256": hashlib.sha256(body.text.encode("utf-8")).hexdigest(),
               "wav_sha256": hashlib.sha256(wav).hexdigest(),
               "requested_voice": body.voice, "requested_engine": body.tts_engine or "qwen3-tts"}
    director_state.write_atomic(audio_dir / (name + ".receipt.json"),
                                json.dumps(receipt, ensure_ascii=False).encode("utf-8"))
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
    has_scene_image: bool = False  # W4195：有場景定稿圖時併入防白底場景鎖定句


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
    if body.has_scene_image:
        parts.append(tela.SCENE_LOCK_GUARD)
    if body.no_subtitles:
        parts.append(tela.NO_SUBTITLE_GUARD)
    return " ".join(parts)


@router.post("/h3-format-shot", summary="MiniMax-H3 逐鏡提示詞格式化（純確定性規則；零 LLM、零 GPU）")
async def h3_format_shot(body: H3FormatIn, user: Any = Depends(get_current_user)) -> dict[str, Any]:
    return {"prompt": _format_h3_prompt(body)}


# ---- W4158：本機 LoRA 清單（FILMPRINT_LORA_DIR；*.safetensors 含一層子目錄）----
_LORA_IMAGE_HINTS = ("image", "flux", "sd")
_LORA_VIDEO_HINTS = ("video", "h3", "wan", "ltx")
LORA_DIR_DEFAULT = r"E:\FILMPRINT\models\loras"


def _lora_kind(filename: str) -> str:
    low = str(filename).lower()
    if any(k in low for k in _LORA_IMAGE_HINTS):
        return "image"
    if any(k in low for k in _LORA_VIDEO_HINTS):
        return "video"
    return "any"


@router.get("/loras", summary="本機 LoRA 清單（*.safetensors，含一層子目錄；目錄不存在回空）")
async def list_loras(user: Any = Depends(get_current_user)) -> dict[str, Any]:
    root = Path(os.environ.get("FILMPRINT_LORA_DIR", "").strip() or LORA_DIR_DEFAULT)
    out: list[dict[str, str]] = []
    if root.is_dir():
        candidates = list(root.glob("*.safetensors"))
        for sub in sorted(root.iterdir()):
            if sub.is_dir():
                candidates.extend(sub.glob("*.safetensors"))  # 僅一層子目錄
        seen: set[str] = set()
        for p in sorted(candidates, key=lambda x: x.relative_to(root).as_posix()):
            rel = p.relative_to(root).as_posix()
            if rel in seen:
                continue
            seen.add(rel)
            out.append({"name": p.name, "rel_path": rel, "kind": _lora_kind(p.name)})
    return {"loras": out}


# ---- W4158：本機 Strata 文字模型自動生稿拆鏡（OpenAI 相容；零 GPU）----
TEXT_DEFAULT_BASE = "http://127.0.0.1:1234/v1"
TEXT_DEFAULT_MODEL = "qwen4-35b-a3b-abliterated-ud"


class GenerateScriptIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    idea: str = Field(min_length=1, max_length=2000)
    mode: str = "short_drama"
    shot_count: int = Field(default=5, ge=1, le=20)
    characters: list[str] = Field(default_factory=list, max_length=20)
    text_base_url: str | None = None
    text_model: str | None = None


def _text_base_url(explicit: str | None) -> str:
    """LOCAL_TEXT_BASE_URL（預設 127.0.0.1:1234/v1）；僅允許本機，否則 400。"""
    base = str(explicit or "").strip() or os.environ.get("LOCAL_TEXT_BASE_URL", "").strip() or TEXT_DEFAULT_BASE
    if urlparse(base).hostname not in ("127.0.0.1", "localhost"):
        raise HTTPException(status_code=400, detail="LOCAL_TEXT_BASE_URL 僅允許 127.0.0.1/localhost")
    return base.rstrip("/")


def _text_model(explicit: str | None) -> str:
    """LOCAL_TEXT_MODEL（預設 qwen4-35b-a3b-abliterated-ud）。"""
    return str(explicit or "").strip() or os.environ.get("LOCAL_TEXT_MODEL", "").strip() or TEXT_DEFAULT_MODEL


def _text_http_post(url: str, payload: dict[str, Any]) -> bytes:
    """預設 HTTP 傳輸（測試可注入 _TEXT_POST 取代）：POST {base}/chat/completions。"""
    import httpx

    r = httpx.post(url, json=payload, timeout=180.0)
    r.raise_for_status()
    return r.content


_TEXT_POST: Callable[[str, dict[str, Any]], bytes] = _text_http_post


def _script_prompt(body: GenerateScriptIn) -> str:
    mode_label = "短劇" if body.mode == "short_drama" else "MV"
    chars = "、".join(c.strip() for c in body.characters if c.strip()) or "無指定角色"
    return (
        f"你是編劇助理。請把以下點子拆成 {body.shot_count} 鏡的{mode_label}腳本，只輸出 JSON、不要其他文字。"
        '格式：{"shots": [{"shot_no": 1, "duration_s": 5, "narration": "旁白", '
        '"skill_prompt": "", "scene_slot": null, "shot_size": "景別", "camera_angle": "機位", "camera_move": "運鏡", '
        '"dialogues": [{"role_slot": 1, "text": "台詞", "emotion": "平靜"}]}]}。'
        "duration_s 用 5–15 的整數，role_slot 限 1–3；emotion 限平靜/開心/生氣/悲傷/緊張低語/驚訝。"
        f"點子：{body.idea}。角色：{chars}。"
    )


def _parse_script_payload(raw: bytes) -> list[Any]:
    """解析 OpenAI 相容回覆：choices[0].message.content（支援 ```json 區塊）→ shots 陣列。"""
    data = json.loads(raw.decode("utf-8", "replace"))
    content = ""
    if isinstance(data, dict):
        choices = data.get("choices")
        if isinstance(choices, list) and choices and isinstance(choices[0], dict):
            message = choices[0].get("message")
            if isinstance(message, dict):
                content = str(message.get("content") or "")
    content = content.strip()
    if content.startswith("```"):
        content = re.sub(r"^```[a-zA-Z]*\s*", "", content)
        content = re.sub(r"\s*```$", "", content)
    parsed = json.loads(content)
    if isinstance(parsed, dict):
        parsed = parsed.get("shots")
    if not isinstance(parsed, list):
        raise ValueError("回覆沒有 shots 陣列")
    return parsed


def _normalize_shots(raw_shots: list[Any], body: GenerateScriptIn) -> list[dict[str, Any]]:
    """正規化：shot_no 重新編號、duration 夾至模式範圍、dialogues 僅收 role_slot 1–3 且有字（≤3）。"""
    spec = tela.MODES.get(body.mode, tela.MODES["short_drama"])
    out: list[dict[str, Any]] = []
    for item in raw_shots:
        if not isinstance(item, dict) or len(out) >= body.shot_count:
            continue
        try:
            duration = float(item.get("duration_s", spec["min_s"]))
        except (TypeError, ValueError):
            duration = float(spec["min_s"])
        dialogues: list[dict[str, Any]] = []
        for d in item.get("dialogues") or []:
            if len(dialogues) >= 3:
                break
            if not isinstance(d, dict):
                continue
            try:
                slot = int(d.get("role_slot"))
            except (TypeError, ValueError):
                continue
            text = str(d.get("text") or "").strip()
            emotion = d.get("emotion")
            if not isinstance(emotion, str) or emotion.strip() not in _EMOTION_INSTRUCT:
                emotion = EMOTION_DEFAULT
            else:
                emotion = emotion.strip()
            if 1 <= slot <= 3 and text:
                dialogues.append({"role_slot": slot, "text": text, "emotion": emotion})
        scene_slot = item.get("scene_slot")
        out.append({
            "shot_no": len(out) + 1,
            "scene_slot": scene_slot if type(scene_slot) is int and 1 <= scene_slot <= 3 else None,
            "duration_s": int(max(spec["min_s"], min(spec["max_s"], round(duration)))),
            "narration": str(item.get("narration") or "").strip(),
            "shot_size": str(item.get("shot_size") or "").strip(),
            "camera_angle": str(item.get("camera_angle") or "").strip(),
            "camera_move": str(item.get("camera_move") or "").strip(),
            "dialogues": dialogues,
            "skill_prompt": item["skill_prompt"].strip() if isinstance(item.get("skill_prompt"), str) else "",
        })
    return out


@router.post("/generate-script", summary="本機 Strata 文字模型自動生稿拆鏡（OpenAI 相容；零 GPU）")
async def generate_script(body: GenerateScriptIn, user: Any = Depends(get_current_user)) -> dict[str, Any]:
    base = _text_base_url(body.text_base_url)
    model = _text_model(body.text_model)
    # W4159：任何文字模型（Strata 或其他端點）前，強制帶入當前生效 SKILL 作為 system prompt 核心前置規範。
    skill = director_skill.get_active_skill()
    payload = {"model": model, "stream": False, "temperature": 0.7,
               "messages": [
                   {"role": "system",
                    "content": f"開始前必須嚴格遵守以下 SKILL 規範（當前生效：{skill['active_name']}）：\n\n{skill['content']}\n\nEach shot must include a string skill_prompt containing the final rendering prompt written strictly under this active SKILL. Each shot may include scene_slot as an integer 1 through 3; use null if the scene is unknown."},
                   {"role": "user", "content": _script_prompt(body)},
               ]}
    try:
        raw = _TEXT_POST(base + "/chat/completions", payload)
    except HTTPException:
        raise
    except Exception:  # 未啟動／逾時／連線失敗：清楚中文、不外洩堆疊
        raise HTTPException(status_code=503, detail="本機 Strata 文字模型未啟動或逾時")
    try:
        shots = _normalize_shots(_parse_script_payload(raw), body)
    except Exception:
        raise HTTPException(status_code=502, detail="本機 Strata 回覆無法解析為腳本 JSON")
    if not shots:
        raise HTTPException(status_code=502, detail="本機 Strata 回覆沒有可用鏡頭")
    return {"shots": shots, "model": model}


# ---- W4159：可替換 .md SKILL 模組端點 ----
class SkillSelectIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    name: str = Field(min_length=1, max_length=200)


@router.get("/skill", summary="當前生效 SKILL（內建預設或自訂 .md）")
async def get_skill(user: Any = Depends(get_current_user)) -> dict[str, Any]:
    return director_skill.get_active_skill()


@router.post("/skill/upload", summary="上傳自訂 .md SKILL（自動設為 active）")
async def upload_skill(user: Any = Depends(get_current_user), file: UploadFile = File(...)) -> dict[str, Any]:
    data = bytearray()
    while chunk := await file.read(64 * 1024):
        data.extend(chunk)
        if len(data) > director_skill.MAX_SKILL_BYTES:
            raise HTTPException(status_code=400, detail="SKILL 檔案超過 256KB 上限")
    try:
        return director_skill.save_uploaded_skill(None, str(file.filename or ""), bytes(data))
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.post("/skill/select", summary="選取 active SKILL（'default' 還原內建預設）")
async def select_skill_endpoint(body: SkillSelectIn, user: Any = Depends(get_current_user)) -> dict[str, Any]:
    try:
        return director_skill.select_skill(None, body.name)
    except ValueError as exc:
        detail = str(exc)
        status = 404 if "不存在" in detail else 400
        raise HTTPException(status_code=status, detail=detail) from exc
