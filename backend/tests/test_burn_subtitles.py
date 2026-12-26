"""後期管線字幕開關：burn_subtitles=False 不硬燒 ASS、保留純淨成片＋時間戳 JSON（交給 CutPilot）。"""
from __future__ import annotations

import json
from pathlib import Path

import pytest

from app.services.h3_production_pipeline import H3PipelineError, run_h3_delivery, run_h3_ref2va_delivery

from test_h3_ref2va_e2e import env as ref_env  # noqa: F401  (fixture)
from test_h3_upgrade_e2e import env as legacy_env  # noqa: F401  (fixture)


@pytest.fixture
def ref(ref_env):  # noqa: F811
    return ref_env


@pytest.fixture
def legacy(legacy_env):  # noqa: F811
    return legacy_env


def _vf(argv):
    return argv[argv.index("-vf") + 1]


def test_ref2va_default_burns_ass_and_writes_no_cues(ref):
    kw, out, seen = ref
    r = run_h3_ref2va_delivery(**kw)
    assert r["burn_subtitles"] is True and "subs.ass" in _vf(seen["argv"])
    assert [p.name for p in out.iterdir()] == ["unit.mp4"] and "cues_json" not in r


def test_ref2va_clean_feed_skips_ass_and_writes_timestamps(ref):
    kw, out, seen = ref
    r = run_h3_ref2va_delivery(**kw, burn_subtitles=False)
    assert r["burn_subtitles"] is False and r["cues_json"] == "unit.cues.json"
    vf = _vf(seen["argv"])
    assert "subs.ass" not in vf and "ass=" not in vf and "subtitles=" not in vf
    assert sorted(p.name for p in out.iterdir()) == ["unit.cues.json", "unit.mp4"]
    data = json.loads((out / "unit.cues.json").read_text(encoding="utf-8"))
    assert data["schema"] == "filmprint.cues/v1" and data["source"] == "measured_tts"
    assert [(c["start_ms"], c["end_ms"]) for c in data["cues"]] == [(400, 3400), (3900, 7400)]
    assert data["cues"][0]["text"] and data["cues"][0]["speaker"]
    assert kw["dst"].read_bytes() == b"FINAL"  # 成片不變，只是沒硬燒


@pytest.mark.parametrize("bad", ["false", 0, 1, None, "no"])
def test_ref2va_burn_flag_must_be_bool(ref, bad):
    kw, out, _ = ref
    with pytest.raises(H3PipelineError) as e:
        run_h3_ref2va_delivery(**kw, burn_subtitles=bad)
    assert e.value.code == "BURN_SUBTITLES_INVALID" and list(out.iterdir()) == []


def test_ref2va_clean_feed_refuses_existing_cues_file(ref):
    kw, out, _ = ref
    (out / "unit.cues.json").write_text("old", encoding="utf-8")
    with pytest.raises(H3PipelineError) as e:
        run_h3_ref2va_delivery(**kw, burn_subtitles=False)
    assert e.value.code == "DST_EXISTS" and (out / "unit.cues.json").read_text(encoding="utf-8") == "old"


def test_ref2va_clean_feed_failure_leaves_no_cues(ref):
    kw, out, _ = ref
    kw["qc_probe"] = lambda p: (_ for _ in ()).throw(RuntimeError("qc down"))
    with pytest.raises(H3PipelineError):
        run_h3_ref2va_delivery(**kw, burn_subtitles=False)
    assert list(out.iterdir()) == []


def test_legacy_pipeline_clean_feed_drops_ass_path(legacy, tmp_path):
    kw, out, _, _ = legacy
    seen = {}
    ass = tmp_path / "x.ass"
    ass.write_text("[Script Info]\n", encoding="utf-8")

    def post(argv):
        seen["argv"] = argv
        Path(argv[-1]).write_bytes(b"FINAL")
    kw["post_runner"] = post
    kw["ass_subtitle_path"] = ass
    r = run_h3_delivery(**kw, burn_subtitles=False)
    assert r["burn_subtitles"] is False and "x.ass" not in _vf(seen["argv"])
    # 預設仍硬燒（對照組，確認上面是開關造成的差異）
    kw["dst"] = out / "again.mp4"
    run_h3_delivery(**kw)
    assert "x.ass" in _vf(seen["argv"])


def test_legacy_burn_flag_must_be_bool(legacy):
    kw, out, _, _ = legacy
    with pytest.raises(H3PipelineError) as e:
        run_h3_delivery(**kw, burn_subtitles="false")
    assert e.value.code == "BURN_SUBTITLES_INVALID"
