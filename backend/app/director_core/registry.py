"""KNIFE 01-D Module Registry：16 個導演引擎 → 既有模組對照（唯讀）。

- 這張表是「現況盤點」，不是新框架：每個引擎只記錄既有模組路徑、處置狀態與能力。
- 16 引擎的切法來自 KNIFE00 ``PROPOSED_DIRECTOR_ARCHITECTURE.md``，屬假設（KNIFE_01_PLAN §0）。
- ``Engine Router`` 這一列另外「唯讀聚合」既有 ``services.engines.registry.EngineRegistry``，
  不複製其內容；取得 registry 的方式可注入，測試不需載入真實 Manifest。
"""
from __future__ import annotations

from dataclasses import asdict, dataclass
from enum import Enum
from typing import Any, Callable, Optional


class ModuleStatus(str, Enum):
    REUSE = "REUSE"      # 既有模組已涵蓋
    EXTEND = "EXTEND"    # 既有模組可用，但缺能力（見 missing）
    MISSING = "MISSING"  # 沒有既有模組


@dataclass(frozen=True)
class ModuleEntry:
    key: str
    name: str
    status: ModuleStatus
    modules: tuple[str, ...]        # 既有模組路徑，相對於 backend/app
    capabilities: tuple[str, ...]   # 既有已具備的能力
    missing: tuple[str, ...] = ()   # 尚缺的能力（REUSE 為空）

    def to_dict(self) -> dict[str, Any]:
        d = asdict(self)
        d["status"] = self.status.value
        for k in ("modules", "capabilities", "missing"):
            d[k] = list(d[k])
        return d


R, E, M = ModuleStatus.REUSE, ModuleStatus.EXTEND, ModuleStatus.MISSING

MODULE_ENTRIES: tuple[ModuleEntry, ...] = (
    ModuleEntry("story", "Story（故事與劇本）", E,
                ("models_drama.py", "api/drama/scripts.py"),
                ("project/episode/fragment", "script versions", "MCP drama_*, longstory_*"),
                ("series/scene/sequence 層", "世界觀", "劇本歷史")),
    ModuleEntry("memory", "Memory（人物聖經、分集摘要、關係）", R,
                ("models_project_memory.py", "services/project_memory.py"),
                ("character bible", "episode recap", "relationship lock", "build_memory_context")),
    ModuleEntry("asset", "Asset（資產與授權）", E,
                ("models_drama.py", "services/drama/character_identity.py"),
                ("asset confirm", "9-slot refs", "cross-episode reuse"),
                ("來源授權欄位", "髮型/表情/姿勢")),
    ModuleEntry("identity", "Identity（角色一致）", R,
                ("services/drama/character_identity.py", "services/identity_reference_runtime.py",
                 "printfilm_studio/continuity_qc.py"),
                ("identity lock", "identity qc")),
    ModuleEntry("shot_planner", "Shot Planner（鏡頭規劃）", E,
                ("printfilm_studio/production_pipeline.py", "printfilm_studio/video_prompt_policy.py"),
                ("production shot", "director fields PATCH"),
                ("結構化鏡頭欄位（ShotContract）",)),
    ModuleEntry("camera_previs", "Camera／Previs（預演）", E,
                ("printfilm_studio/production_pipeline.py",),
                ("2D previs hash", "preview board export"),
                ("3D 模型匯入", "多機位", "燈光")),
    ModuleEntry("continuity", "Continuity（連戲）", E,
                ("printfilm_studio/continuity_qc.py", "models_project_memory.py"),
                ("character continuity",),
                ("場景/道具連戲鎖",)),
    ModuleEntry("prompt_compiler", "Prompt Compiler（提示詞編譯）", R,
                ("printfilm_studio/video_prompt_policy.py", "printfilm_studio/image_prompt_policy.py",
                 "services/engines/adapters.py"),
                ("video prompt policy", "image prompt policy")),
    ModuleEntry("engine_router", "Engine Router（模型路由與 GPU）", R,
                ("services/logical_model_router.py", "services/engine_controller.py",
                 "services/gpu_lease.py", "services/engines/registry.py"),
                ("EngineRegistry", "gpu lease", "model routing")),
    ModuleEntry("generation", "Generation Orchestrator（提交與追蹤）", E,
                ("services/comfyui/provider.py", "models_tasks.py", "services/tasks/service.py"),
                ("idempotent submit", "TaskRun/TaskEvent"),
                ("H3 adapter 改走 provider 先查再送",)),
    ModuleEntry("voice_audio", "Voice／Audio（TTS、BGM、口型）", E,
                ("services/voices.py", "services/bgm.py"),
                ("tts", "bgm"),
                ("ASR 品質", "節拍", "口型品質檢查")),
    ModuleEntry("timeline", "Timeline（時間軸）", E,
                ("services/timeline_v3.py", "models_timeline_v3.py", "services/audio_driven_timeline.py"),
                ("multi-track backend", "version conflict", "pin"),
                ("split", "編輯 UI")),
    ModuleEntry("assembly_render", "Assembly／Render（組裝與輸出）", R,
                ("services/ffmpeg_plan_compiler.py", "services/studio_assembly.py", "services/ffmpeg_compose.py"),
                ("xfade", "audio ducking", "srt")),
    ModuleEntry("qa_gate", "QA Gate（品質閘）", E,
                ("printfilm_studio/continuity_qc.py",),
                ("evaluate_shot_qc", "evaluate_identity_qc"),
                ("影像品質閘", "口型品質閘")),
    ModuleEntry("review_approval", "Review／Approval（審核與返工）", R,
                ("printfilm_studio/production_pipeline.py",),
                ("confirm asset", "targeted retake")),
    ModuleEntry("agent_control", "Agent Control＋Evidence（MCP、版本、證據）", E,
                ("printfilm_studio/mcp_server.py", "api/agent/mcp.py", "models_agent_mcp.py"),
                ("MCP server", "expected_version", "edit locks"),
                ("後端 Undo/Rollback", "take 證據鏈")),
)

EXPECTED_MODULE_COUNT = 16

EngineRegistryGetter = Callable[[], Any]


def list_modules() -> list[dict[str, Any]]:
    return [e.to_dict() for e in MODULE_ENTRIES]


def get_module(key: str) -> Optional[ModuleEntry]:
    return next((e for e in MODULE_ENTRIES if e.key == key), None)


def _default_engine_registry() -> Any:
    from app.services.engines.registry import get_engine_registry  # 延後載入：重用既有單例

    return get_engine_registry()


def engine_snapshot(getter: Optional[EngineRegistryGetter] = None) -> dict[str, Any]:
    """唯讀聚合既有 EngineRegistry（只列 id，不複製 Manifest 內容）。失敗不拋，回 available=False。"""
    try:
        reg = (getter or _default_engine_registry)()
        return {
            "available": True,
            "adapters": sorted(a.adapter_id for a in reg.adapters()),
            "runtimes": sorted(r.kind for r in reg.runtimes()),
            "manifests": sorted(m.key for m in reg.manifests()),
            "issues": len(reg.issues()),
        }
    except Exception as exc:  # noqa: BLE001 - 聚合不得讓 /modules 失敗
        return {"available": False, "error": f"{type(exc).__name__}: {exc}"}


def registry_view(getter: Optional[EngineRegistryGetter] = None) -> dict[str, Any]:
    return {
        "count": len(MODULE_ENTRIES),
        "modules": list_modules(),
        "engines": engine_snapshot(getter),
    }
