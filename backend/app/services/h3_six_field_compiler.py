"""H3-REF2VA-B2｜官方 Ref2VA 六欄位提示詞編譯器 ＋ fail-closed 預檢 lint（純 stdlib）。

對齊官方 ``h3-prompt-writing``（full-reference 模式）與本機 ``h3_ref2va_rules.txt`` /
``h3_drama_skill.md``：輸出嚴格順序

    subject_definitions → summary → retention_analysis → detailed_description
    → overall_soundscape → non_diegetic_music

* :func:`compile_six_field_prompt`：由結構化 spec 確定性編出六欄位英文提示詞，編完必過 lint。
* :func:`lint_six_field_prompt`：任何違規拋 :class:`SixFieldError`（帶 ``code``），不回傳半成品。

lint 規則：總長 ≤ 7,000；六欄位齊備且順序/唯一；標籤 ``<Subject|Picture|Video|Audio N>``
全篇一致（後文引用的標籤必須在 subject_definitions 以行首定義）且不超官方槽位上限；
retention_analysis 禁 Speaker ID 且用合法保留標記；場景 Subject 禁 Speaker ID；Speaker ID
依首次發聲順序；禁洩漏中文內部標記（如 ``[单角色]``）；禁負面提示語句；``[Shot N]`` 連號且
後續鏡帶 ``At MM:SS.mmm`` 遞增時間戳。本模組不觸碰檔案、網路或 GPU。
"""
from __future__ import annotations

import re
from collections.abc import Mapping, Sequence
from typing import Any

FIELDS = (
    "subject_definitions",
    "summary",
    "retention_analysis",
    "detailed_description",
    "overall_soundscape",
    "non_diegetic_music",
)
MAX_PROMPT_CHARS = 7000
MAX_PICTURES, MAX_VIDEOS, MAX_AUDIOS = 9, 3, 3
MAX_SUBJECTS = 12

VISUAL_MARKERS = ("fully_preserved", "partially_preserved", "attribute_transfer", "weak_reference")
AUDIO_MARKERS = ("fully_copy", "partially_copy", "reference", "weak_reference")
TASK_TYPES = (
    "keyframe completion", "reference generation", "video editing",
    "video continuation", "audio reuse", "audio reference",
)
SUBJECT_KINDS = {"character", "singer", "presenter", "speaker", "environment", "scene", "object"}
SCENE_KINDS = {"environment", "scene"}

_LABEL_RE = re.compile(r"<(Subject|Picture|Video|Audio) (\d{1,2})>")
_LINE_DEF_RE = re.compile(r"^<(Subject|Picture|Video|Audio) (\d{1,2})>", re.M)
_FIELD_RE = re.compile("^(" + "|".join(FIELDS) + r"):[ \t]*", re.M)
_SPEAKER_RE = re.compile(r"\(S(\d{1,2})(?:,S\d{1,2})*\)")
_D_RE = re.compile(r"<d>.*?</d>", re.S)
_CJK_BRACKET_RE = re.compile(r"\[[^\[\]]*[㐀-鿿豈-﫿][^\[\]]*\]")
_SHOT_RE = re.compile(r"\[Shot (\d{1,2})\]([^\n\[]{0,16})")
_TS_RE = re.compile(r"^ At (\d{2}):([0-5]\d)\.(\d{3}),")
_NEGATIVE_RES = tuple(re.compile(p, re.I) for p in (
    r"negative[\s_-]*prompt", r"\b(?:avoid|forbid(?:den)?|prohibit(?:ed)?|ban(?:ned)?)\b",
    r"\bdo not\b", r"\bdon'?t\b", r"\bmust not\b", r"\bnever\b",
    r"\bno\s+(?:blur\w*|distort\w*|watermark\w*|text\w*|subtitle\w*|caption\w*|deform\w*|extra\w*|artifact\w*|"
    r"low[\s-]*quality|bad\w*|noise\w*|grain\w*|flicker\w*|jitter\w*|glitch\w*|ugly|mutat\w*|disfigur\w*)\b",
    r"\b(?:worst|low)[\s-]*quality\b", r"\bbad anatomy\b", r"\bextra (?:fingers|limbs)\b",
))


class SixFieldError(ValueError):
    def __init__(self, code: str, message: str) -> None:
        super().__init__(f"{code}: {message}")
        self.code = code


def _fail(code: str, message: str) -> None:
    raise SixFieldError(code, message)


def _split_fields(text: str) -> dict[str, str]:
    marks = list(_FIELD_RE.finditer(text))
    names = [m.group(1) for m in marks]
    if tuple(names) != FIELDS:
        missing = [f for f in FIELDS if f not in names]
        code = "FIELD_MISSING" if missing else "FIELD_ORDER_OR_DUPLICATE"
        _fail(code, f"expected {list(FIELDS)} in order, got {names}")
    if text[: marks[0].start()].strip():
        _fail("TEXT_BEFORE_FIRST_FIELD", "content precedes subject_definitions")
    out: dict[str, str] = {}
    for i, m in enumerate(marks):
        end = marks[i + 1].start() if i + 1 < len(marks) else len(text)
        body = text[m.end():end].strip()
        if not body:
            _fail("FIELD_EMPTY", f"{m.group(1)} is empty")
        out[m.group(1)] = body
    return out


def _mask_dialogue(s: str) -> str:
    return _D_RE.sub("<d></d>", s)


def lint_six_field_prompt(
    prompt: Any,
    *,
    picture_count: int | None = None,
    video_count: int | None = None,
    audio_count: int | None = None,
) -> dict[str, Any]:
    """通過回傳 ``{"ok": True, ...}``；任何違規拋 :class:`SixFieldError`。"""
    if type(prompt) is not str:
        _fail("PROMPT_NOT_STRING", "prompt must be str")
    if "\r" in prompt or "\x00" in prompt:
        _fail("PROMPT_BAD_CHARS", "CR/NUL not allowed (LF only)")
    if len(prompt) > MAX_PROMPT_CHARS:
        _fail("PROMPT_TOO_LONG", f"{len(prompt)} > {MAX_PROMPT_CHARS}")
    fields = _split_fields(prompt)
    caps = {"Picture": MAX_PICTURES if picture_count is None else picture_count,
            "Video": MAX_VIDEOS if video_count is None else video_count,
            "Audio": MAX_AUDIOS if audio_count is None else audio_count,
            "Subject": MAX_SUBJECTS}

    # --- labels ---------------------------------------------------------------
    defined = {(k, int(n)) for k, n in _LINE_DEF_RE.findall(fields["subject_definitions"])}
    if not defined:
        _fail("NO_DEFINITIONS", "subject_definitions defines no <Label N> at line start")
    seen_lines = [(k, int(n)) for k, n in _LINE_DEF_RE.findall(fields["subject_definitions"])]
    if len(seen_lines) != len(defined):
        _fail("LABEL_DUPLICATE_DEFINITION", "a label is defined twice")
    for kind, n in re.findall(_LABEL_RE, prompt):
        n = int(n)
        if n < 1 or n > caps[kind]:
            _fail("LABEL_OUT_OF_RANGE", f"<{kind} {n}> outside 1..{caps[kind]}")
    for name in FIELDS[1:]:
        for kind, n in re.findall(_LABEL_RE, fields[name]):
            if (kind, int(n)) not in defined:
                _fail("LABEL_UNDEFINED", f"<{kind} {n}> used in {name} but not defined")
    retention_body = fields["retention_analysis"]
    usage = fields["summary"] + "\n" + fields["detailed_description"]
    for kind, n in sorted(defined):
        tag = f"<{kind} {n}>"
        if tag not in retention_body:
            _fail("LABEL_NOT_RETAINED", f"{tag} has no retention_analysis line")
        if tag not in usage:
            _fail("LABEL_UNUSED", f"{tag} is defined but never used in summary/detailed_description")

    # --- retention_analysis ----------------------------------------------------
    if _SPEAKER_RE.search(retention_body):
        _fail("RETENTION_HAS_SPEAKER_ID", "retention_analysis must not contain Speaker IDs")
    for line in retention_body.splitlines():
        m = _LINE_DEF_RE.match(line.strip())
        if not m:
            _fail("RETENTION_LINE_MALFORMED", f"line does not start with a label: {line[:60]!r}")
        allowed = AUDIO_MARKERS if m.group(1) == "Audio" else VISUAL_MARKERS
        if not any(re.search(rf"\b{mk}\b", line) for mk in allowed):
            _fail("RETENTION_MARKER_INVALID", f"<{m.group(1)} {m.group(2)}> lacks a valid relationship marker")

    # --- scene subjects cannot speak ------------------------------------------
    for line in fields["subject_definitions"].splitlines():
        if re.match(r"^<Subject \d+>", line) and re.search(r"\b(?:environment|scene)\b", line) \
                and not re.search(r"\b(?:character|singer|presenter|speaker)\b", line) and _SPEAKER_RE.search(line):
            _fail("SCENE_SUBJECT_HAS_SPEAKER_ID", "environment/scene Subject must not carry a Speaker ID")

    # --- internal markers / negatives (dialogue and visible text masked) ------
    masked = _mask_dialogue(prompt)
    if _CJK_BRACKET_RE.search(masked):
        _fail("INTERNAL_MARKER_LEAK", "bracketed Chinese internal marker leaked into the prompt")
    for name, body in fields.items():
        for rx in _NEGATIVE_RES:
            if rx.search(_mask_dialogue(body)):
                _fail("NEGATIVE_PROMPT_LANGUAGE", f"negative/prohibition wording in {name}: {rx.pattern[:30]}")

    # --- shots -----------------------------------------------------------------
    detail = _mask_dialogue(fields["detailed_description"])
    shots = list(_SHOT_RE.finditer(detail))
    if not shots:
        _fail("NO_SHOTS", "detailed_description has no [Shot N]")
    last_t = -1
    for i, m in enumerate(shots, start=1):
        if int(m.group(1)) != i:
            _fail("SHOT_NUMBERING", f"expected [Shot {i}], got [Shot {m.group(1)}]")
        if i == 1:
            continue
        ts = _TS_RE.match(m.group(2))
        if not ts:
            _fail("SHOT_TIMESTAMP_MISSING", f"[Shot {i}] must be followed by 'At MM:SS.mmm,'")
        t = int(ts.group(1)) * 60000 + int(ts.group(2)) * 1000 + int(ts.group(3))
        if t <= last_t:
            _fail("SHOT_TIMESTAMP_NOT_INCREASING", f"[Shot {i}] timestamp does not increase")
        last_t = t

    # --- speaker IDs in first-vocal order -------------------------------------
    order: list[int] = []
    for m in _SPEAKER_RE.finditer(detail):
        for sid in re.findall(r"S(\d{1,2})", m.group(0)):
            if int(sid) not in order:
                order.append(int(sid))
    if order and order != list(range(1, len(order) + 1)):
        _fail("SPEAKER_ID_ORDER", f"speaker IDs must be S1..Sn in first-vocal order, got {order}")
    return {"ok": True, "chars": len(prompt), "labels": sorted(f"{k} {n}" for k, n in defined), "shots": len(shots)}


# ----------------------------------------------------------------------------
# compiler
# ----------------------------------------------------------------------------
def _text(value: Any, name: str, *, max_len: int = 1200) -> str:
    if type(value) is not str or not value.strip():
        _fail("SPEC_INVALID", f"{name} must be a non-empty string")
    v = value.strip()
    if len(v) > max_len or "\r" in v or "\x00" in v:
        _fail("SPEC_INVALID", f"{name} too long or has bad chars")
    for m in _FIELD_RE.finditer(v):
        _fail("SPEC_INVALID", f"{name} contains a field header {m.group(1)!r}")
    return v


def _num(value: Any, name: str, hi: int) -> int:
    if type(value) is not int or not 1 <= value <= hi:
        _fail("SPEC_INVALID", f"{name} must be an int in 1..{hi}")
    return value


def _seq(spec: Mapping[str, Any], key: str, required: bool = False) -> list[Mapping[str, Any]]:
    v = spec.get(key, [])
    if not isinstance(v, Sequence) or isinstance(v, (str, bytes)):
        _fail("SPEC_INVALID", f"{key} must be a list")
    if required and not v:
        _fail("SPEC_INVALID", f"{key} must not be empty")
    for i, item in enumerate(v):
        if not isinstance(item, Mapping):
            _fail("SPEC_INVALID", f"{key}[{i}] must be a mapping")
    return list(v)


def compile_six_field_prompt(spec: Mapping[str, Any]) -> str:
    """spec → 六欄位英文提示詞（確定性）；編完立即 lint，不過即拋錯。"""
    if not isinstance(spec, Mapping):
        _fail("SPEC_INVALID", "spec must be a mapping")
    subjects = _seq(spec, "subjects", required=True)
    pictures = _seq(spec, "pictures")
    videos = _seq(spec, "videos")
    audios = _seq(spec, "audios")
    shots = _seq(spec, "shots", required=True)
    def_lines: list[str] = []
    ret_lines: list[str] = []
    used: set[tuple[str, int]] = set()

    def claim(kind: str, n: int) -> None:
        if (kind, n) in used:
            _fail("SPEC_INVALID", f"duplicate <{kind} {n}>")
        used.add((kind, n))

    for s in subjects:
        n = _num(s.get("n"), "subject.n", MAX_SUBJECTS)
        claim("Subject", n)
        kind = s.get("kind")
        if kind not in SUBJECT_KINDS:
            _fail("SPEC_INVALID", f"subject.kind must be one of {sorted(SUBJECT_KINDS)}")
        desc = _text(s.get("description"), "subject.description")
        src = s.get("source_picture")
        src_txt = f" from <Picture {_num(src, 'subject.source_picture', MAX_PICTURES)}>" if src is not None else ""
        spk = s.get("speaker")
        if spk is not None:
            if kind in SCENE_KINDS or not (type(spk) is str and re.fullmatch(r"S\d{1,2}", spk)):
                _fail("SPEC_INVALID", "speaker must be 'Sx' and only on non-scene subjects")
        spk_txt = f" ({spk})" if spk else ""
        article = "an" if kind[0] in "aeiou" else "a"
        def_lines.append(f"<Subject {n}>{spk_txt} is {article} {kind}{src_txt}: {desc}")
        rel = s.get("relation", "fully_preserved")
        if rel not in VISUAL_MARKERS:
            _fail("SPEC_INVALID", f"subject.relation must be one of {VISUAL_MARKERS}")
        ret_lines.append(f"<Subject {n}>: {rel} - {_text(s.get('retention', 'The referenced appearance is kept unchanged.'), 'retention')}")
    for p in pictures:
        n = _num(p.get("n"), "picture.n", MAX_PICTURES)
        claim("Picture", n)
        def_lines.append(f"<Picture {n}> is {_text(p.get('role'), 'picture.role')}")
        rel = p.get("relation", "fully_preserved")
        if rel not in VISUAL_MARKERS:
            _fail("SPEC_INVALID", "picture.relation invalid")
        ret_lines.append(f"<Picture {n}>: {rel} - {_text(p.get('retention', 'Used as the concrete frame anchor.'), 'retention')}")
    for v in videos:
        n = _num(v.get("n"), "video.n", MAX_VIDEOS)
        claim("Video", n)
        def_lines.append(f"<Video {n}> is {_text(v.get('role'), 'video.role')}")
        rel = v.get("relation", "weak_reference")
        if rel not in VISUAL_MARKERS:
            _fail("SPEC_INVALID", "video.relation invalid")
        ret_lines.append(f"<Video {n}>: {rel} - {_text(v.get('retention', 'Provides structural pacing only.'), 'retention')}")
    for a in audios:
        n = _num(a.get("n"), "audio.n", MAX_AUDIOS)
        claim("Audio", n)
        def_lines.append(f"<Audio {n}> is {_text(a.get('role'), 'audio.role')}")
        rel = a.get("relation", "fully_copy")
        if rel not in AUDIO_MARKERS:
            _fail("SPEC_INVALID", f"audio.relation must be one of {AUDIO_MARKERS}")
        default = (f"<Audio {n}> is reused 1:1 as the target video's complete final audio track."
                   if rel == "fully_copy" else f"<Audio {n}> is referenced for timbre and delivery only.")
        ret_lines.append(f"<Audio {n}>: {rel} - {_text(a.get('retention', default), 'retention')}")

    tasks = spec.get("task_types", ["reference generation"] + (["audio reuse"] if audios else []))
    if not isinstance(tasks, Sequence) or isinstance(tasks, str) or not tasks or len(set(tasks)) != len(tasks) \
            or any(t not in TASK_TYPES for t in tasks):
        _fail("SPEC_INVALID", f"task_types must be unique values from {TASK_TYPES}")
    summary = f"[{' + '.join(tasks)}] {_text(spec.get('summary'), 'summary', max_len=1500)}"

    body: list[str] = [_text(spec.get("style_opening"), "style_opening", max_len=600)]
    for i, sh in enumerate(shots, start=1):
        txt = _text(sh.get("text"), f"shots[{i - 1}].text", max_len=1500)
        if i == 1:
            if sh.get("at") is not None:
                _fail("SPEC_INVALID", "first shot has no timestamp")
            body.append(f"[Shot 1] {txt}")
        else:
            at = sh.get("at")
            if type(at) is not str or not re.fullmatch(r"\d{2}:[0-5]\d\.\d{3}", at):
                _fail("SPEC_INVALID", f"shots[{i - 1}].at must be MM:SS.mmm")
            body.append(f"[Shot {i}] At {at}, {txt}")
    soundscape = _text(spec.get("soundscape", "Only the ambience and physical sounds already present in the supplied audio are retained."), "soundscape")
    default_music = ("Any music already contained in the supplied audio is retained only as part of the reused source signal. "
                     "No additional non-diegetic music is introduced.") if audios else "N/A"
    music = _text(spec.get("music", default_music), "music")

    out = "\n".join([
        "subject_definitions:", *def_lines,
        "summary:", summary,
        "retention_analysis:", *ret_lines,
        "detailed_description:", *body,
        "overall_soundscape:", soundscape,
        "non_diegetic_music:", music,
    ])
    lint_six_field_prompt(out)
    return out
