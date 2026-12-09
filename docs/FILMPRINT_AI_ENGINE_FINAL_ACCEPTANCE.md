# FILMPRINT 本機 AI 引擎收斂驗收（ComfyUI × Neko × LoRA × LM Studio × H3）

- 日期：2026-12-09
- 分支：`feat/model-library-bootstrap-20261207`
- 機器：Windows 11 Pro、RTX 5090 32 GB（Driver 616.64）、RAM 64 GB
- ComfyUI：0.45.0（受信任 Python 3.12、PyTorch 2.8.0+cu128，只允許 `ph3_image_wash` 這一個 Custom Node，並加上 `--offline`）
- 狀態值只使用 PASS / FAIL / BLOCKED / NOT RUN。本文件**不代表 Release Ready**。

## 1. 本輪交付

| 項目 | 內容 |
|---|---|
| ComfyUI Runtime Driver | `engines/runtimes.py` 新增 `ComfyUIRuntime`，提供 Managed 與 External 兩種模式。Managed 模式下，Python 與 `main.py` 只來自 Controller 本機設定 `trusted_runtimes.comfyui`：啟動時固定 SHA256，spawn 前重算，不一致就拒絕（`RUNTIME_INTEGRITY_FAILED`）。HTTP 不能指定直譯器、腳本或旗標（R-01 規則仍有效）。External 模式不 spawn、不 kill，釋放時呼叫 `/free` 並回報真實 VRAM。 |
| ComfyUI ProviderAdapter | `services/comfyui/`：client、graph、provider、workflow_registry、dispatch、options。`prompt_id = uuid5(TaskRun 操作 ID)`；重試前先查 `/api/jobs/{id}`，不重送。只取 Template 宣告的輸出節點，只接受 `type=output` 的檔案。取消只用 `/api/jobs/{id}/cancel`，作用於自己（`client_id`）的工作，不使用全域 interrupt。 |
| Workflow Registry | 版本化 Template（`workflow_id@version`），包含 runtime、served_model_ids、task_type、output_type、參數錨點、reference 槽位、LoRA 錨點與相容清單、required_nodes／models、verification。內建 `minimax-h3-image.t2i@1.0.0`、`minimax-h3-image.edit@1.0.0`。缺少 Template 時回報 `WORKFLOW_REQUIRED`，模型不符時回報 `WORKFLOW_MODEL_MISMATCH`。另可用環境變數 `FILMPRINT_COMFYUI_WORKFLOW_DIRS` 載入本機目錄。 |
| LoRA 能力閘門 | 原本全域的 `LORA_RUNTIME_ADAPTER_NOT_IMPLEMENTED` 改為依實際路由判斷。只有 ComfyUI 路由、Template 有 LoRA 錨點、LoRA 在相容清單內時才可派發；其他引擎（含 H3 sd.cpp）維持原本的拒絕行為。注入方式是依序串接 `LoraLoaderModelOnly`，每項可單獨啟用或停用，強度範圍 \|s\| ≤ 4，最多 8 個 active。 |
| Neko 擷取 | 擷取 `admin/src/lib/neko/`（commit `76424ef`，MIT），只修改 import 路徑，並附 `LICENSE`、`NOTICE.md`。`workflowImport.ts` 是 PRINTFILM 自有的 fail-closed 包裝，負責 Set/Get 降解、Subgraph promoted widgets 偵測、V3 動態輸入、懸空連線、dynamicPrompts、COMBO 可用值與 widget 往返檢查。 |
| UI | 畫布與 PromptComposer 依 catalog 的 `dispatchable` 判斷 LoRA 是否可送出（後端會再驗一次）。模型庫 API 會附上 ComfyUI LoRA 與 Workflow 清單，不含任何路徑。新增文字使用繁體中文。 |

## 2. 安全邊界複核（Phase 01）

| 項目 | 結果 | 證據 |
|---|---|---|
| D-01～D-04、R-01、F-05、N-01 既有回歸 | PASS | `test_engine_controller_security*.py` 全部通過 |
| ComfyUI 沒有 trusted identity 時，任何 python 都被拒絕 | PASS | `TRUSTED_RUNTIME_NOT_CONFIGURED`（單元測試；實機 `/fs/validate` 回報 `executable: OK`，只因已設定 identity） |
| Profile 指定其他 python | PASS | `EXECUTABLE_NOT_TRUSTED_RUNTIME` |
| sd.cpp 槽位仍拒絕直譯器 | PASS | `EXECUTABLE_FORBIDDEN` |
| 啟動後 `main.py` 被竄改 | PASS | `RUNTIME_INTEGRITY_FAILED`，未呼叫 Popen |
| trusted_runtimes 設定檔驗證（UNC、非 main.py、args 含路徑、SHA 不符、未知種類） | PASS | 單元測試 |
| External：從不 spawn 或 taskkill；佇列忙碌時 `EXTERNAL_RUNTIME_BUSY` | PASS | 單元測試與實機 |

## 3. RTX 5090 實機結果（透過 Controller，加上 ComfyUIProviderAdapter）

驗收時 Controller 由 PRINTFILM UAT launcher 啟動，使用設定檔副本與每次啟動產生的 Hook Token；backend 與前端同時在線。

| 步驟 | 結果 | 數據 |
|---|---|---|
| `/fs/validate` 與 `PUT /engines/localai-image`（Managed） | PASS | argv 前三項為 `python.exe -s main.py`，含 SHA256 pin |
| Hook load（Controller 以 trusted identity 啟動 ComfyUI） | PASS | 9.2 s 達 LOADED；VRAM 1765 → 2142 MiB |
| Adapter probe | PASS | READY（Template 相容） |
| t2i 1024²，seed 20261209，無 LoRA | PASS | 執行 15.6 s；PNG 2,100,235 B；sha256 `1b2089c7…4038`；ffprobe 解碼成功 |
| 同一 operation 重送（冪等） | PASS | 同一個 prompt_id `9817d68b-…`，未重新送出，回傳相同檔案 |
| 同 seed 加上 `minimax_h3_pdmd_2nfe_comfyui` @1.0 | PASS | 執行 23.1 s；sha256 `0a140a72…2c51`，與無 LoRA 結果不同；Graph 含 `LoraLoaderModelOnly` |
| Edit（參考圖上傳 → LoadImage → 縮放 → 條件） | PASS | 執行 20.2 s；sha256 `5764bfd0…9d33`；使用 `minimax-h3-image.edit@1.0.0` |
| 取消非自己的 prompt_id | PASS | 拒絕（`COMFYUI_JOB_NOT_FOUND`），沒有呼叫 cancel |
| 取消自己執行中的工作 | PASS | `/api/jobs/{id}` 為 `cancelled`；submit 拋出 `COMFYUI_CANCELLED`（租約可釋放） |
| Hook unload | PASS | ComfyUI 程序終止；VRAM 18978 → 1783 MiB（回到基線） |
| External 模式 load | PASS | `external=true`、`pid=null`，沒有 spawn |
| External 推論 | PASS | 執行 16.7 s |
| External 釋放 | PASS | `RELEASED`、`process_terminated=false`，外部程序仍回應 200；實際釋放 15,488 MiB；Controller 回報 13150 MiB，nvidia-smi 量得 13146 MiB |
| H3 sd.cpp 在 ComfyUI 釋放後載入 | BLOCKED | 見 §6-1 |
| ComfyUI 影片 | BLOCKED | 本機沒有相容的 ComfyUI 影片權重，依規定不下載 |
| 多個 LoRA 同時實機推論 | NOT RUN | 串接順序與強度只有單元測試；實機只跑了單一 LoRA |
| WebSocket 進度 | NOT RUN | 未實作；目前以 `/api/jobs/{id}` 輪詢 |

## 4. LM Studio（外部 Runtime，Phase 10）

| 項目 | 結果 | 數據 |
|---|---|---|
| `/v1/models` | PASS | 10 個模型 |
| Chat（9B 模型，ttl=300 由 LM Studio 自行卸載） | PASS | 200，12.8 s（含 JIT 載入） |
| Streaming | PASS | 31 個 chunk，收到 `[DONE]` |
| Tool calling | PASS | `get_weather({"city":"台北"})` |
| 經 PRINTFILM 路由、持久化 | BLOCKED | 需要管理員設定渠道，見 §6-2 |
| 與 GPU Lease 協調 | NOT RUN | LM Studio 屬外部 Runtime，Controller 從未終止它；本輪未把 LM Studio 納入 Lease |

## 5. Neko 編譯保真度（Phase 06）

使用 143 組 ComfyUI 原生 PNG（內嵌 UI workflow 與原生 API prompt）。評估腳本與 PNG 不入庫。

| 指標 | 值 |
|---|---|
| 包裝層接受且與原生完全相同 | 16（僅因探測環境缺少該模型檔而被 `VALUE_NOT_AVAILABLE` 擋下，Graph 本身相同） |
| **包裝層接受但與原生不同** | **0** |
| 依問題碼拒絕 | 127（MISSING_NODE 111、VALUE_NOT_AVAILABLE 121、DYNAMIC_INPUT_UNSUPPORTED 66、SUBGRAPH_PROMOTED_WIDGETS_UNSUPPORTED 14、MISSING_INPUT 9、WIDGET_VALUE_CHANGED 3、DYNAMIC_PROMPT_UNSUPPORTED 2、DANGLING_LINK 1；一組可同時有多個問題碼） |
| H3 Image workflow（`ResizeImageMaskNode` 動態輸入） | 拒絕（`DYNAMIC_INPUT_UNSUPPORTED`）→ 改走 API JSON；內建 Template 即依原生 API 格式撰寫 |

在加入包裝層之前，Neko 原始輸出中有 10 組「看起來可執行但結果錯誤」，原因有三：

1. 模型檔名被模糊替換成另一個存在的檔案。
2. Subgraph promoted widgets 被忽略。
3. widgets 錯位。

這 10 組現在都會被拒絕。合成 fixture 測試涵蓋 SetNode/GetNode、兩種 Subgraph promoted 格式、V3 動態輸入、懸空連線與 API JSON，共 10 項，全部 PASS。

## 6. 阻塞與限制

1. **H3 sd.cpp 無法常駐（BLOCKED，環境）**：
   - 現象：sd-server 載入模型、印出 `listening on :8090` 後立即以 0 結束。
   - 已排除程式回歸：在 PowerShell 直接以相同參數啟動（完全不經 PRINTFILM 程式碼）時現象相同，改變 stdin 或主控台模式也一樣。
   - 原因判斷：當時可用 RAM 31 GB，而 `--offload-to-cpu` 需要約 40.9 GB；另有一個與本專案無關的使用者程式佔用約 12 GB，依規定不能停止。
   - Controller 正確回報 `ENGINE_EXITED_EARLY`，沒有誤報為 LOADED。
   - 前一輪（2026-12-08）在記憶體足夠時，H3 全鏈已 PASS（見 `FILMPRINT_FINAL_ACCEPTANCE.md`）。
2. **TaskRun 層級的 ComfyUI、LM Studio 路由與 S7（BLOCKED，權限）**：
   - UAT 資料庫沒有 `localai-image` 渠道，必須由管理員在後台「系統設定 → 模型」建立：protocol=`comfyui`、Base URL `http://127.0.0.1:8188`、模型 `minimax-h3-image`。
   - 自動化代理沒有管理員登入身分，也不會自行簽發管理員 Token，因此 TaskRun、計費、Canvas 回寫、重開、取消與重試的全平台鏈未執行。
   - 程式路徑（ark → `_localai_image_once` → GPU Lease → Adapter）已有單元與整合測試覆蓋。
3. **ComfyUI 影片**：BLOCKED，本機沒有相容權重。
4. **環境**：venv 與基底 Python 的 `python.exe` 遺失，只剩 `pythonw.exe`。UAT launcher 改用 pythonw 的本機副本（gitignored）。以 pythonw 執行時，需要 subprocess PIPE 的測試會出現 WinError 6；分開單獨執行則全部通過。

## 7. 尚未實作

- 模型狀態機的完整狀態（DISCOVERED／REGISTERED／AVAILABLE／LOADED／INFERENCE_VERIFIED 的持久化）。本輪只提供 Template 相容性（COMPATIBLE／MISSING_DEPENDENCY／INCOMPATIBLE／NOT_CHECKED）與 LoRA 狀態（DECLARED／PRESENT／MISSING）。
- 管理端 Workflow 匯入頁面：`workflowImport.ts` 與測試已完成，但尚未有 UI、後端持久化 API 或動態參數表單。
- ComfyUI WebSocket 進度。
- LM Studio 納入 GPU Lease。

## 8. 回歸

| 範圍 | 結果 |
|---|---|
| 後端目標回歸（ComfyUI、Controller 安全、統一引擎、LocalAI Image、Provider、Studio、模型庫） | 213 passed |
| Controller 與 GPU Lease 實際程序測試（分開執行） | 32 passed |
| 後端全量（不連 DB，與乾淨 HEAD 基準並行比對） | 本輪：108 failed / 2435 passed / 777 errors；基準：109 failed / 2396 passed / 776 errors。errors 與絕大多數 failed 是需要 PostgreSQL 測試庫的整合測試（本機未啟動 :15432）。只在本輪出現的 2 項失敗（`test_uni09_production_recovery` 的 503 案例、`test_video_container_mime` 的 normalize 案例）單獨重跑皆通過，屬於並行負載下的時序不穩定，基準也有 3 項同類情況。相對基準沒有新增失敗 |
| `test_model_library_catalog_api::test_unverified_models_and_loras_are_not_advertised_as_selectable` | 乾淨 HEAD 就已失敗（既有問題，非本輪回歸） |
| Frontend `npm test` | 394/395；唯一失敗是 Vite 測試的 5173 port 被 UAT 前端佔用（環境因素） |
| Frontend `tsc -b`、Admin `tsc -b`、Admin `npm test`（71） | PASS |

## 更正與後續（2026-12-09，Round 02）

本文件為當時的紀錄，原文保留。Round 02 之後下列內容已更正或完成，詳見 [FILMPRINT_FINAL_CONVERGENCE_ROUND_02.md](./FILMPRINT_FINAL_CONVERGENCE_ROUND_02.md)：

- **§6-1 H3 無法常駐的原因判斷錯誤**：不是 RAM。根因是 Windows 保留 TCP 8001–8100，sd-server 無法綁定 8090。Controller 現在會預檢連接埠（`ENGINE_PORT_UNBINDABLE`）；H3 改用 18090 後實機 t2v 成功。
- **§6-4 環境**：venv 的 `python.exe` 已還原，不再需要 pythonw 副本。
- **§7 尚未實作**：模型狀態機（持久化證據帳本，ComfyUI 路徑）、管理端 Workflow 匯入頁與後端持久化 API、動態參數表單皆已完成；ComfyUI WebSocket 進度與 LM Studio 納入 GPU Lease 仍未做。
- **§8** 中 `test_model_library_catalog_api` 的既有失敗已修正；Frontend 5173 衝突未再發生。
- 仍 BLOCKED：TaskRun／S7（需管理員建立 `localai-image` 渠道）、ComfyUI 影片（無權重）。
