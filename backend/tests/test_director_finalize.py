"""W4118：參考位址解析、逐鏡成果狀態、組裝配樂（bed/lead 實際音量不同）、局部重繪、RefMod。零 GPU，用小 ffmpeg 檔。"""
from __future__ import annotations

import base64
import re
import shutil
import subprocess
from pathlib import Path

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.services import director_assemble as asm
from app.services import director_refs as refs
from app.services import director_state as state
from app.services import tela_serve_client as t

FFMPEG = shutil.which("ffmpeg")
need_ffmpeg = pytest.mark.skipif(FFMPEG is None, reason="ffmpeg missing")


# ---- refs ----
def test_resolve_static_ref_maps_to_local_file(tmp_path):
    f = tmp_path / "generated" / "c.png"; f.parent.mkdir(); f.write_bytes(b"x")
    assert refs.resolve_static_ref("/static/generated/c.png", tmp_path) == str(f.resolve())


@pytest.mark.parametrize("bad", ["/static/../secret.png", "/static/%2e%2e/x.png", "http://evil/x.png", "C:/x.png", "/etc/passwd",
                                 "/static/generated/missing.png", "/static/a\\b.png", ""])
def test_resolve_static_ref_rejects_everything_else(tmp_path, bad):
    (tmp_path / "secret.png").write_bytes(b"x")
    with pytest.raises(t.TelaRequestError):
        refs.resolve_static_ref(bad, tmp_path)


# ---- state ----
def test_state_reflects_real_files_and_stale_assembly(tmp_path):
    assert state.status(tmp_path, 7) == {"generated": [], "shots": [], "character_refs": [], "scene_refs": [], "episodes": [], "assembled_url": None, "assembled_stale": False}
    state.save_shot(tmp_path, 7, 2, b"a" * 10)
    state.save_shot(tmp_path, 7, 1, b"b" * 10)
    assert state.status(tmp_path, 7)["generated"] == [1, 2]
    out = state.assembled_path(tmp_path, 7); out.write_bytes(b"z")
    import os, time
    future = time.time() + 100
    os.utime(out, (future, future))
    s = state.status(tmp_path, 7)
    assert s["assembled_url"] == "/static/generated/director/p7/assembled.mp4" and s["assembled_stale"] is False
    state.save_shot(tmp_path, 7, 1, b"c" * 10)
    os.utime(out, (time.time() - 100, time.time() - 100))
    assert state.status(tmp_path, 7)["assembled_stale"] is True


def test_state_rejects_bad_ids(tmp_path):
    with pytest.raises(ValueError):
        state.save_shot(tmp_path, 7, 0, b"x")
    with pytest.raises(ValueError):
        state.project_dir(tmp_path, -1)


# ---- assemble ----
def _clip(path: Path, color="red", secs=1, size="320x240"):
    subprocess.run([FFMPEG, "-y", "-f", "lavfi", "-i", f"color=c={color}:s={size}:d={secs}:r=24", "-c:v", "libx264", "-pix_fmt", "yuv420p", str(path)],
                   check=True, capture_output=True)


def _music(path: Path, secs=3):
    subprocess.run([FFMPEG, "-y", "-f", "lavfi", "-i", f"sine=frequency=440:d={secs}", str(path)], check=True, capture_output=True)


def _mean_db(path: Path) -> float:
    r = subprocess.run([FFMPEG, "-i", str(path), "-af", "volumedetect", "-vn", "-f", "null", "-"], capture_output=True, text=True)
    return float(re.search(r"mean_volume: (-?[\d.]+) dB", r.stderr).group(1))


def _dur(path: Path) -> float:
    r = subprocess.run([FFMPEG, "-i", str(path)], capture_output=True, text=True)
    m = re.search(r"Duration: (\d+):(\d+):([\d.]+)", r.stderr)
    return int(m[1]) * 3600 + int(m[2]) * 60 + float(m[3])


def test_music_gain_bed_is_quieter_than_lead():
    assert asm.MUSIC_GAIN["bed"] < asm.MUSIC_GAIN["lead"]
    assert asm.music_gain("lead") == 1.0
    with pytest.raises(ValueError):
        asm.music_gain("other")


@need_ffmpeg
def test_assemble_orders_by_shot_no_and_mixes_music_by_role(tmp_path):
    a, b, m = tmp_path / "a.mp4", tmp_path / "b.mp4", tmp_path / "m.wav"
    _clip(a, "red", 1); _clip(b, "blue", 2); _music(m, 5)
    outs = {}
    for role in ("bed", "lead"):
        out = tmp_path / f"{role}.mp4"
        asm.assemble([(2, b), (1, a)], out, music=m, role=role, ffmpeg=FFMPEG)
        outs[role] = out
        assert abs(_dur(out) - 3.0) < 0.2
    assert _mean_db(outs["lead"]) - _mean_db(outs["bed"]) > 6
    # 無配樂：沒有音軌
    plain = tmp_path / "plain.mp4"
    asm.assemble([(1, a), (2, b)], plain, music=None, role="bed", ffmpeg=FFMPEG)
    assert "Audio:" not in subprocess.run([FFMPEG, "-i", str(plain)], capture_output=True, text=True).stderr


def _clip_audio(path: Path, color="red", secs=2):
    subprocess.run([FFMPEG, "-y", "-f", "lavfi", "-i", f"color=c={color}:s=320x240:d={secs}:r=24",
                    "-f", "lavfi", "-i", f"sine=frequency=440:d={secs}",
                    "-c:v", "libx264", "-pix_fmt", "yuv420p", "-c:a", "aac", "-shortest", str(path)],
                   check=True, capture_output=True)


def _has_audio(path: Path) -> bool:
    return "Audio:" in subprocess.run([FFMPEG, "-i", str(path)], capture_output=True, text=True).stderr


@need_ffmpeg
def test_audio_mode_mute_outputs_no_audio_track(tmp_path):
    """W4140：mute 輸出無音軌。"""
    a = tmp_path / "a.mp4"; _clip_audio(a, "red", 2)
    out = tmp_path / "o.mp4"
    asm.assemble([(1, a)], out, music=None, role="bed", ffmpeg=FFMPEG, audio_mode="mute")
    assert out.is_file() and not _has_audio(out)


@need_ffmpeg
def test_audio_mode_original_keeps_and_safely_handles_missing_audio(tmp_path):
    """W4140：original 保留鏡頭原聲；某鏡無音軌仍安全處理不崩潰。"""
    a = tmp_path / "a.mp4"; _clip_audio(a, "red", 2)
    b = tmp_path / "b.mp4"; _clip(b, "blue", 2)  # 無音軌
    out = tmp_path / "o.mp4"
    asm.assemble([(1, a), (2, b)], out, music=None, role="bed", ffmpeg=FFMPEG, audio_mode="original")
    assert out.is_file() and _has_audio(out)


@need_ffmpeg
def test_audio_mode_bed_with_voiceover_mixes_audio(tmp_path):
    """W4140：voiceover＋music 以 amix 混音（背景壓低）仍有音軌。"""
    a = tmp_path / "a.mp4"; _clip(a, "red", 2)
    m = tmp_path / "m.wav"; _music(m, 5)
    v = tmp_path / "v.wav"; _music(v, 4)
    out = tmp_path / "o.mp4"
    asm.assemble([(1, a)], out, music=m, role="bed", ffmpeg=FFMPEG, audio_mode="bed", voiceover=v)
    assert out.is_file() and _has_audio(out)


@need_ffmpeg
def test_audio_mode_rejects_unknown_and_missing_voiceover(tmp_path):
    a = tmp_path / "a.mp4"; _clip(a)
    with pytest.raises(asm.AssembleError):
        asm.assemble([(1, a)], tmp_path / "o.mp4", music=None, role="bed", ffmpeg=FFMPEG, audio_mode="karaoke")
    with pytest.raises(asm.AssembleError):
        asm.assemble([(1, a)], tmp_path / "o.mp4", music=None, role="bed", ffmpeg=FFMPEG, voiceover=tmp_path / "nope.wav")


@need_ffmpeg
def test_legacy_role_signature_still_works(tmp_path):
    """向後相容：不帶 audio_mode/voiceover 的舊呼叫行為不變。"""
    a = tmp_path / "a.mp4"; _clip(a, "red", 1)
    m = tmp_path / "m.wav"; _music(m, 3)
    out = tmp_path / "o.mp4"
    asm.assemble([(1, a)], out, music=m, role="lead", ffmpeg=FFMPEG)
    assert out.is_file() and _has_audio(out)


@need_ffmpeg
def test_assemble_fails_closed_on_dupe_empty_or_missing(tmp_path):
    a = tmp_path / "a.mp4"; _clip(a)
    with pytest.raises(asm.AssembleError):
        asm.assemble([], tmp_path / "o.mp4", music=None, role="bed", ffmpeg=FFMPEG)
    with pytest.raises(asm.AssembleError):
        asm.assemble([(1, a), (1, a)], tmp_path / "o.mp4", music=None, role="bed", ffmpeg=FFMPEG)
    with pytest.raises(asm.AssembleError):
        asm.assemble([(1, tmp_path / "nope.mp4")], tmp_path / "o.mp4", music=None, role="bed", ffmpeg=FFMPEG)
    assert not (tmp_path / "o.mp4").exists()


@need_ffmpeg
def test_assemble_keeps_vertical_canvas(tmp_path):
    a = tmp_path / "a.mp4"; _clip(a, size="180x320")
    out = tmp_path / "v.mp4"; asm.assemble([(1, a)], out, music=None, role="bed", ffmpeg=FFMPEG)
    m = re.search(r"Video:.*?, (\d+)x(\d+)", subprocess.run([FFMPEG, "-i", str(out)], capture_output=True, text=True).stderr)
    assert int(m[2]) > int(m[1])


# ---- refmod / inpaint ----
def _shot(**kw):
    base = {"shot_no": 1, "prompt": "p", "duration_s": 5}; base.update(kw); return base


def test_refmod_becomes_engine_option_and_is_validated():
    p = t.build_shot_request(_shot(refmod={"name": "hero_v1", "strength": 0.8}), mode="mv")
    assert p.body["options"] == ["refmod=hero_v1:0.80"]
    for bad in ({"name": "../x", "strength": 1}, {"name": "a b", "strength": 1}, {"name": "ok", "strength": 5}, {"name": "ok", "strength": 0}):
        with pytest.raises(t.TelaRequestError):
            t.build_shot_request(_shot(refmod=bad), mode="mv")


def test_inpaint_request_uses_canvas_mask_denoise_options():
    p = t.build_inpaint_request("C:/c.png", "C:/m.png", "換成紅衣", denoise=0.6, facefix=True)
    assert p.path == "/v1/images/generations"
    assert p.body["options"] == ["canvas=C:/c.png", "mask=C:/m.png", "denoise=0.60", "facefix=on"]
    assert p.body["frames"] == 1 and p.body["response_format"] == "b64_json"
    with pytest.raises(t.TelaRequestError):
        t.build_inpaint_request("c", "m", " ", denoise=0.5)
    with pytest.raises(t.TelaRequestError):
        t.build_inpaint_request("c", "m", "x", denoise=1.5)


PNG = b"\x89PNG\r\n\x1a\n" + b"0" * 64


class _Img:
    def __init__(self, payload): self.payload = payload
    def post(self, path, body): return self.payload


def test_render_inpaint_decodes_png_and_rejects_garbage():
    ok = {"data": [{"b64_json": base64.b64encode(PNG).decode()}]}
    plan = t.build_inpaint_request("c", "m", "x", denoise=0.5)
    assert t.render_inpaint(_Img(ok), plan) == PNG
    for bad in ({}, {"data": []}, {"data": [{"b64_json": base64.b64encode(b"notpng").decode()}]}):
        with pytest.raises(t.TelaRenderError):
            t.render_inpaint(_Img(bad), plan)


# ---- router ----
from app.api import director_workflow as dw  # noqa: E402


@pytest.fixture
def client(tmp_path, monkeypatch):
    monkeypatch.setattr(dw, "STATIC_ROOT", tmp_path)
    app = FastAPI()
    app.include_router(dw.router, prefix="/api")
    app.dependency_overrides[dw.get_current_user] = lambda: object()
    app.dependency_overrides[dw.get_db] = lambda: None
    calls = []

    async def fake_access(user, db, pid):
        calls.append(pid)
        if int(pid) == 404:
            from fastapi import HTTPException
            raise HTTPException(status_code=404, detail="x")
    monkeypatch.setattr(dw, "require_project_access", fake_access)
    c = TestClient(app); c.access_calls = calls; c.root = tmp_path
    return c


def _plan_body(**kw):
    base = {"mode": "mv", "models": ["a"], "allowed_models": ["a"], "project_id": 3,
            "shots": [{"shot_no": 1, "prompt": "p", "duration_s": 5, "character_refs": ["/static/generated/c.png"]}]}
    base.update(kw); return base


def test_plan_resolves_character_urls_to_local_paths(client):
    f = client.root / "generated" / "c.png"; f.parent.mkdir(); f.write_bytes(b"x")
    r = client.post("/api/director-workflow/plan", json=_plan_body())
    assert r.status_code == 200, r.text
    assert r.json()["shots"][0]["body"]["refs"] == [str(f.resolve())]
    assert client.access_calls == [3]


def test_plan_rejects_unresolvable_ref_and_foreign_project(client):
    assert client.post("/api/director-workflow/plan", json=_plan_body()).status_code == 400  # file missing
    assert client.post("/api/director-workflow/plan", json=_plan_body(project_id=404)).status_code == 404


def test_status_endpoint_reports_real_files(client):
    state.save_shot(client.root, 3, 1, b"v" * 2048)
    r = client.get("/api/director-workflow/status/3")
    assert r.json()["generated"] == [1] and r.json()["assembled_url"] is None
    assert client.get("/api/director-workflow/status/404").status_code == 404


@need_ffmpeg
def test_assemble_endpoint_requires_all_shots_then_writes_assembled(client):
    clip = client.root / "tmp.mp4"; _clip(clip)
    data = clip.read_bytes()
    state.save_shot(client.root, 3, 1, data)
    body = {"project_id": 3, "mode": "mv", "expected_shots": [1, 2]}
    assert client.post("/api/director-workflow/assemble", json=body).status_code == 409
    state.save_shot(client.root, 3, 2, data)
    r = client.post("/api/director-workflow/assemble", json=body)
    assert r.status_code == 200, r.text
    assert r.json()["music"] == "lead" and r.json()["url"].endswith("/p3/assembled.mp4")
    assert client.get("/api/director-workflow/status/3").json()["assembled_url"]


def test_assemble_rejects_bad_mode_and_missing_music(client):
    assert client.post("/api/director-workflow/assemble", json={"project_id": 3, "mode": "x", "expected_shots": [1]}).status_code == 400
    state.save_shot(client.root, 3, 1, b"v" * 2048)
    r = client.post("/api/director-workflow/assemble", json={"project_id": 3, "mode": "mv", "expected_shots": [1], "music_url": "/static/nope.mp3"})
    assert r.status_code == 400


def test_render_saves_shots_into_project_state(client, monkeypatch):
    f = client.root / "generated" / "c.png"; f.parent.mkdir(); f.write_bytes(b"x")
    monkeypatch.setattr(dw, "_client_factory", lambda: object())
    monkeypatch.setattr(dw.tela, "render_shot", lambda tr, plan, **k: b"m" * 2048)
    r = client.post("/api/director-workflow/render", json=_plan_body(confirm_gpu=True))
    assert r.status_code == 200, r.text
    assert state.status(client.root, 3)["generated"] == [1]
    assert r.json()["shots"][0]["url"] == "/static/generated/director/p3/shot_001.mp4"


def test_inpaint_endpoint_needs_gpu_confirm_and_saves_png(client, monkeypatch):
    (client.root / "generated").mkdir()
    for n in ("c.png", "m.png"):
        (client.root / "generated" / n).write_bytes(b"x")
    body = {"project_id": 3, "canvas": "/static/generated/c.png", "mask": "/static/generated/m.png", "prompt": "p", "denoise": 0.5, "confirm_gpu": False}
    assert client.post("/api/director-workflow/inpaint", json=body).status_code == 400
    monkeypatch.setattr(dw, "_client_factory", lambda: object())
    monkeypatch.setattr(dw.tela, "render_inpaint", lambda tr, plan: PNG)
    r = client.post("/api/director-workflow/inpaint", json={**body, "confirm_gpu": True})
    assert r.status_code == 200, r.text
    assert r.json()["url"].startswith("/static/generated/director/p3/inpaint_")


@need_ffmpeg
def test_assemble_inputs_follow_shot_no_not_list_order(tmp_path, monkeypatch):
    a, b = tmp_path / "a.mp4", tmp_path / "b.mp4"; _clip(a, "red"); _clip(b, "blue")
    seen = []
    real = subprocess.run

    def spy(cmd, *args, **kw):
        if "-filter_complex" in cmd:
            seen.append([cmd[i + 1] for i, c in enumerate(cmd) if c == "-i"])
        return real(cmd, *args, **kw)
    monkeypatch.setattr(asm.subprocess, "run", spy)
    asm.assemble([(2, b), (1, a)], tmp_path / "o.mp4", music=None, role="bed", ffmpeg=FFMPEG)
    assert seen == [[str(a), str(b)]]


@need_ffmpeg
def test_original_preserves_last_video_with_short_audio(tmp_path):
    first, last, out = [tmp_path / name for name in ("first.mp4", "last.mp4", "out.mp4")]
    _clip(first)
    subprocess.run(
        [FFMPEG, "-y", "-f", "lavfi", "-i", "color=blue:s=320x240:d=2",
         "-f", "lavfi", "-i", "sine=d=0.4", "-c:v", "libx264", "-c:a", "aac", str(last)],
        check=True, capture_output=True,
    )
    asm.assemble([(1, first), (2, last)], out, music=None, role="bed", ffmpeg=FFMPEG, audio_mode="original")
    assert asm._video_duration(FFMPEG, out) == pytest.approx(3, abs=0.05)


@need_ffmpeg
def test_original_replaces_model_voices_and_adds_room_tone(tmp_path):
    import array
    import sys

    audio = tmp_path / "audio"
    audio.mkdir()
    clips = []
    for number, frequency in enumerate((220, 880, 660), start=1):
        video = tmp_path / f"shot_{number:03d}.mp4"
        subprocess.run([FFMPEG, "-v", "error", "-f", "lavfi", "-i", "color=s=64x64:r=24:d=1",
                        "-f", "lavfi", "-i", f"sine=f={frequency}:d=1",
                        "-c:v", "libx264", "-c:a", "aac", str(video)], check=True, capture_output=True)
        clips.append((number, video))
    for name, frequency in (("shot_001_role2", 550), ("shot_001_role1", 440), ("shot_002_role1", 440)):
        subprocess.run([FFMPEG, "-v", "error", "-f", "lavfi", "-i", f"sine=f={frequency}:d=0.25",
                        str(audio / f"{name}.wav")], check=True, capture_output=True)
    out = tmp_path / "assembled.mp4"
    asm.assemble(clips, out, music=None, role="bed", ffmpeg=FFMPEG, audio_mode="original")
    assert asm._video_duration(FFMPEG, out) == pytest.approx(3, abs=0.04)
    decoded = subprocess.run([FFMPEG, "-v", "error", "-i", str(out), "-vn",
                              "-ar", "8000", "-ac", "1", "-f", "s16le", "pipe:1"],
                             check=True, capture_output=True)
    samples = array.array("h", decoded.stdout)
    if sys.byteorder == "big":
        samples.byteswap()
    for at, expected in ((0.06, 440), (0.31, 550), (1.06, 440)):
        start = round(at * 8000)
        segment = samples[start:start + 800]
        crossing_count = sum(a <= 0 < b for a, b in zip(segment, segment[1:]))
        assert crossing_count * 10 == pytest.approx(expected, abs=15)
    empty_shot = samples[round(2.06 * 8000):round(2.9 * 8000)]
    assert 0 < max(map(abs, empty_shot)) < 300
    room = samples[5200:6000]
    assert 0 < max(map(abs, room)) < 300
