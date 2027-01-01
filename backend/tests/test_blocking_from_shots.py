"""W4566：導演台分鏡 → 既有 blocking 契約（跨鏡人物位置／朝向繼承、機位）＋預演入口。純 CPU。"""
from __future__ import annotations

import json
import math
from pathlib import Path

import httpx
import pytest
from fastapi import FastAPI

from app.services.blocking.from_shots import ShotsConversionError, shots_to_blocking_spec
from app.services.blocking.runner import VIDEO_NAME
from app.services.blocking.schema import total_frames_for, validate_spec

CAST = [{"id": "char-01", "name": "林曉晴", "enabled": True}, {"id": "char-02", "name": "周以恆", "enabled": True}]


def shot(n, size="medium", move="static", dur=2, slot=1, angle="eye_level", text=None):
    return {"id": f"shot-{n:02d}", "shot_no": n, "narration": text or "林曉晴 and 周以恆 talk", "duration_s": dur,
            "shot_size": size, "camera_angle": angle, "camera_move": move, "scene_slot": slot, "inherit_prev": False}


def ws(shots, dialogues=None):
    return {"shots": shots, "cast": CAST, "dialogues": dialogues or {}, "scenes": []}


THREE = ws([shot(1, "wide", "track", 2, 1), shot(2, "close_up", "pan", 3, 1), shot(3, "medium_close", "static", 2, 2)],
           {"shot-02": [{"roleSlot": 2, "text": "x", "emotion": "", "voice": ""}]})


def test_three_shots_make_a_valid_contract_with_summed_frames():
    spec, stages = shots_to_blocking_spec(THREE)
    v = validate_spec(spec)                                   # fail-closed schema accepts it
    assert total_frames_for(v) == (2 + 3 + 2) * 24
    assert [s["shot_id"] for s in stages] == ["shot-01", "shot-02", "shot-03"]
    assert [(s["start_frame"], s["end_frame"]) for s in stages] == [(0, 47), (48, 119), (120, 167)]
    assert {c["id"] for c in spec["characters"]} == {"char-01", "char-02"}


def test_camera_is_closer_and_longer_lens_for_tighter_shots():
    spec, stages = shots_to_blocking_spec(THREE)
    cam = {k["frame"]: k for k in spec["camera"]["path"]}
    wide, close, mclose = cam[0], cam[48], cam[120]
    dist = lambda k: math.hypot(k["position"][0], k["position"][1])
    assert dist(wide) > dist(mclose) > dist(close)
    lens = {s["shot_id"]: s["lens_mm"] for s in stages}
    assert lens["shot-01"] < lens["shot-03"] < lens["shot-02"]
    assert spec["camera"]["lens_mm"] == lens["shot-01"]


def test_move_changes_camera_within_shot_and_static_does_not():
    spec, _ = shots_to_blocking_spec(THREE)
    cam = {k["frame"]: k for k in spec["camera"]["path"]}
    assert cam[0]["position"] != cam[47]["position"]                       # track
    assert cam[48]["yaw_deg"] != cam[119]["yaw_deg"]                        # pan
    assert cam[120]["position"] == cam[167]["position"] and cam[120]["yaw_deg"] == cam[167]["yaw_deg"]


def _at(spec, cid, frame):
    path = next(c for c in spec["characters"] if c["id"] == cid)["path"]
    return next(k for k in path if k["frame"] == frame)


def test_position_and_facing_inherited_across_shots_in_same_scene_slot():
    spec, stages = shots_to_blocking_spec(THREE)
    for cid in ("char-01", "char-02"):
        end1, start2 = _at(spec, cid, 47), _at(spec, cid, 48)
        assert end1["position"] == start2["position"] and end1["yaw_deg"] == start2["yaw_deg"]
    a, b = _at(spec, "char-01", 0), _at(spec, "char-02", 0)
    # the two face each other: A looks +X (yaw -90), B looks -X (yaw +90)
    assert a["position"][0] < b["position"][0] and (a["yaw_deg"], b["yaw_deg"]) == (-90.0, 90.0)


def test_track_shot_walks_characters_and_next_shot_inherits_until_scene_slot_changes():
    shots = [shot(1, move="track", slot=1), shot(2, slot=1), shot(3, slot=2)]
    spec, _ = shots_to_blocking_spec(ws(shots))
    a0, a_end = _at(spec, "char-01", 0), _at(spec, "char-01", 47)
    assert a_end["position"][1] == pytest.approx(a0["position"][1] + 1.2)          # walked during the track
    assert _at(spec, "char-01", 48)["position"] == a_end["position"]               # same scene: inherited
    restaged = _at(spec, "char-01", 96)                                            # slot 1 -> 2: new place
    assert restaged["position"] == a0["position"] and restaged["yaw_deg"] == a0["yaw_deg"]
    shots[2]["inherit_prev"] = True                                                # explicit inherit wins
    spec2, _ = shots_to_blocking_spec(ws(shots))
    assert _at(spec2, "char-01", 96)["position"] == a_end["position"]


def test_yaw_never_jumps_more_than_180_between_keyframes():
    spec, _ = shots_to_blocking_spec(THREE)
    for track in [c["path"] for c in spec["characters"]] + [spec["camera"]["path"]]:
        for p, q in zip(track, track[1:]):
            assert abs(q["yaw_deg"] - p["yaw_deg"]) <= 180.0


def test_speaker_is_the_camera_focus_in_dialogue_shot():
    spec, _ = shots_to_blocking_spec(THREE)
    cam = next(k for k in spec["camera"]["path"] if k["frame"] == 48)
    spk = _at(spec, "char-02", 48)["position"]                               # roleSlot 2 = char-02
    yaw = math.degrees(math.atan2(-(spk[0] - cam["position"][0]), spk[1] - cam["position"][1]))
    assert abs(yaw - cam["yaw_deg"]) < 25


def test_errors_are_stable_codes():
    with pytest.raises(ShotsConversionError) as e:
        shots_to_blocking_spec(ws([shot(1, dur=40), shot(2, dur=40)]))
    assert e.value.code == "SHOTS_TOO_LONG"
    with pytest.raises(ShotsConversionError) as e:
        shots_to_blocking_spec(THREE, shot_ids=["shot-99"])
    assert e.value.code == "SHOT_NOT_FOUND"
    with pytest.raises(ShotsConversionError) as e:
        shots_to_blocking_spec(ws([]))
    assert e.value.code == "NO_SHOTS"


def test_shot_ids_subset_keeps_requested_order_and_no_engine_text_leak():
    spec, stages = shots_to_blocking_spec(THREE, shot_ids=["shot-03", "shot-01"])
    assert [s["shot_id"] for s in stages] == ["shot-03", "shot-01"]
    assert "narration" not in json.dumps(spec)


def test_zero_cast_yields_camera_only_contract():
    """W4627① 零角色：空 cast → 僅機位契約（characters=[]、機位朝場景中心、無人物路徑）。"""
    w = {"shots": [shot(1, "wide", "static", 2, 1)], "cast": [], "dialogues": {}, "scenes": []}
    spec, stages = shots_to_blocking_spec(w)
    validate_spec(spec)
    assert spec["characters"] == []
    assert stages[0]["characters"] == []
    assert len(spec["camera"]["path"]) == 2
    assert spec["camera"]["path"][0]["position"][:2] == [0.0, 0.0] or spec["camera"]["path"][0]["position"][1] < 0


# ------------------------------------------------------------------ API

@pytest.fixture
def api(tmp_path, monkeypatch):
    pytest.importorskip("jose")
    from app.api import blocking as route
    from app.api.model_options import get_owned_project_id
    from app.services.blocking.service import BlockingJobService
    static = tmp_path / "static"
    wdir = static / "generated" / "director" / "p3"
    wdir.mkdir(parents=True)
    (wdir / "workspace.json").write_text(json.dumps(THREE, ensure_ascii=False), encoding="utf-8")
    monkeypatch.setattr(route, "STATIC_ROOT", static)
    calls = []

    def runner(spec, out_dir, *, allowed_root=None, timeout=600, **kw):
        calls.append(spec)
        Path(out_dir).mkdir(parents=True, exist_ok=True)
        (Path(out_dir) / VIDEO_NAME).write_bytes(b"MP4")
        return {"frame_count": total_frames_for(spec), "duration_sec": spec["duration_sec"]}

    app = FastAPI()
    app.include_router(route.router, prefix="/api")
    def own(project_id: int) -> int:
        return project_id

    app.dependency_overrides[get_owned_project_id] = own
    app.dependency_overrides[route.get_service] = lambda: BlockingJobService(tmp_path / "blocking", runner)
    return app, calls


async def _post(app, pid, body):
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://t") as c:
        return await c.post(f"/api/projects/{pid}/blocking/from-shots", json=body)


@pytest.mark.asyncio
async def test_endpoint_preview_false_returns_spec_only(api):
    app, calls = api
    r = await _post(app, 3, {"preview": False})
    assert r.status_code == 200 and not calls
    j = r.json()
    assert validate_spec(j["spec"]) and len(j["stages"]) == 3 and "preview" not in j


@pytest.mark.asyncio
async def test_endpoint_preview_true_goes_through_existing_preview_service(api):
    app, calls = api
    r = await _post(app, 3, {"shot_ids": ["shot-01", "shot-02"]})
    assert r.status_code == 200, r.text
    j = r.json()
    assert len(calls) == 1 and calls[0]["duration_sec"] == 5.0
    assert j["preview"]["frame_count"] == 120 and len(j["preview"]["job_id"]) == 32
    assert [s["shot_id"] for s in j["stages"]] == ["shot-01", "shot-02"]


@pytest.mark.asyncio
@pytest.mark.parametrize("pid, body, status, code", [
    (3, {"shot_ids": ["nope"]}, 422, "SHOT_NOT_FOUND"),
    (9, {}, 404, "WORKSPACE_NOT_FOUND"),
    (3, {"extra": 1}, 422, None),
])
async def test_endpoint_errors(api, pid, body, status, code):
    app, calls = api
    r = await _post(app, pid, body)
    assert r.status_code == status and not calls
    if code:
        assert r.json()["detail"]["code"] == code
