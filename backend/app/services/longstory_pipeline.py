"""長篇劇情接力＋9 圖角色一致性鎖定（PORT_PLAN_LONGSTORY_CHAR.md 移植）。

潔淨室實作（零抄碼）：僅依藍圖契約建立純函式／資料結構，不呼叫 ComfyUI、
不載入模型、不動 DB。實際提交由呼叫端（local_video_provider / production_pipeline）
注入 executor；本模組負責：

1. Motion-Context Latent Relay：
   - ``context_slot`` 路徑契約 ``h3_context/longstory/{id}/clip_{index:05d}.safetensors``
   - ``require_previous_context`` 前置 fail-closed（前段 context 存在且 mtime 一致）
   - chain / tail_first / multi_reference 段模式與 node 200/201/202/203/910/939 接線
2. 9 圖角色一致性鎖定：``MAX_REF_IMAGES=9``、slot 0-2 → nodes 137/142/143、
   position ≥3 → 自建 ``LoadImage`` (890+N)、audio → ``LoadAudio`` (880+N)、
   task_type ``I2VA`` / ``Ref2VA`` / ``T2VA`` 判斷、輸入 fail-closed。
3. 與 ``video_gate`` 對接採防禦性包裝（該檔正由他人同步修復，此處不得修改）。
"""

from __future__ import annotations

import os
import re
import subprocess
from dataclasses import dataclass, field
from typing import Any, Callable, Dict, List, Optional, Sequence, Tuple

from app.services.media_ref_limits import MAX_REFERENCE_IMAGES

__all__ = [
    "RelayChainError",
    "ContextSlotError",
    "MAX_REF_IMAGES",
    "MAX_REF_AUDIOS",
    "IMAGE_EXTENSIONS",
    "AUDIO_EXTENSIONS",
    "FIXED_IMAGE_SLOT_NODES",
    "AUDIO_NODE_BASE",
    "IMAGE_NODE_BASE",
    "TAIL_FRAME_NODE",
    "AUDIO_SAVE_NODE",
    "CONTEXT_LENGTH_FRAMES",
    "AUDIO_CONTEXT_LENGTH",
    "context_slot",
    "segment_modes",
    "resolve_segment_mode",
    "require_previous_context",
    "build_chain_graph",
    "build_ref_slots",
    "plan_reference_inputs",
    "select_task_type",
    "prompt_has_dialogue",
    "strip_audio_refs",
    "build_tail_frame_command",
    "gate_acquire",
    "gate_release",
    "gate_is_busy",
]

MAX_REF_IMAGES = MAX_REFERENCE_IMAGES  # 9（沿用 media_ref_limits 單一真相）
MAX_REF_AUDIOS = 3
IMAGE_EXTENSIONS = (".png", ".jpg", ".jpeg", ".webp", ".bmp")
AUDIO_EXTENSIONS = (".wav", ".mp3", ".m4a", ".flac", ".aac", ".ogg")
VIDEO_EXTENSIONS = (".mp4", ".mov", ".webm", ".mkv")

# 工作流節點常數（story_continuity / _inject_segment 契約）
FIXED_IMAGE_SLOT_NODES: Tuple[Tuple[int, int], ...] = ((0, 137), (1, 142), (2, 143))
IMAGE_NODE_BASE = 890      # position ≥3 → LoadImage node id = 890 + position
AUDIO_NODE_BASE = 880      # audio position → LoadAudio node id = 880 + position
TAIL_FRAME_NODE = 939      # tail_first：LoadImage（上一段真實尾幀）
AUDIO_SAVE_NODE = 910      # SaveAudio：audio_{index:03d}
LOAD_LATENT_NODE = 200     # MiniMaxH3MotionContextLoadLatent
MOTION_CONTEXT_NODE = 201  # MiniMaxH3MotionContext
TRIM_NODE = 202            # MiniMaxH3MotionContextTrim
SAVE_LATENT_NODE = 203     # MiniMaxH3MotionContextSaveLatent
PROMPT_NODE = 154          # MiniMaxH3AudioConditioningT8
CONTEXT_LENGTH_FRAMES = "22"
AUDIO_CONTEXT_LENGTH = 24
PROJECT_ID_RE = re.compile(r"^[a-zA-Z0-9_-]+$")
_DIALOGUE_RE = re.compile(r"<d>.*?</d>", re.DOTALL)
_AUDIO_REF_RE = re.compile(r"<audio_ref\b[^>]*>.*?</audio_ref>|<audio_ref\b[^>]*/>", re.DOTALL)


class RelayChainError(RuntimeError):
    """接力鏈斷鏈／上下文快取不符（fail-closed）。"""


class ContextSlotError(ValueError):
    """context slot 參數非法。"""


# ---------------------------------------------------------------------------
# context slot 契約
# ---------------------------------------------------------------------------


def context_slot(project_id: str, index: int, episode_no: Optional[int] = None) -> str:
    """Motion-context latent 槽位路徑（藍圖 2.2 ＋ P1-1 跨集維度）。

    - ``episode_no=None``（預設，向後相容單集用法）：
      ``h3_context/longstory/{id}/clip_{index:05d}.safetensors``
    - 傳入 ``episode_no``（≥1 整數）時帶入集數目錄，跨集不撞檔：
      ``h3_context/longstory/{id}/ep{episode_no:03d}/clip_{index:05d}.safetensors``
    """
    if not isinstance(project_id, str) or not PROJECT_ID_RE.match(project_id):
        raise ContextSlotError(f"非法 project_id: {project_id!r}")
    if isinstance(index, bool) or not isinstance(index, int):
        raise ContextSlotError(f"index 必須為整數: {index!r}")
    if index < 1:
        raise ContextSlotError(f"index 必須 ≥1: {index}")
    slot = f"clip_{index:05d}.safetensors"
    if episode_no is None:
        return f"h3_context/longstory/{project_id}/{slot}"
    if isinstance(episode_no, bool) or not isinstance(episode_no, int):
        raise ContextSlotError(f"episode_no 必須為整數或 None: {episode_no!r}")
    if episode_no < 1:
        raise ContextSlotError(f"episode_no 必須 ≥1: {episode_no}")
    return f"h3_context/longstory/{project_id}/ep{episode_no:03d}/{slot}"


def segment_modes() -> Tuple[str, ...]:
    return ("chain", "tail_first", "multi_reference")


def resolve_segment_mode(*, index: int, has_previous: bool, tail_first: bool = False) -> str:
    """段模式解析（藍圖 2.1）：tail_first 優先，否則有上一段 → chain。"""
    if isinstance(index, bool) or not isinstance(index, int) or index < 1:
        raise ContextSlotError(f"index 必須為 ≥1 的整數: {index!r}")
    if tail_first:
        return "tail_first"
    return "chain" if has_previous else "multi_reference"


@dataclass(frozen=True)
class SegmentRecord:
    """單段狀態（與藍圖 2.2 段狀態記錄對齊的最小結構）。"""

    index: int
    mode: str
    video_path: Optional[str] = None
    context_path: Optional[str] = None
    context_mtime_ns: Optional[int] = None


def _stat_mtime_ns(path: str) -> Optional[int]:
    try:
        return os.stat(path).st_mtime_ns
    except OSError:
        return None


def require_previous_context(project: Dict[str, Any], index: int, output_dir: str,
                             *, previous: Optional[SegmentRecord] = None,
                             episode_no: Optional[int] = None) -> str:
    """第 N 段（N≥2）提交前的 fail-closed 前置檢查（藍圖 2.2）。

    通過條件：前一段 ``context_path == expected`` 且
    ``context_mtime_ns == (output_dir/expected).stat().st_mtime_ns``。
    阻擋時：前段有 video → 「接龙缓存和当前视频对不上了」；
    否則 → 「第 N-1 段还没有可用的成片」。
    """
    if not isinstance(project, dict):
        raise TypeError("project 必須為 dict")
    project_id = project.get("id")
    if not isinstance(project_id, str) or not PROJECT_ID_RE.match(project_id):
        raise ContextSlotError(f"非法 project id: {project_id!r}")
    if isinstance(index, bool) or not isinstance(index, int) or index < 2:
        raise ContextSlotError(f"chain 段 index 必須為 ≥2 的整數: {index!r}")
    if previous is None:
        segments = project.get("segments") or []
        candidates = [s for s in segments if isinstance(s, dict) and s.get("index") == index - 1]
        if not candidates:
            raise RelayChainError(f"第 {index - 1} 段还没有可用的成片")
        previous = SegmentRecord(
            index=index - 1,
            mode=str(candidates[0].get("mode") or "chain"),
            video_path=candidates[0].get("video_path"),
            context_path=candidates[0].get("context_path"),
            context_mtime_ns=candidates[0].get("context_mtime_ns"),
        )

    expected = context_slot(project_id, index - 1, episode_no)
    full_path = os.path.join(output_dir, expected)
    actual_mtime = _stat_mtime_ns(full_path)
    cache_ok = (
        previous.context_path == expected
        and previous.context_mtime_ns is not None
        and actual_mtime is not None
        and previous.context_mtime_ns == actual_mtime
    )
    if cache_ok:
        return expected
    if previous.video_path:
        raise RelayChainError("接龙缓存和当前视频对不上了")
    raise RelayChainError(f"第 {index - 1} 段还没有可用的成片")


# ---------------------------------------------------------------------------
# 9 圖角色一致性鎖定
# ---------------------------------------------------------------------------


def _ext_of(name: str) -> str:
    return os.path.splitext(str(name or ""))[1].lower()


def build_ref_slots(refs: Sequence[Dict[str, Any]], *, dedupe: bool = False) -> List[Dict[str, Any]]:
    """正規化 ref 條目（{slot,label,name,path,character_id?}）並 fail-closed 驗證。

    - 圖片副檔名白名單、音色副檔名白名單、各自上限（圖 9／音 3）。
    - slot 缺號 → 依序補；重複 slot → ValueError。
    - ``dedupe=True``：同一 ``(character_id, path)`` 重複上傳（重傳同檔）靜默丟棄
      後者，避免 slot 重複導致整批報錯（審計 P1-2）。不同角色共用同一檔仍各自保留。
    - 可選 ``character_id`` 標記會原樣保留在輸出条目（供 <Subject N> 綁定）。
    """
    images: List[Dict[str, Any]] = []
    audios: List[Dict[str, Any]] = []
    seen_image_slots: set = set()
    seen_audio_slots: set = set()
    seen_keys: set = set()
    for entry in refs or []:
        if not isinstance(entry, dict):
            raise TypeError("ref 條目必須為 dict")
        kind = entry.get("kind") or ("image" if entry.get("path", "").lower().endswith(IMAGE_EXTENSIONS) else "audio")
        path = entry.get("path")
        if not isinstance(path, str) or not path.strip():
            raise ValueError(f"ref 條目缺少 path: {entry!r}")
        if dedupe:
            character_id = str(entry.get("character_id") or "")
            key = (kind, character_id, path.strip())
            if key in seen_keys:
                continue  # 重傳同檔：跳過而非整批報錯
            seen_keys.add(key)
        slot = entry.get("slot")
        if slot is None:
            slot = len(images) if kind == "image" else len(audios)
        if isinstance(slot, bool) or not isinstance(slot, int) or slot < 0:
            raise ValueError(f"ref slot 非法: {slot!r}")
        normalized = {
            "slot": slot,
            "label": str(entry.get("label") or ""),
            "name": os.path.basename(path),
            "path": path,
            "kind": kind,
        }
        if entry.get("character_id") is not None:
            normalized["character_id"] = str(entry.get("character_id"))
        if kind == "image":
            if _ext_of(path) not in IMAGE_EXTENSIONS:
                raise ValueError(f"不支援的參考圖副檔名: {path}")
            if slot in seen_image_slots:
                raise ValueError(f"參考圖 slot 重複: {slot}")
            seen_image_slots.add(slot)
            images.append(normalized)
        elif kind == "audio":
            if _ext_of(path) not in AUDIO_EXTENSIONS:
                raise ValueError(f"不支援的音色副檔名: {path}")
            if slot in seen_audio_slots:
                raise ValueError(f"音色 slot 重複: {slot}")
            seen_audio_slots.add(slot)
            audios.append(normalized)
        else:
            raise ValueError(f"不支援的 ref kind: {kind!r}")
    if len(images) > MAX_REF_IMAGES:
        raise ValueError(f"參考图最多 {MAX_REF_IMAGES} 张")
    if len(audios) > MAX_REF_AUDIOS:
        raise ValueError(f"音色最多 {MAX_REF_AUDIOS} 条")
    images.sort(key=lambda item: item["slot"])
    audios.sort(key=lambda item: item["slot"])
    return images + audios


def build_subject_bindings_from_refs(images: Sequence[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """由參考圖條目推導 <Subject N> 綁定（以 character_id 優先，其次檔名）。"""
    bindings: List[Dict[str, Any]] = []
    seen: set = set()
    for index, item in enumerate(images, start=1):
        character_id = str(item.get("character_id") or item.get("label") or item.get("name") or "")
        if character_id in seen:
            continue
        seen.add(character_id)
        bindings.append({
            "index": index,
            "subject": f"<Subject {index}>",
            "character_id": character_id,
            "slot": item.get("slot"),
            "path": item.get("path"),
        })
    return bindings


def plan_reference_inputs(refs: Sequence[Dict[str, Any]], *, prompt: str = "",
                          tail_first: bool = False, dedupe: bool = False) -> Dict[str, Any]:
    """依藍圖 3.2 規劃 ref 掛載與 task_type。

    - 圖片 slot 0-2 → nodes 137/142/143；position ≥3 → 自建 LoadImage（890+position）
    - audio → 自建 LoadAudio（880+position），僅當 prompt 含 ``<d>…</d>`` 台詞
    - tail_first：清空所有 ref 槽位與 audio，``first_frame=[TAIL_FRAME_NODE,0]``
    - ``dedupe=True``：同一 (character_id, path) 重複上傳去重（P1-2）
    - ``episode_no``：帶入輸出 ``context_slot`` 的集數維度（P1-1）
    - 回傳 ``{"ref_images": {...}, "ref_audios": {...}, "nodes": {...}, "task_type": ...,
      "context_slot": ..., "subject_bindings": [...]}``
    """
    normalized = build_ref_slots(refs, dedupe=dedupe)
    images = [item for item in normalized if item["kind"] == "image"]
    audios = [item for item in normalized if item["kind"] == "audio"]

    if tail_first:
        return {
            "ref_images": {},
            "ref_audios": {},
            "nodes": {},
            "task_type": "I2VA",
            "first_frame": [str(TAIL_FRAME_NODE), 0],
            "dropped_nodes": [],
            "subject_bindings": [],
        }

    ref_images: Dict[str, Any] = {}
    nodes: Dict[str, Any] = {}
    dropped: List[int] = []
    for position, item in enumerate(images):
        key = f"ref_images.ref_image_{position}"
        ref_images[key] = item["path"]
        if position < len(FIXED_IMAGE_SLOT_NODES):
            nodes[str(FIXED_IMAGE_SLOT_NODES[position][1])] = {"image": item["path"]}
        else:
            nodes[str(IMAGE_NODE_BASE + position)] = {"image": item["path"]}
    # 未提供的固定槽位整條 pop（藍圖 3.2：否則 LoadImage 收到空路徑拋錯）。
    for position, node_id in FIXED_IMAGE_SLOT_NODES:
        if position >= len(images):
            dropped.append(node_id)

    ref_audios: Dict[str, Any] = {}
    if audios and prompt_has_dialogue(prompt):
        for position, item in enumerate(audios):
            key = f"ref_audios.ref_audio_{position}"
            ref_audios[key] = item["path"]
            nodes[str(AUDIO_NODE_BASE + position)] = {"audio": item["path"]}

    return {
        "ref_images": ref_images,
        "ref_audios": ref_audios,
        "nodes": nodes,
        "task_type": select_task_type(has_images=bool(images), has_audios=bool(ref_audios)),
        "first_frame": None,
        "dropped_nodes": dropped,
        "subject_bindings": build_subject_bindings_from_refs(images),
    }


def select_task_type(*, has_images: bool, has_audios: bool) -> str:
    """Ref2VA（有圖或音色）／T2VA（無參考，必選）。I2VA 由 tail_first 另行指定。"""
    if has_images or has_audios:
        return "Ref2VA"
    return "T2VA"


def prompt_has_dialogue(prompt: str) -> bool:
    return bool(_DIALOGUE_RE.search(str(prompt or "")))


def strip_audio_refs(prompt: str) -> str:
    """移除 ``<audio_ref>`` 標記（無台詞時不掛音色）。"""
    return _AUDIO_REF_RE.sub("", str(prompt or "")).strip()


# ---------------------------------------------------------------------------
# chain / tail_first workflow 接線
# ---------------------------------------------------------------------------


def build_chain_graph(project_id: str, *, index: int, mode: str, previous: Optional[SegmentRecord] = None,
                      current_context_mtime_ns: Optional[int] = None) -> Dict[str, Any]:
    """依藍圖 2.3/2.4 產出 chain／tail_first 段的工作流節點接線表。

    chain（有上一段）：
      - node 200 ``latent_path``/``clip_index`` → 上一段 context slot
      - node 201 ``context_latent=[200,0]``、``context_length="22"``、``audio_context_length=24``
      - node 202 ``trim_frames=[201,1]``、``match_tail=true``
      - node 203 ``clip_index`` → 本段 context_index（存本段 latent）
      - node 910 SaveAudio：``audio=[121,0]``、prefix ``h3_context/longstory/{id}/audio_{index:03d}``
    tail_first：node 939 LoadImage （上一段真實尾幀）＋ node 154 first_frame。
    multi_reference（無上一段）：node 203 直接存本段 latent。
    """
    if mode not in segment_modes():
        raise RelayChainError(f"不支援的段模式: {mode!r}")
    context_index = index
    previous_context_index = index - 1 if mode == "chain" else None
    previous_slot = context_slot(project_id, previous_context_index) if previous_context_index else None

    graph: Dict[str, Any] = {
        "project_id": project_id,
        "index": index,
        "mode": mode,
        "context_slot": context_slot(project_id, context_index),
        "previous_context_slot": previous_slot,
        "nodes": {},
        "audio_save": None,
        "tail_frame_node": None,
    }
    if mode == "chain":
        graph["nodes"] = {
            str(LOAD_LATENT_NODE): {
                "class_type": "MiniMaxH3MotionContextLoadLatent",
                "latent_path": previous_slot,
                "clip_index": previous_context_index,
            },
            str(MOTION_CONTEXT_NODE): {
                "class_type": "MiniMaxH3MotionContext",
                "context_latent": [str(LOAD_LATENT_NODE), 0],
                "context_length": CONTEXT_LENGTH_FRAMES,
                "audio_context_length": AUDIO_CONTEXT_LENGTH,
                "conditioning": [str(PROMPT_NODE), 0],
                "latent": [str(PROMPT_NODE), 0],
            },
            str(TRIM_NODE): {
                "class_type": "MiniMaxH3MotionContextTrim",
                "trim_frames": [str(MOTION_CONTEXT_NODE), 1],
                "match_tail": True,
            },
            str(SAVE_LATENT_NODE): {
                "class_type": "MiniMaxH3MotionContextSaveLatent",
                "filename_prefix": f"h3_context/longstory/{project_id}/clip",
                "clip_index": context_index,
            },
        }
        graph["audio_save"] = {
            "node": str(AUDIO_SAVE_NODE),
            "class_type": "SaveAudio",
            "audio": ["121", 0],
            "filename_prefix": f"h3_context/longstory/{project_id}/audio_{index:03d}",
        }
    elif mode == "tail_first":
        graph["tail_frame_node"] = {
            "node": str(TAIL_FRAME_NODE),
            "class_type": "LoadImage",
            "image": (previous.video_path if previous else None),
        }
    return graph


def build_tail_frame_command(video_path: str, png_path: str) -> List[str]:
    """尾幀抽取（藍圖 2.4）：``ffmpeg -y -v error -sseof -0.20 -i <v> -frames:v 1 -update 1 -q:v 2 <png>``。"""
    if not video_path or not png_path:
        raise ValueError("video_path / png_path 不可為空")
    return ["ffmpeg", "-y", "-v", "error", "-sseof", "-0.20", "-i", str(video_path),
            "-frames:v", "1", "-update", "1", "-q:v", "2", str(png_path)]


# ---------------------------------------------------------------------------
# video_gate 防禦性包裝（該檔由他人同步修復，此處不得修改）
# ---------------------------------------------------------------------------


def gate_acquire(gate, timeout: Optional[float] = 0.25) -> bool:
    """安全取得單卡名額；gate 實作變更／缺陷時回 False（fail-closed，不拋例外）。"""
    try:
        return bool(gate.acquire(timeout=timeout))
    except TypeError:
        try:
            return bool(gate.acquire())
        except Exception:  # noqa: BLE001 - 依賴缺陷時視為無法取得
            return False
    except Exception:  # noqa: BLE001
        return False


def gate_release(gate) -> None:
    """安全釋放；``release()`` 拋任何例外（他人修復中的 video_gate 缺陷）時，
    直接把互斥額度重置回閒置，確保取消／異常路徑下名額绝不泄漏、不中斷流程。"""
    try:
        gate.release()
        return
    except Exception:  # noqa: BLE001 - 依賴缺陷一律退回狀態重置
        pass
    state = getattr(gate, "_state", None)
    if state is None:
        return
    state.idle = True
    state.active_task = None
    queue = getattr(state, "queue", None)
    if queue is not None:
        queue.clear()
    try:
        state._queue_depth = 0
    except Exception:  # noqa: BLE001
        pass


def gate_is_busy(gate) -> bool:
    state = getattr(gate, "_state", None)
    if state is None:
        return not bool(getattr(gate, "idle", True))
    return not bool(getattr(state, "idle", True))