"""王牌③ 本機配音／ASR 時間軸接頭（IndexTTS + Whisper/Qwen ASR）。

移植自 ShuZhidaoyan `tts_service.py` / `local_asr.py` / `runtime_limits.py` 的
最小侵入接頭，符合 PORT_PLAN_TTS_ASR_GATE.md：

- ``LocalTtsAdapter``：批次 IndexTTS 語音合成（WAV 輸出），可退回 ``edge_tts``；
  執行期間透過 ``video_gate`` 取得單卡名額，取消時安全終止子進程並釋放閘門。
- ``LocalAsrAdapter``：Whisper / Qwen ASR 逐字時間軸抽取，輸出標準化
  ``SubtitleCue`` 與 SRT / ASS，相容 ``<d>[語言] 台詞</d>`` 與 MV 歌詞對齊。
- ``build_mv_lyric_timeline`` / ``build_short_video_subtitle_filter``：
  供 Audio-Driven Timing 與 FFmpeg 字幕燒錄使用（Windows 單引號＋``\\:`` 跳脫）。

本模組不載入任何模型、不佔用顯存；所有推論皆在子進程執行，且必須先取得
單卡閘門（``video_gate``，max_concurrency=1）。
"""

from __future__ import annotations

import json
import os
import re
import subprocess
import sys
import time
from dataclasses import dataclass, field
from typing import Any, Callable, Dict, List, Optional, Sequence, Tuple

from app.services.video_gate import video_gate
from app.services.tts_production_gate import assert_no_sapi

__all__ = [
    "SubtitleCue",
    "LocalTtsAdapter",
    "LocalAsrAdapter",
    "TtsCancelled",
    "AsrError",
    "cues_to_srt",
    "cues_to_ass",
    "parse_srt",
    "parse_asr_payload",
    "strip_dialogue_markup",
    "parse_dialogue_markup",
    "build_mv_lyric_timeline",
    "build_short_video_subtitle_filter",
    "format_timestamp",
    "gate_is_idle",
    "safe_gate_release",
]

# ---------------------------------------------------------------------------
# 常數（與 ShuZhidaoyan 白名單一致）
# ---------------------------------------------------------------------------

TTS_LANGS = ("zh", "en", "ja", "es", "ar")
SPEECH_SPEED_RANGE = (0.5, 2.0)
MAX_TTS_TEXT = 5000
DEFAULT_LANG = "zh"
GATE_POLL_SEC = 0.25
DEFAULT_ASR_PROVIDER = "auto"
ASR_PROVIDERS = ("auto", "whisper", "qwen")

_DIALOGUE_RE = re.compile(r"^<d>\s*(?:\[([a-zA-Z-]+)\]\s*)?(.*?)\s*</d>\s*$", re.DOTALL)
_SRT_TIME_RE = re.compile(
    r"(\d{1,2}):(\d{2}):(\d{2})[.,](\d{1,3})\s*-->\s*(\d{1,2}):(\d{2}):(\d{2})[.,](\d{1,3})"
)


class TtsCancelled(RuntimeError):
    """任務在等候閘門或合成過程中被取消。"""


class AsrError(RuntimeError):
    """ASR 抽取失敗（指令、解析或輸出結構不符）。"""


def gate_is_idle(gate) -> bool:
    """安全讀取閘門閒置狀態（不依賴 get_status，見 safe_gate_release 註記）。"""
    state = getattr(gate, "_state", None)
    if state is None:
        return bool(getattr(gate, "idle", True))
    return bool(getattr(state, "idle", True))


def safe_gate_release(gate) -> None:
    """釋放單卡名額。

    目前唯讀依賴 ``video_gate.py`` 的 ``release()`` 參照了該版 GateState 未
    定義的 ``_queue`` / ``_queue_depth``（移植缺陷，AttributeError），本工單
    不得修改該檔，因此先嘗試原方法，例外時直接把互斥額度重置回閒置，
    確保取消／異常路徑下名額绝不泄漏。後續修復 video_gate 後可簡化。
    """
    try:
        gate.release()
        return
    except AttributeError:
        pass
    state = getattr(gate, "_state", None)
    if state is not None:
        state.idle = True
        state.active_task = None
        queue = getattr(state, "queue", None)
        if queue is not None:
            queue.clear()
        try:
            state._queue_depth = 0
        except Exception:  # noqa: BLE001 - dataclass 可能未定義該槽
            pass


# ---------------------------------------------------------------------------
# 字幕時間軸
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class SubtitleCue:
    """標準化字幕段落（毫秒、閉開區間、文字已剝離 `<d>` 標記）。"""

    start_ms: int
    end_ms: int
    text: str = ""
    lang: Optional[str] = None

    def __post_init__(self) -> None:
        if not isinstance(self.start_ms, int) or not isinstance(self.end_ms, int):
            raise TypeError("start_ms/end_ms 必須為整數毫秒")
        if self.start_ms < 0 or self.end_ms < 0:
            raise ValueError("時間軸不可為負值")
        if self.end_ms < self.start_ms:
            raise ValueError(f"結束早於開始: {self.start_ms} > {self.end_ms}")

    @property
    def duration_ms(self) -> int:
        return self.end_ms - self.start_ms

    def to_dict(self) -> Dict[str, Any]:
        payload: Dict[str, Any] = {
            "start_ms": self.start_ms,
            "end_ms": self.end_ms,
            "text": self.text,
        }
        if self.lang:
            payload["lang"] = self.lang
        return payload

    @classmethod
    def from_dict(cls, payload: Dict[str, Any], *, assume_ms: bool = False) -> "SubtitleCue":
        if not isinstance(payload, dict):
            raise TypeError("cue 必須為 dict")
        start, end = payload.get("start_ms", payload.get("start")), payload.get("end_ms", payload.get("end"))
        if start is None or end is None:
            raise AsrError(f"cue 缺少 start/end: {payload!r}")
        # 明確 *_ms 鍵 → 毫秒；否則秒級小數（ASR 慣例）→ 毫秒；
        # 純整數且量級 >10000 視為毫秒原值，其餘視為秒。
        explicit_ms = assume_ms or "start_ms" in payload or "end_ms" in payload
        if explicit_ms:
            start_ms, end_ms = int(round(float(start))), int(round(float(end)))
        elif isinstance(start, float) or isinstance(end, float):
            if float(start).is_integer() and float(end).is_integer() and max(float(start), float(end)) > 10000:
                start_ms, end_ms = int(start), int(end)
            else:
                start_ms, end_ms = int(round(float(start) * 1000)), int(round(float(end) * 1000))
        else:
            start_ms, end_ms = int(start), int(end)
        lang, text = payload.get("lang"), str(payload.get("text") or "")
        if lang is None:
            lang, text = parse_dialogue_markup(text)
        elif text:
            lang2, stripped = strip_dialogue_markup(text)
            text = stripped or text
            lang = lang or lang2
        return cls(start_ms=start_ms, end_ms=end_ms, text=text, lang=lang)


def format_timestamp(ms: int, decimal: str = ",") -> str:
    """毫秒 → ``HH:MM:SS,mmm``（SRT）或 ``H:MM:SS.cc``（ASS）。"""
    if ms < 0:
        raise ValueError("時間戳不可為負")
    hours, rem = divmod(ms, 3600_000)
    minutes, rem = divmod(rem, 60_000)
    seconds, millis = divmod(rem, 1000)
    if decimal == "c":
        return f"{hours}:{minutes:02d}:{seconds:02d}.{millis // 10:02d}"
    return f"{hours:02d}:{minutes:02d}:{seconds:02d},{millis:03d}"


def _normalize_cues(cues: Sequence[Any], *, sort: bool = False) -> List[SubtitleCue]:
    out: List[SubtitleCue] = []
    for raw in cues:
        if isinstance(raw, SubtitleCue):
            out.append(raw)
        elif isinstance(raw, dict):
            out.append(SubtitleCue.from_dict(raw))
        else:
            raise TypeError(f"不支援的 cue 型別: {type(raw)!r}")
    if sort:
        out.sort(key=lambda cue: (cue.start_ms, cue.end_ms))
    return out


def cues_to_srt(cues: Sequence[Any]) -> str:
    """標準 SRT 字串（依開始時間排序、1-based 序號、CRLF 相容換行）。"""
    normalized = _normalize_cues(cues, sort=True)
    blocks = []
    for index, cue in enumerate(normalized, start=1):
        blocks.append(
            f"{index}\n{format_timestamp(cue.start_ms)} --> {format_timestamp(cue.end_ms)}\n{cue.text}\n"
        )
    return "\n".join(blocks)


def cues_to_ass(cues: Sequence[Any], *, play_res_x: int = 1920, play_res_y: int = 1080,
                fontsize: int = 64) -> str:
    """標準 ASS 字串（置中 Dialogue，供 FFmpeg ``ass=`` 濾鏡）。"""
    normalized = _normalize_cues(cues)
    header = [
        "[Script Info]",
        "ScriptType: v4.00+",
        f"PlayResX: {play_res_x}",
        f"PlayResY: {play_res_y}",
        "ScaledBorderAndShadow: yes",
        "",
        "[V4+ Styles]",
        "Format: Name, Fontname, Fontsize, PrimaryColour, SecondaryColour, OutlineColour, BackColour, "
        "Bold, Italic, Underline, StrikeOut, ScaleX, ScaleY, Spacing, Angle, BorderStyle, Outline, "
        "Shadow, Alignment, MarginL, MarginR, MarginV, Encoding",
        f"Style: Default,Microsoft JhengHei,{fontsize},&H00FFFFFF,&H000019FF,&H00000000,&H64000000,"
        "0,0,0,0,100,100,0,0,1,3,1,2,40,40,60,1",
        "",
        "[Events]",
        "Format: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text",
    ]
    events = []
    for cue in normalized:
        text = cue.text.replace("\n", r"\N")
        events.append(
            f"Dialogue: 0,{format_timestamp(cue.start_ms, 'c')},{format_timestamp(cue.end_ms, 'c')},"
            f"Default,,0,0,0,,{text}"
        )
    return "\r\n".join(header + events) + "\r\n"


def parse_srt(text: str) -> List[SubtitleCue]:
    """解析 SRT 字串為 cue 清單（時間戳可逗號或點，允許無序號塊）。"""
    if not isinstance(text, str) or not text.strip():
        return []
    cues: List[SubtitleCue] = []
    for block in re.split(r"\r?\n\s*\r?\n", text.strip()):
        lines = [line for line in block.replace("\r", "").split("\n") if line.strip()]
        if not lines:
            continue
        time_index = next((i for i, line in enumerate(lines) if "-->" in line), None)
        if time_index is None:
            continue
        match = _SRT_TIME_RE.search(lines[time_index])
        if not match:
            continue
        groups = [int(g) for g in match.groups()]
        start_ms = ((groups[0] * 60 + groups[1]) * 60 + groups[2]) * 1000 + groups[3]
        end_ms = ((groups[4] * 60 + groups[5]) * 60 + groups[6]) * 1000 + groups[7]
        body = [line.strip() for line in lines[time_index + 1:] if line.strip()]
        if not body:
            continue
        cues.append(SubtitleCue(start_ms=start_ms, end_ms=end_ms, text="\n".join(body)))
    return cues


def parse_asr_payload(payload: Any, *, assume_ms: bool = False) -> List[SubtitleCue]:
    """解析 ASR 輸出（list / {"segments"} / {"cues"} / SRT 字串）→ cue 清單。"""
    if isinstance(payload, str):
        if _SRT_TIME_RE.search(payload):
            return parse_srt(payload)
        try:
            payload = json.loads(payload)
        except json.JSONDecodeError as exc:
            raise AsrError(f"無法解析 ASR 輸出: {exc}") from exc
    if isinstance(payload, dict):
        for key in ("segments", "cues", "chunks", "result"):
            value = payload.get(key)
            if isinstance(value, list):
                return [SubtitleCue.from_dict(item, assume_ms=assume_ms)
                        for item in value if isinstance(item, dict)]
        raise AsrError(f"ASR payload 缺少 segments/cues: {sorted(payload)!r}")
    if isinstance(payload, list):
        return [SubtitleCue.from_dict(item, assume_ms=assume_ms) for item in payload]
    raise AsrError(f"不支援的 ASR payload 型別: {type(payload)!r}")


def parse_dialogue_markup(text: str) -> Tuple[Optional[str], str]:
    """``<d>[語言] 台詞</d>`` → (lang, 台詞)；非標記文字原樣回傳。"""
    if not isinstance(text, str):
        return None, ""
    match = _DIALOGUE_RE.match(text.strip())
    if not match:
        return None, text.strip()
    return match.group(1), (match.group(2) or "").strip()


def strip_dialogue_markup(text: str) -> Tuple[Optional[str], str]:
    """剝離 `<d>[語言] ...</d>` 外殼（保留內部換行）。"""
    return parse_dialogue_markup(text)


# ---------------------------------------------------------------------------
# FFmpeg 接頭
# ---------------------------------------------------------------------------


def build_short_video_subtitle_filter(srt_path: str, *, fonts_dir: Optional[str] = None) -> str:
    """Windows / POSIX 皆安全的 ``subtitles=`` 濾鏡字串。

    反斜線轉正斜線、冒號跳脫為 ``\\:``、單引號跳脫為 ``\\'``（ffmpeg filter
    graph 內單引號包裹路徑時的 Windows 慣用寫法）。
    """
    raw = str(srt_path).strip()
    if not raw:
        raise ValueError("srt_path 不可為空")
    raw = raw.replace("\\", "/")
    escaped = raw.replace(":", "\\:").replace("'", "\\'")
    filter_text = f"subtitles='{escaped}'"
    if fonts_dir:
        fonts = str(fonts_dir).replace("\\", "/").replace(":", "\\:").replace("'", "\\'")
        filter_text += f":fontsdir='{fonts}'"
    return filter_text


def build_mv_lyric_timeline(cues: Sequence[Any], lyrics: Optional[Sequence[str]] = None,
                            *, assume_ms: bool = False) -> List[Dict[str, Any]]:
    """MV 歌詞時間軸：把歌詞行對齊到 ASR cue 視窗。

    - 無 ``lyrics``：逐 cue 一行。
    - 數量相同：一比一配對。
    - 數量不同：把 cue 視窗均分給歌詞行（一行跨多句時合併視窗），MV 常用。
    回傳 JSON 可序列化清單，直接供 Audio-Driven Timing / 前端顯示。
    """
    normalized = _normalize_cues(cues)
    if not normalized:
        return []
    timeline: List[Dict[str, Any]] = []
    if lyrics is None or len(lyrics) == 0:
        for cue in normalized:
            entry = cue.to_dict()
            entry["kind"] = "cue"
            timeline.append(entry)
        return timeline

    lines = [str(line).strip() for line in lyrics]
    if any(not line for line in lines):
        raise ValueError("歌詞行不可為空字串")
    if len(lines) == len(normalized):
        groups = [[cue] for cue in normalized]
    elif len(lines) > len(normalized):
        # 歌詞多於 cue：多出來的行沿用最後一個 cue（MV 疊字常見）。
        groups = [[cue] for cue in normalized]
        groups += [[normalized[-1]] for _ in range(len(lines) - len(normalized))]
    else:
        # 均分 cue 給歌詞行，餘數優先給前段（前面的樂句可跨多句台詞）。
        base, extra = divmod(len(normalized), len(lines))
        groups: List[List[SubtitleCue]] = []
        index = 0
        for line_index in range(len(lines)):
            take = base + (1 if line_index < extra else 0)
            if take <= 0:
                take = 1
            groups.append(normalized[index:index + take])
            index += take
            if index >= len(normalized):
                break
        while len(groups) < len(lines):
            groups.append(normalized[-1:] or groups[-1])
    for group, line in zip(groups, lines):
        first, last = group[0], group[-1]
        timeline.append({
            "start_ms": first.start_ms,
            "end_ms": last.end_ms,
            "text": line,
            "kind": "lyric",
            "cue_count": len(group),
        })
    return timeline


# ---------------------------------------------------------------------------
# TTS
# ---------------------------------------------------------------------------


def build_tts_command(worker: str, text: str, voice_id: str, lang: str, speed: float,
                      emo: Optional[Dict[str, Any]], out_path: str, *,
                      use_edge_fallback: bool = False) -> List[str]:
    """組出 IndexTTS（或 edge_tts 後備）命令列。"""
    if use_edge_fallback:
        return [sys.executable, "-m", "edge_tts", "--text", text,
                "--voice", voice_id, "--write-media", out_path]
    argv = [worker, "tts", "--text", text, "--voice", voice_id, "--lang", lang,
            "--speed", f"{float(speed):.2f}", "--out", out_path]
    if emo is not None:
        argv += ["--emo", json.dumps(emo, ensure_ascii=False, sort_keys=True)]
    return argv


def validate_tts_item(item: Dict[str, Any]) -> Dict[str, Any]:
    """驗證單筆 TTS 輸入；回傳正規化 dict。失敗拋 ``ValueError``（fail-closed）。"""
    if not isinstance(item, dict):
        raise TypeError("TTS item 必須為 dict")
    text = item.get("text")
    if not isinstance(text, str) or not text.strip():
        raise ValueError("text 為必填且不可為空")
    if len(text) > MAX_TTS_TEXT:
        raise ValueError(f"text 超過 {MAX_TTS_TEXT} 字上限")
    voice_id = item.get("voice_id") or item.get("voice")
    if not isinstance(voice_id, str) or not voice_id.strip():
        raise ValueError("voice_id 為必填")
    lang = item.get("lang") or DEFAULT_LANG
    if lang not in TTS_LANGS:
        raise ValueError(f"lang 必須為 {TTS_LANGS} 之一")
    speed = item.get("speed", 1.0)
    if not isinstance(speed, (int, float)) or isinstance(speed, bool):
        raise ValueError("speed 必須為數值")
    if not SPEECH_SPEED_RANGE[0] <= float(speed) <= SPEECH_SPEED_RANGE[1]:
        raise ValueError(f"speed 必須介於 {SPEECH_SPEED_RANGE[0]}–{SPEECH_SPEED_RANGE[1]}")
    emo = item.get("emo")
    if emo is not None and not isinstance(emo, dict):
        raise ValueError("emo 必須為 dict")
    return {"text": text, "voice_id": voice_id, "lang": lang,
            "speed": float(speed), "emo": emo}


class LocalTtsAdapter:
    """IndexTTS 批次配音接頭（單卡閘門 + edge_tts 後備 + 取消安全終止）。"""

    def __init__(self, data_dir: str, *, worker: Optional[str] = None,
                 gate=None, execute: Optional[Callable[..., subprocess.CompletedProcess]] = None,
                 fallback_to_edge: bool = True, now: Optional[Callable[[], float]] = None) -> None:
        self.data_dir = str(data_dir)
        self.worker = worker or os.path.join("backend", "tts_worker.py")
        self._gate = gate if gate is not None else video_gate
        self._execute = execute  # injected in tests: execute(argv) -> CompletedProcess
        self.fallback_to_edge = fallback_to_edge
        self._now = now or time.time
        self._cancelled: Dict[str, bool] = {}
        os.makedirs(os.path.join(self.data_dir, "out"), exist_ok=True)

    # -- gate ---------------------------------------------------------------
    def acquire_gate(self, cancel_check: Optional[Callable[[], bool]] = None) -> None:
        """輪詢取得單卡名額；等待期間取消立即拋 ``TtsCancelled``。"""
        while True:
            if cancel_check is not None and cancel_check():
                raise TtsCancelled("任務已取消（等候 video_gate 期間）")
            try:
                acquired = self._gate.acquire(timeout=GATE_POLL_SEC,
                                              cancel_check=cancel_check)
            except RuntimeError as exc:
                # video_gate.acquire 唯一會拋出 RuntimeError 的場景，就是
                # 等候期間 cancel_check 已翻轉：直接轉為 TtsCancelled，
                # 確保取消語義對上層可見（fail-closed）。
                raise TtsCancelled("任務已取消（等候 video_gate 期間）") from exc
            if acquired:
                return
            # 逾時＝仍在排隊，繼續等待（單卡互斥）；下一輪會再檢查 cancel_check

    def release_gate(self) -> None:
        safe_gate_release(self._gate)

    # -- execution ----------------------------------------------------------
    def _run(self, argv: Sequence[str], cancel_check: Optional[Callable[[], bool]]) -> subprocess.CompletedProcess:
        assert_no_sapi(argv)  # H3-P0-B: SAPI voices can never reach production output
        if self._execute is not None:
            return self._execute(list(argv))
        proc = subprocess.Popen(list(argv), stdout=subprocess.PIPE, stderr=subprocess.PIPE)
        while True:
            if cancel_check is not None and cancel_check():
                self._terminate(proc)
                raise TtsCancelled("任務已取消（合成期間終止子進程）")
            if proc.poll() is not None:
                out, err = proc.communicate()
                return subprocess.CompletedProcess(list(argv), proc.returncode, out, err)
            time.sleep(0.05)

    @staticmethod
    def _terminate(proc: subprocess.Popen) -> None:
        for method in ("terminate", "kill"):
            try:
                getattr(proc, method)()
                return
            except Exception:  # noqa: BLE001 - 程序可能已退出
                continue

    # -- API ----------------------------------------------------------------
    def submit(self, items: Sequence[Dict[str, Any]], *,
               cancel_check: Optional[Callable[[], bool]] = None) -> List[Dict[str, Any]]:
        """批次合成；整批共用單卡名額，逐條取得/釋放，失敗不影響其他條目。"""
        if not isinstance(items, (list, tuple)):
            raise TypeError("items 必須為 list")
        results: List[Dict[str, Any]] = []
        for index, raw in enumerate(items):
            results.append(self._submit_one(index, raw, cancel_check=cancel_check))
        return results

    def _submit_one(self, index: int, raw: Dict[str, Any], *,
                    cancel_check: Optional[Callable[[], bool]] = None) -> Dict[str, Any]:
        job_id = f"tts-{index}-{int(self._now() * 1000)}"
        created = self._now()
        base: Dict[str, Any] = {
            "id": job_id, "text": (raw or {}).get("text"), "voice_id": (raw or {}).get("voice_id"),
            "lang": (raw or {}).get("lang", DEFAULT_LANG), "speed": (raw or {}).get("speed", 1.0),
            "emo": (raw or {}).get("emo"), "status": "queued", "progress": 0,
            "message": "", "error": None, "out": None,
            "audio_s": 0.0, "gen_s": 0.0, "rtf": 0.0, "created_at": created, "finished_at": None,
        }
        try:
            spec = validate_tts_item(raw)
        except (TypeError, ValueError) as exc:
            base.update(status="error", error=f"TTS_INPUT_INVALID: {exc}")
            return base

        out_path = os.path.join(self.data_dir, "out", f"{job_id}.wav")
        argv = build_tts_command(self.worker, spec["text"], spec["voice_id"], spec["lang"],
                                spec["speed"], spec["emo"], out_path)
        self.acquire_gate(cancel_check)
        started = self._now()
        try:
            base.update(status="running", progress=10, message="IndexTTS 合成中")
            try:
                completed = self._run(argv, cancel_check)
            except TtsCancelled as exc:
                base.update(status="cancelled", error=str(exc), finished_at=self._now())
                raise
            if completed.returncode != 0:
                if self.fallback_to_edge:
                    edge_argv = build_tts_command(self.worker, spec["text"], spec["voice_id"],
                                                  spec["lang"], spec["speed"], spec["emo"],
                                                  out_path, use_edge_fallback=True)
                    completed = self._run(edge_argv, cancel_check)
                if completed.returncode != 0:
                    stderr = (completed.stderr or b"").decode("utf-8", "replace") if \
                        isinstance(completed.stderr, bytes) else str(completed.stderr or "")
                    base.update(status="error", error=f"TTS_FAILED: {stderr.strip()[:300]}",
                                finished_at=self._now())
                    return base
            gen_s = max(0.0, self._now() - started)
            base.update(status="done", progress=100, out=out_path, gen_s=gen_s,
                        finished_at=self._now())
            return base
        finally:
            self.release_gate()

    def cancel(self, job_id: str) -> bool:
        self._cancelled[job_id] = True
        return True


# ---------------------------------------------------------------------------
# ASR
# ---------------------------------------------------------------------------


def select_asr_provider(preferred: Optional[str] = None, *, qwen_ready: bool = False) -> str:
    """依可用性選擇 ASR 提供者（``auto`` → qwen 就緒優先）。"""
    if preferred is None:
        preferred = DEFAULT_ASR_PROVIDER
    if preferred not in ASR_PROVIDERS:
        raise ValueError(f"provider 必須為 {ASR_PROVIDERS} 之一")
    if preferred == "qwen":
        return "qwen"
    if preferred == "whisper":
        return "whisper"
    return "qwen" if qwen_ready else "whisper"


class LocalAsrAdapter:
    """Whisper / Qwen ASR 時間軸抽取接頭（字幕用，輕量後製）。"""

    def __init__(self, *, python_exe: Optional[str] = None, worker: Optional[str] = None,
                 whisper_model: Optional[str] = None, qwen_model: Optional[str] = None,
                 aligner: Optional[str] = None, prompt: Optional[str] = None,
                 provider: Optional[str] = None,
                 execute: Optional[Callable[..., subprocess.CompletedProcess]] = None,
                 now: Optional[Callable[[], float]] = None) -> None:
        self.python_exe = python_exe or sys.executable
        self.worker = worker or os.path.join("backend", "subtitle_worker.py")
        self.whisper_model = whisper_model
        self.qwen_model = qwen_model
        self.aligner = aligner
        self.prompt = prompt
        self.provider = provider or DEFAULT_ASR_PROVIDER
        self._execute = execute
        self._now = now or time.time

    def qwen_ready(self) -> bool:
        """模型目錄存在且含 safetensors 才算就緒（與 ShuZhidaoyan 一致）。"""
        if not self.qwen_model:
            return False
        if not os.path.isdir(self.qwen_model):
            return False
        return any(name.endswith(".safetensors") for name in os.listdir(self.qwen_model))

    def resolve_provider(self) -> str:
        return select_asr_provider(self.provider, qwen_ready=self.qwen_ready())

    def command(self, src: str, out: str, *, lang: str = DEFAULT_LANG) -> List[str]:
        """組出 ASR 命令列（Whisper / Qwen 兩條路徑）。"""
        provider = self.resolve_provider()
        src, out = str(src), str(out)
        if not src:
            raise ValueError("src 不可為空")
        if provider == "qwen":
            if not self.qwen_model:
                raise AsrError("Qwen ASR 需要 qwen_model 路徑")
            argv = [str(self.qwen_model and self.python_exe), "-X", "utf8", self.worker,
                    "asr", "--src", src, "--out", out, "--lang", lang,
                    "--model", self.qwen_model]
            if self.aligner:
                argv += ["--aligner", self.aligner]
            return argv
        if not self.whisper_model:
            raise AsrError("Whisper ASR 需要 whisper_model 路徑")
        argv = [self.python_exe, "-X", "utf8", self.worker,
                "asr", "--src", src, "--out", out, "--lang", lang,
                "--model", self.whisper_model]
        if self.prompt:
            argv += ["--prompt", self.prompt]
        return argv

    def transcribe(self, src: str, out: str, *, lang: str = DEFAULT_LANG,
                   cancel_check: Optional[Callable[[], bool]] = None) -> List[SubtitleCue]:
        """執行 ASR 並回傳標準化 cue 清單（讀 out 檔或 stdout JSON）。"""
        argv = self.command(src, out, lang=lang)
        if self._execute is not None:
            completed = self._execute(argv)
        else:
            completed = subprocess.run(argv, capture_output=True, text=True, timeout=1800)
        if completed.returncode != 0:
            stderr = (completed.stderr or b"").decode("utf-8", "replace") if \
                isinstance(completed.stderr, bytes) else str(completed.stderr or "")
            raise AsrError(f"ASR_FAILED: {stderr.strip()[:300]}")
        payload: Any = None
        if os.path.exists(out):
            with open(out, "r", encoding="utf-8") as handle:
                payload = handle.read()
        else:
            payload = completed.stdout
        return parse_asr_payload(payload)