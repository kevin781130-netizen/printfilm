"""H3-REF2VA-B2｜原生 ``MiniMaxH3ReferenceToVideo`` 執行器（組 ComfyUI API payload ＋ 可插拔 runner，fail-closed）。

節點介面來源（本機實查）：``comfy_extras/nodes_minimax_h3.py``
  ``MiniMaxH3ReferenceToVideo`` 輸入 clip / vae / audio_vae / prompt / width / height / length / ref_image_size，
  Autogrow 槽 ``ref_images``(≤9, ``ref_image_N``)、``ref_videos``(≤3, ``ref_video_N``)、
  ``ref_video_audios``(≤3, ``ref_video_audio_N`` 與同序號影片配對)、``ref_audios``(≤3, ``ref_audio_N``)；
  ``length`` 為 24fps 幀數、step 17（n % 17 == 5），訓練區間約 124–362 幀（≈5–15 秒）。
API 格式的 Autogrow 輸入鍵為 ``<群組>.<槽名>``（如 ``ref_images.ref_image_0``，見 comfy_api ``_io.py``）。

本模組只「組圖＋呼叫注入的 runner」：不連線、不碰 GPU。未對活的 ComfyUI ``/object_info`` 驗證
（NOT VERIFIED）；VHS_LoadVideo、CLIPLoader type 等載入節點名稱為最佳推定，皆可由參數覆寫。
失敗碼 ``F-001``..``F-014``，一律 fail-closed。
"""
from __future__ import annotations

import os
import re
from collections.abc import Callable, Mapping, Sequence
from pathlib import Path
from typing import Any

from app.services.h3_six_field_compiler import (
    MAX_AUDIOS, MAX_PICTURES, MAX_VIDEOS, SixFieldError, lint_six_field_prompt,
)

FRAME_MIN, FRAME_MAX = 124, 362          # 5.17s .. 15.08s @24fps（訓練區間）
FPS = 24
MAX_MIXED_FILES = 12
CANVAS_MIN, CANVAS_MAX, CANVAS_STEP = 256, 3200, 32
IMAGE_EXTS = (".png", ".jpg", ".jpeg", ".webp")
VIDEO_EXTS = (".mp4", ".mov", ".mkv")
AUDIO_EXTS = (".wav", ".mp3")

FAILURE_CODES = {
    "F-001": "SLOT_LIMIT_EXCEEDED", "F-002": "MEDIA_NAME_INVALID", "F-003": "FRAME_COUNT_ILLEGAL",
    "F-004": "CANVAS_INVALID", "F-005": "AUDIO_WITHOUT_ANCHOR", "F-006": "PROMPT_LINT_FAILED",
    "F-007": "RUNNER_UNCONFIGURED", "F-008": "EMPTY_OUTPUT", "F-009": "PARAM_INVALID",
    "F-010": "MIXED_TOTAL_EXCEEDED", "F-011": "SLOT_UNREFERENCED", "F-012": "RUNNER_FAILED",
    "F-013": "DST_INVALID", "F-014": "PAYLOAD_MALFORMED",
}
Runner = Callable[[Mapping[str, Any], Path], None]


class Ref2vaError(ValueError):
    def __init__(self, code: str, message: str) -> None:
        super().__init__(f"{code} {FAILURE_CODES[code]}: {message}")
        self.code = code


def is_legal_frame_count(n: Any) -> bool:
    return type(n) is int and n % 17 == 5 and FRAME_MIN <= n <= FRAME_MAX


def frames_for_seconds(seconds: Any) -> int:
    """對齊音軌長度的最小合法幀數（≥ seconds*24；< 5.17s 取 124；> 15.08s 拒絕）。"""
    if isinstance(seconds, bool) or not isinstance(seconds, (int, float)) or seconds != seconds or seconds <= 0:
        raise Ref2vaError("F-003", f"seconds must be a positive number, got {seconds!r}")
    need = seconds * FPS
    for n in range(FRAME_MIN, FRAME_MAX + 1):
        if n % 17 == 5 and n >= need:
            return n
    raise Ref2vaError("F-003", f"{seconds}s exceeds the {FRAME_MAX}-frame unit limit; split the unit")


def _media(names: Any, kind: str, exts: tuple[str, ...]) -> list[str]:
    if names is None:
        return []
    if isinstance(names, (str, bytes)) or not isinstance(names, Sequence):
        raise Ref2vaError("F-002", f"{kind} must be a list of file names")
    out = []
    for raw in names:
        if type(raw) is not str or not raw.strip() or raw != raw.strip() or len(raw) > 200:
            raise Ref2vaError("F-002", f"invalid {kind} name {raw!r}")
        norm = raw.replace("\\", "/")
        parts = norm.split("/")
        if (norm.startswith("/") or re.match(r"^[A-Za-z]:", norm) or "\x00" in raw or ".." in parts
                or "" in parts or any(p.strip(". ") != p or not p for p in parts)):
            raise Ref2vaError("F-002", f"{kind} name escapes the input dir or is malformed: {raw!r}")
        if not norm.lower().endswith(exts):
            raise Ref2vaError("F-002", f"{kind} {raw!r} must end with one of {exts}")
        out.append(norm)
    return out


def _int(value: Any, name: str, lo: int, hi: int) -> int:
    if type(value) is not int or not lo <= value <= hi:
        raise Ref2vaError("F-009", f"{name} must be an int in {lo}..{hi}, got {value!r}")
    return value


def build_ref2va_payload(
    *,
    prompt: str,
    images: Sequence[str] = (),
    videos: Sequence[str] = (),
    video_audios: Sequence[str] = (),
    audios: Sequence[str] = (),
    width: int = 1344,
    height: int = 768,
    length: int = 124,
    seed: int = 1247,
    steps: int = 20,
    ref_image_size: str = "match",
    filename_prefix: str = "filmprint/ref2va",
    unet_name: str = "minimax_h3_hybrid_fl2va_ref2va_b25-49-int8.safetensors",
    clip_name: str = "qwen3vl_32b_minimax_h3_int8_convrot.safetensors",
    clip_type: str = "minimax_h3",
    video_vae_name: str = "minimax_h3_video_vae_int8_convrot.safetensors",
    audio_vae_name: str = "minimax_h3_audio_vae.safetensors",
    sampler_name: str = "euler",
    scheduler: str = "simple",
) -> dict[str, Any]:
    imgs = _media(images, "image", IMAGE_EXTS)
    vids = _media(videos, "video", VIDEO_EXTS)
    vaud = _media(video_audios, "video_audio", AUDIO_EXTS)
    auds = _media(audios, "audio", AUDIO_EXTS)
    if len(imgs) > MAX_PICTURES or len(vids) > MAX_VIDEOS or len(auds) + len(vaud) > MAX_AUDIOS:
        raise Ref2vaError("F-001", f"slots: images {len(imgs)}/9, videos {len(vids)}/3, audios {len(auds) + len(vaud)}/3")
    if len(vaud) > len(vids):
        raise Ref2vaError("F-001", "video_audios must pair with an existing video (index-paired)")
    if len(imgs) + len(vids) + len(auds) + len(vaud) > MAX_MIXED_FILES:
        raise Ref2vaError("F-010", f"mixed references exceed {MAX_MIXED_FILES} files")
    if (auds or vaud) and not (imgs or vids):
        raise Ref2vaError("F-005", "audio references must be paired with at least one image or video")
    if not is_legal_frame_count(length):
        raise Ref2vaError("F-003", f"length {length!r} must satisfy n%17==5 within {FRAME_MIN}..{FRAME_MAX}")
    for name, v in (("width", width), ("height", height)):
        if type(v) is not int or v % CANVAS_STEP or not CANVAS_MIN <= v <= CANVAS_MAX:
            raise Ref2vaError("F-004", f"{name} must be a multiple of {CANVAS_STEP} in {CANVAS_MIN}..{CANVAS_MAX}")
    if not (0.4 <= width / height <= 2.5):
        raise Ref2vaError("F-004", "aspect ratio must be within 5:2 .. 2:5")
    _int(seed, "seed", 0, 2**63 - 1)
    _int(steps, "steps", 1, 100)
    if ref_image_size not in ("match", "max"):
        raise Ref2vaError("F-009", "ref_image_size must be 'match' or 'max'")
    if (type(filename_prefix) is not str or not re.fullmatch(r"[A-Za-z0-9_\-]+(?:/[A-Za-z0-9_\-]+)*", filename_prefix)):
        raise Ref2vaError("F-009", "filename_prefix must be a safe relative prefix")
    for nm, v in (("unet_name", unet_name), ("clip_name", clip_name), ("clip_type", clip_type),
                  ("video_vae_name", video_vae_name), ("audio_vae_name", audio_vae_name),
                  ("sampler_name", sampler_name), ("scheduler", scheduler)):
        if type(v) is not str or not re.fullmatch(r"[A-Za-z0-9_.\-]+", v):
            raise Ref2vaError("F-009", f"{nm} is malformed")
    try:
        lint_six_field_prompt(prompt, picture_count=len(imgs), video_count=len(vids), audio_count=len(auds) + len(vaud))
    except SixFieldError as exc:
        raise Ref2vaError("F-006", str(exc)) from exc
    for kind, n in (("Picture", len(imgs)), ("Video", len(vids)), ("Audio", len(auds) + len(vaud))):
        for i in range(1, n + 1):
            if f"<{kind} {i}>" not in prompt:
                raise Ref2vaError("F-011", f"slot <{kind} {i}> is supplied but never referenced in the prompt")

    nodes: dict[str, dict[str, Any]] = {
        "1": {"class_type": "UNETLoader", "inputs": {"unet_name": unet_name, "weight_dtype": "default"}},
        "2": {"class_type": "CLIPLoader", "inputs": {"clip_name": clip_name, "type": clip_type}},
        "3": {"class_type": "VAELoader", "inputs": {"vae_name": video_vae_name}},
        "4": {"class_type": "VAELoader", "inputs": {"vae_name": audio_vae_name}},
    }
    ref_inputs: dict[str, Any] = {}
    nid = 10
    for i, name in enumerate(imgs):
        nodes[str(nid)] = {"class_type": "LoadImage", "inputs": {"image": name}}
        ref_inputs[f"ref_images.ref_image_{i}"] = [str(nid), 0]
        nid += 1
    for i, name in enumerate(vids):
        nodes[str(nid)] = {"class_type": "VHS_LoadVideo", "inputs": {
            "video": name, "force_rate": FPS, "custom_width": 0, "custom_height": 0,
            "frame_load_cap": 0, "skip_first_frames": 0, "select_every_nth": 1}}
        ref_inputs[f"ref_videos.ref_video_{i}"] = [str(nid), 0]
        nid += 1
    for i, name in enumerate(vaud):
        nodes[str(nid)] = {"class_type": "LoadAudio", "inputs": {"audio": name}}
        ref_inputs[f"ref_video_audios.ref_video_audio_{i}"] = [str(nid), 0]
        nid += 1
    for i, name in enumerate(auds):
        nodes[str(nid)] = {"class_type": "LoadAudio", "inputs": {"audio": name}}
        ref_inputs[f"ref_audios.ref_audio_{i}"] = [str(nid), 0]
        nid += 1
    nodes["100"] = {"class_type": "MiniMaxH3ReferenceToVideo", "inputs": {
        "clip": ["2", 0], "vae": ["3", 0], "audio_vae": ["4", 0], "prompt": prompt,
        "width": width, "height": height, "length": length, "ref_image_size": ref_image_size, **ref_inputs}}
    nodes.update({
        "101": {"class_type": "RandomNoise", "inputs": {"noise_seed": seed}},
        "102": {"class_type": "KSamplerSelect", "inputs": {"sampler_name": sampler_name}},
        "103": {"class_type": "BasicScheduler", "inputs": {"model": ["1", 0], "scheduler": scheduler, "steps": steps, "denoise": 1.0}},
        "104": {"class_type": "BasicGuider", "inputs": {"model": ["1", 0], "conditioning": ["100", 0]}},
        "105": {"class_type": "SamplerCustomAdvanced", "inputs": {
            "noise": ["101", 0], "guider": ["104", 0], "sampler": ["102", 0], "sigmas": ["103", 0], "latent_image": ["100", 1]}},
        "106": {"class_type": "VAEDecode", "inputs": {"samples": ["105", 0], "vae": ["3", 0]}},
        "107": {"class_type": "VAEDecodeAudio", "inputs": {"samples": ["105", 0], "vae": ["4", 0]}},
        "108": {"class_type": "CreateVideo", "inputs": {"images": ["106", 0], "audio": ["107", 0], "fps": FPS}},
        "109": {"class_type": "SaveVideo", "inputs": {"video": ["108", 0], "filename_prefix": filename_prefix,
                                                      "format": "mp4", "codec": "h264"}},
    })
    return {"prompt": nodes, "meta": {
        "length": length, "seconds": round(length / FPS, 3), "images": len(imgs), "videos": len(vids),
        "audios": len(auds) + len(vaud), "width": width, "height": height}}


def run_ref2va(payload: Any, dst: str | Path, *, runner: Runner | None) -> dict[str, Any]:
    """以注入 runner 執行；空產出、runner 例外、dst 已存在一律 fail-closed，不留 ``.part``。"""
    nodes = payload.get("prompt") if isinstance(payload, Mapping) else None
    if not isinstance(nodes, Mapping):
        raise Ref2vaError("F-014", "payload has no 'prompt' graph")
    ref = [n for n in nodes.values() if isinstance(n, Mapping) and n.get("class_type") == "MiniMaxH3ReferenceToVideo"]
    saves = [n for n in nodes.values() if isinstance(n, Mapping) and n.get("class_type") == "SaveVideo"]
    if len(ref) != 1 or len(saves) != 1:
        raise Ref2vaError("F-014", "graph must contain exactly one MiniMaxH3ReferenceToVideo and one SaveVideo")
    if not is_legal_frame_count(ref[0].get("inputs", {}).get("length")):
        raise Ref2vaError("F-003", "payload length is not a legal frame count")
    if not callable(runner):
        raise Ref2vaError("F-007", "runner is not configured; refusing to fall back to a degraded path")
    dst_p = Path(dst)
    if dst_p.suffix.lower() != ".mp4" or dst_p.exists() or not dst_p.parent.is_dir():
        raise Ref2vaError("F-013", f"dst must be a new .mp4 in an existing directory: {dst_p.name}")
    part = dst_p.with_name(dst_p.name + ".part")
    if part.exists():
        part.unlink()
    try:
        runner(payload, part)
    except Exception as exc:
        _discard(part)
        raise Ref2vaError("F-012", f"{type(exc).__name__}: {str(exc)[:120]}") from exc
    if not part.is_file() or part.stat().st_size <= 0:
        _discard(part)
        raise Ref2vaError("F-008", "runner produced no output")
    size = part.stat().st_size
    os.replace(part, dst_p)
    return {"dst": dst_p.name, "bytes": size, "length": ref[0]["inputs"]["length"]}


def _discard(path: Path) -> None:
    try:
        path.unlink()
    except FileNotFoundError:
        pass
