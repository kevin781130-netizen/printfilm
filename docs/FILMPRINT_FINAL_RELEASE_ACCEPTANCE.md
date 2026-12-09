# FILMPRINT 最終封版驗收

日期：2026-12-10 ｜ 分支：`feat/model-library-bootstrap-20261207` ｜ 起點 `9df75df`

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
| 19 | 素材上傳 | BLOCKED（本機 UAT 未設定 OSS，回 503；環境設定限制） | canvas.upload_video_assets |
| 20 | Dev server 下 Canvas 圖片像素 | NOT_RUN（`:5173` 無 `/static` 代理，既有設計；圖檔經 `:8000` 取得為有效 PNG） | — |

## 工程閘門

| 閘門 | 結果 |
|---|---|
| Backend 完整回歸 | 3400 passed／97 failed／62 errors／5 skipped；與乾淨基準（`9df75df`）對照 **0 個可歸因回歸**，其餘為隔離庫既有失敗（見恢復報告 §3） |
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

## 已知限制

- 重啟時被中斷的任務要等既有 10 分鐘 TaskRun 租約到期才重排（實測 633 秒收斂）；非本輪引入。
- ComfyUI 圖片任務一旦執行，無法中途取消（明確回 409）。
- 隔離測試庫 `printfilm_uat_test` 上存在 158 項既有失敗（庫內殘留資料／連線生命週期），需另案清理後才能作為乾淨的 CI 基準。

## 解除阻塞所需（需要使用者）

1. 關閉 NBA2K26 等占用 GPU 的程式，並讓可用 RAM ≥ 約 48 GB（H3 權重約 40 GB＋8 GB 餘量）；LM Studio 不要在此期間載入模型。
2. 啟動棧：`PRINTFILM_STUDIO_ENABLED=true bash .work/real-machine/engines/start_engine_uat_comfy.sh start`。
3. 依序執行：H3 t2v／i2v → Production 派發→QC→Canvas 回寫 → 取消／重試 → ComfyUI↔H3 交接 → 影片合成匯出 → ZIP 匯出。全部通過後本文件結論才可改為 `RELEASE_READY`。

進度與下一個待執行 Gate 持久化於 `.work/real-machine/release-recovery/checkpoint.json`（gitignored）。
