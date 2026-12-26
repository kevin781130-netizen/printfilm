"""H3-UPGRADE-INT｜正式 H3 交付管線：把全部閘門串成唯一的成片出口（fail-closed）。

順序（任一步失敗即拋 :class:`H3PipelineError`，並刪除所有中間產物與未驗收成片）::

    validate_pacing -> validate_motion_plan -> assert_production_tts_allowed
    -> SeedVR2UpscaleStage -> RifeInterpStage -> build_cinema_post_argv
    -> evaluate_aesthetic_qc -> 原子落檔

設計：
* Media stages use injected runners. The default upscale probe runs CPU-only ffprobe.
* 成片先寫到暫存目錄，僅在審美 QC 判 ``PASS`` 後才以 ``os.replace`` 落到 ``dst``；
  因此交付位置上絕不會出現降級或未驗收的成片。
* ``dst`` 已存在即拒絕（不覆蓋）。
"""
from __future__ import annotations

import json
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
    SeedVR2UpscaleStage,  # noqa: F401 — 向後相容再匯出（管線已不再 isinstance 綁定）
    build_cinema_post_argv,
)
from app.services.ffmpeg_compose import probe_video_dimensions
from app.services.pacing_policy import PacingError, validate_motion_plan, validate_pacing
from app.services.rife_interp_stage import RifeError, interpolate
from app.services.upscale_stage_protocol import UpscaleStage, is_upscale_stage
from app.services.tts_production_gate import TtsGateError, assert_production_tts_allowed

PostRunner = Callable[[list[str]], Any]
QcProbe = Callable[[Path], Mapping[str, Any]]
DimensionProbe = Callable[[Path], tuple[int, int] | None]


class H3PipelineError(ValueError):
    """正式交付被阻斷。``stage`` 為失敗閘門，``code`` 為該閘門的錯誤碼。"""

    def __init__(self, stage: str, code: str, message: str) -> None:
        super().__init__(f"{stage}:{code}: {message}")
        self.stage = stage
        self.code = code


def _guard(stage: str, exc: Exception) -> H3PipelineError:
    return H3PipelineError(stage, str(getattr(exc, "code", type(exc).__name__)), str(exc)[:300])


def _run_upscale(
    stage: UpscaleStage, source: Path, target: Path, *, width: int, height: int,
    spec: DeliverySpec, fps: int, probe: DimensionProbe,
) -> Path:
    # Snapshot the designated path before a custom runner can create it.
    expected = target.resolve()
    try:
        produced = stage.run(
            source, target, source_width=width, source_height=height,
            target_width=spec.width, target_height=spec.height, fps=fps,
        )
    except CinemaPostError as exc:
        raise _guard("upscale", exc) from exc
    except Exception as exc:
        raise H3PipelineError("upscale", "UPSCALE_RUNNER_FAILED", type(exc).__name__) from exc
    try:
        valid = (Path(produced).resolve(strict=True) == expected
                 and target.resolve(strict=True) == expected and not target.is_symlink()
                 and target.is_file() and target.stat().st_size > 0
                 and not target.samefile(source))
    except (TypeError, ValueError, OSError, RuntimeError):
        valid = False
    if not valid:
        raise H3PipelineError("upscale", "UPSCALE_OUTPUT_MISSING", "expected a new nonempty video at the designated output")
    try:
        actual_width, actual_height = probe(target) or (0, 0)
        valid_dimensions = (type(actual_width) is int and type(actual_height) is int
                            and actual_width >= spec.width and actual_height >= spec.height)
    except Exception as exc:
        raise H3PipelineError("upscale", "UPSCALE_OUTPUT_INVALID", "could not probe output resolution") from exc
    if not valid_dimensions:
        raise H3PipelineError("upscale", "UPSCALE_OUTPUT_INVALID", "output resolution is missing or below target")
    return target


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
    upscale_stage: UpscaleStage,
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
    burn_subtitles: bool = True,
    ffmpeg_bin: str = "ffmpeg",
    upscale_probe: DimensionProbe = probe_video_dimensions,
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
    if not is_upscale_stage(upscale_stage):
        raise H3PipelineError("config", "UPSCALE_STAGE_INVALID", "upscale_stage must implement run() (UpscaleStage protocol)")
    if type(burn_subtitles) is not bool:
        raise H3PipelineError("config", "BURN_SUBTITLES_INVALID", "burn_subtitles must be a bool")
    if not burn_subtitles:
        ass_subtitle_path = None  # clean feed：絕不硬燒字幕

    report: dict[str, Any] = {"stages": [], "burn_subtitles": burn_subtitles}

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
    allowed_tts = frozenset({tts_provider.strip().lower()})
    report["stages"].append("tts")

    spec = delivery or DeliverySpec()
    fps = src_fps if type(src_fps) is int else None
    if fps not in (16, 24):
        raise H3PipelineError("rife", "INVALID_FPS", f"src_fps must be 16 or 24, got {src_fps!r}")

    tmp = Path(tempfile.mkdtemp(prefix=".h3tmp-", dir=str(dst_p.parent)))
    try:
        # 4) SeedVR2 超分
        up = _run_upscale(
            upscale_stage, src_p, tmp / "upscaled.mp4",
            width=src_width, height=src_height, spec=spec, fps=fps, probe=upscale_probe,
        )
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
        verdict = evaluate_aesthetic_qc(qc_report, allowed_tts_engines=allowed_tts)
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


# ---------------------------------------------------------------------------
# H3-REF2VA-B3｜Audio-First × MiniMax-H3 Ref2VA 原生音畫同出交付（單一文戲單元）
# ---------------------------------------------------------------------------
#
#   plan_units -> assemble_unit_audio -> build_slot_plan -> validate_ref2va_unit_pacing
#   -> compile_six_field_prompt + lint_six_field_prompt -> build_ref2va_payload/run_ref2va
#   -> SeedVR2UpscaleStage -> build_cinema_post_argv(scale+crop, audio_copy=True, 實測 ASS)
#   -> evaluate_aesthetic_qc -> 原子落檔
#
# 口型由 H3 原生 <Audio 1> 驅動；MuseTalk 僅為選配備援，不在本出口內。
# 所有中間產物（逐句 WAV、單元音軌、raw/upscaled、ASS）都放在 dst 同層暫存目錄，失敗即整包刪除。

from app.services.cinema_post_pipeline import write_ass_subtitles  # noqa: E402
from app.services.h3_ref2va_executor import Ref2vaError, build_ref2va_payload, run_ref2va  # noqa: E402
from app.services.h3_six_field_compiler import (  # noqa: E402
    SixFieldError,
    compile_six_field_prompt,
    lint_six_field_prompt,
)
from app.services.pacing_policy import validate_ref2va_unit_pacing  # noqa: E402
from app.services.ref2va_audio_assembler import AudioAssemblyError, assemble_unit_audio  # noqa: E402
from app.services.ref2va_slot_budget import SlotBudgetError, build_slot_plan  # noqa: E402
from app.services.ref2va_unit_planner import UnitPlanError, plan_units  # noqa: E402

Ref2vaRunner = Callable[[Mapping[str, Any], Path], Any]


def run_h3_ref2va_delivery(
    *,
    lines: Any,
    tts_runner: Callable[..., Any],
    pictures: Any,
    prompt_spec: Mapping[str, Any],
    unit_shots: Any,
    ref2va_runner: Ref2vaRunner,
    upscale_stage: UpscaleStage,
    post_runner: PostRunner,
    qc_probe: QcProbe,
    dst: str | Path,
    tts_provider: Any = "indextts2",
    max_unit_sec: int = 15,
    chain_depth: int = 0,
    reanchored_face_lock: bool = False,
    width: int = 832,
    height: int = 480,
    seed: int = 1247,
    steps: int = 20,
    preset_name: str = "realistic_cinema",
    delivery: DeliverySpec | None = None,
    burn_subtitles: bool = True,
    ffmpeg_bin: str = "ffmpeg",
    upscale_probe: DimensionProbe = probe_video_dimensions,
) -> dict[str, Any]:
    """單一 Ref2VA 文戲單元的正式交付；任何閘門不過即 fail-closed 拋 :class:`H3PipelineError`。"""
    dst_p = Path(dst)
    if dst_p.exists():
        raise H3PipelineError("output", "DST_EXISTS", f"{dst_p.name} already exists; refusing to overwrite")
    if not dst_p.parent.is_dir():
        raise H3PipelineError("output", "DST_DIR_MISSING", dst_p.parent.name)
    if dst_p.suffix.lower() != ".mp4":
        raise H3PipelineError("output", "INVALID_OUTPUT_PATH", "dst must end with .mp4")
    if type(burn_subtitles) is not bool:
        raise H3PipelineError("config", "BURN_SUBTITLES_INVALID", "burn_subtitles must be a bool")
    cues_p = dst_p.with_name(dst_p.stem + ".cues.json")
    if not burn_subtitles and cues_p.exists():
        raise H3PipelineError("output", "DST_EXISTS", f"{cues_p.name} already exists; refusing to overwrite")
    for name, fn in (("tts_runner", tts_runner), ("ref2va_runner", ref2va_runner),
                     ("post_runner", post_runner), ("qc_probe", qc_probe)):
        if not callable(fn):
            raise H3PipelineError("config", "RUNNER_UNCONFIGURED", f"{name} must be callable")
    if not is_upscale_stage(upscale_stage):
        raise H3PipelineError("config", "UPSCALE_STAGE_INVALID", "upscale_stage must implement run() (UpscaleStage protocol)")

    report: dict[str, Any] = {"stages": [], "mode": "ref2va", "burn_subtitles": burn_subtitles}
    try:
        assert_production_tts_allowed(tts_provider)
    except TtsGateError as exc:
        raise _guard("tts", exc) from exc
    allowed_tts = frozenset({tts_provider.strip().lower()})

    # 1) 劇本 -> 單元（本出口只交付恰好 1 個單元；多單元請逐單元呼叫）
    try:
        units = plan_units(lines, max_unit_sec=max_unit_sec)
    except UnitPlanError as exc:
        raise _guard("plan", exc) from exc
    if len(units) != 1:
        raise H3PipelineError("plan", "MULTI_UNIT_NOT_SUPPORTED", f"script plans into {len(units)} units; deliver one unit per call")
    unit = units[0]
    report["unit"] = {k: unit[k] for k in ("unit_id", "unit_sec", "char_count", "char_budget")}
    report["stages"].append("plan")

    spec = delivery or DeliverySpec()
    tmp = Path(tempfile.mkdtemp(prefix=".h3r2v-", dir=str(dst_p.parent)))
    try:
        # 2) Audio-First：逐句 IndexTTS-2 -> 單元 <Audio 1> + 實測時間戳
        audio_dir = tmp / "audio"
        audio_dir.mkdir()
        try:
            audio = assemble_unit_audio(unit["lines"], tts_runner, audio_dir,
                                        provider=tts_provider, unit_id=unit["unit_id"])
        except (AudioAssemblyError, TtsGateError) as exc:
            raise _guard("audio", exc) from exc
        except Exception as exc:
            raise H3PipelineError("audio", "TTS_RUNNER_FAILED", f"{type(exc).__name__}: {str(exc)[:200]}") from exc
        audio_path = Path(audio["audio_path"])
        report["audio"] = {"total_ms": audio["total_ms"], "frames": audio["frames"], "cue_source": audio["cue_source"]}
        report["stages"].append("audio")

        # 3) 9/3/3 槽位預算（音軌以檔名入槽，實體路徑經 assets 交給 runner 佈署）
        try:
            slots = build_slot_plan(pictures=pictures, audios=[{"path": audio_path.name}])
        except SlotBudgetError as exc:
            raise _guard("slots", exc) from exc
        image_names = [v for k, v in slots["slots"].items() if k.startswith("<Picture ")]
        report["slots"] = slots["counts"]
        report["stages"].append("slots")

        # 4) 單元節奏（5–15s、17k+5、內切 2–5、運鏡 ≤1、正反打硬切、鏈式重錨）
        try:
            report["pacing"] = validate_ref2va_unit_pacing({
                "duration_sec": audio["total_ms"] / 1000, "frames": audio["frames"], "shots": unit_shots,
                "chain_depth": chain_depth, "reanchored_face_lock": reanchored_face_lock,
            })
        except PacingError as exc:
            raise _guard("pacing", exc) from exc
        report["stages"].append("pacing")

        # 5) 官方六欄位提示詞
        try:
            prompt = compile_six_field_prompt(prompt_spec)
            lint_six_field_prompt(prompt, picture_count=len(image_names), video_count=0, audio_count=1)
        except SixFieldError as exc:
            raise _guard("prompt", exc) from exc
        report["stages"].append("prompt")

        # 6) MiniMax-H3 Ref2VA 原生音畫同出
        raw = tmp / "raw_ref2va.mp4"
        try:
            payload = build_ref2va_payload(prompt=prompt, images=image_names, audios=[audio_path.name],
                                           width=width, height=height, length=audio["frames"],
                                           seed=seed, steps=steps)
            payload["assets"] = {audio_path.name: str(audio_path)}
            run_ref2va(payload, raw, runner=ref2va_runner)
        except Ref2vaError as exc:
            raise _guard("ref2va", exc) from exc
        report["stages"].append("ref2va")

        # 7) SeedVR2 只放大畫面
        up = _run_upscale(
            upscale_stage, raw, tmp / "upscaled.mp4",
            width=width, height=height, spec=spec, fps=spec.fps, probe=upscale_probe,
        )
        report["stages"].append("upscale")

        # 8) 電影後期：0 黑邊 scale+crop、原音軌 copy、實測時間戳 ASS
        out_tmp = tmp / "final.mp4"
        try:
            ass = (write_ass_subtitles([c.to_subtitle_cue() for c in audio["cues"]], tmp / "subs.ass")
                   if burn_subtitles else None)  # clean feed：不硬燒，改輸出時間戳 JSON
            argv = build_cinema_post_argv(up, out_tmp, preset_name=preset_name, delivery=spec,
                                          ass_subtitle_path=ass, ffmpeg_bin=ffmpeg_bin, audio_copy=True)
            post_runner(argv)
        except CinemaPostError as exc:
            raise _guard("post", exc) from exc
        except Exception as exc:
            raise H3PipelineError("post", "POST_RUNNER_FAILED", f"{type(exc).__name__}: {str(exc)[:200]}") from exc
        if not out_tmp.is_file() or out_tmp.stat().st_size <= 0:
            raise H3PipelineError("post", "POST_EMPTY_OUTPUT", "post runner produced no output")
        report["stages"].append("post")

        # 9) 審美 QC
        try:
            qc_report = qc_probe(out_tmp)
        except Exception as exc:
            raise H3PipelineError("qc", "QC_PROBE_FAILED", f"{type(exc).__name__}: {str(exc)[:200]}") from exc
        verdict = evaluate_aesthetic_qc(qc_report, allowed_tts_engines=allowed_tts)
        if verdict.status != "PASS":
            raise H3PipelineError("qc", "QC_FAILED", ",".join(verdict.reasons) or "FAIL")
        shots_qc = qc_report.get("shots") if isinstance(qc_report, Mapping) else None
        if not shots_qc or any(not isinstance(s, Mapping) or s.get("render") != "ref2va" for s in shots_qc):
            raise H3PipelineError("qc", "QC_RENDER_MISMATCH", "QC report must describe ref2va units only")
        audio_qc = qc_report.get("audio")
        engine = audio_qc.get("tts_engine") if isinstance(audio_qc, Mapping) else None
        if type(engine) is not str or engine.strip().lower() != str(tts_provider).strip().lower():
            raise H3PipelineError("qc", "TTS_ENGINE_MISMATCH", "QC tts_engine differs from approved provider")
        report["qc"] = verdict.to_dict()
        report["stages"].append("qc")

        # 10) 原子落檔
        if dst_p.exists():
            raise H3PipelineError("output", "DST_EXISTS", f"{dst_p.name} appeared during run")
        if not burn_subtitles:
            cues_tmp = tmp / "cues.json"
            cues_tmp.write_text(json.dumps({
                "schema": "filmprint.cues/v1", "source": "measured_tts",
                "cues": [{"start_ms": c.start_ms, "end_ms": c.end_ms, "text": c.text, "speaker": c.speaker}
                         for c in audio["cues"]],
            }, ensure_ascii=False, indent=2), encoding="utf-8", newline="\n")
            os.replace(cues_tmp, cues_p)
            report["cues_json"] = cues_p.name
        try:
            os.replace(out_tmp, dst_p)
        except BaseException:
            if not burn_subtitles:
                cues_p.unlink(missing_ok=True)
            raise
        report["stages"].append("deliver")
        report["dst"] = dst_p.name
        report["ok"] = True
        return report
    finally:
        shutil.rmtree(tmp, ignore_errors=True)
