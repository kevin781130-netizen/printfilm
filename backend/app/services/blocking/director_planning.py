from __future__ import annotations

import hashlib
import json
import math
from dataclasses import dataclass
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, ValidationError

from .schema import FPS, MAX_DURATION_SEC, MAX_KEYFRAMES, validate_spec


class DirectorPlanError(ValueError):
    def __init__(self, code, *, shot_id=None, beat_id=None, field=None):
        self.detail = {"code": code, "shot_id": shot_id, "beat_id": beat_id, "field": field}
        super().__init__(code)


class Strict(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True, allow_inf_nan=False)


class Evidence(Strict):
    scene_id: str
    beat_id: str
    block_id: str
    start: int = Field(ge=0)
    end: int = Field(gt=0)
    quote: str = Field(min_length=1)
    targets: list[str] = Field(min_length=1)
    requires_actor_motion: bool = False


class Entrance(Strict):
    actor_id: str
    start_frame: int = Field(ge=0)
    arrival_frame: int = Field(gt=0)
    origin: list[float] = Field(min_length=3, max_length=3)


class BeatCue(Strict):
    entrance: Entrance | None = None
    beat_id: str
    goal: Literal["establish", "reveal", "react", "escalate", "resolve", "transition"]
    evidence_id: str
    target_id: str
    observable_change: str = Field(min_length=2)
    frame_in_shot: int = Field(ge=0)
    character_ids: list[str]
    primary: bool
    axis_id: str | None
    anchor_a: str | None
    anchor_b: str | None
    expected_side: Literal[-1, 1] | None


class Source(Strict):
    blocks: dict[str, str]
    beats: dict[str, str]  # beat ID -> scene ID
    evidence: dict[str, Evidence]
    anchors: dict[str, dict[str, list[float]]]
    cast_positions: dict[str, dict[str, list[float]]]
    cues: dict[str, BeatCue] = Field(default_factory=dict)
    props: dict[str, dict[str, dict]] = Field(default_factory=dict)
    dialogue_frames: dict[str, list[int]] = Field(default_factory=dict)


class Intent(Strict):
    goal: Literal["establish", "reveal", "react", "escalate", "resolve", "transition"]
    pace: Literal["hold", "steady", "accelerate"]
    evidence_ids: list[str] = Field(min_length=1)
    frame_in_shot: int = Field(ge=0)


class Move(Strict):
    kind: Literal["static", "dolly_in", "dolly_out", "pan", "track"]
    direction: Literal["none", "in", "out", "left", "right", "forward", "back"]
    start_frame_offset: int = Field(ge=0)
    end_frame_offset: int = Field(gt=0)
    amount: float = Field(ge=0)
    unit: Literal["m", "degrees"]
    speed_profile: Literal["linear"]
    end_size: Literal["extreme_wide", "wide", "medium", "medium_close", "close_up", "extreme_close_up"]
    hold_ids: list[str]


class Axis(Strict):
    mode: Literal["keep", "cross", "reestablish", "none"]
    axis_id: str | None
    anchor_a: str | None
    anchor_b: str | None
    expected_side: Literal[-1, 1] | None
    transition_evidence_id: str | None


class Emphasis(Strict):
    kind: Literal["character", "prop", "scene_anchor"]
    target_id: str
    evidence_id: str
    observable_change: str = Field(min_length=2)
    frame_in_shot: int = Field(ge=0)


class Reason(Strict):
    text: str = Field(min_length=8, max_length=400)
    evidence_ids: list[str] = Field(min_length=1)


class Decision(Strict):
    entrance: Entrance | None = None
    shot_id: str
    beat_id: str
    scene_id: str
    primary: bool
    beat_intent: Intent
    shot_size: Literal["extreme_wide", "wide", "medium", "medium_close", "close_up", "extreme_close_up"]
    camera_move: Move
    axis_rule: Axis
    emphasis_point: Emphasis
    rationale: Reason
    camera_angle: Literal["eye_level", "low_angle", "high_angle", "overhead"]
    camera_start: list[float] = Field(min_length=3, max_length=3)
    camera_end: list[float] = Field(min_length=3, max_length=3)
    lens_mm: float = Field(ge=8, le=200)
    character_ids: list[str]
    blocking: Literal["whitebox", "review", "skip"]


class Plan(Strict):
    version: Literal[1]
    source_digest: str
    shots: list[Decision] = Field(min_length=1, max_length=32)


@dataclass(frozen=True)
class ValidatedDirectorPlan:
    source: Source
    plan: Plan
    frames: tuple[int, ...]


def source_digest(workspace):
    source = {key: workspace.get(key) for key in
              ("director_source", "shots", "cast", "dialogues", "scenes", "script", "scriptText")}
    return hashlib.sha256(json.dumps(source, ensure_ascii=False, sort_keys=True,
                                     separators=(",", ":"), allow_nan=False).encode()).hexdigest()


def plan_confirmation_digest(plan):
    body = json.dumps(plan.model_dump(), sort_keys=True, ensure_ascii=False, separators=(",", ":"))
    return hashlib.sha256(body.encode()).hexdigest()


def validate_director_plan(workspace, candidate=None):
    try:
        source = Source.model_validate(workspace.get("director_source"))
        plan = Plan.model_validate(workspace.get("director_plan") if candidate is None else candidate)
        digest = source_digest(workspace)
    except ValidationError as exc:
        first = exc.errors(include_input=False)[0]
        raise DirectorPlanError("DIRECTOR_PLAN_INVALID", field=".".join(map(str, first["loc"]))) from exc
    except (ValueError, TypeError) as exc:
        raise DirectorPlanError("DIRECTOR_SOURCE_INVALID") from exc
    if plan.source_digest != digest:
        raise DirectorPlanError("DIRECTOR_PLAN_STALE")
    shots = workspace.get("shots")
    if not isinstance(shots, list) or any(not isinstance(shot, dict) for shot in shots):
        raise DirectorPlanError("DIRECTOR_SHOTS_INVALID")
    ids = [shot.shot_id for shot in plan.shots]
    if len(set(ids)) != len(ids) or ids != [shot.get("id") for shot in shots]:
        raise DirectorPlanError("DIRECTOR_SHOT_COVERAGE")
    for beat, scene in source.beats.items():
        if sum(s.beat_id == beat and s.scene_id == scene and s.primary for s in plan.shots) != 1:
            raise DirectorPlanError("DIRECTOR_BEAT_COVERAGE", beat_id=beat)
    cast_rows = workspace.get("cast")
    if not isinstance(cast_rows, list) or any(not isinstance(row, dict) for row in cast_rows):
        raise DirectorPlanError("DIRECTOR_CAST_INVALID")
    cast = {row["id"] for row in cast_rows if isinstance(row.get("id"), str) and row.get("enabled", True)}
    frames = []
    for shot, decision in zip(shots, plan.shots):
        duration = shot.get("duration_s")
        if type(duration) not in (int, float) or not 0.25 <= duration <= MAX_DURATION_SEC:
            _reject(decision, "DIRECTOR_TIMING", "duration_s")
        count = round(duration * FPS)
        lines = workspace.get("dialogues") or {}
        if not isinstance(lines, dict):
            _reject(decision, "DIRECTOR_TIMING", "dialogues")
        if lines.get(decision.shot_id):
            measured = source.dialogue_frames.get(decision.shot_id, [])
            if (not isinstance(lines[decision.shot_id], list) or len(measured) != len(lines[decision.shot_id])
                    or any(frames <= 0 for frames in measured) or sum(measured) > count):
                _reject(decision, "DIRECTOR_TIMING", "dialogue_frames")
        _validate_decision(source, cast, decision, count)
        frames.append(count)
    return ValidatedDirectorPlan(source, plan, tuple(frames))


def _reject(decision, code, field):
    raise DirectorPlanError(code, shot_id=decision.shot_id, beat_id=decision.beat_id, field=field)


def _validate_decision(source, cast, decision, frames):
    if source.beats.get(decision.beat_id) != decision.scene_id:
        _reject(decision, "DIRECTOR_EVIDENCE", "beat_id")
    emphasis = decision.emphasis_point
    axis = decision.axis_rule
    references = {*decision.beat_intent.evidence_ids, *decision.rationale.evidence_ids, emphasis.evidence_id}
    if axis.transition_evidence_id:
        references.add(axis.transition_evidence_id)
    for ref in references:
        ev = source.evidence.get(ref)
        if ev is None or (ev.scene_id, ev.beat_id) != (decision.scene_id, decision.beat_id):
            _reject(decision, "DIRECTOR_EVIDENCE", ref)
        if ev.requires_actor_motion and (
            decision.entrance is None or emphasis.kind != "character"
            or decision.entrance.actor_id != emphasis.target_id or emphasis.target_id not in ev.targets
        ):
            _reject(decision, "DIRECTOR_UNSUPPORTED", "actor_motion")
        block = source.blocks.get(ev.block_id, "").encode()
        if ev.start >= ev.end or ev.end > len(block) or block[ev.start:ev.end] != ev.quote.encode():
            _reject(decision, "DIRECTOR_EVIDENCE", ref)
    if not any(source.evidence[ref].quote in decision.rationale.text for ref in decision.rationale.evidence_ids):
        _reject(decision, "DIRECTOR_REASON_UNGROUNDED", "rationale")
    if emphasis.target_id not in source.evidence[emphasis.evidence_id].targets:
        _reject(decision, "DIRECTOR_EVIDENCE", "emphasis_point.target_id")
    present = decision.character_ids
    positions = source.cast_positions.get(decision.scene_id, {})
    anchors = source.anchors.get(decision.scene_id, {})
    if len(set(present)) != len(present) or not set(present) <= cast & positions.keys():
        _reject(decision, "DIRECTOR_UNSUPPORTED", "character_ids")
    entrance = decision.entrance
    if entrance is not None and (
        entrance.actor_id not in present
        or not entrance.start_frame < entrance.arrival_frame < frames
        or not source.evidence[emphasis.evidence_id].requires_actor_motion
        or entrance.origin[:2] == positions[entrance.actor_id][:2]
        or entrance.actor_id in (axis.anchor_a, axis.anchor_b)
    ):
        _reject(decision, "DIRECTOR_UNSUPPORTED", "entrance")
    props = source.props.get(decision.scene_id, {})
    if len(present) > 6 or (not present and (not props or emphasis.kind == "character")):
        _reject(decision, "DIRECTOR_UNSUPPORTED", "empty_cast")
    if (emphasis.target_id not in (present if emphasis.kind == "character" else anchors)
            or emphasis.kind == "prop" and emphasis.target_id not in props):
        _reject(decision, "DIRECTOR_UNSUPPORTED", "emphasis_point")
    if (decision.camera_move.kind == "track" or frames >= 6 * FPS) and decision.blocking != "whitebox":
        _reject(decision, "DIRECTOR_WHITEBOX_REQUIRED", "blocking")
    if not set(decision.camera_move.hold_ids) <= set(present) | anchors.keys():
        _reject(decision, "DIRECTOR_UNSUPPORTED", "camera_move.hold_ids")
    if max(emphasis.frame_in_shot, decision.beat_intent.frame_in_shot,
           decision.camera_move.end_frame_offset) >= frames:
        _reject(decision, "DIRECTOR_TIMING", "frame_in_shot")
    if decision.beat_intent.pace == "hold" and frames - emphasis.frame_in_shot < FPS // 4:
        _reject(decision, "DIRECTOR_TIMING", "hold_requires_six_frames")


def _propose_decisions(workspace, source):
    # The caller provides the script beat, observable action, screen side and staging.
    # Only the camera treatment is proposed here.
    treatments = {
        "establish": ("wide", "steady", 7.0, "建立鏡交代環境與空間關係，讓觀眾先定位場景"),
        "reveal": ("close_up", "hold", 1.8, "特寫揭示關鍵細節，強調證據中的可觀察變化"),
        "react": ("close_up", "hold", 1.8, "特寫捕捉角色反應，落在情緒轉折上"),
        "escalate": ("medium", "accelerate", 4.5, "中景加速節奏，把張力推向高點"),
        "resolve": ("medium", "hold", 4.0, "中景停留收尾，讓情緒落點有呼吸"),
        "transition": ("wide", "steady", 7.0, "全景作為轉場，銜接前后兩拍"),
    }
    for shot in workspace.get("shots") or []:
        sid = shot.get("id") if isinstance(shot, dict) else None
        cue = source.cues.get(sid)
        if cue is None:
            raise DirectorPlanError("DIRECTOR_EVIDENCE", shot_id=sid, field="source.cues")
        scene = source.beats.get(cue.beat_id)
        evidence = source.evidence.get(cue.evidence_id)
        if evidence is None or scene is None or cue.target_id not in evidence.targets:
            raise DirectorPlanError("DIRECTOR_EVIDENCE", shot_id=sid, beat_id=cue.beat_id)
        anchors = source.anchors.get(scene, {})
        cast = source.cast_positions.get(scene, {})
        actor = cue.target_id in cast
        point = cast[cue.target_id][:2] + [1.5] if actor else anchors.get(cue.target_id)
        if point is None or len(point) != 3:
            raise DirectorPlanError("DIRECTOR_EVIDENCE", shot_id=sid, field="source.cues.target_id")
        coords = {**anchors, **cast}
        side = cue.expected_side
        sign = -1 if side is None else side
        normal = (0.0, float(sign))
        if side is not None:
            a, b = coords.get(cue.anchor_a), coords.get(cue.anchor_b)
            if not a or not b or min(len(a), len(b)) < 2:
                raise DirectorPlanError("DIRECTOR_AXIS", shot_id=sid, field="source.cues")
            dx, dy = b[0]-a[0], b[1]-a[1]
            length = math.hypot(dx, dy)
            if length <= 0.05:
                raise DirectorPlanError("DIRECTOR_AXIS", shot_id=sid, field="source.cues")
            normal = (-dy*sign/length, dx*sign/length)
        size, pace, distance, reason = treatments[cue.goal]
        duration = shot.get("duration_s")
        if type(duration) not in (int, float) or not 0.25 <= duration <= MAX_DURATION_SEC:
            raise DirectorPlanError("DIRECTOR_TIMING", shot_id=sid, field="duration_s")
        def camera_at(radius):
            return [point[0]+radius*normal[0], point[1]+radius*normal[1], point[2]]
        amount = 1.0 if cue.goal == "escalate" else 0.0
        yield {
            "entrance": cue.entrance.model_dump() if cue.entrance else None,
            "shot_id": sid, "beat_id": cue.beat_id, "scene_id": scene, "primary": cue.primary,
            "beat_intent": {"goal": cue.goal, "pace": pace, "frame_in_shot": cue.frame_in_shot,
                            "evidence_ids": [cue.evidence_id]},
            "shot_size": size, "lens_mm": 35.0, "camera_angle": "eye_level",
            "camera_start": camera_at(distance), "camera_end": camera_at(distance-amount),
            "camera_move": {"kind": "dolly_in" if amount else "static", "direction": "in" if amount else "none",
                            "start_frame_offset": 0, "end_frame_offset": round(duration * FPS)-1,
                            "amount": amount, "unit": "m", "speed_profile": "linear",
                            "end_size": size, "hold_ids": cue.character_ids},
            "axis_rule": {"mode": "keep" if side is not None else "none", "axis_id": cue.axis_id,
                          "anchor_a": cue.anchor_a, "anchor_b": cue.anchor_b, "expected_side": side,
                          "transition_evidence_id": None},
            "emphasis_point": {"kind": "character" if actor else "scene_anchor", "target_id": cue.target_id,
                               "evidence_id": cue.evidence_id, "observable_change": cue.observable_change,
                               "frame_in_shot": cue.frame_in_shot},
            "rationale": {"text": f"{evidence.quote}；{reason}", "evidence_ids": [cue.evidence_id]},
            "character_ids": cue.character_ids, "blocking": "whitebox" if duration >= 6 else "review",
        }


def draft_director_plan(workspace, decisions=None):
    """Propose camera treatment or validate explicit decisions. Neither grants approval."""
    try:
        if decisions is None:
            source = Source.model_validate(workspace.get("director_source"))
            decisions = list(_propose_decisions(workspace, source))
        draft = {"version": 1, "source_digest": source_digest(workspace), "shots": decisions}
    except DirectorPlanError:
        raise
    except (ValueError, TypeError) as exc:
        raise DirectorPlanError("DIRECTOR_SOURCE_INVALID") from exc
    return validate_director_plan(workspace, draft)


def _pose(decision, camera, target):
    x, y, z = camera
    tx, ty, tz = target
    horizontal = math.hypot(tx - x, ty - y)
    if horizontal < 0.05:
        _reject(decision, "DIRECTOR_UNSUPPORTED", "camera_target_overlap")
    return (math.degrees(math.atan2(x - tx, ty - y)),
            math.degrees(math.atan2(tz - z, horizontal)))


def _camera_keys(decision, target, start, end):
    move = decision.camera_move
    p0, p1 = decision.camera_start, decision.camera_end
    yaw0, pitch0 = _pose(decision, p0, target)
    yaw1, pitch1 = _pose(decision, p1, target)
    if not {"eye_level": abs(pitch0) <= 10, "low_angle": pitch0 > 10,
            "high_angle": pitch0 < -10, "overhead": pitch0 < -55}[decision.camera_angle]:
        _reject(decision, "DIRECTOR_FRAMING", "camera_angle")
    yaw1 = yaw0 + ((yaw1 - yaw0 + 180) % 360 - 180)
    distance = math.dist(p0, p1)
    direction = move.direction
    if move.kind == "static":
        valid = distance == 0 and move.amount == 0 and direction == "none" and move.unit == "m"
    elif move.kind == "pan":
        valid = distance == 0 and move.unit == "degrees" and 0 < move.amount <= 60 and direction in ("left", "right")
        yaw0 -= move.amount if direction == "left" else -move.amount
    else:
        valid = move.unit == "m" and 0 < move.amount and math.isclose(distance, move.amount, abs_tol=0.01)
        if move.kind in ("dolly_in", "dolly_out"):
            radial = math.dist(p0, target) - math.dist(p1, target)
            inward = move.kind == "dolly_in"
            valid &= direction == ("in" if inward else "out") and math.isclose(
                radial, distance if inward else -distance, abs_tol=0.01)
        else:
            delta = {"left": p0[0]-p1[0], "right": p1[0]-p0[0],
                     "forward": p1[1]-p0[1], "back": p0[1]-p1[1]}
            valid &= direction in delta and math.isclose(delta.get(direction, 0), distance, abs_tol=0.01)
    if distance:
        delta = [q-p for p, q in zip(p0, p1)]
        closest = min(1.0, max(0.0, sum((t-p)*d for t, p, d in zip(target, p0, delta))/distance**2))
        nearest = [p+closest*d for p, d in zip(p0, delta)]
        valid &= math.dist(nearest, target) >= 0.1
    if not valid or not move.start_frame_offset < move.end_frame_offset:
        _reject(decision, "DIRECTOR_UNSUPPORTED", "camera_move")
    for size, point in ((decision.shot_size, p0), (move.end_size, p1)):
        scale = math.dist(point, target) * 35 / decision.lens_mm
        limits = {"extreme_close_up": (0.1, 1.0), "close_up": (0.5, 2.0),
                  "medium_close": (1.0, 3.0), "medium": (2.0, 6.0),
                  "wide": (4.0, 11.0), "extreme_wide": (8.0, 80.0)}
        lower, upper = limits[size]
        if not lower <= scale <= upper:
            _reject(decision, "DIRECTOR_FRAMING", "shot_size")
    if move.kind == "pan" and decision.emphasis_point.frame_in_shot < move.end_frame_offset:
        _reject(decision, "DIRECTOR_FRAMING", "pan_emphasis_before_arrival")
    keys = {}
    for frame, point, yaw, pitch in ((start, p0, yaw0, pitch0),
                                    (start + move.start_frame_offset, p0, yaw0, pitch0),
                                    (start + move.end_frame_offset, p1, yaw1, pitch1),
                                    (end, p1, yaw1, pitch1)):
        keys[frame] = {"frame": frame, "position": point, "yaw_deg": yaw, "pitch_deg": pitch}
    return list(keys.values())


def _axis_check(decision, anchors, positions, previous):
    rule = decision.axis_rule
    if rule.mode == "none":
        if (len(decision.character_ids) > 1 or previous is not None
                or any(v is not None for v in (rule.axis_id, rule.anchor_a, rule.anchor_b,
                                                rule.expected_side, rule.transition_evidence_id))):
            _reject(decision, "DIRECTOR_AXIS", "axis_rule")
        return None
    if not rule.axis_id or rule.expected_side is None or rule.anchor_a not in anchors or rule.anchor_b not in anchors:
        _reject(decision, "DIRECTOR_AXIS", "axis_rule.anchors")
    a, b = anchors[rule.anchor_a], anchors[rule.anchor_b]
    dx, dy = b[0]-a[0], b[1]-a[1]
    length = math.hypot(dx, dy)
    if length <= 0.05:
        _reject(decision, "DIRECTOR_AXIS", "axis_rule.anchors")
    # Anchors are fixed within the scene. The signed distance is linear along a straight camera move.
    sides = [(dx*(p[1]-a[1])-dy*(p[0]-a[0]))/length for p in positions]
    axis_id = (rule.axis_id, rule.anchor_a, rule.anchor_b)
    if previous and previous[0] != axis_id:
        _reject(decision, "DIRECTOR_AXIS", "axis_rule.anchor_order")
    prior_side = previous[1] if previous else None
    final_side = rule.expected_side
    if rule.mode == "keep":
        valid = prior_side in (None, final_side) and all(s*final_side > 0.05 for s in sides)
    elif rule.mode == "cross":
        valid = (prior_side in (None, -final_side) and sides[0]*final_side < -0.05
                 and sides[-1]*final_side > 0.05)
    else:
        valid = abs(sides[0]) <= 0.05 and sides[-1]*final_side > 0.05
    if rule.mode != "keep":
        valid &= bool(rule.transition_evidence_id and decision.blocking == "whitebox")
    if not valid:
        _reject(decision, "DIRECTOR_AXIS", "axis_rule")
    return axis_id, final_side


def compile_director_plan(validated, shot_ids=None):
    source, plan, frames = validated.source, validated.plan, validated.frames
    ids = [s.shot_id for s in plan.shots]
    selected = ids if shot_ids is None else shot_ids
    if not selected or len(selected) != len(set(selected)) or any(sid not in ids for sid in selected):
        raise DirectorPlanError("DIRECTOR_SHOT_SELECTION")
    first = ids.index(selected[0])
    if selected != ids[first:first+len(selected)]:
        raise DirectorPlanError("DIRECTOR_SHOT_SELECTION")
    camera, stages, paths = [], [], {}
    cursor = 0
    previous_axis = {}
    selected_scene = plan.shots[first].scene_id
    for decision, count in zip(plan.shots, frames):
        scene = decision.scene_id
        anchors = source.anchors.get(scene, {})
        cast = source.cast_positions[scene]
        coords = {**anchors, **cast}
        if any(len(point) != 3 for point in coords.values()) or anchors.keys() & cast.keys():
            _reject(decision, "DIRECTOR_UNSUPPORTED", "scene_coordinates")
        target_id = decision.emphasis_point.target_id
        target = ([*cast[target_id][:2], 1.5] if decision.emphasis_point.kind == "character"
                  else anchors[target_id])
        # v2 MVP uses fixed story coordinates and explicit straight camera paths.
        previous_axis[scene] = _axis_check(decision, coords, (decision.camera_start, decision.camera_end),
                                           previous_axis.get(scene))
        end = cursor + count - 1
        keys = _camera_keys(decision, target, cursor, end)
        if decision.shot_id not in selected:
            continue
        if scene != selected_scene:
            _reject(decision, "DIRECTOR_UNSUPPORTED", "mixed_scene_preview")
        if paths and paths.keys() != set(decision.character_ids):
            _reject(decision, "DIRECTOR_UNSUPPORTED", "cast_visibility_changes")
        for actor in decision.character_ids:
            x, y, yaw = cast[actor]
            entrance = decision.entrance
            points = {cursor: [x, y, yaw], end: [x, y, yaw]}
            if entrance is not None and entrance.actor_id == actor:
                points = {cursor: entrance.origin, cursor + entrance.start_frame: entrance.origin,
                          cursor + entrance.arrival_frame: [x, y, yaw], end: [x, y, yaw]}
            paths.setdefault(actor, []).extend(
                {"frame": frame, "position": point[:2], "yaw_deg": point[2]}
                for frame, point in sorted(points.items()))
        camera.extend(keys)
        stages.append({**decision.model_dump(), "start_frame": cursor, "end_frame": end,
                       "shot_no": ids.index(decision.shot_id)+1, "characters": decision.character_ids,
                       "focus": decision.emphasis_point.target_id})
        cursor = end + 1
    if len(camera) > MAX_KEYFRAMES or cursor > MAX_DURATION_SEC * FPS:
        raise DirectorPlanError("DIRECTOR_PREVIEW_LIMIT")
    spec = {"spec_version": 2, "fps": FPS, "duration_sec": cursor / FPS,
            "scene": {"width_m": 12.0, "depth_m": 10.0},
            "props": [{**prop, "name": name} for name, prop in source.props.get(selected_scene, {}).items()],
            "characters": [{"id": actor, "color": "#a0b8e8", "path": path} for actor, path in paths.items()],
            "camera": {"lens_mm": stages[0]["lens_mm"], "path": camera},
            "direction": {"source_digest": plan.source_digest, "shots": stages}}
    return validate_spec(spec), stages
