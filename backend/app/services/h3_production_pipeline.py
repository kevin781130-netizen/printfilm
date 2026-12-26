"""H3-UPGRADE-INT｜正式 H3 交付管線：把全部閘門串成唯一的成片出口（fail-closed）。

順序（任一步失敗即拋 :class:`H3PipelineError`，並刪除所有中間產物與未驗收成片）::

    validate_pacing -> validate_motion_plan -> assert_production_tts_allowed
    -> SeedVR2UpscaleStage -> RifeInterpStage -> build_cinema_post_argv
    -> evaluate_aesthetic_qc -> 原子落檔

設計：
* 所有重活（超分 / 補幀 / FFmpeg / 量測）皆為注入的 runner，本模組不碰 GPU、不啟動行程。
* 成片先寫到暫存目錄，僅在審美 QC 判 ``PASS`` 後才以 ``os.replace`` 落到 ``dst``；
  因此交付位置上絕不會出現降級或未驗收的成片。
* ``dst`` 已存在即拒絕（不覆蓋）。
"""
from __future__ import annotations

import os
import shutil
import tempfile
from collections.abc import Callable, Mapping
from pathlib import Path
from typing import Any

from app.services.aesthetic_qc_gate import evaluate_aesthetic_qc
from app.services.cinema_post_pipeline import (
    CinemaPostError,
    DeliverySpec,
    SeedVR2UpscaleStage,
    build_cinema_post_argv,
)
from app.services.pacing_policy import PacingError, validate_motion_plan, validate_pacing
from app.services.rife_interp_stage import RifeError, interpolate
from app.services.tts_production_gate import TtsGateError, assert_production_tts_allowed

PostRunner = Callable[[list[str]], Any]
QcProbe = Callable[[Path], Mapping[str, Any]]


class H3PipelineError(ValueError):
    """正式交付被阻斷。``stage`` 為失敗閘門，``code`` 為該閘門的錯誤碼。"""

    def __init__(self, stage: str, code: str, message: str) -> None:
        super().__init__(f"{stage}:{code}: {message}")
        self.stage = stage
        self.code = code


def _guard(stage: str, exc: Exception) -> H3PipelineError:
    return H3PipelineError(stage, str(getattr(exc, "code", type(exc).__name__)), str(exc)[:300])


def run_h3_delivery(
    *,
    shots: Any,
    tts_provider: Any,
    tts_voice: Any = None,
    tts_argv: Any = None,
    src_video: str | Path,
    dst: str | Path,
    src_width: int,
    src_height: int,
    src_fps: Any,
    upscale_stage: SeedVR2UpscaleStage,
    rife_index_path: str | Path,
    rife_runner: Callable[..., None],
    post_runner: PostRunner,
    qc_probe: QcProbe,
    rife_models_root: str | Path | None = None,
    target_total_sec: Any = None,
    preset_name: str = "realistic_cinema",
    delivery: DeliverySpec | None = None,
    lut_cube_path: str | Path | None = None,
    ass_subtitle_path: str | Path | None = None,
    ffmpeg_bin: str = "ffmpeg",
) -> dict[str, Any]:
    """執行正式 H3 交付；成功回傳報告，任何閘門不過即 fail-closed 拋 :class:`H3PipelineError`。"""
    dst_p = Path(dst)
    src_p = Path(src_video)
    if dst_p.exists():
        raise H3PipelineError("output", "DST_EXISTS", f"{dst_p.name} already exists; refusing to overwrite")
    if not dst_p.parent.is_dir():
        raise H3PipelineError("output", "DST_DIR_MISSING", dst_p.parent.name)
    if dst_p.suffix.lower() != ".mp4":
        raise H3PipelineError("output", "INVALID_OUTPUT_PATH", "dst must end with .mp4")
    if not callable(post_runner) or not callable(qc_probe) or not callable(rife_runner):
        raise H3PipelineError("config", "RUNNER_UNCONFIGURED", "post_runner/qc_probe/rife_runner must be callable")
    if not isinstance(upscale_stage, SeedVR2UpscaleStage):
        raise H3PipelineError("config", "UPSCALE_STAGE_INVALID", "upscale_stage must be a SeedVR2UpscaleStage")

    report: dict[str, Any] = {"stages": []}

    # 1) 分鏡節奏 -> 2) 動態計畫（禁靜圖 PPT）
    try:
        report["pacing"] = validate_pacing(shots, target_total_sec=target_total_sec)
    except PacingError as exc:
        raise _guard("pacing", exc) from exc
    report["stages"].append("pacing")
    try:
        report["motion"] = validate_motion_plan(shots)
    except PacingError as exc:
        raise _guard("motion", exc) from exc
    report["stages"].append("motion")

    # 3) 語音（SAPI 永久封殺；僅 indextts2）
    try:
        assert_production_tts_allowed(tts_provider, voice=tts_voice, argv=tts_argv)
    except TtsGateError as exc:
        raise _guard("tts", exc) from exc
    report["stages"].append("tts")

    spec = delivery or DeliverySpec()
    fps = src_fps if type(src_fps) is int else None
    if fps not in (16, 24):
        raise H3PipelineError("rife", "INVALID_FPS", f"src_fps must be 16 or 24, got {src_fps!r}")

    tmp = Path(tempfile.mkdtemp(prefix=".h3tmp-", dir=str(dst_p.parent)))
    try:
        # 4) SeedVR2 超分
        up = tmp / "upscaled.mp4"
        try:
            upscale_stage.run(
                src_p, up,
                source_width=src_width, source_height=src_height,
                target_width=spec.width, target_height=spec.height, fps=fps,
            )
        except CinemaPostError as exc:
            raise _guard("upscale", exc) from exc
        report["stages"].append("upscale")

        # 5) RIFE 補幀（16fps -> 24fps；已是 24fps 則不需補幀，但仍需確認檔案可用）
        if fps == 16:
            mid = tmp / "interp.mp4"
            try:
                interpolate(up, mid, src_fps=16, target_fps=spec.fps, index_path=rife_index_path,
                            runner=rife_runner, models_root=rife_models_root)
            except RifeError as exc:
                raise _guard("rife", exc) from exc
            report["stages"].append("rife")
        else:
            mid = up
            report["stages"].append("rife_skipped_already_24fps")

        # 6) 電影後期（只編譯 argv，再交給注入 runner 執行）
        out_tmp = tmp / "final.mp4"
        try:
            argv = build_cinema_post_argv(
                mid, out_tmp, preset_name=preset_name, delivery=spec,
                lut_cube_path=lut_cube_path, ass_subtitle_path=ass_subtitle_path, ffmpeg_bin=ffmpeg_bin,
            )
            post_runner(argv)
        except CinemaPostError as exc:
            raise _guard("post", exc) from exc
        except Exception as exc:
            raise H3PipelineError("post", "POST_RUNNER_FAILED", f"{type(exc).__name__}: {str(exc)[:200]}") from exc
        if not out_tmp.is_file() or out_tmp.stat().st_size <= 0:
            raise H3PipelineError("post", "POST_EMPTY_OUTPUT", "post runner produced no output")
        report["stages"].append("post")

        # 7) 審美 QC：非 PASS 一律阻斷；QC 回報的 TTS 引擎必須與已放行 provider 一致
        try:
            qc_report = qc_probe(out_tmp)
        except Exception as exc:
            raise H3PipelineError("qc", "QC_PROBE_FAILED", f"{type(exc).__name__}: {str(exc)[:200]}") from exc
        verdict = evaluate_aesthetic_qc(qc_report)
        if verdict.status != "PASS":
            raise H3PipelineError("qc", "QC_FAILED", ",".join(verdict.reasons) or "FAIL")
        audio = qc_report.get("audio") if isinstance(qc_report, Mapping) else None
        engine = audio.get("tts_engine") if isinstance(audio, Mapping) else None
        if type(engine) is not str or engine.strip().lower() != str(tts_provider).strip().lower():
            raise H3PipelineError("qc", "TTS_ENGINE_MISMATCH", "QC tts_engine differs from approved provider")
        report["stages"].append("qc")
        report["qc"] = verdict.to_dict()

        # 8) 原子落檔（僅 PASS 才會走到這裡）
        if dst_p.exists():
            raise H3PipelineError("output", "DST_EXISTS", f"{dst_p.name} appeared during run")
        os.replace(out_tmp, dst_p)
        report["stages"].append("deliver")
        report["dst"] = dst_p.name
        report["ok"] = True
        return report
    finally:
        shutil.rmtree(tmp, ignore_errors=True)
