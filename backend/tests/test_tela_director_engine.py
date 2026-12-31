"""導演台 tela 出片引擎接線（W4117）：請求建構、參考上限、模型複選、fail-closed。零 GPU，全用假傳輸。"""
from __future__ import annotations

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.services import tela_serve_client as t


def _shot(**kw):
    base = {"shot_no": 1, "prompt": "雨夜街頭", "duration_s": 6, "refs": ["c1.png", "c2.png"]}
    base.update(kw)
    return base


def test_ref_cap_constants():
    assert t.REF_DEFAULT == 12 and t.REF_MAX == 15


def test_body_caps_refs_character_first_and_reports_dropped():
    refs = [f"e{i}.png" for i in range(20)]
    plan = t.build_shot_request(_shot(refs=refs, character_refs=["c1.png", "c2.png"]), mode="short_drama", ref_cap=12)
    assert plan.body["refs"][:2] == ["c1.png", "c2.png"]
    assert len(plan.body["refs"]) == 12 and plan.dropped_refs == 10


def test_ref_cap_clamped_to_15_and_min_1():
    refs = [f"e{i}.png" for i in range(30)]
    assert len(t.build_shot_request(_shot(refs=refs), mode="mv", ref_cap=99).body["refs"]) == 15
    assert len(t.build_shot_request(_shot(refs=refs), mode="mv", ref_cap=0).body["refs"]) == 1


def test_duration_clamped_by_mode_and_converted_to_frames():
    drama = t.build_shot_request(_shot(duration_s=30), mode="short_drama")
    assert drama.duration_s == 15 and drama.body["frames"] == 15 * 24
    mv = t.build_shot_request(_shot(duration_s=30), mode="mv")
    assert mv.duration_s == 8
    assert t.build_shot_request(_shot(duration_s=1), mode="mv").duration_s == 5


def test_mode_sets_music_role_and_unknown_mode_rejected():
    assert t.build_shot_request(_shot(), mode="mv").music == "lead"
    assert t.build_shot_request(_shot(), mode="short_drama").music == "bed"
    with pytest.raises(t.TelaRequestError):
        t.build_shot_request(_shot(), mode="documentary")


def test_models_must_be_allowed_and_primary_first():
    allowed = ["a", "b", "c"]
    assert t.resolve_models(["b", "a"], allowed) == ["b", "a"]
    assert t.resolve_models(["b", "b", "a"], allowed) == ["b", "a"]
    with pytest.raises(t.TelaRequestError):
        t.resolve_models(["b", "zzz"], allowed)
    with pytest.raises(t.TelaRequestError):
        t.resolve_models([], allowed)


def test_empty_prompt_rejected():
    with pytest.raises(t.TelaRequestError):
        t.build_shot_request(_shot(prompt="  "), mode="mv")


def test_no_subtitles_default_appends_guard_once():
    """W4140：預設 no_subtitles=True 自動附加防字幕約束；已含則不重複；显式關閉則不附加。
    單圖參考（不觸發 W4195 場景護欄）， isolated 測 no_subtitles 行為。"""
    plan = t.build_shot_request(_shot(prompt="雨夜街頭", refs=["c1.png"]), mode="short_drama")
    assert plan.body["prompt"].startswith("雨夜街頭, no subtitles")
    assert plan.body["prompt"].count("no subtitles") == 1
    pre = t.build_shot_request(_shot(prompt="clean frame, no subtitles here", refs=["c1.png"]), mode="short_drama")
    assert pre.body["prompt"].lower().count("no subtitles") == 1
    off = t.build_shot_request(_shot(prompt="雨夜街頭", refs=["c1.png"]), mode="short_drama", no_subtitles=False)
    assert off.body["prompt"] == "雨夜街頭"


class _Fake:
    def __init__(self, statuses, content=b"x" * 2048):
        self.statuses, self.content, self.calls = list(statuses), content, []

    def post(self, path, body):
        self.calls.append(("POST", path)); return {"id": "v1"}

    def get_json(self, path):
        self.calls.append(("GET", path)); return self.statuses.pop(0)

    def get_bytes(self, path):
        self.calls.append(("BYTES", path)); return self.content


def test_render_polls_until_completed_and_returns_bytes():
    fake = _Fake([{"status": "running", "progress": 40}, {"status": "completed"}])
    plan = t.build_shot_request(_shot(), mode="mv")
    assert t.render_shot(fake, plan, sleep=lambda s: None) == b"x" * 2048
    assert ("BYTES", "/v1/videos/v1/content") in fake.calls


def test_render_failed_raises_and_never_returns_partial():
    fake = _Fake([{"status": "failed", "error": "oom"}])
    with pytest.raises(t.TelaRenderError, match="oom"):
        t.render_shot(fake, t.build_shot_request(_shot(), mode="mv"), sleep=lambda s: None)


def test_render_rejects_tiny_output():
    fake = _Fake([{"status": "completed"}], content=b"x")
    with pytest.raises(t.TelaRenderError):
        t.render_shot(fake, t.build_shot_request(_shot(), mode="mv"), sleep=lambda s: None)


def test_render_times_out():
    fake = _Fake([{"status": "running"}] * 50)
    with pytest.raises(t.TelaRenderError, match="逾時"):
        t.render_shot(fake, t.build_shot_request(_shot(), mode="mv"), sleep=lambda s: None, max_polls=3)


# ---- router ----
from app.api import director_workflow as dw  # noqa: E402


def _client():
    app = FastAPI()
    app.include_router(dw.router, prefix="/api")
    app.dependency_overrides[dw.get_current_user] = lambda: object()
    app.dependency_overrides[dw.get_db] = lambda: None
    return TestClient(app)


def test_plan_endpoint_dry_run_never_touches_gpu(monkeypatch, tmp_path):
    monkeypatch.setattr(dw, "STATIC_ROOT", tmp_path)
    for i in range(20):
        (tmp_path / f"r{i}.png").write_bytes(b"x")
    monkeypatch.setattr(dw, "_client_factory", lambda: (_ for _ in ()).throw(AssertionError("must not connect")))
    r = _client().post("/api/director-workflow/plan", json={
        "mode": "mv", "ref_cap": 15, "models": ["minimax-h3"], "allowed_models": ["minimax-h3", "x"],
        "shots": [{"shot_no": 1, "prompt": "p", "duration_s": 20, "refs": [f"/static/r{i}.png" for i in range(20)]}]})
    assert r.status_code == 200, r.text
    d = r.json()
    assert d["music"] == "lead" and d["shots"][0]["duration_s"] == 8
    assert len(d["shots"][0]["body"]["refs"]) == 15 and d["shots"][0]["dropped_refs"] == 5


def test_plan_endpoint_rejects_unknown_model_and_bad_mode():
    base = {"ref_cap": 12, "allowed_models": ["a"], "shots": [{"shot_no": 1, "prompt": "p", "duration_s": 5}]}
    assert _client().post("/api/director-workflow/plan", json={**base, "mode": "mv", "models": ["zz"]}).status_code == 400
    assert _client().post("/api/director-workflow/plan", json={**base, "mode": "bad", "models": ["a"]}).status_code == 400


def test_render_requires_explicit_gpu_confirmation():
    r = _client().post("/api/director-workflow/render", json={
        "mode": "mv", "models": ["a"], "allowed_models": ["a"], "confirm_gpu": False,
        "shots": [{"shot_no": 1, "prompt": "p", "duration_s": 5}]})
    assert r.status_code == 400 and "GPU" in r.text


def test_render_without_tela_base_url_fails_closed(monkeypatch):
    monkeypatch.delenv("FILMPRINT_TELA_BASE_URL", raising=False)
    r = _client().post("/api/director-workflow/render", json={
        "mode": "mv", "models": ["a"], "allowed_models": ["a"], "confirm_gpu": True,
        "shots": [{"shot_no": 1, "prompt": "p", "duration_s": 5}]})
    assert r.status_code == 503


def test_plan_endpoint_passes_no_subtitles(monkeypatch, tmp_path):
    """W4140：PlanIn.no_subtitles 預設 True 進請求；显式 False 不附加。"""
    monkeypatch.setattr(dw, "STATIC_ROOT", tmp_path)
    base = {"mode": "mv", "models": ["a"], "allowed_models": ["a"],
            "shots": [{"shot_no": 1, "prompt": "p", "duration_s": 5}]}
    d = _client().post("/api/director-workflow/plan", json=base).json()
    assert "no subtitles" in d["shots"][0]["body"]["prompt"]
    d2 = _client().post("/api/director-workflow/plan", json={**base, "no_subtitles": False}).json()
    assert d2["shots"][0]["body"]["prompt"] == "p"


# ---- W4145：MiniMax-H3 多模態參考上限（9圖/3音/3影、總計 12）----
def test_multimodal_refs_enforce_h3_caps():
    shot = _shot(character_refs=[f"c{i}.png" for i in range(12)], refs=[f"e{i}.png" for i in range(5)],
                 audio_refs=[f"a{i}.wav" for i in range(4)], video_refs=[f"v{i}.mp4" for i in range(4)])
    plan = t.build_shot_request(shot, mode="short_drama")
    assert len(plan.body["refs"]) <= 9          # 圖片上限 9
    assert len(plan.body["audio_refs"]) == 3    # 音訊上限 3
    assert len(plan.body.get("video_refs", [])) <= 3  # 影片上限 3（削至 0 時 key 省略）
    total = len(plan.body["refs"]) + len(plan.body.get("audio_refs", [])) + len(plan.body.get("video_refs", []))
    assert total <= 12                          # 三類總和硬上限 12
    assert plan.dropped_refs > 0                # 超額截斷有記錄


def test_multimodal_priority_trim_and_body_keys():
    shot = _shot(character_refs=["c1.png"], refs=["e1.png"], audio_refs=["a1.wav"], video_refs=["v1.mp4"])
    plan = t.build_shot_request(shot, mode="short_drama")
    assert plan.body["refs"] == ["c1.png", "e1.png"]
    assert plan.body["audio_refs"] == ["a1.wav"]
    assert plan.body["video_refs"] == ["v1.mp4"]
    assert plan.dropped_refs == 0


def test_legacy_path_unchanged_without_audio_video():
    """向後相容：未帶 audio/video refs 時維持既有 clamp 行為（cap 12→12、99→15、0→1），body 不帶新鍵。"""
    refs = [f"e{i}.png" for i in range(20)]
    plan = t.build_shot_request(_shot(refs=refs, character_refs=["c1.png", "c2.png"]), mode="short_drama", ref_cap=12)
    assert len(plan.body["refs"]) == 12 and plan.dropped_refs == 10
    assert "audio_refs" not in plan.body and "video_refs" not in plan.body
    assert len(t.build_shot_request(_shot(refs=refs), mode="mv", ref_cap=99).body["refs"]) == 15


def test_plan_endpoint_accepts_audio_video_refs_and_rejects_bad(monkeypatch, tmp_path):
    """W4145：ShotIn 收 audio_refs/video_refs（過 resolve_static_ref）；缺檔 400。"""
    monkeypatch.setattr(dw, "STATIC_ROOT", tmp_path)
    (tmp_path / "r.png").write_bytes(b"x")
    (tmp_path / "a.wav").write_bytes(b"x")
    (tmp_path / "v.mp4").write_bytes(b"x")
    base = {"mode": "mv", "models": ["a"], "allowed_models": ["a"],
            "shots": [{"shot_no": 1, "prompt": "p", "duration_s": 5, "refs": ["/static/r.png"],
                       "audio_refs": ["/static/a.wav"], "video_refs": ["/static/v.mp4"]}]}
    r = _client().post("/api/director-workflow/plan", json=base)
    assert r.status_code == 200, r.text
    body = r.json()["shots"][0]["body"]
    assert body["audio_refs"] and body["video_refs"]
    bad = {**base, "shots": [{**base["shots"][0], "audio_refs": ["/static/nope.wav"]}]}
    assert _client().post("/api/director-workflow/plan", json=bad).status_code == 400


# ---- W4145：tela 0.6.1 CLI 收編（CliTransport，零 GPU 單測）----
from types import SimpleNamespace  # noqa: E402
from pathlib import Path  # noqa: E402


class _FakeRunner:
    def __init__(self, rc=0):
        self.rc = rc
        self.calls = []

    def __call__(self, cmd, **kw):
        self.calls.append(cmd)
        out = cmd[cmd.index("-o") + 1]
        if self.rc == 0:
            Path(out).write_bytes(b"m" * 2048)
        return SimpleNamespace(returncode=self.rc, stdout=b"", stderr=b"" if self.rc == 0 else b"cli boom")


def test_cli_transport_renders_with_default_steps_refs_and_no_lora():
    fake = _FakeRunner()
    tr = t.CliTransport(r"tela.exe", runner=fake)
    res = tr.post("/v1/videos", {"prompt": "p", "frames": 121, "refs": ["r1.png", "r2.png"],
                                 "size": "480x832", "seed": 7})
    jid = res["id"]
    assert tr.get_json(f"/v1/videos/{jid}")["status"] == "completed"
    assert tr.get_bytes(f"/v1/videos/{jid}/content") == b"m" * 2048
    cmd = fake.calls[0]
    assert cmd[1] == "render"
    assert cmd[cmd.index("--steps") + 1] == "24"          # 預設 24 steps
    assert "--lora" not in cmd                             # 無 LoRA
    assert cmd.count("--ref") == 2                         # 每張參考圖一個 --ref
    assert cmd[cmd.index("--seed") + 1] == "7"
    assert cmd[cmd.index("--models") + 1] == t.CLI_DEFAULT_MODELS
    assert cmd[cmd.index("--checkpoint") + 1] == t.CLI_DEFAULT_CHECKPOINT


def test_cli_transport_failure_and_unsupported_path():
    tr = t.CliTransport(r"tela.exe", runner=_FakeRunner(rc=1))
    with pytest.raises(t.TelaRenderError):
        tr.post("/v1/videos", {"prompt": "p"})
    tr2 = t.CliTransport(r"tela.exe", runner=_FakeRunner())
    with pytest.raises(t.TelaRenderError):
        tr2.post("/v1/images/generations", {"prompt": "p"})  # CLI 模式不支援 inpaint


def test_client_factory_cli_mode_switch(monkeypatch):
    monkeypatch.setenv("FILMPRINT_TELA_MODE", "cli")
    monkeypatch.setenv("FILMPRINT_TELA_CLI_EXE", r"F:\tela.exe")
    assert isinstance(dw._client_factory(), t.CliTransport)
    # 未設 MODE：維持原本 HttpTransport／fail-closed 行為
    monkeypatch.delenv("FILMPRINT_TELA_MODE")
    monkeypatch.delenv("FILMPRINT_TELA_BASE_URL", raising=False)
    with pytest.raises(Exception):
        dw._client_factory()


# ---- W4152：本機 Qwen3-TTS 試聽代理（fail-closed）----
def test_tts_preview_voice_mapping():
    assert dw._resolve_tts_voice("沉穩男聲") == "Uncle_Fu"
    assert dw._resolve_tts_voice("冷靜旁白") == "Uncle_Fu"
    assert dw._resolve_tts_voice("知性女聲") == "Vivian"
    assert dw._resolve_tts_voice("溫柔女聲") == "Serena"
    assert dw._resolve_tts_voice("北京男聲") == "Dylan"
    assert dw._resolve_tts_voice("四川男聲") == "Eric"
    assert dw._resolve_tts_voice("Vivian") == "Vivian"        # 已知 ID 直收
    assert dw._resolve_tts_voice("uncle_fu") == "Uncle_Fu"    # 大小寫不敏感
    with pytest.raises(dw.HTTPException) as error:
        dw._resolve_tts_voice("mystery-voice")
    assert error.value.status_code == 400
    assert dw._resolve_tts_voice("") == "Uncle_Fu"


def test_tts_preview_proxies_wav_with_mapped_voice(monkeypatch):
    monkeypatch.delenv("LOCAL_QWEN3_TTS_BASE_URL", raising=False)
    captured = {}

    def fake_post(base, payload):
        captured.update(base=base, payload=payload)
        return b"RIFF-fake-wav"

    monkeypatch.setattr(dw, "_TTS_POST", fake_post)
    r = _client().post("/api/director-workflow/tts-preview",
                       json={"text": "你好世界", "voice": "知性女聲", "language": "Chinese"})
    assert r.status_code == 200, r.text
    assert r.headers["content-type"].startswith("audio/wav")
    assert r.content == b"RIFF-fake-wav"
    assert captured["base"] == "http://127.0.0.1:8190"  # 預設本機上游
    p = captured["payload"]
    assert p["voice"] == "Vivian" and p["input"] == "你好世界"
    assert p["response_format"] == "wav" and p["language"] == "Chinese"


def test_tts_preview_default_voice_is_uncle_fu(monkeypatch):
    monkeypatch.delenv("LOCAL_QWEN3_TTS_BASE_URL", raising=False)
    captured = {}
    monkeypatch.setattr(dw, "_TTS_POST", lambda base, payload: captured.update(payload=payload) or b"x" * 2048)
    r = _client().post("/api/director-workflow/tts-preview", json={"text": "hi"})
    assert r.status_code == 200
    assert captured["payload"]["voice"] == "Uncle_Fu"


def test_tts_preview_fail_closed_502_on_upstream_error(monkeypatch):
    monkeypatch.delenv("LOCAL_QWEN3_TTS_BASE_URL", raising=False)

    def boom(base, payload):
        raise ConnectionError("connection refused")

    monkeypatch.setattr(dw, "_TTS_POST", boom)
    r = _client().post("/api/director-workflow/tts-preview", json={"text": "hi"})
    assert r.status_code == 502
    assert "Traceback" not in r.text  # fail-closed，不噴堆疊


def test_tts_preview_rejects_non_local_base(monkeypatch):
    monkeypatch.setenv("LOCAL_QWEN3_TTS_BASE_URL", "http://evil.example.com:8190")
    r = _client().post("/api/director-workflow/tts-preview", json={"text": "hi"})
    assert r.status_code == 503


def test_tts_preview_validation():
    c = _client()
    assert c.post("/api/director-workflow/tts-preview", json={"text": ""}).status_code == 422
    assert c.post("/api/director-workflow/tts-preview", json={"text": "x" * 501}).status_code == 422
    assert c.post("/api/director-workflow/tts-preview", json={"text": "hi", "evil": 1}).status_code == 422


# ---- W4156：MiniMax-H3 Skill 逐鏡提示詞格式化（純確定性、零 LLM、零 GPU）----
def test_h3_format_shot_binds_characters_and_guardrails():
    c = _client()
    r = c.post("/api/director-workflow/h3-format-shot", json={
        "description": "雨夜街頭，賽車駛過",
        "shot_size": "全景", "camera_angle": "低角度", "camera_movement": "推軌",
        "bindings": [
            {"role_slot": 2, "name": "阿凱", "appearance": "短髮、皮夾克"},
            {"role_slot": 1, "name": "小美", "appearance": "黑色長髮、紅色外套"},
        ],
        "has_blockout_video": True,
        "inherit_prev_frame": True,
        "no_subtitles": True,
    })
    assert r.status_code == 200, r.text
    p = r.json()["prompt"]
    assert "雨夜街頭" in p and "全景" in p and "低角度" in p and "推軌" in p
    # 角色按 role_slot 排序＋外觀寫死＋Audio 綁定防搶話
    assert "<Picture 1> 是小美，黑色長髮、紅色外套" in p
    assert "<Picture 2> 是阿凱，短髮、皮夾克" in p
    assert "<Audio 1>" in p and "<Audio 2>" in p and "不得搶話" in p
    assert p.index("<Picture 1>") < p.index("<Picture 2>")  # 依 role_slot 排序
    # 三護欄
    assert "僅參考 <Video 1> 走位運鏡" in p and "完全忽略灰模材質" in p and "外觀嚴格取自參考圖片" in p
    assert "首幀" in p
    assert "no subtitles" in p


def test_h3_format_shot_minimal_and_validation():
    c = _client()
    r = c.post("/api/director-workflow/h3-format-shot", json={"description": "空鏡頭"})
    assert r.status_code == 200, r.text
    p = r.json()["prompt"]
    assert p.startswith("空鏡頭")
    assert "<Video 1>" not in p and "首幀" not in p and "<Picture" not in p
    assert "no subtitles" in p  # no_subtitles 預設 True（產品無字幕鎖定）
    assert c.post("/api/director-workflow/h3-format-shot", json={"description": ""}).status_code == 422
    assert c.post("/api/director-workflow/h3-format-shot", json={"description": "x", "evil": 1}).status_code == 422
    assert c.post("/api/director-workflow/h3-format-shot", json={
        "description": "x", "bindings": [{"role_slot": 4, "name": "a", "appearance": "b"}]}).status_code == 422
    # 確定性：同輸入同輸出
    p2 = c.post("/api/director-workflow/h3-format-shot", json={"description": "空鏡頭"}).json()["prompt"]
    assert p2 == p


# ---- W4158：本機 LoRA 清單 ----
def test_loras_endpoint_scans_and_kinds(tmp_path, monkeypatch):
    (tmp_path / "image_flux_x.safetensors").write_bytes(b"x")
    (tmp_path / "plain.safetensors").write_bytes(b"x")
    (tmp_path / "h3_video_v2.safetensors").write_bytes(b"x")
    sub = tmp_path / "sub"
    sub.mkdir()
    (sub / "wan_ltx_a.safetensors").write_bytes(b"x")
    deep = sub / "deep"
    deep.mkdir()
    (deep / "too_deep.safetensors").write_bytes(b"x")  # 超過一層子目錄 → 不收
    (tmp_path / "notes.txt").write_bytes(b"x")
    monkeypatch.setenv("FILMPRINT_LORA_DIR", str(tmp_path))
    r = _client().get("/api/director-workflow/loras")
    assert r.status_code == 200, r.text
    loras = {l["name"]: l for l in r.json()["loras"]}
    assert loras["image_flux_x.safetensors"]["kind"] == "image"
    assert loras["plain.safetensors"]["kind"] == "any"
    assert loras["h3_video_v2.safetensors"]["kind"] == "video"
    assert loras["wan_ltx_a.safetensors"]["kind"] == "video"
    assert loras["wan_ltx_a.safetensors"]["rel_path"] == "sub/wan_ltx_a.safetensors"
    assert "too_deep.safetensors" not in loras and "notes.txt" not in loras


def test_loras_endpoint_missing_dir_empty(tmp_path, monkeypatch):
    monkeypatch.setenv("FILMPRINT_LORA_DIR", str(tmp_path / "nope"))
    assert _client().get("/api/director-workflow/loras").json() == {"loras": []}


# ---- W4158：LoRA 參數與 Seed 真接線 ----
def test_build_shot_request_passes_loras_and_seed():
    shot = _shot(loras=[{"name": "mylora", "weight": 0.8}], seed=42)
    plan = t.build_shot_request(shot, mode="short_drama")
    assert plan.body["loras"] == [{"name": "mylora", "weight": 0.8}]
    assert plan.body["seed"] == 42  # seed 仍正確透傳
    plan2 = t.build_shot_request(_shot(), mode="short_drama")
    assert "loras" not in plan2.body  # 空 loras 不寫鍵
    with pytest.raises(t.TelaRequestError):
        t.build_shot_request(_shot(loras=[{"name": "x", "weight": 3.0}]), mode="short_drama")
    with pytest.raises(t.TelaRequestError):
        t.build_shot_request(_shot(loras=[{"name": "", "weight": 1.0}]), mode="short_drama")


def test_cli_transport_emits_lora_flags():
    fake = _FakeRunner()
    res = t.CliTransport(r"tela.exe", runner=fake).post(
        "/v1/videos", {"prompt": "p", "frames": 121, "seed": 7,
                       "loras": [{"name": "mylora", "weight": 0.75}]})
    cmd = fake.calls[0]
    assert "--lora" in cmd and cmd[cmd.index("--lora") + 1] == "mylora:0.75"
    assert cmd[cmd.index("--seed") + 1] == "7"  # seed 仍透傳
    fake2 = _FakeRunner()
    t.CliTransport(r"tela.exe", runner=fake2).post("/v1/videos", {"prompt": "p"})
    assert "--lora" not in fake2.calls[0]  # 空 loras 不傳（維持既有預設）
    assert res["id"]


def test_plan_endpoint_lora_weight_validation(monkeypatch, tmp_path):
    monkeypatch.setattr(dw, "STATIC_ROOT", tmp_path)
    base = {"mode": "mv", "models": ["a"], "allowed_models": ["a"],
            "shots": [{"shot_no": 1, "prompt": "p", "duration_s": 5}]}
    ok = _client().post("/api/director-workflow/plan", json={
        **base, "shots": [{**base["shots"][0], "loras": [{"name": "l1", "weight": 0.5}]}]})
    assert ok.status_code == 200, ok.text
    assert ok.json()["shots"][0]["body"]["loras"] == [{"name": "l1", "weight": 0.5}]
    bad = _client().post("/api/director-workflow/plan", json={
        **base, "shots": [{**base["shots"][0], "loras": [{"name": "l1", "weight": 3.0}]}]})
    assert bad.status_code == 422


# ---- W4158：本機 Strata 文字模型自動生稿拆鏡 ----
def test_generate_script_parses_json_block(monkeypatch):
    import json as _json
    captured = {}

    def fake_post(url, payload):
        captured.update(url=url, payload=payload)
        content = ('```json\n{"shots": [{"shot_no": 9, "duration_s": 99, "narration": "甲", '
                   '"shot_size": "全景", "camera_angle": "低", "camera_move": "推", '
                   '"dialogues": [{"role_slot": 1, "text": "你好"}, {"role_slot": 9, "text": "bad"}, '
                   '{"role_slot": 2, "text": "第二次"}]}]}\n```')
        return _json.dumps({"choices": [{"message": {"content": content}}]}).encode()

    monkeypatch.setattr(dw, "_TEXT_POST", fake_post)
    monkeypatch.delenv("LOCAL_TEXT_BASE_URL", raising=False)
    monkeypatch.delenv("LOCAL_TEXT_MODEL", raising=False)
    r = _client().post("/api/director-workflow/generate-script",
                       json={"idea": "賽車手的故事", "shot_count": 2})
    assert r.status_code == 200, r.text
    d = r.json()
    assert d["model"] == "qwen4-35b-a3b-abliterated-ud"
    shots = d["shots"]
    assert len(shots) == 1
    s = shots[0]
    assert s["shot_no"] == 1                       # 重新編號
    assert s["duration_s"] == 15                   # 99 → short_drama 上限 15
    assert s["narration"] == "甲" and s["shot_size"] == "全景"
    assert [x["role_slot"] for x in s["dialogues"]] == [1, 2]  # role_slot 9 剔除
    assert captured["url"] == "http://127.0.0.1:1234/v1/chat/completions"
    assert "賽車手的故事" in _json.dumps(captured["payload"], ensure_ascii=False)


def test_generate_script_503_when_strata_down(monkeypatch):
    monkeypatch.delenv("LOCAL_TEXT_BASE_URL", raising=False)

    def boom(url, payload):
        raise ConnectionError("refused")

    monkeypatch.setattr(dw, "_TEXT_POST", boom)
    r = _client().post("/api/director-workflow/generate-script", json={"idea": "x"})
    assert r.status_code == 503
    assert "Traceback" not in r.text and "Strata" in r.json()["detail"]  # 清楚中文、不噴堆疊


def test_generate_script_rejects_non_local_base_and_validation():
    import os as _os
    c = _client()
    url = "/api/director-workflow/generate-script"
    _os.environ["LOCAL_TEXT_BASE_URL"] = "http://evil.example.com:1234/v1"
    try:
        assert c.post(url, json={"idea": "x"}).status_code == 400
    finally:
        _os.environ.pop("LOCAL_TEXT_BASE_URL", None)
    assert c.post(url, json={"idea": ""}).status_code == 422
    assert c.post(url, json={"idea": "x", "shot_count": 0}).status_code == 422
    assert c.post(url, json={"idea": "x", "shot_count": 21}).status_code == 422
    assert c.post(url, json={"idea": "x", "evil": 1}).status_code == 422


# ---- W4159：可替換 .md SKILL 模組 ----
def test_skill_builtin_default_and_select(tmp_path):
    from app.services import director_skill as ds
    st = ds.get_active_skill(tmp_path)
    assert st["active_name"] == ds.DEFAULT_SKILL_NAME and st["is_default"] is True
    assert st["content"].strip()  # 內建內容非空
    assert {"name": ds.DEFAULT_SKILL_NAME, "is_default": True} in st["available"]
    # 上傳自訂 → 自動設為 active
    saved = ds.save_uploaded_skill(tmp_path, "my_skill.MD", "自訂SKILL".encode("utf-8"))
    assert saved["name"] == "my_skill.MD"
    st2 = ds.get_active_skill(tmp_path)
    assert st2["active_name"] == "my_skill.MD" and st2["is_default"] is False
    assert st2["content"] == "自訂SKILL"
    assert {"name": "my_skill.MD", "is_default": False} in st2["available"]
    # select default 還原
    ds.select_skill(tmp_path, "default")
    st3 = ds.get_active_skill(tmp_path)
    assert st3["active_name"] == ds.DEFAULT_SKILL_NAME and st3["is_default"] is True
    # select 自訂（依名稱）
    ds.select_skill(tmp_path, "my_skill.MD")
    assert ds.get_active_skill(tmp_path)["active_name"] == "my_skill.MD"
    # select 不存在 → ValueError
    with pytest.raises(ValueError):
        ds.select_skill(tmp_path, "nope.md")
    # select 內建名稱 → 還原預設
    ds.select_skill(tmp_path, ds.DEFAULT_SKILL_NAME)
    assert ds.get_active_skill(tmp_path)["is_default"] is True


def test_skill_save_validation_and_safety(tmp_path):
    from app.services import director_skill as ds
    with pytest.raises(ValueError):
        ds.save_uploaded_skill(tmp_path, "x.txt", b"hi")            # 非 .md
    with pytest.raises(ValueError):
        ds.save_uploaded_skill(tmp_path, "x.md", b"")               # 空檔
    with pytest.raises(ValueError):
        ds.save_uploaded_skill(tmp_path, "x.md", b"x" * (256 * 1024 + 1))  # 超長
    with pytest.raises(ValueError):
        ds.save_uploaded_skill(tmp_path, "x.md", b"\xff\xfe")       # 非法 UTF-8
    with pytest.raises(ValueError):
        ds.save_uploaded_skill(tmp_path, "x.md", b"   ")            # 全空白
    # 路徑穿越 → 清成 basename，不落外層
    saved = ds.save_uploaded_skill(tmp_path, "../../evil.md", "# ok".encode())
    assert saved["name"] == "evil.md"
    assert not (tmp_path.parent / "evil.md").exists()
    # 撞內建 default 名稱 → 加前綴，不覆寫內建
    saved2 = ds.save_uploaded_skill(tmp_path, ds.DEFAULT_SKILL_NAME, "# c".encode())
    assert saved2["name"] != ds.DEFAULT_SKILL_NAME and saved2["name"].startswith("custom_")


def test_skill_endpoints(tmp_path, monkeypatch):
    from app.services import director_skill as ds
    monkeypatch.setattr(ds, "STATIC_ROOT", tmp_path)  # 端點用預設 dir = STATIC_ROOT/director_skills
    c = _client()
    r = c.get("/api/director-workflow/skill")
    assert r.status_code == 200, r.text
    assert r.json()["active_name"] == ds.DEFAULT_SKILL_NAME and r.json()["is_default"] is True
    # 上傳 → 自動 active
    r = c.post("/api/director-workflow/skill/upload",
               files={"file": ("ep.md", "# ep".encode("utf-8"), "text/markdown")})
    assert r.status_code == 200, r.text
    assert c.get("/api/director-workflow/skill").json()["active_name"] == "ep.md"
    # 非法上傳 → 400
    assert c.post("/api/director-workflow/skill/upload",
                  files={"file": ("x.exe", b"hi", "application/octet-stream")}).status_code == 400
    assert c.post("/api/director-workflow/skill/upload",
                  files={"file": ("x.md", b"", "text/markdown")}).status_code == 400
    # select
    assert c.post("/api/director-workflow/skill/select", json={"name": "default"}).status_code == 200
    assert c.get("/api/director-workflow/skill").json()["is_default"] is True
    assert c.post("/api/director-workflow/skill/select", json={"name": "missing.md"}).status_code == 404
    assert c.post("/api/director-workflow/skill/select", json={"name": ""}).status_code == 422


def test_generate_script_uses_active_skill_as_system_prompt(monkeypatch):
    import json as _json
    from app.services import director_skill as ds
    captured = {}

    def fake_post(url, payload):
        captured.update(payload=payload)
        content = '{"shots": [{"shot_no": 1, "duration_s": 5, "narration": "n", "dialogues": []}]}'
        return _json.dumps({"choices": [{"message": {"content": content}}]}).encode()

    monkeypatch.setattr(dw, "_TEXT_POST", fake_post)
    monkeypatch.setattr(ds, "get_active_skill", lambda *a, **k: {
        "active_name": "x.md", "is_default": False, "available": [], "content": "SKILL_MARK_CONTENT"})
    monkeypatch.delenv("LOCAL_TEXT_BASE_URL", raising=False)
    r = _client().post("/api/director-workflow/generate-script", json={"idea": "x"})
    assert r.status_code == 200, r.text
    messages = captured["payload"]["messages"]
    assert messages[0]["role"] == "system" and "SKILL_MARK_CONTENT" in messages[0]["content"]
    assert any("x" in str(m.get("content", "")) and m["role"] == "user" for m in messages)


# ---- W4162：情緒 instruct 接通＋鏡位/情緒保底 ----
def test_tts_preview_emotion_maps_to_instruct(monkeypatch):
    captured = {}

    def fake_post(base, payload):
        captured.update(payload=payload)
        return b"RIFF" + b"w" * 2048

    monkeypatch.setattr(dw, "_TTS_POST", fake_post)
    monkeypatch.delenv("LOCAL_QWEN3_TTS_BASE_URL", raising=False)
    c = _client()
    r = c.post("/api/director-workflow/tts-preview", json={"text": "hi", "emotion": "開心"})
    assert r.status_code == 200, r.text
    assert captured["payload"]["instruct"] == dw._EMOTION_INSTRUCT["開心"]
    # 預設情緒 → 平靜
    c.post("/api/director-workflow/tts-preview", json={"text": "hi"})
    assert captured["payload"]["instruct"] == dw._EMOTION_INSTRUCT["平靜"]
    # 未知情緒 → 退回平靜（安全映射）
    c.post("/api/director-workflow/tts-preview", json={"text": "hi", "emotion": "宇宙語"})
    assert captured["payload"]["instruct"] == dw._EMOTION_INSTRUCT["平靜"]
    # 六種情緒映射齐备且两两不同
    assert set(dw._EMOTION_INSTRUCT) == {"平靜", "開心", "生氣", "悲傷", "緊張低語", "驚訝"}
    assert len(set(dw._EMOTION_INSTRUCT.values())) == 6


def test_build_shot_request_appends_shot_language_fallback():
    shot = _shot(shot_size="全景", camera_angle="低角度", camera_move="推軌", emotions=["緊張", "開心"])
    p = t.build_shot_request(shot, mode="short_drama").body["prompt"]
    for bit in ("wide shot", "low angle", "push in"):
        assert bit in p
    assert not any(bit in p for bit in ("全景", "低角度", "推軌", "緊張", "開心", "（"))
    # prompt 已含 → 不重複併入
    p2 = t.build_shot_request(_shot(prompt="全景街頭", shot_size="全景", camera_angle="低角度"),
                              mode="short_drama").body["prompt"]
    assert p2.count("全景") == 1 and "Camera: low angle." in p2
    # 未傳 → prompt 完全不變（既有行為）
    p3 = t.build_shot_request(_shot(), mode="short_drama").body["prompt"]
    assert "（" not in p3 and p3.startswith("雨夜街頭")


def test_plan_endpoint_shot_language_fields(monkeypatch, tmp_path):
    monkeypatch.setattr(dw, "STATIC_ROOT", tmp_path)
    base = {"mode": "mv", "models": ["a"], "allowed_models": ["a"]}
    shot = {"shot_no": 1, "prompt": "p", "duration_s": 5,
            "shot_size": "特寫", "camera_angle": "過肩", "camera_move": "橫移", "emotions": ["緊張"]}
    r = _client().post("/api/director-workflow/plan", json={**base, "shots": [shot]})
    assert r.status_code == 200, r.text
    p = r.json()["shots"][0]["body"]["prompt"]
    for bit in ("close-up", "over the shoulder", "lateral tracking shot"):
        assert bit in p
    # 型別錯誤 → 422
    bad = {**base, "shots": [{**shot, "emotions": [5]}]}
    assert _client().post("/api/director-workflow/plan", json=bad).status_code == 422


def test_generate_script_dialogue_emotion(monkeypatch):
    import json as _json
    captured = {}

    def fake_post(url, payload):
        captured.update(payload=payload)
        content = ('{"shots": [{"shot_no": 1, "duration_s": 5, "narration": "n", "shot_size": "全景",'
                   ' "camera_angle": "低", "camera_move": "推",'
                   ' "dialogues": [{"role_slot": 1, "text": "a", "emotion": "生氣"},'
                   ' {"role_slot": 2, "text": "b"}]}]}')
        return _json.dumps({"choices": [{"message": {"content": content}}]}).encode()

    monkeypatch.setattr(dw, "_TEXT_POST", fake_post)
    monkeypatch.delenv("LOCAL_TEXT_BASE_URL", raising=False)
    r = _client().post("/api/director-workflow/generate-script", json={"idea": "x"})
    assert r.status_code == 200, r.text
    d = r.json()["shots"][0]
    assert d["dialogues"][0]["emotion"] == "生氣"
    assert d["dialogues"][1]["emotion"] == "平靜"  # 未帶 → 預設平靜
    # prompt 指示含 emotion 欄位與情緒清單
    instr = _json.dumps(captured["payload"], ensure_ascii=False)
    assert "emotion" in instr and "緊張低語" in instr

@pytest.mark.parametrize("count", [1, 2, 3])
def test_cli_wires_audio_and_video_refs(tmp_path, count):
    audios = [f"voice-{i}.wav" for i in range(count)]
    merged = []
    fake = _FakeRunner()

    def merge(inputs, output):
        assert inputs == audios
        Path(output).write_bytes(b"merged wav")
        merged.append(Path(output))

    def run(cmd, **kwargs):
        refs = [cmd[i + 1] for i, arg in enumerate(cmd) if arg == "--ref"]
        expected = audios[0] if count == 1 else str(merged[0])
        assert refs == ["face.png", "blocking.mp4", expected]
        assert cmd[cmd.index("--audio") + 1] == expected
        if merged:
            assert merged[0].is_file()
        return fake(cmd, **kwargs)

    tr = t.CliTransport("tela.exe", runner=run, audio_merger=merge, out_dir=str(tmp_path))
    tr.post("/v1/videos", {"prompt": "p", "refs": ["face.png"], "video_refs": ["blocking.mp4"], "audio_refs": audios})
    assert len(merged) == int(count > 1)
    assert not any(path.exists() for path in merged)

def test_cli_default_audio_merger_concatenates_pcm_in_order(tmp_path):
    import struct
    import wave

    sources = []
    for index, sample in enumerate((1111, -2222)):
        path = tmp_path / f"role {index}.wav"
        with wave.open(str(path), "wb") as stream:
            stream.setparams((1, 2, 24000, 0, "NONE", "not compressed"))
            stream.writeframes(struct.pack("<h", sample) * 240)
        sources.append(str(path))

    fake = _FakeRunner()

    def run(cmd, **kwargs):
        merged = Path(cmd[cmd.index("--audio") + 1])
        with wave.open(str(merged), "rb") as stream:
            samples = struct.unpack("<480h", stream.readframes(480))
            assert stream.getframerate() == 24000
            assert samples == (1111,) * 240 + (-2222,) * 240
        return fake(cmd, **kwargs)

    transport = t.CliTransport("tela.exe", runner=run, out_dir=str(tmp_path))
    transport.post("/v1/videos", {"prompt": "p", "audio_refs": sources})
    cmd = fake.calls[0]
    assert not Path(cmd[cmd.index("--audio") + 1]).exists()


def test_cli_negative_prompt(tmp_path):
    expected = "subtitles, captions, title card, text overlay, watermark, chinese characters, english letters"
    body = t.build_shot_request(_shot(refs=["c1.png"]), mode="short_drama").body
    assert body["negative_prompt"] == expected
    assert "negative_prompt" not in t.build_shot_request(_shot(refs=["c1.png"]), mode="short_drama", no_subtitles=False).body
    fake = _FakeRunner()

    def run(cmd, **kwargs):
        assert cmd[cmd.index("--prompt-neg") + 1] == expected
        return fake(cmd, **kwargs)

    t.CliTransport("tela.exe", runner=run, out_dir=str(tmp_path)).post("/v1/videos", body)


# ---- W4261：tela serve 0.6.1 負向提示詞參數名（negative_prompt → prompt_neg，僅 HTTP 出口）----
def test_to_tela_http_payload_renames_negative_prompt():
    body = {"prompt": "p", "negative_prompt": "no subtitles", "frames": 121}
    payload = t._to_tela_http_payload("/v1/videos", body)
    assert payload["prompt_neg"] == "no subtitles"
    assert "negative_prompt" not in payload
    assert body == {"prompt": "p", "negative_prompt": "no subtitles", "frames": 121}  # 原 dict 不改
    # 非 /v1/videos 路徑不轉名
    other = t._to_tela_http_payload("/v1/images/generations", {"negative_prompt": "x"})
    assert other["negative_prompt"] == "x" and "prompt_neg" not in other
    # 無 negative_prompt 原樣帶過
    assert t._to_tela_http_payload("/v1/videos", {"prompt": "p"}) == {"prompt": "p"}


def test_http_transport_post_sends_prompt_neg():
    captured = {}

    class _FakeHttp:
        def post(self, url, json=None, **kw):
            captured["url"] = url
            captured["json"] = json

            class _R:
                def raise_for_status(self):
                    pass

                def json(self):
                    return {"id": "v1"}

            return _R()

    tr = t.HttpTransport("http://127.0.0.1:8765")
    tr._http = _FakeHttp()
    body = {"prompt": "p", "negative_prompt": "neg"}
    assert tr.post("/v1/videos", body) == {"id": "v1"}
    assert captured["url"] == "http://127.0.0.1:8765/v1/videos"
    assert captured["json"]["prompt_neg"] == "neg"
    assert "negative_prompt" not in captured["json"]
    assert "negative_prompt" in body  # 傳入的 body 不被就地修改
