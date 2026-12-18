"""版本化 Model Manifest：以資料描述一個本機模型需要哪些元件、選項與 Runtime。

Manifest 只是資料（JSON），不能匯入或執行任何程式碼；它透過 `adapter_id` 指向
已審核、寫在應用程式內的 Engine Adapter，透過 `runtime.kind` 指向 Runtime Driver。
因此新增 H4／H5 時，若 Runtime 與協定相容，只需新增一份 Manifest。

不同模型的元件欄位完全由 Manifest 決定，通用設定中不寫死 H3 的
Diffusion／LLM／VAE 欄位。
"""
from __future__ import annotations

import json
import os
import re
from pathlib import Path
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, ValidationError, field_validator, model_validator

MANIFEST_SCHEMA_VERSION = 1
BUILTIN_MANIFEST_DIR = Path(__file__).resolve().parent / "manifests"
MAX_MANIFEST_BYTES = 256 * 1024

ManifestCapability = Literal["video", "image", "text"]
ComponentKind = Literal["file", "dir"]
ComponentFormat = Literal["gguf", "safetensors", "ckpt", "pt", "bin", "onnx", "any"]
OptionType = Literal["bool", "int", "float", "string", "enum"]

_ID_PATTERN = r"^[a-z0-9][a-z0-9._-]{0,79}$"
_FLAG_PATTERN = r"^(--?[a-zA-Z0-9][a-zA-Z0-9_-]*)?$"


class ManifestComponent(BaseModel):
    """一個模型元件（檔案或資料夾）；`binding` 交給 Runtime Driver 解讀（如 sd.cpp 的 CLI 旗標）。"""

    model_config = ConfigDict(extra="allow")

    id: str = Field(pattern=r"^[a-z0-9][a-z0-9_]{0,39}$")
    label: str = Field(min_length=1, max_length=80)
    role: str = Field(min_length=1, max_length=40, description="元件角色，例如 diffusion_model、text_encoder、video_vae")
    kind: ComponentKind = "file"
    required: bool = True
    extensions: list[str] = Field(default_factory=list, max_length=8)
    formats: list[ComponentFormat] = Field(default_factory=list, max_length=4)
    binding: str = Field(default="", max_length=64, pattern=_FLAG_PATTERN)
    description: str = Field(default="", max_length=400)

    @field_validator("extensions")
    @classmethod
    def _normalize_extensions(cls, value: list[str]) -> list[str]:
        result = []
        for item in value:
            ext = str(item or "").strip().casefold()
            if not ext.startswith(".") or len(ext) > 16 or any(ch in ext for ch in "/\\:"):
                raise ValueError(f"副檔名格式無效：{item!r}")
            result.append(ext)
        return result


class ManifestOption(BaseModel):
    """可調整的 Runtime 選項（Configuration Schema 的一個欄位）。"""

    model_config = ConfigDict(extra="allow")

    id: str = Field(pattern=r"^[a-z0-9][a-z0-9_]{0,39}$")
    label: str = Field(min_length=1, max_length=80)
    type: OptionType
    default: Any = None
    choices: list[str] = Field(default_factory=list, max_length=32)
    min: float | None = None
    max: float | None = None
    binding: str = Field(default="", max_length=64, pattern=_FLAG_PATTERN)
    description: str = Field(default="", max_length=400)

    @model_validator(mode="after")
    def _check(self) -> "ManifestOption":
        if self.type == "enum" and not self.choices:
            raise ValueError(f"選項 {self.id} 為 enum 但沒有 choices")
        return self

    def coerce(self, value: Any) -> Any:
        """把使用者輸入轉成選項型別；不合法時拋出 ValueError。"""
        if value is None:
            return self.default
        if self.type == "bool":
            if isinstance(value, bool):
                return value
            raise ValueError(f"選項 {self.label} 必須是布林值")
        if self.type in {"int", "float"}:
            if isinstance(value, bool):
                raise ValueError(f"選項 {self.label} 必須是數字")
            number = int(value) if self.type == "int" else float(value)
            if self.min is not None and number < self.min:
                raise ValueError(f"選項 {self.label} 不可小於 {self.min}")
            if self.max is not None and number > self.max:
                raise ValueError(f"選項 {self.label} 不可大於 {self.max}")
            return number
        text = str(value).strip()
        if len(text) > 200 or any(ord(ch) < 32 for ch in text):
            raise ValueError(f"選項 {self.label} 內容無效")
        if self.type == "enum" and text not in self.choices:
            raise ValueError(f"選項 {self.label} 只能是：{'、'.join(self.choices)}")
        return text


class ManifestRuntime(BaseModel):
    """Runtime 需求：種類、對外提供的模型 ID、健康檢查與預設連接埠。"""

    model_config = ConfigDict(extra="allow")

    kind: str = Field(pattern=_ID_PATTERN, description="Runtime Driver 種類，例如 sdcpp-server、openai-compatible-server、comfyui")
    served_model_id: str = Field(default="", max_length=128, description="Runtime /v1/models 回報的模型 ID")
    min_version: str = Field(default="", max_length=80)
    health_path: str = Field(default="/v1/models", max_length=128)
    default_port: int = Field(default=8090, ge=1024, le=65535)
    startup_timeout_sec: float = Field(default=600.0, ge=5, le=3600)
    shutdown_timeout_sec: float = Field(default=30.0, ge=1, le=600)
    executable_hint: str = Field(default="", max_length=120)
    allowed_executables: list[str] = Field(default_factory=list, max_length=16)
    # Profile 的 extra_args 只能使用這裡宣告的旗標（例如 "--threads"）；未宣告時一律拒絕額外旗標
    allowed_extra_args: list[str] = Field(default_factory=list, max_length=32)
    command_template: list[str] = Field(default_factory=list, max_length=64)

    @field_validator("allowed_executables")
    @classmethod
    def _validate_allowed_executables(cls, value: list[str]) -> list[str]:
        cleaned: list[str] = []
        for item in value:
            name = str(item or "").strip()
            if (
                not name
                or len(name) > 120
                or any(ch in name for ch in "/\\:")
                or name in {".", ".."}
                or any(ord(ch) < 32 or ord(ch) == 127 for ch in name)
            ):
                raise ValueError(f"runtime.allowed_executables 包含無效檔名：{item!r}")
            cleaned.append(name)
        return cleaned

    @field_validator("allowed_extra_args")
    @classmethod
    def _validate_allowed_extra_args(cls, value: list[str]) -> list[str]:
        cleaned: list[str] = []
        for item in value:
            flag = str(item or "").strip()
            if not re.fullmatch(r"-{1,2}[A-Za-z0-9][A-Za-z0-9_-]{0,63}", flag):
                raise ValueError(f"runtime.allowed_extra_args 只能是旗標名稱（例如 --threads）：{item!r}")
            cleaned.append(flag)
        return cleaned

    @field_validator("command_template")
    @classmethod
    def _validate_command_template(cls, value: list[str]) -> list[str]:
        cleaned: list[str] = []
        for token in value:
            text = str(token)
            if len(text) > 256 or any(ord(ch) < 32 for ch in text):
                raise ValueError("runtime.command_template 含無效字元")
            cleaned.append(text)
        return cleaned


class ManifestHardware(BaseModel):
    model_config = ConfigDict(extra="allow")

    accelerator: str = Field(default="cuda", max_length=32)
    min_vram_gb: float = Field(default=0, ge=0, le=1024)
    recommended_vram_gb: float = Field(default=0, ge=0, le=1024)
    notes: str = Field(default="", max_length=400)


class EngineManifest(BaseModel):
    """一個模型版本的完整描述。未知欄位保留（extra=allow），升級時不遺失。"""

    model_config = ConfigDict(extra="allow")

    schema_version: Literal[1] = MANIFEST_SCHEMA_VERSION
    manifest_id: str = Field(pattern=_ID_PATTERN)
    manifest_version: str = Field(min_length=1, max_length=40)
    engine_id: str = Field(pattern=_ID_PATTERN, description="引擎家族，例如 minimax-h3")
    engine_version: str = Field(min_length=1, max_length=40, description="引擎版本，例如 h3、h4")
    model_id: str = Field(pattern=_ID_PATTERN)
    model_name: str = Field(min_length=1, max_length=120)
    architecture: str = Field(min_length=1, max_length=120)
    model_format: str = Field(min_length=1, max_length=40)
    capability: ManifestCapability
    adapter_id: str = Field(pattern=_ID_PATTERN)
    api_protocol: str = Field(pattern=_ID_PATTERN)
    runtime: ManifestRuntime
    components: list[ManifestComponent] = Field(min_length=1, max_length=32)
    options: list[ManifestOption] = Field(default_factory=list, max_length=64)
    hardware: ManifestHardware = Field(default_factory=ManifestHardware)
    quantization: str = Field(default="", max_length=40)
    supported_capabilities: list[str] = Field(default_factory=list, max_length=32)
    input_formats: list[str] = Field(default_factory=list, max_length=32)
    output_formats: list[str] = Field(default_factory=list, max_length=32)
    generation_defaults: dict[str, Any] = Field(default_factory=dict)
    description: str = Field(default="", max_length=1000)
    test_only: bool = False

    @model_validator(mode="after")
    def _unique_ids(self) -> "EngineManifest":
        component_ids = [item.id for item in self.components]
        if len(component_ids) != len(set(component_ids)):
            raise ValueError("components 的 id 不得重複")
        option_ids = [item.id for item in self.options]
        if len(option_ids) != len(set(option_ids)):
            raise ValueError("options 的 id 不得重複")
        if set(component_ids) & set(option_ids):
            raise ValueError("components 與 options 的 id 不得重複")
        return self

    @property
    def key(self) -> str:
        """Manifest 唯一鍵：manifest_id@manifest_version。"""
        return f"{self.manifest_id}@{self.manifest_version}"

    def component(self, component_id: str) -> ManifestComponent | None:
        return next((item for item in self.components if item.id == component_id), None)

    def option(self, option_id: str) -> ManifestOption | None:
        return next((item for item in self.options if item.id == option_id), None)

    def public_dict(self) -> dict[str, Any]:
        """給管理端的完整描述（不含任何本機路徑）。"""
        return self.model_dump(mode="json")


class ManifestLoadIssue(BaseModel):
    source: str
    error: str


def parse_manifest(data: Any, *, source: str = "<memory>") -> EngineManifest:
    """驗證 Manifest；錯誤訊息只包含欄位資訊，不回傳原始內容。"""
    if not isinstance(data, dict):
        raise ValueError(f"{source}: Manifest 必須是 JSON 物件")
    try:
        return EngineManifest.model_validate(data)
    except ValidationError as exc:
        first = exc.errors()[0] if exc.errors() else {"loc": (), "msg": str(exc)}
        loc = ".".join(str(part) for part in first.get("loc", ()))
        raise ValueError(f"{source}: Manifest 欄位 {loc or '(root)'} 無效：{first.get('msg')}") from None


def _manifest_files(directory: Path) -> list[Path]:
    if not directory.is_dir():
        return []
    return sorted(path for path in directory.glob("*.json") if path.is_file())


def extra_manifest_dirs() -> list[Path]:
    """額外的使用者 Manifest 目錄（環境變數 FILMPRINT_ENGINE_MANIFEST_DIRS，以 ; 分隔的絕對路徑）。"""
    raw = os.environ.get("FILMPRINT_ENGINE_MANIFEST_DIRS", "")
    result: list[Path] = []
    for part in raw.split(";"):
        text = part.strip()
        if text and Path(text).is_absolute():
            result.append(Path(text))
    return result


def load_manifests(directories: list[Path] | None = None) -> tuple[list[EngineManifest], list[ManifestLoadIssue]]:
    """讀取內建與額外目錄的 Manifest；同一個 key 以先載入者為準，衝突列為問題。"""
    dirs = [BUILTIN_MANIFEST_DIR, *(directories if directories is not None else extra_manifest_dirs())]
    manifests: dict[str, EngineManifest] = {}
    issues: list[ManifestLoadIssue] = []
    for directory in dirs:
        for path in _manifest_files(directory):
            source = path.name
            try:
                if path.stat().st_size > MAX_MANIFEST_BYTES:
                    raise ValueError(f"{source}: Manifest 超過 {MAX_MANIFEST_BYTES} bytes")
                manifest = parse_manifest(json.loads(path.read_text(encoding="utf-8")), source=source)
            except (OSError, ValueError) as exc:
                issues.append(ManifestLoadIssue(source=source, error=str(exc)[:400]))
                continue
            if manifest.key in manifests:
                issues.append(ManifestLoadIssue(source=source, error=f"Manifest {manifest.key} 重複，已忽略"))
                continue
            manifests[manifest.key] = manifest
    return list(manifests.values()), issues
