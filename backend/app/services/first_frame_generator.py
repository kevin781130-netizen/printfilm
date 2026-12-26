"""G3 S1：L1 真實首幀生成器（K03/G3 切片 S1，#W858）。

供體移植（E:\\ShuZhidaoyan\\app\\backend\\，用戶自有程式碼，唯讀搬入）：
  - local_image.py：build_workflow（Qwen family Comfy graph）、_wait_image（history 輪詢＋error 提取）、
    LocalImageClient.generate 流程（上傳→submit→輪詢→取圖→取消清理→free_memory）。
  - local_image_adapter.py：MAX_IMAGE_BYTES（20MB，源出 character_workshop.py:73）、detect_image_format
    （magic bytes， never trust Content-Type/filename）、sha256_bytes、錯誤碼語彙、
    EXECUTION_TERMINATION_UNCONFIRMED 終態證明慣例。
僅 Qwen family（qwen21/qwen_edit/qwen_edit_plus）；local_moss 路徑**不移植**。
模型三件套（diffusion/encoder/vae）路徑**配置化**（settings dict；未配置→FIRST_FRAME_MODEL_NOT_READY 503）。

GPU 雙層包裝（設計 §6）：
  1. 行程級：gpu_mutex.py acquire→<AI_ROOT>/cache\\gpu.lock，完成必 release（GpuMutexLock，可注入）。
  2. 應用內：video_gate.slot()（與 video/TTS/H3 共用單卡互斥；gate 可注入，測試以 stub 驗證）。
測試一律注入假 executor/gate/gpu_lock；本模組不含任何自動觸碰 RTX 5090/ComfyUI 的程式碼路徑。

來源/版本/採用方式/缺口簡記見 <AI_ROOT>/tmp\\G3_S1_REPORT.md。
"""
from __future__ import annotations

import hashlib
import json
import os
import shutil
import subprocess
import sys
import tempfile
import time
import urllib.parse
import urllib.request
import uuid
from pathlib import Path
from typing import Any, Callable, Optional

from app.services.ref_images import prepare_reference_image
from app.services.video_gate import video_gate

# ---- 供體常量（移植）----
MAX_IMAGE_BYTES = 20 * 1024 * 1024          # 供體 character_workshop.py:73
DEFAULT_DEADLINE_SECONDS = 600               # 設計 §6.3 上限防長佔
GPU_MUTEX_PATH = os.path.expandvars("${FP_AI_ROOT}/orca-dispatch/gpu_mutex.py")  # 需設定 FP_AI_ROOT
GPU_MUTEX_OWNER = "filmpint-g3"
QWEN_FAMILIES = ("qwen21", "qwen_edit", "qwen_edit_plus")
ASPECT_RATIOS = {"16:9": (16, 9), "9:16": (9, 16), "1:1": (1, 1), "4:3": (4, 3), "3:4": (3, 4), "21:9": (21, 9)}

STATUS_BY_CODE = {
    "FIRST_FRAME_MODEL_NOT_READY": 503,
    "FIRST_FRAME_IN_FLIGHT": 409,
    "FIRST_FRAME_CANCELLED": 409,
    "FIRST_FRAME_TIMEOUT": 504,
    "IMAGE_TOO_LARGE": 422,
    "UNSUPPORTED_IMAGE_FORMAT": 422,
    "PATH_OUTSIDE_PROJECT": 422,
    "INVALID_REFERENCE_COUNT": 422,
    "REFERENCE_LIMIT_EXCEEDED": 422,
    "EXECUTION_TERMINATION_UNCONFIRMED": 409,
    "GPU_LOCK_BUSY": 409,
    "UNKNOWN_EDIT_FAMILY": 422,
    "INVALID_PROMPT": 422,
    "GENERATION_FAILED": 500,
    "GPU_LOCK_RELEASE_FAILED": 500,
}


class FirstFrameError(RuntimeError):
    """code＝穩定機器碼；status＝建議 HTTP 狀態（供 S4 端點映射）。"""

    def __init__(self, code: str, message: str, *, status: Optional[int] = None):
        self.code = code
        self.status = status if status is not None else STATUS_BY_CODE.get(code, 500)
        super().__init__(f"{code}: {message}")


def sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def detect_image_format(data: bytes) -> Optional[tuple]:
    """嚴格 magic bytes 校验（PNG/JPEG/WebP）；不信任 Content-Type 或檔名。供體移植。"""
    if not isinstance(data, (bytes, bytearray)) or len(data) < 16:
        return None
    if data.startswith(b"\x89PNG\r\n\x1a\n"):
        return ("png", "image/png")
    if data.startswith(b"\xff\xd8\xff"):
        return ("jpg", "image/jpeg")
    if len(data) >= 12 and data[:4] == b"RIFF" and data[8:12] == b"WEBP":
        return ("webp", "image/webp")
    return None


def _safe_name(value: str, field: str) -> str:
    if not value or any(c in value for c in ('/', '\\', '\x00')) or value in ('.', '..') or any(ord(c) < 32 for c in value):
        raise FirstFrameError("PATH_OUTSIDE_PROJECT", f"invalid {field}: {value!r}")
    return value


def _dimensions(aspect_ratio: str, megapixels: float, align: int = 32) -> tuple:
    if aspect_ratio not in ASPECT_RATIOS:
        raise FirstFrameError("INVALID_PROMPT", f"unsupported aspect_ratio: {aspect_ratio!r}")  # 422
    rw, rh = ASPECT_RATIOS[aspect_ratio]
    pixels = max(0.01, float(megapixels)) * 1_000_000
    height = (pixels * rh / rw) ** 0.5
    width = height * rw / rh
    w = max(align, int(width) // align * align)
    h = max(align, int(height) // align * align)
    return w, h


def build_workflow(settings: dict, prompt: str, references: list, aspect_ratio: str, seed: int) -> dict:
    """移植供體 local_image.build_workflow——僅 Qwen family；模型路徑来自 settings（配置化）。

    適配缺口（見報告）：供體 diffusion_loader/clip_loader（model_catalog）未移植，
    改用標準 Comfy 節點型（UNETLoader/CLIPLoader/VAELoader）；moss_local.dimensions
    未移植，改用本模組 _dimensions。
    """
    family = str(settings.get("image_edit_family", "qwen21"))
    if family not in QWEN_FAMILIES:
        raise FirstFrameError("UNKNOWN_EDIT_FAMILY", f"only Qwen families are supported: {family!r}")
    limit = min(16, max(1, int(settings.get("image_reference_limit", 9))))
    if len(references) > limit:
        raise FirstFrameError("REFERENCE_LIMIT_EXCEEDED", f"max {limit} reference images")
    width, height = _dimensions(aspect_ratio, float(settings.get("image_resolution_mp", 1.0)))
    negative = str(settings.get("negative_prompt") or "")
    graph: dict = {}

    def add(key, kind, **inputs):
        graph[key] = {"class_type": kind, "inputs": inputs}
        return [key, 0]

    model = add("model", "UNETLoader", unet_name=os.path.normpath(str(settings["image_edit_model"])),
                weight_dtype=str(settings.get("image_edit_weight_dtype", "default")))
    clip = add("clip", "CLIPLoader", clip_name=os.path.normpath(str(settings["image_edit_encoder"])), type="qwen_image")
    vae = add("vae", "VAELoader", vae_name=os.path.normpath(str(settings["image_edit_vae"])))
    if settings.get("image_edit_lora"):
        model = add("lora", "LoraLoaderModelOnly", model=model,
                    lora_name=os.path.normpath(str(settings["image_edit_lora"])),
                    strength_model=float(settings.get("image_edit_lora_strength", 1.0)))
    if float(settings.get("image_edit_shift", 0)) > 0:
        model = add("shift", "ModelSamplingAuraFlow", model=model, shift=float(settings["image_edit_shift"]))
    refs = [add(f"reference_{i}", "LoadImage", image=name) for i, name in enumerate(references)]
    if family == "qwen21":
        args = {"clip": clip, "prompt": prompt, "negative_prompt": negative, "vae": vae,
                "resolution": int(settings.get("image_reference_resolution", 512))}
        args.update({f"images.image_{i + 1}": ref for i, ref in enumerate(refs)})
        add("condition", "TextEncodeQwenImage21", **args)
        positive, neg = ["condition", 0], ["condition", 1]
    elif family in ("qwen_edit_plus", "qwen_edit"):
        kind = "TextEncodeQwenImageEditPlus" if family == "qwen_edit_plus" else "TextEncodeQwenImageEdit"
        args = {"clip": clip, "vae": vae}
        args.update({(f"image{i + 1}" if family == "qwen_edit_plus" else "image"): ref
                     for i, ref in enumerate(refs)})
        positive = add("condition", kind, prompt=prompt, **args)
        neg = add("negative", kind, prompt=negative, **args)
    else:  # pragma: no cover（family 已於開頭限制）
        positive = add("condition", "CLIPTextEncode", clip=clip, text=prompt)
        neg = add("negative", "CLIPTextEncode", clip=clip, text=negative)
    latent = add("latent", "EmptyLatentImage", width=width, height=height, batch_size=1)
    sampled = add("sample", "KSampler", model=model, positive=positive, negative=neg, latent_image=latent,
                  seed=seed, steps=int(settings.get("image_edit_steps", 20)),
                  cfg=float(settings.get("image_edit_cfg", 1.0)),
                  sampler_name=str(settings.get("image_edit_sampler", "euler")),
                  scheduler=str(settings.get("image_edit_scheduler", "simple")), denoise=1.0)
    decoded = add("decode", "VAEDecode", samples=sampled, vae=vae)
    add("save", "SaveImage", images=decoded, filename_prefix="first_frame")
    return graph


class GpuMutexLock:
    """行程級 GPU 互斥（設計 §6.1）：gpu_mutex.py acquire→<AI_ROOT>/cache\\gpu.lock，完成必 release。"""

    def __init__(self, script: str = GPU_MUTEX_PATH, owner: str = GPU_MUTEX_OWNER, python: str = sys.executable):
        self.script = script
        self.owner = owner
        self.python = python

    def acquire(self, task: str, ttl: int) -> None:
        proc = subprocess.run(
            [self.python, self.script, "acquire", "--owner", self.owner, "--task", task, "--ttl", str(int(ttl))],
            capture_output=True, timeout=60)
        if proc.returncode != 0:
            raise FirstFrameError("GPU_LOCK_BUSY",
                                  f"gpu_mutex acquire failed (exit {proc.returncode}): {proc.stderr.decode('utf-8', 'replace')[-300:]}")

    def release(self, task: str) -> None:
        proc = subprocess.run(
            [self.python, self.script, "release", "--owner", self.owner, "--task", task],
            capture_output=True, timeout=60)
        if proc.returncode != 0:
            raise FirstFrameError("GPU_LOCK_RELEASE_FAILED",
                                  f"gpu_mutex release failed (exit {proc.returncode}); lock left for TTL: "
                                  f"{proc.stderr.decode('utf-8', 'replace')[-300:]}")


class ComfyHttpExecutor:
    """預設 executor：stdlib urllib 對本機 ComfyUI（同 h3_comfy_executor 慣例，無新依賴）。"""

    def __init__(self, base_url: str = "http://127.0.0.1:8188", timeout: int = 60):
        self.base_url = base_url.rstrip("/")
        self.timeout = timeout

    def _get(self, path: str, params: Optional[dict] = None) -> Any:
        url = self.base_url + path + (("?" + urllib.parse.urlencode(params)) if params else "")
        req = urllib.request.Request(url, method="GET")
        with urllib.request.urlopen(req, timeout=self.timeout) as resp:
            return resp.read()

    def upload_image(self, data: bytes, filename: str) -> str:
        boundary = uuid.uuid4().hex
        body = (
            f"--{boundary}\r\nContent-Disposition: form-data; name=\"image\"; filename=\"{filename}\"\r\n"
            f"Content-Type: application/octet-stream\r\n\r\n").encode("utf-8") + data + f"\r\n--{boundary}--\r\n".encode("utf-8")
        req = urllib.request.Request(self.base_url + "/upload/image", data=body, method="POST",
                                     headers={"Content-Type": f"multipart/form-data; boundary={boundary}"})
        with urllib.request.urlopen(req, timeout=self.timeout) as resp:
            info = json.loads(resp.read().decode("utf-8"))
        sub = info.get("subfolder", "")
        return (sub + "/" if sub else "") + info["name"]

    def submit_prompt(self, graph: dict, client_id: str) -> str:
        data = json.dumps({"prompt": graph, "client_id": client_id}).encode("utf-8")
        req = urllib.request.Request(self.base_url + "/prompt", data=data, method="POST",
                                     headers={"Content-Type": "application/json"})
        with urllib.request.urlopen(req, timeout=120) as resp:
            return json.loads(resp.read().decode("utf-8"))["prompt_id"]

    def get_history(self, prompt_id: str) -> dict:
        return json.loads(self._get("/history/" + prompt_id).decode("utf-8")).get(prompt_id, {})

    def get_image(self, image_info: dict) -> bytes:
        params = {k: image_info[k] for k in ("filename", "subfolder", "type") if k in image_info}
        return self._get("/view", params)

    def interrupt(self, prompt_id: str) -> None:  # pragma: no cover（best-effort）
        data = json.dumps({"prompt_id": prompt_id}).encode("utf-8")
        req = urllib.request.Request(self.base_url + "/interrupt", data=data, method="POST",
                                     headers={"Content-Type": "application/json"})
        urllib.request.urlopen(req, timeout=10).read()

    def delete_queue(self, prompt_id: str) -> None:  # pragma: no cover（best-effort）
        data = json.dumps({"delete": [prompt_id]}).encode("utf-8")
        req = urllib.request.Request(self.base_url + "/queue", data=data, method="POST",
                                     headers={"Content-Type": "application/json"})
        urllib.request.urlopen(req, timeout=10).read()

    def free_memory(self) -> None:  # pragma: no cover（best-effort）
        data = json.dumps({"unload_models": True, "free_memory": True}).encode("utf-8")
        req = urllib.request.Request(self.base_url + "/free", data=data, method="POST",
                                     headers={"Content-Type": "application/json"})
        urllib.request.urlopen(req, timeout=10).read()


class FirstFrameAdapter:
    """L1 首幀生成接頭（仿 local_tts_asr／h3_comfy_executor 注入模式）。gate/executor/gpu_lock 可注入。"""

    def __init__(self, *, gate=video_gate, base_url: str = "http://127.0.0.1:8188",
                 executor=None, settings: Optional[dict] = None, gpu_lock=None, static_root=None):
        self.gate = gate
        self.executor = executor if executor is not None else ComfyHttpExecutor(base_url)
        self.settings = dict(settings or {})
        self.gpu_lock = gpu_lock if gpu_lock is not None else GpuMutexLock()
        self._static_root = static_root
        self.poll_interval = 1.0

    def edit_ready(self) -> bool:
        """移植供體 edit_ready：三件套模型路徑配置齊全（非空；絕對路徑须存在）。"""
        for key in ("image_edit_model", "image_edit_encoder", "image_edit_vae"):
            value = str(self.settings.get(key) or "").strip()
            if not value:
                return False
            if os.path.isabs(value) and not os.path.isfile(value):
                return False
        return True

    # ------------------------------------------------------------------ wait（移植 _wait_image）
    def _wait_image(self, prompt_id: str, deadline: float, cancel_check: Optional[Callable[[], bool]]) -> bytes:
        while time.monotonic() < deadline:
            if cancel_check is not None and cancel_check():
                raise FirstFrameError("FIRST_FRAME_CANCELLED", "任務已取消")
            record = self.executor.get_history(prompt_id) or {}
            status = record.get("status", {}) or {}
            if status.get("status_str") == "error":
                raise FirstFrameError("GENERATION_FAILED",
                                      "本機圖片生成失敗：" + json.dumps(status.get("messages", []), ensure_ascii=False)[-1200:])
            for output in (record.get("outputs", {}) or {}).values():
                for image in output.get("images", []) or []:
                    # 終態證明（供體 EXECUTION_TERMINATION_UNCONFIRMED 慣例）：completed 且 success 才算成功
                    if status.get("completed") and status.get("status_str") == "success":
                        return self.executor.get_image(image)
                    raise FirstFrameError("EXECUTION_TERMINATION_UNCONFIRMED",
                                          "完成狀態非 success 或終態證明缺失，拒收輸出")
            if status.get("completed"):
                if status.get("status_str") != "success":
                    raise FirstFrameError("EXECUTION_TERMINATION_UNCONFIRMED", "completed 但 status_str 非 success")
                raise FirstFrameError("GENERATION_FAILED", "任務已完成但沒有圖片輸出，請檢查 SaveImage 節點")
            time.sleep(self.poll_interval)
        raise FirstFrameError("FIRST_FRAME_TIMEOUT", "本機圖片生成逾時，請降低解析度或參考圖數量")

    # ------------------------------------------------------------------ generate
    def _safe_call(self, name: str, *args) -> None:
        """best-effort 呼叫 executor 可選方法（供體防禦性包裝慣例）；失敗不遮蔽主例外。"""
        fn = getattr(self.executor, name, None)
        if fn is None:
            return
        try:
            fn(*args)
        except Exception:  # noqa: BLE001
            pass

    def _output_path(self, project_id: int, shot_id: str, client_request_id: str) -> Path:
        from app.services import storage
        root = (Path(self._static_root) if self._static_root else Path(storage.STATIC_ROOT)).resolve()
        project_dir = root / "generated" / f"p{int(project_id)}"
        target = project_dir / "first_frames" / shot_id / f"{client_request_id}.png"
        resolved = target.resolve()
        if project_dir.resolve() not in resolved.parents:
            raise FirstFrameError("PATH_OUTSIDE_PROJECT", "output path escaped project root")
        return target

    @staticmethod
    def _png_size(data: bytes) -> tuple:
        if len(data) < 24 or data[12:16] != b"IHDR":
            raise FirstFrameError("UNSUPPORTED_IMAGE_FORMAT", "PNG IHDR missing")
        return int.from_bytes(data[16:20], "big"), int.from_bytes(data[20:24], "big")

    def generate(self, *, project_id: int, shot_id: str, prompt: str, reference_paths: list,
                 aspect_ratio: str, seed: Optional[int] = None, cancel_check: Optional[Callable[[], bool]] = None,
                 deadline_seconds: int = DEFAULT_DEADLINE_SECONDS,
                 client_request_id: Optional[str] = None) -> dict:
        if not str(prompt or "").strip():
            raise FirstFrameError("INVALID_PROMPT", "prompt 不可為空")
        shot_id = _safe_name(str(shot_id), "shot_id")
        client_request_id = _safe_name(str(client_request_id or uuid.uuid4().hex), "client_request_id")
        if seed is not None and (isinstance(seed, bool) or not isinstance(seed, int) or not -1 <= seed < 2 ** 64):
            raise FirstFrameError("INVALID_PROMPT", "seed 必須是 -1 或 0..2^64-1 整數")
        selected_seed = seed if seed is not None and seed >= 0 else uuid.uuid4().int % (2 ** 63)

        target = self._output_path(project_id, shot_id, client_request_id)
        # 冪等：同 client_request_id 已有成品 → 回既有檔（不重跑 GPU）
        if target.is_file():
            existing = target.read_bytes()
            if detect_image_format(existing) == ("png", "image/png"):
                w, h = self._png_size(existing)
                return {"png_path": str(target), "sha256": sha256_bytes(existing), "width": w, "height": h,
                        "generated_at": target.stat().st_mtime, "client_request_id": client_request_id,
                        "idempotent_replay": True}

        refs = [Path(p) for p in (reference_paths or [])]
        if any(not p.is_file() for p in refs):
            raise FirstFrameError("INVALID_REFERENCE_COUNT", "部分參考圖片已不存在；不會忽略缺少的參考圖")
        limit = min(16, max(1, int(self.settings.get("image_reference_limit", 9))))
        if len(refs) > limit:
            raise FirstFrameError("REFERENCE_LIMIT_EXCEEDED", f"每次最多 {limit} 張參考圖")
        if not self.edit_ready():
            raise FirstFrameError("FIRST_FRAME_MODEL_NOT_READY",
                                  "Qwen 模型三件套未配置齊全（image_edit_model/encoder/vae）；參考圖已保留")

        task = f"first-frame:{shot_id}:{client_request_id}"  # M7：含 client_request_id，避免同 shot 跨請求同 owner+task 重入續約
        staging = Path(tempfile.mkdtemp(prefix="ff_refs_"))
        try:
            staged = []
            for path in refs:
                if cancel_check is not None and cancel_check():
                    raise FirstFrameError("FIRST_FRAME_CANCELLED", "任務已取消")
                dest = staging / (uuid.uuid4().hex + path.suffix)
                prepare_reference_image(path, dest)
                staged.append(dest)

            data = self._run_gpu(task, staged, prompt, aspect_ratio, selected_seed, project_id, shot_id,
                                 cancel_check, int(deadline_seconds))

            if len(data) > MAX_IMAGE_BYTES:
                raise FirstFrameError("IMAGE_TOO_LARGE", f"{len(data)} > {MAX_IMAGE_BYTES}")
            if detect_image_format(data) != ("png", "image/png"):
                raise FirstFrameError("UNSUPPORTED_IMAGE_FORMAT", "invalid image magic bytes (PNG required)")
            width, height = self._png_size(data)
            digest = sha256_bytes(data)
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_bytes(data)
            return {"png_path": str(target), "sha256": digest, "width": width, "height": height,
                    "generated_at": time.time(), "client_request_id": client_request_id}
        finally:
            shutil.rmtree(staging, ignore_errors=True)

    def _run_gpu(self, task, staged, prompt, aspect_ratio, seed, project_id, shot_id, cancel_check, deadline_seconds):
        """雙層 GPU 包裝：外層 video_gate.slot（fail-closed），內層行程級 gpu_mutex（必 release）。"""
        prompt_id = None
        try:
            with self.gate.slot(cancel_check=cancel_check, task=task):
                if cancel_check is not None and cancel_check():
                    raise FirstFrameError("FIRST_FRAME_CANCELLED", "任務已取消")
                self.gpu_lock.acquire(task, ttl=deadline_seconds + 60)
                primary: Optional[BaseException] = None
                try:
                    names = [self.executor.upload_image(d.read_bytes(), d.name) for d in staged]
                    graph = build_workflow(self.settings, prompt, names, aspect_ratio, seed)
                    prompt_id = self.executor.submit_prompt(
                        graph, f"ff-{int(project_id)}-{shot_id}-{uuid.uuid4().hex[:8]}")
                    return self._wait_image(prompt_id, time.monotonic() + deadline_seconds, cancel_check)
                except BaseException as exc:  # noqa: BLE001
                    primary = exc
                    if prompt_id is not None:
                        self._safe_call("interrupt", prompt_id)
                        self._safe_call("delete_queue", prompt_id)
                    raise
                finally:
                    self._safe_call("free_memory")
                    try:
                        self.gpu_lock.release(task)
                    except FirstFrameError:
                        if primary is None:
                            raise  # 無主例外時才暴露 release 失敗；否則保留主因（鎖交 TTL 回收）
        except FirstFrameError:
            raise
        except RuntimeError as exc:  # video_gate：取消／無法取得名額 → fail-closed
            msg = str(exc)
            if "取消" in msg:
                raise FirstFrameError("FIRST_FRAME_CANCELLED", msg) from exc
            raise FirstFrameError("FIRST_FRAME_IN_FLIGHT", msg) from exc
