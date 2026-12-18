"""Engine Adapter 實作：通用「Controller 管理的本機 Runtime」與 MiniMax H3。

ManagedLocalEngineAdapter 不含任何特定模型的參數；sd.cpp 影片模型直接使用
SdCppVideoEngineAdapter，H3 只覆寫生成參數預設值（例如固定 24 fps）。
新增 H4 時若沿用 sd.cpp 協定，Manifest 指定 `sdcpp.video.v1` 即可，不需修改 H3 Adapter。
"""
from __future__ import annotations

import uuid
from typing import Any

import httpx

from app.services.provider_adapters import (
    ProviderConnection,
    ProviderDelivery,
    ProviderRequest,
    ProviderResult,
    ProviderSubmission,
    resolve_provider_adapter,
)

from .contract import CheckItem, EngineAdapter, EngineContext, EngineReport
from .controller_client import ControllerError
from .manifest import EngineManifest
from .profile import required_component_issues, resolved_options
from .runtimes import RuntimeConfigError

DEVICE_ID = "gpu:0"


def _connection(ctx: EngineContext) -> ProviderConnection:
    """以 Profile 組出 Provider 連線（本機 loopback，無 API Key）。"""
    protocol = ctx.runtime.provider_protocol
    return ProviderConnection(
        provider_id=ctx.engine_slot,
        protocol=protocol,
        api_format=protocol,
        base_url=ctx.runtime.provider_base_url(ctx.manifest, ctx.profile),
        upstream_model=ctx.runtime.served_model_id(ctx.manifest),
    )


class ManagedLocalEngineAdapter(EngineAdapter):
    """由 Local Engine Controller 啟停、經 GPU Lease 載入、以 ProviderAdapter 推論的通用 Adapter。"""

    def _provider(self, ctx: EngineContext):
        protocol = ctx.runtime.provider_protocol
        return resolve_provider_adapter(protocol, protocol, ctx.manifest.capability)

    async def initialize(self, ctx: EngineContext) -> EngineReport:
        items = [CheckItem("adapter", "Adapter 相容性", "PASS", self.label)]
        problems = self.supports(ctx.manifest)
        if problems:
            items[0] = CheckItem("adapter", "Adapter 相容性", "FAIL", "；".join(problems))
        if ctx.runtime.kind != ctx.manifest.runtime.kind:
            items.append(CheckItem("runtime", "Runtime Driver", "FAIL", f"Driver {ctx.runtime.kind} 與 Manifest {ctx.manifest.runtime.kind} 不符"))
        else:
            items.append(CheckItem("runtime", "Runtime Driver", "PASS", ctx.runtime.label))
        try:
            provider = self._provider(ctx)
            items.append(CheckItem("protocol", "推論協定 Adapter", "PASS", provider.adapter_id))
        except Exception as exc:  # noqa: BLE001 - 轉成檢查結果
            items.append(CheckItem("protocol", "推論協定 Adapter", "FAIL", str(exc)[:200]))
        return EngineReport("INITIALIZED" if all(i.status == "PASS" for i in items) else "INCOMPATIBLE", items)

    async def validate_configuration(self, ctx: EngineContext, *, check_files: bool = True) -> EngineReport:
        report = await self.initialize(ctx)
        items = list(report.items)
        try:
            resolved_options(ctx.manifest, ctx.profile)
            items.append(CheckItem("options", "選項設定", "PASS", "選項型別正確"))
        except ValueError as exc:
            items.append(CheckItem("options", "選項設定", "FAIL", str(exc)))
        issues = required_component_issues(ctx.manifest, ctx.profile)
        for issue in issues:
            status = "WARN" if issue["code"] == "UNKNOWN_COMPONENT" else "FAIL"
            items.append(CheckItem(f"component:{issue['component']}", issue["component"], status, issue["message"]))
        try:
            spec = ctx.runtime.build_launch_spec(ctx.manifest, ctx.profile)
            items.append(CheckItem("launch_spec", "啟動參數", "PASS", "可組成啟動命令", {"argc": len(spec["command"])}))
        except (RuntimeConfigError, ValueError) as exc:
            items.append(CheckItem("launch_spec", "啟動參數", "FAIL", str(exc)))
        state = "CONFIG_INCOMPLETE" if any(i.status == "FAIL" for i in items) else "CONFIG_VALID"
        files: dict[str, Any] = {}
        if check_files:
            if ctx.controller is None:
                items.append(CheckItem("files", "檔案驗證", "BLOCKED", "未設定 FILMPRINT_ENGINE_HOOK_URL，無法由 Controller 驗證檔案"))
            else:
                try:
                    result = await ctx.controller.fs_validate(ctx.manifest.public_dict(), ctx.profile.model_dump(mode="json"))
                    files = result.get("components") or {}
                    for key, info in files.items():
                        ok = info.get("status") == "OK"
                        missing_optional = info.get("status") == "NOT_SET" and not info.get("required", True)
                        status = "PASS" if ok else ("WARN" if missing_optional else "FAIL")
                        items.append(CheckItem(f"file:{key}", info.get("label") or key, status, info.get("message") or "", {
                            k: info.get(k) for k in ("status", "format", "size_bytes", "exists")}))
                    if any(i.id.startswith("file:") and i.status == "FAIL" for i in items):
                        state = "PATH_INVALID"
                    elif state == "CONFIG_VALID":
                        state = "VALIDATED"
                except ControllerError as exc:
                    items.append(CheckItem("files", "檔案驗證", "BLOCKED", str(exc), {"code": exc.code}))
        return EngineReport(state, items, {"components": files})

    async def discover_models(self, ctx: EngineContext) -> list[str]:
        url = ctx.runtime.origin(ctx.manifest, ctx.profile) + "/v1/models"
        async with httpx.AsyncClient(timeout=8.0, trust_env=False) as client:
            resp = await client.get(url)
        resp.raise_for_status()
        data = resp.json()
        items = data.get("data") if isinstance(data, dict) else None
        return [str(item.get("id")) for item in items or [] if isinstance(item, dict) and item.get("id")]

    async def load_model(self, ctx: EngineContext) -> EngineReport:
        from app.services.gpu_lease import GpuLeaseError, get_gpu_lease_manager

        manager = get_gpu_lease_manager()
        operation_id = f"engine-admin-load:{uuid.uuid4().hex[:12]}"
        served = ctx.runtime.served_model_id(ctx.manifest)
        items: list[CheckItem] = []
        try:
            lease = await manager.acquire_lease(
                task_id=operation_id, operation_id=operation_id, engine=ctx.engine_slot, model_id=served,
                capability=ctx.manifest.capability, owner_id="engine-admin", device_id=DEVICE_ID, wait_timeout_sec=5.0,
            )
        except GpuLeaseError as exc:
            items.append(CheckItem("lease", "GPU Lease 與載入", "FAIL", f"{type(exc).__name__}: {str(exc)[:240]}"))
            return EngineReport("LOAD_FAILED", items)
        await manager.release_lease(lease.lease_id, status="released", reason="engine_admin_load")
        residency = manager.residency(DEVICE_ID)
        loaded = bool(residency and residency.verified and residency.status == "LOADED" and residency.engine == ctx.engine_slot)
        items.append(CheckItem("lease", "GPU Lease 與載入", "PASS" if loaded else "FAIL",
                               "Controller 已回報 LOADED" if loaded else f"載入未被驗證（residency={getattr(residency, 'status', 'NONE')}）"))
        if loaded:
            try:
                models = await self.discover_models(ctx)
                found = served in models
                items.append(CheckItem("models", "Runtime 模型清單", "PASS" if found else "FAIL",
                                       f"/v1/models 回報：{', '.join(models) or '（空）'}", {"models": models}))
            except Exception as exc:  # noqa: BLE001
                items.append(CheckItem("models", "Runtime 模型清單", "FAIL", f"{type(exc).__name__}"))
        return EngineReport("LOADED" if all(i.status == "PASS" for i in items) else "LOAD_FAILED", items)

    async def unload_model(self, ctx: EngineContext) -> EngineReport:
        from app.services.gpu_lease import GpuLeaseError, get_gpu_lease_manager

        manager = get_gpu_lease_manager()
        served = ctx.runtime.served_model_id(ctx.manifest)
        residency = manager.residency(DEVICE_ID)
        controller_state: dict[str, Any] = {}
        if ctx.controller is not None:
            try:
                controller_state = await ctx.controller.status(DEVICE_ID)
            except ControllerError:
                controller_state = {}
        resident_here = (residency and residency.engine == ctx.engine_slot) or controller_state.get("engine") == ctx.engine_slot
        if not resident_here:
            return EngineReport("UNLOADED", [CheckItem("unload", "卸載", "PASS", "此引擎目前未載入，無需卸載",
                                                       {"controller_state": controller_state.get("state")})])
        operation_id = f"engine-admin-unload:{uuid.uuid4().hex[:12]}"
        try:
            lease = await manager.acquire_lease(
                task_id=operation_id, operation_id=operation_id, engine=ctx.engine_slot, model_id=served,
                capability=ctx.manifest.capability, owner_id="engine-admin", device_id=DEVICE_ID, wait_timeout_sec=5.0,
            )
            await manager.release_lease(lease.lease_id, status="released", reason="engine_admin_unload", unload_engine=True)
        except GpuLeaseError as exc:
            return EngineReport("UNLOAD_FAILED", [CheckItem("unload", "卸載", "FAIL", f"{type(exc).__name__}: {str(exc)[:240]}")])
        after = manager.residency(DEVICE_ID)
        ok = bool(after and after.status == "UNLOADED")
        vram = None
        if ctx.controller is not None:
            try:
                vram = (await ctx.controller.status(DEVICE_ID)).get("vram_used_mib")
            except ControllerError:
                vram = None
        return EngineReport("UNLOADED" if ok else "UNLOAD_FAILED", [
            CheckItem("unload", "卸載", "PASS" if ok else "FAIL", "Runtime 程序已結束" if ok else "卸載未被驗證", {"vram_used_mib": vram})])

    async def health_check(self, ctx: EngineContext) -> EngineReport:
        from app.services.gpu_lease import get_gpu_lease_manager

        items: list[CheckItem] = []
        served = ctx.runtime.served_model_id(ctx.manifest)
        if ctx.controller is None:
            items.append(CheckItem("controller", "Engine Controller", "BLOCKED", "未設定 FILMPRINT_ENGINE_HOOK_URL"))
            return EngineReport("CONTROLLER_NOT_CONFIGURED", items)
        try:
            health = await ctx.controller.health()
            items.append(CheckItem("controller", "Engine Controller", "PASS", "Controller /health 正常",
                                   {"configured_engines": health.get("configured_engines")}))
            gpu = health.get("gpu") or {}
            items.append(CheckItem("gpu", "GPU", "PASS" if gpu.get("available") else "FAIL",
                                   f"{gpu.get('name') or '未偵測到 GPU'}：{gpu.get('memory_used_mib')}／{gpu.get('memory_total_mib')} MiB", gpu))
        except ControllerError as exc:
            items.append(CheckItem("controller", "Engine Controller", "FAIL", str(exc), {"code": exc.code}))
            return EngineReport("CONTROLLER_UNREACHABLE", items)
        try:
            status = await ctx.controller.status(DEVICE_ID)
        except ControllerError as exc:
            items.append(CheckItem("controller_auth", "Controller 驗證", "FAIL", str(exc), {"code": exc.code}))
            return EngineReport("CONTROLLER_UNAUTHORIZED", items)
        items.append(CheckItem("controller_auth", "Controller 驗證", "PASS", "Token 驗證通過"))
        mine = status.get("engine") == ctx.engine_slot
        process_state = status.get("state") if mine else "UNLOADED"
        items.append(CheckItem("process", "Runtime 程序", "PASS" if process_state == "LOADED" else ("FAIL" if process_state == "UNKNOWN" else "NOT_RUN"),
                               {"LOADED": f"執行中（PID {status.get('pid')}）", "UNKNOWN": "程序存在但健康檢查失敗"}.get(process_state, "尚未啟動"),
                               {"state": process_state, "pid": status.get("pid") if mine else None}))
        state = {"LOADED": "RUNNING", "UNKNOWN": "RUNTIME_UNREACHABLE"}.get(process_state, "WAITING_START")
        if process_state == "LOADED":
            try:
                models = await self.discover_models(ctx)
                found = served in models
                items.append(CheckItem("runtime_api", "Runtime API", "PASS", f"{ctx.runtime.health_url(ctx.manifest, ctx.profile)} 正常"))
                items.append(CheckItem("model", "模型載入", "PASS" if found else "FAIL",
                                       f"/v1/models：{', '.join(models) or '（空）'}", {"models": models}))
                if not found:
                    state = "MODEL_NOT_FOUND"
            except Exception as exc:  # noqa: BLE001
                items.append(CheckItem("runtime_api", "Runtime API", "FAIL", f"{type(exc).__name__}"))
                state = "RUNTIME_UNREACHABLE"
        else:
            items.append(CheckItem("runtime_api", "Runtime API", "NOT_RUN", "引擎未啟動"))
        lease = get_gpu_lease_manager().active_lease(DEVICE_ID)
        if lease is not None and lease.engine == ctx.engine_slot and state == "RUNNING":
            state = "INFERRING"
        items.append(CheckItem("lease", "GPU Lease", "PASS", "推論中" if lease is not None else "無進行中的租約",
                               {"active_engine": getattr(lease, "engine", None), "active_task": getattr(lease, "task_id", None)}))
        return EngineReport(state, items, {"controller_status": {k: status.get(k) for k in ("state", "engine", "model_id", "pid", "vram_used_mib")}})

    def get_capabilities(self, ctx: EngineContext) -> dict[str, Any]:
        provider_caps: list[str] = []
        try:
            caps = self._provider(ctx).capabilities(_connection(ctx), ctx.runtime.served_model_id(ctx.manifest))
            provider_caps = sorted(caps.supported_capabilities)
        except Exception:  # noqa: BLE001
            provider_caps = []
        return {"capability": ctx.manifest.capability, "modes": ctx.manifest.supported_capabilities,
                "input_formats": ctx.manifest.input_formats, "output_formats": ctx.manifest.output_formats,
                "provider_capabilities": provider_caps}

    async def submit_generation(self, ctx: EngineContext, request: ProviderRequest) -> ProviderSubmission:
        params = self.prepare_generation_parameters(ctx.manifest, dict(request.parameters))
        prepared = ProviderRequest(operation_id=request.operation_id, capability=request.capability,
                                   model_id=request.model_id, parameters=params, idempotency_key=request.idempotency_key)
        return await self._provider(ctx).submit(_connection(ctx), prepared)

    async def get_task_status(self, ctx: EngineContext, provider_task_id: str) -> ProviderResult:
        return await self._provider(ctx).poll(_connection(ctx), provider_task_id)

    async def retrieve_result(self, ctx: EngineContext, result: ProviderResult) -> ProviderDelivery:
        return await self._provider(ctx).deliver(_connection(ctx), result)

    async def cancel_task(self, ctx: EngineContext, provider_task_id: str) -> ProviderResult:
        return await self._provider(ctx).cancel(_connection(ctx), provider_task_id)

    async def release_resources(self, ctx: EngineContext) -> EngineReport:
        return await self.unload_model(ctx)


class SdCppVideoEngineAdapter(ManagedLocalEngineAdapter):
    """任何 stable-diffusion.cpp sd-server 影片模型（協定 /sdcpp/v1/vid_gen）。"""

    adapter_id = "sdcpp.video.v1"
    label = "sd.cpp 影片模型（通用）"
    capability = "video"
    runtime_kinds = ("sdcpp-server",)
    api_protocols = ("sdcpp",)

    def prepare_generation_parameters(self, manifest: EngineManifest, params: dict[str, Any]) -> dict[str, Any]:
        """套用 Manifest 的 generation_defaults（只補請求未指定的值，不覆寫使用者輸入）：
        - fps：優先於 sd.cpp 請求的預設 16 fps，讓秒數與幀數一致。
        - negative_prompt：部分模型（實機確認：MiniMax H3 文生影片）在負向提示詞為空時編碼失敗，
          由 Manifest 宣告預設值；使用者有填寫時保留原值。
        """
        defaults = manifest.generation_defaults
        fps = defaults.get("fps")
        if fps and not params.get("fps"):
            params["fps"] = int(fps)
        negative = defaults.get("negative_prompt")
        current = params.get("negative_prompt")
        if isinstance(negative, str) and negative.strip() and not (isinstance(current, str) and current.strip()):
            params["negative_prompt"] = negative.strip()
        return params


class MiniMaxH3Adapter(SdCppVideoEngineAdapter):
    """MiniMax H3（sd.cpp）：H3 固定以 24 fps 生成並由 sd-server 對齊幀數。"""

    adapter_id = "minimax-h3.sdcpp.v1"
    label = "MiniMax H3（sd.cpp）"

    def prepare_generation_parameters(self, manifest: EngineManifest, params: dict[str, Any]) -> dict[str, Any]:
        params = super().prepare_generation_parameters(manifest, params)
        params["fps"] = 24  # sd-server 對 H3 會強制覆寫為 24 fps；先對齊避免秒數縮短
        return params


class OpenAICompatibleEngineAdapter(ManagedLocalEngineAdapter):
    """Controller 啟動的 OpenAI 相容影片／圖片伺服器（LocalAI、vLLM-Omni 等）。"""

    adapter_id = "openai-compatible.local.v1"
    label = "OpenAI 相容本機伺服器"
    capability = "video"
    runtime_kinds = ("openai-compatible-server",)
    api_protocols = ("openai",)

    def supports(self, manifest: EngineManifest) -> list[str]:
        problems = []
        if manifest.runtime.kind not in self.runtime_kinds:
            problems.append(f"Adapter 不支援 Runtime {manifest.runtime.kind}")
        if manifest.api_protocol not in self.api_protocols:
            problems.append(f"Adapter 不支援協定 {manifest.api_protocol}")
        return problems


class ComfyUIEngineAdapter(ManagedLocalEngineAdapter):
    """ComfyUI Runtime（圖片）：模型清單不是 /v1/models，而是「有可執行 Workflow Template 的 served model」。

    Runtime 健康以 /system_stats 判斷；模型可用以 /object_info 檢查 Template 的節點與權重是否存在。
    """

    adapter_id = "comfyui.image.v1"
    label = "ComfyUI 圖片 Workflow"
    capability = "image"
    runtime_kinds = ("comfyui",)
    api_protocols = ("comfyui",)

    async def discover_models(self, ctx: EngineContext) -> list[str]:
        from app.services.comfyui.client import ComfyUIClient
        from app.services.comfyui.provider import cached_object_info
        from app.services.comfyui.workflow_registry import compatibility, get_workflow_registry

        client = ComfyUIClient(ctx.runtime.origin(ctx.manifest, ctx.profile))
        await client.system_stats()
        info = await cached_object_info(client, refresh=True)
        served = ctx.runtime.served_model_id(ctx.manifest)
        ok = [t for t in get_workflow_registry().templates()
              if served in t.served_model_ids and t.output_type == self.capability and compatibility(t, info)["status"] == "COMPATIBLE"]
        return [served] if ok else []


class ComfyUIVideoEngineAdapter(ComfyUIEngineAdapter):
    """ComfyUI Runtime（影片）：與圖片共用同一個 ComfyUI 程序與 Workflow Registry。"""

    adapter_id = "comfyui.video.v1"
    label = "ComfyUI 影片 Workflow"
    capability = "video"


H3_REF2VA_MAX_REF_IMAGES = 9
H3_REF2VA_RESOLUTIONS = ((832, 480), (480, 832), (1280, 720))
H3_REF2VA_DURATION_RANGE = (1, 15)
H3_REF2VA_AUDIO_CONTEXT_FRAMES = 24


def normalize_h3_ref2va_references(reference_images: Any) -> tuple[tuple[int, str], ...]:
    """正規化參考圖：(slot, path/url)；去重、上限 9、slot 缺號依序補（P1-2）。"""
    if reference_images is None:
        return ()
    if isinstance(reference_images, (str, bytes)):
        reference_images = [reference_images]
    out: list[tuple[int, str]] = []
    seen: set[str] = set()
    for index, entry in enumerate(reference_images):
        if isinstance(entry, dict):
            slot, value = entry.get("slot"), entry.get("url") or entry.get("path") or entry.get("image")
        elif isinstance(entry, (list, tuple)) and len(entry) == 2:
            slot, value = entry
        else:
            slot, value = None, entry
        if not isinstance(value, str) or not value.strip():
            raise ValueError(f"參考圖 #{index} 缺少有效路徑")
        value = value.strip()
        if value in seen:
            continue
        seen.add(value)
        if slot is None:
            slot = len(out)
        if isinstance(slot, bool) or not isinstance(slot, int) or slot < 0:
            raise ValueError(f"參考圖 slot 非法: {slot!r}")
        out.append((slot, value))
        if len(out) >= H3_REF2VA_MAX_REF_IMAGES:
            break
    out.sort(key=lambda item: item[0])
    return tuple(out)


def h3_ref2va_task_type(*, has_references: bool, tail_first: bool, audio: Any = None) -> str:
    """I2VA（以上一段尾幀開場）／Ref2VA（有參考圖或音訊）／T2VA。"""
    if tail_first:
        return "I2VA"
    if has_references or audio:
        return "Ref2VA"
    return "T2VA"


def build_h3_ref2va_workflow(
    *,
    prompt: str,
    reference_images: Any = (),
    audio: Any = None,
    tail_first: bool = False,
    tail_frame: Any = None,
    previous_latent: Any = None,
    width: int = 832,
    height: int = 480,
    duration_sec: float = 6,
    fps: float = 24,
    seed: int = 1247,
    steps: int = 6,
    save_latent_prefix: str = "h3_context/filmprint/clip",
    clip_index: int = 1,
) -> dict[str, Any]:
    """建立 H3 Ref2VA 的可參數化乾淨工作流圖（潔淨室，不依賴外部 JSON）。

    節點契約沿用 MiniMax H3 自訂節點：137/142/143＝固定參考槽位 0-2、
    890+N＝自建 LoadImage（≥3）、880+N＝LoadAudio、939＝尾幀 LoadImage、
    200＝LoadLatent、201＝MotionContext、202＝Trim(match_tail)、203＝SaveLatent。
    """
    if not isinstance(prompt, str) or not prompt.strip():
        raise ValueError("prompt 不可為空")
    frames = duration_sec * fps
    if not H3_REF2VA_DURATION_RANGE[0] <= frames / fps <= H3_REF2VA_DURATION_RANGE[1]:
        raise ValueError(f"duration_sec 必須介於 {H3_REF2VA_DURATION_RANGE[0]}–{H3_REF2VA_DURATION_RANGE[1]}")
    refs = normalize_h3_ref2va_references(reference_images)
    task_type = h3_ref2va_task_type(has_references=bool(refs), tail_first=tail_first, audio=audio)
    nodes: dict[str, dict[str, Any]] = {
        "154": {"class_type": "MiniMaxH3Conditioning", "inputs": {
            "prompt": prompt, "task_type": task_type, "clip_index": clip_index}},
        "115": {"class_type": "MiniMaxH3AspectRatio", "inputs": {
            "width": int(width), "height": int(height), "fps": float(fps), "duration_sec": float(duration_sec)}},
        "129": {"class_type": "MiniMaxH3Sampling", "inputs": {
            "seed": int(seed), "steps": int(steps), "cfg": 1.0, "sampler": "res_multistep", "scheduler": "beta"}},
        "203": {"class_type": "MiniMaxH3MotionContextSaveLatent", "inputs": {
            "filename_prefix": save_latent_prefix, "clip_index": int(clip_index)}},
    }
    if tail_first:
        if not tail_frame:
            raise ValueError("tail_first 需要 tail_frame（上一段真實尾幀）")
        nodes["939"] = {"class_type": "LoadImage", "inputs": {"image": str(tail_frame)}}
        nodes["154"]["inputs"]["first_frame"] = ["939", 0]
    if refs:
        for position, (slot, value) in enumerate(refs):
            if slot in (0, 1, 2):
                nodes[str((137, 142, 143)[slot])] = {"class_type": "LoadImage", "inputs": {"image": value}}
            else:
                nodes[str(890 + slot)] = {"class_type": "LoadImage", "inputs": {"image": value}}
            nodes["154"]["inputs"].setdefault("reference_images", []).append(value)
    if audio:
        nodes["880"] = {"class_type": "LoadAudio", "inputs": {"audio": str(audio)}}
        nodes["154"]["inputs"]["audio"] = ["880", 0]
    if previous_latent:
        nodes["200"] = {"class_type": "MiniMaxH3MotionContextLoadLatent",
                        "inputs": {"latent_path": str(previous_latent)}}
        nodes["201"] = {"class_type": "MiniMaxH3MotionContext", "inputs": {
            "context_latent": ["200", 0], "context_length": "22",
            "audio_context_length": H3_REF2VA_AUDIO_CONTEXT_FRAMES,
            "conditioning": ["154", 0], "latent": ["154", 1]}}
        nodes["202"] = {"class_type": "MiniMaxH3MotionContextTrim", "inputs": {
            "trim_frames": ["201", 1], "match_tail": True}}
    return {"prompt": prompt, "task_type": task_type, "nodes": nodes}


class MiniMaxH3Ref2VAComfyUIAdapter(ComfyUIVideoEngineAdapter):
    """MiniMax H3 Ref2VA（ComfyUI）：參考臉鎖定＋音訊驅動對嘴。

    提交流程：上傳／注入參考圖與驅動音訊 → 建立參數化工作流 → POST /prompt →
    輪詢 /history/{prompt_id} → 取輸出影片。沿用既有 ComfyUIVideoEngineAdapter
    的運行時管理（GPU lease／discover_models），僅覆寫提交與輪詢。
    """

    adapter_id = "minimax-h3-ref2va.comfyui.v1"
    label = "MiniMax H3 Ref2VA（ComfyUI 鎖臉對嘴）"
    capability = "video"
    manifest_ids = ("minimax-h3-ref2va", "minimax-h3-ref2va-comfyui")

    def supports(self, manifest: EngineManifest) -> list[str]:
        problems: list[str] = super().supports(manifest)
        if manifest.api_protocol not in self.api_protocols:
            problems.append(f"Adapter 不支援協定 {manifest.api_protocol}")
        if manifest.manifest_id not in self.manifest_ids and manifest.engine_id not in self.manifest_ids:
            problems.append(f"Adapter 不適用於 Manifest {manifest.manifest_id}")
        return problems

    def prepare_generation_parameters(self, manifest: EngineManifest, params: dict[str, Any]) -> dict[str, Any]:
        prepared = dict(params or {})
        refs = normalize_h3_ref2va_references(prepared.get("reference_images"))
        prepared["reference_images"] = [value for _, value in refs]
        prepared["audio"] = prepared.get("audio")
        if not isinstance(prepared.get("prompt"), str) or not prepared["prompt"].strip():
            raise ValueError("Ref2VA 需要非空 prompt（六欄位提示詞）")
        return prepared

    def build_workflow(self, manifest: EngineManifest, params: dict[str, Any]) -> dict[str, Any]:
        defaults = dict(manifest.generation_defaults or {})
        width, _, height = str(defaults.get("resolution", "832x480")).partition("x")
        return build_h3_ref2va_workflow(
            prompt=params["prompt"],
            reference_images=params.get("reference_images"),
            audio=params.get("audio"),
            tail_first=bool(params.get("tail_first", False)),
            tail_frame=params.get("tail_frame"),
            previous_latent=params.get("previous_latent"),
            width=int(width or 832), height=int(height or 480),
            duration_sec=float(params.get("duration_sec", defaults.get("duration_sec", 6))),
            fps=float(params.get("fps", defaults.get("fps", 24))),
            seed=int(params.get("seed", defaults.get("seed", 1247))),
            save_latent_prefix=str(params.get("save_latent_prefix", "h3_context/filmprint/clip")),
            clip_index=int(params.get("clip_index", 1)),
        )

    async def submit_generation(self, ctx: EngineContext, request: ProviderRequest) -> ProviderSubmission:
        from app.services.comfyui.client import ComfyUIClient

        params = self.prepare_generation_parameters(ctx.manifest, dict(request.parameters))
        client = ComfyUIClient(ctx.runtime.origin(ctx.manifest, ctx.profile))
        await client.system_stats()  # fail-closed：Runtime 不可達即拋錯
        workflow = self.build_workflow(ctx.manifest, params)
        prompt_id = f"h3-ref2va-{request.operation_id or 'op'}"[:64]
        await client.submit_prompt(workflow["nodes"], prompt_id=prompt_id,
                                   client_id="filmprint-engine-admin")
        return ProviderSubmission(status="queued", provider_task_id=prompt_id,
                                  metadata={"task_type": workflow["task_type"],
                                            "reference_count": len(workflow["nodes"].get("154", {}).get(
                                                "inputs", {}).get("reference_images", [])),
                                            "audio": bool(workflow["nodes"].get("154", {}).get(
                                                "inputs", {}).get("audio"))})

    async def get_task_status(self, ctx: EngineContext, provider_task_id: str) -> ProviderResult:
        from app.services.comfyui.client import ComfyUIError, ComfyUIClient

        client = ComfyUIClient(ctx.runtime.origin(ctx.manifest, ctx.profile))
        try:
            record = await client.history(provider_task_id)
        except ComfyUIError as exc:
            return ProviderResult(status="unknown", provider_task_id=provider_task_id,
                                  error_code="COMFYUI_UNREACHABLE", error_message=str(exc)[:240])
        if not record:
            return ProviderResult(status="running", provider_task_id=provider_task_id)
        status = (record.get("status") or {})
        if status.get("completed"):
            return ProviderResult(status="succeeded", provider_task_id=provider_task_id,
                                  metadata={"history": record})
        if status.get("status_str") in {"error", "failed"}:
            return ProviderResult(status="failed", provider_task_id=provider_task_id,
                                  error_code="COMFYUI_JOB_FAILED", error_message=str(status)[:240])
        return ProviderResult(status="running", provider_task_id=provider_task_id)

    async def retrieve_result(self, ctx: EngineContext, result: ProviderResult) -> ProviderDelivery:
        from app.services.comfyui.client import ComfyUIClient
        from app.services.provider_adapters import ProviderAsset

        record = (result.metadata or {}).get("history") or {}
        outputs = record.get("outputs") or {}
        assets: list[ProviderAsset] = []
        url = ""
        for node in outputs.values():
            if not isinstance(node, dict):
                continue
            for key in ("videos", "gifs", "images"):
                for item in node.get(key, []) or []:
                    filename, subfolder = item.get("filename", ""), item.get("subfolder", "")
                    assets.append(ProviderAsset(uri=filename, media_type="video/mp4", role="primary",
                                                metadata={"subfolder": subfolder, "type": item.get("type", "output")}))
                    if not url:
                        client = ComfyUIClient(ctx.runtime.origin(ctx.manifest, ctx.profile))
                        url = client.view_url(filename, subfolder, "output")
        return ProviderDelivery(assets=tuple(assets), metadata={"url": url, "provider_task_id": result.provider_task_id})

    async def cancel_task(self, ctx: EngineContext, provider_task_id: str) -> ProviderResult:
        from app.services.comfyui.client import ComfyUIError, ComfyUIClient

        client = ComfyUIClient(ctx.runtime.origin(ctx.manifest, ctx.profile))
        try:
            cancelled = await client.cancel_job(provider_task_id)
        except ComfyUIError as exc:
            return ProviderResult(status="unknown", provider_task_id=provider_task_id,
                                  error_code="COMFYUI_CANCEL_FAILED", error_message=str(exc)[:240])
        return ProviderResult(status="cancelled" if cancelled else "unknown",
                              provider_task_id=provider_task_id)


def builtin_engine_adapters() -> list[EngineAdapter]:
    return [SdCppVideoEngineAdapter(), MiniMaxH3Adapter(), OpenAICompatibleEngineAdapter(),
            ComfyUIEngineAdapter(), ComfyUIVideoEngineAdapter(), MiniMaxH3Ref2VAComfyUIAdapter()]
