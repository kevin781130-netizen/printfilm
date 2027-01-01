"""M1 自動分鏡規則引擎（Toonflow 移植，MIT）。

來源：Toonflow tm_shotCoverage.ts／tm_scriptDirector.ts／tm_shotList.ts 之演算法與管理
概念移植，非代碼搬運。純 stdlib、確定性、無 I/O；不改現役路由接線（僅新建模組＋測試）。

五規則（與工單對應）：
1. 三機位覆蓋：全景交代環境→中景跟人→近景看表情→全景收（cutPattern 移植）。
2. 對話正反打：双人全景＋兩台過肩機位，全部放在兩人連線（軸線）同一側，遵守 180° 規則。
3. 180° 軸線守門：運動方向不越軸（相對於軸線的同側性翻轉＝越軸）；機位越軸偵測。
4. 主體自動選取：走動線最長者優先；無人走動時取離注視點最近的站著者。
5. 台詞語速估切點：字數／語速＋標點停頓估秒數，逐句累加生成切點（不受 pace 影響）。

座標系：地面平面 (x, y)，與 schema.py 白模契約一致（z 為高度；本模組僅用二維，
高度以 height_m 標記供下游）。數值慣例沿用來源：秒數無條件進位至小數第二位。
"""
from __future__ import annotations

import math
import re
from dataclasses import dataclass
from typing import Sequence

EPS = 1e-9
MIN_LINE_SECONDS = 0.72
DEFAULT_ACTION_SECONDS = 3.0
WALK_THRESHOLD_M = 0.5
CHARS_PER_SECOND = 5.0
MIN_DURATION_SEC = 10.0
MAX_DURATION_SEC = 400.0

# 全景→中景→近景→中景 循環（來源 cutPattern）；短片（<15s）按比例切一輪：
# 全景0.3→中景0.3→近景0.25→全景0.15（收尾回全景）。
COVERAGE_PATTERN: tuple[tuple[int, float], ...] = ((0, 4.0), (1, 4.0), (2, 3.0), (1, 4.0))
SHORT_COVERAGE_SHARES: tuple[tuple[int, float], ...] = ((0, 0.3), (1, 0.3), (2, 0.25), (0, 0.15))


class ShotPlanningError(ValueError):
    """穩定錯誤碼（CODE: message）；呼叫端可映射為 HTTP/MCP 錯誤。"""


@dataclass(frozen=True)
class Vec2:
    x: float
    y: float

    def __add__(self, other: "Vec2") -> "Vec2":
        return Vec2(self.x + other.x, self.y + other.y)

    def __sub__(self, other: "Vec2") -> "Vec2":
        return Vec2(self.x - other.x, self.y - other.y)

    def scale(self, k: float) -> "Vec2":
        return Vec2(self.x * k, self.y * k)

    def length(self) -> float:
        return math.hypot(self.x, self.y)


@dataclass(frozen=True)
class Actor:
    id: str
    position: Vec2
    path: tuple[Vec2, ...] = ()  # 走動線（含目前站位）；空＝站著
    heading: Vec2 | None = None  # 显式行进方向；None 时由走動線最長段推定


@dataclass(frozen=True)
class DialogueLine:
    speaker: int  # -1＝動作說明（△／▲開頭）或旁白
    text: str
    label: str | None = None
    seconds: float | None = None  # 指定秒數（方向指示）優先於語速估算


@dataclass(frozen=True)
class CameraSetup:
    name: str
    position: Vec2
    target: Vec2
    focal_mm: float
    height_m: float = 1.6


@dataclass(frozen=True)
class ShotSegment:
    camera: int  # 機位索引（0＝全景／双人，1..＝中景／近景／過肩）
    start: float
    end: float
    note: str = ""


@dataclass(frozen=True)
class ShotPlan:
    cameras: list[CameraSetup]
    segments: list[ShotSegment]
    primary_subject: str | None
    axis_crossings: list[int]


def _round(value: float) -> float:
    return round(value * 100) / 100


def _unit(v: Vec2) -> Vec2:
    length = v.length()
    return v.scale(1.0 / length) if length > EPS else Vec2(0.0, 0.0)


def side_sign(point: Vec2, a: Vec2, b: Vec2) -> float:
    """點相對於軸線 a→b 的帶號叉積（>0＝左側、<0＝右側；未正規化）。"""
    return (b.x - a.x) * (point.y - a.y) - (b.y - a.y) * (point.x - a.x)


# ---- 規則 5：台詞語速估切點 ----

_PAUSE_RE = re.compile(r"[，、,；;。！？.!?…—]+")


def _count_tokens(line: str) -> int:
    """Token count: consecutive Latin letters count as one word; other letters and digits each count as one (punctuation and whitespace are not counted)."""
    count = 0
    i = 0
    n = len(line)
    while i < n:
        ch = line[i]
        if ch.isascii() and ch.isalpha():
            j = i + 1
            while j < n and line[j].isascii() and line[j].isalpha():
                j += 1
            count += 1
            i = j
        elif ch.isalnum():
            count += 1
            i += 1
        else:
            i += 1
    return count


def estimate_line_seconds(text: str) -> float:
    """語速估時：英文字詞計 1、其餘字元各計 1；標點加實際停頓（省略號／破折號 0.32、
    句號類 0.2、逗號類 0.1；行尾標點不計）；下限 0.72 秒。移植自 estimateLineSeconds。"""
    line = text.strip()
    count = _count_tokens(line)
    pause = 0.0
    for hit in _PAUSE_RE.finditer(line):
        if hit.end() == len(line):
            continue
        chunk = hit.group(0)
        if "…" in chunk or "—" in chunk:
            pause += 0.32
        elif re.search(r"[。！？.!?]", chunk):
            pause += 0.2
        else:
            pause += 0.1
    return max(MIN_LINE_SECONDS, _round(0.22 + count / CHARS_PER_SECOND + pause))


def estimate_dialogue_seconds(lines: Sequence[DialogueLine]) -> float:
    """整段台詞（含動作行）的總估時，供未指定 duration 時使用。"""
    total = 0.0
    for line in lines:
        total += _line_seconds(line)
    return _round(total)


def _line_seconds(line: DialogueLine) -> float:
    if line.seconds is not None and line.seconds > 0.3:
        return line.seconds
    action = line.speaker < 0 or line.text.startswith(("△", "▲"))
    if action:
        body = line.text.lstrip("△▲").strip()
        return estimate_line_seconds(body) if body else DEFAULT_ACTION_SECONDS
    return estimate_line_seconds(line.text)


# ---- 規則 4：主體自動選取 ----

def path_length(path: Sequence[Vec2]) -> float:
    return sum(math.hypot(path[i].x - path[i - 1].x, path[i].y - path[i - 1].y) for i in range(1, len(path)))


def actor_heading(actor: Actor) -> Vec2 | None:
    """行進方向＝走動線最長一段的方向（來源 subjectOf：取最長 leg 正規化；≤0.01m 不判）。"""
    if actor.heading is not None:
        return actor.heading
    best: Vec2 | None = None
    longest = 0.0
    for i in range(1, len(actor.path)):
        leg = actor.path[i] - actor.path[i - 1]
        size = leg.length()
        if size > longest:
            longest, best = size, leg
    if best is None or longest <= 0.01:
        return None
    return _unit(best)


def pick_primary_subject(actors: Sequence[Actor], focus: Vec2 | None = None) -> Actor | None:
    """自動挑主體：走動線最長者優先（>0.5m；同長取先序）；無人走動時取離 focus 最近的站著者。"""
    if not actors:
        return None
    ranked = sorted(enumerate(actors), key=lambda item: (-path_length(item[1].path), item[0]))
    if path_length(ranked[0][1].path) > WALK_THRESHOLD_M:
        return ranked[0][1]
    if focus is None:
        return None
    standing = sorted(
        enumerate(actors),
        key=lambda item: (math.hypot(item[1].position.x - focus.x, item[1].position.y - focus.y), item[0]),
    )
    return standing[0][1]


# ---- 規則 1＋3：三機位覆蓋（全景→中景→近景→全景收）與越軸守門 ----

def _side_direction(focus: Vec2, toward: Vec2, degrees: float) -> Vec2:
    """從 focus 朝 toward 的方向旋轉 degrees 度（水平面）。"""
    d = toward - focus
    length = d.length() or 1.0
    angle = math.atan2(d.x / length, d.y / length) + degrees * math.pi / 180.0
    return Vec2(math.sin(angle), math.cos(angle))


def three_camera_setup(
    subject: Actor,
    wide_position: Vec2,
    wide_target: Vec2 | None = None,
    duration: float = 15.0,
    pace: float = 1.0,
) -> tuple[list[CameraSetup], list[ShotSegment]]:
    """三機位覆蓋：全景（沿用視點）→中景跟拍（5m、35mm、略俯）→近景（2.6m、60mm、近眼高）。

    180° 守門（來源 createShotCoverage）：中景、近景與全景機位放在主體行進線同一側，
    切鏡時人在畫面裡的走向不反過來；全景差不多順著行進線看（橫向太小）時不強制。
    """
    focus = Vec2(subject.position.x, subject.position.y)
    target = wide_target if wide_target is not None else focus
    heading = actor_heading(subject)
    wide = Vec2(wide_position.x, wide_position.y)
    inward = 1
    if heading is not None:
        to_center = target - focus
        inward = 1 if heading.x * to_center.y - heading.y * to_center.x >= 0 else -1
        w = wide - focus
        lateral = abs(heading.x * w.y - heading.y * w.x)
        sw = side_sign(wide, focus, focus + heading)
        wide_side = 1 if sw > 0 else (-1 if sw < 0 else 0)
        if lateral > max(1.5, w.length() * 0.25) and wide_side != 0:
            probe = _side_direction(focus, focus + heading, -20.0 * inward)
            sp = side_sign(probe, focus, focus + heading)
            probe_side = 1 if sp > 0 else (-1 if sp < 0 else 0)
            if probe_side != wide_side:
                inward = -inward
    ahead = focus + heading if heading is not None else wide
    if heading is not None:
        medium_dir = _side_direction(focus, ahead, -20.0 * inward)
        close_dir = _side_direction(focus, ahead, -10.0 * inward)
    else:
        medium_dir = _side_direction(focus, ahead, 28.0)
        close_dir = _side_direction(focus, ahead, -32.0)
    cameras = [
        CameraSetup("全景", wide, target, 28.0, height_m=1.6),
        CameraSetup("中景跟拍", focus + medium_dir.scale(5.0), focus, 35.0, height_m=2.6),
        CameraSetup("近景", focus + close_dir.scale(2.6), focus, 60.0, height_m=1.85),
    ]
    return cameras, coverage_segments(duration, pace)


def coverage_segments(duration: float, pace: float = 1.0) -> list[ShotSegment]:
    """機位時段表：全景→中景→近景→（中景）→全景收；段首尾相接不重疊。

    <15s 按比例切一輪；≥15s 用 cutPattern×pace 循環；結尾剩不到 2s 併入前一段；
    結尾強制回到全景（最後一段≥4s 則拆出 2.5s 全景收尾）。
    """
    duration = max(MIN_DURATION_SEC, min(MAX_DURATION_SEC, duration))
    segments: list[ShotSegment] = []
    if duration < 15.0:
        time = 0.0
        for camera, share in SHORT_COVERAGE_SHARES:
            end = duration if (camera == 0 and time > 0) else _round(time + duration * share)
            segments.append(ShotSegment(camera, _round(time), _round(end)))
            time = end
        return segments
    time = 0.0
    index = 0
    while time < duration - 0.001:
        camera, seconds = COVERAGE_PATTERN[index % len(COVERAGE_PATTERN)]
        end = min(duration, _round(time + seconds * pace))
        if duration - end < 2.0 and end < duration:
            segments.append(ShotSegment(camera, _round(time), _round(duration)))
            break
        segments.append(ShotSegment(camera, _round(time), _round(end)))
        time = end
        index += 1
    last = segments[-1]
    if last.camera != 0 and last.end - last.start >= 4.0:
        split = _round(last.end - 2.5)
        segments[-1] = ShotSegment(last.camera, last.start, split)
        segments.append(ShotSegment(0, split, last.end))
    else:
        segments[-1] = ShotSegment(0, last.start, last.end)
    return segments


# ---- 規則 2＋3：對話正反打（两人轴线一侧）与轴線守門 ----

def dialogue_cameras(a: Actor, b: Actor, view_position: Vec2 | None = None) -> list[CameraSetup]:
    """对话戏正反打：双人全景＋两台过肩（在一人肩後 0.9m、往機位側偏 0.55m、看對方臉），
    全部放在两人连线（轴线）同一侧（取当前视点所在一侧），遵守 180° 规则。
    两人同向行走（walk and talk，heading 点积>0.6）时机位改放前进方向一侧。"""
    fa, fb = a.position, b.position
    axis = _unit(fb - fa)
    distance = (fb - fa).length() or 1.0
    middle = Vec2((fa.x + fb.x) / 2.0, (fa.y + fb.y) / 2.0)
    normal = Vec2(-axis.y, axis.x)
    if view_position is not None:
        if normal.x * (view_position.x - middle.x) + normal.y * (view_position.y - middle.y) < 0:
            normal = normal.scale(-1.0)
    ha, hb = actor_heading(a), actor_heading(b)
    walking = ha is not None and hb is not None and ha.x * hb.x + ha.y * hb.y > 0.6
    if walking:
        lead = ha + hb
        if normal.x * lead.x + normal.y * lead.y < 0:
            normal = normal.scale(-1.0)
    back = max(3.5, distance * 1.4)
    two = CameraSetup("双人跟拍" if walking else "双人全景", middle + normal.scale(back), middle, 30.0, height_m=1.9)

    def over(frm: Vec2, to: Vec2, sign: float) -> CameraSetup:
        pos = frm - axis.scale(sign * 0.9) + normal.scale(0.55)
        return CameraSetup("過肩", pos, to, 45.0, height_m=1.65)

    over_b = over(fa, fb, 1.0)  # 在 A 肩後拍 B（speaker B＝機位 2）
    over_a = over(fb, fa, -1.0)  # 在 B 肩後拍 A（speaker A＝機位 1）
    return [two, over_a, over_b]


def dialogue_segments(lines: Sequence[DialogueLine], pace: float = 1.0) -> list[ShotSegment]:
    """台词切点：speaker→機位＝speaker+1（0＝双人全景；-1 動作行→0）；
    每句秒數＝語速估算（不受 pace 影響，移植語意）；逐句累加生成首尾相接切點。"""
    segments: list[ShotSegment] = []
    time = 0.0
    for line in lines:
        seconds = _line_seconds(line)
        action = line.speaker < 0 or line.text.startswith(("△", "▲"))
        camera = 0 if action else line.speaker + 1
        end = _round(time + seconds)
        note = (line.label + "：" + line.text) if line.label else line.text
        segments.append(ShotSegment(camera, _round(time), end, note=note[:500]))
        time = end
    return segments


def motion_crosses_axis(prev: Vec2, curr: Vec2, a: Vec2, b: Vec2) -> bool:
    """运动方向越轴判定：prev／curr 相对轴线 a-b 的同侧性翻转（两者皆非零）即越轴。"""
    s1 = side_sign(prev, a, b)
    s2 = side_sign(curr, a, b)
    if abs(s1) < EPS or abs(s2) < EPS:
        return False
    return (s1 > 0) != (s2 > 0)


def find_axis_crossings(
    cameras: Sequence[CameraSetup],
    segments: Sequence[ShotSegment],
    a: Vec2,
    b: Vec2,
    tol: float = 0.3,
) -> list[int]:
    """180° 守門：按段序檢查機位位置相對於軸線 a-b 的側符；相鄰段翻轉即記錄該段序號（1 起）。
    |側符|<tol 的机位（差不多在軸線上）不計。移植自 findAxisCrossings 核心。"""
    crossings: list[int] = []
    last_side = 0
    for index, segment in enumerate(segments, start=1):
        if segment.camera >= len(cameras):
            continue
        d = side_sign(cameras[segment.camera].position, a, b)
        if abs(d) < tol:
            continue
        side = 1 if d > 0 else -1
        if last_side and side != last_side:
            crossings.append(index)
        last_side = side
    return crossings


# ---- 主入口 ----

def plan_storyboard(
    actors: Sequence[Actor],
    lines: Sequence[DialogueLine] | None = None,
    view_position: Vec2 | None = None,
    view_target: Vec2 | None = None,
    duration: float | None = None,
    pace: float = 1.0,
) -> ShotPlan:
    """一鍵分鏡主入口（移植 applySceneCoverage 決策，不含文檔 I/O）：

    - 無角色→EMPTY_CAST。
    - 恰好两人且有台詞→对话正反打（机位全在轴线一侧）＋台词切点。
    - 其餘→自動挑主體（走動線最長者优先）＋三機位覆蓋。
    - 全部输出过 180° 轴线守门，回传越轴段号。
    """
    if not actors:
        raise ShotPlanningError("EMPTY_CAST: 沒有角色可分鏡")
    dialogue = list(lines or [])
    if len(actors) == 2 and dialogue:
        a, b = actors[0], actors[1]
        cameras = dialogue_cameras(a, b, view_position)
        segments = dialogue_segments(dialogue, pace)
        crossings = find_axis_crossings(cameras, segments, a.position, b.position)
        return ShotPlan(cameras, segments, None, crossings)
    subject = pick_primary_subject(actors, view_target)
    if subject is None:
        raise ShotPlanningError("NO_SUBJECT: 無法決定主體（無走動線且無注視點）")
    heading = actor_heading(subject)
    if view_position is not None:
        wide_position = Vec2(view_position.x, view_position.y)
    elif heading is not None:
        wide_position = subject.position - heading.scale(6.0)
    else:
        wide_position = subject.position + Vec2(0.0, -6.0)
    wide_target = view_target if view_target is not None else subject.position
    total = estimate_dialogue_seconds(dialogue) if dialogue else 15.0
    duration_use = duration if duration is not None else total
    cameras, segments = three_camera_setup(subject, wide_position, wide_target, duration_use, pace)
    if heading is not None and len(subject.path) >= 2:
        crossings = find_axis_crossings(cameras, segments, subject.path[0], subject.path[-1])
    else:
        crossings = []
    return ShotPlan(cameras, segments, subject.id, crossings)
