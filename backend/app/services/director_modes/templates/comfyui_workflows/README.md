# ComfyUI Workflow 模板庫（FILMPRINT L5 整合選錄）

- 來源：`E:\Minimax-H3-Image\ComfyUI\user\default\workflows\`（唯讀選錄，未修改來源）。
- 選錄依據：`<AI_ROOT>/tmp\COMFYUI_INTEGRATION_AUDIT.md` §3.1 Phase 2（2026-12-22 審計報告）。
- 用途：FILMPRINT 導演台 `director_modes` generation profile 的 ComfyUI workflow 模板；由管線載入後经 ComfyUI API 派發（GPU 工作一律经 FILMPRINT `gpu_mutex.py` 互斥；L5 真 GPU 生成 `GATED NOT RUN`）。
- 驗證：9 個 JSON 均已驗證可解析為有效 JSON，且檔案大小與來源一致（2026-12-22）。

## 模型路徑引用（設定引用，不複製大檔）
| 模型 | 路徑 |
|---|---|
| H3 圖像 UNet（w4a8 pruned） | `E:\Minimax-H3-Image\ComfyUI\models\unet\minimax_h3_image_pruned_w4a8.safetensors` |
| H3 圖像 text encoder（w4a8） | `E:\Minimax-H3-Image\ComfyUI\models\text_encoders\p-h3-image_text_encoder_w4a8.safetensors` |
| H3 pdmd 2nfe LoRA | `E:\Minimax-H3-Image\ComfyUI\models\loras\minimax_h3_pdmd_2nfe_comfyui.safetensors` |
| H3 圖像 VAE fp16 | `E:\Minimax-H3-Image\ComfyUI\models\vae\minimax_h3_image_vae_fp16.safetensors` |
| H3 character swap LoRA | `E:\Minimax-H3-Image\ComfyUI\models\loras\h3_character_swap_v1.5.safetensors` |
| Qwen-Image-2.1（int8 convrot） | `E:\ShuZhidaoyan\app\comfyui\ComfyUI\models\diffusion_models\qwen_image_2.1_int8_convrot.safetensors` |
| Qwen3VL text encoders | `E:\ShuZhidaoyan\app\comfyui\ComfyUI\models\text_encoders\`（qwen3vl_32b / qwen3.5_9b / qwen3vl_8b） |
| ComfyUI runtime（主選） | `E:\ShuZhidaoyan\app\comfyui\`（embed Python＋ffmpeg＋ComfyUI 0.45＋~75 custom_nodes） |

## 清單（每個 workflow：來源／用途／對應模型）
1. **minimax-h3-image-pdmd-6step-t2i.json**（14,091 B）
   - 來源：`E:\Minimax-H3-Image\ComfyUI\user\default\workflows\minimax-h3-image-pdmd-6step-t2i.json`
   - 用途：MiniMax H3 圖像——PDMD 2NFE 蒸馏 6 步極速文生圖。
   - 模型：H3 圖像 UNet（w4a8）＋H3 text encoder（w4a8）＋pdmd 2nfe LoRA＋H3 圖像 VAE（見上表）。
2. **MiniMax-H3-Image-Image-Edit-1.json**（19,823 B）
   - 來源：同名路徑。用途：H3 圖像編輯 #1（參考圖導向編輯）。
   - 模型：H3 圖像全套（UNet/TE/VAE）。
3. **MiniMax-H3-Image-Image-Edit-2.json**（20,728 B）
   - 來源：同名路徑。用途：H3 圖像編輯 #2（編輯變体）。
   - 模型：H3 圖像全套。
4. **minimax-h3-image-character-swap.json**（108,752 B）
   - 來源：同名路徑。用途：H3 角色換入（character swap，多參考圖）。
   - 模型：H3 圖像全套＋`h3_character_swap_v1.5` LoRA。
5. **qwen-image-2.1-t2i.json**（16,602 B）
   - 來源：同名路徑。用途：Qwen-Image-2.1 文生圖。
   - 模型：Qwen-Image-2.1（int8 convrot）＋Qwen3VL text encoders。
6. **qwen-image-2.1-inpaint-1.json**（29,631 B）
   - 來源：同名路徑。用途：Qwen-Image-2.1 局部修圖（inpaint #1）。
   - 模型：同上。
7. **qwen-image-2.1-inpaint-2.json**（30,644 B）
   - 來源：同名路徑。用途：Qwen-Image-2.1 局部修圖（inpaint #2 變体）。
   - 模型：同上。
8. **qwen-image-2.1-headswap.json**（44,079 B）
   - 來源：同名路徑。用途：Qwen-Image-2.1 換頭（head swap）。
   - 模型：同上。
9. **qwen-image-2.1-bodyswap.json**（50,195 B）
   - 來源：同名路徑。用途：Qwen-Image-2.1 換身（body swap）。
   - 模型：同上。

## 限制（如实）
- 模板僅為 workflow JSON；實際生成需 ComfyUI runtime 在线＋对应模型在位（L5 真 GPU `GATED NOT RUN`）。
- 模型路徑為設定引用；未複製任何模型大檔。
- 来源授权未查（MH3 為用户本機工作台；入庫僅限 workflow 模板）。
