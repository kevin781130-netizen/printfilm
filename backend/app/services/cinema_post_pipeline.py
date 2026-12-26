"""FILMPRINT H3-P0-A1 後期電影包裝管線：SeedVR2 超分＋電影調色/顆粒＋ASS 影視字幕。

純 Python 標準庫實作（零 GPU 依賴於模組匯入期，所有執行器皆可插拔注入並嚴格 fail-closed）：
1. SeedVR2UpscaleStage：依本機 models_index.json 解析 upscale 模型槽位（預設 upscale-seedvr2），
   將 480p/720p H3 影片超分至 1080p；缺索引、缺模型、缺實體檔或未配置 runner 一律 fail-closed。
2. 電影調色與質感 Preset（COLOR_PRESETS）＋成片規格（DeliverySpec：1080p、>=8Mbps、24fps）＋
   可選 3D LUT（.cube）與確定性 FFmpeg argv 編譯（shell=False）。
3. ASS 影視級字幕生成器：支援思源黑體/黑體、柔和陰影或半透明底框、UTF-8 編碼與嚴格特殊字元跳脫。
"""
from __future__ import annotations

import json
import math
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any


class CinemaPostError(ValueError):
    """後期電影包裝管線之 fail-closed 錯誤（附穩定錯誤碼）。"""

    def __init__(self, code: str, message: str) -> None:
        super().__init__(f"{code}: {message}")
        self.code = code
        self.message = message


def _validate_path_str(raw: str | Path, label: str) -> Path:
    if isinstance(raw, Path):
        text = str(raw)
    elif type(raw) is str:
        text = raw
    else:
        raise CinemaPostError("INVALID_PATH", f"{label} must be str or Path")
    if not text.strip():
        raise CinemaPostError("INVALID_PATH", f"{label} must not be empty")
    if any(ord(ch) < 32 or ch == "\x7f" for ch in text):
        raise CinemaPostError("INVALID_PATH", f"{label} contains control characters")
    return Path(text)


_FORBIDDEN_FILTER_CHARS = frozenset({"'", ";", "\n", "\r", "\x00", "[", "]", ","})


def _escape_ffmpeg_filter_path(path: Path) -> str:
    """驗證並跳脫 FFmpeg filtergraph 參數路徑；含單引號/分號/控制字元一律 fail-closed。"""
    posix = path.as_posix().replace("\\", "/")
    if any(ch in _FORBIDDEN_FILTER_CHARS or ord(ch) < 32 or ch == "\x7f" for ch in posix):
        raise CinemaPostError(
            "INVALID_FILTER_PATH",
            f"filter path contains forbidden metacharacters: {posix!r}",
        )
    return posix.replace(":", "\\:")


# ---------------------------------------------------------------------------
# 1. SeedVR2 本機超分階段介面
# ---------------------------------------------------------------------------

@dataclass(frozen=True)
class UpscaleModelSpec:
    """從 models_index.json 解析出的超分模型規格。"""

    slot_id: str
    family: str
    relative_path: str
    resolved_path: Path
    sha256: str
    precision: str = "unspecified"


def resolve_upscale_model(
    models_index_path: str | Path,
    *,
    slot_id: str = "upscale-seedvr2",
    family: str | None = "seedvr2",
    verify_file_exists: bool = True,
) -> UpscaleModelSpec:
    """從 models_index.json 解析本機超分模型；任何缺失一律 fail-closed 拋 CinemaPostError。"""
    index_path = _validate_path_str(models_index_path, "models_index_path")
    if not index_path.is_file():
        raise CinemaPostError("MODEL_INDEX_NOT_FOUND", f"models_index not found: {index_path}")
    try:
        data = json.loads(index_path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise CinemaPostError("MODEL_INDEX_MALFORMED", f"failed to parse models_index: {exc}") from exc

    collected = data.get("collected") if isinstance(data, dict) else None
    if type(collected) is not list:
        raise CinemaPostError("MODEL_INDEX_MALFORMED", "models_index missing 'collected' list")

    matched: dict[str, Any] | None = None
    for entry in collected:
        if type(entry) is not dict:
            continue
        caps = entry.get("capability")
        if type(caps) is not list or "upscale" not in caps:
            continue
        if entry.get("slot_id") != slot_id:
            continue
        if family is not None and entry.get("family") != family:
            continue
        matched = entry
        break

    if matched is None:
        raise CinemaPostError(
            "UPSCALE_MODEL_NOT_FOUND",
            f"no upscale model matching slot_id={slot_id!r}, family={family!r}",
        )

    rel_path = matched.get("relative_path")
    if type(rel_path) is not str or not rel_path.strip() or "\x00" in rel_path:
        raise CinemaPostError("UPSCALE_MODEL_MALFORMED", f"invalid relative_path: {rel_path!r}")

    rel_p = Path(rel_path)
    if rel_p.is_absolute() or rel_p.drive or ".." in rel_p.parts:
        raise CinemaPostError("UPSCALE_MODEL_PATH_FORBIDDEN", f"forbidden model path: {rel_path!r}")

    models_root = index_path.parent.resolve()
    candidate = models_root / rel_p
    resolved = candidate.resolve()
    try:
        resolved.relative_to(models_root)
    except ValueError as exc:
        raise CinemaPostError(
            "UPSCALE_MODEL_PATH_FORBIDDEN",
            f"resolved model path escapes models root: {rel_path!r}",
        ) from exc
    if verify_file_exists and not resolved.is_file():
        raise CinemaPostError(
            "UPSCALE_MODEL_FILE_MISSING",
            f"upscale model weights missing on disk: {resolved}",
        )

    sha = matched.get("sha256")
    if type(sha) is not str or not sha.strip():
        raise CinemaPostError("UPSCALE_MODEL_MALFORMED", "missing model sha256")

    return UpscaleModelSpec(
        slot_id=str(matched["slot_id"]),
        family=str(matched.get("family") or ""),
        relative_path=rel_path,
        resolved_path=resolved,
        sha256=sha.lower(),
        precision=str(matched.get("precision") or "unspecified"),
    )


@dataclass(frozen=True)
class UpscalePlan:
    """單支影片之超分執行計畫（480p/720p -> 1080p）。"""

    input_path: Path
    output_path: Path
    source_width: int
    source_height: int
    target_width: int = 1920
    target_height: int = 1080
    fps: int = 24
    model: UpscaleModelSpec | None = None

    def __post_init__(self) -> None:
        for name, val in (
            ("source_width", self.source_width),
            ("source_height", self.source_height),
            ("target_width", self.target_width),
            ("target_height", self.target_height),
        ):
            if type(val) is not int or val <= 0 or val % 2 != 0:
                raise CinemaPostError("INVALID_RESOLUTION", f"{name} must be a positive even int, got {val!r}")
        if self.target_height < self.source_height or self.target_width < self.source_width:
            raise CinemaPostError(
                "INVALID_UPSCALE_TARGET",
                f"target {self.target_width}x{self.target_height} smaller than source {self.source_width}x{self.source_height}",
            )
        if type(self.fps) is not int or self.fps <= 0:
            raise CinemaPostError("INVALID_FPS", f"fps must be positive int, got {self.fps!r}")
        if self.model is None:
            raise CinemaPostError("UPSCALE_MODEL_NOT_FOUND", "UpscalePlan requires a resolved UpscaleModelSpec")


class SeedVR2UpscaleStage:
    """可插拔 SeedVR2 本機影片超分階段（fail-closed：絕不靜默降級）。"""

    def __init__(
        self,
        models_index_path: str | Path,
        *,
        slot_id: str = "upscale-seedvr2",
        family: str | None = "seedvr2",
        verify_file_exists: bool = True,
        runner: Callable[[UpscalePlan], Path] | None = None,
    ) -> None:
        self.model = resolve_upscale_model(
            models_index_path,
            slot_id=slot_id,
            family=family,
            verify_file_exists=verify_file_exists,
        )
        self._runner = runner

    def build_plan(
        self,
        input_path: str | Path,
        output_path: str | Path,
        *,
        source_width: int,
        source_height: int,
        target_width: int = 1920,
        target_height: int = 1080,
        fps: int = 24,
    ) -> UpscalePlan:
        in_p = _validate_path_str(input_path, "input_path")
        out_p = _validate_path_str(output_path, "output_path")
        if not in_p.is_file():
            raise CinemaPostError("INPUT_MEDIA_MISSING", f"input video not found: {in_p}")
        return UpscalePlan(
            input_path=in_p,
            output_path=out_p,
            source_width=source_width,
            source_height=source_height,
            target_width=target_width,
            target_height=target_height,
            fps=fps,
            model=self.model,
        )

    def run(
        self,
        input_path: str | Path,
        output_path: str | Path,
        *,
        source_width: int,
        source_height: int,
        target_width: int = 1920,
        target_height: int = 1080,
        fps: int = 24,
    ) -> Path:
        plan = self.build_plan(
            input_path,
            output_path,
            source_width=source_width,
            source_height=source_height,
            target_width=target_width,
            target_height=target_height,
            fps=fps,
        )
        if self._runner is None:
            raise CinemaPostError(
                "UPSCALER_RUNNER_UNCONFIGURED",
                "SeedVR2 runner is not configured; refusing to silently downgrade",
            )
        try:
            produced = Path(self._runner(plan))
        except CinemaPostError:
            raise
        except Exception as exc:
            raise CinemaPostError("UPSCALER_EXECUTION_FAILED", f"SeedVR2 runner failed: {exc}") from exc

        if not produced.is_file() or produced.stat().st_size <= 0:
            raise CinemaPostError(
                "UPSCALER_EXECUTION_FAILED",
                f"upscaled output missing or empty: {produced}",
            )
        return produced


# ---------------------------------------------------------------------------
# 2. 電影調色、微膠片顆粒 Preset 與成片交付規格
# ---------------------------------------------------------------------------

@dataclass(frozen=True)
class ColorGradePreset:
    """電影級調色與膠片顆粒濾鏡 Preset。"""

    name: str
    description: str
    vf_chain: tuple[str, ...]


COLOR_PRESETS: dict[str, ColorGradePreset] = {
    "realistic_cinema": ColorGradePreset(
        name="realistic_cinema",
        description="寫實電影基準：統一色溫、電影微對比、柔和暗角與細緻膠片顆粒",
        vf_chain=(
            "colorbalance=rs=-0.02:gs=0.00:bs=0.03:rm=0.01:gm=0.00:bm=-0.01:rh=0.02:gh=0.01:bh=-0.02",
            "eq=contrast=1.06:saturation=0.95:gamma=0.98",
            "vignette=PI/6",
            "noise=alls=5:allf=t+u",
        ),
    ),
    "rain_night_noir": ColorGradePreset(
        name="rain_night_noir",
        description="都市雨夜懸疑：冷藍暗部與暖琥珀高光對比＋膠片微顆粒",
        vf_chain=(
            "colorbalance=rs=-0.04:gs=-0.01:bs=0.06:rm=0.00:gm=0.00:bm=0.02:rh=0.04:gh=0.02:bh=-0.03",
            "eq=contrast=1.10:saturation=0.92:gamma=0.96",
            "vignette=PI/5",
            "noise=alls=6:allf=t+u",
        ),
    ),
    "warm_drama": ColorGradePreset(
        name="warm_drama",
        description="溫潤劇情片：自然暖色溫與柔和高光＋輕度膠片顆粒",
        vf_chain=(
            "colorbalance=rs=0.02:gs=0.01:bs=-0.02:rm=0.02:gm=0.01:bm=-0.02:rh=0.03:gh=0.01:bh=-0.02",
            "eq=contrast=1.04:saturation=1.02:gamma=1.00",
            "noise=alls=4:allf=t+u",
        ),
    ),
    "neutral_clean": ColorGradePreset(
        name="neutral_clean",
        description="無顆粒標準還原（供基準比對）",
        vf_chain=(),
    ),
}

MIN_DELIVERY_BITRATE_KBPS = 8000


@dataclass(frozen=True)
class DeliverySpec:
    """短劇成片目標交付規格（強制 >= 1080p、>= 8Mbps、24fps）。"""

    width: int = 1920
    height: int = 1080
    fps: int = 24
    video_bitrate_kbps: int = 8500
    audio_bitrate_kbps: int = 192
    video_codec: str = "libx264"
    pix_fmt: str = "yuv420p"

    def __post_init__(self) -> None:
        if type(self.width) is not int or type(self.height) is not int:
            raise CinemaPostError("OUTPUT_SPEC_VIOLATION", "width/height must be int")
        if self.width < 1920 or self.height < 1080 or self.width % 2 != 0 or self.height % 2 != 0:
            raise CinemaPostError("OUTPUT_SPEC_VIOLATION", f"delivery resolution must be >=1920x1080 even, got {self.width}x{self.height}")
        if type(self.fps) is not int or self.fps != 24:
            raise CinemaPostError("OUTPUT_SPEC_VIOLATION", f"cinema delivery fps must be 24, got {self.fps!r}")
        if type(self.video_bitrate_kbps) is not int or self.video_bitrate_kbps < MIN_DELIVERY_BITRATE_KBPS:
            raise CinemaPostError(
                "OUTPUT_SPEC_VIOLATION",
                f"video_bitrate_kbps must be >= {MIN_DELIVERY_BITRATE_KBPS}, got {self.video_bitrate_kbps!r}",
            )
        if type(self.audio_bitrate_kbps) is not int or self.audio_bitrate_kbps < 128:
            raise CinemaPostError("OUTPUT_SPEC_VIOLATION", f"audio_bitrate_kbps must be >= 128, got {self.audio_bitrate_kbps!r}")


# ---------------------------------------------------------------------------
# 3. ASS 影視級字幕生成器
# ---------------------------------------------------------------------------

_ALLOWED_BOX_MODES = frozenset({"shadow", "translucent_box"})


@dataclass(frozen=True)
class SubtitleCue:
    """單條影視字幕時間碼與內容。"""

    start_ms: int
    end_ms: int
    text: str
    speaker: str = ""

    def __post_init__(self) -> None:
        if type(self.start_ms) is not int or type(self.end_ms) is not int:
            raise CinemaPostError("INVALID_SUBTITLE_CUE", "start_ms and end_ms must be int")
        if self.start_ms < 0 or self.end_ms <= self.start_ms:
            raise CinemaPostError(
                "INVALID_SUBTITLE_CUE",
                f"invalid cue timing: start_ms={self.start_ms}, end_ms={self.end_ms}",
            )
        if type(self.text) is not str or not self.text.strip():
            raise CinemaPostError("INVALID_SUBTITLE_CUE", "subtitle text must be non-empty string")
        if "\x00" in self.text or "\x00" in self.speaker:
            raise CinemaPostError("INVALID_SUBTITLE_CUE", "subtitle contains NUL byte")


@dataclass(frozen=True)
class AssStyleConfig:
    """影視級 ASS 字幕排版樣式（1920x1080 基準）。"""

    font_name: str = "Noto Sans CJK TC"
    font_size: int = 44
    box_mode: str = "shadow"  # "shadow" | "translucent_box"
    primary_colour: str = "&H00FFFFFF"
    outline_colour: str = "&H00101010"
    back_colour: str = "&H80000000"  # 50% 透明黑底
    outline: float = 2.0
    shadow: float = 1.6
    margin_v: int = 56
    play_res_x: int = 1920
    play_res_y: int = 1080

    def __post_init__(self) -> None:
        if type(self.font_name) is not str or not self.font_name.strip():
            raise CinemaPostError("INVALID_ASS_STYLE", "font_name must be non-empty string")
        if any(ch in self.font_name for ch in (",", "\n", "\r", "\x00")):
            raise CinemaPostError("INVALID_ASS_STYLE", "font_name contains forbidden ASS separator")
        if type(self.box_mode) is not str or self.box_mode not in _ALLOWED_BOX_MODES:
            raise CinemaPostError("INVALID_ASS_STYLE", f"box_mode must be one of {sorted(_ALLOWED_BOX_MODES)}")
        if type(self.font_size) is not int or self.font_size < 16 or self.font_size > 120:
            raise CinemaPostError("INVALID_ASS_STYLE", f"font_size out of range: {self.font_size!r}")


def _format_ass_time(ms: int) -> str:
    cs = int(round(ms / 10.0))
    hours, rem = divmod(cs, 360000)
    minutes, rem = divmod(rem, 6000)
    seconds, centis = divmod(rem, 100)
    return f"{hours}:{minutes:02d}:{seconds:02d}.{centis:02d}"


def escape_ass_text(text: str) -> str:
    """跳脫 ASS 特殊字元（防止 override tag `{...}` 與反斜線指令注入），並將換行轉為 `\\N`。"""
    normalized = text.replace("\r\n", "\n").replace("\r", "\n")
    # 先跳脫反斜線與花括號（用全形/安全替換防止誤觸 \N/\h/{...} 控制語法）
    safe = (
        normalized.replace("\\", "＼")
        .replace("{", "｛")
        .replace("}", "｝")
    )
    return safe.replace("\n", r"\N")


def render_ass_subtitles(
    cues: Sequence[SubtitleCue],
    *,
    style: AssStyleConfig | None = None,
    title: str = "FILMPRINT Cinema Subtitles",
) -> str:
    """產生完整 UTF-8 ASS 影視字幕文字；空字幕列表 fail-closed。"""
    if not cues:
        raise CinemaPostError("SUBTITLE_EMPTY", "cues must contain at least one SubtitleCue")
    st = style or AssStyleConfig()
    border_style = 3 if st.box_mode == "translucent_box" else 1
    shadow_val = 0.0 if st.box_mode == "translucent_box" else st.shadow
    outline_val = max(st.outline, 6.0) if st.box_mode == "translucent_box" else st.outline
    safe_title = title.replace("\r", " ").replace("\n", " ").strip() or "FILMPRINT Cinema Subtitles"

    lines = [
        "[Script Info]",
        f"Title: {safe_title}",
        "ScriptType: v4.00+",
        "WrapStyle: 0",
        "ScaledBorderAndShadow: yes",
        f"PlayResX: {st.play_res_x}",
        f"PlayResY: {st.play_res_y}",
        "",
        "[V4+ Styles]",
        "Format: Name, Fontname, Fontsize, PrimaryColour, SecondaryColour, OutlineColour, BackColour, "
        "Bold, Italic, Underline, StrikeOut, ScaleX, ScaleY, Spacing, Angle, BorderStyle, Outline, "
        "Shadow, Alignment, MarginL, MarginR, MarginV, Encoding",
        f"Style: Default,{st.font_name},{st.font_size},{st.primary_colour},&H000000FF,"
        f"{st.outline_colour},{st.back_colour},0,0,0,0,100,100,0.5,0,{border_style},"
        f"{outline_val:.1f},{shadow_val:.1f},2,64,64,{st.margin_v},1",
        "",
        "[Events]",
        "Format: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text",
    ]
    for cue in cues:
        if not isinstance(cue, SubtitleCue):
            raise CinemaPostError("INVALID_SUBTITLE_CUE", "every cue must be a SubtitleCue")
        start_s = _format_ass_time(cue.start_ms)
        end_s = _format_ass_time(cue.end_ms)
        actor = cue.speaker.replace(",", " ").replace("\n", " ").strip()
        body = escape_ass_text(cue.text.strip())
        lines.append(f"Dialogue: 0,{start_s},{end_s},Default,{actor},0,0,0,,{body}")
    return "\n".join(lines) + "\n"


def write_ass_subtitles(
    cues: Sequence[SubtitleCue],
    output_path: str | Path,
    *,
    style: AssStyleConfig | None = None,
    title: str = "FILMPRINT Cinema Subtitles",
) -> Path:
    out_p = _validate_path_str(output_path, "ass_output_path")
    if out_p.suffix.lower() != ".ass":
        raise CinemaPostError("INVALID_ASS_PATH", f"subtitle output must end with .ass, got {out_p.suffix!r}")
    content = render_ass_subtitles(cues, style=style, title=title)
    out_p.parent.mkdir(parents=True, exist_ok=True)
    out_p.write_text(content, encoding="utf-8", newline="\n")
    return out_p


# ---------------------------------------------------------------------------
# 4. 電影後期 FFmpeg argv 編譯與端到端管線編排
# ---------------------------------------------------------------------------

def build_cinema_post_argv(
    input_video: str | Path,
    output_video: str | Path,
    *,
    preset_name: str = "realistic_cinema",
    delivery: DeliverySpec | None = None,
    lut_cube_path: str | Path | None = None,
    ass_subtitle_path: str | Path | None = None,
    ffmpeg_bin: str = "ffmpeg",
    audio_copy: bool = False,
) -> list[str]:
    """確定性編譯後期調色／顆粒／LUT／ASS 字幕與 1080p >=8Mbps 24fps 成片 FFmpeg argv。

    縮放採「等比放大填滿＋置中裁切」（``force_original_aspect_ratio=increase`` + ``crop``），
    例如 SeedVR2 的 1872 寬輸出放大到 1920 後裁成 1920x1080，**0 像素黑邊**（不再 ``pad``）。
    ``audio_copy=True`` 時以 ``-c:a copy`` 無損保留原音軌（不重新編碼、不改採樣率）。
    """
    if type(audio_copy) is not bool:
        raise CinemaPostError("OUTPUT_SPEC_VIOLATION", "audio_copy must be a bool")
    in_p = _validate_path_str(input_video, "input_video")
    out_p = _validate_path_str(output_video, "output_video")
    if not in_p.is_file():
        raise CinemaPostError("INPUT_MEDIA_MISSING", f"input video not found: {in_p}")
    if out_p.suffix.lower() != ".mp4":
        raise CinemaPostError("INVALID_OUTPUT_PATH", f"output_video must end with .mp4, got {out_p.suffix!r}")

    if type(preset_name) is not str or preset_name not in COLOR_PRESETS:
        raise CinemaPostError("UNKNOWN_COLOR_PRESET", f"unknown preset: {preset_name!r}")
    preset = COLOR_PRESETS[preset_name]
    spec = delivery or DeliverySpec()

    vf_filters: list[str] = [
        f"scale={spec.width}:{spec.height}:flags=lanczos:force_original_aspect_ratio=increase",
        f"crop={spec.width}:{spec.height}",
    ]
    if lut_cube_path is not None:
        lut_p = _validate_path_str(lut_cube_path, "lut_cube_path")
        if lut_p.suffix.lower() != ".cube" or not lut_p.is_file():
            raise CinemaPostError("LUT_FILE_INVALID", f"LUT .cube file missing or invalid: {lut_p}")
        vf_filters.append(f"lut3d=file='{_escape_ffmpeg_filter_path(lut_p)}'")

    vf_filters.extend(preset.vf_chain)

    if ass_subtitle_path is not None:
        ass_p = _validate_path_str(ass_subtitle_path, "ass_subtitle_path")
        if ass_p.suffix.lower() != ".ass" or not ass_p.is_file():
            raise CinemaPostError("ASS_FILE_INVALID", f"ASS file missing or invalid: {ass_p}")
        vf_filters.append(f"ass=filename='{_escape_ffmpeg_filter_path(ass_p)}'")

    vf_filters.append(f"format={spec.pix_fmt}")

    maxrate = int(math.ceil(spec.video_bitrate_kbps * 1.25))
    bufsize = spec.video_bitrate_kbps * 2

    return [
        ffmpeg_bin,
        "-y",
        "-i",
        str(in_p),
        "-vf",
        ",".join(vf_filters),
        "-r",
        str(spec.fps),
        "-c:v",
        spec.video_codec,
        "-b:v",
        f"{spec.video_bitrate_kbps}k",
        "-maxrate",
        f"{maxrate}k",
        "-bufsize",
        f"{bufsize}k",
        "-pix_fmt",
        spec.pix_fmt,
        *(["-c:a", "copy"] if audio_copy else
          ["-c:a", "aac", "-b:a", f"{spec.audio_bitrate_kbps}k", "-ar", "48000"]),
        "-movflags",
        "+faststart",
        str(out_p),
    ]


@dataclass(frozen=True)
class CinemaPostResult:
    """後期電影包裝管線執行結果。"""

    output_path: Path
    upscaled_path: Path
    upscale_model_slot: str
    preset_name: str
    ass_path: Path | None
    ffmpeg_argv: tuple[str, ...]
    delivery_spec: DeliverySpec


class CinemaPostPipeline:
    """整合 SeedVR2 超分 → ASS 字幕生成 → 電影調色/顆粒與 1080p 成片輸出。"""

    def __init__(
        self,
        upscale_stage: SeedVR2UpscaleStage,
        *,
        ffmpeg_runner: Callable[[list[str]], None] | None = None,
    ) -> None:
        self.upscale_stage = upscale_stage
        self._ffmpeg_runner = ffmpeg_runner

    def run(
        self,
        input_video: str | Path,
        output_video: str | Path,
        *,
        source_width: int,
        source_height: int,
        work_dir: str | Path,
        preset_name: str = "realistic_cinema",
        delivery: DeliverySpec | None = None,
        lut_cube_path: str | Path | None = None,
        cues: Sequence[SubtitleCue] | None = None,
        ass_style: AssStyleConfig | None = None,
    ) -> CinemaPostResult:
        spec = delivery or DeliverySpec()
        wdir = _validate_path_str(work_dir, "work_dir")
        wdir.mkdir(parents=True, exist_ok=True)
        upscaled_target = wdir / "stage1_seedvr2_1080p.mp4"

        upscaled_path = self.upscale_stage.run(
            input_video,
            upscaled_target,
            source_width=source_width,
            source_height=source_height,
            target_width=spec.width,
            target_height=spec.height,
            fps=spec.fps,
        )

        ass_path: Path | None = None
        if cues is not None:
            ass_path = write_ass_subtitles(cues, wdir / "cinema_subtitles.ass", style=ass_style)

        argv = build_cinema_post_argv(
            upscaled_path,
            output_video,
            preset_name=preset_name,
            delivery=spec,
            lut_cube_path=lut_cube_path,
            ass_subtitle_path=ass_path,
        )
        if self._ffmpeg_runner is None:
            raise CinemaPostError("FFMPEG_RUNNER_UNCONFIGURED", "ffmpeg_runner is not configured")
        try:
            self._ffmpeg_runner(argv)
        except CinemaPostError:
            raise
        except Exception as exc:
            raise CinemaPostError("FFMPEG_EXECUTION_FAILED", f"ffmpeg runner failed: {exc}") from exc

        out_p = Path(output_video)
        if not out_p.is_file() or out_p.stat().st_size <= 0:
            raise CinemaPostError("FFMPEG_EXECUTION_FAILED", f"final delivery missing or empty: {out_p}")

        return CinemaPostResult(
            output_path=out_p,
            upscaled_path=upscaled_path,
            upscale_model_slot=self.upscale_stage.model.slot_id,
            preset_name=preset_name,
            ass_path=ass_path,
            ffmpeg_argv=tuple(argv),
            delivery_spec=spec,
        )
