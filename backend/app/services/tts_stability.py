"""模型解耦 A｜TTS 穩定性：切短句 → 合成 → ASR 回讀比對 → 不合格重試／切換備援引擎（純 stdlib）。

合成與 ASR 皆為注入的 callable（本模組不載入任何模型、不動 GPU）。
每個引擎在嘗試前都過 :func:`assert_production_tts_allowed`（SAPI 與未啟用引擎永遠拒絕）。
全部引擎都失敗 → ``TtsStabilityError``，且不留下任何不合格音檔。
"""
from __future__ import annotations

import re
import shutil
import tempfile
import unicodedata
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable, Sequence

from app.services.tts_engine_registry import TtsEngineRegistry
from app.services.tts_production_gate import TtsGateError, assert_production_tts_allowed

Synth = Callable[[str, str, Path], Any]  # (engine_id, sentence, out_path) -> None（產出寫入 out_path）
Asr = Callable[[Path], str]

_SPLIT_RE = re.compile(r"(?<=[。！？!?；;…\n])")
_SOFT_RE = re.compile(r"(?<=[，、,：:])")
MAX_SENTENCES = 200
MAX_RETRIES_CAP = 5


class TtsStabilityError(ValueError):
    def __init__(self, code: str, message: str) -> None:
        super().__init__(f"{code}: {message}")
        self.code = code


def split_sentences(text: Any, max_chars: int = 30) -> list[str]:
    """依句末標點切句，過長再依逗號、最後硬切；空白句丟棄。"""
    if type(text) is not str or not text.strip():
        raise TtsStabilityError("TTS_TEXT_EMPTY", "text must be a non-empty string")
    if type(max_chars) is not int or not 4 <= max_chars <= 200:
        raise TtsStabilityError("TTS_MAX_CHARS_INVALID", "max_chars must be int in [4, 200]")
    out: list[str] = []
    for hard in _SPLIT_RE.split(text):
        hard = hard.strip()
        if not hard:
            continue
        pieces = [hard] if len(hard) <= max_chars else [p for p in _SOFT_RE.split(hard) if p.strip()]
        for piece in pieces:
            piece = piece.strip()
            while len(piece) > max_chars:
                out.append(piece[:max_chars])
                piece = piece[max_chars:].strip()
            if piece:
                out.append(piece)
    out = [sentence for sentence in out if _norm(sentence)]
    if not out:
        raise TtsStabilityError("TTS_TEXT_EMPTY", "no speakable sentence")
    if len(out) > MAX_SENTENCES:
        raise TtsStabilityError("TTS_TEXT_TOO_LONG", f"more than {MAX_SENTENCES} sentences")
    return out


def _norm(s: str) -> str:
    return "".join(ch for ch in unicodedata.normalize("NFKC", s).lower() if ch.isalnum())


def char_error_rate(reference: str, hypothesis: str) -> float:
    """字元錯誤率（Levenshtein／參考長度）；參考為空時，假設也須為空。"""
    ref, hyp = _norm(reference), _norm(hypothesis)
    if not ref:
        return 0.0 if not hyp else 1.0
    prev = list(range(len(hyp) + 1))
    for i, rc in enumerate(ref, 1):
        cur = [i]
        for j, hc in enumerate(hyp, 1):
            cur.append(min(prev[j] + 1, cur[j - 1] + 1, prev[j - 1] + (rc != hc)))
        prev = cur
    return prev[-1] / len(ref)


@dataclass(frozen=True)
class SentenceResult:
    index: int
    text: str
    engine: str
    attempts: int
    cer: float
    path: Path


def synthesize_verified(
    text: str,
    *,
    engines: Sequence[str],
    synth: Synth,
    asr: Asr,
    out_dir: str | Path,
    registry: TtsEngineRegistry | None = None,
    max_chars: int = 30,
    max_cer: float = 0.10,
    max_retries: int = 2,
) -> list[SentenceResult]:
    """逐句合成並以 ASR 回讀驗證；每句依序嘗試 ``engines``，各引擎最多 ``max_retries+1`` 次。"""
    if not isinstance(engines, (list, tuple)) or not engines or len(engines) > 5:
        raise TtsStabilityError("TTS_ENGINES_INVALID", "engines must be a list of 1..5 ids")
    if not callable(synth) or not callable(asr):
        raise TtsStabilityError("TTS_RUNNER_UNCONFIGURED", "synth and asr must be callable")
    if type(max_retries) is not int or not 0 <= max_retries <= MAX_RETRIES_CAP:
        raise TtsStabilityError("TTS_RETRIES_INVALID", f"max_retries must be int in [0, {MAX_RETRIES_CAP}]")
    if type(max_cer) not in (int, float) or isinstance(max_cer, bool) or not 0.0 <= float(max_cer) <= 0.5 or max_cer != max_cer:
        raise TtsStabilityError("TTS_CER_INVALID", "max_cer must be a finite number in [0, 0.5]")
    for eid in engines:  # 先全部驗證，避免跑到一半才發現引擎不合法
        try:
            assert_production_tts_allowed(eid, registry=registry)
        except TtsGateError as exc:
            raise TtsStabilityError(exc.code, f"engine {eid!r} rejected") from exc
    sentences = split_sentences(text, max_chars)
    out_p = Path(out_dir)
    if not out_p.is_dir():
        raise TtsStabilityError("TTS_OUT_DIR_MISSING", "out_dir must be an existing directory")

    results: list[SentenceResult] = []
    sentence_dir = Path(tempfile.mkdtemp(prefix=".tts-sentences-", dir=out_p))
    try:
        for idx, sentence in enumerate(sentences):
            attempts = 0
            best_cer = 1.0
            done = False
            for eid in engines:
                for _ in range(max_retries + 1):
                    attempts += 1
                    wav = sentence_dir / f"s{idx:03d}.wav"
                    wav.unlink(missing_ok=True)
                    try:
                        synth(eid, sentence, wav)
                        if not wav.is_file() or wav.stat().st_size == 0:
                            raise OSError("empty output")
                        heard = asr(wav)
                        cer = char_error_rate(sentence, heard if isinstance(heard, str) else "")
                    except Exception:  # noqa: BLE001 — 任何 runner 失敗都算一次失敗嘗試
                        wav.unlink(missing_ok=True)
                        continue
                    best_cer = min(best_cer, cer)
                    if cer <= float(max_cer):
                        results.append(SentenceResult(idx, sentence, eid, attempts, cer, wav))
                        done = True
                        break
                    wav.unlink(missing_ok=True)
                if done:
                    break
            if not done:
                raise TtsStabilityError(
                    "TTS_UNSTABLE_ALL_ENGINES_FAILED",
                    f"sentence {idx} failed on all engines (best CER {best_cer:.2f}, {attempts} attempts)",
                )
    except BaseException:
        shutil.rmtree(sentence_dir, ignore_errors=True)
        raise
    return results
