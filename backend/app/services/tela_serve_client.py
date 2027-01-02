"""tela serve（MiniMax-H3 推理引擎）出片客戶端：導演台每鏡請求建構與非同步輪詢。

接點取自 dsAI-Q/h3-tela-Studio（MIT）對 tela serve 的 HTTP 用法：
POST /v1/videos {prompt,size,refs[],frames,steps,seed,...} -> {id}；GET /v1/videos/{id}；
GET /v1/videos/{id}/content 取 mp4。本模組只做請求建構與輪詢，傳輸層可注入（測試零 GPU）；
任何失敗一律 fail-closed 拋錯，不回傳半成品。
"""
from __future__ import annotations

import os
import re
import subprocess
import sys
import tempfile
import threading
from types import SimpleNamespace
import time
import uuid
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable, Mapping, Protocol, Sequence

REF_DEFAULT = 12
REF_MAX = 15
FPS = 24
MIN_VIDEO_BYTES = 1024
# W4140：無字幕鎖定的防字幕強約束（prompt 已含 "no subtitles" 時不重複附加）。
NO_SUBTITLE_GUARD = "no subtitles, no captions, no text overlay, no watermark, clean frame without text"
# W4145：MiniMax-H3 多模態參考上限——圖片（character_refs+refs）≤9、音訊 ≤3、影片 ≤3，三類總和硬上限 12。
IMG_CAP = 9
AUDIO_CAP = 3
VIDEO_CAP = 3
TOTAL_CAP = 12
# W4145：tela 0.6.1 CLI 預設（與實測成功的 w4138 shim 一致：24 steps、無 LoRA、cfg 預設）。
CLI_DEFAULT_EXE = r"D:\AI\wt-fp-rc1\engine\tela.exe"
CLI_DEFAULT_MODELS = r"E:\FILMPRINT\models"
CLI_DEFAULT_CHECKPOINT = "minimax_h3_hybrid_fl2va_ref2va_b25-49-int8.safetensors"
CLI_DEFAULT_TOKENIZER = r"E:\FILMPRINT\ComfyUI\ComfyUI\comfy\text_encoders\qwen25_tokenizer"
NO_SUBTITLES_NEGATIVE = "subtitles, captions, title card, text overlay, watermark, chinese characters, english letters"
# W4195：有場景圖（角色圖＋場景圖）時併入防白底負向詞，根治近景／特寫掉回灰白素底、跳開場景。
SCENE_WHITE_BG_NEGATIVE = "white background, plain background, solid gray background, studio backdrop, empty white wall"
# W4195：場景鎖定句——近景／特寫仍須保留場景定稿圖的真實環境背景、色溫與淺景深散景。
SCENE_LOCK_GUARD = "Keep the reference environment, color temperature, and shallow-focus background even in close-ups. No plain white or gray backdrop."
CLI_DEFAULT_STEPS = 24
_CHARACTER_PUBLISH_LOCK = threading.Lock()

# 與前端 directorWorkflow.ts 的 OUTPUT_MODES 對齊：短劇 5–15s、配樂墊底；MV 5–8s、音樂主導。
MODES: dict[str, dict[str, Any]] = {
    "short_drama": {"min_s": 5, "max_s": 15, "music": "bed"},
    "mv": {"min_s": 5, "max_s": 8, "music": "lead"},
}


class TelaRequestError(ValueError):
    """請求不合法（模式／模型／提示詞）。"""


class TelaRenderError(RuntimeError):
    """tela 出片失敗或逾時。"""


class TelaCancelled(TelaRenderError):
    """W4453：使用者取消批次，進行中的出片被中止（不是失敗，不留半成品）。"""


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


def _retain_refs(chars: list[str], extras: list[str], audio: list[str], video: list[str],
                 ref_cap: Any) -> tuple[list[str], list[str], list[str], int]:
    """W4231：build_shot_request 的實際圖片／影音保留邏輯（單一事實來源）；回傳 (refs, audio_refs, video_refs, dropped)。

    混合影音（有音訊或影片參考）：圖≤IMG_CAP(9)、音≤AUDIO_CAP(3)、影≤VIDEO_CAP(3)、總和≤TOTAL_CAP(12)，
    超額依優先序（影片→音訊→圖片）削頂並計入 dropped。
    純圖：上限 clamp_ref_cap(ref_cap)（min(ref_cap, REF_MAX=15)、floor 1）。
    """
    img_all = chars + extras
    if audio or video:
        img = img_all[:IMG_CAP]
        dropped = len(img_all) - len(img)
        aud, vid = audio[:AUDIO_CAP], video[:VIDEO_CAP]
        dropped += (len(audio) - len(aud)) + (len(video) - len(vid))
        need = len(img) + len(aud) + len(vid) - TOTAL_CAP
        if need > 0:  # 從最低優先序開始削：影片→音訊→圖片（extras 先於角色）
            take = min(need, len(vid)); vid = vid[:len(vid) - take]; need -= take; dropped += take
        if need > 0:
            take = min(need, len(aud)); aud = aud[:len(aud) - take]; need -= take; dropped += take
        if need > 0:
            take = min(need, len(img)); img = img[:len(img) - take]; dropped += take
        return img, aud, vid, dropped
    limit = clamp_ref_cap(ref_cap)
    refs = img_all[:limit]
    dropped = max(0, len(img_all) - limit)
    return refs, [], [], dropped


def kept_image_refs(*, character_refs: Sequence[str], refs: Sequence[str], audio_refs: Sequence[str],
                    video_refs: Sequence[str], ref_cap: Any) -> list[str]:
    """W4231：共用 _retain_refs 的實際圖片保留邏輯——回傳實際送進引擎的圖片序列（角色圖在前、場景圖通常在尾端）。

    混合影音（有音訊或影片參考）圖片上限 IMG_CAP(9) 並受 TOTAL_CAP(12) 總和削頂；純圖上限 clamp_ref_cap(ref_cap)。
    供導演台近景裁切判定：僅當最後一張（kept[-1]）仍是該場景圖時才執行裁切。
    """
    chars = list(dict.fromkeys(str(r) for r in character_refs or []))
    extras = [r for r in dict.fromkeys(str(r) for r in refs or []) if r not in chars]
    audio = list(dict.fromkeys(str(r) for r in audio_refs or []))
    video = list(dict.fromkeys(str(r) for r in video_refs or []))
    kept, _, _, _ = _retain_refs(chars, extras, audio, video, ref_cap)
    return kept


def _merge_negative(parts: Sequence[str]) -> str:
    """把多段逗號分隔負向詞安全合併：去重（精確比對）、保序、以『, 』相連。"""
    seen: set[str] = set()
    out: list[str] = []
    for part in parts:
        for token in part.split(","):
            cleaned = token.strip()
            if cleaned and cleaned not in seen:
                seen.add(cleaned)
                out.append(cleaned)
    return ", ".join(out)


def _scene_image_present(shot: Mapping[str, Any]) -> bool:
    """W4201：有場景圖判定改依明確標記——`has_scene_ref=True` 且實際送入引擎的圖片參考非空。

    徹底消除純角色 2 圖誤傷（has_scene_ref=False 不觸發）與單張真場景圖漏判
    （has_scene_ref=True、僅 1 圖仍觸發）。不再用「≥2 圖」或 prompt 關鍵字猜測。
    """
    if shot.get("has_scene_ref") is not True:
        return False
    chars = list(dict.fromkeys(str(r) for r in shot.get("character_refs") or []))
    extras = [r for r in dict.fromkeys(str(r) for r in shot.get("refs") or []) if r not in chars]
    return len(chars) + len(extras) >= 1


_CAMERA_DIRECTIONS = {
    "shot_size": {
        "close_up": "close-up", "特寫": "close-up", "大特寫": "extreme close-up",
        "medium_close": "medium close-up", "近景": "medium close-up", "中近景": "medium close-up",
        "medium": "medium shot", "中景": "medium shot", "wide": "wide shot", "全景": "wide shot", "遠景": "long shot",
    },
    "camera_angle": {
        "high": "high angle", "俯": "high angle", "俯角": "high angle", "高角度": "high angle", "俯拍": "high angle",
        "low": "low angle", "仰": "low angle", "仰角": "low angle", "低角度": "low angle", "仰拍": "low angle",
        "eye_level": "eye level", "平": "eye level", "平角": "eye level", "平視角": "eye level", "平視": "eye level",
        "dutch": "Dutch angle", "荷蘭角": "Dutch angle", "過肩": "over the shoulder",
    },
    "camera_move": {
        "static": "locked-off", "固定": "locked-off", "固定鏡": "locked-off",
        "push_in": "push in", "推": "push in", "推鏡": "push in", "推軌": "push in",
        "pull_out": "pull back", "拉": "pull back", "拉鏡": "pull back",
        "pan": "pan", "搖": "pan", "搖鏡": "pan",
        "track": "tracking shot", "移": "tracking shot", "移鏡": "tracking shot", "橫移": "lateral tracking shot",
    },
}


def build_shot_request(shot: Mapping[str, Any], *, mode: str, ref_cap: Any = REF_DEFAULT, models: Sequence[str] = (),
                       no_subtitles: bool = True) -> ShotPlan:
    spec = MODES.get(mode)
    if spec is None:
        raise TelaRequestError(f"未知產出模式：{mode}")
    prompt = str(shot.get("prompt") or "").strip()
    if not prompt:
        raise TelaRequestError("鏡頭提示詞不可為空")
    # Workbench prompts already carry their camera direction. Older entry points
    # can still supply camera metadata without an assembled prompt.
    if not any(line.lstrip().lower().startswith("camera:") for line in prompt.splitlines()):
        directions = []
        for field, aliases in _CAMERA_DIRECTIONS.items():
            value = str(shot.get(field) or "").strip()
            direction = aliases.get(value)
            if direction and value not in prompt and direction.lower() not in prompt.lower():
                directions.append(direction)
        if directions:
            prompt = f"Camera: {', '.join(directions)}.\n{prompt}"
    if no_subtitles and "no subtitles" not in prompt.lower():
        prompt = f"{prompt}, {NO_SUBTITLE_GUARD}"
    # W4201：有場景圖（明確標記）時準備場景鎖定句；W4205：是否真的併入，須等 ref_cap 截斷後
    # 確認尾端場景圖仍在最終送出的 image_refs 裡（未被裁掉）才加，避免裁掉場景圖後仍誤加護欄。
    scene_present = _scene_image_present(shot)
    chars = list(dict.fromkeys(str(r) for r in shot.get("character_refs") or []))
    extras = [r for r in dict.fromkeys(str(r) for r in shot.get("refs") or []) if r not in chars]
    audio = list(dict.fromkeys(str(r) for r in shot.get("audio_refs") or []))
    video = list(dict.fromkeys(str(r) for r in shot.get("video_refs") or []))
    # W4231：共用 _retain_refs 的實際圖片／影音保留邏輯（單一事實來源；kept_image_refs 亦用之）。
    refs, aud, vid, dropped = _retain_refs(chars, extras, audio, video, ref_cap)
    # W4209：前端約定場景圖在原始 image_refs 最尾端；「場景圖是否在截斷後仍保留」的唯一精確條件＝
    # 原始 image_refs 的最後一張（orig_images[-1]）仍在最終送出的 image_refs 中（向後相容分支等價於
    # len(orig_images) <= ref_cap）。即使道具圖排在場景圖前，ref_cap 裁掉場景圖也絕不誤加防白底詞。
    orig_images = chars + extras
    scene_survives = scene_present and bool(orig_images) and orig_images[-1] in refs
    if scene_survives and SCENE_LOCK_GUARD not in prompt:
        prompt = f"{prompt}\n{SCENE_LOCK_GUARD}"
    # W4158：LoRA 參數（name 必填、weight 0–2）；非空才進 body（空則維持既有預設）。
    loras_out: list[dict[str, Any]] = []
    for item in shot.get("loras") or []:
        if not isinstance(item, Mapping):
            raise TelaRequestError("LoRA 格式不合法")
        lora_name = str(item.get("name") or "").strip()
        if not lora_name:
            raise TelaRequestError("LoRA 名稱不可為空")
        try:
            weight = float(item.get("weight", 1.0))
        except (TypeError, ValueError) as exc:
            raise TelaRequestError("LoRA 權重不合法") from exc
        if not 0.0 <= weight <= 2.0:
            raise TelaRequestError("LoRA 權重需在 0–2")
        loras_out.append({"name": lora_name, "weight": weight})
    try:
        raw = float(shot.get("duration_s", spec["min_s"]))
    except (TypeError, ValueError):
        raw = float(spec["min_s"])
    seconds = int(max(spec["min_s"], min(spec["max_s"], round(raw))))
    body: dict[str, Any] = {"prompt": prompt, "frames": seconds * FPS}
    neg_parts: list[str] = []
    if no_subtitles:
        neg_parts.append(NO_SUBTITLES_NEGATIVE)
    if scene_survives:
        neg_parts.append(SCENE_WHITE_BG_NEGATIVE)
    if neg_parts:
        body["negative_prompt"] = _merge_negative(neg_parts)
    if refs:
        body["refs"] = refs
    if aud:
        body["audio_refs"] = aud
    if vid:
        body["video_refs"] = vid
    if loras_out:
        body["loras"] = loras_out
    if shot.get("size"):
        body["size"] = str(shot["size"])
    if shot.get("seed") is not None:
        body["seed"] = int(shot["seed"])
    if shot.get("refmod"):
        body["options"] = [refmod_option(shot["refmod"])]
    return ShotPlan(int(shot.get("shot_no", 0)), seconds, spec["music"], body, dropped, list(models))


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


def _to_tela_http_payload(path: str, body: Mapping[str, Any]) -> dict[str, Any]:
    """tela serve HTTP 出口的 payload（W4261）：0.6.1 的 /v1/videos 負向提示詞參數名是 prompt_neg
    （送 negative_prompt 會 400 unknown_parameter；真機 tela.exe 0.6.1 實測驗證）。
    內部契約 build_shot_request() 的 plan.body["negative_prompt"] 保持不動，只在出口轉名、不改動傳入 dict。"""
    payload = dict(body)
    if path == "/v1/videos" and "negative_prompt" in payload:
        payload["prompt_neg"] = payload.pop("negative_prompt")
    return payload


class HttpTransport:
    """httpx 實作；僅允許本機 tela serve（預設 127.0.0.1:8765）。"""

    def __init__(self, base_url: str, timeout: float = 120.0) -> None:
        import httpx

        self._base = base_url.rstrip("/")
        self._http = httpx.Client(timeout=timeout, trust_env=False)
        self._cancelled = threading.Event()

    def cancel(self) -> None:
        """W4453：取消後下一次輪詢／請求即中止（tela serve 無取消 API，已送出的任務由引擎自行跑完）。"""
        self._cancelled.set()

    def _check(self) -> None:
        if self._cancelled.is_set():
            raise TelaCancelled("cancelled")

    def post(self, path: str, body: Mapping[str, Any]) -> Mapping[str, Any]:
        self._check()
        r = self._http.post(self._base + path, json=_to_tela_http_payload(path, body))
        r.raise_for_status()
        return r.json()

    def get_json(self, path: str) -> Mapping[str, Any]:
        self._check()
        r = self._http.get(self._base + path)
        r.raise_for_status()
        return r.json()

    def get_bytes(self, path: str) -> bytes:
        r = self._http.get(self._base + path)
        r.raise_for_status()
        return r.content


def _merge_audio_refs(inputs: Sequence[str], output: str) -> None:
    command = ["ffmpeg", "-nostdin", "-hide_banner", "-loglevel", "error", "-y"]
    for source in inputs:
        command.extend(("-i", source))
    chains = [
        f"[{index}:a:0]aformat=sample_rates=24000:channel_layouts=mono[voice{index}]"
        for index in range(len(inputs))
    ]
    streams = "".join(f"[voice{index}]" for index in range(len(inputs)))
    chains.append(f"{streams}concat=n={len(inputs)}:v=0:a=1[out]")
    command.extend(("-filter_complex", ";".join(chains), "-map", "[out]", "-c:a", "pcm_s16le", output))
    try:
        subprocess.run(command, check=True, capture_output=True, timeout=120)
    except (OSError, subprocess.SubprocessError):
        raise TelaRenderError("could not merge dialogue audio") from None


class CliTransport:
    """tela 0.6.1 CLI 傳輸層（FILMPRINT_TELA_MODE=cli）：把 /v1/videos 請求直接轉成本機 tela.exe render 呼叫。

    收編自實測成功的 w4138 shim（24 steps、無 LoRA、cfg 預設、每張參考圖一個 --ref）。runner 可注入（零 GPU 單測）；
    鎖序列化任務（與 shim 單工作緒一致，避免 GPU 並行）。CLI 模式不支援 inpaint（/v1/images/generations）——呼叫即 fail-closed。
    """

    def __init__(self, exe: str, *, runner: Callable[..., Any] | None = None, steps: int = CLI_DEFAULT_STEPS,
                 models: str = CLI_DEFAULT_MODELS, checkpoint: str = CLI_DEFAULT_CHECKPOINT,
                 tokenizer: str = CLI_DEFAULT_TOKENIZER, out_dir: str | None = None,
                 audio_merger: Callable[[Sequence[str], str], None] | None = None) -> None:
        self._exe = str(exe)
        self._runner = runner or self._run_cancellable
        self._cancel_event = threading.Event()
        self._proc: subprocess.Popen | None = None
        self._proc_lock = threading.Lock()
        self._audio_merger = audio_merger or _merge_audio_refs
        self._steps = int(steps)
        self._models = str(models)
        self._checkpoint = str(checkpoint)
        self._tokenizer = str(tokenizer)
        self._out_dir = out_dir or tempfile.mkdtemp(prefix="tela_cli_")
        self._files: dict[str, str] = {}
        self._lock = threading.Lock()

    def _run_cancellable(self, cmd: Sequence[str], **_kwargs: Any) -> Any:
        """subprocess.run 的可取消版：把子行程記下來，cancel() 可中止它；輸出照舊擷取。"""
        proc = subprocess.Popen(list(cmd), stdout=subprocess.PIPE, stderr=subprocess.PIPE)
        with self._proc_lock:
            self._proc = proc
            if self._cancel_event.is_set():
                proc.kill()
        try:
            out, err = proc.communicate()
        finally:
            with self._proc_lock:
                self._proc = None
        return SimpleNamespace(returncode=proc.returncode, stdout=out, stderr=err)

    def cancel(self) -> None:
        """W4453：取消後不再接受新出片，並中止進行中的 tela 子行程。可重複呼叫。"""
        self._cancel_event.set()
        with self._proc_lock:
            proc = self._proc
        if proc is not None and proc.poll() is None:
            proc.terminate()

            def _force() -> None:
                try:
                    proc.wait(3)
                except subprocess.TimeoutExpired:
                    proc.kill()
            threading.Thread(target=_force, daemon=True).start()

    def post(self, path: str, body: Mapping[str, Any]) -> Mapping[str, Any]:
        if path != "/v1/videos":
            raise TelaRenderError(f"CliTransport 不支援 {path}（CLI 模式無 inpaint）")
        if self._cancel_event.is_set():
            raise TelaCancelled("cancelled")
        prompt = str(body.get("prompt") or "").strip()
        if not prompt:
            raise TelaRenderError("prompt required")
        jid = "vid_" + uuid.uuid4().hex[:12]
        out = os.path.join(self._out_dir, jid + ".mp4")
        cmd = [self._exe, "render", "--models", self._models, "--checkpoint", self._checkpoint,
               "--tokenizer", self._tokenizer, "--prompt", prompt,
               "--size", str(body.get("size", "480x832")),
               "--frames", str(int(body.get("frames", 121))),
               "--steps", str(body.get("steps", self._steps)),
               "-o", out, "--preview", "off"]
        if body.get("negative_prompt"):
            cmd += ["--prompt-neg", str(body["negative_prompt"])]
        for r in [*(body.get("refs") or []), *(body.get("video_refs") or [])]:
            cmd += ["--ref", str(r)]
        for l in body.get("loras") or []:  # W4158：LoRA → --lora name:weight（空則不傳）
            if isinstance(l, Mapping):
                cmd += ["--lora", f"{l.get('name', '')}:{l.get('weight', 1.0)}"]
        if body.get("seed") is not None:
            cmd += ["--seed", str(int(body["seed"]))]
        audios = [str(audio) for audio in body.get("audio_refs") or []]
        if len(audios) > 3:
            raise TelaRenderError("at most three dialogue audio references are supported")
        with self._lock:
            if len(audios) > 1:
                with tempfile.TemporaryDirectory(prefix="dialogue_", dir=self._out_dir) as directory:
                    merged = os.path.join(directory, "merged.wav")
                    self._audio_merger(audios, merged)
                    p = self._runner([*cmd, "--ref", merged, "--audio", merged], capture_output=True)
            else:
                if audios:
                    cmd += ["--ref", audios[0], "--audio", audios[0]]
                p = self._runner(cmd, capture_output=True)
            if self._cancel_event.is_set():
                try:
                    os.remove(out)
                except OSError:
                    pass
                raise TelaCancelled("cancelled")
            rc = int(getattr(p, "returncode", 1))
            size = os.path.getsize(out) if os.path.isfile(out) else 0
        if rc != 0 or size < MIN_VIDEO_BYTES:
            raw = getattr(p, "stderr", b"") or b""
            text = raw.decode("utf-8", "replace") if isinstance(raw, bytes) else str(raw)
            raise TelaRenderError(f"tela CLI render failed: rc={rc} {text[-300:]}")
        self._files[jid] = out
        return {"id": jid}

    def get_json(self, path: str) -> Mapping[str, Any]:
        m = re.match(r"^/v1/videos/([\w-]+)$", path)
        if not m or m.group(1) not in self._files:
            raise TelaRenderError(f"unknown task: {path}")
        return {"id": m.group(1), "status": "completed", "progress": 100}  # CLI 同步完成

    def get_bytes(self, path: str) -> bytes:
        m = re.match(r"^/v1/videos/([\w-]+)/content$", path)
        if not m or m.group(1) not in self._files:
            raise TelaRenderError(f"unknown task: {path}")
        fp = self._files.pop(m.group(1))
        try:
            with open(fp, "rb") as fh:
                return fh.read()
        finally:
            try:
                os.unlink(fp)
            except OSError:
                pass


import base64  # noqa: E402
import re  # noqa: E402

_REFMOD_NAME = re.compile(r"^[A-Za-z0-9_.-]{1,64}$")
_PNG_MAGIC = b"\x89PNG\r\n\x1a\n"


def refmod_option(refmod: Mapping[str, Any]) -> str:
    """RefMod（固化角色調制）以 tela 引擎級 option 傳入；名稱只收安全字元，強度 0.1–2.0。"""
    name = str(refmod.get("name") or "")
    if not _REFMOD_NAME.match(name) or ".." in name:
        raise TelaRequestError("RefMod 名稱不合法")
    try:
        strength = float(refmod.get("strength", 1.0))
    except (TypeError, ValueError) as exc:
        raise TelaRequestError("RefMod 強度不合法") from exc
    if not 0.1 <= strength <= 2.0:
        raise TelaRequestError("RefMod 強度需在 0.1–2.0")
    return f"refmod={name}:{strength:.2f}"


@dataclass
class InpaintPlan:
    path: str
    body: dict[str, Any]


def build_inpaint_request(canvas: str, mask: str, prompt: str, *, denoise: float = 0.6, facefix: bool = False, size: str | None = None) -> InpaintPlan:
    """局部重繪：tela 同步生圖接口，canvas／mask／denoise／facefix 皆為引擎級 options。"""
    text = str(prompt or "").strip()
    if not text:
        raise TelaRequestError("局部重繪提示詞不可為空")
    if not canvas or not mask:
        raise TelaRequestError("局部重繪需要底圖與遮罩")
    try:
        d = float(denoise)
    except (TypeError, ValueError) as exc:
        raise TelaRequestError("denoise 不合法") from exc
    if not 0.0 < d <= 1.0:
        raise TelaRequestError("denoise 需在 0–1")
    options = [f"canvas={canvas}", f"mask={mask}", f"denoise={d:.2f}"]
    if facefix:
        options.append("facefix=on")
    body: dict[str, Any] = {"prompt": text, "frames": 1, "options": options, "response_format": "b64_json", "output_format": "png"}
    if size:
        body["size"] = str(size)
    return InpaintPlan("/v1/images/generations", body)


def render_inpaint(transport: Transport, plan: InpaintPlan) -> bytes:
    resp = transport.post(plan.path, plan.body)
    items = resp.get("data") if isinstance(resp, Mapping) else None
    b64 = items[0].get("b64_json") if isinstance(items, list) and items and isinstance(items[0], Mapping) else None
    if not b64:
        raise TelaRenderError("tela 沒有回傳圖片")
    try:
        data = base64.b64decode(b64, validate=True)
    except ValueError as exc:
        raise TelaRenderError("tela 回傳的圖片無法解碼") from exc
    if not data.startswith(_PNG_MAGIC):
        raise TelaRenderError("tela 回傳的不是 PNG")
    return data



def _run_character_cli(cmd: list[str]) -> None:
    # Use the shared Windows job runner so the GPU lock stays held until the
    # Tela process tree exits, including on timeout.
    script = (
        "import sys, uuid; from gpu_job_runner import GpuJobRunner; "
        "result = GpuJobRunner(sys.argv[1:], owner='filmprint-director', "
        "task_id=uuid.uuid4().hex, ttl_sec=900, timeout=600, "
        r"lock_path=r'D:\AI\cache\gpu.lock').run(); "
        "sys.exit(0 if result['status'] == 'completed' and result['exit_code'] == 0 else 1)"
    )
    result = subprocess.run(
        [sys.executable, "-B", "-c", script, *cmd],
        cwd=r"D:\AI\STEPForge\gpu_mutex_v22",
        capture_output=True,
    )
    if result.returncode:
        raise TelaRenderError("Character render failed")


def _still_cli_args(negative: str, steps: int) -> list[str]:
    return [
        os.environ.get("FILMPRINT_TELA_CLI_EXE", CLI_DEFAULT_EXE), "render",
        "--models", os.environ.get("FILMPRINT_TELA_MODELS", CLI_DEFAULT_MODELS),
        "--checkpoint", os.environ.get("FILMPRINT_TELA_CHARACTER_CHECKPOINT",
                                      os.environ.get("FILMPRINT_TELA_CHECKPOINT", CLI_DEFAULT_CHECKPOINT)),
        "--tokenizer", os.environ.get("FILMPRINT_TELA_TOKENIZER", CLI_DEFAULT_TOKENIZER),
        "--frames", "1", "--steps", str(steps), "--preview", "off",
        "--prompt-neg", negative,
    ]


def render_character(directory: Path, role_slot: int, name: str, description: str,
                     *, ref_image_path: str | None = None, steps: int = CLI_DEFAULT_STEPS,
                     runner: Callable[[list[str]], None] | None = None,
                     still_renderer: Callable[[str, tuple[int, int], Path], None] | None = None) -> None:
    from PIL import Image

    # W4355：still_renderer（ComfyUI/FineView）只做文生圖；有參考圖時不可默默換模型。
    if still_renderer and ref_image_path:
        raise TelaRenderError("Selected image model does not support reference images")
    run = runner or _run_character_cli
    common = _still_cli_args(NO_SUBTITLES_NEGATIVE, steps)
    directory.mkdir(parents=True, exist_ok=True)
    appearance = f"Character {name}. {description}"
    identity_refs = []
    if ref_image_path:
        identity_refs = ["--ref", ref_image_path]
        appearance += (" Preserve the identity and distinctive facial features of the person in the "
                       "reference image, including face shape, eyes, nose, and mouth.")
    with tempfile.TemporaryDirectory(prefix=".character_", dir=directory) as staging:
        sheet = Path(staging) / f"role{role_slot}_sheet.png"
        head = Path(staging) / f"role{role_slot}_head.png"
        renders = [
            (sheet, (2304, 1536), f"{appearance} Full-body turnaround of the same character, "
             "three equal panels: front, profile, back. Neutral pose and background.", identity_refs),
            (head, (1024, 1024), f"{appearance} Head-and-shoulders portrait of the same character "
             "as the reference, facing forward with the face clearly visible.", [*identity_refs, "--ref", str(sheet)]),
        ]
        for path, size, prompt, refs in renders:
            if still_renderer:
                still_renderer(prompt, size, path)
            else:
                run([*common, "--size", f"{size[0]}x{size[1]}", "--prompt", prompt, *refs, "-o", str(path)])
            with Image.open(path) as image:
                if image.format != "PNG" or image.size != size:
                    raise TelaRenderError("Unexpected character image format or dimensions")
                image.verify()
        with _CHARACTER_PUBLISH_LOCK:
            sheet.replace(directory / sheet.name)
            head.replace(directory / head.name)



def render_scene(path: Path, name: str, description: str, lighting: str, angle: str,
                 *, ref_image_path: str | None = None, steps: int = CLI_DEFAULT_STEPS,
                 runner: Callable[[list[str]], None] | None = None,
                 still_renderer: Callable[[str, tuple[int, int], Path], None] | None = None) -> None:
    from PIL import Image

    if still_renderer and ref_image_path:
        raise TelaRenderError("Selected image model does not support reference images")
    run = runner or _run_character_cli
    negative = "person, people, human, crowd, subtitles, captions, text, watermark"
    view = "main establishing view" if angle == "main" else "reverse view of the same location"
    prompt = (f"Location {name}. {description}. {view}. Lighting: {lighting}. "
              "Empty scene, no people, no humans.")
    refs = ["--ref", ref_image_path] if ref_image_path else []
    path.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix=".scene_", dir=path.parent) as staging:
        output = Path(staging) / path.name
        if still_renderer:
            still_renderer(prompt, (1536, 1024), output)
        else:
            run([*_still_cli_args(negative, steps), "--size", "1536x1024", "--prompt", prompt, *refs, "-o", str(output)])
        with Image.open(output) as image:
            if image.format != "PNG" or image.size != (1536, 1024):
                raise TelaRenderError("Unexpected scene image format or dimensions")
            image.verify()
        output.replace(path)
