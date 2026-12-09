# FILMPRINT Universal Director — S6 最終工程封板驗收

## 最終狀態

**`ENGINEERING_COMPLETE_PRE_REAL_MACHINE_READY`**

含義：在「不需要 RTX 5090／真實模型／macOS」的範圍內，Frontend → API → TaskRuntime → 生成 → Artifact → 自動 QC → Canvas 回寫 → 重開專案 → 播放，以及取消／重試／失敗恢復整條鏈路，已由 CI 與真實瀏覽器 Smoke 驗證。**這不是 `RELEASE_READY`**：真實 I2V 生成、真實 VRAM 交接、真實引擎重啟恢復仍須 S7 在 RTX 5090 上完成（見第 11、12 節），本文件不宣稱它們已通過。

## 1. Branch / HEAD / 遠端同步

| 項目 | 值 |
|---|---|
| Repository | `kevin781130-netizen/printfilm` |
| Branch | `universal-director-resume`（未動 `main`、未合併 PR、未 force push） |
| PR | [#1](https://github.com/kevin781130-netizen/printfilm/pull/1) → `universal-director`，open、非 draft、mergeable `clean` |
| S5 封版 HEAD（S6 開工基準） | `f3566f6f7490c330d9f3ef92cccde7cd48bc3d92`，CI 6/6 success |
| S6 HEAD | 本文件所在提交；以 `git log -1 -- docs/FILMPRINT_FINAL_ACCEPTANCE.md` 取得，其 CI 結果記於最終回報（文件無法引用自己的 SHA） |

每次 push 後以 `git rev-parse HEAD origin/universal-director-resume` 核對一致。

## 2. 提交歷史（本分支相對 `universal-director`）

| Commit | 階段 | 內容 |
|---|---|---|
| `e85cd37` | S1+S2 | Production State Layer（單 Shot 單一權威狀態）＋ 自動 Artifact QC（ffprobe／首幀解碼／SHA256）＋ 自動 Canvas 回寫 |
| `410ecf0` | S3 | 正式影片派發（REST＋MCP 共用服務）＋ Project Owner 計費歸屬 |
| `870ed16` | S4 | 取消／重試／失敗恢復（`production_lifecycle.py`） |
| `0fbc963`、`f3566f6` | S5 | 前端 `ProductionPanel`、G9 輪詢保護、`/production/status` 加法式擴充、契約快照 |
| S6 | 封板 | 真實瀏覽器 Smoke 發現並修復 2 項 UI 缺陷；使用者要求之「簡體→繁體預設、設定可切換簡體」；本文件 |

更早的 P0–P2 提交（`7930a2d`…`48f21f4`，GPU Lease、Engine Hook、MCP、LocalAI／local-video 轉接等）見 `UNIVERSAL_DIRECTOR_ROADMAP.md`。

## 3. S1–S5 驗收審計矩陣（A–H）

| # | 項目 | 階段／文件 | 狀態 | 主要證據 |
|---|---|---|---|---|
| A | Production State（單一權威、互斥、stale） | S1 `FILMPRINT_S1_S2_ACCEPTANCE.md` | PASS | `test_uni07_stage4_state.py` 13 函式；SQLite＋PG16 |
| B | 自動 QC（PASS 才回寫；FAIL → `qc_failed`） | S2 | PASS | `test_uni07_stage4_writeback.py`；損毀影片、缺檔、越界路徑、Previs SHA／修訂不符 |
| C | Canvas 回寫（版本 +1、重啟補償、commit 失敗同回滾） | S2 | PASS | 同上＋ S3 完整鏈 |
| D | Project Owner 計費（Owner=計費主體，Operator=認證使用者，不信任用戶端欄位） | S3 `…S3_ACCEPTANCE.md` | PASS | `test_uni08_production_dispatch.py` 34 案例；Owner 餘額 0／Operator 充足 → 402 |
| E | 影片派發（單一交易、無幽靈 Pending、冪等） | S3 | PASS | 同上；含交易回滾、重複派發、過期 SHA／修訂、MCP 共用服務 |
| F | 取消／重試／恢復（新 task_id、舊任務不可覆蓋、上游確認終止才釋放租約） | S4 `…S4_ACCEPTANCE.md` | PASS | `test_uni09_*` 47 passed（PG 24 案例） |
| G | 前端 ProductionPanel（四階段、操作、路徑不外洩） | S5 `…S5_ACCEPTANCE.md` | PASS | 前端 `production-model`／`production-controller` 測試；`test_uni10_production_ui_flow.py` 2×2；本次真實瀏覽器 18/18 |
| H | G9 舊輪詢保護（Production 管理節點不被 `/tasks/query` 覆寫） | S5 | PASS | `legacyPollEligible`／`isProductionManagedNode` 單測＋瀏覽器 [6] 9 秒窗口 |

審計方式：逐份核對各階段文件的測試對照表與 CI 清單，未重新實作任何已通過功能。

## 4. 最終整合驗收（12 項，真實 Playwright／Chromium Smoke）

環境：真實 `app.main`（in-process uvicorn :8000）＋ PostgreSQL 16 ＋ Vite dev server（:5173，`VITE_API_BASE`）＋ 真實 FFmpeg 產生 mp4；**只有上游引擎 HTTP 以受控 MockTransport 替代**，並以嚴格 mock 的 Engine Controller 滿足 GPU Lease fail-closed 掛點。全程以 UI 登入取得真實 JWT。Smoke 腳本在工作階段 scratchpad（非倉庫檔案）。

| # | 驗收項 | 結果 | 觀察 |
|---|---|---|---|
| 1 | 前端登入與專案權限 | PASS | 未登入 → 導向登入；成員可開；**非成員 API 404/403 且 UI 無專案內容** |
| 2 | ProductionPanel 載入 | PASS | 四階段 COMPLETED/COMPLETED/COMPLETED/READY；3 個 Shot＋Previs |
| 3 | Stage 4 派發 | PASS | Previs 為首幀的 I2V；上游收到 job |
| 4 | 任務狀態更新 | PASS | 顯示任務／上游／`Billing Owner=Owner, Operator=member` |
| 5 | QC PASS 才回寫 | PASS | 自動 QC → 回寫 → COMPLETED；後端 `video.task_id` 屬該任務、Canvas 節點存在 |
| 6 | QC FAIL 絕不 completed | PASS | 損毀成片 → FAILED，無播放、無成片節點；9 秒 G9 窗口仍為 `qc_failed` |
| 7 | Cancel 不被晚到結果復活 | PASS | 確認上游終止、租約釋放後才顯示已取消；上游事後回報 completed 仍為 cancelled |
| 8 | Retry 使用新 task_id | PASS | task-392 → task-393，UI 顯示「重試自」 |
| 9 | 舊任務不可覆蓋新任務 | PASS | 舊 job 再報 completed／failed，結果仍屬新任務 |
| 10 | Project Reopen 還原 | PASS | 重新整理後三個 Shot 狀態由後端還原 |
| 11 | 影片預覽可播放 | PASS | `<video>` metadata 載入、duration=0.52s、160×90 |
| 12 | 伺服器路徑不外洩 | PASS | 面板 DOM 無路徑；**50 個 production API 回應掃描無 `media_path`／`artifact_path`／絕對路徑** |
| — | 頁面無未捕捉錯誤 | PASS | pageerror／console.error 皆無 |

合計 **18 項檢查 18 PASS、0 FAIL、0 NOT_RUN**（含 1a／1b／1c、5b、7a／7b、12a／12b 子項）。第一次重跑曾因上一輪留下的資料（已完成的 Shot）出現 3 個假失敗，重啟 Smoke server 重新播種後即全數通過；此為測試資料殘留，非程式缺陷。

**Smoke 實際找出並修復的 2 項缺陷**（單元測試與型別檢查皆未發現）：

1. **面板卡在「正在讀取產線狀態…」**：React StrictMode 會模擬卸載再重掛，原本以 `useRef` 記住「已開啟」，重掛時不再載入。修正：每次掛載重新 `open`，`dispose()` 只作廢在途請求並停止輪詢（不清訂閱）；新增控制器 StrictMode 回歸測試。
2. **版面／對比**：深色卡片疊在淺色對話框上被裁切。修正：`production.css` 改用對話框主題變數與寬度。

## 5. 設計邊界（刻意保留，非缺口）

- **Stage 1–3（資產確認／分鏡／Director3D Previs）維持唯讀**，寫入僅經既有 MCP／導演 Agent 工作流；**未新增三套 REST 寫入口**。UI 明示此事，不假裝可生成。
- **Stage 4 是實機測試的主入口**：派發、查詢、取消、重試、恢復、預覽。
- 不新增第二套 Scheduler／工作台／影片引擎；沿用既有 TaskRuntime、`WorkspaceDialog`、GPU Lease。

## 6. CI 與回歸

CI 工作流 `universal-director-validation.yml`（3 個 job：Backend routing and credential isolation、Admin model settings tests and production build、Frontend unit tests and production build；`push` 與 `pull_request` 各觸發一次，共 6 個 check run。Backend 含 PostgreSQL 16、ffmpeg／ffprobe 安裝與 `REQUIRE_E2E_INFRA=1`）。S5 封版 HEAD `f3566f6`：**6/6 success**。

- 後端 CI 清單 37 檔：S5 時 **469 passed, 2 skipped, 0 failed**；2 個 skip 為既有且合理（Windows kernel32 語意、需實機 LM Studio）。S6 未改動後端。
- 前端：`npm test` **385 passed / 0 failed**（S5 的 374 ＋ StrictMode 回歸 1 ＋ 字形轉換 10）；`tsc -b`、`npm run build` 成功；`oxlint` 僅既有警告（含 1 個新增的 `only-export-components` 風格警告，位於 `i18n/context.tsx`，不影響功能）。
- Admin：未修改。
- **CI 清單外既有的 11 個 billing／team 失敗**（`test_billing_integration`、`test_team_billing`、`test_team_tasks`、`test_team_tasks_api`）：S4 已在 stash 掉全部改動的基準上驗證完全相同，S6 未觸碰相關檔案，**維持與本分支無關、不擴張處理**。
- 未跑兩小時全量，依指示只做針對性回歸。

## 7. 簡體 → 繁體（使用者追加需求）

- 預設以**台灣繁體**顯示；「設定 → 帳號資料 → 中文字形」可切換「繁體中文／简体中文」，偏好存 `localStorage printfilm.chineseScript`，重新整理後保留；介面語言為英文時不轉換、不顯示此選項。
- 實作：執行期以 OpenCC（`opencc-js`，`cn→twp` 台灣用語，並將「賬」統一為台灣慣用「帳」）轉換 DOM 文字與 `placeholder／title／aria-label／alt／document.title`，MutationObserver 處理動態內容，並攔截原生 `alert／confirm／prompt`；字典為動態載入，簡體模式不下載。`<html lang>` 隨字形為 `zh-TW`／`zh-CN`。
- **資料不被改寫**：只轉換顯示層。使用者輸入與編輯內容（`input／textarea／contenteditable／ProseMirror／code／pre／[data-no-convert]`）不轉換；API 回傳的分鏡原文仍是簡體（Smoke S7：API=`林岚走进雨夜窄巷`，UI=`林嵐走進雨夜窄巷`）。
- 驗證：單元測試 10 項；真實瀏覽器 8 項（預設繁體、設定切簡體、重新整理保留、切回、英文不轉換、產線面板繁體且功能正常、資料不變、無頁面錯誤）全 PASS；18 項功能 Smoke 於簡體偏好下亦全 PASS。
- 範圍限制：**僅使用者端 `frontend/`**；管理端 `admin/` 未涵蓋。此為使用者明確要求，覆寫 `docs/STANDARDS.md`「用戶可見文案預設簡體」的約定；新文案仍以簡體撰寫於原始碼，由轉換層輸出繁體。轉換庫約 1.1 MB（gzip 474 kB）為獨立 chunk，僅繁體中文模式載入。
- 已知小問題：首屏在字典載入完成前（通常 < 1 秒）可能短暫顯示簡體（已在模組載入時預先下載以縮短）。

## 8. Project Owner 計費（摘要）

任務 `requested_by` 為 Project Owner（計費主體），Operator 為認證使用者並另行記錄；用戶端不能提供 `billing_owner_id`（偽造得 422）；Owner 錢包不足 → 402，補款後可派發；Owner 無法確認 → 拒絕。重試沿用同一規則且以 `client_request_id` 冪等，不重複扣費。預設 `BILLING_ENABLED=false` 時不影響流程。

## 9. 已知限制（誠實揭露）

1. **無真實 RTX 5090 影片生成**：上游為受控 HTTP；GPU Lease、TaskRuntime、QC、回寫、DB 皆為正式程式碼。
2. 取消僅支援本地影片 Provider（可驗證上游終止）；遠端 Provider 拒絕。
3. 提交階段 5xx／429 後的重試需等 GPU 租約釋放；`giveup`（連續 20 次例外）尚無管理端入口，只能於 Production 面板「恢復」。
4. 派發為 I2V（Previs 首幀）；角色／場景參考圖已驗證綁定與修訂，但**未**轉為多參考生成輸入（`omni_reference` 為後續）。
5. Operator 在既有「我的任務」看不到 Owner 名下任務，需由面板／狀態 API 追蹤。
6. 派發與回寫直接寫 Canvas 文件（繞過協作編輯鎖），以版本 CAS 與專案行鎖保護。
7. MCP `production_record_video` 手動路徑維持相容（非 strict）。
8. 繁體轉換僅限 `frontend/`（第 7 節）。
9. 容器的 `package-lock.json` 指向 npmmirror 會被代理拒絕；安裝時改以官方 registry，lockfile 僅新增 `opencc-js`。

## 10. 未驗證項目（`NOT_RUN`／`EXTERNAL_BLOCKED`，不得視為 PASS）

| 項目 | 原因 |
|---|---|
| 真實 RTX 5090 I2V 影片生成與真實 MP4 QC | **部分完成**：FIX 03 已以 RTX 5090 + `sd-server.exe` 經 `SdCppVideoAdapter → poll_video_task → download_result_media → publish_public → probe_media_file → evaluate_shot_qc` 實際出片、QC PASS、Chrome 播放、GPU 釋放（見 §13）；以正式平台全鏈（PG + 登入 + Production 面板派發 → Canvas 回寫）在實機出片仍待 S7 |
| 真實 Image ↔ Video ↔ Image VRAM 交接 | 需實機 |
| 真實 Engine Controller 載入／卸載／重啟恢復 | 需實機（Smoke 僅用嚴格 mock 滿足契約） |
| 真實引擎下的取消（真正終止 GPU 工作） | 需實機 |
| Soak／長時間穩定性、macOS 遠端控制 | 需實機 |
| 瀏覽器 Smoke 與正式部署（nginx 同源、OSS）的差異 | 僅 dev server＋本機後端 |
| 管理端 UI（`admin/`）瀏覽器驗證 | 本階段未改，僅 CI 單測／build |

## 11. RTX 5090 實機測試（S7）精確啟動條件

1. **程式版本**：`universal-director-resume` 的 S6 HEAD（CI 6/6 綠）；PostgreSQL 16、`ffmpeg`／`ffprobe` 在 `PATH`；`REQUIRE_E2E_INFRA=1` 時缺任一即失敗。
2. **資料庫**：先備份，執行 `backend/scripts/prepare_media_schema.py` 再加 `--check`，任一步非零即停止；重啟 API 後以已登入業務接口冒烟（`/api/health` 不足以代表結構正確）。
3. **Engine Controller**：依 `docs/ENGINE_CONTROLLER_PROTOCOL.md` 啟動，於後端設定 `FILMPRINT_ENGINE_HOOK_URL`（及選用 `FILMPRINT_ENGINE_HOOK_TOKEN`，兩端一致）；未設定時系統 fail-closed（`ENGINE_HOOK_NOT_CONFIGURED`），派發會被拒絕。`GET /health` 須回報 `local-video` 並見 RTX 5090 VRAM。
4. **本地影片引擎**：本地影片服務可達，且 `/models` 列出目標模型（readiness 為 `READY`）。
5. **管理後台模型設定**：新增 `local-video` 渠道與模型並設為可用，使其出現在 `/api/media-models`；否則面板下拉只會出現預設雲端模型，需在面板選擇該本地模型。
6. **GPU Lease 乾淨**：管理端 GPU 診斷無殘留租約；Engine Hook 狀態 `LOADED／UNLOADED` 與實際 VRAM 一致。
7. **Stage 1–3 資料**：透過 MCP／導演 Agent 先建立並確認資產、建立分鏡、生成 Director3D Previs（UI 唯讀）；每個測試 Shot 需有有效 Previs 且未 stale。
8. **帳務**：Project Owner 帳號存在且（若 `BILLING_ENABLED=true`）錢包餘額足夠；Operator 另以專案成員身分登入。
9. **建議驗收順序**：單 Shot 派發 → 觀察 RUNNING／上游 job → QC PASS 回寫 → 預覽播放 → 重新整理（Project Reopen）→ 取消（確認 VRAM 實際釋放）→ 重試（新 task_id）→ 重啟 API／Controller 後恢復 → QC FAIL 路徑（以損毀成片或強制失敗）。每項記錄 PASS／FAIL／NOT_RUN 與實際證據。
10. **不得**：在 S7 為通過測驗而放寬 fail-closed、跳過 QC、或重構既有架構。

## 12. 最終狀態

`ENGINEERING_COMPLETE_PRE_REAL_MACHINE_READY`

## 13. 後續收斂：FIX 01–05 實機修復與十項既有失敗（2026-12-08，分支 `feat/model-library-bootstrap-20261207`）

| 項目 | 結果 |
|---|---|
| FIX 01 Windows 影片檔名相容 | PASS |
| FIX 02 `SdCppVideoAdapter` 真實引擎契約（`generating`、`result.b64_json`） | PASS |
| FIX 03 RTX 5090 + `sd-server.exe` 正式鏈實機 | REAL_ENGINE／ADAPTER／QC／FRONTEND_PLAYBACK／GPU_RELEASE PASS（推論 120.22 s、VRAM 峰值 23,789 MiB、卸載後 1,994 MiB；當時 PostgreSQL 不可用，未宣稱正式 E2E） |
| FIX 04 Provider task ID 碰撞（SHA-256 命名 + ownership sidecar） | PASS |
| FIX 05 依內容判定容器／MIME（WebM／MP4、VP8+PCM remux）＋前端下載副檔名 | PASS（Chrome 158 實播） |
| 本機 PostgreSQL 16.16 恢復 | PASS：僅監聽 localhost，獨立最小權限測試角色與資料庫；UNI-08／09／10 的 42 個 PG 情境實際執行通過 |
| 十項既有失敗 | 全部修復：1 項產品缺陷（科普內建口播改旁白沿用舊影片）、9 項過時測試／Fixture |
| 回歸 | 原依賴集合 560／0；Backend CI 37 檔 477 passed／1 既有 skip；Frontend 394 passed、`tsc -b`／build 通過 |

詳細根因、修改檔案、測試矩陣與 Commit／CI：[FILMPRINT_POST_FIX_AUDIT_REPAIR.md](./FILMPRINT_POST_FIX_AUDIT_REPAIR.md)、[FILMPRINT_FIX05_FINAL_ACCEPTANCE.md](./FILMPRINT_FIX05_FINAL_ACCEPTANCE.md)。

S7 啟動條件（§11）不變；第 1 點的程式版本改為本分支收斂後的 HEAD。

## 14. 最終收斂與推送（2026-12-08，分支 `feat/model-library-bootstrap-20261207`）

狀態：**`ENGINEERING_CONVERGED_S7_PENDING`**，不是 `RELEASE_READY`。工程修改已全部提交並推送；以正式平台全鏈（PostgreSQL + 登入 + Production 面板派發 → QC → Canvas 回寫）在 RTX 5090 上實機出片尚未執行。

**基準**：開工時本地 = `origin/feat/model-library-bootstrap-20261207` = `18e0694`，工作區乾淨、無暫存、無未追蹤檔案。FIX 01–05 與十項既有失敗修復的原始碼已逐項於 HEAD 核對存在（commit `99e6689`）；本輪無新增產品程式碼，僅本文件與 BACKLOG／ROADMAP。`main` 未動、無 force push、未合併 PR。

**憑證檢查**：本機 PostgreSQL 兩組密碼與 FIX 03 Engine Hook Token 逐字比對 HEAD 與本分支全部提交，0 命中；通用金鑰／連線字串樣式掃描 0 命中；`.work/`、`.env`、`backend/static/generated/`、GPU Lease 狀態檔皆被 `.gitignore` 排除且未被追蹤。S7 啟動腳本留在 `.work/real-machine/`（本機專用），未提交。

### A. 已完成且有測試證據

| 項目 | 證據（本輪，PostgreSQL 16.16 `printfilm_uat_test`，非 SQLite） |
|---|---|
| FIX 01／02／04／05 定向套件（檔名、ownership、sd-cpp 契約、容器／MIME、Local Video Provider） | 82 passed |
| UNI-08／09／10 正式派發、取消／重試／恢復、前端旅程後端 E2E | 85 passed |
| 含 `studio_tools` 的全部 8 個測試檔 | 158 passed |
| Poller 派發、Engine Hooks、Engine Controller、連續性 QC、口播 QC | 30 passed |
| CI 同組 Backend 37 檔 | 477 passed／1 skipped（需人工啟用的 LM Studio live 端點，與既有一致） |
| Frontend `npm test`／`tsc -b`／`npm run build` | 394 passed／0 failed；型別檢查與建置通過 |
| FIX 03 RTX 5090 + `sd-server.exe` 經 `SdCppVideoAdapter` 正式 Adapter 鏈 | 實機出片、ffprobe／解碼 QC PASS、Chrome 播放、GPU 釋放（§13） |
| FIX 05 WebM（VP8+Opus）與 MP4 於 Chrome 158 實播；依 `Content-Type` 決定下載副檔名 | §13、`FILMPRINT_FIX05_FINAL_ACCEPTANCE.md` |

### B. 已完成但尚未實機驗證

| 項目 | 現況 |
|---|---|
| WebM／VP8／PCM 最終處理 | 程式：依內容判定容器；VP8+PCM（WebM 不允許 PCM）以 `-c:v copy -c:a libopus` remux 為 WebM+Opus，remux 後再驗證容器，失敗則不發布。FIX 05 以 FIX 03 真實引擎輸出的位元組經正式 `poll_video_task` 重放驗證；**尚未在一次即時引擎任務中觸發** |
| Ownership Sidecar | 單元／PG 測試與上述重放驗證通過；**尚未在即時 RTX 5090 任務上核對** |
| PostgreSQL 正式派發與回寫（Production 面板 → TaskRun → 本地引擎 → QC → Canvas） | PG E2E 以受控上游通過；**真實引擎全鏈待 S7** |
| 真實前端 `ProductionPanel` 操作 | S6 以 Playwright 對受控上游通過；**真實引擎下未操作** |
| 真實 Image ↔ Video VRAM 交接、Controller 重啟恢復、真實取消終止 GPU 工作 | 需實機 |

### C. 測試失敗

本輪無。

### D. 環境阻塞

| 項目 | 原因 |
|---|---|
| Safari／iOS 播放（含 WebM VP8+Opus 相容性） | `EXTERNAL_BLOCKED`：無 macOS／iOS 裝置；Chrome 結果不代表 Safari |
| macOS 遠端控制（UAT-02） | `EXTERNAL_BLOCKED` |
| S7 全鏈實機 | 未執行（使用者決定暫停）。S7 啟動腳本 `preflight` 已通過：PG 16.16 與 `printfilm_uat` 連線、`pg_dump`、venv、ffmpeg／ffprobe、Controller 設定與全部模型路徑、9100／8000／5173／8090 連接埠；但 RTX 5090 已有約 12.5 GB VRAM 被其他程序（`llama-server.exe`）占用，S7 前應先關閉 |

### E. 尚未實作

- 管理端 `giveup` 回寫任務入口；Operator 在「我的任務」看到 Owner 名下任務（§9）。
- 角色／場景參考圖轉為多參考生成輸入（`omni_reference`）。
- Production 面板階段 1–3 的 UI 寫入（目前僅導演 Agent／MCP）。

### F. Commit／Push／CI

| 項目 | 值 |
|---|---|
| 本輪 Commit | 本文件所在提交（僅文件，3 檔）；文件無法引用自己的 SHA，以 `git log -1 -- docs/FILMPRINT_FINAL_ACCEPTANCE.md` 取得，遠端 SHA 與 CI 結果記於最終回報 |
| 前一程式提交 | `99e6689`（FIX 01–05 與十項失敗修復），CI run 47907614866 success |
| Push | fast-forward 至 `origin/feat/model-library-bootstrap-20261207`，以 `git ls-remote` 核對 |

## 狀態更新（2026-12-09）

本文件結論不變。新增的本機 AI 引擎收斂（ComfyUI、Neko、LoRA、LM Studio）驗收另見 [FILMPRINT_AI_ENGINE_FINAL_ACCEPTANCE.md](./FILMPRINT_AI_ENGINE_FINAL_ACCEPTANCE.md)。S7 全鏈仍未執行（BLOCKED：本輪沒有管理員身分建立本機圖片渠道），H3 sd.cpp 當日因可用 RAM 不足無法常駐（BLOCKED）。

## 狀態更新（2026-12-09，Round 02）

本文件結論不變。Round 02（安全修補、Workflow 管理、模型庫狀態機、多 LoRA、H3 根因）見 [FILMPRINT_FINAL_CONVERGENCE_ROUND_02.md](./FILMPRINT_FINAL_CONVERGENCE_ROUND_02.md)。該輪最終狀態為 ENGINEERING_PARTIALLY_COMPLETE_WITH_BLOCKERS，**不是 Release Ready**：平台層 TaskRun／S7 與 ComfyUI 影片仍未實機驗證。
