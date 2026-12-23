"""Engine Adapter 實作：通用「Controller 管理的本機 Runtime」與 MiniMax H3。

ManagedLocalEngineAdapter 不含任何特定模型的參數；sd.cpp 影片模型直接使用
SdCppVideoEngineAdapter，H3 只覆寫生成參數預設值（例如固定 24 fps）。
新增 H4 時若沿用 sd.cpp 協定，Manifest 指定 `sdcpp.video.v1` 即可，不需修改 H3 Adapter。
"""
from __future__ import annotations

import json
import re
import shutil
import subprocess
import uuid
from pathlib import Path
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
H3_REF2VA_DURATION_RANGE = (0.2, 30.0)
H3_REF2VA_AUDIO_CONTEXT_FRAMES = 24
# FP180-A1：SZD H3 多媒體參考接線移植——官方模型規格之嚴格上限。
# 來源：FILMPRINT_LOCAL_DIRECTOR_BLUEPRINT.md（H3-Base-Ref2VA 官方上限）與
# SZD ComfyUI-FeiHou-Easy-H3 nodes.py 實測（MAX_MEDIA=15；media_type ∈
# {image, video, audio}）。官方規格比節點上限更 strict，故 FILMPRINT 以
# 12 為混合上限（fail-closed；絕不默默截斷丟資料）。
H3_REF2VA_MAX_REFERENCE_AUDIOS = 3
H3_REF2VA_MAX_REFERENCE_VIDEOS = 3
H3_REF2VA_MAX_TOTAL_MEDIA = 12
# 官方音訊規格：每段 2–15 秒、總音訊 ≤15 秒（藍圖記載之模型規格）。
H3_REF2VA_AUDIO_SEGMENT_RANGE = (2.0, 15.0)
H3_REF2VA_AUDIO_TOTAL_MAX_SEC = 15.0
# 誠實標缺代碼（不支援／無法驗證之能力明確記錄，絕不假造節點輸入）。
H3_UNIFIED_GALLERY_LIMITATION = (
    "REFERENCE_DRIVE_AUDIO_GALLERY_UNIFIED: FeiHouEasyH3 media gallery 不區分"
    "參考音訊與驅動音軌（兩者皆 media_type=audio 槽）；語意區分僅記錄於回傳"
    "media_semantics，未假造節點輸入")
H3_AUDIO_DURATION_UNVERIFIED = (
    "AUDIO_DURATION_UNVERIFIED: ffprobe 不可用，音訊時長（每段 2–15 秒、"
    "總計 ≤15 秒）未驗證")
# B2：驅動音訊與參考音訊同一路徑時的去重標記（既有去重語意＝首次出現優先）。
H3_DRIVE_AUDIO_DEDUPED = (
    "DRIVE_AUDIO_DEDUPED_INTO_REFERENCE: 驅動音訊與參考音訊為同一路徑；"
    "依去重語意（首次出現優先）僅保留一個參考音訊槽——不加Duplicate槽、"
    "時長加總不重複計入")

# ==================== FP180-A10：FL2VA（首/尾幀→影片）契約層 ====================
# 節點事實（實核，不假造）：SZD comfy.py:611-644 MiniMaxH3ImageToVideo 支援
# first_frame／last_frame／first_last 三模式（last_frame 模式以 LoadImage 900 接
# inputs["last_frame"]，:636-637；first_last 另建節點 901，:639-643）。本機基礎圖
# h3_basic_i2v.json 節點 133 inputs=clip/vae/prompt/width/height/length/first_frame/
# last_frame（**無參考媒體槽位**；ReferenceToVideo schema 實證亦無 first/last）。
# D3 更正：comfy.py:371-373 屬 **AudioConditioningT8 帶貨路徑**（VHS_LoadVideo/
# LoadAudio「带货参考配音」上下文）之 first/last pop 語意；上游
# MiniMaxH3ReferenceToVideo 節點 schema 本無 first/last 槽——Ref2VA 拒止保留
# （defensive；节点 schema 实证）。E:\MinimaxH3-v260808\nodes.py 無 FL2VA 定義
# （實核 0 匹配）；FL2VA 節點以 SZD comfy_extras/nodes_minimax_h3.py 為準。
FL2VA_MODES: tuple[str, ...] = ("first_frame", "last_frame", "first_last")
FL2VA_FRAME_EXTENSIONS: frozenset = frozenset({".png", ".jpg", ".jpeg", ".webp"})
# FP180-A10-FIX1 D1：length 換算與真節點一致（實證，不假設）：
# - 節點 length：min=5、step=17、24fps（nodes_minimax_h3.py MiniMaxH3ImageToVideo）
# - 基礎圖節點 134 運算式：max(5, round(a*24)) + (5 - max(5, round(a*24)) % 17) % 17
#   （24fps ＋ ceil 對齊 17k+5；h3_basic_i2v.json node 134 實證）
# - 362 幀訓練範圍（17*21+5=362；15s×24=360 → ceil 對齊 362，恰達上限）
FL2VA_FPS = 24
FL2VA_FRAME_MODULUS = 17
FL2VA_FRAME_OFFSET = 5
FL2VA_MAX_TRAIN_FRAMES = 362
# 節點 width/height：min=32、step=32（nodes_minimax_h3.py 實證）；max 由伺服器
# nodes.MAX_RESOLUTION 權威執行，合約層以 16384 對齊（comfy core 常量值）。
FL2VA_MIN_DIMENSION = 32
FL2VA_DIMENSION_STEP = 32
FL2VA_MAX_RESOLUTION = 16384
# 幀檔案大小上限（合約層防護；伺服器端權威）。
FL2VA_FRAME_MAX_BYTES = 50 * 1024 * 1024
# 圖像魔數（偽裝副檔名檢測）。既有 _validate_header（scene3d_exchange）僅覆蓋
# 3D 格式（glb/gltf），無圖像魔數工具——此處為圖像特定最小檢查（不重複造輪）。
_FL2VA_IMAGE_MAGICS: tuple[tuple[bytes, int], ...] = (
    (b"\x89PNG\r\n\x1a\n", 8),   # PNG
    (b"\xff\xd8\xff", 3),        # JPEG
)
_FL2VA_WEBP_RIFF = b"RIFF"
_FL2VA_WEBP_TAG = b"WEBP"
FL2VA_GRAPH_BASE_LIMITATION = (
    "FL2VA_GRAPH_BASE_REQUIRED: 輸出為**合約層**，不可直接提交 ComfyUI——完整圖需 "
    "SZD 基礎工作流 h3_basic_i2v.json（節點 133/134/135、clip 130、vae 121、"
    "CreateVideo 132 fps=24）＋adapt_h3_graph（comfy.py 同源）補丁式覆寫；"
    "LoadImage 需**絕對路徑**（伺服器 input/ 相對名由上傳層解析）；"
    "_upload_media 不處理 first/last（上傳層負責）；L5 真 GPU GATED NOT RUN")
FL2VA_REFERENCE_MEDIA_REJECTED = (
    "FL2VA_REFERENCE_MEDIA_REJECTED: MiniMaxH3ImageToVideo 節點無參考媒體槽位"
    "（實證 inputs=clip/vae/prompt/width/height/length/first_frame/last_frame）；"
    "FL2VA 拒絕參考圖像/音訊/視頻/驅動音訊（明確拒絕並回報，絕不靜默丟棄——D2）；"
    "參考媒體走 Ref2VA 路徑")
# FIX1(c)：D4 未接的未決風險——明列於回傳 unresolved_risks，誠實標缺。
FL2VA_UNRESOLVED_RISKS: tuple[str, ...] = (
    "D4 未接：build_h3_fl2va_workflow 尚無呼叫者、上傳層未處理 first/last；"
    "輸出為契約層，不可直接提交 ComfyUI（需 SZD 基礎圖＋adapt_h3_graph 補丁）",
    "L5 真 GPU／真 ComfyUI 驗證 GATED NOT RUN",
)

# FP180-A10（Chief 決策 b，2026-12-23）：prompt 驗證收緊——拒 NUL、零寬字元
# （U+200B/200C/200D/2060/FEFF）與超過 4000 字元；FL2VA 與 Ref2VA 共用。
# FP180-A10-FIX1（b）：與 A11 口徑對齊，另拒 bidi 控制字元（U+202A–202E、
# U+2066–2069、U+200E/200F）、C0 控制字元（tab／換行／回車除外）、DEL、
# C1 控制字元（含 U+0085）與軟連字號 U+00AD。
FL2VA_PROMPT_MAX_CHARS = 4000
_PROMPT_ALLOWED_CONTROLS = frozenset("\t\n\r")


def _is_forbidden_prompt_char(ch: str) -> bool:
    """FIX1(b)：單字元拒絕判定（逐碼位，測試逐字元鎖定）。"""
    code = ord(ch)
    if code < 0x20:  # C0（tab／換行／回車除外）
        return ch not in _PROMPT_ALLOWED_CONTROLS
    if code in (0x7F, 0x00AD):  # DEL、軟連字號
        return True
    if 0x80 <= code <= 0x9F:  # C1（含 U+0085）
        return True
    if 0x200B <= code <= 0x200F:  # 零寬（含 LRM/RLM）＋BOM 區段
        return True
    if 0x202A <= code <= 0x202E:  # bidi 嵌入/覆寫（LRE/RLE/PDF/LRO/RLO）
        return True
    if code == 0x2060:  # 零寬相連符
        return True
    if 0x2066 <= code <= 0x2069:  # bidi 隔離符（LRI/RLI/FSI/PDI）
        return True
    return code == 0xFEFF  # BOM


def _validate_prompt(prompt: Any, *, where: str) -> str:
    """prompt fail-closed 驗證（FL2VA／Ref2VA 共用；Chief 決策 b）。

    拒絕：非 str／空／純空白（既有行為保留）；NUL；零寬字元
    U+200B/200C/200D/2060/FEFF（含 BOM）；bidi 控制字元 U+202A–202E、
    U+2066–2069、U+200E/200F；C0 控制字元（tab／換行／回車除外）；DEL；
    C1 控制字元（含 U+0085）；軟連字號 U+00AD；長度 > FL2VA_PROMPT_MAX_CHARS。
    """
    if not isinstance(prompt, str) or not prompt.strip():
        raise ValueError("prompt 不可為空")
    if any(_is_forbidden_prompt_char(ch) for ch in prompt):
        raise ValueError(
            "PROMPT_FORBIDDEN_CHAR_REJECTED: prompt 含禁止控制/零寬/bidi 字元"
            "（NUL、U+200B–200F、U+202A–202E、U+2060、U+2066–2069、FEFF、C0/C1、"
            f"DEL、U+00AD）：{where}")
    if len(prompt) > FL2VA_PROMPT_MAX_CHARS:
        raise ValueError(
            f"PROMPT_TOO_LONG: prompt 長度 {len(prompt)} > 上限 "
            f"{FL2VA_PROMPT_MAX_CHARS}：{where}")
    return prompt


def _fl2va_role_names() -> tuple[str, ...]:
    """MediaReferenceRole 既有詞彙（schemas_media_references，不自創）。"""
    from typing import get_args
    from app.schemas_media_references import MediaReferenceRole
    return tuple(get_args(MediaReferenceRole))


def fl2va_length_frames(length_sec: int) -> int:
    """D1：length 換算——與基礎圖節點 134 運算式一致（24fps＋ceil 17k+5 對齊）。

    ``max(5, round(sec*24)) + (5 - raw % 17) % 17``；超過 362 幀訓練範圍
    fail-closed（ValueError）。薄函式（可單獨測試/突變驗證）。
    """
    if isinstance(length_sec, bool) or not isinstance(length_sec, int):
        raise ValueError("FL2VA_LENGTH_INVALID: length_sec 必為嚴格 int（拒 bool）")
    if not 1 <= length_sec <= 15:
        raise ValueError(
            f"FL2VA_LENGTH_RANGE: length_sec 必在 1–15（實得 {length_sec}）")
    raw = max(FL2VA_FRAME_OFFSET, round(length_sec * FL2VA_FPS))
    aligned = raw + (FL2VA_FRAME_OFFSET - raw % FL2VA_FRAME_MODULUS) \
        % FL2VA_FRAME_MODULUS
    if aligned > FL2VA_MAX_TRAIN_FRAMES:
        raise ValueError(
            f"FL2VA_LENGTH_BEYOND_TRAIN_RANGE: 對齊幀數 {aligned} > "
            f"訓練範圍 {FL2VA_MAX_TRAIN_FRAMES}")
    return aligned

# 真實本機節點／權重（來源：E:\ShuZhidaoyan\app\comfyui\ComfyUI\custom_nodes\
# ComfyUI-FeiHou-Easy-H3\nodes.py 的 NODE_CLASS_MAPPINGS 與 INPUT_TYPES，
# 以及 app\backend\h3_pipeline.py 的權重檔名）。不得編造。
H3_NODE_LOADER = "FeiHouEasyH3Loader"
H3_NODE_GENERATE = "FeiHouEasyH3"
H3_NODE_OUTPUT = "FeiHouEasyH3Output"
H3_NODE_PROMPT_PREVIEW = "FeiHouEasyH3PromptPreview"
H3_NODE_ATTENTION_PATCH = "MiniMaxH3MemoryEfficientSageAttentionPatch"
H3_NODE_SAMPLER_SELECT = "KSamplerSelect"
H3_NODE_SCHEDULER = "BasicScheduler"
H3_NODE_NOISE = "RandomNoise"
H3_NODE_GUIDER = "BasicGuider"
H3_NODE_SAMPLER = "SamplerCustomAdvanced"
H3_NODE_VAE_DECODE = "VAEDecode"
H3_NODE_VAE_DECODE_AUDIO = "VAEDecodeAudio"
H3_NODE_VIDEO_COMBINE = "VHS_VideoCombine"
# 本機 /object_info 的合法值（實機 #W578 回饋）：小寫 "none" 才是 FeiHouEasyH3Loader
# 的 second_*_model 選項之一；大寫 "NONE" 會被 prompt 驗證拒絕。
H3_NONE_MODEL = "none"
# VHS_VideoCombine 的 required 輸入（本機 object_info：loop_count 為必填）。
H3_VIDEO_COMBINE_LOOP_COUNT = 0
# prompt_optimizer_provider 的合法值（本機 object_info）；空字串非合法選項。
H3_PROMPT_OPTIMIZER_PROVIDER = "local/Florence-2-base-ft"

H3_WEIGHTS = {
    "fl2va_model": "minimax/minimax_h3_hybrid_fl2va_ref2va_b25-49-int8.safetensors",
    "ref2va_model": "minimax/minimax_h3_hybrid_fl2va_ref2va_b25-49-int8.safetensors",
    "text_encoder": "qwen3vl_32b_minimax_h3_nvfp4_awq.safetensors",
    "video_vae": "minimax_h3_video_vae_int8_convrot.safetensors",
    "audio_vae": "minimax_h3_audio_vae_fp32.safetensors",
    "clip_type": "minimax",
}
H3_RESOLUTIONS = {"480P": (864, 480), "720P": (1280, 720)}
H3_ASPECTS = ("16:9", "9:16", "1:1", "4:3", "3:4", "21:9")
H3_REF_IMAGE_SHORT_EDGES = ("match", "480", "544", "640", "736", "768", "832", "928", "1024", "1088")
# FeiHou Easy H3 以 media_N / media_type_N 傳遞已上傳的參考媒體（embedded gallery）。
H3_MEDIA_IMAGE = "image"
H3_MEDIA_AUDIO = "audio"
H3_MEDIA_VIDEO = "video"
# 上傳子目錄：ComfyUI input/ 之下，回傳相對路徑為 "<subfolder>/<name>"。
H3_UPLOAD_SUBFOLDER = "filmprint-h3"


def _probe_media_seconds(path: Path, *, ffprobe: str = "ffprobe") -> float | None:
    """以 ffprobe 讀媒體時長；不可用或缺工具時回 None（呼叫端 fail-closed）。"""
    executable = shutil.which(ffprobe)
    if executable is None or not path.is_file():
        return None
    command = [executable, "-v", "error", "-show_entries", "format=duration",
               "-of", "json", str(path)]
    try:
        completed = subprocess.run(command, capture_output=True, text=True, timeout=60,
                                   encoding="utf-8")
    except (OSError, subprocess.SubprocessError):
        return None
    if completed.returncode != 0:
        return None
    try:
        payload = json.loads(completed.stdout or "{}")
        return float(payload["format"]["duration"])
    except (json.JSONDecodeError, KeyError, TypeError, ValueError):
        return None


def _extract_media_value(entry: Any, kind: str) -> Any:
    """从 dict／(slot, value) pair／纯值中取出媒体路径值（去重抽取，FP180-A1-FIX1）。"""
    if isinstance(entry, dict):
        return entry.get("url") or entry.get("path") or entry.get(kind)
    if isinstance(entry, (list, tuple)) and len(entry) == 2:
        return entry[1]
    return entry


def normalize_h3_ref2va_references(reference_images: Any, *,
                                   max_count: int | None = None,
                                   ) -> tuple[tuple[int, str], ...]:
    """正規化參考圖：(slot, path/url)；去重、slot 缺號依序補（P1-2）。

    ``max_count=None``（legacy 語意，向後兼容）：截断於
    ``H3_REF2VA_MAX_REF_IMAGES``。``max_count=N``：去重後超過 N 即
    ``ValueError`` fail-closed（絕不默默截断）。
    """
    if reference_images is None:
        return ()
    if isinstance(reference_images, (str, bytes)):
        reference_images = [reference_images]
    out: list[tuple[int, str]] = []
    seen: set[str] = set()
    for index, entry in enumerate(reference_images):
        slot = entry.get("slot") if isinstance(entry, dict) else (
            entry[0] if isinstance(entry, (list, tuple)) and len(entry) == 2 else None)
        value = _extract_media_value(entry, "image")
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
    if max_count is not None and len(out) > max_count:
        raise ValueError(
            f"參考圖超過上限 {max_count}（去重後實得 {len(out)}）；"
            "fail-closed 拒止，絕不默默截断")
    limit = H3_REF2VA_MAX_REF_IMAGES if max_count is None else max_count
    out.sort(key=lambda item: item[0])
    return tuple(out[:limit])


def h3_ref2va_task_type(*, has_references: bool, tail_first: bool, audio: Any = None) -> str:
    """I2VA（以上一段尾幀開場）／Ref2VA（有參考圖或音訊）／T2VA。"""
    if tail_first:
        return "I2VA"
    if has_references or audio:
        return "Ref2VA"
    return "T2VA"


def _normalize_media_paths(entries: Any, *, max_count: int, kind: str) -> list[str]:
    """正規化一類參考媒體路徑：嚴格上限，超過即 fail-closed（絕不默默截斷）。"""
    if entries is None:
        return []
    if isinstance(entries, (str, bytes)):
        entries = [entries]
    if not isinstance(entries, (list, tuple)):
        raise ValueError(f"{kind} 必為序列")
    out: list[str] = []
    seen: set[str] = set()
    for index, entry in enumerate(entries):
        value = _extract_media_value(entry, kind)
        if not isinstance(value, str) or not value.strip():
            raise ValueError(f"{kind} #{index} 缺少有效路徑")
        value = value.strip()
        if value in seen:
            continue
        seen.add(value)
        out.append(value)
    if len(out) > max_count:
        raise ValueError(
            f"{kind} 超過上限 {max_count}（實得 {len(out)}）；"
            "官方模型規格為硬上限，fail-closed 拒止，絕不默默丟資料")
    return out


def normalize_h3_ref2va_media(
    *,
    reference_images: Any = (),
    reference_audios: Any = (),
    reference_videos: Any = (),
    audio: Any = None,
    tail_frame: Any = None,
) -> dict[str, Any]:
    """FP180-A1：嚴格 9 圖／3 參考音訊／3 參考視頻＋混合最多 12 的正規化。

    回傳 dict：``images``（slot, path）tuple、``reference_audios``、
    ``reference_videos``、``drive_audio``、``tail_frame``、``total``、
    ``dedup_note``。任一上限超過（**含尾幀**，B1）即 ``ValueError``
    fail-closed；``total`` 等於圖內實際媒體數。
    """
    images = normalize_h3_ref2va_references(
        reference_images, max_count=H3_REF2VA_MAX_REF_IMAGES)
    ref_audios = _normalize_media_paths(
        reference_audios, max_count=H3_REF2VA_MAX_REFERENCE_AUDIOS,
        kind="reference_audios")
    ref_videos = _normalize_media_paths(
        reference_videos, max_count=H3_REF2VA_MAX_REFERENCE_VIDEOS,
        kind="reference_videos")
    drive = None
    if audio is not None:
        raw = _extract_media_value(audio, "audio")
        if not isinstance(raw, str) or not raw.strip():
            raise ValueError("drive audio 缺少有效路徑或型別非法")
        drive = raw.strip()
    # B2：驅動音訊與參考音訊同一路徑 → 依既有去重語意（首次出現優先）僅
    # 保留一個參考音訊槽，並誠實標記（不默默丟資料、不加 Duplicate 槽）。
    dedup_note: str | None = None
    if drive is not None and drive in ref_audios:
        dedup_note = H3_DRIVE_AUDIO_DEDUPED
        drive = None
    # B1：尾幀計入混合上限（tail_first 時尾幀也是媒體槽之一）。
    tail = None
    if tail_frame is not None:
        raw = _extract_media_value(tail_frame, "image")
        if not isinstance(raw, str) or not raw.strip():
            raise ValueError("tail_frame 缺少有效路徑或型別非法")
        tail = raw.strip()
    total = (len(images) + len(ref_audios) + len(ref_videos)
             + (1 if drive else 0) + (1 if tail else 0))
    if total > H3_REF2VA_MAX_TOTAL_MEDIA:
        raise ValueError(
            f"混合媒體總數超過上限 {H3_REF2VA_MAX_TOTAL_MEDIA}"
            f"（實得 {total}，含尾幀）；官方模型規格為硬上限，fail-closed 拒止")
    return {
        "images": images,
        "reference_audios": ref_audios,
        "reference_videos": ref_videos,
        "drive_audio": drive,
        "tail_frame": tail,
        "total": total,
        "dedup_note": dedup_note,
    }


def _validate_fl2va_frame(raw: Any, name: str, *,
                          allowed_root: Any,
                          max_bytes: int = FL2VA_FRAME_MAX_BYTES) -> str:
    """FP180-A10（FIX1 D6）：FL2VA 幀檔案 fail-closed 驗證。

    缺檔／目錄／0 位元組／_bad 副檔名／**偽裝副檔名（魔術位元組）**／
    **過大檔**／**allowed_root 外路徑**。allowed_root 路徑安全复用既有
    ``scene3d_exchange._validate_safe_path``（A8 工具，不另造輪）；图像魔数为
    最小新增（既有 _validate_header 仅 3D 格式）。

    FIX1(a) 順序鐵律：**根檢查第一**——相對路徑一律以 allowed_root 解析
    （``_validate_safe_path`` 語意），之後存在/目錄/副檔名/大小/魔數一律用
    「驗證後解析路徑」，回傳亦為解析路徑（不得用 CWD、不得回傳原字串）；
    根外錯誤訊息不洩漏存在性/大小/完整路徑。allowed_root 必填（FIX1(c)）。
    """
    value = _extract_media_value(raw, "image")
    if not isinstance(value, str) or not value.strip():
        raise ValueError(f"{name} 缺少有效路徑或型別非法")
    if isinstance(max_bytes, bool) or not isinstance(max_bytes, int) \
            or max_bytes <= 0:
        raise ValueError(f"{name} max_bytes 必為正整數")
    # 根檢查第一：相對路徑以 root 解析；拒絕訊息不含路徑/存在性/大小。
    try:
        from app.services.scene3d_exchange import _validate_safe_path
        path = _validate_safe_path(value.strip(), allowed_root)
    except Exception as exc:  # Scene3DExchangeError 等 → 统一 ValueError
        raise ValueError(
            f"FL2VA_UNSAFE_PATH: {name} 路徑不安全或不在 allowed_root 內") from exc
    if not path.exists():
        raise ValueError(f"FL2VA_FRAME_MISSING: {name} 檔案不存在：{path}")
    if path.is_dir():
        raise ValueError(f"FL2VA_FRAME_NOT_FILE: {name} 為目錄非檔案：{path}")
    if path.suffix.lower() not in FL2VA_FRAME_EXTENSIONS:
        raise ValueError(
            f"FL2VA_FRAME_BAD_EXT: {name} 副檔名不支持（允许 "
            f"{sorted(FL2VA_FRAME_EXTENSIONS)}）：{path.suffix!r}")
    size = path.stat().st_size
    if size <= 0:
        raise ValueError(f"FL2VA_FRAME_EMPTY: {name} 為 0 位元組：{path}")
    if size > max_bytes:
        raise ValueError(
            f"FL2VA_FRAME_TOO_LARGE: {name} {size} > {max_bytes} 位元組：{path}")
    # 魔術位元組（偽裝 .png 的文字檔等）
    with path.open("rb") as fh:
        head = fh.read(12)
    ext = path.suffix.lower()
    if ext in (".png",):
        magic_ok = head.startswith(_FL2VA_IMAGE_MAGICS[0][0])
    elif ext in (".jpg", ".jpeg"):
        magic_ok = head.startswith(_FL2VA_IMAGE_MAGICS[1][0])
    elif ext == ".webp":
        magic_ok = (head.startswith(_FL2VA_WEBP_RIFF)
                    and head[8:12] == _FL2VA_WEBP_TAG)
    else:  # pragma: no cover - ext 已白名單
        magic_ok = False
    if not magic_ok:
        raise ValueError(
            f"FL2VA_FRAME_BAD_MAGIC: {name} 魔術位元組與副檔名不符"
            f"（偽裝檔案）：{path}")
    return str(path)


def build_h3_fl2va_workflow(
    *,
    prompt: str,
    first_frame: Any = None,
    last_frame: Any = None,
    reference_images: Any = (),
    reference_audios: Any = (),
    reference_videos: Any = (),
    audio: Any = None,
    tail_frame: Any = None,
    allowed_root: Any,
    width: int = 864,
    height: int = 480,
    length_sec: int = 6,
) -> Dict[str, Any]:
    """FP180-A10（FIX1）：FL2VA 首/尾幀→影片**契約層**构建（不啟動 ComfyUI、不碰 GPU）。

    D4 誠實聲明：**輸出為合約層，不可直接提交 ComfyUI**——完整圖需 SZD 基礎工作流
    h3_basic_i2v.json（節點 133/134/135、clip 130、vae 121、CreateVideo 132 fps=24）
    ＋adapt_h3_graph 補丁式覆寫；**LoadImage 為絕對路徑**（伺服器 input/ 相對名由
    上傳層解析）；**_upload_media 不處理 first/last**（上傳層負責）。

    模式（comfy.py:611-644 語意）：first_frame／last_frame／first_last；
    與 tail_frame **互斥**。D1：length 以 24fps＋ceil 17k+5 對齊（與基礎圖節點 134
    運算式一致；>362 幀訓練範圍 fail-closed）。D2：參考媒體**明確拒絕**（節點無
    參考槽位——絕不靜默丟棄）。D6：幀檔案 fail-closed（缺檔/0 位元組/目錄/副檔名/
    魔術位元組/過大/allowed_root）；width/height 必為 32 倍數（節點 step=32）。

    allowed_root（FIX1(c)，必填無預設）：呼叫端必須固定傳入幀根；未傳
    ``TypeError``、傳 None/空值 → ``FL2VA_UNSAFE_PATH``。根檢查排在存在/目錄/
    副檔名/大小/魔數之前，相對路徑以 root 解析、回傳驗證後解析路徑
    （复用 scene3d_exchange._validate_safe_path，A8 工具）；測試見
    backend/tests/test_fp180_a10_fl2va.py。
    """
    if tail_frame is not None:
        raise ValueError(
            "FL2VA_TAIL_FRAME_EXCLUSIVE: FL2VA 與 tail_frame 互斥"
            "（tail_frame 為 Ref2VA 語意；FL2VA 用 first/last frame）")
    _validate_prompt(prompt, where="build_h3_fl2va_workflow")
    if first_frame is None and last_frame is None:
        raise ValueError("FL2VA_FRAME_REQUIRED: first_frame／last_frame 至少其一")
    # D2：參考媒體明確拒絕（節點無參考槽位；絕不靜默丟棄）。
    if (bool(reference_images) or bool(reference_audios)
            or bool(reference_videos) or audio is not None):
        raise ValueError(FL2VA_REFERENCE_MEDIA_REJECTED)
    # D6：width/height 節點約束（min=32、step=32；max 伺服器權威）。
    for dim_name, dim in (("width", width), ("height", height)):
        if isinstance(dim, bool) or not isinstance(dim, int):
            raise ValueError(
                f"FL2VA_DIMENSION_INVALID: {dim_name} 必為嚴格 int（拒 bool）")
        if (dim < FL2VA_MIN_DIMENSION
                or dim % FL2VA_DIMENSION_STEP != 0
                or dim > FL2VA_MAX_RESOLUTION):
            raise ValueError(
                f"FL2VA_DIMENSION_INVALID: {dim_name} {dim} 必 ≥"
                f"{FL2VA_MIN_DIMENSION} 且為 {FL2VA_DIMENSION_STEP} 倍數且 ≤"
                f"{FL2VA_MAX_RESOLUTION}")
    # D1：length 24fps＋ceil 17k+5（節點 134 運算式；>362 幀 fail-closed）。
    length_frames = fl2va_length_frames(length_sec)
    first = _validate_fl2va_frame(first_frame, "first_frame",
                                  allowed_root=allowed_root) \
        if first_frame is not None else None
    last = _validate_fl2va_frame(last_frame, "last_frame",
                                 allowed_root=allowed_root) \
        if last_frame is not None else None
    if first is not None and last is not None:
        mode = "first_last"
    elif first is not None:
        mode = "first_frame"
    else:
        mode = "last_frame"

    limitations: list[str] = [FL2VA_GRAPH_BASE_LIMITATION]

    # 節點接線契約（镜像 comfy.py:611-644；不假造——僅 first_frame/last_frame 槽）。
    nodes: dict[str, dict[str, Any]] = {
        "133": {"class_type": "MiniMaxH3ImageToVideo", "inputs": {
            "prompt": prompt.strip(),
            "width": width,
            "height": height,
            "length": length_frames,  # D1：24fps＋17k+5（節點 134 運算式）
        }},
    }
    if mode in ("first_frame", "first_last"):
        nodes["900"] = {"class_type": "LoadImage",
                        "inputs": {"image": first}}
        nodes["133"]["inputs"]["first_frame"] = ["900", 0]
    if mode == "last_frame":
        # comfy.py:636-637：last_frame 模式以 first_loader（900）接 last_frame。
        nodes["900"] = {"class_type": "LoadImage", "inputs": {"image": last}}
        nodes["133"]["inputs"]["last_frame"] = ["900", 0]
    elif mode == "first_last":
        # comfy.py:639-643：first_last 另建節點 901 接 last_frame。
        nodes["901"] = {"class_type": "LoadImage", "inputs": {"image": last}}
        nodes["133"]["inputs"]["last_frame"] = ["901", 0]

    roles = _fl2va_role_names()
    if "first_frame" not in roles or "last_frame" not in roles:
        raise ValueError("FL2VA_ROLE_VOCAB: MediaReferenceRole 詞彙缺 first/last（上游变更）")
    wired_slots = sum(1 for n in nodes.values() if n["class_type"] == "LoadImage")
    frame_count = (1 if first else 0) + (1 if last else 0)
    return {
        "prompt": prompt.strip(),
        "task_type": "FL2VA",
        "mode": mode,
        "nodes": nodes,
        "limitations": limitations,
        "unresolved_risks": list(FL2VA_UNRESOLVED_RISKS),
        "media_semantics": {
            "first_frame": {"role": "first_frame", "path": first},
            "last_frame": {"role": "last_frame", "path": last},
            # D2：僅幀（參考媒體明確拒絕）；幀 ≤2 ≤12 結構性保證。
            "total_media": frame_count,
            "wired_graph_slots": wired_slots,
            "caps": {
                "fl2va_modes": FL2VA_MODES,
                "max_frames": 2,
                "total_cap": H3_REF2VA_MAX_TOTAL_MEDIA,
                "fps": FL2VA_FPS,
                "frame_alignment": "17k+5",
                "max_train_frames": FL2VA_MAX_TRAIN_FRAMES,
                "length_range_sec": [1, 15],
                "dimension_step": FL2VA_DIMENSION_STEP,
                "frame_max_bytes": FL2VA_FRAME_MAX_BYTES,
            },
        },
    }


def _check_audio_durations(
    audios: list[str],
    *,
    probe: Any = None,
) -> tuple[bool, list[str]]:
    """音訊時長驗證（每段 2–15 秒、總計 ≤15 秒）。

    回傳 (verified, limitations)。probe 不可用 → verified=False 且
    limitations 带 ``H3_AUDIO_DURATION_UNVERIFIED``（誠實標缺，不假造）。
    """
    probe = probe or _probe_media_seconds
    limitations: list[str] = []
    verified = True
    total = 0.0
    for path in audios:
        seconds = probe(Path(path))
        if seconds is None:
            verified = False
            if H3_AUDIO_DURATION_UNVERIFIED not in limitations:
                limitations.append(H3_AUDIO_DURATION_UNVERIFIED)
            continue
        lo, hi = H3_REF2VA_AUDIO_SEGMENT_RANGE
        if not lo <= seconds <= hi:
            raise ValueError(
                f"音訊段時長 {seconds:.2f}s 超出官方規格 {lo}–{hi}s：{path}")
        total += seconds
    if verified and total > H3_REF2VA_AUDIO_TOTAL_MAX_SEC:
        raise ValueError(
            f"總音訊時長 {total:.2f}s 超出官方上限 "
            f"{H3_REF2VA_AUDIO_TOTAL_MAX_SEC}s")
    return verified, limitations


def build_h3_ref2va_workflow(
    *,
    prompt: str,
    reference_images: Any = (),
    reference_audios: Any = (),
    reference_videos: Any = (),
    audio: Any = None,
    tail_first: bool = False,
    tail_frame: Any = None,
    first_frame: Any = None,
    last_frame: Any = None,
    previous_latent: Any = None,
    width: int | None = None,
    height: int | None = None,
    duration_sec: float = 6,
    fps: float = 24,
    seed: int = 1247,
    steps: int = 20,
    resolution: str = "480P",
    aspect_ratio: str = "16:9",
    ref_image_size: str = "match",
    filename_prefix: str = "filmprint/ref2va",
    save_latent_prefix: str | None = None,
    clip_index: int | None = None,
) -> dict[str, Any]:
    """建立可被真實 ComfyUI ``POST /prompt`` 接受的 H3 Ref2VA API 格式圖。

    所有 class_type、輸入欄位、節點回傳槽序與權重檔名皆對齊本機
    ``ComfyUI-FeiHou-Easy-H3``（nodes.py）與 ``h3_pipeline.py``；參考圖／音訊
    走 FeiHouEasyH3 的 ``media_N``／``media_type_N`` embedded gallery 傳遞。

    ``previous_latent``（長篇接力的 latent 銜接）目前**不支援**：本函式只產生
    單段獨立圖，傳入即 ``ValueError`` fail-closed，絕不拼出半套銜接節點。
    """
    if previous_latent is not None:
        raise ValueError(
            "PREVIOUS_LATENT_UNSUPPORTED: 單段 Ref2VA 圖不含 Motion-Context 銜接節點，"
            "拒絕拼出半套鏈段圖；請改由鏈段流程另外提供") from None
    _validate_prompt(prompt, where="build_h3_ref2va_workflow")
    # FP180-A10（FIX1 D3 更正）：Ref2VA 不得接 first/last 固定關鍵幀。依據＝上游
    # MiniMaxH3ReferenceToVideo 節點 schema **本無 first/last 槽**（實證：inputs=
    # clip/vae/audio_vae/prompt/width/height/length/ref_image_size/ref_images/ref_
    # videos/...）；comfy.py:371-373 之 pop 屬 **AudioConditioningT8 帶貨路徑**
    # （VHS_LoadVideo/LoadAudio「带货参考配音」上下文），非上游節點語意——拒止
    # 保留（defensive）。first/last 屬 FL2VA——走 build_h3_fl2va_workflow。
    if first_frame is not None or last_frame is not None:
        raise ValueError(
            "FL2VA_NOT_ALLOWED_IN_REF2VA: Ref2VA 不得接 first_frame／last_frame"
            "（comfy.py:371-373 pop 語意）；first/last 屬 FL2VA 路徑")
    # FP180-A1：嚴格 9 圖／3 參考音訊／3 參考視頻＋混合 ≤12（fail-closed）。
    # B1：尾幀（tail_first 時）計入混合上限；B2：驅動音訊與參考音訊去重。
    media_spec = normalize_h3_ref2va_media(
        reference_images=reference_images, reference_audios=reference_audios,
        reference_videos=reference_videos, audio=audio,
        tail_frame=tail_frame if tail_first else None)
    refs = media_spec["images"]
    ref_audios = media_spec["reference_audios"]
    ref_videos = media_spec["reference_videos"]
    drive_audio = media_spec["drive_audio"]
    limitations: list[str] = [H3_UNIFIED_GALLERY_LIMITATION]
    if media_spec["dedup_note"]:
        limitations.append(media_spec["dedup_note"])
    all_audio = list(ref_audios) + ([drive_audio] if drive_audio else [])
    _, duration_limitations = _check_audio_durations(all_audio)
    limitations.extend(duration_limitations)
    if resolution not in H3_RESOLUTIONS:
        raise ValueError(f"resolution 必須為 {sorted(H3_RESOLUTIONS)}")
    if aspect_ratio not in H3_ASPECTS:
        raise ValueError(f"aspect_ratio 必須為 {H3_ASPECTS}")
    if ref_image_size not in H3_REF_IMAGE_SHORT_EDGES:
        raise ValueError(f"ref_image_size 必須為 {H3_REF_IMAGE_SHORT_EDGES}")
    if not H3_REF2VA_DURATION_RANGE[0] <= duration_sec <= H3_REF2VA_DURATION_RANGE[1]:
        raise ValueError(f"duration_sec 必須介於 {H3_REF2VA_DURATION_RANGE[0]}–{H3_REF2VA_DURATION_RANGE[1]}")
    if tail_first and not tail_frame:
        raise ValueError("tail_first 需要 tail_frame（上一段真實尾幀）")
    default_width, default_height = H3_RESOLUTIONS[resolution]
    width = int(width or default_width)
    height = int(height or default_height)

    # 槽位順序：參考圖 → 參考音訊 → 參考視頻 → 尾幀（tail_first）→ 驅動音訊。
    # media_type 實測合法值（nodes.py：image/video/audio）；驅動音訊與參考音訊
    # 在 flat gallery 中同為 audio 槽——語意區分記錄於 media_semantics（不假造）。
    media: dict[str, str] = {}
    media_types: dict[str, str] = {}
    media_index = 1
    for slot, value in refs:
        media[f"media_{media_index}"] = value
        media_types[f"media_type_{media_index}"] = H3_MEDIA_IMAGE
        media_index += 1
    for value in ref_audios:
        media[f"media_{media_index}"] = value
        media_types[f"media_type_{media_index}"] = H3_MEDIA_AUDIO
        media_index += 1
    for value in ref_videos:
        media[f"media_{media_index}"] = value
        media_types[f"media_type_{media_index}"] = H3_MEDIA_VIDEO
        media_index += 1
    if tail_first and tail_frame:
        media[f"media_{media_index}"] = str(tail_frame)
        media_types[f"media_type_{media_index}"] = H3_MEDIA_IMAGE
        media_index += 1
    if drive_audio:
        media[f"media_{media_index}"] = drive_audio
        media_types[f"media_type_{media_index}"] = H3_MEDIA_AUDIO

    task_type = h3_ref2va_task_type(
        has_references=bool(refs) or bool(ref_audios) or bool(ref_videos),
        tail_first=tail_first, audio=drive_audio)
    nodes: dict[str, dict[str, Any]] = {
        "1": {"class_type": H3_NODE_LOADER, "inputs": {
            "fl2va_model": H3_WEIGHTS["fl2va_model"],
            "ref2va_model": H3_WEIGHTS["ref2va_model"],
            "text_encoder": H3_WEIGHTS["text_encoder"],
            "video_vae": H3_WEIGHTS["video_vae"],
            "audio_vae": H3_WEIGHTS["audio_vae"],
            "custom_second_sampling_models": False,
            "second_fl2va_model": H3_NONE_MODEL,
            "second_ref2va_model": H3_NONE_MODEL,
            "second_sampling_use_lora": True}},
        # FeiHouEasyH3 輸出 MODEL(slot 0) → Sage patch → scheduler 與 guider。
        "2": {"class_type": H3_NODE_ATTENTION_PATCH, "inputs": {"model": ["3", 0]}},
        "3": {"class_type": H3_NODE_GENERATE, "inputs": {
            "h3_bundle": ["1", 0],
            "mode": "reference",
            "prompt": prompt,
            "resolution": resolution,
            "aspect_ratio": aspect_ratio,
            "width": width, "height": height,
            "audio_duration_auto": "off",
            "seconds": float(duration_sec),
            "advanced": False,
            "fps": float(fps),
            "keyframe_role": "first",
            "ref_image_size": ref_image_size,
            "reference_mention_mode": "index",
            "prompt_optimizer_enabled": False,
            "prompt_optimizer_provider": H3_PROMPT_OPTIMIZER_PROVIDER,
            "prompt_optimizer_scene_guide": "none",
            "force_offload": False,
            "low_vram_streamed_attention": False,
            "reference_text_only": False,
            **media, **media_types}},
        "4": {"class_type": H3_NODE_OUTPUT, "inputs": {"h3_context": ["3", 2]}},
        "5": {"class_type": H3_NODE_SAMPLER_SELECT, "inputs": {"sampler_name": "euler"}},
        # scheduler 與 guider 都吃 Sage patch 的真 MODEL 輸出，不接 FeiHouEasyH3。
        "6": {"class_type": H3_NODE_SCHEDULER, "inputs": {
            "model": ["2", 0], "scheduler": "normal", "steps": int(steps), "denoise": 1.0}},
        # RandomNoise 只接受 noise_seed（真節目錄無 model 輸入）。
        "7": {"class_type": H3_NODE_NOISE, "inputs": {"noise_seed": int(seed)}},
        "8": {"class_type": H3_NODE_GUIDER, "inputs": {"model": ["2", 0], "conditioning": ["4", 0]}},
        "9": {"class_type": H3_NODE_SAMPLER, "inputs": {
            "noise": ["7", 0], "guider": ["8", 0], "sampler": ["5", 0],
            "sigmas": ["6", 0], "latent_image": ["4", 1]}},
        # SamplerCustomAdvanced: output=slot0（影片用）、denoised_output=slot1（音訊用）。
        "10": {"class_type": H3_NODE_VAE_DECODE, "inputs": {"samples": ["9", 0], "vae": ["4", 2]}},
        "11": {"class_type": H3_NODE_VAE_DECODE_AUDIO, "inputs": {"samples": ["9", 1], "vae": ["4", 3]}},
        "12": {"class_type": H3_NODE_VIDEO_COMBINE, "inputs": {
            "images": ["10", 0], "audio": ["11", 0], "frame_rate": float(fps),
            "loop_count": H3_VIDEO_COMBINE_LOOP_COUNT,
            "filename_prefix": filename_prefix, "format": "video/h264-mp4",
            "pingpong": False, "save_output": True, "save_metadata": True,
            "trim_to_audio": False, "pix_fmt": "yuv420p", "crf": 20}},
        "13": {"class_type": H3_NODE_PROMPT_PREVIEW, "inputs": {"text": ["4", 5]}},
    }
    nodes = _prune_orphans(nodes)
    return {
        "prompt": prompt,
        "task_type": task_type,
        "nodes": nodes,
        # FP180-A1 誠實標缺：不支援／無法驗證之能力明確記錄，絕不假造。
        "limitations": limitations,
        "media_semantics": {
            "reference_images": [value for _slot, value in refs],
            "reference_audios": ref_audios,
            "reference_videos": ref_videos,
            "drive_audio": drive_audio,
            "tail_frame": media_spec["tail_frame"],
            "total_media": media_spec["total"],  # B1：等於圖內實際媒體數（含尾幀）
            "caps": {
                "images": H3_REF2VA_MAX_REF_IMAGES,
                "reference_audios": H3_REF2VA_MAX_REFERENCE_AUDIOS,
                "reference_videos": H3_REF2VA_MAX_REFERENCE_VIDEOS,
                "total": H3_REF2VA_MAX_TOTAL_MEDIA,
            },
        },
    }


def _prune_orphans(nodes: dict[str, dict[str, Any]]) -> dict[str, dict[str, Any]]:
    """移除無法從輸出節點（VAEDecode/VAEDecodeAudio/Preview）抵達的孤節點。

    ComfyUI 仍會執行孤立節點；送出孤節點等於送一顆不定時炸彈，因此這裡
    以輸出端反向 BFS 只保留真正參與產出的節點。
    """
    outputish = {H3_NODE_VAE_DECODE, H3_NODE_VAE_DECODE_AUDIO, H3_NODE_VIDEO_COMBINE,
                 H3_NODE_PROMPT_PREVIEW, "SaveImage", "SaveAudio"}
    keep: set[str] = set()
    stack = [node_id for node_id, node in nodes.items() if node.get("class_type") in outputish]
    keep.update(stack)
    while stack:
        current = stack.pop()
        for key, value in (nodes.get(current) or {}).get("inputs", {}).items():
            if isinstance(value, list) and len(value) == 2 and isinstance(value[0], str):
                source = value[0]
                if source in nodes and source not in keep:
                    keep.add(source)
                    stack.append(source)
    return {node_id: node for node_id, node in nodes.items() if node_id in keep}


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
        resolution, aspect, ref_edge = (str(defaults.get("resolution", "480P")),
                                        str(defaults.get("aspect_ratio", "16:9")),
                                        str(defaults.get("ref_image_size", "match")))
        return build_h3_ref2va_workflow(
            prompt=params["prompt"],
            reference_images=params.get("reference_images"),
            audio=params.get("audio"),
            tail_first=bool(params.get("tail_first", False)),
            tail_frame=params.get("tail_frame"),
            width=params.get("width"),
            height=params.get("height"),
            duration_sec=float(params.get("duration_sec", defaults.get("duration_sec", 6))),
            fps=float(params.get("fps", defaults.get("fps", 24))),
            seed=int(params.get("seed", defaults.get("seed", 1247))),
            steps=int(params.get("inference_steps", 20)),
            resolution=resolution,
            aspect_ratio=aspect,
            ref_image_size=ref_edge,
            filename_prefix=str(params.get("filename_prefix", "filmprint/ref2va")),
        )

    async def _upload_media(self, client, params: dict[str, Any]) -> dict[str, Any]:
        """把參考圖／尾幀／音訊上傳到 ComfyUI input/ 並換成回傳的相對路徑。

    - 一律走 ``/upload/image``（本機唯一可用的媒體上傳端點），回傳值為
      ComfyUI 給的 ``{name, subfolder, type}``；帶子目錄時組成
      ``subfolder/name`` 相對路徑（對應 ``LoadImage`` annotated 名稱）。
    - 上傳失敗（HTTP 4xx/5xx／回傳缺 name）→ 直接拋出，**禁止提交**半套圖。
    - 音訊會額外核對時長（ffprobe）：讀不到或 <=0 → fail-closed 拒絕，
      避免無聲道／空殼音訊被當成驅動音訊送出。
    """
        result = dict(params)
        uploaded: list[str] = []
        for value in params.get("reference_images") or []:
            if re.match(r"^https?://", str(value)):
                uploaded.append(value)
                continue
            path = Path(value)
            if not path.is_file():
                raise ValueError(f"UPLOAD_FAILED: 參考圖不存在 {value}")
            uploaded.append(await client.upload_image(
                path.read_bytes(), path.name, subfolder=H3_UPLOAD_SUBFOLDER, overwrite=True))
        result["reference_images"] = uploaded

        if params.get("tail_frame") is not None:
            value = str(params["tail_frame"])
            if not re.match(r"^https?://", value):
                path = Path(value)
                if not path.is_file():
                    raise ValueError(f"UPLOAD_FAILED: 尾幀不存在 {value}")
                result["tail_frame"] = await client.upload_image(
                    path.read_bytes(), path.name, subfolder=H3_UPLOAD_SUBFOLDER, overwrite=True)

        audio = params.get("audio")
        if audio and not re.match(r"^https?://", str(audio)):
            path = Path(audio)
            if not path.is_file():
                raise ValueError(f"UPLOAD_FAILED: 音訊不存在 {audio}")
            seconds = _probe_media_seconds(path)
            if seconds is None or seconds <= 0.0:
                raise ValueError(f"UNREADABLE_AUDIO: 無法取得音訊時長 {audio}")
            relative = await client.upload_image(
                path.read_bytes(), path.name, subfolder=H3_UPLOAD_SUBFOLDER, overwrite=True)
            result["audio"] = relative
            result["audio_seconds"] = round(seconds, 3)
        return result

    async def submit_generation(self, ctx: EngineContext, request: ProviderRequest) -> ProviderSubmission:
        from app.services.comfyui.client import ComfyUIClient

        params = self.prepare_generation_parameters(ctx.manifest, dict(request.parameters))
        client = ComfyUIClient(ctx.runtime.origin(ctx.manifest, ctx.profile))
        await client.system_stats()  # fail-closed：Runtime 不可達即拋錯
        params = await self._upload_media(client, params)
        workflow = self.build_workflow(ctx.manifest, params)
        prompt_id = f"h3-ref2va-{request.operation_id or 'op'}"[:64]
        await client.submit_prompt(workflow["nodes"], prompt_id=prompt_id,
                                   client_id="filmprint-engine-admin")
        generate_inputs = workflow["nodes"]["3"]["inputs"]
        media_count = sum(1 for key in generate_inputs if key.startswith("media_")
                          and not key.startswith("media_type_"))
        return ProviderSubmission(status="queued", provider_task_id=prompt_id,
                                  metadata={"task_type": workflow["task_type"],
                                            "reference_count": len(params.get("reference_images", [])),
                                            "media_count": media_count,
                                            "audio": bool(params.get("audio")),
                                            "audio_seconds": params.get("audio_seconds"),
                                            "resolution": generate_inputs["resolution"],
                                            "seconds": generate_inputs["seconds"]})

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
