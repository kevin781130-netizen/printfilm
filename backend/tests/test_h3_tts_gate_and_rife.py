"""H3-P0-B tests: SAPI ban / IndexTTS-2 contract and RIFE interpolation stage."""
from __future__ import annotations

import json
from pathlib import Path

import pytest

from app.services.models_index_resolver import ModelIndexError, safe_path_under_root
from app.services.rife_interp_stage import RifeError, interpolate, resolve_rife_model
from app.services.tts_production_gate import (
    TtsGateError,
    assert_no_sapi,
    assert_production_tts_allowed,
    resolve_indextts_model,
)


def _write_index(root: Path, entries: list[dict]) -> Path:
    p = root / "models_index.json"
    p.write_text(json.dumps({"collected": entries}), encoding="utf-8")
    return p


def _entry(cat, slot, rel):
    return {"category": cat, "slot_id": slot, "relative_path": rel, "capability": f"['{cat}']"}


@pytest.fixture
def models(tmp_path: Path):
    root = tmp_path / "models"
    (root / "tts" / "indextts2").mkdir(parents=True)
    (root / "tts" / "indextts2" / "weights.bin").write_bytes(b"w")
    (root / "interp").mkdir()
    (root / "interp" / "rife49.pth").write_bytes(b"r")
    idx = _write_index(root, [
        _entry("tts", "tts-indextts2", "tts/indextts2"),
        _entry("interp", "interp-rife49", "interp/rife49.pth"),
        _entry("lora", "other", "lora/x"),
    ])
    return root, idx


def code(fn, *a, **kw):
    with pytest.raises((TtsGateError, RifeError, ModelIndexError)) as ei:
        fn(*a, **kw)
    return ei.value.code


# ---- SAPI ban ---------------------------------------------------------------

@pytest.mark.parametrize("bad", [
    "SAPI", "sapi5", "pyttsx3", "System.Speech.Synthesis", "SpeechSynthesizer",
    "SAPI.SpVoice", "Microsoft Hanhan Desktop", "microsoft_huihui", "Microsoft-Yaoyao", "Microsoft KANGKANG",
])
def test_sapi_markers_rejected(bad):
    assert code(assert_no_sapi, bad) == "SAPI_FORBIDDEN_IN_PRODUCTION"


def test_sapi_detected_in_nested_argv_dict_bytes_and_path():
    assert code(assert_no_sapi, ["python", "-m", "pyttsx3"]) == "SAPI_FORBIDDEN_IN_PRODUCTION"
    assert code(assert_no_sapi, {"voice": {"name": "Microsoft Hanhan"}}) == "SAPI_FORBIDDEN_IN_PRODUCTION"
    assert code(assert_no_sapi, {"System.Speech": 1}) == "SAPI_FORBIDDEN_IN_PRODUCTION"
    assert code(assert_no_sapi, b"use SAPI voice") == "SAPI_FORBIDDEN_IN_PRODUCTION"
    assert code(assert_no_sapi, Path("C:/x/pyttsx3/voice")) == "SAPI_FORBIDDEN_IN_PRODUCTION"
    assert_no_sapi("indextts2", ["worker", "tts", "--voice", "zh_female_01"], {"a": [1, 2.5, None]}, 5)


def test_gate_refuses_oversized_or_deep_input():
    deep: list = []
    cur = deep
    for _ in range(20):
        nxt: list = []
        cur.append(nxt)
        cur = nxt
    assert code(assert_no_sapi, deep) == "TTS_INPUT_TOO_COMPLEX"
    assert code(assert_no_sapi, ["x"] * 10_001) == "TTS_INPUT_TOO_COMPLEX"


def test_production_provider_allowlist():
    assert_production_tts_allowed("indextts2", voice="zh_female_01", argv=["worker", "tts"])
    assert_production_tts_allowed("  IndexTTS2 ")
    for prov in ("edge_tts", "sapi", "pyttsx3", "", None, 5):
        assert code(assert_production_tts_allowed, prov) in {"SAPI_FORBIDDEN_IN_PRODUCTION", "TTS_PROVIDER_NOT_PRODUCTION"}
    assert code(assert_production_tts_allowed, "edge_tts") == "TTS_PROVIDER_NOT_PRODUCTION"
    assert code(assert_production_tts_allowed, "indextts2", voice="Microsoft Hanhan") == "SAPI_FORBIDDEN_IN_PRODUCTION"
    assert code(assert_production_tts_allowed, "indextts2", argv=["x", "System.Speech"]) == "SAPI_FORBIDDEN_IN_PRODUCTION"


def test_local_tts_adapter_run_blocks_sapi_argv():
    from app.services.local_tts_asr import LocalTtsAdapter

    calls = []
    # construct without touching the real filesystem
    ad = LocalTtsAdapter.__new__(LocalTtsAdapter)
    ad._execute = lambda argv: calls.append(argv) or "ok"
    assert code(ad._run, ["python", "-m", "pyttsx3", "--text", "hi"], None) == "SAPI_FORBIDDEN_IN_PRODUCTION"
    assert calls == []
    assert ad._run(["worker", "tts", "--voice", "zh_female_01"], None) == "ok"
    assert calls == [["worker", "tts", "--voice", "zh_female_01"]]


# ---- IndexTTS-2 model resolution ------------------------------------------------

def test_resolve_indextts_model_ok(models):
    root, idx = models
    r = resolve_indextts_model(idx)
    assert r["slot_id"] == "tts-indextts2" and Path(r["path"]) == (root / "tts" / "indextts2").resolve()
    assert resolve_indextts_model(idx, models_root=root)["slot_id"] == "tts-indextts2"


def test_missing_tts_weights_never_falls_back(tmp_path: Path):
    root = tmp_path / "m"
    root.mkdir()
    assert code(resolve_indextts_model, root / "nope.json") == "TTS_MODEL_MISSING"
    idx = _write_index(root, [_entry("lora", "x", "lora/x")])
    assert code(resolve_indextts_model, idx) == "TTS_MODEL_MISSING"
    idx = _write_index(root, [_entry("tts", "tts-indextts2", "tts/indextts2")])
    assert code(resolve_indextts_model, idx) == "TTS_MODEL_MISSING"  # entry exists, directory does not
    (root / "tts" / "indextts2").mkdir(parents=True)
    assert code(resolve_indextts_model, idx) == "TTS_MODEL_MISSING"  # empty directory


def test_tts_path_escape_and_ambiguity(tmp_path: Path):
    root = tmp_path / "m"
    (root / "tts" / "indextts2").mkdir(parents=True)
    (root / "tts" / "indextts2" / "w").write_bytes(b"1")
    outside = tmp_path / "evil"
    outside.mkdir()
    (outside / "w").write_bytes(b"1")
    for rel in ("../evil", str(outside), "tts/../../evil", "\\\\srv\\share\\indextts2"):
        idx = _write_index(root, [_entry("tts", "tts-indextts2", rel)])
        assert code(resolve_indextts_model, idx) == "PATH_FORBIDDEN"
    idx = _write_index(root, [_entry("tts", "tts-indextts2", "tts/indextts2"), _entry("tts", "tts-indextts2-b", "tts/indextts2")])
    assert code(resolve_indextts_model, idx) == "TTS_MODEL_AMBIGUOUS"


def test_safe_path_rejects_links_and_bad_values(tmp_path: Path, monkeypatch):
    root = tmp_path / "m"
    (root / "d").mkdir(parents=True)
    (root / "d" / "f").write_bytes(b"1")
    real = Path.is_symlink
    monkeypatch.setattr(Path, "is_symlink", lambda self: self.name == "d" or real(self))
    assert code(safe_path_under_root, root, "d/f", want_dir=False) == "PATH_FORBIDDEN"
    monkeypatch.setattr(Path, "is_symlink", real)
    assert safe_path_under_root(root, "d/f", want_dir=False).name == "f"
    for bad in ("", "a\x00b", None):
        assert code(safe_path_under_root, root, bad, want_dir=False) == "PATH_FORBIDDEN"
    assert code(safe_path_under_root, tmp_path / "gone", "d", want_dir=True) == "MODELS_ROOT_UNAVAILABLE"
    (root / "z").write_bytes(b"")
    assert code(safe_path_under_root, root, "z", want_dir=False) == "MODEL_PATH_MISSING"


# ---- RIFE ----------------------------------------------------------------------

def _runner_ok(model, src, dst, s, t):
    assert model.name == "rife49.pth" and s < t
    Path(dst).write_bytes(b"interpolated")


def _clip(tmp_path: Path) -> Path:
    p = tmp_path / "in.mp4"
    p.write_bytes(b"video")
    return p


def test_rife_happy_path_and_atomic_output(models, tmp_path: Path):
    root, idx = models
    dst = tmp_path / "out.mp4"
    rep = interpolate(_clip(tmp_path), dst, src_fps=16, target_fps=24, index_path=idx, runner=_runner_ok)
    assert rep == {"dst": "out.mp4", "src_fps": 16, "target_fps": 24, "model_slot": "interp-rife49", "bytes": 12}
    assert dst.read_bytes() == b"interpolated" and not (tmp_path / "out.mp4.part").exists()
    assert interpolate(_clip(tmp_path), tmp_path / "o2.mp4", src_fps=24, target_fps=30, index_path=idx, runner=_runner_ok)["target_fps"] == 30


@pytest.mark.parametrize("s,t", [(16, 16), (24, 24), (24, 16), (30, 30), (12, 24), (16, 60), (True, 24), (16.0, 24), ("16", 24), (16, None)])
def test_rife_invalid_fps_rejected(models, tmp_path: Path, s, t):
    _, idx = models
    assert code(interpolate, _clip(tmp_path), tmp_path / "o.mp4", src_fps=s, target_fps=t, index_path=idx, runner=_runner_ok) == "INVALID_FPS"


def test_rife_missing_model_fails_closed(tmp_path: Path):
    root = tmp_path / "m"
    root.mkdir()
    idx = _write_index(root, [_entry("lora", "x", "lora/x")])
    assert code(interpolate, _clip(tmp_path), tmp_path / "o.mp4", src_fps=16, target_fps=24, index_path=idx, runner=_runner_ok) == "RIFE_MODEL_MISSING"
    idx = _write_index(root, [_entry("interp", "interp-rife49", "interp/rife49.pth")])
    assert code(resolve_rife_model, idx) == "RIFE_MODEL_MISSING"  # entry but no file
    idx = _write_index(root, [_entry("interp", "interp-rife49", "../rife49.pth")])
    assert code(resolve_rife_model, idx) == "PATH_FORBIDDEN"


def test_rife_empty_or_failed_runner_leaves_no_output(models, tmp_path: Path):
    _, idx = models
    dst = tmp_path / "o.mp4"
    assert code(interpolate, _clip(tmp_path), dst, src_fps=16, target_fps=24, index_path=idx,
                runner=lambda m, s, d, a, b: Path(d).write_bytes(b"")) == "RIFE_EMPTY_OUTPUT"
    assert code(interpolate, _clip(tmp_path), dst, src_fps=16, target_fps=24, index_path=idx,
                runner=lambda m, s, d, a, b: None) == "RIFE_EMPTY_OUTPUT"

    def boom(m, s, d, a, b):
        Path(d).write_bytes(b"partial")
        raise RuntimeError("cuda oom")

    assert code(interpolate, _clip(tmp_path), dst, src_fps=16, target_fps=24, index_path=idx, runner=boom) == "RIFE_RUNNER_FAILED"
    assert not dst.exists() and not (tmp_path / "o.mp4.part").exists()


def test_rife_source_and_destination_guards(models, tmp_path: Path):
    _, idx = models
    kw = dict(src_fps=16, target_fps=24, index_path=idx, runner=_runner_ok)
    assert code(interpolate, tmp_path / "none.mp4", tmp_path / "o.mp4", **kw) == "SOURCE_MISSING"
    empty = tmp_path / "empty.mp4"
    empty.write_bytes(b"")
    assert code(interpolate, empty, tmp_path / "o.mp4", **kw) == "SOURCE_MISSING"
    src = _clip(tmp_path)
    assert code(interpolate, src, src, **kw) == "DST_IS_SOURCE"
    exist = tmp_path / "exists.mp4"
    exist.write_bytes(b"old")
    assert code(interpolate, src, exist, **kw) == "DST_EXISTS"
    assert exist.read_bytes() == b"old"
    assert code(interpolate, src, tmp_path / "nodir" / "o.mp4", **kw) == "DST_DIR_MISSING"
    assert code(interpolate, src, tmp_path / "o.mp4", **{**kw, "runner": None}) == "INVALID_RUNNER"
