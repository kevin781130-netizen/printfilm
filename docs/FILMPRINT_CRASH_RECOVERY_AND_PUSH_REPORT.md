# PRINTFILM 當機恢復、推送與實機啟動交接

恢復日期：2026-12-11（Asia/Taipei）。本輪只做磁碟／Git／資料庫唯讀調查、文件恢復與啟動入口準備；沒有執行 BAT、啟動服務、測試、模型載入、生成、Windows 診斷或關閉使用者應用程式。

## 1. Git 與有效工程狀態

- 分支：`feat/model-library-bootstrap-20261207`；repository：`https://github.com/kevin781130-netizen/printfilm.git`。
- 調查起點 HEAD：`35097a0ed8138d8f640d40588fe6018e7ea9b090`；GitHub `ls-remote` 實際核對相同，起點沒有待推送 commit，沒有遠端新增 commit。
- 使用者提供的 `ecd350f79b9bb2dd63539ce2243a6ef20d4938ce` 是其父 commit；04:14:49 的 `35097a0` 資源閘門文件已提交、已推送。
- 工作樹沒有未提交的產品程式碼；reflog／log 與目前 HEAD 一致。最後完成的安全修復與工程成果都已在既有提交中，沒有回退或重新開發。
- 調查開始僅有三個未追蹤檔：mock 音訊、Round 03 FINAL 報告、Round 03 FREEZE_DIAGNOSTICS 報告。兩份報告最後修改於 12-09 22:55，早於最新封版成果，保留原檔且不提交；音訊依既有 `ecd350f` 的意圖保留本機、不上傳。
- `.work/`、影片、私人媒體、模型、資料庫及備份、Claude 原始會話、Windows 原始診斷均不上傳。沒有使用 force push、reset、clean、stash、rebase、merge，也沒有修改 MAIN。

## 2. 當機前完整有效時間線

以下為 2026-12-10 本機時間（部分原始 `results.json` 只寫時分秒，日期以 PostgreSQL UTC 時戳＋08:00、會話 UTC 時戳及檔案修改時間交叉確認）。舊 checkpoint 部分匯入項目的日期不可靠，沒有據此回推或改寫原始紀錄。

| 時間 | 已恢復的事實 |
|---|---|
| 12-09 22:55 | Round 03 舊穩定性報告落地；與後續封版輪是不同驗收範圍，不能拿來否定或替代後續結果 |
| 23:03～12-10 00:10 | 前一輪 S7 中斷；原恢復報告記錄 ComfyUI 孤兒租約與未提交修復 |
| 00:18～00:30 | Task 320 重啟恢復成功（633 秒），321 新任務成功；取代前次兩筆 recovery FAIL |
| 00:51:48 | `338d019` 提交本機路由／冪等／圖片租約對帳修復 |
| 01:01～01:21 | H3 初期 400、記憶體看門狗中止；是早期失敗，不是最後 T2V 結果 |
| 01:26:47～49 | 非 H3 科普成片、預覽、ZIP、重新開專案 PASS |
| 02:25～03:20 | H3 adapter 收斂、本機素材儲存、Studio 私有素材授權修復已提交；Knife 01／02 報告存活 |
| 03:52～04:04 | 正式登入的 Studio 瀏覽器紀錄、參考圖私有化與 MCP 信封修復完成；最後 Backend 日誌為 3620 passed、13 skipped |
| 04:04:30／40 | `5ceb38a` 安全修復提交；`ecd350f` 移除誤納版本庫的 mock 音訊（本機保留） |
| 04:14:49 | `35097a0`；舊 checkpoint 最後更新，仍寫 H3-01～16 BLOCKED；此後未同步，是恢復的關鍵落差 |
| 04:19:21～04:22:21 | 真實 T2V TaskRun 465 成功；04:22:24 寫入結果 |
| 04:22:37～04:26:39 | 真實 I2V（本機 first_frame）TaskRun 466 成功；04:26:40 寫入結果 |
| 04:27:07～04:29:42 | Production 467 成功、幂等回放、TaskRun 成功、QC PASS、自動 Canvas 回寫；`h3_prod_state.json` 存活 |
| 04:37:12／05:08:06／05:25:34／05:29:12 | 看門狗記錄低於 8 GB 門檻；不能把期間重試視為成功 |
| 05:27:18～24 | 474 真實取消成功，結果記錄租約清空 |
| 05:29:12 | 475 重試的記錄為 FAIL／ABORTED_LOW_RAM，沒有影片雜湊，任務本身仍未終結 |
| 05:29:43 | 最後一次 Backend 啟動紀錄：影片租約經 Controller 獨立證據 `RELEASED_VERIFIED` |
| 05:30:53～54 | ComfyUI 圖片任務 476 succeeded、租約空；477 H3 交接任務入列 pending，未執行到完成 |
| 05:30:54 | `results.json` 最後一次 Gate 寫入：`h3.10pre.comfyui_image` PASS；不是 H3-10 PASS |
| 05:50:19 | Backend 最後紀錄：仍輪詢 477，471 的 cancel 仍 ConnectError |
| 05:50:22 | 交接 driver 輸出：`avail_gb()` 收到空字串，ValueError 中斷；沒有 H3-10／11 完成結果 |
| 05:50:26～27 | 最後資源監控 51.5 GB available；Claude 最後命令是讀取 handoff 輸出及 watchdog TRIGGER；沒有後續成功驗收或提交證據 |

這只是檔案與會話的最後觀測點，不是對 Windows 當機原因或確切時間的診斷。

## 3. H3-01～H3-16 恢復矩陣

| Gate | 恢復狀態 | 證據與限制 |
|---|---|---|
| H3-01 T2V | PASS | Task 465 succeeded；真實檔案 SHA256／FFprobe／DB result URL 一致；早期 322 400 不代表最後結果 |
| H3-02 I2V | PASS | Task 466 succeeded；first_frame 本機 PNG，實際影片與 DB 一致 |
| H3-03 本機首尾幀 | UNVERIFIED | 466 的 `video_mode=first_last_frame` 但 driver 只傳 first_frame；不能宣稱雙首尾幀完成 |
| H3-04 Production Dispatch | PASS | 467、project 590、shot_1，幂等回放相同 TaskRun |
| H3-05 TaskRun 流轉 | PASS | 467 DB succeeded／provider completed／finished_at 已寫，影片 URL 正確 |
| H3-06 QC | PASS | 既有 `h3.06.video_qc` passed=true／issues=[]，影片 SHA 與實體一致；本輪未重跑 QC |
| H3-07 Canvas 回寫 | PASS | 既有 automatic writeback=written；目前 DB project 590 v30 仍含同一影片與 SHA（原驗收 v9） |
| H3-08 真實引擎取消 | PASS | 474 cancelled、cancel_requested=true、finished_at 完整；既有結果租約清空。471 的另一條舊取消仍未終結，另列風險 |
| H3-09 重試 | INTERRUPTED | 舊結果明記 FAIL／ABORTED_LOW_RAM；475 DB awaiting_poll／unknown，無產物，未宣稱成功；保留原始 FAIL |
| H3-10 ComfyUI→H3 | INTERRUPTED | 僅前置 476 圖片成功；477 pending，driver 空字串轉 float 中斷 |
| H3-11 H3→ComfyUI | NOT RUN | driver 未完成前一段就退出；舊 residency handoff_count=4 不能代替此 Gate |
| H3-12 正常完成租約釋放 | UNVERIFIED | 現有 registry active_leases=[]、取消與重啟釋放有證據；缺少成功影片結束當下對應租約的完整獨立紀錄，不能補成 PASS |
| H3-13 H3 預覽播放 | UNVERIFIED | FFprobe 有效不等於使用者播放；舊 Studio 播放驗收是匯入的非 H3 2 秒影片 |
| H3-14 H3 影片合成匯出 | NOT RUN | 沒有恢復到 H3 合成證據；非 H3 p2 成片 PASS 分開保留 |
| H3-15 含 H3 專案 ZIP | NOT RUN | 沒有含 H3 ZIP 證據；非 H3 ZIP 的 HTTP／SHA 舊紀錄 PASS |
| H3-16 重啟後完整持久化 | UNVERIFIED | 本輪只讀 DB／檔案可確認持久存在；未重啟服務、未開 UI 驗證 H3 整條鏈路 |

H3 確曾成功載入並完成推論，由 465／466／467 的真實影片、任務與 provider 記錄支持；現在未載入、未重新驗收。產品封版仍未達 `RELEASE_READY`。

## 4. 既有真實產物核對

本輪僅讀檔計算 SHA256 與執行 FFprobe，不生成、不轉碼、不播放。以下影片都保留本機，未提交。

| 關聯 | 檔案（相對 backend） | 大小 | FFprobe | 完整 SHA256 |
|---|---|---:|---|---|
| 465 T2V | `static/generated/p0/tools/u709/v_6ea110a2b8c767052db61be36564e15041de35a6e06c1c125cedcd5dfd94262e.webm` | 8690050 | VP8 832×480＋Opus，3.049s | `09470f178f3fd436916617a9863c9819d4c9d8ac283a2c0837de8c7d1f56e00a` |
| 466 I2V | `static/generated/p0/tools/u709/v_bb26f1d4c1af3f4e3286745f01cdcab18fe919f95efd5f13b4a07151d2fd9435.webm` | 35633289 | VP8 480×832＋Opus，5.174s | `528365cbc0d35b95fc52ed346833f63b6642f91f6662b7c6b9ce6dcec042bf4b` |
| 467 Production／QC／Canvas | `static/generated/p0/tools/u708/v_8ca31657298459ca16286905d1fd982df6a623e7892257c806ccbec2ca991218.webm` | 9478202 | VP8 832×480＋Opus，3.049s | `365acfde1859821e422e14451994eb22476df6255fec5fa40ad836cd3e3de98f` |
| 非 H3 科普 p2 | `static/generated/p2/final.mp4` | 2698956 | H264 854×480＋AAC，38.791667s | `ebbcb594d3be6b6d2e2fd1a530bb595d2bb59bc1b2619db4738f1595911b9e87` |

四檔雜湊皆與既有紀錄完全一致；465／466／467 的 DB result_payload 指向各自同一檔案。另找到較早 Round 02 的 `h3_t2v_r2.webm`，不拿來替代本次矩陣。非 H3 ZIP 既有結果記錄 HTTP 200、內容雜湊一致，但本輪未找到保留在 final 工作目錄的 ZIP 實體，未重匯出。

## 5. 未完成 TaskRun、GPU Lease 與停止狀態

PostgreSQL 以 `default_transaction_read_only=on`、psql `-X` 只執行 SELECT。未改任務、未取消／重試、未修資料庫。

| TaskRun | 目前 DB 狀態 | 說明 |
|---|---|---|
| 324、325 | awaiting_poll | 早期舊影片任務 |
| 471 | cancel_requested | 05:50 前仍 cancel ConnectError，無 finished_at |
| 473、475 | awaiting_poll／provider unknown | 重試遭中斷，無 finished_at／產物 |
| 477 | pending | ComfyUI→H3 交接影片尚在佇列，啟用 runtime 可能自動消費 |

實際有效租約檔是 `backend/static/.gpu_leases.json`（由 `gpu_lease.py` 預設路徑確認）：`active_leases=[]`，沒有登錄中的孤兒 GPU Lease。residency 留有舊 `localai-image`／LOADED／handoff_count=4；這是歷史記帳，不能當作目前模型已載入的證明。`evidence/fix03/gpu_leases.json` 是較早證據，不作為目前 registry。

本輪最後唯讀程序／監聽查詢：未發現 PRINTFILM 生成、驗收 driver、watchdog 或服務程序；8000／9100／5173／5174／18090／8188 無監聽。不需要停止任何應用程式。本輪沒有建立定時任務或啟動任何工作。

## 6. 恢復與保存的文件

- 原 `checkpoint.json`、`.prev` 與四份指定驗收／恢復／Knife／RC 文件均存活；不需要從 Git 倒退取回。
- 原 checkpoint 04:14 停滯，已保留原始快照並加入本輪恢復矩陣、既有來源雜湊與 `PENDING_USER_UAT` 下一步。舊 BLOCKED／FAIL 紀錄保留作歷史。
- 新增版本化脫敏快照 `docs/FILMPRINT_RECOVERED_CHECKPOINT.json`，不將整份含環境細節的 `.work` checkpoint 強制加入 Git。
- 本報告取代歷史文件對「H3 全 BLOCKED／沒有影片」的最後狀態描述；既有測試結果只恢復紀錄，不重跑。最後完整 Backend 為 3620 passed／0 failed／13 skipped，Frontend 401/401、Admin 76/76 沿用 Knife 03 紀錄。
- 歷史驗收文件補上本報告指引，避免把早期結論當成恢復後的狀態。兩份未追蹤 Round 03 文件原樣保留、不提交。

## 7. BAT 啟動入口與人工 UAT

原專案沒有產品 BAT／CMD 入口。找到的 `deploy/scripts/up-infra.ps1` 是 infrastructure 啟動，不能代替 UAT；staged Bash 是舊診斷的逐段 gate 版本，不適用雙擊入口。

新增完整路徑：`E:\FILMPRINT\source\START_PRINTFILM_UAT.bat`。

BAT 自動 `cd /d %~dp0`；檢查 Git for Windows（實機是 `C:\Program Files\Git\bin\bash.exe`）與既有 `.work/real-machine/engines/start_engine_uat_comfy.sh`，明確排除 PATH 中的 `C:\Windows\System32\bash.exe`（WSL）。只呼叫原腳本 `start`，不重寫服務邏輯。既有參數已完整閱讀：`start | preflight | status | stop`。

原啟動順序：preflight → UAT DB 備份 → schema prepare／check → Controller → Backend → Frontend → Admin。既有腳本會檢查 PID 與占用埠，拒絕重複啟動，不會停止原有使用者程序；失敗只清理本次啟動的服務。schema check、健康檢查及備份是原啟動流程，不是 BAT 新增的測試。啟動腳本仍有早期 `SD_SERVER_PORT=8090` 預檢常數，但實際引擎 config health 是 18090；本輪如實記錄，未改既有腳本。

**為避免 477 等舊任務在開機時自動推論，BAT 固定使用既有設定 `TASK_RUNTIME_ENABLED=false`，並設 `PRINTFILM_STUDIO_ENABLED=true`。** 已讀 runtime.py 確認此設定阻止 scheduler／poller／watchdog 啟動；啟動時仍會進行既有的租約對帳，不會派發生成。UAT env 未覆寫此設定。這讓使用者可先檢查頁面、既有資產與記錄；背景生成／任務流轉保持暫停，不算已完成生成 UAT。需要恢復任務消費前，應先人工處理上述舊任務，再另行決定啟用 runtime。本輪未修改該資料。

使用者自行雙擊 BAT，或在 CMD 執行：

```bat
cd /d E:\FILMPRINT\source
START_PRINTFILM_UAT.bat
```

啟動成功後 BAT 顯示下列網址、日誌與原停止指令，並 pause 保留視窗；失敗也保留錯誤與 exit code。本輪未實際執行 BAT，其啟動結果需使用者實機確認。

- Frontend：`http://127.0.0.1:5173/`
- Admin：`http://127.0.0.1:5174/engines`
- Backend：`http://127.0.0.1:8000/docs`（health：`/api/health`）
- Controller：`http://127.0.0.1:9100/health`

在專案根目錄 CMD 查狀態／停止（僅停止原腳本啟動的服務）：

```bat
"C:\Program Files\Git\bin\bash.exe" --noprofile --norc .work/real-machine/engines/start_engine_uat_comfy.sh status
"C:\Program Files\Git\bin\bash.exe" --noprofile --norc .work/real-machine/engines/start_engine_uat_comfy.sh stop
```

注意既有 Vite `:5173` 未代理 `/static` 的已知限制：Knife 03 UI PASS 是同源代理環境；BAT 沿用原正式 UAT 腳本，未新增代理或修改產品，純開發模式部分相對媒體 URL 仍待使用者檢查。`.work` launcher／環境／venv 是實機既有前置條件，BAT 不會在全新 clone 自行重建它們。

## 8. Commit／Push 收據

- 恢復成果／BAT 內容 commit：`2246ef52b7313fa1279564307a25280d14f7d0cf`。
- 正常 push 已成功：`35097a0..2246ef5 HEAD -> feat/model-library-bootstrap-20261207`。
- 推送後實際 `git ls-remote` 回覆：`2246ef52b7313fa1279564307a25280d14f7d0cf`；與當時 Local HEAD 完全一致。
- 提交範圍：7 個文字檔（BAT、恢復報告、脫敏 checkpoint、四份舊文件指引）。暫存內容經人工檢視、機密字串掃描及 `git diff --cached --check`，沒有媒體／模型／DB／Windows 原始資料；沒有執行測試。
- 本段及 checkpoint 的推送收據狀態會再以一筆正常文件 commit 保存並推送。該收據 commit 的 SHA 由 `git log -1 --format=%H -- docs/FILMPRINT_CRASH_RECOVERY_AND_PUSH_REPORT.md` 取得（避免文件自含其 commit hash 的循環）；最後 local／remote 全 SHA 核對另存本機 `.work/real-machine/release-recovery/push-receipt-20261211.json`，並在交付訊息回報。
- tracked 工作樹在成果提交後乾淨；原有三筆 untracked（mock 音訊與兩份 Round 03 文件）保留原狀，不刪除、不覆蓋、不提交。

恢復交接狀態：**`RECOVERY_COMPLETE_PUSHED_PENDING_USER_UAT`**。這是恢復與交接狀態，不代表全部 H3 Gate 或產品封版已 PASS。

## 9. 尚未完成與交接邊界

H3-03、09～16 依上表仍有未驗證／中斷／未執行項；六筆舊 TaskRun 未結束；真實 OSS、外部 Agent 接入與簽名參考圖由真實 Provider 消費的端到端仍依 RC 報告保留限制。實機 BAT 啟動、既有頁面與媒體呈現交由使用者驗收。

本輪不繼續生成或跑測試。工程恢復完成不等於所有產品驗收 PASS。
