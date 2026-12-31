"""模型解耦 A tests：TTS 註冊表、ASR 回讀重試／備援、超分介面抽象、模型選項／切換 API。"""
from __future__ import annotations

import json
import os
import subprocess
import sys
import threading
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.services import aesthetic_qc_gate
from app.services.h3_production_pipeline import H3PipelineError, run_h3_delivery
from app.services.model_options import ModelCatalog, ModelOption, ModelOptionsError, SelectionStore
from app.services.tts_engine_registry import TtsEngineRegistry, TtsEngineSpec, TtsRegistryError
from app.services.tts_production_gate import (
    TtsGateError,
    assert_production_tts_allowed,
    resolve_tts_model,
)
from app.services.tts_stability import (
    TtsStabilityError,
    char_error_rate,
    split_sentences,
    synthesize_verified,
)
from app.services.upscale_stage_protocol import (
    UpscaleRegistryError,
    build_upscale_stage,
    is_upscale_stage,
    register_upscale_family,
    registered_upscale_families,
    unregister_upscale_family,
)


# ---------------------------------------------------------------- TTS 註冊表
def test_default_registry_allows_three_selectable_engines():
    r = TtsEngineRegistry()
    assert r.enabled_ids() == frozenset({"indextts2", "qwen3-tts", "edge-tts"})
    ids = {s["engine_id"] for s in r.list_specs()}
    assert ids >= {"indextts2", "qwen3-tts", "cosyvoice3", "voxcpm2", "gpt_sovits"}
    assert "qwen3_tts" not in ids  # W4350：qwen3-tts／qwen3_tts 合併為單一 qwen3-tts
    assert_production_tts_allowed("indextts2", registry=r)
    with pytest.raises(TtsGateError) as ei:
        assert_production_tts_allowed("cosyvoice3", registry=r)  # 已註冊但未啟用
    assert ei.value.code == "TTS_PROVIDER_NOT_PRODUCTION"


def test_enable_switch_and_disable_engines():
    r = TtsEngineRegistry()
    r.enable("qwen3-tts")
    assert_production_tts_allowed(" Qwen3-TTS ", registry=r)
    r.disable("indextts2")
    with pytest.raises(TtsGateError):
        assert_production_tts_allowed("indextts2", registry=r)
    with pytest.raises(TtsRegistryError) as ei:
        r.enable("nonexistent")
    assert ei.value.code == "TTS_ENGINE_UNKNOWN"


@pytest.mark.parametrize("bad", ["sapi", "windows_sapi5", "pyttsx3", "hanhan_tts", "huihui", "system_speech", "../x", "A", "x", "", None, 5, "has space"])
def test_sapi_and_malformed_ids_can_never_be_registered(bad):
    r = TtsEngineRegistry()
    with pytest.raises(TtsRegistryError):
        r.register(TtsEngineSpec(bad, "okfamily", "x"), enabled=True)
    assert r.enabled_ids() == frozenset({"indextts2", "qwen3-tts", "edge-tts"})


def test_sapi_still_blocked_even_if_everything_enabled():
    r = TtsEngineRegistry()
    for e in ("qwen3-tts", "cosyvoice3", "voxcpm2", "gpt_sovits"):
        r.enable(e)
    for provider, voice in (("indextts2", "Microsoft Huihui Desktop"), ("indextts2", "zh-TW-HanHanRUS")):
        with pytest.raises(TtsGateError) as ei:
            assert_production_tts_allowed(provider, voice=voice, registry=r)
        assert ei.value.code == "SAPI_FORBIDDEN_IN_PRODUCTION"
    with pytest.raises(TtsGateError):
        assert_production_tts_allowed("sapi", registry=r)


def _manifest(tmp_path, engines, name="m.json"):
    p = tmp_path / name
    p.write_text(json.dumps({"engines": engines}), encoding="utf-8")
    return p


def test_external_manifest_registers_but_cannot_self_enable(tmp_path):
    r = TtsEngineRegistry()
    p = _manifest(tmp_path, [{"id": "my_tts", "family": "my_tts", "display_name": "My", "license": "MIT", "enabled": True}])
    assert r.load_manifest(p) == ["my_tts"]
    assert "my_tts" not in r.enabled_ids()  # 外部檔案不得自行提權
    r.enable("my_tts")
    assert_production_tts_allowed("my_tts", registry=r)
    r2 = TtsEngineRegistry()
    r2.load_manifest(p, allow_enable=True)
    assert "my_tts" in r2.enabled_ids()


def test_manifest_is_all_or_nothing_and_rejects_sapi_dupes_and_bad_shapes(tmp_path):
    r = TtsEngineRegistry()
    before = r.list_specs()
    cases = [
        [{"id": "good_one"}, {"id": "sapi_voice"}],
        [{"id": "good_one"}, {"id": "good_one"}],
        [{"id": "indextts2"}],
        [],
        ["str"],
        [{"id": "ok_id", "enabled": "yes"}],
    ]
    for i, engines in enumerate(cases):
        with pytest.raises(TtsRegistryError):
            r.load_manifest(_manifest(tmp_path, engines, f"c{i}.json"))
    assert r.list_specs() == before
    bad = tmp_path / "bad.json"
    bad.write_text("{not json", encoding="utf-8")
    with pytest.raises(TtsRegistryError) as ei:
        r.load_manifest(bad)
    assert ei.value.code == "TTS_MANIFEST_UNREADABLE"
    big = tmp_path / "big.json"
    big.write_text(" " * 70000, encoding="utf-8")
    with pytest.raises(TtsRegistryError) as ei:
        r.load_manifest(big)
    assert ei.value.code == "TTS_MANIFEST_TOO_LARGE"


def test_qc_gate_uses_explicit_snapshot_and_still_rejects_sapi():
    r = TtsEngineRegistry()
    r.enable("cosyvoice3")
    from tests.test_h3_upgrade_e2e import _qc  # type: ignore
    rep = _qc()
    rep["audio"] = {"tts_engine": "cosyvoice3", "voice_naturalness": 4.3, "loudness_lufs": -14.0}
    assert "FORBIDDEN_TTS_ENGINE" in aesthetic_qc_gate.evaluate_aesthetic_qc(rep).reasons
    allowed = r.enabled_ids()
    r.disable("cosyvoice3")
    res = aesthetic_qc_gate.evaluate_aesthetic_qc(rep, allowed_tts_engines=allowed)
    assert res.status == "PASS", res.reasons
    for eng in ("sapi", "SAPI", None, 3):
        rep["audio"]["tts_engine"] = eng
        assert "FORBIDDEN_TTS_ENGINE" in aesthetic_qc_gate.evaluate_aesthetic_qc(rep, allowed_tts_engines=allowed | {"sapi"}).reasons


def test_resolve_tts_model_uses_family_and_requires_enabled(tmp_path):
    root = tmp_path
    (root / "tts" / "qwen3").mkdir(parents=True)
    (root / "tts" / "qwen3" / "w.bin").write_bytes(b"w")
    idx = root / "models_index.json"
    idx.write_text(json.dumps({"collected": [
        {"category": "tts", "slot_id": "tts-qwen3_tts", "relative_path": "tts/qwen3", "family": "qwen3_tts", "capability": "['tts']"}]}), encoding="utf-8")
    r = TtsEngineRegistry()
    with pytest.raises(TtsGateError) as ei:
        resolve_tts_model(idx, "cosyvoice3", registry=r)  # 已註冊但未啟用
    assert ei.value.code == "TTS_PROVIDER_NOT_PRODUCTION"
    r.enable("qwen3-tts")
    assert resolve_tts_model(idx, "qwen3-tts", registry=r)["slot_id"] == "tts-qwen3_tts"
    with pytest.raises(TtsGateError) as ei:
        resolve_tts_model(idx, "indextts2", registry=r)
    assert ei.value.code == "TTS_MODEL_MISSING"


# ---------------------------------------------------------------- 穩定性：切句＋ASR 回讀
def test_split_sentences_and_cer():
    s = split_sentences("你好。今天天氣很好，我們去公園玩耍吧！好嗎？", 8)
    assert all(len(x) <= 8 for x in s) and "".join(s).replace("，", "").replace("。", "") != ""
    assert char_error_rate("你好世界", "你好，世界！") == 0.0
    assert char_error_rate("你好世界", "你好") == 0.5
    assert char_error_rate("", "x") == 1.0
    for bad in ("", "   ", None, 5):
        with pytest.raises(TtsStabilityError):
            split_sentences(bad)


def _runner(plan, tmp_path):
    """plan: {(engine, sentence): [heard1, heard2...]}；synth 寫檔，asr 依序回傳預設聽寫。"""
    calls = []

    def synth(engine, sentence, out: Path):
        calls.append((engine, sentence))
        out.write_bytes(b"WAV")

    def asr(path: Path):
        engine, sentence = calls[-1]
        seq = plan.get((engine, sentence)) or plan.get((engine, "*"), [sentence])
        i = sum(1 for c in calls if c == calls[-1]) - 1
        return seq[min(i, len(seq) - 1)]

    return synth, asr, calls


def test_good_audio_passes_first_try(tmp_path):
    synth, asr, calls = _runner({}, tmp_path)
    res = synthesize_verified("今天天氣很好。我們出發。", engines=["indextts2"], synth=synth, asr=asr, out_dir=tmp_path)
    assert [r.engine for r in res] == ["indextts2"] * 2 and all(r.attempts == 1 for r in res)
    assert len(calls) == 2


def test_asr_mismatch_triggers_retry_then_passes(tmp_path):
    synth, asr, calls = _runner({("indextts2", "今天天氣很好。"): ["今天氣好", "今天天氣很好"]}, tmp_path)
    res = synthesize_verified("今天天氣很好。", engines=["indextts2"], synth=synth, asr=asr, out_dir=tmp_path)
    assert res[0].attempts == 2 and res[0].engine == "indextts2"


def test_persistent_failure_switches_to_fallback_engine(tmp_path):
    r = TtsEngineRegistry()
    r.enable("qwen3-tts")
    synth, asr, calls = _runner({("indextts2", "*"): ["完全不對"]}, tmp_path)
    res = synthesize_verified("今天天氣很好。", engines=["indextts2", "qwen3-tts"], synth=synth, asr=asr,
                              out_dir=tmp_path, registry=r, max_retries=1)
    assert res[0].engine == "qwen3-tts"
    assert [c[0] for c in calls] == ["indextts2", "indextts2", "qwen3-tts"]  # 1+1 次重試後才換引擎


def test_all_engines_fail_is_fail_closed_and_leaves_no_wav(tmp_path):
    r = TtsEngineRegistry()
    r.enable("qwen3-tts")
    synth, asr, _ = _runner({("indextts2", "*"): ["錯"], ("qwen3-tts", "*"): ["錯"]}, tmp_path)
    with pytest.raises(TtsStabilityError) as ei:
        synthesize_verified("第一句話。第二句話。", engines=["indextts2", "qwen3-tts"], synth=synth, asr=asr,
                            out_dir=tmp_path, registry=r, max_retries=0)
    assert ei.value.code == "TTS_UNSTABLE_ALL_ENGINES_FAILED"
    assert list(tmp_path.glob("*.wav")) == []


def test_runner_exceptions_and_empty_output_count_as_failures(tmp_path):
    def boom(engine, sentence, out):
        raise RuntimeError("oom")

    with pytest.raises(TtsStabilityError):
        synthesize_verified("你好嗎。", engines=["indextts2"], synth=boom, asr=lambda p: "", out_dir=tmp_path, max_retries=1)

    def empty(engine, sentence, out):
        out.write_bytes(b"")

    with pytest.raises(TtsStabilityError):
        synthesize_verified("你好嗎。", engines=["indextts2"], synth=empty, asr=lambda p: "你好嗎", out_dir=tmp_path, max_retries=0)
    assert list(tmp_path.glob("*.wav")) == []


def test_stability_rejects_sapi_and_unenabled_engines_and_bad_params(tmp_path):
    synth, asr, calls = _runner({}, tmp_path)
    for engines in (["sapi"], ["indextts2", "cosyvoice3"], [], "indextts2"):
        with pytest.raises(TtsStabilityError):
            synthesize_verified("你好。", engines=engines, synth=synth, asr=asr, out_dir=tmp_path, registry=TtsEngineRegistry())
    assert calls == []  # 驗證先於任何合成
    for kw in ({"max_retries": -1}, {"max_retries": 99}, {"max_cer": float("nan")}, {"max_cer": 0.9}, {"max_cer": True}):
        with pytest.raises(TtsStabilityError):
            synthesize_verified("你好。", engines=["indextts2"], synth=synth, asr=asr, out_dir=tmp_path, **kw)
    with pytest.raises(TtsStabilityError):
        synthesize_verified("你好。", engines=["indextts2"], synth=synth, asr=asr, out_dir=tmp_path / "nope")


# ---------------------------------------------------------------- 超分介面抽象
class _CustomUpscaler:
    """非 SeedVR2 的自訂超分：只實作 run()。"""

    def __init__(self, write=True):
        self.calls = 0
        self._write = write

    def run(self, input_path, output_path, *, source_width, source_height, target_width=1920, target_height=1080, fps=24):
        self.calls += 1
        if self._write:
            Path(output_path).write_bytes(b"UP2")
        return Path(output_path)


def _pipeline_kw(tmp_path, upscaler):
    from tests.test_h3_upgrade_e2e import _qc, _shots  # type: ignore
    root = tmp_path / "models"
    (root / "interp").mkdir(parents=True)
    (root / "interp" / "rife49.pth").write_bytes(b"r")
    idx = root / "models_index.json"
    idx.write_text(json.dumps({"collected": [{"category": "interp", "slot_id": "interp-rife49", "relative_path": "interp/rife49.pth", "capability": "['interp']"}]}), encoding="utf-8")
    src = tmp_path / "src.mp4"
    src.write_bytes(b"SRC")
    out = tmp_path / "out"
    out.mkdir()
    return dict(
        shots=_shots(), tts_provider="indextts2", src_video=src, dst=out / "final.mp4",
        src_width=960, src_height=540, src_fps=16, upscale_stage=upscaler, rife_index_path=idx,
        rife_runner=lambda model, s, part, a, b: part.write_bytes(b"R"),
        post_runner=lambda argv: Path(argv[-1]).write_bytes(b"FINAL"),
        qc_probe=lambda p: _qc(), target_total_sec=120,
        upscale_probe=lambda p: (1920, 1080),
    ), out


def test_custom_upscaler_replaces_seedvr2_in_pipeline(tmp_path):
    up = _CustomUpscaler()
    kw, out = _pipeline_kw(tmp_path, up)
    rep = run_h3_delivery(**kw)
    assert rep["ok"] and up.calls == 1 and (out / "final.mp4").read_bytes() == b"FINAL"


@pytest.mark.parametrize("bad", [None, object(), "seedvr2", 5, type("X", (), {})])
def test_non_stage_objects_still_rejected(tmp_path, bad):
    kw, out = _pipeline_kw(tmp_path, bad)
    with pytest.raises(H3PipelineError) as ei:
        run_h3_delivery(**kw)
    assert ei.value.code == "UPSCALE_STAGE_INVALID" and list(out.iterdir()) == []


def test_upscaler_that_writes_nothing_is_fail_closed(tmp_path):
    kw, out = _pipeline_kw(tmp_path, _CustomUpscaler(write=False))
    with pytest.raises(H3PipelineError) as ei:
        run_h3_delivery(**kw)
    assert (ei.value.stage, ei.value.code) == ("upscale", "UPSCALE_OUTPUT_MISSING") and list(out.iterdir()) == []


def test_upscale_family_registry(tmp_path):
    assert "seedvr2" in registered_upscale_families()
    assert is_upscale_stage(_CustomUpscaler()) and not is_upscale_stage(_CustomUpscaler) and not is_upscale_stage(None)
    register_upscale_family("my-upscaler", lambda idx, **kw: _CustomUpscaler())
    try:
        assert isinstance(build_upscale_stage("my-upscaler", tmp_path / "i.json"), _CustomUpscaler)
        with pytest.raises(UpscaleRegistryError) as ei:
            register_upscale_family("my-upscaler", lambda i, **k: None)
        assert ei.value.code == "UPSCALE_FAMILY_EXISTS"
    finally:
        unregister_upscale_family("my-upscaler")
    with pytest.raises(UpscaleRegistryError) as ei:
        build_upscale_stage("my-upscaler", tmp_path / "i.json")
    assert ei.value.code == "UPSCALE_FAMILY_UNKNOWN"
    register_upscale_family("broken", lambda i, **k: object())
    try:
        with pytest.raises(UpscaleRegistryError) as ei:
            build_upscale_stage("broken", tmp_path / "i.json")
        assert ei.value.code == "UPSCALE_STAGE_INVALID"
    finally:
        unregister_upscale_family("broken")
    for bad in ("", "A B", "../x", None):
        with pytest.raises(UpscaleRegistryError):
            register_upscale_family(bad, lambda i, **k: None)


# ---------------------------------------------------------------- 模型選項／切換
@pytest.fixture
def catalog():
    return ModelCatalog(TtsEngineRegistry())


def test_catalog_lists_six_capabilities(catalog, tmp_path):
    ov = SelectionStore(tmp_path, catalog).overview(1)
    assert [c["capability"] for c in ov["capabilities"]] == ["llm", "image", "video", "tts", "upscale", "music"]
    tts = next(c for c in ov["capabilities"] if c["capability"] == "tts")
    assert {o["id"]: o["available"] for o in tts["options"]}["indextts2"] is True
    assert {o["id"]: o["available"] for o in tts["options"]}["qwen3-tts"] is True
    assert [o["id"] for o in tts["options"]].count("qwen3-tts") == 1  # W4350：合併後只有單一 qwen3-tts


def test_selection_persists_validates_and_versions(catalog, tmp_path):
    st = SelectionStore(tmp_path, catalog)
    out = st.set(7, {"video": "minimax-h3-fl2va", "tts": "indextts2"})
    assert out["revision"] == 1 and st.get(7)["selection"]["video"] == "minimax-h3-fl2va"
    st2 = SelectionStore(tmp_path, catalog)  # 重新載入仍在
    assert st2.get(7)["selection"]["tts"] == "indextts2"
    assert st.set(7, {"music": "ace-step"}, expected_revision=1)["revision"] == 2
    with pytest.raises(ModelOptionsError) as ei:
        st.set(7, {"music": "ace-step"}, expected_revision=1)
    assert ei.value.code == "REVISION_CONFLICT"


def test_selecting_tts_requires_enabled_and_sapi_never(catalog, tmp_path):
    st = SelectionStore(tmp_path, catalog)
    with pytest.raises(ModelOptionsError) as ei:
        st.set(1, {"tts": "cosyvoice3"})
    assert ei.value.code == "OPTION_UNAVAILABLE"
    # W4350：舊 id qwen3_tts 映射為合併後的 qwen3-tts（單一可用選項）
    assert st.set(1, {"tts": "qwen3_tts"})["selection"]["tts"] == "qwen3-tts"
    for bad in ("sapi", "pyttsx3", "Microsoft-Huihui"):
        with pytest.raises(ModelOptionsError) as ei:
            st.set(1, {"tts": bad})
        assert ei.value.code == "SAPI_FORBIDDEN_IN_PRODUCTION"
    assert st.get(1)["selection"]["tts"] == "qwen3-tts"  # 失敗不改動


def test_invalid_updates_write_nothing(catalog, tmp_path):
    st = SelectionStore(tmp_path, catalog)
    for upd in ({"video": "no-such"}, {"bogus": "x"}, {}, [], {"video": 5}, {"video": "minimax-h3-ref2va", "tts": "sapi"}):
        with pytest.raises(ModelOptionsError):
            st.set(2, upd)
    assert list(tmp_path.glob("*")) == []  # 全有或全無，連檔都沒建


@pytest.mark.parametrize("pid", ["../x", "a/b", "", "a b", "x" * 65, None, 1.5, "..\\y"])
def test_project_id_cannot_escape_root(catalog, tmp_path, pid):
    with pytest.raises(ModelOptionsError) as ei:
        SelectionStore(tmp_path / "root", catalog).get(pid)
    assert ei.value.code == "PROJECT_ID_INVALID"


def test_corrupt_or_oversized_selection_file_is_rejected(catalog, tmp_path):
    st = SelectionStore(tmp_path, catalog)
    (tmp_path / "3.model_selection.json").write_text('{"revision": 1, "selection": {"video": 5}}', encoding="utf-8")
    with pytest.raises(ModelOptionsError) as ei:
        st.get(3)
    assert ei.value.code == "SELECTION_FILE_CORRUPT"
    (tmp_path / "4.model_selection.json").write_text(" " * 20000, encoding="utf-8")
    with pytest.raises(ModelOptionsError):
        st.get(4)


def test_extra_options_can_be_registered_but_not_for_managed_caps(catalog, tmp_path):
    catalog.register_option("llm", ModelOption("my-llm", "My LLM"))
    assert SelectionStore(tmp_path, catalog).set(1, {"llm": "my-llm"})["selection"]["llm"] == "my-llm"
    for cap in ("tts", "upscale"):
        with pytest.raises(ModelOptionsError):
            catalog.register_option(cap, ModelOption("x_opt", "x"))
    with pytest.raises(ModelOptionsError):
        catalog.register_option("llm", ModelOption("../bad", "x"))


def test_selection_accepts_lists_with_primary_first(catalog, tmp_path):
    st = SelectionStore(tmp_path, catalog)
    out = st.set(7, {"video": ["minimax-h3-ref2va", "minimax-h3-fl2va"]})
    assert out["selection"]["video"] == ["minimax-h3-ref2va", "minimax-h3-fl2va"]
    video = next(c for c in st.overview(7)["capabilities"] if c["capability"] == "video")
    assert video["selected"] == "minimax-h3-ref2va"  # 向後相容：主模型仍是單值
    assert video["selected_ids"] == ["minimax-h3-ref2va", "minimax-h3-fl2va"]
    # 重新載入仍在（清單持久化）
    assert SelectionStore(tmp_path, catalog).get(7)["selection"]["video"] == ["minimax-h3-ref2va", "minimax-h3-fl2va"]


def test_single_value_selection_still_works_and_reports_ids(catalog, tmp_path):
    st = SelectionStore(tmp_path, catalog)
    st.set(7, {"music": "ace-step"})
    music = next(c for c in st.overview(7)["capabilities"] if c["capability"] == "music")
    assert music["selected"] == "ace-step" and music["selected_ids"] == ["ace-step"]


def test_list_selection_validates_every_element_and_dedups(catalog, tmp_path):
    st = SelectionStore(tmp_path, catalog)
    assert st.set(1, {"video": ["minimax-h3-fl2va", "minimax-h3-fl2va"]})["selection"]["video"] == ["minimax-h3-fl2va"]
    fresh = tmp_path / "fresh"  # 獨立空目錄：驗證失敗更新全有或全無
    st2 = SelectionStore(fresh, catalog)
    for bad in ({"video": ["minimax-h3-ref2va", "no-such"]}, {"video": []}, {"video": ["minimax-h3-fl2va", 5]},
                {"tts": ["indextts2", "sapi"]}, {"video": [["minimax-h3-fl2va"]]}):
        with pytest.raises(ModelOptionsError):
            st2.set(2, bad)
    assert list(fresh.glob("*")) == []  # 連檔都沒建


def test_legacy_single_value_file_still_readable(catalog, tmp_path):
    (tmp_path / "9.model_selection.json").write_text(
        '{"revision": 4, "selection": {"video": "minimax-h3-fl2va"}}', encoding="utf-8")
    st = SelectionStore(tmp_path, catalog)
    assert st.get(9) == {"revision": 4, "selection": {"video": "minimax-h3-fl2va"}}
    video = next(c for c in st.overview(9)["capabilities"] if c["capability"] == "video")
    assert video["selected"] == "minimax-h3-fl2va" and video["selected_ids"] == ["minimax-h3-fl2va"]


def test_legacy_qwen3_tts_selection_id_maps_to_qwen3_tts(catalog, tmp_path):
    # W4350：舊選擇資料（tts = "qwen3_tts"）讀回時映射為合併後的 qwen3-tts
    (tmp_path / "5.model_selection.json").write_text(
        '{"revision": 1, "selection": {"tts": "qwen3_tts"}}', encoding="utf-8")
    st = SelectionStore(tmp_path, catalog)
    assert st.get(5)["selection"]["tts"] == "qwen3-tts"
    tts = next(c for c in st.overview(5)["capabilities"] if c["capability"] == "tts")
    assert "qwen3-tts" in tts["selected_ids"]


# ---------------------------------------------------------------- HTTP API
@pytest.fixture
def client(tmp_path, monkeypatch):
    pytest.importorskip("jose", reason="app.deps needs python-jose (present in filmprint venv, absent in py3.11)")
    from app.api import model_options as mo

    app = FastAPI()
    app.include_router(mo.router, prefix="/api")
    monkeypatch.setenv("FILMPRINT_MODEL_SELECTION_DIR", str(tmp_path))

    async def _owned(project_id: int):
        if project_id != 1:  # 非擁有者／不存在專案
            from fastapi import HTTPException
            raise HTTPException(status_code=404, detail={"code": "PROJECT_NOT_FOUND"})
        return project_id

    app.dependency_overrides[mo.get_owned_project_id] = _owned
    return TestClient(app)


def test_api_list_and_switch(client):
    r = client.get("/api/projects/1/model-options")
    assert r.status_code == 200 and len(r.json()["capabilities"]) == 6
    r = client.put("/api/projects/1/model-selection", json={"revision": 0, "selection": {"video": "minimax-h3-fl2va"}})
    assert r.status_code == 200
    vid = next(c for c in r.json()["capabilities"] if c["capability"] == "video")
    assert vid["selected"] == "minimax-h3-fl2va" and r.json()["revision"] == 1


def test_api_rejects_sapi_unknown_conflict_and_extra_fields(client):
    assert client.put("/api/projects/1/model-selection", json={"revision": 0, "selection": {"tts": "sapi"}}).status_code == 422
    assert client.put("/api/projects/1/model-selection", json={"revision": 0, "selection": {"tts": "cosyvoice3"}}).json()["detail"]["code"] == "OPTION_UNAVAILABLE"
    assert client.put("/api/projects/1/model-selection", json={"revision": 0, "selection": {"video": "x"}, "evil": 1}).status_code == 422
    assert client.put("/api/projects/1/model-selection", json={"revision": 0, "selection": {}}).status_code == 422
    assert client.put("/api/projects/1/model-selection", json={"revision": 0, "selection": {"music": "ace-step"}}).status_code == 200
    r = client.put("/api/projects/1/model-selection", json={"selection": {"music": "ace-step"}, "expected_revision": 0})
    assert r.status_code == 409 and r.json()["detail"]["code"] == "REVISION_CONFLICT"


def test_api_accepts_legacy_qwen3_tts_id(client):
    # W4350：舊 id qwen3_tts 以 PUT model-selection 成功，存為 qwen3-tts
    r = client.put("/api/projects/1/model-selection", json={"revision": 0, "selection": {"tts": "qwen3_tts"}})
    assert r.status_code == 200, r.text
    tts = next(c for c in r.json()["capabilities"] if c["capability"] == "tts")
    assert "qwen3-tts" in tts["selected_ids"]


def test_api_ownership_is_enforced(client):
    assert client.get("/api/projects/2/model-options").status_code == 404
    assert client.put("/api/projects/2/model-selection", json={"revision": 0, "selection": {"music": "ace-step"}}).status_code == 404


def test_api_accepts_list_selection_and_rejects_empty_list(client):
    r = client.put("/api/projects/1/model-selection",
                   json={"revision": 0, "selection": {"video": ["minimax-h3-ref2va", "minimax-h3-fl2va"]}})
    assert r.status_code == 200
    vid = next(c for c in r.json()["capabilities"] if c["capability"] == "video")
    assert vid["selected"] == "minimax-h3-ref2va"
    assert vid["selected_ids"] == ["minimax-h3-ref2va", "minimax-h3-fl2va"]
    # 單值向後相容
    r = client.put("/api/projects/1/model-selection", json={"revision": 1, "selection": {"video": "minimax-h3-fl2va"}})
    assert r.status_code == 200
    assert client.put("/api/projects/1/model-selection", json={"revision": 2, "selection": {"video": []}}).status_code == 422
    assert client.put("/api/projects/1/model-selection", json={"revision": 3, "selection": {"video": ["x", 5]}}).status_code == 422


@pytest.mark.parametrize("entry", [
    {"id": "zira"}, {"id": "narrator"}, {"id": "edge_tts"},
    {"id": "Edge-TTS"}, {"id": "ZIRA"}, {"id": "edge__tts2"},
    {"id": "espeak"}, {"id": "sam_tts"},
    {"id": "custom_tts", "family": "my_narrator"},
    {"id": "custom_tts", "display_name": "Microsoft Zira"},
])
def test_external_manifest_cannot_register_or_enable_system_voices(tmp_path, entry):
    registry = TtsEngineRegistry()
    path = _manifest(tmp_path, [{"id": "valid_tts"}, {**entry, "enabled": True}])
    with pytest.raises(TtsRegistryError):
        registry.load_manifest(path, allow_enable=True)
    assert registry.enabled_ids() == frozenset({"indextts2", "qwen3-tts", "edge-tts"})
    assert "valid_tts" not in {item["engine_id"] for item in registry.list_specs()}


@pytest.mark.parametrize("text", ["\u3002\u3002\u3002", "\u2026\u2026", "!!!"])
def test_speech_rejects_punctuation_only(text):
    with pytest.raises(TtsStabilityError, match="TTS_TEXT_EMPTY"):
        split_sentences(text)


def test_sentence_files_do_not_overwrite_existing_audio(tmp_path):
    original = tmp_path / "s000.wav"
    original.write_bytes(b"existing")

    def synth(engine, text, path):
        path.write_bytes(text.encode("utf-8"))

    def asr(path):
        return path.read_bytes().decode("utf-8")

    result = synthesize_verified("\u4f60\u597d\u3002", engines=["indextts2"], synth=synth, asr=asr, out_dir=tmp_path)
    assert result[0].path.parent.parent == tmp_path
    assert asr(result[0].path) == "\u4f60\u597d\u3002"
    assert original.read_bytes() == b"existing"


@pytest.mark.parametrize(("mode", "code"), [
    ("source", "UPSCALE_OUTPUT_MISSING"),
    ("unrelated", "UPSCALE_OUTPUT_MISSING"),
    ("source_hardlink", "UPSCALE_OUTPUT_MISSING"),
    ("exception", "UPSCALE_RUNNER_FAILED"),
    ("low_resolution", "UPSCALE_OUTPUT_INVALID"),
    ("no_resolution", "UPSCALE_OUTPUT_INVALID"),
])
def test_upscale_checks_return_value_file_identity_and_dimensions(tmp_path, mode, code):
    unrelated = tmp_path / "unrelated.mp4"
    unrelated.write_bytes(b"other")

    class Stage:
        def run(self, source, target, **kwargs):
            if mode == "exception":
                raise RuntimeError("runner failed")
            if mode == "source_hardlink":
                os.link(source, target)
            else:
                target.write_bytes(b"output")
            return {"source": source, "unrelated": unrelated}.get(mode, target)

    kw, out = _pipeline_kw(tmp_path, Stage())
    if mode == "low_resolution":
        kw["upscale_probe"] = lambda path: (960, 540)
    if mode == "no_resolution":
        kw["upscale_probe"] = lambda path: None
    with pytest.raises(H3PipelineError) as caught:
        run_h3_delivery(**kw)
    assert (caught.value.stage, caught.value.code) == ("upscale", code)
    assert list(out.iterdir()) == []
    assert unrelated.read_bytes() == b"other"


def test_api_requires_revision(client):
    for revision in ({}, {"revision": None}, {"revision": True}):
        response = client.put("/api/projects/1/model-selection",
                              json={"selection": {"music": "ace-step"}, **revision})
        assert response.status_code == 422


def test_api_concurrent_same_revision_only_one_succeeds(client):
    barrier = threading.Barrier(8)

    def put(_):
        barrier.wait(timeout=10)
        response = client.put("/api/projects/1/model-selection",
                              json={"revision": 0, "selection": {"music": "ace-step"}})
        return response.status_code, response.json()

    with ThreadPoolExecutor(max_workers=8) as pool:
        results = list(pool.map(put, range(8)))
    assert sorted(status for status, _ in results) == [200] + [409] * 7
    assert all(body["detail"]["code"] == "REVISION_CONFLICT" for status, body in results if status == 409)
    assert next(body for status, body in results if status == 200)["revision"] == 1


def test_independent_processes_share_file_lock(tmp_path):
    script = """
from app.services.model_options import ModelCatalog, ModelOptionsError, SelectionStore
from pathlib import Path
import sys
import time

root = Path(sys.argv[1])
(root / (sys.argv[2] + ".ready")).touch()
deadline = time.monotonic() + 10
while not (root / "go").exists():
    if time.monotonic() >= deadline:
        raise TimeoutError("missing start marker")
    time.sleep(0.01)
try:
    result = SelectionStore(root, ModelCatalog()).set(7, {"music": "ace-step"}, expected_revision=0)
    print(result["revision"])
except ModelOptionsError as error:
    print(error.code)
"""

    def write(index):
        return subprocess.run([sys.executable, "-B", "-c", script, str(tmp_path), str(index)],
                              cwd=Path(__file__).resolve().parents[1],
                              capture_output=True, text=True, timeout=20, check=True).stdout.strip()

    import time
    with ThreadPoolExecutor(max_workers=8) as pool:
        futures = [pool.submit(write, i) for i in range(8)]
        deadline = time.monotonic() + 10
        while len(list(tmp_path.glob("*.ready"))) != 8 and time.monotonic() < deadline:
            time.sleep(0.01)
        (tmp_path / "go").touch()
        assert sorted(future.result() for future in futures) == ["1"] + ["REVISION_CONFLICT"] * 7


def test_selection_retries_transient_windows_replace(tmp_path, monkeypatch):
    attempts = 0
    replace = os.replace

    def transient(source, destination):
        nonlocal attempts
        attempts += 1
        if attempts == 1:
            raise PermissionError("file temporarily held by reader")
        return replace(source, destination)

    monkeypatch.setattr(os, "replace", transient)
    store = SelectionStore(tmp_path, ModelCatalog())
    assert store.set(7, {"music": "ace-step"}, expected_revision=0)["revision"] == 1
    assert attempts == 2

def test_api_switches_between_enabled_tts_engines(client):
    options = client.get("/api/projects/1/model-options").json()["capabilities"]
    tts = next(item for item in options if item["capability"] == "tts")
    assert {item["id"] for item in tts["options"] if item["available"]} == {
        "indextts2", "qwen3-tts", "edge-tts",
    }
    for revision, engine in enumerate(("edge-tts", "qwen3-tts", "indextts2")):
        response = client.put("/api/projects/1/model-selection", json={
            "revision": revision, "selection": {"tts": engine},
        })
        assert response.status_code == 200, response.text
        tts = next(item for item in response.json()["capabilities"] if item["capability"] == "tts")
        assert tts["selected"] == engine
