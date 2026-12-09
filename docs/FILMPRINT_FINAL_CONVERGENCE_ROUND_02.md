# FILMPRINT 最終收斂 Round 02（安全 × Workflow × 模型庫 × GPU × S7）

> 日期：2026-12-09（Asia/Taipei）　分支：`feat/model-library-bootstrap-20261207`　起點 HEAD：`eecccaf`
> 最終狀態：**ENGINEERING_PARTIALLY_COMPLETE_WITH_BLOCKERS**（工程實作完成；平台層 TaskRun／S7／ComfyUI 影片因權限與權重缺失 BLOCKED）
> 本文件不是 Release Ready 聲明。

## 1. 結果矩陣

| 項目 | 狀態 | 說明 |
|---|---|---|
| Security | PASS | SEC-01～04 已修並有測試（§2） |
| Python Environment | PASS | venv 的 `python.exe` 以 `venv --upgrade` 自 uv CPython 3.12.12 還原；未改名 pythonw、未複製外部執行檔、未動 H3／ComfyUI 的 Python、未改全域套件 |
| TaskRun（正式派發） | BLOCKED | 見 §8 管理員步驟 |
| Workflow Import | PASS（工程）／NOT RUN（瀏覽器） | 後端持久化 API、管理端頁面、Neko 編譯、節點信任、版本鎖定均有測試；管理端需登入，未在瀏覽器操作（§4） |
| Model State | PASS（ComfyUI 路徑）／部分 | 證據帳本與有效狀態完成；sd.cpp／Profile 引擎尚無檔案識別與 LOADED／INFERENCE_VERIFIED 收集器（§5） |
| Multi-LoRA | PASS | 後端兩個 LoRA 依序注入已實機驗證；前端順序、強度、停用、相容性、還原有單元測試（§6） |
| LM Studio | PASS（直連）／BLOCKED（經平台路由） | §7 |
| GPU Lease | PASS | 實機載入／卸載與 H3↔ComfyUI 交接；未將 LM Studio 納入 Lease |
| H3 | PASS（實機 t2v 影片）／NOT RUN（UI 播放） | 根因是 Windows 保留連接埠，不是 RAM（§3） |
| ComfyUI Image | PASS | t2i、edit、雙 LoRA、取消 |
| ComfyUI Video | BLOCKED | 本機沒有相容權重；僅工程層契約測試 |
| S7 | BLOCKED | 需管理員登入；依賴 TaskRun |
| Regression | PASS（目標範圍）／既有失敗已與基準比對 | §9 |
| Git Push | PASS | 僅推送 `feat/model-library-bootstrap-20261207`，fast-forward（`eecccaf` → 程式碼提交 `85547fb`），以 `git ls-remote` 核對；本文件的修訂為其後一個文件提交 |

## 2. 安全（SEC-01～04）

- **SEC-01 參考圖 SSRF**：`services/safe_fetch.py`。只允許公網位址；連線當下以 IP 釘選（防 DNS rebinding）；手動處理轉址（最多 3 次，每跳重新檢查）；`trust_env=False`；限制大小、MIME 與像素（64M）。`local_path_from_url` 解碼後限制在 `STATIC_ROOT`，擋 `..`／編碼穿越。44 + 數個整合測試。
- **SEC-02 輸出隔離**：以 HMAC 簽章的任務契約（`SECRET_KEY`）放在 ComfyUI `extra_data`；`poll` 只認自己契約的 prompt；`deliver` 重新驗證 `/view?type=output` URI 與媒體類型。
- **SEC-03 冪等與租約**：`prompt_id` 由 operation key 確定性產生；請求指紋衝突回報而非重送；不確定的錯誤丟 `ComfyUIUnconfirmedError`（保留 Lease，fail closed），已確認終態才釋放；`cancel` 接受 operation_id（修正原先以錯誤 ID 取消）。
- **SEC-04 Workflow 節點信任**（本輪新增）：`services/comfyui/trust.py`。核心節點信任；`comfy_api_nodes.*`（會外送雲端並計費）一律拒絕；自訂節點只有在伺服器端白名單（`FILMPRINT_COMFYUI_TRUSTED_CUSTOM_NODES`，預設 `ph3_image_wash`）內才信任；Template 內容不能宣告自己可信；找不到或來源不明的節點拒絕。

## 3. H3 恢復與根因

- 先前判斷「RAM 不足」是錯的。實測根因：此主機 Windows 把 TCP **8001–8100** 列為保留範圍（`netsh int ipv4 show excludedportrange protocol=tcp`），sd-server 綁不到 `:8090`，印出 listening 後以 0 結束。
- 工程修正：Controller 在 `Popen` 前預檢監聽埠（`check_listen_port_bindable`），回報 `ENGINE_PORT_UNBINDABLE` 並指出保留範圍；4 個專屬測試。
- 實機：H3 改用 **18090**（Profile 連接埠與渠道 URL 都要改）後，`/sdcpp/v1/capabilities` 正常，t2v 產出 WebM（SHA256 `35c3ade1c334b604…`，2,786,314 bytes；證據在 gitignored `.work`）。未做 UI 播放。
- 未使用任何「關閉 Cubase」之類的手段；RAM 不是原因。

## 4. Workflow 管理

- 後端：`comfy_workflow_templates`（只增不改，唯一鍵 `workflow_id+version`）；`services/comfyui/workflow_store.py`；`/api/admin/workflows`（清單分頁、object-info、詳情、匯入、核准、拒絕、啟用、停用，全部需管理員）。
- 流程：匯入 → `PENDING_REVIEW`（不進 Registry）→ 管理員核准（Runtime 必須在線，重新做依賴與節點信任檢查）→ `APPROVED`＋啟用。版本不可覆寫，重複匯入同 ID 自動遞增；內建 Template ID 保留。內容雜湊（`template_sha256`）不符則核准被拒、重載時丟棄。
- Registry 沿用既有 `WorkflowRegistry`：新增 `active_templates()`（只含啟用）；`get(id, version)` 對精確版本不論啟用與否都可取回，因此**任務建立時以 `pin_workflow_version` 鎖定 `id@version`，之後的重試／恢復不受新版本或停用影響**（`studio_generation.enqueue_generation`）。
- 錨點驗證：參數錨點必須指向存在的非連線輸入；必要模型、輸出節點（需為 output_node）、LoadImage 參考槽、LoRA 插入點都檢查。
- 管理端（繁體中文）：`/workflows` 頁、匯入精靈（API JSON 與 UI JSON，UI JSON 由 Neko 編譯並逐值驗證，無法確定一律拒絕並提示改用 Export (API)）、錨點映射編輯器、LoRA 相容清單、輸出節點選擇、動態參數預覽、版本清單（伺服器端分頁）與啟用開關。
- 限制：管理端頁面需管理員登入，本輪未在瀏覽器實際操作；以 `tsc`、`npm run build` 與純函數單元測試驗證。

## 5. 模型庫狀態機

- `model_state_evidence` 證據帳本（只存雜湊與識別碼，不存路徑）；狀態 `DISCOVERED → REGISTERED → COMPATIBLE → AVAILABLE → LOADED → INFERENCE_VERIFIED`，另有 `INCOMPATIBLE`／`MISSING_DEPENDENCY`。
- 證據綁定「模型檔案指紋 × Runtime 身分 × Workflow 版本與雜湊」。任何一項變動，舊證據即 STALE：不再計入，且不得作為可派發依據。Runtime 離線時狀態為 UNKNOWN，但保留「上次已驗證」；該證據只在檔案與 Workflow 都沒變時才允許 `LAST_VERIFIED_OFFLINE` 派發。較新的負面證據覆蓋較舊的正面證據。
- **可配置 ≠ 可派發**：`catalog` 對每個 LoRA 分開回報 `configurable`／`dispatchable`／`verification`。Template 只是「宣告」相容、Runtime 未啟動且從未驗證的 LoRA，不再被標為可派發（修正原缺陷）。存在於 `/object_info` 不等於推論通過。
- `ark._localai_image_once` 通過 Media QC 後記錄 `INFERENCE_VERIFIED`（基礎模型與每個實際用到的 LoRA）。管理端 `GET /api/admin/engines/model-states`、`POST …/refresh`。
- 檔案識別：`/experiment/models/{folder}` 的大小與修改時間，退而求其次用 safetensors metadata 雜湊。
- 未完成：sd.cpp／Profile 引擎沒有檔案識別與 LOADED／INFERENCE_VERIFIED 收集器；影片路徑尚未寫入 INFERENCE_VERIFIED。

## 6. 多 LoRA

- 後端：依清單順序注入、強度、`enabled=false` 保留但不注入；實機驗證兩個 LoRA（PDMD 2NFE 與 character swap）依序注入的圖片輸出（`r2_multilora.png`，SHA256 `66a23ecae9054101…`）。
- 前端（繁體中文）：`LoraPicker` 提供加入、上下調整順序、逐一停用、權重 0～2、不相容原因；`firstIncompatible` 只檢查啟用的項目；`restoreLoraSelections` 重新開啟時保留順序、權重與停用，**不依 Catalog 過濾**（避免 Runtime 離線時悄悄丟失設定）。`frontend/tests/lora-selections.test.mjs` 4 項。

## 7. LM Studio

- `/v1/models` 10 個模型；`/api/v0/models` 全部 `not-loaded`。
- 9B 模型直連：chat HTTP 200（12.5 s，含 JIT 載入；該模型為推理型，`max_tokens=16` 時 content 為空，不是錯誤）；streaming 42 個 chunk 收到 `[DONE]`；tool calling 回傳 `get_weather({"city":"台北"})`。
- 生命週期：`lms ps` 顯示 IDLE、TTL 1m/2m，由 LM Studio 自行卸載；`lms unload` 可用。未強制終止、未偽造 VRAM 釋放、未另建 GPU 管理器。
- 只允許本機：`local_text.loopback_request` 與 `LOCAL_TEXT_BASE_URL` 必須為 loopback（29 個既有測試通過）。
- BLOCKED：經平台路由與持久化需要管理員設定渠道。

## 8. 需要使用者（管理員）做的步驟

1. 登入管理端 → 系統設定 → 模型 → 新增渠道：id `localai-image`、protocol `comfyui`、Base URL `http://127.0.0.1:8188`、模型 `minimax-h3-image`。
2. H3 影片：把 Profile 連接埠與 `local-video` 渠道 URL 改成 `18090`（避開保留範圍）。
3. 啟動 ComfyUI Runtime 後到「Workflow 管理」匯入並核准（核准需 Runtime 在線）。
4. 之後才能跑 TaskRun、計費、Canvas 回寫、重開、取消、重試與 S7。

## 9. 回歸

| 範圍 | 結果 |
|---|---|
| workflow_store、model_state、provider、security_round02、unified_engine、model_library_catalog | 103 passed |
| Studio 生成（generation、model_components、scope） | 46 passed |
| Controller 全系列（含連接埠預檢） | 145 passed |
| PostgreSQL E2E（隔離庫 `printfilm_uat_test`：creation_media、kepu_full_media、uni06_stage4） | 3 passed |
| `test_uni09_production_recovery` + `test_video_container_mime` 重複 5 次 | 5/5 皆 77 passed（未能重現不穩定；沒有時間門檻類斷言，推測與共用資源負載有關，未做行為修改） |
| Frontend `npm test` | 399/399；測試皆使用 port 0 或 middleware mode，5173 衝突未再發生 |
| Admin `npm test` | 76/76 |
| Frontend／Admin `tsc -b`、`npm run build` | PASS |
| `compileall`、`git diff --check` | PASS |

本輪抓到並修正的回歸／既有問題：
- 連接埠預檢使 `test_d01_applied_h3_profile_loads…` 在此主機失敗（測試寫死 8090）→ 測試改為與主機連接埠無關。
- `test_generation_config_audio_models.py` 有一個含 `await` 卻非 `async` 的測試（語法錯誤，從未被收集）→ 已修，3 passed。
- `test_model_library_catalog_api` 斷言過時 → 已更新。

**既有失敗（與起點 `eecccaf` 完全相同，非本輪造成）**：在相同隔離庫，對 `drama_workflow_listing`、`inline_task_leases`、`local_media_mock`、`payment_schema`、`printfilm_studio_workflow_run`、`team_schema_cli`、`team_tasks` 共 22 項在起點與本輪皆失敗（庫內殘留資料／結構不符、Printfilm Studio 在該環境未啟用）。未對全量套件做完整比對（依規定不做不必要的全量回歸）。

## 10. 已知缺口

- sd.cpp 引擎的 Model State 收集器；影片的 INFERENCE_VERIFIED。
- ComfyUI 輸出下載無大小上限（loopback、受信任）。
- WebSocket 進度未實作（以 `/api/jobs` 輪詢）。
- LM Studio 未納入 GPU Lease。
- 管理端 Workflow 頁未在瀏覽器實際走過。
