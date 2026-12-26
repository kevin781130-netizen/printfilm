# director_modes/config — ComfyUI Runtime 引用設定（Phase 3）

- 依据：`<AI_ROOT>/tmp\COMFYUI_INTEGRATION_AUDIT.md` §3.2（2026-12-22 审计）。
- 性质：**唯讀設定引用**——不複製任何模型大檔、不啟動 ComfyUI、不碰 GPU（L5 真 GPU `GATED NOT RUN`；实际生成需用戶授权）。纯 Python stdlib（零第三方依赖）。

## 檔案
1. `comfyui_runtime.yaml` — runtime 與模型路徑設定（SZD 內建 ComfyUI 主選＋MH3 輕量模型變體引用＋GPU 互斥契約）。
2. `__init__.py` — `load_runtime_config()`（最小 YAML-subset 載入器）＋`gpu_guard()`（GPU 互斥 contextmanager）。

## Runtime 引用方式
- 主選 runtime：**SZD 內建 ComfyUI**（`E:\ShuZhidaoyan\app\comfyui\`：embed Python＋ffmpeg-8.0.1＋ComfyUI 0.45 世代＋~75 custom_nodes，含 H3 影片/音訊/TTS/上採樣節點）。
- FILMPRINT 管線以 `runtime.comfyui_dir`／`runtime.python_embedded`／`runtime.custom_nodes_dir` 引用；workflow 模板见 `../templates/comfyui_workflows/`（9 支 MH3 JSON＋README，commit `04fc8829`）。

## 模型路徑對照
| 組 | 模型 | 路徑 |
|---|---|---|
| SZD | H3 hybrid 影片/音訊（20GB） | `E:\ShuZhidaoyan\app\comfyui\ComfyUI\models\diffusion_models\minimax\` |
| SZD | Qwen3VL-32B TE／Qwen3.5-9B TE／Qwen3VL-8B TE | `…\models\text_encoders\` |
| SZD | Qwen-Image-2.1／MOSS base+sft／SeedVR2／VOSR2／H3 video VAE／H3 swap LoRA／sam3.1 | `…\models\` 各子目錄 |
| MH3 輕量 | H3 圖像 UNet w4a8 pruned（12GB）／TE w4a8（3.4GB）／VAE fp16（1.1GB）／pdmd 2nfe LoRA（1.9GB）／character_swap LoRA（148MB） | `E:\Minimax-H3-Image\ComfyUI\models\`（unet/text_encoders/vae/loras） |

## GPU 互斥流程（每次 ComfyUI 呼叫必經）
1. **acquire**：`gpu_guard(task_id)` 進入時经 `<AI_ROOT>/orca-dispatch\gpu_mutex.py acquire --owner filmprint-director --task <id> --ttl <sec> --lock-path <AI_ROOT>/cache\gpu.lock`（fail-closed：`GPU_LOCK_BUSY`→`RuntimeConfigError`，绝不排隊強佔）。
2. **heartbeat**（長任务）：HEARTBEAT_STALE=60s；以 `heartbeat` 續約。
3. **release**：離開（含例外）必 `release`（只核 owner+task，絕不刪對方鎖）。
4. `gpu_guard` 只管理鎖檔——**不啟動 ComfyUI、不碰 GPU**；实际呼叫 ComfyUI 属 L5（需用戶授权，`GATED NOT RUN`）。

## 限制（如实）
- 模型路徑為引用；模型完整性未杂湊驗證。
- SZD 授權未查（吸收其程式碼/文件前必查 `LICENSING_STATUS.md`）。
- 本設定未 commit 前不生效；commit/push 仅 feature 分支（不动 main）。
