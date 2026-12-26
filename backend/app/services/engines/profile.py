"""模型設定檔（Profile）：使用者為某份 Manifest 填入的實際路徑與選項。

同一份 Manifest 可以有多個 Profile（例如 H3 Q4_K_M 與 H3 Turbo Q6_K），
每個 Profile 有 revision 版本號；未知欄位以 extra=allow 保留，升級時不遺失。
"""
from __future__ import annotations

import re
from typing import Any

from pydantic import BaseModel, ConfigDict, Field, field_validator

from app.services.engine_channels import LOCAL_COMFYUI_IMAGE_CHANNEL_ID, LOCAL_COMFYUI_VIDEO_CHANNEL_ID

from .manifest import EngineManifest

# 非 ComfyUI Runtime 沿用既有槽位；ComfyUI 依能力使用獨立槽位。
# 每種能力對應一個固定的引擎槽位（沿用既有渠道 ID、GPU Lease 引擎名與 Controller 設定鍵）
ENGINE_SLOTS: dict[str, str] = {"video": "local-video", "image": "localai-image", "text": "localai-text"}
_EXTRA_ARG = re.compile(r"^[A-Za-z0-9_.,=:+\-]{1,120}$")
_PROFILE_ID = r"^[a-z0-9][a-z0-9_-]{0,63}$"


class ProfileRuntimeSettings(BaseModel):
    """Runtime 啟動設定：執行檔、工作目錄、僅限本機的監聽位址與連接埠。"""

    model_config = ConfigDict(extra="allow")

    executable: str = Field(default="", max_length=1024)
    working_dir: str = Field(default="", max_length=1024)
    host: str = Field(default="127.0.0.1", max_length=64)
    port: int | None = Field(default=None, ge=1024, le=65535)
    log_file: str = Field(default="", max_length=1024)
    extra_args: list[str] = Field(default_factory=list, max_length=32)
    startup_timeout_sec: float | None = Field(default=None, ge=5, le=3600)

    @field_validator("host")
    @classmethod
    def _loopback_only(cls, value: str) -> str:
        host = (value or "127.0.0.1").strip().casefold()
        if host not in {"127.0.0.1", "localhost", "::1"}:
            raise ValueError("本機 Runtime 只允許監聽 127.0.0.1／localhost")
        return host

    @field_validator("extra_args")
    @classmethod
    def _safe_args(cls, value: list[str]) -> list[str]:
        for token in value:
            if not _EXTRA_ARG.fullmatch(str(token)):
                raise ValueError(f"額外參數 {token!r} 含不允許的字元（不可含空白或路徑）")
        return [str(token) for token in value]


class EngineProfile(BaseModel):
    """一個可儲存、可切換的本機模型設定。"""

    model_config = ConfigDict(extra="allow")

    id: str = Field(pattern=_PROFILE_ID)
    name: str = Field(min_length=1, max_length=120)
    manifest_id: str = Field(min_length=1, max_length=80)
    manifest_version: str = Field(min_length=1, max_length=40)
    component_paths: dict[str, str] = Field(default_factory=dict)
    options: dict[str, Any] = Field(default_factory=dict)
    runtime: ProfileRuntimeSettings = Field(default_factory=ProfileRuntimeSettings)
    enabled: bool = True
    revision: int = Field(default=1, ge=1)

    @field_validator("component_paths")
    @classmethod
    def _paths(cls, value: dict[str, str]) -> dict[str, str]:
        result: dict[str, str] = {}
        for key, raw in value.items():
            text = str(raw or "").strip().strip('"')
            if len(text) > 1024 or any(ord(ch) < 32 for ch in text):
                raise ValueError(f"元件 {key} 的路徑格式無效")
            result[str(key)] = text
        return result

    @property
    def manifest_key(self) -> str:
        return f"{self.manifest_id}@{self.manifest_version}"


def engine_slot_for(manifest: EngineManifest) -> str:
    """Manifest Runtime／能力 → GPU Lease 與 Controller 共用的引擎槽位。"""
    if manifest.runtime.kind == "comfyui":
        return LOCAL_COMFYUI_VIDEO_CHANNEL_ID if manifest.capability == "video" else LOCAL_COMFYUI_IMAGE_CHANNEL_ID
    return ENGINE_SLOTS[manifest.capability]


def resolved_options(manifest: EngineManifest, profile: EngineProfile) -> dict[str, Any]:
    """依 Manifest 的 Configuration Schema 補預設值並驗證型別；未在 Schema 的鍵保留原值但不送進 Runtime。"""
    result: dict[str, Any] = {}
    for option in manifest.options:
        result[option.id] = option.coerce(profile.options.get(option.id, option.default))
    return result


def required_component_issues(manifest: EngineManifest, profile: EngineProfile) -> list[dict[str, str]]:
    """純資料檢查：必要元件是否都填了路徑（不碰檔案系統）。"""
    issues: list[dict[str, str]] = []
    for component in manifest.components:
        if component.required and not profile.component_paths.get(component.id, "").strip():
            issues.append({"component": component.id, "code": "REQUIRED_COMPONENT_MISSING",
                           "message": f"必要元件「{component.label}」尚未設定路徑"})
    unknown = sorted(set(profile.component_paths) - {item.id for item in manifest.components})
    for key in unknown:
        if profile.component_paths.get(key):
            issues.append({"component": key, "code": "UNKNOWN_COMPONENT",
                           "message": f"元件 {key} 不屬於此 Manifest，啟動時會忽略（設定仍保留）"})
    return issues
