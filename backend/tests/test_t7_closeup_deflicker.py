"""W4225 T7：近景／特寫自動裁切場景局部背景（根治掉白底）＋組裝層選配輕量去閃爍。零 GPU；裁切用真圖、deflicker 用真 FFmpeg。"""
from __future__ import annotations

import os
import re
import shutil
import subprocess
from pathlib import Path

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from PIL import Image

from app.api import director_workflow as dw
from app.services import director_assemble as asm
from app.services import director_scene_crop as crop
from app.services import director_state as state

FFMPEG = shutil.which("ffmpeg")
need_ffmpeg = pytest.mark.skipif(FFMPEG is None, reason="ffmpeg missing")


def _client():
    app = FastAPI()
    app.include_router(dw.router, prefix="/api")
    app.dependency_overrides[dw.get_current_user] = lambda: object()
    app.dependency_overrides[dw.get_db] = lambda: None
    return TestClient(app)


def _scene_png(path: Path, w: int = 480, h: int = 832) -> None:
    """真圖：上半紅、下半藍（驗證裁切取上方區域）。"""
    top = Image.new("RGB", (w, h // 2), (200, 40, 40))
    bottom = Image.new("RGB", (w, h - h // 2), (40, 60, 200))
    img = Image.new("RGB", (w, h))
    img.paste(top, (0, 0))
    img.paste(bottom, (0, h // 2))
    path.parent.mkdir(parents=True, exist_ok=True)
    img.save(path, format="PNG")


# ---- ① crop_closeup_scene_bg 真圖裁切 ----

def test_crop_closeup_scene_bg_real_image_same_size_red_top(tmp_path):
    scene = tmp_path / "p1" / "scene1_main.png"
    _scene_png(scene, 480, 832)
    dest = tmp_path / "p1" / "scenes" / "closeup_test.png"
    out = crop.crop_closeup_scene_bg(scene, dest)
    assert out is not None and out == dest
    assert dest.is_file() and dest.stat().st_size > 0
    assert dest.read_bytes() != scene.read_bytes()
    with Image.open(dest) as im:
        assert im.format == "PNG"
        assert im.size == (480, 832)  # 放大回原解析度
        # 裁切區中心偏上 → 輸出上方對應來源上半（紅主導）
        top_third = im.crop((0, 0, 480, 277)).resize((1, 1)).getpixel((0, 0))
        assert top_third[0] > top_third[2]  # R > B


def test_crop_fail_safe_missing_file(tmp_path):
    assert crop.crop_closeup_scene_bg(tmp_path / "nope.png", tmp_path / "out.png") is None


def test_crop_fail_safe_corrupt_image(tmp_path):
    bad = tmp_path / "bad.png"
    bad.write_bytes(b"not an image")
    assert crop.crop_closeup_scene_bg(bad, tmp_path / "out.png") is None


def test_crop_reuses_existing_dest(tmp_path):
    scene = tmp_path / "p1" / "scene1_main.png"
    _scene_png(scene, 64, 64)
    dest = tmp_path / "p1" / "scenes" / "closeup_x.png"
    dest.parent.mkdir(parents=True)
    dest.write_bytes(b"cached")
    out = crop.crop_closeup_scene_bg(scene, dest)
    assert out == dest and dest.read_bytes() == b"cached"  # 既有非空直接reuse，不重裁


# ---- ① 判定函式 ----

@pytest.mark.parametrize("v", ["特寫", "特写", "近景", "大特寫", "大特写", "中近景",
                               "close_up", "closeup", "close-up", "cu", "ecu", "mcu",
                               "extreme_close_up", "extreme_closeup", "medium_close_up", "Medium_Close_Up"])
def test_is_closeup_size_true(v):
    assert crop.is_closeup_size(v) is True


@pytest.mark.parametrize("v", ["中景", "全景", "遠景", "大遠景", "medium", "wide", "full",
                               "medium_wide", "extreme_wide", "", "insert", "pov",
                               "over_the_shoulder", "ots", "close_medium"])
def test_is_closeup_size_false(v):
    assert crop.is_closeup_size(v) is False


def test_is_scene_file():
    assert crop.is_scene_file("/x/p1/scene1_main.png") is True
    assert crop.is_scene_file("/x/p1/scene2_reverse.png") is True
    assert crop.is_scene_file("/x/p1/scene12_main.png") is True
    assert crop.is_scene_file("/x/p1/shot_001.png") is False
    assert crop.is_scene_file("/x/p1/scene1_main.jpg") is False
    assert crop.is_scene_file("/x/other/scene1_main.png") is False  # 上層必須是 p{pid}


# ---- ① plan 端點整合：近景換裁切圖、各條件不觸發、fail-safe ----

def test_plan_endpoint_closeup_replaces_scene_with_crop(monkeypatch, tmp_path):
    monkeypatch.setattr(dw, "STATIC_ROOT", tmp_path)
    p1 = tmp_path / "generated" / "director" / "p1"
    _scene_png(p1 / "scene1_main.png", 480, 832)
    r = _client().post("/api/director-workflow/plan", json={
        "mode": "short_drama", "ref_cap": 12, "models": ["a"], "allowed_models": ["a"],
        "shots": [{"shot_no": 1, "prompt": "p", "duration_s": 5,
                   "refs": ["/static/generated/director/p1/scene1_main.png"],
                   "shot_size": "特寫", "has_scene_ref": True}]})
    assert r.status_code == 200, r.text
    body_refs = r.json()["shots"][0]["body"]["refs"]
    assert len(body_refs) == 1
    crops = list((p1 / "scenes").glob("closeup_*.png"))
    assert len(crops) == 1, "裁切產物寫入 p1/scenes/"
    assert body_refs[0] == str(crops[0])
    assert "scene1_main" not in body_refs[0]


@pytest.mark.parametrize("shot_size,has_scene,refs,n_files", [
    ("中景", True, ["/static/generated/director/p1/scene1_main.png"], 1),   # 非近景
    ("特寫", False, ["/static/generated/director/p1/scene1_main.png"], 1),  # 無場景標記
    ("特寫", True, ["/static/r.png"], 1),                                    # refs 內無場景圖
])
def test_plan_endpoint_non_qualifying_keeps_scene(monkeypatch, tmp_path, shot_size, has_scene, refs, n_files):
    monkeypatch.setattr(dw, "STATIC_ROOT", tmp_path)
    p1 = tmp_path / "generated" / "director" / "p1"
    _scene_png(p1 / "scene1_main.png", 480, 832)
    (tmp_path / "r.png").write_bytes(b"x")
    r = _client().post("/api/director-workflow/plan", json={
        "mode": "short_drama", "ref_cap": 12, "models": ["a"], "allowed_models": ["a"],
        "shots": [{"shot_no": 1, "prompt": "p", "duration_s": 5, "refs": refs,
                   "shot_size": shot_size, "has_scene_ref": has_scene}]})
    assert r.status_code == 200, r.text
    assert not (p1 / "scenes").exists(), "不符合條件不裁切"


def test_plan_endpoint_two_scene_images_keeps(monkeypatch, tmp_path):
    monkeypatch.setattr(dw, "STATIC_ROOT", tmp_path)
    p1 = tmp_path / "generated" / "director" / "p1"
    _scene_png(p1 / "scene1_main.png", 480, 832)
    _scene_png(p1 / "scene1_reverse.png", 480, 832)
    r = _client().post("/api/director-workflow/plan", json={
        "mode": "short_drama", "ref_cap": 12, "models": ["a"], "allowed_models": ["a"],
        "shots": [{"shot_no": 1, "prompt": "p", "duration_s": 5,
                   "refs": ["/static/generated/director/p1/scene1_main.png",
                            "/static/generated/director/p1/scene1_reverse.png"],
                   "shot_size": "特寫", "has_scene_ref": True}]})
    assert r.status_code == 200, r.text
    assert not (p1 / "scenes").exists(), "兩張場景圖（有反打角）不裁切"


def test_plan_endpoint_ref_cap_reached_keeps(monkeypatch, tmp_path):
    monkeypatch.setattr(dw, "STATIC_ROOT", tmp_path)
    p1 = tmp_path / "generated" / "director" / "p1"
    _scene_png(p1 / "scene1_main.png", 480, 832)
    for i in range(2):
        (tmp_path / f"r{i}.png").write_bytes(b"x")
    r = _client().post("/api/director-workflow/plan", json={
        "mode": "short_drama", "ref_cap": 2, "models": ["a"], "allowed_models": ["a"],
        "shots": [{"shot_no": 1, "prompt": "p", "duration_s": 5,
                   "refs": ["/static/generated/director/p1/scene1_main.png",
                            "/static/r0.png", "/static/r1.png"],
                   "shot_size": "近景", "has_scene_ref": True}]})
    assert r.status_code == 200, r.text
    assert not (p1 / "scenes").exists(), "張數達 ref_cap 上限不裁切"


def test_plan_endpoint_crop_fail_safe_keeps_scene(monkeypatch, tmp_path):
    monkeypatch.setattr(dw, "STATIC_ROOT", tmp_path)
    p1 = tmp_path / "generated" / "director" / "p1"
    bad = p1 / "scene1_main.png"
    bad.parent.mkdir(parents=True)
    bad.write_bytes(b"corrupt png")  # 路徑合法但讀不懂 → fail-safe 退回原圖
    r = _client().post("/api/director-workflow/plan", json={
        "mode": "short_drama", "ref_cap": 12, "models": ["a"], "allowed_models": ["a"],
        "shots": [{"shot_no": 1, "prompt": "p", "duration_s": 5,
                   "refs": ["/static/generated/director/p1/scene1_main.png"],
                   "shot_size": "特寫", "has_scene_ref": True}]})
    assert r.status_code == 200, r.text
    body_refs = r.json()["shots"][0]["body"]["refs"]
    assert body_refs[0] == str(bad), "裁切失敗退回原場景圖，絕不阻斷出片"


# ---- ② assemble deflicker 真 FFmpeg ----

def _clip(path: Path, color: str = "red", secs: int = 1, size: str = "320x240") -> None:
    subprocess.run([FFMPEG, "-y", "-f", "lavfi", "-i", f"color=c={color}:s={size}:d={secs}:r=24",
                    "-c:v", "libx264", "-pix_fmt", "yuv420p", str(path)], check=True, capture_output=True)


def _dur(path: Path) -> float:
    r = subprocess.run([FFMPEG, "-i", str(path)], capture_output=True, text=True)
    m = re.search(r"Duration: (\d+):(\d+):([\d.]+)", r.stderr)
    return int(m[1]) * 3600 + int(m[2]) * 60 + float(m[3])


@need_ffmpeg
def test_assemble_deflicker_true_valid_mp4_same_duration(tmp_path):
    a = tmp_path / "a.mp4"; _clip(a, "red", 1)
    b = tmp_path / "b.mp4"; _clip(b, "blue", 2)
    out = tmp_path / "o.mp4"
    asm.assemble([(1, a), (2, b)], out, music=None, role="bed", ffmpeg=FFMPEG, deflicker=True)
    assert out.is_file() and out.stat().st_size > 512
    assert abs(_dur(out) - 3.0) < 0.25, "片長不截短"


@need_ffmpeg
def test_assemble_deflicker_false_keeps_original_behavior(tmp_path):
    a = tmp_path / "a.mp4"; _clip(a, "red", 1)
    out = tmp_path / "o.mp4"
    asm.assemble([(1, a)], out, music=None, role="bed", ffmpeg=FFMPEG, deflicker=False)
    assert out.is_file() and out.stat().st_size > 512
    assert abs(_dur(out) - 1.0) < 0.25


@need_ffmpeg
def test_assemble_deflicker_with_original_audio_mode(tmp_path):
    a = tmp_path / "a.mp4"; _clip(a, "red", 2)  # 無音軌 → original 模式靜音補齊仍不崩潰
    out = tmp_path / "o.mp4"
    asm.assemble([(1, a)], out, music=None, role="bed", ffmpeg=FFMPEG,
                 audio_mode="original", deflicker=True)
    assert out.is_file() and out.stat().st_size > 512
    assert abs(_dur(out) - 2.0) < 0.25


@need_ffmpeg
def test_assemble_endpoint_passes_deflicker(monkeypatch, tmp_path):
    monkeypatch.setattr(dw, "STATIC_ROOT", tmp_path)

    async def fake_access(user, db, pid):
        return None

    monkeypatch.setattr(dw, "require_project_access", fake_access)
    state.save_shot(tmp_path, 1, 1, b"x" * 10)
    seen: dict = {}

    def fake_assemble(clips, out, **kw):
        seen.update(kw)
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_bytes(b"z" * 600)
        return out

    monkeypatch.setattr(dw.asm, "assemble", fake_assemble)
    r = _client().post("/api/director-workflow/assemble", json={
        "project_id": 1, "mode": "short_drama", "expected_shots": [1], "deflicker": True})
    assert r.status_code == 200, r.text
    assert seen.get("deflicker") is True
    seen.clear()
    r2 = _client().post("/api/director-workflow/assemble", json={
        "project_id": 1, "mode": "short_drama", "expected_shots": [1]})
    assert r2.status_code == 200, r2.text
    assert seen.get("deflicker") is False, "預設 False 向後相容"


# ---- W4229 安全與邊界反例 ----

def test_crop_fail_safe_dest_escapes_static_root_via_symlink(tmp_path):
    """W4229 ①：scenes 目錄是 symlink 指向 STATIC_ROOT 外 → dest 越出 root → 安全退回（None），絕不寫到外面。"""
    root = tmp_path / "static"
    p1 = root / "generated" / "director" / "p1"
    _scene_png(p1 / "scene1_main.png", 64, 64)
    outside = tmp_path / "outside"
    outside.mkdir()
    os.symlink(outside, p1 / "scenes", target_is_directory=True)
    dest = p1 / "scenes" / "closeup_x.png"
    out = crop.crop_closeup_scene_bg(p1 / "scene1_main.png", dest, root=root)
    assert out is None
    assert not (outside / "closeup_x.png").exists(), "絕不寫到 root 外"


def test_crop_dest_containment_mismatched_root(tmp_path):
    """W4229 ①（無 symlink）：dest 不被給定 root 包含 → None。"""
    p1 = tmp_path / "p1"
    _scene_png(p1 / "scene1_main.png", 64, 64)
    dest = p1 / "scenes" / "closeup_x.png"
    out = crop.crop_closeup_scene_bg(p1 / "scene1_main.png", dest, root=tmp_path / "elsewhere")
    assert out is None


def test_plan_endpoint_character_refs_count_toward_ref_cap(monkeypatch, tmp_path):
    """W4229 ②：角色圖＋場景圖總數超過 ref_cap → 尾端場景圖會被裁掉 → 絕不裁切（即使 refs 自身未達上限）。"""
    monkeypatch.setattr(dw, "STATIC_ROOT", tmp_path)
    p1 = tmp_path / "generated" / "director" / "p1"
    _scene_png(p1 / "scene1_main.png", 480, 832)
    (tmp_path / "c1.png").write_bytes(b"x")
    (tmp_path / "c2.png").write_bytes(b"x")
    r = _client().post("/api/director-workflow/plan", json={
        "mode": "short_drama", "ref_cap": 2, "models": ["a"], "allowed_models": ["a"],
        "shots": [{"shot_no": 1, "prompt": "p", "duration_s": 5,
                   "refs": ["/static/generated/director/p1/scene1_main.png"],
                   "character_refs": ["/static/c1.png", "/static/c2.png"],
                   "shot_size": "特寫", "has_scene_ref": True}]})
    assert r.status_code == 200, r.text
    assert not (p1 / "scenes").exists(), "角色＋場景總數超過 ref_cap → 絕不裁切"


def test_closeup_dest_for_stat_failure_returns_none(tmp_path):
    """W4229 ③：場景檔不存在（stat 失敗）→ closeup_dest_for 回 None，絕不中斷出片。"""
    assert crop.closeup_dest_for(tmp_path / "p1" / "scene1_main.png") is None


def test_plan_endpoint_mixed_media_drops_scene_no_crop(monkeypatch, tmp_path):
    """W4231 ①：混合影音 10 張圖（圖片上限 min(ref_cap,9)=9）→ 尾端場景圖被裁掉 → 絕不裁切。"""
    monkeypatch.setattr(dw, "STATIC_ROOT", tmp_path)
    p1 = tmp_path / "generated" / "director" / "p1"
    _scene_png(p1 / "scene1_main.png", 64, 64)
    for i in range(9):
        (tmp_path / f"r{i}.png").write_bytes(b"x")
    (tmp_path / "a.wav").write_bytes(b"x")
    refs = [f"/static/r{i}.png" for i in range(9)] + ["/static/generated/director/p1/scene1_main.png"]
    r = _client().post("/api/director-workflow/plan", json={
        "mode": "short_drama", "ref_cap": 12, "models": ["a"], "allowed_models": ["a"],
        "shots": [{"shot_no": 1, "prompt": "p", "duration_s": 5,
                   "refs": refs, "audio_refs": ["/static/a.wav"],
                   "shot_size": "特寫", "has_scene_ref": True}]})
    assert r.status_code == 200, r.text
    assert not (p1 / "scenes").exists(), "混合影音 10 張圖：圖片上限 9 裁掉尾端場景圖 → 絕不裁切"


def test_plan_endpoint_pure_images_16_drops_scene_no_crop(monkeypatch, tmp_path):
    """W4231 ②：純圖 16 張（圖片上限 min(ref_cap,15)=15，即使 ref_cap=16）→ 尾端場景圖被裁掉 → 絕不裁切。"""
    monkeypatch.setattr(dw, "STATIC_ROOT", tmp_path)
    p1 = tmp_path / "generated" / "director" / "p1"
    _scene_png(p1 / "scene1_main.png", 64, 64)
    for i in range(15):
        (tmp_path / f"r{i}.png").write_bytes(b"x")
    refs = [f"/static/r{i}.png" for i in range(15)] + ["/static/generated/director/p1/scene1_main.png"]
    r = _client().post("/api/director-workflow/plan", json={
        "mode": "short_drama", "ref_cap": 16, "models": ["a"], "allowed_models": ["a"],
        "shots": [{"shot_no": 1, "prompt": "p", "duration_s": 5,
                   "refs": refs, "shot_size": "特寫", "has_scene_ref": True}]})
    assert r.status_code == 200, r.text
    assert not (p1 / "scenes").exists(), "純圖 16 張：圖片上限 15 裁掉尾端場景圖 → 絕不裁切"