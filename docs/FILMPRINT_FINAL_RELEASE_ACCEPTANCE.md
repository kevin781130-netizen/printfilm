> 2026-12-11 恢復補記：本文件保留歷史驗收；04:14 之後的真實 H3 影片與部分 Gate 已找回。最新逐項狀態、未完成任務與啟動方式以 [當機恢復與推送報告](FILMPRINT_CRASH_RECOVERY_AND_PUSH_REPORT.md) 及 [恢復 checkpoint](FILMPRINT_RECOVERED_CHECKPOINT.json) 為準。本輪未重跑測試或生成。

# FILMPRINT 最終封版驗收

日期：2026-12-10 ｜ 分支：`feat/model-library-bootstrap-20261207` ｜ 起點 `9df75df`；封版收尾輪起點 `338d019`，程式／測試修復 `816b1b1`；Final Knife 本機素材儲存 `5f169c3`

## 結論：`RELEASE_BLOCKED`

不是因為程式缺陷，而是必要的真實 H3 影片驗收**無法在安全條件下執行**（RAM 不足＋GPU 被使用者的遊戲占用）。其餘所有可執行的閘門都通過。詳細的當機恢復過程見 [FILMPRINT_RELEASE_RECOVERY_REPORT.md](./FILMPRINT_RELEASE_RECOVERY_REPORT.md)。

## 封版驗收矩陣

| # | 項目 | 狀態 | 證據 |
|---|---|---|---|
| 1 | 使用者註冊／登入、錯誤密碼 401、匿名 401 | PASS | `results.json` auth.* |
| 2 | 管理員登入、使用者被拒存取管理 API（403） | PASS | perm.user_denied:* |
| 3 | 權限隔離（跨使用者專案／Drama／Canvas／任務／取消／匯出） | PASS | perm.* 全數 404 |
| 4 | Model Registry／Workflow Registry（匯入→待審→核准→啟用→停用、雲端節點拒絕、版本鎖定） | PASS | workflow.* |
| 5 | LM Studio／Qwen 劇本與分鏡（6 鏡，非 mock） | PASS | script.generate_via_lmstudio |
| 6 | ComfyUI 文生圖／圖生圖編輯／分鏡圖（真實 RTX 5090） | PASS | gen.t2i.real、gen.i2i_edit.real、storyboard.shot_image_via_comfyui |
| 7 | 多 LoRA（兩個 LoRA 輸出與無 LoRA 基準不同、停用第二個可生成） | PASS | gen.multilora.* |
| 8 | TaskRun：列表、隔離、排隊取消、5 連發無租約逾時、租約乾淨 | PASS | task.*、gpu.lease_clean_after_burst |
| 9 | 執行中取消 | 能力界線 | 本機圖片任務一旦開始執行即回 `HTTP 409 任务已开始执行，当前模型不支持中途取消`（已揭露，非缺陷） |
| 10 | 失敗恢復：損毀參考圖乾淨失敗、失敗後重試成功 | PASS | recovery.* |
| 11 | **重啟中途任務**：GPU 租約驗證後釋放、任務重排並成功、重啟後可再生成 | **PASS（本輪）** | `recovery2.*`，任務 320／321 |
| 12 | Studio Canvas 存取／重開／版本衝突／素材回寫 | PASS | canvas.*、project.* |
| 13 | 使用者端與管理端 UI（Headless Chrome，登入、畫布重開、任務頁、引擎／Workflow／佇列／設定頁，0 頁面錯誤） | PASS | ui.* |
| 14 | 計費（本機任務預扣→結算，餘額不變、凍結 0） | PASS | billing.local_task_prepay_and_settle |
| 15 | H3 Port 由 8090 修正為 **18090** | PASS | Controller 預檢 `health http://127.0.0.1:18090/v1/models`；Profile／渠道均已改 |
| 16 | **H3 影片 t2v／i2v（正式產品路徑）** | **BLOCKED** | 見下 |
| 17 | Production 派發→QC→Canvas 回寫（真實 H3）、真實引擎取消／重試、ComfyUI↔H3 GPU 交接 | **BLOCKED**（依賴 16） | — |
| 18 | 影片合成匯出／專案 ZIP 匯出 | **BLOCKED／NOT_RUN**（需影片素材） | export.* |
| 19 | Studio 素材匯入（OSS 未啟用） | **PASS（Final Knife）** | OSS 未啟用時改存本機媒體目錄；圖／影／音匯入、預覽下載、Canvas 引用、重開、後端重啟後持久、跨用戶隔離、非法／超限拒絕、刪除回收均實測，見 `FILMPRINT_FINAL_KNIFE_REPORT.md`。真實 OSS 雲端實機：未測（無憑證）|
| 20 | Dev server 下 Canvas 圖片像素 | NOT_RUN（`:5173` 無 `/static` 代理，既有設計；圖檔經 `:8000` 取得為有效 PNG） | — |

## 工程閘門

| 閘門 | 結果 |
|---|---|
| Backend 完整回歸 | **PASS：3575 passed／0 failed／0 errors／13 skipped**（收尾輪，隔離測試庫＋`REQUIRE_E2E_INFRA=1`，不依賴 `FFMPEG_PATH`／Studio 旗標等本機環境）。對照：收尾前 3400 passed／97 failed／62 errors。12 項 skip 為已停用的團隊協作用例（見〈後端失敗收斂〉），1 項需操作員啟用的即時 LM Studio 端點 |
| 本輪缺陷修復的回歸測試 | 43 passed（`test_ark_localai_image_dispatch.py`、`test_kepu_image_references.py`） |
| Frontend | `npm test` 399／399；`lint` exit 0；`build`（含 `tsc -b`）exit 0 |
| Admin | `npm test` 76／76；`lint` exit 0；`build` exit 0 |
| Type check | 前後端 `tsc -b` 皆包含於 build，通過 |
| Production Build | 前後端 PASS |
| Database Migration | `prepare_media_schema.py` 與 `--check` 於備份後各通過兩次 |
| Security Regression | 安全相關測試（SSRF／輸出契約隔離／冪等與租約／Workflow 信任等）包含在完整回歸內，無失敗項屬於這些檔案；跨使用者隔離於實機 PASS |
| `compileall`、`git diff --check` | PASS |
| S7 真實機 E2E | 已執行部分全部 PASS；H3 相關部分 BLOCKED |

## 本輪程式修復（已提交）

1. `ark.gen_image`：沒有雲端 Key 時不再攔截本機 ComfyUI 路由。
2. ComfyUI `operation_id` 以 TaskRun 範圍化（修正 `IDEMPOTENCY_CONFLICT`／跨任務沿用輸出）。
3. 本機 GPU 租約等待改為設定 `local_gpu_lease_wait_sec`（預設 240，原寫死 30 秒）。
4. 文字路徑 `text_mock` 依實際路由判斷，LM Studio 本機路由不再回 mock 範本。
5. 本機圖片路由的參考圖不要求公網位址／OSS，畫風圖不傳；主體圖不可讀則明確報錯。
6. 重啟後 ComfyUI 圖片孤兒 GPU 租約自動對帳：以 Engine Controller／ComfyUI 的獨立證據驗證後才釋放，證據不足維持租約（fail closed）；管理端 `reconcile` 對圖片租約走同一證據路徑。

## 收尾輪（FINAL RELEASE CLOSURE）新增結果

### H3 真實影片驗收：仍為 BLOCKED（資源安全，不強載）

- 以正式產品路徑（`POST /api/tools/run`，`video_mode=text_to_video`／`first_last_frame`）實際提交 H3，並在過程中找到並修復 4 個真實缺陷（皆有回歸測試，`test_local_video_h3_closure.py`）：
  1. 本機 `/static` 首尾幀被當成遠端 URL 傳給 sd-server → `HTTP 400 invalid init_image`；改為內嵌 base64（上限 20 MB）。
  2. 影片 `operation_id` 未以 TaskRun 範圍化 → 第二個任務 `DuplicateGpuLeaseError video:0`。
  3. 上游 4xx 後 GPU 租約卡在 `MANUAL_RECOVERY_REQUIRED`；現在 4xx（408 除外）立即釋放，5xx／逾時維持租約（fail closed）。
  4. 重啟／被殺後影片孤兒租約；現在以 Engine Controller 的獨立 `UNLOADED`／他引擎證據驗證後才釋放，證據不足維持租約（實測於 01:18、01:20 及管理端 reconcile 端點驗證）。
- H3 權重載入需約 40.8 GB 常駐 RAM（17.5＋17.0＋4.9＋0.6 GB）。實測載入時可用 RAM 在約 4 秒內由 32.6 GB 掉到 8.0 GB，兩次（含 `--mmap`）皆觸發記憶體看門狗，僅終止自己啟動的 `sd-server`；**未強行載入**。`--mmap` 對此沒有幫助。
- 因此以下閘門維持 **BLOCKED**（需 ≥ 約 48 GB 可用 RAM 且遊戲／Cubase 關閉）：H3 T2V、I2V、Production 派發→QC→Canvas 回寫、真實引擎取消／重試、ComfyUI↔H3 GPU 交接、H3 影片合成匯出、含 H3 影片的專案 ZIP。GPU 租約釋放（失敗路徑／孤兒路徑）已由上述缺陷修復與單元＋真機證據覆蓋，但 **正常完成路徑的交接未實測**。
- 取消：`awaiting_poll` 的 `tool_video` 任務回 `400 任务不支持取消`（既有能力界線，非本輪引入）。

### 匯出／素材持久化證據（非 H3）

科普 `image_text` 全鏈路（真實 ComfyUI 圖＋旁白＋FFmpeg）：生成→`/compose`→DONE，成片 `final.mp4` sha256 前綴 `ebbcb594d3be6b6d`，預覽播放、專案 ZIP（`POST /api/projects/download-zip`）、跨使用者隔離、重開專案後素材完整 — 全部 PASS（`results.json` `closure.kepu.*`）。

### OSS 503 稽核

- 生成媒體：先落本機 `backend/static/generated/p{id}/`，經 `/static/...` 提供；OSS 僅為選用的非同步上傳。**本機儲存是正式支援的路徑**，上述預覽／ZIP／重開／隔離已據此 PASS。
- Studio 畫布「匯入素材」`printfilm_studio/integration/assets.py::upload_asset` **只有 OSS 路徑**：`oss.oss_enabled()` 為假即回 `503 媒體存儲未啟用`。架構上沒有本機替代，本輪未新增儲存架構、未偽造 OSS 成功。
- （Final Knife 已解決）OSS 未啟用時現改存本機；以下僅適用於要實測真實 OSS 雲端時：`OSS_ENABLED=true`、`OSS_BUCKET`、`OSS_ACCESS_KEY_ID`、`OSS_ACCESS_KEY_SECRET`，以及 endpoint／region／folder／public base。 → 該項 **BLOCKED（缺憑證／設定）**。

### 後端失敗收斂（97 failed／62 errors → 0／0）

「基準也失敗」不作為通過依據；逐項歸因後修復：

| 類別 | 項數（約） | 根因 → 處置 |
|---|---|---|
| A 真實產品缺陷 | 1 | `marketplace/app_admin.listing()` 少接 `payment_client` 卻被多傳一參 → 記錄列表 TypeError 500。補參數並於該欄位存在時篩選 |
| C 夾具隔離 | 約 17 | 模組級 asyncpg 連線池（含 `wallet_cutover_middleware._engine`）跨測試殘留 → `'NoneType' has no attribute 'send'`／`coroutine raised StopIteration`。conftest 每測試 `dispose` |
| D PostgreSQL 結構 | 約 5 | 全新測試庫缺市場 App 增量結構（充值回調 503／缺表）。conftest 以線上同一路徑建表；同時修正 `test_payment_schema` 舊表欄數 |
| E 執行順序 | 3 | LocalAI／本機影片測試向全域策略註冊表追加策略 → 「內置 9 策略」斷言依序失敗。conftest 每測試還原註冊表快照 |
| G 外部環境 | 約 80 | 測試庫被誤用／缺 `E2E_DATABASE_URL`（62 ERROR，uni07–10）；`ffmpeg_path` 預設 `C:\ffmpeg` 不存在（改為回落 PATH）；Studio 旗標、`MARKETPLACE_APP_ENABLED` 依賴本機 `.env`（改為測試內顯式設定） |
| F 過期合約 | 約 30 | 對齊現行產品合約：文字任務成功固定 5 分、裸 `seedream-5.0` 為標準檔（Pro 不是預設）、提交 prompt 不再附強制約束段落、Studio「參考素材」措辭、provider 路由／啟動步驟／付款簽章測試替身補齊、沙箱財務先於報表校驗拒絕、文字走 provider adapter 的 HTTP 縫合點、價目目錄 |
| F′ 已停用功能 | 12 skip＋新測 10 | 獨立團隊已於 `efbafa9` 停用（`/api/teams` 410、成員不可代發任務、無團隊錢包／編輯鎖）。新增 `test_team_retirement_contract.py` 覆蓋停用後必須成立的邊界；12 項團隊協作舊用例以**明確理由標記 skip**（未刪除），其測試主體已不存在 |

未放寬任何安全斷言；未刪除測試；未清空 UAT 庫（`printfilm_uat_test` 為隔離測試庫，重置前已 `pg_dump` 備份至 `.work`）。

**需要使用者決定**：12 項 skip 的團隊舊用例是否應直接刪除（目前保留並標示原因）。

## Final Knife 補記

- Studio 素材匯入已支援本機儲存（OSS 未啟用時自動使用；OSS 啟用時行為不變），OSS 未啟用條件下正式產品 E2E 全數 PASS。
- H3 真實影片閘門仍 BLOCKED：可用 RAM 實測 40.3 GB，低於約 49 GB（H3 約 40.8 GB 常駐＋8 GB 安全底線）。
- 完整回歸：後端 3593 passed／0 failed／0 errors／13 skipped；Frontend 399/399；Admin 76/76；lint／build／migration check／`git diff --check`／`compileall` 通過。
- 詳見 `docs/FILMPRINT_FINAL_KNIFE_REPORT.md`。

## Final Knife 02 補記

- 私有素材安全（P0）已修復：Studio 上傳改存 `backend/private_media/`（static 之外，OSS 開啟時亦不送 OSS），`/static` 掛載改為 `GuardedStaticFiles` 授權出檔（GET／HEAD／Range 一致），瀏覽器以短時 HttpOnly 媒體 Cookie 預覽；歷史檔啟動時遷入私有目錄。真實後端 E2E 21 Gate 全 PASS。
- 回歸：Backend 3610／0／0／13 skipped；Frontend 401/401；Admin 76/76。
- 誠實註記：未做瀏覽器 UI 實測（令牌注入被拒）；Studio 生成參考圖副本仍為公開能力 URL（供上游模型取用，既有設計）。
- H3：可用 RAM 37.1 GB < 約 49 GB，維持 BLOCKED。狀態：`ENGINEERING_COMPLETE_PENDING_H3_REAL_MACHINE_ACCEPTANCE`。

## Final Knife 03 補記

- 參考圖缺口關閉：生成參考圖改存私有目錄，外部 Provider 只取得 15 分鐘、最多 5 次、用途限定的簽名網址；24 小時 TTL 回收。
- Studio 真實瀏覽器驗收（正式登入、無注入 Token）全 PASS；MCP-01～06 驗收完成（官方 SDK），並修復 JSON-RPC 錯誤信封缺陷。
- 回歸：Backend 3620／0／0／13 skipped；Frontend 401/401；Admin 76/76。
- H3：可用 RAM 43.0 GB < 約 49 GB，維持 BLOCKED。狀態：`ENGINEERING_COMPLETE_PENDING_H3_REAL_MACHINE_ACCEPTANCE`。詳見 `FILMPRINT_RELEASE_CANDIDATE_FINAL_REPORT.md`。

## 最終狀態

`RELEASE_BLOCKED` — 唯一阻塞項為需要使用者環境配合的：(1) H3 真實影片驗收（RAM／GPU 資源）及依賴它的匯出、取消／重試、GPU 交接；(2) Studio 匯入素材所需的 OSS 設定。其餘閘門（Backend、Frontend、Admin、Security、Database Migration、Production Build、Engine Controller、GPU Lease 失敗／重啟路徑、S7 已執行部分、媒體生成與匯出（非 H3）、素材持久化、TaskRun 恢復）皆 PASS。

## 已知限制

- 重啟時被中斷的任務要等既有 10 分鐘 TaskRun 租約到期才重排（實測 633 秒收斂）；非本輪引入。
- ComfyUI 圖片任務一旦執行，無法中途取消（明確回 409）。
- （已解決）隔離測試庫上的既有失敗已全部歸因並收斂，見〈後端失敗收斂〉。

## 解除阻塞所需（需要使用者）

1. 關閉 NBA2K26 等占用 GPU 的程式，並讓可用 RAM ≥ 約 48 GB（H3 權重約 40 GB＋8 GB 餘量）；LM Studio 不要在此期間載入模型。
2. 啟動棧：`PRINTFILM_STUDIO_ENABLED=true bash .work/real-machine/engines/start_engine_uat_comfy.sh start`。
3. 依序執行：H3 t2v／i2v → Production 派發→QC→Canvas 回寫 → 取消／重試 → ComfyUI↔H3 交接 → 影片合成匯出 → ZIP 匯出。全部通過後本文件結論才可改為 `RELEASE_READY`。

進度與下一個待執行 Gate 持久化於 `.work/real-machine/release-recovery/checkpoint.json`（gitignored）。
