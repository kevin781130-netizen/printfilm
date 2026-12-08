# FILMPRINT 統一 AI 引擎架構：工程與實機驗收報告

- 日期：2026-12-09（實機時間 06:06–06:31，UTC+8）
- 分支：`feat/model-library-bootstrap-20261207`；基準 HEAD `40f17ea9797514b9ce4ffa8cda6730de4354a6b7`（開工時工作目錄乾淨）
- 機器：Windows 11、RTX 5090 32 GB、PostgreSQL 16（`printfilm_uat` @ 127.0.0.1:5432）
- **未 Commit、未 Push、未動 main、未使用 GitHub Actions。** 所有修改留在工作目錄，等待審閱。
- 結果欄只使用 PASS／FAIL／BLOCKED／NOT RUN。

## 總表（對應規格第十四節）

| 功能 | 結果 | 證據／說明 |
|---|---|---|
| 繁體中文化 | PASS（範圍見第 3 節，有已知限制） | 用戶端預設繁體、管理端新增繁簡切換、Swagger 繁體；瀏覽器實測 `html lang=zh-TW` |
| 本機影片模型 | PASS | 任務 #287：TaskRun → GPU Lease → Controller → H3 sd-server，輸出 832×480／24fps／56 幀 webm |
| 本機圖片模型 | BLOCKED | 本機只有 ComfyUI 專用 w4a8 權重，尚無 ComfyUI Runtime Driver／Adapter（第 13 節） |
| 雲端 API | PASS（保留）／NOT RUN（實際雲端推論） | Provider／路由相關測試 243 項通過；UAT 資料庫沒有雲端 API Key，無法做真實雲端推論 |
| 模型路徑管理 | PASS | 由 Controller 受控瀏覽、檔頭格式驗證、修訂版本儲存；路徑穿越被拒（403） |
| 模型切換 | PASS | 切到本機後預設模型＝`local-video:sd-cpp-local`，任務實際送到 H3；無雲端模型時切回雲端會明確拒絕（409） |
| H3 Adapter | PASS | 實機推論成功（第 12 節） |
| Engine Registry | PASS | 單元測試：虛擬 H4 Manifest 註冊、相容性判斷 |
| Model Manifest | PASS | `manifest_id@manifest_version`，未知欄位保留，同 ID 取最新版本 |
| Runtime Abstraction | PASS | sd.cpp server、OpenAI 相容 server 兩個 Driver；ComfyUI／SGLang／vLLM 明確列為「尚未實作」 |
| 未來 H4／H5 | PASS（架構）／NOT RUN（實機） | 只證明可擴充，**不是** H4 實機驗收 |
| 權限安全 | PASS | 未降低驗證；Controller 管理 API 需 Token；前端只拿 `has_api_key` |
| 設定持久化 | PASS | Profile／選擇存資料庫；重啟後後端自動還原（第 12 節第 9 項） |

---

## 1. 原始架構分析

開工前的盤點（重用而非重建）：

| 既有模組 | 作用 | 本次處理 |
|---|---|---|
| `services/engine_controller.py` + `scripts/local_engine_controller.py` | 啟停本機引擎程序、`/health`、`/status`、`/hook`、Bearer Token、冪等 | **沿用同一支 Controller**，只加上規格管理與受控檔案瀏覽端點 |
| `services/engine_hooks.py` | 後端呼叫 Controller 的 load／unload hook | 沿用；加上逾時可由 `FILMPRINT_ENGINE_HOOK_TIMEOUT_SEC` 調整 |
| `services/gpu_lease.py`（GpuLeaseManager） | 唯一 GPU 租約權威、引擎常駐交接 | 沿用；載入／卸載一律經過它，未新增第二個排程器 |
| `services/provider_adapters.py`、`local_video_provider.py`（`SdCppVideoAdapter`） | sd-server `/sdcpp/v1/vid_gen` 協定 | 沿用為底層傳輸；新 Engine Adapter 委派給它 |
| `ark._local_video_submit` + 路由（`system_model_channels`、邏輯模型、預設模型） | 正式任務的本機影片路徑 | 沿用；只多一行經 Adapter 調整模型專屬參數 |
| 統一任務平台（scheduler／executor／poller） | TaskRun | 沿用；推論測試建立的是真正的 `studio/tool_video` TaskRun |
| `model_settings.py` | 雲端渠道、API Key 加密、overlay | 沿用；修正 `sdcpp` 協定原本會被強制改成 `auto` 的缺口（僅限本機渠道） |
| 用戶端 `frontend/src/i18n` | 已有 OpenCC 簡→繁 DOM 轉換層 | 沿用；預設語言改為中文 |

盤點發現的缺口：沒有 Manifest／Registry／Profile 概念（H3 參數寫死在 Controller 設定檔）；管理端無模型管理頁；`sdcpp` 協定無法由資料庫路由設定；管理端沒有繁體；Swagger 為簡體；英文瀏覽器第一次進用戶端會看到英文。

## 2. 修改前後架構

修改前：
```
管理端（無模型頁） ── 系統設定（雲端渠道）
後端 TaskRun → ark → [local-video 渠道] → GPU Lease → engine_hooks → Controller(寫死的 argv) → sd-server
```

修改後（沒有新增 Controller／Scheduler／推論引擎）：
```
管理端「模型管理」 ─ /api/admin/engines/*
        │
        ▼
EngineRegistry ── Model Manifest（JSON，版本化） ── Engine Adapter（H3 / 通用 sd.cpp / OpenAI 相容）
        │                                          └─ Runtime Driver（sdcpp-server / openai-compatible-server）
        ▼
Profile（資料庫，修訂歷史） ─ 套用 → Controller PUT /engines/{slot}（Controller 自行組 argv、驗證路徑、原子寫檔）
        │                         └→ local-video 渠道（protocol=sdcpp）＋ 預設模型切換
        ▼
既有 TaskRun → ark → GPU Lease → engine_hooks → 同一支 Controller → sd-server(H3)
                     └ engine_generation_parameters()：依目前 Manifest 讓 Adapter 調整參數（fps、負向提示詞）
```

## 3. 前端中文化完成範圍

| 項目 | 結果 | 說明 |
|---|---|---|
| 用戶端預設繁體 | PASS | `detect.ts`：未手動選擇時預設中文（不再跟瀏覽器語言），字形預設繁體台灣用語；保留中／EN 切換。瀏覽器實測 `htmlLang=zh-TW` |
| 管理端繁體 | PASS | 新增 `admin/src/i18n/`（沿用用戶端同一套 OpenCC DOM 轉換），頂欄「繁／简」切換，`index.html lang=zh-TW`；登入頁、側欄、提示、對話框皆轉換 |
| 新「模型管理」頁 | PASS | 原生繁體撰寫 |
| Swagger／ReDoc／openapi.json | PASS | `app/openapi_zh_tw.py`：只轉 title／summary／description／tag，不動欄位名、enum、example、路徑 |
| 錯誤提示、通知 | PASS（顯示層） | 後端 `detail` 原文為簡體，於兩個前端顯示時轉繁；直接呼叫 API 的 JSON 仍為簡體（刻意不改 API 內容） |
| 不翻譯的內容 | PASS | API 欄位、模型 ID、路徑、程式碼、使用者輸入（input／textarea／`data-no-convert`）不轉換 |
| 台灣用語修正 | PASS | OpenCC 的 IT 詞表有誤：「引數」→「參數」、「解除安裝」→「卸載」、「賬」→「帳」。用戶端原本就會把「当前参数无法报价」顯示成「…引數…」，一併修正 |
| 全站英文字串盤點 | NOT RUN | 未逐頁盤點殘留英文文案 |

已知限制：OpenCC 片語轉換仍有少數誤轉，例如用戶端首頁「分集成片」會顯示為「分整合片」（詞表把「集成」視為 integrate）。這是既有轉換層的問題，未在本次逐一修正。

## 4. 新增的模型管理功能

管理端側欄「系統 → 模型管理」（`/engines`），對應規格 A–F：

- **A／B 影片、圖片運算來源**：各自選本機設定檔或雲端模型，可四種組合；套用後後端真的改預設模型。沒有雲端模型時不允許切到雲端（避免空預設被既有規則回退到本機）。
- **C 雲端 API Provider**：列出既有渠道、是否啟用、`has_api_key`、模型數；不顯示密鑰，編輯導向「系統設定」。
- **D 引擎運行狀態**：Controller 可連線／Token／管理功能／GPU 使用量／GPU 常駐，並註明「Controller 正常不代表模型已載入」。
- **E 路徑及依賴**：欄位由 Manifest 動態產生；每欄可手動輸入或用「選擇檔案／資料夾」（Controller 受控瀏覽）；儲存帶 `expected_revision`（衝突回 409）；「驗證路徑與配置」由 Controller 逐檔檢查存在、種類、副檔名、GGUF／safetensors 檔頭。
- **F 連線與推論測試**：測試連線（Controller、GPU、Token、程序、Runtime API、模型、Lease 分項）、套用到 Controller、啟動引擎並載入、停止引擎並卸載、測試推論（真實 TaskRun，並輪詢、播放結果）。
- 多份設定檔（例：H3 Q4_K_M 與 H3 Turbo Q6_K），從 Controller 匯入既有設定（保留路徑，不重複匯入），修訂歷史只增不刪。
- 狀態文案：尚未設定、路徑不存在、路徑驗證中、模型配置不完整、等待啟動、正在載入、已載入、正常運行、推論中、推論失敗、已卸載、Runtime 無法連線（`admin/src/lib/engineStatus.ts`，有單元測試）。

API：`backend/app/api/admin/engines.py`（皆需管理員角色）

| 方法 | 路徑 | 說明 |
|---|---|---|
| GET | `/api/admin/engines/overview` | Manifest、Adapter、Runtime、Profile、運算來源、雲端渠道、Controller／GPU |
| POST／PATCH／DELETE | `/api/admin/engines/profiles[/{id}]` | 建立／修改（保留未知欄位）／刪除（使用中拒絕） |
| GET | `/profiles/{id}/history` | 修訂歷史 |
| POST | `/profiles/import-controller` | 由 Controller 既有設定匯入 |
| POST | `/profiles/{id}/validate`、`/apply`、`/health`、`/load`、`/unload`、`/test-inference` | 見上 |
| GET | `/test-tasks/{task_id}` | 測試任務狀態與結果 URL |
| PUT | `/compute-sources/{video|image}` | 切換運算來源 |
| GET | `/fs?path=&extensions=` | 受控檔案瀏覽（轉送 Controller） |

## 5. Engine Adapter 設計

`backend/app/services/engines/contract.py` 的 `EngineAdapter` 定義 12 個方法：`initialize`、`validate_configuration`、`discover_models`、`load_model`、`unload_model`、`health_check`、`get_capabilities`、`submit_generation`、`get_task_status`、`retrieve_result`、`cancel_task`、`release_resources`，另有 `supports(manifest)` 與 `prepare_generation_parameters`。

| Adapter | 用途 |
|---|---|
| `ManagedLocalEngineAdapter` | 共用骨架：Controller 管理的本機引擎；載入／卸載經 GpuLeaseManager；健康檢查分項 |
| `sdcpp.video.v1`（`SdCppVideoEngineAdapter`） | 通用 sd.cpp 影片；套用 Manifest 的 `generation_defaults`（fps、空白時補負向提示詞） |
| `minimax-h3.sdcpp.v1`（`MiniMaxH3Adapter`） | H3 專屬：固定 24 fps |
| `openai-compatible.local.v1` | Controller 啟動的 OpenAI 相容伺服器（LocalAI、vLLM-Omni 等） |

傳輸層委派給既有 `provider_adapters`（不重寫 HTTP 協定）。檢查結果一律為 `CheckItem(status=PASS|FAIL|WARN|BLOCKED|NOT_RUN)`，不以 Controller 健康代替模型健康。

## 6. Model Manifest 設計

`backend/app/services/engines/manifest.py`，內建於 `services/engines/manifests/*.json`，另可由 `FILMPRINT_ENGINE_MANIFEST_DIRS`（`;` 分隔）載入。

欄位：`schema_version`、`manifest_id`、`manifest_version`、`engine_id`／`engine_version`、`model_id`／`model_name`、`architecture`、`model_format`、`capability`、`adapter_id`、`api_protocol`、`runtime`（kind、served_model_id、min_version、health_path、default_port、啟停逾時、executable_hint）、`components`（id、label、role、file／dir、required、extensions、formats、binding）、`options`（bool／int／float／string／enum、binding）、`hardware`、`quantization`、`supported_capabilities`、`input_formats`／`output_formats`、`generation_defaults`、`test_only`。

- 版本化：鍵為 `id@version`，同 ID 取最新版本；Profile 綁定確切版本。
- 未知欄位保留（`extra=allow`），壞檔不會讓系統崩潰，會列在 `manifest_issues`。
- 機器路徑**不**寫在 Manifest 或通用程式碼，只存在 Profile。

## 7. H3 實際接線方式

- Manifest：`minimax-h3-fl2va@1.0.0`，Adapter `minimax-h3.sdcpp.v1`，Runtime `sdcpp-server`，served model `sd-cpp-local`，port 8090。
- 元件：`diffusion_model`（`--diffusion-model`）、`llm`（`--llm`）、`video_vae`（`--vae`）、`audio_vae`（`--audio-vae`）、`lora_dir`（`--lora-model-dir`，選填）；選項 `offload_to_cpu`、`flash_attn`、`max_vram`。
- 由 Controller 既有設定匯入的 Profile 與原路徑完全相同（公開版以佔位符取代本機根目錄：`<H3_RUNTIME_ROOT>`＝sd-server 執行檔所在資料夾、`<H3_MODEL_ROOT>`＝H3 模型根目錄、`<H3_IMAGE_ROOT>`＝H3 圖片／ComfyUI 根目錄、`<LORA_MODEL_ROOT>`＝LoRA 資料夾；檔名與相對結構維持實機原樣）：
  - `<H3_RUNTIME_ROOT>\sd-server.exe`
  - `<H3_MODEL_ROOT>\h3-sglang-q4km\minimax_h3_fl2va-Q4_K_M.gguf`
  - `<H3_MODEL_ROOT>\h3-sd-cpp\text_encoders\qwen3vl_32b_minimax_h3-Q4_K_M.gguf`
  - `<H3_MODEL_ROOT>\h3-sd-cpp\vae\minimax_h3_video_vae_fp16.safetensors`
  - `<H3_MODEL_ROOT>\h3-sd-cpp\vae\minimax_h3_audio_vae_fp32.safetensors`
  - `<LORA_MODEL_ROOT>`
- 唯一 argv 差異：已棄用的 `--diffusion-fa` 改為 sd-server 說明文件中的等價寫法 `--flash-attn off,diffusion=on`（`sd-server --help`：「--diffusion-fa deprecated; use --flash-attn off,diffusion=on」），並已用實機推論驗證可用。
- **實機查出並修正**：sd-server（commit 32d516c）H3 **文生影片**在負向提示詞為空時回報 `failed to encode negative video prompt`，任務失敗（#286）。直接對 sd-server 做對照實驗：空負向提示詞 → 失敗（15 ms 內）；加入負向提示詞 → 108.6 s 完成。FIX03 之所以沒遇到，是因為當時為圖生影片。修正放在 Manifest（`generation_defaults.negative_prompt`）與通用 sd.cpp Adapter（只在空白時補，不覆寫使用者輸入），主流程不需知道 H3 規則。

## 8. API Provider 保留情況

| 項目 | 結果 | 說明 |
|---|---|---|
| 既有渠道、API Key、Base URL、TokenFree 閘道、路由、計費程式 | PASS | 未刪除或改寫；Provider／路由／設定相關測試 243 項通過 |
| `sdcpp` 協定 | PASS | 只允許 `local-video`／`localai-image` 且必須 loopback；其他渠道仍強制 `auto`／`openai`（單元測試） |
| API Key 不外洩 | PASS | 模型管理只回傳 `has_api_key` |
| 本機 GGUF 不送雲端、本機推論不送雲端 | PASS | 本機邏輯模型只綁本機渠道；雲端候選排除任何綁本機渠道的模型 |
| 真實雲端推論 | NOT RUN | `printfilm_uat` 的 tokenfree 渠道沒有 API Key、雲端模型清單為空 |

## 9. 修改檔案清單

修改（既有檔案）：
- `backend/app/main.py`：啟動時還原運算來源；`SECRET_KEY` 為預設值時記警告
- `backend/app/database.py`、`backend/tests/conftest.py`：註冊新資料表
- `backend/app/api/admin/__init__.py`：掛載 engines router
- `backend/app/services/ark.py`：本機影片送出前呼叫 `engine_generation_parameters`
- `backend/app/services/engine_controller.py`：規格描述、`replace_spec`、browse roots、管理開關
- `backend/app/services/engine_hooks.py`：hook 逾時可設定
- `backend/app/services/model_settings.py`：本機渠道允許 `sdcpp` 協定
- `backend/app/openapi_docs.py`：Swagger 繁體轉換
- `backend/scripts/prepare_media_schema.py`：呼叫 `app/engine_schema.py` 建立並檢查三張新表
- `backend/tests/test_media_schema_cli.py`：遷移腳本多了引擎表步驟後的斷言
- `backend/requirements.txt`：`opencc-python-reimplemented==0.1.7`
- `backend/tests/test_creation_legacy_api.py`：Swagger 標籤改為繁體後的斷言
- `scripts/local_engine_controller.py`：`--browse-root`、`--read-only-config`
- `docs/ENGINE_CONTROLLER_PROTOCOL.md`：第 6 節管理 API
- `frontend/src/i18n/detect.ts`、`frontend/src/i18n/scriptConverter.ts`
- `frontend/tests/chinese-script.test.mjs`、`frontend/tests/project-directory.test.mjs`（固定原本的 en 環境，該測試與字形無關）
- `admin/index.html`、`admin/package.json`、`admin/package-lock.json`（`opencc-js`）、`admin/src/App.tsx`、`admin/src/main.tsx`、`admin/src/components/layout/AdminLayout.tsx`

新增：
- `backend/app/services/engines/`（`manifest.py`、`manifests/*.json`、`paths.py`、`profile.py`、`runtimes.py`、`contract.py`、`adapters.py`、`registry.py`、`controller_client.py`、`store.py`、`service.py`、`ops.py`、`active.py`、`__init__.py`）
- `backend/app/services/engine_controller_management.py`、`backend/app/api/admin/engines.py`、`backend/app/models_engines.py`、`backend/app/engine_schema.py`、`backend/app/openapi_zh_tw.py`
- `backend/tests/test_unified_engine_architecture.py`
- `admin/src/api/engines.ts`、`admin/src/lib/engineStatus.ts`、`admin/src/pages/engines/*`、`admin/src/i18n/*`
- `admin/tests/engineStatus.test.mjs`、`admin/tests/chinese-script.test.mjs`
- 本機（gitignored）：`.work/real-machine/engines/start_engine_uat.sh`（由 S7 launcher 衍生）

## 10. 資料庫 Migration

新增三張表（只增不改）：

| 表 | 內容 |
|---|---|
| `engine_model_profiles` | Profile（JSON 資料、修訂號、啟用） |
| `engine_model_profile_history` | 每次建立／修改／刪除的完整快照（只增） |
| `engine_compute_selection` | 每種能力的運算來源、Profile、記住的雲端模型 |

- `init_db()` 的 `create_all` 會建立；`DATABASE_BOOTSTRAP_ENABLED=false` 的環境由 `scripts/prepare_media_schema.py`（經 `app/engine_schema.py`）建立，`--check` 以唯讀 `to_regclass` 檢查，缺表即失敗。
- 實機流程依 CLAUDE.md 規定：先 `pg_dump` 備份 → `prepare_media_schema.py` → `--check` → 才啟動服務。
- 備份：`%LOCALAPPDATA%\FILMPRINT-UAT\printfilm_uat_pre_engines.20261209-060628.dump`（本次測試前的狀態）。

本次驗收寫入 `printfilm_uat` 的資料（測試後保留）：Profile 2 筆（H3 匯入、H3 Turbo Q6_K）、歷史 5 筆、運算來源 1 筆（video=local）、`local-video` 渠道與 `local-video:sd-cpp-local` 邏輯模型、預設影片模型由空白改為 `local-video:sd-cpp-local`、測試任務 #286（失敗）與 #287（成功）。測試前這個資料庫沒有任何影片模型與預設模型，而且沒有雲端 Key，所以 video=local 是目前唯一一致的狀態。如需完全回到測試前，可用上述備份還原。

## 11. 測試結果

| 測試 | 結果 |
|---|---|
| 新增後端單元測試 `test_unified_engine_architecture.py`（23 項：Manifest、Registry、虛擬 H4、Runtime argv、匯入既有 H3 命令、路徑穿越、格式嗅探、Controller 管理端點／Token／409、協定限制、Profile 合併、Swagger 繁體、雲端切換防呆） | PASS（23/23） |
| 既有＋新增相關後端測試（engine_controller、engine_hooks、local_video、localai_image、gpu_lease、provider_adapter、model_settings、routing、channels、sdcpp contract、video lifecycle、creation_legacy…，19 個檔案，最終程式碼） | PASS（243/243） |
| 後端全量 | 見下方補充 |
| 管理端 `npm test`（含新增 engineStatus、繁體轉換測試） | PASS（61/61） |
| 管理端 `tsc -b`、`oxlint`（新檔案）、`npm run build` | PASS |
| 用戶端 `npm test` | PASS（395/395；`project-directory` 測試已固定原本的 en 環境） |
| 用戶端 `tsc -b` | PASS |

後端全量（`--ignore=tests/test_generation_config_audio_models.py`，該檔在 HEAD 即有語法錯誤）：2435 passed、75 failed、74 skipped、728 errors。

- 728 errors：全部是 fixture 連線 `127.0.0.1:15432`（Docker 測試資料庫未啟動）的 `ConnectionRefusedError`，與本次修改無關。
- 75 failed：在乾淨的 HEAD worktree 與本次程式碼上**用同一份清單各跑一次**，兩邊都是 70 failed／5 passed，失敗集合完全相同 → **本次修改造成的回歸：0**。（其中 5 項只在全量順序下失敗、單獨執行通過，兩邊一致。）
- 比對過程中曾發現 2 項真回歸（`test_media_schema_cli`：遷移腳本直接操作連線），已改為 `app/engine_schema.py` 並更新測試，修正後重跑為 0。
- 事件紀錄：比對時一度誤把 UAT 的 `DATABASE_URL` 留在同一個 shell，使這 75 項測試連到 `printfilm_uat`。已逐項檢查：通過的項目為唯讀 HTTP 檢查或純函式；錢包鎖測試使用既有的 `printfilm_uat_test` 資料庫的暫時 schema 並已刪除。事後確認 `printfilm_uat` 的 users（3）、task_runs 最大 ID（287）不變，沒有殘留 schema 或測試表。
- `prepare_media_schema.py --check` 對真實 `printfilm_uat` 唯讀檢查：通過。

## 12. 實機推論證據

| # | 驗收項目 | 結果 | 證據 |
|---|---|---|---|
| 1 | Controller 可連線並驗證 Token | PASS | `/health` ok、`/status` 接受 Token、管理功能啟用、browse roots＝`<H3_MODEL_ROOT>`、`<H3_IMAGE_ROOT>` |
| 2 | 匯入既有 H3 設定 | PASS | 五個元件路徑與執行檔與原設定完全一致 |
| 3 | 路徑驗證（Controller 實際讀檔） | PASS | 7 項檔案／資料夾 PASS（GGUF、safetensors 檔頭） |
| 4 | Controller 正常 ≠ H3 運行 | PASS | 載入前健康檢查：Controller／GPU／Token PASS，程序與 Runtime API NOT_RUN，狀態「等待啟動」 |
| 5 | 套用設定到 Controller | PASS | 原始 `evidence/engine_controller_config.json` 未被修改（SHA256 b1bacdb8…）；寫入副本，`.bak` 與原檔相同 |
| 6 | 經 GPU Lease 載入 | PASS | 2 秒內 `LOADED`，sd-server PID 47444，`/v1/models` 列出 `sd-cpp-local`，Lease 常駐 verified。註：sd.cpp 在第一次推論時才讀入權重 |
| 7 | 真實推論（後端 → TaskRun → GPU Lease → Controller → H3） | PASS | 任務 #287 `succeeded`，22:23:34Z → 22:25:43Z（約 129 s），sd-server `generate_video completed in 124.34s` |
| 8 | 結果檔 | PASS | `backend/static/generated/p0/tools/u169/v_8f5dc6e9….webm`，4.7 MB；ffprobe：VP8 832×480、24 fps、解碼 56 幀、2.34 s，含 Opus 音軌（ffprobe 回報 1 個 Opus 封包標頭警告）；擷取畫面與提示詞相符（紅色紙船、藍色湖面、漣漪） |
| 9 | 錯誤回報 | PASS | 任務 #286 失敗時，管理端拿到 `failed` 與上游錯誤 `generate_video returned no results` |
| 10 | 設定持久化／重啟還原 | PASS | 後端重啟後運算來源仍為 local；#287 的負向提示詞預設值來自啟動時還原的 Manifest 快取 |
| 11 | GPU 釋放 | PASS | 卸載後 sd-server 程序結束、8090 關閉；VRAM 2171 → 1503 MiB（第二輪）、2021 → 1378 MiB（第一輪）；之後健康檢查回到「等待啟動」 |
| 12 | 推論期間 VRAM | PASS（量測） | 每秒取樣 435 筆，峰值 9,820 MiB、GPU 使用率 99%（`--offload-to-cpu`：約 40 GB 權重放在系統記憶體） |
| 13 | 運算來源切換 | PASS | local：預設模型改為 `local-video:sd-cpp-local`，任務確實走 H3；cloud（無雲端模型）：409 `NO_CLOUD_MODEL`，不寫入 |
| 14 | 多 Profile、修訂衝突、路徑錯誤、路徑穿越 | PASS | Turbo Q6_K 驗證通過；舊修訂 409；不存在的檔案 `PATH_NOT_FOUND` 且 apply 被 Controller 拒絕；`C:\Windows`、`..` 穿越 403；相對路徑 400 |
| 15 | 管理端頁面（瀏覽器實測） | PASS | 頁面讀到真實資料；「測試連線」按鈕回傳分項結果；檔案選擇器列出 `<H3_MODEL_ROOT>\h3-sglang-q4km`（只顯示 .gguf／.safetensors）；主控台沒有應用程式錯誤 |
| 16 | 從管理端按鈕觸發推論 | NOT RUN | 推論由同一支管理 API 觸發（#287），未在瀏覽器點擊「測試推論」 |
| 17 | 本機圖片生成 | BLOCKED | 見第 13 節 |

實機過程中發現並修正的問題：
1. H3 文生影片空負向提示詞失敗 → Manifest＋Adapter 補預設值（第 7 節）。
2. 切回雲端時，空白預設模型會被既有規則（`normalize_default_models`）自動回退到本機模型，造成「顯示雲端、實際本機」 → 改為只接受真正的雲端模型，沒有就 409 且不寫入；本機 ID 不會被記成雲端模型。
3. launcher 管線輸出時 Python 使用 cp1252，`prepare_media_schema.py` 印中文失敗（結構本身已建立，腳本可重複執行） → launcher 設定 `PYTHONIOENCODING=utf-8`。

### 401「登入已失效」調查（`GET /api/admin/settings/models`）

在本機重現（後端 `deps.get_current_user`）：

| 情境 | 回應 |
|---|---|
| 正確 `SECRET_KEY` 簽發、管理員 | 200 |
| 不同 `SECRET_KEY` 簽發（例如預設 `dev-secret-change-me`） | 401 登录已失效 |
| 已過期 | 401 登录已失效 |
| 使用者 ID 不存在（換了資料庫） | 401 登录已失效 |
| Swagger Authorize 貼上整段 JSON 而非 `access_token` 字串 | 401 登录已失效 |
| 沒有 `Bearer ` 前綴 | 401 未登录 |
| 一般使用者 | 403 需要管理员权限 |

結論：401 一定是令牌本身被拒，最常見原因是簽發令牌與驗證令牌的後端程序使用不同 `SECRET_KEY`（沒有 `backend/.env` 時會用預設值；S7 launcher 則用固定的金鑰檔）或連到不同資料庫。管理端遇到 401 會清除登入並回到登入頁。修正：未放寬任何驗證；啟動時若 `SECRET_KEY` 仍為預設值會記錄警告。使用建議：固定設定 `SECRET_KEY`；Swagger 的 Authorize 只貼 `access_token` 的值。

## 13. 尚未完成的項目

| 項目 | 結果 | 原因／下一步 |
|---|---|---|
| 本機圖片模型實機生成 | BLOCKED | 本機只有 `<H3_IMAGE_ROOT>\ComfyUI\models\{unet,text_encoders,vae}` 的 ComfyUI 專用 w4a8 權重，需要 ComfyUI Runtime Driver＋圖片 Adapter；目前 Manifest `minimax-h3-image-comfyui` 可設定、驗證路徑，但標示「尚無 Adapter」，不能啟動或推論 |
| 真實雲端推論 | NOT RUN | UAT 資料庫沒有雲端 API Key |
| 虛擬 H4 Manifest 在管理端畫面呈現 | NOT RUN | 已用單元測試證明 Registry／Runtime／Adapter；`test_only` Manifest 預設不顯示在正式清單 |
| 全站英文殘留字串盤點、OpenCC 片語誤轉逐一修正 | NOT RUN | 見第 3 節 |
| 後端 API 回應 `detail` 原文繁體化 | NOT RUN | 刻意只在顯示層轉換，避免改動 API 內容 |
| 元件角色驗證 | NOT RUN | 驗證只檢查存在、種類、副檔名與檔頭格式，無法確認 GGUF 內部是否為正確角色的權重（例：把 Diffusion GGUF 填到 VAE 欄位會通過格式檢查） |
| ComfyUI／SGLang／vLLM Runtime Driver | NOT RUN | 列為「尚未實作」，Registry 會明確回報 `RUNTIME_DRIVER_REQUIRED` |
| 既有問題（非本次造成） | — | `tests/test_generation_config_audio_models.py` 第 67 行在 HEAD 即有語法錯誤（`await` 在非 async 函式），導致 pytest 收集中斷 |

## 14. 未來 H4／H5 接入方式

1. **與既有 Runtime 相容（例如仍是 sd.cpp sd-server）**：只要新增一個 Manifest JSON（放在 `services/engines/manifests/` 或 `FILMPRINT_ENGINE_MANIFEST_DIRS`），`adapter_id` 用 `sdcpp.video.v1`、宣告元件與 CLI 綁定、`generation_defaults`。不需改程式碼。單元測試 `test_virtual_h4_manifest_registers_without_touching_h3_adapter` 證明：H3 Adapter 不變、測試 Manifest 不出現在正式清單、argv 正確、fps 由 Manifest 決定。
2. **有模型專屬規則**：新增一個繼承 `SdCppVideoEngineAdapter` 的小 Adapter（如 `MiniMaxH3Adapter`，覆寫 `prepare_generation_parameters`），在 `builtin_engine_adapters()` 註冊。
3. **不同推論框架（ComfyUI、SGLang、vLLM）**：新增一個 `RuntimeDriver`（組 argv／健康檢查 URL），若協定不同再新增對應的 ProviderAdapter 與 Engine Adapter。管理頁、API、任務系統、GPU Lease、Controller 都不需要改。
4. 管理端：建立 Profile → 選路徑 → 驗證 → 套用 → 載入 → 測試推論 → 切換運算來源。

> 以上只證明架構可以擴充，**不代表已完成 H4 實機驗收**。
