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
    """W4140：預設 no_subtitles=True 自動附加防字幕約束；已含則不重複；显式關閉則不附加。"""
    plan = t.build_shot_request(_shot(prompt="雨夜街頭"), mode="short_drama")
    assert plan.body["prompt"].startswith("雨夜街頭, no subtitles")
    assert plan.body["prompt"].count("no subtitles") == 1
    pre = t.build_shot_request(_shot(prompt="clean frame, no subtitles here"), mode="short_drama")
    assert pre.body["prompt"].lower().count("no subtitles") == 1
    off = t.build_shot_request(_shot(prompt="雨夜街頭"), mode="short_drama", no_subtitles=False)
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
