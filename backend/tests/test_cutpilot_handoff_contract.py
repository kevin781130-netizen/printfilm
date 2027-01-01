"""跨專案契約整合測試：FILMPRINT 產出的 cutpilot_handoff.json 必須直接通過
CutPilot 匯入器（``D:\\AI\\wt-cutpilot-fp-handoff`` 的 ``cutpilot.handoff.load_handoff``）。

需要 ffmpeg/ffprobe 在 PATH；CutPilot repo 不在時整檔 skip（唯讀檢視、絕不修改對方）。
"""
from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

from app.services.cutpilot_handoff import (
    CutpilotHandoffError,
    build_cutpilot_handoff,
    concat_shots_to_master,
    write_cutpilot_handoff,
)

CUTPILOT_REPO = Path(os.environ.get("CUTPILOT_REPO", r"D:\AI\wt-cutpilot-fp-handoff"))
FFMPEG = shutil.which("ffmpeg")
FFPROBE = shutil.which("ffprobe")

pytestmark = [
    pytest.mark.skipif(not FFMPEG or not FFPROBE, reason="ffmpeg/ffprobe required"),
    pytest.mark.skipif(not CUTPILOT_REPO.is_dir(), reason="CutPilot repo not present"),
]


def _ffmpeg(*argv: str) -> None:
    subprocess.run(["ffmpeg", "-nostdin", "-v", "error", *argv], check=True)


@pytest.fixture
def cutpilot_loader():
    sys.path.insert(0, str(CUTPILOT_REPO))
    try:
        from cutpilot.handoff import load_handoff  # noqa: PLC0415

        yield load_handoff
    finally:
        sys.path.pop(0)


def _make_master(tmp_path: Path) -> Path:
    master_dir = tmp_path / "master"
    master_dir.mkdir(parents=True, exist_ok=True)
    master = master_dir / "clean_feed.mp4"
    _ffmpeg("-f", "lavfi", "-i", "color=c=black:s=320x180:r=24:d=2",
            "-c:v", "libx264", "-pix_fmt", "yuv420p", str(master))
    return master


def _build_spec(master: Path) -> dict:
    return dict(
        project_id="77",
        sequence_id="seq-1",
        source_revision="r20261226",
        model_metadata={"h3_image": "minimax_h3_image_pruned_w4a8", "tts": "indextts2"},
        master_path=master,
        master_name="master/clean_feed.mp4",
        fps_num=24,
        fps_den=1,
        width=320,
        height=180,
        shots=[
            {"shot_id": "s1", "duration_sec": 1.0},
            {"shot_id": "s2", "duration_sec": 1.0},
        ],
        dialogue=[
            {"cue_id": "c1", "shot_id": "s1", "start_tick": 12000, "end_tick": 36000,
             "text": "你到底在想什麼", "lang": "zh-Hant", "speaker_id": "hero",
             "timing_source": "audio_measured",
             "word_spans": [{"start_tick": 12000, "end_tick": 24000, "text": "你到底"},
                            {"start_tick": 24000, "end_tick": 36000, "text": "在想什麼"}]},
        ],
        title="Rainy Night",
    )


def test_filmprint_handoff_passes_cutpilot_import(tmp_path, cutpilot_loader):
    master = _make_master(tmp_path)
    doc = build_cutpilot_handoff(**_build_spec(master))
    manifest = write_cutpilot_handoff(tmp_path, doc)

    handoff = cutpilot_loader(manifest)
    assert handoff.duration_ticks == 240000  # 2s @24fps @120k tps
    assert handoff.document["source"]["caption_state"] == "clean"
    assert [s["shot_id"] for s in handoff.document["shots"]] == ["s1", "s2"]


def test_concat_aac_priming_preserves_zero_start(tmp_path, cutpilot_loader):
    shots = []
    for index in range(2):
        shot = tmp_path / f"shot-{index}.mp4"
        _ffmpeg("-f", "lavfi", "-i", "testsrc2=s=320x180:r=24:d=1",
                "-f", "lavfi", "-i", "sine=frequency=440:sample_rate=44100:duration=1",
                "-c:v", "libx264", "-c:a", "aac", str(shot))
        shots.append(str(shot))

    master = tmp_path / "master" / "clean_feed.mp4"
    concat_shots_to_master(shots, master)
    manifest = write_cutpilot_handoff(tmp_path, build_cutpilot_handoff(**_build_spec(master)))
    assert cutpilot_loader(manifest).duration_ticks == 240000
    probe = subprocess.check_output([
        FFPROBE, "-v", "error", "-show_entries", "stream=codec_type,start_pts",
        "-of", "json", str(master),
    ])
    assert {stream["codec_type"]: stream["start_pts"]
            for stream in json.loads(probe)["streams"]} == {"video": 0, "audio": 0}


def test_tampered_sha256_fails_cutpilot_import(tmp_path, cutpilot_loader):
    master = _make_master(tmp_path)
    doc = build_cutpilot_handoff(**_build_spec(master))
    doc["source"]["sha256"] = "0" * 64
    manifest = write_cutpilot_handoff(tmp_path, doc)
    with pytest.raises(Exception, match="SHA-256"):
        cutpilot_loader(manifest)


def test_shot_coverage_mismatch_caught_by_cutpilot(tmp_path, cutpilot_loader):
    """producer 端 shots 覆蓋與母帶實際時長不符時，CutPilot 匯入器必拒。"""
    master = _make_master(tmp_path)
    spec = _build_spec(master)
    spec["shots"][0]["duration_sec"] = 0.5  # 總覆蓋 1.5s ≠ 母帶 2s
    doc = build_cutpilot_handoff(**spec)  # builder 只驗自我一致；真相由匯入器對 ffprobe 驗
    manifest = write_cutpilot_handoff(tmp_path, doc)
    from cutpilot.handoff import HandoffError

    with pytest.raises(HandoffError):
        cutpilot_loader(manifest)


def test_concat_missing_shot_fails_closed(tmp_path):
    with pytest.raises(CutpilotHandoffError):
        concat_shots_to_master([str(tmp_path / "nope.mp4")], tmp_path / "m.mp4")


def test_builder_requires_existing_master(tmp_path):
    with pytest.raises(CutpilotHandoffError) as e:
        build_cutpilot_handoff(**_build_spec(tmp_path / "missing.mp4"))
    assert e.value.code == "MISSING_MASTER"

