> 2026-12-11 恢復補記：本文件保留歷史驗收；04:14 之後的真實 H3 影片與部分 Gate 已找回。最新逐項狀態、未完成任務與啟動方式以 [當機恢復與推送報告](FILMPRINT_CRASH_RECOVERY_AND_PUSH_REPORT.md) 及 [恢復 checkpoint](FILMPRINT_RECOVERED_CHECKPOINT.json) 為準。本輪未重跑測試或生成。

# FILMPRINT 封版恢復報告（當機中斷後續跑）

日期：2026-12-10 ｜ 分支：`feat/model-library-bootstrap-20261207` ｜ 起點 HEAD：`9df75df`（本地與遠端一致）

## 1. 當機前實際完成了什麼（以磁碟證據重建）

2026-12-09 23:03–00:10 的 S7 實機驗收跑到一半整機中斷。重建依據：Git（HEAD／reflog／工作樹 diff）、`.work/real-machine/s7/final/results.json`（78 筆）、PostgreSQL `task_runs`、後端／Controller 日誌、啟動腳本日誌（`start4…start15`）。

- **Git**：HEAD、遠端、reflog 完全一致（`9df75df`），無 stash；6 個已修改＋2 個未追蹤檔全部保留。未回退、未丟棄任何東西。
- **已修但未提交的 5 個缺陷**（崩潰前由實機驗收發現）：
  1. `ark.gen_image` 在沒有雲端 Key 時，mock 閘門吞掉本機 ComfyUI 路由。
  2. ComfyUI `operation_id` 對所有 TaskRun 都是 `image:0` → `IDEMPOTENCY_CONFLICT`／跨任務沿用輸出；改為以 TaskRun 範圍化。
  3. GPU 租約等待寫死 30 秒 → 新設定 `local_gpu_lease_wait_sec`（預設 240）。
  4. 文字路徑（劇本／分鏡）在沒有雲端 Key 時仍回 mock 範本 → `ArkGateway.text_mock` 依路由判斷。
  5. 專案路由到本機圖片引擎時，參考圖不應要求公網位址／OSS，畫風圖不傳。
- **崩潰當下的未完成項目**：`recovery.restart_midtask_converges`、`recovery.generation_works_after_restart` 兩項 FAIL。根因：重啟後被殺掉的後端留下的 ComfyUI 圖片 GPU 租約（`image:0:task-314`）無人對帳 → 重跑時 `DuplicateGpuLeaseError`，後續任務 `GpuLeaseTimeoutError`。
- **崩潰前已經寫好第 6 個修復**（00:08 的驗證啟動日誌可見它已在運作）：`ArkGateway._reconcile_local_image_lease`／`_verify_local_image_termination`——重啟時以 Engine Controller `/status`（ComfyUI 已不常駐）或 ComfyUI Provider 終態查詢作為**獨立證據**，驗證後才釋放孤兒租約，查不到一律 fail closed 並保留租約；管理端 `POST /gpu-leases/{id}/reconcile` 對 `localai-image` 租約走同一條證據路徑。這是未提交的程式碼，已在本輪完整保留並驗證。

## 2. 恢復矩陣

| 類別 | 項目 | 證據 |
|---|---|---|
| COMPLETED_VERIFIED（沿用，未重跑） | 登入／權限隔離（含跨使用者專案、Canvas、任務、匯出）、T2I／I2I／多 LoRA（與基準不同的輸出）、佇列突發 5 連發無租約逾時、待處理取消、損毀參考圖乾淨失敗、失敗後重試、TaskRun 列表與隔離、Canvas 存取／重開／版本衝突、Workflow 匯入→待審→核准→啟用→停用→雲端節點拒絕、LM Studio 劇本（6 鏡，非 mock）、ComfyUI 分鏡圖、本機任務預扣／結算、管理端 5 頁與使用者端頁面 UI（Headless Chrome） | `s7/final/results.json` 共 68 筆 PASS（已匯入 checkpoint 為 `s7.*`） |
| COMPLETED_UNVERIFIED → 本輪驗證 | 5＋1 項未提交修復 | §3 |
| INTERRUPTED → 本輪重跑並 PASS | 重啟中途任務收斂、重啟後可再生成 | §3 |
| FAILED（已被取代） | `s7.task.cancel_running_generation`：ComfyUI 執行中取消 | 設計為「已開始執行的本機圖片任務不支援中途取消」，回 `HTTP 409 任务已开始执行，当前模型不支持中途取消`（`task.cancel_running_rejected_clearly` PASS）；排隊中取消 PASS。屬已揭露的能力界線，非缺陷 |
| BLOCKED（外部） | H3 影片 t2v/i2v、Production 派發→QC→Canvas 回寫（真實 H3）、真實引擎取消／重試、ComfyUI↔H3 GPU 交接、影片合成匯出、素材上傳（需 OSS） | §4 |
| NOT_RUN | 專案 ZIP 匯出（無影片素材 → 400 空清單）、dev server 下 Canvas 圖片像素（`:5173` 沒有 `/static` 代理，既有設計） | — |

## 3. 本輪新增驗證（全部走正式產品路徑）

- **重啟中途任務**（真實 ComfyUI／RTX 5090，`restart_repro.py A/B`）：任務 320 於執行中、持有 GPU 租約時完整重啟（Controller 與 ComfyUI 一併終止）。
  - 00:18:28 啟動即 `Manually released GPU lease … operator=system:startup-recovery source=engine_verifier:controller_status`，`recovery_status=RELEASED_VERIFIED`。
  - 00:28:29 TaskRun 租約（10 分鐘）到期 → `recovered orphaned task runs count=1` → 重新排隊 → Controller `/hook` 重新載入 ComfyUI → 任務 **succeeded**（總計 633 秒），`active_leases=0`。
  - 重啟後新任務 321：30 秒內成功。取代崩潰前兩個 FAIL。
  - 收斂時間含 TaskRun 既有 10 分鐘租約（`scheduler._renew_lease`），非新引入；本輪不改動。
- **後端回歸**：`test_ark_localai_image_dispatch.py`＋`test_kepu_image_references.py` 43 passed。完整套件（隔離庫 `printfilm_uat_test`，13 分鐘）：**3400 passed／97 failed／62 errors／5 skipped**。因失敗數遠高於 Round 02 記錄的 22 項，另以 `git archive 9df75df` 的乾淨基準對同一批失敗測試檔重跑：96 failed／62 errors。兩邊失敗集合差異（8／7 項）皆為順序相關的不穩定：4 項媒體測試在工作樹單獨執行全數通過；`test_public_api_removed`、`test_voice_generation_feature` 在基準單獨執行同樣失敗（`'NoneType' object has no attribute 'send'`，隔離庫連線生命週期），只是每次失敗的參數組不同。**沒有可歸因於本輪變更的回歸**；這批既有失敗（`uni07/08/09/10` 派發類 ERROR、`team_*`、`marketplace_*`、`printfilm_studio_*` 等）在隔離庫上同樣失敗，需另案處理，與封版範圍的程式碼無關。
- **Frontend／Admin**：`npm run lint`、`npm run build`（含 `tsc -b`）exit 0；`npm test` 399／399、76／76。
- **資料庫遷移**：啟動流程內 `prepare_media_schema.py` 與 `--check` 兩次皆通過（先備份）。
- **H3 Port**：Profile 與 `local-video` 渠道使用 `18090`（Windows 保留 8001–8100），預檢輸出 `health http://127.0.0.1:18090/v1/models`；8090 不再使用。

## 4. 為什麼 H3 影片沒有執行（資源安全，不是程式缺陷）

量測於 2026-12-10 00:40：
- `AvailableMBytes` 25.9 GB（卸載我們自己的 ComfyUI 後約 34.9 GB），H3 權重合計約 **40.0 GB**（17.5＋17.0＋4.9＋0.6）。
- 使用者正在執行 **NBA2K26**（WS 7.25 GB／Private 14.2 GB，占用 RTX 5090）→ 與 H3（VRAM 峰值約 23.8 GB）有 **GPU 競爭**。
- LM Studio 本身目前沒有載入模型（`:1234` 無回應），不是這次的阻塞。
- 不得關閉他人程序；本輪也沒有走「先載入再祈禱」。啟動 H3 在這個條件下就是整機卡死的情境（見記憶中的 Round 03 結論）。

解除條件：關閉遊戲／釋放記憶體，使可用 RAM ≥ 約 48 GB（權重 40 GB＋8 GB 安全餘量）且 GPU 無其他重度使用者。之後只需依序執行 §6 的剩餘 Gate。

## 5. Checkpoint 與復原

- 位置：`.work/real-machine/release-recovery/checkpoint.json`（gitignored）。由 `ckpt.py` 原子寫入（暫存檔→`fsync`→`os.replace`，保留 `.prev`）。內含每個 Gate 的狀態、Git SHA、命令、證據路徑、SHA256、完成時間與下一個待執行 Gate。
- 檢視：`python -I .work/real-machine/release-recovery/ckpt.py show`。

## 6. 剩餘 Gate（解除 H3 阻塞後）

1. 啟動棧（`start_engine_uat_comfy.sh start`，`PRINTFILM_STUDIO_ENABLED=true`）。
2. H3 t2v／i2v → Production 派發→QC→Canvas 回寫 → 取消／重試 → ComfyUI↔H3 交接 → 影片合成匯出。
3. 專案 ZIP 匯出（需要有影片素材）。
4. 視需要在 OSS 環境驗證素材上傳。

## 收尾輪補記（2026-12-10）

見 `FILMPRINT_FINAL_RELEASE_ACCEPTANCE.md`〈收尾輪新增結果〉：後端回歸已收斂為 3575 passed／0 failed／0 errors／13 skipped；H3 真實影片與 OSS 匯入仍為 BLOCKED（資源／設定，已列出解除條件）。
