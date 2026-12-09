"""Runtime Abstraction：把 Manifest + Profile 轉成 Controller 可執行的啟動規格。

不同推論框架（sd.cpp、OpenAI 相容伺服器、ComfyUI、SGLang、vLLM…）各自一個 Driver，
上層 Engine Adapter 與任務系統只依賴這個介面。尚未實作的 Runtime 會被 Registry 標示為
RUNTIME_DRIVER_REQUIRED，不會假裝可以啟動。

啟動規格只由這裡（受信任程式碼）產生：Controller 收到的是 Manifest 與 Profile，
自行呼叫 Driver 組出 argv，不接受任意命令列。
"""
from __future__ import annotations

from abc import ABC, abstractmethod
from pathlib import Path
from typing import Any

from .manifest import EngineManifest
from .profile import EngineProfile, resolved_options


class RuntimeConfigError(ValueError):
    """Profile 無法組成有效的啟動規格。"""


class RuntimeDriver(ABC):
    """一種推論 Runtime 的啟動與連線方式。"""

    kind: str = ""
    label: str = ""
    provider_protocol: str = ""  # 對應 provider_adapters 的 protocol/api_format
    allowed_executable_names: tuple[str, ...] = ()

    def trusted_executable_names(self, manifest: EngineManifest) -> tuple[str, ...]:
        """回傳受信任的執行檔檔名白名單：優先採用受信任 Manifest 宣告，否則採用 Driver 預設白名單。"""
        declared = tuple(getattr(manifest.runtime, "allowed_executables", None) or ())
        return declared if declared else self.allowed_executable_names

    def trusted_extra_flags(self, manifest: EngineManifest) -> frozenset[str]:
        """受信任 Manifest 宣告可由 Profile 附加的額外旗標；未宣告即不允許任何額外旗標（fail closed）。"""
        return frozenset(str(flag) for flag in (getattr(manifest.runtime, "allowed_extra_args", None) or ()))

    def port(self, manifest: EngineManifest, profile: EngineProfile) -> int:
        return int(profile.runtime.port or manifest.runtime.default_port)

    def origin(self, manifest: EngineManifest, profile: EngineProfile) -> str:
        host = profile.runtime.host or "127.0.0.1"
        host = "127.0.0.1" if host == "localhost" else host
        if ":" in host:
            host = f"[{host}]"
        return f"http://{host}:{self.port(manifest, profile)}"

    def health_url(self, manifest: EngineManifest, profile: EngineProfile) -> str:
        path = manifest.runtime.health_path or "/"
        return self.origin(manifest, profile) + (path if path.startswith("/") else f"/{path}")

    def provider_base_url(self, manifest: EngineManifest, profile: EngineProfile) -> str:
        """寫入 FILMPRINT 渠道的 Base URL（Provider Adapter 由此連線）。"""
        return self.origin(manifest, profile) + "/v1"

    def served_model_id(self, manifest: EngineManifest) -> str:
        return manifest.runtime.served_model_id or manifest.model_id

    def referenced_paths(self, manifest: EngineManifest, profile: EngineProfile) -> list[tuple[str, str, str]]:
        """所有會傳給 Runtime 的本機路徑：(名稱, 路徑, file|dir)，供 Controller 檢查允許目錄。"""
        refs: list[tuple[str, str, str]] = []
        if profile.runtime.executable:
            refs.append(("executable", profile.runtime.executable, "file"))
        if profile.runtime.working_dir:
            refs.append(("working_dir", profile.runtime.working_dir, "dir"))
        for component in manifest.components:
            value = profile.component_paths.get(component.id, "").strip()
            if value:
                refs.append((component.id, value, component.kind))
        return refs

    @abstractmethod
    def build_command(self, manifest: EngineManifest, profile: EngineProfile) -> list[str]:
        """組出 argv（不經 shell）。"""

    requires_trusted_identity: bool = False  # True：執行檔只能來自 Controller 本機設定的受信任 Runtime 身分

    def build_launch_spec(self, manifest: EngineManifest, profile: EngineProfile,
                          trusted: dict[str, Any] | None = None) -> dict[str, Any]:
        """產生 Controller 的 EngineProcessSpec 字典（trusted 只由 Controller 本機設定提供，一般 Driver 不使用）。"""
        if not profile.runtime.executable.strip():
            raise RuntimeConfigError("尚未設定 Runtime 執行檔路徑")
        missing = [c.label for c in manifest.components
                   if c.required and not profile.component_paths.get(c.id, "").strip()]
        if missing:
            raise RuntimeConfigError("必要元件尚未設定：" + "、".join(missing))
        spec: dict[str, Any] = {
            "command": self.build_command(manifest, profile),
            "health_url": self.health_url(manifest, profile),
            "startup_timeout_sec": float(profile.runtime.startup_timeout_sec or manifest.runtime.startup_timeout_sec),
            "shutdown_timeout_sec": float(manifest.runtime.shutdown_timeout_sec),
            "allowed_models": [self.served_model_id(manifest)],
        }
        if profile.runtime.working_dir.strip():
            spec["cwd"] = profile.runtime.working_dir.strip()
        if profile.runtime.log_file.strip():
            spec["log_file"] = profile.runtime.log_file.strip()
        return spec


class SdCppServerRuntime(RuntimeDriver):
    """stable-diffusion.cpp 的 sd-server：元件以 CLI 旗標傳入，協定為 /sdcpp/v1。"""

    kind = "sdcpp-server"
    label = "stable-diffusion.cpp（sd-server）"
    provider_protocol = "sdcpp"
    allowed_executable_names = ("sd-server.exe", "sd-server")

    def build_command(self, manifest: EngineManifest, profile: EngineProfile) -> list[str]:
        host = profile.runtime.host or "127.0.0.1"
        command = [profile.runtime.executable.strip(), "--listen-ip", host,
                   "--listen-port", str(self.port(manifest, profile))]
        for component in manifest.components:
            value = profile.component_paths.get(component.id, "").strip()
            if not value:
                continue
            if not component.binding:
                raise RuntimeConfigError(f"Manifest 元件 {component.id} 未定義 sd.cpp 參數")
            command += [component.binding, value]
        options = resolved_options(manifest, profile)
        for option in manifest.options:
            if not option.binding:
                continue
            value = options.get(option.id)
            if option.type == "bool":
                if value:
                    command.append(option.binding)
            elif value not in (None, ""):
                command += [option.binding, str(value)]
        command += list(profile.runtime.extra_args)
        return command


class OpenAICompatibleServerRuntime(RuntimeDriver):
    """任何以命令列啟動、提供 OpenAI 相容 /v1 介面的伺服器（llama.cpp、LocalAI、vLLM、SGLang 等）。

    Manifest 的 runtime.command_template 為字串陣列，可使用 {host}、{port}、{component:<id>}、
    {option:<id>} 佔位符；元件與選項也可用 binding 旗標附加。
    """

    kind = "openai-compatible-server"
    label = "OpenAI 相容伺服器"
    provider_protocol = "openai"

    def build_command(self, manifest: EngineManifest, profile: EngineProfile) -> list[str]:
        template = getattr(manifest.runtime, "command_template", None) or []
        if not isinstance(template, list) or not all(isinstance(item, str) for item in template):
            raise RuntimeConfigError("Manifest runtime.command_template 必須是字串陣列")
        options = resolved_options(manifest, profile)
        values = {"host": profile.runtime.host or "127.0.0.1", "port": str(self.port(manifest, profile))}
        command = [profile.runtime.executable.strip()]
        for token in template:
            rendered = token.replace("{host}", values["host"]).replace("{port}", values["port"])
            for component in manifest.components:
                rendered = rendered.replace(f"{{component:{component.id}}}", profile.component_paths.get(component.id, ""))
            for option_id, option_value in options.items():
                rendered = rendered.replace(f"{{option:{option_id}}}", "" if option_value is None else str(option_value))
            if rendered:
                command.append(rendered)
        for component in manifest.components:
            value = profile.component_paths.get(component.id, "").strip()
            if value and component.binding:
                command += [component.binding, value]
        for option in manifest.options:
            value = options.get(option.id)
            if option.binding and option.type == "bool" and value:
                command.append(option.binding)
            elif option.binding and option.type != "bool" and value not in (None, ""):
                command += [option.binding, str(value)]
        return command + list(profile.runtime.extra_args)


def runtime_mode(profile: EngineProfile) -> str:
    """Profile 的 Runtime 模式：managed（Controller 啟停）或 external（使用者自行啟動，只做健康檢查與模型釋放）。"""
    mode = str(getattr(profile.runtime, "mode", "") or "managed").strip().casefold()
    if mode not in {"managed", "external"}:
        raise RuntimeConfigError("runtime.mode 只能是 managed 或 external")
    return mode


class ComfyUIRuntime(RuntimeDriver):
    """ComfyUI：Python 直譯器 + 固定的 main.py。

    R-01：Python 直譯器仍不允許由請求指定。Managed 模式的 python 與 main.py 只來自 Controller 本機設定檔的
    `trusted_runtimes.comfyui`（啟動時記錄 SHA256，每次啟動前重新核對）；Profile 只能沿用該身分。
    固定參數（自訂節點白名單、離線、輸入輸出目錄）也只來自本機設定；Profile 的 extra_args 仍受 Manifest 白名單限制。
    External 模式不啟動任何程序，只對使用者已啟動的 ComfyUI 做健康檢查，卸載時要求 /free 釋放模型、不終止程序。
    """

    kind = "comfyui"
    label = "ComfyUI"
    provider_protocol = "comfyui"
    allowed_executable_names = ()
    requires_trusted_identity = True

    def provider_base_url(self, manifest: EngineManifest, profile: EngineProfile) -> str:
        return self.origin(manifest, profile)

    def build_command(self, manifest: EngineManifest, profile: EngineProfile, trusted: dict[str, Any] | None = None) -> list[str]:
        identity = trusted or {}
        python = str(identity.get("python") or "<受信任 ComfyUI Python>")
        entry = str(identity.get("entry") or "<受信任 ComfyUI main.py>")
        host = profile.runtime.host or "127.0.0.1"
        command = [python, "-s", entry, "--listen", host, "--port", str(self.port(manifest, profile)), "--disable-auto-launch"]
        command += [str(item) for item in identity.get("args") or []]
        if identity.get("output_dir"):
            command += ["--output-directory", str(identity["output_dir"])]
        if identity.get("input_dir"):
            command += ["--input-directory", str(identity["input_dir"])]
        return command + list(profile.runtime.extra_args)

    def build_launch_spec(self, manifest: EngineManifest, profile: EngineProfile,
                          trusted: dict[str, Any] | None = None) -> dict[str, Any]:
        mode = runtime_mode(profile)
        origin = self.origin(manifest, profile)
        spec: dict[str, Any] = {
            "health_url": self.health_url(manifest, profile),
            "startup_timeout_sec": float(profile.runtime.startup_timeout_sec or manifest.runtime.startup_timeout_sec),
            "shutdown_timeout_sec": float(manifest.runtime.shutdown_timeout_sec),
            "allowed_models": [self.served_model_id(manifest)],
            "free_url": origin + "/free",
            "busy_url": origin + "/queue",
        }
        if mode == "external":
            return {**spec, "mode": "external", "command": []}
        missing = [c.label for c in manifest.components
                   if c.required and not profile.component_paths.get(c.id, "").strip()]
        if missing:
            raise RuntimeConfigError("必要元件尚未設定：" + "、".join(missing))
        if trusted is not None and not (trusted.get("python") and trusted.get("entry")):
            raise RuntimeConfigError("Controller 未設定受信任的 ComfyUI Runtime（trusted_runtimes.comfyui）")
        spec["command"] = self.build_command(manifest, profile, trusted)
        spec["mode"] = "managed"
        if trusted:
            spec["cwd"] = str(Path(str(trusted["entry"])).parent)
            pins = {str(trusted["python"]): trusted.get("python_sha256"), str(trusted["entry"]): trusted.get("entry_sha256")}
            spec["verify_sha256"] = {path: digest for path, digest in pins.items() if digest}
        if profile.runtime.log_file.strip():
            spec["log_file"] = profile.runtime.log_file.strip()
        return spec


# 已知但尚未實作 Driver 的 Runtime 種類（列於管理介面，明確標示無法啟動）
KNOWN_UNIMPLEMENTED_RUNTIMES: dict[str, str] = {
    "sglang": "SGLang（尚未實作 Driver）",
    "vllm": "vLLM（尚未實作 Driver）",
}


def builtin_runtime_drivers() -> list[RuntimeDriver]:
    return [SdCppServerRuntime(), OpenAICompatibleServerRuntime(), ComfyUIRuntime()]
